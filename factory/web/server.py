from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
import shutil
import tempfile
import time
import warnings
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import yaml
from flask import Flask, Response, jsonify, request, send_file, send_from_directory
from pydantic import ValidationError

from factory.ai_director import (
    PreparedDirectorScript,
    prepare_ai_script_from_inputs,
    publish_ai_script,
    script_write_lock,
)
from factory.ai_polish import (
    POLISH_STYLES,
    detect_polish_backend,
    polish_scene,
    polish_script,
    restore_polish_backup,
)
from factory.config import FactoryConfig, VoiceRegistry, parse_dotenv
from factory.draft_gen import generate_draft_from_inputs
from factory.ingest import DOC_EXTS, IMG_EXTS, ingest_project_inputs
from factory.ppt_ingest import CHROME_MAC_PATH, ingest_ppt_preserve
from factory.ppt_narrator import VALID_NOTES_POLICIES, generate_ppt_course_narration, load_ppt_structure
from factory.preview import render_script_preview
from factory.project_manifest import (
    clear_narration_lock,
    inspect_project_manifest,
    load_project_manifest,
    narration_lines_changed,
    rebaseline_project_manifest,
    refresh_project_manifest,
    verify_manifest_integrity,
)
from factory.schema import VideoScript, load_script, save_script
from factory.skill_registry import (
    DEFAULT_ROOT_DIR,
    delete_skill,
    get_skill,
    install_skill_from_files,
    install_skill_from_zip,
    list_skills,
    recommend_skill,
    save_skill,
)
from factory.stage_gate import (
    compute_stage_state,
    confirm_stage,
    delivery_source_snapshot,
    read_delivery_json,
    reset_downstream,
    video_artifact_paths,
)
from factory.tts.kokoro import is_kokoro_ready
from factory.tts.qwen import (
    DEFAULT_QWEN_TTS_MODEL,
    DEFAULT_QWEN_TTS_VOICE,
    QWEN_TTS_PRESET_VOICES,
    resolve_dashscope_api_key,
    test_qwen_tts_key,
)
from factory.tts.volc_clone import clone_personal_voice
from factory.web.jobs import BuildJob, BuildJobManager

SAFE_SLUG_RE = re.compile(r"^[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff_-]{0,63}$")
LAUNCH_THEMES = {"auto", "editorial-motion", "editorial-paper", "blueprint-tech", "tech-dark", "biz-light", "warm-paper"}
LAUNCH_ASPECTS = {"16:9", "9:16", "3:4"}
LAUNCH_TIERS = {"custom", "express", "preview"}
LAUNCH_BGMS = {"none", "warm-piano", "tech-pulse", "minimal-doc"}
LAUNCH_FPS_OPTIONS = {30, 60}
LAUNCH_CONFIG_KEYS = {
    "theme",
    "aspect_ratio",
    "fps",
    "target_duration_sec",
    "production_tier",
    "focus_brief",
    "bgm",
    "bgm_volume",
    "sfx",
}
PROJECT_TYPE_DEFAULT_SKILL: Dict[str, str] = {
    "ppt": "ppt-lecture",
    "markdown": "knowledge-explainer",
    "document": "knowledge-explainer",
}
MARKDOWN_SAVE_EXTS = {".md", ".txt"}
DEFAULT_VOICE_SAMPLE_TEXT = "大家好，欢迎使用视频录制工厂，这是一段音色效果试听。"
PPT_EXTS = {".pptx", ".pdf"}
AUDIO_EXTS = {".wav", ".mp3", ".m4a"}
VIDEO_EXTS = {".mp4", ".mov", ".webm", ".m4v"}
UPLOAD_DOC_IMG_EXTS = DOC_EXTS | IMG_EXTS | {".pptx", ".html", ".htm"}
ALLOWED_FILE_PREFIXES = (
    "inputs/",
    "work/ppt_slides/",
    "work/ppt_assets/",
    "work/slide_videos/",
    "work/preview_audio/",
    "output/",
)

ENV_SECRET_KEYS = {
    "VOLC_API_KEY",
    "VOLC_ACCESS_KEY",
    "LLM_API_KEY",
    "DASHSCOPE_API_KEY",
    "EVAL_VLM_API_KEY",
    "EVAL_ASR_API_KEY",
}
ENV_MANAGED_KEYS = [
    "EDGE_DEFAULT_VOICE",
    "VOLC_API_KEY",
    "VOLC_APP_ID",
    "VOLC_ACCESS_KEY",
    "VOLC_RESOURCE_ID",
    "VOLC_DEFAULT_SPEAKER",
    "VOLC_CLONE_RESOURCE_ID",
    "VOLC_CLONE_SPEAKER_ID",
    "DASHSCOPE_API_KEY",
    "QWEN_TTS_MODEL",
    "QWEN_TTS_VOICE",
    "QWEN_TTS_INSTRUCTION",
    "LLM_MODE",
    "LLM_API_KEY",
    "LLM_BASE_URL",
    "LLM_MODEL",
    "EVAL_VLM_MODE",
    "EVAL_VLM_API_KEY",
    "EVAL_VLM_BASE_URL",
    "EVAL_VLM_MODEL",
    "EVAL_ASR_MODE",
    "EVAL_ASR_API_KEY",
    "EVAL_ASR_BASE_URL",
    "EVAL_ASR_MODEL",
]


def _mask_secret(value: str) -> str:
    v = (value or "").strip()
    if not v:
        return ""
    if len(v) <= 8:
        return "*" * len(v)
    return f"{v[:4]}{'*' * min(12, len(v) - 8)}{v[-4:]}"


def _sanitize_filename(raw_name: str, allowed_exts: Set[str]) -> str:
    name = Path(raw_name or "").name.strip()
    if not name or name.startswith("."):
        raise ValueError(f"非法文件名: {raw_name}")
    ext = Path(name).suffix.lower()
    if ext not in allowed_exts:
        raise ValueError(f"不支持的文件格式 '{ext or '无后缀'}'，支持: {', '.join(sorted(allowed_exts))}")
    stem = Path(name).stem
    safe_stem = re.sub(r"[^\w\u4e00-\u9fff.-]+", "_", stem).strip("._-") or "file"
    return f"{safe_stem[:80]}{ext}"


def _replace_file_atomically(dst: Path, write) -> None:
    # Replacing the directory entry also isolates writes to legacy hardlinked inputs.
    with tempfile.NamedTemporaryFile(prefix=".input-", dir=dst.parent, delete=False) as temp:
        staged = Path(temp.name)
    try:
        write(staged)
        staged.replace(dst)
    finally:
        staged.unlink(missing_ok=True)


def _update_dotenv_file(dotenv_path: Path, updates: Dict[str, str], clear_keys: Set[str]) -> None:
    existing_lines = dotenv_path.read_text(encoding="utf-8").splitlines() if dotenv_path.exists() else []
    new_lines: List[str] = []
    handled: Set[str] = set()

    for line in existing_lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            new_lines.append(line)
            continue
        raw_k = stripped.split("=", 1)[0].strip()
        if raw_k.startswith(("export ", "export\t")):
            raw_k = raw_k[len("export") :].strip()
        if raw_k in clear_keys:
            new_lines.append(f"{raw_k}=")
            handled.add(raw_k)
        elif raw_k in updates:
            val = updates[raw_k].replace("\n", "").replace("\r", "")
            new_lines.append(f"{raw_k}={val}")
            handled.add(raw_k)
        else:
            new_lines.append(line)

    for k in ENV_MANAGED_KEYS:
        if k in handled:
            continue
        if k in clear_keys:
            new_lines.append(f"{k}=")
        elif k in updates:
            val = updates[k].replace("\n", "").replace("\r", "")
            new_lines.append(f"{k}={val}")

    dotenv_path.write_text("\n".join(new_lines).rstrip() + "\n", encoding="utf-8")


def _suggest_slug(raw_text: str) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", str(raw_text or "").strip())
    cleaned = re.sub(r"-+", "-", cleaned).strip("-_").lower()
    if not cleaned:
        return "video-project"
    if not re.match(r"^[a-z0-9\u4e00-\u9fff]", cleaned):
        cleaned = f"p-{cleaned}"
    return cleaned[:40]


def _generate_unique_slug(
    projects_root: Path,
    *,
    title: str = "",
    focus_brief: str = "",
    filename: str = "",
) -> str:
    seed = (title or "").strip() or (focus_brief or "").strip() or Path(filename or "").stem.strip()
    base = _suggest_slug(seed) if seed else datetime.now().strftime("video-%Y%m%d-%H%M%S")
    if not SAFE_SLUG_RE.fullmatch(base):
        base = datetime.now().strftime("video-%Y%m%d-%H%M%S")
    projects_root.mkdir(parents=True, exist_ok=True)
    if not (projects_root / base).exists():
        return base
    for idx in range(2, 1000):
        suffix = f"-{idx}"
        cand = f"{base[: max(1, 64 - len(suffix))]}{suffix}"
        if SAFE_SLUG_RE.fullmatch(cand) and not (projects_root / cand).exists():
            return cand
    return f"video-{int(time.time())}"


_ALLOWED_TRANSITIONS = {"fade", "push", "cover", "wipe", "zoom", "none"}


