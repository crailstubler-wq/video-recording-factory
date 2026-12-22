import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import fitz
from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches

from factory.ai_polish import restore_polish_backup
from factory.config import FactoryConfig
from factory.ocr import ocr_image_offline
from factory.ppt_ingest import ingest_ppt_preserve
from factory.ppt_narrator import generate_ppt_course_narration, load_ppt_structure


class TestPPTNarratorAndOfflineOCR(unittest.TestCase):
    def setUp(self) -> None:
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("VOLC_", "EDGE_", "VIDEO_FACTORY_", "LLM_", "DASHSCOPE_"))
        }
        self._env_patcher = patch.dict(os.environ, clean_env, clear=True)
        self._env_patcher.start()

    def tearDown(self) -> None:
        self._env_patcher.stop()

    def test_pptx_chart_extraction_exact_bbox_and_preserve_notes_narration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text(
                "LLM_MODE=openai_compat\nLLM_API_KEY=sk-test-ppt\nLLM_MODEL=deepseek-chat\n",
                encoding="utf-8",
            )
            cfg = FactoryConfig.from_root(root)
            proj = root / "projects" / "course-demo"
            proj.mkdir(parents=True)
            pptx_path = proj / "course.pptx"

            prs = Presentation()
            prs.slide_width = Inches(13.333)
            prs.slide_height = Inches(7.5)

            # Slide 1: has explicit Speaker Notes (must be preserved by preserve_notes policy)
            s1 = prs.slides.add_slide(prs.slide_layouts[1])
            s1.shapes.title.text = "课程导论"
            s1.placeholders[1].text = "目标与大纲"
            s1.notes_slide.notes_text_frame.text = "这是我自己写的开场白备注，必须原样保留。"

            # Slide 2: NO Speaker Notes, contains a real bar chart with exact numerical data
            s2 = prs.slides.add_slide(prs.slide_layouts[5])
            s2.shapes.title.text = "季度增长对比"
            chart_data = CategoryChartData()
            chart_data.categories = ["Q1", "Q2", "Q3"]
            chart_data.add_series("营收(万)", (120, 240, 380))
            s2.shapes.add_chart(
                XL_CHART_TYPE.COLUMN_CLUSTERED,
                Inches(5.0),
                Inches(1.8),
                Inches(7.0),
                Inches(4.5),
                chart_data,
            )
            prs.save(pptx_path)

            with patch("factory.ppt_ingest.shutil.which", return_value=None):
                script = ingest_ppt_preserve(pptx_path, proj, tts_profile="draft")

            struct = load_ppt_structure(proj)
            self.assertIsNotNone(struct)
            self.assertEqual(len(struct["slides"]), 2)
            self.assertTrue(struct["slides"][0]["has_notes"])
            self.assertFalse(struct["slides"][1]["has_notes"])

            s2_elements = struct["slides"][1]["elements"]
            chart_el = next((e for e in s2_elements if e["kind"] == "chart"), None)
            self.assertIsNotNone(chart_el)
            self.assertIn("Q1=120", chart_el["text"])
            self.assertIn("Q3=380", chart_el["text"])
            # Exact EMU geometry check (~37.5% left, ~52.5% width)
            self.assertAlmostEqual(chart_el["bbox"]["x"], 37.5, delta=1.0)
            self.assertAlmostEqual(chart_el["bbox"]["w"], 52.5, delta=1.0)

            # Pure-text LLM receives chart data & element IDs, returns focus_element pointing to chart
            ai_reply = {
                "scenes": [
                    {
                        "id": "s02",
                        "beats": [
                            {"id": "b01", "focus_element": None, "lines": ["接下来我们看季度营收增长趋势。"]},
                            {
                                "id": "b02",
                                "focus_element": chart_el["id"],
                                "lines": ["请看右侧柱状图，营收从 Q1 的 120 万涨到了 Q3 的 380 万。"],
                            },
                            {
                                "id": "b03",
                                "focus_element": "el_99_nonexistent",
                                "lines": ["整体保持了非常稳健的爬坡态势。"],
                            },
                        ],
                    }
                ]
            }
            fake_resp = MagicMock(status_code=200)
            fake_resp.json.return_value = {
                "choices": [{"message": {"content": json.dumps(ai_reply, ensure_ascii=False)}}]
            }

            with patch("factory.ai_polish.httpx.post", return_value=fake_resp) as mock_post:
                updated, summary = generate_ppt_course_narration(
                    script,
                    proj,
                    config=cfg,
                    style="lecture",
                    notes_policy="preserve_notes",
                    auto_spotlight=True,
                )
                sent_prompt = mock_post.call_args.kwargs["json"]["messages"][1]["content"]
                self.assertIn("Q3=380", sent_prompt)
                self.assertNotIn("课程导论", sent_prompt.split("待生成讲稿的幻灯片结构数据")[1].split('"id": "s02"')[0])

            self.assertEqual(summary["generated_scenes"], 1)
            self.assertEqual(summary["preserved_notes_scenes"], 1)
            self.assertEqual(summary["spotlights_added"], 1)

            # Slide 1's Speaker Notes remained 100% intact
            self.assertEqual(
                updated.scenes[0].beats[0].lines[0].text,
                "这是我自己写的开场白备注，必须原样保留。",
            )
            # Slide 2 beat 2 has exact padded chart spotlight; hallucinated el_99 safely stayed None
            self.assertIsNone(updated.scenes[1].beats[0].spotlight)
            spot = updated.scenes[1].beats[1].spotlight
            self.assertIsNotNone(spot)
            self.assertAlmostEqual(spot.x, chart_el["bbox"]["x"] - 1.5, delta=0.5)
            self.assertIsNone(updated.scenes[1].beats[2].spotlight)
            # Visual deck fields remained locked
            self.assertEqual(updated.scenes[1].template, "slide_deck")
            self.assertEqual(updated.scenes[1].slide_image, script.scenes[1].slide_image)

            # Backup is restorable
            restored = restore_polish_backup(proj)
            self.assertEqual(len(restored.scenes[1].beats), 1)

    @unittest.skipUnless(
        sys.platform == "darwin" and shutil.which("swiftc"),
        "macOS 原生 Apple Vision 离线 OCR 测试需要 macOS 与 swiftc",
    )
    def test_macos_offline_vision_ocr_on_image_only_pdf(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "ocr-pdf"
            proj.mkdir()

            # Create a crisp image-only slide with bold text (no PDF text layer)
            im = Image.new("RGB", (1280, 720), (255, 255, 255))
            draw = ImageDraw.Draw(im)
            try:
                font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 72)
            except OSError:
                font = ImageFont.load_default()
            draw.text((140, 120), "VIDEO FACTORY 2026", fill=(15, 23, 42), font=font)
            draw.text((140, 320), "OFFLINE OCR READY", fill=(37, 99, 235), font=font)
            img_path = proj / "slide_raw.png"
            im.save(img_path, format="PNG")

            ocr_direct = ocr_image_offline(img_path)
            joined_direct = " ".join(str(b["text"]) for b in ocr_direct).upper()
            self.assertIn("2026", joined_direct)

            # Embed that image inside a PDF with ZERO text layer
            pdf_path = proj / "scanned_deck.pdf"
            doc = fitz.open()
            page = doc.new_page(width=960, height=540)
            page.insert_image(page.rect, filename=str(img_path))
            doc.save(pdf_path)
            doc.close()

            script = ingest_ppt_preserve(pdf_path, proj, tts_profile="draft")
            struct = load_ppt_structure(proj)
            self.assertTrue(struct["slides"][0]["used_ocr"])
            self.assertGreaterEqual(len(struct["slides"][0]["elements"]), 1)
            lines = " ".join(ln.text for b in script.scenes[0].beats for ln in b.lines).upper()
            self.assertIn("2026", lines)


if __name__ == "__main__":
    unittest.main()
