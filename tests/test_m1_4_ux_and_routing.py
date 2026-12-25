import json
import tempfile
import unittest
from pathlib import Path

from factory.project_manifest import load_project_manifest, record_narration_lock
from factory.schema import VideoScript, save_script
from factory.skill_registry import recommend_skill, save_skill
from factory.stage_gate import confirm_stage
from factory.web.server import create_app


def _write_basic_script(
    pdir: Path,
    *,
    num_scenes: int = 4,
    first_line: str = "欢迎来到课程。",
    speed: float = 1.0,
    theme: str = "tech-dark",
    evidence=None,
) -> VideoScript:
    scenes = []
    for i in range(1, num_scenes + 1):
        sc = {
            "id": f"s{i:02d}",
            "template": "hero" if i == 1 else "bullets",
            "title": f"第 {i} 幕",
            "beats": [
                {
                    "id": "b01",
                    "lines": [{"text": first_line if i == 1 else f"第 {i} 幕内容。"}],
                }
            ],
        }
        if i == 1 and evidence is not None:
            sc["evidence"] = evidence
        scenes.append(sc)
    script = VideoScript.model_validate(
        {
            "meta": {
                "title": "M1.4 测试课程",
                "theme": theme,
                "aspect_ratio": "16:9",
                "tts": {"profile": "draft", "speed": speed},
            },
            "scenes": scenes,
        }
    )
    save_script(script, pdir / "script.yaml")
    return script


class TestM14DynamicSkillRouting(unittest.TestCase):
    def test_recommend_skill_routes_builtins_editorial_and_custom_skills(self):
        # 1. PPTX -> ppt-lecture
        r_ppt = recommend_skill({"files": ["lesson01.pptx"], "has_notes": True})
        self.assertEqual(r_ppt["skill_id"], "ppt-lecture")
        self.assertEqual(r_ppt["confidence"], "high")
        self.assertIn("knowledge-explainer", r_ppt["alternatives"])
        self.assertIsNotNone(r_ppt["skill"])

        # 2. Generic MD -> knowledge-explainer (even with "技术科普")
        r_md = recommend_skill({"files": ["guide.md"], "intent": "做一期技术科普讲解"})
        self.assertEqual(r_md["skill_id"], "knowledge-explainer")

        # 3. 视频号竖屏科普 -> editorial-science
        r_ed = recommend_skill({"files": ["topic.md"], "intent": "做一条视频号竖屏杂志感科普讲解"})
        self.assertEqual(r_ed["skill_id"], "editorial-science")
        self.assertEqual(r_ed["confidence"], "high")
        self.assertIn("knowledge-explainer", r_ed["alternatives"])

        # 4. 9:16 portrait + 科普 -> editorial-science
        r_ed2 = recommend_skill({"intent": "热点科普解读", "aspect_ratio": "9:16"})
        self.assertEqual(r_ed2["skill_id"], "editorial-science")

        # 5. PPTX overrides editorial intent because visual source is locked
        r_ppt_override = recommend_skill({"files": ["deck.pptx"], "intent": "竖屏科普讲解"})
        self.assertEqual(r_ppt_override["skill_id"], "ppt-lecture")

        # 6. Custom uploaded skill scored dynamically from triggers / name / description / accepted ext
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Copy builtins alongside custom skill
            import shutil

            repo_skills = Path(__file__).resolve().parent.parent / "skills"
            shutil.copytree(repo_skills, root / "skills")
            save_skill(
                root,
                {
                    "id": "incident-review",
                    "name": "线上故障复盘讲解",
                    "version": "1.0.0",
                    "description": "面向 SRE 事故根因分析与时间线复盘视频",
                    "triggers": ["postmortem", "故障复盘"],
                    "inputs": {"accepted": ["md", "txt"]},
                    "constraints": {"source_visual": "generated_from_templates", "narration": "creative_with_evidence"},
                    "tools": {"allow": ["ingest_docs", "direct_script", "render"]},
                    "outputs": ["mp4"],
                    "quality_gates": ["full_decode"],
                    "guide_markdown": "# 故障复盘规范",
                },
            )
            r_custom = recommend_skill(
                {"files": ["sev1.md"], "intent": "把这份线上故障复盘整理成讲解视频"},
                root_dir=root,
            )
            self.assertEqual(r_custom["skill_id"], "incident-review")
            self.assertEqual(r_custom["confidence"], "high")
            self.assertIn("knowledge-explainer", r_custom["alternatives"])

            # Generic unrelated markdown must NOT be hijacked by custom skill
            r_generic = recommend_skill(
                {"files": ["architecture.md"], "intent": "根据文档做技术图解讲解"},
                root_dir=root,
            )
            self.assertEqual(r_generic["skill_id"], "knowledge-explainer")


