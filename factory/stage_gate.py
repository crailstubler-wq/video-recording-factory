from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from factory.schema import load_script

STAGE_DEFINITIONS: Tuple[Tuple[str, int, str], ...] = (
    ("ingest", 1, "1. 导入素材"),
    ("script", 2, "2. 讲稿与重点"),
    ("voice", 3, "3. 配音与试听"),
    ("build", 4, "4. 录制与交付"),
)
STAGE_ORDER: Tuple[str, ...] = tuple(item[0] for item in STAGE_DEFINITIONS)
STAGE_LABELS: Dict[str, str] = {sid: label for sid, _, label in STAGE_DEFINITIONS}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _state_file(project_dir: Path) -> Path:
    return Path(project_dir) / "work" / "stage_state.json"


def _load_saved_state(project_dir: Path) -> Optional[Dict[str, Any]]:
    path = _state_file(project_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _save_state(project_dir: Path, state: Dict[str, Any]) -> None:
    work_dir = Path(project_dir) / "work"
    work_dir.mkdir(parents=True, exist_ok=True)
    dst = work_dir / "stage_state.json"
    fd, tmp = tempfile.mkstemp(prefix=".stage_state.", suffix=".tmp", dir=work_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _sha256_json(payload: Any) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _inspect_script(project_dir: Path) -> Tuple[bool, bool, str, str]:
    """Return (exists, valid, script_hash, voice_hash)."""
    script_path = Path(project_dir) / "script.yaml"
    if not script_path.is_file():
        return False, False, "", ""

    try:
        script_obj = load_script(script_path)
        data = script_obj.model_dump()
    except Exception:
        try:
            return True, False, hashlib.sha256(script_path.read_bytes()).hexdigest(), ""
        except OSError:
            return False, False, "", ""

    script_hash, voice_hash = script_hashes(data)
    return True, True, script_hash, voice_hash


def script_hashes(data: Dict[str, Any]) -> Tuple[str, str]:
    meta = dict(data.get("meta") or {})
    tts_cfg = dict(meta.pop("tts", {}) or {})
    script_payload = {
        "meta": meta,
        "scenes": data.get("scenes") or [],
    }
    voice_payload = {
        "profile": str(tts_cfg.get("profile") or ""),
        "provider": str(tts_cfg.get("provider") or ""),
        "voice": str(tts_cfg.get("voice") or ""),
        "resource_id": str(tts_cfg.get("resource_id") or ""),
        "speed": float(tts_cfg.get("speed") if tts_cfg.get("speed") is not None else 1.0),
    }
    return _sha256_json(script_payload), _sha256_json(voice_payload)


def read_delivery_json(path: Path) -> Dict[str, Any]:
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
        return report if isinstance(report, dict) else {}
    except (OSError, ValueError):
        return {}


def delivery_file_signature(path: Path) -> Tuple[int, int] | None:
    """Return (mtime in nanoseconds, size) without reading the artifact."""
    try:
        info = path.stat()
        if stat.S_ISREG(info.st_mode):
            return info.st_mtime_ns, info.st_size
    except OSError:
        pass
    return None


def delivery_source_snapshot(project_dir: Path) -> Tuple[str, int]:
    """Fingerprint local inputs and slide assets using file metadata."""
    files = {}
    latest_ns = 0
    for root in (
        project_dir / "inputs",
        project_dir / "work" / "ppt_slides",
        project_dir / "work" / "slide_videos",
    ):
        for directory, dirs, names in os.walk(root):
            dirs[:] = [name for name in dirs if not name.startswith(".")]
            base = Path(directory)
            try:
                latest_ns = max(latest_ns, base.stat().st_mtime_ns)
            except OSError:
                continue
            for name in names:
                if name.startswith("."):
                    continue
                path = base / name
                signature = delivery_file_signature(path)
                if signature is not None:
                    files[path.relative_to(project_dir).as_posix()] = signature
                    latest_ns = max(latest_ns, signature[0])
    return _sha256_json(files), latest_ns


def video_artifact_paths(project_dir: Path) -> Dict[str, Path]:
    output = project_dir / "output"
    slug = project_dir.name
    return {
        "video": output / f"{slug}.mp4",
        "clean_video": output / f"{slug}.clean.mp4",
        "subtitle": output / f"{slug}.srt",
    }


def qa_result_status(report: Dict[str, Any]) -> str:
    if report.get("passed") is False:
        return "failed"
    if report.get("passed") is not True:
        return "unknown"
    checks = report.get("checks")
    if isinstance(checks, dict) and any(
        isinstance(check, dict)
        and (
            check.get("warnings")
            or check.get("caption_warnings")
            or str(check.get("status") or "").endswith("_warning")
        )
        for check in checks.values()
    ):
        return "warning"
    return "passed"


def _inspect_passed_video(
    pdir: Path,
    *,
    expected_script_hash: str,
    expected_voice_hash: str,
    source_snapshot: Tuple[str, int],
    build_invalidated_at: float,
) -> Dict[str, Any]:
    artifact_paths = video_artifact_paths(pdir)
    actual = {key: delivery_file_signature(path) for key, path in artifact_paths.items()}
    qa_path = pdir / "output" / "qa_report.json"
    qa_sig = delivery_file_signature(qa_path)
    qa = read_delivery_json(qa_path) if qa_sig else {}
    script_hash = str(qa.get("script_hash") or "")
    voice_hash = str(qa.get("voice_hash") or "")
    has_hashes = bool(script_hash or voice_hash)
    hash_match = bool(script_hash and voice_hash and (
        script_hash, voice_hash
    ) == (expected_script_hash, expected_voice_hash))
    changed = bool(
        (script_hash and script_hash != expected_script_hash)
        or (voice_hash and voice_hash != expected_voice_hash)
    )
    delivery = qa.get("delivery")
    recorded = None
    if isinstance(delivery, dict) and isinstance(delivery.get("artifacts"), dict):
        recorded = delivery["artifacts"]
        changed = changed or bool(delivery.get("inputs_changed")) or (
            delivery.get("sources") != source_snapshot[0]
        )
    statuses = {}
    for key, sig in actual.items():
        if sig is None:
            status = "missing"
        elif changed or sig[0] <= int(build_invalidated_at * 1_000_000_000):
            status = "stale"
        elif recorded is not None:
            status = "current" if list(sig) == recorded.get(key) and hash_match else "stale"
        elif qa_sig and (
            sig[0] > qa_sig[0] or (hash_match and source_snapshot[1] > sig[0])
        ):
            status = "stale"
        elif hash_match and qa_sig:
            status = "current"
        else:
            status = "unknown"
        statuses[f"{key}_status"] = status

    checked_keys = actual if recorded is None else recorded.keys() & actual.keys()
    report_stale = changed or any(
        statuses[f"{key}_status"] in ("stale", "missing")
        for key in checked_keys if recorded is not None or actual[key] is not None
    )
    if not qa_sig:
        qa_status = "missing"
    elif report_stale:
        qa_status = "stale"
    elif statuses["video_status"] == "current":
        qa_status = qa_result_status(qa)
    else:
        qa_status = "unknown"
    raw_passed = qa.get("passed")
    statuses["qa_status"] = qa_status
    statuses["qa_passed"] = raw_passed if isinstance(raw_passed, bool) and qa_status != "stale" else None
    return {
        "passed": raw_passed is True and actual["video"] is not None and not report_stale,
        "reported_passed": raw_passed is True and actual["video"] is not None,
        "has_hashes": has_hashes,
        "hash_match": hash_match,
        "statuses": statuses,
    }


def inspect_cards_delivery(pdir: Path, script_hash: str, source_hash: str) -> Dict[str, Any]:
    signature = delivery_file_signature(pdir / "output" / "cards_pack.zip")
    if signature is None:
        return {"cards_status": "missing"}
    record = read_delivery_json(pdir / "work" / "cards_delivery.json")
    if not record:
        return {"cards_status": "unknown"}
    current = (
        record.get("zip_signature") == list(signature)
        and record.get("script_hash") == script_hash
        and record.get("sources") == source_hash
    )
    return {
        "cards_status": "current" if current else "stale",
        "cards_aspect": record.get("aspect") if record.get("zip_signature") == list(signature) else None,
    }


def compute_stage_state(project_dir: Path | str) -> Dict[str, Any]:
    pdir = Path(project_dir)
    saved = _load_saved_state(pdir)
    saved_stages: Dict[str, Dict[str, Any]] = (
        dict(saved.get("stages") or {}) if isinstance(saved, dict) else {}
    )
    explicit_reset = bool(saved.get("explicit_reset")) if isinstance(saved, dict) else False
    build_invalidated_at = float(saved.get("build_invalidated_at") or 0.0) if isinstance(saved, dict) else 0.0

    script_exists, script_valid, script_hash, voice_hash = _inspect_script(pdir)
    source_snapshot = delivery_source_snapshot(pdir)
    video_info = _inspect_passed_video(
        pdir,
        expected_script_hash=script_hash,
        expected_voice_hash=voice_hash,
        source_snapshot=source_snapshot,
        build_invalidated_at=build_invalidated_at,
    )
    fresh_matched_video = video_info["passed"] and video_info["hash_match"]

    # Legacy project support: existing MP4 + QA passed with no tracked stage state yet
    # automatically counts all 4 stages as completed when QA report is hashless (pre-M1.1)
    # or matches current script/voice hashes. Stale mismatched videos never auto-complete.
    has_tracked_confirmations = any(
        isinstance(saved_stages.get(sid), dict) and bool(saved_stages[sid].get("hash") or saved_stages[sid].get("confirmed"))
        for sid in ("script", "voice", "build")
    )
    legacy_completed = bool(
        script_exists
        and video_info["passed"]
        and (not video_info["has_hashes"] or video_info["hash_match"])
        and not explicit_reset
        and not has_tracked_confirmations
    )

    # 1. ingest
    ingest_saved = saved_stages.get("ingest") if isinstance(saved_stages.get("ingest"), dict) else {}
    if script_exists:
        ingest_item = {
            "id": "ingest",
            "order": 1,
            "label": STAGE_LABELS["ingest"],
            "status": "completed",
            "unlocked": True,
            "completed": True,
            "stale": False,
            "reason": "已存在分镜脚本 script.yaml",
            "confirmed_at": ingest_saved.get("confirmed_at"),
            "current_hash": script_hash,
            "confirmed_hash": ingest_saved.get("hash") or script_hash,
        }
    else:
        ingest_item = {
            "id": "ingest",
            "order": 1,
            "label": STAGE_LABELS["ingest"],
            "status": "pending",
            "unlocked": True,
            "completed": False,
            "stale": False,
            "reason": "请先导入素材或生成分镜脚本",
            "confirmed_at": None,
            "current_hash": "",
            "confirmed_hash": "",
        }

    # 2. script
    script_saved = saved_stages.get("script") if isinstance(saved_stages.get("script"), dict) else {}
    script_confirmed_hash = str(script_saved.get("hash") or "")
    if not ingest_item["completed"]:
        script_item = {
            "id": "script",
            "order": 2,
            "label": STAGE_LABELS["script"],
            "status": "locked",
            "unlocked": False,
            "completed": False,
            "stale": False,
            "reason": "请先完成「1. 导入素材」",
            "confirmed_at": None,
            "current_hash": "",
            "confirmed_hash": script_confirmed_hash,
        }
    elif legacy_completed:
        script_item = {
            "id": "script",
            "order": 2,
            "label": STAGE_LABELS["script"],
            "status": "completed",
            "unlocked": True,
            "completed": True,
            "stale": False,
            "reason": "已有通过质检的成品视频，自动视为已完成",
            "confirmed_at": script_saved.get("confirmed_at"),
            "current_hash": script_hash,
            "confirmed_hash": script_hash,
        }
    elif script_saved.get("confirmed") and script_confirmed_hash and script_confirmed_hash == script_hash:
        script_item = {
            "id": "script",
            "order": 2,
            "label": STAGE_LABELS["script"],
            "status": "completed",
            "unlocked": True,
            "completed": True,
            "stale": False,
            "reason": "讲稿与分镜已确认",
            "confirmed_at": script_saved.get("confirmed_at"),
            "current_hash": script_hash,
            "confirmed_hash": script_confirmed_hash,
        }
    else:
        script_stale = bool(script_saved.get("confirmed") and script_confirmed_hash and script_confirmed_hash != script_hash)
        reason = (
            "检测到讲稿或分镜已修改，请重新确认后再进入配音与录制"
            if script_stale
            else ("分镜脚本校验未通过，请修复后确认" if not script_valid else "请检查台词与分镜重点后点击确认")
        )
        script_item = {
            "id": "script",
            "order": 2,
            "label": STAGE_LABELS["script"],
            "status": "needs_confirm",
            "unlocked": True,
            "completed": False,
            "stale": script_stale,
            "reason": reason,
            "confirmed_at": script_saved.get("confirmed_at") if not script_stale else None,
            "current_hash": script_hash,
            "confirmed_hash": script_confirmed_hash,
        }

    # 3. voice
    voice_saved = saved_stages.get("voice") if isinstance(saved_stages.get("voice"), dict) else {}
    voice_confirmed_hash = str(voice_saved.get("hash") or "")
    if not script_item["completed"]:
        voice_item = {
            "id": "voice",
            "order": 3,
            "label": STAGE_LABELS["voice"],
            "status": "locked",
            "unlocked": False,
            "completed": False,
            "stale": False,
            "reason": "请先确认「2. 讲稿与重点」",
            "confirmed_at": None,
            "current_hash": voice_hash,
            "confirmed_hash": voice_confirmed_hash,
        }
    elif legacy_completed:
        voice_item = {
            "id": "voice",
            "order": 3,
            "label": STAGE_LABELS["voice"],
            "status": "completed",
            "unlocked": True,
            "completed": True,
            "stale": False,
            "reason": "已有通过质检的成品视频，自动视为已完成",
            "confirmed_at": voice_saved.get("confirmed_at"),
            "current_hash": voice_hash,
            "confirmed_hash": voice_hash,
        }
    elif voice_saved.get("confirmed") and voice_confirmed_hash and voice_confirmed_hash == voice_hash:
        voice_item = {
            "id": "voice",
            "order": 3,
            "label": STAGE_LABELS["voice"],
            "status": "completed",
            "unlocked": True,
            "completed": True,
            "stale": False,
            "reason": "配音参数与试听已确认",
            "confirmed_at": voice_saved.get("confirmed_at"),
            "current_hash": voice_hash,
            "confirmed_hash": voice_confirmed_hash,
        }
    else:
        voice_stale = bool(voice_saved.get("confirmed") and voice_confirmed_hash and voice_confirmed_hash != voice_hash)
        reason = (
            "检测到音色或语速配置已修改，请试听并重新确认"
            if voice_stale
            else "请选择配音方案、试听效果后点击确认"
        )
        voice_item = {
            "id": "voice",
            "order": 3,
            "label": STAGE_LABELS["voice"],
            "status": "needs_confirm",
            "unlocked": True,
            "completed": False,
            "stale": voice_stale,
            "reason": reason,
            "confirmed_at": voice_saved.get("confirmed_at") if not voice_stale else None,
            "current_hash": voice_hash,
            "confirmed_hash": voice_confirmed_hash,
        }

    # 4. build
    build_saved = saved_stages.get("build") if isinstance(saved_stages.get("build"), dict) else {}
    if not voice_item["completed"]:
        build_item = {
            "id": "build",
            "order": 4,
            "label": STAGE_LABELS["build"],
            "status": "locked",
            "unlocked": False,
            "completed": False,
            "stale": False,
            "reason": "请先确认「3. 配音与试听」",
            "confirmed_at": None,
            "current_hash": "",
            "confirmed_hash": "",
        }
    elif legacy_completed:
        build_item = {
            "id": "build",
            "order": 4,
            "label": STAGE_LABELS["build"],
            "status": "completed",
            "unlocked": True,
            "completed": True,
            "stale": False,
            "reason": "已有通过质检的成品视频，可直接查看或重新录制",
            "confirmed_at": build_saved.get("confirmed_at"),
            "current_hash": f"{script_hash}:{voice_hash}",
            "confirmed_hash": f"{script_hash}:{voice_hash}",
        }
    else:
        combo_hash = f"{script_hash}:{voice_hash}"
        # Actual build completion strictly requires a fresh passing video matching current hashes.
        build_done = bool(fresh_matched_video)
        if build_done:
            build_reason = "成品视频已录制并通过质检"
        elif video_info["reported_passed"]:
            build_reason = "现有成品视频已过期或与当前讲稿/配音不匹配，请重新录制"
        else:
            build_reason = "所有前置阶段已确认，可以开始录制"
        build_item = {
            "id": "build",
            "order": 4,
            "label": STAGE_LABELS["build"],
            "status": "completed" if build_done else "ready",
            "unlocked": True,
            "completed": build_done,
            "stale": bool(video_info["reported_passed"] and not build_done),
            "reason": build_reason,
            "confirmed_at": build_saved.get("confirmed_at") if build_done else None,
            "current_hash": combo_hash,
            "confirmed_hash": str(build_saved.get("hash") or "") if build_done else "",
        }

    stages: List[Dict[str, Any]] = [ingest_item, script_item, voice_item, build_item]
    stage_map = {item["id"]: item for item in stages}

    current_stage = "build"
    for item in stages:
        if not item["completed"]:
            current_stage = item["id"]
            break

    return {
        "slug": pdir.name,
        "current_stage": current_stage,
        "can_build": bool(build_item["unlocked"]),
        "all_completed": all(item["completed"] for item in stages),
        "legacy_completed": legacy_completed,
        "stages": stages,
        "stage_map": stage_map,
        "delivery": {
            **video_info["statuses"],
            **inspect_cards_delivery(pdir, script_hash, source_snapshot[0]),
        },
    }


def confirm_stage(project_dir: Path | str, stage_id: str) -> Dict[str, Any]:
    sid = str(stage_id or "").strip()
    if sid not in STAGE_ORDER:
        raise ValueError(f"无效的阶段标识 '{stage_id}'，可选: {', '.join(STAGE_ORDER)}")

    pdir = Path(project_dir)
    script_exists, script_valid, script_hash, voice_hash = _inspect_script(pdir)
    current = compute_stage_state(pdir)

    saved = _load_saved_state(pdir) or {"version": 1, "stages": {}}
    stages = dict(saved.get("stages") or {})
    now_iso = _utc_now_iso()

    if sid == "ingest":
        if not script_exists:
            raise ValueError("尚未生成 script.yaml，无法确认「1. 导入素材」阶段")
        stages["ingest"] = {"confirmed": True, "hash": script_hash, "confirmed_at": now_iso}
    elif sid == "script":
        if not script_exists:
            raise ValueError("尚未生成 script.yaml，请先完成「1. 导入素材」阶段")
        if not script_valid:
            raise ValueError("当前 script.yaml 校验未通过，请修复后再确认「2. 讲稿与重点」阶段")
        prev_hash = str((stages.get("script") or {}).get("hash") or "")
        stages["ingest"] = stages.get("ingest") or {"confirmed": True, "hash": script_hash, "confirmed_at": now_iso}
        stages["script"] = {"confirmed": True, "hash": script_hash, "confirmed_at": now_iso}
        if prev_hash and prev_hash != script_hash:
            stages.pop("voice", None)
            stages.pop("build", None)
            saved["build_invalidated_at"] = time.time()
    elif sid == "voice":
        if not current["stage_map"]["script"]["completed"]:
            raise ValueError("请先确认「2. 讲稿与重点」阶段后再确认配音")
        prev_vhash = str((stages.get("voice") or {}).get("hash") or "")
        if not (stages.get("script") or {}).get("confirmed"):
            stages["script"] = {"confirmed": True, "hash": script_hash, "confirmed_at": now_iso}
        stages["voice"] = {"confirmed": True, "hash": voice_hash, "confirmed_at": now_iso}
        if prev_vhash and prev_vhash != voice_hash:
            stages.pop("build", None)
            saved["build_invalidated_at"] = time.time()
    elif sid == "build":
        if not current["stage_map"]["voice"]["completed"]:
            raise ValueError("请先确认「3. 配音与试听」阶段后再进入录制交付")
        if current["delivery"]["qa_status"] not in ("passed", "warning"):
            raise ValueError("尚未检测到与当前讲稿和配音匹配的通过质检成品视频，请先完成录制")
        if not (stages.get("script") or {}).get("confirmed"):
            stages["script"] = {"confirmed": True, "hash": script_hash, "confirmed_at": now_iso}
        if not (stages.get("voice") or {}).get("confirmed"):
            stages["voice"] = {"confirmed": True, "hash": voice_hash, "confirmed_at": now_iso}
        stages["build"] = {
            "confirmed": True,
            "hash": f"{script_hash}:{voice_hash}",
            "confirmed_at": now_iso,
        }

    saved["version"] = 1
    saved["stages"] = stages
    saved["updated_at"] = now_iso
    if sid == "build":
        saved["explicit_reset"] = False
        saved["build_invalidated_at"] = 0.0
    _save_state(pdir, saved)
    return compute_stage_state(pdir)


def reset_downstream(project_dir: Path | str, from_stage: str) -> Dict[str, Any]:
    sid = str(from_stage or "").strip()
    if sid not in STAGE_ORDER:
        raise ValueError(f"无效的阶段标识 '{from_stage}'，可选: {', '.join(STAGE_ORDER)}")

    pdir = Path(project_dir)
    saved = _load_saved_state(pdir) or {"version": 1, "stages": {}}
    stages = dict(saved.get("stages") or {})

    start_idx = STAGE_ORDER.index(sid)
    for target_sid in STAGE_ORDER[start_idx:]:
        stages.pop(target_sid, None)

    saved["version"] = 1
    saved["stages"] = stages
    saved["explicit_reset"] = True
    saved["build_invalidated_at"] = time.time()
    saved["updated_at"] = _utc_now_iso()
    _save_state(pdir, saved)
    return compute_stage_state(pdir)
