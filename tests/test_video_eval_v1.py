from __future__ import annotations

import json
import math
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from typing import List, Tuple

import numpy as np
from PIL import Image

from factory.project_manifest import record_ppt_baseline, refresh_project_manifest
from factory.schema import VideoScript, save_script
from factory.video_eval import (
    CHECK_STATUSES,
    DELIVERABLE_STATUSES,
    EVAL_SCHEMA_VERSION,
    EvalBlockerError,
    evaluate_mp4_standalone,
    evaluate_project,
    load_eval_report,
    record_human_review,
    verify_issue_window,
)


def _write_narration_wav(path: Path, duration_s: float = 4.0, sr: int = 24000, seed: int = 7) -> Path:
    """Create a deterministic speech-like multi-band modulated WAV at ~-18 dBFS."""
    rng = np.random.default_rng(seed)
    n = int(round(duration_s * sr))
    t = np.arange(n, dtype=np.float64) / float(sr)
    # Speech-like modulated envelope + formant harmonics + gentle broadband texture
    env = 0.55 + 0.45 * np.sin(2.0 * math.pi * 2.7 * t) * np.cos(2.0 * math.pi * 0.9 * t)
    sig = (
        0.18 * np.sin(2.0 * math.pi * (165.0 + 35.0 * np.sin(2.0 * math.pi * 1.3 * t)) * t)
        + 0.11 * np.sin(2.0 * math.pi * (510.0 + 90.0 * np.cos(2.0 * math.pi * 2.1 * t)) * t)
        + 0.06 * np.sin(2.0 * math.pi * 1240.0 * t)
        + 0.03 * rng.standard_normal(n)
    ) * env
    # Normalize RMS to ~ -18 dBFS
    rms = float(np.sqrt(np.mean(sig * sig)))
    target_rms = 10.0 ** (-18.0 / 20.0)
    sig = np.clip(sig * (target_rms / max(rms, 1e-9)), -0.85, 0.85)
    pcm = (sig * 32767.0).astype("<i2")
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return path


def _write_pure_tone_wav(path: Path, duration_s: float = 4.0, sr: int = 24000, freq_hz: float = 440.0, rms_dbfs: float = -21.0) -> Path:
    """Create a pure 440Hz sine wave at exact target RMS dBFS (negative control)."""
    n = int(round(duration_s * sr))
    t = np.arange(n, dtype=np.float64) / float(sr)
    amp = (10.0 ** (rms_dbfs / 20.0)) * math.sqrt(2.0)
    sig = np.clip(amp * np.sin(2.0 * math.pi * freq_hz * t), -0.95, 0.95)
    pcm = (sig * 32767.0).astype("<i2")
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return path


