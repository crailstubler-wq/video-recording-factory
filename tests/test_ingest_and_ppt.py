import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import docx
import fitz
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Inches, Pt

from factory.ingest import extract_text_from_file, ingest_project_inputs
from factory.ppt_ingest import (
    _normalize_image_blob_and_mime,
    _render_pdf_pages_to_png,
    _slide_to_html,
    ingest_ppt_preserve,
    split_into_spoken_sentences,
)
from factory.preview import count_pronounceable_units, render_script_preview
from factory.schema import (
    Beat,
    BulletItem,
    PacingOptions,
    Scene,
    ScriptMeta,
    SpokenLine,
    SpotlightRect,
    TTSOptions,
    VideoScript,
    load_script,
)


class TestIngestAndPPT(unittest.TestCase):
    def test_ingest_markdown_and_image_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "ep01"
            inputs = proj / "inputs"
            inputs.mkdir(parents=True)
            (inputs / "notes.md").write_text("# 核心主题\n\n第一段背景介绍。", encoding="utf-8")
            Image.new("RGB", (800, 600), color=(30, 60, 120)).save(inputs / "arch.png")

            out_md = ingest_project_inputs(proj)
            content = out_md.read_text(encoding="utf-8")
            self.assertIn("核心主题", content)
            self.assertIn("arch.png", content)
            self.assertIn("800x600", content)

    def test_ingest_pdf_docx_pptx_ppt_quotes_corrupt_files_and_hidden_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "ep multi space"
            inputs = proj / "inputs"
            inputs.mkdir(parents=True)

            # 1. Create a 2-page PDF via PyMuPDF
            pdf_path = inputs / "spec.pdf"
            pdf_doc = fitz.open()
            p1 = pdf_doc.new_page(width=595, height=842)
            p1.insert_text((72, 100), "PDF Page One Architecture", fontsize=16)
            p2 = pdf_doc.new_page(width=595, height=842)
            p2.insert_text((72, 100), "PDF Page Two Pipeline", fontsize=16)
            pdf_doc.save(pdf_path)
            pdf_doc.close()

            # 2. Create a DOCX with paragraphs and a table (including merged cells)
            docx_path = inputs / "brief.docx"
            d = docx.Document()
            d.add_paragraph("Word 导言段落内容")
            tbl = d.add_table(rows=2, cols=3)
            tbl.cell(0, 0).merge(tbl.cell(0, 1))
            tbl.cell(0, 0).text = "合并表头"
            tbl.cell(0, 2).text = "状态"
            tbl.cell(1, 0).text = "语音模块"
            tbl.cell(1, 1).text = "Edge + Volc"
            tbl.cell(1, 2).text = "就绪"
            d.save(str(docx_path))

            # 3. Plain text, .pptx (quoted CLI hint), and legacy .ppt (conversion advice)
            (inputs / "extra.txt").write_text("纯文本补充要点", encoding="utf-8")
            pptx_in = inputs / "my slides.pptx"
            Presentation().save(pptx_in)
            (inputs / "legacy_deck.ppt").write_bytes(b"\xd0\xcf\x11\xe0legacy")

            # 4. Corrupt PDF, DOCX, and PNG should log warnings without crashing ingestion
            (inputs / "corrupt.pdf").write_bytes(b"not a valid pdf")
            (inputs / "corrupt.docx").write_bytes(b"not a valid zip docx")
            (inputs / "corrupt.png").write_bytes(b"not a valid png")

            # 5. Hidden file & hidden directory should be skipped
            (inputs / ".DS_Store").write_text("hidden_noise", encoding="utf-8")
            hidden_dir = inputs / ".cache"
            hidden_dir.mkdir()
            (hidden_dir / "secret.md").write_text("should_not_appear", encoding="utf-8")

            out_md = ingest_project_inputs(proj)
            content = out_md.read_text(encoding="utf-8")

            self.assertIn("### 第 1 页", content)
            self.assertIn("PDF Page One Architecture", content)
            self.assertIn("### 第 2 页", content)
            self.assertIn("PDF Page Two Pipeline", content)
            self.assertIn("Word 导言段落内容", content)
            self.assertIn("合并表头 | 状态", content)
            self.assertNotIn("合并表头 | 合并表头", content)
            self.assertIn("语音模块 | Edge + Volc | 就绪", content)
            self.assertIn("纯文本补充要点", content)

            # Quoted path check for .pptx vs conversion advice for .ppt
            self.assertIn(f'ingest-ppt "{pptx_in.resolve()}" --project "{proj.resolve()}"', content)
            self.assertIn("旧版 `.ppt` 二进制课件", content)
            self.assertIn("另存为 `.pptx` 或导出为 `.pdf`", content)

            # Corrupt asset warning checks
            self.assertIn("`inputs/corrupt.pdf`（解析警告）", content)
            self.assertIn("`inputs/corrupt.docx`（解析警告）", content)
            self.assertIn("`inputs/corrupt.png` — ⚠️ 图片读取失败", content)

            self.assertNotIn("hidden_noise", content)
            self.assertNotIn("should_not_appear", content)

            # Unsupported extension returns empty string directly
            unknown = proj / "archive.bin"
            unknown.write_bytes(b"\x00\x01")
            self.assertEqual(extract_text_from_file(unknown), "")

    def test_ppt_preserve_mode_renders_slides_extracts_notes_and_scaffolds_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "ppt_ep"
            proj.mkdir(parents=True)
            pptx_path = proj / "demo.pptx"

            prs = Presentation()
            prs.slide_width = Inches(13.333)
            prs.slide_height = Inches(7.5)

            slide_layout = prs.slide_layouts[1]
            s1 = prs.slides.add_slide(slide_layout)
            s1.shapes.title.text = "2026 视频工厂架构汇报"
            s1.placeholders[1].text = "支持原版 PPT 直录\n支持采样级字幕同步"
            notes1 = s1.notes_slide.notes_text_frame
            notes1.text = "欢迎来到第一页架构汇报。我们实现了原版幻灯片高清直录与精准字幕同步。"

            s2 = prs.slides.add_slide(slide_layout)
            s2.shapes.title.text = "双轨语音体系"
            s2.placeholders[1].text = "免费 Edge TTS 与豆包个人声音克隆"
            for p in s2.placeholders[1].text_frame.paragraphs:
                p.font.size = Pt(24)
            # Punctuation-only speaker notes on slide 2 should fall back to slide text draft narration
            s2.notes_slide.notes_text_frame.text = "。。。\n！？"

            prs.save(pptx_path)

            # Deterministically force Chrome rendering path regardless of LibreOffice presence
            with patch("factory.ppt_ingest.shutil.which", return_value=None):
                script = ingest_ppt_preserve(pptx_path, proj)

            self.assertEqual(len(script.scenes), 2)
            self.assertEqual(script.scenes[0].template, "slide_deck")
            self.assertEqual(script.scenes[0].framing, "safe")

            slide1_png = proj / script.scenes[0].slide_image
            slide2_png = proj / script.scenes[1].slide_image
            self.assertTrue(slide1_png.exists())
            self.assertTrue(slide2_png.exists())
            with Image.open(slide1_png) as im:
                self.assertEqual(im.size, (1920, 1080))

            # Speaker notes on slide 1 should be split into spoken lines
            lines_s1 = [ln.text for b in script.scenes[0].beats for ln in b.lines]
            self.assertEqual(len(lines_s1), 2)
            self.assertIn("欢迎来到第一页架构汇报", lines_s1[0])

            # Slide 2 had punctuation-only notes -> fallback draft narration generated from slide text
            lines_s2 = [ln.text for b in script.scenes[1].beats for ln in b.lines]
            self.assertTrue(any("双轨语音体系" in t for t in lines_s2))

            reloaded = load_script(proj / "script.yaml")
            self.assertEqual(len(reloaded.scenes), 2)
            self.assertTrue((proj / "ingested_context.md").exists())

            preview_path = render_script_preview(script, proj / "script_preview.md")
            preview_txt = preview_path.read_text(encoding="utf-8")
            self.assertIn("预估总时长", preview_txt)
            self.assertIn("slide_001.png", preview_txt)

    def test_ppt_preserve_pdf_slide_deck_bounded_zoom_and_validate_before_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "pdf_deck_ep"
            proj.mkdir(parents=True)
            pdf_deck = proj / "keynote_export.pdf"

            doc = fitz.open()
            page1 = doc.new_page(width=960, height=540)
            page1.insert_text((60, 90), "Keynote Architecture Overview", fontsize=28)
            page1.insert_text((60, 150), "Deterministic frame timing", fontsize=18)

            # Page 2: tall portrait graphic-only page (tests bounded min-axis zoom & empty text fallback)
            page2 = doc.new_page(width=600, height=3600)
            page2.draw_rect(fitz.Rect(100, 100, 500, 3200), color=(0.2, 0.5, 0.9), fill=(0.2, 0.5, 0.9))
            doc.save(pdf_deck)
            doc.close()

            script = ingest_ppt_preserve(pdf_deck, proj, tts_profile="pro")
            self.assertEqual(script.meta.tts.profile, "pro")
            self.assertEqual(len(script.scenes), 2)
            self.assertEqual(script.scenes[0].title, "Keynote Architecture Overview")
            self.assertEqual(script.scenes[1].title, "第 2 页")

            for sc in script.scenes:
                png_file = proj / sc.slide_image
                self.assertTrue(png_file.exists())
                with Image.open(png_file) as im:
                    self.assertEqual(im.size, (1920, 1080))

            s2_lines = [ln.text for b in script.scenes[1].beats for ln in b.lines]
            self.assertEqual(s2_lines, ["下面来看第 2 页内容。"])

            # Validate-before-clean: rendering a corrupt or encrypted PDF must NOT wipe existing slide_001.png
            slides_dir = proj / "work" / "ppt_slides"
            self.assertTrue((slides_dir / "slide_001.png").exists())

            corrupt_pdf = proj / "corrupt.pdf"
            corrupt_pdf.write_bytes(b"corrupt-pdf-bytes")
            with self.assertRaises(Exception):
                _render_pdf_pages_to_png(corrupt_pdf, slides_dir)
            self.assertTrue((slides_dir / "slide_001.png").exists())

            enc_pdf = proj / "encrypted.pdf"
            enc_doc = fitz.open()
            enc_doc.new_page()
            enc_doc.save(
                enc_pdf,
                encryption=fitz.PDF_ENCRYPT_AES_256,
                owner_pw="owner123",
                user_pw="user123",
            )
            enc_doc.close()
            with self.assertRaises(ValueError):
                _render_pdf_pages_to_png(enc_pdf, slides_dir)
            self.assertTrue((slides_dir / "slide_001.png").exists())

    def test_slide_to_html_escaping_multirun_spans_soft_breaks_and_image_normalization(self):
        prs = Presentation()
        prs.slide_width = Inches(13.333)
        prs.slide_height = Inches(7.5)
        slide = prs.slides.add_slide(prs.slide_layouts[5])

        # Title with XSS payload and explicit non-bold second run + soft break
        title_tf = slide.shapes.title.text_frame
        p_title = title_tf.paragraphs[0]
        p_title.font.bold = True
        r1 = p_title.add_run()
        r1.text = "安全标题 <script>alert(1)</script> "
        r1.font.color.rgb = RGBColor(0xEF, 0x44, 0x44)
        r1.font.size = Pt(30)

        r2 = p_title.add_run()
        r2.text = "副标题行一\x0b副标题行二"
        r2.font.bold = False
        r2.font.color.rgb = RGBColor(0x38, 0xBD, 0xF8)
        r2.font.size = Pt(18)

        p_title.add_line_break()
        r3 = p_title.add_run()
        r3.text = "第三行说明"
        r3.font.bold = False

        # Embedded BMP image -> should be auto-converted to image/png data URI by Pillow
        bmp_buf = io.BytesIO()
        Image.new("RGB", (64, 64), color=(40, 180, 90)).save(bmp_buf, format="BMP")
        bmp_buf.seek(0)
        slide.shapes.add_picture(bmp_buf, Inches(1), Inches(2), width=Inches(2))

        html_doc = _slide_to_html(prs, slide)
        self.assertNotIn("<script>alert(1)</script>", html_doc)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_doc)
        # Run 1 bold red vs Run 2 explicit non-bold sky-blue + <br/> soft break
        self.assertIn("font-weight:700;color:#EF4444;", html_doc)
        self.assertIn("font-weight:400;color:#38BDF8;", html_doc)
        self.assertIn("副标题行一<br/>副标题行二", html_doc)
        self.assertIn("</span><br/><span", html_doc)
        self.assertIn("第三行说明", html_doc)
        # BMP converted to image/png with alt="" and onerror guard
        self.assertIn('src="data:image/png;base64,', html_doc)
        self.assertIn('alt=""', html_doc)
        self.assertIn("onerror=\"this.style.display='none'\"", html_doc)

        # Malformed MIME & undecodable EMF blob falls back to safe image/png MIME without injection
        raw_emf = b"not-a-pillow-image"
        norm_blob, norm_mime = _normalize_image_blob_and_mime(raw_emf, 'image/x-emf" onload="evil()')
        self.assertEqual(norm_blob, raw_emf)
        self.assertEqual(norm_mime, "image/png")

    def test_pptx_with_corrupt_companion_pdf_tables_groups_and_validation_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "rich_pptx_ep"
            proj.mkdir(parents=True)
            pptx_path = proj / "rich.pptx"

            prs = Presentation()
            prs.slide_width = Inches(13.333)
            prs.slide_height = Inches(7.5)

            slide = prs.slides.add_slide(prs.slide_layouts[5])  # Title Only
            slide.background.fill.solid()
            slide.background.fill.fore_color.rgb = RGBColor(0x0F, 0x17, 0x2A)
            slide.shapes.title.text = "图表与嵌入图片测试？"
            slide.shapes.title.text_frame.paragraphs[0].font.color.rgb = RGBColor(0xF8, 0xFA, 0xFC)

            # Embedded PNG picture
            img_buf = io.BytesIO()
            Image.new("RGB", (320, 180), color=(220, 80, 60)).save(img_buf, format="PNG")
            img_buf.seek(0)
            slide.shapes.add_picture(img_buf, Inches(0.8), Inches(1.8), width=Inches(4.0))

            # Embedded table with merged header
            tbl_shape = slide.shapes.add_table(2, 3, Inches(5.2), Inches(1.8), Inches(7.0), Inches(2.2))
            tbl = tbl_shape.table
            tbl.cell(0, 0).merge(tbl.cell(0, 1))
            tbl.cell(0, 0).text = "方案对比"
            tbl.cell(0, 2).text = "成本"
            tbl.cell(1, 0).text = "Edge"
            tbl.cell(1, 1).text = "云希音色"
            tbl.cell(1, 2).text = "免费"

            # Grouped shape moved horizontally
            grp = slide.shapes.add_group_shape()
            card = grp.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(1.0), Inches(4.5), Inches(4.0), Inches(1.2))
            card.fill.solid()
            card.fill.fore_color.rgb = RGBColor(0x1E, 0x29, 0x3B)
            card.text = "分组架构卡片说明！"
            grp.left = Inches(2.5)

            prs.save(pptx_path)

            # Corrupt companion PDF next to rich.pptx must fall back gracefully without crashing
            corrupt_companion = proj / "rich.pdf"
            corrupt_companion.write_bytes(b"corrupt-companion-pdf-bytes")

            with patch("factory.ppt_ingest.shutil.which", return_value=None):
                script = ingest_ppt_preserve(pptx_path, proj)

            self.assertEqual(len(script.scenes), 1)
            png_path = proj / script.scenes[0].slide_image
            self.assertTrue(png_path.exists())
            with Image.open(png_path) as im:
                self.assertEqual(im.size, (1920, 1080))
                extrema = im.getextrema()
                self.assertTrue(any(lo != hi for lo, hi in extrema))

            lines = [ln.text for b in script.scenes[0].beats for ln in b.lines]
            self.assertTrue(any("图表与嵌入图片测试？" in t and "？。" not in t for t in lines))
            self.assertTrue(any("方案对比，成本" in t for t in lines))
            self.assertTrue(any("分组架构卡片说明！" in t for t in lines))

            # Error handling checks
            with self.assertRaises(FileNotFoundError):
                ingest_ppt_preserve(proj / "missing.pptx", proj)

            bad_txt = proj / "deck.txt"
            bad_txt.write_text("not a deck", encoding="utf-8")
            with self.assertRaises(ValueError):
                ingest_ppt_preserve(bad_txt, proj)

            empty_pptx = proj / "empty.pptx"
            Presentation().save(empty_pptx)
            with self.assertRaises(ValueError):
                ingest_ppt_preserve(empty_pptx, proj)

    def test_sentence_splitting_and_preview_composed_annotations(self):
        sentences = split_into_spoken_sentences("欢迎来到发布现场！！准备好了吗？！\n下面进入架构拆解。\n。。。")
        self.assertEqual(sentences, ["欢迎来到发布现场！！", "准备好了吗？！", "下面进入架构拆解。"])

        self.assertEqual(count_pronounceable_units("2026 视频工厂 AI"), 4 + 2 * 2)

        script = VideoScript(
            meta=ScriptMeta(
                title="审阅预览测试",
                aspect_ratio="16:9",
                fps=30,
                theme="biz-light",
                tts=TTSOptions(profile="free", speed=1.0),
                pacing=PacingOptions(scene_lead_in_ms=200, inter_line_ms=100, scene_tail_out_ms=300),
            ),
            scenes=[
                Scene(
                    id="s01",
                    template="slide_deck",
                    title="",  # Empty title on slide_deck must not render empty ()
                    slide_image="work/ppt_slides/slide_001.png",
                    beats=[
                        Beat(
                            id="b01",
                            spotlight=SpotlightRect(x=12.5, y=20.0, w=40.0, h=30.0),
                            reveal_index=0,
                            highlight_lines=[2, 3],
                            lines=[
                                SpokenLine(text="聚焦左上核心模块。", tts_text="聚焦左上核心模块"),
                                SpokenLine(text="继续观察数据流向。"),
                            ],
                        )
                    ],
                ),
                Scene(
                    id="s02",
                    template="bullets",
                    title="关键收益",
                    items=[
                        BulletItem(title="零漂移同步"),
                        BulletItem(title="双轨语音"),
                    ],
                    beats=[
                        Beat(
                            id="b01",
                            reveal_index=1,
                            lines=[SpokenLine(text="第二项是双轨语音合成。")],
                        )
                    ],
                ),
            ],
        )

        with tempfile.TemporaryDirectory() as tmp:
            out_preview = render_script_preview(script, Path(tmp) / "preview" / "script_preview.md")
            txt = out_preview.read_text(encoding="utf-8")
            self.assertIn("原版 PPT 画布 `work/ppt_slides/slide_001.png`\n", txt)
            self.assertNotIn("`work/ppt_slides/slide_001.png` ()", txt)
            self.assertIn("聚光灯框选 x=12.5%, y=20.0%", txt)
            self.assertIn("弹出第 1 项", txt)
            self.assertIn("高亮代码行 2, 3", txt)
            self.assertIn("弹出第 2 项", txt)
            self.assertIn("要点：零漂移同步 / 双轨语音", txt)
            self.assertIn("1920×1080", txt)


if __name__ == "__main__":
    unittest.main()
