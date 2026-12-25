import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from factory.schema import VideoScript, save_script
from factory.web.server import create_app

REPO_ROOT = Path(__file__).resolve().parent.parent


def _write_script(pdir: Path, num_scenes: int = 3) -> None:
    scenes = [
        {
            "id": f"s{i:02d}",
            "template": "hero" if i == 1 else "bullets",
            "title": f"第 {i} 幕",
            "beats": [{"id": "b01", "lines": [{"text": f"第 {i} 幕清晰口播。"}]}],
        }
        for i in range(1, num_scenes + 1)
    ]
    save_script(
        VideoScript.model_validate({"meta": {"title": "Phase C API 测试"}, "scenes": scenes}),
        pdir / "script.yaml",
    )


class TestPhaseCWebApi(unittest.TestCase):
    def test_series_presets_derive_and_get_series(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(root_dir=root)
            client = app.test_client()
            self.assertEqual(
                client.post("/api/projects", json={"slug": "src-doc", "project_type": "markdown"}).status_code,
                201,
            )
            pdir = root / "projects" / "src-doc"
            _write_script(pdir, num_scenes=2)

            fake_series = types.ModuleType("factory.series")
            fake_presets = [
                {
                    "key": "short_9x16",
                    "label": "60 秒竖屏短视频",
                    "suffix": "short",
                    "aspect_ratio": "9:16",
                    "theme": "editorial-paper",
                    "skill_id": "social-short",
                    "target_duration_sec": 45,
                    "bgm": "warm-piano",
                    "sfx": True,
                    "style": "podcast",
                    "desc": "极速钩子 + 强对比指标",
                },
                {
                    "key": "exec_16x9",
                    "label": "高管决策汇报",
                    "suffix": "exec",
                    "aspect_ratio": "16:9",
                    "theme": "biz-light",
                    "skill_id": "exec-briefing",
                    "target_duration_sec": 150,
                    "bgm": "minimal-doc",
                    "sfx": False,
                    "style": "brief",
                    "desc": "结论先行 + 指标对照",
                },
            ]
            fake_series.SERIES_VARIANT_PRESETS = fake_presets

            fake_series_obj = {
                "series_id": "ser-001",
                "parent_slug": "src-doc",
                "role": "parent",
                "variant_key": "source",
                "variant_label": "母本",
                "members": [
                    {
                        "slug": "src-doc",
                        "title": "Phase C API 测试",
                        "role": "parent",
                        "variant_key": "source",
                        "variant_label": "母本",
                        "aspect_ratio": "16:9",
                        "has_script": True,
                        "has_video": False,
                        "qa_passed": None,
                    },
                    {
                        "slug": "src-doc-short",
                        "title": "Phase C API 测试（竖屏版）",
                        "role": "child",
                        "variant_key": "short_9x16",
                        "variant_label": "60 秒竖屏短视频",
                        "aspect_ratio": "9:16",
                        "has_script": True,
                        "has_video": False,
                        "qa_passed": None,
                    },
                ],
            }

            def fake_derive(root_dir, source_slug, variant_keys, *, config, generate_scripts=True, mode="auto"):
                meta_fp = Path(root_dir) / "projects" / source_slug / "work" / "series_meta.json"
                meta_fp.parent.mkdir(parents=True, exist_ok=True)
                meta_fp.write_text(json.dumps({"series_id": "ser-001"}), encoding="utf-8")
                return {
                    "series_id": "ser-001",
                    "parent_slug": source_slug,
                    "created": [{"slug": f"{source_slug}-short", "variant_key": k} for k in variant_keys],
                    "series": fake_series_obj,
                }

            fake_series.derive_series_variants = fake_derive
            fake_series.get_project_series = (
                lambda root_dir, slug: fake_series_obj
                if (Path(root_dir) / "projects" / slug / "work" / "series_meta.json").is_file()
                else None
            )

            with patch.dict(sys.modules, {"factory.series": fake_series}):
                r_presets = client.get("/api/series/presets")
                self.assertEqual(r_presets.status_code, 200)
                self.assertEqual([p["key"] for p in r_presets.get_json()["presets"]], ["short_9x16", "exec_16x9"])

                # Empty variants rejected
                self.assertEqual(
                    client.post("/api/projects/src-doc/derive-series", json={"variants": []}).status_code,
                    400,
                )
                # Invalid mode rejected
                self.assertEqual(
                    client.post("/api/projects/src-doc/derive-series", json={"variants": ["short_9x16"], "mode": "bad"}).status_code,
                    400,
                )
                # Before derivation -> None
                self.assertIsNone(client.get("/api/projects/src-doc/series").get_json()["series"])

                r_der = client.post(
                    "/api/projects/src-doc/derive-series",
                    json={"variants": ["short_9x16"], "mode": "rule", "generate_scripts": True},
                )
                self.assertEqual(r_der.status_code, 201, r_der.get_json())
                self.assertEqual(r_der.get_json()["series_id"], "ser-001")

                # GET /series and _project_detail both surface series lineage
                self.assertEqual(client.get("/api/projects/src-doc/series").get_json()["series"]["series_id"], "ser-001")
                detail = client.get("/api/projects/src-doc").get_json()
                self.assertEqual(detail["series"]["series_id"], "ser-001")
                self.assertEqual(len(detail["series"]["members"]), 2)

    def test_visual_critic_route_and_scene_diagnostics_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(root_dir=root)
            client = app.test_client()
            client.post("/api/projects", json={"slug": "vc-empty", "project_type": "markdown"})
            self.assertEqual(client.post("/api/projects/vc-empty/visual-critic", json={}).status_code, 404)

            client.post("/api/projects", json={"slug": "vc-demo", "project_type": "markdown"})
            pdir = root / "projects" / "vc-demo"
            _write_script(pdir, num_scenes=3)

            fake_critic = types.ModuleType("factory.visual_critic")

            def fake_critique(project_dir, *, config=None, use_vlm=True):
                report = {
                    "score": 82,
                    "mode": "heuristic",
                    "summary": "整体清晰，建议在第 2 页增加图表对比。",
                    "suggestions": [
                        {
                            "scene_id": "s02",
                            "severity": "warn",
                            "dimension": "monotony",
                            "issue": "连续两页使用相同要点卡片模板",
                            "action": "可改为 metric_chart 或 quote_excerpt",
                        },
                        {
                            "scene_id": "s03",
                            "severity": "error",
                            "dimension": "density",
                            "issue": "单页信息密度偏高",
                            "action": "精简为 3 个核心要点",
                        },
                    ],
                    "contact_sheet_present": False,
                    "vlm_note": "无总览图，已使用确定性巡检",
                    "checked_at": "2026-12-25T15:30:00Z",
                }
                work = Path(project_dir) / "work"
                work.mkdir(parents=True, exist_ok=True)
                (work / "visual_critic.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
                return report

            fake_critic.critique_contact_sheet = fake_critique
            with patch.dict(sys.modules, {"factory.visual_critic": fake_critic}):
                res = client.post("/api/projects/vc-demo/visual-critic", json={"use_vlm": False})
                self.assertEqual(res.status_code, 200, res.get_json())
                self.assertEqual(res.get_json()["score"], 82)
                self.assertEqual(res.get_json()["mode"], "heuristic")

            detail = client.get("/api/projects/vc-demo").get_json()
            self.assertEqual(detail["visual_critic"]["score"], 82)
            s2_diags = detail["scene_diagnostics"].get("s02", [])
            s3_diags = detail["scene_diagnostics"].get("s03", [])
            self.assertTrue(any(d["code"] == "visual_critic" and d["level"] == "warn" for d in s2_diags))
            self.assertTrue(any(d["code"] == "visual_critic" and d["level"] == "error" for d in s3_diags))
            self.assertIn("s02", detail["needs_attention_scene_ids"])
            self.assertIn("s03", detail["needs_attention_scene_ids"])

    def test_step3_zero_menu_bloat_static_invariants(self):
        html = (REPO_ROOT / "factory" / "web" / "static" / "index.html").read_text(encoding="utf-8")
        # Strictly 4 sidebar menus preserved
        for nav_id in ("nav-works", "nav-queue", "nav-assets", "nav-settings"):
            self.assertIn(f'id="{nav_id}"', html)
        self.assertEqual(html.count('class="nav-item'), 4)
        # Phase C Step 3 hooks present
        for el_id in (
            "series-derive-card",
            "series-members-bar",
            "series-variant-chips",
            "btn-derive-series",
            "btn-run-visual-critic",
            "visual-critic-box",
        ):
            self.assertIn(f'id="{el_id}"', html)
        # Zero duplicate theme/aspect/voice pickers inside Step 3 panel
        export_start = html.index('id="step-panel-export"')
        export_end = html.index('id="view-queue"')
        export_html = html[export_start:export_end]
        for forbidden in ('id="ps-theme-select"', 'id="ps-aspect-select"', 'id="edit-voice-select"'):
            self.assertNotIn(forbidden, export_html)


if __name__ == "__main__":
    unittest.main()