def _normalize_spoken_scenes_dict(raw_script: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    scenes_map: Dict[str, List[Dict[str, Any]]] = {}
    for sc in raw_script.get("scenes") or []:
        if not isinstance(sc, dict):
            continue
        sid = str(sc.get("id") or "")
        beats_out = []
        for b in sc.get("beats") or []:
            if not isinstance(b, dict):
                continue
            lines_out = [
                {
                    "text": str(ln.get("text") or ""),
                    "tts_text": str(ln.get("tts_text") or ""),
                }
                for ln in (b.get("lines") or [])
                if isinstance(ln, dict)
            ]
            beats_out.append({"beat_id": str(b.get("id") or ""), "lines": lines_out})
        scenes_map[sid] = beats_out
    return scenes_map


def _normalize_spoken_beats(sc: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for b in sc.get("beats") or []:
        if not isinstance(b, dict):
            continue
        out.append(
            {
                "id": str(b.get("id") or ""),
                "lines": [
                    {
                        "text": str(ln.get("text") or ""),
                        "tts_text": str(ln.get("tts_text") or ""),
                    }
                    for ln in (b.get("lines") or [])
                    if isinstance(ln, dict)
                ],
            }
        )
    return out


def _normalize_visual_scene(sc: Dict[str, Any]) -> Dict[str, Any]:
    """Extract visual-affecting fields of a scene dict (excluding pure tts_text)."""
    cloned = json.loads(json.dumps(sc))
    for b in cloned.get("beats") or []:
        if isinstance(b, dict):
            for ln in b.get("lines") or []:
                if isinstance(ln, dict):
                    ln.pop("tts_text", None)
    cloned.pop("evidence", None)
    return cloned


def _normalize_tts_meta(raw_script: Dict[str, Any]) -> Dict[str, Any]:
    tts = dict(((raw_script.get("meta") or {}).get("tts")) or {})
    return {
        "profile": str(tts.get("profile") or ""),
        "provider": str(tts.get("provider") or ""),
        "voice": str(tts.get("voice") or ""),
        "resource_id": str(tts.get("resource_id") or ""),
        "speed": float(tts.get("speed") if tts.get("speed") is not None else 1.0),
    }


def _normalize_non_tts_meta(raw_script: Dict[str, Any]) -> Dict[str, Any]:
    meta = json.loads(json.dumps(raw_script.get("meta") or {}))
    meta.pop("tts", None)
    return meta


def _load_layout_audit_by_scene(pdir: Path) -> Dict[str, Dict[str, Any]]:
    path = pdir / "work" / "layout_audit.json"
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    scenes_val = raw.get("scenes")
    result: Dict[str, Dict[str, Any]] = {}
    if isinstance(scenes_val, dict):
        for sid, entry in scenes_val.items():
            if isinstance(entry, dict):
                result[str(sid)] = entry
    elif isinstance(scenes_val, list):
        for entry in scenes_val:
            if isinstance(entry, dict):
                sid = str(entry.get("scene_id") or entry.get("id") or "").strip()
                if sid:
                    result[sid] = entry
    else:
        for sid, entry in raw.items():
            if isinstance(entry, dict) and (
                "ok" in entry or "coverage" in entry or "issues" in entry or "caption_metrics" in entry
            ):
                result[str(sid)] = entry
    return result


def _compute_scene_diagnostics(
    pdir: Path,
    script_data: Optional[Dict[str, Any]],
    ppt_meta: Optional[Dict[str, Any]],
    qa_report: Optional[Dict[str, Any]],
) -> Tuple[Dict[str, List[Dict[str, str]]], int, List[str]]:
    scenes = (script_data or {}).get("scenes") or []
    if not isinstance(scenes, list) or not scenes:
        return {}, 0, []

    eff_qa = qa_report
    if not isinstance(eff_qa, dict):
        for cand in (pdir / "output" / "qa_report.json", pdir / "work" / "qa_report.json"):
            if cand.is_file():
                try:
                    parsed = json.loads(cand.read_text(encoding="utf-8"))
                    if isinstance(parsed, dict):
                        eff_qa = parsed
                        break
                except (OSError, ValueError):
                    pass

    audit_map = _load_layout_audit_by_scene(pdir)
    slides_meta = (ppt_meta or {}).get("slides_meta") if isinstance(ppt_meta, dict) else {}
    if not isinstance(slides_meta, dict):
        slides_meta = {}

    ungrounded_by_scene: Dict[str, List[Dict[str, Any]]] = {}
    slow_pace_by_scene: Dict[str, List[Dict[str, Any]]] = {}
    if isinstance(eff_qa, dict):
        checks = eff_qa.get("checks") or {}
        fg = checks.get("fact_grounding") if isinstance(checks, dict) else None
        if isinstance(fg, dict):
            for claim in fg.get("ungrounded_claims") or []:
                if isinstance(claim, dict):
                    cid = str(claim.get("scene_id") or claim.get("scene") or "").strip()
                    if cid:
                        ungrounded_by_scene.setdefault(cid, []).append(claim)
                elif isinstance(claim, str):
                    m = re.match(r"^([A-Za-z0-9_-]+)[:\s/]", claim.strip())
                    if m:
                        ungrounded_by_scene.setdefault(m.group(1), []).append({"text": claim})
        vp = checks.get("visual_pace") if isinstance(checks, dict) else None
        if isinstance(vp, dict):
            for seg in vp.get("weak_segments") or []:
                if isinstance(seg, dict):
                    sid_seg = str(seg.get("scene_id") or "").strip()
                    if sid_seg:
                        slow_pace_by_scene.setdefault(sid_seg, []).append(seg)

    pdir_resolved = pdir.resolve()
    diag_map: Dict[str, List[Dict[str, str]]] = {}
    attention_ids: List[str] = []

    for sc in scenes:
        if not isinstance(sc, dict):
            continue
        sid = str(sc.get("id") or "").strip()
        if not sid:
            continue
        items: List[Dict[str, str]] = []
        beats = [b for b in (sc.get("beats") or []) if isinstance(b, dict)]

        all_lines = [
            str(ln.get("text") or "").strip()
            for b in beats
            for ln in (b.get("lines") or [])
            if isinstance(ln, dict) and str(ln.get("text") or "").strip()
        ]
        if not all_lines:
            items.append({"level": "warn", "code": "empty_line", "message": "本页暂无口播台词"})
        else:
            long_lens = [len(t) for t in all_lines if len(t) > 28]
            if long_lens:
                items.append(
                    {
                        "level": "warn",
                        "code": "long_line",
                        "message": f"有 {len(long_lens)} 句台词超过 28 字（最长 {max(long_lens)} 字），建议拆分",
                    }
                )

        if sc.get("template") == "slide_deck":
            sm = slides_meta.get(sid)
            if isinstance(sm, dict) and not sm.get("has_notes"):
                items.append({"level": "warn", "code": "ppt_missing_notes", "message": "原 PPT 无演讲者备注，建议核对讲稿"})
            if len(beats) >= 2 and not any(b.get("spotlight") for b in beats):
                items.append(
                    {
                        "level": "warn",
                        "code": "ppt_unhighlighted_multi_beat",
                        "message": "多节拍 PPT 页尚未设置聚光框",
                    }
                )

        for ev in sc.get("evidence") or []:
            if not isinstance(ev, dict):
                continue
            src = str(ev.get("source") or "").strip()
            if not src:
                continue
            fp = (pdir_resolved / src).resolve()
            if not fp.is_relative_to(pdir_resolved) or not fp.is_file():
                items.append(
                    {
                        "level": "error",
                        "code": "missing_evidence",
                        "message": f"引用来源缺失或越界：{src}",
                    }
                )

        audit = audit_map.get(sid)
        if isinstance(audit, dict):
            cov = audit.get("coverage")
            if isinstance(cov, dict):
                hidden = cov.get("hidden_indices") or []
                if cov.get("ok") is False or len(hidden) > 0:
                    items.append(
                        {
                            "level": "error",
                            "code": "hidden_items",
                            "message": f"内容覆盖不全：{len(hidden)} 个要点未展示（索引: {', '.join(str(x) for x in hidden[:6])}）",
                        }
                    )
            cap = audit.get("caption_metrics")
            if isinstance(cap, dict) and cap.get("below_floor"):
                min_px = cap.get("min_caption_px")
                floor_px = cap.get("floor_px")
                items.append(
                    {
                        "level": "warn",
                        "code": "caption_below_floor",
                        "message": f"字幕字号低于可读下限（{min_px}px < {floor_px}px）",
                    }
                )
            for issue in audit.get("issues") or []:
                issue_text = str(issue)
                if "内容覆盖不全" in issue_text and any(i["code"] == "hidden_items" for i in items):
                    continue
                items.append({"level": "error", "code": "layout_issue", "message": issue_text})
            for warn in audit.get("caption_warnings") or []:
                items.append({"level": "warn", "code": "caption_warning", "message": str(warn)})

        for claim in ungrounded_by_scene.get(sid, []):
            label = str(claim.get("claim") or claim.get("raw") or claim.get("text") or claim.get("token") or claim)
            items.append({"level": "warn", "code": "ungrounded_claim", "message": f"数值待核对：{label}"})

        for seg in slow_pace_by_scene.get(sid, []):
            dur = float(seg.get("duration_sec") or 0.0)
            s_sec = seg.get("start_sec")
            e_sec = seg.get("end_sec")
            span = f"（{s_sec}s–{e_sec}s）" if s_sec is not None and e_sec is not None else ""
            items.append(
                {
                    "level": "warn",
                    "code": "slow_visual_pace",
                    "message": f"画面连续静止 {dur:.1f} 秒{span}，建议补充聚光框、划线或拆分节拍",
                }
            )

        if items:
            diag_map[sid] = items
            attention_ids.append(sid)

    return diag_map, len(attention_ids), attention_ids


def _compute_impact_preview(
    pdir: Path,
    saved_script: Optional[Dict[str, Any]],
    candidate_script: Dict[str, Any],
    *,
    stage_state: Dict[str, Any],
    narration_lock: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    cand_obj: Optional[VideoScript] = None
    try:
        cand_obj = VideoScript.model_validate(candidate_script)
        eff_candidate = cand_obj.model_dump()
    except ValidationError:
        eff_candidate = candidate_script

    old_scenes = [s for s in ((saved_script or {}).get("scenes") or []) if isinstance(s, dict)]
    new_scenes = [s for s in (eff_candidate.get("scenes") or []) if isinstance(s, dict)]

    old_by_id = {str(s.get("id") or ""): (idx, s) for idx, s in enumerate(old_scenes) if s.get("id")}
    old_global_meta = _normalize_non_tts_meta(saved_script) if saved_script else {}
    new_global_meta = _normalize_non_tts_meta(eff_candidate)
    global_visual_changed = bool(
        saved_script is not None
        and (
            old_global_meta.get("theme") != new_global_meta.get("theme")
            or old_global_meta.get("aspect_ratio") != new_global_meta.get("aspect_ratio")
            or old_global_meta.get("transition") != new_global_meta.get("transition")
            or old_global_meta.get("transition_ms") != new_global_meta.get("transition_ms")
            or old_global_meta.get("fps") != new_global_meta.get("fps")
            or old_global_meta.get("burn_subtitles") != new_global_meta.get("burn_subtitles")
        )
    )
    total_changed_count = bool(saved_script is not None and len(old_scenes) != len(new_scenes))

    changed_scenes: List[str] = []
    visual_only_scenes: List[str] = []
    spoken_changed_scenes: List[str] = []
    reused_scenes: List[str] = []

    for i, new_sc in enumerate(new_scenes):
        sid = str(new_sc.get("id") or f"scene_{i}")
        old_entry = old_by_id.get(sid)
        if old_entry is None:
            changed_scenes.append(sid)
            spoken_changed_scenes.append(sid)
            continue

        old_idx, old_sc = old_entry
        spoken_diff = _normalize_spoken_beats(old_sc) != _normalize_spoken_beats(new_sc)
        visual_diff = (
            global_visual_changed
            or total_changed_count
            or _normalize_visual_scene(old_sc) != _normalize_visual_scene(new_sc)
            or (old_idx != i)
        )

        if not visual_diff and i >= 1 and new_sc.get("template") == "slide_deck":
            eff_trans = str(new_sc.get("transition") or "auto").strip().lower()
            if eff_trans == "auto":
                eff_trans = str(new_global_meta.get("transition") or "fade").strip().lower()
            if eff_trans != "none":
                new_prev = new_scenes[i - 1]
                prev_old_entry = old_by_id.get(str(new_prev.get("id") or ""))
                if old_idx == 0 or prev_old_entry is None:
                    visual_diff = True
                else:
                    old_prev = old_scenes[old_idx - 1]
                    if str(old_prev.get("slide_image") or "") != str(new_prev.get("slide_image") or "") or str(
                        old_prev.get("id") or ""
                    ) != str(new_prev.get("id") or ""):
                        visual_diff = True

        if spoken_diff:
            changed_scenes.append(sid)
            spoken_changed_scenes.append(sid)
        elif visual_diff:
            changed_scenes.append(sid)
            visual_only_scenes.append(sid)
        else:
            reused_scenes.append(sid)

    narration_lock_will_clear = False
    if isinstance(narration_lock, dict) and narration_lock.get("active"):
        if cand_obj is not None:
            narration_lock_will_clear = bool(narration_lines_changed(pdir, cand_obj))
        else:
            raw_locked = narration_lock.get("scenes") or {}
            norm_locked = {
                str(k): [
                    {
                        "beat_id": str(b.get("beat_id") or ""),
                        "lines": [
                            {"text": str(ln.get("text") or ""), "tts_text": str(ln.get("tts_text") or "")}
                            for ln in (b.get("lines") or [])
                            if isinstance(ln, dict)
                        ],
                    }
                    for b in (beats or [])
                    if isinstance(b, dict)
                ]
                for k, beats in raw_locked.items()
            }
            narration_lock_will_clear = _normalize_spoken_scenes_dict(eff_candidate) != norm_locked

    old_tts = _normalize_tts_meta(saved_script) if saved_script else {}
    new_tts = _normalize_tts_meta(eff_candidate)
    tts_changed = saved_script is not None and old_tts != new_tts

    old_script_body = {"meta": old_global_meta, "scenes": old_scenes}
    new_script_body = {"meta": new_global_meta, "scenes": new_scenes}
    script_body_changed = saved_script is None or old_script_body != new_script_body

    stage_map = (stage_state or {}).get("stage_map") or {}
    script_confirmed = bool((stage_map.get("script") or {}).get("completed"))
    voice_confirmed = bool((stage_map.get("voice") or {}).get("completed"))
    script_reconfirm_needed = bool(script_body_changed and script_confirmed)
    voice_reconfirm_needed = bool((tts_changed or script_reconfirm_needed) and voice_confirmed)

    changed_count = len(changed_scenes)
    reused_count = len(reused_scenes)
    total_scenes = max(1, len(new_scenes))
    estimated_rerender_pct = min(100, int(round((changed_count / total_scenes) * 100))) if new_scenes else 0

    return {
        "changed_scenes": changed_scenes,
        "visual_only_scenes": visual_only_scenes,
        "spoken_changed_scenes": spoken_changed_scenes,
        "reused_scenes": reused_scenes,
        "changed_count": changed_count,
        "reused_count": reused_count,
        "spoken_lines_changed": bool(spoken_changed_scenes) or narration_lock_will_clear,
        "narration_lock_will_clear": narration_lock_will_clear,
        "voice_reconfirm_needed": voice_reconfirm_needed,
        "script_reconfirm_needed": script_reconfirm_needed,
        "estimated_rerender_pct": estimated_rerender_pct,
    }


def _normalize_launch_config(
    raw: Optional[Dict[str, Any]],
    existing: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    base: Dict[str, Any] = {
        "theme": "auto",
        "aspect_ratio": "16:9",
        "target_duration_sec": None,
        "production_tier": "custom",
        "focus_brief": "",
        "bgm": "none",
        "bgm_volume": 0.14,
        "sfx": False,
    }
    if isinstance(existing, dict):
        base.update({k: existing[k] for k in LAUNCH_CONFIG_KEYS if k in existing})
    if isinstance(raw, dict):
        if "theme" in raw and raw["theme"] is not None:
            theme = str(raw["theme"]).strip()
            if theme not in LAUNCH_THEMES:
                raise ValueError(f"不支持的视觉风格 '{theme}'")
            base["theme"] = theme
        if "aspect_ratio" in raw and raw["aspect_ratio"] is not None:
            ar = str(raw["aspect_ratio"]).strip()
            if ar not in LAUNCH_ASPECTS:
                raise ValueError("aspect_ratio 仅支持 16:9、9:16 或 3:4")
            base["aspect_ratio"] = ar
        if "fps" in raw and raw["fps"] is not None:
            try:
                fps_val = int(raw["fps"])
            except (TypeError, ValueError) as exc:
                raise ValueError("fps 必须为整数（30 或 60）") from exc
            if fps_val not in LAUNCH_FPS_OPTIONS:
                raise ValueError("fps 仅支持 30 或 60")
            base["fps"] = fps_val
        if "target_duration_sec" in raw:
            td = raw["target_duration_sec"]
            if td is None or td == "" or str(td).strip().lower() in ("auto", "null", "none"):
                base["target_duration_sec"] = None
            else:
                try:
                    val = int(td)
                except (TypeError, ValueError) as exc:
                    raise ValueError("target_duration_sec 必须为整数秒或 null") from exc
                if val < 15 or val > 1800:
                    raise ValueError("target_duration_sec 需在 15~1800 秒之间")
                base["target_duration_sec"] = val
        if "production_tier" in raw and raw["production_tier"] is not None:
            tier = str(raw["production_tier"]).strip()
            if tier not in LAUNCH_TIERS:
                raise ValueError("production_tier 仅支持 custom、express 或 preview")
            base["production_tier"] = tier
        if "focus_brief" in raw and raw["focus_brief"] is not None:
            base["focus_brief"] = str(raw["focus_brief"]).strip()[:500]
        if "bgm" in raw and raw["bgm"] is not None:
            bgm = str(raw["bgm"]).strip()
            if bgm not in LAUNCH_BGMS:
                raise ValueError(f"不支持的背景音乐预设 '{bgm}'")
            base["bgm"] = bgm
        if "bgm_volume" in raw and raw["bgm_volume"] is not None:
            try:
                vol = float(raw["bgm_volume"])
            except (TypeError, ValueError) as exc:
                raise ValueError("bgm_volume 必须为 0.0~0.5 之间的数值") from exc
            base["bgm_volume"] = max(0.0, min(0.5, round(vol, 3)))
        if "sfx" in raw and raw["sfx"] is not None:
            base["sfx"] = bool(raw["sfx"])
    return base


def _load_director_plan_safe(pdir: Path) -> Optional[Dict[str, Any]]:
    from factory.director_plan import load_director_plan

    return load_director_plan(pdir)


def _load_launch_config(pdir: Path) -> Dict[str, Any]:
    path = pdir / "work" / "launch_config.json"
    if not path.is_file():
        return _normalize_launch_config(None)
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return _normalize_launch_config(parsed if isinstance(parsed, dict) else None)
    except Exception:
        return _normalize_launch_config(None)


def _save_launch_config(pdir: Path, cfg: Dict[str, Any]) -> Dict[str, Any]:
    norm = _normalize_launch_config(cfg)
    path = pdir / "work" / "launch_config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp")
    try:
        tmp_path.write_text(json.dumps(norm, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp_path.replace(path)
    finally:
        tmp_path.unlink(missing_ok=True)
    return norm


def _resolve_auto_theme(intent: str, skill_id: str) -> str:
    intent_l = (intent or "").lower()
    if skill_id == "editorial-motion" or any(kw in intent_l for kw in ("极简动效", "信息动效", "stormzhang", "3:4", "视觉隐喻", "小红书动效")):
        return "editorial-motion"
    if any(kw in intent_l for kw in ("架构", "蓝图", "blueprint", "系统设计", "拓扑", "协议", "源码", "工程图")):
        return "blueprint-tech"
    if skill_id != "ppt-lecture" and (
        skill_id == "editorial-science"
        or any(kw in intent_l for kw in ("杂志", "纸感", "editorial", "暖纸", "科普", "热点"))
    ):
        return "editorial-paper"
    if any(kw in intent_l for kw in ("浅色", "商务", "light", "汇报")):
        return "biz-light"
    if "暖色" in intent_l:
        return "warm-paper"
    return "tech-dark"


def _stat_sig(path: Path) -> str:
    try:
        st = os.stat(path)
        return f"1:{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        return "0"


def _project_fingerprint(pdir: Path) -> str:
    return "|".join(
        (
            "v2",
            _stat_sig(pdir),
            _stat_sig(pdir / "script.yaml"),
            *(_stat_sig(path) for path in video_artifact_paths(pdir).values()),
            _stat_sig(pdir / "output" / "qa_report.json"),
            _stat_sig(pdir / "output" / "eval_report.json"),
            _stat_sig(pdir / "work" / "eval_repair_history.json"),
            _stat_sig(pdir / "work" / "harness_history.json"),
            _stat_sig(pdir / "output" / "cards_pack.zip"),
            _stat_sig(pdir / "work" / "cards_delivery.json"),
            _stat_sig(pdir / "work" / "stage_state.json"),
            _stat_sig(pdir / "work" / "project_meta.json"),
            _stat_sig(pdir / "work" / "project_manifest.json"),
            delivery_source_snapshot(pdir)[0],
        )
    )


def create_app(
    root_dir: Optional[Path] = None,
    job_manager: Optional[BuildJobManager] = None,
) -> Flask:
    root = (Path(root_dir) if root_dir is not None else Path(__file__).resolve().parent.parent.parent).resolve()
    projects_root = root / "projects"
    stage_dir = root / "stage"
    static_dir = Path(__file__).resolve().parent / "static"
    jobs = job_manager if job_manager is not None else BuildJobManager(root_dir=root)
    if job_manager is not None and getattr(jobs, "_root_dir", None) is None:
        jobs._ensure_infra(root)
    ops_logger = jobs.get_logger()

    app = Flask(__name__, static_folder=str(static_dir), static_url_path="/static")
    app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024
    app.config["JSON_AS_ASCII"] = False

    def _cfg() -> FactoryConfig:
        return FactoryConfig.from_root(root)

    def _skills_root() -> Path:
        if (root / "skills").is_dir():
            return root
        if (DEFAULT_ROOT_DIR / "skills").is_dir():
            return DEFAULT_ROOT_DIR
        return root

    def _ensure_writable_skills_root() -> Path:
        target_skills = root / "skills"
        if not target_skills.is_dir():
            builtin_skills = DEFAULT_ROOT_DIR / "skills"
            if builtin_skills.is_dir() and builtin_skills.resolve() != target_skills.resolve():
                shutil.copytree(builtin_skills, target_skills, dirs_exist_ok=True)
            else:
                target_skills.mkdir(parents=True, exist_ok=True)
        return root

    def _inputs_contain_markdown(pdir: Path) -> bool:
        inputs_dir = pdir / "inputs"
        if not inputs_dir.is_dir():
            return False
        for item in inputs_dir.rglob("*"):
            if not item.is_file():
                continue
            if any(part.startswith(".") for part in item.relative_to(inputs_dir).parts):
                continue
            if item.suffix.lower() == ".md":
                return True
        return False

    def _infer_project_type(pdir: Path, *, is_ppt_deck: bool = False) -> str:
        if is_ppt_deck:
            return "ppt"
        if _inputs_contain_markdown(pdir):
            return "markdown"
        return "document"

    def _load_project_meta(pdir: Path, *, is_ppt_deck: bool = False) -> Dict[str, str]:
        meta_path = pdir / "work" / "project_meta.json"
        raw: Dict[str, Any] = {}
        if meta_path.is_file():
            try:
                parsed = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    raw = parsed
            except Exception:
                raw = {}
        pt = str(raw.get("project_type") or "").strip().lower()
        if pt not in PROJECT_TYPE_DEFAULT_SKILL:
            pt = _infer_project_type(pdir, is_ppt_deck=is_ppt_deck)
        sid = str(raw.get("skill_id") or "").strip() or PROJECT_TYPE_DEFAULT_SKILL[pt]
        smode = str(raw.get("skill_mode") or "").strip().lower()
        if smode not in ("auto", "manual"):
            smode = "auto"
        return {"project_type": pt, "skill_id": sid, "skill_mode": smode}

    def _save_project_meta(
        pdir: Path,
        project_type: str,
        skill_id: str = "",
        *,
        skill_mode: str = "",
    ) -> Dict[str, str]:
        pt = str(project_type or "ppt").strip().lower()
        if pt not in PROJECT_TYPE_DEFAULT_SKILL:
            raise ValueError("project_type 仅支持 ppt、markdown 或 document")
        raw_sid = str(skill_id or "").strip()
        if not raw_sid or raw_sid.lower() == "auto":
            sid = PROJECT_TYPE_DEFAULT_SKILL[pt]
            smode = skill_mode or "auto"
        else:
            if "/" in raw_sid or "\\" in raw_sid or ".." in raw_sid:
                raise ValueError(f"非法的 Skill ID: '{raw_sid}'")
            sid = raw_sid
            smode = skill_mode or "manual"
        if smode not in ("auto", "manual"):
            smode = "auto"
        meta: Dict[str, str] = {"project_type": pt, "skill_id": sid}
        if smode == "manual":
            meta["skill_mode"] = "manual"
        meta_path = pdir / "work" / "project_meta.json"
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = meta_path.with_name(f".{meta_path.name}.tmp")
        try:
            tmp_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp_path.replace(meta_path)
        finally:
            tmp_path.unlink(missing_ok=True)
        refresh_project_manifest(
            pdir,
            skills_root=_skills_root(),
            project_type=pt,
            skill_id=sid,
            skill_mode=smode,
        )
        return {"project_type": pt, "skill_id": sid, "skill_mode": smode}

    def _log_api(
        level: str,
        module: str,
        message: str,
        *,
        project: str = "",
        job_id: str = "",
        t0: Optional[float] = None,
        duration_ms: Optional[int] = None,
        detail: Optional[Any] = None,
    ) -> None:
        dur = (
            duration_ms
            if duration_ms is not None
            else (int((time.monotonic() - t0) * 1000) if t0 is not None else None)
        )
        try:
            ops_logger.log(
                level,
                module,
                message,
                project=project,
                job_id=job_id,
                duration_ms=dur,
                detail=detail,
            )
        except Exception:
            pass

    def _is_truthy(val: Any) -> bool:
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            return val != 0
        if isinstance(val, str):
            return val.strip().lower() in ("1", "true", "yes", "on")
        return False

    def _wants_async(body: Optional[dict] = None) -> bool:
        if _is_truthy(request.args.get("async")):
            return True
        if _is_truthy(request.form.get("async")):
            return True
        if isinstance(body, dict) and _is_truthy(body.get("async")):
            return True
        return False

    def _parse_int_arg(name: str, default: int, *, minimum: int = 0, maximum: int = 5000) -> int:
        raw = request.args.get(name)
        if raw is None or raw == "":
            return default
        try:
            val = int(raw)
        except (TypeError, ValueError):
            return default
        return max(minimum, min(maximum, val))

    def _project_dir(slug: str, must_exist: bool = True) -> Path:
        if not slug or not SAFE_SLUG_RE.fullmatch(slug):
            raise ValueError("项目名仅允许中英文、数字、下划线或连字符（1~64位），且不能包含路径符号")
        projects_root.mkdir(parents=True, exist_ok=True)
        candidate = projects_root / slug
        if candidate.is_symlink():
            raise ValueError("不允许符号链接项目目录")
        resolved = candidate.resolve()
        if not resolved.is_relative_to(projects_root.resolve()):
            raise ValueError("项目路径越界")
        if must_exist and not resolved.is_dir():
            raise FileNotFoundError(f"未找到项目: {slug}")
        return resolved

    def _list_project_summary(pdir: Path) -> dict:
        slug = pdir.name
        script_path = pdir / "script.yaml"
        mp4_path = pdir / "output" / f"{slug}.mp4"
        title = slug
        scene_count = 0
        aspect_ratio = "16:9"
        tts_profile = "draft"
        is_ppt_deck = False
        if script_path.is_file():
            try:
                sc = load_script(script_path)
                title = sc.meta.title or slug
                scene_count = len(sc.scenes)
                aspect_ratio = sc.meta.aspect_ratio
                tts_profile = sc.meta.tts.profile
                is_ppt_deck = bool(sc.scenes and all(s.template == "slide_deck" for s in sc.scenes))
            except Exception:
                pass
        stage_state = compute_stage_state(pdir)
        proj_meta = _load_project_meta(pdir, is_ppt_deck=is_ppt_deck)
        return {
            "slug": slug,
            "title": title,
            "project_type": proj_meta["project_type"],
            "skill_id": proj_meta["skill_id"],
            "skill_mode": proj_meta["skill_mode"],
            "has_script": script_path.is_file(),
            "scene_count": scene_count,
            "aspect_ratio": aspect_ratio,
            "tts_profile": tts_profile,
            "has_video": mp4_path.is_file(),
            **stage_state["delivery"],
            "updated_at": pdir.stat().st_mtime,
            "stage_state": stage_state,
        }

    def _get_project_summary(
        pdir: Path,
        *,
        cached_map: Optional[Dict[str, Tuple[str, str]]] = None,
        pending_upserts: Optional[List[Tuple[str, str, Dict[str, Any]]]] = None,
    ) -> dict:
        slug = pdir.name
        fp = _project_fingerprint(pdir)
        store = jobs.get_store()
        if cached_map is not None:
            entry = cached_map.get(slug)
            if entry is not None and entry[0] == fp:
                try:
                    parsed = json.loads(entry[1])
                    if isinstance(parsed, dict):
                        return parsed
                except ValueError:
                    pass
        elif store is not None:
            cached = store.get_cached_project_summary(slug, fp)
            if cached is not None:
                return cached

        summary = _list_project_summary(pdir)
        if pending_upserts is not None:
            pending_upserts.append((slug, fp, summary))
        elif store is not None:
            store.upsert_project_summary(slug, fp, summary)
        return summary

    def _iter_project_dirs() -> List[Path]:
        projects_root.mkdir(parents=True, exist_ok=True)
        dirs: List[Path] = []
        for child in projects_root.iterdir():
            if not child.is_dir() or child.name.startswith(".") or child.is_symlink():
                continue
            if not SAFE_SLUG_RE.fullmatch(child.name):
                continue
            dirs.append(child)
        return dirs

    def _collect_project_summaries() -> List[dict]:
        dirs = _iter_project_dirs()
        store = jobs.get_store()
        cached_map = store.load_project_summary_cache() if store is not None else None
        pending_upserts: List[Tuple[str, str, Dict[str, Any]]] = []
        items = [
            _get_project_summary(child, cached_map=cached_map, pending_upserts=pending_upserts)
            for child in dirs
        ]
        if store is not None:
            existing_slugs = {child.name for child in dirs}
            stale_present = cached_map is not None and any(s not in existing_slugs for s in cached_map)
            if pending_upserts or stale_present:
                store.upsert_project_summaries(pending_upserts, prune_to=existing_slugs)
        items.sort(key=lambda x: x["updated_at"], reverse=True)
        return items

    def _inspect_manifest_readonly(pdir: Path) -> Dict[str, Any]:
        result = inspect_project_manifest(pdir, skills_root=_skills_root())
        raw_status = result.get("source_status") or {}
        files = list(raw_status.get("files") or [])
        matching_list = list(raw_status.get("matching") or [])
        modified_list = list(raw_status.get("modified") or [])
        missing_list = list(raw_status.get("missing") or [])
        unbaselined_list = list(raw_status.get("new_unbaselined") or [])
        locked_modified = sum(1 for f in files if f.get("locked") and f.get("status") == "modified")
        locked_missing = sum(1 for f in files if f.get("locked") and f.get("status") == "missing")
        result["source_status"] = {
            "has_drift": bool(raw_status.get("has_drift")),
            "has_locked_drift": bool(raw_status.get("has_locked_drift")),
            "matching": len(matching_list),
            "modified": len(modified_list),
            "missing": len(missing_list),
            "locked_modified": locked_modified,
            "locked_missing": locked_missing,
            "new_unbaselined": [f for f in files if f.get("status") == "new_unbaselined"],
            "new_unbaselined_count": len(unbaselined_list),
            "files": files,
            "legacy_no_manifest": not bool(result.get("persisted")),
        }
        return result

    def _active_director_task(slug: str) -> Optional[dict]:
        if not jobs.is_slug_active(slug):
            return None
        active_kinds = ("ai_director", "eval_repair", "harness_run")
        candidates: List[dict] = []
        cond = getattr(jobs, "_cond", None)
        live_jobs = getattr(jobs, "_jobs", None)
        if cond is not None and isinstance(live_jobs, dict):
            with cond:
                for job in live_jobs.values():
                    if (
                        job.slug == slug
                        and job.kind in active_kinds
                        and job.status in ("running", "queued")
                    ):
                        candidates.append(job.to_dict(include_logs=True))
        if not candidates:
            for st in ("running", "queued"):
                for t in jobs.list_tasks(slug=slug, status=st, limit=20, include_logs=True):
                    if t.get("kind") in active_kinds and t.get("status") in ("running", "queued"):
                        candidates.append(t)
        if not candidates:
            return None
        candidates.sort(key=lambda t: float(t.get("created_at") or 0.0), reverse=True)
        return candidates[0]

    def _project_detail(pdir: Path) -> dict:
        slug = pdir.name
        inputs_dir = pdir / "inputs"
        inputs_files: List[dict] = []
        if inputs_dir.is_dir():
            for item in sorted(inputs_dir.rglob("*")):
                if not item.is_file():
                    continue
                if any(part.startswith(".") for part in item.relative_to(inputs_dir).parts):
                    continue
                rel = item.relative_to(pdir).as_posix()
                inputs_files.append(
                    {
                        "name": item.name,
                        "path": rel,
                        "ext": item.suffix.lower(),
                        "size": item.stat().st_size,
                        "is_image": item.suffix.lower() in IMG_EXTS,
                    }
                )

        script_path = pdir / "script.yaml"
        script_data = None
        script_yaml = ""
        script_error = ""
        if script_path.is_file():
            script_yaml = script_path.read_text(encoding="utf-8")
            try:
                script_data = load_script(script_path).model_dump()
            except Exception as exc:
                script_error = str(exc)

        ctx_path = pdir / "ingested_context.md"
        preview_path = pdir / "script_preview.md"
        backup_path = pdir / "work" / "script_backup.yaml"

        output_dir = pdir / "output"
        outputs: Dict[str, str] = {}
        for key, fname in (
            ("burned_mp4", f"{slug}.mp4"),
            ("clean_mp4", f"{slug}.clean.mp4"),
            ("srt", f"{slug}.srt"),
            ("contact_sheet", "contact_sheet.jpg"),
        ):
            fp = output_dir / fname
            if fp.is_file():
                outputs[key] = fp.relative_to(pdir).as_posix()

        qa_report = read_delivery_json(output_dir / "qa_report.json") or None
        stage_state = compute_stage_state(pdir)
        delivery = stage_state["delivery"]

        slides_dir = pdir / "work" / "ppt_slides"
        slide_paths = sorted(slides_dir.glob("slide_*.png")) if slides_dir.is_dir() else []
        slides = [p.relative_to(pdir).as_posix() for p in slide_paths if p.is_file()]
        mtime_candidates = [int(p.stat().st_mtime * 1000) for p in slide_paths if p.is_file()]
        if inputs_dir.is_dir():
            mtime_candidates.extend(int(f.stat().st_mtime * 1000) for f in inputs_dir.rglob("*") if f.is_file())
        asset_version = max(mtime_candidates) if mtime_candidates else 0

        is_ppt_deck = bool(
            script_data
            and script_data.get("scenes")
            and all(sc.get("template") == "slide_deck" for sc in script_data["scenes"])
        )

        ppt_struct = load_ppt_structure(pdir)
        ppt_meta = None
        if ppt_struct:
            slides_list = ppt_struct.get("slides") or []
            notes_count = sum(1 for s in slides_list if s.get("has_notes"))
            ocr_count = sum(1 for s in slides_list if s.get("used_ocr"))
            ppt_meta = {
                "source_file": ppt_struct.get("source_file", ""),
                "render_method": ppt_struct.get("render_method", ""),
                "approximate_render": bool(ppt_struct.get("approximate_render")),
                "total_slides": len(slides_list),
                "notes_slides": notes_count,
                "missing_notes_slides": max(0, len(slides_list) - notes_count),
                "ocr_slides": ocr_count,
                "slides_meta": {
                    s["scene_id"]: {
                        "has_notes": bool(s.get("has_notes")),
                        "used_ocr": bool(s.get("used_ocr")),
                        "element_count": len(s.get("elements") or []),
                    }
                    for s in slides_list
                    if isinstance(s, dict) and s.get("scene_id")
                },
            }

        proj_meta = _load_project_meta(pdir, is_ppt_deck=is_ppt_deck)
        manifest_doc = load_project_manifest(pdir)
        manifest_summary = (
            {
                "skill_id": manifest_doc.get("skill_id", proj_meta["skill_id"]),
                "skill_version": manifest_doc.get("skill_version", "1.0.0"),
                "sources_count": len(manifest_doc.get("sources") or []),
                "narration_locked": bool((manifest_doc.get("narration_lock") or {}).get("active")),
                "skill_runs_count": len(manifest_doc.get("skill_runs") or []),
            }
            if manifest_doc
            else None
        )

        scene_diagnostics, needs_attention_count, needs_attention_scene_ids = _compute_scene_diagnostics(
            pdir,
            script_data,
            ppt_meta,
            qa_report,
        )

        # Optional Phase C visual critic report (zero overhead when absent)
        visual_critic_data = None
        vc_path = pdir / "work" / "visual_critic.json"
        if vc_path.is_file():
            try:
                parsed_vc = json.loads(vc_path.read_text(encoding="utf-8"))
                if isinstance(parsed_vc, dict):
                    visual_critic_data = parsed_vc
            except (OSError, ValueError):
                visual_critic_data = None
        if visual_critic_data and isinstance(visual_critic_data.get("suggestions"), list):
            valid_scene_ids = [
                str(sc.get("id") or "").strip()
                for sc in ((script_data or {}).get("scenes") or [])
                if isinstance(sc, dict) and str(sc.get("id") or "").strip()
            ]
            valid_scene_set = set(valid_scene_ids)
            for sug in visual_critic_data.get("suggestions") or []:
                if not isinstance(sug, dict):
                    continue
                sid_vc = str(sug.get("scene_id") or "").strip()
                if not sid_vc or (valid_scene_set and sid_vc not in valid_scene_set):
                    continue
                sev = str(sug.get("severity") or "warn").strip().lower()
                level = "error" if sev in ("error", "high", "critical") else "warn"
                issue = str(sug.get("issue") or sug.get("message") or "").strip()
                action = str(sug.get("action") or "").strip()
                if not issue:
                    continue
                msg = f"{issue}（建议：{action}）" if action else issue
                scene_diagnostics.setdefault(sid_vc, []).append(
                    {"level": level, "code": "visual_critic", "message": msg}
                )
            att_set = {sid for sid, items in scene_diagnostics.items() if items}
            needs_attention_scene_ids = [sid for sid in valid_scene_ids if sid in att_set] or sorted(att_set)
            needs_attention_count = len(needs_attention_scene_ids)

        # Optional Phase C series lineage (only imports/reads when series_meta.json exists)
        series_data = None
        if (pdir / "work" / "series_meta.json").is_file():
            try:
                from factory.series import get_project_series

                series_data = get_project_series(root_dir, slug)
            except Exception:
                series_data = None

        cards_pack = None
        pack_zip = output_dir / "cards_pack.zip"
        if pack_zip.is_file():
            cards_dir = output_dir / "cards"
            card_files = (
                [p.relative_to(pdir).as_posix() for p in sorted(cards_dir.glob("card_*.png")) if p.is_file()]
                if cards_dir.is_dir()
                else []
            )
            cover_fp = output_dir / "cover.png"
            cards_pack = {
                "zip_path": pack_zip.relative_to(pdir).as_posix(),
                "cover_path": cover_fp.relative_to(pdir).as_posix() if cover_fp.is_file() else (card_files[0] if card_files else ""),
                "cards": card_files,
                "count": len(card_files),
                "aspect": delivery.get("cards_aspect"),
                "cards_status": delivery["cards_status"],
            }

        # Lightweight pre-flight readiness summary for 3-step Studio (never locks navigation)
        pf_blockers: List[str] = []
        pf_warnings: List[str] = []
        ready_for_cards = bool(script_data is not None and not script_error)
        if not script_path.is_file():
            pf_blockers.append("尚未生成分镜脚本，请先在「① 素材」导入并生成")
        elif script_error or script_data is None:
            pf_blockers.append(f"分镜脚本校验未通过：{script_error or '格式无效'}")
        if manifest_doc is not None:
            integrity = verify_manifest_integrity(pdir)
            if not integrity.get("passed"):
                pf_blockers.extend(str(e) for e in (integrity.get("errors") or []) if e)
            pf_warnings.extend(str(w) for w in (integrity.get("warnings") or []) if w)
        if ready_for_cards:
            tts_meta = ((script_data.get("meta") or {}).get("tts")) or {}
            tts_prof = str(tts_meta.get("profile") or "").strip().lower()
            tts_prov = str(tts_meta.get("provider") or "").strip().lower()
            if tts_prof == "pro" or tts_prov == "volcengine":
                cfg_now = _cfg()
                if not (cfg_now.get("VOLC_API_KEY") or (cfg_now.get("VOLC_APP_ID") and cfg_now.get("VOLC_ACCESS_KEY"))):
                    pf_blockers.append("尚未配置火山豆包语音密钥，请在「设置」配置或切换免费音色")
            elif tts_prof == "qwen" or tts_prov == "qwen":
                qwen_k, _ = resolve_dashscope_api_key(_cfg())
                if not qwen_k:
                    pf_blockers.append("尚未配置阿里千问语音密钥，请在「设置」配置或切换免费音色")
        if needs_attention_count > 0:
            pf_warnings.append(f"有 {needs_attention_count} 页存在待处理提示，建议核对后再导出")
        preflight = {
            "ready_for_cards": ready_for_cards,
            "ready_for_video": bool(ready_for_cards and not pf_blockers),
            "blockers": pf_blockers,
            "warnings": pf_warnings,
        }

        eval_report_data = None
        eval_repair_history_data: List[Dict[str, Any]] = []
        try:
            from factory.video_eval import load_eval_report

            eval_report_data = load_eval_report(pdir)
        except Exception:
            eval_report_data = None
        try:
            from factory.eval_repair import load_repair_history

            eval_repair_history_data = list(load_repair_history(pdir))[-5:]
        except Exception:
            eval_repair_history_data = []
        harness_history_data: List[Dict[str, Any]] = []
        try:
            from factory.harness import load_harness_history

            harness_history_data = list(load_harness_history(pdir))[-3:]
        except Exception:
            harness_history_data = []

        return {
            "slug": slug,
            "project_type": proj_meta["project_type"],
            "skill_id": proj_meta["skill_id"],
            "skill_mode": proj_meta["skill_mode"],
            "launch_config": _load_launch_config(pdir),
            "director_plan": _load_director_plan_safe(pdir),
            "manifest_summary": manifest_summary,
            "is_ppt_deck": is_ppt_deck,
            "ppt_meta": ppt_meta,
            "asset_version": asset_version,
            "inputs": inputs_files,
            "slides": slides,
            "ingested_context": ctx_path.read_text(encoding="utf-8") if ctx_path.is_file() else "",
            "script": script_data,
            "script_yaml": script_yaml,
            "script_error": script_error,
            "script_preview": preview_path.read_text(encoding="utf-8") if preview_path.is_file() else "",
            "has_polish_backup": backup_path.is_file(),
            "outputs": outputs,
            **delivery,
            "cards_pack": cards_pack,
            "qa_report": qa_report,
            "eval_report": eval_report_data,
            "eval_repair_history": eval_repair_history_data,
            "harness_history": harness_history_data,
            "visual_critic": visual_critic_data,
            "series": series_data,
            "preflight": preflight,
            "scene_diagnostics": scene_diagnostics,
            "needs_attention_count": needs_attention_count,
            "needs_attention_scene_ids": needs_attention_scene_ids,
            "latest_job": jobs.latest_for_slug(slug, pdir),
            "active_director_task": _active_director_task(slug),
            "stage_state": stage_state,
        }

    @app.errorhandler(ValueError)
    def handle_value_error(exc: ValueError):
        _log_api("WARN", "system", f"请求参数错误: {exc}", detail={"path": request.path, "method": request.method})
        return jsonify({"error": str(exc)}), 400

    @app.errorhandler(FileNotFoundError)
    def handle_not_found(exc: FileNotFoundError):
        _log_api("WARN", "system", f"资源未找到: {exc}", detail={"path": request.path, "method": request.method})
        return jsonify({"error": str(exc)}), 404

    @app.errorhandler(PermissionError)
    def handle_permission_error(exc: PermissionError):
        _log_api("WARN", "system", f"访问被拒绝: {exc}", detail={"path": request.path, "method": request.method})
        return jsonify({"error": str(exc)}), 403

    @app.errorhandler(KeyError)
    def handle_key_error(exc: KeyError):
        msg = exc.args[0] if exc.args else str(exc)
        _log_api("WARN", "system", f"目标不存在: {msg}", detail={"path": request.path, "method": request.method})
        return jsonify({"error": str(msg)}), 404

    @app.get("/")
    def index():
        return send_from_directory(static_dir, "index.html")

    @app.get("/favicon.ico")
    def favicon():
        return ("", 204)

    @app.get("/stage/<path:subpath>")
    def serve_stage(subpath: str):
        target = (stage_dir / subpath).resolve()
        if not target.is_relative_to(stage_dir.resolve()) or not target.is_file():
            return jsonify({"error": "未找到舞台资源"}), 404
        return send_file(target)

    @app.get("/api/status")
    def api_status():
        cfg = _cfg()
        qwen_key, qwen_key_source = resolve_dashscope_api_key(cfg)
        live_slugs = [d.name for d in _iter_project_dirs()]
        task_stats = jobs.task_stats(allowed_slugs=live_slugs)
        log_stats = ops_logger.query(limit=0)["stats"]
        return jsonify(
            {
                "ffmpeg": bool(shutil.which("ffmpeg")),
                "ffprobe": bool(shutil.which("ffprobe")),
                "chrome": CHROME_MAC_PATH.exists(),
                "libreoffice": bool(shutil.which("soffice") or shutil.which("libreoffice")),
                "polish": detect_polish_backend(cfg),
                "polish_styles": POLISH_STYLES,
                "active_job": jobs.active_job(),
                "task_stats": task_stats,
                "error_logs_count": int(log_stats.get("ERROR", 0)),
                "qwen_key_detected": bool(qwen_key),
                "qwen_key_source": qwen_key_source,
            }
        )

    @app.get("/api/dashboard")
    def api_dashboard():
        cfg = _cfg()
        projects = _collect_project_summaries()
        delivered_projects = sum(
            1 for p in projects
            if p.get("has_video")
            and p.get("qa_passed") is not False
            and p.get("video_status") != "stale"
            and p.get("qa_status") != "stale"
        )
        live_slugs = [p["slug"] for p in projects]
        task_stats = jobs.task_stats(allowed_slugs=live_slugs)
        log_summary = ops_logger.query(limit=0)
        log_stats = log_summary["stats"]
        live_slug_set = set(live_slugs)
        if not live_slug_set:
            active_error_logs_count = 0
        else:
            err_entries = ops_logger.query(level="ERROR", limit=5000).get("items") or []
            active_error_logs_count = sum(
                1 for entry in err_entries if str(entry.get("project") or "") in live_slug_set
            )
        skills = list_skills(_skills_root())
        qwen_key, qwen_key_source = resolve_dashscope_api_key(cfg)
        return jsonify(
            {
                "kpis": {
                    "total_projects": len(projects),
                    "delivered_projects": delivered_projects,
                    "running_tasks": int(task_stats.get("active", 0)),
                    "error_logs_count": int(log_stats.get("ERROR", 0)),
                    "active_error_logs_count": active_error_logs_count,
                    "skills_count": len(skills),
                },
                "task_stats": task_stats,
                "log_stats": log_stats,
                "recent_projects": projects[:8],
                "recent_tasks": jobs.list_tasks(allowed_slugs=live_slugs, limit=10),
                "env": {
                    "ffmpeg": bool(shutil.which("ffmpeg")),
                    "ffprobe": bool(shutil.which("ffprobe")),
                    "chrome": CHROME_MAC_PATH.exists(),
                    "libreoffice": bool(shutil.which("soffice") or shutil.which("libreoffice")),
                    "polish": detect_polish_backend(cfg),
                    "qwen_key_detected": bool(qwen_key),
                    "qwen_key_source": qwen_key_source,
                },
                "active_job": jobs.active_job(),
                "polish_styles": POLISH_STYLES,
            }
        )

    @app.get("/api/projects")
    def api_list_projects():
        return jsonify({"projects": _collect_project_summaries()})

    @app.post("/api/projects/recommend-defaults")
    def api_recommend_project_defaults():
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValueError("请求体必须为 JSON 对象")
        raw_files = body.get("filenames")
        if raw_files is None:
            raw_files = body.get("files") or []
        filenames = [str(f).strip() for f in raw_files if str(f or "").strip()] if isinstance(raw_files, list) else []
        intent = str(body.get("intent") or "").strip()
        has_notes = bool(body.get("has_notes"))
        req_aspect = str(body.get("aspect_ratio") or "").strip()
        if req_aspect not in ("", "16:9", "9:16"):
            req_aspect = ""

        rec = recommend_skill(
            {
                "files": filenames,
                "intent": intent,
                "has_notes": has_notes,
                "aspect_ratio": req_aspect,
            },
            root_dir=_skills_root(),
        )
        skill_id = rec["skill_id"]
        exts = {Path(f).suffix.lower().lstrip(".") for f in filenames if Path(f).suffix}
        intent_l = intent.lower()

        if (exts & {"pptx", "ppt"}) or skill_id == "ppt-lecture":
            project_type = "ppt"
        elif exts & {"md", "markdown", "txt"}:
            project_type = "markdown"
        elif exts & {"pdf", "docx", "doc", "html", "htm"}:
            project_type = "document"
        elif intent_l:
            project_type = "markdown"
        else:
            project_type = "ppt"

        is_motion_intent = skill_id == "editorial-motion" or any(
            kw in intent_l for kw in ("极简动效", "信息动效", "stormzhang", "3:4", "视觉隐喻", "小红书动效")
        )
        is_blueprint = any(kw in intent_l for kw in ("架构", "蓝图", "blueprint", "系统设计", "拓扑", "协议", "源码", "工程图"))
        is_portrait_intent = any(kw in intent_l for kw in ("竖屏", "9:16", "视频号", "小红书", "抖音", "reels", "shorts"))
        is_editorial_intent = skill_id == "editorial-science" or any(
            kw in intent_l for kw in ("杂志", "纸感", "editorial", "暖纸", "科普", "热点")
        )

        if req_aspect:
            aspect_ratio = req_aspect
        elif is_motion_intent:
            aspect_ratio = "3:4"
        elif skill_id == "editorial-science" or is_portrait_intent:
            aspect_ratio = "9:16"
        else:
            aspect_ratio = "16:9"

        if skill_id != "ppt-lecture" and is_motion_intent:
            theme = "editorial-motion"
        elif is_blueprint:
            theme = "blueprint-tech"
        elif skill_id != "ppt-lecture" and is_editorial_intent:
            theme = "editorial-paper"
        elif any(kw in intent_l for kw in ("浅色", "商务", "light", "汇报")):
            theme = "biz-light"
        elif "暖色" in intent_l:
            theme = "warm-paper"
        else:
            theme = "tech-dark"

        title_seed = Path(filenames[0]).stem if filenames else intent
        title_hint = title_seed.strip()[:32] if title_seed.strip() else "未命名视频项目"
        suggested_slug = _suggest_slug(title_seed or (f"{skill_id}-ep01" if skill_id else "video-project"))

        return jsonify(
            {
                "suggested_slug": suggested_slug,
                "title_hint": title_hint,
                "project_type": project_type,
                "skill_id": skill_id,
                "skill_reason": rec["reason"],
                "aspect_ratio": aspect_ratio,
                "theme": theme,
                "alternatives": rec["alternatives"],
            }
        )

    @app.post("/api/projects/<slug>/impact-preview")
    def api_project_impact_preview(slug: str):
        pdir = _project_dir(slug, must_exist=True)
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValueError("请求体必须为 JSON 对象")
        candidate: Optional[Dict[str, Any]] = None
        if "script" in body and isinstance(body["script"], dict):
            candidate = body["script"]
        elif "yaml" in body and isinstance(body["yaml"], str):
            try:
                parsed = yaml.safe_load(body["yaml"])
            except yaml.YAMLError as exc:
                raise ValueError(f"YAML 格式无法解析: {exc}") from exc
            if isinstance(parsed, dict):
                candidate = parsed
        if not isinstance(candidate, dict) or not isinstance(candidate.get("scenes"), list):
            raise ValueError("请提供合法的候选脚本 script 对象（须包含 scenes 数组）")

        saved_script: Optional[Dict[str, Any]] = None
        script_path = pdir / "script.yaml"
        if script_path.is_file():
            try:
                saved_script = load_script(script_path).model_dump()
            except Exception:
                try:
                    raw_saved = yaml.safe_load(script_path.read_text(encoding="utf-8"))
                    saved_script = raw_saved if isinstance(raw_saved, dict) else None
                except Exception:
                    saved_script = None

        manifest = load_project_manifest(pdir)
        nlock = (manifest or {}).get("narration_lock") if isinstance(manifest, dict) else None
        stage_state = compute_stage_state(pdir)
        return jsonify(
            _compute_impact_preview(
                pdir,
                saved_script,
                candidate,
                stage_state=stage_state,
                narration_lock=nlock,
            )
        )

    @app.post("/api/projects")
    def api_create_project():
        t0 = time.monotonic()
        body = request.get_json(silent=True) or {}
        slug = str(body.get("slug") or "").strip()
        project_type = str(body.get("project_type") or "ppt").strip().lower()
        if project_type not in PROJECT_TYPE_DEFAULT_SKILL:
            raise ValueError("project_type 仅支持 ppt、markdown 或 document")
        raw_skill = str(body.get("skill_id") or "").strip()
        skill_mode = "auto" if (not raw_skill or raw_skill.lower() == "auto") else "manual"
        raw_launch = body.get("launch_config") if isinstance(body.get("launch_config"), dict) else {}
        inline_launch = {k: body[k] for k in LAUNCH_CONFIG_KEYS if k in body}
        merged_launch = {**inline_launch, **raw_launch}
        launch_cfg = _normalize_launch_config(merged_launch) if merged_launch else None
        if not slug:
            slug = _generate_unique_slug(
                projects_root,
                title=str(body.get("title") or ""),
                focus_brief=str((launch_cfg or {}).get("focus_brief") or body.get("focus_brief") or body.get("intent") or ""),
                filename=str(body.get("filename") or ""),
            )
        pdir = _project_dir(slug, must_exist=False)
        if pdir.exists():
            _log_api("WARN", "system", f"创建项目失败：项目 '{slug}' 已存在", project=slug, t0=t0)
            return jsonify({"error": f"项目 '{slug}' 已存在"}), 409
        (pdir / "inputs").mkdir(parents=True, exist_ok=True)
        meta = _save_project_meta(pdir, project_type, raw_skill, skill_mode=skill_mode)
        if launch_cfg is not None:
            _save_launch_config(pdir, launch_cfg)
        ingest_project_inputs(pdir)
        _log_api(
            "INFO",
            "system",
            f"创建视频项目: {slug}（type={project_type}, skill={meta['skill_id']}）",
            project=slug,
            t0=t0,
            detail={**meta, **({"launch_config": launch_cfg} if launch_cfg is not None else {})},
        )
        return jsonify(_project_detail(pdir)), 201

    @app.route("/api/projects/<slug>/launch-config", methods=["PUT", "POST"])
    def api_update_launch_config(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValueError("请求体必须为 JSON 对象")
        raw_patch = body.get("launch_config") if isinstance(body.get("launch_config"), dict) else body
        sync_script = True if "sync_script" not in body else _is_truthy(body.get("sync_script"))
        existing = _load_launch_config(pdir)
        updated = _save_launch_config(pdir, _normalize_launch_config(raw_patch, existing=existing))

        # Optional skill_id update so Project Settings drawer acts as a single SSOT
        proj_meta = _load_project_meta(pdir)
        if "skill_id" in raw_patch:
            raw_sid = str(raw_patch.get("skill_id") or "").strip()
            smode = "auto" if (not raw_sid or raw_sid.lower() == "auto") else "manual"
            proj_meta = _save_project_meta(pdir, proj_meta["project_type"], raw_sid, skill_mode=smode)

        # Sync non-spoken meta fields into script.yaml while strictly preserving narration_lock
        script_synced = False
        script_path = pdir / "script.yaml"
        if sync_script and script_path.is_file():
            try:
                script_obj = load_script(script_path)
            except Exception:
                script_obj = None
            if script_obj is not None:
                dirty = False
                if "theme" in raw_patch:
                    eff_theme = (
                        _resolve_auto_theme(updated.get("focus_brief", ""), proj_meta["skill_id"])
                        if updated["theme"] == "auto"
                        else updated["theme"]
                    )
                    if script_obj.meta.theme != eff_theme:
                        script_obj.meta.theme = eff_theme
                        dirty = True
                if "aspect_ratio" in raw_patch and script_obj.meta.aspect_ratio != updated["aspect_ratio"]:
                    script_obj.meta.aspect_ratio = updated["aspect_ratio"]
                    dirty = True
                if "fps" in raw_patch and updated.get("fps") in LAUNCH_FPS_OPTIONS and script_obj.meta.fps != updated["fps"]:
                    script_obj.meta.fps = int(updated["fps"])
                    dirty = True
                if "bgm" in raw_patch and script_obj.meta.bgm != updated["bgm"]:
                    script_obj.meta.bgm = updated["bgm"]
                    dirty = True
                if "bgm_volume" in raw_patch and abs(script_obj.meta.bgm_volume - updated["bgm_volume"]) > 1e-6:
                    script_obj.meta.bgm_volume = updated["bgm_volume"]
                    dirty = True
                if "sfx" in raw_patch and script_obj.meta.sfx != updated["sfx"]:
                    script_obj.meta.sfx = updated["sfx"]
                    dirty = True
                if "target_duration_sec" in raw_patch and script_obj.meta.target_duration_sec != updated["target_duration_sec"]:
                    script_obj.meta.target_duration_sec = updated["target_duration_sec"]
                    dirty = True
                if "transition" in raw_patch and raw_patch["transition"] is not None:
                    tr = str(raw_patch["transition"]).strip().lower()
                    if tr not in _ALLOWED_TRANSITIONS:
                        raise ValueError(f"不支持的切页转场 '{tr}'")
                    if script_obj.meta.transition != tr:
                        script_obj.meta.transition = tr
                        dirty = True
                if dirty:
                    save_script(script_obj, script_path)
                    render_script_preview(script_obj, pdir / "script_preview.md")
                    script_synced = True

        _log_api(
            "INFO",
            "system",
            f"更新项目制片预设: {slug}",
            project=slug,
            t0=t0,
            detail={**updated, "script_synced": script_synced},
        )
        return jsonify(_project_detail(pdir))

    @app.put("/api/projects/<slug>/meta")
    def api_update_project_meta(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValueError("请求体必须为 JSON 对象")
        current = _load_project_meta(pdir)
        project_type = str(body.get("project_type") or current["project_type"]).strip().lower()
        if project_type not in PROJECT_TYPE_DEFAULT_SKILL:
            raise ValueError("project_type 仅支持 ppt、markdown 或 document")
        if "skill_id" in body:
            raw_sid = str(body.get("skill_id") or "").strip()
            skill_mode = "auto" if (not raw_sid or raw_sid.lower() == "auto") else "manual"
            skill_id = raw_sid
        else:
            skill_id = PROJECT_TYPE_DEFAULT_SKILL[project_type]
            skill_mode = "auto"
        meta = _save_project_meta(pdir, project_type, skill_id, skill_mode=skill_mode)
        _log_api("INFO", "system", f"更新项目类型配置: {slug}", project=slug, t0=t0, detail=meta)
        return jsonify(_project_detail(pdir))

    @app.post("/api/projects/<slug>/save-markdown")
    def api_save_markdown(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValueError("请求体必须为 JSON 对象")
        raw_filename = str(body.get("filename") or "content.md").strip()
        if (
            not raw_filename
            or "/" in raw_filename
            or "\\" in raw_filename
            or ".." in raw_filename
            or raw_filename.startswith(".")
        ):
            raise ValueError(f"非法文件名: {raw_filename}")
        safe_name = _sanitize_filename(raw_filename, MARKDOWN_SAVE_EXTS)
        content = body.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Markdown 内容不能为空")
        inputs_dir = pdir / "inputs"
        inputs_dir.mkdir(parents=True, exist_ok=True)
        dst = (inputs_dir / safe_name).resolve()
        if not dst.is_relative_to(inputs_dir.resolve()):
            raise ValueError("保存文件名非法")
        with script_write_lock(pdir):
            _replace_file_atomically(dst, lambda staged: staged.write_text(content, encoding="utf-8"))
        ingest_project_inputs(pdir)
        refresh_project_manifest(pdir, skills_root=_skills_root())
        rel_path = dst.relative_to(pdir).as_posix()
        _log_api(
            "INFO",
            "ingest",
            f"保存 Markdown 素材: {safe_name}",
            project=slug,
            t0=t0,
            detail={"filename": safe_name, "path": rel_path, "chars": len(content)},
        )
        detail = _project_detail(pdir)
        detail["saved_file"] = rel_path
        return jsonify(detail)

    @app.get("/api/projects/<slug>")
    def api_get_project(slug: str):
        pdir = _project_dir(slug, must_exist=True)
        return jsonify(_project_detail(pdir))

    @app.get("/api/projects/<slug>/manifest")
    def api_get_project_manifest(slug: str):
        pdir = _project_dir(slug, must_exist=True)
        return jsonify(_inspect_manifest_readonly(pdir))

    @app.post("/api/projects/<slug>/manifest/rebaseline")
    def api_rebaseline_project_manifest(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        rebaseline_project_manifest(pdir, skills_root=_skills_root())
        result = _inspect_manifest_readonly(pdir)
        _log_api(
            "INFO",
            "ingest",
            f"确认并更新源文件哈希基线: {slug}（共 {len(result.get('sources') or [])} 个文件）",
            project=slug,
            t0=t0,
            detail={"sources_count": len(result.get("sources") or [])},
        )
        return jsonify(result)

    @app.delete("/api/projects/<slug>")
    def api_delete_project(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        if jobs.is_slug_active(slug):
            _log_api("WARN", "system", f"拒绝删除正在运行的项目: {slug}", project=slug, t0=t0)
            return jsonify({"error": f"任务 '{slug}' 正在录制中，请先取消录制后再删除。"}), 409
        shutil.rmtree(pdir)
        jobs.purge_slug(slug)
        store = jobs.get_store()
        if store is not None:
            store.delete_project_summary(slug)
        _log_api("INFO", "system", f"删除视频项目: {slug}", project=slug, t0=t0)
        return jsonify({"deleted": slug})

    @app.post("/api/projects/<slug>/stages/confirm")
    def api_confirm_stage(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        body = request.get_json(silent=True) or {}
        stage = str(body.get("stage") or "").strip()
        if not stage:
            raise ValueError("请提供要确认的阶段名称 stage（如 script 或 voice）")
        state = confirm_stage(pdir, stage)
        _log_api(
            "INFO",
            "system",
            f"确认项目阶段: {stage}",
            project=slug,
            t0=t0,
            detail={"stage": stage, "current_stage": state["current_stage"], "can_build": state["can_build"]},
        )
        return jsonify(_project_detail(pdir))

    @app.post("/api/projects/<slug>/stages/reset")
    def api_reset_stage(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        body = request.get_json(silent=True) or {}
        from_stage = str(body.get("from_stage") or body.get("stage") or "").strip()
        if not from_stage:
            raise ValueError("请提供要重置的起始阶段名称 from_stage（如 script 或 voice）")
        state = reset_downstream(pdir, from_stage)
        _log_api(
            "WARN",
            "system",
            f"重置项目下游阶段: from={from_stage}",
            project=slug,
            t0=t0,
            detail={"from_stage": from_stage, "current_stage": state["current_stage"], "can_build": state["can_build"]},
        )
        return jsonify(_project_detail(pdir))

    @app.post("/api/projects/<slug>/upload")
    def api_upload_inputs(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        files = request.files.getlist("files") or request.files.getlist("file")
        if not files:
            raise ValueError("请选择至少一个要上传的文档或图片文件")
        inputs_dir = pdir / "inputs"
        inputs_dir.mkdir(parents=True, exist_ok=True)
        saved: List[str] = []
        for f in files:
            if not f or not f.filename:
                continue
            safe_name = _sanitize_filename(f.filename, UPLOAD_DOC_IMG_EXTS)
            dst = (inputs_dir / safe_name).resolve()
            if not dst.is_relative_to(inputs_dir.resolve()):
                raise ValueError("上传文件名非法")
            with script_write_lock(pdir):
                _replace_file_atomically(dst, f.save)
            saved.append(dst.relative_to(pdir).as_posix())
        if not saved:
            raise ValueError("未接收到有效文件")
        ingest_project_inputs(pdir)
        _log_api(
            "INFO",
            "ingest",
            f"上传素材完成（共 {len(saved)} 个文件）",
            project=slug,
            t0=t0,
            detail={"uploaded": saved},
        )
        detail = _project_detail(pdir)
        detail["uploaded"] = saved
        return jsonify(detail)

    @app.post("/api/projects/<slug>/import-url")
    def api_import_url(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValueError("请求体必须为 JSON 对象")
        url = str(body.get("url") or "").strip()
        if not url:
            raise ValueError("请输入要抓取的文章网页链接（http:// 或 https://）")
        from factory.web_extract import fetch_and_extract_url

        try:
            extracted = fetch_and_extract_url(url, pdir)
        except ValueError as exc:
            _log_api("WARN", "ingest", f"网页抓取被拒绝: {exc}", project=slug, t0=t0, detail={"url": url})
            return jsonify({"error": str(exc)}), 400
        except Exception as exc:
            _log_api("ERROR", "ingest", f"网页抓取失败: {exc}", project=slug, t0=t0, detail={"url": url})
            return jsonify({"error": f"网页抓取失败：{exc}"}), 502

        ingest_project_inputs(pdir)
        refresh_project_manifest(pdir, skills_root=_skills_root())
        _log_api(
            "INFO",
            "ingest",
            f"网页正文抽取完成: {extracted.get('title') or url}",
            project=slug,
            t0=t0,
            detail={
                "url": extracted.get("url") or url,
                "saved_file": extracted.get("saved_file"),
                "backend": extracted.get("backend"),
            },
        )
        detail = _project_detail(pdir)
        detail["extracted"] = {
            "title": extracted.get("title", ""),
            "authors": extracted.get("authors") or [],
            "published_at": extracted.get("published_at", ""),
            "saved_file": extracted.get("saved_file", ""),
            "backend": extracted.get("backend", ""),
            "url": extracted.get("url") or url,
        }
        return jsonify(detail)

    @app.post("/api/projects/<slug>/export-cards")
    def api_export_cards(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        if not (pdir / "script.yaml").is_file():
            raise FileNotFoundError("当前项目还没有 script.yaml，请先导入素材或生成分镜脚本")
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValueError("请求体必须为 JSON 对象")
        aspect = str(body.get("aspect") or "3:4").strip()
        if aspect not in ("3:4", "9:16", "16:9"):
            raise ValueError("aspect 仅支持 3:4、9:16 或 16:9")
        if _wants_async(body):
            from factory.card_export import prepare_knowledge_cards, publish_knowledge_cards

            def _worker(emit_progress, check_cancel):
                check_cancel()
                emit_progress(10, "渲染图文卡", f"正在渲染 {aspect} 图文卡", step=1)
                return prepare_knowledge_cards(pdir, stage_dir, aspect=aspect, check_cancelled=check_cancel)

            task = jobs.submit_task(
                "card_export",
                slug,
                f"导出图文卡 · {slug}",
                _worker,
                project_dir=pdir,
                publish=publish_knowledge_cards,
            )
            return jsonify(task), 202
        from factory.card_export import export_knowledge_cards

        result = export_knowledge_cards(pdir, stage_dir, aspect=aspect)
        _log_api(
            "INFO",
            "render",
            f"导出封面与图文卡完成（{aspect}，共 {result.get('count', 0)} 张）",
            project=slug,
            t0=t0,
            detail={"aspect": aspect, "count": result.get("count", 0), "zip_path": result.get("zip_path")},
        )
        return jsonify(result)

    @app.get("/api/series/presets")
    def api_series_presets():
        from factory.series import SERIES_VARIANT_PRESETS

        return jsonify({"presets": SERIES_VARIANT_PRESETS})

    @app.get("/api/projects/<slug>/series")
    def api_get_project_series(slug: str):
        _project_dir(slug, must_exist=True)
        from factory.series import get_project_series

        return jsonify({"series": get_project_series(root_dir, slug)})

    @app.post("/api/projects/<slug>/derive-series")
    def api_derive_series(slug: str):
        t0 = time.monotonic()
        _project_dir(slug, must_exist=True)
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValueError("请求体必须为 JSON 对象")
        raw_variants = body.get("variants")
        if not isinstance(raw_variants, list) or not [v for v in raw_variants if str(v).strip()]:
            raise ValueError("请至少选择一个衍生版本（variants 不能为空）")
        variants = [str(v).strip() for v in raw_variants if str(v).strip()]
        mode = str(body.get("mode") or "auto").strip().lower()
        if mode not in ("auto", "rule"):
            raise ValueError("mode 仅支持 auto 或 rule")
        generate_scripts = bool(body.get("generate_scripts", True))
        from factory.series import derive_series_variants

        result = derive_series_variants(
            root_dir,
            slug,
            variants,
            config=_cfg(),
            generate_scripts=generate_scripts,
            mode=mode,
        )
        _log_api(
            "INFO",
            "system",
            f"已衍生 {len(result.get('created') or [])} 个系列版本：{', '.join(variants)}",
            project=slug,
            t0=t0,
            detail={"series_id": result.get("series_id"), "variants": variants, "mode": mode},
        )
        return jsonify(result), 201

    @app.post("/api/projects/<slug>/visual-critic")
    def api_visual_critic(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        if not (pdir / "script.yaml").is_file():
            raise FileNotFoundError("当前项目还没有 script.yaml，请先导入素材或生成分镜脚本")
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValueError("请求体必须为 JSON 对象")
        use_vlm = bool(body.get("use_vlm", True))
        from factory.visual_critic import critique_contact_sheet

        report = critique_contact_sheet(pdir, config=_cfg(), use_vlm=use_vlm)
        _log_api(
            "INFO",
            "qa",
            f"视觉审美巡检完成：{report.get('score', '-')} 分（{report.get('mode', 'heuristic')}）",
            project=slug,
            t0=t0,
            detail={"score": report.get("score"), "mode": report.get("mode"), "suggestions": len(report.get("suggestions") or [])},
        )
        return jsonify(report)

    @app.get("/api/projects/<slug>/eval")
    def api_get_video_eval(slug: str):
        pdir = _project_dir(slug, must_exist=True)
        from factory.eval_repair import load_repair_history
        from factory.video_eval import load_eval_report

        report = load_eval_report(pdir)
        history = list(load_repair_history(pdir))
        return jsonify(
            {
                "exists": report is not None,
                "report": report,
                "repair_history": history,
            }
        )

    @app.post("/api/projects/<slug>/eval")
    def api_run_video_eval(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValueError("请求体必须为 JSON 对象")
        use_vlm = _is_truthy(body.get("use_vlm", False))
        enable_asr = _is_truthy(body.get("enable_asr", False))
        enable_ocr = True if "enable_ocr" not in body else _is_truthy(body.get("enable_ocr"))
        expect_audio = True if "expect_audio" not in body else _is_truthy(body.get("expect_audio"))
        ref_audio: Optional[Path] = None
        raw_ref = str(body.get("reference_audio_path") or "").strip()
        if raw_ref:
            cand = (pdir / raw_ref).resolve() if not Path(raw_ref).is_absolute() else Path(raw_ref).resolve()
            if not cand.is_relative_to(pdir.resolve()):
                raise ValueError("参考音频路径必须位于当前项目目录内")
            ref_audio = cand

        from factory.eval_repair import load_repair_history
        from factory.video_eval import evaluate_project

        cfg = _cfg()
        eval_kwargs: Dict[str, Any] = {
            "config": cfg,
            "use_vlm": use_vlm,
            "reference_audio_path": ref_audio,
            "expect_audio": expect_audio,
            "write_report": True,
        }
        try:
            sig_params = inspect.signature(evaluate_project).parameters
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values())
            if has_var_kw or "enable_asr" in sig_params:
                eval_kwargs["enable_asr"] = enable_asr
            if has_var_kw or "enable_ocr" in sig_params:
                eval_kwargs["enable_ocr"] = enable_ocr
        except (TypeError, ValueError):
            eval_kwargs["enable_asr"] = enable_asr
            eval_kwargs["enable_ocr"] = enable_ocr

        if _wants_async(body):
            def _worker(emit_progress, check_cancel):
                check_cancel()
                emit_progress(15, "程序化检查", "正在解码成片并执行音轨、字幕、动态与 X-Ray 独立校验...", step=1)
                report = evaluate_project(
                    pdir,
                    **eval_kwargs,
                )
                check_cancel()
                emit_progress(
                    100,
                    "评审完成",
                    f"独立交付评审完成：{report.get('deliverable_status')}（问题 {len(report.get('issues') or [])} 项）",
                    step=3,
                )
                return {
                    "deliverable_status": report.get("deliverable_status"),
                    "technical_gate": report.get("technical_gate"),
                    "has_blocking_failure": bool(report.get("has_blocking_failure")),
                    "issue_count": len(report.get("issues") or []),
                }

            task = jobs.submit_task(
                "video_eval",
                slug,
                f"独立交付评审 · {slug}",
                _worker,
                project_dir=pdir,
                total_steps=3,
            )
            _log_api(
                "INFO",
                "qa",
                f"已启动独立交付评审后台任务（use_vlm={use_vlm}, enable_asr={enable_asr}, enable_ocr={enable_ocr}）",
                project=slug,
                job_id=task.get("id", ""),
                t0=t0,
            )
            return jsonify(task), 202

        report = evaluate_project(
            pdir,
            **eval_kwargs,
        )
        _log_api(
            "INFO",
            "qa",
            f"独立交付评审完成：{report.get('deliverable_status')}（问题 {len(report.get('issues') or [])} 项）",
            project=slug,
            t0=t0,
            detail={
                "deliverable_status": report.get("deliverable_status"),
                "has_blocking_failure": bool(report.get("has_blocking_failure")),
                "issue_count": len(report.get("issues") or []),
                "use_vlm": use_vlm,
                "enable_asr": enable_asr,
                "enable_ocr": enable_ocr,
            },
        )
        return jsonify(
            {
                "exists": True,
                "report": report,
                "repair_history": list(load_repair_history(pdir)),
                "project": _project_detail(pdir),
            }
        )

    @app.post("/api/projects/<slug>/eval/repair")
    def api_repair_video_eval(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValueError("请求体必须为 JSON 对象")

        raw_issue_ids = body.get("issue_ids")
        issue_ids = [str(x).strip() for x in raw_issue_ids if str(x).strip()] if isinstance(raw_issue_ids, list) else None
        raw_scene_ids = body.get("scene_ids")
        scene_ids = [str(x).strip() for x in raw_scene_ids if str(x).strip()] if isinstance(raw_scene_ids, list) else None
        try:
            max_rounds = max(1, min(2, int(body.get("max_rounds") or 2)))
        except (TypeError, ValueError) as exc:
            raise ValueError("max_rounds 必须为整数（1 或 2）") from exc
        allow_llm = True if "allow_llm" not in body else _is_truthy(body.get("allow_llm"))
        skip_clean = None if "skip_clean" not in body or body.get("skip_clean") is None else _is_truthy(body.get("skip_clean"))
        sync_mode = _is_truthy(body.get("sync")) or _is_truthy(request.args.get("sync"))

        from factory.eval_repair import repair_eval_issues

        cfg = _cfg()
        if sync_mode:
            result = repair_eval_issues(
                pdir,
                config=cfg,
                issue_ids=issue_ids,
                scene_ids=scene_ids,
                max_rounds=max_rounds,
                skip_clean=skip_clean,
                allow_llm=allow_llm,
            )
            _log_api(
                "INFO",
                "qa",
                f"局部精准修复完成：{result.get('before_status')} -> {result.get('after_status')}（重渲 {len(result.get('rerendered_scenes') or [])} 幕）",
                project=slug,
                t0=t0,
                detail={
                    "repaired_scenes": result.get("repaired_scenes"),
                    "preserved_scenes": result.get("preserved_scenes"),
                    "rerendered_scenes": result.get("rerendered_scenes"),
                    "resolved_issue_ids": result.get("resolved_issue_ids"),
                    "remaining_issue_ids": result.get("remaining_issue_ids"),
                },
            )
            return jsonify(result), 200

        def _worker(emit_progress, check_cancel):
            def _on_prog(cur: int, tot: int, msg: str) -> None:
                pct = int(round((cur / max(1, tot)) * 95))
                emit_progress(max(5, pct), "局部精准修复", msg, step=cur)

            res = repair_eval_issues(
                pdir,
                config=cfg,
                issue_ids=issue_ids,
                scene_ids=scene_ids,
                max_rounds=max_rounds,
                skip_clean=skip_clean,
                allow_llm=allow_llm,
                on_progress=_on_prog,
                check_cancelled=check_cancel,
            )
            emit_progress(
                100,
                "修复完成",
                f"局部修复完成：{res.get('before_status')} -> {res.get('after_status')}（保留 {len(res.get('preserved_scenes') or [])} 幕 · 重渲 {len(res.get('rerendered_scenes') or [])} 幕）",
                step=max_rounds * 2,
            )
            return res

        task = jobs.submit_task(
            "eval_repair",
            slug,
            f"局部精准修复 · {slug}",
            _worker,
            project_dir=pdir,
            total_steps=max_rounds * 2,
        )
        _log_api(
            "INFO",
            "qa",
            f"已提交局部精准修复任务（issues={issue_ids or 'auto'}, scenes={scene_ids or 'auto'}）",
            project=slug,
            job_id=task.get("id", ""),
            t0=t0,
        )
        return jsonify(task), 202

    @app.post("/api/projects/<slug>/eval/review")
    def api_review_video_eval(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValueError("请求体必须为 JSON 对象")
        decision = str(body.get("decision") or "").strip().upper()
        if decision not in ("ACCEPTED", "REJECTED", "REVIEW_REQUIRED"):
            raise ValueError("decision 仅支持 ACCEPTED、REJECTED 或 REVIEW_REQUIRED")
        reviewer = str(body.get("reviewer") or "human").strip()[:80] or "human"
        notes = str(body.get("notes") or "").strip()[:1000]
        raw_rework = body.get("rework_minutes")
        rework_minutes: Optional[float] = None
        if raw_rework is not None and str(raw_rework).strip() != "":
            try:
                rework_minutes = float(raw_rework)
            except (TypeError, ValueError) as exc:
                raise ValueError("rework_minutes 必须为非负数字") from exc
            if rework_minutes < 0:
                raise ValueError("rework_minutes 不能为负数")
        force_override = _is_truthy(body.get("force_override_blocker", False))

        from factory.video_eval import load_eval_report, record_human_review

        existing = load_eval_report(pdir)
        if existing is None:
            raise FileNotFoundError("尚未生成独立评审报告，请先运行独立交付评审")
        if decision == "ACCEPTED" and bool(existing.get("has_blocking_failure")) and not force_override:
            return (
                jsonify(
                    {
                        "error": "存在 P0 阻断缺陷，不能通过人工验收（请先修复阻断问题，或显式确认覆盖）",
                        "blocking_issue_ids": existing.get("blocking_issue_ids") or [],
                        "report": existing,
                    }
                ),
                409,
            )
        try:
            updated = record_human_review(
                pdir,
                decision=decision,
                reviewer=reviewer,
                notes=notes,
                rework_minutes=rework_minutes,
                force_override_blocker=force_override,
            )
        except Exception as exc:
            if exc.__class__.__name__ == "EvalBlockerError" or (
                isinstance(exc, ValueError)
                and decision == "ACCEPTED"
                and not force_override
                and ("阻断" in str(exc) or "block" in str(exc).lower())
            ):
                return jsonify({"error": str(exc), "report": existing}), 409
            raise

        _log_api(
            "INFO",
            "qa",
            f"已记录人工验收结论：{decision}",
            project=slug,
            t0=t0,
            detail={"decision": decision, "reviewer": reviewer, "rework_minutes": rework_minutes},
        )
        return jsonify({"ok": True, "report": updated, "project": _project_detail(pdir)})

    @app.post("/api/projects/<slug>/upload-slide-video")
    def api_upload_slide_video(slug: str):
        import subprocess

        pdir = _project_dir(slug, must_exist=True)
        f = request.files.get("file")
        if not f or not f.filename:
            raise ValueError("请选择要上传的单页动画视频（支持 .mp4 / .mov / .webm）")
        scene_id = re.sub(r"[^A-Za-z0-9_-]", "", str(request.form.get("scene_id") or "scene")) or "scene"
        safe_name = _sanitize_filename(f.filename, VIDEO_EXTS)
        vid_dir = pdir / "work" / "slide_videos"
        vid_dir.mkdir(parents=True, exist_ok=True)
        dst = (vid_dir / f"{scene_id}_{safe_name}").resolve()
        if not dst.is_relative_to(vid_dir.resolve()):
            raise ValueError("视频文件名非法")
        _replace_file_atomically(dst, f.save)

        # Probe duration and extract a poster frame for stage thumbnail/fallback
        dur_sec = 0.0
        try:
            out = subprocess.check_output(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    str(dst),
                ],
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
            dur_sec = round(float(out), 2) if out else 0.0
        except Exception:
            dur_sec = 0.0

        poster_rel = ""
        poster_path = vid_dir / f"{dst.stem}_poster.png"
        try:
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-v",
                    "error",
                    "-i",
                    str(dst),
                    "-frames:v",
                    "1",
                    str(poster_path),
                ],
                check=True,
                timeout=30,
            )
            if poster_path.is_file():
                poster_rel = poster_path.relative_to(pdir).as_posix()
        except Exception:
            poster_rel = ""

        return jsonify(
            {
                "slide_video": dst.relative_to(pdir).as_posix(),
                "poster_image": poster_rel,
                "duration_sec": dur_sec,
                "asset_version": int(dst.stat().st_mtime * 1000),
            }
        )

    @app.post("/api/projects/<slug>/scenes/<scene_id>/generate-motion-code")
    def api_generate_scene_motion_code(slug: str, scene_id: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        script_path = pdir / "script.yaml"
        if not script_path.is_file():
            raise ValueError("尚未生成分镜脚本，请先导入素材生成分镜")
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValueError("请求体必须为 JSON 对象")
        concept_hint = str(body.get("concept_hint") or "").strip()[:200]
        verify_browser = True if "verify_in_browser" not in body else _is_truthy(body.get("verify_in_browser"))

        from factory.motion_coder import _load_real_scene_timeline, generate_motion_code_for_scene

        cfg = _cfg()
        script = load_script(script_path)
        target = next((s for s in script.scenes if s.id == scene_id), None)
        if target is None:
            raise FileNotFoundError(f"未找到分镜 {scene_id}")
        if target.template == "slide_deck":
            raise ValueError("PPT 原画锁稿分镜不支持替换为代码动效")

        tl = _load_real_scene_timeline(pdir, target, fps=script.meta.fps)
        res = generate_motion_code_for_scene(
            target,
            config=cfg,
            aspect_ratio=script.meta.aspect_ratio,
            theme=script.meta.theme,
            timeline_dict=tl,
            concept_hint=concept_hint,
            verify_in_browser=verify_browser,
        )
        if not res["ok"]:
            raise ValueError(f"AI 专属动效校验未通过（已尝试 {res['attempts']} 轮）：{'; '.join(res['errors'])}")

        lock = script_write_lock(pdir)
        with lock:
            latest = load_script(script_path)
            latest_target = next((s for s in latest.scenes if s.id == scene_id), None)
            if latest_target is None:
                raise FileNotFoundError(f"未找到分镜 {scene_id}")
            latest_target.template = "code_motion"
            latest_target.motion_code = res["motion_code"]
            latest_target.motion_concept = res["motion_concept"]
            if res["motion_tone"] in ("auto", "light", "dark"):
                latest_target.motion_tone = res["motion_tone"]
            save_script(latest, script_path)
            render_script_preview(latest, pdir / "script_preview.md")

        _log_api(
            "INFO",
            "motion_coder",
            f"已为 {scene_id} 生成专属 60fps 动效代码（{res['attempts']} 轮验证通过）",
            project=slug,
            t0=t0,
            detail={"scene_id": scene_id, "concept": res["motion_concept"], "attempts": res["attempts"]},
        )
        return jsonify(
            {
                "ok": True,
                "scene_id": scene_id,
                "motion_concept": res["motion_concept"],
                "motion_tone": res["motion_tone"],
                "attempts": res["attempts"],
                "stats": res["stats"],
                "project": _project_detail(pdir),
            }
        )

    @app.post("/api/projects/<slug>/design-code-motion")
    def api_design_episode_code_motion(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        script_path = pdir / "script.yaml"
        if not script_path.is_file():
            raise ValueError("尚未生成分镜脚本，请先导入素材生成分镜")
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValueError("请求体必须为 JSON 对象")
        raw_ids = body.get("scene_ids")
        scene_ids = [str(x).strip() for x in raw_ids if str(x).strip()] if isinstance(raw_ids, list) else None
        max_scenes = max(1, min(12, int(body.get("max_scenes") or 6)))
        sync_audio = _is_truthy(body.get("synthesize_timeline_first", False))
        enable_vlm = True if "enable_vlm_review" not in body else _is_truthy(body.get("enable_vlm_review"))

        from factory.motion_coder import design_episode_code_motion

        cfg = _cfg()
        if _wants_async(body):
            def _worker(emit_progress, check_cancel):
                def _on_prog(cur: int, tot: int, msg: str) -> None:
                    pct = int(round((cur / max(1, tot)) * 95))
                    emit_progress(max(5, pct), "生成专属动效", msg, step=cur)

                return design_episode_code_motion(
                    pdir,
                    config=cfg,
                    scene_ids=scene_ids,
                    max_scenes=max_scenes,
                    synthesize_timeline_first=sync_audio,
                    enable_vlm_review=enable_vlm,
                    on_progress=_on_prog,
                    check_cancelled=check_cancel,
                )

            task = jobs.submit_task(
                "ai_director",
                slug,
                f"AI 专属动效设计 · {slug}",
                _worker,
                project_dir=pdir,
                total_steps=max_scenes,
            )
            return jsonify(task), 202

        result = design_episode_code_motion(
            pdir,
            config=cfg,
            scene_ids=scene_ids,
            max_scenes=max_scenes,
            synthesize_timeline_first=sync_audio,
            enable_vlm_review=enable_vlm,
        )
        _log_api("INFO", "motion_coder", f"批量专属动效完成：{result['upgraded_count']}/{result['total_targeted']} 幕", project=slug, t0=t0)
        return jsonify({"result": result, "project": _project_detail(pdir)})

    @app.get("/api/projects/<slug>/director-plan")
    def api_get_director_plan(slug: str):
        pdir = _project_dir(slug, must_exist=True)
        from factory.director_plan import load_director_plan

        return jsonify({"plan": load_director_plan(pdir)})

    @app.post("/api/projects/<slug>/director-plan")
    def api_generate_director_plan(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        if jobs.is_slug_active(slug):
            return jsonify({"error": f"项目 '{slug}' 正在生成专属动效或执行任务，请等待当前任务完成（可在制片队列查看进度）"}), 409
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValueError("请求体必须为 JSON 对象")
        lcfg = _load_launch_config(pdir)
        proj_meta = _load_project_meta(pdir)
        brief = str(body.get("brief") if body.get("brief") is not None else lcfg.get("focus_brief") or "")
        aspect_ratio = str(body.get("aspect_ratio") or lcfg.get("aspect_ratio") or "3:4")
        raw_theme = str(body.get("theme") or lcfg.get("theme") or "editorial-motion")
        theme = _resolve_auto_theme(brief, proj_meta["skill_id"]) if raw_theme == "auto" else raw_theme
        fps = int(body.get("fps") or lcfg.get("fps") or (60 if theme == "editorial-motion" else 30))
        raw_dur = body.get("target_duration_sec") if "target_duration_sec" in body else lcfg.get("target_duration_sec")
        eff_dur = int(raw_dur) if raw_dur is not None and str(raw_dur).strip() != "" else None

        from factory.director_plan import generate_director_plan

        cfg = _cfg()
        if _wants_async(body):
            def _worker(emit_progress, check_cancel):
                check_cancel()
                emit_progress(20, "策划剧本与隐喻", "正在通读素材并构思反常识钩子与每幕视觉隐喻...", step=1)
                plan = generate_director_plan(
                    pdir,
                    config=cfg,
                    brief=brief,
                    target_duration_sec=eff_dur,
                    aspect_ratio=aspect_ratio,
                    theme=theme,
                    fps=fps,
                )
                emit_progress(100, "策划完成", f"策划案已生成（共 {len(plan['scenes'])} 幕），请审核确认", step=2)
                return {"scene_count": len(plan["scenes"]), "title": plan["title"]}

            task = jobs.submit_task(
                "ai_director",
                slug,
                f"制片智能体策划 · {slug}",
                _worker,
                project_dir=pdir,
                total_steps=2,
            )
            return jsonify(task), 202

        plan = generate_director_plan(
            pdir,
            config=cfg,
            brief=brief,
            target_duration_sec=eff_dur,
            aspect_ratio=aspect_ratio,
            theme=theme,
            fps=fps,
        )
        _log_api("INFO", "director_plan", f"已生成制片策划案（{len(plan['scenes'])} 幕）", project=slug, t0=t0)
        return jsonify({"plan": plan, "project": _project_detail(pdir)})

    @app.put("/api/projects/<slug>/director-plan")
    def api_save_director_plan(slug: str):
        pdir = _project_dir(slug, must_exist=True)
        body = request.get_json(silent=True) or {}
        raw_plan = body.get("plan") if isinstance(body, dict) and isinstance(body.get("plan"), dict) else body
        from factory.director_plan import save_director_plan

        saved = save_director_plan(pdir, raw_plan)
        return jsonify({"plan": saved, "project": _project_detail(pdir)})

    @app.post("/api/projects/<slug>/director-plan/revise")
    def api_revise_director_plan(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        if jobs.is_slug_active(slug):
            return jsonify({"error": f"项目 '{slug}' 正在生成专属动效或执行任务，请等待当前任务完成（可在制片队列查看进度）"}), 409
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValueError("请求体必须为 JSON 对象")
        feedback = str(body.get("feedback") or "").strip()
        cur_plan = body.get("plan") if isinstance(body.get("plan"), dict) else None

        from factory.director_plan import revise_director_plan

        cfg = _cfg()
        if _wants_async(body):
            def _worker(emit_progress, check_cancel):
                check_cancel()
                emit_progress(25, "按意见重调策划", "制片智能体正在按你的意见调整剧本与视觉隐喻...", step=1)
                plan = revise_director_plan(pdir, config=cfg, feedback=feedback, current_plan=cur_plan)
                emit_progress(100, "调整完成", f"策划案已按意见更新（共 {len(plan['scenes'])} 幕）", step=2)
                return {"scene_count": len(plan["scenes"]), "title": plan["title"]}

            task = jobs.submit_task(
                "ai_director",
                slug,
                f"调整制片策划案 · {slug}",
                _worker,
                project_dir=pdir,
                total_steps=2,
            )
            return jsonify(task), 202

        plan = revise_director_plan(pdir, config=cfg, feedback=feedback, current_plan=cur_plan)
        _log_api("INFO", "director_plan", f"已按用户意见调整策划案（{len(plan['scenes'])} 幕）", project=slug, t0=t0)
        return jsonify({"plan": plan, "project": _project_detail(pdir)})

    @app.post("/api/projects/<slug>/director-plan/commit")
    def api_commit_director_plan(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        if jobs.is_slug_active(slug):
            return jsonify({"error": f"项目 '{slug}' 正在生成专属动效或执行任务，请等待当前任务完成（可在制片队列查看进度）"}), 409
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValueError("请求体必须为 JSON 对象")
        lcfg = _load_launch_config(pdir)
        raw_plan = body.get("plan") if isinstance(body.get("plan"), dict) else None
        tts_profile = str(body.get("tts_profile") or "draft").strip() or "draft"
        synth_audio = _is_truthy(body.get("synthesize_audio", True))
        gen_code = _is_truthy(body.get("generate_code", True))
        verify_browser = True if "verify_in_browser" not in body else _is_truthy(body.get("verify_in_browser"))
        enable_vlm = True if "enable_vlm_review" not in body else _is_truthy(body.get("enable_vlm_review"))
        bgm = str(body.get("bgm") if body.get("bgm") is not None else lcfg.get("bgm") or "minimal-doc")
        bgm_vol = float(body.get("bgm_volume") if body.get("bgm_volume") is not None else lcfg.get("bgm_volume", 0.12))
        sfx = bool(body.get("sfx")) if "sfx" in body else bool(lcfg.get("sfx", True))

        from factory.director_plan import commit_director_plan

        cfg = _cfg()
        if _wants_async(body):
            def _worker(emit_progress, check_cancel):
                def _on_prog(cur: int, tot: int, msg: str) -> None:
                    pct = int(round((cur / max(1, tot)) * 95))
                    emit_progress(max(5, pct), "制作 60fps 动效", msg, step=cur)

                return commit_director_plan(
                    pdir,
                    config=cfg,
                    plan=raw_plan,
                    tts_profile=tts_profile,
                    bgm=bgm,
                    bgm_volume=bgm_vol,
                    sfx=sfx,
                    synthesize_audio=synth_audio,
                    generate_code=gen_code,
                    verify_in_browser=verify_browser,
                    enable_vlm_review=enable_vlm,
                    on_progress=_on_prog,
                    check_cancelled=check_cancel,
                )

            task = jobs.submit_task(
                "ai_director",
                slug,
                f"制片智能体生成 60fps 专属动效 · {slug}",
                _worker,
                project_dir=pdir,
                total_steps=max(2, len((raw_plan or {}).get("scenes") or []) + 1),
            )
            return jsonify(task), 202

        result = commit_director_plan(
            pdir,
            config=cfg,
            plan=raw_plan,
            tts_profile=tts_profile,
            bgm=bgm,
            bgm_volume=bgm_vol,
            sfx=sfx,
            synthesize_audio=synth_audio,
            generate_code=gen_code,
            verify_in_browser=verify_browser,
            enable_vlm_review=enable_vlm,
        )
        _log_api("INFO", "director_plan", f"已确认策划案并生成 {result['upgraded_count']}/{result['scene_count']} 幕 60fps 动效", project=slug, t0=t0)
        return jsonify({"result": result, "project": _project_detail(pdir)})

    @app.post("/api/projects/<slug>/harness-run")
    def api_harness_run(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        if jobs.is_slug_active(slug):
            return (
                jsonify(
                    {
                        "error": f"项目 '{slug}' 正在执行其他制片任务，请等待当前任务完成（可在制片队列查看进度）"
                    }
                ),
                409,
            )
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValueError("请求体必须为 JSON 对象")

        brief = str(body.get("brief") or "").strip()
        aspect_ratio = str(body.get("aspect_ratio") or "").strip() or None
        theme = str(body.get("theme") or "").strip() or None
        raw_fps = body.get("fps")
        fps_val: Optional[int] = None
        if raw_fps is not None and str(raw_fps).strip() != "":
            try:
                fps_val = int(raw_fps)
            except (TypeError, ValueError) as exc:
                raise ValueError("fps 必须为整数") from exc
        raw_td = body.get("target_duration_sec")
        target_dur: Optional[int] = None
        if raw_td is not None and str(raw_td).strip() != "":
            try:
                target_dur = int(raw_td)
            except (TypeError, ValueError) as exc:
                raise ValueError("target_duration_sec 必须为整数秒") from exc
        tts_profile = str(body.get("tts_profile") or "").strip()
        bgm = str(body.get("bgm")).strip() if body.get("bgm") is not None else None
        raw_bgm_vol = body.get("bgm_volume")
        bgm_vol: Optional[float] = None
        if raw_bgm_vol is not None and str(raw_bgm_vol).strip() != "":
            try:
                bgm_vol = float(raw_bgm_vol)
            except (TypeError, ValueError) as exc:
                raise ValueError("bgm_volume 必须为数值") from exc
        sfx = None if "sfx" not in body or body.get("sfx") is None else _is_truthy(body.get("sfx"))
        reuse_plan = _is_truthy(body.get("reuse_existing_plan"))
        skip_clean = True if "skip_clean" not in body or body.get("skip_clean") is None else _is_truthy(body.get("skip_clean"))
        enable_vlm_review = True if "enable_vlm_review" not in body else _is_truthy(body.get("enable_vlm_review"))
        enable_eval_vlm = True if "enable_eval_vlm" not in body else _is_truthy(body.get("enable_eval_vlm"))
        enable_eval_asr = True if "enable_eval_asr" not in body else _is_truthy(body.get("enable_eval_asr"))
        try:
            raw_max_heal = body.get("max_auto_heal_rounds", 1)
            max_heal = max(0, min(2, int(raw_max_heal)))
        except (TypeError, ValueError) as exc:
            raise ValueError("max_auto_heal_rounds 必须为整数（0~2）") from exc
        sync_mode = _is_truthy(body.get("sync")) or _is_truthy(request.args.get("sync"))

        from factory.harness import run_production_harness

        cfg = _cfg()
        if sync_mode:
            result = run_production_harness(
                pdir,
                config=cfg,
                brief=brief,
                aspect_ratio=aspect_ratio,
                theme=theme,
                fps=fps_val,
                target_duration_sec=target_dur,
                tts_profile=tts_profile,
                bgm=bgm,
                bgm_volume=bgm_vol,
                sfx=sfx,
                reuse_existing_plan=reuse_plan,
                skip_clean=skip_clean,
                enable_vlm_review=enable_vlm_review,
                enable_eval_vlm=enable_eval_vlm,
                enable_eval_asr=enable_eval_asr,
                max_auto_heal_rounds=max_heal,
            )
            _log_api(
                "INFO",
                "harness",
                f"Harness 全自动制片完成：状态={result.get('deliverable_status')} · 耗时={result.get('total_duration_s')}s · 自愈={len(result.get('auto_healed_scenes') or [])}幕",
                project=slug,
                t0=t0,
                detail={
                    "deliverable_status": result.get("deliverable_status"),
                    "auto_heal_triggered": result.get("auto_heal_triggered"),
                    "auto_healed_scenes": result.get("auto_healed_scenes"),
                    "preserved_scenes": result.get("preserved_scenes"),
                    "ppt_preserved": result.get("ppt_preserved"),
                },
            )
            return jsonify({**result, "project": _project_detail(pdir)}), 200

        def _worker(emit_progress, check_cancel):
            def _on_prog(cur: int, tot: int, msg: str) -> None:
                pct = max(2, min(99, int(round((cur / max(1, tot)) * 100))))
                if pct < 15:
                    stage_step, stage_label = 1, "Harness · 6版型策划"
                elif pct < 55:
                    stage_step, stage_label = 2, "Harness · 60fps动效与Omni审图"
                elif pct < 78:
                    stage_step, stage_label = 3, "Harness · 录制合片与QA"
                elif pct < 88:
                    stage_step, stage_label = 4, "Harness · 独立6维评审"
                else:
                    stage_step, stage_label = 5, "Harness · 自动自愈与复验"
                emit_progress(pct, stage_label, msg, step=stage_step)

            res = run_production_harness(
                pdir,
                config=cfg,
                brief=brief,
                aspect_ratio=aspect_ratio,
                theme=theme,
                fps=fps_val,
                target_duration_sec=target_dur,
                tts_profile=tts_profile,
                bgm=bgm,
                bgm_volume=bgm_vol,
                sfx=sfx,
                reuse_existing_plan=reuse_plan,
                skip_clean=skip_clean,
                enable_vlm_review=enable_vlm_review,
                enable_eval_vlm=enable_eval_vlm,
                enable_eval_asr=enable_eval_asr,
                max_auto_heal_rounds=max_heal,
                on_progress=_on_prog,
                check_cancelled=check_cancel,
            )
            emit_progress(
                100,
                "Harness 制片完成",
                f"Harness 全自动制片完成：{res.get('deliverable_status') or '-'}（耗时 {res.get('total_duration_s', 0)}s · 自愈 {len(res.get('auto_healed_scenes') or [])} 幕）",
                step=5,
            )
            return res

        task = jobs.submit_task(
            "harness_run",
            slug,
            f"Harness 全自动制片 · {slug}",
            _worker,
            project_dir=pdir,
            total_steps=5,
        )
        _log_api(
            "INFO",
            "harness",
            f"已提交 Harness 全自动制片任务（reuse_plan={reuse_plan}, max_heal={max_heal}）",
            project=slug,
            job_id=task.get("id", ""),
            t0=t0,
        )
        return jsonify(task), 202

    @app.get("/api/projects/<slug>/harness-history")
    def api_harness_history(slug: str):
        pdir = _project_dir(slug, must_exist=True)
        from factory.harness import load_harness_history

        return jsonify({"history": load_harness_history(pdir)})

    @app.post("/api/projects/<slug>/ingest-ppt")
    def api_ingest_ppt(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        files = request.files.getlist("files") or request.files.getlist("file")
        tts_profile = (request.form.get("tts_profile") or "draft").strip()
        if not files:
            raise ValueError("请上传 .pptx 或幻灯片 .pdf 文件")
        inputs_dir = pdir / "inputs"
        inputs_dir.mkdir(parents=True, exist_ok=True)
        saved_paths: List[Path] = []
        for f in files:
            if not f or not f.filename:
                continue
            safe_name = _sanitize_filename(f.filename, PPT_EXTS)
            dst = (inputs_dir / safe_name).resolve()
            if not dst.is_relative_to(inputs_dir.resolve()):
                raise ValueError("上传文件名非法")
            with script_write_lock(pdir):
                _replace_file_atomically(dst, f.save)
            saved_paths.append(dst)
        if not saved_paths:
            raise ValueError("未接收到有效的 PPTX 或 PDF 文件")

        # Prefer .pptx as primary deck when both deck.pptx and companion deck.pdf are uploaded together
        primary = next((p for p in saved_paths if p.suffix.lower() == ".pptx"), saved_paths[0])

        if _wants_async():
            def _worker(emit_progress, check_cancel):
                emit_progress(10, "校验课件文件", f"已接收课件 {primary.name}，准备解析结构与渲染原画...", step=1)
                check_cancel()
                emit_progress(35, "渲染幻灯片与提取讲稿", f"正在渲染 {primary.name} 每页原画并提取演讲者备注与元素坐标...", step=2)
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter("always")
                    script = ingest_ppt_preserve(primary, pdir, tts_profile=tts_profile)
                check_cancel()
                emit_progress(75, "生成分镜脚本与预览", f"已解析 {len(script.scenes)} 页幻灯片，正在生成讲稿预览...", step=3)
                render_script_preview(script, pdir / "script_preview.md")
                warn_list = [str(w.message) for w in caught]
                emit_progress(
                    100,
                    "PPT 导入完成",
                    f"PPT 课件导入完成，共 {len(script.scenes)} 页",
                    step=4,
                    level="WARN" if warn_list else "INFO",
                    detail={"source_file": primary.name, "scene_count": len(script.scenes), "warnings": warn_list},
                )
                return {
                    "source_file": primary.name,
                    "scene_count": len(script.scenes),
                    "warnings": warn_list,
                }

            task = jobs.submit_task(
                "ppt_ingest",
                slug,
                f"导入 PPT 课件 · {primary.name}",
                _worker,
                project_dir=pdir,
                total_steps=4,
            )
            return jsonify(task), 202

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            script = ingest_ppt_preserve(primary, pdir, tts_profile=tts_profile)
        render_script_preview(script, pdir / "script_preview.md")
        warn_list = [str(w.message) for w in caught]
        _log_api(
            "WARN" if warn_list else "INFO",
            "ingest",
            f"PPT 课件导入完成: {primary.name}（共 {len(script.scenes)} 页）",
            project=slug,
            t0=t0,
            detail={"source_file": primary.name, "scene_count": len(script.scenes), "warnings": warn_list},
        )
        detail = _project_detail(pdir)
        detail["warnings"] = warn_list
        return jsonify(detail)

    @app.post("/api/projects/<slug>/generate-draft")
    def api_generate_draft(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        body = request.get_json(silent=True) or {}
        lcfg = _load_launch_config(pdir)
        proj_meta = _load_project_meta(pdir)
        eff_aspect = str(body.get("aspect_ratio") or lcfg["aspect_ratio"] or "16:9")
        raw_theme = str(body.get("theme") or lcfg["theme"] or "auto")
        eff_theme = (
            _resolve_auto_theme(str(body.get("brief") or lcfg["focus_brief"] or ""), proj_meta["skill_id"])
            if raw_theme == "auto"
            else raw_theme
        )
        eff_bgm = str(body.get("bgm") if body.get("bgm") is not None else lcfg["bgm"])
        if eff_bgm not in LAUNCH_BGMS:
            raise ValueError(f"不支持的背景音乐预设 '{eff_bgm}'")
        eff_bgm_vol = float(body["bgm_volume"]) if body.get("bgm_volume") is not None else float(lcfg["bgm_volume"])
        eff_bgm_vol = max(0.0, min(0.5, eff_bgm_vol))
        eff_sfx = bool(body["sfx"]) if body.get("sfx") is not None else bool(lcfg["sfx"])
        eff_target_dur = (
            body.get("target_duration_sec")
            if "target_duration_sec" in body
            else lcfg["target_duration_sec"]
        )
        with script_write_lock(pdir):
            script_path = pdir / "script.yaml"
            if body.get("backup") and script_path.is_file():
                save_script(load_script(script_path), pdir / "work" / "script_backup.yaml")
            script = generate_draft_from_inputs(
                pdir,
                title=str(body.get("title") or ""),
                tts_profile=str(body.get("tts_profile") or "draft"),
                aspect_ratio=eff_aspect,
                theme=eff_theme,
            )
        meta_dirty = False
        if eff_bgm != "none" or script.meta.bgm != eff_bgm:
            script.meta.bgm = eff_bgm
            meta_dirty = True
        if abs(script.meta.bgm_volume - eff_bgm_vol) > 1e-6:
            script.meta.bgm_volume = eff_bgm_vol
            meta_dirty = True
        if script.meta.sfx != eff_sfx:
            script.meta.sfx = eff_sfx
            meta_dirty = True
        if eff_target_dur is not None:
            script.meta.target_duration_sec = int(eff_target_dur)
            meta_dirty = True
        if meta_dirty:
            save_script(script, pdir / "script.yaml")
        _log_api(
            "INFO",
            "ingest",
            f"规则初稿生成完成（共 {len(script.scenes)} 幕）",
            project=slug,
            t0=t0,
            detail={"scene_count": len(script.scenes), "theme": eff_theme, "aspect_ratio": eff_aspect, "bgm": eff_bgm, "sfx": eff_sfx},
        )
        return jsonify(_project_detail(pdir))

    @app.post("/api/projects/<slug>/generate-ai-script")
    def api_generate_ai_script(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        body = request.get_json(silent=True) or {}
        lcfg = _load_launch_config(pdir)
        proj_meta = _load_project_meta(pdir)
        brief = str(body.get("brief") if body.get("brief") is not None else lcfg["focus_brief"] or "")
        tts_profile = str(body.get("tts_profile") or "draft")
        aspect_ratio = str(body.get("aspect_ratio") or lcfg["aspect_ratio"] or "16:9")
        raw_theme = str(body.get("theme") or lcfg["theme"] or "auto")
        theme = (
            _resolve_auto_theme(brief, proj_meta["skill_id"])
            if raw_theme == "auto"
            else raw_theme
        )
        style = str(body.get("style") or "lecture")
        eff_bgm = str(body.get("bgm") if body.get("bgm") is not None else lcfg["bgm"])
        if eff_bgm not in LAUNCH_BGMS:
            raise ValueError(f"不支持的背景音乐预设 '{eff_bgm}'")
        eff_bgm_vol = float(body["bgm_volume"]) if body.get("bgm_volume") is not None else float(lcfg["bgm_volume"])
        eff_bgm_vol = max(0.0, min(0.5, eff_bgm_vol))
        eff_sfx = bool(body["sfx"]) if body.get("sfx") is not None else bool(lcfg["sfx"])
        eff_target_dur = (
            body.get("target_duration_sec")
            if "target_duration_sec" in body
            else lcfg["target_duration_sec"]
        )
        if eff_target_dur is not None and str(eff_target_dur).strip() != "":
            eff_target_dur = int(eff_target_dur)
        else:
            eff_target_dur = None

        class ScriptRevisionConflict(RuntimeError):
            pass

        def _script_revision():
            project_stat = pdir.stat()
            try:
                with (pdir / "script.yaml").open("rb") as script_file:
                    script_stat = os.fstat(script_file.fileno())
                    script_version = (
                        script_stat.st_ino,
                        script_stat.st_mtime_ns,
                        hashlib.sha256(script_file.read()).digest(),
                    )
            except FileNotFoundError:
                script_version = None
            return project_stat.st_ino, script_version

        lock = script_write_lock(pdir)
        with lock:
            original_revision = _script_revision()
        cfg = _cfg()

        def _prepare() -> PreparedDirectorScript:
            prepared = prepare_ai_script_from_inputs(
                pdir,
                config=cfg,
                brief=brief,
                tts_profile=tts_profile,
                aspect_ratio=aspect_ratio,
                theme=theme,
                style=style,
                target_duration_sec=eff_target_dur,
                bgm=eff_bgm,
                sfx=eff_sfx,
                fps=lcfg.get("fps"),
            )
            prepared.script.meta.bgm_volume = eff_bgm_vol
            return prepared

        def _publish(prepared: PreparedDirectorScript) -> dict:
            with lock:
                try:
                    current_revision = _script_revision()
                except FileNotFoundError as exc:
                    raise ScriptRevisionConflict("项目已删除，AI 编导结果未写入。") from exc
                if current_revision != original_revision:
                    raise ScriptRevisionConflict("编导期间分镜脚本已更新，已保留当前版本。请重新发起 AI 编导。")
                publish_ai_script(pdir, prepared, config=cfg, style=style)
            return {"scene_count": len(prepared.script.scenes), "title": prepared.script.meta.title}

        if _wants_async(body):
            def _worker(emit_progress, check_cancel):
                emit_progress(15, "分析项目素材", "正在读取输入文档并规划多模板分镜...", step=1)
                check_cancel()
                try:
                    return _prepare()
                finally:
                    check_cancel()

            task = jobs.submit_task(
                "ai_director",
                slug,
                f"AI 智能编导 · {slug}",
                _worker,
                project_dir=pdir,
                total_steps=3,
                publish=_publish,
            )
            return jsonify(task), 202

        try:
            prepared = _prepare()
            _publish(prepared)
            script = prepared.script
        except ScriptRevisionConflict as exc:
            _log_api("WARN", "ai", str(exc), project=slug, t0=t0)
            return jsonify({"error": str(exc)}), 409
        except RuntimeError as exc:
            _log_api("ERROR", "ai", f"AI 智能编导失败: {exc}", project=slug, t0=t0)
            return jsonify({"error": str(exc)}), 502
        _log_api(
            "INFO",
            "ai",
            f"AI 智能编导完成（共 {len(script.scenes)} 幕）",
            project=slug,
            t0=t0,
            detail={"scene_count": len(script.scenes), "style": style, "bgm": eff_bgm, "sfx": eff_sfx, "target_duration_sec": eff_target_dur},
        )
        return jsonify(_project_detail(pdir))

    @app.put("/api/projects/<slug>/script")
    def api_save_script(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        body = request.get_json(silent=True) or {}
        try:
            if "yaml" in body and isinstance(body["yaml"], str):
                raw = yaml.safe_load(body["yaml"])
                if not isinstance(raw, dict):
                    raise ValueError("YAML 内容必须是一个合法对象")
                script = VideoScript.model_validate(raw)
            elif "script" in body and isinstance(body["script"], dict):
                script = VideoScript.model_validate(body["script"])
            else:
                raise ValueError("请提供 script JSON 或 yaml 文本")
        except (yaml.YAMLError, ValidationError) as exc:
            _log_api("WARN", "system", f"分镜脚本校验失败: {exc}", project=slug, t0=t0)
            return jsonify({"error": f"脚本格式校验失败: {exc}"}), 400

        script_path = pdir / "script.yaml"
        with script_write_lock(pdir):
            if "expected_yaml" in body or body.get("backup"):
                current_yaml = script_path.read_text(encoding="utf-8") if script_path.is_file() else ""
                if "expected_yaml" in body and current_yaml != body["expected_yaml"]:
                    return jsonify({"error": "磁盘讲稿已更新，请重新打开作品后再替换。"}), 409
                if body.get("backup") and current_yaml:
                    save_script(load_script(script_path), pdir / "work" / "script_backup.yaml")
            should_clear_lock = narration_lines_changed(pdir, script)
            save_script(script, script_path)
            render_script_preview(script, pdir / "script_preview.md")
            if should_clear_lock:
                clear_narration_lock(pdir)
        _log_api(
            "INFO",
            "system",
            f"保存分镜脚本（共 {len(script.scenes)} 幕）",
            project=slug,
            t0=t0,
            detail={
                "scene_count": len(script.scenes),
                "narration_lock_cleared": should_clear_lock,
            },
        )
        return jsonify(_project_detail(pdir))

    @app.post("/api/projects/<slug>/polish")
    def api_polish_script(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        script_path = pdir / "script.yaml"
        if not script_path.is_file():
            raise FileNotFoundError("请先导入 PPT 或生成分镜初稿后再润色")
        body = request.get_json(silent=True) or {}
        scene_id = str(body.get("scene_id") or "").strip()
        style = str(body.get("style") or "lecture").strip()
        script = load_script(script_path)
        cfg = _cfg()

        if _wants_async(body):
            def _worker(emit_progress, check_cancel):
                scope_label = f"分镜 {scene_id}" if scene_id else f"全片 {len(script.scenes)} 幕"
                emit_progress(15, "读取分镜脚本", f"开始以「{style}」风格润色{scope_label}...", step=1)
                check_cancel()
                if scene_id:
                    polish_scene(script, scene_id, style=style, config=cfg, project_dir=pdir)
                else:
                    polish_script(script, style=style, config=cfg, project_dir=pdir)
                check_cancel()
                emit_progress(
                    100,
                    "润色完成",
                    f"AI 讲稿润色完成（{scope_label}）",
                    step=3,
                    detail={"scene_id": scene_id, "style": style},
                )
                return {"scene_id": scene_id, "style": style}

            task = jobs.submit_task(
                "ai_polish",
                slug,
                f"AI 讲稿润色 · {slug}",
                _worker,
                project_dir=pdir,
                total_steps=3,
            )
            return jsonify(task), 202

        try:
            if scene_id:
                polish_scene(script, scene_id, style=style, config=cfg, project_dir=pdir)
            else:
                polish_script(script, style=style, config=cfg, project_dir=pdir)
        except RuntimeError as exc:
            _log_api("ERROR", "ai", f"AI 讲稿润色失败: {exc}", project=slug, t0=t0, detail={"scene_id": scene_id, "style": style})
            return jsonify({"error": str(exc)}), 502
        _log_api(
            "INFO",
            "ai",
            f"AI 讲稿润色完成（style={style}, scene_id={scene_id or 'all'}）",
            project=slug,
            t0=t0,
            detail={"scene_id": scene_id, "style": style},
        )
        return jsonify(_project_detail(pdir))

    @app.post("/api/projects/<slug>/polish/undo")
    def api_polish_undo(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        restore_polish_backup(pdir)
        _log_api("INFO", "ai", "撤销润色并恢复上一版脚本备份", project=slug, t0=t0)
        return jsonify(_project_detail(pdir))

    @app.post("/api/projects/<slug>/narrate-ppt")
    def api_narrate_ppt(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        script_path = pdir / "script.yaml"
        if not script_path.is_file():
            raise FileNotFoundError("请先导入 PPT 课件后再生成课程讲稿")
        body = request.get_json(silent=True) or {}
        style = str(body.get("style") or "lecture").strip()
        notes_policy = str(body.get("notes_policy") or "preserve_notes").strip()
        if notes_policy not in VALID_NOTES_POLICIES:
            raise ValueError("notes_policy 仅支持 preserve_notes、rewrite_all 或 highlight_only")
        auto_spotlight = bool(body.get("auto_spotlight", True))
        scene_id = str(body.get("scene_id") or "").strip()

        script = load_script(script_path)
        if scene_id and not any(sc.id == scene_id for sc in script.scenes):
            raise ValueError(f"未找到分镜 ID: {scene_id}")

        if _wants_async(body):
            is_hl = notes_policy == "highlight_only"
            kind = "ai_highlight" if is_hl else "ai_narrate"
            title = f"AI 重点标注 · {slug}" if is_hl else f"AI 课程讲稿 · {slug}"
            cfg = _cfg()

            def _worker(emit_progress, check_cancel):
                emit_progress(
                    10,
                    "分析幻灯片结构",
                    "正在读取幻灯片元素与已有讲稿..." if is_hl else "正在读取幻灯片结构准备生成讲稿...",
                    step=1,
                )
                check_cancel()

                def _on_prog(done: int, total: int, msg: str) -> None:
                    check_cancel()
                    pct = max(15, min(95, 10 + int(round((done / max(1, total)) * 85))))
                    emit_progress(
                        pct,
                        f"自动标重点 ({done}/{total})" if is_hl else f"生成讲稿 ({done}/{total})",
                        msg,
                        step=2,
                        detail={"done": done, "total": total, "notes_policy": notes_policy},
                    )

                _, summary = generate_ppt_course_narration(
                    script,
                    pdir,
                    config=cfg,
                    style=style,
                    notes_policy=notes_policy,
                    auto_spotlight=auto_spotlight,
                    scene_id=scene_id,
                    on_progress=_on_prog,
                )
                check_cancel()
                emit_progress(
                    100,
                    "重点标注完成" if is_hl else "课程讲稿完成",
                    "AI 重点标注完成（讲稿原文已锁稿校验）" if is_hl else "AI 课程讲稿生成完成",
                    step=3,
                    detail={"notes_policy": notes_policy, "narration_summary": summary},
                )
                return {"notes_policy": notes_policy, "narration_summary": summary}

            task = jobs.submit_task(
                kind,
                slug,
                title,
                _worker,
                project_dir=pdir,
                total_steps=3,
            )
            return jsonify(task), 202

        try:
            _, summary = generate_ppt_course_narration(
                script,
                pdir,
                config=_cfg(),
                style=style,
                notes_policy=notes_policy,
                auto_spotlight=auto_spotlight,
                scene_id=scene_id,
            )
        except RuntimeError as exc:
            _log_api(
                "ERROR",
                "ai",
                f"PPT 课程讲稿/重点标注失败: {exc}",
                project=slug,
                t0=t0,
                detail={"notes_policy": notes_policy, "style": style},
            )
            return jsonify({"error": str(exc)}), 502

        _log_api(
            "INFO",
            "ai",
            f"PPT {'重点标注' if notes_policy == 'highlight_only' else '课程讲稿'}完成",
            project=slug,
            t0=t0,
            detail={"notes_policy": notes_policy, "summary": summary},
        )
        detail = _project_detail(pdir)
        detail["narration_summary"] = summary
        return jsonify(detail)

    @app.post("/api/projects/<slug>/preview-scene-audio")
    def api_preview_scene_audio(slug: str):
        from factory.timeline import build_timeline_and_srt
        from factory.tts import create_tts_provider

        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        body = request.get_json(silent=True) or {}
        raw_scene = body.get("scene")
        raw_meta = body.get("meta")
        if not isinstance(raw_scene, dict) or not isinstance(raw_meta, dict):
            raise ValueError("请提供待试听的 scene 与 meta 数据")

        try:
            mini_script = VideoScript.model_validate({"meta": raw_meta, "scenes": [raw_scene]})
        except ValidationError as exc:
            _log_api("WARN", "tts", f"单页试听数据校验未通过: {exc}", project=slug, t0=t0)
            return jsonify({"error": f"当前分镜数据校验未通过: {exc}"}), 400

        cfg = _cfg()
        tts = create_tts_provider(
            config=cfg,
            cache_dir=pdir / "work" / "tts_cache",
            profile=mini_script.meta.tts.profile,
            explicit_provider=mini_script.meta.tts.provider,
            explicit_voice=mini_script.meta.tts.voice,
            explicit_resource_id=mini_script.meta.tts.resource_id,
            speed=mini_script.meta.tts.speed,
        )
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_proj = Path(tmp) / "preview_ep"
                tmp_proj.mkdir()
                manifest, _ = build_timeline_and_srt(mini_script, tmp_proj, tts)
                sc_tl = manifest.scenes[0]
                src_wav = tmp_proj / sc_tl.audio_path
                dst_dir = pdir / "work" / "preview_audio"
                dst_dir.mkdir(parents=True, exist_ok=True)
                dst_wav = dst_dir / f"{sc_tl.scene_id}.wav"
                shutil.copy2(src_wav, dst_wav)
        except Exception as exc:
            _log_api("ERROR", "tts", f"单页试听合成失败: {exc}", project=slug, t0=t0)
            raise
        finally:
            tts.close()

        rel_audio = dst_wav.relative_to(pdir).as_posix()
        _log_api(
            "INFO",
            "tts",
            f"单页试听合成完成: {sc_tl.scene_id}（{sc_tl.duration_ms}ms）",
            project=slug,
            t0=t0,
            detail={"scene_id": sc_tl.scene_id, "duration_ms": sc_tl.duration_ms, "voice": manifest.voice_summary},
        )
        return jsonify(
            {
                "scene_id": sc_tl.scene_id,
                "audio_rel_path": rel_audio,
                "duration_ms": sc_tl.duration_ms,
                "timeline": sc_tl.model_dump(),
                "voice_summary": manifest.voice_summary,
            }
        )

    @app.post("/api/projects/<slug>/build")
    def api_start_build(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        script_path = pdir / "script.yaml"
        if not script_path.is_file():
            raise FileNotFoundError("当前项目还没有 script.yaml，请先导入 PPT 或生成初稿")
        body = request.get_json(silent=True) or {}
        auto_confirm = _is_truthy(body.get("auto_confirm")) if isinstance(body, dict) else False
        if auto_confirm:
            try:
                load_script(script_path)
            except (ValidationError, yaml.YAMLError, ValueError) as exc:
                _log_api("WARN", "render", f"自动预检失败：脚本格式无效: {exc}", project=slug, t0=t0)
                return jsonify({"error": f"分镜脚本校验未通过，无法开始录制: {exc}"}), 400
            integrity = verify_manifest_integrity(pdir)
            if not integrity.get("passed"):
                errs = "；".join(str(e) for e in (integrity.get("errors") or []) if e) or "校验未通过"
                msg = f"素材指纹或锁稿校验未通过，无法开始录制：{errs}"
                _log_api("WARN", "render", msg, project=slug, t0=t0, detail={"integrity": integrity})
                return jsonify({"error": msg, "integrity": integrity}), 409
            stage_state = compute_stage_state(pdir)
            if not stage_state["stage_map"]["script"]["completed"]:
                confirm_stage(pdir, "script")
                stage_state = compute_stage_state(pdir)
            if not stage_state["stage_map"]["voice"]["completed"]:
                confirm_stage(pdir, "voice")
        else:
            stage_state = compute_stage_state(pdir)
            if not stage_state.get("can_build"):
                missing_stages = [
                    s for s in (stage_state.get("stages") or [])
                    if s.get("id") != "build" and not s.get("completed")
                ]
                missing_ids = [str(s.get("id")) for s in missing_stages]
                missing_labels = [f"「{s.get('label') or s.get('id')}」" for s in missing_stages]
                detail_msg = "、".join(missing_labels) if missing_labels else "前置阶段"
                msg = f"尚未完成前置阶段确认，无法开始录制：请先完成并确认{detail_msg}"
                _log_api(
                    "WARN",
                    "render",
                    msg,
                    project=slug,
                    t0=t0,
                    detail={"blocked_by_stage_gate": True, "missing_stages": missing_ids},
                )
                return jsonify({"error": msg, "missing_stages": missing_ids, "stage_state": stage_state}), 409
        lcfg = _load_launch_config(pdir)
        tts_profile = str(body.get("tts") or "").strip()
        aspect = str(body.get("aspect") or "").strip()
        if "skip_clean" in body and body.get("skip_clean") is not None:
            skip_clean = bool(body.get("skip_clean"))
        else:
            skip_clean = lcfg.get("production_tier") == "preview"
        try:
            job = jobs.submit(
                slug=slug,
                project_dir=pdir,
                config=_cfg(),
                tts_profile=tts_profile,
                aspect=aspect,
                skip_clean=skip_clean,
            )
        except RuntimeError as exc:
            _log_api("WARN", "render", f"无法启动录制任务: {exc}", project=slug, t0=t0)
            return jsonify({"error": str(exc)}), 409
        return jsonify(job), 202

    @app.post("/api/projects/<slug>/express-run")
    def api_express_run(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValueError("请求体必须为 JSON 对象")
        if jobs.is_slug_active(slug):
            return jsonify({"error": f"项目 '{slug}' 正在运行任务，请等待完成后重试"}), 409

        mode = str(body.get("mode") or "auto").strip().lower()
        if mode not in ("auto", "ai", "rule"):
            raise ValueError("mode 仅支持 auto、ai 或 rule")

        url = str(body.get("url") or "").strip()
        md_content = body.get("markdown_content")
        md_filename = str(body.get("filename") or "content.md").strip()
        brief_override = str(body.get("brief") or "").strip()
        regenerate = _is_truthy(body.get("regenerate"))
        lcfg = _load_launch_config(pdir)
        if "skip_clean" in body and body.get("skip_clean") is not None:
            skip_clean = bool(body.get("skip_clean"))
        else:
            skip_clean = lcfg.get("production_tier") == "preview"

        cfg = _cfg()
        proj_meta = _load_project_meta(pdir)
        skills_base = _skills_root()
        script_path = pdir / "script.yaml"
        generation_path = pdir / "work" / "express_generation.json"
        lock = script_write_lock(pdir)

        markdown = None
        if not url and isinstance(md_content, str) and md_content.strip():
            safe_name = _sanitize_filename(md_filename or "content.md", MARKDOWN_SAVE_EXTS)
            inputs_dir = (pdir / "inputs").resolve()
            dst = (inputs_dir / safe_name).resolve()
            if not dst.is_relative_to(inputs_dir):
                raise ValueError("保存文件名非法")
            markdown = md_content.encode("utf-8")

        eff_brief = brief_override or lcfg["focus_brief"]
        eff_aspect = lcfg["aspect_ratio"]
        raw_theme = lcfg["theme"]
        eff_theme = _resolve_auto_theme(eff_brief, proj_meta["skill_id"]) if raw_theme == "auto" else raw_theme
        eff_bgm = lcfg["bgm"]
        eff_bgm_vol = lcfg["bgm_volume"]
        eff_sfx = lcfg["sfx"]
        eff_target_dur = lcfg["target_duration_sec"]
        llm = detect_polish_backend(cfg) if mode != "rule" else {"backend": "none"}
        use_ai = mode == "ai" or (mode == "auto" and llm["backend"] != "none")
        generation_config = {
            "brief": eff_brief,
            "aspect_ratio": eff_aspect,
            "theme": eff_theme,
            "bgm": eff_bgm,
            "bgm_volume": eff_bgm_vol,
            "sfx": eff_sfx,
            "target_duration_sec": eff_target_dur,
            "generator": [llm["backend"], llm.get("model"), llm.get("base_url")] if use_ai else ["rule"],
            "project_meta": proj_meta,
        }
        config_hash = hashlib.sha256(json.dumps(generation_config, sort_keys=True).encode()).hexdigest()

        def _script_hash() -> str | None:
            try:
                return hashlib.sha256(script_path.read_bytes()).hexdigest()
            except FileNotFoundError:
                return None

        def _sources(status: dict) -> dict[str, str]:
            return {
                item["path"]: item["current_sha256"]
                for item in status["files"]
                if item["status"] != "missing"
            }

        with lock:
            project_inode = pdir.stat().st_ino
            original_script = _script_hash()
            inspection = inspect_project_manifest(pdir, skills_root=skills_base)
            source_status = inspection["source_status"]
            current_sources = _sources(source_status)
            expected_sources = dict(current_sources)
            if markdown is not None:
                expected_sources[dst.relative_to(pdir).as_posix()] = hashlib.sha256(markdown).hexdigest()
            try:
                baseline = json.loads(generation_path.read_text(encoding="utf-8"))
            except (FileNotFoundError, ValueError):
                baseline = None
            if isinstance(baseline, dict) and baseline.get("script_hash"):
                changed = (
                    expected_sources != baseline.get("sources")
                    or config_hash != baseline.get("config_hash")
                )
                protected = original_script != baseline["script_hash"]
            else:
                # Legacy scripts can still be recorded without regeneration when no
                # material change or generation override is visible.
                protected = True
                changed = (
                    expected_sources != current_sources
                    or (bool(brief_override) and brief_override != lcfg["focus_brief"])
                    or (inspection["persisted"] and source_status["has_drift"])
                )
                if original_script is not None and not changed:
                    script_mtime = script_path.stat().st_mtime_ns
                    changed = any(
                        (pdir / rel).stat().st_mtime_ns > script_mtime
                        for rel in current_sources
                    )
            changed = changed or bool(url)
            if original_script is not None and changed and protected and not regenerate:
                return jsonify({
                    "code": "regenerate_required",
                    "error": "素材或生成设置已变化。请先确认保留现有讲稿的副本，再以 regenerate=true 重新生成分镜。",
                }), 409
            generate = regenerate or original_script is None or changed
            if generate and (inspection.get("narration_lock") or {}).get("active"):
                return jsonify({"error": "讲稿已锁定，请先解除讲稿锁定再重新生成分镜。"}), 409
            if source_status["has_locked_drift"]:
                return jsonify({"error": "锁定素材已变化或缺失，请先恢复素材或确认更新素材基线。"}), 409

        def _check_revision():
            if not pdir.is_dir() or pdir.stat().st_ino != project_inode or _script_hash() != original_script:
                raise RuntimeError("准备期间作品或讲稿已更新，已保留当前讲稿。请重新发起制片。")
            if _load_launch_config(pdir) != lcfg or _load_project_meta(pdir) != proj_meta:
                raise RuntimeError("准备期间制片设置已更新，请重新发起制片。")

        def _worker(emit_progress, check_cancel):
            # Step 1 (15%): Optional material import & ingest
            emit_progress(10, "整理素材", "正在准备素材并解析文档内容...", step=1)
            check_cancel()
            if url:
                from factory.web_extract import fetch_and_extract_url

                extracted = fetch_and_extract_url(url, pdir)
                emit_progress(15, "网页抓取完成", f"已抓取文章：{extracted.get('title') or url}", step=1)
                check_cancel()
            elif markdown is not None:
                with lock:
                    check_cancel()
                    _check_revision()
                    if expected_sources != current_sources:
                        try:
                            actual = hashlib.sha256(dst.read_bytes()).hexdigest()
                        except FileNotFoundError:
                            actual = None
                        if actual != current_sources.get(dst.relative_to(pdir).as_posix()):
                            raise RuntimeError("准备期间正文已被更新，已保留当前素材。请重新发起制片。")
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        _replace_file_atomically(dst, lambda staged: staged.write_bytes(markdown))
                emit_progress(15, "正文已保存", f"已保存正文素材：{safe_name}", step=1)
                check_cancel()
            with lock:
                _check_revision()
                manifest = refresh_project_manifest(pdir, skills_root=skills_base)
                sources = {
                    item["path"]: item.get("current_sha256", item["sha256"])
                    for item in manifest["sources"]
                    if not item.get("missing_detected")
                }
                if not url and sources != expected_sources:
                    raise RuntimeError("准备期间素材已更新，请重新发起制片。")
                if any(item.get("drift_detected") or item.get("missing_detected") for item in manifest["sources"]):
                    raise RuntimeError("锁定素材已变化或缺失，请先恢复素材或确认更新素材基线。")

            # Step 2 (35%): Regenerate when the recorded inputs or settings changed.
            if generate:
                emit_progress(
                    25,
                    "生成分镜脚本",
                    "正在使用 AI 智能编导生成分镜..." if use_ai else "正在使用规则引擎快速拆解分镜...",
                    step=2,
                )
                prepared = None
                if use_ai:
                    prepared = prepare_ai_script_from_inputs(
                        pdir,
                        config=cfg,
                        brief=eff_brief,
                        tts_profile="draft",
                        aspect_ratio=eff_aspect,
                        theme=eff_theme,
                        target_duration_sec=eff_target_dur,
                        bgm=eff_bgm,
                        sfx=eff_sfx,
                    )
                with lock:
                    check_cancel()
                    _check_revision()
                    if prepared is not None:
                        if _sources(inspect_project_manifest(pdir)["source_status"]) != sources:
                            raise RuntimeError("编导期间素材已更新，已保留当前讲稿。请重新发起制片。")
                        script_obj = prepared.script
                        script_obj.meta.bgm_volume = eff_bgm_vol
                        publish_ai_script(pdir, prepared, config=cfg, style="lecture")
                    else:
                        if original_script is not None:
                            _replace_file_atomically(
                                pdir / "work" / "script_backup.yaml",
                                lambda staged: shutil.copyfile(script_path, staged),
                            )
                        script_obj = generate_draft_from_inputs(
                            pdir,
                            tts_profile="draft",
                            aspect_ratio=eff_aspect,
                            theme=eff_theme,
                        )
                        script_obj.meta.bgm = eff_bgm
                        script_obj.meta.bgm_volume = eff_bgm_vol
                        script_obj.meta.sfx = eff_sfx
                        script_obj.meta.target_duration_sec = eff_target_dur
                        save_script(script_obj, script_path)
                        render_script_preview(script_obj, pdir / "script_preview.md")
                    generation = {"sources": sources, "config_hash": config_hash, "script_hash": _script_hash()}
                    _replace_file_atomically(
                        generation_path, lambda staged: staged.write_text(json.dumps(generation), encoding="utf-8")
                    )
                emit_progress(35, "分镜脚本已就绪", f"已生成 {len(script_obj.scenes)} 幕分镜脚本", step=2)
                check_cancel()
            else:
                emit_progress(35, "沿用现有分镜", "检测到已有 script.yaml，直接进入校验与录制", step=2)

            # Step 3 (50%): Validate integrity & auto-confirm stages
            load_script(script_path)
            integrity = verify_manifest_integrity(pdir)
            if not integrity.get("passed"):
                errs = "；".join(str(e) for e in (integrity.get("errors") or []) if e) or "校验未通过"
                raise RuntimeError(f"素材指纹或锁稿校验未通过，中止自动制片：{errs}")
            st = compute_stage_state(pdir)
            if not st["stage_map"]["script"]["completed"]:
                confirm_stage(pdir, "script")
                st = compute_stage_state(pdir)
            if not st["stage_map"]["voice"]["completed"]:
                confirm_stage(pdir, "voice")
            emit_progress(50, "预检与确认完成", "讲稿、配音与素材指纹校验通过，启动录制...", step=3)
            check_cancel()

            # Step 4 (55% -> 100%): Invoke configured build runner
            proxy_job = BuildJob(
                id=f"exp-{slug}",
                slug=slug,
                kind="video_build",
                title=f"一键自动制片 · {slug}",
                status="running",
                total_steps=4,
            )

            def _bridge_emit(step: int, label: str, message: str, **kwargs: Any) -> None:
                check_cancel()
                raw_pct = kwargs.get("progress_pct")
                if raw_pct is None:
                    raw_pct = int(round((max(0, min(4, int(step))) / 4.0) * 100))
                mapped_pct = max(55, min(99, 55 + int(round((float(raw_pct) / 100.0) * 44))))
                emit_progress(mapped_pct, label, message, step=4)

            jobs._runner(proxy_job, pdir, cfg, "", "", skip_clean, _bridge_emit)
            emit_progress(100, "已完成", "[DONE] 一键自动制片完成！", step=4)
            return dict(proxy_job.outputs)

        with lock:
            if jobs.is_slug_active(slug):
                return jsonify({"error": f"项目 '{slug}' 正在运行任务，请等待完成后重试"}), 409
            task = jobs.submit_task(
                "video_build",
                slug,
                f"一键自动制片 · {slug}",
                _worker,
                project_dir=pdir,
                total_steps=4,
            )
        _log_api("INFO", "render", f"启动一键自动制片任务: {slug}", project=slug, job_id=task["id"], t0=t0, detail={"mode": mode, "skip_clean": skip_clean})
        return jsonify(task), 202

    @app.get("/api/jobs/<job_id>")
    def api_get_job(job_id: str):
        job = jobs.get_job(job_id)
        if not job:
            return jsonify({"error": "未找到构建任务"}), 404
        return jsonify(job)

    @app.post("/api/jobs/<job_id>/cancel")
    def api_cancel_job(job_id: str):
        job = jobs.cancel(job_id)
        return jsonify(job)

    def _sse_response_for(task_id: str) -> Response:
        since_raw = request.args.get("since_log")
        since_log: Optional[int] = None
        if since_raw is not None and since_raw != "":
            try:
                since_log = max(0, int(since_raw))
            except (TypeError, ValueError):
                since_log = None
        last_event_id = request.headers.get("Last-Event-ID")
        include_full_logs = True if _is_truthy(request.args.get("full_logs")) else None
        return Response(
            jobs.iter_events(
                task_id,
                since_log=since_log,
                last_event_id=last_event_id,
                include_id=True,
                include_full_logs=include_full_logs,
            ),
            mimetype="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/jobs/<job_id>/events")
    def api_job_events(job_id: str):
        return _sse_response_for(job_id)

    @app.get("/api/tasks")
    def api_list_tasks():
        slug_filter = request.args.get("slug", "").strip()
        kind_filter = request.args.get("kind", "").strip()
        status_filter = request.args.get("status", "").strip()
        q_filter = request.args.get("q", "").strip()
        include_logs = _is_truthy(request.args.get("include_logs"))
        include_deleted = _is_truthy(request.args.get("include_deleted"))
        limit = _parse_int_arg("limit", 150, minimum=1, maximum=1000)
        offset = _parse_int_arg("offset", 0, minimum=0, maximum=100000)
        limit_groups = _parse_int_arg("limit_groups", 50, minimum=1, maximum=200)
        offset_groups = _parse_int_arg("offset_groups", 0, minimum=0, maximum=100000)
        per_group_limit = _parse_int_arg("per_group_limit", 50, minimum=1, maximum=500)

        project_map: Dict[str, dict] = {}
        matching_slugs: List[str] = []

        if slug_filter:
            # Fast single-project cached summary lookup — never scans all 20+ projects!
            if slug_filter != "_system":
                try:
                    pdir = _project_dir(slug_filter, must_exist=True)
                    project_map[slug_filter] = _get_project_summary(pdir)
                except (ValueError, FileNotFoundError):
                    pass
            project_slugs = sorted(d.name for d in _iter_project_dirs())
        elif q_filter:
            all_summaries = _collect_project_summaries()
            project_map = {p["slug"]: p for p in all_summaries}
            q_lower = q_filter.lower()
            matching_slugs = [
                p["slug"]
                for p in all_summaries
                if q_lower in str(p.get("title") or "").lower()
                or q_lower in str(p.get("slug") or "").lower()
            ]
            project_slugs = sorted(project_map.keys())
        else:
            project_slugs = sorted(d.name for d in _iter_project_dirs())

        eff_allowed_slugs = None if include_deleted else project_slugs

        tasks_list = jobs.list_tasks(
            slug=slug_filter,
            kind=kind_filter,
            status=status_filter,
            q=q_filter,
            matching_slugs=matching_slugs,
            allowed_slugs=eff_allowed_slugs,
            limit=limit,
            offset=offset,
            include_logs=include_logs,
        )

        grouped_result = jobs.list_project_groups(
            slug=slug_filter,
            kind=kind_filter,
            status=status_filter,
            q=q_filter,
            matching_slugs=matching_slugs,
            allowed_slugs=eff_allowed_slugs,
            limit_groups=limit_groups,
            offset_groups=offset_groups,
            per_group_limit=per_group_limit,
            include_logs=include_logs,
        )

        # Hydrate metadata only for the paginated groups returned
        store = jobs.get_store()
        need_meta_slugs = [
            str(g["slug"])
            for g in grouped_result["groups"]
            if str(g["slug"]) != "_system" and str(g["slug"]) not in project_map
        ]
        if need_meta_slugs:
            cached_map = store.load_project_summary_cache() if store is not None else None
            pending_upserts: List[Tuple[str, str, Dict[str, Any]]] = []
            for gs in need_meta_slugs:
                try:
                    pdir = _project_dir(gs, must_exist=True)
                    project_map[gs] = _get_project_summary(
                        pdir,
                        cached_map=cached_map,
                        pending_upserts=pending_upserts,
                    )
                except (ValueError, FileNotFoundError):
                    pass
            if store is not None and pending_upserts:
                store.upsert_project_summaries(pending_upserts)

        groups = []
        for grp in grouped_result["groups"]:
            p_slug = str(grp["slug"])
            p_info = project_map.get(p_slug)
            fallback_title = (
                "系统任务"
                if p_slug == "_system"
                else p_slug
            )
            groups.append(
                {
                    "slug": p_slug,
                    "project_exists": bool(p_info),
                    "project_title": p_info["title"] if p_info else fallback_title,
                    "project_type": p_info["project_type"] if p_info else "",
                    "skill_id": p_info["skill_id"] if p_info else "",
                    "stage_state": p_info["stage_state"] if p_info else None,
                    "latest_status": grp["latest_status"],
                    "overall_status": grp["overall_status"],
                    "latest_updated_at": grp["latest_updated_at"],
                    "counts": grp["counts"],
                    "tasks": grp["tasks"],
                }
            )

        return jsonify(
            {
                "tasks": tasks_list,
                "groups": groups,
                "total_groups": grouped_result["total_groups"],
                "total_matching_tasks": grouped_result["total_matching_tasks"],
                "limit_groups": grouped_result["limit_groups"],
                "offset_groups": grouped_result["offset_groups"],
                "per_group_limit": grouped_result["per_group_limit"],
                "include_logs": include_logs,
                "projects": project_slugs,
                "stats": jobs.task_stats(allowed_slugs=eff_allowed_slugs),
            }
        )

    @app.get("/api/tasks/<task_id>")
    def api_get_task(task_id: str):
        task = jobs.get_job(task_id)
        if not task:
            return jsonify({"error": "未找到任务"}), 404
        enriched = dict(task)
        direct_logs = ops_logger.query(job_id=task_id, limit=100).get("entries", [])
        enriched["ops_logs"] = direct_logs
        if not direct_logs and task.get("slug"):
            enriched["project_ops_logs"] = ops_logger.query(project=str(task["slug"]), limit=20).get("entries", [])
        else:
            enriched["project_ops_logs"] = []
        return jsonify(enriched)

    @app.post("/api/tasks/<task_id>/cancel")
    def api_cancel_task(task_id: str):
        task = jobs.cancel(task_id)
        return jsonify(task)

    @app.get("/api/tasks/<task_id>/events")
    def api_task_events(task_id: str):
        return _sse_response_for(task_id)

    @app.get("/api/logs")
    def api_list_logs():
        level = request.args.get("level", "").strip()
        module = request.args.get("module", "").strip()
        project = request.args.get("project", "").strip()
        job_id = request.args.get("job_id", "").strip()
        q = request.args.get("q", "").strip()
        limit = _parse_int_arg("limit", 200, minimum=0, maximum=2000)
        offset = _parse_int_arg("offset", 0, minimum=0, maximum=100000)
        return jsonify(
            ops_logger.query(
                level=level,
                module=module,
                project=project,
                job_id=job_id,
                q=q,
                limit=limit,
                offset=offset,
            )
        )

    @app.get("/api/logs/export")
    def api_export_logs():
        project = request.args.get("project", "").strip()
        limit = _parse_int_arg("limit", 500, minimum=1, maximum=5000)
        bundle_json = ops_logger.export_bundle(project=project, limit=limit)
        return Response(
            bundle_json,
            mimetype="application/json; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="factory-diagnostics.json"'},
        )

    @app.get("/api/logs/<entry_id>")
    def api_get_log_entry(entry_id: str):
        entry = ops_logger.get_entry(entry_id)
        if entry is None:
            return jsonify({"error": "未找到对应日志条目"}), 404
        return jsonify(entry)

    @app.get("/api/skills")
    def api_list_skills():
        return jsonify({"skills": list_skills(_skills_root())})

    @app.post("/api/skills")
    def api_create_skill():
        t0 = time.monotonic()
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValueError("请求体必须为 JSON 对象")
        skills_base = _ensure_writable_skills_root()
        try:
            skill = save_skill(skills_base, body, allow_overwrite=False)
        except FileExistsError as exc:
            _log_api("WARN", "system", f"新建 Skill 冲突: {exc}", t0=t0, detail={"id": body.get("id")})
            return jsonify({"error": str(exc)}), 409
        except (ValidationError, ValueError) as exc:
            _log_api("WARN", "system", f"新建 Skill 校验失败: {exc}", t0=t0, detail={"id": body.get("id")})
            return jsonify({"error": str(exc)}), 400
        _log_api(
            "INFO",
            "system",
            f"新建自定义 Skill: {skill['id']} (v{skill['version']})",
            t0=t0,
            detail={"id": skill["id"], "name": skill["name"], "version": skill["version"]},
        )
        return jsonify(skill), 201

    @app.get("/api/skills/<skill_id>")
    def api_get_skill(skill_id: str):
        from factory.video_reverse import get_skill_reference_report

        skill = get_skill(_skills_root(), skill_id)
        if skill is None:
            return jsonify({"error": f"未找到 Skill: {skill_id}"}), 404
        rep = get_skill_reference_report(skill["skill_dir"], skill["id"])
        skill["has_reference_report"] = bool(rep)
        skill["reference_report"] = rep
        return jsonify(skill)

    @app.get("/api/skills/<skill_id>/report/<path:rel_path>")
    def api_get_skill_report_file(skill_id: str, rel_path: str):
        from factory.video_reverse import REFERENCE_REPORT_DIRNAME

        skill = get_skill(_skills_root(), skill_id)
        if skill is None:
            return jsonify({"error": f"未找到 Skill: {skill_id}"}), 404
        report_root = (Path(skill["skill_dir"]) / REFERENCE_REPORT_DIRNAME).resolve()
        if not report_root.is_dir():
            return jsonify({"error": "该模板没有关联的参考视频拆解报告"}), 404
        target = (report_root / rel_path).resolve()
        if not target.is_relative_to(report_root) or not target.is_file():
            return jsonify({"error": "未找到报告资源或路径越界"}), 404
        return send_file(target)

    @app.post("/api/skills/from-video")
    def api_skill_from_video():
        from factory.video_reverse import build_skill_from_reference_video

        t0 = time.monotonic()
        skills_base = _ensure_writable_skills_root()
        f = request.files.get("video") or request.files.get("file")
        if not f or not (f.filename or "").strip():
            raise ValueError("请上传参考视频文件（支持 .mp4 / .mov / .webm / .m4v）")
        safe_name = _sanitize_filename(f.filename, VIDEO_EXTS)
        skill_id = str(request.form.get("skill_id") or "").strip()
        skill_name = str(request.form.get("name") or "").strip()
        description = str(request.form.get("description") or "").strip()
        overwrite = _is_truthy(request.form.get("overwrite", "true"))

        with tempfile.TemporaryDirectory() as tmp:
            tmp_vid = Path(tmp) / safe_name
            f.save(tmp_vid)
            try:
                skill = build_skill_from_reference_video(
                    skills_base,
                    tmp_vid,
                    skill_id=skill_id,
                    skill_name=skill_name,
                    description=description,
                    overwrite=overwrite,
                )
            except FileExistsError as exc:
                _log_api("WARN", "system", f"从参考视频生成 Skill 冲突: {exc}", t0=t0)
                return jsonify({"error": str(exc)}), 409
            except (ValidationError, ValueError) as exc:
                _log_api("WARN", "system", f"从参考视频生成 Skill 失败: {exc}", t0=t0)
                return jsonify({"error": str(exc)}), 400
        _log_api(
            "INFO",
            "system",
            f"从参考视频提取模板成功: {skill['id']} ({safe_name})",
            t0=t0,
            detail={"id": skill["id"], "name": skill["name"], "source_video": safe_name},
        )
        return jsonify(skill), 201

    @app.put("/api/skills/<skill_id>")
    def api_update_skill(skill_id: str):
        t0 = time.monotonic()
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValueError("请求体必须为 JSON 对象")
        body_id = str(body.get("id") or "").strip()
        if body_id and body_id != skill_id:
            raise ValueError("路径与请求体中的 Skill ID 不一致")
        skills_base = _ensure_writable_skills_root()
        existing = get_skill(skills_base, skill_id)
        if existing is None:
            return jsonify({"error": f"未找到 Skill: {skill_id}"}), 404
        merged = {
            "id": skill_id,
            "name": existing.get("name", skill_id),
            "version": existing.get("version", "1.0.0"),
            "description": existing.get("description", ""),
            "inputs": existing.get("inputs", {}),
            "constraints": existing.get("constraints", {}),
            "tools": existing.get("tools", {}),
            "workflow": existing.get("workflow", []),
            "outputs": existing.get("outputs", []),
            "quality_gates": existing.get("quality_gates", []),
            "guide_markdown": existing.get("guide_markdown", ""),
        }
        for key in merged:
            if key != "id" and key in body:
                merged[key] = body[key]
        try:
            skill = save_skill(skills_base, merged, allow_overwrite=True)
        except (ValidationError, ValueError) as exc:
            _log_api("WARN", "system", f"更新 Skill 校验失败 ({skill_id}): {exc}", t0=t0)
            return jsonify({"error": str(exc)}), 400
        _log_api(
            "INFO",
            "system",
            f"更新 Skill 规范: {skill['id']} (v{skill['version']})",
            t0=t0,
            detail={"id": skill["id"], "name": skill["name"], "version": skill["version"], "is_builtin": skill["is_builtin"]},
        )
        return jsonify(skill)

    @app.delete("/api/skills/<skill_id>")
    def api_delete_skill(skill_id: str):
        t0 = time.monotonic()
        skills_base = _ensure_writable_skills_root()
        delete_skill(skills_base, skill_id)
        _log_api("INFO", "system", f"删除自定义 Skill: {skill_id}", t0=t0, detail={"id": skill_id})
        return jsonify({"deleted": skill_id})

    @app.post("/api/skills/upload")
    def api_upload_skill():
        t0 = time.monotonic()
        skills_base = _ensure_writable_skills_root()
        overwrite = _is_truthy(request.form.get("overwrite", "true"))

        uploaded_files = []
        for key in ("archive", "file", "manifest", "guide", "files"):
            uploaded_files.extend(request.files.getlist(key))
        uploaded_files = [f for f in uploaded_files if f and (f.filename or "").strip()]
        if not uploaded_files:
            raise ValueError("请上传 Skill 压缩包（.zip）或 skill.yaml（可同时附带 SKILL.md）")

        zip_file = next((f for f in uploaded_files if Path(f.filename or "").suffix.lower() == ".zip"), None)
        try:
            if zip_file is not None:
                skill = install_skill_from_zip(skills_base, zip_file.read(), overwrite=overwrite)
            else:
                manifest_f = next(
                    (f for f in uploaded_files if Path(f.filename or "").name.lower() in ("skill.yaml", "skill.yml") or Path(f.filename or "").suffix.lower() in (".yaml", ".yml")),
                    None,
                )
                if manifest_f is None:
                    raise ValueError("请上传 .zip 压缩包或包含 skill.yaml 的文件")
                guide_f = next(
                    (f for f in uploaded_files if Path(f.filename or "").suffix.lower() == ".md"),
                    None,
                )
                skill = install_skill_from_files(
                    skills_base,
                    manifest_f.read(),
                    guide_f.read() if guide_f is not None else b"",
                    overwrite=overwrite,
                )
        except FileExistsError as exc:
            _log_api("WARN", "system", f"上传 Skill 冲突: {exc}", t0=t0)
            return jsonify({"error": str(exc)}), 409
        except (ValidationError, ValueError) as exc:
            _log_api("WARN", "system", f"上传 Skill 校验失败: {exc}", t0=t0)
            return jsonify({"error": str(exc)}), 400

        _log_api(
            "INFO",
            "system",
            f"上传安装 Skill: {skill['id']} (v{skill['version']})",
            t0=t0,
            detail={"id": skill["id"], "name": skill["name"], "version": skill["version"]},
        )
        return jsonify(skill), 201

    @app.post("/api/skills/recommend")
    def api_recommend_skill():
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValueError("请求体必须为 JSON 对象")
        return jsonify(recommend_skill(body, root_dir=_skills_root()))

    @app.get("/api/projects/<slug>/files/<path:subpath>")
    def api_project_file(slug: str, subpath: str):
        pdir = _project_dir(slug, must_exist=True)
        norm = subpath.lstrip("/")
        if not any(norm.startswith(prefix) for prefix in ALLOWED_FILE_PREFIXES):
            return jsonify({"error": "不允许访问该目录"}), 403
        target = (pdir / norm).resolve()
        if not target.is_relative_to(pdir.resolve()) or not target.is_file():
            return jsonify({"error": "未找到请求的文件"}), 404
        download = request.args.get("download") in ("1", "true", "yes")
        return send_file(target, conditional=True, as_attachment=download, download_name=target.name)

    @app.get("/api/voices")
    def api_voices():
        cfg = _cfg()
        entries = cfg.registry.load_all()
        custom_list = []
        for alias, entry in sorted(entries.items()):
            demo_path = Path(entry.get("demo_audio_path") or "") if entry.get("demo_audio_path") else None
            has_demo = bool(demo_path and demo_path.is_file())
            custom_list.append(
                {
                    "alias": entry.get("alias", alias),
                    "speaker_id": entry.get("speaker_id", ""),
                    "resource_id": entry.get("resource_id", "seed-icl-2.0"),
                    "is_postpaid_custom": bool(entry.get("is_postpaid_custom")),
                    "confirmed_for_production": bool(entry.get("confirmed_for_production")),
                    "has_demo": has_demo,
                }
            )
        env_clone_id = cfg.get("VOLC_CLONE_SPEAKER_ID", "")
        if env_clone_id and not any(c["speaker_id"] == env_clone_id for c in custom_list):
            custom_list.insert(
                0,
                {
                    "alias": "my-voice",
                    "speaker_id": env_clone_id,
                    "resource_id": cfg.get("VOLC_CLONE_RESOURCE_ID", "seed-icl-2.0"),
                    "is_postpaid_custom": False,
                    "confirmed_for_production": True,
                    "has_demo": False,
                },
            )
        volc_configured = bool(cfg.get("VOLC_API_KEY") or (cfg.get("VOLC_APP_ID") and cfg.get("VOLC_ACCESS_KEY")))
        official_speaker = cfg.get("VOLC_DEFAULT_SPEAKER", "zh_female_vv_uranus_bigtts")
        official_res = cfg.get("VOLC_RESOURCE_ID", "seed-tts-2.0")
        official_ver = "3.0" if official_res in ("seed-tts-3.0", "doubao-seed-tts-3.0") else "2.0"
        qwen_key, qwen_key_source = resolve_dashscope_api_key(cfg)
        qwen_model = cfg.get("QWEN_TTS_MODEL", DEFAULT_QWEN_TTS_MODEL) or DEFAULT_QWEN_TTS_MODEL
        qwen_voice = cfg.get("QWEN_TTS_VOICE", DEFAULT_QWEN_TTS_VOICE) or DEFAULT_QWEN_TTS_VOICE
        builtins = [
            {
                "profile": "pro",
                "label": f"豆包官方音色（Seed-TTS {official_ver}）",
                "provider": "volcengine",
                "voice": official_speaker,
                "requires_key": True,
                "configured": volc_configured,
            },
            {
                "profile": "qwen",
                "label": "阿里千问语音（Qwen3-TTS / CosyVoice）",
                "provider": "qwen",
                "model": qwen_model,
                "voice": qwen_voice,
                "requires_key": True,
                "configured": bool(qwen_key),
                "key_source": qwen_key_source,
            },
            {
                "profile": "draft",
                "label": "免费离线语音（macOS 系统）",
                "provider": "macos_say",
                "voice": "Tingting",
                "requires_key": False,
            },
            {
                "profile": "free",
                "label": "免费云端语音（Edge，受限时自动降级）",
                "provider": "edge",
                "voice": cfg.get("EDGE_DEFAULT_VOICE", "zh-CN-YunxiNeural"),
                "requires_key": False,
            },
        ]
        if is_kokoro_ready(root, cfg.get("KOKORO_MODEL_DIR", "")):
            builtins.insert(
                2,
                {
                    "profile": "local-hd",
                    "label": "本地免费神经语音（Kokoro-82M 离线）",
                    "provider": "kokoro",
                    "voice": cfg.get("KOKORO_DEFAULT_VOICE", "zm_yunjian"),
                    "requires_key": False,
                },
            )
        return jsonify({"builtins": builtins, "cloned": custom_list})

    @app.post("/api/voices/preview-sample")
    def api_preview_voice_sample():
        from factory.tts import create_tts_provider

        t0 = time.monotonic()
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return jsonify({"error": "请求体必须为 JSON 对象"}), 400

        profile = str(body.get("profile") or "draft").strip()
        voice = str(body.get("voice") or "").strip()
        resource_id = str(body.get("resource_id") or "").strip()
        provider = str(body.get("provider") or "").strip()
        text = str(body.get("text") or "").strip() or DEFAULT_VOICE_SAMPLE_TEXT
        if len(text) > 200:
            text = text[:200]

        cache_dir = root / "voices" / "sample_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        cfg = _cfg()
        tts = None
        try:
            tts = create_tts_provider(
                config=cfg,
                cache_dir=cache_dir,
                profile=profile,
                explicit_provider=provider,
                explicit_voice=voice,
                explicit_resource_id=resource_id,
            )
            cache_target = tts.cache_path_for(text)
            cache_hit = cache_target.is_file()
            wav_path = tts.synthesize(text)
        except Exception as exc:
            _log_api(
                "ERROR",
                "tts",
                f"音色试听失败 (profile={profile}, voice={voice or 'default'}): {exc}",
                t0=t0,
                detail={"profile": profile, "voice": voice, "resource_id": resource_id},
            )
            return jsonify({"error": f"音色试听失败: {exc}"}), 400
        finally:
            if tts is not None:
                tts.close()

        _log_api(
            "INFO",
            "tts",
            f"音色试听{'命中缓存' if cache_hit else '合成完成'} (profile={profile}, voice={tts.voice.voice})",
            t0=t0,
            detail={
                "profile": profile,
                "provider": tts.voice.provider,
                "voice": tts.voice.voice,
                "resource_id": tts.voice.resource_id,
                "cache_hit": cache_hit,
            },
        )
        resp = send_file(wav_path, mimetype="audio/wav", conditional=False)
        resp.headers["X-Voice-Sample-Cache"] = "HIT" if cache_hit else "MISS"
        return resp

    @app.post("/api/voices/test-qwen")
    def api_test_qwen_key():
        t0 = time.monotonic()
        body = request.get_json(silent=True) or {}
        model = str(body.get("model") or "").strip() if isinstance(body, dict) else ""
        voice = str(body.get("voice") or "").strip() if isinstance(body, dict) else ""
        api_key_override = str(body.get("api_key") or "").strip() if isinstance(body, dict) else ""
        cfg = _cfg()
        result = test_qwen_tts_key(
            cfg,
            model=model,
            voice=voice,
            api_key_override=api_key_override,
        )
        msg = str(result.get("message") or "")
        if api_key_override and api_key_override in msg:
            msg = msg.replace(api_key_override, "***")
            result["message"] = msg
        _log_api(
            "INFO" if result.get("granted") else "WARN",
            "tts",
            f"千问语音连通测试: {msg}",
            t0=t0,
            detail={
                "granted": bool(result.get("granted")),
                "status": result.get("status"),
                "model": result.get("model"),
                "voice": result.get("voice"),
                "key_source": result.get("key_source"),
            },
        )
        return jsonify(result)

    @app.post("/api/voices/test-key")
    def api_test_volc_key():
        import uuid
        import httpx

        t0 = time.monotonic()
        cfg = _cfg()
        api_key = cfg.get("VOLC_API_KEY")
        app_id = cfg.get("VOLC_APP_ID")
        access_key = cfg.get("VOLC_ACCESS_KEY")
        if not api_key and not (app_id and access_key):
            _log_api("WARN", "tts", "豆包语音权限检测失败：未配置 API Key", t0=t0)
            return jsonify({"error": "请先在上方填写并保存火山豆包 API Key"}), 400

        base_headers = {"Content-Type": "application/json"}
        if api_key:
            base_headers["X-Api-Key"] = api_key
        else:
            base_headers["X-Api-App-Id"] = app_id
            base_headers["X-Api-Access-Key"] = access_key

        clone_spk = cfg.get("VOLC_CLONE_SPEAKER_ID", "")
        if not clone_spk:
            reg_entry = cfg.registry.get("my-voice")
            if reg_entry:
                clone_spk = reg_entry.get("speaker_id", "")
        official_spk = cfg.get("VOLC_DEFAULT_SPEAKER", "zh_female_vv_uranus_bigtts")

        def probe(resource_id: str, speaker: str) -> dict:
            if not speaker:
                return {"granted": False, "status": 0, "message": "未填写音色 ID"}
            hdrs = {
                **base_headers,
                "X-Api-Resource-Id": resource_id,
                "X-Api-Request-Id": str(uuid.uuid4()),
            }
            payload = {
                "user": {"uid": "video-factory-check"},
                "req_params": {
                    "text": "测试",
                    "speaker": speaker,
                    "audio_params": {"format": "pcm", "sample_rate": 24000},
                },
            }
            try:
                with httpx.stream(
                    "POST",
                    "https://openspeech.bytedance.com/api/v3/tts/unidirectional",
                    headers=hdrs,
                    json=payload,
                    timeout=15.0,
                ) as resp:
                    if resp.status_code == 200:
                        return {"granted": True, "status": 200, "message": f"已开通且发声正常（{speaker}）"}
                    raw = resp.read().decode("utf-8", "replace")
                    if "not granted" in raw:
                        return {"granted": False, "status": resp.status_code, "message": "当前 API Key 未开通此资源权限，请在豆包语音控制台勾选开通"}
                    return {"granted": False, "status": resp.status_code, "message": raw[:180]}
            except Exception as exc:
                return {"granted": False, "status": 0, "message": f"连接失败: {type(exc).__name__}"}

        def probe_v3_tts3(speaker: str) -> dict:
            if not api_key:
                return {"granted": False, "status": 0, "message": "3.0 仅支持新版 VOLC_API_KEY"}
            if not speaker:
                return {"granted": False, "status": 0, "message": "未填写音色 ID"}
            url = f"https://voice.cn-beijing.volces.com/api/v3/text-to-speech/{speaker}/streaming"
            payload = {
                "model_id": "doubao-seed-tts-3.0",
                "text": "测试",
                "enable_subtitle": True,
                "output_format": {"format": "pcm", "sample_rate": 24000},
            }
            try:
                with httpx.Client(trust_env=False, timeout=15.0) as c:
                    with c.stream("POST", url, headers={"X-Api-Key": api_key, "Content-Type": "application/json"}, json=payload) as resp:
                        if resp.status_code == 200:
                            return {"granted": True, "status": 200, "message": f"3.0 已开通且支持逐字时间戳（{speaker}）"}
                        raw = resp.read().decode("utf-8", "replace")
                        return {"granted": False, "status": resp.status_code, "message": raw[:180]}
            except Exception as exc:
                return {"granted": False, "status": 0, "message": f"连接失败: {type(exc).__name__}"}

        v2_official_spk = (
            official_spk
            if official_spk.endswith("_uranus_bigtts") and not official_spk.endswith("_v3_uranus_bigtts")
            else "zh_male_m191_uranus_bigtts"
        )
        v3_official_spk = (
            official_spk
            if official_spk.endswith("_v3_uranus_bigtts")
            else "multi_male_m191_v3_uranus_bigtts"
        )
        result_payload = {
            "clone_2_0": probe(cfg.get("VOLC_CLONE_RESOURCE_ID", "seed-icl-2.0"), clone_spk)
            if cfg.get("VOLC_CLONE_RESOURCE_ID", "seed-icl-2.0") != "seed-tts-3.0"
            else probe_v3_tts3(clone_spk),
            "official_2_0": probe("seed-tts-2.0", v2_official_spk),
            "official_3_0": probe_v3_tts3(v3_official_spk),
        }
        any_granted = any(v.get("granted") for v in result_payload.values())
        _log_api(
            "INFO" if any_granted else "WARN",
            "tts",
            "完成豆包语音 Key 权限检测",
            t0=t0,
            detail={k: {"granted": v.get("granted"), "status": v.get("status")} for k, v in result_payload.items()},
        )
        return jsonify(result_payload)

    @app.post("/api/voices/clone")
    def api_clone_voice():
        t0 = time.monotonic()
        audio = request.files.get("audio")
        if not audio or not audio.filename:
            raise ValueError("请上传 10~20 秒清晰录音样本（.wav / .mp3 / .m4a）")
        safe_name = _sanitize_filename(audio.filename, AUDIO_EXTS)
        alias = (request.form.get("alias") or "my-voice").strip()
        speaker_id = (request.form.get("speaker_id") or "").strip()
        custom_id = (request.form.get("custom_id") or "").strip()
        reference_text = (request.form.get("text") or "").strip()
        cfg = _cfg()

        with tempfile.TemporaryDirectory() as tmp:
            tmp_audio = Path(tmp) / safe_name
            audio.save(tmp_audio)
            try:
                entry = clone_personal_voice(
                    config=cfg,
                    audio_path=tmp_audio,
                    alias=alias,
                    speaker_id=speaker_id,
                    custom_speaker_id=custom_id,
                    reference_text=reference_text,
                )
            except (RuntimeError, TimeoutError) as exc:
                _log_api("ERROR", "tts", f"声音复刻失败 ({alias}): {exc}", t0=t0)
                return jsonify({"error": str(exc)}), 502
        _log_api("INFO", "tts", f"个人声音复刻完成: {alias}", t0=t0, detail={"alias": alias, "speaker_id": entry.get("speaker_id")})
        return jsonify({"entry": entry}), 201

    @app.post("/api/voices/<alias>/confirm")
    def api_confirm_voice(alias: str):
        t0 = time.monotonic()
        VoiceRegistry._validate_alias(alias)
        entry = _cfg().registry.confirm(alias)
        _log_api("INFO", "tts", f"确认激活复刻音色: {alias}", t0=t0, detail={"alias": alias})
        return jsonify({"entry": entry})

    @app.get("/api/voices/<alias>/demo")
    def api_voice_demo(alias: str):
        VoiceRegistry._validate_alias(alias)
        cfg = _cfg()
        entry = cfg.registry.get(alias)
        if not entry or not entry.get("demo_audio_path"):
            return jsonify({"error": "该音色没有可用的试听样音"}), 404
        demo_path = Path(entry["demo_audio_path"]).resolve()
        voices_root = (root / "voices").resolve()
        if not demo_path.is_relative_to(voices_root) or not demo_path.is_file():
            return jsonify({"error": "试听样音文件不存在或路径越界"}), 404
        return send_file(demo_path, conditional=True)

    @app.get("/api/settings")
    def api_get_settings():
        dotenv_vals = parse_dotenv(root / ".env")
        cfg = _cfg()
        fields: Dict[str, dict] = {}
        for k in ENV_MANAGED_KEYS:
            val = cfg.get(k, "")
            if k in ENV_SECRET_KEYS:
                fields[k] = {
                    "is_secret": True,
                    "configured": bool(val),
                    "masked": _mask_secret(val),
                    "in_dotenv": bool(dotenv_vals.get(k, "").strip()),
                }
            else:
                fields[k] = {
                    "is_secret": False,
                    "value": val,
                }
        qwen_key, qwen_key_source = resolve_dashscope_api_key(cfg)
        try:
            from factory.eval_multimodal import detect_eval_asr_backend, detect_eval_vlm_backend

            eval_vlm = detect_eval_vlm_backend(cfg)
            eval_asr = detect_eval_asr_backend(cfg)
        except Exception as exc:
            eval_vlm = {
                "mode": (cfg.get("EVAL_VLM_MODE", "auto") or "auto").strip().lower(),
                "backend": "none",
                "model": cfg.get("EVAL_VLM_MODEL", ""),
                "base_url": cfg.get("EVAL_VLM_BASE_URL", ""),
                "isolated": True,
                "configured": False,
                "reason": str(exc),
            }
            eval_asr = {
                "mode": (cfg.get("EVAL_ASR_MODE", "auto") or "auto").strip().lower(),
                "backend": "none",
                "model": cfg.get("EVAL_ASR_MODEL", ""),
                "base_url": cfg.get("EVAL_ASR_BASE_URL", ""),
                "configured": False,
                "reason": str(exc),
            }
        return jsonify(
            {
                "settings": fields,
                "polish": detect_polish_backend(cfg),
                "eval_vlm": eval_vlm,
                "eval_asr": eval_asr,
                "qwen_presets": QWEN_TTS_PRESET_VOICES,
                "qwen_key_detected": bool(qwen_key),
                "qwen_key_source": qwen_key_source,
            }
        )

    @app.put("/api/settings")
    def api_put_settings():
        t0 = time.monotonic()
        body = request.get_json(silent=True) or {}
        raw_values = body.get("values") or {}
        clear_secrets = set(body.get("clear_secrets") or []) & ENV_SECRET_KEYS
        if not isinstance(raw_values, dict):
            raise ValueError("values 必须是键值对象")

        updates: Dict[str, str] = {}
        for key, val in raw_values.items():
            if key not in ENV_MANAGED_KEYS:
                continue
            text = str(val or "").strip()
            if key in ENV_SECRET_KEYS and not text:
                continue
            updates[key] = text

        _update_dotenv_file(root / ".env", updates, clear_secrets)
        # Keep my-voice registry synced when user edits VOLC_CLONE_SPEAKER_ID directly in Settings
        new_clone_spk = updates.get("VOLC_CLONE_SPEAKER_ID", "").strip()
        if new_clone_spk:
            cfg = _cfg()
            existing = cfg.registry.get("my-voice")
            if not existing or not (existing.get("is_postpaid_custom") and not existing.get("confirmed_for_production")):
                cfg.registry.register(
                    alias="my-voice",
                    speaker_id=new_clone_spk,
                    resource_id=updates.get("VOLC_CLONE_RESOURCE_ID") or cfg.get("VOLC_CLONE_RESOURCE_ID", "seed-icl-2.0"),
                    is_postpaid_custom=False,
                    confirmed_for_production=True,
                    demo_audio_path=existing.get("demo_audio_path", "") if existing else "",
                )
        _log_api(
            "INFO",
            "system",
            f"保存模型与语音配置（更新 {len(updates)} 项，清除密钥 {len(clear_secrets)} 项）",
            t0=t0,
            detail={
                "updated_keys": sorted(updates.keys()),
                "cleared_secrets": sorted(clear_secrets),
            },
        )
        return api_get_settings()

    return app
