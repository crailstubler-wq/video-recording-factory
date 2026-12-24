import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright

from factory.schema import VideoScript
from factory.skill_registry import get_skill, list_skills

ROOT = Path(__file__).resolve().parent.parent
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def _launch_browser(playwright):
    options = {"headless": True, "args": ["--allow-file-access-from-files"]}
    if CHROME.exists():
        options["executable_path"] = str(CHROME)
    return playwright.chromium.launch(**options)


class TestEditorialStageAndAudit(unittest.TestCase):
    def test_editorial_schema_and_skill_registry(self):
        script = VideoScript.model_validate(
            {
                "meta": {
                    "title": "为什么大模型会胡说八道",
                    "aspect_ratio": "9:16",
                    "fps": 30,
                    "theme": "editorial-paper",
                },
                "scenes": [
                    {
                        "id": "s01",
                        "template": "hero",
                        "title": "为什么大模型会**一本正经**地胡说八道？",
                        "beats": [{"id": "b01", "lines": [{"text": "今天三分钟讲清楚幻觉机制。"}]}],
                    }
                ],
            }
        )
        self.assertEqual(script.meta.theme, "editorial-paper")
        self.assertEqual(script.meta.dimensions, (1080, 1920))

        skills = list_skills(ROOT)
        self.assertIn("editorial-science", [s["id"] for s in skills])
        sk = get_skill(ROOT, "editorial-science")
        self.assertIsNotNone(sk)
        self.assertEqual(sk["version"], "1.0.0")
        self.assertEqual(sk["constraints"]["source_visual"], "generated_from_templates")
        self.assertEqual(sk["constraints"]["narration"], "creative_with_evidence")
        self.assertIn("content_coverage", sk["quality_gates"])
        self.assertIn("full_decode", sk["quality_gates"])
        self.assertTrue(sk["has_guide"])
        self.assertIn("editorial-paper", sk["guide_markdown"])

    def test_coverage_caption_floor_occlusion_and_editorial_theme(self):
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
            blank_margin_slide = Path(tmp) / "blank_bottom.png"
            img_blank = Image.new("RGB", (1600, 900), (252, 250, 245))
            draw = ImageDraw.Draw(img_blank)
            draw.rectangle([120, 100, 1480, 480], fill=(40, 80, 140))
            img_blank.save(blank_margin_slide)

            busy_bottom_slide = Path(tmp) / "busy_bottom.png"
            img_busy = Image.new("RGB", (1600, 900), (252, 250, 245))
            draw_b = ImageDraw.Draw(img_busy)
            for x in range(0, 1600, 40):
                color = (30, 30, 30) if (x // 40) % 2 == 0 else (210, 80, 60)
                draw_b.rectangle([x, 760, x + 36, 895], fill=color)
            img_busy.save(busy_bottom_slide)

            browser = _launch_browser(pw)
            page = browser.new_page(viewport={"width": 1080, "height": 1920}, device_scale_factor=1)
            errors = []
            page.on("pageerror", lambda err: errors.append(str(err)))
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            page.goto((ROOT / "stage/index.html").as_uri(), wait_until="load")
            try:
                # 1. Content coverage audit: 6 bullets with only 1 beat MUST fail with hidden_indices [1..5]
                page.evaluate(
                    "cfg => __setupStage(cfg)",
                    {"width": 1080, "height": 1920, "aspect_ratio": "9:16", "theme": "editorial-paper", "burn_subtitles": True, "total_scenes": 5},
                )
                six_bullets = {
                    "id": "cov_fail",
                    "template": "bullets",
                    "title": "六个要点",
                    "items": [{"title": f"要点 {i}", "detail": "说明文字"} for i in range(1, 7)],
                }
                one_beat_tl = {
                    "duration_ms": 3000,
                    "beats": [{"beat_index": 0, "reveal_index": 0, "local_start_ms": 100, "local_end_ms": 2800, "anim_end_ms": 400}],
                    "subtitles": [{"index": 1, "text": "只讲第一点。", "local_start_ms": 100, "local_end_ms": 2600}],
                }
                page.evaluate("a => __loadScene(a.scene, a.tl, 0)", {"scene": six_bullets, "tl": one_beat_tl})
                page.evaluate("__seek(1000)")
                audit_cov_fail = page.evaluate("() => window.__auditLayout()")
                self.assertFalse(audit_cov_fail["ok"], audit_cov_fail)
                self.assertEqual(
                    audit_cov_fail["coverage"],
                    {"expected": 6, "visible": 1, "hidden_indices": [1, 2, 3, 4, 5], "ok": False},
                )
                self.assertTrue(any("内容覆盖不全" in msg for msg in audit_cov_fail["issues"]), audit_cov_fail)

                # Same 6 bullets with 6 beats MUST pass deterministically even when audited at early frame
                six_beat_tl = {
                    "duration_ms": 6000,
                    "beats": [
                        {"beat_index": i, "reveal_index": i, "local_start_ms": 100 + i * 900, "local_end_ms": 900 + i * 900, "anim_end_ms": 400 + i * 900}
                        for i in range(6)
                    ],
                    "subtitles": [{"index": 1, "text": "逐条展开六点。", "local_start_ms": 100, "local_end_ms": 2600}],
                }
                page.evaluate("a => __loadScene(a.scene, a.tl, 0)", {"scene": six_bullets, "tl": six_beat_tl})
                page.evaluate("__seek(250)")
                audit_cov_ok = page.evaluate("() => window.__auditLayout()")
                self.assertTrue(audit_cov_ok["ok"], audit_cov_ok)
                self.assertEqual(
                    audit_cov_ok["coverage"],
                    {"expected": 6, "visible": 6, "hidden_indices": [], "ok": True},
                )

                # 2. Caption floor telemetry (9:16 floor = 24px, 16:9 floor = 20px)
                self.assertEqual(audit_cov_ok["caption_metrics"]["floor_px"], 24)
                self.assertGreaterEqual(audit_cov_ok["caption_metrics"]["min_caption_px"], 24)
                self.assertFalse(audit_cov_ok["caption_metrics"]["below_floor"])
                self.assertEqual(audit_cov_ok["caption_warnings"], [])

                long_sub_916 = "这是一段故意拉得非常非常长的竖屏字幕文本，" * 7
                long_sub_tl = {
                    "duration_ms": 3000,
                    "beats": [{"beat_index": 0, "reveal_index": 0, "local_start_ms": 100, "local_end_ms": 2800, "anim_end_ms": 400}],
                    "subtitles": [{"index": 1, "text": long_sub_916, "local_start_ms": 100, "local_end_ms": 2600}],
                }
                hero_scene = {
                    "id": "hero_cap",
                    "template": "hero",
                    "tag": "SCIENCE BRIEF",
                    "title": "为什么大模型会**一本正经**地[[胡说八道]]？",
                    "subtitle": "安全测试 **<img src=x onerror=window.__xss=1>**",
                }
                page.evaluate("a => __loadScene(a.scene, a.tl, 0)", {"scene": hero_scene, "tl": long_sub_tl})
                page.evaluate("__seek(800)")
                audit_cap_warn = page.evaluate("() => window.__auditLayout()")
                self.assertTrue(audit_cap_warn["ok"], audit_cap_warn)
                self.assertEqual(audit_cap_warn["coverage"]["expected"], 0)
                self.assertTrue(audit_cap_warn["caption_metrics"]["below_floor"], audit_cap_warn)
                self.assertLess(audit_cap_warn["caption_metrics"]["min_caption_px"], 24)
                self.assertTrue(any("低于推荐可读下限 24px" in w for w in audit_cap_warn["caption_warnings"]))

                # Verify safe highlight markup & zero XSS
                marks = page.locator(".ed-accent").all_inner_texts()
                self.assertEqual(marks, ["一本正经", "胡说八道", "<img src=x onerror=window.__xss=1>"])
                self.assertIsNone(page.evaluate("() => window.__xss"))
                self.assertEqual(page.locator("#scene-canvas img").count(), 0)

                # Verify visual identity of editorial-paper
                style_info = page.evaluate("""() => {
                    const grid = getComputedStyle(document.querySelector('.bg-grid'));
                    const orb = getComputedStyle(document.querySelector('.bg-orb'));
                    const title = getComputedStyle(document.querySelector('.hero-title'));
                    const body = getComputedStyle(document.body);
                    return { gridDisplay: grid.display, orbDisplay: orb.display, fontFamily: title.fontFamily, bg: body.backgroundColor };
                }""")
                self.assertEqual(style_info["gridDisplay"], "none")
                self.assertEqual(style_info["orbDisplay"], "none")
                self.assertIn("Songti", style_info["fontFamily"])
                self.assertEqual(style_info["bg"], "rgb(244, 239, 230)")

                # Reloading a clean short-subtitle scene MUST reset min_caption_px telemetry
                page.evaluate("a => __loadScene(a.scene, a.tl, 0)", {"scene": hero_scene, "tl": one_beat_tl})
                page.evaluate("__seek(800)")
                audit_reset = page.evaluate("() => window.__auditLayout()")
                self.assertFalse(audit_reset["caption_metrics"]["below_floor"], audit_reset)
                self.assertGreaterEqual(audit_reset["caption_metrics"]["min_caption_px"], 30)

                # Verify non-editorial theme leaves **...** literal with zero .ed-accent spans
                page.evaluate(
                    "cfg => __setupStage(cfg)",
                    {"width": 1080, "height": 1920, "aspect_ratio": "9:16", "theme": "tech-dark", "burn_subtitles": True},
                )
                page.evaluate("a => __loadScene(a.scene, a.tl, 0)", {"scene": hero_scene, "tl": one_beat_tl})
                self.assertEqual(page.locator(".ed-accent").count(), 0)
                self.assertIn("**一本正经**", page.locator(".hero-title").inner_text())

                # 3. framing="full" PPT subtitle occlusion check (16:9)
                page.set_viewport_size({"width": 1920, "height": 1080})
                page.evaluate(
                    "cfg => __setupStage(cfg)",
                    {"width": 1920, "height": 1080, "aspect_ratio": "16:9", "theme": "tech-dark", "burn_subtitles": True},
                )

                # Case A: spotlight directly overlaps subtitle band -> ok: false + issue
                deck_spot_hit = {
                    "id": "deck_spot_hit",
                    "template": "slide_deck",
                    "slide_image": blank_margin_slide.as_uri(),
                    "framing": "full",
                }
                spot_hit_tl = {
                    "duration_ms": 3000,
                    "beats": [{"beat_index": 0, "spotlight": {"x": 20, "y": 80, "w": 50, "h": 18}, "local_start_ms": 100, "local_end_ms": 2800, "anim_end_ms": 400}],
                    "subtitles": [{"index": 1, "text": "高亮框撞到字幕区。", "local_start_ms": 100, "local_end_ms": 2600}],
                }
                page.evaluate("a => __loadScene(a.scene, a.tl, 0)", {"scene": deck_spot_hit, "tl": spot_hit_tl})
                page.evaluate("() => Promise.all([...document.images].map(i => i.decode()))")
                page.evaluate("__seek(1000)")
                audit_spot = page.evaluate("() => window.__auditLayout()")
                self.assertEqual(audit_spot["framing_mode"], "full")
                self.assertFalse(audit_spot["ok"], audit_spot)
                self.assertTrue(audit_spot["subtitle_overlap"])
                self.assertEqual(audit_spot["caption_metrics"]["floor_px"], 20)
                self.assertTrue(any("高亮框与底部字幕区重叠" in msg for msg in audit_spot["issues"]), audit_spot)

                # Case B: safe top spotlight on slide with blank white bottom margin -> zero false positive!
                spot_safe_tl = {
                    "duration_ms": 3000,
                    "beats": [{"beat_index": 0, "spotlight": {"x": 10, "y": 12, "w": 60, "h": 35}, "local_start_ms": 100, "local_end_ms": 2800, "anim_end_ms": 400}],
                    "subtitles": [{"index": 1, "text": "底部为空白页边距。", "local_start_ms": 100, "local_end_ms": 2600}],
                }
                page.evaluate("a => __loadScene(a.scene, a.tl, 0)", {"scene": deck_spot_hit, "tl": spot_safe_tl})
                page.evaluate("() => Promise.all([...document.images].map(i => i.decode()))")
                page.evaluate("__seek(1000)")
                audit_blank = page.evaluate("() => window.__auditLayout()")
                self.assertTrue(audit_blank["ok"], audit_blank)
                self.assertFalse(audit_blank["subtitle_overlap"])
                self.assertEqual(audit_blank["caption_warnings"], [])

                # Case C: busy textured bottom region in full mode -> non-fatal caption warning
                deck_busy = {
                    "id": "deck_busy",
                    "template": "slide_deck",
                    "slide_image": busy_bottom_slide.as_uri(),
                    "framing": "full",
                }
                page.evaluate("a => __loadScene(a.scene, a.tl, 0)", {"scene": deck_busy, "tl": spot_safe_tl})
                page.evaluate("() => Promise.all([...document.images].map(i => i.decode()))")
                page.evaluate("__seek(1000)")
                audit_busy = page.evaluate("() => window.__auditLayout()")
                self.assertTrue(audit_busy["ok"], audit_busy)
                self.assertTrue(any('framing="full"' in w for w in audit_busy["caption_warnings"]), audit_busy)

                # Case D: All core editorial templates render with ok=true in both 9:16 and 16:9
                ed_scenes = [
                    {"id": "e1", "template": "hero", "tag": "NO.01 · AI 科普", "title": "为什么大模型会**一本正经**地胡说？", "subtitle": "它不是在撒谎，而是在做**概率续写**。"},
                    {"id": "e2", "template": "bullets", "section_title": "典型现象", "title": "你一定见过这些瞬间", "items": [{"badge": "01", "title": "编造论文引用", "detail": "作者、期刊、年份齐全，却查无此文。"}, {"badge": "02", "title": "算错简单数字", "detail": "语气坚定，推理看起来天衣无缝。"}]},
                    {"id": "e3", "template": "flow", "section_title": "底层机制", "title": "三步看懂[[概率幻觉]]", "items": [{"title": "压缩规律", "detail": "学的是统计模式，不是知识库。"}, {"title": "逐字接龙", "detail": "每一步只挑最像的下一个词。"}, {"title": "顺滑补全", "detail": "没有外部校验时，会编完合理细节。"}]},
                    {"id": "e4", "template": "comparison", "section_title": "误区对照", "title": "直觉 vs 真实机制", "left_title": "常见误解", "right_title": "实际情况", "rows": [{"dimension": "本质", "left": "在数据库里查答案", "right": "按概率预测下一词"}, {"dimension": "风险", "left": "答不上来会闭嘴", "right": "越顺口越容易编造"}]},
                    {"id": "e5", "template": "quote_code", "section_title": "核心判断", "quote": "大模型擅长的不是记住事实，而是写得**像真的一样**。", "author": "机制小结"},
                    {"id": "e6", "template": "summary", "section_title": "三条防线", "title": "这样用才靠谱", "items": [{"value": "01", "title": "让它给来源", "detail": "关键结论必须可追溯。"}, {"value": "02", "title": "先检索再回答", "detail": "用资料约束生成边界。"}, {"value": "03", "title": "数字交叉核验", "detail": "高风险事实独立复核。"}]},
                ]
                for aspect, w, h in [("9:16", 1080, 1920), ("16:9", 1920, 1080)]:
                    page.set_viewport_size({"width": w, "height": h})
                    page.evaluate("cfg => __setupStage(cfg)", {"width": w, "height": h, "aspect_ratio": aspect, "theme": "editorial-paper", "burn_subtitles": True, "total_scenes": len(ed_scenes)})
                    for sc in ed_scenes:
                        n_items = len(sc.get("items") or sc.get("rows") or [])
                        beats = [
                            {"beat_index": i, "reveal_index": i, "local_start_ms": 150 + i * 700, "local_end_ms": 850 + i * 700, "anim_end_ms": 450 + i * 700}
                            for i in range(max(1, n_items))
                        ]
                        tl = {
                            "duration_ms": 1000 + max(1, n_items) * 700,
                            "beats": beats,
                            "subtitles": [{"index": 1, "text": "短句字幕清晰易读。", "local_start_ms": 150, "local_end_ms": 1200}],
                        }
                        page.evaluate("a => __loadScene(a.scene, a.tl, 0)", {"scene": sc, "tl": tl})
                        page.evaluate(f"__seek({tl['duration_ms'] - 150})")
                        audit = page.evaluate("() => window.__auditLayout()")
                        self.assertTrue(audit["ok"], f"{aspect}/{sc['template']}: {audit}")
                        self.assertTrue(audit["coverage"]["ok"], audit)
                        self.assertFalse(audit["caption_metrics"]["below_floor"], audit)

                self.assertEqual(errors, [])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
