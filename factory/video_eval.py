from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import httpx
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from factory.config import FactoryConfig
from factory.doc_digest import check_numeric_grounding
from factory.eval_multimodal import (
    call_independent_eval_vlm,
    check_screen_number_sync,
    compare_asr_with_srt,
    transcribe_mp4_audio,
)
from factory.ingest import DOC_EXTS, extract_text_from_file
from factory.project_manifest import (
    _atomic_write_json,
    load_project_manifest,
    verify_manifest_integrity,
)
from factory.schema import TimelineManifest, VideoScript, load_script
from factory.stage_gate import delivery_file_signature

EVAL_SCHEMA_VERSION = "1.0"
DELIVERABLE_STATUSES = (
    "RENDERED",
    "TECH_VERIFIED",
    "REVIEW_REQUIRED",
    "ACCEPTED",
    "REJECTED",
)
CHECK_STATUSES = ("PASS", "FAIL", "UNVERIFIED", "REVIEW")

DIMENSION_ORDER = (
    "instruction_following",
    "factual_accuracy",
    "asset_fidelity",
    "narrative_value",
    "visual_motion",
    "audio_av_sync",
)

DIMENSION_LABELS: Dict[str, str] = {
    "instruction_following": "指令遵循",
    "factual_accuracy": "事实与表达准确性",
    "asset_fidelity": "素材与锁定保真",
    "narrative_value": "叙事与教学价值",
    "visual_motion": "画面与动效表达",
    "audio_av_sync": "旁白质量与音画同步",
}

ASPECT_RATIOS: Dict[str, float] = {
    "16:9": 16.0 / 9.0,
    "9:16": 9.0 / 16.0,
    "3:4": 3.0 / 4.0,
    "4:3": 4.0 / 3.0,
    "1:1": 1.0,
}

SRT_BLOCK_RE = re.compile(
    r"(\d+)\s+(\d{2}:\d{2}:\d{2},\d{3})\s+-->\s+(\d{2}:\d{2}:\d{2},\d{3})\s+(.+?)(?=\n\n|\Z)",
    re.DOTALL,
)

# Programmatic thresholds (aligned with pilot.py & Video Eval V1 spec)
AUDIO_SAMPLE_RATE_EVAL = 16000
AUDIO_MIN_RMS_DBFS = -45.0
AUDIO_CLIP_PEAK_DBFS = -0.1
AUDIO_REF_MIN_CORR = 0.80
AUDIO_REF_MAX_LAG_MS = 25.0
AUDIO_REF_FAIL_RATIO = 0.70
AV_SYNC_MAX_DELTA_MS = 80
TIMELINE_SYNC_MAX_DELTA_MS = 50
MOTION_SAMPLE_FPS = 4
MOTION_FRAME_W = 192
MOTION_FRAME_H = 108
MOTION_TOP_CROP_H = 88  # Top ~81.5% excluding bottom subtitle band
MOTION_LOW_DELTA_THRESH = 0.5
MOTION_LOW_MIN_SEC = 2.0
BLANK_FRAME_STDDEV_THRESH = 3.5
DURATION_DRIFT_REVIEW_PCT = 15.0
XRAY_TEXT_CRITICAL_OVERLAP = 0.16
XRAY_SHAPE_CRITICAL_OVERLAP = 0.15
XRAY_MINOR_OVERLAP = 0.08


