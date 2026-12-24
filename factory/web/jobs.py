from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional

from factory.config import FactoryConfig


class BuildCancelledError(RuntimeError):
    """Raised when a user cancels an active build job."""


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
    outputs: Dict[str, str] = field(default_factory=dict)
    qa_report: Optional[dict] = None
    created_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    cancel_requested: bool = False
    _cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "slug": self.slug,
            "status": self.status,
            "step": self.step,
            "total_steps": self.total_steps,
            "step_label": self.step_label,
            "logs": list(self.logs),
            "error": self.error,
            "outputs": dict(self.outputs),
            "qa_report": self.qa_report,
            "created_at": self.created_at,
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


def _default_build_runner(
    job: BuildJob,
    project_dir: Path,
    config: FactoryConfig,
    tts_profile: str,
    aspect: str,
    skip_clean: bool,
    emit: Callable[[int, str, str], None],
) -> None:
    from factory.assembler import assemble_final_videos
    from factory.preview import render_script_preview
    from factory.qa import run_qa_checks
    from factory.renderer import render_all_scenes
    from factory.schema import load_script, save_script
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
    render_script_preview(script, project_dir / "script_preview.md")

    _check_cancelled(job)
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
        emit(
            1,
            "合成语音与对齐时间轴",
            f"[1/4] 正在合成语音并计算 24kHz 采样级时间轴（档位={tts.voice.profile}, 引擎={tts.voice.provider}, 音色={tts.voice.voice}）...",
        )
        manifest, srt_path = build_timeline_and_srt(script, project_dir, tts)
    finally:
        tts.close()

    _check_cancelled(job)
    total_slice_count = len(script.scenes) * (1 if skip_clean else 2)
    emit(
        2,
        "渲染分镜切片",
        f"[2/4] 正在渲染 {len(script.scenes)} 个分镜切片（共 {total_slice_count} 个片段，{manifest.width}x{manifest.height} @ {manifest.fps}fps, 总时长 {manifest.total_duration_ms / 1000:.1f}s）...",
    )
    slices = render_all_scenes(
        script=script,
        manifest=manifest,
        project_dir=project_dir,
        stage_dir=config.root_dir / "stage",
        include_clean=(not skip_clean),
        on_progress=lambda done, total, msg: emit(2, f"渲染分镜切片 ({done}/{total})", msg),
        check_cancelled=lambda: _check_cancelled(job),
    )

    _check_cancelled(job)
    emit(3, "响度标准化与无损合片", "[3/4] 正在进行响度标准化 (-16 LUFS) 与无损合片...")
    outputs = assemble_final_videos(
        manifest=manifest,
        project_dir=project_dir,
        rendered_slices=slices,
        srt_path=srt_path,
    )

    _check_cancelled(job)
    emit(4, "自动质检", "[4/4] 正在执行成品自动化质检...")
    report = run_qa_checks(project_dir=project_dir, manifest=manifest, srt_path=srt_path)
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
        raise RuntimeError("自动化质检未通过，请查看下方质检报告详情。")
    emit(4, "已完成", "[DONE] 视频录制完成并通过全部质检！")


