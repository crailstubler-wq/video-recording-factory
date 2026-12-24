import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from factory.config import FactoryConfig
from factory.ppt_narrator import generate_ppt_course_narration
from factory.renderer import _build_video_encoder_args
from factory.schema import VideoScript, load_script
from factory.skill_registry import get_skill, list_skills, recommend_skill

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_config(root: Path) -> FactoryConfig:
    (root / ".env").write_text(
        "LLM_MODE=openai_compat\nLLM_API_KEY=sk-test-highlight\nLLM_MODEL=deepseek-chat\n",
        encoding="utf-8",
    )
    return FactoryConfig.from_root(root)


def _write_project(root: Path, script_dict: dict, structure_dict: dict) -> tuple[Path, VideoScript]:
    proj = root / "projects" / "demo"
    (proj / "work").mkdir(parents=True, exist_ok=True)
    (proj / "work" / "ppt_structure.json").write_text(
        json.dumps(structure_dict, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    script = VideoScript.model_validate(script_dict)
    return proj, script


class TestHighlightOnlyMode(unittest.TestCase):
    def setUp(self) -> None:
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("VOLC_", "EDGE_", "VIDEO_FACTORY_", "LLM_", "DASHSCOPE_"))
        }
        self._env_patcher = patch.dict(os.environ, clean_env, clear=True)
        self._env_patcher.start()

    def tearDown(self) -> None:
        self._env_patcher.stop()

    def test_highlight_only_locks_manual_edits_tts_text_and_validates_elements(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _make_config(root)

            script_dict = {
                "meta": {"title": "企业安全审批课程", "fps": 30},
                "scenes": [
                    {
                        "id": "s01",
                        "template": "slide_deck",
                        "title": "权限控制矩阵",
                        "slide_image": "work/slides/slide_01.png",
                        "beats": [
                            {
                                "id": "b01",
                                "reveal_index": 0,
                                "target": "overview",
                                "lines": [
                                    {
                                        "text": "审批只控制创建，不控制查询。（手工精修稿）",
                                        "tts_text": "审批只控制创建，不控制查询。",
                                    }
                                ],
                            },
                            {
                                "id": "b02",
                                "reveal_index": 1,
                                "lines": [
                                    {"text": "右侧查询接口走独立审计链路。", "tts_text": ""}
                                ],
                            },
                        ],
                    },
                    {
                        "id": "s02",
                        "template": "slide_deck",
                        "title": "无元素截图页",
                        "slide_image": "work/slides/slide_02.png",
                        "beats": [
                            {
                                "id": "b01",
                                "spotlight": {"x": 10.0, "y": 10.0, "w": 20.0, "h": 20.0},
                                "lines": [{"text": "这页展示真实客户现场架构截图。", "tts_text": "这页展示真实客户现场架构截图"}],
                            }
                        ],
                    },
                ],
            }
            structure_dict = {
                "slides": [
                    {
                        "scene_id": "s01",
                        "has_notes": True,
                        "notes": "旧版 PPT 备注，绝不允许覆盖用户手工修改的当前讲稿。",
                        "elements": [
                            {
                                "id": "el_01",
                                "kind": "title",
                                "text": "权限控制矩阵",
                                "bbox": {"x": 5.0, "y": 4.0, "w": 60.0, "h": 10.0},
                            },
                            {
                                "id": "el_create",
                                "kind": "text",
                                "text": "创建审批节点",
                                "bbox": {"x": 12.0, "y": 30.0, "w": 30.0, "h": 25.0},
                            },
                            {
                                "id": "el_query",
                                "kind": "chart",
                                "text": "查询审计链路",
                                "bbox": {"x": 55.0, "y": 30.0, "w": 32.0, "h": 28.0},
                            },
                        ],
                    },
                    {
                        "scene_id": "s02",
                        "has_notes": True,
                        "notes": "现场截图备注",
                        "elements": [],
                    },
                ]
            }
            proj, script = _write_project(root, script_dict, structure_dict)

            # LLM returns valid el_create for s01/b01, tries cross-slide/nonexistent ID for s02,
            # and even attempts to inject rewritten lines & fake beat_id (must all be ignored)
            ai_reply = {
                "scenes": [
                    {
                        "id": "s01",
                        "highlights": [
                            {
                                "beat_id": "b01",
                                "focus_element": "el_create",
                                "lines": ["企图篡改的台词"],
                            },
                            {
                                "beat_id": "b02",
                                "focus_element": "el_nonexistent",
                            },
                            {
                                "beat_id": "b99_fake",
                                "focus_element": "el_query",
                            },
                        ],
                    },
                    {
                        "id": "s02",
                        "highlights": [
                            {
                                # Cross-slide ID from s01 must be rejected on s02
                                "beat_id": "b01",
                                "focus_element": "el_create",
                            }
                        ],
                    },
                ]
            }
            fake_resp = MagicMock(status_code=200)
            fake_resp.json.return_value = {
                "choices": [{"message": {"content": json.dumps(ai_reply, ensure_ascii=False)}}]
            }
            progress_events = []

            with patch("factory.ai_polish.httpx.post", return_value=fake_resp) as mock_post:
                updated, summary = generate_ppt_course_narration(
                    script,
                    proj,
                    config=cfg,
                    notes_policy="highlight_only",
                    on_progress=lambda done, total, msg: progress_events.append((done, total, msg)),
                )
                sent_prompt = mock_post.call_args.kwargs["json"]["messages"][1]["content"]
                self.assertIn("el_create", sent_prompt)
                self.assertIn('"bbox"', sent_prompt)
                self.assertIn("审批只控制创建，不控制查询。（手工精修稿）", sent_prompt)
                self.assertNotIn("旧版 PPT 备注", sent_prompt)

            # Summary checks
            self.assertEqual(summary["generated_scenes"], 0)
            self.assertEqual(summary["highlighted_scenes"], 1)
            self.assertEqual(summary["spotlights_added"], 1)
            self.assertTrue(summary["locked_lines_verified"])
            self.assertEqual(len(progress_events), 1)
            self.assertEqual(progress_events[0][:2], (2, 2))

            # Verbatim lock checks (order, beats, text, tts_text, non-spotlight beat fields)
            self.assertEqual([s.id for s in updated.scenes], ["s01", "s02"])
            self.assertEqual(len(updated.scenes[0].beats), 2)
            self.assertEqual(updated.scenes[0].beats[0].id, "b01")
            self.assertEqual(updated.scenes[0].beats[0].reveal_index, 0)
            self.assertEqual(updated.scenes[0].beats[0].target, "overview")
            self.assertEqual(
                updated.scenes[0].beats[0].lines[0].text,
                "审批只控制创建，不控制查询。（手工精修稿）",
            )
            self.assertEqual(
                updated.scenes[0].beats[0].lines[0].tts_text,
                "审批只控制创建，不控制查询。",
            )
            self.assertEqual(
                updated.scenes[0].beats[1].lines[0].text,
                "右侧查询接口走独立审计链路。",
            )
            self.assertEqual(
                updated.scenes[1].beats[0].lines[0].text,
                "这页展示真实客户现场架构截图。",
            )
            self.assertEqual(
                updated.scenes[1].beats[0].lines[0].tts_text,
                "这页展示真实客户现场架构截图",
            )

            # Spotlight geometry & unknown/cross-slide rejection checks
            spot_b01 = updated.scenes[0].beats[0].spotlight
            self.assertIsNotNone(spot_b01)
            self.assertAlmostEqual(spot_b01.x, 10.5, delta=0.1)
            self.assertAlmostEqual(spot_b01.y, 28.5, delta=0.1)
            self.assertAlmostEqual(spot_b01.w, 33.0, delta=0.1)
            self.assertAlmostEqual(spot_b01.h, 28.0, delta=0.1)

            self.assertIsNone(updated.scenes[0].beats[1].spotlight)
            # s02 had stale spotlight before, cross-slide el_create rejected -> None
            self.assertIsNone(updated.scenes[1].beats[0].spotlight)

            # Persisted script.yaml matches updated verbatim
            reloaded = load_script(proj / "script.yaml")
            self.assertEqual(reloaded.scenes[0].beats[0].lines[0].text, "审批只控制创建，不控制查询。（手工精修稿）")
            self.assertIsNotNone(reloaded.scenes[0].beats[0].spotlight)

    def test_highlight_only_null_and_title_elements_stay_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _make_config(root)
            script_dict = {
                "meta": {"title": "标题过滤测试", "fps": 30},
                "scenes": [
                    {
                        "id": "s01",
                        "template": "slide_deck",
                        "title": "封面页",
                        "slide_image": "work/slides/slide_01.png",
                        "beats": [
                            {"id": "b01", "lines": [{"text": "欢迎来到本节课程。"}]},
                            {"id": "b02", "lines": [{"text": "今天我们讨论核心架构。"}]},
                        ],
                    }
                ],
            }
            structure_dict = {
                "slides": [
                    {
                        "scene_id": "s01",
                        "has_notes": False,
                        "elements": [
                            {
                                "id": "el_title",
                                "kind": "title",
                                "text": "封面主标题",
                                "bbox": {"x": 10.0, "y": 20.0, "w": 80.0, "h": 15.0},
                            }
                        ],
                    }
                ]
            }
            proj, script = _write_project(root, script_dict, structure_dict)
            ai_reply = {
                "scenes": [
                    {
                        "id": "s01",
                        "highlights": [
                            {"beat_id": "b01", "focus_element": None},
                            {"beat_id": "b02", "focus_element": "el_title"},
                        ],
                    }
                ]
            }
            fake_resp = MagicMock(status_code=200)
            fake_resp.json.return_value = {
                "choices": [{"message": {"content": json.dumps(ai_reply, ensure_ascii=False)}}]
            }
            with patch("factory.ai_polish.httpx.post", return_value=fake_resp):
                updated, summary = generate_ppt_course_narration(
                    script, proj, config=cfg, notes_policy="highlight_only"
                )
            self.assertEqual(summary["highlighted_scenes"], 0)
            self.assertEqual(summary["spotlights_added"], 0)
            self.assertTrue(summary["locked_lines_verified"])
            self.assertIsNone(updated.scenes[0].beats[0].spotlight)
            self.assertIsNone(updated.scenes[0].beats[1].spotlight)

    def test_highlight_only_reports_progress_across_multiple_batches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _make_config(root)
            scenes = []
            slides = []
            for i in range(1, 9):
                sid = f"s{i:02d}"
                scenes.append(
                    {
                        "id": sid,
                        "template": "slide_deck",
                        "title": f"第 {i} 页",
                        "slide_image": f"work/slides/slide_{i:02d}.png",
                        "beats": [{"id": "b01", "lines": [{"text": f"第 {i} 页固定讲解。"}]}],
                    }
                )
                slides.append(
                    {
                        "scene_id": sid,
                        "has_notes": True,
                        "elements": [
                            {
                                "id": f"el_{i:02d}",
                                "kind": "text",
                                "text": f"要点 {i}",
                                "bbox": {"x": 20.0, "y": 25.0, "w": 40.0, "h": 30.0},
                            }
                        ],
                    }
                )
            proj, script = _write_project(root, {"meta": {"title": "多批次测试"}, "scenes": scenes}, {"slides": slides})

            batch1 = {
                "scenes": [
                    {"id": f"s{i:02d}", "highlights": [{"beat_id": "b01", "focus_element": f"el_{i:02d}"}]}
                    for i in range(1, 7)
                ]
            }
            batch2 = {
                "scenes": [
                    {"id": f"s{i:02d}", "highlights": [{"beat_id": "b01", "focus_element": f"el_{i:02d}"}]}
                    for i in range(7, 9)
                ]
            }
            resp1 = MagicMock(status_code=200)
            resp1.json.return_value = {"choices": [{"message": {"content": json.dumps(batch1)}}]}
            resp2 = MagicMock(status_code=200)
            resp2.json.return_value = {"choices": [{"message": {"content": json.dumps(batch2)}}]}

            progress_events = []
            with patch("factory.ai_polish.httpx.post", side_effect=[resp1, resp2]):
                updated, summary = generate_ppt_course_narration(
                    script,
                    proj,
                    config=cfg,
                    notes_policy="highlight_only",
                    on_progress=lambda done, total, msg: progress_events.append((done, total, msg)),
                )

            self.assertEqual(summary["highlighted_scenes"], 8)
            self.assertEqual(summary["spotlights_added"], 8)
            self.assertTrue(summary["locked_lines_verified"])
            self.assertEqual([(d, t) for d, t, _ in progress_events], [(6, 8), (8, 8)])
            for i, sc in enumerate(updated.scenes, start=1):
                self.assertEqual(sc.beats[0].lines[0].text, f"第 {i} 页固定讲解。")
                self.assertIsNotNone(sc.beats[0].spotlight)

    def test_preserve_notes_no_regression_and_invalid_policy_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _make_config(root)
            script_dict = {
                "meta": {"title": "回归检查"},
                "scenes": [
                    {
                        "id": "s01",
                        "template": "slide_deck",
                        "title": "有备注页",
                        "slide_image": "work/slides/slide_01.png",
                        "beats": [{"id": "b01", "lines": [{"text": "原备注台词。"}]}],
                    },
                    {
                        "id": "s02",
                        "template": "slide_deck",
                        "title": "无备注页",
                        "slide_image": "work/slides/slide_02.png",
                        "beats": [{"id": "b01", "lines": [{"text": "占位台词。"}]}],
                    },
                ],
            }
            structure_dict = {
                "slides": [
                    {"scene_id": "s01", "has_notes": True, "notes": "原备注台词。", "elements": []},
                    {
                        "scene_id": "s02",
                        "has_notes": False,
                        "elements": [
                            {
                                "id": "el_02",
                                "kind": "chart",
                                "text": "转化率 42%",
                                "bbox": {"x": 40.0, "y": 25.0, "w": 45.0, "h": 40.0},
                            }
                        ],
                    },
                ]
            }
            proj, script = _write_project(root, script_dict, structure_dict)

            with self.assertRaises(ValueError):
                generate_ppt_course_narration(script, proj, config=cfg, notes_policy="invalid_policy")

            ai_reply = {
                "scenes": [
                    {
                        "id": "s02",
                        "beats": [
                            {
                                "id": "b01",
                                "focus_element": "el_02",
                                "lines": ["请看图表，转化率达到了百分之四十二。"],
                            }
                        ],
                    }
                ]
            }
            fake_resp = MagicMock(status_code=200)
            fake_resp.json.return_value = {
                "choices": [{"message": {"content": json.dumps(ai_reply, ensure_ascii=False)}}]
            }
            progress_events = []
            with patch("factory.ai_polish.httpx.post", return_value=fake_resp):
                updated, summary = generate_ppt_course_narration(
                    script,
                    proj,
                    config=cfg,
                    notes_policy="preserve_notes",
                    on_progress=lambda done, total, msg: progress_events.append((done, total, msg)),
                )

            self.assertEqual(summary["generated_scenes"], 1)
            self.assertEqual(summary["preserved_notes_scenes"], 1)
            self.assertEqual(summary["spotlights_added"], 1)
            self.assertEqual(progress_events[0][:2], (1, 1))
            self.assertEqual(updated.scenes[0].beats[0].lines[0].text, "原备注台词。")
            self.assertEqual(updated.scenes[1].beats[0].lines[0].text, "请看图表，转化率达到了百分之四十二。")
            self.assertIsNotNone(updated.scenes[1].beats[0].spotlight)


class TestRendererStaticBitrateOptimization(unittest.TestCase):
    def test_videotoolbox_bitrate_distinguishes_static_slide_deck_from_dynamic_scenes(self):
        static_args = _build_video_encoder_args("h264_videotoolbox", {"template": "slide_deck"}, video_frames=[])
        self.assertEqual(
            static_args,
            ["-c:v", "h264_videotoolbox", "-b:v", "2800k", "-maxrate", "4500k", "-bufsize", "6000k"],
        )

        animated_slide_args = _build_video_encoder_args(
            "h264_videotoolbox",
            {"template": "slide_deck"},
            video_frames=[Path("/tmp/frame_000001.jpg")],
        )
        self.assertEqual(animated_slide_args, ["-c:v", "h264_videotoolbox", "-b:v", "5M"])

        dynamic_scene_args = _build_video_encoder_args("h264_videotoolbox", {"template": "flow"}, video_frames=None)
        self.assertEqual(dynamic_scene_args, ["-c:v", "h264_videotoolbox", "-b:v", "5M"])

        sw_args = _build_video_encoder_args("libx264", {"template": "slide_deck"}, video_frames=[])
        self.assertEqual(sw_args, ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18"])


class TestSkillRegistry(unittest.TestCase):
    def test_list_and_get_builtin_skills(self):
        skills = list_skills(REPO_ROOT)
        ids = [s["id"] for s in skills]
        self.assertIn("ppt-lecture", ids)
        self.assertIn("knowledge-explainer", ids)

        ppt = get_skill(REPO_ROOT, "ppt-lecture")
        self.assertIsNotNone(ppt)
        self.assertEqual(ppt["version"], "1.0.0")
        self.assertEqual(ppt["constraints"]["source_visual"], "locked")
        self.assertEqual(ppt["constraints"]["narration"], "preserve_when_locked")
        self.assertIn("annotate_beats", ppt["tools"]["allow"])
        self.assertIn("locked_text_unchanged", ppt["quality_gates"])
        self.assertTrue(ppt["has_guide"])
        self.assertIn("highlight_only", ppt["guide_markdown"])

        # Versioned lookup & miss checks
        self.assertIsNotNone(get_skill(REPO_ROOT, "ppt-lecture@1.0.0"))
        self.assertIsNone(get_skill(REPO_ROOT, "ppt-lecture@9.9.9"))
        self.assertIsNone(get_skill(REPO_ROOT, "nonexistent-skill"))

        explainer = get_skill(REPO_ROOT, "knowledge-explainer")
        self.assertIsNotNone(explainer)
        self.assertEqual(explainer["version"], "1.0.0")
        self.assertIn("md", explainer["inputs"]["accepted"])
        self.assertIn("direct_script", explainer["tools"]["allow"])
        self.assertTrue(explainer["has_guide"])
        self.assertTrue(len(explainer["guide_markdown"]) > 50)

    def test_list_skills_returns_empty_when_dir_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(list_skills(Path(tmp)), [])
            self.assertIsNone(get_skill(Path(tmp), "ppt-lecture"))

    def test_recommend_skill_routing(self):
        rec_pptx = recommend_skill({"files": ["ai_security_course.pptx"], "has_notes": True})
        self.assertEqual(rec_pptx["skill_id"], "ppt-lecture")
        self.assertEqual(rec_pptx["confidence"], "high")
        self.assertIn("knowledge-explainer", rec_pptx["alternatives"])
        self.assertIsNotNone(rec_pptx["skill"])

        rec_locked = recommend_skill({"files": ["slides.pdf"], "source_visual_locked": True})
        self.assertEqual(rec_locked["skill_id"], "ppt-lecture")

        rec_pdf_slide = recommend_skill({"files": ["q4_deck.pdf"], "intent": "保留原画和备注讲稿录制课程"})
        self.assertEqual(rec_pdf_slide["skill_id"], "ppt-lecture")

        rec_md = recommend_skill({"files": ["architecture.md", "notes.txt"], "intent": "做一期技术科普讲解"})
        self.assertEqual(rec_md["skill_id"], "knowledge-explainer")
        self.assertEqual(rec_md["confidence"], "high")
        self.assertIn("ppt-lecture", rec_md["alternatives"])

        rec_pdf_report = recommend_skill({"files": ["annual_report.pdf"], "intent": "根据报告做图解科普解读"})
        self.assertEqual(rec_pdf_report["skill_id"], "knowledge-explainer")

        rec_default = recommend_skill({})
        self.assertEqual(rec_default["skill_id"], "knowledge-explainer")


if __name__ == "__main__":
    unittest.main()
