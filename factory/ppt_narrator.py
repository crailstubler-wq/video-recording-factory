from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from factory.ai_polish import POLISH_STYLES, _call_llm_text, _extract_json_object
from factory.config import FactoryConfig
from factory.preview import render_script_preview
from factory.project_manifest import clear_narration_lock, record_narration_lock, record_skill_execution
from factory.schema import Beat, Scene, SpokenLine, SpotlightRect, VideoScript, save_script
from factory.skill_registry import build_skill_runtime_context

NARRATION_BATCH_SIZE = 6
VALID_NOTES_POLICIES = ("preserve_notes", "rewrite_all", "highlight_only")


def load_ppt_structure(project_dir: Path) -> Optional[dict]:
    path = Path(project_dir) / "work" / "ppt_structure.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _padded_spotlight(bbox: dict, pad: float = 1.5) -> Optional[SpotlightRect]:
    try:
        bx = float(bbox["x"])
        by = float(bbox["y"])
        bw = float(bbox["w"])
        bh = float(bbox["h"])
        if bw <= 0.0 or bh <= 0.0:
            return None
        x = max(0.0, bx - pad)
        y = max(0.0, by - pad)
        right = min(100.0, bx + bw + pad)
        bottom = min(100.0, by + bh + pad)
        w = max(1.0, round(right - x, 1))
        h = max(1.0, round(bottom - y, 1))
        return SpotlightRect(x=round(x, 1), y=round(y, 1), w=min(100.0, w), h=min(100.0, h))
    except (KeyError, TypeError, ValueError):
        return None


def _spotlight_from_element(
    el: dict,
    *,
    min_area_pct: float = 2.0,
    max_area_pct: float = 82.0,
    skip_title: bool = True,
) -> Optional[SpotlightRect]:
    if skip_title and el.get("kind") == "title":
        return None
    bbox = el.get("bbox")
    if not isinstance(bbox, dict):
        return None
    try:
        w = float(bbox.get("w", 0))
        h = float(bbox.get("h", 0))
    except (TypeError, ValueError):
        return None
    if w <= 0.0 or h <= 0.0:
        return None
    area_pct = (w * h) / 100.0
    if not (min_area_pct <= area_pct <= max_area_pct):
        return None
    return _padded_spotlight(bbox)


def _build_ppt_narration_prompt(
    *,
    deck_title: str,
    batch_items: List[dict],
    style: str,
    auto_spotlight: bool,
    skill_context: Optional[Dict[str, Any]] = None,
) -> str:
    style_desc = POLISH_STYLES.get(style, POLISH_STYLES["lecture"])
    spot_rule = (
        "4. 每页拆分为 1~3 个讲解节拍（beats）：开场总述可设 `focus_element: null`，"
        "当讲到某个具体图表、表格、配图或要点区块时，请在 `focus_element` 填入该页 `elements` 中对应的真实 `id`（如 `el_02`），严禁编造不存在的 ID；"
        if auto_spotlight
        else "4. 每页拆分为 1~2 个讲解节拍（beats），`focus_element` 固定为 `null`；"
    )
    skill_block = f"\n{skill_context['prompt_block']}\n" if skill_context and skill_context.get("prompt_block") else ""
    return (
        "你是经验丰富的中文课程讲师。现在你正在对着一套原版 PPT 课件录制课程讲解视频（PPT 画面保持不变，你只需输出自然流畅的课程口播讲稿）。\n"
        f"课程主题：{deck_title}\n"
        f"讲解口吻：{style_desc}\n"
        f"{skill_block}"
        "严格要求：\n"
        "1. 像真人老师讲课一样有逻辑、有过渡、通俗易懂，绝不能干巴巴地照念标题和要点列表；\n"
        "2. 紧扣每页 `elements` 里的文字、表格和图表真实数值进行解读，绝不编造未出现的数据；若某页带 `existing_notes`，可保留其核心观点并润色为自然口语；\n"
        "3. 每条口播短句控制在 10~24 个汉字以内，适合底部同步字幕单行清晰显示；\n"
        f"{spot_rule}\n"
        "5. 只输出严格合法的 JSON，不要输出任何额外说明，格式为：\n"
        '{"scenes": [{"id": "s01", "beats": [{"id": "b01", "focus_element": null, "lines": ["第一句讲解。", "第二句讲解。"]}, {"id": "b02", "focus_element": "el_02", "lines": ["请看右侧这组数据。"]}]}]}\n\n'
        "待生成讲稿的幻灯片结构数据：\n"
        + json.dumps({"slides": batch_items}, ensure_ascii=False, indent=2)
    )


