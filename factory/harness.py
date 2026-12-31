from __future__ import annotations

import json
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from factory.assembler import assemble_final_videos
from factory.config import FactoryConfig
from factory.director_plan import (
    _parse_tts_spec,
    commit_director_plan,
    generate_director_plan,
    load_director_plan,
)
from factory.eval_repair import (
    _ensure_srt_from_manifest,
    _issue_still_present,
    _load_timeline_manifest,
    _sync_manifest_visual_beats,
    repair_eval_issues,
)
from factory.qa import run_qa_checks
from factory.renderer import render_all_scenes
from factory.schema import TTSOptions, TimelineManifest, VideoScript, load_script, save_script
from factory.timeline import build_timeline_and_srt
from factory.video_eval import evaluate_project

HARNESS_HISTORY_REL_PATH = Path("work") / "harness_history.json"
HARNESS_HISTORY_MAX_ENTRIES = 20

_VALID_ASPECTS = ("16:9", "9:16", "3:4")
_VALID_THEMES = (
    "editorial-motion",
    "editorial-paper",
    "blueprint-tech",
    "tech-dark",
    "biz-light",
    "warm-paper",
)
_VALID_FPS = (24, 25, 30, 48, 50, 60)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _atomic_write_json(dst: Path, payload: Any) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=dst.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def load_harness_history(project_dir: Path) -> List[Dict[str, Any]]:
    path = Path(project_dir) / HARNESS_HISTORY_REL_PATH
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
    except (OSError, ValueError):
        pass
    return []


def _append_harness_history(project_dir: Path, entry: Dict[str, Any]) -> None:
    history = load_harness_history(project_dir)
    history.append(entry)
    _atomic_write_json(
        Path(project_dir) / HARNESS_HISTORY_REL_PATH,
        history[-HARNESS_HISTORY_MAX_ENTRIES:],
    )


def _read_launch_config(project_dir: Path) -> Dict[str, Any]:
    path = Path(project_dir) / "work" / "launch_config.json"
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _detect_ppt_slide_deck(project_dir: Path) -> Optional[VideoScript]:
    script_path = Path(project_dir) / "script.yaml"
    if not script_path.is_file():
        return None
    try:
        script = load_script(script_path)
    except Exception:
        return None
    if script.scenes and all(sc.template == "slide_deck" for sc in script.scenes):
        return script
    return None


def _extract_vlm_generation_scores(commit_res: Dict[str, Any]) -> Dict[str, Any]:
    scores: Dict[str, Any] = {}
    for bucket in ("upgraded", "failed"):
        for item in commit_res.get(bucket) or []:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("scene_id") or "").strip()
            if not sid:
                continue
            vlm = item.get("vlm_review")
            if isinstance(vlm, dict):
                scores[sid] = {
                    "status": vlm.get("status"),
                    "passed": vlm.get("passed"),
                    "scores": vlm.get("scores") or {},
                    "quality_score": item.get("quality_score"),
                    "is_generic_cards": bool(vlm.get("is_generic_cards")),
                }
    return scores


