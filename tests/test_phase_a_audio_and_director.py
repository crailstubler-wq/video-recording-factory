import array
import json
import math
import struct
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from factory.ai_director import _build_director_prompt, _sanitize_ai_scenes, generate_ai_script_from_inputs
from factory.assembler import assemble_final_videos
from factory.audio_fx import (
    SAMPLE_RATE,
    build_sfx_track_wav,
    generate_bgm_loop_wav,
    generate_transition_sfx_wav,
    render_ducked_bgm_wav,
)
from factory.config import FactoryConfig
from factory.qa import run_qa_checks
from factory.schema import TimelineManifest, VideoScript, save_script


def _read_pcm_floats(path: Path) -> list[float]:
    with wave.open(str(path), "rb") as wf:
        assert (wf.getnchannels(), wf.getsampwidth(), wf.getframerate(), wf.getcomptype()) == (1, 2, SAMPLE_RATE, "NONE")
        arr = array.array("h")
        arr.frombytes(wf.readframes(wf.getnframes()))
    return [s / 32767.0 for s in arr]


def _rms(samples: list[float]) -> float:
    if not samples:
        return 0.0
    return math.sqrt(sum(s * s for s in samples) / len(samples))


def _write_wav(path: Path, samples: list[float]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    arr = array.array("h", [max(-32767, min(32767, int(round(s * 32767.0)))) for s in samples])
    with wave.open(str(path), "wb") as wf:
        wf.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        wf.writeframes(arr.tobytes())


class TestAudioFXSynthesisAndDucking(unittest.TestCase):
    def test_all_bgm_presets_and_sfx_generate_clean_bounded_wavs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for preset in ("warm-piano", "tech-pulse", "minimal-doc"):
                out = root / f"{preset}.wav"
                generate_bgm_loop_wav(out, preset, loop_sec=4.0)
                self.assertTrue(out.is_file())
                samples = _read_pcm_floats(out)
                self.assertEqual(len(samples), 4 * SAMPLE_RATE)
                peak = max(abs(x) for x in samples)
                self.assertGreater(peak, 0.10, preset)
                self.assertLessEqual(peak, 0.96, preset)
                self.assertTrue(all(math.isfinite(x) for x in samples[:2000]))
                # Verify seamless loop boundary has no sharp click jump
                boundary_jump = abs(samples[0] - samples[-1])
                self.assertLess(boundary_jump, 0.08, f"{preset} jump={boundary_jump}")

            sfx_out = root / "sfx.wav"
            generate_transition_sfx_wav(sfx_out, style="soft_click")
            sfx_samples = _read_pcm_floats(sfx_out)
            self.assertAlmostEqual(len(sfx_samples) / SAMPLE_RATE, 0.09, places=2)
            sfx_peak = max(abs(x) for x in sfx_samples)
            self.assertGreater(sfx_peak, 0.02)
            # Peak must be <= -18 dBFS
            self.assertLessEqual(sfx_peak, 10 ** (-18.0 / 20.0), f"sfx_peak={sfx_peak}")

    def test_sidechain_ducking_lowers_bgm_energy_during_speech(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            loop_wav = root / "loop.wav"
            generate_bgm_loop_wav(loop_wav, "warm-piano", loop_sec=6.0)

            # 2s silence, then 2s loud speech-like sine tone, then 2s silence
            voice_samples = [0.0] * (2 * SAMPLE_RATE)
            voice_samples.extend(0.45 * math.sin(2.0 * math.pi * 220.0 * n / SAMPLE_RATE) for n in range(2 * SAMPLE_RATE))
            voice_samples.extend([0.0] * (2 * SAMPLE_RATE))
            voice_wav = root / "voice.wav"
            _write_wav(voice_wav, voice_samples)

            ducked_wav = root / "ducked.wav"
            render_ducked_bgm_wav(voice_wav, loop_wav, ducked_wav, bgm_volume=0.25)
            ducked = _read_pcm_floats(ducked_wav)

            # Measure steady-state pause (0.6s..1.8s) vs steady-state speech (2.5s..3.8s)
            rms_pause = _rms(ducked[int(0.6 * SAMPLE_RATE) : int(1.8 * SAMPLE_RATE)])
            rms_speech = _rms(ducked[int(2.5 * SAMPLE_RATE) : int(3.8 * SAMPLE_RATE)])
            self.assertGreater(rms_pause, 0.01)
            duck_db = 20.0 * math.log10(max(1e-6, rms_speech) / max(1e-6, rms_pause))
            self.assertLess(duck_db, -6.0, f"expected significant ducking, got {duck_db:.2f} dB")

    def test_sfx_track_places_hits_at_scene_boundaries_including_100_scenes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sfx_wav = root / "sfx.wav"
            generate_transition_sfx_wav(sfx_wav)
            scenes = []
            per_frames = 15  # 0.5s per scene
            per_samples = SAMPLE_RATE // 2
            for idx in range(100):
                s = idx * per_samples
                e = (idx + 1) * per_samples
                scenes.append(
                    {
                        "scene_id": f"s{idx:03d}",
                        "scene_index": idx,
                        "start_sample": s,
                        "end_sample": e,
                        "start_ms": idx * 500,
                        "end_ms": (idx + 1) * 500,
                        "duration_ms": 500,
                        "frame_count": per_frames,
                        "audio_path": f"work/scenes_audio/s{idx:03d}.wav",
                        "beats": [{"beat_id": "b1", "beat_index": 0, "local_start_ms": 0, "local_end_ms": 500, "anim_end_ms": 300}],
                        "subtitles": [],
                    }
                )
            manifest = TimelineManifest.model_validate(
                {
                    "fps": 30,
                    "width": 160,
                    "height": 90,
                    "total_samples": 100 * per_samples,
                    "total_duration_ms": 50000,
                    "total_frames": 100 * per_frames,
                    "scenes": scenes,
                }
            )
            track = root / "sfx_track.wav"
            build_sfx_track_wav(manifest, track, sfx_wav=sfx_wav)
            data = _read_pcm_floats(track)
            self.assertEqual(len(data), manifest.total_samples)
            # Scene 0 start must be silent; scene 1 & scene 99 starts must have non-zero SFX
            self.assertEqual(max(abs(x) for x in data[:1000]), 0.0)
            self.assertGreater(max(abs(x) for x in data[per_samples : per_samples + 2000]), 0.01)
            last_start = 99 * per_samples
            self.assertGreater(max(abs(x) for x in data[last_start : last_start + 2000]), 0.01)


class TestAssemblerAudioFX(unittest.TestCase):
    def _build_two_scene_project(self, root: Path, *, bgm: str = "none", sfx: bool = False):
        (root / "work" / "scenes_audio").mkdir(parents=True, exist_ok=True)
        (root / "output").mkdir(parents=True, exist_ok=True)
        slice_mp4 = root / "work" / "slice.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=160x90:rate=30:duration=2",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                str(slice_mp4),
            ],
            check=True,
        )
        scenes = []
        srt_blocks = []
        for idx, sid in enumerate(("s01", "s02")):
            wav = root / "work" / "scenes_audio" / f"{sid}.wav"
            tone = [0.28 * math.sin(2.0 * math.pi * (330 + idx * 110) * n / SAMPLE_RATE) for n in range(2 * SAMPLE_RATE)]
            _write_wav(wav, tone)
            s_ms, e_ms = idx * 2000, (idx + 1) * 2000
            scenes.append(
                {
                    "scene_id": sid,
                    "scene_index": idx,
                    "start_sample": idx * 2 * SAMPLE_RATE,
                    "end_sample": (idx + 1) * 2 * SAMPLE_RATE,
                    "start_ms": s_ms,
                    "end_ms": e_ms,
                    "duration_ms": 2000,
                    "frame_count": 60,
                    "audio_path": f"work/scenes_audio/{sid}.wav",
                    "beats": [{"beat_id": "b1", "beat_index": 0, "local_start_ms": 200, "local_end_ms": 1800, "anim_end_ms": 680}],
                    "subtitles": [
                        {
                            "index": idx + 1,
                            "text": f"台词{idx + 1}",
                            "local_start_ms": 200,
                            "local_end_ms": 1800,
                            "global_start_ms": s_ms + 200,
                            "global_end_ms": s_ms + 1800,
                        }
                    ],
                }
            )
            srt_blocks.append(f"{idx + 1}\n00:00:{(s_ms + 200) // 1000:02d},{(s_ms + 200) % 1000:03d} --> 00:00:{(s_ms + 1800) // 1000:02d},{(s_ms + 1800) % 1000:03d}\n台词{idx + 1}\n")
        manifest = TimelineManifest.model_validate(
            {
                "fps": 30,
                "width": 160,
                "height": 90,
                "total_samples": 4 * SAMPLE_RATE,
                "total_duration_ms": 4000,
                "total_frames": 120,
                "scenes": scenes,
            }
        )
        srt_path = root / "output" / f"{root.name}.srt"
        srt_path.write_text("\n".join(srt_blocks), encoding="utf-8")
        script = VideoScript.model_validate(
            {
                "meta": {"title": "混音测试", "fps": 30, "bgm": bgm, "bgm_volume": 0.16, "sfx": sfx},
                "scenes": [
                    {"id": "s01", "template": "hero", "title": "第一幕", "beats": [{"id": "b1", "lines": [{"text": "台词1"}]}]},
                    {"id": "s02", "template": "summary", "title": "第二幕", "beats": [{"id": "b1", "lines": [{"text": "台词2"}]}]},
                ],
            }
        )
        save_script(script, root / "script.yaml")
        return manifest, srt_path, [slice_mp4, slice_mp4]

    def test_assemble_with_bgm_and_sfx_passes_full_qa_and_fast_path_skips_mixer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root_fx = Path(tmp) / "fx-proj"
            manifest, srt_path, slices = self._build_two_scene_project(root_fx, bgm="warm-piano", sfx=True)
            outputs = assemble_final_videos(manifest, root_fx, {"burned": slices, "clean": slices}, srt_path)
            self.assertTrue(outputs["burned_mp4"].is_file())
            self.assertTrue(outputs["clean_mp4"].is_file())
            self.assertTrue((root_fx / "work" / "audio_fx" / "sfx_track.wav").is_file())
            report = run_qa_checks(root_fx, manifest, srt_path)
            self.assertTrue(report["checks"]["duration_sync"]["passed"], report["checks"]["duration_sync"])
            self.assertTrue(report["checks"]["full_decode"]["passed"], report["checks"]["full_decode"])
            self.assertTrue(report["checks"]["audio_non_silent"]["passed"], report["checks"]["audio_non_silent"])
            self.assertTrue(report["passed"], report)

            root_plain = Path(tmp) / "plain-proj"
            manifest2, srt2, slices2 = self._build_two_scene_project(root_plain, bgm="none", sfx=False)
            with patch("factory.assembler.build_mixed_audio_m4a") as mixer_mock:
                assemble_final_videos(manifest2, root_plain, {"burned": slices2, "clean": slices2}, srt2)
                mixer_mock.assert_not_called()


