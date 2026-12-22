import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import fitz
from pptx import Presentation


ROOT = Path(__file__).resolve().parent.parent


def cli(*args):
    return subprocess.run(
        [sys.executable, "-m", "factory.cli", *map(str, args)],
        cwd=ROOT, capture_output=True, text=True, timeout=300,
    )


def make_deck(directory):
    deck = directory / "deck.pptx"
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "CLI 测试"
    slide.placeholders[1].text = "画面内容"
    slide.notes_slide.notes_text_frame.text = "欢迎观看。"
    prs.save(deck)
    # A matching PDF supplies the actual slide image independently of Office.
    doc = fitz.open()
    page = doc.new_page(width=960, height=540)
    page.insert_text((72, 72), "CLI slide")
    doc.save(deck.with_suffix(".pdf"))
    doc.close()
    return deck


class TestCLIEndToEnd(unittest.TestCase):
    def assert_ok(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + "\n" + result.stderr)

    def test_help_and_real_inputs(self):
        self.assert_ok(cli("--help"))
        for command in ("init", "ingest-ppt", "preview", "build", "qa", "clone-voice", "confirm-voice"):
            self.assert_ok(cli(command, "--help"))
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "demo"
            inputs = project / "inputs"
            inputs.mkdir(parents=True)
            (inputs / "source.txt").write_text("这是真实输入素材。", encoding="utf-8")
            self.assert_ok(cli("init", project))
            self.assertIn("这是真实输入素材。", (project / "ingested_context.md").read_text(encoding="utf-8"))
            self.assertFalse((project / "script.yaml").exists())
            deck = make_deck(project)
            self.assert_ok(cli("ingest-ppt", deck, "--project", project, "--tts", "draft"))
            self.assertTrue((project / "work/ppt_slides/slide_001.png").is_file())
            self.assertIn("欢迎观看。", (project / "script.yaml").read_text(encoding="utf-8"))
            self.assert_ok(cli("preview", project))
            self.assertIn("欢迎观看。", (project / "script_preview.md").read_text(encoding="utf-8"))

    def test_missing_input_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = cli("ingest-ppt", Path(tmp) / "missing.pptx", "--project", Path(tmp) / "demo")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("未找到课件文件", result.stderr)
            result = cli("preview", Path(tmp) / "demo")
            self.assertNotEqual(result.returncode, 0)
            result = cli("confirm-voice", "--alias", "nonexistent-voice-alias")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("[错误]", result.stderr)

    @unittest.skipUnless(
        sys.platform == "darwin" and all(shutil.which(p) for p in ("say", "ffmpeg", "ffprobe"))
        and all(importlib.util.find_spec("factory." + name) for name in ("timeline", "renderer", "assembler", "qa"))
        and (ROOT / "stage/index.html").is_file(),
        "完整构建需要 macOS、FFmpeg 和时间轴/渲染模块及画面模板",
    )
    def test_real_ppt_to_video_and_qa(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "video_demo"
            project.mkdir()
            deck = make_deck(project)
            self.assert_ok(cli("ingest-ppt", deck, "--project", project, "--tts", "draft"))
            self.assert_ok(cli("build", project, "--tts", "draft", "--skip-clean"))
            for name in ("video_demo.mp4", "video_demo.srt", "contact_sheet.jpg", "qa_report.json"):
                self.assertTrue((project / "output" / name).is_file(), name)
            result = cli("qa", project)
            self.assert_ok(result)
            self.assertTrue(json.loads(result.stdout)["passed"])


if __name__ == "__main__":
    unittest.main()
