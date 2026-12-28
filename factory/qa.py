from __future__ import annotations

import array
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

from PIL import Image, ImageDraw, ImageStat

from factory.doc_digest import check_numeric_grounding
from factory.ingest import DOC_EXTS, extract_text_from_file
from factory.project_manifest import _atomic_write_json, load_project_manifest, verify_manifest_integrity
from factory.schema import TimelineManifest, VideoScript, load_script
from factory.stage_gate import (
    _inspect_script,
    delivery_file_signature,
    delivery_source_snapshot,
    qa_result_status,
    read_delivery_json,
    video_artifact_paths,
)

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
    *,
    build_script: VideoScript | None = None,
    build_source_hash: str | None = None,
) -> Dict[str, object]:
    project_dir = Path(project_dir)
    output_dir = project_dir / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    mp4_path = output_dir / f"{project_dir.name}.mp4"
    qa_path = output_dir / "qa_report.json"
    script_exists, _script_valid, script_hash, voice_hash = _inspect_script(project_dir)
    artifacts = {
        key: list(signature)
        for key, path in video_artifact_paths(project_dir).items()
        if (signature := delivery_file_signature(path)) is not None
    }
    source_hash, latest_source_ns = delivery_source_snapshot(project_dir)
    script_sig = delivery_file_signature(project_dir / "script.yaml")
    timeline_sig = delivery_file_signature(project_dir / "work" / "timeline.json")
    # Subtitles and the timeline are generated before assembly. Use the earliest
    # available timestamp so a later QA run cannot bless edited inputs.
    generated_ns = min(
        sig[0] for sig in (timeline_sig, artifacts.get("video"), artifacts.get("subtitle")) if sig
    ) if artifacts.get("video") else 0
    inputs_changed = bool(
        generated_ns and max(latest_source_ns, script_sig[0] if script_sig else 0) > generated_ns
    )
    if generated_ns and artifacts.get("clean_video", [generated_ns])[0] < generated_ns:
        # A burned-only build can leave the previous clean variant on disk.
        artifacts.pop("clean_video")
    delivery = {"sources": source_hash, "artifacts": artifacts, "inputs_changed": inputs_changed}
    if build_script is not None:
        from factory.stage_gate import script_hashes

        script_hash, voice_hash = script_hashes(build_script.model_dump())
        delivery["sources"] = build_source_hash if build_source_hash is not None else source_hash
        delivery["inputs_changed"] = build_source_hash is not None and build_source_hash != source_hash
    previous = read_delivery_json(qa_path)
    previous_delivery = previous.get("delivery")
    if build_script is None and isinstance(previous_delivery, dict):
        previous_artifacts = previous_delivery.get("artifacts")
        if (
            isinstance(previous_artifacts, dict)
            and artifacts.get("video")
            and artifacts.get("video") == previous_artifacts.get("video")
        ):
            # Rechecking the existing MP4 keeps its original source and subtitle provenance.
            delivery = previous_delivery
            script_hash = str(previous.get("script_hash") or "")
            voice_hash = str(previous.get("voice_hash") or "")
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

    # 4. Single-pass full A/V decode of burned MP4 (plus PCM peak extraction) and optional clean MP4 check
    burned_decode_errors: List[str] = []
    audio_error = ""
    peak = 0
    if not mp4_path.is_file():
        burned_decode_errors.append(f"成品视频不存在: {mp4_path.name}")
        audio_error = f"成品视频不存在: {mp4_path.name}"
    else:
        try:
            with tempfile.TemporaryFile() as pcm:
                res = subprocess.run(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-i",
                        str(mp4_path),
                        "-map",
                        "0:v:0",
                        "-f",
                        "null",
                        os.devnull,
                        "-map",
                        "0:a:0",
                        "-ac",
                        "1",
                        "-ar",
                        "24000",
                        "-f",
                        "s16le",
                        "-acodec",
                        "pcm_s16le",
                        "pipe:1",
                    ],
                    stdout=pcm,
                    stderr=subprocess.PIPE,
                    check=False,
                )
                stderr_txt = (res.stderr or b"").decode("utf-8", errors="replace").strip()
                if res.returncode != 0:
                    burned_decode_errors.append(f"烧录版全流解码失败（退出码 {res.returncode}）: {stderr_txt or '未知错误'}")
                    audio_error = stderr_txt or f"ffmpeg 退出码 {res.returncode}"
                elif stderr_txt:
                    burned_decode_errors.append(f"烧录版解码产生错误输出: {stderr_txt}")
                    audio_error = stderr_txt
                pcm.seek(0)
                while chunk := pcm.read(131072):
                    samples = array.array("h")
                    samples.frombytes(chunk)
                    peak = max(peak, max((abs(x) for x in samples), default=0))
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            burned_decode_errors.append(str(exc))
            audio_error = str(exc)

    clean_mp4_path = output_dir / f"{project_dir.name}.clean.mp4"
    clean_checked = False
    clean_passed = True
    clean_errors: List[str] = []
    clean_v_ms = 0
    clean_a_ms = 0
    clean_duration_delta = 0
    if "clean_video" in artifacts:
        clean_checked = True
        try:
            clean_res = subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-i",
                    str(clean_mp4_path),
                    "-map",
                    "0:v:0",
                    "-map",
                    "0:a:0",
                    "-f",
                    "null",
                    os.devnull,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                check=False,
            )
            clean_stderr = (clean_res.stderr or b"").decode("utf-8", errors="replace").strip()
            if clean_res.returncode != 0:
                clean_errors.append(f"干净版全流解码失败（退出码 {clean_res.returncode}）: {clean_stderr or '未知错误'}")
            elif clean_stderr:
                clean_errors.append(f"干净版解码产生错误输出: {clean_stderr}")
            clean_v_ms, clean_a_ms = _probe_stream_durations_ms(clean_mp4_path)
            clean_duration_delta = abs(clean_v_ms - v_ms) if v_ms > 0 else abs(clean_v_ms - expected_ms)
            if clean_v_ms <= 0 or clean_a_ms <= 0:
                clean_errors.append("干净版缺少有效视频或音频时长")
            elif abs(clean_v_ms - expected_ms) > 50 or (v_ms > 0 and clean_duration_delta > 50):
                clean_errors.append(
                    f"干净版视频时长不一致（clean={clean_v_ms}ms, burned={v_ms}ms, expected={expected_ms}ms）"
                )
            elif abs(clean_v_ms - clean_a_ms) > 80:
                clean_errors.append(
                    f"干净版音画时长偏差过大（video={clean_v_ms}ms, audio={clean_a_ms}ms）"
                )
        except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
            clean_errors.append(str(exc))
        clean_passed = not clean_errors

    checks["full_decode"] = {
        "passed": (not burned_decode_errors) and clean_passed,
        "burned_passed": not burned_decode_errors,
        "burned_errors": burned_decode_errors,
        "clean_checked": clean_checked,
        "clean_passed": clean_passed,
        "clean_video_ms": clean_v_ms,
        "clean_audio_ms": clean_a_ms,
        "clean_duration_delta_ms": clean_duration_delta,
        "clean_errors": clean_errors,
    }
    checks["audio_non_silent"] = {"passed": peak > 32 and not audio_error, "peak": peak, "error": audio_error}

    # 5. Real DOM layout overflow, subtitle-overlap, content coverage & caption metrics check
    layout_issues: List[str] = []
    layout_warnings: List[str] = []
    missing_audit_scenes: List[str] = []
    coverage_issues: List[str] = []
    coverage_by_scene: Dict[str, Any] = {}
    coverage_checked = 0
    caption_metrics_by_scene: Dict[str, Any] = {}
    caption_warnings: List[str] = []
    audit_file = project_dir / "work" / "layout_audit.json"
    audited_count = 0
    layout_status = "no_audit_file"
    if audit_file.is_file():
        layout_status = "audited"
        try:
            audits = json.loads(audit_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            layout_status = "corrupt_audit_file"
            layout_issues.append(f"work/layout_audit.json 损坏或格式无效: {exc}")
            audits = None
        if audits is not None and not isinstance(audits, dict):
            layout_status = "corrupt_audit_file"
            layout_issues.append("work/layout_audit.json 顶层结构必须为对象")
        elif isinstance(audits, dict):
            for sc in manifest.scenes:
                info = audits.get(sc.scene_id)
                if not isinstance(info, dict):
                    missing_audit_scenes.append(sc.scene_id)
                    layout_issues.append(f"{sc.scene_id}: 缺少布局审计记录")
                    continue
                audited_count += 1
                if not info.get("ok", True):
                    for msg in info.get("issues") or ["画面布局溢出或与字幕重叠"]:
                        layout_issues.append(f"{sc.scene_id}: {msg}")
                cov = info.get("coverage")
                if isinstance(cov, dict):
                    coverage_checked += 1
                    hidden = cov.get("hidden_indices") or []
                    cov_ok = cov.get("ok", True) is not False and not (isinstance(hidden, list) and len(hidden) > 0)
                    coverage_by_scene[sc.scene_id] = {
                        "expected": cov.get("expected"),
                        "visible": cov.get("visible"),
                        "hidden_indices": list(hidden) if isinstance(hidden, list) else [],
                        "ok": cov_ok,
                    }
                    if not cov_ok:
                        coverage_issues.append(
                            f"{sc.scene_id}: 内容覆盖不全（expected={cov.get('expected')}, "
                            f"visible={cov.get('visible')}, hidden_indices={list(hidden) if isinstance(hidden, list) else hidden}）"
                        )
                c_metrics = info.get("caption_metrics")
                if isinstance(c_metrics, dict):
                    caption_metrics_by_scene[sc.scene_id] = c_metrics
                c_warns = info.get("caption_warnings")
                if isinstance(c_warns, list):
                    for w in c_warns:
                        if w:
                            caption_warnings.append(f"{sc.scene_id}: {w}")
    else:
        layout_warnings.append("未找到 work/layout_audit.json，跳过 DOM 布局审计（兼容无浏览器审计场景）")

    checks["layout_integrity"] = {
        "passed": not layout_issues,
        "status": layout_status,
        "audited_scenes": audited_count,
        "missing_scenes": missing_audit_scenes,
        "issues": layout_issues,
        "warnings": layout_warnings,
        "caption_metrics": caption_metrics_by_scene,
        "caption_warnings": caption_warnings,
    }
    checks["content_coverage"] = {
        "passed": not coverage_issues,
        "checked_scenes": coverage_checked,
        "issues": coverage_issues,
        "scenes": coverage_by_scene,
    }

    # 6. Voice consistency & fallback provenance check
    prov_file = project_dir / "work" / "voice_provenance.json"
    if not prov_file.is_file():
        checks["voice_consistency"] = {
            "passed": True,
            "status": "legacy_no_provenance",
            "fallback_count": 0,
            "fallback_events": [],
            "errors": [],
        }
    else:
        try:
            voice_prov = json.loads(prov_file.read_text(encoding="utf-8"))
            if not isinstance(voice_prov, dict):
                raise ValueError("顶层结构必须为对象")
        except (OSError, ValueError) as exc:
            checks["voice_consistency"] = {
                "passed": False,
                "status": "corrupt_provenance",
                "fallback_count": 0,
                "fallback_events": [],
                "errors": [f"work/voice_provenance.json 损坏或格式无效: {exc}"],
            }
        else:
            fb_events = voice_prov.get("fallback_events") or []
            if not isinstance(fb_events, list):
                checks["voice_consistency"] = {
                    "passed": False,
                    "status": "corrupt_provenance",
                    "fallback_count": 0,
                    "fallback_events": [],
                    "errors": ["work/voice_provenance.json 中 fallback_events 字段无效"],
                }
            elif fb_events:
                details = []
                for ev in fb_events[:5]:
                    if isinstance(ev, dict):
                        loc = ev.get("scene_id") or "?"
                        if ev.get("beat_id"):
                            loc += f"/{ev['beat_id']}"
                        if ev.get("line_index") is not None:
                            loc += f"#L{ev['line_index']}"
                        req_v = f"{ev.get('requested_provider', '')}/{ev.get('requested_voice', '')}".strip("/")
                        act_v = f"{ev.get('actual_provider', '')}/{ev.get('actual_voice', '')}".strip("/")
                        details.append(f"{loc}({req_v}->{act_v})")
                suffix = f" 等共 {len(fb_events)} 处" if len(fb_events) > 5 else f"（共 {len(fb_events)} 处）"
                checks["voice_consistency"] = {
                    "passed": False,
                    "status": "fallback_detected",
                    "requested": voice_prov.get("requested"),
                    "actual_voices": voice_prov.get("actual_voices") or [],
                    "fallback_count": len(fb_events),
                    "fallback_events": fb_events,
                    "errors": [f"检测到未确认的配音降级/切换: {', '.join(details)}{suffix}"],
                }
            else:
                checks["voice_consistency"] = {
                    "passed": True,
                    "status": "consistent",
                    "requested": voice_prov.get("requested"),
                    "actual_voices": voice_prov.get("actual_voices") or [],
                    "fallback_count": 0,
                    "fallback_events": [],
                    "errors": [],
                }

    # 7. Source fingerprint, original slide order, and locked narration provenance gate
    manifest_check = verify_manifest_integrity(project_dir)
    checks["source_and_lock_integrity"] = manifest_check

    # 8. Evidence citations & numeric fact grounding check
    pdir_resolved = project_dir.resolve()
    citation_errors: List[str] = []
    citations_checked = 0
    ungrounded_claims: List[Dict[str, Any]] = []
    grounding_warnings: List[str] = []
    grounding_detail: Dict[str, Any] = {}
    script_obj = build_script
    script_path = pdir_resolved / "script.yaml"
    if script_obj is None and script_path.is_file():
        try:
            script_obj = load_script(script_path)
        except Exception:
            script_obj = None

    if script_obj is not None:
        for sc in script_obj.scenes:
            for ev in getattr(sc, "evidence", None) or []:
                rel_src = str(getattr(ev, "source", "") or "").replace("\\", "/").strip()
                if not rel_src:
                    citation_errors.append(f"{sc.id}: evidence.source 不能为空")
                    continue
                fp = (pdir_resolved / rel_src).resolve()
                if not fp.is_relative_to(pdir_resolved) or not fp.is_file():
                    citation_errors.append(f"{sc.id}: 引用源文件不存在或越界: {rel_src}")
                else:
                    citations_checked += 1

    source_docs: List[Tuple[str, str]] = []
    inputs_dir = pdir_resolved / "inputs"
    if inputs_dir.is_dir():
        for item in sorted(inputs_dir.rglob("*")):
            if not item.is_file():
                continue
            if any(part.startswith(".") for part in item.relative_to(inputs_dir).parts):
                continue
            if item.suffix.lower() not in DOC_EXTS:
                continue
            try:
                body = extract_text_from_file(item)
            except Exception:
                continue
            if body.strip():
                source_docs.append((item.relative_to(pdir_resolved).as_posix(), body.strip()))

    if script_obj is not None and source_docs:
        script_texts: List[Tuple[str, str]] = []
        for sc in script_obj.scenes:
            for b in sc.beats:
                for ln in b.lines:
                    script_texts.append((f"{sc.id}/{b.id}", ln.text))
        grounding_detail = check_numeric_grounding(script_texts, source_docs)
        ungrounded_claims = list(grounding_detail.get("ungrounded_claims") or [])
        if ungrounded_claims:
            preview = ", ".join(f"{c['location']}:{c['raw']}" for c in ungrounded_claims[:5])
            extra = f" 等共 {len(ungrounded_claims)} 处" if len(ungrounded_claims) > 5 else f"（共 {len(ungrounded_claims)} 处）"
            grounding_warnings.append(f"口播包含未在文档中匹配到的数字断言，请人工核对: {preview}{extra}")

    if citation_errors:
        fg_status = "citation_error"
        fg_passed = False
    elif not source_docs and citations_checked == 0:
        fg_status = "no_sources"
        fg_passed = True
    elif ungrounded_claims:
        fg_status = "needs_review"
        fg_passed = True
    else:
        fg_status = "grounded"
        fg_passed = True

    checks["fact_grounding"] = {
        "passed": fg_passed,
        "status": fg_status,
        "sources_scanned": len(source_docs),
        "citations_verified": citations_checked,
        "citation_errors": citation_errors,
        "ungrounded_claims": ungrounded_claims,
        "warnings": grounding_warnings,
        "total_claims": int(grounding_detail.get("total_claims") or 0),
        "matched_count": int(grounding_detail.get("matched_count") or 0),
    }

    # 9. Cinetic-inspired visual_pace (1fps grayscale static-run advisory check)
    pace_frame_w, pace_frame_h = 160, 90
    pace_frame_bytes = pace_frame_w * pace_frame_h
    pace_threshold = 1.2
    min_weak_sec = 8
    weak_segments: List[Dict[str, Any]] = []
    pace_warnings: List[str] = []
    max_static_sec = 0
    sampled_frames = 0
    pace_status = "ok"
    if not mp4_path.is_file():
        pace_status = "skipped"
    else:
        try:
            pace_res = subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-i",
                    str(mp4_path),
                    "-vf",
                    f"fps=1,scale={pace_frame_w}:{pace_frame_h},format=gray",
                    "-f",
                    "rawvideo",
                    "-",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
            raw_frames = pace_res.stdout or b""
            if pace_res.returncode != 0 or len(raw_frames) < pace_frame_bytes:
                pace_status = "skipped"
            else:
                sampled_frames = len(raw_frames) // pace_frame_bytes
                static_flags: List[bool] = []
                for fi in range(sampled_frames - 1):
                    f_a = raw_frames[fi * pace_frame_bytes : (fi + 1) * pace_frame_bytes]
                    f_b = raw_frames[(fi + 1) * pace_frame_bytes : (fi + 2) * pace_frame_bytes]
                    delta = sum(abs(a - b) for a, b in zip(f_a, f_b)) / float(pace_frame_bytes)
                    static_flags.append(delta < pace_threshold)

                def _scene_id_at_sec(sec: int) -> str:
                    t_ms = sec * 1000
                    for sc in manifest.scenes:
                        if sc.start_ms <= t_ms < sc.end_ms:
                            return sc.scene_id
                    return manifest.scenes[-1].scene_id if manifest.scenes else ""

                run_start: int | None = None
                for si, is_static in enumerate(static_flags + [False]):
                    if is_static and run_start is None:
                        run_start = si
                    elif not is_static and run_start is not None:
                        dur_sec = si - run_start
                        if dur_sec > max_static_sec:
                            max_static_sec = dur_sec
                        if dur_sec >= min_weak_sec:
                            weak_segments.append(
                                {
                                    "start_sec": float(run_start),
                                    "end_sec": float(si),
                                    "duration_sec": float(dur_sec),
                                    "scene_id": _scene_id_at_sec(run_start),
                                }
                            )
                        run_start = None
                if weak_segments:
                    pace_status = "slow_pace_warning"
                    pace_warnings.append(
                        f"检测到 {len(weak_segments)} 段连续静止 >= {min_weak_sec}s 的画面（最长 {max_static_sec}s），建议补充聚光框、划线或拆分节拍"
                    )
        except (OSError, subprocess.SubprocessError, ValueError):
            pace_status = "skipped"

    checks["visual_pace"] = {
        "passed": True,
        "status": pace_status,
        "sampled_frames": sampled_frames,
        "threshold": pace_threshold,
        "min_weak_sec": min_weak_sec,
        "max_static_sec": max_static_sec,
        "weak_segments": weak_segments,
        "warnings": pace_warnings,
    }

    # 10. Target duration drift advisory check (when meta.target_duration_sec is configured)
    target_sec = (
        int(script_obj.meta.target_duration_sec)
        if script_obj is not None and getattr(script_obj.meta, "target_duration_sec", None)
        else None
    )
    actual_sec = round((v_ms if v_ms > 0 else expected_ms) / 1000.0, 2)
    if target_sec and target_sec > 0:
        delta_sec = round(actual_sec - target_sec, 2)
        delta_pct = round(abs(delta_sec) / target_sec * 100.0, 1)
        if delta_pct > 15.0:
            sign = "+" if delta_sec > 0 else ""
            dur_status = "duration_drift_warning"
            dur_warnings = [
                f"实际成片时长 {actual_sec:.1f}s 偏离目标 {target_sec}s（{sign}{delta_sec:.1f}s / {delta_pct:.1f}%），建议精简或补充口播台词"
            ]
        else:
            dur_status = "on_target"
            dur_warnings = []
        checks["duration_target"] = {
            "passed": True,
            "status": dur_status,
            "target_sec": target_sec,
            "actual_sec": actual_sec,
            "delta_sec": delta_sec,
            "delta_pct": delta_pct,
            "warnings": dur_warnings,
        }
    else:
        checks["duration_target"] = {
            "passed": True,
            "status": "no_target",
            "target_sec": None,
            "actual_sec": actual_sec,
            "delta_sec": 0.0,
            "delta_pct": 0.0,
            "warnings": [],
        }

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
        "script_hash": script_hash,
        "voice_hash": voice_hash,
        "delivery": delivery,
        "provenance": provenance,
        "checks": checks,
    }
    report["status"] = qa_result_status(report)
    _atomic_write_json(qa_path, report)
    return report
