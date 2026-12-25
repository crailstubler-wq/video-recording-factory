import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from factory.config import FactoryConfig
from factory.schema import VideoScript, load_script, save_script
from factory.series import (
    SERIES_VARIANT_PRESETS,
    derive_series_variants,
    get_project_series,
)
from factory.visual_critic import critique_contact_sheet


class TestSeriesDerivation(unittest.TestCase):
    def test_derive_series_variants_shares_inputs_and_prunes_deleted_child(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = FactoryConfig.from_root(root)
            src_dir = root / "projects" / "llm-report"
            (src_dir / "inputs").mkdir(parents=True)
            (src_dir / "inputs" / "report.md").write_text(
                "# 大模型降本报告\n\n## 核心结论\n- 推理成本下降 40%\n- 延迟降低 25%\n\n## 风险限制\n- 例外：仅限内网部署。\n",
                encoding="utf-8",
            )
            (src_dir / "ingested_context.md").write_text("已解析上下文", encoding="utf-8")

            self.assertEqual([p["key"] for p in SERIES_VARIANT_PRESETS], ["short_9x16", "editorial_9x16", "exec_16x9", "arch_16x9"])

            res = derive_series_variants(
                root,
                "llm-report",
                ["short_9x16", "exec_16x9"],
                config=cfg,
                generate_scripts=True,
                mode="rule",
            )
            self.assertTrue(res["series_id"])
            self.assertEqual(res["parent_slug"], "llm-report")
            self.assertEqual(len(res["created"]), 2)

            short_slug = res["created"][0]["slug"]
            exec_slug = res["created"][1]["slug"]
            short_dir = root / "projects" / short_slug
            exec_dir = root / "projects" / exec_slug

            # Shared inputs content matches parent
            src_bytes = (src_dir / "inputs" / "report.md").read_bytes()
            self.assertEqual((short_dir / "inputs" / "report.md").read_bytes(), src_bytes)
            self.assertEqual((exec_dir / "inputs" / "report.md").read_bytes(), src_bytes)

            # Distinct script & launch_config settings per variant
            short_sc = load_script(short_dir / "script.yaml")
            self.assertEqual(short_sc.meta.aspect_ratio, "9:16")
            self.assertEqual(short_sc.meta.theme, "editorial-paper")
            self.assertEqual(short_sc.meta.bgm, "warm-piano")
            self.assertTrue(short_sc.meta.sfx)
            self.assertEqual(short_sc.meta.target_duration_sec, 45)
            short_meta = json.loads((short_dir / "work" / "project_meta.json").read_text(encoding="utf-8"))
            self.assertEqual(short_meta["skill_id"], "social-short")

            exec_sc = load_script(exec_dir / "script.yaml")
            self.assertEqual(exec_sc.meta.aspect_ratio, "16:9")
            self.assertEqual(exec_sc.meta.theme, "biz-light")
            self.assertEqual(exec_sc.meta.bgm, "minimal-doc")
            self.assertFalse(exec_sc.meta.sfx)
            self.assertEqual(exec_sc.meta.target_duration_sec, 150)
            exec_meta = json.loads((exec_dir / "work" / "project_meta.json").read_text(encoding="utf-8"))
            self.assertEqual(exec_meta["skill_id"], "exec-briefing")

            # Series query from both parent and child returns all 3 members
            parent_series = get_project_series(root, "llm-report")
            self.assertEqual([m["slug"] for m in parent_series["members"]], ["llm-report", short_slug, exec_slug])
            child_series = get_project_series(root, exec_slug)
            self.assertEqual(child_series["series_id"], parent_series["series_id"])
            self.assertEqual(child_series["role"], "child")
            self.assertEqual(len(child_series["members"]), 3)

            # Deleting a child auto-prunes it cleanly from series members
            shutil.rmtree(exec_dir)
            after_delete = get_project_series(root, "llm-report")
            self.assertEqual([m["slug"] for m in after_delete["members"]], ["llm-report", short_slug])


class TestVisualCritic(unittest.TestCase):
    def _write_dense_monotonous_project(self, pdir: Path) -> None:
        (pdir / "output").mkdir(parents=True, exist_ok=True)
        (pdir / "work").mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (640, 360), color=(244, 239, 230)).save(pdir / "output" / "contact_sheet.jpg", format="JPEG")
        script = VideoScript.model_validate(
            {
                "meta": {"title": "巡检测试", "theme": "editorial-paper", "aspect_ratio": "9:16"},
                "scenes": [
                    {
                        "id": "s01",
                        "template": "bullets",
                        "title": "要点一",
                        "items": [{"title": f"条目{i}"} for i in range(6)],
                        "beats": [{"id": "b01", "lines": [{"text": "这一幕塞了很多要点。"}]}],
                    },
                    {
                        "id": "s02",
                        "template": "bullets",
                        "title": "要点二",
                        "items": [{"title": "A"}],
                        "beats": [{"id": "b01", "lines": [{"text": "连续第二幕要点。"}]}],
                    },
                    {
                        "id": "s03",
                        "template": "bullets",
                        "title": "要点三",
                        "items": [{"title": "B"}],
                        "beats": [{"id": "b01", "lines": [{"text": "连续第三幕要点。"}]}],
                    },
                ],
            }
        )
        save_script(script, pdir / "script.yaml")
        (pdir / "output" / "qa_report.json").write_text(
            json.dumps(
                {
                    "passed": True,
                    "checks": {
                        "visual_pace": {
                            "passed": True,
                            "status": "slow_pace_warning",
                            "weak_segments": [{"start_sec": 0.0, "end_sec": 9.0, "duration_sec": 9.0, "scene_id": "s01"}],
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

    def test_heuristic_critic_and_vlm_success_and_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdir = root / "projects" / "critic-ep"
            self._write_dense_monotonous_project(pdir)

            # 1. Pure heuristic pass detects monotony + density + slow_pace_warning
            h_res = critique_contact_sheet(pdir, config=None, use_vlm=False)
            self.assertEqual(h_res["mode"], "heuristic")
            self.assertTrue(h_res["contact_sheet_present"])
            self.assertLess(h_res["score"], 100)
            dims = {s["dimension"] for s in h_res["suggestions"]}
            self.assertIn("variety", dims)
            self.assertIn("density", dims)
            self.assertIn("pacing", dims)
            self.assertTrue((pdir / "work" / "visual_critic.json").is_file())

            # Configure OpenAI-compatible VLM env
            (root / ".env").write_text(
                "LLM_MODE=openai_compat\nLLM_API_KEY=sk-test\nLLM_BASE_URL=https://example.invalid/v1\nLLM_MODEL=gpt-vision-stub\n",
                encoding="utf-8",
            )
            cfg = FactoryConfig.from_root(root)

            # 2. Mocked VLM success -> mode="vlm"
            ok_resp = MagicMock()
            ok_resp.status_code = 200
            ok_resp.json.return_value = {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "score": 88,
                                    "summary": "整体暖纸风格统一，第 2 幕建议增加图表对比。",
                                    "suggestions": [
                                        {
                                            "scene_id": "s02",
                                            "severity": "warn",
                                            "dimension": "variety",
                                            "issue": "与前页版式相似",
                                            "action": "切换为 metric_chart",
                                        }
                                    ],
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            }
            with patch("factory.visual_critic.httpx.post", return_value=ok_resp):
                v_res = critique_contact_sheet(pdir, config=cfg, use_vlm=True)
            self.assertEqual(v_res["mode"], "vlm")
            self.assertEqual(v_res["score"], 88)
            self.assertEqual(v_res["suggestions"][0]["scene_id"], "s02")

            # 3. Non-vision HTTP 400 fallback -> mode="heuristic", no crash!
            bad_resp = MagicMock()
            bad_resp.status_code = 400
            with patch("factory.visual_critic.httpx.post", return_value=bad_resp):
                fb_res = critique_contact_sheet(pdir, config=cfg, use_vlm=True)
            self.assertEqual(fb_res["mode"], "heuristic")
            self.assertIn("自动使用确定性视觉巡检", fb_res["vlm_note"])
            self.assertEqual(fb_res["score"], h_res["score"])


if __name__ == "__main__":
    unittest.main()
