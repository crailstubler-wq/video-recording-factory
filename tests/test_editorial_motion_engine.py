import io
import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image

from factory.ai_director import ALLOWED_DIRECTOR_TEMPLATES, _build_director_prompt, _sanitize_ai_scenes
from factory.ingest import extract_docx_images, ingest_project_inputs
from factory.renderer import CONTINUOUS_ANIMATION_TEMPLATES
from factory.schema import VideoScript
from factory.skill_registry import BUILTIN_SKILL_IDS, get_skill, recommend_skill
from factory.web.server import create_app

ROOT = Path(__file__).resolve().parent.parent


def _make_docx_with_image(dst: Path) -> None:
    import docx

    d = docx.Document()
    d.add_paragraph("测试正文：银企直联安全架构分析。")
    buf = io.BytesIO()
    Image.new("RGB", (240, 160), (168, 68, 53)).save(buf, format="PNG")
    buf.seek(0)
    d.add_picture(buf)
    d.save(str(dst))


class TestEditorialMotionEngine(unittest.TestCase):
    def test_schema_supports_3_4_60fps_editorial_motion_and_templates(self):
        script = VideoScript.model_validate(
            {
                "meta": {
                    "title": "3:4 60fps 测试",
                    "aspect_ratio": "3:4",
                    "fps": 60,
                    "theme": "editorial-motion",
                    "bgm": "minimal-doc",
                    "sfx": True,
                },
                "scenes": [
                    {
                        "id": "s01",
                        "template": "motion_metaphor",
                        "title": "绕开银行，抄企业后门",
                        "motion_tone": "light",
                        "motion_variant": "wall_bypass",
                        "motion_spec": {"wall_label": "银行防线", "pass_label": "✓ 假指令"},
                        "beats": [{"id": "b01", "lines": [{"text": "攻击者绕开银行正面防线。"}]}],
                    },
                    {
                        "id": "s02",
                        "template": "motion_ui_card",
                        "title": "关键动作：签名前篡改",
                        "motion_variant": "tamper_diff",
                        "motion_spec": {"before_text": "供应商 ¥50,000", "after_text": "攻击账户 ¥9,800,000"},
                        "beats": [{"id": "b01", "lines": [{"text": "在数字签名之前篡改收款人。"}]}],
                    },
                    {
                        "id": "s03",
                        "template": "motion_matrix",
                        "title": "8到12月：飙升至 54 家",
                        "chart_unit": "家",
                        "motion_spec": {"from_count": 1, "to_count": 54, "unit": "家"},
                        "beats": [{"id": "b01", "lines": [{"text": "半年内从1家飙升到54家。"}]}],
                    },
                    {
                        "id": "s04",
                        "template": "motion_trend",
                        "title": "网安行业：寒冬与拐点",
                        "motion_tone": "dark",
                        "motion_variant": "combo",
                        "chart_unit": "亿",
                        "items": [
                            {"title": "Q1", "value": "43.4", "detail": "同比 -2.0%"},
                            {"title": "Q2", "value": "51.74", "detail": "同比 -8.0%"},
                        ],
                        "motion_spec": {"domino_count": 13, "domino_label": "连续 13 季度同比下滑"},
                        "beats": [{"id": "b01", "lines": [{"text": "行业已连续13个季度同比下滑。"}]}],
                    },
                ],
            }
        )
        self.assertEqual(script.meta.dimensions, (1080, 1440))
        self.assertEqual(script.meta.fps, 60)
        for tpl in ("motion_metaphor", "motion_ui_card", "motion_matrix", "motion_trend"):
            self.assertIn(tpl, CONTINUOUS_ANIMATION_TEMPLATES)
            self.assertIn(tpl, ALLOWED_DIRECTOR_TEMPLATES)

    def test_docx_embedded_image_extraction_and_ingest(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "proj"
            inputs = pdir / "inputs"
            inputs.mkdir(parents=True)
            doc_path = inputs / "sample.docx"
            _make_docx_with_image(doc_path)

            extracted = extract_docx_images(doc_path, inputs)
            self.assertEqual(len(extracted), 1)
            self.assertTrue(extracted[0].is_file())

            ctx_path = ingest_project_inputs(pdir)
            ctx_text = ctx_path.read_text(encoding="utf-8")
            self.assertIn("inputs/docx_images/sample/", ctx_text)
            self.assertIn("240x160", ctx_text)

    def test_editorial_motion_skill_and_director_sanitization(self):
        self.assertIn("editorial-motion", BUILTIN_SKILL_IDS)
        sk = get_skill(ROOT, "editorial-motion")
        self.assertIsNotNone(sk)
        self.assertTrue(sk["is_builtin"])

        rec = recommend_skill(
            {"files": ["article.md"], "intent": "做一条 3:4 极简信息动效科普", "aspect_ratio": "3:4"},
            root_dir=ROOT,
        )
        self.assertEqual(rec["skill_id"], "editorial-motion")

        prompt = _build_director_prompt(
            project_name="demo",
            brief="3:4 极简动效",
            style="lecture",
            aspect_ratio="3:4",
            docs=[("inputs/a.md", "内容")],
            images=[],
        )
        self.assertIn("motion_metaphor", prompt)
        self.assertIn("motion_matrix", prompt)
        self.assertIn("motion_trend", prompt)

        cleaned = _sanitize_ai_scenes(
            [
                {
                    "id": "s01",
                    "template": "motion_matrix",
                    "title": "飙升对比",
                    "motion_tone": "DARK",
                    "motion_variant": "combo",
                    "motion_spec": {"from_count": 1, "to_count": 54, "evil_key": "drop_me"},
                    "beats": [{"id": "b01", "lines": [{"text": "测试台词。"}]}],
                }
            ],
            valid_images=set(),
        )
        self.assertEqual(cleaned[0]["motion_tone"], "dark")
        self.assertEqual(cleaned[0]["motion_spec"], {"from_count": 1, "to_count": 54})

    def test_spring_physics_js_and_web_api_3_4_60fps(self):
        node_script = f"""
const fs = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const ctx = {{ window: {{}}, globalThis: {{}} }};
ctx.globalThis = ctx;
ctx.window = ctx;
vm.runInNewContext(fs.readFileSync({json.dumps(str(ROOT / 'stage' / 'motion_engine.js'))}, "utf8"), ctx);
const eng = ctx.MotionEngine;
assert.equal(typeof eng.spring, "function");
assert.equal(eng.spring(0), 0);
const mid = eng.spring(260);
const settled = eng.spring(1600);
assert.ok(mid > 0.5 && mid < 1.25, "mid=" + mid);
assert.ok(Math.abs(settled - 1) < 0.01, "settled=" + settled);
assert.equal(eng.resolveIsDark({{ template: "motion_trend", motion_tone: "dark" }}, "editorial-motion"), true);
assert.equal(eng.resolveIsDark({{ template: "motion_matrix", motion_tone: "light" }}, "editorial-motion"), false);
"""
        subprocess.run(["node", "-e", node_script], check=True)

        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(root_dir=Path(tmp))
            client = app.test_client()
            res = client.post(
                "/api/projects",
                json={
                    "slug": "motion-test",
                    "project_type": "markdown",
                    "theme": "editorial-motion",
                    "aspect_ratio": "3:4",
                    "fps": 60,
                },
            )
            self.assertEqual(res.status_code, 201, res.get_data(as_text=True))
            lc = res.get_json()["launch_config"]
            self.assertEqual(lc["aspect_ratio"], "3:4")
            self.assertEqual(lc["theme"], "editorial-motion")
            self.assertEqual(lc["fps"], 60)

    def test_stage_layout_audit_passes_for_motion_templates_at_3_4(self):
        from playwright.sync_api import sync_playwright

        chrome = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        launch_kw = {"headless": True, "args": ["--allow-file-access-from-files"]}
        if chrome.exists():
            launch_kw["executable_path"] = str(chrome)
        stage_uri = (ROOT / "stage" / "index.html").resolve().as_uri()
        with sync_playwright() as p:
            browser = p.chromium.launch(**launch_kw)
            try:
                page = browser.new_page(viewport={"width": 1080, "height": 1440})
                page.goto(stage_uri, wait_until="load")
                page.evaluate(
                    "cfg => window.__setupStage(cfg)",
                    {"width": 1080, "height": 1440, "aspect_ratio": "3:4", "theme": "editorial-motion", "burn_subtitles": True, "total_scenes": 4},
                )
                for tpl, tone in (("motion_metaphor", "light"), ("motion_ui_card", "light"), ("motion_matrix", "light"), ("motion_trend", "dark")):
                    scene = {"id": tpl, "template": tpl, "title": "测试标题：红字强调", "motion_tone": tone, "items": [{"title": "Q1", "value": "43.4", "detail": "-2.0%"}], "beats": [{"id": "b01", "lines": [{"text": "测试字幕。"}]}]}
                    tl = {"scene_id": tpl, "duration_ms": 3000, "beats": [{"beat_id": "b01", "local_start_ms": 100, "local_end_ms": 2800, "anim_end_ms": 500}], "subtitles": [{"index": 1, "local_start_ms": 100, "local_end_ms": 2800, "text": "测试裸字字幕"}]}
                    page.evaluate("args => { window.__loadScene(args.sc, args.tl, 0); window.__seek(1500); }", {"sc": scene, "tl": tl})
                    audit = page.evaluate("() => window.__auditLayout()")
                    self.assertTrue(audit["ok"], f"{tpl} audit failed: {audit}")
                    self.assertFalse(audit["subtitle_overlap"], f"{tpl} overlap: {audit}")
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