def _summarize_dimensions(eval_report: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    summary: Dict[str, Dict[str, Any]] = {}
    dims = eval_report.get("dimensions")
    if isinstance(dims, dict):
        for dim_key, dim_val in dims.items():
            if not isinstance(dim_val, dict):
                continue
            summary[str(dim_key)] = {
                "label": str(dim_val.get("label") or dim_key),
                "score_1_to_5": dim_val.get("score_1_to_5"),
                "status": dim_val.get("status"),
            }
    return summary


def _collect_auto_heal_issues(eval_report: Dict[str, Any]) -> List[Dict[str, Any]]:
    targets: List[Dict[str, Any]] = []
    for iss in eval_report.get("issues") or []:
        if not isinstance(iss, dict):
            continue
        if str(iss.get("status") or "open") != "open":
            continue
        if not bool(iss.get("repairable")):
            continue
        sev = str(iss.get("severity") or "").strip().lower()
        chk = str(iss.get("check_id") or "").strip()
        if sev in ("blocker", "major") or chk == "xray_dynamic_collision":
            targets.append(iss)
    return targets


def _ensure_timeline_and_srt(
    pdir: Path,
    script: VideoScript,
    *,
    config: FactoryConfig,
) -> tuple[TimelineManifest, Path]:
    srt_path = pdir / "output" / f"{pdir.name}.srt"
    cur_manifest = _load_timeline_manifest(pdir)
    synced = _sync_manifest_visual_beats(cur_manifest, script, pdir) if cur_manifest is not None else None
    if synced is not None:
        srt_path = _ensure_srt_from_manifest(synced, srt_path)
        return synced, srt_path

    from factory.tts import create_tts_provider

    tts = create_tts_provider(
        config,
        cache_dir=pdir / "work" / "tts_cache",
        profile=script.meta.tts.profile,
        explicit_provider=script.meta.tts.provider,
        explicit_voice=script.meta.tts.voice,
        explicit_resource_id=script.meta.tts.resource_id,
        speed=script.meta.tts.speed,
    )
    try:
        manifest, srt_path = build_timeline_and_srt(script, pdir, tts)
    finally:
        tts.close()
    return manifest, srt_path


def run_production_harness(
    project_dir: Path,
    *,
    config: FactoryConfig,
    brief: str = "",
    aspect_ratio: Optional[str] = None,
    theme: Optional[str] = None,
    fps: Optional[int] = None,
    target_duration_sec: Optional[int] = None,
    tts_profile: str = "",
    bgm: Optional[str] = None,
    bgm_volume: Optional[float] = None,
    sfx: Optional[bool] = None,
    reuse_existing_plan: bool = False,
    skip_clean: bool = True,
    enable_vlm_review: bool = True,
    enable_eval_vlm: bool = True,
    enable_eval_asr: bool = True,
    max_auto_heal_rounds: int = 1,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    check_cancelled: Optional[Callable[[], None]] = None,
) -> Dict[str, Any]:
    """End-to-end 5-stage auto-healing Video Production Harness orchestrator."""
    t0 = time.monotonic()
    pdir = Path(project_dir).resolve()
    if not pdir.is_dir():
        raise FileNotFoundError(f"未找到项目目录: {pdir}")

    def _check_cancel() -> None:
        if check_cancelled is not None:
            check_cancelled()

    def _emit(pct: int, msg: str) -> None:
        if on_progress is not None:
            on_progress(max(0, min(100, int(pct))), 100, msg)

    _check_cancel()
    launch_cfg = _read_launch_config(pdir)

    # Resolve defaults cleanly from launch_config.json
    eff_brief = str(brief or "").strip() or str(launch_cfg.get("focus_brief") or "").strip()

    raw_aspect = str(aspect_ratio or "").strip() or str(launch_cfg.get("aspect_ratio") or "").strip()
    eff_aspect = raw_aspect if raw_aspect in _VALID_ASPECTS else "3:4"

    raw_theme = str(theme or "").strip() or str(launch_cfg.get("theme") or "").strip()
    eff_theme = raw_theme if raw_theme in _VALID_THEMES else "editorial-motion"

    eff_fps: int
    if fps is not None:
        eff_fps = int(fps)
    elif launch_cfg.get("fps") is not None:
        try:
            eff_fps = int(launch_cfg["fps"])
        except (TypeError, ValueError):
            eff_fps = 60 if eff_theme == "editorial-motion" else 30
    else:
        eff_fps = 60 if eff_theme == "editorial-motion" else 30
    if eff_fps not in _VALID_FPS:
        eff_fps = 60 if eff_theme == "editorial-motion" else 30

    eff_target_dur: Optional[int] = None
    raw_td = target_duration_sec if target_duration_sec is not None else launch_cfg.get("target_duration_sec")
    if raw_td is not None and str(raw_td).strip() != "":
        try:
            eff_target_dur = max(15, min(1800, int(raw_td)))
        except (TypeError, ValueError):
            eff_target_dur = None

    eff_bgm = (
        str(bgm).strip()
        if bgm is not None
        else str(launch_cfg.get("bgm") or "minimal-doc").strip() or "minimal-doc"
    )
    if bgm_volume is not None:
        eff_bgm_vol = max(0.0, min(0.5, float(bgm_volume)))
    else:
        try:
            eff_bgm_vol = max(0.0, min(0.5, float(launch_cfg.get("bgm_volume", 0.12))))
        except (TypeError, ValueError):
            eff_bgm_vol = 0.12
    eff_sfx = bool(sfx) if sfx is not None else bool(launch_cfg.get("sfx", True))
    eff_tts = str(tts_profile or "").strip() or "draft"

    stages_timing_s: Dict[str, float] = {
        "stage1_plan": 0.0,
        "stage2_motion": 0.0,
        "stage3_render": 0.0,
        "stage4_eval": 0.0,
        "stage5_heal": 0.0,
    }
    archetypes: List[str] = []
    vlm_generation_scores: Dict[str, Any] = {}

    # PPT Protection: never overwrite existing slide_deck PPT lecture with director_plan
    ppt_script = _detect_ppt_slide_deck(pdir)
    ppt_preserved = ppt_script is not None

    if not ppt_preserved:
        # ------------------------------------------------------------------
        # Stage 1 (0%–15%) · 6-Archetype Plan & Density Budget
        # ------------------------------------------------------------------
        _check_cancel()
        t_s1 = time.monotonic()
        _emit(2, "阶段 1/5：正在生成 6 版型视觉策划案与信息密度预算...")
        plan: Optional[Dict[str, Any]] = None
        if reuse_existing_plan:
            plan = load_director_plan(pdir)
        if plan is None:
            plan = generate_director_plan(
                pdir,
                config=config,
                brief=eff_brief,
                target_duration_sec=eff_target_dur,
                aspect_ratio=eff_aspect,
                theme=eff_theme,
                fps=eff_fps,
            )
        archetypes = [
            str(sc.get("visual_archetype") or "")
            for sc in (plan.get("scenes") or [])
            if isinstance(sc, dict)
        ]
        stages_timing_s["stage1_plan"] = round(time.monotonic() - t_s1, 2)
        _emit(15, f"阶段 1/5 完成：已锁定 {len(archetypes)} 幕 6 版型策划案")

        # ------------------------------------------------------------------
        # Stage 2 (15%–55%) · TTS + 60fps Code Motion + X-Ray & Omni Gate
        # ------------------------------------------------------------------
        _check_cancel()
        t_s2 = time.monotonic()
        _emit(16, "阶段 2/5：正在配音踩点并生成 60fps 专属动效与 X-Ray/Omni 审图...")

        def _stage2_prog(cur: int, tot: int, msg: str) -> None:
            frac = cur / max(1, tot)
            pct = 15 + int(round(frac * 40))
            _emit(min(55, max(15, pct)), f"阶段 2/5：{msg}")

        commit_res = commit_director_plan(
            pdir,
            config=config,
            plan=plan,
            tts_profile=eff_tts,
            bgm=eff_bgm,
            bgm_volume=eff_bgm_vol,
            sfx=eff_sfx,
            synthesize_audio=True,
            generate_code=True,
            verify_in_browser=True,
            enable_vlm_review=enable_vlm_review,
            on_progress=_stage2_prog,
            check_cancelled=check_cancelled,
        )
        vlm_generation_scores = _extract_vlm_generation_scores(commit_res)
        stages_timing_s["stage2_motion"] = round(time.monotonic() - t_s2, 2)
        _emit(
            55,
            f"阶段 2/5 完成：已生成 {commit_res.get('upgraded_count', 0)}/{commit_res.get('scene_count', 0)} 幕 60fps 动效",
        )
    else:
        _emit(55, "检测到原画 PPT 录课项目：已启用保真保护，跳过重规划直达渲染与独立评审...")
        if tts_profile and ppt_script is not None:
            spec = _parse_tts_spec(tts_profile, speed=ppt_script.meta.tts.speed)
            ppt_script.meta.tts = TTSOptions.model_validate(spec)
            save_script(ppt_script, pdir / "script.yaml")

    # ------------------------------------------------------------------
    # Stage 3 (55%–78%) · 60fps Slice-Cached Render + Lossless Assembly + QA
    # ------------------------------------------------------------------
    _check_cancel()
    t_s3 = time.monotonic()
    script_path = pdir / "script.yaml"
    script = load_script(script_path)
    all_scene_ids = [sc.id for sc in script.scenes]
    if not archetypes:
        archetypes = [str(sc.motion_variant or sc.template or "") for sc in script.scenes]

    _emit(58, "阶段 3/5：校验配音时间轴并准备 60fps 切片缓存渲染...")
    manifest, srt_path = _ensure_timeline_and_srt(pdir, script, config=config)

    _check_cancel()
    _emit(63, f"阶段 3/5：正在渲染 {len(script.scenes)} 幕切片 ({manifest.width}x{manifest.height} @ {manifest.fps}fps)...")
    rendered_slices = render_all_scenes(
        script,
        manifest,
        pdir,
        config.root_dir / "stage",
        include_clean=(not skip_clean),
        check_cancelled=check_cancelled,
    )

    _check_cancel()
    _emit(72, "阶段 3/5：正在执行响度标准化与无损合片...")
    outputs = assemble_final_videos(manifest, pdir, rendered_slices, srt_path)

    _check_cancel()
    _emit(76, "阶段 3/5：正在执行基础成品 QA 检查...")
    run_qa_checks(pdir, manifest, srt_path, build_script=script)
    stages_timing_s["stage3_render"] = round(time.monotonic() - t_s3, 2)
    _emit(78, "阶段 3/5 完成：成片录制、合片与基础 QA 已就绪")

    # ------------------------------------------------------------------
    # Stage 4 (78%–88%) · Independent 6-Dimension Eval
    # ------------------------------------------------------------------
    _check_cancel()
    t_s4 = time.monotonic()
    _emit(80, "阶段 4/5：正在执行独立 6 维交付评审（全量解码 / 波形对齐 / OCR / VLM / ASR）...")
    before_eval = evaluate_project(
        pdir,
        config=config,
        use_vlm=enable_eval_vlm,
        enable_asr=enable_eval_asr,
        enable_ocr=True,
        write_report=True,
    )
    before_eval_status = str(before_eval.get("deliverable_status") or "")
    stages_timing_s["stage4_eval"] = round(time.monotonic() - t_s4, 2)
    _emit(88, f"阶段 4/5 完成：初评状态 {before_eval_status or '-'}")

    # ------------------------------------------------------------------
    # Stage 5 (88%–100%) · Pre-Delivery Auto-Heal
    # ------------------------------------------------------------------
    _check_cancel()
    t_s5 = time.monotonic()
    final_eval: Dict[str, Any] = before_eval
    heal_targets = _collect_auto_heal_issues(before_eval)
    heal_ids = [str(iss.get("id") or "").strip() for iss in heal_targets if str(iss.get("id") or "").strip()]

    auto_heal_triggered = False
    auto_healed_scenes: List[str] = []
    preserved_scenes: List[str] = list(all_scene_ids)
    resolved_issue_ids: List[str] = []
    remaining_issue_ids: List[str] = list(heal_ids)

    if not ppt_preserved and heal_ids and int(max_auto_heal_rounds) > 0:
        auto_heal_triggered = True
        eff_heal_rounds = max(1, min(2, int(max_auto_heal_rounds)))
        _emit(90, f"阶段 5/5：发现 {len(heal_ids)} 项可自愈问题，正在启动局部自愈与切片复用重渲...")
        heal_res = repair_eval_issues(
            pdir,
            config=config,
            issue_ids=heal_ids,
            max_rounds=eff_heal_rounds,
            skip_clean=skip_clean,
            allow_llm=True,
            check_cancelled=check_cancelled,
        )
        auto_healed_scenes = [str(s) for s in (heal_res.get("repaired_scenes") or [])]
        preserved_scenes = [str(s) for s in (heal_res.get("preserved_scenes") or [])]

        _check_cancel()
        _emit(96, "阶段 5/5：自愈重渲完成，正在重新执行完整 6 维独立评审...")
        final_eval = evaluate_project(
            pdir,
            config=config,
            use_vlm=enable_eval_vlm,
            enable_asr=enable_eval_asr,
            enable_ocr=True,
            write_report=True,
        )
        after_open = [
            iss
            for iss in (final_eval.get("issues") or [])
            if isinstance(iss, dict) and str(iss.get("status") or "open") == "open"
        ]
        resolved_issue_ids = []
        remaining_issue_ids = []
        for iss in heal_targets:
            iid = str(iss.get("id") or "").strip()
            if not iid:
                continue
            if _issue_still_present(iss, after_open):
                remaining_issue_ids.append(iid)
            else:
                resolved_issue_ids.append(iid)
    else:
        _emit(96, "阶段 5/5：无需自动自愈，正在汇总交付证据与评审历史...")

    stages_timing_s["stage5_heal"] = round(time.monotonic() - t_s5, 2)
    total_duration_s = round(time.monotonic() - t0, 2)

    deliverable_status = str(final_eval.get("deliverable_status") or "")
    has_blocking_failure = bool(final_eval.get("has_blocking_failure"))
    dimensions_summary = _summarize_dimensions(final_eval)

    default_mp4 = pdir / "output" / f"{pdir.name}.mp4"
    mp4_path = (
        str(default_mp4)
        if default_mp4.is_file()
        else str((outputs or {}).get("burned_mp4") or "")
    )

    history_entry: Dict[str, Any] = {
        "timestamp": _utc_now_iso(),
        "ok": not has_blocking_failure,
        "project_slug": pdir.name,
        "ppt_preserved": ppt_preserved,
        "stages_timing_s": stages_timing_s,
        "scene_count": len(script.scenes),
        "archetypes": archetypes,
        "vlm_generation_scores": vlm_generation_scores,
        "before_eval_status": before_eval_status,
        "after_eval_status": deliverable_status,
        "auto_heal_triggered": auto_heal_triggered,
        "auto_healed_scenes": auto_healed_scenes,
        "preserved_scenes": preserved_scenes,
        "resolved_issue_ids": resolved_issue_ids,
        "remaining_issue_ids": remaining_issue_ids,
        "total_duration_s": total_duration_s,
        "mp4_path": mp4_path,
        "deliverable_status": deliverable_status,
        "has_blocking_failure": has_blocking_failure,
        "dimensions_summary": dimensions_summary,
    }
    _append_harness_history(pdir, history_entry)
    _emit(100, f"Harness 全自动制片完成：最终状态 {deliverable_status or '-'}（总耗时 {total_duration_s:.1f}s）")

    return {
        **history_entry,
        "eval_report": final_eval,
    }