class EvalBlockerError(ValueError):
    """Raised when attempting to mark a deliverable ACCEPTED despite unresolved P0 blockers."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _read_json_dict(path: Path) -> Optional[Dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _git_short_head(start_dir: Path) -> str:
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(start_dir),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if res.returncode == 0:
            return res.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def _load_font(size: int = 14) -> ImageFont.ImageFont:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _safe_filename_token(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", str(text or "item")).strip("_")
    return cleaned or "item"


def _fmt_mmss(seconds: Optional[float]) -> str:
    if seconds is None or not math.isfinite(seconds):
        return "00:00"
    sec = max(0, int(round(seconds)))
    m, s = divmod(sec, 60)
    return f"{m:02d}:{s:02d}"


def _parse_fps(rate_str: str) -> float:
    raw = str(rate_str or "").strip()
    if not raw:
        return 0.0
    if "/" in raw:
        num, den = raw.split("/", 1)
        try:
            d = float(den)
            return round(float(num) / d, 3) if d > 0 else 0.0
        except ValueError:
            return 0.0
    try:
        return round(float(raw), 3)
    except ValueError:
        return 0.0


def _srt_ts_to_ms(ts: str) -> int:
    hh, mm, rest = ts.split(":")
    ss, mmm = rest.split(",")
    return int(hh) * 3_600_000 + int(mm) * 60_000 + int(ss) * 1000 + int(mmm)


def _parse_srt_file(srt_path: Path, max_ms: Optional[int] = None) -> Tuple[List[Tuple[int, int, str]], List[str]]:
    errors: List[str] = []
    try:
        raw = srt_path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").strip()
    except (OSError, UnicodeError) as exc:
        return [], [f"无法读取字幕文件 {srt_path.name}: {exc}"]
    if not raw:
        return [], ["SRT 字幕为空"]

    blocks = re.split(r"\n\s*\n", raw)
    parsed: List[Tuple[int, int, str]] = []
    prev_end = 0
    for pos, block in enumerate(blocks, 1):
        m = SRT_BLOCK_RE.fullmatch(block.strip())
        if not m:
            errors.append(f"字幕块 #{pos} 格式错误")
            continue
        idx_str, start_ts, end_ts, text = m.groups()
        if any(int(ts[3:5]) >= 60 or int(ts[6:8]) >= 60 for ts in (start_ts, end_ts)):
            errors.append(f"字幕 #{pos} 时间格式无效")
            continue
        s_ms = _srt_ts_to_ms(start_ts)
        e_ms = _srt_ts_to_ms(end_ts)
        cleaned_text = text.strip()
        if int(idx_str) != pos or not cleaned_text:
            errors.append(f"字幕 #{pos} 编号或内容无效")
        if e_ms <= s_ms or s_ms < prev_end:
            errors.append(f"字幕 #{pos} 时间戳无效或重叠 ({start_ts} --> {end_ts})")
        if max_ms is not None and max_ms > 0 and e_ms > max_ms + 100:
            errors.append(f"字幕 #{pos} 结束时间 {e_ms}ms 超出视频总时长 {max_ms}ms")
        prev_end = max(prev_end, e_ms)
        parsed.append((s_ms, e_ms, cleaned_text))
    if not parsed and not errors:
        errors.append("SRT 字幕为空")
    return parsed, errors


def _decode_pcm_16k(media_path: Path) -> np.ndarray:
    res = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(media_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(AUDIO_SAMPLE_RATE_EVAL),
            "-f",
            "s16le",
            "-",
        ],
        capture_output=True,
        timeout=180,
        check=False,
    )
    if res.returncode != 0:
        err = (res.stderr or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"解码 16kHz PCM 失败 ({media_path.name}): {err or res.returncode}")
    if not res.stdout:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(res.stdout, dtype="<i2").astype(np.float32) / 32768.0


def _rms_dbfs(samples: np.ndarray) -> Optional[float]:
    if samples.size == 0:
        return None
    rms = float(np.sqrt(np.mean(samples * samples)))
    return round(float(20.0 * math.log10(max(rms, 1e-9))), 2)


def _peak_dbfs(samples: np.ndarray) -> Optional[float]:
    if samples.size == 0:
        return None
    peak = float(np.max(np.abs(samples)))
    return round(float(20.0 * math.log10(max(peak, 1e-9))), 2)


def _corrcoef_1d(a: np.ndarray, b: np.ndarray) -> float:
    n = min(a.size, b.size)
    if n < 32:
        return 0.0
    aa = a[:n]
    bb = b[:n]
    sa = float(np.std(aa))
    sb = float(np.std(bb))
    if sa <= 1e-9 or sb <= 1e-9:
        return 0.0
    val = float(np.corrcoef(aa, bb)[0, 1])
    return val if math.isfinite(val) else 0.0


def _bounded_lag_correlation(
    delivered: np.ndarray,
    reference: np.ndarray,
    start_sample: int,
    end_sample: int,
    *,
    max_lag_samples: int = int(AUDIO_REF_MAX_LAG_MS * AUDIO_SAMPLE_RATE_EVAL / 1000.0),
) -> Tuple[float, float, float]:
    """Return (zero_lag_corr, best_corr, best_lag_ms) within [-max_lag_samples, +max_lag_samples]."""
    st = max(0, start_sample)
    en = min(end_sample, reference.size, delivered.size)
    if en - st < 32:
        return 0.0, 0.0, 0.0

    ref_seg = reference[st:en]
    del_zero = delivered[st:en]
    zero_corr = _corrcoef_1d(del_zero, ref_seg)
    best_corr = zero_corr
    best_lag = 0

    def _eval_lag(lag: int) -> float:
        # lag > 0 means delivered is delayed by `lag` samples relative to reference
        d_st = st + lag
        d_en = en + lag
        r_st = st
        r_en = en
        if d_st < 0:
            shift = -d_st
            d_st += shift
            r_st += shift
        if d_en > delivered.size:
            cut = d_en - delivered.size
            d_en -= cut
            r_en -= cut
        if d_en - d_st < 32 or r_en - r_st < 32:
            return 0.0
        return _corrcoef_1d(delivered[d_st:d_en], reference[r_st:r_en])

    # Fast coarse pass (step=16 samples = 1ms) then fine ±15 sample refinement
    if zero_corr < 0.995:
        for lag in range(-max_lag_samples, max_lag_samples + 1, 16):
            if lag == 0:
                continue
            c = _eval_lag(lag)
            if c > best_corr:
                best_corr = c
                best_lag = lag
        lo = max(-max_lag_samples, best_lag - 15)
        hi = min(max_lag_samples, best_lag + 15)
        for lag in range(lo, hi + 1):
            if lag == best_lag:
                continue
            c = _eval_lag(lag)
            if c > best_corr:
                best_corr = c
                best_lag = lag

    best_lag_ms = round(best_lag * 1000.0 / AUDIO_SAMPLE_RATE_EVAL, 2)
    return round(zero_corr, 4), round(best_corr, 4), best_lag_ms


def _continuous_regions(flags: np.ndarray, fps: float, min_seconds: float) -> List[List[float]]:
    ranges: List[List[float]] = []
    start: Optional[int] = None
    seq = list(bool(x) for x in flags) + [False]
    for i, flag in enumerate(seq):
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            if (i - start) / fps >= min_seconds:
                ranges.append([round(start / fps, 2), round(i / fps, 2)])
            start = None
    return ranges


def _scene_id_for_time(t_s: Optional[float], timeline_scenes: Sequence[Dict[str, Any]]) -> str:
    if t_s is None or not timeline_scenes:
        return ""
    t_ms = int(round(float(t_s) * 1000.0))
    for sc in timeline_scenes:
        s_ms = int(sc.get("start_ms") or 0)
        e_ms = int(sc.get("end_ms") or (s_ms + int(sc.get("duration_ms") or 0)))
        if s_ms <= t_ms < e_ms:
            return str(sc.get("scene_id") or "")
    last = timeline_scenes[-1]
    return str(last.get("scene_id") or "")


def _scene_window_for_id(scene_id: str, timeline_scenes: Sequence[Dict[str, Any]]) -> Tuple[Optional[float], Optional[float]]:
    if not scene_id or not timeline_scenes:
        return None, None
    for sc in timeline_scenes:
        if str(sc.get("scene_id") or "") == scene_id:
            s_ms = int(sc.get("start_ms") or 0)
            e_ms = int(sc.get("end_ms") or (s_ms + int(sc.get("duration_ms") or 0)))
            return round(s_ms / 1000.0, 3), round(e_ms / 1000.0, 3)
    return None, None


def _rel_or_str(path: Path, base_dir: Optional[Path]) -> str:
    if base_dir is not None:
        try:
            return path.resolve().relative_to(base_dir.resolve()).as_posix()
        except ValueError:
            pass
    return str(path)


def _extract_box(item: Dict[str, Any]) -> Optional[Tuple[float, float, float, float]]:
    if all(k in item for k in ("x1", "y1", "x2", "y2")):
        try:
            return float(item["x1"]), float(item["y1"]), float(item["x2"]), float(item["y2"])
        except (TypeError, ValueError):
            return None
    box = item.get("box")
    if isinstance(box, (list, tuple)) and len(box) == 4:
        try:
            return float(box[0]), float(box[1]), float(box[2]), float(box[3])
        except (TypeError, ValueError):
            return None
    return None


def _norm_bbox_xywh(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    width: float,
    height: float,
) -> List[float]:
    w = max(1.0, float(width))
    h = max(1.0, float(height))
    nx1 = max(0.0, min(1.0, x1 / w))
    ny1 = max(0.0, min(1.0, y1 / h))
    nx2 = max(0.0, min(1.0, x2 / w))
    ny2 = max(0.0, min(1.0, y2 / h))
    return [
        round(nx1, 4),
        round(ny1, 4),
        round(max(0.0, nx2 - nx1), 4),
        round(max(0.0, ny2 - ny1), 4),
    ]


def _box_overlap_ratio(
    a: Tuple[float, float, float, float],
    b: Tuple[float, float, float, float],
    *,
    denom_mode: str = "min",
) -> Tuple[float, Optional[Tuple[float, float, float, float]]]:
    ix1 = max(a[0], b[0])
    iy1 = max(a[1], b[1])
    ix2 = min(a[2], b[2])
    iy2 = min(a[3], b[3])
    if ix2 <= ix1 + 4.0 or iy2 <= iy1 + 4.0:
        return 0.0, None
    inter = (ix2 - ix1) * (iy2 - iy1)
    area_a = max(1.0, (a[2] - a[0]) * (a[3] - a[1]))
    area_b = max(1.0, (b[2] - b[0]) * (b[3] - b[1]))
    if denom_mode == "b":
        denom = area_b
    elif denom_mode == "a":
        denom = area_a
    else:
        denom = min(area_a, area_b)
    union_box = (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))
    return inter / max(1.0, denom), union_box


def _analyze_snapshot_telemetry(
    telemetry: Dict[str, Any],
    *,
    fallback_w: int,
    fallback_h: int,
) -> List[Dict[str, Any]]:
    """Inspect one X-Ray telemetry snapshot and return structured critical/minor findings."""
    findings: List[Dict[str, Any]] = []
    w = float(telemetry.get("width") or fallback_w or 1080)
    h = float(telemetry.get("height") or fallback_h or 1440)

    # 1. Safe-zone out-of-bounds
    for entry in telemetry.get("outOfBounds") or []:
        if not isinstance(entry, dict):
            continue
        box = _extract_box(entry)
        bbox = _norm_bbox_xywh(*box, w, h) if box else None
        kind = str(entry.get("kind") or "element")
        label = str(entry.get("label") or "")
        findings.append(
            {
                "kind": "oob",
                "severity": "blocker",
                "key": f"oob:{kind}:{label}",
                "bbox_xywh": bbox,
                "evidence": f"元素越界或侵入底部字幕安全区：{kind}「{label}」",
                "action": "将该元素坐标收进安全区域 [safeLeft..safeRight, safeTop..safeBottom]",
            }
        )

    # 2. Pairwise text/pill collisions
    text_boxes = [b for b in (telemetry.get("textBoxes") or []) if isinstance(b, dict)]
    for i in range(len(text_boxes)):
        ba = _extract_box(text_boxes[i])
        if ba is None:
            continue
        la = str(text_boxes[i].get("label") or f"text#{i}")
        for j in range(i + 1, len(text_boxes)):
            bb = _extract_box(text_boxes[j])
            if bb is None:
                continue
            lb = str(text_boxes[j].get("label") or f"text#{j}")
            ratio, union_box = _box_overlap_ratio(ba, bb, denom_mode="min")
            if ratio >= XRAY_TEXT_CRITICAL_OVERLAP and union_box is not None:
                findings.append(
                    {
                        "kind": "text_overlap",
                        "severity": "blocker",
                        "key": f"text_overlap:{min(la, lb)}|{max(la, lb)}",
                        "bbox_xywh": _norm_bbox_xywh(*union_box, w, h),
                        "evidence": f"文字/标签发生严重重叠（重叠率 {ratio * 100:.0f}%）：「{la}」与「{lb}」",
                        "action": "拉开文字间距或改用独立分层布局，避免文字/标签互相遮挡",
                    }
                )
            elif ratio >= XRAY_MINOR_OVERLAP and union_box is not None:
                findings.append(
                    {
                        "kind": "text_touch_minor",
                        "severity": "review",
                        "key": f"text_touch:{min(la, lb)}|{max(la, lb)}",
                        "bbox_xywh": _norm_bbox_xywh(*union_box, w, h),
                        "evidence": f"文字/标签边缘轻微贴近或交叠（{ratio * 100:.0f}%）：「{la}」与「{lb}」",
                        "action": "核查该时间窗画面，必要时微调留白间距",
                    }
                )

    # 3. Shape/obstacle (`wall`, `obstacle`, `blocker`, `callout_box` etc.) vs text/pill occlusion
    shape_boxes = [b for b in (telemetry.get("shapeBoxes") or []) if isinstance(b, dict)]
    for si, sb_item in enumerate(shape_boxes):
        sb = _extract_box(sb_item)
        if sb is None:
            continue
        s_owner = sb_item.get("ownerId")
        skind = str(sb_item.get("kind") or "shape")
        slabel = str(sb_item.get("label") or f"{skind}#{si}")
        is_callout = skind == "callout_box"
        for ti, tb_item in enumerate(text_boxes):
            if s_owner and s_owner == tb_item.get("ownerId"):
                continue
            tb = _extract_box(tb_item)
            if tb is None:
                continue
            tlabel = str(tb_item.get("label") or f"text#{ti}")
            ratio_min, union_box = _box_overlap_ratio(sb, tb, denom_mode="min")
            ratio_txt, _ = _box_overlap_ratio(sb, tb, denom_mode="b")
            ratio = max(ratio_min, ratio_txt)
            if ratio >= XRAY_SHAPE_CRITICAL_OVERLAP and union_box is not None:
                findings.append(
                    {
                        "kind": "callout_text_occlusion" if is_callout else "shape_text_occlusion",
                        "severity": "blocker",
                        "key": f"{'callout_text' if is_callout else 'shape_text'}:{skind}:{slabel}|{tlabel}",
                        "bbox_xywh": _norm_bbox_xywh(*union_box, w, h),
                        "evidence": (
                            f"底部结论条 callout_box「{slabel}」遮挡文字「{tlabel}」（重叠率 {ratio * 100:.0f}%）"
                            if is_callout
                            else f"移动/前景几何体 {skind}「{slabel}」遮挡文字「{tlabel}」（重叠率 {ratio * 100:.0f}%）"
                        ),
                        "action": (
                            "将主视觉文字收束在 y <= M.stageBottom (72.5%)，避免与 Zone C 底部结论条发生遮挡"
                            if is_callout
                            else "将文字/数字置于独立固定层，避免移动图形或审批门越入文字安全区域"
                        ),
                    }
                )
            elif ratio >= XRAY_MINOR_OVERLAP and union_box is not None:
                findings.append(
                    {
                        "kind": "shape_text_minor",
                        "severity": "review",
                        "key": f"shape_text_minor:{skind}:{slabel}|{tlabel}",
                        "bbox_xywh": _norm_bbox_xywh(*union_box, w, h),
                        "evidence": f"几何体 {skind}「{slabel}」与文字「{tlabel}」边缘轻微交叠（{ratio * 100:.0f}%）",
                        "action": "密集抽帧复查该区域是否存在遮挡影响阅读",
                    }
                )

    # 3b. Zone C intrusion: when callout_box is present, any non-owned text/pill with y2 > H * 0.742 is a BLOCKER!
    callout_boxes = [sb for sb in shape_boxes if sb.get("kind") == "callout_box"]
    if callout_boxes:
        callout_owner_ids = {sb.get("ownerId") for sb in callout_boxes if sb.get("ownerId")}
        zone_c_limit = h * 0.742
        for ti, tb_item in enumerate(text_boxes):
            t_owner = tb_item.get("ownerId")
            if t_owner and t_owner in callout_owner_ids:
                continue
            tb = _extract_box(tb_item)
            if tb is None:
                continue
            if tb[3] > zone_c_limit:
                tlabel = str(tb_item.get("label") or f"text#{ti}")
                findings.append(
                    {
                        "kind": "zone_intrusion",
                        "severity": "blocker",
                        "key": f"zone_intrusion:{tlabel}",
                        "bbox_xywh": _norm_bbox_xywh(*tb, w, h),
                        "evidence": (
                            f"主视觉文字侵入底部结论条专属区 Zone C，请将主视觉严格收束在 y <= M.stageBottom (72.5%)"
                            f"（「{tlabel}」底边 y2={tb[3]:.0f} > {zone_c_limit:.0f}）"
                        ),
                        "action": "将主视觉元素严格收束在 y <= M.stageBottom (72.5%)，为 Zone C 底部结论条留出专属空间",
                    }
                )

    # 4. Decorative boxes vs text (always non-blocking review)
    decor_boxes = [b for b in (telemetry.get("decorBoxes") or []) if isinstance(b, dict)]
    for di, db_item in enumerate(decor_boxes):
        db = _extract_box(db_item)
        if db is None:
            continue
        dlabel = str(db_item.get("label") or f"decor#{di}")
        for ti, tb_item in enumerate(text_boxes):
            tb = _extract_box(tb_item)
            if tb is None:
                continue
            # Ignore when decor box fully contains the text box (typical card container)
            if db[0] <= tb[0] + 4 and db[1] <= tb[1] + 4 and db[2] >= tb[2] - 4 and db[3] >= tb[3] - 4:
                continue
            ratio, union_box = _box_overlap_ratio(db, tb, denom_mode="b")
            if ratio >= XRAY_SHAPE_CRITICAL_OVERLAP and union_box is not None:
                tlabel = str(tb_item.get("label") or f"text#{ti}")
                findings.append(
                    {
                        "kind": "decor_overlap",
                        "severity": "review",
                        "key": f"decor:{dlabel}|{tlabel}",
                        "bbox_xywh": _norm_bbox_xywh(*union_box, w, h),
                        "evidence": f"装饰元素「{dlabel}」与文字「{tlabel}」发生边缘交叠（{ratio * 100:.0f}%）",
                        "action": "核查对比度与可读性，必要时微调装饰层位置",
                    }
                )

    return findings


def _render_contact_sheet_chunk(
    chunk: np.ndarray,
    *,
    start_sec: int,
    dst: Path,
    timeline_scenes: Sequence[Dict[str, Any]],
    case_id: str,
    tile_w: int = 320,
    tile_h: int = 180,
    cols: int = 5,
    label_h: int = 26,
) -> None:
    font = _load_font(14)
    rows = (len(chunk) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * tile_w, rows * (tile_h + label_h)), "#161b22")
    draw = ImageDraw.Draw(sheet)
    for j, frame in enumerate(chunk):
        sec = start_sec + j
        x = (j % cols) * tile_w
        y = (j // cols) * (tile_h + label_h)
        sheet.paste(Image.fromarray(frame), (x, y))
        sid = _scene_id_for_time(float(sec), timeline_scenes)
        caption_parts = [_fmt_mmss(float(sec))]
        if sid:
            caption_parts.append(sid)
        elif case_id:
            caption_parts.append(case_id)
        draw.text((x + 8, y + tile_h + 5), " · ".join(caption_parts), font=font, fill="#e6edf3")
    sheet.save(dst, format="JPEG", quality=85)


def _generate_contact_sheets(
    mp4_path: Path,
    evidence_dir: Path,
    *,
    timeline_scenes: Sequence[Dict[str, Any]],
    case_id: str = "",
    base_dir: Optional[Path] = None,
    duration_s: float = 0.0,
    changed_time_ranges: Optional[Sequence[Tuple[float, float]]] = None,
) -> List[str]:
    evidence_dir.mkdir(parents=True, exist_ok=True)
    tile_w, tile_h = 320, 180
    per_sheet = 20
    vf_filter = (
        f"fps=1,scale={tile_w}:{tile_h}:force_original_aspect_ratio=decrease,"
        f"pad={tile_w}:{tile_h}:(ow-iw)/2:(oh-ih)/2:color=#161b22,format=rgb24"
    )
    frame_bytes = tile_w * tile_h * 3

    # Incremental path: reuse untouched 20s sheet_XXX.jpg files on disk when changed_time_ranges is provided
    if changed_time_ranges is not None and duration_s > 0:
        num_sheets = max(1, int(math.ceil(max(1.0, float(duration_s)) / float(per_sheet))))
        sheet_paths: List[str] = []
        norm_ranges: List[Tuple[float, float]] = [
            (min(float(a), float(b)), max(float(a), float(b))) for a, b in changed_time_ranges
        ]
        for sheet_idx in range(num_sheets):
            win_start = float(sheet_idx * per_sheet)
            win_end = float((sheet_idx + 1) * per_sheet)
            dst = evidence_dir / f"sheet_{sheet_idx:03d}.jpg"
            intersects = any(c_start < win_end and c_end > win_start for c_start, c_end in norm_ranges)
            if not intersects and dst.is_file() and dst.stat().st_size > 0:
                sheet_paths.append(_rel_or_str(dst, base_dir))
                continue

            win_dur = max(1.0, min(float(per_sheet), float(duration_s) - win_start))
            res = subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-ss",
                    f"{win_start:.3f}",
                    "-t",
                    f"{win_dur:.3f}",
                    "-i",
                    str(mp4_path),
                    "-vf",
                    vf_filter,
                    "-f",
                    "rawvideo",
                    "-",
                ],
                capture_output=True,
                timeout=120,
                check=False,
            )
            if res.returncode != 0 or not res.stdout:
                if dst.is_file() and dst.stat().st_size > 0:
                    sheet_paths.append(_rel_or_str(dst, base_dir))
                continue
            count = min(per_sheet, len(res.stdout) // frame_bytes)
            if count <= 0:
                continue
            chunk = np.frombuffer(res.stdout[: count * frame_bytes], dtype=np.uint8).reshape(
                count, tile_h, tile_w, 3
            )
            _render_contact_sheet_chunk(
                chunk,
                start_sec=sheet_idx * per_sheet,
                dst=dst,
                timeline_scenes=timeline_scenes,
                case_id=case_id,
                tile_w=tile_w,
                tile_h=tile_h,
            )
            sheet_paths.append(_rel_or_str(dst, base_dir))
        return sheet_paths

    res = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(mp4_path),
            "-vf",
            vf_filter,
            "-f",
            "rawvideo",
            "-",
        ],
        capture_output=True,
        timeout=180,
        check=False,
    )
    if res.returncode != 0 or not res.stdout:
        return []
    count = len(res.stdout) // frame_bytes
    if count <= 0:
        return []

    frames = np.frombuffer(res.stdout[: count * frame_bytes], dtype=np.uint8).reshape(count, tile_h, tile_w, 3)
    sheet_paths = []

    for sheet_idx, start in enumerate(range(0, count, per_sheet)):
        chunk = frames[start : start + per_sheet]
        dst = evidence_dir / f"sheet_{sheet_idx:03d}.jpg"
        _render_contact_sheet_chunk(
            chunk,
            start_sec=start,
            dst=dst,
            timeline_scenes=timeline_scenes,
            case_id=case_id,
            tile_w=tile_w,
            tile_h=tile_h,
        )
        sheet_paths.append(_rel_or_str(dst, base_dir))

    return sheet_paths


def _extract_issue_frame(
    mp4_path: Path,
    *,
    t_s: float,
    out_png: Path,
    issue_id: str,
    bbox_xywh: Optional[Sequence[float]] = None,
) -> bool:
    out_png.parent.mkdir(parents=True, exist_ok=True)
    seek_t = max(0.0, float(t_s))
    res = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-ss",
            f"{seek_t:.3f}",
            "-i",
            str(mp4_path),
            "-frames:v",
            "1",
            str(out_png),
        ],
        capture_output=True,
        timeout=60,
        check=False,
    )
    if res.returncode != 0 or not out_png.is_file():
        return False

    if bbox_xywh and len(bbox_xywh) == 4:
        try:
            with Image.open(out_png) as im:
                rgb = im.convert("RGB")
                w, h = rgb.size
                bx, by, bw, bh = [float(v) for v in bbox_xywh]
                x1 = max(0, min(w - 1, int(round(bx * w))))
                y1 = max(0, min(h - 1, int(round(by * h))))
                x2 = max(x1 + 2, min(w - 1, int(round((bx + bw) * w))))
                y2 = max(y1 + 2, min(h - 1, int(round((by + bh) * h))))
                draw = ImageDraw.Draw(rgb)
                line_w = max(4, min(w, h) // 180)
                draw.rectangle([x1, y1, x2, y2], outline="#EF4444", width=line_w)
                font = _load_font(max(16, min(w, h) // 48))
                tag = f"{issue_id} @ {_fmt_mmss(seek_t)}"
                tag_y = max(4, y1 - 28)
                draw.rectangle([x1, tag_y, min(w - 2, x1 + len(tag) * 11 + 14), tag_y + 24], fill="#EF4444")
                draw.text((x1 + 6, tag_y + 3), tag, font=font, fill="#FFFFFF")
                rgb.save(out_png, format="PNG")
        except Exception:
            pass
    return True


def verify_issue_window(
    mp4_path: Path,
    *,
    time_start_s: float,
    time_end_s: float,
    evidence_dir: Path,
    issue_id: str,
    bbox_xywh: Optional[List[float]] = None,
    sample_fps: float = 2.0,
) -> Dict[str, Any]:
    """Extract dense PNG verification frames across [time_start_s, time_end_s] with optional red bbox overlay."""
    mp4 = Path(mp4_path)
    ev_dir = Path(evidence_dir)
    ev_dir.mkdir(parents=True, exist_ok=True)
    safe_id = _safe_filename_token(issue_id)
    fps = max(0.5, min(10.0, float(sample_fps or 2.0)))
    t0 = max(0.0, float(time_start_s))
    t1 = max(t0, float(time_end_s))

    if not mp4.is_file():
        return {
            "ok": False,
            "error": f"视频文件不存在: {mp4}",
            "issue_id": issue_id,
            "time_start_s": t0,
            "time_end_s": t1,
            "sample_fps": fps,
            "frame_count": 0,
            "frames": [],
            "strip_path": "",
            "bbox_xywh": bbox_xywh,
            "mean_delta": 0.0,
            "min_stddev": 0.0,
        }

    step = 1.0 / fps
    timestamps: List[float] = []
    cur = t0
    while cur <= t1 + 1e-6 and len(timestamps) < 24:
        timestamps.append(round(cur, 3))
        cur += step
    if not timestamps:
        timestamps = [round(t0, 3)]

    frames_meta: List[Dict[str, Any]] = []
    gray_arrays: List[np.ndarray] = []
    thumbs: List[Tuple[float, Image.Image]] = []

    for idx, ts in enumerate(timestamps):
        ts_ms = int(round(ts * 1000))
        out_png = ev_dir / f"verify_{safe_id}_{idx:02d}_{ts_ms}ms.png"
        ok = _extract_issue_frame(
            mp4,
            t_s=ts,
            out_png=out_png,
            issue_id=issue_id,
            bbox_xywh=bbox_xywh,
        )
        if not ok:
            continue
        with Image.open(out_png) as im:
            rgb = im.convert("RGB")
            gray = np.asarray(rgb.convert("L").resize((192, 108)), dtype=np.float32)
            std_val = round(float(np.std(gray)), 3)
            gray_arrays.append(gray)
            thumb = rgb.copy()
            thumb.thumbnail((320, 240), Image.Resampling.LANCZOS)
            thumbs.append((ts, thumb))
        frames_meta.append({"t_s": ts, "path": str(out_png), "stddev": std_val})

    deltas: List[float] = []
    for i in range(len(gray_arrays) - 1):
        deltas.append(float(np.mean(np.abs(gray_arrays[i + 1] - gray_arrays[i]))))

    strip_path = ""
    if thumbs:
        tw = max(im.width for _, im in thumbs)
        th = max(im.height for _, im in thumbs)
        cols = min(6, len(thumbs))
        rows = (len(thumbs) + cols - 1) // cols
        strip = Image.new("RGB", (cols * tw, rows * (th + 24)), "#161b22")
        draw = ImageDraw.Draw(strip)
        font = _load_font(13)
        for idx, (ts, im) in enumerate(thumbs):
            r, c = divmod(idx, cols)
            x, y = c * tw, r * (th + 24)
            strip.paste(im, (x, y))
            draw.text((x + 6, y + th + 4), f"{issue_id} {ts:.2f}s", font=font, fill="#e6edf3")
        strip_dst = ev_dir / f"verify_{safe_id}_strip.jpg"
        strip.save(strip_dst, format="JPEG", quality=85)
        strip_path = str(strip_dst)

    min_std = min((f["stddev"] for f in frames_meta), default=0.0)
    return {
        "ok": len(frames_meta) > 0,
        "issue_id": issue_id,
        "time_start_s": t0,
        "time_end_s": t1,
        "sample_fps": fps,
        "frame_count": len(frames_meta),
        "frames": frames_meta,
        "strip_path": strip_path,
        "bbox_xywh": bbox_xywh,
        "mean_delta": round(float(np.mean(deltas)), 3) if deltas else 0.0,
        "min_stddev": round(float(min_std), 3),
    }


def _resolve_dimension_weights(project_type: str = "", skill_id: str = "") -> Dict[str, float]:
    pt = (project_type or "").strip().lower()
    sk = (skill_id or "").strip().lower()
    if sk == "ppt-lecture" or pt == "ppt":
        return {
            "instruction_following": 0.15,
            "factual_accuracy": 0.15,
            "asset_fidelity": 0.25,
            "narrative_value": 0.15,
            "visual_motion": 0.12,
            "audio_av_sync": 0.18,
        }
    if sk in ("editorial-science", "editorial-motion", "knowledge-explainer") or pt in ("science", "doc", "explainer"):
        return {
            "instruction_following": 0.12,
            "factual_accuracy": 0.18,
            "asset_fidelity": 0.10,
            "narrative_value": 0.22,
            "visual_motion": 0.22,
            "audio_av_sync": 0.16,
        }
    if sk == "tech-architecture":
        return {
            "instruction_following": 0.12,
            "factual_accuracy": 0.20,
            "asset_fidelity": 0.10,
            "narrative_value": 0.20,
            "visual_motion": 0.22,
            "audio_av_sync": 0.16,
        }
    return {
        "instruction_following": 0.15,
        "factual_accuracy": 0.17,
        "asset_fidelity": 0.15,
        "narrative_value": 0.17,
        "visual_motion": 0.18,
        "audio_av_sync": 0.18,
    }


def _extract_json_object(raw_text: str) -> Dict[str, Any]:
    txt = (raw_text or "").strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", txt)
    if m:
        txt = m.group(1).strip()
    start = txt.find("{")
    end = txt.rfind("}")
    if start >= 0 and end > start:
        txt = txt[start : end + 1]
    parsed = json.loads(txt)
    if not isinstance(parsed, dict):
        raise ValueError("VLM response is not a JSON object")
    return parsed


def _run_independent_vlm_review(
    *,
    config: FactoryConfig,
    contact_sheet_paths: Sequence[Path],
    brief_text: str,
    srt_excerpt: str,
    timeline_scenes: Sequence[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Run an independent multimodal VLM reviewer on 1Hz contact sheets + SRT + user brief.

    Never reads generator self-critique or internal quality_score.
    """
    if (
        config.get("LLM_MODE") != "openai_compat"
        or not config.get("LLM_API_KEY")
        or not config.get("LLM_BASE_URL")
    ):
        return None
    model = config.get("LLM_VISION_MODEL") or config.get("LLM_MODEL")
    if not model or not contact_sheet_paths:
        return None

    content_parts: List[Dict[str, Any]] = []
    prompt = (
        "你是一位独立的视频交付质检评审员（不参考任何生成器自评）。\n"
        "【覆盖范围声明】你目前只看到每秒 1 帧（1Hz）的带时间戳联系表截图和字幕文本，"
        "你没有连续观看视频，也没有听审真实音频。绝对不能声称语音自然、发音准确或音画逐帧完美同步。\n"
        f"【原始需求与分镜大纲】\n{brief_text[:2000]}\n\n"
        f"【字幕文本摘录】\n{srt_excerpt[:2000]}\n\n"
        "请只输出严格合法 JSON，字段如下：\n"
        '{"dimensions": {"narrative_value": {"score_1_to_5": 1-5整数, "evidence": "..."}, '
        '"visual_motion": {"score_1_to_5": 1-5整数, "evidence": "..."}, '
        '"factual_accuracy": {"score_1_to_5": 1-5整数, "evidence": "..."}}, '
        '"issues": [{"scene_id": "分镜ID或空", "time_start_s": 秒数, "time_end_s": 秒数, '
        '"bbox_xywh": [x,y,w,h]或null, "severity": "major|review|info", '
        '"dimension": "factual_accuracy|narrative_value|visual_motion|instruction_following", '
        '"evidence": "画面与字幕的具体问题", "action": "最小局部修改建议", "verification": "复验时间窗"}]}'
    )
    content_parts.append({"type": "text", "text": prompt})

    for sheet_path in list(contact_sheet_paths)[:3]:
        if not sheet_path.is_file():
            continue
        with Image.open(sheet_path) as im:
            rgb = im.convert("RGB")
            if max(rgb.width, rgb.height) > 1280:
                rgb.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=80)
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        content_parts.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
            }
        )

    if len(content_parts) <= 1:
        return None

    base_url = config.get("LLM_BASE_URL").rstrip("/")
    api_key = config.get("LLM_API_KEY")
    resp = httpx.post(
        f"{base_url}/chat/completions",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": model,
            "temperature": 0.1,
            "messages": [{"role": "user", "content": content_parts}],
        },
        timeout=45.0,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"VLM HTTP {resp.status_code}")
    body = resp.json()
    raw_content = (((body.get("choices") or [{}])[0].get("message") or {}).get("content")) or ""
    parsed = _extract_json_object(str(raw_content))

    clean_issues: List[Dict[str, Any]] = []
    for item in parsed.get("issues") or []:
        if not isinstance(item, dict):
            continue
        sev = str(item.get("severity") or "review").strip().lower()
        if sev not in ("major", "review", "info"):
            sev = "review"
        t0 = item.get("time_start_s")
        t1 = item.get("time_end_s")
        t0_f = float(t0) if isinstance(t0, (int, float)) else None
        t1_f = float(t1) if isinstance(t1, (int, float)) else t0_f
        sid = str(item.get("scene_id") or "").strip() or _scene_id_for_time(t0_f, timeline_scenes)
        bbox = item.get("bbox_xywh")
        clean_bbox = (
            [round(max(0.0, min(1.0, float(v))), 4) for v in bbox]
            if isinstance(bbox, (list, tuple)) and len(bbox) == 4
            else None
        )
        dim = str(item.get("dimension") or "visual_motion").strip()
        if dim not in DIMENSION_ORDER:
            dim = "visual_motion"
        clean_issues.append(
            {
                "scene_id": sid,
                "time_start_s": t0_f,
                "time_end_s": t1_f,
                "bbox_xywh": clean_bbox,
                "severity": sev,
                "dimension": dim,
                "evidence": str(item.get("evidence") or "").strip()[:300],
                "action": str(item.get("action") or "核查该片段画面与语义一致性").strip()[:300],
                "verification": str(item.get("verification") or "对该时间窗进行密集抽帧复查").strip()[:200],
            }
        )

    return {
        "model": model,
        "dimensions": parsed.get("dimensions") if isinstance(parsed.get("dimensions"), dict) else {},
        "issues": clean_issues,
    }


