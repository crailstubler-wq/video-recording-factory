from __future__ import annotations

import hashlib
import json
import math
import random
import shutil
import subprocess
import time
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

DEFAULT_BENCHMARK_PATH = Path(__file__).resolve().parent / "benchmark_tasks.json"
DEFAULT_PILOT_EVIDENCE_DIRS = (
    Path(__file__).resolve().parent / "pilot_evidence",
    Path("/Users/kunli/.gemini/antigravity-cli/brain/bbbf0f96-8754-41f9-9759-4b1700c13cd1/scratch/eval_pack/evidence"),
)

# Embedded faithful copy of the 5 historical pilot cases + pure-tone control
# from Video_Eval_V1_实测与接入建议.md Section 2 so regression works even on
# fresh machines where the scratch pilot_evidence folder is absent.
_EMBEDDED_PILOT_METRICS: List[Dict[str, Any]] = [
    {
        "id": "L1",
        "sha256": "2eec6677f69118e4fd2c9348fe4b901f953fc270f48cc564582b4d8eccb78106",
        "file": "利特尔定律_动态科普.mp4",
        "duration_s": 77.0,
        "resolution": [1600, 900],
        "fps": "24/1",
        "audio_stream": False,
        "audio_codec": None,
        "full_decode": "pass",
        "audio_gate": "fail",
        "reference_alignment": "fail_missing_audio",
        "low_motion_candidates_s": [[24.5, 28.0], [28.25, 37.0], [39.25, 41.25], [42.25, 45.0], [46.0, 49.0], [49.5, 57.75], [58.0, 62.0], [62.5, 72.0], [72.5, 77.0]],
    },
    {
        "id": "L2",
        "sha256": "beecbc6133ec403cad392083bc65977233edd09b485ae3f5cc46eb0fdc56ea68",
        "file": "利特尔定律_V2_动画重制.mp4",
        "duration_s": 77.0,
        "resolution": [1600, 900],
        "fps": "24/1",
        "audio_stream": False,
        "audio_codec": None,
        "full_decode": "pass",
        "audio_gate": "fail",
        "reference_alignment": "fail_missing_audio",
        "low_motion_candidates_s": [[24.5, 26.75], [27.0, 29.5], [31.0, 35.5], [49.0, 53.5]],
    },
    {
        "id": "L3",
        "sha256": "aa7c8374e9de79aab992b6ee8a9261e360cfb6670e233b85f3cf93bad5600ed1",
        "file": "利特尔定律_V3_有声动画科普.mp4",
        "duration_s": 77.042,
        "resolution": [1600, 900],
        "fps": "24/1",
        "audio_stream": True,
        "audio_codec": "aac",
        "full_decode": "pass",
        "audio_rms_dbfs": -19.54,
        "audio_peak_dbfs": -1.25,
        "audio_gate": "pass",
        "audio_duration_s": 77.056,
        "reference_pass": 17,
        "reference_total": 17,
        "low_motion_candidates_s": [[24.75, 26.75], [27.0, 29.25], [30.75, 34.75], [47.5, 53.0]],
    },
    {
        "id": "A1",
        "sha256": "117b31b52c254f529c9bc28ab0d68e52dd7083cc679443f3c3f2c460653d6e0b",
        "file": "阿姆达尔定律_Cinetic有声科普.mp4",
        "duration_s": 44.967,
        "resolution": [1600, 900],
        "fps": "30/1",
        "audio_stream": True,
        "audio_codec": "aac",
        "full_decode": "pass",
        "audio_rms_dbfs": -20.71,
        "audio_peak_dbfs": -1.26,
        "audio_gate": "pass",
        "audio_duration_s": 44.971,
        "reference_pass": 10,
        "reference_total": 10,
        "low_motion_candidates_s": [[4.75, 6.75], [10.25, 12.25], [15.25, 17.25], [23.0, 25.25], [25.75, 30.0], [30.5, 34.75], [35.25, 39.0], [39.25, 45.0]],
    },
    {
        "id": "A2",
        "sha256": "42d39e02969253555893ddbe03dd69eef22e85cb56019927183774b502cb0686",
        "file": "阿姆达尔定律_Cinetic_V2_立体叙事.mp4",
        "duration_s": 44.967,
        "resolution": [1920, 1080],
        "fps": "60/1",
        "audio_stream": True,
        "audio_codec": "aac",
        "full_decode": "pass",
        "audio_rms_dbfs": -20.53,
        "audio_peak_dbfs": -1.35,
        "audio_gate": "pass",
        "audio_duration_s": 44.971,
        "reference_pass": 10,
        "reference_total": 10,
        "low_motion_candidates_s": [[26.75, 30.0], [39.0, 45.0]],
    },
]

