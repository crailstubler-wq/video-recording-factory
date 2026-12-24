from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import time
import warnings
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import yaml
from flask import Flask, Response, jsonify, request, send_file, send_from_directory
from pydantic import ValidationError

from factory.ai_director import generate_ai_script_from_inputs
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
from factory.stage_gate import compute_stage_state, confirm_stage, reset_downstream
from factory.tts.kokoro import is_kokoro_ready
from factory.tts.qwen import (
    DEFAULT_QWEN_TTS_MODEL,
    DEFAULT_QWEN_TTS_VOICE,
    QWEN_TTS_PRESET_VOICES,
    resolve_dashscope_api_key,
    test_qwen_tts_key,
)
from factory.tts.volc_clone import clone_personal_voice
from factory.web.jobs import BuildJobManager

SAFE_SLUG_RE = re.compile(r"^[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff_-]{0,63}$")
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
UPLOAD_DOC_IMG_EXTS = DOC_EXTS | IMG_EXTS | {".pptx"}
ALLOWED_FILE_PREFIXES = (
    "inputs/",
    "work/ppt_slides/",
    "work/ppt_assets/",
    "work/slide_videos/",
    "work/preview_audio/",
    "output/",
)

ENV_SECRET_KEYS = {"VOLC_API_KEY", "VOLC_ACCESS_KEY", "LLM_API_KEY", "DASHSCOPE_API_KEY"}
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


def _stat_sig(path: Path) -> str:
    try:
        st = os.stat(path)
        return f"1:{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        return "0"