def _build_dimensions(
    checks: Sequence[Dict[str, Any]],
    issues: Sequence[Dict[str, Any]],
    *,
    weights: Dict[str, float],
    script_obj: Optional[VideoScript],
    vlm_result: Optional[Dict[str, Any]],
    expect_audio: bool,
) -> Dict[str, Dict[str, Any]]:
    checks_by_dim: Dict[str, List[Dict[str, Any]]] = {d: [] for d in DIMENSION_ORDER}
    for chk in checks:
        dim = str(chk.get("dimension") or "")
        if dim in checks_by_dim:
            checks_by_dim[dim].append(chk)

    issues_by_dim: Dict[str, List[Dict[str, Any]]] = {d: [] for d in DIMENSION_ORDER}
    for iss in issues:
        dim = str(iss.get("dimension") or "")
        if dim in issues_by_dim:
            issues_by_dim[dim].append(iss)

    vlm_dims = (vlm_result or {}).get("dimensions") or {}
    dimensions: Dict[str, Dict[str, Any]] = {}

    for dim in DIMENSION_ORDER:
        d_checks = checks_by_dim[dim]
        d_issues = issues_by_dim[dim]
        blocking_failed = any(
            (c["status"] == "FAIL" and c.get("blocking")) for c in d_checks
        ) or any(i.get("severity") == "blocker" for i in d_issues)
        any_fail = any(c["status"] == "FAIL" for c in d_checks)
        any_review = any(c["status"] == "REVIEW" for c in d_checks) or any(
            i.get("severity") in ("major", "review") for i in d_issues
        )
        unverified_items = [
            f"{c['id']}: {c['evidence']}" for c in d_checks if c["status"] == "UNVERIFIED"
        ]
        verified_passes = [c for c in d_checks if c["status"] == "PASS"]

        # Explicit narrative_value handling (cannot be fully proved by pure signal checks alone)
        if dim == "narrative_value":
            if vlm_result is None:
                unverified_items.append("narrative_human_or_vlm: 尚未执行独立人工或 VLM 叙事教学价值评审")
            if script_obj is not None:
                scene_count = len(script_obj.scenes)
                templates_used = len({sc.template for sc in script_obj.scenes})
                ev_parts = [f"脚本含 {scene_count} 幕、{templates_used} 种模板"]
            else:
                ev_parts = ["独立 MP4 模式无脚本文档，叙事结构需结合人工观看评估"]
        else:
            ev_parts = [f"{c['id']}={c['status']}" for c in d_checks]

        if dim == "factual_accuracy" and expect_audio:
            sem_chk = next((c for c in checks if c["id"] == "speech_semantics_review"), None)
            if sem_chk and sem_chk["status"] == "UNVERIFIED":
                unverified_items.append("speech_semantics_review: 旁白实际发音与数字口播语义尚未经过 ASR 或人工听审")

        vlm_dim = vlm_dims.get(dim) if isinstance(vlm_dims.get(dim), dict) else None
        if vlm_dim and vlm_dim.get("evidence"):
            ev_parts.append(f"VLM: {str(vlm_dim['evidence'])[:140]}")

        # Determine independent status & 1..5 score (NO composite total score!)
        if blocking_failed or any_fail:
            status = "FAIL"
            score: Optional[int] = 1
        elif any_review:
            status = "REVIEW"
            score = 3
        elif verified_passes:
            status = "PASS" if not unverified_items else "REVIEW"
            # Never award 5/5 if critical aspects of the dimension remain unverified
            score = 5 if not unverified_items else 4
        else:
            status = "UNVERIFIED"
            score = None

        if vlm_dim and not blocking_failed and not any_fail:
            raw_vlm_score = vlm_dim.get("score_1_to_5")
            if isinstance(raw_vlm_score, (int, float)) and not isinstance(raw_vlm_score, bool):
                vlm_s = max(1, min(5, int(round(float(raw_vlm_score)))))
                if score is None:
                    score = vlm_s
                    if status == "UNVERIFIED":
                        status = "REVIEW" if vlm_s <= 3 else "PASS"
                else:
                    score = min(score, vlm_s)

        dimensions[dim] = {
            "id": dim,
            "label": DIMENSION_LABELS[dim],
            "score_1_to_5": score,
            "status": status,
            "weight": round(float(weights.get(dim, 1.0 / len(DIMENSION_ORDER))), 4),
            "blocking_failed": bool(blocking_failed),
            "evidence": "；".join(ev_parts) if ev_parts else "无可用程序化证据",
            "unverified_items": unverified_items,
        }

    return dimensions


