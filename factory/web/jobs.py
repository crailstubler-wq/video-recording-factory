from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Collection, Dict, Iterator, List, Optional

from factory.config import FactoryConfig
from factory.ops_log import OpsLogger
from factory.task_store import TaskStore


class BuildCancelledError(RuntimeError):
    """Raised when a user cancels an active build or background task."""


def _clamp_pct(val: Any) -> int:
    try:
        num = int(round(float(val)))
    except (TypeError, ValueError):
        return 0
    return max(0, min(100, num))


def _kind_to_module(kind: str) -> str:
    k = str(kind or "").strip().lower()
    if k == "ppt_ingest":
        return "ingest"
    if k.startswith("ai_"):
        return "ai"
    if k in ("video_build", "card_export"):
        return "render"
    return "system"


def _step_to_module(step: int) -> str:
    return {
        1: "tts",
        2: "render",
        3: "assemble",
        4: "qa",
    }.get(step, "system")


@dataclass
class BuildJob:
    id: str
    slug: str
    status: str = "queued"  # queued | running | succeeded | failed | cancelled
    step: int = 0
    total_steps: int = 4
    step_label: str = "等待开始"
    logs: List[str] = field(default_factory=list)
    error: str = ""
    outputs: Dict[str, Any] = field(default_factory=dict)
    qa_report: Optional[dict] = None
    created_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    cancel_requested: bool = False
    kind: str = "video_build"
    title: str = ""
    progress_pct: int = 0
    updated_at: float = field(default_factory=time.time)
    _cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    _publication_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _event_seq: int = field(default=0, repr=False)
    _seq_to_log_len: Dict[int, int] = field(default_factory=dict, repr=False)

    def to_dict(self, *, include_logs: bool = True) -> dict:
        logs_list = list(self.logs) if include_logs else []
        return {
            "id": self.id,
            "kind": self.kind,
            "slug": self.slug,
            "title": self.title,
            "status": self.status,
            "progress_pct": self.progress_pct,
            "step": self.step,
            "total_steps": self.total_steps,
            "step_label": self.step_label,
            "logs": logs_list,
            "log_count": len(self.logs),
            "error": self.error,
            "outputs": dict(self.outputs),
            "qa_report": self.qa_report,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "finished_at": self.finished_at,
            "cancel_requested": self.cancel_requested,
        }


