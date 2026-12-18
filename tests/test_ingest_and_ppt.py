import io
import tempfile
import unittest
from pathlib import Path

import docx
import fitz
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Inches, Pt

from factory.ingest import extract_text_from_file, ingest_project_inputs
from factory.ppt_ingest import ingest_ppt_preserve, split_into_spoken_sentences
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

    def test_ingest_pdf_docx_pptx_hint_and_hidden_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "ep_multi"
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

            # 3. Plain text and PPTX hint file
            (inputs / "extra.txt").write_text("纯文本补充要点", encoding="utf-8")
            Presentation().save(inputs / "slides.pptx")

            # 4. Hidden file & hidden directory should be skipped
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
            self.assertIn("ingest-ppt", content)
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

            prs.save(pptx_path)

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

            # Slide 2 had no notes -> fallback draft narration generated from slide text
            lines_s2 = [ln.text for b in script.scenes[1].beats for ln in b.lines]
            self.assertTrue(any("双轨语音体系" in t for t in lines_s2))

            # Verify script.yaml and ingested_context.md were written and round-trip cleanly
            reloaded = load_script(proj / "script.yaml")
            self.assertEqual(len(reloaded.scenes), 2)
            self.assertTrue((proj / "ingested_context.md").exists())

            preview_path = render_script_preview(script, proj / "script_preview.md")
            preview_txt = preview_path.read_text(encoding="utf-8")
            self.assertIn("预估总时长", preview_txt)
            self.assertIn("slide_001.png", preview_txt)

    def test_ppt_preserve_pdf_slide_deck_and_custom_tts_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "pdf_deck_ep"
            proj.mkdir(parents=True)
            pdf_deck = proj / "keynote_export.pdf"

            doc = fitz.open()
            page1 = doc.new_page(width=960, height=540)
            page1.insert_text((60, 90), "Keynote Architecture Overview", fontsize=28)
            page1.insert_text((60, 150), "Deterministic frame timing", fontsize=18)
            page1.insert_text((60, 190), "Bottom 12 percent subtitle band", fontsize=18)

            # Page 2: graphic-only page with no text -> fallback page title & narration
            page2 = doc.new_page(width=960, height=540)
            page2.draw_rect(fitz.Rect(100, 100, 400, 300), color=(0.2, 0.5, 0.9), fill=(0.2, 0.5, 0.9))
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

    def test_pptx_with_embedded_images_tables_groups_and_validation_errors(self):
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

            # Create an unrelated 2-page companion PDF to verify mismatched page count falls back cleanly
            mismatch_pdf = proj / "rich.pdf"
            bad_pdf = fitz.open()
            bad_pdf.new_page()
            bad_pdf.new_page()
            bad_pdf.save(mismatch_pdf)
            bad_pdf.close()

            script = ingest_ppt_preserve(pptx_path, proj)
            self.assertEqual(len(script.scenes), 1)
            png_path = proj / script.scenes[0].slide_image
            self.assertTrue(png_path.exists())
            with Image.open(png_path) as im:
                self.assertEqual(im.size, (1920, 1080))
                # Verify rendered slide is non-uniform (contains visual elements beyond background)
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

    def test_sentence_splitting_and_preview_annotations(self):
        # Consecutive punctuation & multi-line speaker notes should not emit orphan punctuation lines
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
                    title="架构总览",
                    slide_image="work/ppt_slides/slide_001.png",
                    beats=[
                        Beat(
                            id="b01",
                            spotlight=SpotlightRect(x=12.5, y=20.0, w=40.0, h=30.0),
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
                            reveal_index=0,
                            lines=[SpokenLine(text="第一项是采样级零漂移同步。")],
                        )
                    ],
                ),
            ],
        )

        with tempfile.TemporaryDirectory() as tmp:
            out_preview = render_script_preview(script, Path(tmp) / "preview" / "script_preview.md")
            txt = out_preview.read_text(encoding="utf-8")
            self.assertIn("聚光灯框选 x=12.5%, y=20.0%", txt)
            self.assertIn("弹出第 1 项", txt)
            self.assertIn("要点：零漂移同步 / 双轨语音", txt)
            self.assertIn("1920×1080", txt)


if __name__ == "__main__":
    unittest.main()