def _evaluate_core(
    mp4_path: Path,
    *,
    project_dir: Optional[Path] = None,
    config: Optional[FactoryConfig] = None,
    use_vlm: bool = False,
    enable_asr: bool = False,
    enable_ocr: bool = True,
    low_motion_issue_min_s: Optional[float] = None,
    changed_time_ranges: Optional[List[Tuple[float, float]]] = None,
    srt_path: Optional[Path] = None,
    expected_srt_path: Optional[Path] = None,
    reference_audio_path: Optional[Path] = None,
    expect_audio: bool = True,
    evidence_dir: Optional[Path] = None,
    case_id: str = "",
    timeline_scenes: Optional[List[Dict[str, Any]]] = None,
    expected_timeline_ms: Optional[int] = None,
    target_duration_sec: Optional[int] = None,
    expected_aspect: str = "",
    expected_fps: Optional[int] = None,
    script_obj: Optional[VideoScript] = None,
    manifest_doc: Optional[Dict[str, Any]] = None,
    layout_audit_path: Optional[Path] = None,
    existing_human_review: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    t_eval_start = time.monotonic()
    mp4 = Path(mp4_path)
    pdir = Path(project_dir).resolve() if project_dir is not None else None
    slug = pdir.name if pdir is not None else (case_id or mp4.stem)
    tl_scenes: List[Dict[str, Any]] = list(timeline_scenes or [])
    base_dir = pdir

    checks: List[Dict[str, Any]] = []
    issues: List[Dict[str, Any]] = []
    issue_seq = 0

    def _add_issue(
        *,
        scene_id: str,
        time_start_s: Optional[float],
        time_end_s: Optional[float],
        bbox_xywh: Optional[List[float]],
        severity: str,
        dimension: str,
        check_id: str,
        evidence: str,
        action: str,
        verification: str,
        repairable: bool,
        repair_strategy: str = "",
    ) -> str:
        nonlocal issue_seq
        issue_seq += 1
        iid = f"EV-{issue_seq:02d}"
        issues.append(
            {
                "id": iid,
                "scene_id": scene_id or "",
                "time_start_s": round(float(time_start_s), 3) if time_start_s is not None else None,
                "time_end_s": round(float(time_end_s), 3) if time_end_s is not None else None,
                "bbox_xywh": bbox_xywh,
                "severity": severity,
                "dimension": dimension,
                "check_id": check_id,
                "evidence": evidence,
                "action": action,
                "verification": verification,
                "repairable": bool(repairable),
                "repair_strategy": repair_strategy,
                "evidence_frame": "",
                "status": "open",
            }
        )
        return iid

    # ------------------------------------------------------------------
    # Check 1: full_decode + ffprobe metadata + artifact hash
    # ------------------------------------------------------------------
    artifact_sha256 = ""
    artifact_sig = delivery_file_signature(mp4)
    artifact_signature = list(artifact_sig) if artifact_sig is not None else None
    width, height = 0, 0
    actual_fps = 0.0
    duration_s = 0.0
    video_ms = 0
    audio_ms = 0
    has_audio = False
    video_codec = None
    audio_codec = None
    decode_ok = False
    decode_error = ""

    if not mp4.is_file() or mp4.stat().st_size == 0:
        decode_error = f"成品 MP4 不存在或为空: {mp4}"
    else:
        artifact_sha256 = _sha256_file(mp4)
        try:
            probe_res = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_streams",
                    "-show_format",
                    "-of",
                    "json",
                    str(mp4),
                ],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if probe_res.returncode != 0:
                decode_error = f"ffprobe 失败: {probe_res.stderr.strip() or probe_res.returncode}"
            else:
                probe_info = json.loads(probe_res.stdout or "{}")
                streams = probe_info.get("streams") or []
                fmt = probe_info.get("format") or {}
                v_st = next((s for s in streams if s.get("codec_type") == "video"), None)
                a_st = next((s for s in streams if s.get("codec_type") == "audio"), None)
                if v_st is None:
                    decode_error = "MP4 缺少视频流 (0:v:0)"
                else:
                    width = int(v_st.get("width") or 0)
                    height = int(v_st.get("height") or 0)
                    actual_fps = _parse_fps(v_st.get("avg_frame_rate") or v_st.get("r_frame_rate") or "")
                    video_codec = v_st.get("codec_name")
                    v_dur = float(v_st.get("duration") or fmt.get("duration") or 0.0)
                    duration_s = round(float(fmt.get("duration") or v_dur), 3)
                    video_ms = int(round(v_dur * 1000.0))
                    if a_st is not None:
                        has_audio = True
                        audio_codec = a_st.get("codec_name")
                        a_dur = float(a_st.get("duration") or fmt.get("duration") or 0.0)
                        audio_ms = int(round(a_dur * 1000.0))

                    dec_res = subprocess.run(
                        [
                            "ffmpeg",
                            "-v",
                            "error",
                            "-xerror",
                            "-i",
                            str(mp4),
                            "-map",
                            "0:v:0",
                            "-map",
                            "0:a?",
                            "-f",
                            "null",
                            "-",
                        ],
                        capture_output=True,
                        timeout=180,
                        check=False,
                    )
                    dec_err = (dec_res.stderr or b"").decode("utf-8", errors="replace").strip()
                    if dec_res.returncode != 0 or dec_err:
                        decode_error = f"FFmpeg -xerror 全量解码失败: {dec_err or dec_res.returncode}"
                    else:
                        decode_ok = True
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            decode_error = str(exc)

    checks.append(
        {
            "id": "full_decode",
            "category": "media",
            "dimension": "visual_motion",
            "status": "PASS" if decode_ok else "FAIL",
            "blocking": not decode_ok,
            "evidence": (
                f"FFmpeg -xerror 全量解码通过（{width}x{height} @ {actual_fps}fps, {duration_s:.2f}s, "
                f"video={video_codec}, audio={audio_codec or 'none'}）"
                if decode_ok
                else decode_error
            ),
            "metrics": {
                "artifact_sha256": artifact_sha256,
                "resolution": [width, height],
                "fps": actual_fps,
                "duration_s": duration_s,
                "video_ms": video_ms,
                "audio_ms": audio_ms,
                "video_codec": video_codec,
                "audio_stream": has_audio,
                "audio_codec": audio_codec,
            },
        }
    )
    if not decode_ok:
        _add_issue(
            scene_id="",
            time_start_s=0.0,
            time_end_s=0.0,
            bbox_xywh=None,
            severity="blocker",
            dimension="visual_motion",
            check_id="full_decode",
            evidence=decode_error,
            action="检查渲染与封装链路，重新合成完整可读的 MP4 文件",
            verification="重新执行 FFmpeg -xerror 全量解码确认零报错",
            repairable=False,
        )

    # ------------------------------------------------------------------
    # Check 2: audio_stream_energy (16kHz mono float32 PCM)
    # ------------------------------------------------------------------
    delivered_pcm: Optional[np.ndarray] = None
    audio_rms_dbfs: Optional[float] = None
    audio_peak_dbfs: Optional[float] = None
    pcm_duration_s: Optional[float] = None
    audio_energy_status = "PASS"
    audio_energy_blocking = False
    audio_energy_evidence = ""

    if not decode_ok:
        audio_energy_status = "FAIL" if expect_audio else "UNVERIFIED"
        audio_energy_blocking = bool(expect_audio)
        audio_energy_evidence = "成片解码失败，无法检测音轨能量"
    elif not has_audio:
        if expect_audio:
            audio_energy_status = "FAIL"
            audio_energy_blocking = True
            audio_energy_evidence = "成片缺少音轨（expect_audio=True），不符合有声交付要求"
            _add_issue(
                scene_id="",
                time_start_s=0.0,
                time_end_s=duration_s,
                bbox_xywh=None,
                severity="blocker",
                dimension="audio_av_sync",
                check_id="audio_stream_energy",
                evidence=audio_energy_evidence,
                action="检查 TTS 合成与音频混流步骤，重新封装包含有效旁白音轨的 MP4",
                verification="重新检测音轨存在性、RMS 能量（>-45dBFS）及参考波形一致性",
                repairable=False,
            )
        else:
            audio_energy_status = "PASS"
            audio_energy_evidence = "无音轨（已显式声明 expect_audio=False）"
    else:
        try:
            delivered_pcm = _decode_pcm_16k(mp4)
            audio_rms_dbfs = _rms_dbfs(delivered_pcm)
            audio_peak_dbfs = _peak_dbfs(delivered_pcm)
            pcm_duration_s = round(delivered_pcm.size / float(AUDIO_SAMPLE_RATE_EVAL), 3)
            if audio_ms <= 0 and pcm_duration_s > 0:
                audio_ms = int(round(pcm_duration_s * 1000.0))

            if audio_rms_dbfs is None or audio_rms_dbfs <= AUDIO_MIN_RMS_DBFS:
                if expect_audio:
                    audio_energy_status = "FAIL"
                    audio_energy_blocking = True
                    audio_energy_evidence = (
                        f"音轨能量过低/近乎静音（RMS={audio_rms_dbfs} dBFS <= {AUDIO_MIN_RMS_DBFS} dBFS）"
                    )
                    _add_issue(
                        scene_id="",
                        time_start_s=0.0,
                        time_end_s=duration_s,
                        bbox_xywh=None,
                        severity="blocker",
                        dimension="audio_av_sync",
                        check_id="audio_stream_energy",
                        evidence=audio_energy_evidence,
                        action="检查配音合成与混音增益，确保旁白音量正常",
                        verification="复检全片 RMS > -45dBFS 且逐句参考波形达标",
                        repairable=False,
                    )
                else:
                    audio_energy_status = "REVIEW"
                    audio_energy_evidence = f"音轨近乎静音（RMS={audio_rms_dbfs} dBFS）"
            elif audio_peak_dbfs is not None and audio_peak_dbfs > AUDIO_CLIP_PEAK_DBFS:
                audio_energy_status = "REVIEW"
                audio_energy_evidence = (
                    f"音轨存在削波/爆音风险（Peak={audio_peak_dbfs} dBFS > {AUDIO_CLIP_PEAK_DBFS} dBFS, RMS={audio_rms_dbfs} dBFS）"
                )
                _add_issue(
                    scene_id="",
                    time_start_s=0.0,
                    time_end_s=duration_s,
                    bbox_xywh=None,
                    severity="review",
                    dimension="audio_av_sync",
                    check_id="audio_stream_energy",
                    evidence=audio_energy_evidence,
                    action="调低混音峰值并启用响度限制器（TP=-1.5dB）后人工听审",
                    verification="复检音频峰值 <= -0.1dBFS",
                    repairable=False,
                )
            else:
                audio_energy_status = "PASS"
                audio_energy_evidence = (
                    f"音轨能量正常（RMS={audio_rms_dbfs} dBFS, Peak={audio_peak_dbfs} dBFS, 时长 {pcm_duration_s}s）"
                )
        except Exception as exc:
            audio_energy_status = "FAIL"
            audio_energy_blocking = bool(expect_audio)
            audio_energy_evidence = f"音轨解码失败: {exc}"
            if expect_audio:
                _add_issue(
                    scene_id="",
                    time_start_s=0.0,
                    time_end_s=duration_s,
                    bbox_xywh=None,
                    severity="blocker",
                    dimension="audio_av_sync",
                    check_id="audio_stream_energy",
                    evidence=audio_energy_evidence,
                    action="修复音频编码后重新封装成片",
                    verification="重新解码 16kHz PCM 并核验音轨能量",
                    repairable=False,
                )

    checks.append(
        {
            "id": "audio_stream_energy",
            "category": "audio",
            "dimension": "audio_av_sync",
            "status": audio_energy_status,
            "blocking": audio_energy_blocking,
            "evidence": audio_energy_evidence,
            "metrics": {
                "expect_audio": expect_audio,
                "has_audio": has_audio,
                "rms_dbfs": audio_rms_dbfs,
                "peak_dbfs": audio_peak_dbfs,
                "audio_duration_s": pcm_duration_s,
                "min_rms_threshold_dbfs": AUDIO_MIN_RMS_DBFS,
            },
        }
    )

    # ------------------------------------------------------------------
    # Parse SRT independently (used by both subtitles_integrity & audio_reference_alignment)
    # ------------------------------------------------------------------
    parsed_cues: List[Tuple[int, int, str]] = []
    srt_parse_errors: List[str] = []
    if srt_path is not None and Path(srt_path).is_file():
        parsed_cues, srt_parse_errors = _parse_srt_file(
            Path(srt_path),
            max_ms=expected_timeline_ms if expected_timeline_ms else (video_ms if video_ms > 0 else None),
        )

    # ------------------------------------------------------------------
    # Check 3: audio_reference_alignment
    # ------------------------------------------------------------------
    ref_align_status = "UNVERIFIED"
    ref_align_blocking = False
    ref_align_evidence = ""
    ref_cues_detail: List[Dict[str, Any]] = []
    ref_pass_count = 0
    ref_total_count = 0
    ref_min_corr: Optional[float] = None

    if not has_audio:
        if expect_audio:
            ref_align_status = "FAIL"
            ref_align_blocking = True
            ref_align_evidence = "成片缺少音轨，无法与参考旁白比对"
        else:
            ref_align_status = "UNVERIFIED"
            ref_align_evidence = "无音轨（expect_audio=False），跳过参考旁白比对"
    elif delivered_pcm is None or delivered_pcm.size == 0:
        ref_align_status = "FAIL" if expect_audio else "UNVERIFIED"
        ref_align_blocking = bool(expect_audio)
        ref_align_evidence = "成片音轨 PCM 为空，无法执行参考波形比对"
    elif reference_audio_path is None or not Path(reference_audio_path).is_file():
        ref_align_status = "UNVERIFIED"
        ref_align_evidence = "缺少参考旁白音频（如 work/master_raw.wav），未执行逐句波形对齐验证（不可视为通过）"
    elif srt_path is None or not Path(srt_path).is_file() or not parsed_cues:
        ref_align_status = "UNVERIFIED"
        ref_align_evidence = "缺少有效 SRT 字幕时间段，未执行逐句参考旁白对齐验证（不可视为通过）"
    else:
        ref_p = Path(reference_audio_path)
        try:
            same_file = ref_p.resolve() == mp4.resolve()
        except OSError:
            same_file = False
        if same_file:
            ref_align_status = "UNVERIFIED"
            ref_align_evidence = "参考音频与成片 MP4 指向同一文件，拒绝自证比对"
        else:
            try:
                ref_pcm = _decode_pcm_16k(ref_p)
                for cue_idx, (s_ms, e_ms, _text) in enumerate(parsed_cues, 1):
                    st_samp = int(round(s_ms * AUDIO_SAMPLE_RATE_EVAL / 1000.0))
                    en_samp = int(round(e_ms * AUDIO_SAMPLE_RATE_EVAL / 1000.0))
                    seg = delivered_pcm[st_samp : min(en_samp, delivered_pcm.size)]
                    cue_rms = _rms_dbfs(seg)
                    zero_corr, best_corr, best_lag_ms = _bounded_lag_correlation(
                        delivered_pcm,
                        ref_pcm,
                        st_samp,
                        en_samp,
                    )
                    eff_corr = max(zero_corr, best_corr)
                    cue_ok = (
                        eff_corr >= AUDIO_REF_MIN_CORR
                        and cue_rms is not None
                        and cue_rms > AUDIO_MIN_RMS_DBFS
                    )
                    ref_cues_detail.append(
                        {
                            "cue": cue_idx,
                            "start_s": round(s_ms / 1000.0, 3),
                            "end_s": round(e_ms / 1000.0, 3),
                            "rms_dbfs": cue_rms,
                            "zero_lag_correlation": zero_corr,
                            "reference_correlation": round(eff_corr, 4),
                            "best_lag_ms": best_lag_ms,
                            "status": "PASS" if cue_ok else "FAIL",
                        }
                    )

                ref_total_count = len(ref_cues_detail)
                ref_pass_count = sum(1 for item in ref_cues_detail if item["status"] == "PASS")
                corrs = [float(item["reference_correlation"]) for item in ref_cues_detail]
                ref_min_corr = round(min(corrs), 4) if corrs else None
                pass_ratio = ref_pass_count / float(ref_total_count) if ref_total_count > 0 else 0.0

                if ref_total_count == 0:
                    ref_align_status = "UNVERIFIED"
                    ref_align_evidence = "无可用字幕分段可供参考旁白比对"
                elif ref_pass_count == ref_total_count:
                    ref_align_status = "PASS"
                    ref_align_evidence = (
                        f"参考旁白逐句波形比对通过：{ref_pass_count}/{ref_total_count} 句达标"
                        f"（最低相关度 {ref_min_corr:.4f} >= {AUDIO_REF_MIN_CORR}；注：不代表语义/自然度听审）"
                    )
                elif ref_pass_count == 0 or pass_ratio < AUDIO_REF_FAIL_RATIO:
                    ref_align_status = "FAIL"
                    ref_align_blocking = True
                    ref_align_evidence = (
                        f"参考旁白逐句波形比对失败：仅 {ref_pass_count}/{ref_total_count} 句达标"
                        f"（通过率 {pass_ratio * 100:.1f}% < 70%，最低相关度 {ref_min_corr:.4f}），疑似错轨/纯音/串台或严重失步"
                    )
                    bad_cues = [c for c in ref_cues_detail if c["status"] != "PASS"]
                    first_bad = bad_cues[0] if bad_cues else None
                    last_bad = bad_cues[-1] if bad_cues else None
                    t0 = first_bad["start_s"] if first_bad else 0.0
                    t1 = last_bad["end_s"] if last_bad else duration_s
                    _add_issue(
                        scene_id=_scene_id_for_time(t0, tl_scenes),
                        time_start_s=t0,
                        time_end_s=t1,
                        bbox_xywh=None,
                        severity="blocker",
                        dimension="audio_av_sync",
                        check_id="audio_reference_alignment",
                        evidence=ref_align_evidence,
                        action="核查成片音轨来源是否为原始旁白合成结果，排除纯音占位/错轨/时间轴错位后重新混流",
                        verification="复跑参考波形逐句比对，确认全部字幕段相关度 >= 0.80 且 RMS > -45dBFS",
                        repairable=False,
                    )
                else:
                    ref_align_status = "REVIEW"
                    ref_align_evidence = (
                        f"参考旁白部分字幕段相关度偏低：{ref_pass_count}/{ref_total_count} 句达标"
                        f"（最低相关度 {ref_min_corr:.4f}），需人工听审受影响片段"
                    )
                    for bad in [c for c in ref_cues_detail if c["status"] != "PASS"][:5]:
                        _add_issue(
                            scene_id=_scene_id_for_time(bad["start_s"], tl_scenes),
                            time_start_s=bad["start_s"],
                            time_end_s=bad["end_s"],
                            bbox_xywh=None,
                            severity="review",
                            dimension="audio_av_sync",
                            check_id="audio_reference_alignment",
                            evidence=(
                                f"字幕 #{bad['cue']}（{bad['start_s']:.2f}s–{bad['end_s']:.2f}s）参考波形相关度 "
                                f"{bad['reference_correlation']:.4f} < {AUDIO_REF_MIN_CORR}（RMS={bad['rms_dbfs']}dBFS, lag={bad['best_lag_ms']}ms）"
                            ),
                            action="试听该时段成片与原旁白，排查混音压制或时间偏移",
                            verification=f"人工听审并复测 {bad['start_s']:.1f}s–{bad['end_s']:.1f}s 音轨对齐",
                            repairable=False,
                        )
            except Exception as exc:
                ref_align_status = "UNVERIFIED"
                ref_align_evidence = f"参考旁白解码或比对异常，未完成验证: {exc}"

    checks.append(
        {
            "id": "audio_reference_alignment",
            "category": "audio",
            "dimension": "audio_av_sync",
            "status": ref_align_status,
            "blocking": ref_align_blocking,
            "evidence": ref_align_evidence,
            "metrics": {
                "reference_pass": ref_pass_count,
                "reference_total": ref_total_count,
                "pass_ratio": round(ref_pass_count / ref_total_count, 4) if ref_total_count else None,
                "min_correlation": ref_min_corr,
                "threshold": AUDIO_REF_MIN_CORR,
                "max_lag_ms": AUDIO_REF_MAX_LAG_MS,
                "cues": ref_cues_detail,
            },
        }
    )

    # ------------------------------------------------------------------
    # Check 4: av_duration_sync
    # ------------------------------------------------------------------
    av_delta_ms = abs(video_ms - audio_ms) if (video_ms > 0 and audio_ms > 0) else None
    tl_delta_ms = (
        abs(video_ms - expected_timeline_ms)
        if (video_ms > 0 and expected_timeline_ms is not None and expected_timeline_ms > 0)
        else None
    )
    av_sync_status = "PASS"
    av_sync_blocking = False
    av_sync_reasons: List[str] = []

    if not decode_ok or video_ms <= 0:
        av_sync_status = "FAIL"
        av_sync_blocking = True
        av_sync_reasons.append("无法获取有效视频时长")
    elif expect_audio and (not has_audio or audio_ms <= 0):
        av_sync_status = "FAIL"
        av_sync_blocking = True
        av_sync_reasons.append("缺少音频流，无法满足音画时长同步门禁")
    else:
        if has_audio and av_delta_ms is not None and av_delta_ms > AV_SYNC_MAX_DELTA_MS:
            av_sync_status = "FAIL"
            av_sync_blocking = True
            av_sync_reasons.append(
                f"音画时长偏差 {av_delta_ms}ms 超过阈值 {AV_SYNC_MAX_DELTA_MS}ms（video={video_ms}ms, audio={audio_ms}ms）"
            )
        if tl_delta_ms is not None and tl_delta_ms > TIMELINE_SYNC_MAX_DELTA_MS:
            av_sync_status = "FAIL"
            av_sync_blocking = True
            av_sync_reasons.append(
                f"视频与时间轴总时长偏差 {tl_delta_ms}ms 超过阈值 {TIMELINE_SYNC_MAX_DELTA_MS}ms（video={video_ms}ms, timeline={expected_timeline_ms}ms）"
            )

    av_sync_evidence = (
        "；".join(av_sync_reasons)
        if av_sync_reasons
        else (
            f"音画同步通过（video={video_ms}ms, audio={audio_ms}ms, av_delta={av_delta_ms}ms"
            + (f", timeline_delta={tl_delta_ms}ms" if tl_delta_ms is not None else "")
            + "）"
        )
    )
    checks.append(
        {
            "id": "av_duration_sync",
            "category": "audio",
            "dimension": "audio_av_sync",
            "status": av_sync_status,
            "blocking": av_sync_blocking,
            "evidence": av_sync_evidence,
            "metrics": {
                "video_ms": video_ms,
                "audio_ms": audio_ms,
                "expected_timeline_ms": expected_timeline_ms,
                "av_delta_ms": av_delta_ms,
                "timeline_delta_ms": tl_delta_ms,
            },
        }
    )
    if av_sync_blocking and has_audio:
        _add_issue(
            scene_id="",
            time_start_s=0.0,
            time_end_s=duration_s,
            bbox_xywh=None,
            severity="blocker",
            dimension="audio_av_sync",
            check_id="av_duration_sync",
            evidence=av_sync_evidence,
            action="核对场景帧数与音频采样率整除关系，重新封装音视频轨道",
            verification="复检音画偏差 <= 80ms 且与时间轴偏差 <= 50ms",
            repairable=False,
        )

    # ------------------------------------------------------------------
    # Check 5: subtitles_integrity
    # ------------------------------------------------------------------
    expected_cues: Optional[List[Tuple[int, int, str]]] = None
    expected_srt_source = ""
    if expected_srt_path is not None and Path(expected_srt_path).is_file():
        exp_p = Path(expected_srt_path)
        same_srt = False
        if srt_path is not None and Path(srt_path).is_file():
            try:
                same_srt = exp_p.resolve() == Path(srt_path).resolve()
            except OSError:
                same_srt = False
        if not same_srt:
            exp_parsed, exp_errs = _parse_srt_file(exp_p)
            if not exp_errs and exp_parsed:
                expected_cues = exp_parsed
                expected_srt_source = "expected_srt"
    elif tl_scenes:
        tl_cues: List[Tuple[int, int, str]] = []
        for sc in tl_scenes:
            for c in sc.get("subtitles") or []:
                if isinstance(c, dict):
                    tl_cues.append(
                        (
                            int(c.get("global_start_ms") or 0),
                            int(c.get("global_end_ms") or 0),
                            str(c.get("text") or "").strip(),
                        )
                    )
        if tl_cues:
            expected_cues = tl_cues
            expected_srt_source = "timeline"

    sub_status = "UNVERIFIED"
    sub_blocking = False
    sub_exact = "UNVERIFIED"
    sub_errors: List[str] = list(srt_parse_errors)

    if srt_path is None or not Path(srt_path).is_file():
        if expected_cues:
            sub_status = "FAIL"
            sub_blocking = True
            sub_exact = "FAIL"
            sub_errors.append("缺少成品 SRT 字幕文件（但时间轴或预期字幕存在）")
        else:
            sub_status = "UNVERIFIED"
            sub_exact = "UNVERIFIED"
    elif sub_errors:
        sub_status = "FAIL"
        sub_blocking = True
        sub_exact = "FAIL"
    elif expected_cues is not None:
        if parsed_cues == expected_cues:
            sub_status = "PASS"
            sub_exact = "PASS"
        else:
            sub_status = "FAIL"
            sub_blocking = True
            sub_exact = "FAIL"
            sub_errors.append(
                f"SRT 字幕文本或时间戳与 {expected_srt_source} 不一致"
                f"（delivered={len(parsed_cues)} 条, expected={len(expected_cues)} 条）"
            )
    else:
        sub_status = "PASS"
        sub_exact = "UNVERIFIED"

    sub_evidence = (
        "；".join(sub_errors)
        if sub_errors
        else (
            f"SRT 格式与单调性校验通过（{len(parsed_cues)} 条字幕，精确比对={sub_exact}）"
            if sub_status == "PASS"
            else "未提供 SRT 字幕文件，字幕完整性未验证"
        )
    )
    checks.append(
        {
            "id": "subtitles_integrity",
            "category": "subtitles",
            "dimension": "audio_av_sync",
            "status": sub_status,
            "blocking": sub_blocking,
            "evidence": sub_evidence,
            "metrics": {
                "cue_count": len(parsed_cues),
                "expected_source": expected_srt_source or None,
                "exact_comparison": sub_exact,
                "errors": sub_errors,
            },
        }
    )
    if sub_blocking:
        _add_issue(
            scene_id="",
            time_start_s=0.0,
            time_end_s=duration_s,
            bbox_xywh=None,
            severity="blocker",
            dimension="audio_av_sync",
            check_id="subtitles_integrity",
            evidence=sub_evidence,
            action="重新根据权威时间轴导出 SRT 字幕并确保时间戳单调不越界",
            verification="复检 SRT 格式、边界以及与时间轴逐句一致",
            repairable=False,
        )

    # ------------------------------------------------------------------
    # Check 6: visual_motion_4fps (top 82% crop excluding bottom subtitle band)
    # ------------------------------------------------------------------
    motion_status = "UNVERIFIED"
    motion_blocking = False
    motion_evidence = ""
    motion_samples = 0
    median_delta = 0.0
    low_motion_ranges: List[List[float]] = []
    low_motion_candidates: List[Dict[str, Any]] = []
    low_motion_total_s = 0.0
    short_dwell_ranges: List[List[float]] = []
    actionable_low_motion_ranges: List[List[float]] = []
    actionable_candidates: List[Dict[str, Any]] = []
    blank_frame_times: List[float] = []
    min_frame_stddev: Optional[float] = None

    has_motion_scenes = bool(
        script_obj is not None
        and any(
            str(getattr(sc, "template", "") or "") == "code_motion"
            or str(getattr(sc, "template", "") or "").startswith("motion_")
            for sc in script_obj.scenes
        )
    )
    eff_low_motion_issue_min_s = (
        float(low_motion_issue_min_s)
        if low_motion_issue_min_s is not None
        else (4.5 if has_motion_scenes else 3.5)
    )

    if decode_ok:
        try:
            m_res = subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-i",
                    str(mp4),
                    "-vf",
                    f"fps={MOTION_SAMPLE_FPS},scale={MOTION_FRAME_W}:{MOTION_FRAME_H},format=gray",
                    "-f",
                    "rawvideo",
                    "-",
                ],
                capture_output=True,
                timeout=180,
                check=False,
            )
            fbytes = MOTION_FRAME_W * MOTION_FRAME_H
            if m_res.returncode == 0 and len(m_res.stdout) >= fbytes:
                motion_samples = len(m_res.stdout) // fbytes
                frames = np.frombuffer(
                    m_res.stdout[: motion_samples * fbytes],
                    dtype=np.uint8,
                ).reshape(motion_samples, MOTION_FRAME_H, MOTION_FRAME_W)

                # Blank frame detection (stddev < 3.5)
                frame_stds = np.std(frames.astype(np.float32), axis=(1, 2))
                min_frame_stddev = round(float(np.min(frame_stds)), 3)
                blank_flags = frame_stds < BLANK_FRAME_STDDEV_THRESH
                # Avoid false-positive on a single 0.25s fade-in frame at t=0:
                # flag blank if >= 2 consecutive blank frames (>=0.5s) OR all frames blank OR >50% blank.
                blank_runs = _continuous_regions(blank_flags, MOTION_SAMPLE_FPS, 0.5)
                if blank_runs or (motion_samples > 0 and float(np.mean(blank_flags)) >= 0.5):
                    blank_indices = np.where(blank_flags)[0]
                    blank_frame_times = [round(int(i) / float(MOTION_SAMPLE_FPS), 2) for i in blank_indices[:20]]

                # Top 82% crop (:88 of 108px) to exclude bottom subtitle band
                top_frames = frames[:, :MOTION_TOP_CROP_H, :].astype(np.float32)
                if motion_samples >= 2:
                    delta = np.mean(np.abs(np.diff(top_frames, axis=0)), axis=(1, 2))
                    median_delta = round(float(np.median(delta)), 3)
                    low_flags = np.r_[False, delta < MOTION_LOW_DELTA_THRESH]
                    low_motion_ranges = _continuous_regions(low_flags, MOTION_SAMPLE_FPS, MOTION_LOW_MIN_SEC)
                else:
                    median_delta = 0.0
                    low_motion_ranges = []

                for s_t, e_t in low_motion_ranges:
                    dur_seg = round(e_t - s_t, 2)
                    low_motion_total_s += dur_seg
                    sid = _scene_id_for_time((s_t + e_t) * 0.5, tl_scenes)
                    low_motion_candidates.append(
                        {
                            "start_s": s_t,
                            "end_s": e_t,
                            "duration_s": dur_seg,
                            "scene_id": sid,
                        }
                    )
                low_motion_total_s = round(low_motion_total_s, 2)

                # Denoise short reading dwells (< eff_low_motion_issue_min_s) while preserving raw >=2s metrics
                whole_video_frozen = (
                    low_motion_issue_min_s is None
                    and duration_s > 0
                    and (low_motion_total_s / float(duration_s)) >= 0.80
                    and median_delta < MOTION_LOW_DELTA_THRESH
                )
                for seg in low_motion_candidates:
                    seg_dur = float(seg["duration_s"])
                    is_actionable = seg_dur >= eff_low_motion_issue_min_s or (
                        whole_video_frozen and seg_dur >= 3.5
                    )
                    if is_actionable:
                        actionable_low_motion_ranges.append([seg["start_s"], seg["end_s"]])
                        actionable_candidates.append(seg)
                    else:
                        short_dwell_ranges.append([seg["start_s"], seg["end_s"]])

                if blank_frame_times:
                    motion_status = "FAIL"
                    motion_blocking = True
                    motion_evidence = (
                        f"检测到连续空白/纯色异常帧（min_stddev={min_frame_stddev} < {BLANK_FRAME_STDDEV_THRESH}，"
                        f"时间点如 {blank_frame_times[:5]}s）"
                    )
                    t_blank = blank_frame_times[0]
                    t_blank_end = blank_frame_times[-1]
                    _add_issue(
                        scene_id=_scene_id_for_time(t_blank, tl_scenes),
                        time_start_s=t_blank,
                        time_end_s=t_blank_end,
                        bbox_xywh=None,
                        severity="blocker",
                        dimension="visual_motion",
                        check_id="visual_motion_4fps",
                        evidence=motion_evidence,
                        action="排查对应场景渲染空白或图片加载失败原因，局部重渲染该场景",
                        verification=f"复查 {t_blank:.1f}s–{t_blank_end:.1f}s 画面 stddev >= 3.5",
                        repairable=bool(_scene_id_for_time(t_blank, tl_scenes)),
                        repair_strategy="rerender_blank_scene",
                    )
                elif actionable_candidates:
                    motion_status = "REVIEW"
                    motion_blocking = False
                    motion_evidence = (
                        f"4fps 采样发现 {len(actionable_candidates)} 段需关注的长低动效区间"
                        f"（阈值 >= {eff_low_motion_issue_min_s:.1f}s，已忽略 {len(short_dwell_ranges)} 段短阅读停留，"
                        f"原始低动效累计 {low_motion_total_s:.2f}s，中位帧差 {median_delta:.3f}）；仅作节奏复查提示，不自动判失败"
                    )
                    for seg in actionable_candidates[:8]:
                        _add_issue(
                            scene_id=seg["scene_id"],
                            time_start_s=seg["start_s"],
                            time_end_s=seg["end_s"],
                            bbox_xywh=None,
                            severity="review",
                            dimension="visual_motion",
                            check_id="visual_motion_4fps",
                            evidence=(
                                f"画面顶部主体区域连续 {seg['duration_s']:.2f}s 像素变化 < {MOTION_LOW_DELTA_THRESH}"
                                f"（{seg['start_s']:.2f}s–{seg['end_s']:.2f}s，可能为刻意停留或动效偏弱）"
                            ),
                            action="结合听审判断是否需要停留阅读；如节奏过慢，补充动效演进、聚光或节拍切换",
                            verification=f"复查 {seg['start_s']:.1f}s–{seg['end_s']:.1f}s 视觉节奏与旁白配合",
                            repairable=bool(seg["scene_id"]),
                            repair_strategy="enhance_visual_motion",
                        )
                else:
                    motion_status = "PASS"
                    if short_dwell_ranges:
                        motion_evidence = (
                            f"4fps 采样正常（共 {motion_samples} 帧，中位像素差 {median_delta:.3f}；"
                            f"检测到 {len(short_dwell_ranges)} 段 < {eff_low_motion_issue_min_s:.1f}s 正常阅读停留已降噪忽略）"
                        )
                    else:
                        motion_evidence = (
                            f"4fps 采样正常（共 {motion_samples} 帧，中位像素差 {median_delta:.3f}，无空白帧及长低动效段）"
                        )
            else:
                motion_status = "UNVERIFIED"
                motion_evidence = "4fps 采样未能获取足够帧数"
        except Exception as exc:
            motion_status = "UNVERIFIED"
            motion_evidence = f"4fps 视觉采样异常: {exc}"
    else:
        motion_status = "UNVERIFIED"
        motion_evidence = "视频解码未通过，跳过 4fps 动效采样"

    checks.append(
        {
            "id": "visual_motion_4fps",
            "category": "visual",
            "dimension": "visual_motion",
            "status": motion_status,
            "blocking": motion_blocking,
            "evidence": motion_evidence,
            "metrics": {
                "motion_sample_fps": MOTION_SAMPLE_FPS,
                "motion_samples": motion_samples,
                "top_crop_ratio": round(MOTION_TOP_CROP_H / float(MOTION_FRAME_H), 4),
                "median_frame_pixel_delta": median_delta,
                "low_motion_total_s": low_motion_total_s,
                "low_motion_ranges_s": low_motion_ranges,
                "low_motion_candidates_s": low_motion_candidates,
                "low_motion_issue_min_s": eff_low_motion_issue_min_s,
                "short_dwell_ranges_s": short_dwell_ranges,
                "actionable_low_motion_ranges_s": actionable_low_motion_ranges,
                "min_frame_stddev": min_frame_stddev,
                "blank_frame_times_s": blank_frame_times,
            },
        }
    )

    # ------------------------------------------------------------------
    # Check 7: xray_dynamic_collision (DOM layout + multi-timepoint motion_xray_snapshots)
    # ------------------------------------------------------------------
    xray_status = "UNVERIFIED"
    xray_blocking = False
    xray_evidence = ""
    xray_critical_count = 0
    xray_minor_count = 0
    xray_snapshots_checked = 0
    xray_scenes_audited = 0
    code_motion_missing_xray: List[str] = []
    code_motion_scene_ids = {
        sc.id for sc in (script_obj.scenes if script_obj is not None else [])
        if str(getattr(sc, "template", "") or "") == "code_motion"
    }

    if layout_audit_path is None or not Path(layout_audit_path).is_file():
        xray_status = "UNVERIFIED"
        xray_evidence = "缺少 work/layout_audit.json，未执行 DOM 与多时间点 X-Ray 动态碰撞验证（不可视为通过）"
    else:
        audit_data = _read_json_dict(Path(layout_audit_path))
        if audit_data is None:
            xray_status = "FAIL"
            xray_blocking = True
            xray_evidence = "work/layout_audit.json 损坏或格式无效"
            _add_issue(
                scene_id="",
                time_start_s=0.0,
                time_end_s=0.0,
                bbox_xywh=None,
                severity="blocker",
                dimension="visual_motion",
                check_id="xray_dynamic_collision",
                evidence=xray_evidence,
                action="重新渲染以生成完整的布局与 X-Ray 审计文件",
                verification="核验 work/layout_audit.json 可解析且无阻断碰撞",
                repairable=False,
            )
        else:
            scene_order = [str(sc.get("scene_id") or "") for sc in tl_scenes] if tl_scenes else list(audit_data.keys())
            for sid in scene_order:
                info = audit_data.get(sid)
                if not isinstance(info, dict):
                    continue
                xray_scenes_audited += 1
                sc_start_s, sc_end_s = _scene_window_for_id(sid, tl_scenes)
                sc_mid_s = round((sc_start_s + sc_end_s) * 0.5, 3) if (sc_start_s is not None and sc_end_s is not None) else 0.0

                # 7a. DOM overflow / subtitle overlap / generic layout issues
                overflow_px = float(info.get("overflow_px") or 0)
                sub_overlap = bool(info.get("subtitle_overlap"))
                dom_ok = info.get("ok", True) is not False
                dom_issues = [str(x) for x in (info.get("issues") or []) if str(x).strip()]
                if (not dom_ok) or overflow_px > 0 or sub_overlap:
                    non_cov_msgs = [m for m in dom_issues if "内容覆盖不全" not in m]
                    msg = non_cov_msgs[0] if non_cov_msgs else (
                        f"DOM 布局溢出 {overflow_px:.0f}px" if overflow_px > 0 else "画面元素与底部字幕区域重叠"
                    )
                    if non_cov_msgs or overflow_px > 0 or sub_overlap:
                        xray_critical_count += 1
                        _add_issue(
                            scene_id=sid,
                            time_start_s=sc_mid_s,
                            time_end_s=sc_end_s if sc_end_s is not None else sc_mid_s,
                            bbox_xywh=[0.05, 0.80, 0.90, 0.18] if sub_overlap else None,
                            severity="blocker",
                            dimension="visual_motion",
                            check_id="xray_dynamic_collision",
                            evidence=f"{sid}: {msg}",
                            action="收缩该幕卡片/文案高度或调整安全边距，消除溢出与字幕区遮挡",
                            verification=f"重渲染 {sid} 后复查 layout_audit 与截图",
                            repairable=True,
                            repair_strategy="fix_layout_overflow",
                        )

                # 7b. Content coverage (hidden items)
                cov = info.get("coverage")
                if isinstance(cov, dict):
                    hidden = cov.get("hidden_indices") or []
                    if cov.get("ok") is False or (isinstance(hidden, list) and len(hidden) > 0):
                        xray_critical_count += 1
                        _add_issue(
                            scene_id=sid,
                            time_start_s=sc_start_s if sc_start_s is not None else 0.0,
                            time_end_s=sc_end_s if sc_end_s is not None else 0.0,
                            bbox_xywh=None,
                            severity="blocker",
                            dimension="visual_motion",
                            check_id="xray_dynamic_collision",
                            evidence=(
                                f"{sid}: 内容覆盖不全（expected={cov.get('expected')}, "
                                f"visible={cov.get('visible')}, hidden_indices={hidden}）"
                            ),
                            action="补齐该幕 beats 的 reveal_index 以展示全部内容要点",
                            verification=f"复查 {sid} coverage.hidden_indices 为空",
                            repairable=True,
                            repair_strategy="fix_reveal_index",
                        )

                # 7c. Caption readability metrics (non-blocking review)
                cap_metrics = info.get("caption_metrics")
                cap_warns = info.get("caption_warnings") or []
                if (isinstance(cap_metrics, dict) and cap_metrics.get("below_floor")) or cap_warns:
                    xray_minor_count += 1
                    w_msg = str(cap_warns[0]) if cap_warns else (
                        f"字幕字号偏小（{cap_metrics.get('min_caption_px')}px < {cap_metrics.get('floor_px')}px）"
                    )
                    _add_issue(
                        scene_id=sid,
                        time_start_s=sc_mid_s,
                        time_end_s=sc_end_s if sc_end_s is not None else sc_mid_s,
                        bbox_xywh=[0.05, 0.84, 0.90, 0.14],
                        severity="review",
                        dimension="visual_motion",
                        check_id="xray_dynamic_collision",
                        evidence=f"{sid}: {w_msg}",
                        action="拆分过长字幕句以提升移动端可读性",
                        verification=f"复查 {sid} caption_metrics.below_floor == False",
                        repairable=False,
                    )

                # 7d. Multi-timepoint motion_xray_snapshots
                snapshots = info.get("motion_xray_snapshots") or []
                if sid in code_motion_scene_ids and not snapshots:
                    code_motion_missing_xray.append(sid)
                merged_findings: Dict[str, Dict[str, Any]] = {}
                for snap in snapshots:
                    if not isinstance(snap, dict):
                        continue
                    xray_snapshots_checked += 1
                    local_ms = float(snap.get("t_ms") or 0.0)
                    global_s = round((sc_start_s or 0.0) + local_ms / 1000.0, 3)

                    m_err = snap.get("motion_error")
                    if m_err:
                        k = f"motion_error:{str(m_err)[:80]}"
                        if k not in merged_findings:
                            merged_findings[k] = {
                                "severity": "blocker",
                                "time_start_s": global_s,
                                "time_end_s": global_s,
                                "bbox_xywh": None,
                                "evidence": f"{sid} @ {global_s:.2f}s 动效脚本运行错误: {m_err}",
                                "action": "修复该幕 motion_code 运行时异常并重渲染该幕",
                            }
                        else:
                            merged_findings[k]["time_end_s"] = max(merged_findings[k]["time_end_s"], global_s)

                    tele = snap.get("telemetry")
                    if isinstance(tele, dict):
                        for f in _analyze_snapshot_telemetry(tele, fallback_w=width or 1080, fallback_h=height or 1440):
                            k = f["key"]
                            if k not in merged_findings:
                                merged_findings[k] = {
                                    "severity": f["severity"],
                                    "time_start_s": global_s,
                                    "time_end_s": global_s,
                                    "bbox_xywh": f["bbox_xywh"],
                                    "evidence": f"{sid}: {f['evidence']}",
                                    "action": f["action"],
                                }
                            else:
                                merged_findings[k]["time_start_s"] = min(merged_findings[k]["time_start_s"], global_s)
                                merged_findings[k]["time_end_s"] = max(merged_findings[k]["time_end_s"], global_s)
                                if merged_findings[k]["bbox_xywh"] is None and f["bbox_xywh"] is not None:
                                    merged_findings[k]["bbox_xywh"] = f["bbox_xywh"]

                for mf in merged_findings.values():
                    if mf["severity"] == "blocker":
                        xray_critical_count += 1
                    else:
                        xray_minor_count += 1
                    _add_issue(
                        scene_id=sid,
                        time_start_s=mf["time_start_s"],
                        time_end_s=mf["time_end_s"],
                        bbox_xywh=mf["bbox_xywh"],
                        severity=mf["severity"],
                        dimension="visual_motion",
                        check_id="xray_dynamic_collision",
                        evidence=mf["evidence"],
                        action=mf["action"],
                        verification=f"密集抽帧复查 {max(0.0, mf['time_start_s'] - 1.0):.1f}s–{mf['time_end_s'] + 1.0:.1f}s",
                        repairable=True,
                        repair_strategy="regenerate_code_motion",
                    )

            if xray_critical_count > 0:
                xray_status = "FAIL"
                xray_blocking = True
                xray_evidence = (
                    f"检测到 {xray_critical_count} 处严重布局/动态碰撞阻断缺陷"
                    f"（另有 {xray_minor_count} 处轻微复核项，已审计 {xray_scenes_audited} 幕 / {xray_snapshots_checked} 个 X-Ray 快照）"
                )
            elif xray_minor_count > 0:
                xray_status = "REVIEW"
                xray_evidence = (
                    f"未发现阻断级遮挡，检测到 {xray_minor_count} 处轻微交叠或可读性复核项"
                    f"（已审计 {xray_scenes_audited} 幕 / {xray_snapshots_checked} 个 X-Ray 快照）"
                )
            elif code_motion_missing_xray:
                xray_status = "UNVERIFIED"
                xray_evidence = (
                    f"检测到 {len(code_motion_missing_xray)} 幕 code_motion（{', '.join(code_motion_missing_xray[:6])}）"
                    f"缺少多时间点 X-Ray 动态碰撞快照（旧版渲染产物未采集），需重渲染或复核（不可视为已验证通过）"
                )
            elif xray_scenes_audited > 0:
                xray_status = "PASS"
                xray_evidence = (
                    f"布局与多时间点 X-Ray 碰撞检查通过（已审计 {xray_scenes_audited} 幕 / {xray_snapshots_checked} 个快照）"
                )
            else:
                xray_status = "UNVERIFIED"
                xray_evidence = "layout_audit.json 未包含任何可匹配场景记录"

    checks.append(
        {
            "id": "xray_dynamic_collision",
            "category": "layout",
            "dimension": "visual_motion",
            "status": xray_status,
            "blocking": xray_blocking,
            "evidence": xray_evidence,
            "metrics": {
                "audited_scenes": xray_scenes_audited,
                "xray_snapshots_checked": xray_snapshots_checked,
                "code_motion_missing_xray": code_motion_missing_xray,
                "critical_count": xray_critical_count,
                "minor_count": xray_minor_count,
            },
        }
    )

    # ------------------------------------------------------------------
    # Check 8: asset_and_lock_fidelity
    # ------------------------------------------------------------------
    asset_status = "UNVERIFIED"
    asset_blocking = False
    asset_evidence = ""
    manifest_verify_metrics: Dict[str, Any] = {}

    if pdir is None:
        asset_status = "UNVERIFIED"
        asset_evidence = "独立 MP4 模式缺少项目清单（project_manifest.json），素材指纹与锁定保真未验证"
    else:
        mv = verify_manifest_integrity(pdir, script=script_obj)
        manifest_verify_metrics = dict(mv)
        if mv.get("status") == "legacy_no_manifest":
            asset_status = "UNVERIFIED"
            asset_evidence = "项目无 work/project_manifest.json，源文件指纹与锁定状态未验证"
        elif not mv.get("passed"):
            asset_status = "FAIL"
            asset_blocking = True
            errs = list(mv.get("errors") or ["清单完整性校验未通过"])
            asset_evidence = "；".join(errs)
            for err_msg in errs[:6]:
                _add_issue(
                    scene_id="",
                    time_start_s=None,
                    time_end_s=None,
                    bbox_xywh=None,
                    severity="blocker",
                    dimension="asset_fidelity",
                    check_id="asset_and_lock_fidelity",
                    evidence=err_msg,
                    action="核对被篡改或缺失的锁定源文件/PPT页序/锁定讲稿，恢复原始素材或由人工显式重设基线",
                    verification="复跑 verify_manifest_integrity 确认全部锁定项通过",
                    repairable=False,
                )
        elif mv.get("warnings"):
            asset_status = "REVIEW"
            asset_evidence = "；".join(mv.get("warnings") or [])
        elif (
            int(mv.get("sources_total") or 0) == 0
            and not mv.get("slide_order_verified")
            and not mv.get("narration_lock_verified")
        ):
            asset_status = "UNVERIFIED"
            asset_evidence = "清单存在但未登记任何源文件、PPT 页序基线或讲稿锁"
        else:
            asset_status = "PASS"
            asset_evidence = (
                f"素材保真与锁定校验通过（已校验 {mv.get('sources_verified')}/{mv.get('sources_total')} 份源文件，"
                f"slide_order={mv.get('slide_order_verified')}, narration_lock={mv.get('narration_lock_verified')}）"
            )

    checks.append(
        {
            "id": "asset_and_lock_fidelity",
            "category": "provenance",
            "dimension": "asset_fidelity",
            "status": asset_status,
            "blocking": asset_blocking,
            "evidence": asset_evidence,
            "metrics": manifest_verify_metrics,
        }
    )

    # ------------------------------------------------------------------
    # Check 9: factual_grounding_and_citations
    # ------------------------------------------------------------------
    fg_status = "UNVERIFIED"
    fg_blocking = False
    fg_evidence = ""
    fg_metrics: Dict[str, Any] = {
        "sources_scanned": 0,
        "citations_verified": 0,
        "citation_errors": [],
        "ungrounded_claims": [],
        "total_claims": 0,
        "matched_count": 0,
    }

    if pdir is None or script_obj is None:
        fg_status = "UNVERIFIED"
        fg_evidence = "缺少项目脚本或源文档上下文，事实引用与数字核验未执行"
    else:
        citation_errors: List[str] = []
        citations_verified = 0
        for sc in script_obj.scenes:
            for ev in getattr(sc, "evidence", None) or []:
                rel_src = str(getattr(ev, "source", "") or "").replace("\\", "/").strip()
                if not rel_src:
                    citation_errors.append(f"{sc.id}: evidence.source 不能为空")
                    sc_s, sc_e = _scene_window_for_id(sc.id, tl_scenes)
                    _add_issue(
                        scene_id=sc.id,
                        time_start_s=sc_s,
                        time_end_s=sc_e,
                        bbox_xywh=None,
                        severity="blocker",
                        dimension="factual_accuracy",
                        check_id="factual_grounding_and_citations",
                        evidence=f"{sc.id}: evidence.source 为空",
                        action="补充真实存在的项目内引用文件路径或移除无效引用",
                        verification="复查 script.yaml 所有 evidence.source 均指向有效文件",
                        repairable=False,
                    )
                    continue
                fp = (pdir / rel_src).resolve()
                if not fp.is_relative_to(pdir) or not fp.is_file():
                    msg = f"{sc.id}: 引用源文件不存在或越界: {rel_src}"
                    citation_errors.append(msg)
                    sc_s, sc_e = _scene_window_for_id(sc.id, tl_scenes)
                    _add_issue(
                        scene_id=sc.id,
                        time_start_s=sc_s,
                        time_end_s=sc_e,
                        bbox_xywh=None,
                        severity="blocker",
                        dimension="factual_accuracy",
                        check_id="factual_grounding_and_citations",
                        evidence=msg,
                        action="修正引用路径或补齐对应源文档到 inputs/ 目录",
                        verification="复跑引用存在性校验确认零断链",
                        repairable=False,
                    )
                else:
                    citations_verified += 1

        source_docs: List[Tuple[str, str]] = []
        inputs_dir = pdir / "inputs"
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
                    source_docs.append((item.relative_to(pdir).as_posix(), body.strip()))

        grounding_detail: Dict[str, Any] = {}
        ungrounded_claims: List[Dict[str, Any]] = []
        if source_docs:
            script_texts: List[Tuple[str, str]] = []
            for sc in script_obj.scenes:
                for b in sc.beats:
                    for ln in b.lines:
                        script_texts.append((f"{sc.id}/{b.id}", ln.text))
            grounding_detail = check_numeric_grounding(script_texts, source_docs)
            ungrounded_claims = list(grounding_detail.get("ungrounded_claims") or [])

        fg_metrics = {
            "sources_scanned": len(source_docs),
            "citations_verified": citations_verified,
            "citation_errors": citation_errors,
            "ungrounded_claims": ungrounded_claims,
            "total_claims": int(grounding_detail.get("total_claims") or 0),
            "matched_count": int(grounding_detail.get("matched_count") or 0),
        }

        if citation_errors:
            fg_status = "FAIL"
            fg_blocking = True
            fg_evidence = f"发现 {len(citation_errors)} 处断链或非法引用：{'; '.join(citation_errors[:3])}"
        elif not source_docs and citations_verified == 0:
            fg_status = "UNVERIFIED"
            fg_evidence = "项目未提供外部源文档或引用证据（并非所有任务都需要外部来源；事实准确性需结合人工复核）"
        elif ungrounded_claims:
            fg_status = "REVIEW"
            preview = ", ".join(f"{c['location']}:{c['raw']}" for c in ungrounded_claims[:5])
            fg_evidence = f"发现 {len(ungrounded_claims)} 处未在 inputs/ 源文档匹配到的数字断言：{preview}"
            for claim in ungrounded_claims[:6]:
                loc = str(claim.get("location") or "")
                sid = loc.split("/", 1)[0] if "/" in loc else ""
                sc_s, sc_e = _scene_window_for_id(sid, tl_scenes)
                _add_issue(
                    scene_id=sid,
                    time_start_s=sc_s,
                    time_end_s=sc_e,
                    bbox_xywh=None,
                    severity="review",
                    dimension="factual_accuracy",
                    check_id="factual_grounding_and_citations",
                    evidence=f"口播位置 {loc} 提及数字「{claim.get('raw')}」，未在 inputs/ 源文档中找到匹配来源",
                    action="核对源文档中的准确数值与单位，或补充对应 evidence 来源引用",
                    verification=f"人工核对 {sid or '该场景'} 数值与源材料一致",
                    repairable=False,
                )
        else:
            fg_status = "PASS"
            fg_evidence = (
                f"引用与数字核验通过（扫描 {len(source_docs)} 份源文档，校验 {citations_verified} 处引用，"
                f"匹配 {fg_metrics['matched_count']}/{fg_metrics['total_claims']} 处数字断言）"
            )

    checks.append(
        {
            "id": "factual_grounding_and_citations",
            "category": "grounding",
            "dimension": "factual_accuracy",
            "status": fg_status,
            "blocking": fg_blocking,
            "evidence": fg_evidence,
            "metrics": fg_metrics,
        }
    )

    # ------------------------------------------------------------------
    # Check 10: instruction_adherence (aspect/resolution, fps, target_duration_sec)
    # ------------------------------------------------------------------
    eff_aspect = (expected_aspect or "").strip()
    eff_fps = expected_fps
    eff_target_dur = target_duration_sec

    if pdir is not None:
        launch_cfg = _read_json_dict(pdir / "work" / "launch_config.json") or {}
        if not eff_aspect:
            eff_aspect = str(
                (script_obj.meta.aspect_ratio if script_obj is not None else "")
                or launch_cfg.get("aspect_ratio")
                or ""
            ).strip()
        if eff_fps is None:
            if script_obj is not None:
                eff_fps = int(script_obj.meta.fps)
            elif launch_cfg.get("fps"):
                try:
                    eff_fps = int(launch_cfg["fps"])
                except (TypeError, ValueError):
                    pass
        if eff_target_dur is None:
            if script_obj is not None and script_obj.meta.target_duration_sec:
                eff_target_dur = int(script_obj.meta.target_duration_sec)
            elif launch_cfg.get("target_duration_sec"):
                try:
                    eff_target_dur = int(launch_cfg["target_duration_sec"])
                except (TypeError, ValueError):
                    pass

    inst_status = "UNVERIFIED"
    inst_blocking = False
    inst_notes: List[str] = []
    inst_metrics: Dict[str, Any] = {
        "expected_aspect": eff_aspect or None,
        "actual_resolution": [width, height],
        "expected_fps": eff_fps,
        "actual_fps": actual_fps,
        "target_duration_sec": eff_target_dur,
        "actual_duration_sec": duration_s,
        "duration_drift_pct": None,
    }

    if not decode_ok:
        inst_status = "UNVERIFIED"
        inst_notes.append("视频解码失败，无法核对规格参数")
    elif not eff_aspect and eff_fps is None and eff_target_dur is None:
        inst_status = "UNVERIFIED"
        inst_notes.append("未提供画幅、帧率或目标时长约束，指令规格未验证")
    else:
        inst_status = "PASS"
        if eff_aspect and width > 0 and height > 0:
            exp_ratio = ASPECT_RATIOS.get(eff_aspect)
            if exp_ratio is not None:
                act_ratio = width / float(height)
                if abs(act_ratio - exp_ratio) > 0.03:
                    inst_status = "FAIL"
                    inst_blocking = True
                    msg = f"画幅比例不符合要求（期望 {eff_aspect}≈{exp_ratio:.3f}，实际 {width}x{height}≈{act_ratio:.3f}）"
                    inst_notes.append(msg)
                    _add_issue(
                        scene_id="",
                        time_start_s=0.0,
                        time_end_s=0.0,
                        bbox_xywh=None,
                        severity="blocker",
                        dimension="instruction_following",
                        check_id="instruction_adherence",
                        evidence=msg,
                        action="按要求画幅重新配置 script.yaml 的 aspect_ratio 并重新渲染",
                        verification="复查成品 MP4 分辨率与目标画幅一致",
                        repairable=False,
                    )
        if eff_fps is not None and actual_fps > 0 and abs(actual_fps - eff_fps) > 0.5:
            if inst_status != "FAIL":
                inst_status = "REVIEW"
            msg = f"帧率与预期存在偏差（期望 {eff_fps}fps，实际 {actual_fps}fps）"
            inst_notes.append(msg)
            _add_issue(
                scene_id="",
                time_start_s=0.0,
                time_end_s=0.0,
                bbox_xywh=None,
                severity="review",
                dimension="instruction_following",
                check_id="instruction_adherence",
                evidence=msg,
                action="核查渲染帧率配置是否与脚本 meta.fps 一致",
                verification="复查 ffprobe avg_frame_rate",
                repairable=False,
            )
        if eff_target_dur is not None and eff_target_dur > 0 and duration_s > 0:
            drift_pct = round(abs(duration_s - eff_target_dur) / float(eff_target_dur) * 100.0, 1)
            inst_metrics["duration_drift_pct"] = drift_pct
            if drift_pct > DURATION_DRIFT_REVIEW_PCT:
                if inst_status != "FAIL":
                    inst_status = "REVIEW"
                delta = duration_s - eff_target_dur
                sign = "+" if delta > 0 else ""
                msg = (
                    f"成片时长 {duration_s:.1f}s 偏离目标时长 {eff_target_dur}s"
                    f"（{sign}{delta:.1f}s / {drift_pct:.1f}% > {DURATION_DRIFT_REVIEW_PCT:.0f}%）"
                )
                inst_notes.append(msg)
                _add_issue(
                    scene_id="",
                    time_start_s=0.0,
                    time_end_s=duration_s,
                    bbox_xywh=None,
                    severity="review",
                    dimension="instruction_following",
                    check_id="instruction_adherence",
                    evidence=msg,
                    action="根据受众需要精简或补充口播台词，或确认允许当前时长偏差",
                    verification="人工确认时长或重新合成后复查时长偏差 <= 15%",
                    repairable=False,
                )

    inst_evidence = (
        "；".join(inst_notes)
        if inst_notes
        else f"指令规格一致（画幅 {eff_aspect or f'{width}x{height}'}, 帧率 {actual_fps}fps, 时长 {duration_s:.1f}s）"
    )
    checks.append(
        {
            "id": "instruction_adherence",
            "category": "instruction",
            "dimension": "instruction_following",
            "status": inst_status,
            "blocking": inst_blocking,
            "evidence": inst_evidence,
            "metrics": inst_metrics,
        }
    )

    # ------------------------------------------------------------------
    # Check 11: speech_semantics_review (NEVER claim waveform == speech meaning!)
    # ------------------------------------------------------------------
    asr_verified = False
    asr_evidence = ""
    asr_backend = "none"
    asr_model = ""
    asr_cer: Optional[float] = None
    asr_missing_numbers: List[str] = []
    asr_error = ""
    if pdir is not None:
        asr_doc = _read_json_dict(pdir / "work" / "asr_semantic_verify.json")
        if (
            asr_doc
            and asr_doc.get("passed") is True
            and artifact_sha256
            and asr_doc.get("artifact_sha256") == artifact_sha256
        ):
            asr_verified = True
            asr_backend = str(asr_doc.get("backend") or "cached")
            asr_model = str(asr_doc.get("model") or "")
            asr_evidence = str(asr_doc.get("summary") or "独立 ASR 语义核验已通过")

    human_listen_verified = bool(
        isinstance(existing_human_review, dict)
        and artifact_sha256
        and existing_human_review.get("artifact_sha256") == artifact_sha256
        and existing_human_review.get("decision") == "ACCEPTED"
    )

    cue_dicts: List[Dict[str, Any]] = [
        {"start_s": round(s / 1000.0, 3), "end_s": round(e / 1000.0, 3), "text": txt}
        for s, e, txt in parsed_cues
    ]

    explicit_asr_mode = (
        config.get("EVAL_ASR_MODE", "").strip().lower() if config is not None else ""
    )
    should_run_asr = bool(enable_asr) or explicit_asr_mode in (
        "openai_compat",
        "omni_audio",
        "bl_cli",
        "local_whisper",
    )

    sem_status = "UNVERIFIED"
    sem_cov = "UNVERIFIED"
    sem_evidence = ""

    if not expect_audio:
        sem_status = "PASS"
        sem_cov = "NOT_REQUIRED"
        sem_evidence = "无声交付物（expect_audio=False），无需旁白语义听审"
    elif asr_verified:
        sem_status = "PASS"
        sem_cov = "ASR_VERIFIED"
        sem_evidence = asr_evidence
    elif human_listen_verified:
        sem_status = "PASS"
        sem_cov = "HUMAN_REVIEWED"
        sem_evidence = f"已由人工复核确认（reviewer={existing_human_review.get('reviewer')}）"
    elif should_run_asr and decode_ok and has_audio and cue_dicts:
        asr_res = transcribe_mp4_audio(
            mp4,
            config=config,
            work_dir=(pdir / "work" if pdir is not None else None),
        )
        asr_backend = str(asr_res.get("backend") or "none")
        asr_model = str(asr_res.get("model") or "")
        asr_error = str(asr_res.get("error") or "")
        if asr_res.get("available"):
            cmp = compare_asr_with_srt(asr_res, cue_dicts)
            asr_cer = cmp.get("cer")
            asr_missing_numbers = list(cmp.get("missing_numbers") or [])
            cmp_status = str(cmp.get("status") or "UNVERIFIED")
            sem_evidence = str(cmp.get("evidence") or "")
            if cmp_status == "PASS":
                asr_verified = True
                sem_status = "PASS"
                sem_cov = "ASR_VERIFIED"
            elif cmp_status in ("REVIEW", "FAIL"):
                sem_status = cmp_status
                sem_cov = "REVIEW"
                for a_iss in cmp.get("issues") or []:
                    t0 = a_iss.get("time_start_s")
                    t1 = a_iss.get("time_end_s")
                    _add_issue(
                        scene_id=_scene_id_for_time(t0, tl_scenes),
                        time_start_s=t0,
                        time_end_s=t1,
                        bbox_xywh=None,
                        severity=str(a_iss.get("severity") or "review"),
                        dimension=str(a_iss.get("dimension") or "audio_av_sync"),
                        check_id="speech_semantics_review",
                        evidence=str(a_iss.get("evidence") or ""),
                        action=str(a_iss.get("action") or "人工听审该时段旁白与字幕一致性"),
                        verification=str(a_iss.get("verification") or "人工听审确认无错读或漏读"),
                        repairable=False,
                    )
            else:
                sem_status = "UNVERIFIED"
                sem_cov = "UNVERIFIED"
        else:
            sem_status = "UNVERIFIED"
            sem_cov = "UNVERIFIED"
            sem_evidence = (
                f"独立 ASR 未就绪或转写失败（{asr_error or '未配置 ASR 后端'}）；"
                "程序化音量与参考波形相关度不证明旁白发音自然度与语义准确"
            )
    else:
        sem_status = "UNVERIFIED"
        sem_cov = "UNVERIFIED"
        sem_evidence = (
            "尚未完成独立 ASR 语义核验或人工听审；程序化音量与参考波形相关度不证明旁白发音自然度、"
            "口播语义准确性或与画面数字动画的时序一致性"
        )

    checks.append(
        {
            "id": "speech_semantics_review",
            "category": "semantics",
            "dimension": "audio_av_sync",
            "status": sem_status,
            "blocking": False,
            "evidence": sem_evidence,
            "metrics": {
                "expect_audio": expect_audio,
                "asr_verified": asr_verified,
                "asr_backend": asr_backend,
                "asr_model": asr_model,
                "asr_cer": asr_cer,
                "asr_missing_numbers": asr_missing_numbers,
                "asr_error": asr_error,
                "human_listen_verified": human_listen_verified,
            },
        }
    )

    # ------------------------------------------------------------------
    # Check 12: screen_number_ocr_sync (local offline Apple Vision OCR)
    # ------------------------------------------------------------------
    ocr_status = "UNVERIFIED"
    ocr_evidence = ""
    ocr_cues_checked = 0
    ocr_mismatches: List[Dict[str, Any]] = []

    if not enable_ocr:
        ocr_status = "UNVERIFIED"
        ocr_evidence = "已显式禁用本地画数时序 OCR 核查（enable_ocr=False）"
    elif not decode_ok or not cue_dicts:
        ocr_status = "UNVERIFIED"
        ocr_evidence = "缺少有效视频或字幕时间轴，跳过画数时序 OCR 核查"
    else:
        try:
            ocr_res = check_screen_number_sync(
                mp4,
                cue_dicts,
                timeline_scenes=tl_scenes,
            )
            ocr_status = str(ocr_res.get("status") or "UNVERIFIED")
            ocr_cues_checked = int(ocr_res.get("cues_checked") or 0)
            ocr_mismatches = list(ocr_res.get("mismatches") or [])
            ocr_evidence = str(ocr_res.get("evidence") or "")
            for mm in ocr_mismatches[:8]:
                t0 = mm.get("time_start_s", mm.get("timestamp_s"))
                t1 = mm.get("time_end_s", t0)
                sid = str(mm.get("scene_id") or "") or _scene_id_for_time(t0, tl_scenes)
                _add_issue(
                    scene_id=sid,
                    time_start_s=t0,
                    time_end_s=t1,
                    bbox_xywh=mm.get("bbox_xywh"),
                    severity="review",
                    dimension="factual_accuracy",
                    check_id="screen_number_ocr_sync",
                    evidence=str(mm.get("evidence") or "口播数字与画面主数字不一致"),
                    action="核对动效节拍切换时机，确保口播报出目标数字时画面主数字同步更新",
                    verification=f"密集抽帧复查 {max(0.0, float(t0 or 0.0) - 0.5):.1f}s–{float(t1 or t0 or 0.0) + 0.5:.1f}s 画面主数字",
                    repairable=bool(sid),
                    repair_strategy="sync_screen_number_timing",
                )
        except Exception as exc:
            ocr_status = "UNVERIFIED"
            ocr_evidence = f"本地画数时序 OCR 核查异常: {exc}"

    checks.append(
        {
            "id": "screen_number_ocr_sync",
            "category": "ocr",
            "dimension": "factual_accuracy",
            "status": ocr_status,
            "blocking": False,
            "evidence": ocr_evidence,
            "metrics": {
                "enabled": bool(enable_ocr),
                "cues_checked": ocr_cues_checked,
                "mismatch_count": len(ocr_mismatches),
                "mismatches": ocr_mismatches,
            },
        }
    )

    # ------------------------------------------------------------------
    # Evidence generation: 1Hz contact sheets + optional VLM review + per-issue PNGs
    # ------------------------------------------------------------------
    eff_evidence_dir: Optional[Path] = evidence_dir
    if eff_evidence_dir is None and pdir is not None:
        eff_evidence_dir = pdir / "output" / "eval_evidence"

    contact_sheets: List[str] = []
    contact_sheet_abs: List[Path] = []
    if decode_ok and eff_evidence_dir is not None:
        contact_sheets = _generate_contact_sheets(
            mp4,
            eff_evidence_dir,
            timeline_scenes=tl_scenes,
            case_id=slug,
            base_dir=base_dir,
            duration_s=duration_s,
            changed_time_ranges=changed_time_ranges,
        )
        for rel_or_abs in contact_sheets:
            p = (base_dir / rel_or_abs) if (base_dir is not None and not Path(rel_or_abs).is_absolute()) else Path(rel_or_abs)
            contact_sheet_abs.append(p)

    # Optional independent VLM reviewer (strictly isolated EVAL_VLM_* / bl_cli)
    vlm_result: Optional[Dict[str, Any]] = None
    vlm_cov = "UNVERIFIED"
    vlm_isolated = False
    vlm_backend = "none"
    if use_vlm and config is not None and decode_ok and contact_sheet_abs:
        try:
            user_goal = ""
            script_lines: List[str] = []
            if script_obj is not None:
                user_goal = f"标题: {script_obj.meta.title} / {script_obj.meta.subtitle}"
                for sc in script_obj.scenes[:20]:
                    script_lines.append(f"- {sc.id} ({sc.template}): {sc.title}")
            else:
                user_goal = f"交付物: {mp4.name}"
            srt_excerpt = "\n".join(f"[{s/1000:.1f}s-{e/1000:.1f}s] {txt}" for s, e, txt in parsed_cues[:40])
            vlm_raw = call_independent_eval_vlm(
                config,
                contact_sheets=contact_sheet_abs,
                srt_text=srt_excerpt,
                user_goal=user_goal,
                script_summary="\n".join(script_lines),
                coverage_note="仅提供 1Hz 带时间戳联系表截图与字幕文本，未连续播放视频也未听审真实音频。",
            )
            vlm_backend = str(vlm_raw.get("backend") or "none")
            if vlm_raw.get("available"):
                vlm_isolated = bool(vlm_raw.get("isolated_from_generator", True))
                vlm_cov = str(vlm_raw.get("status") or "REVIEW")
                vlm_result = vlm_raw
                for v_iss in vlm_raw.get("issues") or []:
                    t0 = v_iss.get("time_start_s")
                    t1 = v_iss.get("time_end_s")
                    sid = str(v_iss.get("scene_id") or "").strip() or _scene_id_for_time(t0, tl_scenes)
                    _add_issue(
                        scene_id=sid,
                        time_start_s=t0,
                        time_end_s=t1,
                        bbox_xywh=v_iss.get("bbox_xywh"),
                        severity=str(v_iss.get("severity") or "review"),
                        dimension=str(v_iss.get("dimension") or "visual_motion"),
                        check_id="independent_vlm_review",
                        evidence=str(v_iss.get("evidence") or ""),
                        action=str(v_iss.get("action") or "核查该片段画面与语义一致性"),
                        verification=str(v_iss.get("verification") or "对该时间窗进行密集抽帧复查"),
                        repairable=bool(sid),
                        repair_strategy="vlm_localized_fix",
                    )
            else:
                vlm_result = None
                vlm_cov = "UNVERIFIED"
                vlm_isolated = False
        except Exception:
            vlm_result = None
            vlm_cov = "UNVERIFIED"
            vlm_isolated = False

    # Extract high-res PNG frames for timestamped issues (draw red bbox if provided)
    issue_frames: Dict[str, str] = {}
    if decode_ok and eff_evidence_dir is not None:
        extracted_count = 0
        for iss in issues:
            if extracted_count >= 25:
                break
            t0 = iss.get("time_start_s")
            t1 = iss.get("time_end_s")
            if t0 is None:
                continue
            # For range-only issues without bbox (e.g. low motion), sample midpoint; otherwise exact start timestamp
            if iss.get("bbox_xywh") is None and t1 is not None and t1 > t0 + 0.5 and iss.get("check_id") == "visual_motion_4fps":
                sample_t = (t0 + t1) * 0.5
            else:
                sample_t = t0
            out_png = eff_evidence_dir / f"issue_{_safe_filename_token(iss['id'])}.png"
            if _extract_issue_frame(
                mp4,
                t_s=sample_t,
                out_png=out_png,
                issue_id=iss["id"],
                bbox_xywh=iss.get("bbox_xywh"),
            ):
                rel_frame = _rel_or_str(out_png, base_dir)
                iss["evidence_frame"] = rel_frame
                issue_frames[iss["id"]] = rel_frame
                extracted_count += 1

    # ------------------------------------------------------------------
    # P1 6-Dimension Independent Evaluation & Non-Offset Blocker Rule
    # ------------------------------------------------------------------
    project_type = str((manifest_doc or {}).get("project_type") or "")
    skill_id = str((manifest_doc or {}).get("skill_id") or "")
    weights = _resolve_dimension_weights(project_type=project_type, skill_id=skill_id)
    dimensions = _build_dimensions(
        checks,
        issues,
        weights=weights,
        script_obj=script_obj,
        vlm_result=vlm_result,
        expect_audio=expect_audio,
    )

    blocking_issue_ids = [iss["id"] for iss in issues if iss.get("severity") == "blocker"]
    has_blocking_failure = bool(
        any(c["status"] == "FAIL" and c.get("blocking") for c in checks) or blocking_issue_ids
    )

    has_major_or_fail = any(c["status"] == "FAIL" for c in checks) or any(
        iss.get("severity") in ("blocker", "major") for iss in issues
    )
    has_review = any(c["status"] == "REVIEW" for c in checks) or any(
        iss.get("severity") == "review" for iss in issues
    )

    # Preserve existing human review ONLY when exact MP4 sha256 matches and no unresolved blockers exist
    active_human_review: Optional[Dict[str, Any]] = None
    if (
        isinstance(existing_human_review, dict)
        and artifact_sha256
        and existing_human_review.get("artifact_sha256") == artifact_sha256
    ):
        prev_dec = str(existing_human_review.get("decision") or "")
        if prev_dec == "ACCEPTED" and has_blocking_failure and not existing_human_review.get("force_override_blocker"):
            active_human_review = None
        elif prev_dec in ("ACCEPTED", "REJECTED", "REVIEW_REQUIRED"):
            active_human_review = dict(existing_human_review)

    if has_blocking_failure:
        technical_gate = "FAIL"
        deliverable_status = "REJECTED"
    else:
        technical_gate = "REVIEW" if (has_major_or_fail or has_review) else "PASS"
        if active_human_review is not None:
            deliverable_status = str(active_human_review["decision"])
        else:
            # Never auto-accept: human sign-off / speech semantics verification is required
            deliverable_status = "REVIEW_REQUIRED"

    unverified_limits: List[str] = []
    if sem_cov == "UNVERIFIED":
        unverified_limits.append("未执行独立 ASR 语义核验或人工听审，波形相关度不证明语音含义、自然度或口播与画面数字时序一致。")
    if vlm_cov == "UNVERIFIED":
        unverified_limits.append("未启用或未成功执行独立多模态模型抽帧评审。")
    if xray_status == "UNVERIFIED":
        unverified_limits.append("缺少 work/layout_audit.json，未验证 DOM 布局与多时间点 X-Ray 碰撞。")
    if ref_align_status == "UNVERIFIED":
        unverified_limits.append("缺少参考旁白或 SRT，未验证音轨逐句波形来源一致性。")
    if asset_status == "UNVERIFIED":
        unverified_limits.append("缺少 project_manifest.json，未验证源素材 SHA-256 与锁定基线。")

    coverage = {
        "decode": "PASS" if decode_ok else "FAIL",
        "frames_fps": MOTION_SAMPLE_FPS if motion_samples > 0 else 0,
        "contact_sheet_fps": 1 if contact_sheets else 0,
        "audio_energy": audio_energy_status,
        "audio_reference": ref_align_status,
        "subtitles_exact_match": sub_exact,
        "xray_layout": xray_status,
        "asset_manifest": asset_status,
        "factual_grounding": fg_status,
        "screen_number_ocr": ocr_status,
        "speech_semantics": sem_cov,
        "vlm_review": vlm_cov,
        "vlm_isolated": vlm_isolated,
        "vlm_backend": vlm_backend,
        "human_review": active_human_review["decision"] if active_human_review else "UNVERIFIED",
        "unverified_limits": unverified_limits,
    }

    eval_duration_s = round(time.monotonic() - t_eval_start, 3)

    report: Dict[str, Any] = {
        "schema_version": EVAL_SCHEMA_VERSION,
        "evaluated_at": _utc_now_iso(),
        "source_revision": _git_short_head(pdir or mp4.parent),
        "project_slug": slug,
        "mp4_path": str(mp4),
        "artifact_sha256": artifact_sha256,
        "artifact_signature": artifact_signature,
        "deliverable_status": deliverable_status,
        "technical_gate": technical_gate,
        "has_blocking_failure": has_blocking_failure,
        "blocking_issue_ids": blocking_issue_ids,
        "report_freshness": "current" if decode_ok else "missing",
        "coverage": coverage,
        "checks": checks,
        "dimensions": dimensions,
        "issues": issues,
        "evidence_files": {
            "evidence_dir": _rel_or_str(eff_evidence_dir, base_dir) if eff_evidence_dir is not None else "",
            "contact_sheets": contact_sheets,
            "issue_frames": issue_frames,
        },
        "human_review": active_human_review,
        "metrics": {
            "duration_s": duration_s,
            "video_ms": video_ms,
            "audio_ms": audio_ms,
            "resolution": [width, height],
            "fps": actual_fps,
            "audio_stream": has_audio,
            "audio_codec": audio_codec,
            "audio_rms_dbfs": audio_rms_dbfs,
            "audio_peak_dbfs": audio_peak_dbfs,
            "reference_pass": ref_pass_count,
            "reference_total": ref_total_count,
            "reference_min_corr": ref_min_corr,
            "motion_sample_fps": MOTION_SAMPLE_FPS,
            "motion_samples": motion_samples,
            "median_frame_pixel_delta": median_delta,
            "low_motion_total_s": low_motion_total_s,
            "low_motion_candidates_s": low_motion_candidates,
            "project_type": project_type,
            "skill_id": skill_id,
            "eval_duration_s": eval_duration_s,
        },
    }
    return report


