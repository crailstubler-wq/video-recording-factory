import unittest
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageChops
from playwright.sync_api import sync_playwright

from factory.renderer import CHROME_MAC_PATH

REPO_ROOT = Path(__file__).resolve().parent.parent
STAGE_INDEX = (REPO_ROOT / "stage" / "index.html").resolve()

EXPECTED_PRESETS = {
    "jet_engine": {
        "title": "喷气式涡扇发动机推力原理",
        "cold": "低温进气 / 涵道",
        "hot": "高温燃气 / 推力",
    },
    "heart_circulation": {
        "title": "人体心脏四腔室双循环",
        "cold": "缺氧静脉血",
        "hot": "富氧动脉血",
    },
    "mechanical_watch": {
        "title": "机械表瑞士杠杆擒纵机构",
        "cold": "等时节拍",
        "hot": "发条力矩",
    },
    "chip_transistor": {
        "title": "芯片 MOSFET 0/1 开关原理",
        "cold": "栅极电场",
        "hot": "导通电流 (1)",
    },
}


class TestCutawayPresetsGallery(unittest.TestCase):
    def test_four_museum_presets_all_stages_legends_height_and_animation(self):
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
                    {"width": 1080, "height": 1920, "aspect_ratio": "9:16", "theme": "blueprint-tech", "burn_subtitles": True, "total_scenes": 5},
                )

                listed = page.evaluate("() => window.CutawayEngine.listPresets().map(x => x.id)")
                for pid in ("ac_heat_pump", *EXPECTED_PRESETS.keys()):
                    self.assertIn(pid, listed, listed)

                for preset_id, meta in EXPECTED_PRESETS.items():
                    for stage in range(1, 6):
                        with self.subTest(preset=preset_id, stage=stage):
                            sc = {
                                "id": f"{preset_id}_s{stage}",
                                "template": "cutaway_3d",
                                "title": f"{meta['title']} · 阶段 {stage}",
                                "subtitle": "离线 3D 暗室摄影棚确定性剖面",
                                "cutaway_preset": preset_id,
                                "cutaway_stage": stage,
                                "items": [
                                    {"badge": f"0{stage}", "title": f"{preset_id} 核心节点", "detail": "物理流向与动画严格同步"}
                                ],
                            }
                            tl = {
                                "scene_id": sc["id"],
                                "scene_index": stage - 1,
                                "duration_ms": 3000,
                                "frame_count": 90,
                                "beats": [
                                    {"beat_id": "b01", "beat_index": 0, "reveal_index": 0, "local_start_ms": 200, "local_end_ms": 2800, "anim_end_ms": 650}
                                ],
                                "subtitles": [
                                    {"index": 1, "text": f"{meta['title']}第 {stage} 阶段动态解析。", "local_start_ms": 200, "local_end_ms": 2700}
                                ],
                            }
                            page.evaluate("a => window.__loadScene(a.sc, a.tl, a.i)", {"sc": sc, "tl": tl, "i": stage - 1})
                            page.evaluate("() => window.__seek(400)")
                            shot_a = page.screenshot(type="png")
                            page.evaluate("() => window.__seek(2200)")
                            shot_b = page.screenshot(type="png")

                            stats = page.evaluate("() => window.CutawayEngine.lastStats")
                            audit = page.evaluate("() => window.__auditLayout()")
                            scene_h = page.locator(".cutaway-scene").bounding_box()["height"]
                            cold_txt = page.locator(".legend-chip.is-cold").inner_text().strip()
                            hot_txt = page.locator(".legend-chip.is-hot").inner_text().strip()

                            self.assertIsNotNone(stats)
                            self.assertEqual(stats["preset"], preset_id)
                            self.assertGreater(stats["faces"], 0, f"{preset_id}/s{stage}")
                            self.assertTrue(audit["ok"], f"{preset_id}/s{stage} audit failed: {audit}")
                            self.assertTrue(audit["coverage"]["ok"], audit)
                            self.assertGreater(scene_h, 1300, f"{preset_id}/s{stage} height={scene_h}")
                            self.assertEqual(cold_txt, meta["cold"])
                            self.assertEqual(hot_txt, meta["hot"])

                            diff = ImageChops.difference(
                                Image.open(BytesIO(shot_a)).convert("RGB"),
                                Image.open(BytesIO(shot_b)).convert("RGB"),
                            )
                            max_delta = max(ch[1] for ch in diff.getextrema())
                            self.assertGreater(max_delta, 15, f"{preset_id}/s{stage} max_delta={max_delta}")

                # Spot-check 16:9 landscape layout across all 4 new presets at stage 5
                page.set_viewport_size({"width": 1920, "height": 1080})
                page.evaluate(
                    "cfg => window.__setupStage(cfg)",
                    {"width": 1920, "height": 1080, "aspect_ratio": "16:9", "theme": "blueprint-tech", "burn_subtitles": True, "total_scenes": 4},
                )
                for idx, (preset_id, meta) in enumerate(EXPECTED_PRESETS.items()):
                    sc = {
                        "id": f"land_{preset_id}",
                        "template": "cutaway_3d",
                        "title": meta["title"],
                        "cutaway_preset": preset_id,
                        "cutaway_stage": 5,
                        "items": [{"badge": "05", "title": "横屏全景", "detail": "16:9 暗室适配"}],
                    }
                    tl = {
                        "scene_id": sc["id"],
                        "scene_index": idx,
                        "duration_ms": 3000,
                        "beats": [{"beat_id": "b1", "beat_index": 0, "reveal_index": 0, "local_start_ms": 150, "local_end_ms": 2800, "anim_end_ms": 500}],
                        "subtitles": [{"index": 1, "text": f"{meta['title']}横屏验证。", "local_start_ms": 150, "local_end_ms": 2600}],
                    }
                    page.evaluate("a => window.__loadScene(a.sc, a.tl, a.i)", {"sc": sc, "tl": tl, "i": idx})
                    page.evaluate("() => window.__seek(2200)")
                    audit = page.evaluate("() => window.__auditLayout()")
                    self.assertTrue(audit["ok"], f"16:9 {preset_id}: {audit}")

                self.assertEqual(errors, [])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
