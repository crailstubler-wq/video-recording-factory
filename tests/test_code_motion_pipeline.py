import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from factory.config import FactoryConfig
from factory.motion_coder import (
    analyze_xray_telemetry_detailed,
    build_estimated_scene_timeline,
    design_episode_code_motion,
    generate_motion_code_for_scene,
    validate_motion_code,
    verify_motion_batch_in_browser,
    verify_motion_code_in_browser,
)
from factory.schema import VideoScript, load_script, save_script
from factory.web.server import create_app

ROOT = Path(__file__).resolve().parent.parent

VALID_OPTICS_CODE = """
M.headline("光刻机核心：", "极紫外光束聚焦");
const b0 = M.beat(0).start;
const b1 = M.beat(1).start;
const beamP = M.clamp(M.spring(M.t - b0, "liquid"), 0, 1);
const focusP = M.clamp(M.spring(M.t - b1, "bouncy"), 0, 1);

// Multi-mirror zigzag EUV laser path converging on 3nm silicon wafer
const pts = [
  [M.safeLeft + 60, M.safeTop + 120],
  [M.cx + 160, M.safeTop + 260],
  [M.cx - 180, M.cy + 40],
  [M.cx, M.safeBottom - 160]
];
M.path(pts, beamP, { color: M.C.accent, width: 10, dot: true });
M.icon("chip", M.cx, M.safeBottom - 130, 88 * Math.max(0.2, focusP), M.C.slate);
if (focusP > 0.2) {
  M.ring(M.cx, M.safeBottom - 130, 62 + M.wave(1100) * 18, { stroke: M.C.accent, width: 3 });
  M.pill(M.cx, M.safeBottom - 44, "3nm 曝光精度", { bg: M.C.accent, alpha: M.clamp(focusP, 0, 1) });
}
""".strip()