def evaluate_mp4_standalone(
    mp4_path: Path,
    *,
    config: Optional[FactoryConfig] = None,
    use_vlm: bool = False,
    enable_asr: bool = False,
    enable_ocr: bool = True,
    low_motion_issue_min_s: Optional[float] = None,
    srt_path: Optional[Path] = None,
    expected_srt_path: Optional[Path] = None,
    reference_audio_path: Optional[Path] = None,
    expect_audio: bool = True,
    evidence_dir: Optional[Path] = None,
    case_id: str = "",
    timeline_scenes: Optional[List[Dict[str, Any]]] = None,
    target_duration_sec: Optional[int] = None,
    expected_aspect: str = "",
    expected_fps: Optional[int] = None,
) -> Dict[str, Any]:
    """Evaluate any standalone MP4 deliverable without trusting any generator flags."""
    return _evaluate_core(
        Path(mp4_path),
        project_dir=None,
        config=config,
        use_vlm=use_vlm,
        enable_asr=enable_asr,
        enable_ocr=enable_ocr,
        low_motion_issue_min_s=low_motion_issue_min_s,
        srt_path=Path(srt_path) if srt_path is not None else None,
        expected_srt_path=Path(expected_srt_path) if expected_srt_path is not None else None,
        reference_audio_path=Path(reference_audio_path) if reference_audio_path is not None else None,
        expect_audio=expect_audio,
        evidence_dir=Path(evidence_dir) if evidence_dir is not None else None,
        case_id=case_id,
        timeline_scenes=timeline_scenes,
        expected_timeline_ms=None,
        target_duration_sec=target_duration_sec,
        expected_aspect=expected_aspect,
        expected_fps=expected_fps,
        script_obj=None,
        manifest_doc=None,
        layout_audit_path=None,
        existing_human_review=None,
    )


