from __future__ import annotations

import json
import re
import subprocess
import tempfile
import array
from pathlib import Path
from typing import Dict, List, Tuple

from PIL import Image, ImageDraw, ImageStat

from factory.project_manifest import load_project_manifest, verify_manifest_integrity
from factory.schema import TimelineManifest

SRT_BLOCK_RE = re.compile(
    r"(\d+)\s+(\d{2}:\d{2}:\d{2},\d{3})\s+-->\s+(\d{2}:\d{2}:\d{2},\d{3})\s+(.+?)(?=\n\n|\Z)",
    re.DOTALL,
)


def _srt_ts_to_ms(ts: str) -> int:
    hh, mm, rest = ts.split(":")
    ss, mmm = rest.split(",")
    return int(hh) * 3_600_000 + int(mm) * 60_000 + int(ss) * 1000 + int(mmm)


def _probe_stream_durations_ms(mp4_path: Path) -> Tuple[int, int]:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,duration",
            "-of",
            "json",
            str(mp4_path),
        ],
        text=True,
    )
    info = json.loads(out)
    v_ms = 0
    a_ms = 0
    for st in info.get("streams", []):
        dur_sec = float(st.get("duration") or 0.0)
        if st.get("codec_type") == "video":
            v_ms = int(round(dur_sec * 1000))
        elif st.get("codec_type") == "audio":
            a_ms = int(round(dur_sec * 1000))
    return v_ms, a_ms