def _build_ppt_highlight_prompt(
    *,
    deck_title: str,
    batch_items: List[dict],
    skill_context: Optional[Dict[str, Any]] = None,
) -> str:
    skill_block = f"\n{skill_context['prompt_block']}\n" if skill_context and skill_context.get("prompt_block") else ""
    return (
        "你是 PPT 课程视觉标注助手。当前课程讲稿已严格锁定，你绝对不能改写、增删或输出任何台词，只负责为已有节拍（beat）匹配同页的重点视觉元素。\n"
        f"课程主题：{deck_title}\n"
        f"{skill_block}"
        "严格要求：\n"
        "1. 严禁修改、增删或输出任何台词文本，严禁增删或重命名任何 beat_id；\n"
        "2. 对每页的每个已有 beat，从该页 `elements` 列表中选择最匹配当前口播重点的一个真实 `id` 填入 `focus_element`；\n"
        "3. 只能使用该页 `elements` 中真实存在的 `id`（优先选择图表、表格、配图或正文要点块，不要选页面主标题或整页背景），严禁跨页引用或编造不存在的 ID 与坐标；\n"
        "4. 若某段口播属于开场总述、过渡总结，或该页没有明确匹配的元素，请将 `focus_element` 设为 `null`；\n"
        "5. 只输出严格合法的 JSON，不要输出任何额外说明，格式必须为：\n"
        '{"scenes": [{"id": "s01", "highlights": [{"beat_id": "b01", "focus_element": "el_02"}]}]}\n\n'
        "待匹配重点元素的幻灯片已有节拍与元素列表：\n"
        + json.dumps({"slides": batch_items}, ensure_ascii=False, indent=2)
    )


def _parse_narration_batch(
    target_scenes: List[Scene],
    element_maps: Dict[str, Dict[str, dict]],
    parsed: dict,
    auto_spotlight: bool,
) -> Dict[str, List[Beat]]:
    raw_scenes = parsed.get("scenes")
    if not isinstance(raw_scenes, list):
        raise ValueError("AI 返回的课程讲稿缺少 scenes 列表")

    by_id: Dict[str, dict] = {}
    for item in raw_scenes:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            by_id[item["id"]] = item

    result: Dict[str, List[Beat]] = {}
    for sc in target_scenes:
        entry = by_id.get(sc.id)
        if entry is None:
            raise ValueError(f"AI 返回的课程讲稿遗漏了分镜 '{sc.id}'")
        raw_beats = entry.get("beats")
        if not isinstance(raw_beats, list) or not raw_beats:
            raise ValueError(f"AI 返回的分镜 '{sc.id}' 缺少有效的 beats 列表")

        el_map = element_maps.get(sc.id, {})
        built_beats: List[Beat] = []
        for bi, b in enumerate(raw_beats, start=1):
            if not isinstance(b, dict):
                continue
            raw_lines = b.get("lines") or []
            cleaned_lines: List[SpokenLine] = []
            for ln in raw_lines:
                txt = str(ln.get("text") if isinstance(ln, dict) else ln).strip()
                if txt:
                    cleaned_lines.append(SpokenLine(text=txt))
            if not cleaned_lines:
                continue

            spotlight = None
            if auto_spotlight:
                focus_id = b.get("focus_element")
                if isinstance(focus_id, str) and focus_id in el_map:
                    spotlight = _spotlight_from_element(
                        el_map[focus_id],
                        min_area_pct=2.0,
                        max_area_pct=82.0,
                        skip_title=True,
                    )

            beat_id = str(b.get("id") or f"b{bi:02d}").strip() or f"b{bi:02d}"
            built_beats.append(Beat(id=beat_id, spotlight=spotlight, lines=cleaned_lines))

        if not built_beats:
            raise ValueError(f"AI 返回的分镜 '{sc.id}' 台词内容全部为空")
        result[sc.id] = built_beats
    return result


