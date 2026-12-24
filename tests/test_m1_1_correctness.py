import json
import math
import os
import struct
import subprocess
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from factory.config import ResolvedVoice
from factory.project_manifest import (
    inspect_project_manifest,
    load_project_manifest,
    narration_lines_changed,
    rebaseline_project_manifest,
    record_narration_lock,
    refresh_project_manifest,
    script_narration_signature,
    verify_manifest_integrity,
)
from factory.qa import run_qa_checks
from factory.schema import TimelineManifest, VideoScript, save_script
from factory.stage_gate import _inspect_script, compute_stage_state, confirm_stage, reset_downstream
from factory.timeline import build_timeline_and_srt
from factory.tts.base import SAMPLE_RATE, TTSProvider, write_pcm16_to_wav
from factory.tts.edge import EdgeTTSProvider, _EdgeSynthesisError


def _make_script(
    *,
    text: str = "这是第一句讲解内容。",
    tts_text: str = "",
    speed: float = 1.0,
    voice: str = "",
    provider: str = "",
    theme: str = "tech-dark",
    aspect_ratio: str = "16:9",
    spotlight: dict | None = None,
    transition: str = "none",
) -> VideoScript:
    line = {"text": text}
    if tts_text:
        line["tts_text"] = tts_text
    beat = {"id": "b01", "lines": [line]}
    if spotlight is not None:
        beat["spotlight"] = spotlight
    scene = {
        "id": "s01",
        "template": "slide_deck",
        "slide_image": "work/ppt_slides/slide_001.png",
        "transition": transition,
        "beats": [beat],
    }
    tts_cfg = {"profile": "draft", "speed": speed}
    if voice:
        tts_cfg["voice"] = voice
    if provider:
        tts_cfg["provider"] = provider
    return VideoScript.model_validate(
        {
            "meta": {
                "title": "M1.1 正确性测试",
                "fps": 30,
                "theme": theme,
                "aspect_ratio": aspect_ratio,
                "tts": tts_cfg,
                "pacing": {"scene_lead_in_ms": 0, "inter_line_ms": 0, "scene_tail_out_ms": 0},
            },
            "scenes": [scene],
        }
    )


def _write_tone_wav(path: Path, duration_sec: float = 1.0, freq: float = 440.0) -> None:
    count = int(round(SAMPLE_RATE * duration_sec))
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        frames = b"".join(
            struct.pack("<h", int(6000 * math.sin(2 * math.pi * freq * n / SAMPLE_RATE)))
            for n in range(count)
        )
        wf.writeframes(frames)


def _make_qa_fixture(root: Path, *, scene_ids: list[str] | None = None, duration_sec: int = 2, with_clean: bool = False):
    scene_ids = scene_ids or ["s1"]
    output_dir = root / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    mp4_path = output_dir / f"{root.name}.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size=160x90:rate=30:duration={duration_sec}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:sample_rate=48000:duration={duration_sec}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-shortest",
            str(mp4_path),
        ],
        check=True,
    )
    if with_clean:
        clean_path = output_dir / f"{root.name}.clean.mp4"
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(mp4_path), "-c", "copy", str(clean_path)],
            check=True,
        )

    total_ms = duration_sec * 1000
    total_samples = duration_sec * SAMPLE_RATE
    total_frames = duration_sec * 30
    per_scene_ms = total_ms // len(scene_ids)
    per_scene_samples = total_samples // len(scene_ids)
    per_scene_frames = total_frames // len(scene_ids)

    scenes = []
    srt_blocks = []
    for idx, sid in enumerate(scene_ids):
        s_ms = idx * per_scene_ms
        e_ms = (idx + 1) * per_scene_ms
        s_smp = idx * per_scene_samples
        e_smp = (idx + 1) * per_scene_samples
        cue_start = s_ms + 100
        cue_end = e_ms - 100
        scenes.append(
            {
                "scene_id": sid,
                "scene_index": idx,
                "start_sample": s_smp,
                "end_sample": e_smp,
                "start_ms": s_ms,
                "end_ms": e_ms,
                "duration_ms": per_scene_ms,
                "frame_count": per_scene_frames,
                "audio_path": f"work/scenes_audio/{sid}.wav",
                "beats": [
                    {
                        "beat_id": "b1",
                        "beat_index": 0,
                        "local_start_ms": 100,
                        "local_end_ms": per_scene_ms - 100,
                        "anim_end_ms": min(per_scene_ms - 100, 580),
                    }
                ],
                "subtitles": [
                    {
                        "index": idx + 1,
                        "text": f"测试字幕{idx + 1}",
                        "local_start_ms": 100,
                        "local_end_ms": per_scene_ms - 100,
                        "global_start_ms": cue_start,
                        "global_end_ms": cue_end,
                    }
                ],
            }
        )
        srt_blocks.append(f"{idx + 1}\n00:00:{cue_start // 1000:02d},{cue_start % 1000:03d} --> 00:00:{cue_end // 1000:02d},{cue_end % 1000:03d}\n测试字幕{idx + 1}\n")

    manifest = TimelineManifest.model_validate(
        {
            "fps": 30,
            "width": 160,
            "height": 90,
            "total_samples": total_samples,
            "total_duration_ms": total_ms,
            "total_frames": total_frames,
            "scenes": scenes,
        }
    )
    srt_path = output_dir / f"{root.name}.srt"
    srt_path.write_text("\n".join(srt_blocks), encoding="utf-8")
    return mp4_path, manifest, srt_path


