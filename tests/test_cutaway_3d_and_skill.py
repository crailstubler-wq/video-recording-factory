import sys
import unittest
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageChops
from playwright.sync_api import sync_playwright

from factory.renderer import CHROME_MAC_PATH
from factory.schema import VideoScript
from factory.skill_registry import BUILTIN_SKILL_IDS, delete_skill, get_skill, recommend_skill

REPO_ROOT = Path(__file__).resolve().parent.parent
STAGE_INDEX = (REPO_ROOT / "stage" / "index.html").resolve()


class TestCutaway3DAndSkill(unittest.TestCase):
    def test_cutaway_science_skill_is_builtin_protected_and_routed(self):
        self.assertIn("cutaway-science", BUILTIN_SKILL_IDS)
        sk = get_skill(REPO_ROOT, "cutaway-science")
        self.assertIsNotNone(sk)
        self.assertTrue(sk["is_builtin"])
        self.assertIn("五段式", sk["guide_markdown"])
        self.assertIn("流向不接反", sk["guide_markdown"])
        with self.assertRaises(ValueError):
            delete_skill(REPO_ROOT, "cutaway-science")

        rec = recommend_skill(
            {"intent": "做一条 3D 剖面原理科普，讲透空调内部结构和热量搬运原理", "aspect_ratio": "9:16", "filenames": ["ac.md"]},
            root_dir=REPO_ROOT,
        )
        self.assertEqual(rec["skill_id"], "cutaway-science", rec)

    def test_cutaway_3d_schema_chrome_render_all_5_stages_custom_spec_and_animation(self):
        script = VideoScript.model_validate(
            {
                "meta": {"title": "空调如何搬运热量", "aspect_ratio": "9:16", "theme": "blueprint-tech"},
                "scenes": [
                    {
                        "id": f"s0{i}",
                        "template": "cutaway_3d",
                        "title": f"阶段 {i} 剖面机制",
                        "subtitle": "冰青代表吸热低温，橙红代表放热高温",
                        "cutaway_preset": "ac_heat_pump",
                        "cutaway_stage": i,
                        "items": [{"badge": f"0{i}", "title": f"关键部件 {i}", "detail": "持续动态流转"}],
                        "beats": [{"id": "b01", "reveal_index": 0, "lines": [{"text": f"这是第 {i} 阶段的 3D 剖面演示。"}]}],
                    }
                    for i in range(1, 6)
                ]
                + [
                    {
                        "id": "s06",
                        "template": "cutaway_3d",
                        "title": "自定义 3D 剖面",
                        "cutaway_preset": "custom",
                        "cutaway_stage": 2,
                        "cutaway_spec": {
                            "shell_label": "TURBINE",
                            "peel_from": 0.1,
                            "peel_to": 0.8,
                            "nodes": [
                                {"id": "inlet", "label": "进气风扇", "x": -1.4, "y": 0, "z": 0, "w": 0.9, "h": 1.1, "d": 0.9, "shape": "fan", "role": "cold"},
                                {"id": "core", "label": "燃烧室", "x": 1.3, "y": 0, "z": 0, "w": 1.2, "h": 1.0, "d": 1.0, "shape": "cylinder", "role": "hot"},
                            ],
                            "flows": [{"from": "inlet", "to": "core", "role": "hot", "speed": 1.2, "label": "压缩气流"}],
                        },
                        "items": [{"badge": "CUSTOM", "title": "自定义节点", "detail": "零代码声明式 3D"}],
                        "beats": [{"id": "b01", "reveal_index": 0, "lines": [{"text": "任意机械都可用声明式 JSON 驱动。"}]}],
                    }
                ],
            }
        )

        launch_kwargs = {"headless": True, "args": ["--allow-file-access-from-files"]}
        if CHROME_MAC_PATH.exists():
            launch_kwargs["executable_path"] = str(CHROME_MAC_PATH)

        with sync_playwright() as p:
            browser = p.chromium.launch(**launch_kwargs)
            try:
                page = browser.new_page(viewport={"width": 1080, "height": 1920}, device_scale_factor=1)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
                page.goto(STAGE_INDEX.as_uri(), wait_until="load")
                page.evaluate(
                    "cfg => window.__setupStage(cfg)",
                    {"width": 1080, "height": 1920, "aspect_ratio": "9:16", "theme": "blueprint-tech", "burn_subtitles": True, "total_scenes": 6},
                )

                for idx, sc in enumerate(script.scenes):
                    tl = {
                        "scene_id": sc.id,
                        "scene_index": idx,
                        "duration_ms": 3000,
                        "frame_count": 90,
                        "beats": [{"beat_id": "b01", "beat_index": 0, "reveal_index": 0, "local_start_ms": 200, "local_end_ms": 2800, "anim_end_ms": 600}],
                        "subtitles": [{"index": 1, "text": sc.beats[0].lines[0].text, "local_start_ms": 200, "local_end_ms": 2700}],
                    }
                    page.evaluate("a => window.__loadScene(a.sc, a.tl, a.i)", {"sc": sc.model_dump(), "tl": tl, "i": idx})
                    page.evaluate("() => window.__seek(400)")
                    shot_a = page.screenshot(type="png")
                    page.evaluate("() => window.__seek(2200)")
                    shot_b = page.screenshot(type="png")
                    stats = page.evaluate("() => window.CutawayEngine && window.CutawayEngine.lastStats")
                    audit = page.evaluate("() => window.__auditLayout()")

                    self.assertIsNotNone(stats)
                    self.assertGreater(stats["faces"], 0, sc.id)
                    self.assertTrue(audit["ok"], f"{sc.id} audit failed: {audit}")
                    self.assertTrue(audit["coverage"]["ok"], audit)

                    # Frame 400ms vs 2200ms MUST visibly animate (orbit/peel/particles)
                    diff = ImageChops.difference(Image.open(BytesIO(shot_a)).convert("RGB"), Image.open(BytesIO(shot_b)).convert("RGB"))
                    max_delta = max(ch[1] for ch in diff.getextrema())
                    self.assertGreater(max_delta, 15, f"{sc.id} did not animate between 400ms and 2200ms")

                self.assertEqual(errors, [])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
