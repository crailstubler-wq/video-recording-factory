import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from factory.config import FactoryConfig, ResolvedVoice, VoiceRegistry
from factory.schema import (
    SpokenLine,
    SpotlightRect,
    TimelineManifest,
    VideoScript,
    load_script,
    save_script,
)


class TestConfigAndSchema(unittest.TestCase):
    def setUp(self) -> None:
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("VOLC_", "EDGE_", "VIDEO_FACTORY_"))
        }
        patcher = mock.patch.dict(os.environ, clean_env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_profile_resolution_free_draft_pro_and_cloned(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_file = root / ".env"
            env_file.write_text(
                "VOLC_API_KEY=test-volc-key\n"
                "VOLC_DEFAULT_SPEAKER=zh_female_vv_uranus_bigtts\n",
                encoding="utf-8",
            )
            registry = VoiceRegistry(root / "voices" / "profiles.json")
            registry.register(
                alias="my-voice",
                speaker_id="custom_kunli_v1",
                resource_id="seed-icl-2.0",
                is_postpaid_custom=True,
                confirmed_for_production=False,
                demo_audio_path="",
            )
            cfg = FactoryConfig.from_root(root)

            free_v = cfg.resolve_voice(profile="free", explicit_voice="")
            self.assertEqual(free_v.provider, "edge")
            self.assertEqual(free_v.voice, "zh-CN-YunxiNeural")

            draft_v = cfg.resolve_voice(profile="draft", explicit_voice="")
            self.assertEqual(draft_v.provider, "macos_say")

            pro_v = cfg.resolve_voice(profile="pro", explicit_voice="")
            self.assertEqual(pro_v.provider, "volcengine")
            self.assertEqual(pro_v.resource_id, "seed-tts-2.0")

            # Unconfirmed postpaid custom clone must raise PermissionError before production TTS
            with self.assertRaises(PermissionError):
                cfg.resolve_voice(profile="my-voice", explicit_voice="")

            registry.confirm("my-voice")
            clone_v = cfg.resolve_voice(profile="my-voice", explicit_voice="")
            self.assertEqual(clone_v.provider, "volcengine")
            self.assertEqual(clone_v.voice, "custom_kunli_v1")
            self.assertEqual(clone_v.resource_id, "seed-icl-2.0")

    def test_postpaid_guard_and_registry_lookup_across_all_volcengine_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            registry = VoiceRegistry(root / "voices" / "profiles.json")

            # Invalid path-unsafe or empty aliases must fail fast
            for bad_alias in ("", "   ", "../evil", "my/voice", "-leading", "bad space"):
                with self.assertRaises(ValueError):
                    registry.register(alias=bad_alias, speaker_id="custom_01")

            # Register mixed-case alias with custom resource_id and unconfirmed postpaid flag
            registry.register(
                alias="My-Voice",
                speaker_id="custom_kunli_v1",
                resource_id="seed-icl-2.0-custom",
                is_postpaid_custom=True,
                confirmed_for_production=False,
            )
            self.assertIsNotNone(registry.get("my-voice"))
            self.assertIsNotNone(registry.get("MY-VOICE"))
            found = registry.find_by_speaker_id("custom_kunli_v1")
            self.assertIsNotNone(found)
            self.assertEqual(found["alias"], "My-Voice")

            cfg = FactoryConfig.from_root(root)

            # None of the volcengine entry points may bypass the postpaid confirmation guard
            with self.assertRaises(PermissionError):
                cfg.resolve_voice(profile="my-voice")
            with self.assertRaises(PermissionError):
                cfg.resolve_voice(profile="my-voice", explicit_provider="volcengine")
            with self.assertRaises(PermissionError):
                cfg.resolve_voice(
                    profile="free",
                    explicit_provider="VOLCENGINE",
                    explicit_voice="custom_kunli_v1",
                )
            with self.assertRaises(PermissionError):
                cfg.resolve_voice(profile="pro", explicit_voice="custom_kunli_v1")

            # Case-insensitive confirm unlocks all paths and preserves entry's resource_id
            registry.confirm("my-voice")

            with mock.patch.object(
                cfg.registry, "load_all", wraps=cfg.registry.load_all
            ) as spy_load:
                v_by_profile_override = cfg.resolve_voice(
                    profile="MY-VOICE", explicit_provider="volcengine"
                )
                self.assertEqual(spy_load.call_count, 1)
            self.assertEqual(v_by_profile_override.voice, "custom_kunli_v1")
            self.assertEqual(v_by_profile_override.resource_id, "seed-icl-2.0-custom")

            with mock.patch.object(
                cfg.registry, "load_all", wraps=cfg.registry.load_all
            ) as spy_load:
                v_by_pro_explicit_voice = cfg.resolve_voice(
                    profile="pro", explicit_voice="custom_kunli_v1"
                )
                self.assertEqual(spy_load.call_count, 1)
            self.assertEqual(v_by_pro_explicit_voice.voice, "custom_kunli_v1")
            self.assertEqual(v_by_pro_explicit_voice.resource_id, "seed-icl-2.0-custom")

            v_by_provider_explicit_voice = cfg.resolve_voice(
                explicit_provider="volcengine", explicit_voice="custom_kunli_v1"
            )
            self.assertEqual(v_by_provider_explicit_voice.resource_id, "seed-icl-2.0-custom")

    def test_dotenv_export_blank_fallback_and_os_environ_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text(
                "EDGE_DEFAULT_VOICE=\n"
                "VOLC_DEFAULT_SPEAKER=   \n"
                'VOLC_RESOURCE_ID=""\n'
                'export VOLC_API_KEY="exported-volc-key"\n'
                "export\tVOLC_CLONE_RESOURCE_ID='seed-icl-custom'\n",
                encoding="utf-8",
            )
            cfg = FactoryConfig.from_root(root)

            # export prefix parsed cleanly
            self.assertEqual(cfg.get("VOLC_API_KEY"), "exported-volc-key")
            self.assertEqual(cfg.get("VOLC_CLONE_RESOURCE_ID"), "seed-icl-custom")

            # Blank KEY= values fall back to defaults instead of returning ""
            self.assertEqual(
                cfg.get("EDGE_DEFAULT_VOICE", "zh-CN-YunxiNeural"),
                "zh-CN-YunxiNeural",
            )
            self.assertEqual(cfg.resolve_voice(profile="free").voice, "zh-CN-YunxiNeural")
            pro_v = cfg.resolve_voice(profile="pro")
            self.assertEqual(pro_v.voice, "zh_female_vv_uranus_bigtts")
            self.assertEqual(pro_v.resource_id, "seed-tts-2.0")

            # os.environ overrides .env; blank os.environ does not clobber .env and falls back to default when .env is also blank
            with mock.patch.dict(
                os.environ,
                {
                    "EDGE_DEFAULT_VOICE": "zh-CN-XiaoxiaoNeural",
                    "VOLC_API_KEY": "env-override-key",
                    "VOLC_CLONE_RESOURCE_ID": "   ",
                    "VOLC_DEFAULT_SPEAKER": "   ",
                },
                clear=False,
            ):
                cfg_override = FactoryConfig.from_root(root)
                self.assertEqual(cfg_override.get("VOLC_API_KEY"), "env-override-key")
                self.assertEqual(
                    cfg_override.get("VOLC_CLONE_RESOURCE_ID"), "seed-icl-custom"
                )
                self.assertEqual(
                    cfg_override.resolve_voice(profile="free").voice,
                    "zh-CN-XiaoxiaoNeural",
                )
                self.assertEqual(
                    cfg_override.resolve_voice(profile="pro").voice,
                    "zh_female_vv_uranus_bigtts",
                )

    def test_script_schema_validates_all_templates_and_rejects_bad_aspect(self):
        raw = {
            "meta": {
                "title": "架构演进测试",
                "aspect_ratio": "16:9",
                "fps": 30,
                "theme": "tech-dark",
                "tts": {"profile": "free", "speed": 1.0},
            },
            "scenes": [
                {
                    "id": "s01",
                    "template": "slide_deck",
                    "slide_image": "work/ppt_slides/slide_001.png",
                    "framing": "safe",
                    "beats": [
                        {
                            "id": "b01",
                            "spotlight": {"x": 10, "y": 20, "w": 50, "h": 40},
                            "lines": [{"text": "第一页原版幻灯片讲解测试。"}],
                        }
                    ],
                },
                {
                    "id": "s02",
                    "template": "bullets",
                    "title": "三大核心原则",
                    "items": [
                        {"title": "采样级对齐", "detail": "24kHz PCM 零漂移", "badge": "01"}
                    ],
                    "beats": [
                        {
                            "id": "b01",
                            "reveal_index": 0,
                            "lines": [{"text": "所有音频按真实采样点对齐。"}],
                        }
                    ],
                },
            ],
        }
        script = VideoScript.model_validate(raw)
        self.assertEqual(script.meta.dimensions, (1920, 1080))
        self.assertEqual(len(script.scenes), 2)

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "script.yaml"
            save_script(script, p)
            reloaded = load_script(p)
            self.assertEqual(reloaded.scenes[0].beats[0].spotlight.w, 50)

        raw["meta"]["aspect_ratio"] = "4:3"
        with self.assertRaises(ValueError):
            VideoScript.model_validate(raw)

    def test_all_nine_templates_and_9_16_vertical_dimensions(self):
        beat = [{"id": "b01", "lines": [{"text": "测试口播文本。"}]}]
        scenes = [
            {
                "id": "s01",
                "template": "slide_deck",
                "slide_image": "slides/01.png",
                "beats": beat,
            },
            {"id": "s02", "template": "hero", "title": "开场标题", "beats": beat},
            {
                "id": "s03",
                "template": "section",
                "chapter_number": "01",
                "title": "章节标题",
                "chapters": ["第一章", "第二章"],
                "beats": beat,
            },
            {
                "id": "s04",
                "template": "bullets",
                "items": [{"title": "要点一"}],
                "beats": beat,
            },
            {
                "id": "s05",
                "template": "split_media",
                "media_path": "assets/demo.png",
                "media_side": "left",
                "beats": beat,
            },
            {
                "id": "s06",
                "template": "flow",
                "items": [{"title": "步骤一"}, {"title": "步骤二"}],
                "beats": beat,
            },
            {
                "id": "s07",
                "template": "comparison",
                "rows": [{"dimension": "延迟", "left": "500ms", "right": "20ms"}],
                "beats": beat,
            },
            {
                "id": "s08",
                "template": "quote_code",
                "code": "print('ok')",
                "code_lang": "python",
                "beats": [{"id": "b01", "highlight_lines": [1], "lines": [{"text": "代码高亮。"}]}],
            },
            {
                "id": "s09",
                "template": "summary",
                "items": [{"title": "总结一"}],
                "beats": beat,
            },
        ]
        raw = {
            "meta": {
                "title": "竖屏九模板全覆盖",
                "aspect_ratio": "9:16",
                "fps": 60,
                "theme": "warm-paper",
            },
            "scenes": scenes,
        }
        script = VideoScript.model_validate(raw)
        self.assertEqual(script.meta.dimensions, (1080, 1920))
        self.assertEqual(len(script.scenes), 9)

    def test_scene_id_uniqueness_path_safety_and_fps_divisor_validation(self):
        beat = [{"id": "b01", "lines": [{"text": "台词"}]}]

        # Path-unsafe or empty Scene.id rejected
        for bad_id in ("", "../s01", "s01/sub", "-s01", "s 01"):
            with self.assertRaises(ValueError):
                VideoScript.model_validate(
                    {
                        "meta": {"title": "非法场景ID"},
                        "scenes": [{"id": bad_id, "template": "hero", "beats": beat}],
                    }
                )

        # Duplicate scene.id across scenes rejected
        with self.assertRaises(ValueError):
            VideoScript.model_validate(
                {
                    "meta": {"title": "重复场景ID"},
                    "scenes": [
                        {"id": "s01", "template": "hero", "beats": beat},
                        {"id": "s01", "template": "summary", "beats": beat},
                    ],
                }
            )

        # fps values that do not divide 24000Hz fail fast
        for bad_fps in (29, 31, 45, 59):
            with self.assertRaises(ValueError):
                VideoScript.model_validate(
                    {
                        "meta": {"title": "非法帧率", "fps": bad_fps},
                        "scenes": [{"id": "s01", "template": "hero", "beats": beat}],
                    }
                )

        # Valid divisors of 24000 in [24, 60] succeed
        for good_fps in (24, 25, 30, 40, 48, 50, 60):
            s = VideoScript.model_validate(
                {
                    "meta": {"title": "合法帧率", "fps": good_fps},
                    "scenes": [{"id": "s01_valid-1", "template": "hero", "beats": beat}],
                }
            )
            self.assertEqual(s.meta.fps, good_fps)

    def test_template_and_line_validation_errors(self):
        # slide_deck missing slide_image
        with self.assertRaises(ValueError):
            VideoScript.model_validate(
                {
                    "meta": {"title": "缺失图片"},
                    "scenes": [
                        {
                            "id": "s01",
                            "template": "slide_deck",
                            "beats": [{"id": "b01", "lines": [{"text": "台词"}]}],
                        }
                    ],
                }
            )

        # split_media missing media_path
        with self.assertRaises(ValueError):
            VideoScript.model_validate(
                {
                    "meta": {"title": "缺失媒体"},
                    "scenes": [
                        {
                            "id": "s01",
                            "template": "split_media",
                            "beats": [{"id": "b01", "lines": [{"text": "台词"}]}],
                        }
                    ],
                }
            )

        # Empty spoken line text
        with self.assertRaises(ValueError):
            SpokenLine(text="   ")

        line_override = SpokenLine(text="24kHz", tts_text="二十四千赫兹")
        self.assertEqual(line_override.effective_tts_text, "二十四千赫兹")
        line_blank_tts = SpokenLine(text="24kHz", tts_text="   ")
        self.assertEqual(line_blank_tts.effective_tts_text, "24kHz")

        # Out-of-bounds spotlight rect
        with self.assertRaises(ValueError):
            SpotlightRect(x=0, y=0, w=0, h=50)
        with self.assertRaises(ValueError):
            SpotlightRect(x=105, y=0, w=10, h=10)

    def test_explicit_provider_env_clone_and_unknown_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text(
                'VOLC_CLONE_SPEAKER_ID="S_env_clone_01"\n',
                encoding="utf-8",
            )
            cfg = FactoryConfig.from_root(root)

            # Env fallback for my-voice when registry has no entry
            env_clone = cfg.resolve_voice(profile="my-voice")
            self.assertEqual(
                env_clone,
                ResolvedVoice(
                    profile="my-voice",
                    provider="volcengine",
                    voice="S_env_clone_01",
                    resource_id="seed-icl-2.0",
                ),
            )

            # Explicit provider auto-detects ICL resource_id for S_ speakers
            explicit_icl = cfg.resolve_voice(
                explicit_provider="volcengine",
                explicit_voice="S_custom_123",
            )
            self.assertEqual(explicit_icl.resource_id, "seed-icl-2.0")

            # Register my-voice and verify unknown profile still raises ValueError
            cfg.registry.register(alias="my-voice", speaker_id="S_reg_01")
            with self.assertRaises(ValueError):
                cfg.resolve_voice(profile="nonexistent-profile")

            # Confirm nonexistent alias raises KeyError
            with self.assertRaises(KeyError):
                cfg.registry.confirm("nonexistent-alias")

    def test_timeline_manifest_schema(self):
        manifest = TimelineManifest.model_validate(
            {
                "total_samples": 48000,
                "total_duration_ms": 2000,
                "total_frames": 60,
                "voice_summary": {"profile": "free", "provider": "edge"},
                "scenes": [
                    {
                        "scene_id": "s01",
                        "scene_index": 0,
                        "start_sample": 0,
                        "end_sample": 48000,
                        "start_ms": 0,
                        "end_ms": 2000,
                        "duration_ms": 2000,
                        "frame_count": 60,
                        "audio_path": "work/audio/s01.wav",
                        "beats": [
                            {
                                "beat_id": "b01",
                                "beat_index": 0,
                                "local_start_ms": 250,
                                "local_end_ms": 1650,
                                "anim_end_ms": 550,
                            }
                        ],
                        "subtitles": [
                            {
                                "index": 1,
                                "text": "测试字幕",
                                "global_start_ms": 250,
                                "global_end_ms": 1650,
                                "local_start_ms": 250,
                                "local_end_ms": 1650,
                            }
                        ],
                    }
                ],
            }
        )
        self.assertEqual(manifest.sample_rate, 24000)
        self.assertEqual(manifest.scenes[0].frame_count, 60)


if __name__ == "__main__":
    unittest.main()
