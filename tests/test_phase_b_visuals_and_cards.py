import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

from factory.card_export import export_knowledge_cards
from factory.schema import VideoScript, save_script

ROOT = Path(__file__).resolve().parent.parent
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def _launch_browser(playwright):
    options = {"headless": True, "args": ["--allow-file-access-from-files"]}
    if CHROME.exists():
        options["executable_path"] = str(CHROME)
    return playwright.chromium.launch(**options)


class TestPhaseBVisualsAndCards(unittest.TestCase):
    def test_icons_metric_chart_keyword_morph_and_xss(self):
        chart_scene = {
            "id": "mc_01",
            "template": "metric_chart",
            "section_title": "实测对比",
            "title": "引入增量缓存后的**耗时变化**",
            "chart_unit": "s",
            "chart_max": 100,
            "items": [
                {"icon": "warning", "badge": "BEFORE", "title": "旧版全量重渲", "value": "86s", "detail": "改一秒也波及下游全部切片。"},
                {"icon": "bolt", "badge": "AFTER", "title": "局部增量渲染", "value": "12s", "detail": "仅重渲当前修改幕，其余复用。"},
                {"icon": "shield", "badge": "HIT", "title": "全量缓存命中", "value": "0.4s", "detail": "零浏览器启动直接出片。"},
            ],
        }
        morph_scene = {
            "id": "km_01",
            "template": "keyword_morph",
            "tag": "REFRAME",
            "title": "重新理解大模型",
            "morph_prefix": "它不是在",
            "morph_from": "检索标准答案",
            "morph_to": "续写高概率词",
            "morph_suffix": "，所以会一本正经地出错。",
            "subtitle": "理解这一字之差，就懂了为什么必须核验来源。",
            "items": [{"icon": "eye", "title": "核验关键数字", "detail": "高风险结论交给原始资料交叉复核。"}],
        }
        tl_3 = {
            "duration_ms": 5000,
            "beats": [
                {"beat_index": 0, "reveal_index": 0, "local_start_ms": 200, "local_end_ms": 1700, "anim_end_ms": 900},
                {"beat_index": 1, "reveal_index": 1, "local_start_ms": 1700, "local_end_ms": 3300, "anim_end_ms": 2500},
                {"beat_index": 2, "reveal_index": 2, "local_start_ms": 3300, "local_end_ms": 4800, "anim_end_ms": 4000},
            ],
            "subtitles": [{"index": 1, "text": "单幕改动只重渲当前切片。", "local_start_ms": 1700, "local_end_ms": 4600}],
        }
        tl_1 = {
            "duration_ms": 4000,
            "beats": [{"beat_index": 0, "reveal_index": 0, "local_start_ms": 200, "local_end_ms": 3800, "anim_end_ms": 800}],
            "subtitles": [{"index": 1, "text": "关键在理解这一个动作。", "local_start_ms": 200, "local_end_ms": 3600}],
        }

        with sync_playwright() as pw:
            browser = _launch_browser(pw)
            page = browser.new_page(viewport={"width": 1080, "height": 1920}, device_scale_factor=1)
            errors = []
            page.on("pageerror", lambda err: errors.append(str(err)))
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            page.goto((ROOT / "stage/index.html").as_uri(), wait_until="load")
            try:
                for theme, aspect, w, h in [
                    ("editorial-paper", "9:16", 1080, 1920),
                    ("blueprint-tech", "16:9", 1920, 1080),
                ]:
                    page.set_viewport_size({"width": w, "height": h})
                    page.evaluate(
                        "cfg => __setupStage(cfg)",
                        {"width": w, "height": h, "aspect_ratio": aspect, "theme": theme, "burn_subtitles": True, "total_scenes": 4},
                    )

                    # metric_chart bar animation progression + SVG icons
                    page.evaluate("a => __loadScene(a.scene, a.tl, 1)", {"scene": chart_scene, "tl": tl_3})
                    self.assertEqual(page.locator("#scene-canvas svg.stage-svg-icon").count(), 3)
                    page.evaluate("__seek(500)")
                    mid_w = page.evaluate("() => parseFloat(document.querySelectorAll('.chart-fill')[0].style.width)")
                    self.assertGreater(mid_w, 0.0)
                    self.assertLess(mid_w, 86.0)
                    page.evaluate("__seek(4600)")
                    end_w0 = page.evaluate("() => parseFloat(document.querySelectorAll('.chart-fill')[0].style.width)")
                    end_w1 = page.evaluate("() => parseFloat(document.querySelectorAll('.chart-fill')[1].style.width)")
                    self.assertAlmostEqual(end_w0, 86.0, delta=0.5)
                    self.assertAlmostEqual(end_w1, 12.0, delta=0.5)
                    audit = page.evaluate("() => window.__auditLayout()")
                    self.assertTrue(audit["ok"], audit)
                    self.assertEqual(audit["coverage"], {"expected": 3, "visible": 3, "hidden_indices": [], "ok": True})

                    # metric_chart with 1 beat on 3 items -> coverage fails
                    page.evaluate("a => __loadScene(a.scene, a.tl, 1)", {"scene": chart_scene, "tl": tl_1})
                    page.evaluate("__seek(1000)")
                    bad = page.evaluate("() => window.__auditLayout()")
                    self.assertFalse(bad["ok"], bad)
                    self.assertEqual(bad["coverage"]["hidden_indices"], [1, 2])

                    # keyword_morph 2-beat progression
                    page.evaluate("a => __loadScene(a.scene, a.tl, 2)", {"scene": morph_scene, "tl": tl_3})
                    page.evaluate("__seek(800)")
                    pre = page.evaluate("""() => ({
                        mp: parseFloat(document.querySelector('.morph-statement').style.getPropertyValue('--morph-progress')),
                        strike: parseFloat(document.querySelector('.morph-strike').style.width),
                        toOp: parseFloat(document.querySelector('.morph-to').style.opacity),
                    })""")
                    self.assertEqual(pre["mp"], 0.0)
                    self.assertEqual(pre["strike"], 0.0)
                    self.assertEqual(pre["toOp"], 0.0)

                    page.evaluate("__seek(4600)")
                    post = page.evaluate("""() => ({
                        mp: parseFloat(document.querySelector('.morph-statement').style.getPropertyValue('--morph-progress')),
                        strike: parseFloat(document.querySelector('.morph-strike').style.width),
                        toOp: parseFloat(document.querySelector('.morph-to').style.opacity),
                    })""")
                    self.assertAlmostEqual(post["mp"], 1.0, places=3)
                    self.assertAlmostEqual(post["strike"], 100.0, places=1)
                    self.assertAlmostEqual(post["toOp"], 1.0, places=3)
                    morph_audit = page.evaluate("() => window.__auditLayout()")
                    self.assertTrue(morph_audit["ok"], morph_audit)

                # keyword_morph 1-beat automatic mid-scene morph + unknown icon ignored + XSS safety
                xss_morph = {
                    "id": "km_xss",
                    "template": "keyword_morph",
                    "morph_prefix": "<img src=x onerror=window.__km_xss=1>",
                    "morph_from": "<b>旧词</b>",
                    "morph_to": "<script>window.__km_xss=2</script>",
                    "morph_suffix": "结束。",
                }
                page.evaluate("a => __loadScene(a.scene, a.tl, 0)", {"scene": xss_morph, "tl": tl_1})
                page.evaluate("__seek(3200)")
                self.assertIsNone(page.evaluate("() => window.__km_xss"))
                self.assertEqual(page.locator("#scene-canvas img, #scene-canvas script").count(), 0)
                self.assertIn("<script>window.__km_xss=2</script>", page.locator(".morph-to").inner_text())
                mp_one = page.evaluate("() => parseFloat(document.querySelector('.morph-statement').style.getPropertyValue('--morph-progress'))")
                self.assertAlmostEqual(mp_one, 1.0, places=3)

                unknown_icon_bullets = {
                    "id": "ic_test",
                    "template": "bullets",
                    "title": "图标测试",
                    "items": [
                        {"icon": "brain", "title": "已知图标"},
                        {"icon": "does_not_exist<svg>", "title": "未知图标静默忽略"},
                    ],
                }
                page.evaluate("a => __loadScene(a.scene, a.tl, 0)", {"scene": unknown_icon_bullets, "tl": tl_3})
                self.assertEqual(page.locator("#scene-canvas svg.stage-svg-icon").count(), 1)
                self.assertTrue(page.evaluate("() => window.__auditLayout().ok"))

                self.assertEqual(errors, [])
            finally:
                browser.close()

    def test_export_knowledge_cards_3x4_cover_and_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "card-proj"
            pdir.mkdir(parents=True)
            script = VideoScript.model_validate(
                {
                    "meta": {
                        "title": "大模型幻觉三分钟",
                        "aspect_ratio": "9:16",
                        "fps": 30,
                        "theme": "editorial-paper",
                    },
                    "scenes": [
                        {
                            "id": "s01",
                            "template": "hero",
                            "icon": "brain",
                            "tag": "NO.01 · 纸上科普",
                            "title": "大模型为何会**一本正经**地胡说？",
                            "subtitle": "它不是在撒谎，而是在做**概率续写**。",
                            "beats": [{"id": "b1", "lines": [{"text": "今天三分钟看懂幻觉。"}]}],
                        },
                        {
                            "id": "s02",
                            "template": "metric_chart",
                            "section_title": "实测数据",
                            "title": "改一秒的耗时落差",
                            "items": [
                                {"icon": "warning", "title": "全量重渲", "value": "86s"},
                                {"icon": "bolt", "title": "增量缓存", "value": "12s"},
                            ],
                            "beats": [
                                {"id": "b1", "reveal_index": 0, "lines": [{"text": "旧版耗时八十六秒。"}]},
                                {"id": "b2", "reveal_index": 1, "lines": [{"text": "新版仅需十二秒。"}]},
                            ],
                        },
                    ],
                }
            )
            save_script(script, pdir / "script.yaml")

            with self.assertRaises(ValueError):
                export_knowledge_cards(pdir, ROOT / "stage", aspect="4:3")

            res = export_knowledge_cards(pdir, ROOT / "stage", aspect="3:4")
            self.assertEqual(res["aspect"], "3:4")
            self.assertEqual((res["width"], res["height"]), (1080, 1440))
            self.assertEqual(res["count"], 2)
            self.assertEqual(res["cover_path"], "output/cover.png")
            self.assertEqual(res["zip_path"], "output/cards_pack.zip")

            for rel in (*res["cards"], res["cover_path"]):
                img_path = pdir / rel
                self.assertTrue(img_path.is_file(), img_path)
                with Image.open(img_path) as im:
                    self.assertEqual(im.size, (1080, 1440))

            zip_path = pdir / res["zip_path"]
            self.assertTrue(zip_path.is_file())
            with zipfile.ZipFile(zip_path, "r") as zf:
                names = set(zf.namelist())
                self.assertEqual(names, {"cover.png", "cards/card_01.png", "cards/card_02.png"})


if __name__ == "__main__":
    unittest.main()
