from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from factory.ai_polish import POLISH_STYLES, _call_llm_text, _extract_json_object
from factory.config import FactoryConfig
from factory.preview import render_script_preview
from factory.schema import Beat, Scene, SpokenLine, SpotlightRect, VideoScript, save_script

NARRATION_BATCH_SIZE = 6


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
        x = max(0.0, float(bbox["x"]) - pad)
        y = max(0.0, float(bbox["y"]) - pad)
        right = min(100.0, float(bbox["x"]) + float(bbox["w"]) + pad)
        bottom = min(100.0, float(bbox["y"]) + float(bbox["h"]) + pad)
        w = max(1.0, round(right - x, 1))
        h = max(1.0, round(bottom - y, 1))
        return SpotlightRect(x=round(x, 1), y=round(y, 1), w=min(100.0, w), h=min(100.0, h))
    except (KeyError, TypeError, ValueError):
        return None


def _build_ppt_narration_prompt(
    *,
    deck_title: str,
    batch_items: List[dict],
    style: str,
    auto_spotlight: bool,
) -> str:
    style_desc = POLISH_STYLES.get(style, POLISH_STYLES["lecture"])
    spot_rule = (
        "4. 每页拆分为 1~3 个讲解节拍（beats）：开场总述可设 `focus_element: null`，"
        "当讲到某个具体图表、表格、配图或要点区块时，请在 `focus_element` 填入该页 `elements` 中对应的真实 `id`（如 `el_02`），严禁编造不存在的 ID；"
        if auto_spotlight
        else "4. 每页拆分为 1~2 个讲解节拍（beats），`focus_element` 固定为 `null`；"
    )
    return (
        "你是经验丰富的中文课程讲师。现在你正在对着一套原版 PPT 课件录制课程讲解视频（PPT 画面保持不变，你只需输出自然流畅的课程口播讲稿）。\n"
        f"课程主题：{deck_title}\n"
        f"讲解口吻：{style_desc}\n"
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
                    el = el_map[focus_id]
                    # Skip spotlighting tiny/full-slide titles or boxes covering >85% of the slide
                    bbox = el.get("bbox") or {}
                    area_pct = float(bbox.get("w", 0)) * float(bbox.get("h", 0)) / 100.0
                    if el.get("kind") != "title" and 2.0 <= area_pct <= 82.0:
                        spotlight = _padded_spotlight(bbox)

            beat_id = str(b.get("id") or f"b{bi:02d}").strip() or f"b{bi:02d}"
            built_beats.append(Beat(id=beat_id, spotlight=spotlight, lines=cleaned_lines))

        if not built_beats:
            raise ValueError(f"AI 返回的分镜 '{sc.id}' 台词内容全部为空")
        result[sc.id] = built_beats
    return result


def generate_ppt_course_narration(
    script: VideoScript,
    project_dir: Path,
    *,
    config: FactoryConfig,
    style: str = "lecture",
    notes_policy: str = "preserve_notes",
    auto_spotlight: bool = True,
    scene_id: str = "",
) -> Tuple[VideoScript, Dict[str, int]]:
    """Pure-text LLM course narrator for Mode-A PPT decks with zero-error element spotlight mapping."""
    project_dir = Path(project_dir).resolve()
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
        return script, {
            "generated_scenes": 0,
            "preserved_notes_scenes": skipped_notes,
            "spotlights_added": 0,
        }

    element_maps: Dict[str, Dict[str, dict]] = {}
    prompt_items: List[Tuple[int, dict]] = []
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
    for start in range(0, len(prompt_items), NARRATION_BATCH_SIZE):
        chunk = prompt_items[start : start + NARRATION_BATCH_SIZE]
        chunk_scenes = [all_scenes[i] for i, _ in chunk]
        chunk_payload = [item for _, item in chunk]
        prompt = _build_ppt_narration_prompt(
            deck_title=script.meta.title,
            batch_items=chunk_payload,
            style=style,
            auto_spotlight=auto_spotlight,
        )
        raw_reply = _call_llm_text(prompt, config)
        parsed = _extract_json_object(raw_reply)
        replacements.update(_parse_narration_batch(chunk_scenes, element_maps, parsed, auto_spotlight))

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

    return updated, {
        "generated_scenes": len(replacements),
        "preserved_notes_scenes": skipped_notes,
        "spotlights_added": spotlights_added,
    }