def run_qa_checks(
    project_dir: Path,
    manifest: TimelineManifest,
    srt_path: Path,
) -> Dict[str, object]:
    project_dir = Path(project_dir)
    output_dir = project_dir / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    mp4_path = output_dir / f"{project_dir.name}.mp4"
    checks: Dict[str, dict] = {}

    # 1. A/V & timeline duration synchronization check (<= 80ms tolerance including AAC priming packet)
    probe_error = ""
    try:
        v_ms, a_ms = _probe_stream_durations_ms(mp4_path)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        v_ms, a_ms = 0, 0
        probe_error = str(exc)
    expected_ms = manifest.total_duration_ms
    av_delta = abs(v_ms - a_ms)
    timeline_delta = abs(v_ms - expected_ms)
    checks["duration_sync"] = {
        "passed": v_ms > 0 and a_ms > 0 and av_delta <= 80 and timeline_delta <= 50,
        "error": probe_error,
        "video_ms": v_ms,
        "audio_ms": a_ms,
        "expected_ms": expected_ms,
        "av_delta_ms": av_delta,
        "timeline_delta_ms": timeline_delta,
    }

    # 2. SRT monotonicity, bounds & non-empty check
    try:
        srt_raw = srt_path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").strip()
    except (OSError, UnicodeError):
        srt_raw = ""
    blocks = re.split(r"\n\s*\n", srt_raw) if srt_raw else []
    srt_errors: List[str] = []
    parsed = []
    prev_end = 0
    for position, block in enumerate(blocks, 1):
        match = SRT_BLOCK_RE.fullmatch(block)
        if not match:
            srt_errors.append(f"字幕块 #{position} 格式错误")
            continue
        idx_str, start_ts, end_ts, text = match.groups()
        s_ms, e_ms = _srt_ts_to_ms(start_ts), _srt_ts_to_ms(end_ts)
        if int(idx_str) != position or not text.strip():
            srt_errors.append(f"字幕 #{position} 编号或内容无效")
        if any(int(ts[3:5]) >= 60 or int(ts[6:8]) >= 60 for ts in (start_ts, end_ts)):
            srt_errors.append(f"字幕 #{position} 时间格式无效")
        if e_ms <= s_ms or s_ms < prev_end or e_ms > expected_ms + 50:
            srt_errors.append(f"字幕 #{position} 时间无效、重叠或超出视频")
        prev_end = e_ms
        parsed.append((s_ms, e_ms, text.strip()))
    expected = [(c.global_start_ms, c.global_end_ms, c.text.strip()) for sc in manifest.scenes for c in sc.subtitles]
    if not parsed:
        srt_errors.append("SRT 字幕为空")
    if parsed != expected:
        srt_errors.append("SRT 与时间轴字幕不一致")
    checks["subtitles_integrity"] = {
        "passed": not srt_errors,
        "cue_count": len(parsed),
        "errors": srt_errors,
    }

    # 3. Frame non-blank inspection & contact sheet generation
    thumbs: List[Tuple[str, Image.Image]] = []
    blank_scenes: List[str] = []
    visual_errors: List[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        for sc in manifest.scenes:
            mid_sec = (sc.start_ms + sc.duration_ms * 0.55) / 1000.0
            frame_jpg = Path(tmp) / f"{sc.scene_id}.jpg"
            try:
                subprocess.run(
                    ["ffmpeg", "-y", "-v", "error", "-ss", f"{mid_sec:.3f}",
                     "-i", str(mp4_path), "-frames:v", "1", str(frame_jpg)],
                    check=True, capture_output=True,
                )
                with Image.open(frame_jpg) as im:
                    rgb = im.convert("RGB")
                    if sum(ImageStat.Stat(rgb).stddev) / 3.0 < 3.5:
                        blank_scenes.append(sc.scene_id)
                    thumb = rgb.copy()
                    thumb.thumbnail((480, 480), Image.Resampling.LANCZOS)
                    thumbs.append((sc.scene_id, thumb))
            except (OSError, subprocess.SubprocessError) as exc:
                visual_errors.append(f"{sc.scene_id}: {exc}")

    contact_sheet_path = output_dir / "contact_sheet.jpg"
    if thumbs:
        cols = min(4, len(thumbs))
        rows = (len(thumbs) + cols - 1) // cols
        tw, th = thumbs[0][1].size
        pad = 16
        sheet = Image.new("RGB", (cols * (tw + pad) + pad, rows * (th + pad + 24) + pad), (12, 17, 28))
        draw = ImageDraw.Draw(sheet)
        for idx, (sid, tim) in enumerate(thumbs):
            r, c = divmod(idx, cols)
            x = pad + c * (tw + pad)
            y = pad + r * (th + pad + 24)
            sheet.paste(tim, (x, y))
            draw.text((x + 6, y + th + 4), sid, fill=(180, 200, 230))
        sheet.save(contact_sheet_path, format="JPEG", quality=90)

    checks["visual_frames"] = {
        "passed": bool(manifest.scenes) and len(thumbs) == len(manifest.scenes) and not blank_scenes and not visual_errors,
        "errors": visual_errors,
        "blank_scenes": blank_scenes,
        "contact_sheet": str(contact_sheet_path),
    }

    # Decode the delivered audio stream, including all scenes, rather than a source WAV.
    audio_error = ""
    peak = 0
    try:
        with tempfile.TemporaryFile() as pcm:
            subprocess.run(["ffmpeg", "-v", "error", "-i", str(mp4_path), "-map", "0:a:0",
                            "-ac", "1", "-ar", "24000", "-f", "s16le", "-acodec", "pcm_s16le", "-"],
                           stdout=pcm, stderr=subprocess.PIPE, check=True)
            pcm.seek(0)
            while chunk := pcm.read(131072):
                samples = array.array("h")
                samples.frombytes(chunk)
                peak = max(peak, max((abs(x) for x in samples), default=0))
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        audio_error = str(exc)
    checks["audio_non_silent"] = {"passed": peak > 32, "peak": peak, "error": audio_error}

    # 5. Real DOM layout overflow & subtitle-overlap check (captured during browser render)
    layout_issues: List[str] = []
    audit_file = project_dir / "work" / "layout_audit.json"
    audited_count = 0
    if audit_file.is_file():
        try:
            audits = json.loads(audit_file.read_text(encoding="utf-8"))
            if isinstance(audits, dict):
                for sc in manifest.scenes:
                    info = audits.get(sc.scene_id)
                    if not isinstance(info, dict):
                        continue
                    audited_count += 1
                    if not info.get("ok", True):
                        for msg in info.get("issues") or ["画面布局溢出或与字幕重叠"]:
                            layout_issues.append(f"{sc.scene_id}: {msg}")
        except (OSError, ValueError):
            pass
    checks["layout_integrity"] = {
        "passed": not layout_issues,
        "audited_scenes": audited_count,
        "issues": layout_issues,
    }

    # 6. Source fingerprint, original slide order, and locked narration provenance gate
    manifest_check = verify_manifest_integrity(project_dir)
    checks["source_and_lock_integrity"] = manifest_check

    manifest_doc = load_project_manifest(project_dir)
    provenance = {
        "skill_id": str(manifest_doc.get("skill_id") or "") if manifest_doc else "",
        "skill_version": str(manifest_doc.get("skill_version") or "") if manifest_doc else "",
        "skill_mode": str(manifest_doc.get("skill_mode") or "") if manifest_doc else "",
        "sources_count": len(manifest_doc.get("sources") or []) if manifest_doc else 0,
        "quality_gates": list(manifest_doc.get("quality_gates") or []) if manifest_doc else [],
        "skill_runs": list(manifest_doc.get("skill_runs") or [])[-5:] if manifest_doc else [],
    }

    overall_passed = all(c["passed"] for c in checks.values())
    report = {
        "passed": overall_passed,
        "mp4_path": str(mp4_path),
        "provenance": provenance,
        "checks": checks,
    }
    (output_dir / "qa_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return report