_EMBEDDED_TONE_CONTROL: Dict[str, Any] = {
    "id": "negative_tone",
    "rms_dbfs": -21.08,
    "energy_gate": "pass",
    "reference_pass": 0,
    "reference_total": 17,
    "corrs": [-0.0037, 0.0033, -0.0009, -0.0048, -0.0002, 0.0004, -0.0054, -0.0097, -0.0117, 0.0075, -0.0138, 0.0047, -0.0015, -0.0029, 0.0047, -0.004, 0.0108],
}


def load_benchmark_suite(path: Optional[Path] = None) -> Dict[str, Any]:
    """Load the 10-task benchmark suite definition from evals/benchmark_tasks.json."""
    target = Path(path) if path is not None else DEFAULT_BENCHMARK_PATH
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
        raise ValueError(f"Invalid benchmark suite format: {target}")
    return data


def _resolve_pilot_paths(
    pilot_metrics_path: Optional[Path] = None,
    tone_control_path: Optional[Path] = None,
) -> Tuple[Optional[Path], Optional[Path]]:
    m_path = Path(pilot_metrics_path) if pilot_metrics_path else None
    t_path = Path(tone_control_path) if tone_control_path else None
    if m_path and m_path.is_dir():
        cand_m = m_path / "metrics.json"
        if not cand_m.is_file():
            cand_m = m_path / "evidence" / "metrics.json"
        cand_t = m_path / "tone_control.json"
        if not cand_t.is_file():
            cand_t = m_path / "evidence" / "tone_control.json"
        m_path = cand_m if cand_m.is_file() else None
        if t_path is None:
            t_path = cand_t if cand_t.is_file() else None
    if m_path is None or t_path is None:
        for d in DEFAULT_PILOT_EVIDENCE_DIRS:
            if m_path is None and (d / "metrics.json").is_file():
                m_path = d / "metrics.json"
            if t_path is None and (d / "tone_control.json").is_file():
                t_path = d / "tone_control.json"
    return m_path, t_path


