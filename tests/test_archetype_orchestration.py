import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from factory.config import FactoryConfig
from factory.director_plan import (
    VISUAL_ARCHETYPES,
    commit_director_plan,
    sanitize_director_plan,
)
from factory.motion_coder import (
    ARCHETYPE_LAYOUT_BLUEPRINTS,
    _build_motion_designer_prompt,
    build_estimated_scene_timeline,
    design_episode_code_motion,
)
from factory.schema import VideoScript, load_script, save_script
from factory.web.server import create_app

ROOT = Path(__file__).resolve().parent.parent

WAVE0_GENERIC_FLOW_CODE = """
const b0 = M.beat(0).start, b1 = M.beat(1).start;
M.headline("一根千兆线", "只用了 0.002%");
const p0 = M.clamp(M.spring(M.t - b0, "liquid"), 0, 1);
const p1 = M.clamp(M.spring(M.t - b1, "snappy"), 0, 1);
M.flowBand([
  { icon: "server", title: "心跳发送", sub: "周期状态包", badge: "01" },
  { icon: "bolt", title: "带宽占比", sub: "仅 0.002%", badge: "02", accent: M.C.accent },
  { icon: "check", title: "持续在线", sub: "无拥塞风险", badge: "03", accent: M.C.green }
], { startMs: b0, staggerMs: 200, alpha: p0 });
if (p1 > 0.02) M.callout(M.safeBottom - 46, "日常心跳远低于千兆上限", { alpha: p1 });
""".strip()

WAVE1_STAT_IMPACT_CODE = """
const b0 = M.beat(0).start, b1 = M.beat(1).start;
M.headline("一根千兆线", "只用了 0.002%");
const p0 = M.clamp(M.spring(M.t - b0, "bouncy"), 0, 1);
const p1 = M.clamp(M.spring(M.t - b1, "liquid"), 0, 1);
const heroCx = M.isWide ? M.safeLeft + (M.safeRight - M.safeLeft) * 0.28 : M.cx;
const heroCy = M.isWide ? M.cy : M.safeTop + 210;
M.heroStat(heroCx, heroCy, "0.002", "%", "日常心跳带宽占用", {
  badge: "实测峰值",
  sub: "1000 Mbps 专用直连通道",
  w: M.isWide ? 620 : 860,
  h: M.isWide ? 440 : 380,
  alpha: p0
});
if (p1 > 0.02) {
  const dx = M.isWide ? M.safeLeft + (M.safeRight - M.safeLeft) * 0.54 : M.safeLeft;
  const dy = M.isWide ? M.cy - 220 : M.cy + 80;
  const dw = M.isWide ? (M.safeRight - dx) : (M.safeRight - M.safeLeft);
  const dh = M.isWide ? 440 : 340;
  M.docCard(dx, dy, dw, dh, {
    header: "机柜物理直连实测报告",
    meta: "1~2m 无源铜缆",
    quote: "零交换机 · 零光模块 · 零拥塞可能",
    stampWord: "行业基线",
    stampMs: b1 + 180,
    summary: "把复杂留给架构，把简单留给运行",
    summaryMs: b1 + 360,
    alpha: p1
  });
}
""".strip()