def evaluate_project(
    project_dir: Path,
    *,
    config: Optional[FactoryConfig] = None,
    use_vlm: bool = False,
    enable_asr: bool = False,
    enable_ocr: bool = True,
    low_motion_issue_min_s: Optional[float] = None,
    changed_time_ranges: Optional[List[Tuple[float, float]]] = None,
    reference_audio_path: Optional[Path] = None,
    expect_audio: bool = True,
    write_report: bool = True,
) -> Dict[str, Any]:
    """Run independent post-render evaluation on a video-recording-factory project directory."""
    pdir = Path(project_dir).resolve()
    slug = pdir.name
    output_dir = pdir / "output"
    mp4_path = output_dir / f"{slug}.mp4"
    srt_path = output_dir / f"{slug}.srt"

    eff_ref_audio = (
        Path(reference_audio_path)
        if reference_audio_path is not None
        else (pdir / "work" / "master_raw.wav")
    )
    if not eff_ref_audio.is_file():
        eff_ref_audio = None

    script_obj: Optional[VideoScript] = None
    script_path = pdir / "script.yaml"
    if script_path.is_file():
        try:
            script_obj = load_script(script_path)
        except Exception:
            script_obj = None

    tl_scenes: List[Dict[str, Any]] = []
    expected_timeline_ms: Optional[int] = None
    tl_raw = _read_json_dict(pdir / "work" / "timeline.json")
    if tl_raw is not None:
        try:
            tl_obj = TimelineManifest.model_validate(tl_raw)
            expected_timeline_ms = tl_obj.total_duration_ms
            tl_scenes = [sc.model_dump() for sc in tl_obj.scenes]
        except Exception:
            raw_scenes = tl_raw.get("scenes")
            if isinstance(raw_scenes, list):
                tl_scenes = [sc for sc in raw_scenes if isinstance(sc, dict)]
            if isinstance(tl_raw.get("total_duration_ms"), (int, float)):
                expected_timeline_ms = int(tl_raw["total_duration_ms"])

    manifest_doc = load_project_manifest(pdir)
    layout_audit_path = pdir / "work" / "layout_audit.json"

    # Load previous human_review so identical-MP4 re-evals preserve valid sign-off,
    # while changed MP4s cleanly reset human_review.
    prev_report = _read_json_dict(output_dir / "eval_report.json")
    prev_human_review = (
        prev_report.get("human_review")
        if isinstance(prev_report, dict) and isinstance(prev_report.get("human_review"), dict)
        else None
    )

    report = _evaluate_core(
        mp4_path,
        project_dir=pdir,
        config=config,
        use_vlm=use_vlm,
        enable_asr=enable_asr,
        enable_ocr=enable_ocr,
        low_motion_issue_min_s=low_motion_issue_min_s,
        changed_time_ranges=changed_time_ranges,
        srt_path=srt_path if srt_path.is_file() else None,
        expected_srt_path=None,
        reference_audio_path=eff_ref_audio,
        expect_audio=expect_audio,
        evidence_dir=output_dir / "eval_evidence",
        case_id=slug,
        timeline_scenes=tl_scenes,
        expected_timeline_ms=expected_timeline_ms,
        target_duration_sec=None,
        expected_aspect="",
        expected_fps=None,
        script_obj=script_obj,
        manifest_doc=manifest_doc,
        layout_audit_path=layout_audit_path if layout_audit_path.is_file() else None,
        existing_human_review=prev_human_review,
    )

    if write_report:
        _atomic_write_json(output_dir / "eval_report.json", report)
    return report