def _parse_highlight_batch(
    target_scenes: List[Scene],
    element_maps: Dict[str, Dict[str, dict]],
    parsed: dict,
) -> Dict[str, Dict[str, Optional[SpotlightRect]]]:
    raw_scenes = parsed.get("scenes")
    if not isinstance(raw_scenes, list):
        raise ValueError("AI 返回的重点标注缺少 scenes 列表")

    by_id: Dict[str, dict] = {}
    for item in raw_scenes:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            by_id[item["id"]] = item

    result: Dict[str, Dict[str, Optional[SpotlightRect]]] = {}
    for sc in target_scenes:
        valid_beat_ids = {b.id for b in sc.beats}
        beat_spots: Dict[str, Optional[SpotlightRect]] = {b.id: None for b in sc.beats}
        el_map = element_maps.get(sc.id, {})

        entry = by_id.get(sc.id)
        raw_highlights = entry.get("highlights") if isinstance(entry, dict) else None
        if isinstance(raw_highlights, list):
            for h in raw_highlights:
                if not isinstance(h, dict):
                    continue
                beat_id = h.get("beat_id")
                if not isinstance(beat_id, str) or beat_id not in valid_beat_ids:
                    continue
                focus_id = h.get("focus_element")
                if isinstance(focus_id, str) and focus_id in el_map:
                    beat_spots[beat_id] = _spotlight_from_element(
                        el_map[focus_id],
                        min_area_pct=0.5,
                        max_area_pct=85.0,
                        skip_title=True,
                    )
                else:
                    beat_spots[beat_id] = None

        result[sc.id] = beat_spots
    return result


def _verify_locked_narration(before: VideoScript, after: VideoScript) -> None:
    """Hard gate ensuring highlight_only never modifies slide order, beats, or any spoken line."""
    if len(before.scenes) != len(after.scenes):
        raise RuntimeError("highlight_only 锁稿校验失败：分镜数量发生变化")
    for sb, sa in zip(before.scenes, after.scenes):
        if sb.id != sa.id or sb.template != sa.template:
            raise RuntimeError(f"highlight_only 锁稿校验失败：分镜顺序或模板被改动 ({sb.id} vs {sa.id})")
        if sb.slide_image != sa.slide_image or sb.slide_video != sa.slide_video:
            raise RuntimeError(f"highlight_only 锁稿校验失败：分镜 '{sb.id}' 原画素材路径被改动")
        if len(sb.beats) != len(sa.beats):
            raise RuntimeError(f"highlight_only 锁稿校验失败：分镜 '{sb.id}' 节拍数量发生变化")
        for bb, ba in zip(sb.beats, sa.beats):
            if bb.id != ba.id:
                raise RuntimeError(f"highlight_only 锁稿校验失败：分镜 '{sb.id}' 节拍 ID 被改动 ({bb.id} vs {ba.id})")
            if len(bb.lines) != len(ba.lines):
                raise RuntimeError(f"highlight_only 锁稿校验失败：分镜 '{sb.id}' 节拍 '{bb.id}' 台词行数发生变化")
            for lb, la in zip(bb.lines, ba.lines):
                if lb.text != la.text or lb.tts_text != la.tts_text:
                    raise RuntimeError(
                        f"highlight_only 锁稿校验失败：分镜 '{sb.id}' 节拍 '{bb.id}' 台词原文或读音被改动"
                    )