class TestCodeMotionPipeline(unittest.TestCase):
    def test_static_validator_blocks_unsafe_and_syntax_errors(self):
        self.assertEqual(validate_motion_code(VALID_OPTICS_CODE), [])
        for bad in (
            "",
            'fetch("https://evil.example")',
            "window.location = 'http://x'",
            "document.body.innerHTML = ''",
            "const x = eval('1+1');",
            "const f = ({}).constructor('return 1')();",
            "const broken = (;",
        ):
            errs = validate_motion_code(bad)
            self.assertTrue(errs, f"Expected error for: {bad}")

    def test_browser_verifier_passes_dynamic_code_and_catches_static_or_runtime_error(self):
        script = VideoScript.model_validate(
            {
                "meta": {"title": "光刻机原理", "aspect_ratio": "3:4", "fps": 60, "theme": "editorial-motion"},
                "scenes": [
                    {
                        "id": "s01",
                        "template": "code_motion",
                        "title": "光刻机核心：极紫外光束聚焦",
                        "motion_tone": "dark",
                        "motion_code": VALID_OPTICS_CODE,
                        "beats": [
                            {"id": "b01", "lines": [{"text": "极紫外激光经过多组反射镜精准折返。"}]},
                            {"id": "b02", "lines": [{"text": "最终把光束缩小聚焦到三纳米硅晶圆上。"}]},
                        ],
                    }
                ],
            }
        )
        sc = script.scenes[0]
        tl = build_estimated_scene_timeline(sc, fps=60)
        res = verify_motion_code_in_browser(
            sc.model_dump(),
            tl,
            stage_dir=ROOT / "stage",
            width=1080,
            height=1440,
            aspect_ratio="3:4",
            theme="editorial-motion",
        )
        self.assertTrue(res["ok"], res)
        self.assertGreater(res["stats"]["mean_diff"], 0.25)

        # Runtime error must be caught
        bad_rt = sc.model_dump()
        bad_rt["motion_code"] = "M.headline('测试'); nonExistentVar.boom();"
        res_rt = verify_motion_code_in_browser(
            bad_rt, tl, stage_dir=ROOT / "stage", width=1080, height=1440, aspect_ratio="3:4", theme="editorial-motion"
        )
        self.assertFalse(res_rt["ok"])
        self.assertTrue(any("runtime_error" in e for e in res_rt["errors"]), res_rt)

        # Static/frozen scene (zero change over time) must be caught
        frozen = sc.model_dump()
        frozen["motion_code"] = 'M.roundRect(200, 400, 300, 200, 12, M.C.accent);'
        res_frz = verify_motion_code_in_browser(
            frozen, tl, stage_dir=ROOT / "stage", width=1080, height=1440, aspect_ratio="3:4", theme="editorial-motion"
        )
        self.assertFalse(res_frz["ok"])
        self.assertTrue(any("动态变化" in e for e in res_frz["errors"]), res_frz)

        # X-Ray telemetry must catch colliding overlapping text pills AND missing M.headline()!
        overlap_sc = sc.model_dump()
        overlap_sc["motion_code"] = (
            'const p = M.clamp(M.spring(M.t - M.beat(0).start, "liquid"), 0, 1);\n'
            'M.pill(540, 600, "第一段重叠文案", { alpha: p });\n'
            'M.pill(545, 605, "第二段重叠文案", { alpha: p });\n'
        )
        res_ov = verify_motion_code_in_browser(
            overlap_sc, tl, stage_dir=ROOT / "stage", width=1080, height=1440, aspect_ratio="3:4", theme="editorial-motion"
        )
        self.assertFalse(res_ov["ok"])
        self.assertTrue(any("遮挡碰撞" in e for e in res_ov["errors"]), res_ov)
        self.assertTrue(any("M.headline" in e for e in res_ov["errors"]), res_ov)

    def test_auto_repair_loop_recovers_from_first_attempt_failure_and_web_api_saves(self):
        cfg = FactoryConfig.from_root(ROOT)
        script = VideoScript.model_validate(
            {
                "meta": {"title": "光刻机原理", "aspect_ratio": "3:4", "fps": 60, "theme": "editorial-motion"},
                "scenes": [
                    {
                        "id": "s01",
                        "template": "bullets",
                        "title": "极紫外光束聚焦",
                        "beats": [
                            {"id": "b01", "lines": [{"text": "激光经多面反射镜折返。"}]},
                            {"id": "b02", "lines": [{"text": "最终聚焦到三纳米晶圆。"}]},
                        ],
                    }
                ],
            }
        )
        replies = iter(
            [
                # Attempt 1: forbidden global -> auto-repaired!
                json.dumps({"motion_concept": "光束反射", "motion_tone": "dark", "motion_code": "window.x = 1;"}),
                # Attempt 2: clean dynamic spring code -> verified OK!
                json.dumps({"motion_concept": "极紫外多镜折射聚焦 3nm 晶圆", "motion_tone": "dark", "motion_code": VALID_OPTICS_CODE}),
            ]
        )
        with patch("factory.motion_coder._call_llm_text", side_effect=lambda *a, **kw: next(replies)):
            res = generate_motion_code_for_scene(
                script.scenes[0],
                config=cfg,
                aspect_ratio="3:4",
                theme="editorial-motion",
                max_repairs=2,
                verify_in_browser=True,
            )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["attempts"], 2)
        self.assertEqual(res["motion_tone"], "dark")

        # Verify Web API endpoint persists code_motion cleanly
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(root_dir=Path(tmp))
            # Copy stage into temp root so browser verify runs
            import shutil
            shutil.copytree(ROOT / "stage", Path(tmp) / "stage")
            client = app.test_client()
            client.post("/api/projects", json={"slug": "euv-demo", "project_type": "markdown", "theme": "editorial-motion", "aspect_ratio": "3:4", "fps": 60})
            save_script(script, Path(tmp) / "projects" / "euv-demo" / "script.yaml")

            reply_ok = json.dumps({"motion_concept": "极紫外多镜聚焦", "motion_tone": "dark", "motion_code": VALID_OPTICS_CODE})
            with patch("factory.motion_coder._call_llm_text", return_value=reply_ok):
                api_res = client.post(
                    "/api/projects/euv-demo/scenes/s01/generate-motion-code",
                    json={"concept_hint": "光束折返聚焦到芯片"},
                )
            self.assertEqual(api_res.status_code, 200, api_res.get_data(as_text=True))
            body = api_res.get_json()
            self.assertTrue(body["ok"])
            self.assertEqual(body["project"]["script"]["scenes"][0]["template"], "code_motion")
            self.assertIn("M.path", body["project"]["script"]["scenes"][0]["motion_code"])

    def test_new_editorial_primitives_and_headline_spacing_render_cleanly_in_16_9_and_3_4(self):
        flow_code = """
const b0 = M.beat(0).start, b1 = M.beat(1).start, b2 = M.beat(2).start;
M.headline("签名有效", "授权未必真实");
const p0 = M.clamp(M.spring(M.t - b0, "liquid"), 0, 1);
const p2 = M.clamp(M.spring(M.t - b2, "snappy"), 0, 1);
M.flowBand([
  { icon: "user", title: "发起审批", sub: "原始付款申请", badge: "01" },
  { icon: "warning", title: "前置篡改", sub: "签名前替换账户", badge: "02", accent: M.C.accent },
  { icon: "lock", title: "数字签名", sub: "私钥加密校验", badge: "03", accent: M.C.slate },
  { icon: "bank", title: "自动放行", sub: "资金直出至外部", badge: "04", accent: M.C.green }
], { startMs: b0, staggerMs: 220, returnLabel: "绕过银行外围防线 · 合法签名放行", returnStartMs: b1, alpha: p0 });
if (p2 > 0.02) M.callout(M.safeBottom - 46, "风险不在加密算法，而在签名前的业务边界", { alpha: p2 });
""".strip()

        split_code = """
const b0 = M.beat(0).start, b1 = M.beat(1).start;
M.headline("表面防线", "真实盲区");
M.splitStage(
  {
    title: "传统外围防护",
    badge: "仅查通道",
    icon: "shield",
    accent: M.C.slate,
    metric: "100%",
    metricSub: "传输链路加密率",
    items: [
      { title: "专线防火墙隔离", sub: "阻断外部非法连接" },
      { title: "数字证书校验", sub: "确认请求来自企业端" }
    ],
    footer: "无法识别内部合法签名的恶意指令"
  },
  {
    title: "业务边界零信任",
    badge: "逐笔核验",
    icon: "lock",
    accent: M.C.accent,
    metric: "0 误放",
    metricSub: "异常收款即时拦截",
    items: [
      { title: "独立带外二次确认", sub: "高额转账脱离原主机" },
      { title: "收款指纹白名单", sub: "变更即触发强阻断" }
    ],
    footer: "从源头堵死签名前篡改路径"
  },
  { centerLabel: "VS", leftStartMs: b0, rightStartMs: b1, centerStartMs: b1 + 120 }
);
""".strip()

        hero_code = """
const b0 = M.beat(0).start, b1 = M.beat(1).start;
M.headline("一根千兆线", "只用了 0.002%");
const p0 = M.clamp(M.spring(M.t - b0, "bouncy"), 0, 1);
const p1 = M.clamp(M.spring(M.t - b1, "liquid"), 0, 1);
const heroCx = M.isWide ? M.safeLeft + (M.safeRight - M.safeLeft) * 0.28 : M.cx;
const heroCy = M.isWide ? M.cy : M.safeTop + 210;
M.heroStat(heroCx, heroCy, "0.002", "%", "日常心跳带宽占用", {
  badge: "实测峰值",
  sub: "1000 Mbps 专用通道",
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
    header: "机柜物理直连",
    meta: "1~2m 无源铜缆",
    quote: "零交换机 · 零光模块 · 零拥塞可能",
    stampWord: "极致可靠",
    stampMs: b1 + 200,
    summary: "把复杂留给架构，把简单留给运行",
    summaryMs: b1 + 400,
    alpha: p1
  });
}
""".strip()

        beats = [
            {"id": "b01", "lines": [{"text": "先看正常审批到签名前篡改的全过程。"}]},
            {"id": "b02", "lines": [{"text": "一旦签名生效，银行系统会自动放行。"}]},
            {"id": "b03", "lines": [{"text": "真正需要加固的是签名前的业务边界。"}]},
        ]
        for width, height, ar in ((1920, 1080, "16:9"), (1080, 1440, "3:4")):
            pairs = []
            for idx, (code, tone) in enumerate(((flow_code, "light"), (split_code, "dark"), (hero_code, "dark"))):
                sc = VideoScript.model_validate(
                    {
                        "meta": {"title": "质感测试", "aspect_ratio": ar, "fps": 60, "theme": "editorial-motion"},
                        "scenes": [
                            {
                                "id": f"s0{idx + 1}",
                                "template": "code_motion",
                                "title": "签名有效 授权未必真实",
                                "motion_tone": tone,
                                "motion_code": code,
                                "beats": beats,
                            }
                        ],
                    }
                ).scenes[0]
                pairs.append((sc.model_dump(), build_estimated_scene_timeline(sc, fps=60)))

            results = verify_motion_batch_in_browser(
                pairs,
                stage_dir=ROOT / "stage",
                width=width,
                height=height,
                aspect_ratio=ar,
                theme="editorial-motion",
                strict_xray=True,
            )
            for idx, res in enumerate(results):
                self.assertTrue(res["ok"], f"{ar} scene {idx + 1} failed: {res}")
                self.assertEqual(res["critical_findings"], [])
                tel = res["telemetry"]
                self.assertGreaterEqual(tel["min_font_size"], 20, f"{ar} scene {idx + 1} tel={tel}")
                bounds = tel["content_bounds"]
                self.assertIsInstance(bounds, dict, f"{ar} scene {idx + 1} missing content_bounds")
                self.assertGreater(bounds["maxX"] - bounds["minX"], width * 0.45)
                self.assertGreater(bounds["maxY"] - bounds["minY"], height * 0.30)
                # Confirm M.headline("签名有效", "授权未必真实") inserted real breathing gap >= 24px!
                late_snap = [s for s in res["xray_snapshots"] if s["label"] == "late"][0]
                self.assertGreaterEqual(late_snap["telemetry"]["headlineGapPx"], 24)

    def test_bridge_flow_empty_items_derives_real_nodes_never_hardcoded_placeholders(self):
        node_script = f"""
const fs = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const ctx = {{ window: {{}}, globalThis: {{}} }};
ctx.globalThis = ctx;
ctx.window = ctx;
vm.runInNewContext(fs.readFileSync({json.dumps(str(ROOT / 'stage' / 'motion_engine.js'))}, "utf8"), ctx);
const eng = ctx.MotionEngine;

// 1) Derive nodes from scene.beats when items is empty
const fromBeats = eng.deriveBridgeNodes({{
  title: "签名前篡改全链路",
  items: [],
  beats: [
    {{ id: "b1", lines: [{{ text: "攻击者潜伏企业内网终端，静默监听付款请求。" }}] }},
    {{ id: "b2", lines: [{{ text: "在触发数字签名之前，瞬间替换收款账户信息。" }}] }},
    {{ id: "b3", lines: [{{ text: "合法私钥完成签名，银行端校验通过并放行。" }}] }}
  ]
}});
assert.equal(fromBeats.length, 3);
const joinedBeats = fromBeats.map(n => n.title + " " + (n.detail || "")).join(" ");
for (const banned of ["输入源", "核心处理", "输出结果"]) {{
  assert.ok(!joinedBeats.includes(banned), "Found hardcoded placeholder: " + banned);
}}
assert.ok(fromBeats[0].title.includes("攻击者潜伏"), fromBeats[0].title);

// 2) Derive nodes from title + motion_concept when both items and beats are empty
const fromConcept = eng.deriveBridgeNodes({{
  title: "零信任边界：阻断横向移动",
  motion_concept: "三层身份核验通道",
  items: [],
  beats: []
}});
assert.ok(fromConcept.length >= 2);
const joinedConcept = fromConcept.map(n => n.title).join(" ");
for (const banned of ["输入源", "核心处理", "输出结果"]) {{
  assert.ok(!joinedConcept.includes(banned), "Found hardcoded placeholder: " + banned);
}}

// 3) Render bridge_flow with mock canvas and inspect every drawn fillText string!
const drawnTexts = [];
const mockCtx = {{
  save() {{}}, restore() {{}}, fillRect() {{}}, beginPath() {{}}, closePath() {{}},
  moveTo() {{}}, lineTo() {{}}, arc() {{}}, arcTo() {{}}, rect() {{}}, fill() {{}}, stroke() {{}},
  translate() {{}}, scale() {{}}, rotate() {{}}, setLineDash() {{}},
  createRadialGradient() {{ return {{ addColorStop() {{}} }}; }},
  measureText(s) {{ return {{ width: String(s).length * 24 }}; }},
  fillText(s) {{ drawnTexts.push(String(s)); }},
}};
eng.render(mockCtx, {{
  width: 1920, height: 1080, theme: "editorial-motion", durationMs: 4000, localMs: 3600,
  scene: {{
    id: "s01", template: "motion_metaphor", motion_variant: "bridge_flow",
    title: "签名有效：授权未必真实", items: [],
    beats: [
      {{ id: "b1", lines: [{{ text: "发起企业审批单" }}] }},
      {{ id: "b2", lines: [{{ text: "签名前被恶意改包" }}] }},
      {{ id: "b3", lines: [{{ text: "合法证书自动放行" }}] }}
    ]
  }},
  beats: [
    {{ beat_id: "b1", local_start_ms: 100, local_end_ms: 1200 }},
    {{ beat_id: "b2", local_start_ms: 1300, local_end_ms: 2500 }},
    {{ beat_id: "b3", local_start_ms: 2600, local_end_ms: 3800 }}
  ]
}});
const renderedAll = drawnTexts.join(" | ");
for (const banned of ["输入源", "核心处理", "输出结果"]) {{
  assert.ok(!renderedAll.includes(banned), "Rendered banned placeholder " + banned + " in: " + renderedAll);
}}
assert.ok(renderedAll.includes("发起企业审批单"), renderedAll);
"""
        subprocess.run(["node", "-e", node_script], check=True)

    def test_xray_catches_sparse_layout_and_tiny_font(self):
        # 1) Direct unit check on analyze_xray_telemetry_detailed
        tel = {
            "width": 1920,
            "height": 1080,
            "usedHeadline": True,
            "drawCount": 6,
            "minFontSize": 14,
            "contentBounds": {"minX": 820, "minY": 480, "maxX": 1100, "maxY": 600},
            "textBoxes": [],
            "shapeBoxes": [],
            "decorBoxes": [],
            "outOfBounds": [],
        }
        detail = analyze_xray_telemetry_detailed(tel, width=1920, height=1080, t_ms=3200, strict_richness=True)
        minor_kinds = {f["kind"] for f in detail["minor_findings"]}
        self.assertIn("tiny_font", minor_kinds, detail)
        self.assertIn("sparse_layout", minor_kinds, detail)

        # 2) Real Chromium verification catches tiny_font AND sparse_layout on 16:9 when strict_xray=True
        cramped_code = """
M.headline("留白测试", "小字缩成一团");
const p = M.clamp(M.spring(M.t - M.beat(0).start, "liquid"), 0, 1);
M.card(M.cx - 120, M.cy - 45, 240, 90, { alpha: p });
M.text("极小提示字", M.cx, M.cy, { size: 14, align: "center", alpha: p });
M.ring(M.cx - 90, M.cy, 12 + p * 8, { fill: M.C.accent });
""".strip()
        sc = VideoScript.model_validate(
            {
                "meta": {"title": "留白测试", "aspect_ratio": "16:9", "fps": 60, "theme": "editorial-motion"},
                "scenes": [
                    {
                        "id": "s01",
                        "template": "code_motion",
                        "title": "留白测试",
                        "motion_tone": "dark",
                        "motion_code": cramped_code,
                        "beats": [{"id": "b01", "lines": [{"text": "测试一个过小留白和过小字号的画面。"}]}],
                    }
                ],
            }
        ).scenes[0]
        tl = build_estimated_scene_timeline(sc, fps=60)
        res = verify_motion_code_in_browser(
            sc.model_dump(),
            tl,
            stage_dir=ROOT / "stage",
            width=1920,
            height=1080,
            aspect_ratio="16:9",
            theme="editorial-motion",
            strict_xray=True,
        )
        self.assertFalse(res["ok"], res)
        kinds = {f["kind"] for f in res["minor_findings"]}
        self.assertIn("tiny_font", kinds, res)
        self.assertIn("sparse_layout", kinds, res)
        self.assertTrue(any("< 20px" in e for e in res["errors"]), res["errors"])
        self.assertTrue(any("留白过多" in e for e in res["errors"]), res["errors"])

    def test_design_episode_code_motion_persists_wave0_incrementally_before_wave1(self):
        good_code = """
const b0 = M.beat(0).start, b1 = M.beat(1).start;
M.headline("首波直通", "立即落盘");
const p0 = M.clamp(M.spring(M.t - b0, "liquid"), 0, 1);
const p1 = M.clamp(M.spring(M.t - b1, "snappy"), 0, 1);
M.flowBand([
  { icon: "server", title: "节点一", sub: "首波即通过", badge: "01" },
  { icon: "shield", title: "节点二", sub: "即时写入脚本", badge: "02", accent: M.C.accent },
  { icon: "check", title: "节点三", sub: "无需苦等全波", badge: "03", accent: M.C.green }
], { startMs: b0, staggerMs: 200, alpha: p0 });
if (p1 > 0.02) M.callout(M.safeBottom - 46, "增量持久化验证通过", { alpha: p1 });
""".strip()

        bad_wave0_code = """
M.headline("首波失败", "下波修复");
const p = M.clamp(M.spring(M.t - M.beat(0).start, "liquid"), 0, 1);
M.text("蚂蚁字", M.cx, M.cy, { size: 12, align: "center", alpha: p });
""".strip()

        script = VideoScript.model_validate(
            {
                "meta": {"title": "增量落盘测试", "aspect_ratio": "16:9", "fps": 60, "theme": "editorial-motion"},
                "scenes": [
                    {
                        "id": "s01",
                        "template": "bullets",
                        "title": "第一幕：首波通过",
                        "beats": [
                            {"id": "b01", "lines": [{"text": "第一幕第一拍口播。"}]},
                            {"id": "b02", "lines": [{"text": "第一幕第二拍口播。"}]},
                        ],
                    },
                    {
                        "id": "s02",
                        "template": "bullets",
                        "title": "第二幕：次波修复",
                        "beats": [
                            {"id": "b01", "lines": [{"text": "第二幕第一拍口播。"}]},
                            {"id": "b02", "lines": [{"text": "第二幕第二拍口播。"}]},
                        ],
                    },
                ],
            }
        )

        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "inc-proj"
            (pdir / "work").mkdir(parents=True)
            script_path = pdir / "script.yaml"
            save_script(script, script_path)

            cfg = FactoryConfig.from_root(ROOT)
            s2_calls = {"n": 0}
            observed_during_wave1 = {}

            def fake_llm(prompt: str, _cfg: FactoryConfig) -> str:
                if "第一幕：首波通过" in prompt:
                    return json.dumps({"motion_concept": "三步流程", "motion_tone": "light", "motion_code": good_code})
                s2_calls["n"] += 1
                if s2_calls["n"] == 1:
                    return json.dumps({"motion_concept": "首波小字", "motion_tone": "light", "motion_code": bad_wave0_code})
                # Wave 1 call for s02: verify s01 was ALREADY persisted to script.yaml after Wave 0!
                mid_script = load_script(script_path)
                observed_during_wave1["s01_template"] = mid_script.scenes[0].template
                observed_during_wave1["s02_template"] = mid_script.scenes[1].template
                observed_during_wave1["backup_exists"] = (pdir / "work" / "script_backup.yaml").is_file()
                return json.dumps({"motion_concept": "次波修复", "motion_tone": "dark", "motion_code": good_code})

            with patch("factory.motion_coder._call_llm_text", side_effect=fake_llm):
                res = design_episode_code_motion(
                    pdir,
                    config=cfg,
                    max_repairs=2,
                    verify_in_browser=True,
                    enable_vlm_review=False,
                )

            self.assertEqual(res["upgraded_count"], 2, res)
            self.assertEqual(res["failed_count"], 0, res)
            # Confirm Wave 0 incremental persistence happened BEFORE Wave 1 finished!
            self.assertEqual(observed_during_wave1.get("s01_template"), "code_motion", observed_during_wave1)
            self.assertEqual(observed_during_wave1.get("s02_template"), "bullets", observed_during_wave1)
            self.assertTrue(observed_during_wave1.get("backup_exists"))

            # Confirm final script has both scenes upgraded while backup still preserves original bullets
            final_script = load_script(script_path)
            self.assertEqual(final_script.scenes[0].template, "code_motion")
            self.assertEqual(final_script.scenes[1].template, "code_motion")
            backup_script = load_script(pdir / "work" / "script_backup.yaml")
            self.assertEqual(backup_script.scenes[0].template, "bullets")
            self.assertEqual(backup_script.scenes[1].template, "bullets")


if __name__ == "__main__":
    unittest.main()
