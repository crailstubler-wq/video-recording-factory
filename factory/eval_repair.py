from __future__ import annotations

import json
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from factory.assembler import assemble_final_videos
from factory.config import FactoryConfig
from factory.motion_coder import _load_real_scene_timeline, generate_motion_code_for_scene
from factory.preview import render_script_preview
from factory.project_manifest import (
    load_project_manifest,
    script_narration_signature,
    verify_manifest_integrity,
)
from factory.qa import run_qa_checks
from factory.renderer import render_all_scenes
from factory.schema import Scene, TimelineManifest, VideoScript, load_script, save_script
from factory.timeline import build_timeline_and_srt, format_srt_timestamp

HISTORY_REL_PATH = Path("work") / "eval_repair_history.json"
MAX_AUTO_REPAIR_ROUNDS = 2
PROTECTED_PPT_REASON = "原 PPT 页面受保真保护，请人工在源文稿中调整或手动编辑标注"

_SEVERITY_RANK = {"blocker": 0, "major": 1, "review": 2, "info": 3}
_NON_CODE_MOTION_UPGRADE_SKIP = frozenset({"slide_deck", "hero", "quote_excerpt", "split_media"})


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


def _get_video_eval():
    from factory import video_eval

    return video_eval


def load_repair_history(project_dir: Path) -> List[Dict[str, Any]]:
    path = Path(project_dir) / HISTORY_REL_PATH
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
    except (OSError, ValueError):
        pass
    return []


def _append_repair_history(project_dir: Path, entry: Dict[str, Any]) -> None:
    history = load_repair_history(project_dir)
    history.append(entry)
    _atomic_write_json(Path(project_dir) / HISTORY_REL_PATH, history[-50:])