def _persist_job_snapshot(project_dir: Path, snapshot: dict) -> None:
    try:
        work_dir = project_dir / "work"
        work_dir.mkdir(parents=True, exist_ok=True)
        dst = work_dir / "last_job.json"
        fd, tmp = tempfile.mkstemp(prefix=".last_job.", suffix=".tmp", dir=work_dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(snapshot, f, ensure_ascii=False, indent=2)
            os.replace(tmp, dst)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    except OSError:
        pass


def load_persisted_job(project_dir: Path) -> Optional[dict]:
    path = project_dir / "work" / "last_job.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("status") in ("queued", "running"):
            data["status"] = "failed"
            data["error"] = "服务重启导致上次录制中断，请重新启动录制。"
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _check_cancelled(job: BuildJob) -> None:
    if job._cancel_event.is_set():
        raise BuildCancelledError("用户已取消本次录制任务。")


def _safe_emit(emit: Callable, step: int, label: str, message: str, **kwargs: Any) -> None:
    try:
        emit(step, label, message, **kwargs)
    except TypeError:
        emit(step, label, message)


def _default_build_runner(
    job: BuildJob,
    project_dir: Path,
    config: FactoryConfig,
    tts_profile: str,
    aspect: str,
    skip_clean: bool,
    emit: Callable[..., None],
) -> None:
    from factory.assembler import assemble_final_videos
    from factory.preview import render_script_preview
    from factory.qa import run_qa_checks
    from factory.renderer import render_all_scenes
    from factory.schema import load_script, save_script
    from factory.stage_gate import delivery_source_snapshot
    from factory.timeline import build_timeline_and_srt
    from factory.tts import create_tts_provider

    _check_cancelled(job)
    script_path = project_dir / "script.yaml"
    if not script_path.is_file():
        raise FileNotFoundError(f"未找到分镜脚本: {script_path}")

    script = load_script(script_path)
    changed = False
    if tts_profile:
        script.meta.tts.profile = tts_profile
        script.meta.tts.provider = ""
        changed = True
    if aspect:
        script.meta.aspect_ratio = aspect
        changed = True
    if changed:
        save_script(script, script_path)
    build_source_hash, _ = delivery_source_snapshot(project_dir)
    render_script_preview(script, project_dir / "script_preview.md")

    # Stage 1: TTS synthesis & timeline alignment (5% -> 25%)
    _check_cancelled(job)
    t1_start = time.monotonic()
    tts = create_tts_provider(
        config=config,
        cache_dir=project_dir / "work" / "tts_cache",
        profile=script.meta.tts.profile,
        explicit_provider=script.meta.tts.provider,
        explicit_voice=script.meta.tts.voice,
        explicit_resource_id=script.meta.tts.resource_id,
        speed=script.meta.tts.speed,
    )
    try:
        _safe_emit(
            emit,
            1,
            "合成语音与对齐时间轴",
            f"[1/4] 正在合成语音并计算 24kHz 采样级时间轴（档位={tts.voice.profile}, 引擎={tts.voice.provider}, 音色={tts.voice.voice}）...",
            progress_pct=5,
            module="tts",
            detail={
                "profile": tts.voice.profile,
                "provider": tts.voice.provider,
                "voice": tts.voice.voice,
                "speed": script.meta.tts.speed,
            },
        )
        manifest, srt_path = build_timeline_and_srt(script, project_dir, tts)
    finally:
        tts.close()
    t1_ms = int((time.monotonic() - t1_start) * 1000)
    _safe_emit(
        emit,
        1,
        "语音与时间轴就绪",
        f"[1/4] 语音合成与时间轴对齐完成（总时长 {manifest.total_duration_ms / 1000:.1f}s，共 {len(script.scenes)} 幕，耗时 {t1_ms}ms）",
        progress_pct=25,
        module="tts",
        duration_ms=t1_ms,
        detail={
            "scene_count": len(script.scenes),
            "total_duration_ms": manifest.total_duration_ms,
            "fps": manifest.fps,
            "resolution": f"{manifest.width}x{manifest.height}",
        },
    )

    # Stage 2: Render scene slices (25% -> 85% proportional to slice progress)
    _check_cancelled(job)
    t2_start = time.monotonic()
    total_slice_count = len(script.scenes) * (1 if skip_clean else 2)
    _safe_emit(
        emit,
        2,
        "渲染分镜切片",
        f"[2/4] 正在渲染 {len(script.scenes)} 幕分镜（共 {total_slice_count} 个切片，{manifest.width}x{manifest.height} @ {manifest.fps}fps, 总时长 {manifest.total_duration_ms / 1000:.1f}s）...",
        progress_pct=25,
        module="render",
        detail={"scene_count": len(script.scenes), "total_slices": total_slice_count, "skip_clean": skip_clean},
    )

    def _on_render_progress(done: int, total: int, msg: str) -> None:
        ratio = done / max(1, total)
        pct = max(25, min(85, 25 + int(round(ratio * 60))))
        _safe_emit(
            emit,
            2,
            f"渲染分镜切片 ({done}/{total})",
            msg,
            progress_pct=pct,
            module="render",
            detail={"done": done, "total": total},
        )

    slices = render_all_scenes(
        script=script,
        manifest=manifest,
        project_dir=project_dir,
        stage_dir=config.root_dir / "stage",
        include_clean=(not skip_clean),
        on_progress=_on_render_progress,
        check_cancelled=lambda: _check_cancelled(job),
    )
    t2_ms = int((time.monotonic() - t2_start) * 1000)
    rendered_slice_count = sum(len(variant) for variant in slices.values())
    _safe_emit(
        emit,
        2,
        "分镜切片渲染完成",
        f"[2/4] 分镜切片渲染完成（共 {rendered_slice_count} 个切片，耗时 {t2_ms}ms）",
        progress_pct=85,
        module="render",
        duration_ms=t2_ms,
        detail={"rendered_slices": rendered_slice_count},
    )

    # Stage 3: Loudness normalization & lossless assembly (85% -> 95%)
    _check_cancelled(job)
    t3_start = time.monotonic()
    _safe_emit(
        emit,
        3,
        "响度标准化与无损合片",
        "[3/4] 正在进行响度标准化 (-16 LUFS) 与无损合片...",
        progress_pct=85,
        module="assemble",
    )
    outputs = assemble_final_videos(
        manifest=manifest,
        project_dir=project_dir,
        rendered_slices=slices,
        srt_path=srt_path,
    )
    t3_ms = int((time.monotonic() - t3_start) * 1000)
    _safe_emit(
        emit,
        3,
        "合片完成",
        f"[3/4] 响度标准化与无损合片完成（耗时 {t3_ms}ms）",
        progress_pct=95,
        module="assemble",
        duration_ms=t3_ms,
    )

    # Stage 4: Automated QA (95% -> 100%)
    _check_cancelled(job)
    t4_start = time.monotonic()
    _safe_emit(
        emit,
        4,
        "自动质检",
        "[4/4] 正在执行成品自动化质检...",
        progress_pct=95,
        module="qa",
    )
    report = run_qa_checks(
        project_dir=project_dir,
        manifest=manifest,
        srt_path=srt_path,
        build_script=script,
        build_source_hash=build_source_hash,
    )
    t4_ms = int((time.monotonic() - t4_start) * 1000)
    job.qa_report = report
    rel_outputs: Dict[str, str] = {}
    for key, p in outputs.items():
        if Path(p).is_file():
            rel_outputs[key] = Path(p).relative_to(project_dir).as_posix()
    sheet = project_dir / "output" / "contact_sheet.jpg"
    if sheet.is_file():
        rel_outputs["contact_sheet"] = sheet.relative_to(project_dir).as_posix()
    job.outputs = rel_outputs

    if not report.get("passed"):
        _safe_emit(
            emit,
            4,
            "质检未通过",
            "[4/4] 自动化质检未通过，请查看下方质检报告详情。",
            progress_pct=95,
            module="qa",
            level="ERROR",
            duration_ms=t4_ms,
            detail={"passed": False, "outputs": rel_outputs},
        )
        raise RuntimeError("自动化质检未通过，请查看下方质检报告详情。")
    _safe_emit(
        emit,
        4,
        "已完成",
        "[DONE] 视频录制完成并通过全部质检！",
        progress_pct=100,
        module="qa",
        duration_ms=t4_ms,
        detail={"passed": True, "outputs": rel_outputs},
    )


class BuildJobManager:
    """Background task & build coordinator backed by SQLite TaskStore and structured OpsLogger."""

    def __init__(
        self,
        runner: Optional[Callable] = None,
        root_dir: Optional[Path | str] = None,
    ) -> None:
        self._cond = threading.Condition()
        self._jobs: Dict[str, BuildJob] = {}
        self._active_job_id: Optional[str] = None
        self._runner = runner or _default_build_runner
        self._root_dir: Optional[Path] = None
        self._store: Optional[TaskStore] = None
        self._logger: Optional[OpsLogger] = None
        if root_dir is not None:
            self._ensure_infra(root_dir)

    def _ensure_infra(self, root_dir: Optional[Path | str] = None) -> None:
        with self._cond:
            if self._store is not None and self._logger is not None:
                return
            if root_dir is None:
                return
            resolved = Path(root_dir).resolve()
            self._root_dir = resolved
            self._store = TaskStore(resolved)
            self._logger = OpsLogger(resolved)

    @staticmethod
    def _infer_root_from_project_dir(project_dir: Optional[Path]) -> Optional[Path]:
        if project_dir is None:
            return None
        resolved = Path(project_dir).resolve()
        if resolved.parent.name == "projects":
            return resolved.parent.parent
        return resolved

    def _sync_store(self, snapshot: dict) -> None:
        store = self._store
        if store is not None:
            try:
                store.upsert(snapshot)
            except Exception:
                pass

    def _log_op(
        self,
        level: str,
        module: str,
        message: str,
        *,
        project: str = "",
        job_id: str = "",
        duration_ms: Optional[int] = None,
        detail: Optional[Any] = None,
    ) -> None:
        logger = self._logger
        if logger is not None:
            try:
                logger.log(
                    level,
                    module,
                    message,
                    project=project,
                    job_id=job_id,
                    duration_ms=duration_ms,
                    detail=detail,
                )
            except Exception:
                pass

    def get_store(self) -> Optional[TaskStore]:
        return self._store

    def get_logger(self) -> OpsLogger:
        if self._logger is None:
            fallback_root = self._root_dir or Path(__file__).resolve().parent.parent.parent
            self._ensure_infra(fallback_root)
        assert self._logger is not None
        return self._logger

    def purge_slug(self, slug: str) -> int:
        s = str(slug or "").strip()
        if not s:
            return 0
        removed = 0
        with self._cond:
            to_remove = [
                jid
                for jid, job in self._jobs.items()
                if job.slug == s and job.status not in ("queued", "running")
            ]
            for jid in to_remove:
                self._jobs.pop(jid, None)
                removed += 1
        if self._store is not None:
            removed = max(removed, self._store.delete_tasks_by_slug(s))
        return removed

    def list_tasks(
        self,
        *,
        slug: str = "",
        kind: str = "",
        status: str = "",
        q: str = "",
        matching_slugs: Optional[Collection[str]] = None,
        allowed_slugs: Optional[Collection[str]] = None,
        include_system: bool = True,
        limit: int = 100,
        offset: int = 0,
        include_logs: bool = False,
    ) -> List[dict]:
        if self._store is not None:
            return self._store.list_tasks(
                slug=slug,
                kind=kind,
                status=status,
                q=q,
                matching_slugs=matching_slugs,
                allowed_slugs=allowed_slugs,
                include_system=include_system,
                limit=limit,
                offset=offset,
                include_logs=include_logs,
            )
        with self._cond:
            items = [j.to_dict(include_logs=include_logs) for j in self._jobs.values()]
        if allowed_slugs is not None:
            allowed_set = {str(s).strip() for s in allowed_slugs if str(s or "").strip()}
            items = [
                i
                for i in items
                if (include_system and not str(i.get("slug") or "").strip())
                or str(i.get("slug") or "").strip() in allowed_set
            ]
        if slug:
            if slug == "_system":
                items = [i for i in items if not str(i.get("slug") or "").strip()]
            else:
                items = [i for i in items if i["slug"] == slug]
        if kind:
            items = [i for i in items if i["kind"] == kind]
        if status:
            items = [i for i in items if i["status"] == status]
        if q:
            needle = str(q).strip().lower()
            extra = {str(s).strip() for s in (matching_slugs or ()) if str(s or "").strip()}
            items = [
                i
                for i in items
                if needle in str(i.get("slug") or "").lower()
                or needle in str(i.get("title") or "").lower()
                or needle in str(i.get("step_label") or "").lower()
                or str(i.get("slug") or "").strip() in extra
            ]
        items.sort(key=lambda i: i["created_at"], reverse=True)
        safe_offset = max(0, int(offset))
        safe_limit = max(0, int(limit))
        return items[safe_offset : safe_offset + safe_limit]

    def list_project_groups(
        self,
        *,
        slug: str = "",
        kind: str = "",
        status: str = "",
        q: str = "",
        matching_slugs: Optional[Collection[str]] = None,
        allowed_slugs: Optional[Collection[str]] = None,
        include_system: bool = True,
        limit_groups: int = 50,
        offset_groups: int = 0,
        per_group_limit: int = 50,
        include_logs: bool = False,
    ) -> dict:
        if self._store is not None:
            return self._store.list_project_groups(
                slug=slug,
                kind=kind,
                status=status,
                q=q,
                matching_slugs=matching_slugs,
                allowed_slugs=allowed_slugs,
                include_system=include_system,
                limit_groups=limit_groups,
                offset_groups=offset_groups,
                per_group_limit=per_group_limit,
                include_logs=include_logs,
            )
        all_items = self.list_tasks(
            slug=slug,
            kind=kind,
            status=status,
            q=q,
            matching_slugs=matching_slugs,
            allowed_slugs=allowed_slugs,
            include_system=include_system,
            limit=1000000,
            include_logs=include_logs,
        )
        grouped: Dict[str, Dict[str, Any]] = {}
        for t in all_items:
            gs = str(t.get("slug") or "").strip() or "_system"
            if gs not in grouped:
                grouped[gs] = {
                    "slug": gs,
                    "latest_status": str(t.get("status") or "queued"),
                    "overall_status": str(t.get("status") or "queued"),
                    "latest_updated_at": 0.0,
                    "counts": {"total": 0, "active": 0, "succeeded": 0, "failed": 0, "cancelled": 0},
                    "tasks": [],
                }
            g = grouped[gs]
            st = str(t.get("status") or "")
            g["counts"]["total"] += 1
            if st in ("queued", "running"):
                g["counts"]["active"] += 1
            elif st in g["counts"]:
                g["counts"][st] += 1
            upd = max(float(t.get("updated_at") or 0.0), float(t.get("created_at") or 0.0))
            if upd >= g["latest_updated_at"]:
                g["latest_updated_at"] = upd
                g["latest_status"] = st
            if len(g["tasks"]) < max(0, int(per_group_limit)):
                g["tasks"].append(t)
        groups = []
        for g in grouped.values():
            if g["counts"]["active"] > 0:
                g["overall_status"] = "running"
            elif g["counts"]["failed"] > 0 and g["latest_status"] == "failed":
                g["overall_status"] = "failed"
            else:
                g["overall_status"] = g["latest_status"]
            groups.append(g)
        groups.sort(key=lambda g: (0 if g["counts"]["active"] > 0 else 1, -g["latest_updated_at"], g["slug"]))
        safe_off = max(0, int(offset_groups))
        safe_lim = max(1, int(limit_groups))
        return {
            "groups": groups[safe_off : safe_off + safe_lim],
            "total_groups": len(groups),
            "total_matching_tasks": len(all_items),
            "limit_groups": safe_lim,
            "offset_groups": safe_off,
            "per_group_limit": max(0, int(per_group_limit)),
        }

    def task_stats(
        self,
        *,
        allowed_slugs: Optional[Collection[str]] = None,
        include_system: bool = True,
    ) -> dict:
        if self._store is not None:
            return self._store.stats(allowed_slugs=allowed_slugs, include_system=include_system)
        counts: Dict[str, Any] = {
            "total": 0,
            "queued": 0,
            "running": 0,
            "succeeded": 0,
            "failed": 0,
            "cancelled": 0,
            "active": 0,
            "by_kind": {},
        }
        allowed_set = (
            {str(s).strip() for s in allowed_slugs if str(s or "").strip()}
            if allowed_slugs is not None
            else None
        )
        with self._cond:
            for job in self._jobs.values():
                if allowed_set is not None:
                    js = str(job.slug or "").strip()
                    if not ((include_system and not js) or js in allowed_set):
                        continue
                counts["total"] += 1
                if job.status in counts:
                    counts[job.status] += 1
                counts["by_kind"][job.kind] = counts["by_kind"].get(job.kind, 0) + 1
        counts["active"] = counts["queued"] + counts["running"]
        return counts

    def active_job(self) -> Optional[dict]:
        with self._cond:
            if self._active_job_id and self._active_job_id in self._jobs:
                return self._jobs[self._active_job_id].to_dict()
            return None

    def is_slug_active(self, slug: str) -> bool:
        with self._cond:
            for job in self._jobs.values():
                if job.slug == slug and job.status in ("queued", "running"):
                    return True
            return False

    def get_job(self, job_id: str) -> Optional[dict]:
        with self._cond:
            job = self._jobs.get(job_id)
            if job is not None:
                return job.to_dict()
        if self._store is not None:
            return self._store.get(job_id)
        return None

    def load_last_job(self, project_dir: Path) -> Optional[dict]:
        return load_persisted_job(project_dir)

    def latest_for_slug(self, slug: str, project_dir: Optional[Path] = None) -> Optional[dict]:
        with self._cond:
            matches = [j for j in self._jobs.values() if j.slug == slug and j.kind == "video_build"]
            if matches:
                matches.sort(key=lambda j: j.created_at, reverse=True)
                return matches[0].to_dict()
        if project_dir is not None:
            persisted = load_persisted_job(project_dir)
            if persisted is not None:
                return persisted
        if self._store is not None:
            stored = self._store.list_tasks(slug=slug, kind="video_build", limit=1)
            if stored:
                return stored[0]
        return None

    def cancel(self, job_id: str) -> dict:
        with self._cond:
            job = self._jobs.get(job_id)
            if job is None:
                if self._store is not None:
                    stored = self._store.get(job_id)
                    if stored is not None:
                        return stored
                raise KeyError("未找到构建任务")
        with job._publication_lock:
            with self._cond:
                if job.status not in ("queued", "running"):
                    return job.to_dict()
                job.cancel_requested = True
                job._cancel_event.set()
                job.updated_at = time.time()
                job.logs.append("[CANCEL] 正在请求取消当前任务，等待当前原子步骤安全退出...")
                snap = job.to_dict()
                self._cond.notify_all()
            self._sync_store(snap)
        self._log_op(
            "WARN",
            _kind_to_module(job.kind),
            f"用户请求取消任务 {job.id}（{job.title or job.kind}）",
            project=job.slug,
            job_id=job.id,
        )
        return snap

    def submit(
        self,
        *,
        slug: str,
        project_dir: Path,
        config: FactoryConfig,
        tts_profile: str = "",
        aspect: str = "",
        skip_clean: bool = False,
    ) -> dict:
        self._ensure_infra(config.root_dir)
        with self._cond:
            if self._active_job_id is not None:
                active = self._jobs.get(self._active_job_id)
                if active and active.status in ("queued", "running"):
                    raise RuntimeError(
                        f"当前已有录制任务（{active.slug}）正在运行，请等待或取消后再启动新任务。"
                    )
            now = time.time()
            job = BuildJob(
                id=uuid.uuid4().hex[:12],
                slug=slug,
                kind="video_build",
                title=f"视频录制 · {slug}",
                status="running",
                progress_pct=0,
                step=0,
                total_steps=4,
                step_label="初始化构建",
                created_at=now,
                updated_at=now,
            )
            self._jobs[job.id] = job
            self._active_job_id = job.id
            snapshot = job.to_dict()
            self._cond.notify_all()

        _persist_job_snapshot(project_dir, snapshot)
        self._sync_store(snapshot)
        self._log_op(
            "INFO",
            "system",
            f"启动视频录制任务（tts_profile={tts_profile or '默认'}, aspect={aspect or '默认'}, skip_clean={skip_clean}）",
            project=slug,
            job_id=job.id,
            detail={"kind": "video_build", "tts_profile": tts_profile, "aspect": aspect, "skip_clean": skip_clean},
        )
        thread = threading.Thread(
            target=self._run_job,
            args=(job, project_dir, config, tts_profile, aspect, skip_clean),
            daemon=True,
        )
        thread.start()
        return snapshot

    def submit_task(
        self,
        kind: str,
        slug: str,
        title: str,
        worker_fn: Callable[[Callable[..., None], Callable[[], None]], Any],
        *,
        project_dir: Optional[Path] = None,
        total_steps: int = 1,
        publish: Optional[Callable[[Any], Any]] = None,
    ) -> dict:
        """Run a worker, optionally publishing its result after the final cancellation check."""
        if self._root_dir is None and project_dir is not None:
            self._ensure_infra(self._infer_root_from_project_dir(project_dir))
        now = time.time()
        job = BuildJob(
            id=uuid.uuid4().hex[:12],
            slug=str(slug or ""),
            kind=str(kind or "system"),
            title=str(title or kind or "后台任务"),
            status="running",
            progress_pct=0,
            step=0,
            total_steps=max(1, int(total_steps)),
            step_label="正在启动",
            created_at=now,
            updated_at=now,
        )
        with self._cond:
            self._jobs[job.id] = job
            snapshot = job.to_dict()
            self._cond.notify_all()

        self._sync_store(snapshot)
        self._log_op(
            "INFO",
            _kind_to_module(job.kind),
            f"启动后台任务: {job.title}",
            project=job.slug,
            job_id=job.id,
            detail={"kind": job.kind, "total_steps": job.total_steps},
        )
        thread = threading.Thread(
            target=self._run_generic_task,
            args=(job, worker_fn, project_dir, publish),
            daemon=True,
        )
        thread.start()
        return snapshot

    def _run_generic_task(
        self,
        job: BuildJob,
        worker_fn: Callable[[Callable[..., None], Callable[[], None]], Any],
        project_dir: Optional[Path],
        publish: Optional[Callable[[Any], Any]] = None,
    ) -> None:
        module = _kind_to_module(job.kind)
        t_start = time.monotonic()

        def check_cancel() -> None:
            if job._cancel_event.is_set():
                raise BuildCancelledError("用户已取消当前任务。")

        def emit_progress(
            progress_pct: int,
            step_label: str = "",
            message: str = "",
            *,
            step: Optional[int] = None,
            level: str = "INFO",
            duration_ms: Optional[int] = None,
            detail: Optional[Any] = None,
        ) -> None:
            pct = _clamp_pct(progress_pct)
            with self._cond:
                job.progress_pct = pct
                if step is not None:
                    job.step = int(step)
                if step_label:
                    job.step_label = step_label
                if message:
                    job.logs.append(message)
                job.updated_at = time.time()
                snap = job.to_dict()
                self._cond.notify_all()
            self._sync_store(snap)
            if message or step_label:
                self._log_op(
                    level,
                    module,
                    message or step_label,
                    project=job.slug,
                    job_id=job.id,
                    duration_ms=duration_ms,
                    detail={"progress_pct": pct, "step_label": job.step_label, **(detail if isinstance(detail, dict) else ({"data": detail} if detail is not None else {}))},
                )

        try:
            result = worker_fn(emit_progress, check_cancel)
            with job._publication_lock:
                if publish is not None:
                    check_cancel()
                    result = publish(result)
                with self._cond:
                    if isinstance(result, dict):
                        job.outputs = dict(result)
                    now = time.time()
                    if job._cancel_event.is_set():
                        job.status = "cancelled"
                        job.step_label = "已取消"
                        job.error = "用户已取消当前任务。"
                    else:
                        job.status = "succeeded"
                        job.progress_pct = 100
                        job.step = job.total_steps
                        if publish is not None or job.step_label in ("正在启动", "等待开始", ""):
                            job.step_label = "已完成"
                    job.updated_at = now
                    job.finished_at = now
                    snap = job.to_dict()
                    self._cond.notify_all()
                self._sync_store(snap)
            elapsed_ms = int((time.monotonic() - t_start) * 1000)
            self._log_op(
                "WARN" if snap["status"] == "cancelled" else "INFO",
                module,
                f"后台任务完成: {job.title}" if snap["status"] == "succeeded" else f"后台任务已取消: {job.title}",
                project=job.slug,
                job_id=job.id,
                duration_ms=elapsed_ms,
                detail={"kind": job.kind, "status": snap["status"]},
            )
        except BuildCancelledError as exc:
            elapsed_ms = int((time.monotonic() - t_start) * 1000)
            with self._cond:
                now = time.time()
                job.status = "cancelled"
                job.step_label = "已取消"
                job.error = str(exc)
                job.logs.append(f"[CANCELLED] {exc}")
                job.updated_at = now
                job.finished_at = now
                snap = job.to_dict()
                self._cond.notify_all()
            self._sync_store(snap)
            self._log_op(
                "WARN",
                module,
                f"后台任务已取消: {exc}",
                project=job.slug,
                job_id=job.id,
                duration_ms=elapsed_ms,
                detail={"kind": job.kind},
            )
        except Exception as exc:
            elapsed_ms = int((time.monotonic() - t_start) * 1000)
            with self._cond:
                now = time.time()
                job.status = "failed"
                job.step_label = "执行失败"
                job.error = str(exc)
                job.logs.append(f"[ERROR] {exc}")
                job.updated_at = now
                job.finished_at = now
                snap = job.to_dict()
                self._cond.notify_all()
            self._sync_store(snap)
            self._log_op(
                "ERROR",
                module,
                f"后台任务失败 ({job.title}): {exc}",
                project=job.slug,
                job_id=job.id,
                duration_ms=elapsed_ms,
                detail={"kind": job.kind, "error_type": type(exc).__name__},
            )

    def _run_job(
        self,
        job: BuildJob,
        project_dir: Path,
        config: FactoryConfig,
        tts_profile: str,
        aspect: str,
        skip_clean: bool,
    ) -> None:
        t_start = time.monotonic()

        def emit(
            step: int,
            label: str,
            message: str,
            *,
            progress_pct: Optional[int] = None,
            module: Optional[str] = None,
            level: str = "INFO",
            duration_ms: Optional[int] = None,
            detail: Optional[Any] = None,
        ) -> None:
            with self._cond:
                job.step = step
                job.step_label = label
                if progress_pct is not None:
                    job.progress_pct = _clamp_pct(progress_pct)
                else:
                    estimated = int(round((step / max(1, job.total_steps)) * 100))
                    job.progress_pct = max(job.progress_pct, _clamp_pct(estimated))
                if message:
                    job.logs.append(message)
                job.updated_at = time.time()
                snap = job.to_dict()
                self._cond.notify_all()
            _persist_job_snapshot(project_dir, snap)
            self._sync_store(snap)
            self._log_op(
                level,
                module or _step_to_module(step),
                message or label,
                project=job.slug,
                job_id=job.id,
                duration_ms=duration_ms,
                detail={"step": step, "progress_pct": snap["progress_pct"], **(detail if isinstance(detail, dict) else ({"data": detail} if detail is not None else {}))},
            )

        try:
            self._runner(job, project_dir, config, tts_profile, aspect, skip_clean, emit)
            elapsed_ms = int((time.monotonic() - t_start) * 1000)
            with self._cond:
                now = time.time()
                if job._cancel_event.is_set():
                    job.status = "cancelled"
                    job.step_label = "已取消"
                    job.error = "用户已取消本次录制任务。"
                else:
                    job.status = "succeeded"
                    job.progress_pct = 100
                job.updated_at = now
                job.finished_at = now
                if self._active_job_id == job.id:
                    self._active_job_id = None
                snap = job.to_dict()
                self._cond.notify_all()
            _persist_job_snapshot(project_dir, snap)
            self._sync_store(snap)
            self._log_op(
                "WARN" if snap["status"] == "cancelled" else "INFO",
                "system",
                f"视频录制任务结束（状态={snap['status']}，总耗时 {elapsed_ms}ms）",
                project=job.slug,
                job_id=job.id,
                duration_ms=elapsed_ms,
                detail={"status": snap["status"], "outputs": snap["outputs"]},
            )
        except BuildCancelledError as exc:
            elapsed_ms = int((time.monotonic() - t_start) * 1000)
            with self._cond:
                now = time.time()
                job.status = "cancelled"
                job.step_label = "已取消"
                job.error = str(exc)
                job.logs.append(f"[CANCELLED] {exc}")
                job.updated_at = now
                job.finished_at = now
                if self._active_job_id == job.id:
                    self._active_job_id = None
                snap = job.to_dict()
                self._cond.notify_all()
            _persist_job_snapshot(project_dir, snap)
            self._sync_store(snap)
            self._log_op(
                "WARN",
                "system",
                f"视频录制任务已取消: {exc}",
                project=job.slug,
                job_id=job.id,
                duration_ms=elapsed_ms,
            )
        except Exception as exc:
            elapsed_ms = int((time.monotonic() - t_start) * 1000)
            with self._cond:
                now = time.time()
                job.status = "failed"
                job.error = str(exc)
                job.logs.append(f"[ERROR] {exc}")
                job.updated_at = now
                job.finished_at = now
                if self._active_job_id == job.id:
                    self._active_job_id = None
                snap = job.to_dict()
                self._cond.notify_all()
            _persist_job_snapshot(project_dir, snap)
            self._sync_store(snap)
            self._log_op(
                "ERROR",
                "system",
                f"视频录制任务失败: {exc}",
                project=job.slug,
                job_id=job.id,
                duration_ms=elapsed_ms,
                detail={"error_type": type(exc).__name__},
            )

    def iter_events(
        self,
        job_id: str,
        *,
        since_log: Optional[int] = None,
        last_event_id: Optional[str] = None,
        include_id: bool = False,
        include_full_logs: Optional[bool] = None,
    ) -> Iterator[str]:
        parsed_last_id: Optional[int] = None
        if last_event_id is not None and str(last_event_id).strip() != "":
            try:
                parsed_last_id = max(0, int(str(last_event_id).strip()))
            except ValueError:
                parsed_last_id = None

        explicit_since_log: Optional[int] = None
        if since_log is not None:
            try:
                explicit_since_log = max(0, int(since_log))
            except (TypeError, ValueError):
                explicit_since_log = None

        incremental_requested = (explicit_since_log is not None) or (parsed_last_id is not None)
        sent_logs: Optional[int] = explicit_since_log
        seq = parsed_last_id or 0
        event_index = 0
        last_signature = None

        while True:
            job_missing = False
            with self._cond:
                job = self._jobs.get(job_id)
                if job is None:
                    job_missing = True
                else:
                    all_logs = list(job.logs)
                    if sent_logs is None:
                        if parsed_last_id is not None and parsed_last_id in job._seq_to_log_len:
                            sent_logs = job._seq_to_log_len[parsed_last_id]
                        elif parsed_last_id is not None:
                            sent_logs = min(parsed_last_id, len(all_logs))
                        else:
                            sent_logs = 0
                    sig = (
                        job.status,
                        job.progress_pct,
                        job.step,
                        job.step_label,
                        len(all_logs),
                        job.error,
                        job.cancel_requested,
                    )
                    if sig == last_signature and job.status in ("queued", "running"):
                        self._cond.wait(timeout=1.0)
                        continue
                    last_signature = sig
                    clamped_sent = min(sent_logs, len(all_logs))
                    new_logs = all_logs[clamped_sent:]
                    sent_logs = len(all_logs)
                    job._event_seq += 1
                    seq = max(seq + 1, job._event_seq)
                    job._event_seq = seq
                    job._seq_to_log_len[seq] = sent_logs
                    # Bound mapping size on long-running jobs
                    if len(job._seq_to_log_len) > 512:
                        oldest_key = next(iter(job._seq_to_log_len))
                        job._seq_to_log_len.pop(oldest_key, None)

                    keep_full_logs = (
                        bool(include_full_logs)
                        if include_full_logs is not None
                        else (event_index == 0 and not incremental_requested)
                    )
                    snapshot = job.to_dict(include_logs=keep_full_logs)
                    if not keep_full_logs:
                        snapshot.pop("logs", None)
                    payload = {
                        **snapshot,
                        "seq": seq,
                        "log_cursor": sent_logs,
                        "log_count": len(all_logs),
                        "new_logs": new_logs,
                    }

            if job_missing:
                stored = self._store.get(job_id) if self._store is not None else None
                if stored is None:
                    yield f"event: error\ndata: {json.dumps({'error': '未找到构建任务'}, ensure_ascii=False)}\n\n"
                    return
                all_logs = list(stored.get("logs") or [])
                if sent_logs is None:
                    sent_logs = min(parsed_last_id, len(all_logs)) if parsed_last_id is not None else 0
                clamped_sent = min(sent_logs, len(all_logs))
                new_logs = all_logs[clamped_sent:]
                seq = seq + 1
                keep_full_logs = (
                    bool(include_full_logs)
                    if include_full_logs is not None
                    else (not incremental_requested)
                )
                payload = {
                    **stored,
                    "seq": seq,
                    "log_cursor": len(all_logs),
                    "log_count": len(all_logs),
                    "new_logs": new_logs,
                }
                if not keep_full_logs:
                    payload.pop("logs", None)
                prefix = f"id: {seq}\n" if include_id else ""
                yield f"{prefix}data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                return

            event_index += 1
            prefix = f"id: {seq}\n" if include_id else ""
            yield f"{prefix}data: {json.dumps(payload, ensure_ascii=False)}\n\n"
            if payload["status"] in ("succeeded", "failed", "cancelled"):
                return