def _make_video_mp4(
    out_mp4: Path,
    *,
    duration_s: float = 4.0,
    width: int = 640,
    height: int = 360,
    fps: int = 30,
    audio_wav: Path | None = None,
    mode: str = "moving",  # "moving" | "static" | "blank"
) -> Path:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    if mode == "blank":
        v_src = f"color=c=black:s={width}x{height}:r={fps}:d={duration_s}"
    elif mode == "static":
        # Non-blank, high-stddev static test pattern (no pixel motion between frames)
        v_src = f"smptebars=size={width}x{height}:rate={fps}:duration={duration_s}"
    else:
        # Moving rich pattern with clear frame-to-frame motion and high stddev
        v_src = f"testsrc2=size={width}x{height}:rate={fps}:duration={duration_s}"

    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", v_src]
    if audio_wav is not None:
        cmd.extend(["-i", str(audio_wav), "-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", "128k", "-shortest"])
    else:
        cmd.extend(["-map", "0:v:0", "-an"])
    cmd.extend(["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out_mp4)])
    subprocess.run(cmd, check=True)
    return out_mp4


def _write_srt(path: Path, cues: List[Tuple[str, str, str]]) -> Path:
    blocks = [f"{idx}\n{s} --> {e}\n{txt}" for idx, (s, e, txt) in enumerate(cues, 1)]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")
    return path


def _check_map(report: dict) -> dict:
    return {c["id"]: c for c in report["checks"]}


def _build_project_fixture(
    root: Path,
    slug: str = "demo_eval",
    *,
    duration_s: float = 4.0,
    with_audio: bool = True,
    use_pure_tone: bool = False,
    with_reference_wav: bool = True,
    video_mode: str = "moving",
    layout_audit: dict | None = None,
    with_manifest: bool = True,
    skill_id: str = "editorial-science",
    project_type: str = "science",
    target_duration_sec: int | None = None,
    aspect_ratio: str = "16:9",
    width: int = 640,
    height: int = 360,
    fps: int = 30,
) -> Path:
    pdir = root / slug
    (pdir / "work").mkdir(parents=True, exist_ok=True)
    (pdir / "output").mkdir(parents=True, exist_ok=True)
    (pdir / "inputs").mkdir(parents=True, exist_ok=True)

    # Source doc for grounding
    doc_path = pdir / "inputs" / "source.md"
    doc_path.write_text("# 核心结论\n吞吐量提升 30%，耗时从 100 分钟降至 70 分钟。\n", encoding="utf-8")

    script = VideoScript.model_validate(
        {
            "meta": {
                "title": "评测测试视频",
                "subtitle": "Video Eval V1",
                "aspect_ratio": aspect_ratio,
                "fps": fps,
                "theme": "editorial-motion",
                "target_duration_sec": target_duration_sec,
            },
            "scenes": [
                {
                    "id": "s01",
                    "template": "code_motion",
                    "title": "第一幕",
                    "evidence": [{"source": "inputs/source.md", "excerpt": "吞吐量提升 30%"}],
                    "beats": [{"id": "b1", "lines": [{"text": "系统吞吐量提升 30%，效率明显改善。"}]}],
                },
                {
                    "id": "s02",
                    "template": "code_motion",
                    "title": "第二幕",
                    "evidence": [{"source": "inputs/source.md", "excerpt": "70 分钟"}],
                    "beats": [{"id": "b1", "lines": [{"text": "总耗时从 100 分钟下降到 70 分钟。"}]}],
                },
            ],
        }
    )
    save_script(script, pdir / "script.yaml")

    if with_manifest:
        refresh_project_manifest(pdir, project_type=project_type, skill_id=skill_id)

    half_ms = int(round(duration_s * 500))
    total_ms = int(round(duration_s * 1000))
    timeline = {
        "sample_rate": 24000,
        "fps": fps,
        "width": width,
        "height": height,
        "total_samples": int(round(duration_s * 24000)),
        "total_duration_ms": total_ms,
        "total_frames": int(round(duration_s * fps)),
        "voice_summary": {},
        "scenes": [
            {
                "scene_id": "s01",
                "scene_index": 0,
                "start_sample": 0,
                "end_sample": int(round(duration_s * 12000)),
                "start_ms": 0,
                "end_ms": half_ms,
                "duration_ms": half_ms,
                "frame_count": int(round(duration_s * fps / 2)),
                "audio_path": "work/scenes_audio/s01.wav",
                "beats": [
                    {
                        "beat_id": "b1",
                        "beat_index": 0,
                        "local_start_ms": 100,
                        "local_end_ms": half_ms - 100,
                        "anim_end_ms": half_ms - 100,
                    }
                ],
                "subtitles": [
                    {
                        "index": 1,
                        "text": "系统吞吐量提升 30%，效率明显改善。",
                        "global_start_ms": 100,
                        "global_end_ms": half_ms - 100,
                        "local_start_ms": 100,
                        "local_end_ms": half_ms - 100,
                    }
                ],
            },
            {
                "scene_id": "s02",
                "scene_index": 1,
                "start_sample": int(round(duration_s * 12000)),
                "end_sample": int(round(duration_s * 24000)),
                "start_ms": half_ms,
                "end_ms": total_ms,
                "duration_ms": total_ms - half_ms,
                "frame_count": int(round(duration_s * fps / 2)),
                "audio_path": "work/scenes_audio/s02.wav",
                "beats": [
                    {
                        "beat_id": "b1",
                        "beat_index": 0,
                        "local_start_ms": 100,
                        "local_end_ms": (total_ms - half_ms) - 100,
                        "anim_end_ms": (total_ms - half_ms) - 100,
                    }
                ],
                "subtitles": [
                    {
                        "index": 2,
                        "text": "总耗时从 100 分钟下降到 70 分钟。",
                        "global_start_ms": half_ms + 100,
                        "global_end_ms": total_ms - 100,
                        "local_start_ms": 100,
                        "local_end_ms": (total_ms - half_ms) - 100,
                    }
                ],
            },
        ],
    }
    (pdir / "work" / "timeline.json").write_text(json.dumps(timeline, ensure_ascii=False, indent=2), encoding="utf-8")

    def _ms_to_srt(ms: int) -> str:
        s, rem = divmod(ms, 1000)
        m, s = divmod(s, 60)
        h, m = divmod(m, 60)
        return f"{h:02d}:{m:02d}:{s:02d},{rem:03d}"

    _write_srt(
        pdir / "output" / f"{slug}.srt",
        [
            (_ms_to_srt(100), _ms_to_srt(half_ms - 100), "系统吞吐量提升 30%，效率明显改善。"),
            (_ms_to_srt(half_ms + 100), _ms_to_srt(total_ms - 100), "总耗时从 100 分钟下降到 70 分钟。"),
        ],
    )

    ref_wav = _write_narration_wav(pdir / "work" / "master_raw.wav", duration_s=duration_s)
    mux_wav: Path | None = None
    if with_audio:
        if use_pure_tone:
            mux_wav = _write_pure_tone_wav(pdir / "work" / "tone_control.wav", duration_s=duration_s)
        else:
            mux_wav = ref_wav

    _make_video_mp4(
        pdir / "output" / f"{slug}.mp4",
        duration_s=duration_s,
        width=width,
        height=height,
        fps=fps,
        audio_wav=mux_wav,
        mode=video_mode,
    )

    if not with_reference_wav:
        ref_wav.unlink(missing_ok=True)

    if layout_audit is not None:
        (pdir / "work" / "layout_audit.json").write_text(
            json.dumps(layout_audit, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    return pdir


class VideoEvalV1Tests(unittest.TestCase):
    def test_silent_mp4_is_rejected_with_blocking_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdir = _build_project_fixture(
                Path(tmp),
                slug="silent_case",
                with_audio=False,
                layout_audit={"s01": {"ok": True}, "s02": {"ok": True}},
            )
            report = evaluate_project(pdir)
            cmap = _check_map(report)

            self.assertEqual(report["schema_version"], EVAL_SCHEMA_VERSION)
            self.assertIn(report["deliverable_status"], DELIVERABLE_STATUSES)
            self.assertEqual(cmap["full_decode"]["status"], "PASS")
            self.assertEqual(cmap["audio_stream_energy"]["status"], "FAIL")
            self.assertTrue(cmap["audio_stream_energy"]["blocking"])
            self.assertEqual(cmap["audio_reference_alignment"]["status"], "FAIL")
            self.assertEqual(cmap["av_duration_sync"]["status"], "FAIL")
            self.assertTrue(report["has_blocking_failure"])
            self.assertEqual(report["technical_gate"], "FAIL")
            self.assertEqual(report["deliverable_status"], "REJECTED")
            self.assertNotIn("total_score", report)
            self.assertNotIn("overall_score", report)

    def test_pure_tone_negative_control_energy_passes_but_reference_fails_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdir = _build_project_fixture(
                Path(tmp),
                slug="tone_neg",
                with_audio=True,
                use_pure_tone=True,
                with_reference_wav=True,
                layout_audit={"s01": {"ok": True}, "s02": {"ok": True}},
            )
            report = evaluate_project(pdir)
            cmap = _check_map(report)

            self.assertEqual(cmap["audio_stream_energy"]["status"], "PASS")
            self.assertAlmostEqual(cmap["audio_stream_energy"]["metrics"]["rms_dbfs"], -21.0, delta=1.5)
            self.assertEqual(cmap["audio_reference_alignment"]["status"], "FAIL")
            self.assertTrue(cmap["audio_reference_alignment"]["blocking"])
            self.assertEqual(cmap["audio_reference_alignment"]["metrics"]["reference_pass"], 0)
            self.assertEqual(cmap["audio_reference_alignment"]["metrics"]["reference_total"], 2)
            self.assertTrue(report["has_blocking_failure"])
            self.assertEqual(report["deliverable_status"], "REJECTED")

    def test_valid_narrated_mp4_is_review_required_not_auto_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            clean_snap = [
                {
                    "t_ms": 500,
                    "telemetry": {
                        "width": 1080,
                        "height": 1440,
                        "usedHeadline": True,
                        "drawCount": 5,
                        "textBoxes": [],
                        "outOfBounds": [],
                    },
                }
            ]
            pdir = _build_project_fixture(
                Path(tmp),
                slug="valid_voiced",
                with_audio=True,
                use_pure_tone=False,
                with_reference_wav=True,
                layout_audit={"s01": {"ok": True, "motion_xray_snapshots": clean_snap}, "s02": {"ok": True, "motion_xray_snapshots": clean_snap}},
            )
            report = evaluate_project(pdir)
            cmap = _check_map(report)

            for c in report["checks"]:
                self.assertIn(c["status"], CHECK_STATUSES)

            self.assertEqual(cmap["full_decode"]["status"], "PASS")
            self.assertEqual(cmap["audio_stream_energy"]["status"], "PASS")
            self.assertEqual(cmap["audio_reference_alignment"]["status"], "PASS")
            self.assertEqual(cmap["audio_reference_alignment"]["metrics"]["reference_pass"], 2)
            self.assertGreaterEqual(cmap["audio_reference_alignment"]["metrics"]["min_correlation"], 0.80)
            self.assertEqual(cmap["av_duration_sync"]["status"], "PASS")
            self.assertEqual(cmap["subtitles_integrity"]["status"], "PASS")
            self.assertEqual(cmap["visual_motion_4fps"]["status"], "PASS")
            self.assertEqual(cmap["xray_dynamic_collision"]["status"], "PASS")
            self.assertEqual(cmap["asset_and_lock_fidelity"]["status"], "PASS")
            self.assertEqual(cmap["factual_grounding_and_citations"]["status"], "PASS")
            self.assertEqual(cmap["instruction_adherence"]["status"], "PASS")
            # Speech semantics MUST remain UNVERIFIED without human listen / ASR
            self.assertEqual(cmap["speech_semantics_review"]["status"], "UNVERIFIED")
            self.assertEqual(report["coverage"]["speech_semantics"], "UNVERIFIED")

            self.assertFalse(report["has_blocking_failure"])
            self.assertEqual(report["technical_gate"], "PASS")
            self.assertEqual(report["deliverable_status"], "REVIEW_REQUIRED")
            self.assertNotEqual(report["deliverable_status"], "ACCEPTED")

            # Contact sheet & eval_report.json persisted
            self.assertTrue((pdir / "output" / "eval_report.json").is_file())
            self.assertGreaterEqual(len(report["evidence_files"]["contact_sheets"]), 1)
            sheet_rel = report["evidence_files"]["contact_sheets"][0]
            self.assertTrue((pdir / sheet_rel).is_file())

    def test_missing_reference_audio_and_missing_audit_are_unverified_never_silent_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdir = _build_project_fixture(
                Path(tmp),
                slug="missing_inputs",
                with_audio=True,
                with_reference_wav=False,
                layout_audit=None,
                with_manifest=False,
            )
            # Also remove source doc so grounding has no docs
            (pdir / "inputs" / "source.md").unlink()
            script = VideoScript.model_validate(
                {
                    "meta": {"title": "无参考视频", "aspect_ratio": "16:9", "fps": 30},
                    "scenes": [
                        {"id": "s01", "template": "hero", "title": "第一幕", "beats": [{"id": "b1", "lines": [{"text": "你好世界。"}]}]},
                        {"id": "s02", "template": "hero", "title": "第二幕", "beats": [{"id": "b1", "lines": [{"text": "再见世界。"}]}]},
                    ],
                }
            )
            save_script(script, pdir / "script.yaml")

            report = evaluate_project(pdir)
            cmap = _check_map(report)

            self.assertEqual(cmap["audio_reference_alignment"]["status"], "UNVERIFIED")
            self.assertEqual(cmap["xray_dynamic_collision"]["status"], "UNVERIFIED")
            self.assertEqual(cmap["asset_and_lock_fidelity"]["status"], "UNVERIFIED")
            self.assertEqual(cmap["factual_grounding_and_citations"]["status"], "UNVERIFIED")
            self.assertEqual(cmap["speech_semantics_review"]["status"], "UNVERIFIED")
            self.assertFalse(report["has_blocking_failure"])
            self.assertEqual(report["deliverable_status"], "REVIEW_REQUIRED")

    def test_xray_critical_overlap_vs_minor_overlap_and_non_offset_blocker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Critical wall-over-text (A2-03 style) & text-vs-text overlap -> BLOCKING FAIL -> REJECTED
            critical_audit = {
                "s01": {"ok": True, "motion_xray_snapshots": []},
                "s02": {
                    "ok": True,
                    "motion_xray_snapshots": [
                        {
                            "frame_idx": 30,
                            "t_ms": 1000,
                            "motion_error": None,
                            "telemetry": {
                                "width": 1000,
                                "height": 1000,
                                "usedHeadline": True,
                                "drawCount": 8,
                                "textBoxes": [
                                    {"kind": "text", "label": "分钟", "x1": 440, "y1": 400, "x2": 540, "y2": 510},
                                    {"kind": "text", "label": "总耗时", "x1": 450, "y1": 410, "x2": 550, "y2": 520},
                                ],
                                "shapeBoxes": [
                                    {"kind": "wall", "label": "审批门", "x1": 445, "y1": 405, "x2": 535, "y2": 505},
                                ],
                                "outOfBounds": [],
                            },
                        }
                    ],
                },
            }
            pdir_crit = _build_project_fixture(Path(tmp), slug="xray_crit", layout_audit=critical_audit)
            rep_crit = evaluate_project(pdir_crit)
            cmap_crit = _check_map(rep_crit)

            self.assertEqual(cmap_crit["xray_dynamic_collision"]["status"], "FAIL")
            self.assertTrue(cmap_crit["xray_dynamic_collision"]["blocking"])
            self.assertTrue(rep_crit["has_blocking_failure"])
            self.assertEqual(rep_crit["deliverable_status"], "REJECTED")
            # Even though other dimensions passed (score >= 4), blocker cannot be offset!
            self.assertEqual(rep_crit["dimensions"]["asset_fidelity"]["score_1_to_5"], 5)
            self.assertEqual(rep_crit["dimensions"]["instruction_following"]["score_1_to_5"], 5)
            self.assertTrue(rep_crit["dimensions"]["visual_motion"]["blocking_failed"])
            self.assertEqual(rep_crit["dimensions"]["visual_motion"]["score_1_to_5"], 1)

            xray_issues = [i for i in rep_crit["issues"] if i["check_id"] == "xray_dynamic_collision"]
            self.assertGreaterEqual(len(xray_issues), 2)
            for iss in xray_issues:
                self.assertEqual(iss["scene_id"], "s02")
                self.assertEqual(iss["severity"], "blocker")
                self.assertAlmostEqual(iss["time_start_s"], 3.0, delta=0.05)  # s02 starts at 2.0s + 1.0s local
                self.assertIsNotNone(iss["bbox_xywh"])
                self.assertEqual(len(iss["bbox_xywh"]), 4)
                self.assertTrue((pdir_crit / iss["evidence_frame"]).is_file())

            # 2. Minor decorative overlap only -> REVIEW (non-blocking) -> REVIEW_REQUIRED
            minor_audit = {
                "s01": {"ok": True, "motion_xray_snapshots": []},
                "s02": {
                    "ok": True,
                    "motion_xray_snapshots": [
                        {
                            "frame_idx": 30,
                            "t_ms": 1000,
                            "motion_error": None,
                            "telemetry": {
                                "width": 1000,
                                "height": 1000,
                                "usedHeadline": True,
                                "drawCount": 6,
                                "textBoxes": [
                                    {"kind": "text", "label": "结论", "x1": 200, "y1": 200, "x2": 300, "y2": 300},
                                ],
                                "shapeBoxes": [],
                                "decorBoxes": [
                                    {"kind": "card", "label": "装饰框", "x1": 260, "y1": 260, "x2": 360, "y2": 360},
                                ],
                                "outOfBounds": [],
                            },
                        }
                    ],
                },
            }
            pdir_minor = _build_project_fixture(Path(tmp), slug="xray_minor", layout_audit=minor_audit)
            rep_minor = evaluate_project(pdir_minor)
            cmap_minor = _check_map(rep_minor)
            self.assertEqual(cmap_minor["xray_dynamic_collision"]["status"], "REVIEW")
            self.assertFalse(cmap_minor["xray_dynamic_collision"]["blocking"])
            self.assertFalse(rep_minor["has_blocking_failure"])
            self.assertEqual(rep_minor["deliverable_status"], "REVIEW_REQUIRED")

    def test_low_motion_is_advisory_review_and_blank_frame_is_blocking_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Static (high-stddev smptebars) -> REVIEW, NOT FAIL
            pdir_static = _build_project_fixture(
                Path(tmp),
                slug="static_pace",
                duration_s=4.0,
                video_mode="static",
                layout_audit={"s01": {"ok": True}, "s02": {"ok": True}},
            )
            rep_static = evaluate_project(pdir_static)
            cmap_static = _check_map(rep_static)
            self.assertEqual(cmap_static["visual_motion_4fps"]["status"], "REVIEW")
            self.assertFalse(cmap_static["visual_motion_4fps"]["blocking"])
            self.assertGreaterEqual(len(cmap_static["visual_motion_4fps"]["metrics"]["low_motion_candidates_s"]), 1)
            self.assertFalse(rep_static["has_blocking_failure"])
            self.assertEqual(rep_static["deliverable_status"], "REVIEW_REQUIRED")

            # Blank (pure black frames) -> FAIL (blocking) -> REJECTED
            pdir_blank = _build_project_fixture(
                Path(tmp),
                slug="blank_case",
                duration_s=3.0,
                video_mode="blank",
                layout_audit={"s01": {"ok": True}, "s02": {"ok": True}},
            )
            rep_blank = evaluate_project(pdir_blank)
            cmap_blank = _check_map(rep_blank)
            self.assertEqual(cmap_blank["visual_motion_4fps"]["status"], "FAIL")
            self.assertTrue(cmap_blank["visual_motion_4fps"]["blocking"])
            self.assertTrue(rep_blank["has_blocking_failure"])
            self.assertEqual(rep_blank["deliverable_status"], "REJECTED")

    def test_human_review_blocker_guard_success_and_mp4_change_reset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Blocker prevents ACCEPTED unless overridden
            pdir_bad = _build_project_fixture(
                Path(tmp),
                slug="hr_blocked",
                with_audio=False,
                layout_audit={"s01": {"ok": True}, "s02": {"ok": True}},
            )
            evaluate_project(pdir_bad)
            with self.assertRaises(EvalBlockerError):
                record_human_review(pdir_bad, decision="ACCEPTED", reviewer="alice", notes="looks ok")

            # 2. Clean project can be ACCEPTED
            pdir_ok = _build_project_fixture(
                Path(tmp),
                slug="hr_ok",
                with_audio=True,
                layout_audit={"s01": {"ok": True}, "s02": {"ok": True}},
            )
            rep1 = evaluate_project(pdir_ok)
            self.assertEqual(rep1["deliverable_status"], "REVIEW_REQUIRED")
            accepted = record_human_review(
                pdir_ok,
                decision="ACCEPTED",
                reviewer="alice",
                notes="听审通过，画面节奏清晰",
                rework_minutes=3.5,
            )
            self.assertEqual(accepted["deliverable_status"], "ACCEPTED")
            self.assertEqual(accepted["human_review"]["reviewer"], "alice")
            self.assertEqual(accepted["human_review"]["rework_minutes"], 3.5)

            loaded_current = load_eval_report(pdir_ok)
            self.assertIsNotNone(loaded_current)
            self.assertEqual(loaded_current["report_freshness"], "current")
            self.assertEqual(loaded_current["deliverable_status"], "ACCEPTED")

            # 3. Replacing MP4 resets human_review & marks report stale
            mp4_path = pdir_ok / "output" / "hr_ok.mp4"
            _make_video_mp4(
                mp4_path,
                duration_s=4.0,
                width=640,
                height=360,
                fps=30,
                audio_wav=pdir_ok / "work" / "master_raw.wav",
                mode="static",
            )
            loaded_stale = load_eval_report(pdir_ok)
            self.assertIsNotNone(loaded_stale)
            self.assertEqual(loaded_stale["report_freshness"], "stale")
            self.assertIsNone(loaded_stale["human_review"])
            self.assertNotEqual(loaded_stale["deliverable_status"], "ACCEPTED")

            # Cannot record human review on stale report before re-evaluating
            with self.assertRaises(ValueError):
                record_human_review(pdir_ok, decision="ACCEPTED", reviewer="alice")

            # Re-evaluating on changed MP4 starts fresh (REVIEW_REQUIRED, human_review=None)
            rep2 = evaluate_project(pdir_ok)
            self.assertEqual(rep2["report_freshness"], "current")
            self.assertIsNone(rep2["human_review"])
            self.assertEqual(rep2["deliverable_status"], "REVIEW_REQUIRED")

    def test_ppt_weights_and_slide_lock_tamper_and_grounding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdir = _build_project_fixture(
                Path(tmp),
                slug="ppt_lock",
                project_type="ppt",
                skill_id="ppt-lecture",
                target_duration_sec=30,  # 4s actual vs 30s target -> REVIEW drift
                layout_audit={"s01": {"ok": True}, "s02": {"ok": True}},
            )
            # Create slide image & record PPT baseline, then tamper with slide order
            slide1 = pdir / "work" / "ppt_slides" / "slide_01.png"
            slide2 = pdir / "work" / "ppt_slides" / "slide_02.png"
            slide1.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (320, 180), "#224466").save(slide1)
            Image.new("RGB", (320, 180), "#664422").save(slide2)

            ppt_script = VideoScript.model_validate(
                {
                    "meta": {"title": "PPT 课", "aspect_ratio": "16:9", "fps": 30, "target_duration_sec": 30},
                    "scenes": [
                        {
                            "id": "s01",
                            "template": "slide_deck",
                            "slide_image": "work/ppt_slides/slide_01.png",
                            "evidence": [{"source": "inputs/missing_ref.md"}],
                            "beats": [{"id": "b1", "lines": [{"text": "增长达到 999%。"}]}],
                        },
                        {
                            "id": "s02",
                            "template": "slide_deck",
                            "slide_image": "work/ppt_slides/slide_02.png",
                            "beats": [{"id": "b1", "lines": [{"text": "第二页结论。"}]}],
                        },
                    ],
                }
            )
            save_script(ppt_script, pdir / "script.yaml")
            record_ppt_baseline(pdir, ppt_script)
            # Tamper slide order: swap slide_02 into s01
            ppt_script.scenes[0].slide_image = "work/ppt_slides/slide_02.png"
            save_script(ppt_script, pdir / "script.yaml")

            rep = evaluate_project(pdir)
            cmap = _check_map(rep)
            self.assertEqual(rep["dimensions"]["asset_fidelity"]["weight"], 0.25)
            self.assertEqual(cmap["asset_and_lock_fidelity"]["status"], "FAIL")
            self.assertTrue(cmap["asset_and_lock_fidelity"]["blocking"])
            self.assertEqual(cmap["factual_grounding_and_citations"]["status"], "FAIL")
            self.assertEqual(cmap["instruction_adherence"]["status"], "REVIEW")
            self.assertEqual(rep["deliverable_status"], "REJECTED")

    def test_standalone_eval_and_verify_issue_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            ref_wav = _write_narration_wav(tdir / "ref.wav", duration_s=3.0)
            mp4 = _make_video_mp4(tdir / "clip.mp4", duration_s=3.0, width=640, height=360, fps=30, audio_wav=ref_wav)
            srt = _write_srt(
                tdir / "clip.srt",
                [
                    ("00:00:00,100", "00:00:01,400", "第一段旁白测试。"),
                    ("00:00:01,500", "00:00:02,800", "第二段旁白测试。"),
                ],
            )
            exp_srt = _write_srt(
                tdir / "expected.srt",
                [
                    ("00:00:00,100", "00:00:01,400", "第一段旁白测试。"),
                    ("00:00:01,500", "00:00:02,800", "第二段旁白测试。"),
                ],
            )
            ev_dir = tdir / "evidence"
            rep = evaluate_mp4_standalone(
                mp4,
                srt_path=srt,
                expected_srt_path=exp_srt,
                reference_audio_path=ref_wav,
                expect_audio=True,
                evidence_dir=ev_dir,
                case_id="standalone_01",
                expected_aspect="16:9",
                expected_fps=30,
            )
            cmap = _check_map(rep)
            self.assertEqual(cmap["full_decode"]["status"], "PASS")
            self.assertEqual(cmap["audio_stream_energy"]["status"], "PASS")
            self.assertEqual(cmap["audio_reference_alignment"]["status"], "PASS")
            self.assertEqual(cmap["subtitles_integrity"]["status"], "PASS")
            self.assertEqual(cmap["subtitles_integrity"]["metrics"]["exact_comparison"], "PASS")
            self.assertEqual(cmap["instruction_adherence"]["status"], "PASS")
            self.assertEqual(cmap["speech_semantics_review"]["status"], "UNVERIFIED")
            self.assertEqual(rep["deliverable_status"], "REVIEW_REQUIRED")
            self.assertTrue((ev_dir / "sheet_000.jpg").is_file())

            # Dense window verification with red bbox
            win = verify_issue_window(
                mp4,
                time_start_s=0.5,
                time_end_s=2.0,
                evidence_dir=ev_dir / "verify",
                issue_id="A2-03",
                bbox_xywh=[0.44, 0.40, 0.10, 0.11],
                sample_fps=2.0,
            )
            self.assertTrue(win["ok"])
            self.assertEqual(win["frame_count"], 4)  # 0.5, 1.0, 1.5, 2.0
            self.assertTrue(Path(win["strip_path"]).is_file())
            for f in win["frames"]:
                self.assertTrue(Path(f["path"]).is_file())
                self.assertGreater(f["stddev"], 3.5)

    def test_ungrounded_numbers_aspect_mismatch_srt_mismatch_and_vlm_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            # 1. Ungrounded number in project -> REVIEW with scene_id & time window
            pdir = _build_project_fixture(
                tdir,
                slug="grounding_review",
                layout_audit={"s01": {"ok": True}, "s02": {"ok": True}},
            )
            script = VideoScript.model_validate(
                {
                    "meta": {"title": "数字核验", "aspect_ratio": "16:9", "fps": 30},
                    "scenes": [
                        {
                            "id": "s01",
                            "template": "code_motion",
                            "title": "第一幕",
                            "evidence": [{"source": "inputs/source.md"}],
                            "beats": [{"id": "b1", "lines": [{"text": "吞吐量暴涨 888%，远超预期。"}]}],
                        },
                        {
                            "id": "s02",
                            "template": "code_motion",
                            "title": "第二幕",
                            "beats": [{"id": "b1", "lines": [{"text": "总耗时从 100 分钟下降到 70 分钟。"}]}],
                        },
                    ],
                }
            )
            save_script(script, pdir / "script.yaml")
            # Also update SRT + timeline to match new text so subtitles_integrity passes
            tl = json.loads((pdir / "work" / "timeline.json").read_text(encoding="utf-8"))
            tl["scenes"][0]["subtitles"][0]["text"] = "吞吐量暴涨 888%，远超预期。"
            (pdir / "work" / "timeline.json").write_text(json.dumps(tl, ensure_ascii=False), encoding="utf-8")
            _write_srt(
                pdir / "output" / "grounding_review.srt",
                [
                    ("00:00:00,100", "00:00:01,900", "吞吐量暴涨 888%，远超预期。"),
                    ("00:00:02,100", "00:00:03,900", "总耗时从 100 分钟下降到 70 分钟。"),
                ],
            )
            rep = evaluate_project(pdir, config=None, use_vlm=True)
            cmap = _check_map(rep)
            self.assertEqual(cmap["factual_grounding_and_citations"]["status"], "REVIEW")
            self.assertFalse(cmap["factual_grounding_and_citations"]["blocking"])
            self.assertEqual(rep["coverage"]["vlm_review"], "UNVERIFIED")
            fg_issues = [i for i in rep["issues"] if i["check_id"] == "factual_grounding_and_citations"]
            self.assertEqual(len(fg_issues), 1)
            self.assertEqual(fg_issues[0]["scene_id"], "s01")
            self.assertEqual(fg_issues[0]["time_start_s"], 0.0)
            self.assertEqual(fg_issues[0]["time_end_s"], 2.0)

            # 2. Standalone: aspect mismatch -> FAIL blocking; SRT without expected -> exact_comparison UNVERIFIED;
            #    SRT mismatch vs expected -> FAIL blocking
            ref_wav = _write_narration_wav(tdir / "ref2.wav", duration_s=3.0)
            mp4 = _make_video_mp4(tdir / "clip2.mp4", duration_s=3.0, width=640, height=360, fps=30, audio_wav=ref_wav)
            srt = _write_srt(tdir / "clip2.srt", [("00:00:00,100", "00:00:02,500", "实际字幕内容。")])
            bad_exp = _write_srt(tdir / "bad_exp.srt", [("00:00:00,100", "00:00:02,500", "完全不同的预期字幕。")])

            rep_no_exp = evaluate_mp4_standalone(
                mp4,
                srt_path=srt,
                reference_audio_path=ref_wav,
                expected_aspect="3:4",  # mismatch vs 16:9
            )
            cmap_no_exp = _check_map(rep_no_exp)
            self.assertEqual(cmap_no_exp["subtitles_integrity"]["status"], "PASS")
            self.assertEqual(cmap_no_exp["subtitles_integrity"]["metrics"]["exact_comparison"], "UNVERIFIED")
            self.assertEqual(cmap_no_exp["instruction_adherence"]["status"], "FAIL")
            self.assertTrue(cmap_no_exp["instruction_adherence"]["blocking"])
            self.assertEqual(rep_no_exp["deliverable_status"], "REJECTED")

            rep_bad_srt = evaluate_mp4_standalone(
                mp4,
                srt_path=srt,
                expected_srt_path=bad_exp,
                reference_audio_path=ref_wav,
                expected_aspect="16:9",
            )
            cmap_bad_srt = _check_map(rep_bad_srt)
            self.assertEqual(cmap_bad_srt["subtitles_integrity"]["status"], "FAIL")
            self.assertTrue(cmap_bad_srt["subtitles_integrity"]["blocking"])
            self.assertEqual(rep_bad_srt["deliverable_status"], "REJECTED")


if __name__ == "__main__":
    unittest.main()