def classify_pilot_case(case: Dict[str, Any], *, expect_audio: bool = True) -> Dict[str, Any]:
    """Apply Video Eval V1 P0 classification rules to a pilot metrics/control record."""
    cid = str(case.get("id") or "unknown")
    blocking_reasons: List[str] = []

    if case.get("full_decode") is not None and str(case.get("full_decode")).lower() != "pass":
        blocking_reasons.append("full_decode_failed")

    has_audio = case.get("audio_stream")
    if has_audio is None:
        # tone_control.json is an audio-only negative control with valid energy
        has_audio = case.get("rms_dbfs") is not None or case.get("audio_rms_dbfs") is not None
    rms_dbfs = case.get("audio_rms_dbfs")
    if rms_dbfs is None:
        rms_dbfs = case.get("rms_dbfs")

    audio_energy_status = "PASS"
    if expect_audio:
        if not has_audio:
            audio_energy_status = "FAIL"
            blocking_reasons.append("missing_audio_stream")
        elif rms_dbfs is None or float(rms_dbfs) <= -45.0:
            audio_energy_status = "FAIL"
            blocking_reasons.append("audio_silent_below_threshold")

    ref_total = case.get("reference_total")
    ref_pass = case.get("reference_pass")
    ref_raw = case.get("reference_alignment")
    if expect_audio and not has_audio:
        ref_status = "FAIL"
        blocking_reasons.append("reference_alignment_missing_audio")
    elif isinstance(ref_total, int) and ref_total > 0 and isinstance(ref_pass, int):
        ratio = ref_pass / float(ref_total)
        if ref_pass == 0 or ratio < 0.70:
            ref_status = "FAIL"
            blocking_reasons.append(f"reference_alignment_failed_{ref_pass}_of_{ref_total}")
        elif ratio < 1.0:
            ref_status = "REVIEW"
        else:
            ref_status = "PASS"
    elif str(ref_raw or "").startswith("fail"):
        ref_status = "FAIL"
        blocking_reasons.append(str(ref_raw))
    else:
        ref_status = "UNVERIFIED"

    dur_v = case.get("duration_s")
    dur_a = case.get("audio_duration_s")
    if expect_audio and has_audio and dur_v is not None and dur_a is not None:
        if abs(float(dur_v) - float(dur_a)) * 1000.0 > 80.0:
            blocking_reasons.append("av_duration_drift_exceeds_80ms")

    low_motion_ranges = case.get("low_motion_candidates_s") or []
    low_motion_total_s = round(sum(max(0.0, float(e) - float(s)) for s, e in low_motion_ranges), 2)

    has_blocking_failure = len(blocking_reasons) > 0
    # Speech semantics are unverified in offline pilot playback -> NEVER auto-ACCEPTED.
    deliverable_status = "REJECTED" if has_blocking_failure else "REVIEW_REQUIRED"

    return {
        "id": cid,
        "deliverable_status": deliverable_status,
        "has_blocking_failure": has_blocking_failure,
        "blocking_reasons": blocking_reasons,
        "audio_energy_status": audio_energy_status,
        "reference_alignment_status": ref_status,
        "speech_semantics_status": "UNVERIFIED",
        "low_motion_total_s": low_motion_total_s,
    }