def _load_timeline_manifest(project_dir: Path) -> Optional[TimelineManifest]:
    tl_path = project_dir / "work" / "timeline.json"
    if not tl_path.is_file():
        return None
    try:
        return TimelineManifest.model_validate_json(tl_path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _resolve_scene_id_from_time(manifest: Optional[TimelineManifest], time_start_s: Any) -> str:
    if manifest is None or time_start_s is None:
        return ""
    try:
        t_ms = int(round(float(time_start_s) * 1000.0))
    except (TypeError, ValueError):
        return ""
    for sc in manifest.scenes:
        if sc.start_ms <= t_ms < sc.end_ms:
            return sc.scene_id
    if manifest.scenes and t_ms >= manifest.scenes[-1].start_ms:
        return manifest.scenes[-1].scene_id
    return ""


def _sync_manifest_visual_beats(
    manifest: TimelineManifest,
    script: VideoScript,
    project_dir: Path,
) -> Optional[TimelineManifest]:
    """Reuse existing timeline & WAVs when structure matches; sync visual-only beat metadata."""
    if len(manifest.scenes) != len(script.scenes):
        return None
    width, height = script.meta.dimensions
    if (manifest.fps, manifest.width, manifest.height) != (script.meta.fps, width, height):
        return None

    updated_scenes = []
    changed = False
    for sc, sc_tl in zip(script.scenes, manifest.scenes):
        if sc.id != sc_tl.scene_id:
            return None
        audio_file = project_dir / sc_tl.audio_path
        if not audio_file.is_file():
            return None
        if len(sc.beats) != len(sc_tl.beats):
            return None
        new_beats = []
        for beat, b_tl in zip(sc.beats, sc_tl.beats):
            updates: Dict[str, Any] = {}
            if b_tl.reveal_index != beat.reveal_index:
                updates["reveal_index"] = beat.reveal_index
            if b_tl.spotlight != beat.spotlight:
                updates["spotlight"] = beat.spotlight
            if list(b_tl.highlight_lines) != list(beat.highlight_lines):
                updates["highlight_lines"] = list(beat.highlight_lines)
            if updates:
                changed = True
                new_beats.append(b_tl.model_copy(update=updates))
            else:
                new_beats.append(b_tl)
        updated_scenes.append(sc_tl.model_copy(update={"beats": new_beats}))

    synced = manifest.model_copy(update={"scenes": updated_scenes})
    if changed:
        _atomic_write_json(project_dir / "work" / "timeline.json", synced.model_dump())
    return synced


def _ensure_srt_from_manifest(manifest: TimelineManifest, srt_path: Path) -> Path:
    if srt_path.is_file():
        return srt_path
    srt_path.parent.mkdir(parents=True, exist_ok=True)
    blocks: List[str] = []
    idx = 1
    for sc in manifest.scenes:
        for cue in sc.subtitles:
            blocks.append(
                f"{idx}\n"
                f"{format_srt_timestamp(cue.global_start_ms)} --> {format_srt_timestamp(cue.global_end_ms)}\n"
                f"{cue.text}"
            )
            idx += 1
    srt_path.write_text("\n\n".join(blocks) + ("\n" if blocks else ""), encoding="utf-8")
    return srt_path


def _is_coverage_issue(issue: Dict[str, Any]) -> bool:
    check_id = str(issue.get("check_id") or "").lower()
    strategy = str(issue.get("repair_strategy") or "").lower()
    evidence = str(issue.get("evidence") or "").lower()
    action = str(issue.get("action") or "").lower()
    if "coverage" in check_id or "reveal" in strategy or "coverage" in strategy:
        return True
    return any(tok in evidence or tok in action for tok in ("覆盖不全", "hidden_indices", "reveal_index", "未展示"))


def _is_visual_or_motion_issue(issue: Dict[str, Any]) -> bool:
    check_id = str(issue.get("check_id") or "").lower()
    dim = str(issue.get("dimension") or "").lower()
    strategy = str(issue.get("repair_strategy") or "").lower()
    if dim in ("visual_motion", "visual_expression"):
        return True
    if any(k in check_id for k in ("visual_motion", "low_motion", "visual_pace", "xray", "layout", "density")):
        return True
    if any(k in strategy for k in ("code_motion", "motion", "layout", "visual")):
        return True
    return False


def _fix_scene_reveal_coverage(scene: Scene) -> bool:
    """Deterministically assign reveal_index across beats so every item/row is revealed without touching spoken text."""
    item_count = max(len(scene.items), len(scene.rows))
    beat_count = len(scene.beats)
    if item_count <= 0 or beat_count <= 0:
        return False

    changed = False
    for bi, beat in enumerate(scene.beats):
        if bi == beat_count - 1:
            desired = item_count - 1
        else:
            desired = min(item_count - 1, max(0, int(round(((bi + 1) * item_count) / beat_count)) - 1))
        if beat.reveal_index != desired:
            beat.reveal_index = desired
            changed = True
    return changed


def _issue_still_present(orig: Dict[str, Any], after_open_issues: Sequence[Dict[str, Any]]) -> bool:
    orig_id = str(orig.get("id") or "")
    orig_scene = str(orig.get("scene_id") or "")
    orig_check = str(orig.get("check_id") or "")
    orig_dim = str(orig.get("dimension") or "")
    orig_ts = orig.get("time_start_s")

    for cand in after_open_issues:
        cand_id = str(cand.get("id") or "")
        cand_scene = str(cand.get("scene_id") or "")
        cand_check = str(cand.get("check_id") or "")
        cand_dim = str(cand.get("dimension") or "")

        # Sequential issue IDs (EV-01, EV-02, ...) renumber across eval runs when
        # earlier issues are resolved; never treat an ID collision on a different
        # scene or check as the same unresolved defect.
        if orig_scene:
            if cand_scene != orig_scene:
                continue
            if orig_check and cand_check != orig_check:
                continue
            if not orig_check and orig_dim and cand_dim != orig_dim:
                continue
            cand_ts = cand.get("time_start_s")
            if orig_ts is not None and cand_ts is not None:
                try:
                    if abs(float(orig_ts) - float(cand_ts)) <= 2.5:
                        return True
                except (TypeError, ValueError):
                    return True
            else:
                return True
        else:
            if orig_check and cand_check != orig_check:
                continue
            if orig_id and cand_id == orig_id and not cand_scene:
                return True
            if orig_check and cand_check == orig_check and not cand_scene:
                return True
            if not orig_check and orig_dim and cand_dim == orig_dim and not cand_scene:
                return True
    return False


def _read_render_stats(project_dir: Path, all_scene_ids: Sequence[str]) -> Tuple[List[str], List[str]]:
    stats_path = project_dir / "work" / "last_render_stats.json"
    if stats_path.is_file():
        try:
            data = json.loads(stats_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                preserved = [str(s) for s in (data.get("preserved_scenes") or [])]
                rerendered = [str(s) for s in (data.get("rerendered_scenes") or [])]
                return preserved, rerendered
        except (OSError, ValueError):
            pass
    return list(all_scene_ids), []


def _snapshot_scene_lines(scene: Scene) -> List[Tuple[str, List[Tuple[str, str]]]]:
    return [(b.id, [(ln.text, ln.tts_text) for ln in b.lines]) for b in scene.beats]


def _restore_scene_lines(scene: Scene, snap: List[Tuple[str, List[Tuple[str, str]]]]) -> None:
    if len(scene.beats) != len(snap):
        return
    for beat, (_bid, lines_snap) in zip(scene.beats, snap):
        if len(beat.lines) != len(lines_snap):
            continue
        for ln, (txt, tts_txt) in zip(beat.lines, lines_snap):
            ln.text = txt
            ln.tts_text = tts_txt


def repair_eval_issues(
    project_dir: Path,
    *,
    config: FactoryConfig,
    issue_ids: Optional[Sequence[str]] = None,
    scene_ids: Optional[Sequence[str]] = None,
    max_rounds: int = 2,
    skip_clean: Optional[bool] = None,
    allow_llm: bool = True,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    check_cancelled: Optional[Callable[[], None]] = None,
) -> Dict[str, Any]:
    """Run targeted, cache-preserving localized repair loop (capped at 2 rounds) with independent re-evaluation."""
    t0 = time.monotonic()
    pdir = Path(project_dir).resolve()
    eff_max_rounds = max(1, min(int(max_rounds), MAX_AUTO_REPAIR_ROUNDS))
    script_path = pdir / "script.yaml"
    if not script_path.is_file():
        raise FileNotFoundError(f"未找到分镜脚本: {script_path}")

    def _check_cancel() -> None:
        if check_cancelled is not None:
            check_cancelled()

    def _progress(step: int, total: int, msg: str) -> None:
        if on_progress is not None:
            on_progress(step, total, msg)

    _check_cancel()
    ve = _get_video_eval()

    # 1. Load fresh eval report (or evaluate independently if missing/stale)
    loaded_report = ve.load_eval_report(pdir)
    if not isinstance(loaded_report, dict) or loaded_report.get("report_freshness") != "current":
        before_report = ve.evaluate_project(pdir, config=config, use_vlm=False, write_report=True)
    else:
        before_report = loaded_report

    before_status = str(before_report.get("deliverable_status") or "")
    before_artifact_sha256 = str(before_report.get("artifact_sha256") or "")

    script = load_script(script_path)
    all_scene_ids = [sc.id for sc in script.scenes]
    scene_map: Dict[str, Scene] = {sc.id: sc for sc in script.scenes}
    existing_manifest = _load_timeline_manifest(pdir)

    # 2. Resolve target issues and target scenes
    open_issues: List[Dict[str, Any]] = []
    for raw_iss in before_report.get("issues") or []:
        if not isinstance(raw_iss, dict):
            continue
        if str(raw_iss.get("status") or "open") != "open":
            continue
        iss = dict(raw_iss)
        if not str(iss.get("scene_id") or "").strip():
            inferred = _resolve_scene_id_from_time(existing_manifest, iss.get("time_start_s"))
            if inferred:
                iss["scene_id"] = inferred
        open_issues.append(iss)

    wanted_issue_ids = [str(i).strip() for i in (issue_ids or []) if str(i).strip()]
    wanted_scene_ids = [str(s).strip() for s in (scene_ids or []) if str(s).strip()]

    target_issues: List[Dict[str, Any]] = []
    if wanted_issue_ids or wanted_scene_ids:
        iid_set = set(wanted_issue_ids)
        sid_set = set(wanted_scene_ids)
        for iss in open_issues:
            if (iid_set and str(iss.get("id") or "") in iid_set) or (
                sid_set and str(iss.get("scene_id") or "") in sid_set
            ):
                target_issues.append(iss)
    else:
        target_issues = [iss for iss in open_issues if bool(iss.get("repairable"))]

    target_issues.sort(
        key=lambda iss: (
            _SEVERITY_RANK.get(str(iss.get("severity") or "review"), 9),
            str(iss.get("scene_id") or ""),
            str(iss.get("id") or ""),
        )
    )
    target_issue_ids = [str(iss.get("id") or "") for iss in target_issues if iss.get("id")]

    raw_target_scene_set = {str(iss.get("scene_id") or "") for iss in target_issues if iss.get("scene_id")}
    raw_target_scene_set.update(wanted_scene_ids)
    target_scene_ids = [sid for sid in all_scene_ids if sid in raw_target_scene_set]
    for extra_sid in sorted(raw_target_scene_set):
        if extra_sid and extra_sid not in target_scene_ids:
            target_scene_ids.append(extra_sid)

    # 3. Strict Protection Rules (P2): PPT slide_deck & locked narration fidelity
    _ = verify_manifest_integrity(pdir, script=script)
    _ = load_project_manifest(pdir)
    before_narration_sig = script_narration_signature(script)

    skipped_protected_scenes: List[Dict[str, Any]] = []
    editable_scene_ids: List[str] = []
    for sid in target_scene_ids:
        sc = scene_map.get(sid)
        if sc is None:
            continue
        if sc.template == "slide_deck":
            skipped_protected_scenes.append(
                {
                    "scene_id": sid,
                    "template": "slide_deck",
                    "reason": PROTECTED_PPT_REASON,
                }
            )
        else:
            editable_scene_ids.append(sid)

    # Early exit when nothing is editable (e.g. only protected PPT scenes or no target issues)
    if not editable_scene_ids:
        rework_duration_s = round(time.monotonic() - t0, 2)
        remaining_ids = list(target_issue_ids)
        handoff = bool(skipped_protected_scenes or remaining_ids)
        if skipped_protected_scenes:
            handoff_reason = PROTECTED_PPT_REASON
        elif remaining_ids:
            handoff_reason = "目标问题无法映射到可编辑分镜，请人工核查处理"
        else:
            handoff_reason = ""
        summary: Dict[str, Any] = {
            "ok": not handoff,
            "project_slug": pdir.name,
            "rounds_run": 0,
            "max_rounds": eff_max_rounds,
            "target_issues": target_issue_ids,
            "target_scenes": target_scene_ids,
            "repaired_scenes": [],
            "skipped_protected_scenes": skipped_protected_scenes,
            "preserved_scenes": list(all_scene_ids),
            "rerendered_scenes": [],
            "resolved_issue_ids": [],
            "remaining_issue_ids": remaining_ids,
            "before_status": before_status,
            "after_status": before_status,
            "before_artifact_sha256": before_artifact_sha256,
            "after_artifact_sha256": before_artifact_sha256,
            "rework_duration_s": rework_duration_s,
            "handoff_to_human": handoff,
            "handoff_reason": handoff_reason,
            "after_report": before_report,
        }
        _append_repair_history(
            pdir,
            {
                "timestamp": _utc_now_iso(),
                **{k: v for k, v in summary.items() if k != "after_report"},
            },
        )
        return summary

    # 4. Backup script.yaml and determine clean variant behavior
    save_script(script, pdir / "work" / "script_backup.yaml")
    if skip_clean is None:
        eff_skip_clean = not (pdir / "output" / f"{pdir.name}.clean.mp4").is_file()
    else:
        eff_skip_clean = bool(skip_clean)

    # 5. Repair loop (hard-capped at eff_max_rounds <= 2)
    rounds_run = 0
    repaired_scenes: List[str] = []
    preserved_scenes: List[str] = list(all_scene_ids)
    rerendered_scenes: List[str] = []
    after_report: Dict[str, Any] = before_report
    current_open_issues = list(open_issues)
    active_editable = list(editable_scene_ids)
    resolved_issue_ids: List[str] = []
    remaining_issue_ids: List[str] = list(target_issue_ids)
    reverify_windows: List[Dict[str, Any]] = []

    for round_idx in range(1, eff_max_rounds + 1):
        _check_cancel()
        rounds_run = round_idx
        _progress(
            round_idx - 1,
            eff_max_rounds,
            f"局部精准修复 第 {round_idx}/{eff_max_rounds} 轮：正在修复 {len(active_editable)} 幕...",
        )

        # Group currently open issues for active editable scenes
        issues_by_scene: Dict[str, List[Dict[str, Any]]] = {sid: [] for sid in active_editable}
        for iss in current_open_issues:
            sid = str(iss.get("scene_id") or "")
            if sid in issues_by_scene:
                issues_by_scene[sid].append(iss)
        # Ensure original target issues for that scene are still visible if round 1
        if round_idx == 1:
            for iss in target_issues:
                sid = str(iss.get("scene_id") or "")
                if sid in issues_by_scene and iss not in issues_by_scene[sid]:
                    issues_by_scene[sid].append(iss)

        changed_in_round: List[str] = []
        for sid in active_editable:
            _check_cancel()
            sc = scene_map[sid]
            sc_issues = issues_by_scene.get(sid) or []
            before_dump = sc.model_dump()
            lines_snap = _snapshot_scene_lines(sc)

            if sc.template == "code_motion":
                if allow_llm:
                    sc_tl = _load_real_scene_timeline(pdir, sc, fps=script.meta.fps)
                    gen = generate_motion_code_for_scene(
                        sc,
                        config=config,
                        aspect_ratio=script.meta.aspect_ratio,
                        theme=script.meta.theme,
                        timeline_dict=sc_tl,
                        concept_hint=sc.motion_concept,
                        max_repairs=1,
                        verify_in_browser=True,
                        repair_issues=sc_issues,
                    )
                    if gen.get("ok") and str(gen.get("motion_code") or "").strip():
                        sc.motion_code = str(gen["motion_code"]).strip()
                        if gen.get("motion_concept"):
                            sc.motion_concept = str(gen["motion_concept"]).strip()
                        if gen.get("motion_tone") in ("auto", "light", "dark"):
                            sc.motion_tone = str(gen["motion_tone"])
            else:
                has_cov = any(_is_coverage_issue(iss) for iss in sc_issues)
                has_vis = any(_is_visual_or_motion_issue(iss) for iss in sc_issues) or not sc_issues
                if has_cov:
                    _fix_scene_reveal_coverage(sc)
                if has_vis:
                    if allow_llm and sc.template not in _NON_CODE_MOTION_UPGRADE_SKIP:
                        sc_tl = _load_real_scene_timeline(pdir, sc, fps=script.meta.fps)
                        gen = generate_motion_code_for_scene(
                            sc,
                            config=config,
                            aspect_ratio=script.meta.aspect_ratio,
                            theme=script.meta.theme,
                            timeline_dict=sc_tl,
                            concept_hint=sc.motion_concept or sc.title,
                            max_repairs=1,
                            verify_in_browser=True,
                            repair_issues=sc_issues,
                        )
                        if gen.get("ok") and str(gen.get("motion_code") or "").strip():
                            sc.template = "code_motion"
                            sc.motion_code = str(gen["motion_code"]).strip()
                            if gen.get("motion_concept"):
                                sc.motion_concept = str(gen["motion_concept"]).strip()
                            if gen.get("motion_tone") in ("auto", "light", "dark"):
                                sc.motion_tone = str(gen["motion_tone"])
                    elif not has_cov:
                        _fix_scene_reveal_coverage(sc)

            # Enforce spoken narration immutability
            _restore_scene_lines(sc, lines_snap)
            if sc.model_dump() != before_dump:
                changed_in_round.append(sid)
                if sid not in repaired_scenes:
                    repaired_scenes.append(sid)

        if not changed_in_round:
            break

        # Enforce global narration immutability before saving
        if script_narration_signature(script) != before_narration_sig:
            raise RuntimeError("局部修复检测到口播台词被意外改动，已中止保存以保护旁白与音频基线")

        save_script(script, script_path)
        render_script_preview(script, pdir / "script_preview.md")

        # Incremental re-render: reuse existing timeline & WAVs (zero TTS synthesis!)
        _check_cancel()
        cur_manifest = _load_timeline_manifest(pdir)
        synced_manifest = _sync_manifest_visual_beats(cur_manifest, script, pdir) if cur_manifest else None
        srt_path = pdir / "output" / f"{pdir.name}.srt"
        if synced_manifest is None:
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
                synced_manifest, srt_path = build_timeline_and_srt(script, pdir, tts)
            finally:
                tts.close()
        else:
            srt_path = _ensure_srt_from_manifest(synced_manifest, srt_path)

        rendered_slices = render_all_scenes(
            script,
            synced_manifest,
            pdir,
            config.root_dir / "stage",
            include_clean=(not eff_skip_clean),
            check_cancelled=check_cancelled,
        )
        preserved_scenes, rerendered_scenes = _read_render_stats(pdir, all_scene_ids)

        assemble_final_videos(synced_manifest, pdir, rendered_slices, srt_path)
        run_qa_checks(pdir, synced_manifest, srt_path, build_script=script)

        # Compute changed scene time ranges for incremental contact sheet reuse
        changed_set = set(changed_in_round)
        changed_time_ranges: List[Tuple[float, float]] = [
            (round(sc_tl.start_ms / 1000.0, 3), round(sc_tl.end_ms / 1000.0, 3))
            for sc_tl in synced_manifest.scenes
            if sc_tl.scene_id in changed_set
        ]

        # Independent post-repair re-evaluation
        _check_cancel()
        after_report = ve.evaluate_project(
            pdir,
            config=config,
            use_vlm=False,
            write_report=True,
            changed_time_ranges=changed_time_ranges or None,
        )

        # Dense verification frames around every repaired timestamped issue
        mp4_path = pdir / "output" / f"{pdir.name}.mp4"
        if mp4_path.is_file() and hasattr(ve, "verify_issue_window"):
            evidence_dir = pdir / "output" / "eval_evidence"
            for iss in target_issues:
                sid = str(iss.get("scene_id") or "")
                if sid not in changed_in_round:
                    continue
                t_start = iss.get("time_start_s")
                if t_start is None:
                    continue
                try:
                    ts_f = max(0.0, float(t_start) - 1.0)
                    te_raw = iss.get("time_end_s")
                    te_f = float(te_raw if te_raw is not None else t_start) + 1.0
                    win_res = ve.verify_issue_window(
                        mp4_path,
                        time_start_s=ts_f,
                        time_end_s=te_f,
                        evidence_dir=evidence_dir,
                        issue_id=f"reverify_{iss.get('id') or sid}_r{round_idx}",
                        bbox_xywh=iss.get("bbox_xywh"),
                        sample_fps=2.0,
                    )
                    if isinstance(win_res, dict):
                        reverify_windows.append(win_res)
                except Exception:
                    pass

        # Recompute resolved vs remaining target issues
        after_open = [
            iss
            for iss in (after_report.get("issues") or [])
            if isinstance(iss, dict) and str(iss.get("status") or "open") == "open"
        ]
        current_open_issues = after_open
        resolved_issue_ids = []
        remaining_issue_ids = []
        remaining_editable_scenes: List[str] = []
        for iss in target_issues:
            iid = str(iss.get("id") or "")
            sid = str(iss.get("scene_id") or "")
            if _issue_still_present(iss, after_open):
                if iid:
                    remaining_issue_ids.append(iid)
                if sid in editable_scene_ids and sid not in remaining_editable_scenes:
                    remaining_editable_scenes.append(sid)
            else:
                if iid:
                    resolved_issue_ids.append(iid)

        # If target_issues was empty (scene_ids-only repair), stop once scenes were repaired and no blockers remain
        if not target_issues:
            if not any(str(iss.get("scene_id") or "") in editable_scene_ids for iss in after_open):
                break
        elif not remaining_editable_scenes:
            break
        active_editable = remaining_editable_scenes

    _progress(eff_max_rounds, eff_max_rounds, "局部精准修复与独立复验完成")

    after_status = str(after_report.get("deliverable_status") or before_status)
    after_artifact_sha256 = str(after_report.get("artifact_sha256") or before_artifact_sha256)
    rework_duration_s = round(time.monotonic() - t0, 2)

    handoff_reasons: List[str] = []
    if skipped_protected_scenes:
        handoff_reasons.append(PROTECTED_PPT_REASON)
    if remaining_issue_ids:
        handoff_reasons.append(
            f"已完成 {rounds_run}/{eff_max_rounds} 轮自动修复，仍有 {len(remaining_issue_ids)} 项问题未消除，请人工复核"
        )
    elif not repaired_scenes and target_issues:
        handoff_reasons.append("当前模式下未能生成可应用的自动修复改动，请人工处理")

    handoff_to_human = bool(handoff_reasons or after_report.get("has_blocking_failure"))
    if handoff_to_human and not handoff_reasons:
        handoff_reasons.append("复验仍存在阻断项，请人工复核交付报告")
    handoff_reason = "；".join(handoff_reasons)

    ok = len(remaining_issue_ids) == 0 and len(skipped_protected_scenes) == 0 and not bool(
        after_report.get("has_blocking_failure")
    )

    summary = {
        "ok": ok,
        "project_slug": pdir.name,
        "rounds_run": rounds_run,
        "max_rounds": eff_max_rounds,
        "target_issues": target_issue_ids,
        "target_scenes": target_scene_ids,
        "repaired_scenes": repaired_scenes,
        "skipped_protected_scenes": skipped_protected_scenes,
        "preserved_scenes": preserved_scenes,
        "rerendered_scenes": rerendered_scenes,
        "resolved_issue_ids": resolved_issue_ids,
        "remaining_issue_ids": remaining_issue_ids,
        "before_status": before_status,
        "after_status": after_status,
        "before_artifact_sha256": before_artifact_sha256,
        "after_artifact_sha256": after_artifact_sha256,
        "rework_duration_s": rework_duration_s,
        "handoff_to_human": handoff_to_human,
        "handoff_reason": handoff_reason,
        "reverify_windows": reverify_windows,
        "after_report": after_report,
    }

    _append_repair_history(
        pdir,
        {
            "timestamp": _utc_now_iso(),
            **{k: v for k, v in summary.items() if k != "after_report"},
        },
    )
    return summary
