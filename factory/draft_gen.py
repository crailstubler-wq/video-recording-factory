from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

from factory.ingest import DOC_EXTS, IMG_EXTS, extract_text_from_file, ingest_project_inputs
from factory.ppt_ingest import split_into_spoken_sentences
from factory.preview import render_script_preview
from factory.schema import (
    AspectRatioType,
    Beat,
    BulletItem,
    Scene,
    ScriptMeta,
    SpokenLine,
    TTSOptions,
    ThemeType,
    VideoScript,
    save_script,
)

MAX_DRAFT_LINE_CHARS = 24
MAX_ITEMS_PER_SCENE = 4
MAX_CONTENT_SCENES = 12


@dataclass
class _DraftSection:
    title: str
    paragraphs: List[str] = field(default_factory=list)
    bullets: List[Tuple[str, str]] = field(default_factory=list)


def _strip_markdown(text: str) -> str:
    cleaned = re.sub(r"`([^`]+)`", r"\1", text)
    cleaned = re.sub(r"\*\*([^*]+)\*\*", r"\1", cleaned)
    cleaned = re.sub(r"__([^_]+)__", r"\1", cleaned)
    cleaned = re.sub(r"\*([^*]+)\*", r"\1", cleaned)
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _split_to_short_lines(text: str, max_chars: int = MAX_DRAFT_LINE_CHARS) -> List[str]:
    sentences = split_into_spoken_sentences(text)
    if not sentences:
        cleaned = _strip_markdown(text)
        sentences = [cleaned] if cleaned else []

    result: List[str] = []
    for sentence in sentences:
        s = _strip_markdown(sentence)
        if not s:
            continue
        while len(s) > max_chars:
            window = s[:max_chars]
            cuts = [m.end() for m in re.finditer(r"[，,；;、：:。！？!?\s]", window) if m.end() >= 8]
            cut = cuts[-1] if cuts else max_chars
            while cut < len(s) and s[cut] in "”’」』》）)\"'】]":
                cut += 1
            head = s[:cut].strip()
            if head:
                result.append(head)
            s = s[cut:].strip()
        if s:
            if result and not re.search(r"[\u4e00-\u9fff\u3400-\u4dbfA-Za-z0-9]", s):
                result[-1] = f"{result[-1]}{s}"
            else:
                result.append(s)
    return result


def _parse_bullet_line(line: str) -> Optional[Tuple[str, str]]:
    match = re.match(r"^(?:[-*+•]|(?:\d+[.、\)]))\s+(.+)$", line)
    if not match:
        return None
    body = _strip_markdown(match.group(1))
    if not body:
        return None
    sep = re.split(r"[：:]", body, maxsplit=1)
    if len(sep) == 2 and 1 <= len(sep[0].strip()) <= 20 and sep[1].strip():
        return sep[0].strip(), sep[1].strip()
    if len(body) <= 18:
        return body, ""
    cut = body[:16].rstrip("，,、 ")
    return cut, body


def _parse_document_sections(raw_text: str, fallback_title: str) -> Tuple[str, List[str], List[_DraftSection]]:
    doc_title = ""
    intro_paras: List[str] = []
    sections: List[_DraftSection] = []
    current: Optional[_DraftSection] = None

    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        heading_match = re.match(r"^(#{1,3})\s+(.+)$", line)
        if heading_match:
            level = len(heading_match.group(1))
            heading = _strip_markdown(heading_match.group(2))
            if not heading:
                continue
            if level == 1 and not doc_title and not sections:
                doc_title = heading
                continue
            current = _DraftSection(title=heading)
            sections.append(current)
            continue

        bullet = _parse_bullet_line(line)
        if bullet is not None:
            if current is None:
                current = _DraftSection(title=fallback_title)
                sections.append(current)
            current.bullets.append(bullet)
            continue

        plain = _strip_markdown(line)
        if not plain:
            continue
        if current is None:
            intro_paras.append(plain)
        else:
            current.paragraphs.append(plain)

    if not sections and intro_paras:
        first_chunk = intro_paras[0]
        rest = intro_paras[1:]
        if rest:
            sections.append(_DraftSection(title="核心内容拆解", paragraphs=rest))
        else:
            sections.append(_DraftSection(title=doc_title or fallback_title, paragraphs=[first_chunk]))
        intro_paras = [first_chunk]

    return doc_title or fallback_title, intro_paras, sections


def _section_to_items_and_beats(section: _DraftSection) -> Tuple[List[BulletItem], List[Beat]]:
    items: List[BulletItem] = []
    beats: List[Beat] = []

    if section.bullets:
        for idx, (title, detail) in enumerate(section.bullets[:MAX_ITEMS_PER_SCENE]):
            items.append(BulletItem(title=title, detail=detail, badge=f"{idx + 1:02d}"))
            spoken_src = f"{title}，{detail}" if detail else title
            lines = _split_to_short_lines(spoken_src) or [title]
            beats.append(
                Beat(
                    id=f"b{idx + 1:02d}",
                    reveal_index=idx,
                    lines=[SpokenLine(text=ln) for ln in lines[:3]],
                )
            )
    else:
        source_chunks = section.paragraphs[:MAX_ITEMS_PER_SCENE]
        if len(source_chunks) == 1:
            sentences = split_into_spoken_sentences(source_chunks[0])
            if len(sentences) > 1:
                source_chunks = sentences[:MAX_ITEMS_PER_SCENE]
        for idx, chunk in enumerate(source_chunks):
            short_title = chunk[:16].rstrip("，,。；;、 ") + ("…" if len(chunk) > 16 else "")
            items.append(
                BulletItem(
                    title=short_title,
                    detail=chunk if len(chunk) > 16 else "",
                    badge=f"{idx + 1:02d}",
                )
            )
            lines = _split_to_short_lines(chunk) or [chunk]
            beats.append(
                Beat(
                    id=f"b{idx + 1:02d}",
                    reveal_index=idx,
                    lines=[SpokenLine(text=ln) for ln in lines[:3]],
                )
            )

    if not items:
        items.append(BulletItem(title=section.title, detail="", badge="01"))
        beats.append(
            Beat(
                id="b01",
                reveal_index=0,
                lines=[SpokenLine(text=f"这一部分我们来了解{section.title}。")],
            )
        )
    return items, beats


