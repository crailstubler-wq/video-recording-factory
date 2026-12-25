import unittest
from pathlib import Path

from playwright.sync_api import sync_playwright

from factory.schema import EvidenceRef, VideoScript

ROOT = Path(__file__).resolve().parent.parent
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def _launch_browser(playwright):
    options = {"headless": True, "args": ["--allow-file-access-from-files"]}
    if CHROME.exists():
        options["executable_path"] = str(CHROME)
    return playwright.chromium.launch(**options)


class TestM21ExplanatoryStage(unittest.TestCase):
    def test_schema_templates_theme_and_evidence(self):
        script = VideoScript.model_validate(
            {
                "meta": {
                    "title": "系统演进与因果分析",
                    "aspect_ratio": "16:9",
                    "fps": 30,
                    "theme": "blueprint-tech",
                },
                "scenes": [
                    {
                        "id": "s01_tl",
                        "template": "timeline",
                        "title": "架构演进时间轴",
                        "items": [
                            {"value": "2023", "title": "单体脚本", "detail": "人工串联渲染"},
                            {"value": "2024", "title": "流水线化", "detail": "采样级时间轴对齐"},
                            {"value": "2025", "title": "增量缓存", "detail": "单幕改动零波及"},
                        ],
                        "evidence": [
                            {
                                "source": "inputs/report.md",
                                "section": "演进路线",
                                "page": 3,
                                "excerpt": "2024 年完成 24kHz 采样级对齐。",
                            }
                        ],
                        "beats": [
                            {"id": "b1", "reveal_index": 0, "lines": [{"text": "2023 年还是人工脚本。"}]},
                            {"id": "b2", "reveal_index": 1, "lines": [{"text": "2024 年实现采样对齐。"}]},
                            {"id": "b3", "reveal_index": 2, "lines": [{"text": "2025 年引入增量缓存。"}]},
                        ],
                    },
                    {
                        "id": "s02_cc",
                        "template": "cause_chain",
                        "title": "延迟抖动因果链",
                        "items": [
                            {"badge": "原因", "title": "全局时间戳入哈希", "detail": "上游微调波及全片"},
                            {"badge": "机制", "title": "下游切片全部失效", "detail": "重复启动无头浏览器"},
                            {"badge": "结果", "title": "耗时放大十倍以上", "detail": "单幕修改等待数分钟"},
                        ],
                        "beats": [
                            {"id": "b1", "reveal_index": 0, "lines": [{"text": "全局时间戳混进了缓存键。"}]},
                            {"id": "b2", "reveal_index": 1, "lines": [{"text": "导致下游切片全部失效。"}]},
                            {"id": "b3", "reveal_index": 2, "lines": [{"text": "最终耗时放大十倍以上。"}]},
                        ],
                    },
                ],
            }
        )
        self.assertEqual(script.meta.theme, "blueprint-tech")
        self.assertEqual(script.scenes[0].template, "timeline")
        self.assertEqual(script.scenes[1].template, "cause_chain")
        self.assertEqual(len(script.scenes[0].evidence), 1)
        self.assertIsInstance(script.scenes[0].evidence[0], EvidenceRef)
        self.assertEqual(script.scenes[0].evidence[0].page, 3)
        self.assertEqual(script.scenes[1].evidence, [])

        with self.assertRaises(ValueError):
            EvidenceRef.model_validate({"section": "missing source"})

    def test_timeline_cause_chain_blueprint_and_editorial_arrows(self):
        tl_scene = {
            "id": "tl_demo",
            "template": "timeline",
            "section_title": "演进脉络",
            "title": "三年完成**关键跃迁**",
            "items": [
                {"value": "2023", "title": "手工作坊", "detail": "依赖 **<script>alert(1)</script>** 人工剪辑"},
                {"value": "2024", "title": "采样同步", "detail": "建立 24kHz 音频驱动时间轴"},
                {"value": "2025", "title": "增量引擎", "detail": "改一幕仅重渲[[当前切片]]"},
            ],
        }
        cc_scene = {
            "id": "cc_demo",
            "template": "cause_chain",
            "section_title": "因果拆解",
            "title": "为什么改一秒会**牵动全片**？",
            "items": [
                {"badge": "原因", "title": "全局偏移写入哈希", "detail": "前幕时长改动改变后幕时间戳"},
                {"badge": "机制", "title": "缓存键连锁失效", "detail": "下游未修改场景被迫重新渲染"},
                {"badge": "结果", "title": "构建耗时成倍放大", "detail": "局部小改演变成全量重渲"},
            ],
        }
        flow_scene = {
            "id": "flow_arrow",
            "template": "flow",
            "section_title": "底层机制",
            "title": "三步看懂**概率接龙**",
            "items": [
                {"title": "压缩语言规律", "detail": "学统计模式，不是精确数据库。"},
                {"title": "逐词挑最像的", "detail": "每步只预测概率最高的下一词。"},
                {"title": "顺滑补全空白", "detail": "缺校验时会顺着语境把坑填圆。"},
            ],
        }
        one_beat_tl = {
            "duration_ms": 3000,
            "beats": [{"beat_index": 0, "reveal_index": 0, "local_start_ms": 100, "local_end_ms": 2800, "anim_end_ms": 400}],
            "subtitles": [{"index": 1, "text": "仅展示第一项。", "local_start_ms": 100, "local_end_ms": 2600}],
        }
        three_beat_tl = {
            "duration_ms": 4500,
            "beats": [
                {"beat_index": i, "reveal_index": i, "local_start_ms": 150 + i * 1300, "local_end_ms": 1400 + i * 1300, "anim_end_ms": 500 + i * 1300}
                for i in range(3)
            ],
            "subtitles": [{"index": 1, "text": "因果链逐级清晰传导。", "local_start_ms": 150, "local_end_ms": 4000}],
        }

        with sync_playwright() as pw:
            browser = _launch_browser(pw)
            page = browser.new_page(viewport={"width": 1080, "height": 1920}, device_scale_factor=1)
            errors = []
            page.on("pageerror", lambda err: errors.append(str(err)))
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            page.goto((ROOT / "stage/index.html").as_uri(), wait_until="load")
            try:
                # 1. editorial-paper 9:16: flow arrow centering + timeline & cause_chain coverage & XSS safety
                page.evaluate(
                    "cfg => __setupStage(cfg)",
                    {"width": 1080, "height": 1920, "aspect_ratio": "9:16", "theme": "editorial-paper", "burn_subtitles": True, "total_scenes": 4},
                )
                page.evaluate("a => __loadScene(a.scene, a.tl, 1)", {"scene": flow_scene, "tl": three_beat_tl})
                page.evaluate("__seek(3600)")
                arrow_geom = page.evaluate("""() => {
                    const node = document.querySelectorAll('.flow-node')[1];
                    const nRect = node.getBoundingClientRect();
                    const before = getComputedStyle(node, '::before');
                    const leftVal = parseFloat(before.left);
                    return { leftVal, halfWidth: nRect.width / 2, content: before.content };
                }""")
                self.assertIn("↓", arrow_geom["content"])
                self.assertAlmostEqual(arrow_geom["leftVal"], arrow_geom["halfWidth"], delta=4.0)

                for sc in (tl_scene, cc_scene):
                    # 1 beat on 3 items -> coverage MUST fail
                    page.evaluate("a => __loadScene(a.scene, a.tl, 0)", {"scene": sc, "tl": one_beat_tl})
                    page.evaluate("__seek(1000)")
                    bad = page.evaluate("() => window.__auditLayout()")
                    self.assertFalse(bad["ok"], bad)
                    self.assertEqual(bad["coverage"], {"expected": 3, "visible": 1, "hidden_indices": [1, 2], "ok": False})

                    # 3 beats on 3 items -> ok + full coverage + caption above floor
                    page.evaluate("a => __loadScene(a.scene, a.tl, 0)", {"scene": sc, "tl": three_beat_tl})
                    page.evaluate("__seek(3600)")
                    good = page.evaluate("() => window.__auditLayout()")
                    self.assertTrue(good["ok"], f"{sc['template']}: {good}")
                    self.assertTrue(good["coverage"]["ok"], good)
                    self.assertFalse(good["caption_metrics"]["below_floor"], good)

                # Verify editorial highlights & XSS safety on timeline
                page.evaluate("a => __loadScene(a.scene, a.tl, 0)", {"scene": tl_scene, "tl": three_beat_tl})
                marks = page.locator(".ed-accent").all_inner_texts()
                self.assertEqual(marks, ["关键跃迁", "<script>alert(1)</script>", "当前切片"])
                self.assertEqual(page.locator("#scene-canvas script").count(), 0)

                # 2. blueprint-tech 16:9 & 9:16 visual identity + templates
                for aspect, w, h in [("16:9", 1920, 1080), ("9:16", 1080, 1920)]:
                    page.set_viewport_size({"width": w, "height": h})
                    page.evaluate(
                        "cfg => __setupStage(cfg)",
                        {"width": w, "height": h, "aspect_ratio": aspect, "theme": "blueprint-tech", "burn_subtitles": True, "total_scenes": 3},
                    )
                    for sc in (tl_scene, cc_scene):
                        page.evaluate("a => __loadScene(a.scene, a.tl, 1)", {"scene": sc, "tl": three_beat_tl})
                        page.evaluate("__seek(3600)")
                        audit = page.evaluate("() => window.__auditLayout()")
                        self.assertTrue(audit["ok"], f"blueprint {aspect}/{sc['template']}: {audit}")
                        self.assertTrue(audit["coverage"]["ok"], audit)
                        self.assertFalse(audit["caption_metrics"]["below_floor"], audit)
                        self.assertEqual(page.locator(".ed-accent").count(), 0)

                    bp_style = page.evaluate("""() => {
                        const orb = getComputedStyle(document.querySelector('.bg-orb'));
                        const grid = getComputedStyle(document.querySelector('.bg-grid'));
                        const body = getComputedStyle(document.body);
                        const node = getComputedStyle(document.querySelector('.cause-node'));
                        return { orb: orb.display, gridImg: grid.backgroundImage, bg: body.backgroundColor, radius: node.borderRadius };
                    }""")
                    self.assertEqual(bp_style["orb"], "none")
                    self.assertIn("linear-gradient", bp_style["gridImg"])
                    self.assertEqual(bp_style["bg"], "rgb(8, 23, 42)")
                    self.assertEqual(bp_style["radius"], "2px")

                # Verify compact horizontal timeline in 16:9 has 4 columns cleanly
                page.set_viewport_size({"width": 1920, "height": 1080})
                page.evaluate(
                    "cfg => __setupStage(cfg)",
                    {"width": 1920, "height": 1080, "aspect_ratio": "16:9", "theme": "blueprint-tech", "burn_subtitles": True, "total_scenes": 2},
                )
                page.evaluate("a => __loadScene(a.scene, a.tl, 0)", {"scene": tl_scene, "tl": three_beat_tl})
                page.evaluate("__seek(3600)")
                self.assertTrue(page.locator(".timeline-track.is-compact").is_visible())
                self.assertTrue(page.evaluate("() => window.__auditLayout().ok"))

                self.assertEqual(errors, [])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