def _project_fingerprint(pdir: Path) -> str:
    slug = pdir.name
    return "|".join(
        (
            "v1",
            _stat_sig(pdir),
            _stat_sig(pdir / "script.yaml"),
            _stat_sig(pdir / "output" / f"{slug}.mp4"),
            _stat_sig(pdir / "output" / "qa_report.json"),
            _stat_sig(pdir / "work" / "stage_state.json"),
            _stat_sig(pdir / "work" / "project_meta.json"),
            _stat_sig(pdir / "work" / "project_manifest.json"),
            _stat_sig(pdir / "inputs"),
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
        qa_path = pdir / "output" / "qa_report.json"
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
        qa_passed = None
        if qa_path.is_file():
            try:
                qa_passed = bool(json.loads(qa_path.read_text(encoding="utf-8")).get("passed"))
            except Exception:
                qa_passed = None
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
            "qa_passed": qa_passed,
            "updated_at": pdir.stat().st_mtime,
            "stage_state": compute_stage_state(pdir),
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

        qa_report = None
        qa_path = output_dir / "qa_report.json"
        if qa_path.is_file():
            try:
                qa_report = json.loads(qa_path.read_text(encoding="utf-8"))
            except Exception:
                qa_report = None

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

        return {
            "slug": slug,
            "project_type": proj_meta["project_type"],
            "skill_id": proj_meta["skill_id"],
            "skill_mode": proj_meta["skill_mode"],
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
            "qa_report": qa_report,
            "latest_job": jobs.latest_for_slug(slug, pdir),
            "stage_state": compute_stage_state(pdir),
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
        task_stats = jobs.task_stats()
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
            1 for p in projects if p.get("has_video") and p.get("qa_passed") is not False
        )
        task_stats = jobs.task_stats()
        log_summary = ops_logger.query(limit=0)
        log_stats = log_summary["stats"]
        skills = list_skills(_skills_root())
        qwen_key, qwen_key_source = resolve_dashscope_api_key(cfg)
        return jsonify(
            {
                "kpis": {
                    "total_projects": len(projects),
                    "delivered_projects": delivered_projects,
                    "running_tasks": int(task_stats.get("active", 0)),
                    "error_logs_count": int(log_stats.get("ERROR", 0)),
                    "skills_count": len(skills),
                },
                "task_stats": task_stats,
                "log_stats": log_stats,
                "recent_projects": projects[:8],
                "recent_tasks": jobs.list_tasks(limit=10),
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
        pdir = _project_dir(slug, must_exist=False)
        if pdir.exists():
            _log_api("WARN", "system", f"创建项目失败：项目 '{slug}' 已存在", project=slug, t0=t0)
            return jsonify({"error": f"项目 '{slug}' 已存在"}), 409
        (pdir / "inputs").mkdir(parents=True, exist_ok=True)
        meta = _save_project_meta(pdir, project_type, raw_skill, skill_mode=skill_mode)
        ingest_project_inputs(pdir)
        _log_api(
            "INFO",
            "system",
            f"创建视频项目: {slug}（type={project_type}, skill={meta['skill_id']}）",
            project=slug,
            t0=t0,
            detail=meta,
        )
        return jsonify(_project_detail(pdir)), 201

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
        dst.write_text(content, encoding="utf-8")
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
            f.save(dst)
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
        f.save(dst)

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
            f.save(dst)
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
        script = generate_draft_from_inputs(
            pdir,
            title=str(body.get("title") or ""),
            tts_profile=str(body.get("tts_profile") or "draft"),
            aspect_ratio=body.get("aspect_ratio") or "16:9",
            theme=body.get("theme") or "tech-dark",
        )
        _log_api(
            "INFO",
            "ingest",
            f"规则初稿生成完成（共 {len(script.scenes)} 幕）",
            project=slug,
            t0=t0,
            detail={"scene_count": len(script.scenes)},
        )
        return jsonify(_project_detail(pdir))

    @app.post("/api/projects/<slug>/generate-ai-script")
    def api_generate_ai_script(slug: str):
        t0 = time.monotonic()
        pdir = _project_dir(slug, must_exist=True)
        body = request.get_json(silent=True) or {}
        brief = str(body.get("brief") or "")
        tts_profile = str(body.get("tts_profile") or "draft")
        aspect_ratio = body.get("aspect_ratio") or "16:9"
        theme = body.get("theme") or "tech-dark"
        style = str(body.get("style") or "lecture")

        if _wants_async(body):
            cfg = _cfg()

            def _worker(emit_progress, check_cancel):
                emit_progress(15, "分析项目素材", "正在读取输入文档并规划多模板分镜...", step=1)
                check_cancel()
                script = generate_ai_script_from_inputs(
                    pdir,
                    config=cfg,
                    brief=brief,
                    tts_profile=tts_profile,
                    aspect_ratio=aspect_ratio,
                    theme=theme,
                    style=style,
                )
                check_cancel()
                emit_progress(
                    100,
                    "AI 编导完成",
                    f"AI 智能编导完成，已生成 {len(script.scenes)} 幕分镜脚本",
                    step=3,
                    detail={"scene_count": len(script.scenes), "title": script.meta.title},
                )
                return {"scene_count": len(script.scenes), "title": script.meta.title}

            task = jobs.submit_task(
                "ai_director",
                slug,
                f"AI 智能编导 · {slug}",
                _worker,
                project_dir=pdir,
                total_steps=3,
            )
            return jsonify(task), 202

        try:
            script = generate_ai_script_from_inputs(
                pdir,
                config=_cfg(),
                brief=brief,
                tts_profile=tts_profile,
                aspect_ratio=aspect_ratio,
                theme=theme,
                style=style,
            )
        except RuntimeError as exc:
            _log_api("ERROR", "ai", f"AI 智能编导失败: {exc}", project=slug, t0=t0)
            return jsonify({"error": str(exc)}), 502
        _log_api(
            "INFO",
            "ai",
            f"AI 智能编导完成（共 {len(script.scenes)} 幕）",
            project=slug,
            t0=t0,
            detail={"scene_count": len(script.scenes), "style": style},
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

        should_clear_lock = narration_lines_changed(pdir, script)

        save_script(script, pdir / "script.yaml")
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
        if not (pdir / "script.yaml").is_file():
            raise FileNotFoundError("当前项目还没有 script.yaml，请先导入 PPT 或生成初稿")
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
        body = request.get_json(silent=True) or {}
        tts_profile = str(body.get("tts") or "").strip()
        aspect = str(body.get("aspect") or "").strip()
        skip_clean = bool(body.get("skip_clean", False))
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

        tasks_list = jobs.list_tasks(
            slug=slug_filter,
            kind=kind_filter,
            status=status_filter,
            q=q_filter,
            matching_slugs=matching_slugs,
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
                "stats": jobs.task_stats(),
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
        skill = get_skill(_skills_root(), skill_id)
        if skill is None:
            return jsonify({"error": f"未找到 Skill: {skill_id}"}), 404
        return jsonify(skill)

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
        return jsonify(
            {
                "settings": fields,
                "polish": detect_polish_backend(cfg),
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