def generate_draft_from_inputs(
    project_dir: Path,
    *,
    title: str = "",
    tts_profile: str = "draft",
    aspect_ratio: AspectRatioType = "16:9",
    theme: ThemeType = "tech-dark",
) -> VideoScript:
    """Free rule-based scaffolder: converts inputs/ docs & images into an editable VideoScript."""
    project_dir = Path(project_dir).resolve()
    inputs_dir = project_dir / "inputs"
    if not inputs_dir.exists():
        raise ValueError(f"未找到素材目录: {inputs_dir}")

    ingest_project_inputs(project_dir)

    doc_texts: List[Tuple[str, str]] = []
    image_rels: List[str] = []

    for item in sorted(inputs_dir.rglob("*")):
        if not item.is_file():
            continue
        if any(part.startswith(".") for part in item.relative_to(inputs_dir).parts):
            continue
        ext = item.suffix.lower()
        if ext in DOC_EXTS:
            try:
                text = extract_text_from_file(item)
            except Exception:
                continue
            if text.strip():
                doc_texts.append((item.stem, text))
        elif ext in IMG_EXTS:
            image_rels.append(item.relative_to(project_dir).as_posix())

    if not doc_texts:
        raise ValueError("inputs/ 目录下未找到可解析的文档素材（支持 .md / .txt / .pdf / .docx）")

    resolved_title = title.strip()
    intro_paras: List[str] = []
    all_sections: List[_DraftSection] = []

    for stem, text in doc_texts:
        parsed_title, parsed_intro, parsed_sections = _parse_document_sections(text, stem)
        if not resolved_title:
            resolved_title = parsed_title
        intro_paras.extend(parsed_intro)
        all_sections.extend(parsed_sections)

    resolved_title = resolved_title or project_dir.name
    subtitle = (intro_paras[0][:48] if intro_paras else "基于文档素材自动生成的分镜初稿").strip()
    hero_spoken_src = intro_paras[0] if intro_paras else f"大家好，今天我们来讲解{resolved_title}。"
    hero_lines = _split_to_short_lines(hero_spoken_src)[:3] or [f"大家好，今天我们来讲解{resolved_title}。"]

    scenes: List[Scene] = [
        Scene(
            id="s01",
            template="hero",
            tag="OVERVIEW",
            title=resolved_title,
            subtitle=subtitle,
            beats=[Beat(id="b01", lines=[SpokenLine(text=ln) for ln in hero_lines])],
        )
    ]

    used_images = 0
    content_sections = all_sections[:MAX_CONTENT_SCENES]
    for idx, section in enumerate(content_sections, start=2):
        items, beats = _section_to_items_and_beats(section)
        use_media = used_images < len(image_rels) and (idx == len(content_sections) + 1 or idx >= 3 or len(content_sections) == 1)
        if use_media:
            media_rel = image_rels[used_images]
            used_images += 1
            scenes.append(
                Scene(
                    id=f"s{idx:02d}",
                    template="split_media",
                    title=section.title,
                    media_path=media_rel,
                    media_caption=Path(media_rel).stem,
                    media_side="right",
                    items=items,
                    beats=beats,
                )
            )
        else:
            scenes.append(
                Scene(
                    id=f"s{idx:02d}",
                    template="bullets",
                    title=section.title,
                    items=items,
                    beats=beats,
                )
            )

    summary_items = [
        BulletItem(
            value=f"{i:02d}",
            title=sec.title[:18],
            detail=(sec.bullets[0][0] if sec.bullets else (sec.paragraphs[0][:28] if sec.paragraphs else "")),
        )
        for i, sec in enumerate(content_sections[:3], start=1)
    ]
    if not summary_items:
        summary_items = [BulletItem(value="01", title=resolved_title[:18], detail="核心要点回顾")]

    summary_id = f"s{len(scenes) + 1:02d}"
    summary_beats = [
        Beat(
            id="b01",
            reveal_index=len(summary_items) - 1,
            lines=[
                SpokenLine(text=f"以上就是关于{resolved_title}的核心内容总结。"),
                SpokenLine(text="感谢观看，希望对你的实践有所帮助。"),
            ],
        )
    ]
    scenes.append(
        Scene(
            id=summary_id,
            template="summary",
            tag="SUMMARY",
            title="核心要点总结",
            items=summary_items,
            beats=summary_beats,
        )
    )

    script = VideoScript(
        meta=ScriptMeta(
            title=resolved_title,
            subtitle=subtitle,
            aspect_ratio=aspect_ratio,
            theme=theme,
            tts=TTSOptions(profile=tts_profile),
        ),
        scenes=scenes,
    )
    save_script(script, project_dir / "script.yaml")
    render_script_preview(script, project_dir / "script_preview.md")
    return script