def load_eval_report(project_dir: Path) -> Optional[Dict[str, Any]]:
    """Load `output/eval_report.json` and annotate `report_freshness` ('current'|'stale'|'missing')."""
    pdir = Path(project_dir).resolve()
    report_path = pdir / "output" / "eval_report.json"
    report = _read_json_dict(report_path)
    if report is None:
        return None

    mp4_path = pdir / "output" / f"{pdir.name}.mp4"
    current_sig = delivery_file_signature(mp4_path)
    recorded_sig = report.get("artifact_signature")
    recorded_sha = str(report.get("artifact_sha256") or "")

    if current_sig is None:
        freshness = "missing"
    elif isinstance(recorded_sig, list) and list(current_sig) == recorded_sig and recorded_sha:
        freshness = "current"
    elif recorded_sha:
        try:
            freshness = "current" if _sha256_file(mp4_path) == recorded_sha else "stale"
        except OSError:
            freshness = "missing"
    else:
        freshness = "stale"

    report["report_freshness"] = freshness

    # If the MP4 changed or disappeared, prior human sign-off for the old artifact is no longer valid.
    if freshness != "current":
        if report.get("human_review") is not None:
            report["previous_human_review"] = report["human_review"]
            report["human_review"] = None
            report["human_review_stale"] = True
        if report.get("deliverable_status") == "ACCEPTED":
            report["deliverable_status"] = "REVIEW_REQUIRED"
        cov = report.get("coverage")
        if isinstance(cov, dict) and cov.get("human_review") == "ACCEPTED":
            cov["human_review"] = "UNVERIFIED"

    return report