class TestProjectManifestHardening(unittest.TestCase):
    def test_inspect_is_read_only_and_refresh_preserves_locked_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "projects" / "strict-deck"
            (pdir / "inputs").mkdir(parents=True)
            deck = pdir / "inputs" / "course.pptx"
            notes = pdir / "inputs" / "notes.md"
            deck.write_bytes(b"original-pptx")
            notes.write_text("original notes", encoding="utf-8")

            # Legacy inspect before manifest exists must NOT create file on disk
            legacy_view = inspect_project_manifest(pdir)
            self.assertFalse(legacy_view["persisted"])
            self.assertFalse((pdir / "work" / "project_manifest.json").exists())
            self.assertEqual(
                sorted(legacy_view["source_status"]["new_unbaselined"]),
                ["inputs/course.pptx", "inputs/notes.md"],
            )
            self.assertTrue(legacy_view["source_status"]["has_drift"])

            # Initial baseline creation
            created = refresh_project_manifest(pdir, project_type="ppt", skill_id="ppt-lecture")
            manifest_file = pdir / "work" / "project_manifest.json"
            orig_bytes = manifest_file.read_bytes()
            orig_mtime_ns = manifest_file.stat().st_mtime_ns
            orig_deck_sha = next(s["sha256"] for s in created["sources"] if s["path"] == "inputs/course.pptx")

            # Mutate locked PPTX and add an unbaselined file
            deck.write_bytes(b"tampered-pptx")
            extra = pdir / "inputs" / "extra.md"
            extra.write_text("extra", encoding="utf-8")

            # inspect_project_manifest must NOT rewrite file or overwrite SHA baseline
            inspected = inspect_project_manifest(pdir)
            self.assertEqual(manifest_file.read_bytes(), orig_bytes)
            self.assertEqual(manifest_file.stat().st_mtime_ns, orig_mtime_ns)
            self.assertEqual(
                next(s["sha256"] for s in inspected["sources"] if s["path"] == "inputs/course.pptx"),
                orig_deck_sha,
            )
            self.assertEqual(inspected["source_status"]["modified"], ["inputs/course.pptx"])
            self.assertEqual(inspected["source_status"]["matching"], ["inputs/notes.md"])
            self.assertEqual(inspected["source_status"]["new_unbaselined"], ["inputs/extra.md"])
            self.assertTrue(inspected["source_status"]["has_drift"])
            self.assertTrue(inspected["source_status"]["has_locked_drift"])

            # Routine refresh_project_manifest must NOT overwrite locked SHA baseline
            refreshed = refresh_project_manifest(pdir)
            deck_entry = next(s for s in refreshed["sources"] if s["path"] == "inputs/course.pptx")
            self.assertEqual(deck_entry["sha256"], orig_deck_sha)
            self.assertTrue(deck_entry["drift_detected"])
            self.assertNotEqual(deck_entry["current_sha256"], orig_deck_sha)
            self.assertFalse(verify_manifest_integrity(pdir)["passed"])

            # Delete locked file and verify routine refresh still retains it as missing
            deck.unlink()
            refreshed_missing = refresh_project_manifest(pdir)
            missing_entry = next(s for s in refreshed_missing["sources"] if s["path"] == "inputs/course.pptx")
            self.assertTrue(missing_entry["missing_detected"])
            self.assertEqual(inspect_project_manifest(pdir)["source_status"]["missing"], ["inputs/course.pptx"])
            self.assertFalse(verify_manifest_integrity(pdir)["passed"])

            # Restore modified PPTX and explicitly rebaseline only course.pptx
            deck.write_bytes(b"approved-v2-pptx")
            rebased = rebaseline_project_manifest(pdir, paths=["inputs/course.pptx"])
            rebased_deck = next(s for s in rebased["sources"] if s["path"] == "inputs/course.pptx")
            self.assertNotEqual(rebased_deck["sha256"], orig_deck_sha)
            self.assertNotIn("drift_detected", rebased_deck)
            self.assertEqual(rebased["source_status"]["modified"], [])
            self.assertEqual(rebased["source_status"]["missing"], [])
            self.assertTrue(verify_manifest_integrity(pdir)["passed"])

    def test_narration_signature_and_selective_lock_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "projects" / "lock-check"
            (pdir / "inputs").mkdir(parents=True)
            base_script = _make_script(text="审批只控制创建，不控制查询。", speed=1.0, theme="tech-dark")
            save_script(base_script, pdir / "script.yaml")
            record_narration_lock(pdir, base_script, reason="highlight_only")

            base_sig = script_narration_signature(base_script)
            non_spoken = _make_script(
                text="审批只控制创建，不控制查询。",
                speed=1.15,
                voice="zh-CN-XiaoxiaoNeural",
                provider="edge",
                theme="warm-paper",
                aspect_ratio="9:16",
                spotlight={"x": 10, "y": 20, "w": 30, "h": 15},
                transition="fade",
            )
            self.assertEqual(script_narration_signature(non_spoken), base_sig)
            self.assertFalse(narration_lines_changed(pdir, non_spoken))

            edited_text = _make_script(text="修改后的新台词。")
            self.assertNotEqual(script_narration_signature(edited_text), base_sig)
            self.assertTrue(narration_lines_changed(pdir, edited_text))

            edited_tts = _make_script(text="审批只控制创建，不控制查询。", tts_text="换一种读法")
            self.assertNotEqual(script_narration_signature(edited_tts), base_sig)
            self.assertTrue(narration_lines_changed(pdir, edited_tts))

            manifest = load_project_manifest(pdir)
            self.assertEqual(manifest["narration_lock"]["signature"], base_sig)


