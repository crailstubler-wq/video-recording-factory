import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from factory.config import FactoryConfig
from factory.motion_coder import (
    build_estimated_scene_timeline,
    generate_motion_code_for_scene,
    validate_motion_code,
    verify_motion_code_in_browser,
)
from factory.schema import VideoScript, save_script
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


if __name__ == "__main__":
    unittest.main()