def record_human_review(
    project_dir: Path,
    *,
    decision: str,
    reviewer: str = "human",
    notes: str = "",
    rework_minutes: Optional[float] = None,
    force_override_blocker: bool = False,
) -> Dict[str, Any]:
    """Record human deliverable sign-off; blocks ACCEPTED while P0 blockers are open unless overridden."""
    dec = str(decision or "").strip().upper()
    if dec not in ("ACCEPTED", "REJECTED", "REVIEW_REQUIRED"):
        raise ValueError(f"无效的人工验收结论 '{decision}'，仅支持 ACCEPTED | REJECTED | REVIEW_REQUIRED")

    pdir = Path(project_dir).resolve()
    report_path = pdir / "output" / "eval_report.json"
    report = load_eval_report(pdir)
    if report is None:
        raise FileNotFoundError(f"尚未生成独立评审报告: {report_path}")

    if report.get("report_freshness") != "current":
        raise ValueError(
            f"当前成品 MP4 状态为 {report.get('report_freshness')}（已变更或缺失），请重新运行独立评审后再提交人工验收"
        )

    if dec == "ACCEPTED" and report.get("has_blocking_failure") and not force_override_blocker:
        blockers = ", ".join(report.get("blocking_issue_ids") or []) or "存在未解决的 P0 阻断项"
        raise EvalBlockerError(
            f"存在未解决的 P0 阻断失败（{blockers}），不可直接标记为 ACCEPTED；"
            "请先修复并复验，或在明确承担风险时设置 force_override_blocker=True"
        )

    review_record: Dict[str, Any] = {
        "decision": dec,
        "reviewer": str(reviewer or "human").strip() or "human",
        "notes": str(notes or "").strip(),
        "rework_minutes": round(float(rework_minutes), 2) if rework_minutes is not None else None,
        "force_override_blocker": bool(force_override_blocker),
        "reviewed_at": _utc_now_iso(),
        "artifact_sha256": str(report.get("artifact_sha256") or ""),
    }

    report["human_review"] = review_record
    report["deliverable_status"] = dec
    report.pop("human_review_stale", None)
    report.pop("previous_human_review", None)

    cov = report.get("coverage")
    if isinstance(cov, dict):
        cov["human_review"] = dec
        if dec == "ACCEPTED":
            cov["speech_semantics"] = "HUMAN_REVIEWED"

    # Update speech_semantics_review check if human accepted
    if dec == "ACCEPTED":
        for chk in report.get("checks") or []:
            if isinstance(chk, dict) and chk.get("id") == "speech_semantics_review":
                chk["status"] = "PASS"
                chk["evidence"] = f"已由人工复核确认（reviewer={review_record['reviewer']}）"
                metrics = chk.get("metrics")
                if isinstance(metrics, dict):
                    metrics["human_listen_verified"] = True

    _atomic_write_json(report_path, report)
    return report