class BuildJobManager:
    """Single-concurrency background build coordinator with cancellation and disk persistence."""

    def __init__(self, runner: Optional[Callable] = None) -> None:
        self._cond = threading.Condition()
        self._jobs: Dict[str, BuildJob] = {}
        self._active_job_id: Optional[str] = None
        self._runner = runner or _default_build_runner

    def active_job(self) -> Optional[dict]:
        with self._cond:
            if self._active_job_id and self._active_job_id in self._jobs:
                return self._jobs[self._active_job_id].to_dict()
            return None

    def is_slug_active(self, slug: str) -> bool:
        with self._cond:
            if self._active_job_id and self._active_job_id in self._jobs:
                job = self._jobs[self._active_job_id]
                return job.slug == slug and job.status in ("queued", "running")
            return False

    def get_job(self, job_id: str) -> Optional[dict]:
        with self._cond:
            job = self._jobs.get(job_id)
            return job.to_dict() if job else None

    def latest_for_slug(self, slug: str, project_dir: Optional[Path] = None) -> Optional[dict]:
        with self._cond:
            matches = [j for j in self._jobs.values() if j.slug == slug]
            if matches:
                matches.sort(key=lambda j: j.created_at, reverse=True)
                return matches[0].to_dict()
        if project_dir is not None:
            return load_persisted_job(project_dir)
        return None

    def cancel(self, job_id: str) -> dict:
        with self._cond:
            job = self._jobs.get(job_id)
            if job is None:
                raise KeyError("未找到构建任务")
            if job.status not in ("queued", "running"):
                return job.to_dict()
            job.cancel_requested = True
            job._cancel_event.set()
            job.logs.append("[CANCEL] 正在请求取消当前录制任务，等待当前原子步骤安全退出...")
            self._cond.notify_all()
            return job.to_dict()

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
        with self._cond:
            if self._active_job_id is not None:
                active = self._jobs.get(self._active_job_id)
                if active and active.status in ("queued", "running"):
                    raise RuntimeError(
                        f"当前已有录制任务（{active.slug}）正在运行，请等待或取消后再启动新任务。"
                    )
            job = BuildJob(id=uuid.uuid4().hex[:12], slug=slug, status="running", step=0, step_label="初始化构建")
            self._jobs[job.id] = job
            self._active_job_id = job.id
            snapshot = job.to_dict()
            self._cond.notify_all()

        _persist_job_snapshot(project_dir, snapshot)
        thread = threading.Thread(
            target=self._run_job,
            args=(job, project_dir, config, tts_profile, aspect, skip_clean),
            daemon=True,
        )
        thread.start()
        return snapshot

    def _run_job(
        self,
        job: BuildJob,
        project_dir: Path,
        config: FactoryConfig,
        tts_profile: str,
        aspect: str,
        skip_clean: bool,
    ) -> None:
        def emit(step: int, label: str, message: str) -> None:
            with self._cond:
                job.step = step
                job.step_label = label
                if message:
                    job.logs.append(message)
                snap = job.to_dict()
                self._cond.notify_all()
            _persist_job_snapshot(project_dir, snap)

        try:
            self._runner(job, project_dir, config, tts_profile, aspect, skip_clean, emit)
            with self._cond:
                if job._cancel_event.is_set():
                    job.status = "cancelled"
                    job.step_label = "已取消"
                    job.error = "用户已取消本次录制任务。"
                else:
                    job.status = "succeeded"
                job.finished_at = time.time()
                if self._active_job_id == job.id:
                    self._active_job_id = None
                snap = job.to_dict()
                self._cond.notify_all()
            _persist_job_snapshot(project_dir, snap)
        except BuildCancelledError as exc:
            with self._cond:
                job.status = "cancelled"
                job.step_label = "已取消"
                job.error = str(exc)
                job.logs.append(f"[CANCELLED] {exc}")
                job.finished_at = time.time()
                if self._active_job_id == job.id:
                    self._active_job_id = None
                snap = job.to_dict()
                self._cond.notify_all()
            _persist_job_snapshot(project_dir, snap)
        except Exception as exc:
            with self._cond:
                job.status = "failed"
                job.error = str(exc)
                job.logs.append(f"[ERROR] {exc}")
                job.finished_at = time.time()
                if self._active_job_id == job.id:
                    self._active_job_id = None
                snap = job.to_dict()
                self._cond.notify_all()
            _persist_job_snapshot(project_dir, snap)

    def iter_events(self, job_id: str) -> Iterator[str]:
        sent_logs = 0
        last_signature = None
        while True:
            with self._cond:
                job = self._jobs.get(job_id)
                if job is None:
                    yield f"event: error\ndata: {json.dumps({'error': '未找到构建任务'}, ensure_ascii=False)}\n\n"
                    return
                snapshot = job.to_dict()
                sig = (
                    snapshot["status"],
                    snapshot["step"],
                    snapshot["step_label"],
                    len(snapshot["logs"]),
                    snapshot["error"],
                    snapshot["cancel_requested"],
                )
                if sig == last_signature and snapshot["status"] in ("queued", "running"):
                    self._cond.wait(timeout=1.0)
                    continue
                last_signature = sig
                new_logs = snapshot["logs"][sent_logs:]
                sent_logs = len(snapshot["logs"])

            payload = {**snapshot, "new_logs": new_logs}
            yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
            if snapshot["status"] in ("succeeded", "failed", "cancelled"):
                return
