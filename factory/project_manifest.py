from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from factory.schema import VideoScript, load_script
from factory.skill_registry import get_skill

MANIFEST_REL_PATH = Path("work") / "project_manifest.json"
LEGACY_META_REL_PATH = Path("work") / "project_meta.json"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(131072):
            h.update(chunk)
    return h.hexdigest()


def _atomic_write_json(dst: Path, payload: Dict[str, Any]) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=dst.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _manifest_path(project_dir: Path) -> Path:
    return Path(project_dir) / MANIFEST_REL_PATH


def _load_raw_manifest(project_dir: Path) -> Optional[Dict[str, Any]]:
    path = _manifest_path(project_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _load_legacy_meta(project_dir: Path) -> Dict[str, str]:
    path = Path(project_dir) / LEGACY_META_REL_PATH
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _normalize_rel_paths(paths: List[str]) -> set[str]:
    norm: set[str] = set()
    for raw in paths:
        cleaned = str(raw or "").replace("\\", "/").strip()
        if cleaned.startswith("./"):
            cleaned = cleaned[2:]
        cleaned = cleaned.strip("/")
        if cleaned:
            norm.add(cleaned)
    return norm


def _scan_input_sources(
    project_dir: Path,
    prev_by_path: Dict[str, Dict[str, Any]],
    *,
    allow_rebaseline: bool = False,
    rebaseline_paths: Optional[set[str]] = None,
) -> List[Dict[str, Any]]:
    pdir = Path(project_dir).resolve()
    inputs_dir = pdir / "inputs"
    assets: List[Dict[str, Any]] = []
    seen_paths: set[str] = set()

    if inputs_dir.is_dir():
        for idx, item in enumerate(sorted(inputs_dir.rglob("*")), start=1):
            if not item.is_file():
                continue
            rel_inside = item.relative_to(inputs_dir)
            if any(part.startswith(".") for part in rel_inside.parts):
                continue
            rel = item.relative_to(pdir).as_posix()
            ext = item.suffix.lower().lstrip(".")
            prev = prev_by_path.get(rel)

            # Selective rebaseline must not silently ingest unrelated new files.
            if prev is None and rebaseline_paths is not None and rel not in rebaseline_paths:
                continue

            seen_paths.add(rel)
            sha = _sha256_file(item)
            size_bytes = item.stat().st_size
            is_locked = bool((prev or {}).get("locked") or ext == "pptx")

            # Preserve existing locked baseline unless explicit rebaseline is requested for this path.
            can_update_baseline = (
                prev is None
                or not is_locked
                or (allow_rebaseline and (rebaseline_paths is None or rel in rebaseline_paths))
            )
            if prev is not None and rebaseline_paths is not None and rel not in rebaseline_paths:
                can_update_baseline = False

            if can_update_baseline:
                assets.append(
                    {
                        "id": (prev or {}).get("id") or f"src_{idx:02d}_{sha[:8]}",
                        "name": item.name,
                        "path": rel,
                        "kind": ext or "file",
                        "size_bytes": size_bytes,
                        "sha256": sha,
                        "rights": str((prev or {}).get("rights") or "private_local"),
                        "locked": is_locked,
                    }
                )
            else:
                prev_sha = str((prev or {}).get("sha256") or "")
                entry: Dict[str, Any] = {
                    "id": (prev or {}).get("id") or f"src_{idx:02d}_{sha[:8]}",
                    "name": str((prev or {}).get("name") or item.name),
                    "path": rel,
                    "kind": str((prev or {}).get("kind") or ext or "file"),
                    "size_bytes": int((prev or {}).get("size_bytes") if (prev or {}).get("size_bytes") is not None else size_bytes),
                    "sha256": prev_sha or sha,
                    "rights": str((prev or {}).get("rights") or "private_local"),
                    "locked": is_locked,
                }
                if prev_sha and sha != prev_sha:
                    entry["drift_detected"] = True
                    entry["current_sha256"] = sha
                assets.append(entry)

    # Preserve missing locked sources (and untouched entries during selective rebaseline)
    # so routine refreshes never silently drop deleted locked files from QA integrity checks.
    for rel, prev in prev_by_path.items():
        if rel in seen_paths:
            continue
        if rebaseline_paths is not None and rel in rebaseline_paths:
            continue
        should_keep = (
            rebaseline_paths is not None
            or (bool(prev.get("locked")) and not allow_rebaseline)
        )
        if should_keep:
            kept = dict(prev)
            kept["missing_detected"] = True
            assets.append(kept)

    return assets


def _compute_source_status(project_dir: Path, sources: List[Dict[str, Any]]) -> Dict[str, Any]:
    pdir = Path(project_dir).resolve()
    matching: List[str] = []
    modified: List[str] = []
    missing: List[str] = []
    new_unbaselined: List[str] = []
    files: List[Dict[str, Any]] = []
    has_locked_drift = False
    recorded_paths: set[str] = set()

    for src in sources:
        if not isinstance(src, dict):
            continue
        rel = str(src.get("path") or "")
        if not rel:
            continue
        recorded_paths.add(rel)
        expected_sha = str(src.get("sha256") or "")
        locked = bool(src.get("locked"))
        fp = (pdir / rel).resolve()
        if not fp.is_relative_to(pdir) or not fp.is_file():
            missing.append(rel)
            if locked:
                has_locked_drift = True
            files.append(
                {
                    "path": rel,
                    "name": str(src.get("name") or Path(rel).name),
                    "kind": str(src.get("kind") or Path(rel).suffix.lower().lstrip(".") or "file"),
                    "status": "missing",
                    "locked": locked,
                    "expected_sha256": expected_sha,
                    "current_sha256": "",
                    "size_bytes": None,
                }
            )
            continue

        actual_sha = _sha256_file(fp)
        size_bytes = fp.stat().st_size
        if expected_sha and actual_sha != expected_sha:
            modified.append(rel)
            if locked:
                has_locked_drift = True
            status = "modified"
        else:
            matching.append(rel)
            status = "matching"
        files.append(
            {
                "path": rel,
                "name": str(src.get("name") or fp.name),
                "kind": str(src.get("kind") or fp.suffix.lower().lstrip(".") or "file"),
                "status": status,
                "locked": locked,
                "expected_sha256": expected_sha,
                "current_sha256": actual_sha,
                "size_bytes": size_bytes,
            }
        )

    inputs_dir = pdir / "inputs"
    if inputs_dir.is_dir():
        for item in sorted(inputs_dir.rglob("*")):
            if not item.is_file():
                continue
            rel_inside = item.relative_to(inputs_dir)
            if any(part.startswith(".") for part in rel_inside.parts):
                continue
            rel = item.relative_to(pdir).as_posix()
            if rel in recorded_paths:
                continue
            actual_sha = _sha256_file(item)
            ext = item.suffix.lower().lstrip(".")
            new_unbaselined.append(rel)
            files.append(
                {
                    "path": rel,
                    "name": item.name,
                    "kind": ext or "file",
                    "status": "new_unbaselined",
                    "locked": ext == "pptx",
                    "expected_sha256": "",
                    "current_sha256": actual_sha,
                    "size_bytes": item.stat().st_size,
                }
            )

    return {
        "matching": matching,
        "modified": modified,
        "missing": missing,
        "new_unbaselined": new_unbaselined,
        "files": files,
        "has_drift": bool(modified or missing or new_unbaselined),
        "has_locked_drift": has_locked_drift,
    }


def _resolve_manifest_defaults(
    pdir: Path,
    existing: Dict[str, Any],
    *,
    skills_root: Optional[Path | str] = None,
    project_type: str = "",
    skill_id: str = "",
    skill_mode: str = "",
) -> Dict[str, Any]:
    legacy = _load_legacy_meta(pdir)
    eff_type = (
        str(project_type or "").strip().lower()
        or str(legacy.get("project_type") or "").strip().lower()
        or str(existing.get("project_type") or "").strip().lower()
        or "ppt"
    )
    eff_skill = (
        str(skill_id or "").strip()
        or str(legacy.get("skill_id") or "").strip()
        or str(existing.get("skill_id") or "").strip()
        or ("ppt-lecture" if eff_type == "ppt" else "knowledge-explainer")
    )
    eff_mode = (
        str(skill_mode or "").strip().lower()
        or str(legacy.get("skill_mode") or "").strip().lower()
        or str(existing.get("skill_mode") or "").strip().lower()
        or "auto"
    )
    if eff_mode not in ("auto", "manual"):
        eff_mode = "auto"

    skill_obj = get_skill(skills_root, eff_skill)
    skill_version = (
        str(skill_obj.get("version") or "1.0.0")
        if isinstance(skill_obj, dict)
        else str(existing.get("skill_version") or "1.0.0")
    )
    quality_gates = (
        list(skill_obj.get("quality_gates") or [])
        if isinstance(skill_obj, dict)
        else list(existing.get("quality_gates") or [])
    )
    return {
        "project_type": eff_type,
        "skill_id": eff_skill,
        "skill_version": skill_version,
        "skill_mode": eff_mode,
        "quality_gates": quality_gates,
    }


def refresh_project_manifest(
    project_dir: Path | str,
    *,
    skills_root: Optional[Path | str] = None,
    project_type: str = "",
    skill_id: str = "",
    skill_mode: str = "",
    allow_rebaseline: bool = False,
    rebaseline_paths: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Scan `inputs/` with SHA-256 fingerprints, sync Skill binding metadata, and persist `work/project_manifest.json`.

    Routine refreshes never silently overwrite the recorded SHA-256 baseline of an existing
    `locked=True` source file; they flag `drift_detected=True` and record `current_sha256`
    instead unless `allow_rebaseline=True` (explicit user confirmation).
    """
    pdir = Path(project_dir).resolve()
    existing = _load_raw_manifest(pdir) or {}
    meta = _resolve_manifest_defaults(
        pdir,
        existing,
        skills_root=skills_root,
        project_type=project_type,
        skill_id=skill_id,
        skill_mode=skill_mode,
    )

    prev_sources = {
        str(s.get("path")): s
        for s in (existing.get("sources") or [])
        if isinstance(s, dict) and s.get("path")
    }
    norm_paths = _normalize_rel_paths(rebaseline_paths) if rebaseline_paths is not None else None
    sources = _scan_input_sources(
        pdir,
        prev_sources,
        allow_rebaseline=allow_rebaseline,
        rebaseline_paths=norm_paths,
    )

    manifest: Dict[str, Any] = {
        "schema_version": 1,
        "project_id": pdir.name,
        "project_type": meta["project_type"],
        "skill_id": meta["skill_id"],
        "skill_version": meta["skill_version"],
        "skill_mode": meta["skill_mode"],
        "quality_gates": meta["quality_gates"],
        "policy": existing.get("policy")
        or {
            "network": "deny_by_default",
            "external_publish": False,
        },
        "sources": sources,
        "slide_order_baseline": existing.get("slide_order_baseline") or [],
        "narration_lock": existing.get("narration_lock") or None,
        "skill_runs": list(existing.get("skill_runs") or [])[-20:],
        "updated_at": _utc_now_iso(),
    }
    _atomic_write_json(_manifest_path(pdir), manifest)
    return manifest


def inspect_project_manifest(
    project_dir: Path | str,
    *,
    skills_root: Optional[Path | str] = None,
) -> Dict[str, Any]:
    """Strictly read-only inspection of `work/project_manifest.json` with live drift summary.

    Never writes or modifies `work/project_manifest.json` on disk.
    """
    pdir = Path(project_dir).resolve()
    raw = _load_raw_manifest(pdir)
    if raw is None:
        meta = _resolve_manifest_defaults(pdir, {}, skills_root=skills_root)
        base: Dict[str, Any] = {
            "schema_version": 1,
            "project_id": pdir.name,
            "project_type": meta["project_type"],
            "skill_id": meta["skill_id"],
            "skill_version": meta["skill_version"],
            "skill_mode": meta["skill_mode"],
            "quality_gates": meta["quality_gates"],
            "policy": {
                "network": "deny_by_default",
                "external_publish": False,
            },
            "sources": [],
            "slide_order_baseline": [],
            "narration_lock": None,
            "skill_runs": [],
            "updated_at": "",
            "persisted": False,
        }
        base["source_status"] = _compute_source_status(pdir, [])
        return base

    result = dict(raw)
    sources = list(raw.get("sources") or [])
    result["sources"] = sources
    result["persisted"] = True
    result["source_status"] = _compute_source_status(pdir, sources)
    return result


def rebaseline_project_manifest(
    project_dir: Path | str,
    *,
    skills_root: Optional[Path | str] = None,
    paths: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Explicitly confirm and update SHA-256 source baselines (all files or specified relative paths)."""
    pdir = Path(project_dir).resolve()
    refresh_project_manifest(
        pdir,
        skills_root=skills_root,
        allow_rebaseline=True,
        rebaseline_paths=paths,
    )
    return inspect_project_manifest(pdir, skills_root=skills_root)


def load_project_manifest(project_dir: Path | str) -> Optional[Dict[str, Any]]:
    return _load_raw_manifest(Path(project_dir).resolve())


def _narration_scenes_payload(script: VideoScript) -> Dict[str, List[Dict[str, Any]]]:
    return {
        sc.id: [
            {
                "beat_id": b.id,
                "lines": [{"text": ln.text, "tts_text": ln.tts_text} for ln in b.lines],
            }
            for b in sc.beats
        ]
        for sc in script.scenes
    }


def script_narration_signature(script: VideoScript) -> str:
    """Canonical SHA-256 over spoken narration only (`scene.id`, `beat.id`, `text`, `tts_text`, order)."""
    ordered = [
        {
            "scene_id": sc.id,
            "beats": [
                {
                    "beat_id": b.id,
                    "lines": [{"text": ln.text, "tts_text": ln.tts_text} for ln in b.lines],
                }
                for b in sc.beats
            ],
        }
        for sc in script.scenes
    ]
    canonical = json.dumps(ordered, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def narration_lines_changed(project_dir: Path | str, script: VideoScript) -> bool:
    """Return True iff spoken narration lines differ from active `narration_lock`."""
    pdir = Path(project_dir).resolve()
    manifest = _load_raw_manifest(pdir)
    nlock = manifest.get("narration_lock") if isinstance(manifest, dict) else None
    if not isinstance(nlock, dict) or not nlock.get("active"):
        return False
    locked_map = nlock.get("scenes") or {}
    return _narration_scenes_payload(script) != locked_map


def record_ppt_baseline(
    project_dir: Path | str,
    script: VideoScript,
    *,
    skills_root: Optional[Path | str] = None,
) -> Dict[str, Any]:
    """Snapshot original slide_deck order & slide image paths right after Mode-A PPT ingest."""
    pdir = Path(project_dir).resolve()
    manifest = refresh_project_manifest(pdir, skills_root=skills_root)
    manifest["slide_order_baseline"] = [
        {
            "scene_id": sc.id,
            "slide_image": sc.slide_image,
            "template": sc.template,
        }
        for sc in script.scenes
        if sc.template == "slide_deck"
    ]
    manifest["updated_at"] = _utc_now_iso()
    _atomic_write_json(_manifest_path(pdir), manifest)
    return manifest


def record_narration_lock(
    project_dir: Path | str,
    script: VideoScript,
    *,
    reason: str = "highlight_only",
    skills_root: Optional[Path | str] = None,
) -> Dict[str, Any]:
    """Snapshot verbatim locked spoken lines so QA gate can verify 100% locked narration fidelity."""
    pdir = Path(project_dir).resolve()
    manifest = refresh_project_manifest(pdir, skills_root=skills_root)
    manifest["narration_lock"] = {
        "active": True,
        "reason": reason,
        "locked_at": _utc_now_iso(),
        "signature": script_narration_signature(script),
        "scenes": _narration_scenes_payload(script),
    }
    manifest["updated_at"] = _utc_now_iso()
    _atomic_write_json(_manifest_path(pdir), manifest)
    return manifest


def clear_narration_lock(project_dir: Path | str) -> None:
    """Clear active narration lock when the user explicitly edits or rewrites script text."""
    pdir = Path(project_dir).resolve()
    manifest = _load_raw_manifest(pdir)
    if not manifest or not manifest.get("narration_lock"):
        return
    manifest["narration_lock"] = None
    manifest["updated_at"] = _utc_now_iso()
    _atomic_write_json(_manifest_path(pdir), manifest)


def record_skill_execution(
    project_dir: Path | str,
    *,
    action: str,
    skill_id: str,
    skill_version: str,
    skills_root: Optional[Path | str] = None,
    detail: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Append an auditable provenance record whenever a Skill guides an AI generation/polish/highlight run."""
    pdir = Path(project_dir).resolve()
    manifest = refresh_project_manifest(pdir, skills_root=skills_root)
    runs = list(manifest.get("skill_runs") or [])
    runs.append(
        {
            "ts": _utc_now_iso(),
            "action": action,
            "skill_id": skill_id,
            "skill_version": skill_version,
            "detail": detail or {},
        }
    )
    manifest["skill_runs"] = runs[-20:]
    manifest["updated_at"] = _utc_now_iso()
    _atomic_write_json(_manifest_path(pdir), manifest)
    return manifest


def verify_manifest_integrity(
    project_dir: Path | str,
    script: Optional[VideoScript] = None,
) -> Dict[str, Any]:
    """QA Gate: verify source file hashes, original slide order, and locked narration fidelity."""
    pdir = Path(project_dir).resolve()
    manifest = _load_raw_manifest(pdir)
    if manifest is None:
        return {
            "passed": True,
            "status": "legacy_no_manifest",
            "errors": [],
            "warnings": [],
            "skill_id": "",
            "skill_version": "",
            "sources_verified": 0,
            "narration_lock_verified": False,
            "slide_order_verified": False,
        }

    errors: List[str] = []
    warnings_list: List[str] = []

    # 1. Verify recorded source files exist and match SHA-256
    sources = manifest.get("sources") or []
    verified_sources = 0
    for src in sources:
        rel = str(src.get("path") or "")
        expected_sha = str(src.get("sha256") or "")
        fp = (pdir / rel).resolve()
        if not fp.is_relative_to(pdir) or not fp.is_file():
            if src.get("locked"):
                errors.append(f"锁定源文件缺失: {rel}")
            else:
                warnings_list.append(f"源文件已移除: {rel}")
            continue
        actual_sha = _sha256_file(fp)
        if expected_sha and actual_sha != expected_sha:
            if src.get("locked"):
                errors.append(f"锁定源文件指纹不匹配（内容被修改）: {rel}")
            else:
                warnings_list.append(f"源文件指纹已更新: {rel}")
        else:
            verified_sources += 1

    # Load script if not provided
    eff_script = script
    if eff_script is None and (pdir / "script.yaml").is_file():
        try:
            eff_script = load_script(pdir / "script.yaml")
        except Exception as exc:
            errors.append(f"分镜脚本 script.yaml 无法解析: {exc}")

    # 2. Verify original slide order when baseline exists & quality_gates includes original_slide_order
    slide_order_verified = False
    baseline = manifest.get("slide_order_baseline") or []
    gates = set(manifest.get("quality_gates") or [])
    if baseline and eff_script is not None and ("original_slide_order" in gates or manifest.get("project_type") == "ppt"):
        actual_slides = [
            {"scene_id": sc.id, "slide_image": sc.slide_image, "template": sc.template}
            for sc in eff_script.scenes
            if sc.template == "slide_deck"
        ]
        if len(actual_slides) != len(baseline):
            errors.append(
                f"PPT 原画页数与导入基线不一致（基线 {len(baseline)} 页，当前 {len(actual_slides)} 页）"
            )
        else:
            order_ok = True
            for b_item, a_item in zip(baseline, actual_slides):
                if b_item["scene_id"] != a_item["scene_id"] or b_item["slide_image"] != a_item["slide_image"]:
                    errors.append(
                        f"PPT 页序或原画路径偏离基线: {b_item['scene_id']} ({b_item['slide_image']}) vs {a_item['scene_id']} ({a_item['slide_image']})"
                    )
                    order_ok = False
                    break
            slide_order_verified = order_ok

    # 3. Verify verbatim locked narration when active lock is present
    narration_lock_verified = False
    nlock = manifest.get("narration_lock")
    if isinstance(nlock, dict) and nlock.get("active") and eff_script is not None:
        locked_map = nlock.get("scenes") or {}
        lock_ok = True
        for sc in eff_script.scenes:
            if sc.id not in locked_map:
                continue
            expected_beats = locked_map[sc.id]
            actual_beats = [
                {
                    "beat_id": b.id,
                    "lines": [{"text": ln.text, "tts_text": ln.tts_text} for ln in b.lines],
                }
                for b in sc.beats
            ]
            if actual_beats != expected_beats:
                errors.append(f"锁定讲稿在分镜 '{sc.id}' 发生逐字偏离（违反 locked_text_unchanged 门禁）")
                lock_ok = False
        narration_lock_verified = lock_ok

    return {
        "passed": len(errors) == 0,
        "status": "verified" if len(errors) == 0 else "failed",
        "errors": errors,
        "warnings": warnings_list,
        "skill_id": str(manifest.get("skill_id") or ""),
        "skill_version": str(manifest.get("skill_version") or ""),
        "skill_mode": str(manifest.get("skill_mode") or "auto"),
        "quality_gates": list(manifest.get("quality_gates") or []),
        "sources_total": len(sources),
        "sources_verified": verified_sources,
        "slide_order_verified": slide_order_verified,
        "narration_lock_verified": narration_lock_verified,
        "skill_runs_count": len(manifest.get("skill_runs") or []),
    }
