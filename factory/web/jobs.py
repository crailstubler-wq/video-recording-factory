from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional

from factory.config import FactoryConfig


@dataclass
class BuildJob:
    id: str
    slug: str
    status: str = "queued"  # queued | running | succeeded | failed
    step: int = 0
    total_steps: int = 4
    step_label: str = "等待开始"
    logs: List[str] = field(default_factory=list)
    error: str = ""
    outputs: Dict[str, str] = field(default_factory=dict)
    qa_report: Optional[dict] = None
    created_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None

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
        }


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

    emit(
        2,
        "渲染分镜切片",
        f"[2/4] 正在渲染 {len(script.scenes)} 个分镜切片（{manifest.width}x{manifest.height} @ {manifest.fps}fps, 总时长 {manifest.total_duration_ms / 1000:.1f}s）...",
    )
    slices = render_all_scenes(
        script=script,
        manifest=manifest,
        project_dir=project_dir,
        stage_dir=config.root_dir / "stage",
        include_clean=(not skip_clean),
    )

    emit(3, "响度标准化与无损合片", "[3/4] 正在进行响度标准化 (-16 LUFS) 与无损合片...")
    outputs = assemble_final_videos(
        manifest=manifest,
        project_dir=project_dir,
        rendered_slices=slices,
        srt_path=srt_path,
    )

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
    """Single-concurrency background build coordinator safe for 8GB Apple Silicon machines."""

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

    def get_job(self, job_id: str) -> Optional[dict]:
        with self._cond:
            job = self._jobs.get(job_id)
            return job.to_dict() if job else None

    def latest_for_slug(self, slug: str) -> Optional[dict]:
        with self._cond:
            matches = [j for j in self._jobs.values() if j.slug == slug]
            if not matches:
                return None
            matches.sort(key=lambda j: j.created_at, reverse=True)
            return matches[0].to_dict()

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
                        f"当前已有录制任务（{active.slug}）正在运行，请等待其完成后再启动新任务。"
                    )
            job = BuildJob(id=uuid.uuid4().hex[:12], slug=slug, status="running", step=0, step_label="初始化构建")
            self._jobs[job.id] = job
            self._active_job_id = job.id
            self._cond.notify_all()

        thread = threading.Thread(
            target=self._run_job,
            args=(job, project_dir, config, tts_profile, aspect, skip_clean),
            daemon=True,
        )
        thread.start()
        return job.to_dict()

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
                self._cond.notify_all()

        try:
            self._runner(job, project_dir, config, tts_profile, aspect, skip_clean, emit)
            with self._cond:
                job.status = "succeeded"
                job.finished_at = time.time()
                if self._active_job_id == job.id:
                    self._active_job_id = None
                self._cond.notify_all()
        except Exception as exc:
            with self._cond:
                job.status = "failed"
                job.error = str(exc)
                job.logs.append(f"[ERROR] {exc}")
                job.finished_at = time.time()
                if self._active_job_id == job.id:
                    self._active_job_id = None
                self._cond.notify_all()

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
                sig = (snapshot["status"], snapshot["step"], snapshot["step_label"], len(snapshot["logs"]), snapshot["error"])
                if sig == last_signature and snapshot["status"] in ("queued", "running"):
                    self._cond.wait(timeout=1.0)
                    continue
                last_signature = sig
                new_logs = snapshot["logs"][sent_logs:]
                sent_logs = len(snapshot["logs"])

            payload = {**snapshot, "new_logs": new_logs}
            yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
            if snapshot["status"] in ("succeeded", "failed"):
                return