class TestAIDirectorPhaseA(unittest.TestCase):
    def test_prompt_duration_budget_and_quote_excerpt_sanitization(self):
        prompt = _build_director_prompt(
            project_name="demo",
            brief="聚焦核心证据",
            style="lecture",
            aspect_ratio="9:16",
            docs=[("inputs/doc.md", "原文结论：成本下降 30%。")],
            images=[],
            target_duration_sec=45,
        )
        self.assertIn("约 45 秒", prompt)
        self.assertIn("153~189 汉字", prompt)
        self.assertIn("quote_excerpt", prompt)
        self.assertIn("excerpt_highlights", prompt)

        cleaned = _sanitize_ai_scenes(
            [
                {
                    "id": "s01",
                    "template": "quote_excerpt",
                    "quote": "成本下降 30%，延迟低于 200ms，稳定性显著提升。",
                    "excerpt_source": "  Q4 报告 · 第 12 页  ",
                    "excerpt_highlights": ["成本下降 30%", "", "  延迟低于 200ms  ", "稳定性显著提升", "第四条", "被截断的第五条"],
                    "beats": [{"id": "b01", "lines": ["看原文里的核心证据。"]}],
                }
            ],
            valid_images=set(),
            valid_sources={"inputs/doc.md"},
        )
        self.assertEqual(cleaned[0]["template"], "quote_excerpt")
        self.assertEqual(cleaned[0]["excerpt_source"], "Q4 报告 · 第 12 页")
        self.assertEqual(cleaned[0]["excerpt_highlights"], ["成本下降 30%", "延迟低于 200ms", "稳定性显著提升", "第四条"])

    def test_generate_ai_script_stores_target_duration_bgm_and_sfx(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdir = root / "projects" / "phase-a-dir"
            (pdir / "inputs").mkdir(parents=True)
            (pdir / "inputs" / "src.md").write_text("# 报告\n\n核心数据：效率提升 3 倍。", encoding="utf-8")
            cfg = FactoryConfig.from_root(root)
            captured = []

            reply = json.dumps(
                {
                    "title": "45 秒精讲",
                    "scenes": [
                        {
                            "id": "s01",
                            "template": "quote_excerpt",
                            "title": "原文证据",
                            "quote": "核心数据：效率提升 3 倍。",
                            "excerpt_source": "报告第 1 页",
                            "excerpt_highlights": ["效率提升 3 倍"],
                            "beats": [{"id": "b01", "lines": ["效率提升了三倍。"]}],
                        }
                    ],
                },
                ensure_ascii=False,
            )

            with patch("factory.ai_director._call_llm_text", side_effect=lambda p, _c: (captured.append(p), reply)[1]):
                script = generate_ai_script_from_inputs(
                    pdir,
                    config=cfg,
                    brief="精讲",
                    aspect_ratio="9:16",
                    theme="editorial-paper",
                    target_duration_sec=45,
                    bgm="warm-piano",
                    sfx=True,
                )

            self.assertIn("约 45 秒", captured[0])
            self.assertEqual(script.meta.target_duration_sec, 45)
            self.assertEqual(script.meta.bgm, "warm-piano")
            self.assertTrue(script.meta.sfx)
            self.assertEqual(script.scenes[0].template, "quote_excerpt")
            self.assertEqual(script.scenes[0].excerpt_highlights, ["效率提升 3 倍"])


if __name__ == "__main__":
    unittest.main()