class TestM14ServerAPIs(unittest.TestCase):
    def test_recommend_defaults_returns_smart_params_without_creating_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(root_dir=root)
            client = app.test_client()

            # Editorial portrait
            r_ed = client.post(
                "/api/projects/recommend-defaults",
                json={"intent": "视频号竖屏杂志科普讲解", "filenames": ["llm_hallucination.md"]},
            )
            self.assertEqual(r_ed.status_code, 200)
            d_ed = r_ed.get_json()
            self.assertEqual(d_ed["skill_id"], "editorial-science")
            self.assertEqual(d_ed["aspect_ratio"], "9:16")
            self.assertEqual(d_ed["theme"], "editorial-paper")
            self.assertEqual(d_ed["project_type"], "markdown")
            self.assertTrue(d_ed["suggested_slug"])
            self.assertTrue(d_ed["title_hint"])
            self.assertIn("alternatives", d_ed)

            # Architecture blueprint
            r_bp = client.post(
                "/api/projects/recommend-defaults",
                json={"intent": "16:9 分布式系统架构蓝图拆解"},
            )
            self.assertEqual(r_bp.status_code, 200)
            d_bp = r_bp.get_json()
            self.assertEqual(d_bp["aspect_ratio"], "16:9")
            self.assertEqual(d_bp["theme"], "blueprint-tech")

            # PPT deck
            r_ppt = client.post(
                "/api/projects/recommend-defaults",
                json={"filenames": ["Q4_Review.pptx"], "has_notes": True},
            )
            self.assertEqual(r_ppt.status_code, 200)
            d_ppt = r_ppt.get_json()
            self.assertEqual(d_ppt["skill_id"], "ppt-lecture")
            self.assertEqual(d_ppt["project_type"], "ppt")
            self.assertEqual(d_ppt["aspect_ratio"], "16:9")
            self.assertEqual(d_ppt["theme"], "tech-dark")

            # Confirm zero project dirs were created on disk
            projects_dir = root / "projects"
            if projects_dir.exists():
                self.assertEqual(list(projects_dir.iterdir()), [])

    def test_impact_preview_lock_preservation_rerender_pct_and_neighbor_invalidation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(root_dir=root)
            client = app.test_client()

            pdir = root / "projects" / "imp-proj"
            pdir.mkdir(parents=True, exist_ok=True)
            script = _write_basic_script(pdir, num_scenes=4, first_line="原始开场白。", speed=1.0)
            record_narration_lock(pdir, script, reason="highlight_only")
            confirm_stage(pdir, "script")
            confirm_stage(pdir, "voice")
            self.assertTrue(load_project_manifest(pdir)["narration_lock"]["active"])

            # 1. Speed & spotlight only edit -> preserves lock, voice_reconfirm_needed=True, 1/4=25% changed
            cand1 = script.model_dump()
            cand1["meta"]["tts"]["speed"] = 1.15
            cand1["scenes"][0]["beats"][0]["spotlight"] = {"x": 10, "y": 20, "w": 30, "h": 25}
            r1 = client.post("/api/projects/imp-proj/impact-preview", json={"script": cand1})
            self.assertEqual(r1.status_code, 200, r1.get_json())
            d1 = r1.get_json()
            self.assertFalse(d1["narration_lock_will_clear"])
            self.assertFalse(d1["spoken_lines_changed"])
            self.assertEqual(d1["changed_scenes"], ["s01"])
            self.assertEqual(d1["visual_only_scenes"], ["s01"])
            self.assertEqual(d1["reused_count"], 3)
            self.assertEqual(d1["changed_count"], 1)
            self.assertEqual(d1["estimated_rerender_pct"], 25)
            self.assertTrue(d1["voice_reconfirm_needed"])
            self.assertTrue(d1["script_reconfirm_needed"])

            # 2. Text edit on scene 2 -> clears narration_lock, 1/4=25% changed
            cand2 = script.model_dump()
            cand2["scenes"][1]["beats"][0]["lines"][0]["text"] = "修改后的第二幕讲稿。"
            r2 = client.post("/api/projects/imp-proj/impact-preview", json={"script": cand2})
            self.assertEqual(r2.status_code, 200)
            d2 = r2.get_json()
            self.assertTrue(d2["narration_lock_will_clear"])
            self.assertTrue(d2["spoken_lines_changed"])
            self.assertEqual(d2["spoken_changed_scenes"], ["s02"])
            self.assertEqual(d2["reused_count"], 3)
            self.assertEqual(d2["estimated_rerender_pct"], 25)

            # 3. Slide-deck image change invalidates neighbor scene with transition
            ppt_dir = root / "projects" / "imp-ppt"
            ppt_dir.mkdir(parents=True, exist_ok=True)
            ppt_script = {
                "meta": {"title": "PPT", "transition": "fade", "tts": {"profile": "draft", "speed": 1.0}},
                "scenes": [
                    {"id": "s01", "template": "slide_deck", "title": "P1", "slide_image": "work/ppt_slides/slide_01.png", "transition": "auto", "beats": [{"id": "b01", "lines": [{"text": "一"}]}]},
                    {"id": "s02", "template": "slide_deck", "title": "P2", "slide_image": "work/ppt_slides/slide_02.png", "transition": "fade", "beats": [{"id": "b01", "lines": [{"text": "二"}]}]},
                    {"id": "s03", "template": "slide_deck", "title": "P3", "slide_image": "work/ppt_slides/slide_03.png", "transition": "none", "beats": [{"id": "b01", "lines": [{"text": "三"}]}]},
                ],
            }
            save_script(VideoScript.model_validate(ppt_script), ppt_dir / "script.yaml")
            cand_ppt = json.loads(json.dumps(ppt_script))
            cand_ppt["scenes"][0]["slide_image"] = "work/ppt_slides/slide_01_v2.png"
            r_ppt = client.post("/api/projects/imp-ppt/impact-preview", json={"script": cand_ppt})
            self.assertEqual(r_ppt.status_code, 200)
            d_ppt = r_ppt.get_json()
            self.assertEqual(d_ppt["changed_scenes"], ["s01", "s02"])
            self.assertEqual(d_ppt["reused_scenes"], ["s03"])

    def test_scene_diagnostics_surfaces_long_lines_hidden_indices_and_ungrounded_claims(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(root_dir=root)
            client = app.test_client()

            pdir = root / "projects" / "diag-proj"
            (pdir / "work").mkdir(parents=True, exist_ok=True)
            (pdir / "output").mkdir(parents=True, exist_ok=True)

            long_line = "这是一句非常非常长超过二十八个汉字用于触发长句诊断提示的测试台词内容。"
            _write_basic_script(pdir, num_scenes=3, first_line=long_line)

            # Write layout_audit.json with hidden_indices on s02 and below_floor on s03
            (pdir / "work" / "layout_audit.json").write_text(
                json.dumps(
                    {
                        "scenes": {
                            "s02": {
                                "ok": False,
                                "coverage": {"expected": 6, "visible": 1, "hidden_indices": [1, 2, 3, 4, 5], "ok": False},
                                "issues": ["内容覆盖不全：共 6 个要点，仅展示 1 个"],
                            },
                            "s03": {
                                "ok": True,
                                "caption_metrics": {"min_caption_px": 18, "floor_px": 24, "below_floor": True},
                                "caption_warnings": ["字幕缩小至 18px"],
                            },
                        }
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            # Write qa_report.json with ungrounded_claims on s03
            (pdir / "output" / "qa_report.json").write_text(
                json.dumps(
                    {
                        "passed": True,
                        "checks": {
                            "fact_grounding": {
                                "passed": True,
                                "status": "needs_review",
                                "ungrounded_claims": [
                                    {"scene_id": "s03", "claim": "73%", "raw": "73%"}
                                ],
                            }
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            res = client.get("/api/projects/diag-proj")
            self.assertEqual(res.status_code, 200)
            detail = res.get_json()
            diags = detail["scene_diagnostics"]

            self.assertEqual(detail["needs_attention_count"], 3)
            self.assertEqual(detail["needs_attention_scene_ids"], ["s01", "s02", "s03"])

            s1_codes = {d["code"] for d in diags["s01"]}
            self.assertIn("long_line", s1_codes)

            s2_codes = {d["code"] for d in diags["s02"]}
            self.assertIn("hidden_items", s2_codes)
            self.assertTrue(any(d["level"] == "error" for d in diags["s02"]))

            s3_codes = {d["code"] for d in diags["s03"]}
            self.assertIn("caption_below_floor", s3_codes)
            self.assertIn("ungrounded_claim", s3_codes)


if __name__ == "__main__":
    unittest.main()
