import unittest
from pathlib import Path

from factory.ai_director import ALLOWED_DIRECTOR_TEMPLATES, _build_director_prompt, _sanitize_ai_scenes
from factory.renderer import is_frame_active
from factory.schema import SceneTimeline
from factory.skill_registry import recommend_skill

BUILTIN_CUTAWAY_PRESETS = (
    "ac_heat_pump",
    "jet_engine",
    "heart_circulation",
    "mechanical_watch",
    "chip_transistor",
)


class TestCutawayPipelineE2E(unittest.TestCase):
    def test_is_frame_active_continuous_animation_flag(self):
        tl = SceneTimeline.model_validate(
            {
                "scene_id": "s01",
                "scene_index": 0,
                "start_sample": 0,
                "end_sample": 72000,
                "start_ms": 0,
                "end_ms": 3000,
                "duration_ms": 3000,
                "frame_count": 90,
                "audio_path": "work/scenes_audio/s01.wav",
                "beats": [
                    {
                        "beat_id": "b01",
                        "beat_index": 0,
                        "local_start_ms": 100,
                        "local_end_ms": 2800,
                        "anim_end_ms": 500,
                    }
                ],
                "subtitles": [],
            }
        )
        # Normal static-reuse mode skips settled frames (e.g. frame 40 @ 30fps = 1333ms)
        self.assertFalse(is_frame_active(40, 30, tl))
        self.assertFalse(is_frame_active(60, 30, tl, continuous_animation=False))
        # Continuous 3D cutaway mode marks every single frame active
        self.assertTrue(all(is_frame_active(i, 30, tl, continuous_animation=True) for i in range(tl.frame_count)))

    def test_director_accepts_and_sanitizes_cutaway_3d(self):
        self.assertIn("cutaway_3d", ALLOWED_DIRECTOR_TEMPLATES)
        prompt = _build_director_prompt(
            project_name="ac-demo",
            brief="3D 剖面讲解空调制冷原理",
            style="lecture",
            aspect_ratio="9:16",
            docs=[("inputs/ac.md", "空调通过蒸发器吸热、冷凝器放热搬运热量。")],
            images=[],
        )
        self.assertIn("18 类动态图文模板", prompt)
        self.assertIn("cutaway_3d", prompt)
        self.assertIn("ac_heat_pump", prompt)

        cleaned = _sanitize_ai_scenes(
            [
                {
                    "id": "s01",
                    "template": "cutaway_3d",
                    "title": "蒸发器吸热",
                    "cutaway_preset": "AC_Heat_Pump",
                    "cutaway_stage": 9,  # clamped to 5
                    "cutaway_spec": {
                        "shell_label": "室内机外壳",
                        "peel_from": 0.0,
                        "peel_to": 1.0,
                        "camera": {"yaw_from": -20, "yaw_to": 10},
                        "nodes": [{"id": "evap", "label": "蒸发器"}, "bad-item"],
                        "flows": [{"from": "in", "to": "out", "role": "cold"}],
                        "evil_key": "should-be-dropped",
                    },
                    "beats": [{"id": "b01", "lines": ["空调并不是制造冷气。"]}],
                },
                {
                    "id": "s02",
                    "template": "cutaway_3d",
                    "cutaway_preset": "../escape",  # invalid -> stripped
                    "cutaway_stage": True,  # bool -> stripped
                    "cutaway_spec": "not-a-dict",  # non-dict -> stripped
                    "beats": [{"id": "b01", "lines": ["看下一阶段。"]}],
                },
            ],
            valid_images=set(),
            valid_sources={"inputs/ac.md"},
        )
        self.assertEqual(cleaned[0]["template"], "cutaway_3d")
        self.assertEqual(cleaned[0]["cutaway_preset"], "ac_heat_pump")
        self.assertEqual(cleaned[0]["cutaway_stage"], 5)
        self.assertNotIn("evil_key", cleaned[0]["cutaway_spec"])
        self.assertEqual(len(cleaned[0]["cutaway_spec"]["nodes"]), 1)
        self.assertEqual(cleaned[0]["cutaway_spec"]["nodes"][0]["id"], "evap")
        self.assertEqual(len(cleaned[0]["cutaway_spec"]["flows"]), 1)

        self.assertNotIn("cutaway_preset", cleaned[1])
        self.assertNotIn("cutaway_stage", cleaned[1])
        self.assertNotIn("cutaway_spec", cleaned[1])

    def test_store_js_contains_cutaway_3d_template(self):
        store_js = (Path(__file__).resolve().parent.parent / "factory" / "web" / "static" / "store.js").read_text(
            encoding="utf-8"
        )
        self.assertIn('"cutaway_3d"', store_js)
        self.assertIn("3D 剖面动画", store_js)

    def test_director_and_app_js_expose_all_five_builtin_presets(self):
        prompt = _build_director_prompt(
            project_name="gallery",
            brief="3D 剖面原理科普",
            style="lecture",
            aspect_ratio="9:16",
            docs=[("inputs/src.md", "内部工作原理拆解。")],
            images=[],
        )
        for pid in BUILTIN_CUTAWAY_PRESETS:
            with self.subTest(preset=pid):
                self.assertIn(pid, prompt)
                cleaned = _sanitize_ai_scenes(
                    [
                        {
                            "id": "s01",
                            "template": "cutaway_3d",
                            "cutaway_preset": pid,
                            "cutaway_stage": 3,
                            "beats": [{"id": "b01", "lines": ["讲解核心机制。"]}],
                        }
                    ],
                    valid_images=set(),
                    valid_sources={"inputs/src.md"},
                )
                self.assertEqual(cleaned[0]["cutaway_preset"], pid)

        app_js = (Path(__file__).resolve().parent.parent / "factory" / "web" / "static" / "app.js").read_text(
            encoding="utf-8"
        )
        for pid in (*BUILTIN_CUTAWAY_PRESETS, "custom"):
            self.assertIn(f'value="{pid}"', app_js)

    def test_recommend_skill_routes_new_cutaway_topics_without_breaking_existing_routes(self):
        repo_root = Path(__file__).resolve().parent.parent
        for intent in (
            "喷气式涡扇发动机原理",
            "人体心脏血液双循环",
            "机械表擒纵机构原理",
            "芯片 MOSFET 晶体管如何做 0 和 1 开关",
        ):
            with self.subTest(intent=intent):
                rec = recommend_skill({"files": ["note.md"], "intent": intent}, root_dir=repo_root)
                self.assertEqual(rec["skill_id"], "cutaway-science", rec)

        # Ensure existing specialized skills are NOT broken by new triggers
        self.assertEqual(
            recommend_skill({"files": ["arch.md"], "intent": "深入拆解分布式系统技术架构与源码原理"}, root_dir=repo_root)["skill_id"],
            "tech-architecture",
        )
        self.assertEqual(
            recommend_skill({"files": ["topic.md"], "intent": "视频号竖屏杂志科普"}, root_dir=repo_root)["skill_id"],
            "editorial-science",
        )


if __name__ == "__main__":
    unittest.main()