def run_historical_pilot_regression(
    pilot_metrics_path: Optional[Path] = None,
    tone_control_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Verify Video Eval V1 classification against the 5 historical cases (L1/L2/L3/A1/A2) + pure-tone control."""
    m_path, t_path = _resolve_pilot_paths(pilot_metrics_path, tone_control_path)
    if m_path and m_path.is_file():
        metrics_cases = json.loads(m_path.read_text(encoding="utf-8"))
        metrics_source = str(m_path)
    else:
        metrics_cases = list(_EMBEDDED_PILOT_METRICS)
        metrics_source = "embedded_pilot_fixture"

    if t_path and t_path.is_file():
        tone_case = json.loads(t_path.read_text(encoding="utf-8"))
        tone_source = str(t_path)
    else:
        tone_case = dict(_EMBEDDED_TONE_CONTROL)
        tone_source = "embedded_tone_fixture"

    expected_outcomes = {
        "L1": {"deliverable_status": "REJECTED", "has_blocking_failure": True, "is_defect": True},
        "L2": {"deliverable_status": "REJECTED", "has_blocking_failure": True, "is_defect": True},
        "negative_tone": {"deliverable_status": "REJECTED", "has_blocking_failure": True, "is_defect": True},
        "L3": {"deliverable_status": "REVIEW_REQUIRED", "has_blocking_failure": False, "is_defect": False},
        "A1": {"deliverable_status": "REVIEW_REQUIRED", "has_blocking_failure": False, "is_defect": False},
        "A2": {"deliverable_status": "REVIEW_REQUIRED", "has_blocking_failure": False, "is_defect": False},
    }

    all_cases = list(metrics_cases) + [tone_case]
    results: List[Dict[str, Any]] = []
    defects_total = 0
    defects_recalled = 0
    false_passes = 0
    false_rejects = 0
    auto_accepted = 0
    assertions_failed: List[str] = []

    for item in all_cases:
        classified = classify_pilot_case(item, expect_audio=True)
        cid = classified["id"]
        exp = expected_outcomes.get(cid)
        matched = True
        if exp:
            if exp["is_defect"]:
                defects_total += 1
                if classified["has_blocking_failure"] and classified["deliverable_status"] == "REJECTED":
                    defects_recalled += 1
                else:
                    false_passes += 1
                    matched = False
                    assertions_failed.append(
                        f"{cid}: expected REJECTED (blocking defect), got {classified['deliverable_status']}"
                    )
            else:
                if classified["deliverable_status"] == "ACCEPTED":
                    auto_accepted += 1
                    matched = False
                    assertions_failed.append(f"{cid}: must NOT auto-ACCEPT without speech semantics verification")
                elif classified["deliverable_status"] != exp["deliverable_status"] or classified["has_blocking_failure"]:
                    false_rejects += 1
                    matched = False
                    assertions_failed.append(
                        f"{cid}: expected {exp['deliverable_status']}, got {classified['deliverable_status']} ({classified['blocking_reasons']})"
                    )
        classified["matched_expectation"] = matched
        results.append(classified)

    defect_recall = round(defects_recalled / defects_total, 4) if defects_total else 1.0
    passed = (
        len(assertions_failed) == 0
        and defect_recall == 1.0
        and false_passes == 0
        and false_rejects == 0
        and auto_accepted == 0
    )

    return {
        "suite": "historical_pilot_regression",
        "passed": passed,
        "metrics_source": metrics_source,
        "tone_source": tone_source,
        "cases_evaluated": len(results),
        "defects_total": defects_total,
        "defects_recalled": defects_recalled,
        "defect_recall": defect_recall,
        "false_passes": false_passes,
        "false_rejects": false_rejects,
        "auto_accepted_count": auto_accepted,
        "assertions_failed": assertions_failed,
        "cases": results,
    }


def _write_pcm16_wav(path: Path, samples: np.ndarray, sample_rate: int = 16000) -> None:
    clipped = np.clip(samples, -1.0, 1.0)
    pcm = (clipped * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())


def _generate_speech_like_wav(path: Path, duration_s: float = 3.0, sample_rate: int = 16000) -> None:
    """Create a deterministic, broadband, amplitude-modulated waveform distinct from a 440Hz pure sine."""
    rng = np.random.default_rng(202604)
    n = int(round(duration_s * sample_rate))
    t = np.arange(n, dtype=np.float64) / float(sample_rate)
    # Syllabic envelope + multi-formant harmonics + light fricative noise
    envelope = 0.55 + 0.45 * np.sin(2.0 * math.pi * 3.2 * t) * np.cos(2.0 * math.pi * 1.1 * t)
    carrier = (
        0.42 * np.sin(2.0 * math.pi * 185.0 * t + 0.8 * np.sin(2.0 * math.pi * 2.5 * t))
        + 0.28 * np.sin(2.0 * math.pi * 520.0 * t)
        + 0.18 * np.sin(2.0 * math.pi * 1140.0 * t)
        + 0.12 * rng.normal(0.0, 0.35, size=n)
    )
    sig = carrier * envelope
    # Normalize to ~ -19.5 dBFS RMS
    rms = float(np.sqrt(np.mean(sig * sig))) or 1.0
    target_rms = 10.0 ** (-19.5 / 20.0)
    sig = sig * (target_rms / rms)
    _write_pcm16_wav(path, sig, sample_rate=sample_rate)


def _generate_pure_tone_wav(path: Path, duration_s: float = 3.0, freq_hz: float = 440.0, sample_rate: int = 16000) -> None:
    n = int(round(duration_s * sample_rate))
    t = np.arange(n, dtype=np.float64) / float(sample_rate)
    sig = np.sin(2.0 * math.pi * freq_hz * t)
    target_rms = 10.0 ** (-21.0 / 20.0)
    rms = float(np.sqrt(np.mean(sig * sig))) or 1.0
    sig = sig * (target_rms / rms)
    _write_pcm16_wav(path, sig, sample_rate=sample_rate)


def run_synthetic_negative_suite(work_dir: Path) -> Dict[str, Any]:
    """Generate real synthetic MP4s via FFmpeg and run evaluate_mp4_standalone end-to-end."""
    from factory.video_eval import evaluate_mp4_standalone

    base = Path(work_dir).resolve()
    base.mkdir(parents=True, exist_ok=True)
    duration_s = 3.0

    ref_wav = base / "reference_narration.wav"
    tone_wav = base / "pure_tone_440hz.wav"
    srt_path = base / "sample.srt"
    _generate_speech_like_wav(ref_wav, duration_s=duration_s)
    _generate_pure_tone_wav(tone_wav, duration_s=duration_s)
    srt_path.write_text(
        "1\n00:00:00,000 --> 00:00:01,500\n系统验证第一段旁白字幕。\n\n"
        "2\n00:00:01,500 --> 00:00:03,000\n系统验证第二段旁白字幕。\n",
        encoding="utf-8",
    )

    silent_mp4 = base / "silent_no_audio.mp4"
    tone_mp4 = base / "pure_tone_negative.mp4"
    valid_mp4 = base / "valid_narrated.mp4"

    # Animated testsrc2 ensures non-blank, non-static frames
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=24:duration={duration_s}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an",
            str(silent_mp4),
        ],
        check=True,
    )
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=24:duration={duration_s}",
            "-i", str(tone_wav),
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-shortest",
            str(tone_mp4),
        ],
        check=True,
    )
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=24:duration={duration_s}",
            "-i", str(ref_wav),
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-shortest",
            str(valid_mp4),
        ],
        check=True,
    )

    specs = [
        ("silent_no_audio", silent_mp4, True, "REJECTED", True),
        ("pure_tone_negative", tone_mp4, True, "REJECTED", True),
        ("valid_narrated", valid_mp4, False, "REVIEW_REQUIRED", False),
    ]

    case_results: List[Dict[str, Any]] = []
    defects_total = 0
    defects_recalled = 0
    false_passes = 0
    false_positives = 0
    total_latency_s = 0.0
    assertions_failed: List[str] = []

    for cid, mp4_file, is_defect, exp_status, exp_blocking in specs:
        t0 = time.monotonic()
        rep = evaluate_mp4_standalone(
            mp4_file,
            srt_path=srt_path,
            expected_srt_path=srt_path,
            reference_audio_path=ref_wav,
            expect_audio=True,
            evidence_dir=base / f"evidence_{cid}",
            case_id=cid,
        )
        elapsed = round(time.monotonic() - t0, 3)
        total_latency_s += elapsed
        actual_status = str(rep.get("deliverable_status") or "")
        actual_blocking = bool(rep.get("has_blocking_failure"))
        checks_by_id = {str(c.get("id")): c.get("status") for c in (rep.get("checks") or []) if isinstance(c, dict)}

        matched = True
        if is_defect:
            defects_total += 1
            if actual_blocking and actual_status == "REJECTED":
                defects_recalled += 1
            else:
                false_passes += 1
                matched = False
                assertions_failed.append(f"{cid}: expected REJECTED/blocking, got {actual_status} (blocking={actual_blocking})")
            if cid == "pure_tone_negative":
                if checks_by_id.get("audio_stream_energy") != "PASS":
                    matched = False
                    assertions_failed.append(f"{cid}: expected audio_stream_energy PASS, got {checks_by_id.get('audio_stream_energy')}")
                if checks_by_id.get("audio_reference_alignment") != "FAIL":
                    matched = False
                    assertions_failed.append(f"{cid}: expected audio_reference_alignment FAIL, got {checks_by_id.get('audio_reference_alignment')}")
        else:
            if actual_status != exp_status or actual_blocking != exp_blocking:
                false_positives += 1
                matched = False
                assertions_failed.append(f"{cid}: expected {exp_status} (blocking={exp_blocking}), got {actual_status} (blocking={actual_blocking})")

        case_results.append(
            {
                "id": cid,
                "mp4": str(mp4_file),
                "deliverable_status": actual_status,
                "has_blocking_failure": actual_blocking,
                "checks": checks_by_id,
                "latency_s": elapsed,
                "matched_expectation": matched,
            }
        )

    defect_recall = round(defects_recalled / defects_total, 4) if defects_total else 1.0
    passed = len(assertions_failed) == 0 and defect_recall == 1.0 and false_passes == 0 and false_positives == 0
    return {
        "suite": "synthetic_negative_suite",
        "passed": passed,
        "cases_evaluated": len(case_results),
        "defects_total": defects_total,
        "defects_recalled": defects_recalled,
        "defect_recall": defect_recall,
        "false_passes": false_passes,
        "false_positives": false_positives,
        "total_latency_s": round(total_latency_s, 3),
        "avg_latency_s": round(total_latency_s / max(1, len(case_results)), 3),
        "assertions_failed": assertions_failed,
        "cases": case_results,
    }


def append_eval_ledger(ledger_path: Path, record: Dict[str, Any]) -> Dict[str, Any]:
    """Append an evaluation/benchmark run record to a JSONL ledger."""
    path = Path(ledger_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = dict(record)
    entry.setdefault("recorded_at", datetime.now(timezone.utc).isoformat())
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def summarize_ledger(ledger_path: Path) -> Dict[str, Any]:
    """Summarize defect recall, false positives, first-pass acceptance, rework, cost/latency, and human agreement."""
    path = Path(ledger_path)
    if not path.is_file():
        return {
            "count": 0,
            "defect_recall_avg": None,
            "false_positives_total": 0,
            "first_pass_acceptance_rate": None,
            "rework_minutes_avg": None,
            "cost_usd_total": 0.0,
            "latency_s_avg": None,
            "human_model_mae": None,
            "human_model_pairs": 0,
        }

    records: List[Dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                records.append(obj)
        except ValueError:
            continue

    def _nums(key: str) -> List[float]:
        out: List[float] = []
        for r in records:
            v = r.get(key)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out.append(float(v))
        return out

    recalls = _nums("defect_recall")
    fps = _nums("false_positives")
    reworks = _nums("rework_minutes")
    costs = _nums("cost_usd")
    latencies = _nums("latency_s")
    first_pass_flags = [bool(r["first_pass_accepted"]) for r in records if "first_pass_accepted" in r and r["first_pass_accepted"] is not None]

    diffs: List[float] = []
    for r in records:
        hs = r.get("human_score")
        ms = r.get("model_score")
        if isinstance(hs, (int, float)) and isinstance(ms, (int, float)) and not isinstance(hs, bool) and not isinstance(ms, bool):
            diffs.append(abs(float(hs) - float(ms)))

    return {
        "count": len(records),
        "defect_recall_avg": round(sum(recalls) / len(recalls), 4) if recalls else None,
        "false_positives_total": int(sum(fps)),
        "first_pass_acceptance_rate": round(sum(1 for x in first_pass_flags if x) / len(first_pass_flags), 4) if first_pass_flags else None,
        "rework_minutes_avg": round(sum(reworks) / len(reworks), 2) if reworks else None,
        "cost_usd_total": round(sum(costs), 4),
        "latency_s_avg": round(sum(latencies) / len(latencies), 3) if latencies else None,
        "human_model_mae": round(sum(diffs) / len(diffs), 3) if diffs else None,
        "human_model_pairs": len(diffs),
    }


def _copy_blind_artifacts(src_dir: Path, dst_dir: Path, slot_prefix: str) -> List[str]:
    dst_dir.mkdir(parents=True, exist_ok=True)
    copied: List[str] = []
    if not src_dir.is_dir():
        return copied
    # Look for deliverable files in src_dir or src_dir/output
    search_dirs = [src_dir]
    if (src_dir / "output").is_dir():
        search_dirs.insert(0, src_dir / "output")

    seen_exts: set[str] = set()
    for sdir in search_dirs:
        for ext in (".mp4", ".srt"):
            if ext in seen_exts:
                continue
            matches = sorted(p for p in sdir.glob(f"*{ext}") if p.is_file() and not p.name.endswith(".clean.mp4"))
            if matches:
                target = dst_dir / f"{slot_prefix}{ext}"
                shutil.copy2(matches[0], target)
                copied.append(target.name)
                seen_exts.add(ext)
    return copied


def create_blind_ab_pack(
    task_id: str,
    variant_a_dir: Path,
    variant_b_dir: Path,
    out_dir: Path,
    *,
    seed: int = 42,
    label_a: str = "variant_a",
    label_b: str = "variant_b",
) -> Dict[str, Any]:
    """Create randomized balanced AB and BA blind comparison manifests with hidden version labels."""
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    dir_a = Path(variant_a_dir).resolve()
    dir_b = Path(variant_b_dir).resolve()

    rng = random.Random(f"{seed}:{task_id}")
    # Randomize which variant appears first in pair 1, then invert in pair 2 to guarantee balanced AB & BA
    first_is_a = rng.choice([True, False])
    pair_orders = [
        ("pair_1", [(dir_a, label_a), (dir_b, label_b)] if first_is_a else [(dir_b, label_b), (dir_a, label_a)]),
        ("pair_2", [(dir_b, label_b), (dir_a, label_a)] if first_is_a else [(dir_a, label_a), (dir_b, label_b)]),
    ]

    blind_pairs: List[Dict[str, Any]] = []
    secret_pairs: List[Dict[str, Any]] = []

    for pair_key, ordered in pair_orders:
        pair_token = hashlib.sha256(f"{seed}:{task_id}:{pair_key}".encode("utf-8")).hexdigest()[:8]
        pair_dir = out / f"blind_{pair_token}"
        blind_options: List[Dict[str, Any]] = []
        secret_mapping: Dict[str, Dict[str, Any]] = {}
        for idx, (v_dir, v_label) in enumerate(ordered, start=1):
            slot = f"option_{idx}"
            slot_dir = pair_dir / slot
            files = _copy_blind_artifacts(v_dir, slot_dir, slot)
            blind_options.append(
                {
                    "slot": slot,
                    "display_label": f"样本 {idx}",
                    "dir": str(slot_dir.relative_to(out)),
                    "files": files,
                }
            )
            secret_mapping[slot] = {
                "variant_label": v_label,
                "source_dir": str(v_dir),
            }
        blind_pairs.append(
            {
                "pair_id": f"{task_id}_{pair_token}",
                "options": blind_options,
                "dimensions": [
                    "instruction_following",
                    "factual_accuracy",
                    "asset_fidelity",
                    "narrative_value",
                    "visual_motion",
                    "audio_av_sync",
                ],
                "instructions": "请按 6 个维度独立评分（1~5档），并在评语中给出时间戳证据；请勿猜测样本版本来源。",
            }
        )
        secret_pairs.append(
            {
                "pair_id": f"{task_id}_{pair_token}",
                "order_type": "AB" if ordered[0][1] == label_a else "BA",
                "slots": secret_mapping,
            }
        )

    blind_manifest = {
        "schema_version": "1.0",
        "task_id": task_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "balanced_ab_ba": True,
        "pairs": blind_pairs,
    }
    secret_key_map = {
        "schema_version": "1.0",
        "task_id": task_id,
        "seed": seed,
        "created_at": blind_manifest["created_at"],
        "pairs": secret_pairs,
    }

    blind_path = out / "blind_manifest.json"
    secret_path = out / "secret_key_map.json"
    blind_path.write_text(json.dumps(blind_manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    secret_path.write_text(json.dumps(secret_key_map, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "task_id": task_id,
        "out_dir": str(out),
        "blind_manifest_path": str(blind_path),
        "secret_key_map_path": str(secret_path),
        "blind_manifest": blind_manifest,
        "secret_key_map": secret_key_map,
    }
