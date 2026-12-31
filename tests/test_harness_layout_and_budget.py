from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from factory.config import FactoryConfig
from factory.director_plan import (
    ARCHETYPE_DENSITY_BUDGETS,
    VISUAL_ARCHETYPES,
    commit_director_plan,
    sanitize_director_plan,
)
from factory.motion_coder import (
    TOOLKIT_API_SPEC,
    _build_motion_designer_prompt,
    analyze_xray_telemetry_detailed,
    build_estimated_scene_timeline,
    verify_motion_code_in_browser,
)
from factory.schema import Beat, Scene, ScriptMeta, SpokenLine, VideoScript, load_script
from factory.video_eval import _analyze_snapshot_telemetry, evaluate_project
from tests.test_video_eval_v1 import _build_project_fixture

ROOT = Path(__file__).resolve().parent.parent


class TestHarnessLayoutAndBudget(unittest.TestCase):
    def test_motion_engine_4zone_constants_callout_clamping_and_zero_self_false_positive(self) -> None:
        """M exposes 4-Zone constants, clamps M.callout into Zone C (74.5%..82.5%), and never false-positives on its own text."""
        node_script = f"""
const fs = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");

class FakeDOMPoint {{
  constructor(x, y) {{ this.x = x; this.y = y; }}
  matrixTransform() {{ return {{ x: this.x, y: this.y }}; }}
}}

const ctx = {{ window: {{}}, globalThis: {{}}, DOMPoint: FakeDOMPoint }};
ctx.globalThis = ctx;
ctx.window = ctx;
vm.runInNewContext(fs.readFileSync({json.dumps(str(ROOT / "stage" / "motion_engine.js"))}, "utf8"), ctx);
const eng = ctx.MotionEngine;

const makeMockCanvas = () => ({{
  globalAlpha: 1,
  save() {{}}, restore() {{}}, fillRect() {{}}, beginPath() {{}}, closePath() {{}},
  moveTo() {{}}, lineTo() {{}}, arc() {{}}, arcTo() {{}}, rect() {{}}, fill() {{}}, stroke() {{}},
  translate() {{}}, scale() {{}}, rotate() {{}}, setLineDash() {{}}, ellipse() {{}}, quadraticCurveTo() {{}},
  createRadialGradient() {{ return {{ addColorStop() {{}} }}; }},
  getTransform() {{ return {{}}; }},
  measureText(s) {{ return {{ width: String(s).length * 22 }}; }},
  fillText() {{}},
}});

for (const [W, H] of [[1080, 1440], [1920, 1080]]) {{
  const inspected = {{}};
  const code = `
    M.headline("四区隔离", "结论条锁定验证");
    M.callout(null, "默认居中结论");
    M.callout(320, "企图上浮进主舞台");
    M.callout(M.H - 20, "企图下沉撞字幕区");
    M.callout(M.zoneCallout.centerY, "标准槽位结论");
  `;
  eng.render(makeMockCanvas(), {{
    width: W, height: H, theme: "editorial-motion", durationMs: 4000, localMs: 3200,
    scene: {{ id: "s01", template: "code_motion", title: "测试", motion_code: code }},
    beats: [{{ beat_id: "b1", local_start_ms: 100, local_end_ms: 3600 }}],
  }});
  assert.equal(ctx.__lastMotionError, null);
  const tel = ctx.__motionTelemetry;
  assert.ok(tel, "telemetry should be populated");

  const zcTop = Math.round(H * 0.745);
  const zcBot = Math.round(H * 0.825);
  const callouts = tel.shapeBoxes.filter(b => b.kind === "callout_box");
  assert.equal(callouts.length, 4, `Expected 4 callout_box entries for ${{W}}x${{H}}`);

  for (const cb of callouts) {{
    assert.ok(cb.ownerId && cb.ownerId.startsWith("callout_"), `Missing ownerId: ${{JSON.stringify(cb)}}`);
    assert.ok(cb.y1 >= zcTop - 1, `callout y1=${{cb.y1}} crept above Zone C top=${{zcTop}}`);
    assert.ok(cb.y2 <= zcBot + 1, `callout y2=${{cb.y2}} crept below Zone C bottom=${{zcBot}}`);
    const ownText = tel.textBoxes.find(tb => tb.ownerId === cb.ownerId);
    assert.ok(ownText, `Missing matching ownerId textBox for ${{cb.ownerId}}`);
    assert.equal(ownText.label, cb.label);
  }}
  assert.equal(tel.outOfBounds.length, 0, `Unexpected OOB: ${{JSON.stringify(tel.outOfBounds)}}`);

  // Verify 4-zone constants and Zone B primitives stay <= stageBottom (72.5%)
  const stageCheckCode = `
    M.headline("主舞台收束", "严守 72.5% 红线");
    M.flowBand([
      {{ icon: "server", title: "步骤一", sub: "说明一", badge: "01" }},
      {{ icon: "shield", title: "步骤二", sub: "说明二", badge: "02" }},
      {{ icon: "lock", title: "步骤三", sub: "说明三", badge: "03" }},
      {{ icon: "check", title: "步骤四", sub: "说明四", badge: "04" }}
    ], {{ startMs: 0, staggerMs: 100, returnLabel: "闭环回流", returnStartMs: 200 }});
    M.callout(M.zoneCallout.centerY, "底部结论零冲突");
  `;
  eng.render(makeMockCanvas(), {{
    width: W, height: H, theme: "editorial-motion", durationMs: 4000, localMs: 3600,
    scene: {{ id: "s02", template: "code_motion", title: "测试", motion_code: stageCheckCode }},
    beats: [{{ beat_id: "b1", local_start_ms: 100, local_end_ms: 3600 }}],
  }});
  assert.equal(ctx.__lastMotionError, null);
  const telStage = ctx.__motionTelemetry;
  const calloutOwners = new Set(telStage.shapeBoxes.filter(b => b.kind === "callout_box").map(b => b.ownerId));
  for (const tb of telStage.textBoxes) {{
    if (tb.ownerId && calloutOwners.has(tb.ownerId)) continue;
    assert.ok(tb.y2 <= Math.round(H * 0.725) + 2, `flowBand text '${{tb.label}}' y2=${{tb.y2}} exceeded stageBottom=${{Math.round(H * 0.725)}} on ${{W}}x${{H}}`);
  }}
}}
"""
        subprocess.run(["node", "-e", node_script], check=True)

        # Also verify in real Chromium that M.callout does NOT false-positive on its own label text!
        clean_callout_code = """
const b0 = M.beat(0).start, b1 = M.beat(1).start;
M.headline("四区隔离", "结论条零误报");
const p0 = M.clamp(M.spring(M.t - b0, "liquid"), 0, 1);
const p1 = M.clamp(M.spring(M.t - b1, "snappy"), 0, 1);
M.splitStage(
  { title: "Zone B 左槽", icon: "shield", accent: M.C.slate, items: [{ title: "严守 72.5% 底线" }] },
  { title: "Zone B 右槽", icon: "check", accent: M.C.green, items: [{ title: "留足 Zone C 缓冲区" }] },
  { centerLabel: "VS", leftStartMs: b0, rightStartMs: b0 + 180, centerStartMs: b0 + 300, alpha: p0 }
);
if (p1 > 0.02) M.callout(M.zoneCallout.centerY, "本条结论锁定在 Zone C，绝不误报自身文字", { alpha: p1 });
""".strip()
        sc = Scene(
            id="s01",
            template="code_motion",
            title="四区隔离：结论条零误报",
            motion_tone="light",
            motion_code=clean_callout_code,
            beats=[
                Beat(id="b1", lines=[SpokenLine(text="主舞台所有元素严格收束在七十二点五百分比以内。")]),
                Beat(id="b2", lines=[SpokenLine(text="底部结论条锁定在专属槽位，零冲突零误报。")]),
            ],
        )
        tl = build_estimated_scene_timeline(sc, fps=60)
        res = verify_motion_code_in_browser(
            sc.model_dump(),
            tl,
            stage_dir=ROOT / "stage",
            width=1080,
            height=1440,
            aspect_ratio="3:4",
            theme="editorial-motion",
            strict_xray=True,
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["critical_findings"], [], res)

    def test_callout_overlapping_foreign_text_is_critical_blocker_and_rejects_deliverable(self) -> None:
        """Reproduce live s06 79% callout-over-text overlap -> CRITICAL BLOCKER in motion_coder & video_eval -> REJECTED."""
        # Telemetry matching s06: callout_box with own label (callout_1) overlapping a foreign main-stage text by ~79%
        s06_telemetry = {
            "width": 1080,
            "height": 1440,
            "usedHeadline": True,
            "drawCount": 8,
            "minFontSize": 24,
            "contentBounds": {"minX": 86, "minY": 280, "maxX": 994, "maxY": 1171},
            "shapeBoxes": [
                {
                    "kind": "callout_box",
                    "label": "核心结论条",
                    "x1": 86,
                    "y1": 1089,
                    "x2": 994,
                    "y2": 1171,
                    "ownerId": "callout_1",
                }
            ],
            "textBoxes": [
                {
                    "kind": "text",
                    "label": "核心结论条",
                    "x1": 400,
                    "y1": 1117,
                    "x2": 680,
                    "y2": 1143,
                    "ownerId": "callout_1",
                },
                {
                    "kind": "text",
                    "label": "主舞台被压住的说明文字",
                    "x1": 280,
                    "y1": 1080,
                    "x2": 800,
                    "y2": 1122,  # 33/42 = 78.6% height overlap with callout_box [1089..1171]!
                },
            ],
            "decorBoxes": [],
            "outOfBounds": [],
        }

        # 1) motion_coder.analyze_xray_telemetry_detailed -> CRITICAL BLOCKER (never minor!)
        mc_detail = analyze_xray_telemetry_detailed(s06_telemetry, width=1080, height=1440, t_ms=4200)
        mc_crit_kinds = {f["kind"] for f in mc_detail["critical_findings"]}
        mc_minor_kinds = {f["kind"] for f in mc_detail["minor_findings"]}
        self.assertIn("callout_text_occlusion", mc_crit_kinds, mc_detail)
        self.assertNotIn("minor_overlap", mc_minor_kinds, mc_detail)
        occ = [f for f in mc_detail["critical_findings"] if f["kind"] == "callout_text_occlusion"][0]
        self.assertEqual(occ["severity"], "critical")
        self.assertGreaterEqual(occ["overlap_ratio"], 0.75)
        self.assertIsInstance(occ["bbox_xywh"], list)
        self.assertEqual(len(occ["bbox_xywh"]), 4)
        self.assertTrue(all(0.0 <= v <= 1.0 for v in occ["bbox_xywh"]), occ["bbox_xywh"])

        # 2) video_eval._analyze_snapshot_telemetry -> BLOCKER (never review/minor!)
        ve_findings = _analyze_snapshot_telemetry(s06_telemetry, fallback_w=1080, fallback_h=1440)
        ve_blockers = [f for f in ve_findings if f["severity"] == "blocker"]
        self.assertTrue(any(f["kind"] == "callout_text_occlusion" for f in ve_blockers), ve_findings)
        # Own label text must NEVER be flagged
        self.assertFalse(
            any("核心结论条」遮挡文字「核心结论条" in f["evidence"] for f in ve_findings),
            ve_findings,
        )

        # 3) Full video_eval.evaluate_project -> deliverable_status == "REJECTED"!
        with tempfile.TemporaryDirectory() as tmp:
            pdir = _build_project_fixture(
                Path(tmp),
                slug="s06_callout_overlap",
                with_audio=True,
                use_pure_tone=False,
                with_reference_wav=True,
                layout_audit={
                    "s01": {"ok": True, "motion_xray_snapshots": []},
                    "s02": {
                        "ok": True,
                        "motion_xray_snapshots": [
                            {"frame_idx": 45, "t_ms": 1500, "motion_error": None, "telemetry": s06_telemetry}
                        ],
                    },
                },
            )
            report = evaluate_project(pdir)
            self.assertEqual(report["deliverable_status"], "REJECTED", report)
            self.assertTrue(report["has_blocking_failure"])
            xray_check = [c for c in report["checks"] if c["id"] == "xray_dynamic_collision"][0]
            self.assertEqual(xray_check["status"], "FAIL")
            self.assertTrue(xray_check["blocking"])

    def test_zone_c_intrusion_by_main_stage_text_when_callout_present_is_critical_blocker(self) -> None:
        """Even without direct callout overlap, main-stage text intruding past y2 > 74.2% when callout exists is CRITICAL."""
        # Callout sits at y=[1089..1171], while foreign pill sits at y=[1045..1085] (y2=1085 > 1440*0.742=1068.5, zero direct overlap with callout_box y1=1089!)
        intrusion_telemetry = {
            "width": 1080,
            "height": 1440,
            "usedHeadline": True,
            "drawCount": 6,
            "minFontSize": 24,
            "contentBounds": {"minX": 86, "minY": 280, "maxX": 994, "maxY": 1171},
            "shapeBoxes": [
                {
                    "kind": "callout_box",
                    "label": "底部总结",
                    "x1": 86,
                    "y1": 1089,
                    "x2": 994,
                    "y2": 1171,
                    "ownerId": "callout_1",
                }
            ],
            "textBoxes": [
                {
                    "kind": "text",
                    "label": "底部总结",
                    "x1": 420,
                    "y1": 1117,
                    "x2": 660,
                    "y2": 1143,
                    "ownerId": "callout_1",
                },
                {
                    "kind": "pill",
                    "label": "主舞台越界胶囊",
                    "x1": 360,
                    "y1": 1045,
                    "x2": 720,
                    "y2": 1085,
                },
            ],
            "decorBoxes": [],
            "outOfBounds": [],
        }

        # 1) motion_coder catches zone_intrusion as CRITICAL
        mc_detail = analyze_xray_telemetry_detailed(intrusion_telemetry, width=1080, height=1440, t_ms=2500)
        zi_mc = [f for f in mc_detail["critical_findings"] if f["kind"] == "zone_intrusion"]
        self.assertEqual(len(zi_mc), 1, mc_detail)
        self.assertEqual(zi_mc[0]["severity"], "critical")
        self.assertIn("Zone C", zi_mc[0]["message"])
        self.assertIn("M.stageBottom (72.5%)", zi_mc[0]["message"])

        # 2) video_eval catches zone_intrusion as BLOCKER
        ve_findings = _analyze_snapshot_telemetry(intrusion_telemetry, fallback_w=1080, fallback_h=1440)
        zi_ve = [f for f in ve_findings if f["kind"] == "zone_intrusion"]
        self.assertEqual(len(zi_ve), 1, ve_findings)
        self.assertEqual(zi_ve[0]["severity"], "blocker")
        self.assertIn("Zone C", zi_ve[0]["evidence"])
        self.assertIn("M.stageBottom (72.5%)", zi_ve[0]["evidence"])

        # 3) Real browser verification catches it end-to-end as FAIL!
        intruding_code = """
const b0 = M.beat(0).start, b1 = M.beat(1).start;
M.headline("越区测试", "主舞台侵入结论区");
const p0 = M.clamp(M.spring(M.t - b0, "liquid"), 0, 1);
const p1 = M.clamp(M.spring(M.t - b1, "snappy"), 0, 1);
M.boxNode(M.cx, M.safeTop + 220, 520, 200, { icon: "server", title: "主舞台模块", sub: "正常区域", alpha: p0 });
M.pill(M.cx, Math.round(M.H * 0.745), "主舞台越界胶囊", { bg: M.C.slate, alpha: Math.max(0.25, p0) });
M.callout(M.zoneCallout.centerY, "底部总结条", { alpha: Math.max(0.25, p1) });
""".strip()
        sc = Scene(
            id="s04",
            template="code_motion",
            title="越区测试",
            motion_tone="light",
            motion_code=intruding_code,
            beats=[
                Beat(id="b1", lines=[SpokenLine(text="第一拍展示主舞台。")]),
                Beat(id="b2", lines=[SpokenLine(text="第二拍弹出底部总结。")]),
            ],
        )
        tl = build_estimated_scene_timeline(sc, fps=60)
        ver = verify_motion_code_in_browser(
            sc.model_dump(),
            tl,
            stage_dir=ROOT / "stage",
            width=1080,
            height=1440,
            aspect_ratio="3:4",
            theme="editorial-motion",
            strict_xray=True,
        )
        self.assertFalse(ver["ok"], ver)
        self.assertTrue(
            any(f["kind"] in ("zone_intrusion", "callout_text_occlusion") for f in ver["critical_findings"]),
            ver["critical_findings"],
        )

    def test_director_plan_density_budgets_and_beat_actions_flow_into_motion_spec_and_prompt(self) -> None:
        """sanitize_director_plan & commit_director_plan populate density_budget & beat_actions into Scene.motion_spec & prompt."""
        # All 6 archetypes must have density budgets defined
        self.assertEqual(set(ARCHETYPE_DENSITY_BUDGETS.keys()), set(VISUAL_ARCHETYPES))
        self.assertEqual(ARCHETYPE_DENSITY_BUDGETS["hero_statement"], {"max_elements": 2, "max_label_chars": 10, "max_bullets_per_card": 2})
        self.assertEqual(ARCHETYPE_DENSITY_BUDGETS["stat_impact"], {"max_elements": 3, "max_label_chars": 12, "max_bullets_per_card": 3})
        self.assertEqual(ARCHETYPE_DENSITY_BUDGETS["flow_mechanism"], {"max_elements": 5, "max_label_chars": 8, "max_bullets_per_card": 1})
        self.assertEqual(ARCHETYPE_DENSITY_BUDGETS["split_contrast"], {"max_elements": 2, "max_label_chars": 10, "max_bullets_per_card": 3})
        self.assertEqual(ARCHETYPE_DENSITY_BUDGETS["evidence_quote"], {"max_elements": 4, "max_label_chars": 10, "max_bullets_per_card": 2})
        self.assertEqual(ARCHETYPE_DENSITY_BUDGETS["radial_summary"], {"max_elements": 5, "max_label_chars": 8, "max_bullets_per_card": 1})

        raw_plan = {
            "title": "密度预算与节拍契约测试",
            "aspect_ratio": "3:4",
            "theme": "editorial-motion",
            "fps": 60,
            "scenes": [
                {
                    "id": "s01",
                    "title": "钩子开场：为什么只插一根线？",
                    "motion_tone": "light",
                    "visual_archetype": "hero_statement",
                    "visual_metaphor": "中央巨型红线与反常识大字。",
                    "beat_actions": ["中央弹出单一红线隐喻", "底部砸下反转结论条"],
                    "spoken_lines": ["很多人以为只插一根线是偷工减料。", "真相恰恰相反。"],
                },
                {
                    "id": "s02",
                    "title": "核心链路：四步绕过校验",
                    "motion_tone": "dark",
                    "visual_archetype": "flow_mechanism",
                    "visual_metaphor": "四节点流光管道与异常回流弧。",
                    # Intentionally omit beat_actions -> must derive sensible defaults from spoken_lines!
                    "spoken_lines": [
                        "先看业务端发起审批请求。",
                        "攻击者在签名前替换目标账户。",
                        "合法私钥放行完成资金转出。",
                    ],
                },
            ],
        }

        clean = sanitize_director_plan(raw_plan)
        s1_clean, s2_clean = clean["scenes"]
        self.assertEqual(s1_clean["density_budget"], ARCHETYPE_DENSITY_BUDGETS["hero_statement"])
        self.assertEqual(s1_clean["beat_actions"], ["中央弹出单一红线隐喻", "底部砸下反转结论条"])

        self.assertEqual(s2_clean["density_budget"], ARCHETYPE_DENSITY_BUDGETS["flow_mechanism"])
        self.assertEqual(len(s2_clean["beat_actions"]), 3)
        self.assertTrue(all(isinstance(x, str) and len(x) >= 4 for x in s2_clean["beat_actions"]), s2_clean["beat_actions"])

        # Commit plan and verify Scene.motion_spec + _build_motion_designer_prompt injection
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(ROOT / "stage", root / "stage")
            pdir = root / "projects" / "budget-demo"
            (pdir / "inputs").mkdir(parents=True)
            (pdir / "inputs" / "doc.md").write_text("# 测试素材\n只有一根线但极其可靠。", encoding="utf-8")
            cfg = FactoryConfig.from_root(root)

            commit_res = commit_director_plan(
                pdir,
                config=cfg,
                plan=raw_plan,
                synthesize_audio=False,
                generate_code=False,
            )
            self.assertTrue(commit_res["ok"])

            script = load_script(pdir / "script.yaml")
            sc1, sc2 = script.scenes
            self.assertEqual(
                sc1.motion_spec,
                {
                    "visual_archetype": "hero_statement",
                    "density_budget": ARCHETYPE_DENSITY_BUDGETS["hero_statement"],
                    "beat_actions": ["中央弹出单一红线隐喻", "底部砸下反转结论条"],
                },
            )
            self.assertEqual(sc2.motion_spec["visual_archetype"], "flow_mechanism")
            self.assertEqual(sc2.motion_spec["density_budget"], ARCHETYPE_DENSITY_BUDGETS["flow_mechanism"])
            self.assertEqual(len(sc2.motion_spec["beat_actions"]), 3)

            # Prompt must include BOTH 4-Zone Slot documentation AND 【本幕密度预算与节拍契约】
            self.assertIn("Zone A 标题", TOOLKIT_API_SPEC)
            self.assertIn("Zone B 主舞台", TOOLKIT_API_SPEC)
            self.assertIn("Zone C 底部结论条", TOOLKIT_API_SPEC)
            self.assertIn("Zone D 字幕", TOOLKIT_API_SPEC)

            tl1 = build_estimated_scene_timeline(sc1, fps=60)
            prompt1 = _build_motion_designer_prompt(
                sc1, tl1, aspect_ratio="3:4", theme="editorial-motion", concept_hint=sc1.motion_concept
            )
            self.assertIn("【本幕密度预算与节拍契约】", prompt1)
            self.assertIn("同屏核心视觉元素上限 <= 2 个", prompt1)
            self.assertIn("单个标签/节点文案 <= 10 字", prompt1)
            self.assertIn("每张卡片要点 <= 2 条", prompt1)
            self.assertIn("Beat 0: 中央弹出单一红线隐喻", prompt1)
            self.assertIn("Beat 1: 底部砸下反转结论条", prompt1)
            self.assertIn("M.stageBottom", prompt1)
            self.assertIn("M.zoneCallout.centerY", prompt1)


if __name__ == "__main__":
    unittest.main()