def generate_ppt_course_narration(
    script: VideoScript,
    project_dir: Path,
    *,
    config: FactoryConfig,
    style: str = "lecture",
    notes_policy: str = "preserve_notes",
    auto_spotlight: bool = True,
    scene_id: str = "",
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    skill_context: Optional[Dict[str, Any]] = None,
) -> Tuple[VideoScript, Dict[str, Any]]:
    """Pure-text LLM course narrator for Mode-A PPT decks with zero-error element spotlight mapping."""
    if notes_policy not in VALID_NOTES_POLICIES:
        raise ValueError(f"不支持的 notes_policy: {notes_policy}，仅支持 {', '.join(VALID_NOTES_POLICIES)}")

    project_dir = Path(project_dir).resolve()
    eff_skill_ctx = (
        skill_context
        if skill_context is not None
        else build_skill_runtime_context(project_dir, root_dir=config.root_dir)
    )
    structure = load_ppt_structure(project_dir) or {}
    slide_meta_by_id: Dict[str, dict] = {
        s["scene_id"]: s for s in (structure.get("slides") or []) if isinstance(s, dict) and s.get("scene_id")
    }

    all_scenes = script.scenes
    target_indices: List[int] = []
    skipped_notes = 0

    for idx, sc in enumerate(all_scenes):
        if scene_id:
            if sc.id == scene_id:
                target_indices.append(idx)
            continue
        if sc.template != "slide_deck":
            continue
        meta = slide_meta_by_id.get(sc.id, {})
        if notes_policy == "preserve_notes" and meta.get("has_notes"):
            skipped_notes += 1
            continue
        target_indices.append(idx)

    if scene_id and not target_indices:
        raise ValueError(f"未找到分镜 ID: {scene_id}")

    if not target_indices:
        if notes_policy == "highlight_only":
            return script, {
                "generated_scenes": 0,
                "highlighted_scenes": 0,
                "preserved_notes_scenes": 0,
                "spotlights_added": 0,
                "locked_lines_verified": True,
            }
        return script, {
            "generated_scenes": 0,
            "preserved_notes_scenes": skipped_notes,
            "spotlights_added": 0,
        }

    element_maps: Dict[str, Dict[str, dict]] = {}
    prompt_items: List[Tuple[int, dict]] = []

    if notes_policy == "highlight_only":
        for idx in target_indices:
            sc = all_scenes[idx]
            meta = slide_meta_by_id.get(sc.id, {})
            elements = meta.get("elements") or []
            element_maps[sc.id] = {e["id"]: e for e in elements if isinstance(e, dict) and e.get("id")}
            prompt_items.append(
                (
                    idx,
                    {
                        "id": sc.id,
                        "slide_index": idx + 1,
                        "title": sc.title,
                        "beats": [
                            {"id": b.id, "lines": [ln.text for ln in b.lines]}
                            for b in sc.beats
                        ],
                        "elements": [
                            {
                                "id": e["id"],
                                "kind": e.get("kind", ""),
                                "text": e.get("text", ""),
                                "bbox": e.get("bbox") or {},
                            }
                            for e in elements
                            if isinstance(e, dict) and e.get("id")
                        ],
                    },
                )
            )

        highlight_maps: Dict[str, Dict[str, Optional[SpotlightRect]]] = {}
        total_targets = len(prompt_items)
        total_batches = (total_targets + NARRATION_BATCH_SIZE - 1) // NARRATION_BATCH_SIZE
        for batch_idx, start in enumerate(range(0, total_targets, NARRATION_BATCH_SIZE), start=1):
            chunk = prompt_items[start : start + NARRATION_BATCH_SIZE]
            chunk_scenes = [all_scenes[i] for i, _ in chunk]
            chunk_payload = [item for _, item in chunk]
            prompt = _build_ppt_highlight_prompt(
                deck_title=script.meta.title,
                batch_items=chunk_payload,
                skill_context=eff_skill_ctx,
            )
            raw_reply = _call_llm_text(prompt, config)
            parsed = _extract_json_object(raw_reply)
            highlight_maps.update(_parse_highlight_batch(chunk_scenes, element_maps, parsed))
            if on_progress is not None:
                done = start + len(chunk)
                on_progress(
                    done,
                    total_targets,
                    f"重点标注进度 {done}/{total_targets} 页（批次 {batch_idx}/{total_batches}）",
                )

        cloned = script.model_copy(deep=True)
        spotlights_added = 0
        highlighted_scenes = 0
        for sc in cloned.scenes:
            if sc.id in highlight_maps:
                beat_map = highlight_maps[sc.id]
                scene_spots = 0
                for beat in sc.beats:
                    beat.spotlight = beat_map.get(beat.id)
                    if beat.spotlight is not None:
                        scene_spots += 1
                spotlights_added += scene_spots
                if scene_spots > 0:
                    highlighted_scenes += 1

        updated = VideoScript.model_validate(cloned.model_dump())
        _verify_locked_narration(script, updated)
        save_script(script, project_dir / "work" / "script_backup.yaml")
        save_script(updated, project_dir / "script.yaml")
        render_script_preview(updated, project_dir / "script_preview.md")
        record_narration_lock(project_dir, updated, reason="highlight_only", skills_root=config.root_dir)
        if eff_skill_ctx is not None:
            record_skill_execution(
                project_dir,
                action="ppt_highlight_only",
                skill_id=eff_skill_ctx["skill_id"],
                skill_version=eff_skill_ctx["version"],
                skills_root=config.root_dir,
                detail={"highlighted_scenes": highlighted_scenes, "spotlights_added": spotlights_added},
            )

        return updated, {
            "generated_scenes": 0,
            "highlighted_scenes": highlighted_scenes,
            "preserved_notes_scenes": len(target_indices),
            "spotlights_added": spotlights_added,
            "locked_lines_verified": True,
            "skill_applied": eff_skill_ctx["skill_id"] if eff_skill_ctx else "",
        }

    for idx in target_indices:
        sc = all_scenes[idx]
        meta = slide_meta_by_id.get(sc.id, {})
        elements = meta.get("elements") or []
        element_maps[sc.id] = {e["id"]: e for e in elements if isinstance(e, dict) and e.get("id")}
        prev_title = all_scenes[idx - 1].title if idx > 0 else ""
        next_title = all_scenes[idx + 1].title if idx + 1 < len(all_scenes) else ""
        prompt_items.append(
            (
                idx,
                {
                    "id": sc.id,
                    "slide_index": idx + 1,
                    "title": sc.title,
                    "prev_slide_title": prev_title,
                    "next_slide_title": next_title,
                    "existing_notes": meta.get("notes", ""),
                    "current_lines": [ln.text for b in sc.beats for ln in b.lines],
                    "elements": [
                        {"id": e["id"], "kind": e["kind"], "text": e["text"]}
                        for e in elements
                        if isinstance(e, dict) and e.get("id")
                    ],
                },
            )
        )

    replacements: Dict[str, List[Beat]] = {}
    total_targets = len(prompt_items)
    total_batches = (total_targets + NARRATION_BATCH_SIZE - 1) // NARRATION_BATCH_SIZE
    for batch_idx, start in enumerate(range(0, total_targets, NARRATION_BATCH_SIZE), start=1):
        chunk = prompt_items[start : start + NARRATION_BATCH_SIZE]
        chunk_scenes = [all_scenes[i] for i, _ in chunk]
        chunk_payload = [item for _, item in chunk]
        prompt = _build_ppt_narration_prompt(
            deck_title=script.meta.title,
            batch_items=chunk_payload,
            style=style,
            auto_spotlight=auto_spotlight,
            skill_context=eff_skill_ctx,
        )
        raw_reply = _call_llm_text(prompt, config)
        parsed = _extract_json_object(raw_reply)
        replacements.update(_parse_narration_batch(chunk_scenes, element_maps, parsed, auto_spotlight))
        if on_progress is not None:
            done = start + len(chunk)
            on_progress(
                done,
                total_targets,
                f"课程讲稿生成进度 {done}/{total_targets} 页（批次 {batch_idx}/{total_batches}）",
            )

    cloned = script.model_copy(deep=True)
    spotlights_added = 0
    for sc in cloned.scenes:
        if sc.id in replacements:
            sc.beats = replacements[sc.id]
            spotlights_added += sum(1 for b in sc.beats if b.spotlight is not None)

    updated = VideoScript.model_validate(cloned.model_dump())
    save_script(script, project_dir / "work" / "script_backup.yaml")
    save_script(updated, project_dir / "script.yaml")
    render_script_preview(updated, project_dir / "script_preview.md")
    clear_narration_lock(project_dir)
    if eff_skill_ctx is not None:
        record_skill_execution(
            project_dir,
            action=f"ppt_narrate:{notes_policy}",
            skill_id=eff_skill_ctx["skill_id"],
            skill_version=eff_skill_ctx["version"],
            skills_root=config.root_dir,
            detail={"generated_scenes": len(replacements), "spotlights_added": spotlights_added},
        )

    return updated, {
        "generated_scenes": len(replacements),
        "preserved_notes_scenes": skipped_notes,
        "spotlights_added": spotlights_added,
        "skill_applied": eff_skill_ctx["skill_id"] if eff_skill_ctx else "",
    }
