from __future__ import annotations

import re
from pathlib import Path
from typing import List

from factory.schema import VideoScript


def count_pronounceable_units(text: str) -> int:
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    en_words = len(re.findall(r"[A-Za-z0-9]+", text))
    return cjk + en_words * 2


def render_script_preview(script: VideoScript, out_path: Path) -> Path:
    out_path = Path(out_path)
    total_units = 0
    total_lines = 0
    rows: List[str] = []

    chars_per_sec = 4.2 * script.meta.tts.speed
    lead_sec = script.meta.pacing.scene_lead_in_ms / 1000.0
    inter_sec = script.meta.pacing.inter_line_ms / 1000.0
    tail_sec = script.meta.pacing.scene_tail_out_ms / 1000.0
    est_total_sec = 0.0

    for idx, scene in enumerate(script.scenes, start=1):
        scene_lines = [ln.effective_tts_text for b in scene.beats for ln in b.lines]
        scene_units = sum(count_pronounceable_units(t) for t in scene_lines)
        total_units += scene_units
        total_lines += len(scene_lines)
        est_scene_sec = (
            lead_sec
            + tail_sec
            + (scene_units / max(chars_per_sec, 1.0))
            + max(0, len(scene_lines) - 1) * inter_sec
        )
        est_total_sec += est_scene_sec

        visual_summary = (
            scene.title
            or scene.section_title
            or scene.quote
            or scene.media_path
            or (f"代码片段 ({scene.code_lang or 'code'})" if scene.code else "")
            or scene.slide_image
            or scene.template
        )
        if scene.template == "slide_deck":
            title_suffix = f" ({scene.title.strip()})" if scene.title and scene.title.strip() else ""
            visual_summary = f"原版 PPT 画布 `{scene.slide_image}`{title_suffix}"
        elif scene.items:
            visual_summary += " | 要点：" + " / ".join(it.title for it in scene.items[:4])

        rows.append(f"### 分镜 {idx:02d} (`{scene.id}` · 模板 `{scene.template}` · 预估 `{est_scene_sec:.1f}s`)")
        rows.append(f"- **画面内容**：{visual_summary}")
        rows.append("- **逐句口播与对应字幕**：")
        for b in scene.beats:
            note_parts: List[str] = []
            if b.spotlight is not None:
                note_parts.append(f"聚光灯框选 x={b.spotlight.x}%, y={b.spotlight.y}%")
            if b.reveal_index is not None:
                note_parts.append(f"弹出第 {b.reveal_index + 1} 项")
            if b.highlight_lines:
                hl_str = ", ".join(str(n) for n in b.highlight_lines)
                note_parts.append(f"高亮代码行 {hl_str}")
            beat_note = "".join(f" *({part})*" for part in note_parts)
            for l_i, ln in enumerate(b.lines):
                suffix = beat_note if l_i == 0 else ""
                rows.append(f"  1. {ln.text}{suffix}")
        rows.append("")

    mins = int(est_total_sec // 60)
    secs = int(round(est_total_sec % 60))
    if secs == 60:
        mins += 1
        secs = 0
    header = [
        f"# 分镜与台词审阅稿：{script.meta.title}",
        "",
        f"- **画幅 / 帧率 / 主题**：`{script.meta.aspect_ratio}` ({script.meta.dimensions[0]}×{script.meta.dimensions[1]}) · `{script.meta.fps} fps` · `{script.meta.theme}`",
        f"- **语音档位**：`{script.meta.tts.profile}` (语速 `{script.meta.tts.speed}x`)",
        f"- **分镜页数 / 字幕总句数**：**{len(script.scenes)} 页** / **{total_lines} 句**（约 {total_units} 发音字元）",
        f"- **预估总时长**：**约 {mins} 分 {secs:02d} 秒**（`{est_total_sec:.1f}s`）",
        "",
        "> 如需调整台词、增删分镜或添加局部聚光框，可直接编辑同目录下的 `script.yaml` 后执行 `build`。",
        "",
        "---",
        "",
    ]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(header + rows), encoding="utf-8")
    return out_path