class TestStageGateHardening(unittest.TestCase):
    def test_confirm_build_rejects_missing_hashless_stale_and_invalidated_videos(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "projects" / "gate-ep"
            pdir.mkdir(parents=True)
            script = _make_script(text="初始台词。", speed=1.0)
            save_script(script, pdir / "script.yaml")
            _exists, _valid, s_hash, v_hash = _inspect_script(pdir)

            confirm_stage(pdir, "script")
            st = confirm_stage(pdir, "voice")
            self.assertTrue(st["can_build"])
            self.assertFalse(st["stage_map"]["build"]["completed"])
            self.assertFalse(st["all_completed"])

            # 1. No MP4 at all -> ValueError
            with self.assertRaisesRegex(ValueError, "尚未检测到与当前讲稿和配音匹配的通过质检成品视频"):
                confirm_stage(pdir, "build")
            self.assertFalse(compute_stage_state(pdir)["all_completed"])

            out_dir = pdir / "output"
            out_dir.mkdir(parents=True, exist_ok=True)
            mp4 = out_dir / "gate-ep.mp4"
            qa = out_dir / "qa_report.json"
            mp4.write_bytes(b"mp4-bytes")

            # 2. Hashless QA report on tracked project -> rejected
            qa.write_text(json.dumps({"passed": True}), encoding="utf-8")
            self.assertFalse(compute_stage_state(pdir)["stage_map"]["build"]["completed"])
            with self.assertRaises(ValueError):
                confirm_stage(pdir, "build")

            # 3. Stale script_hash -> rejected
            qa.write_text(
                json.dumps({"passed": True, "script_hash": "old-script", "voice_hash": v_hash}),
                encoding="utf-8",
            )
            st_stale = compute_stage_state(pdir)
            self.assertFalse(st_stale["stage_map"]["build"]["completed"])
            self.assertTrue(st_stale["stage_map"]["build"]["stale"])
            with self.assertRaises(ValueError):
                confirm_stage(pdir, "build")

            # 4. Stale voice_hash -> rejected
            qa.write_text(
                json.dumps({"passed": True, "script_hash": s_hash, "voice_hash": "old-voice"}),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                confirm_stage(pdir, "build")

            # 5. Manually injected stale build.confirmed=True without matching video -> still NOT completed
            state_file = pdir / "work" / "stage_state.json"
            state_data = json.loads(state_file.read_text(encoding="utf-8"))
            state_data["stages"]["build"] = {"confirmed": True, "hash": f"{s_hash}:{v_hash}", "confirmed_at": "2026-01-01T00:00:00Z"}
            state_file.write_text(json.dumps(state_data), encoding="utf-8")
            self.assertFalse(compute_stage_state(pdir)["stage_map"]["build"]["completed"])
            self.assertFalse(compute_stage_state(pdir)["all_completed"])

            # 6. Matching hashes + fresh mtime -> build completed and confirm_stage succeeds
            qa.write_text(
                json.dumps({"passed": True, "script_hash": s_hash, "voice_hash": v_hash}),
                encoding="utf-8",
            )
            st_ok = confirm_stage(pdir, "build")
            self.assertTrue(st_ok["stage_map"]["build"]["completed"])
            self.assertTrue(st_ok["all_completed"])

            # 7. reset_downstream("build") invalidates old MP4 even with matching hashes
            time.sleep(0.02)
            st_reset = reset_downstream(pdir, "build")
            self.assertFalse(st_reset["stage_map"]["build"]["completed"])
            self.assertFalse(st_reset["all_completed"])
            with self.assertRaises(ValueError):
                confirm_stage(pdir, "build")

    def test_untracked_stale_video_does_not_auto_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "projects" / "stale-untracked"
            (pdir / "output").mkdir(parents=True)
            save_script(_make_script(text="新版台词。"), pdir / "script.yaml")
            (pdir / "output" / "stale-untracked.mp4").write_bytes(b"mp4")
            (pdir / "output" / "qa_report.json").write_text(
                json.dumps({"passed": True, "script_hash": "mismatch", "voice_hash": "mismatch"}),
                encoding="utf-8",
            )
            st = compute_stage_state(pdir)
            self.assertFalse(st["legacy_completed"])
            self.assertFalse(st["stage_map"]["build"]["completed"])
            self.assertFalse(st["all_completed"])


class TestTTSProvenanceAndTimeline(unittest.TestCase):
    def test_edge_fallback_records_provenance_and_fails_qa_voice_consistency(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "edge-fb"
            cache_dir = root / "work" / "tts_cache"
            cache_dir.mkdir(parents=True)
            script = _make_script(text="你好世界。", provider="edge", voice="zh-CN-YunxiNeural")
            save_script(script, root / "script.yaml")
            provider = EdgeTTSProvider(
                cache_dir=cache_dir,
                voice=ResolvedVoice(profile="free", provider="edge", voice="zh-CN-YunxiNeural"),
                speed=1.0,
            )

            def _fake_say_synth(self_say, text, dst_wav):
                write_pcm16_to_wav(b"\x10\x05" * 12000, dst_wav, trim=False)

            with patch("factory.tts.edge.sys.platform", "darwin"), \
                 patch.object(EdgeTTSProvider, "_synthesize_to_wav", side_effect=_EdgeSynthesisError("HTTP 403")), \
                 patch("factory.tts.macos_say.MacOSSayProvider._synthesize_to_wav", new=_fake_say_synth):
                manifest, srt_path = build_timeline_and_srt(script, root, provider)

            self.assertEqual(provider.last_used_voice, ("macos_say", "Tingting"))
            self.assertEqual(len(provider.fallback_events), 1)
            self.assertEqual(provider.fallback_events[0]["actual_voice"], "Tingting")

            prov_path = root / "work" / "voice_provenance.json"
            self.assertTrue(prov_path.is_file())
            prov = json.loads(prov_path.read_text(encoding="utf-8"))
            self.assertTrue(prov["has_fallback"])
            self.assertEqual(prov["requested"]["provider"], "edge")
            self.assertEqual(prov["requested"]["voice"], "zh-CN-YunxiNeural")
            self.assertEqual(prov["fallback_events"][0]["scene_id"], "s01")
            self.assertEqual(prov["fallback_events"][0]["beat_id"], "b01")
            self.assertEqual(prov["fallback_events"][0]["line_index"], 0)
            self.assertEqual(prov["scenes"][0]["fallback_count"], 1)

            # Build matching MP4 so QA isolates voice_consistency failure
            _make_qa_fixture(root, scene_ids=["s01"], duration_sec=1)
            report = run_qa_checks(root, manifest, srt_path)
            self.assertFalse(report["checks"]["voice_consistency"]["passed"])
            self.assertFalse(report["passed"])
            self.assertIn("s01/b01#L0", report["checks"]["voice_consistency"]["errors"][0])
            self.assertIn("Tingting", report["checks"]["voice_consistency"]["errors"][0])

    def test_clean_tts_provider_writes_empty_fallback_events_and_passes_qa(self):
        class CleanProvider(TTSProvider):
            def _synthesize_to_wav(self, text: str, dst_wav: Path) -> None:
                _write_tone_wav(dst_wav, duration_sec=0.5)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "clean-tts"
            provider = CleanProvider(
                cache_dir=root / "cache",
                voice=ResolvedVoice(profile="draft", provider="clean", voice="v1"),
                speed=1.0,
            )
            script = _make_script(text="干净合成。")
            save_script(script, root / "script.yaml")
            manifest, srt_path = build_timeline_and_srt(script, root, provider)
            # Second call hits cache and still populates last_used_voice
            provider.synthesize("干净合成。")
            self.assertEqual(provider.last_used_voice, ("clean", "v1"))
            self.assertEqual(provider.fallback_events, [])

            prov = json.loads((root / "work" / "voice_provenance.json").read_text(encoding="utf-8"))
            self.assertFalse(prov["has_fallback"])
            self.assertEqual(prov["fallback_events"], [])
            self.assertEqual(prov["actual_voices"], [{"provider": "clean", "voice": "v1", "segments": 1}])

            _make_qa_fixture(root, scene_ids=["s01"], duration_sec=1)
            # Adjust fixture manifest duration to match 1s MP4 for clean full QA check
            _, qa_manifest, qa_srt = _make_qa_fixture(root, scene_ids=["s01"], duration_sec=1)
            report = run_qa_checks(root, qa_manifest, qa_srt)
            self.assertTrue(report["checks"]["voice_consistency"]["passed"], report)
            self.assertEqual(report["checks"]["voice_consistency"]["status"], "consistent")
            self.assertTrue(report["passed"], report)


class TestQAHardening(unittest.TestCase):
    def test_full_decode_clean_variant_and_report_hashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "qa-decode"
            mp4, manifest, srt = _make_qa_fixture(root, scene_ids=["s1"], duration_sec=2, with_clean=True)
            save_script(_make_script(text="哈希写入测试。"), root / "script.yaml")
            _, _, s_hash, v_hash = _inspect_script(root)

            report = run_qa_checks(root, manifest, srt)
            self.assertTrue(report["passed"], report)
            self.assertTrue(report["checks"]["full_decode"]["passed"])
            self.assertTrue(report["checks"]["full_decode"]["clean_checked"])
            self.assertTrue(report["checks"]["full_decode"]["clean_passed"])
            self.assertEqual(report["script_hash"], s_hash)
            self.assertEqual(report["voice_hash"], v_hash)

            # Corrupt clean MP4 duration mismatch (1s vs 2s burned) -> full_decode fails
            clean_path = root / "output" / f"{root.name}.clean.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-v",
                    "error",
                    "-i",
                    str(mp4),
                    "-t",
                    "1",
                    "-c:v",
                    "libx264",
                    "-c:a",
                    "aac",
                    str(clean_path),
                ],
                check=True,
            )
            bad_clean = run_qa_checks(root, manifest, srt)
            self.assertFalse(bad_clean["checks"]["full_decode"]["clean_passed"])
            self.assertFalse(bad_clean["checks"]["full_decode"]["passed"])
            self.assertFalse(bad_clean["passed"])

            # Corrupt burned MP4 payload -> full_decode fails cleanly
            clean_path.unlink()
            mp4.write_bytes(b"not-a-valid-mp4" * 200)
            bad_burned = run_qa_checks(root, manifest, srt)
            self.assertFalse(bad_burned["checks"]["full_decode"]["burned_passed"])
            self.assertFalse(bad_burned["checks"]["full_decode"]["passed"])
            self.assertFalse(bad_burned["checks"]["audio_non_silent"]["passed"])

    def test_layout_missing_scene_corrupt_json_coverage_and_caption_metrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "qa-layout"
            _mp4, manifest, srt = _make_qa_fixture(root, scene_ids=["s1", "s2"], duration_sec=2)
            audit_path = root / "work" / "layout_audit.json"
            audit_path.parent.mkdir(parents=True, exist_ok=True)

            # 1. Missing scene s2 -> layout_integrity fails
            audit_path.write_text(json.dumps({"s1": {"ok": True}}), encoding="utf-8")
            r_missing = run_qa_checks(root, manifest, srt)
            self.assertFalse(r_missing["checks"]["layout_integrity"]["passed"])
            self.assertEqual(r_missing["checks"]["layout_integrity"]["missing_scenes"], ["s2"])

            # 2. Corrupt JSON -> layout_integrity fails
            audit_path.write_text("{corrupt", encoding="utf-8")
            r_corrupt = run_qa_checks(root, manifest, srt)
            self.assertFalse(r_corrupt["checks"]["layout_integrity"]["passed"])
            self.assertEqual(r_corrupt["checks"]["layout_integrity"]["status"], "corrupt_audit_file")

            # 3. Coverage failure (hidden_indices non-empty) + caption telemetry surfaced
            audit_path.write_text(
                json.dumps(
                    {
                        "s1": {
                            "ok": True,
                            "coverage": {"expected": 6, "visible": 1, "hidden_indices": [1, 2, 3, 4, 5], "ok": False},
                            "caption_metrics": {"min_caption_px": 18, "floor_px": 24, "below_floor": True},
                            "caption_warnings": ["字幕字号低于推荐下限 24px"],
                        },
                        "s2": {
                            "ok": True,
                            "coverage": {"expected": 2, "visible": 2, "hidden_indices": [], "ok": True},
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            r_cov = run_qa_checks(root, manifest, srt)
            self.assertTrue(r_cov["checks"]["layout_integrity"]["passed"])
            self.assertEqual(r_cov["checks"]["layout_integrity"]["caption_metrics"]["s1"]["min_caption_px"], 18)
            self.assertEqual(len(r_cov["checks"]["layout_integrity"]["caption_warnings"]), 1)
            self.assertFalse(r_cov["checks"]["content_coverage"]["passed"])
            self.assertFalse(r_cov["passed"])


if __name__ == "__main__":
    unittest.main()
