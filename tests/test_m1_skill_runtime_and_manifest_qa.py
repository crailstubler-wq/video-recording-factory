import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from factory.ai_director import generate_ai_script_from_inputs
from factory.ai_polish import polish_scene, polish_script
from factory.config import FactoryConfig
from factory.ppt_narrator import generate_ppt_course_narration
from factory.project_manifest import (
    load_project_manifest,
    record_narration_lock,
    record_ppt_baseline,
    refresh_project_manifest,
    verify_manifest_integrity,
)
from factory.schema import VideoScript, load_script, save_script
from factory.skill_registry import build_skill_runtime_context, install_skill_from_zip
from factory.web.server import create_app


class TestM1SkillRuntimeAndManifestQA(unittest.TestCase):
    def _install_custom_skill(self, root: Path, skill_id: str = "exec-brief") -> None:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                f"{skill_id}/skill.yaml",
                f"id: {skill_id}\n"
                "name: 高管 90 秒汇报\n"
                "version: 2.1.0\n"
                "description: 先给结论再给证据的高管汇报视频风格\n"
                "inputs:\n  accepted: [md, pdf, pptx]\n"
                "constraints:\n  source_visual: generated_from_templates\n  narration: creative_with_evidence\n"
                "tools:\n  allow: [ingest_docs, direct_script, polish_narration, synthesize_audio, build_timeline, render, qa]\n"
                "quality_gates: [grounded_facts_with_sources, synchronized_cues, full_decode]\n",
            )
            zf.writestr(
                f"{skill_id}/SKILL.md",
                "# 高管 90 秒汇报规范\n\n- 第一句话必须直接给出 ROI 与核心结论。\n- 严禁使用学术铺垫，单页不超过 3 个要点。\n",
            )
        install_skill_from_zip(root, buf.getvalue(), overwrite=True)

    def test_bound_skill_guide_injected_into_director_polish_and_ppt_narrator(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._install_custom_skill(root, "exec-brief")
            pdir = root / "projects" / "q4-report"
            (pdir / "inputs").mkdir(parents=True)
            (pdir / "inputs" / "report.md").write_text("# Q4 业绩\n\n成本下降 40%，效率提升 3 倍。", encoding="utf-8")

            refresh_project_manifest(
                pdir,
                skills_root=root,
                project_type="markdown",
                skill_id="exec-brief",
                skill_mode="manual",
            )
            cfg = FactoryConfig.from_root(root)

            # 1. Verify runtime context resolves custom SKILL.md
            ctx = build_skill_runtime_context(pdir, root_dir=root)
            self.assertIsNotNone(ctx)
            self.assertEqual(ctx["skill_id"], "exec-brief")
            self.assertEqual(ctx["version"], "2.1.0")
            self.assertIn("第一句话必须直接给出 ROI 与核心结论", ctx["prompt_block"])

            # 2. Verify ai_director injects SKILL.md into LLM prompt and records provenance
            captured_prompts = []
            fake_director_reply = json.dumps(
                {
                    "title": "Q4 降本增效总结",
                    "subtitle": "成本下降 40%",
                    "scenes": [
                        {
                            "id": "s01",
                            "template": "hero",
                            "title": "成本直降 40%",
                            "subtitle": "Q4 自动化落地成果",
                            "beats": [{"id": "b01", "lines": ["本季度核心结论：成本下降百分之四十。"]}],
                        }
                    ],
                },
                ensure_ascii=False,
            )

            def _fake_director_llm(prompt, _cfg):
                captured_prompts.append(prompt)
                return fake_director_reply

            with patch("factory.ai_director._call_llm_text", side_effect=_fake_director_llm):
                script = generate_ai_script_from_inputs(pdir, config=cfg, brief="给高管汇报")

            self.assertEqual(len(captured_prompts), 1)
            self.assertIn("exec-brief", captured_prompts[0])
            self.assertIn("第一句话必须直接给出 ROI 与核心结论", captured_prompts[0])

            # 3. Verify ai_polish (polish_scene & polish_script) injects SKILL.md into LLM prompt
            polish_prompts = []
            fake_polish_reply = json.dumps(
                {"scenes": [{"id": "s01", "beats": [{"id": "b01", "lines": ["直接看结论：本季成本大降四成。"]}]}]},
                ensure_ascii=False,
            )

            def _fake_polish_llm(prompt, _cfg):
                polish_prompts.append(prompt)
                return fake_polish_reply

            with patch("factory.ai_polish._call_llm_text", side_effect=_fake_polish_llm):
                polished = polish_scene(script, "s01", config=cfg, project_dir=pdir)
                polished = polish_script(polished, config=cfg, project_dir=pdir)

            self.assertEqual(len(polish_prompts), 2)
            for p_txt in polish_prompts:
                self.assertIn("第一句话必须直接给出 ROI 与核心结论", p_txt)

            manifest = load_project_manifest(pdir)
            actions = [r["action"] for r in manifest["skill_runs"]]
            self.assertEqual(actions, ["ai_director", "polish_scene", "polish_script"])

            # 4. Verify ppt_narrator highlight_only injects SKILL.md and activates narration lock
            ppt_proj = root / "projects" / "ppt-skill-test"
            (ppt_proj / "inputs").mkdir(parents=True)
            (ppt_proj / "work" / "ppt_slides").mkdir(parents=True)
            (ppt_proj / "work" / "ppt_slides" / "slide_001.png").write_bytes(b"png")
            (ppt_proj / "work" / "ppt_structure.json").write_text(
                json.dumps(
                    {
                        "source_file": "deck.pptx",
                        "slides": [
                            {
                                "scene_id": "s01",
                                "has_notes": True,
                                "notes": "审批只控制创建，不控制查询。",
                                "elements": [
                                    {"id": "el_01", "kind": "body", "text": "创建流程", "bbox": {"x": 10, "y": 30, "w": 35, "h": 25}}
                                ],
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            ppt_script = VideoScript.model_validate(
                {
                    "meta": {"title": "PPT 锁稿测试"},
                    "scenes": [
                        {
                            "id": "s01",
                            "template": "slide_deck",
                            "slide_image": "work/ppt_slides/slide_001.png",
                            "beats": [{"id": "b01", "lines": [{"text": "审批只控制创建，不控制查询。"}]}],
                        }
                    ],
                }
            )
            save_script(ppt_script, ppt_proj / "script.yaml")
            refresh_project_manifest(ppt_proj, skills_root=root, project_type="ppt", skill_id="exec-brief", skill_mode="manual")
            record_ppt_baseline(ppt_proj, ppt_script, skills_root=root)

            hl_prompts = []
            fake_hl_reply = json.dumps(
                {"scenes": [{"id": "s01", "highlights": [{"beat_id": "b01", "focus_element": "el_01"}]}]}
            )

            def _fake_hl_llm(prompt, _cfg):
                hl_prompts.append(prompt)
                return fake_hl_reply

            with patch("factory.ppt_narrator._call_llm_text", side_effect=_fake_hl_llm):
                updated_ppt, stats = generate_ppt_course_narration(
                    ppt_script, ppt_proj, config=cfg, notes_policy="highlight_only"
                )

            self.assertEqual(stats["skill_applied"], "exec-brief")
            self.assertIn("第一句话必须直接给出 ROI 与核心结论", hl_prompts[0])
            self.assertTrue(verify_manifest_integrity(ppt_proj, updated_ppt)["passed"])
            self.assertTrue(verify_manifest_integrity(ppt_proj, updated_ppt)["narration_lock_verified"])

    def test_manifest_qa_gate_blocks_source_tampering_slide_reorder_and_locked_text_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdir = root / "projects" / "strict-ppt"
            (pdir / "inputs").mkdir(parents=True)
            deck_file = pdir / "inputs" / "course.pptx"
            deck_file.write_bytes(b"original-pptx-bytes")

            script = VideoScript.model_validate(
                {
                    "meta": {"title": "严控课程"},
                    "scenes": [
                        {
                            "id": "s01",
                            "template": "slide_deck",
                            "slide_image": "work/ppt_slides/slide_001.png",
                            "beats": [{"id": "b01", "lines": [{"text": "严格锁定的原版备注。"}]}],
                        },
                        {
                            "id": "s02",
                            "template": "slide_deck",
                            "slide_image": "work/ppt_slides/slide_002.png",
                            "beats": [{"id": "b01", "lines": [{"text": "第二页锁定台词。"}]}],
                        },
                    ],
                }
            )
            save_script(script, pdir / "script.yaml")
            refresh_project_manifest(pdir, project_type="ppt", skill_id="ppt-lecture")
            record_ppt_baseline(pdir, script)
            record_narration_lock(pdir, script, reason="highlight_only")

            # Baseline passes cleanly
            ok_res = verify_manifest_integrity(pdir)
            self.assertTrue(ok_res["passed"], ok_res)
            self.assertTrue(ok_res["slide_order_verified"])
            self.assertTrue(ok_res["narration_lock_verified"])
            self.assertEqual(ok_res["sources_verified"], 1)

            # 1. Tamper locked narration -> hard fail
            mutated_text = script.model_copy(deep=True)
            mutated_text.scenes[0].beats[0].lines[0].text = "被偷偷篡改的讲稿！"
            res_text = verify_manifest_integrity(pdir, mutated_text)
            self.assertFalse(res_text["passed"])
            self.assertTrue(any("锁定讲稿" in e for e in res_text["errors"]))

            # 2. Tamper slide order -> hard fail
            mutated_order = script.model_copy(deep=True)
            mutated_order.scenes = [mutated_order.scenes[1], mutated_order.scenes[0]]
            res_order = verify_manifest_integrity(pdir, mutated_order)
            self.assertFalse(res_order["passed"])
            self.assertTrue(any("页序" in e for e in res_order["errors"]))

            # 3. Tamper locked PPTX source file -> hard fail
            deck_file.write_bytes(b"corrupted-pptx-bytes")
            res_src = verify_manifest_integrity(pdir, script)
            self.assertFalse(res_src["passed"])
            self.assertTrue(any("指纹不匹配" in e for e in res_src["errors"]))

    def test_manifest_api_endpoint_returns_source_hashes_and_skill_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(root_dir=root)
            client = app.test_client()

            self.assertEqual(
                client.post("/api/projects", json={"slug": "m1-api", "project_type": "markdown"}).status_code,
                201,
            )
            self.assertEqual(
                client.post(
                    "/api/projects/m1-api/save-markdown",
                    json={"filename": "spec.md", "content": "# 证据链测试\n\n- 源文件 SHA256 自动计算"},
                ).status_code,
                200,
            )
            res = client.get("/api/projects/m1-api/manifest")
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            self.assertEqual(data["skill_id"], "knowledge-explainer")
            self.assertEqual(len(data["sources"]), 1)
            self.assertEqual(len(data["sources"][0]["sha256"]), 64)


if __name__ == "__main__":
    unittest.main()
