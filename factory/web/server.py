from __future__ import annotations

import json
import re
import shutil
import tempfile
import warnings
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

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
from factory.ppt_narrator import generate_ppt_course_narration, load_ppt_structure
from factory.preview import render_script_preview
from factory.schema import VideoScript, load_script, save_script
from factory.tts.kokoro import is_kokoro_ready
from factory.tts.volc_clone import clone_personal_voice
from factory.web.jobs import BuildJobManager

SAFE_SLUG_RE = re.compile(r"^[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff_-]{0,63}$")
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

ENV_SECRET_KEYS = {"VOLC_API_KEY", "VOLC_ACCESS_KEY", "LLM_API_KEY"}
ENV_MANAGED_KEYS = [
    "EDGE_DEFAULT_VOICE",
    "VOLC_API_KEY",
    "VOLC_APP_ID",
    "VOLC_ACCESS_KEY",
    "VOLC_RESOURCE_ID",
    "VOLC_DEFAULT_SPEAKER",
    "VOLC_CLONE_RESOURCE_ID",
    "VOLC_CLONE_SPEAKER_ID",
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


def create_app(
    root_dir: Optional[Path] = None,
    job_manager: Optional[BuildJobManager] = None,
) -> Flask:
    root = (Path(root_dir) if root_dir is not None else Path(__file__).resolve().parent.parent.parent).resolve()
    projects_root = root / "projects"
    stage_dir = root / "stage"
    static_dir = Path(__file__).resolve().parent / "static"
    jobs = job_manager or BuildJobManager()

    app = Flask(__name__, static_folder=str(static_dir), static_url_path="/static")
    app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024
    app.config["JSON_AS_ASCII"] = False

    def _cfg() -> FactoryConfig:
        return FactoryConfig.from_root(root)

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
        if script_path.is_file():
            try:
                sc = load_script(script_path)
                title = sc.meta.title or slug
                scene_count = len(sc.scenes)
                aspect_ratio = sc.meta.aspect_ratio
                tts_profile = sc.meta.tts.profile
            except Exception:
                pass
        qa_passed = None
        if qa_path.is_file():
            try:
                qa_passed = bool(json.loads(qa_path.read_text(encoding="utf-8")).get("passed"))
            except Exception:
                qa_passed = None
        return {
            "slug": slug,
            "title": title,
            "has_script": script_path.is_file(),
            "scene_count": scene_count,
            "aspect_ratio": aspect_ratio,
            "tts_profile": tts_profile,
            "has_video": mp4_path.is_file(),
            "qa_passed": qa_passed,
            "updated_at": pdir.stat().st_mtime,
        }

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

        return {
            "slug": slug,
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
        }

    @app.errorhandler(ValueError)
    def handle_value_error(exc: ValueError):
        return jsonify({"error": str(exc)}), 400

    @app.errorhandler(FileNotFoundError)
    def handle_not_found(exc: FileNotFoundError):
        return jsonify({"error": str(exc)}), 404

    @app.errorhandler(PermissionError)
    def handle_permission_error(exc: PermissionError):
        return jsonify({"error": str(exc)}), 403

    @app.errorhandler(KeyError)
    def handle_key_error(exc: KeyError):
        msg = exc.args[0] if exc.args else str(exc)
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
        return jsonify(
            {
                "ffmpeg": bool(shutil.which("ffmpeg")),
                "ffprobe": bool(shutil.which("ffprobe")),
                "chrome": CHROME_MAC_PATH.exists(),
                "libreoffice": bool(shutil.which("soffice") or shutil.which("libreoffice")),
                "polish": detect_polish_backend(cfg),
                "polish_styles": POLISH_STYLES,
                "active_job": jobs.active_job(),
            }
        )

    @app.get("/api/projects")
    def api_list_projects():
        projects_root.mkdir(parents=True, exist_ok=True)
        items = []
        for child in projects_root.iterdir():
            if not child.is_dir() or child.name.startswith(".") or child.is_symlink():
                continue
            if not SAFE_SLUG_RE.fullmatch(child.name):
                continue
            items.append(_list_project_summary(child))
        items.sort(key=lambda x: x["updated_at"], reverse=True)
        return jsonify({"projects": items})

    @app.post("/api/projects")
    def api_create_project():
        body = request.get_json(silent=True) or {}
        slug = str(body.get("slug") or "").strip()
        pdir = _project_dir(slug, must_exist=False)
        if pdir.exists():
            return jsonify({"error": f"项目 '{slug}' 已存在"}), 409
        (pdir / "inputs").mkdir(parents=True, exist_ok=True)
        ingest_project_inputs(pdir)
        return jsonify(_project_detail(pdir)), 201

    @app.get("/api/projects/<slug>")
    def api_get_project(slug: str):
        pdir = _project_dir(slug, must_exist=True)
        return jsonify(_project_detail(pdir))

    @app.delete("/api/projects/<slug>")
    def api_delete_project(slug: str):
        pdir = _project_dir(slug, must_exist=True)
        if jobs.is_slug_active(slug):
            return jsonify({"error": f"任务 '{slug}' 正在录制中，请先取消录制后再删除。"}), 409
        shutil.rmtree(pdir)
        return jsonify({"deleted": slug})

    @app.post("/api/projects/<slug>/upload")
    def api_upload_inputs(slug: str):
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
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            script = ingest_ppt_preserve(primary, pdir, tts_profile=tts_profile)
        render_script_preview(script, pdir / "script_preview.md")
        detail = _project_detail(pdir)
        detail["warnings"] = [str(w.message) for w in caught]
        return jsonify(detail)

    @app.post("/api/projects/<slug>/generate-draft")
    def api_generate_draft(slug: str):
        pdir = _project_dir(slug, must_exist=True)
        body = request.get_json(silent=True) or {}
        generate_draft_from_inputs(
            pdir,
            title=str(body.get("title") or ""),
            tts_profile=str(body.get("tts_profile") or "draft"),
            aspect_ratio=body.get("aspect_ratio") or "16:9",
            theme=body.get("theme") or "tech-dark",
        )
        return jsonify(_project_detail(pdir))

    @app.post("/api/projects/<slug>/generate-ai-script")
    def api_generate_ai_script(slug: str):
        pdir = _project_dir(slug, must_exist=True)
        body = request.get_json(silent=True) or {}
        try:
            generate_ai_script_from_inputs(
                pdir,
                config=_cfg(),
                brief=str(body.get("brief") or ""),
                tts_profile=str(body.get("tts_profile") or "draft"),
                aspect_ratio=body.get("aspect_ratio") or "16:9",
                theme=body.get("theme") or "tech-dark",
                style=str(body.get("style") or "lecture"),
            )
        except RuntimeError as exc:
            return jsonify({"error": str(exc)}), 502
        return jsonify(_project_detail(pdir))

    @app.put("/api/projects/<slug>/script")
    def api_save_script(slug: str):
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
            return jsonify({"error": f"脚本格式校验失败: {exc}"}), 400

        save_script(script, pdir / "script.yaml")
        render_script_preview(script, pdir / "script_preview.md")
        return jsonify(_project_detail(pdir))

    @app.post("/api/projects/<slug>/polish")
    def api_polish_script(slug: str):
        pdir = _project_dir(slug, must_exist=True)
        script_path = pdir / "script.yaml"
        if not script_path.is_file():
            raise FileNotFoundError("请先导入 PPT 或生成分镜初稿后再润色")
        body = request.get_json(silent=True) or {}
        scene_id = str(body.get("scene_id") or "").strip()
        style = str(body.get("style") or "lecture").strip()
        script = load_script(script_path)
        cfg = _cfg()
        try:
            if scene_id:
                polish_scene(script, scene_id, style=style, config=cfg, project_dir=pdir)
            else:
                polish_script(script, style=style, config=cfg, project_dir=pdir)
        except RuntimeError as exc:
            return jsonify({"error": str(exc)}), 502
        return jsonify(_project_detail(pdir))

    @app.post("/api/projects/<slug>/polish/undo")
    def api_polish_undo(slug: str):
        pdir = _project_dir(slug, must_exist=True)
        restore_polish_backup(pdir)
        return jsonify(_project_detail(pdir))

    @app.post("/api/projects/<slug>/narrate-ppt")
    def api_narrate_ppt(slug: str):
        pdir = _project_dir(slug, must_exist=True)
        script_path = pdir / "script.yaml"
        if not script_path.is_file():
            raise FileNotFoundError("请先导入 PPT 课件后再生成课程讲稿")
        body = request.get_json(silent=True) or {}
        style = str(body.get("style") or "lecture").strip()
        notes_policy = str(body.get("notes_policy") or "preserve_notes").strip()
        if notes_policy not in ("preserve_notes", "rewrite_all"):
            raise ValueError("notes_policy 仅支持 preserve_notes 或 rewrite_all")
        auto_spotlight = bool(body.get("auto_spotlight", True))
        scene_id = str(body.get("scene_id") or "").strip()

        script = load_script(script_path)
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
            return jsonify({"error": str(exc)}), 502

        detail = _project_detail(pdir)
        detail["narration_summary"] = summary
        return jsonify(detail)

    @app.post("/api/projects/<slug>/preview-scene-audio")
    def api_preview_scene_audio(slug: str):
        from factory.timeline import build_timeline_and_srt
        from factory.tts import create_tts_provider

        pdir = _project_dir(slug, must_exist=True)
        body = request.get_json(silent=True) or {}
        raw_scene = body.get("scene")
        raw_meta = body.get("meta")
        if not isinstance(raw_scene, dict) or not isinstance(raw_meta, dict):
            raise ValueError("请提供待试听的 scene 与 meta 数据")

        try:
            mini_script = VideoScript.model_validate({"meta": raw_meta, "scenes": [raw_scene]})
        except ValidationError as exc:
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
        finally:
            tts.close()

        rel_audio = dst_wav.relative_to(pdir).as_posix()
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
        pdir = _project_dir(slug, must_exist=True)
        if not (pdir / "script.yaml").is_file():
            raise FileNotFoundError("当前项目还没有 script.yaml，请先导入 PPT 或生成初稿")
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

    @app.get("/api/jobs/<job_id>/events")
    def api_job_events(job_id: str):
        return Response(
            jobs.iter_events(job_id),
            mimetype="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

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
                1,
                {
                    "profile": "local-hd",
                    "label": "本地免费神经语音（Kokoro-82M 离线）",
                    "provider": "kokoro",
                    "voice": cfg.get("KOKORO_DEFAULT_VOICE", "zm_yunjian"),
                    "requires_key": False,
                },
            )
        return jsonify({"builtins": builtins, "cloned": custom_list})

    @app.post("/api/voices/test-key")
    def api_test_volc_key():
        import uuid
        import httpx

        cfg = _cfg()
        api_key = cfg.get("VOLC_API_KEY")
        app_id = cfg.get("VOLC_APP_ID")
        access_key = cfg.get("VOLC_ACCESS_KEY")
        if not api_key and not (app_id and access_key):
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
        return jsonify(
            {
                "clone_2_0": probe(cfg.get("VOLC_CLONE_RESOURCE_ID", "seed-icl-2.0"), clone_spk)
                if cfg.get("VOLC_CLONE_RESOURCE_ID", "seed-icl-2.0") != "seed-tts-3.0"
                else probe_v3_tts3(clone_spk),
                "official_2_0": probe("seed-tts-2.0", v2_official_spk),
                "official_3_0": probe_v3_tts3(v3_official_spk),
            }
        )

    @app.post("/api/voices/clone")
    def api_clone_voice():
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
                return jsonify({"error": str(exc)}), 502
        return jsonify({"entry": entry}), 201

    @app.post("/api/voices/<alias>/confirm")
    def api_confirm_voice(alias: str):
        VoiceRegistry._validate_alias(alias)
        entry = _cfg().registry.confirm(alias)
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
        return jsonify({"settings": fields, "polish": detect_polish_backend(cfg)})

    @app.put("/api/settings")
    def api_put_settings():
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
        return api_get_settings()

    return app
