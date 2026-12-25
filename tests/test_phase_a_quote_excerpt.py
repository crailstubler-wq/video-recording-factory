import unittest
from pathlib import Path

from playwright.sync_api import sync_playwright

from factory.schema import VideoScript

ROOT = Path(__file__).resolve().parent.parent
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def _launch_browser(playwright):
    options = {"headless": True, "args": ["--allow-file-access-from-files"]}
    if CHROME.exists():
        options["executable_path"] = str(CHROME)
    return playwright.chromium.launch(**options)


class TestPhaseAQuoteExcerpt(unittest.TestCase):
    def test_schema_accepts_quote_excerpt_fields(self):
        script = VideoScript.model_validate(
            {
                "meta": {
                    "title": "原文摘录验证",
                    "aspect_ratio": "9:16",
                    "fps": 30,
                    "theme": "editorial-paper",
                },
                "scenes": [
                    {
                        "id": "s01_excerpt",
                        "template": "quote_excerpt",
                        "title": "报告原话怎么说？",
                        "quote": "在未接入外部检索的情况下，模型倾向于生成流畅但缺乏核验的陈述。只有结合来源引用与事实校验，才能显著降低误导风险。",
                        "excerpt_source": "2026 年度评估报告 · 第 12 页",
                        "excerpt_highlights": ["流畅但缺乏核验的陈述", "结合来源引用与事实校验"],
                        "beats": [
                            {"id": "b1", "reveal_index": 0, "lines": [{"text": "没有检索时，表述流畅但缺乏核验。"}]},
                            {"id": "b2", "reveal_index": 1, "lines": [{"text": "必须结合引用与校验，才能压住风险。"}]},
                        ],
                    }
                ],
            }
        )
        self.assertEqual(script.scenes[0].template, "quote_excerpt")
        self.assertEqual(len(script.scenes[0].excerpt_highlights), 2)

    def test_quote_excerpt_sweep_macro_zoom_coverage_xss_and_evidence_fallback(self):
        excerpt_scene = {
            "id": "qe_01",
            "template": "quote_excerpt",
            "section_title": "报告原话",
            "title": "关键结论**一锤定音**",
            "excerpt_source": "2026 评测白皮书 · 第 12 页",
            "quote": "在未接入外部检索的情况下，模型倾向于生成流畅但缺乏核验的陈述。只有结合来源引用与事实校验，才能显著降低高风险误导。",
            "excerpt_highlights": ["流畅但缺乏核验的陈述", "结合来源引用与事实校验"],
        }
        tl_two_beats = {
            "duration_ms": 5000,
            "beats": [
                {"beat_index": 0, "reveal_index": 0, "local_start_ms": 500, "local_end_ms": 2600, "anim_end_ms": 1700},
                {"beat_index": 1, "reveal_index": 1, "local_start_ms": 2600, "local_end_ms": 4800, "anim_end_ms": 3800},
            ],
            "subtitles": [
                {"index": 1, "text": "原话点破了流畅与准确之间的落差。", "local_start_ms": 500, "local_end_ms": 2500},
                {"index": 2, "text": "唯有引用与校验，才能压住风险。", "local_start_ms": 2600, "local_end_ms": 4700},
            ],
        }
        tl_one_beat = {
            "duration_ms": 3000,
            "beats": [
                {"beat_index": 0, "reveal_index": 0, "local_start_ms": 300, "local_end_ms": 2800, "anim_end_ms": 1200},
            ],
            "subtitles": [
                {"index": 1, "text": "只划线了第一处重点。", "local_start_ms": 300, "local_end_ms": 2600},
            ],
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
                    ("editorial-paper", "16:9", 1920, 1080),
                    ("blueprint-tech", "16:9", 1920, 1080),
                    ("blueprint-tech", "9:16", 1080, 1920),
                ]:
                    with self.subTest(theme=theme, aspect=aspect):
                        page.set_viewport_size({"width": w, "height": h})
                        page.evaluate(
                            "cfg => __setupStage(cfg)",
                            {"width": w, "height": h, "aspect_ratio": aspect, "theme": theme, "burn_subtitles": True, "total_scenes": 4},
                        )
                        page.evaluate("a => __loadScene(a.scene, a.tl, 1)", {"scene": excerpt_scene, "tl": tl_two_beats})

                        # Before beat 0: highlight 0 is 0%, text opacity stays 1
                        page.evaluate("__seek(100)")
                        s0 = page.evaluate("""() => {
                            const h0 = document.querySelector('.excerpt-hl[data-idx="0"]');
                            const card = document.querySelector('.excerpt-card');
                            return {
                                op: parseFloat(getComputedStyle(h0).opacity),
                                bgSize: h0.style.backgroundSize,
                                progress: parseFloat(h0.style.getPropertyValue('--hl-progress')),
                                transform: card.style.transform,
                            };
                        }""")
                        self.assertEqual(s0["op"], 1.0)
                        self.assertEqual(s0["progress"], 0.0)
                        self.assertTrue(s0["bgSize"].startswith("0%"), s0)

                        # Mid-animation of beat 0 (800ms in [500, 1700]): partial sweep, card zooms up
                        page.evaluate("__seek(800)")
                        s_mid = page.evaluate("""() => {
                            const h0 = document.querySelector('.excerpt-hl[data-idx="0"]');
                            const h1 = document.querySelector('.excerpt-hl[data-idx="1"]');
                            const card = document.querySelector('.excerpt-card');
                            const m = /scale\\(([0-9.]+)\\)/.exec(card.style.transform || '');
                            return {
                                op0: parseFloat(getComputedStyle(h0).opacity),
                                p0: parseFloat(h0.style.getPropertyValue('--hl-progress')),
                                p1: parseFloat(h1.style.getPropertyValue('--hl-progress')),
                                scale: m ? parseFloat(m[1]) : 1,
                            };
                        }""")
                        self.assertEqual(s_mid["op0"], 1.0)
                        self.assertGreater(s_mid["p0"], 0.0)
                        self.assertLess(s_mid["p0"], 1.0)
                        self.assertEqual(s_mid["p1"], 0.0)

                        # After beat 1 completes: both sweeps reach 100%, scale > s_mid.scale, audit ok
                        page.evaluate("__seek(4600)")
                        s_end = page.evaluate("""() => {
                            const h0 = document.querySelector('.excerpt-hl[data-idx="0"]');
                            const h1 = document.querySelector('.excerpt-hl[data-idx="1"]');
                            const card = document.querySelector('.excerpt-card');
                            const m = /scale\\(([0-9.]+)\\)/.exec(card.style.transform || '');
                            return {
                                p0: parseFloat(h0.style.getPropertyValue('--hl-progress')),
                                p1: parseFloat(h1.style.getPropertyValue('--hl-progress')),
                                scale: m ? parseFloat(m[1]) : 1,
                            };
                        }""")
                        self.assertAlmostEqual(s_end["p0"], 1.0, places=3)
                        self.assertAlmostEqual(s_end["p1"], 1.0, places=3)
                        self.assertGreater(s_end["scale"], s_mid["scale"])

                        audit = page.evaluate("() => window.__auditLayout()")
                        self.assertTrue(audit["ok"], f"{theme}/{aspect}: {audit}")
                        self.assertEqual(audit["coverage"], {"expected": 2, "visible": 2, "hidden_indices": [], "ok": True})
                        self.assertFalse(audit["caption_metrics"]["below_floor"], audit)

                # Coverage failure when 3 highlights have only 1 beat
                three_hl_scene = {
                    **excerpt_scene,
                    "excerpt_highlights": ["外部检索", "缺乏核验的陈述", "降低高风险误导"],
                }
                page.evaluate("a => __loadScene(a.scene, a.tl, 0)", {"scene": three_hl_scene, "tl": tl_one_beat})
                page.evaluate("__seek(1000)")
                bad_audit = page.evaluate("() => window.__auditLayout()")
                self.assertFalse(bad_audit["ok"], bad_audit)
                self.assertEqual(bad_audit["coverage"], {"expected": 3, "visible": 1, "hidden_indices": [1, 2], "ok": False})

                # Strict XSS safety across quote, excerpt_source, and excerpt_highlights
                xss_scene = {
                    "id": "qe_xss",
                    "template": "quote_excerpt",
                    "excerpt_source": "<img src=x onerror=window.__qe_xss=1>",
                    "quote": "原文包含 <img src=x onerror=window.__qe_xss=2> 以及安全词。",
                    "excerpt_highlights": ["<img src=x onerror=window.__qe_xss=2>"],
                }
                page.evaluate("a => __loadScene(a.scene, a.tl, 0)", {"scene": xss_scene, "tl": tl_one_beat})
                page.evaluate("__seek(1400)")
                self.assertIsNone(page.evaluate("() => window.__qe_xss"))
                self.assertEqual(page.locator("#scene-canvas img").count(), 0)
                self.assertIn("<img src=x onerror=window.__qe_xss=1>", page.locator(".excerpt-source").inner_text())
                self.assertEqual(page.locator(".excerpt-hl").inner_text(), "<img src=x onerror=window.__qe_xss=2>")

                # evidence[0] fallback when excerpt_source is empty
                ev_scene = {
                    "id": "qe_ev",
                    "template": "quote_excerpt",
                    "quote": "这里展示来自证据字段的回退来源，**重点片段**自动划线。",
                    "evidence": [{"source": "inputs/report.pdf", "section": "核心结论", "page": 12}],
                }
                page.evaluate("a => __loadScene(a.scene, a.tl, 0)", {"scene": ev_scene, "tl": tl_one_beat})
                page.evaluate("__seek(1400)")
                self.assertEqual(page.locator(".excerpt-source").inner_text(), "inputs/report.pdf · 核心结论 · 第 12 页")
                self.assertEqual(page.locator(".excerpt-hl").inner_text(), "重点片段")
                self.assertTrue(page.evaluate("() => window.__auditLayout().ok"))

                self.assertEqual(errors, [])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