class TestArchetypeOrchestration(unittest.TestCase):
    def test_sanitize_director_plan_assigns_archetypes_and_breaks_consecutive_duplicates(self):
        # 1) Missing archetypes should be smartly inferred from title/metaphor/position
        raw_missing = {
            "title": "六大原型自动推断测试",
            "scenes": [
                {
                    "id": "s01",
                    "title": "只插一根线，是偷工减料吗？",
                    "visual_metaphor": "反常识疑问大字与单根高亮红线冲击。",
                    "spoken_lines": ["很多人以为只插一根线是偷工减料。"],
                },
                {
                    "id": "s02",
                    "title": "带宽实测仅占 0.002%",
                    "visual_metaphor": "巨型数字 0.002% 配合实测数据卡片。",
                    "spoken_lines": ["实测峰值流量不到千兆口的 0.002%。"],
                },
                {
                    "id": "s03",
                    "title": "签名前篡改完整链路",
                    "visual_metaphor": "审批流程节点经管道绕过防线回流。",
                    "spoken_lines": ["攻击者在签名前篡改收款节点并绕过校验。"],
                },
                {
                    "id": "s04",
                    "title": "传统外围防护 vs 业务零信任",
                    "visual_metaphor": "左右双轨鲜明冷暖对比。",
                    "spoken_lines": ["左边只查链路，右边逐笔核验业务边界。"],
                },
                {
                    "id": "s05",
                    "title": "央行 2025 规范原文定论",
                    "visual_metaphor": "浮空政策文档卡与红底印章定论。",
                    "spoken_lines": ["权威报告与行业规范已明确基线条款。"],
                },
                {
                    "id": "s06",
                    "title": "四步落地验收闭环体系",
                    "visual_metaphor": "中心枢纽放射到四象限验收清单。",
                    "spoken_lines": ["最后用这套全景闭环体系完成上线验收。"],
                },
            ],
        }
        clean = sanitize_director_plan(raw_missing)
        archetypes = [sc["visual_archetype"] for sc in clean["scenes"]]
        self.assertEqual(
            archetypes,
            [
                "hero_statement",
                "stat_impact",
                "flow_mechanism",
                "split_contrast",
                "evidence_quote",
                "radial_summary",
            ],
        )

        # 2) Explicit consecutive duplicates MUST be auto-deduplicated with zero adjacent repeats
        raw_dups = {
            "title": "连续重复原型去重测试",
            "scenes": [
                {
                    "id": f"s0{i}",
                    "title": f"第 {i} 幕",
                    "visual_archetype": "flow_mechanism",
                    "visual_metaphor": f"第 {i} 幕动画描述",
                    "spoken_lines": [f"第 {i} 幕口播内容。"],
                }
                for i in range(1, 7)
            ],
        }
        deduped = sanitize_director_plan(raw_dups)
        deduped_archs = [sc["visual_archetype"] for sc in deduped["scenes"]]
        self.assertEqual(len(deduped_archs), 6)
        for arch in deduped_archs:
            self.assertIn(arch, VISUAL_ARCHETYPES)
        for i in range(1, len(deduped_archs)):
            self.assertNotEqual(
                deduped_archs[i - 1],
                deduped_archs[i],
                f"Adjacent scenes s0{i} and s0{i + 1} repeated archetype: {deduped_archs}",
            )

    def test_commit_director_plan_writes_visual_archetype_to_motion_variant_and_web_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(ROOT / "stage", root / "stage")
            app = create_app(root_dir=root)
            client = app.test_client()

            client.post(
                "/api/projects",
                json={
                    "slug": "arch-demo",
                    "project_type": "markdown",
                    "theme": "editorial-motion",
                    "aspect_ratio": "16:9",
                    "fps": 60,
                },
            )
            client.post(
                "/api/projects/arch-demo/save-markdown",
                json={"filename": "doc.md", "content": "# 架构\n0.002% 带宽占比与双轨对照。"},
            )
            plan_payload = {
                "title": "原型透传验证",
                "aspect_ratio": "16:9",
                "theme": "editorial-motion",
                "fps": 60,
                "scenes": [
                    {
                        "id": "s01",
                        "title": "反常识钩子",
                        "motion_tone": "light",
                        "visual_archetype": "hero_statement",
                        "visual_metaphor": "单一超大红线与强冲突主词",
                        "spoken_lines": ["很多人以为只插一根线不可靠。"],
                    },
                    {
                        "id": "s02",
                        "title": "0.002% 带宽冲击",
                        "motion_tone": "dark",
                        "visual_archetype": "stat_impact",
                        "visual_metaphor": "左侧巨型数字配合右侧实测卡",
                        "spoken_lines": ["实际占用只有千分之零点零二。"],
                    },
                    {
                        "id": "s03",
                        "title": "表象 vs 真相",
                        "motion_tone": "light",
                        "visual_archetype": "split_contrast",
                        "visual_metaphor": "左右冷暖双轨对比面板",
                        "spoken_lines": ["对比表象与真相立见高下。"],
                    },
                ],
            }
            r = client.post(
                "/api/projects/arch-demo/director-plan/commit",
                json={
                    "plan": plan_payload,
                    "synthesize_audio": False,
                    "generate_code": False,
                    "async": False,
                },
            )
            self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
            scenes = r.get_json()["project"]["script"]["scenes"]
            self.assertEqual(
                [sc["motion_variant"] for sc in scenes],
                ["hero_statement", "stat_impact", "split_contrast"],
            )

            # Direct helper also writes motion_variant cleanly
            pdir = root / "projects" / "arch-demo"
            script = load_script(pdir / "script.yaml")
            self.assertEqual(script.scenes[0].motion_variant, "hero_statement")
            self.assertEqual(script.scenes[1].motion_variant, "stat_impact")
            self.assertEqual(script.scenes[2].motion_variant, "split_contrast")

    def test_build_motion_designer_prompt_injects_distinct_archetype_blueprints(self):
        self.assertEqual(set(ARCHETYPE_LAYOUT_BLUEPRINTS.keys()), set(VISUAL_ARCHETYPES))
        expectations = {
            "hero_statement": ("严禁使用 M.flowBand", ">= 48px"),
            "stat_impact": ("M.heroStat", "M.docCard"),
            "flow_mechanism": ("M.flowBand", "M.pipe"),
            "split_contrast": ("M.splitStage", "M.C.slate"),
            "evidence_quote": ("M.docCard", "M.strikethrough"),
            "radial_summary": ("严禁使用 M.flowBand", "M.ring"),
        }
        prompts = {}
        for arch, (must_a, must_b) in expectations.items():
            sc = VideoScript.model_validate(
                {
                    "meta": {"title": "原型指令测试", "aspect_ratio": "16:9", "fps": 60, "theme": "editorial-motion"},
                    "scenes": [
                        {
                            "id": "s01",
                            "template": "motion_metaphor",
                            "title": f"测试幕：{arch}",
                            "motion_tone": "dark",
                            "motion_variant": arch,
                            "motion_concept": "测试视觉隐喻",
                            "beats": [{"id": "b01", "lines": [{"text": "测试口播短句。"}]}],
                        }
                    ],
                }
            ).scenes[0]
            tl = build_estimated_scene_timeline(sc, fps=60)
            prompt = _build_motion_designer_prompt(
                sc,
                tl,
                aspect_ratio="16:9",
                theme="editorial-motion",
                concept_hint=sc.motion_concept,
            )
            prompts[arch] = prompt
            self.assertIn(f"构图原型：{arch}", prompt)
            self.assertIn(must_a, prompt, f"{arch} prompt missing {must_a}")
            self.assertIn(must_b, prompt, f"{arch} prompt missing {must_b}")

        # Ensure all 6 prompts are genuinely distinct
        self.assertEqual(len(set(prompts.values())), 6)

    def test_design_episode_code_motion_vlm_vision_in_the_loop_reject_then_pass(self):
        script = VideoScript.model_validate(
            {
                "meta": {"title": "视觉总监闭环测试", "aspect_ratio": "16:9", "fps": 60, "theme": "editorial-motion"},
                "scenes": [
                    {
                        "id": "s01",
                        "template": "motion_metaphor",
                        "title": "一根千兆线，只用了 0.002%",
                        "motion_tone": "dark",
                        "motion_variant": "stat_impact",
                        "motion_concept": "左侧巨型 0.002% 数据冲击 + 右侧机柜物理直连报告卡",
                        "beats": [
                            {"id": "b01", "lines": [{"text": "实测日常心跳带宽只占千兆口的百分之零点零零二。"}]},
                            {"id": "b02", "lines": [{"text": "机柜内无源铜缆直连彻底消除交换机拥塞风险。"}]},
                        ],
                    }
                ],
            }
        )

        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "vlm-loop-proj"
            (pdir / "work").mkdir(parents=True)
            save_script(script, pdir / "script.yaml")
            cfg = FactoryConfig.from_root(ROOT)

            seen_prompts = []
            seen_png_sizes = []
            progress_msgs = []

            def fake_llm(prompt: str, _cfg: FactoryConfig) -> str:
                seen_prompts.append(prompt)
                if len(seen_prompts) == 1:
                    return json.dumps(
                        {
                            "motion_concept": "初版普通三卡片横排",
                            "motion_tone": "dark",
                            "motion_code": WAVE0_GENERIC_FLOW_CODE,
                        },
                        ensure_ascii=False,
                    )
                return json.dumps(
                    {
                        "motion_concept": "左侧巨型 0.002% 数字 + 右侧公告实测卡",
                        "motion_tone": "dark",
                        "motion_code": WAVE1_STAT_IMPACT_CODE,
                    },
                    ensure_ascii=False,
                )

            vlm_replies = iter(
                [
                    {
                        "available": True,
                        "passed": False,
                        "status": "REVIEW",
                        "backend": "openai_compat",
                        "model": "qwen3.8-omni-flash",
                        "scores": {"content_fit": 3, "aesthetics": 2, "legibility": 4},
                        "is_generic_cards": True,
                        "summary": "画面退化为普通三张横排卡片，缺少数据冲击力",
                        "fix_instruction": "改用左侧大数字+右侧公告卡",
                    },
                    {
                        "available": True,
                        "passed": True,
                        "status": "PASS",
                        "backend": "openai_compat",
                        "model": "qwen3.8-omni-flash",
                        "scores": {"content_fit": 5, "aesthetics": 5, "legibility": 5},
                        "is_generic_cards": False,
                        "summary": "左侧巨型 0.002% 极具冲击力，右侧实测文档卡层次清晰",
                        "fix_instruction": "",
                    },
                ]
            )

            def fake_vlm_review(png_bytes: bytes, **kwargs):
                seen_png_sizes.append(len(png_bytes))
                self.assertEqual(kwargs.get("visual_archetype"), "stat_impact")
                self.assertEqual(kwargs.get("aspect_ratio"), "16:9")
                self.assertTrue(kwargs.get("spoken_lines"))
                return next(vlm_replies)

            fake_backend = {
                "mode": "auto",
                "backend": "openai_compat",
                "model": "qwen3.8-omni-flash",
                "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "isolated": True,
                "configured": True,
                "reason": "test mock",
            }

            with (
                patch("factory.motion_coder._call_llm_text", side_effect=fake_llm),
                patch("factory.eval_multimodal.detect_eval_vlm_backend", return_value=fake_backend),
                patch("factory.eval_multimodal.review_scene_frame_with_vlm", side_effect=fake_vlm_review),
            ):
                res = design_episode_code_motion(
                    pdir,
                    config=cfg,
                    max_repairs=2,
                    verify_in_browser=True,
                    enable_vlm_review=True,
                    on_progress=lambda c, t, msg: progress_msgs.append(msg),
                )

            self.assertEqual(res["upgraded_count"], 1, res)
            self.assertEqual(res["failed_count"], 0, res)
            up = res["upgraded"][0]
            self.assertEqual(up["attempts"], 2)
            self.assertIn("vlm_review", up)
            self.assertEqual(up["vlm_review"]["status"], "PASS")
            self.assertEqual(up["vlm_review"]["scores"], {"content_fit": 5, "aesthetics": 5, "legibility": 5})

            # Wave 0 and Wave 1 both sent real PNG bytes from shared Chromium to VLM!
            self.assertEqual(len(seen_png_sizes), 2)
            self.assertTrue(all(sz > 5000 for sz in seen_png_sizes), seen_png_sizes)

            # Wave 1 prompt MUST include the VLM Art Director's exact fix_instruction & scores!
            self.assertEqual(len(seen_prompts), 2)
            self.assertIn("改用左侧大数字+右侧公告卡", seen_prompts[1])
            self.assertIn("aesthetics=2/5", seen_prompts[1])
            self.assertIn("M.heroStat", seen_prompts[1])

            # Progress reported independent VLM Art Director inspection
            self.assertTrue(
                any("独立视觉总监 (qwen3.8-omni-flash) 正在睁眼审片（1 幕并发中）" in m for m in progress_msgs),
                progress_msgs,
            )

            # Result payload must be 100% JSON-serializable (no raw late_png bytes leaked!)
            serialized = json.dumps(res, ensure_ascii=False)
            self.assertNotIn("late_png", serialized)

            # Final persisted script contains Wave 1 upgraded heroStat code
            final_script = load_script(pdir / "script.yaml")
            self.assertEqual(final_script.scenes[0].template, "code_motion")
            self.assertIn("M.heroStat", final_script.scenes[0].motion_code)

    def test_design_episode_code_motion_final_wave_terminates_cleanly(self):
        script = VideoScript.model_validate(
            {
                "meta": {"title": "末波优雅收敛测试", "aspect_ratio": "16:9", "fps": 60, "theme": "editorial-motion"},
                "scenes": [
                    {
                        "id": "s01",
                        "template": "motion_metaphor",
                        "title": "一根千兆线，只用了 0.002%",
                        "motion_tone": "dark",
                        "motion_variant": "stat_impact",
                        "beats": [
                            {"id": "b01", "lines": [{"text": "实测带宽占用极低。"}]},
                            {"id": "b02", "lines": [{"text": "单线物理直连非常稳固。"}]},
                        ],
                    }
                ],
            }
        )

        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "final-wave-proj"
            (pdir / "work").mkdir(parents=True)
            save_script(script, pdir / "script.yaml")
            cfg = FactoryConfig.from_root(ROOT)

            always_reject = {
                "available": True,
                "passed": False,
                "status": "REVIEW",
                "backend": "openai_compat",
                "model": "qwen3.8-omni-flash",
                "scores": {"content_fit": 4, "aesthetics": 3, "legibility": 4},
                "is_generic_cards": False,
                "summary": "可进一步增强视觉张力",
                "fix_instruction": "加大数字字号并强化对比",
            }
            fake_backend = {
                "mode": "auto",
                "backend": "openai_compat",
                "model": "qwen3.8-omni-flash",
                "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "isolated": True,
                "configured": True,
                "reason": "test mock",
            }
            llm_reply = json.dumps(
                {"motion_concept": "巨型数字卡", "motion_tone": "dark", "motion_code": WAVE1_STAT_IMPACT_CODE},
                ensure_ascii=False,
            )

            with (
                patch("factory.motion_coder._call_llm_text", return_value=llm_reply),
                patch("factory.eval_multimodal.detect_eval_vlm_backend", return_value=fake_backend),
                patch("factory.eval_multimodal.review_scene_frame_with_vlm", return_value=always_reject),
            ):
                res = design_episode_code_motion(
                    pdir,
                    config=cfg,
                    max_repairs=1,
                    verify_in_browser=True,
                    enable_vlm_review=True,
                )

            # Final wave accepts X-Ray-passing best version and attaches VLM metadata cleanly
            self.assertEqual(res["upgraded_count"], 1, res)
            self.assertEqual(res["failed_count"], 0, res)
            self.assertEqual(res["upgraded"][0]["attempts"], 2)
            self.assertEqual(res["upgraded"][0]["vlm_review"]["status"], "REVIEW")

    def test_settings_ui_hints_for_qwen38_omni_flash(self):
        html = (ROOT / "factory" / "web" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn('placeholder="qwen3.8-omni-flash / qwen3-vl-plus / gpt-4o-mini"', html)
        self.assertIn('placeholder="qwen3.8-omni-flash / fun-asr / whisper-1"', html)
        self.assertIn(
            "自动检测将优先复用已配置的千问 DASHSCOPE_API_KEY 调用 qwen3.8-omni-flash 同时完成睁眼审图与听音核对（与 DeepSeek 生成模型完全隔离）",
            html,
        )


if __name__ == "__main__":
    unittest.main()
