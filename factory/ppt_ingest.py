from __future__ import annotations

import base64
import html
import io
import re
import shutil
import subprocess
import tempfile
import warnings
from pathlib import Path
from typing import Iterable, List, Tuple

import fitz
from PIL import Image
from playwright.sync_api import sync_playwright
from pptx import Presentation
from pptx.enum.dml import MSO_FILL
from pptx.enum.shapes import MSO_SHAPE_TYPE

from factory.schema import Beat, Scene, ScriptMeta, SpokenLine, TTSOptions, VideoScript, save_script

CHROME_MAC_PATH = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
SENTENCE_END_CHARS = "。！？!?；;"
SAFE_IMAGE_MIME_RE = re.compile(r"^image/[A-Za-z0-9.+-]+$")
WEB_SAFE_IMAGE_MIMES = {
    "image/png",
    "image/jpeg",
    "image/jpg",
    "image/webp",
    "image/gif",
    "image/svg+xml",
}


def split_into_spoken_sentences(text: str) -> List[str]:
    if not text or not text.strip():
        return []
    result: List[str] = []
    for raw_line in re.split(r"(?:[\r\n\x0b]|_x000[Bb]_)+", text):
        cleaned = re.sub(r"\s+", " ", raw_line).strip()
        if not cleaned:
            continue
        parts = re.split(r"(?<=[。！？!?；;])(?![。！？!?；;])\s*", cleaned)
        for part in parts:
            stripped = part.strip()
            if not stripped:
                continue
            if not re.sub(r"[。！？!?；;\s]+", "", stripped):
                continue
            result.append(stripped)
    return result


def _clean_old_slides(out_dir: Path) -> None:
    if out_dir.exists():
        for old_png in out_dir.glob("slide_*.png"):
            if old_png.is_file():
                old_png.unlink()


def _pdf_page_count(pdf_path: Path) -> int:
    doc = fitz.open(pdf_path)
    try:
        if doc.needs_pass:
            return 0
        return len(doc)
    finally:
        doc.close()


def _render_pdf_pages_to_png(pdf_path: Path, out_dir: Path, target_size: Tuple[int, int] = (1920, 1080)) -> List[Path]:
    doc = fitz.open(pdf_path)
    paths: List[Path] = []
    tw, th = target_size
    try:
        if doc.needs_pass:
            raise ValueError(f"PDF 课件受密码保护，无法渲染: {pdf_path}")
        if len(doc) == 0:
            raise ValueError(f"PDF 课件没有任何页面: {pdf_path}")

        out_dir.mkdir(parents=True, exist_ok=True)
        _clean_old_slides(out_dir)

        for idx, page in enumerate(doc, start=1):
            rect = page.rect
            raw_zoom = min(tw / max(rect.width, 1.0), th / max(rect.height, 1.0)) * 1.5
            zoom = max(0.5, min(raw_zoom, 4.0))
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
            img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            canvas = Image.new("RGB", target_size, (15, 23, 42))
            img.thumbnail(target_size, Image.Resampling.LANCZOS)
            ox = (tw - img.width) // 2
            oy = (th - img.height) // 2
            canvas.paste(img, (ox, oy))
            out_p = out_dir / f"slide_{idx:03d}.png"
            canvas.save(out_p, format="PNG")
            paths.append(out_p)
    finally:
        doc.close()
    return paths


def _shape_color_hex(font_obj, default: str = "#1e293b") -> str:
    try:
        if font_obj and font_obj.color and font_obj.color.rgb:
            return f"#{font_obj.color.rgb}"
    except Exception:
        pass
    return default


def _shape_fill_css(shape) -> str:
    try:
        fill = shape.fill
        if fill and fill.type == MSO_FILL.SOLID and fill.fore_color and fill.fore_color.rgb:
            return f"background:#{fill.fore_color.rgb};"
    except Exception:
        pass
    return ""


def _iter_leaf_shapes(shapes) -> Iterable:
    for shp in shapes:
        if shp.shape_type == MSO_SHAPE_TYPE.GROUP and hasattr(shp, "shapes"):
            yield from _iter_leaf_shapes(shp.shapes)
        else:
            yield shp


def _group_child_transform(
    group_shape,
    parent_transform: Tuple[float, float, float, float, float, float],
) -> Tuple[float, float, float, float, float, float]:
    """Compose affine transform (ch_ox, ch_oy, sx, sy, dst_ox, dst_oy) from child EMUs to slide EMUs."""
    p_ch_ox, p_ch_oy, p_sx, p_sy, p_dst_ox, p_dst_oy = parent_transform
    try:
        xfrm = group_shape._element.grpSpPr.xfrm
        if xfrm is not None and xfrm.off is not None and xfrm.ext is not None and xfrm.chOff is not None and xfrm.chExt is not None:
            gx = float(xfrm.off.x)
            gy = float(xfrm.off.y)
            gw = float(xfrm.ext.cx)
            gh = float(xfrm.ext.cy)
            cx = float(xfrm.chOff.x)
            cy = float(xfrm.chOff.y)
            cw = float(xfrm.chExt.cx)
            ch = float(xfrm.chExt.cy)
            local_sx = (gw / cw) if cw > 0 else 1.0
            local_sy = (gh / ch) if ch > 0 else 1.0
            dst_ox = p_dst_ox + (gx - p_ch_ox) * p_sx
            dst_oy = p_dst_oy + (gy - p_ch_oy) * p_sy
            return (cx, cy, p_sx * local_sx, p_sy * local_sy, dst_ox, dst_oy)
    except Exception:
        pass
    return parent_transform


def _escape_with_line_breaks(raw_text: str) -> str:
    parts = re.split(r"\r\n|\r|\n|\x0b|_x000[Bb]_", raw_text)
    return "<br/>".join(html.escape(part) for part in parts)


def _normalize_image_blob_and_mime(blob: bytes, raw_content_type: str) -> Tuple[bytes, str]:
    mime = (raw_content_type or "").strip().lower()
    if mime not in WEB_SAFE_IMAGE_MIMES:
        try:
            with Image.open(io.BytesIO(blob)) as pil_im:
                conv_buf = io.BytesIO()
                save_im = pil_im if pil_im.mode in ("RGB", "RGBA", "L", "LA") else pil_im.convert("RGBA")
                save_im.save(conv_buf, format="PNG")
                return conv_buf.getvalue(), "image/png"
        except Exception:
            pass
    if not SAFE_IMAGE_MIME_RE.match(mime):
        mime = "image/png"
    return blob, mime


def _render_single_shape_html(
    shape,
    sw: float,
    sh: float,
    title_shape,
    transform: Tuple[float, float, float, float, float, float] = (0.0, 0.0, 1.0, 1.0, 0.0, 0.0),
) -> str:
    # Recursively expand group shapes if encountered
    if shape.shape_type == MSO_SHAPE_TYPE.GROUP and hasattr(shape, "shapes"):
        child_tf = _group_child_transform(shape, transform)
        return "".join(_render_single_shape_html(sub, sw, sh, title_shape, child_tf) for sub in shape.shapes)

    ch_ox, ch_oy, sx, sy, dst_ox, dst_oy = transform
    raw_left = dst_ox + (float(shape.left or 0) - ch_ox) * sx
    raw_top = dst_oy + (float(shape.top or 0) - ch_oy) * sy
    raw_width = float(shape.width or 0) * sx
    raw_height = float(shape.height or 0) * sy

    left_pct = (raw_left / sw) * 100.0
    top_pct = (raw_top / sh) * 100.0
    width_pct = (raw_width / sw) * 100.0
    height_pct = (raw_height / sh) * 100.0
    fill_css = _shape_fill_css(shape)
    box_style = (
        f"position:absolute;left:{left_pct:.3f}%;top:{top_pct:.3f}%;"
        f"width:{width_pct:.3f}%;height:{height_pct:.3f}%;box-sizing:border-box;{fill_css}"
    )

    if shape.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(shape, "image"):
        try:
            raw_blob = shape.image.blob
            blob, mime = _normalize_image_blob_and_mime(raw_blob, shape.image.content_type or "")
            b64 = base64.b64encode(blob).decode("ascii")
            return (
                f'<div style="{box_style}display:flex;align-items:center;justify-content:center;">'
                f'<img alt="" onerror="this.style.display=\'none\'" src="data:{mime};base64,{b64}" '
                f'style="max-width:100%;max-height:100%;object-fit:contain;" />'
                f"</div>"
            )
        except Exception:
            if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                return ""

    if getattr(shape, "has_table", False):
        rows_html: List[str] = []
        for r_idx, row in enumerate(shape.table.rows):
            tag = "th" if r_idx == 0 else "td"
            cell_parts: List[str] = []
            for c in row.cells:
                if getattr(c, "is_spanned", False):
                    continue
                span_attrs = ""
                if getattr(c, "span_width", 1) > 1:
                    span_attrs += f' colspan="{int(c.span_width)}"'
                if getattr(c, "span_height", 1) > 1:
                    span_attrs += f' rowspan="{int(c.span_height)}"'
                cell_parts.append(
                    f'<{tag}{span_attrs} style="border:1px solid #cbd5e1;padding:10px 14px;font-size:22px;">'
                    f"{_escape_with_line_breaks(c.text.strip())}</{tag}>"
                )
            rows_html.append(f"<tr>{''.join(cell_parts)}</tr>")
        return (
            f'<div style="{box_style}overflow:hidden;">'
            f'<table style="width:100%;border-collapse:collapse;background:#f8fafc;color:#0f172a;">'
            f"{''.join(rows_html)}</table></div>"
        )

    if getattr(shape, "has_text_frame", False):
        is_title = title_shape is not None and shape == title_shape
        paras_html: List[str] = []
        non_empty_paras = [p for p in shape.text_frame.paragraphs if p.text and p.text.strip()]
        for p in non_empty_paras:
            default_pt = 44 if is_title else 26
            para_pt = default_pt
            para_color = "#0f172a" if is_title else "#334155"
            para_bold = is_title
            if p.font and p.font.size:
                para_pt = max(14, int(p.font.size.pt * 1.33))
            if p.font and p.font.bold is not None:
                para_bold = bool(p.font.bold)
            para_color = _shape_color_hex(p.font, para_color)

            def _format_run_span(run_obj) -> str:
                if not run_obj.text:
                    return ""
                run_pt = para_pt
                if run_obj.font and run_obj.font.size:
                    run_pt = max(14, int(run_obj.font.size.pt * 1.33))
                run_color = _shape_color_hex(run_obj.font, para_color)
                if run_obj.font and run_obj.font.bold is not None:
                    run_bold = bool(run_obj.font.bold)
                else:
                    run_bold = para_bold
                run_weight = 700 if run_bold else 400
                return (
                    f'<span style="font-size:{run_pt}px;font-weight:{run_weight};color:{run_color};">'
                    f"{_escape_with_line_breaks(run_obj.text)}</span>"
                )

            spans_html: List[str] = []
            if hasattr(p, "_p"):
                runs_by_elem = {getattr(r, "_r", None): r for r in p.runs}
                for child in p._p:
                    local_tag = child.tag.split("}")[-1] if "}" in child.tag else child.tag
                    if local_tag == "r" and child in runs_by_elem:
                        span_str = _format_run_span(runs_by_elem[child])
                        if span_str:
                            spans_html.append(span_str)
                    elif local_tag == "br":
                        spans_html.append("<br/>")
                    elif local_tag == "fld":
                        fld_txt = "".join(child.itertext())
                        if fld_txt:
                            para_weight = 700 if para_bold else 400
                            spans_html.append(
                                f'<span style="font-size:{para_pt}px;font-weight:{para_weight};color:{para_color};">'
                                f"{_escape_with_line_breaks(fld_txt)}</span>"
                            )
            else:
                for run in p.runs:
                    span_str = _format_run_span(run)
                    if span_str:
                        spans_html.append(span_str)

            if not any(s != "<br/>" for s in spans_html):
                para_weight = 700 if para_bold else 400
                spans_html = [
                    f'<span style="font-size:{para_pt}px;font-weight:{para_weight};color:{para_color};">'
                    f"{_escape_with_line_breaks(p.text.strip())}</span>"
                ]

            indent = int(p.level or 0) * 28
            bullet = "• " if (not is_title and len(non_empty_paras) > 1) else ""
            para_weight = 700 if para_bold else 400
            paras_html.append(
                f'<div style="font-size:{para_pt}px;font-weight:{para_weight};color:{para_color};'
                f'margin-left:{indent}px;margin-bottom:12px;line-height:1.4;">'
                f"{bullet}{''.join(spans_html)}</div>"
            )
        if paras_html:
            return f'<div style="{box_style}padding:8px 12px;">{"".join(paras_html)}</div>'

    if fill_css:
        return f'<div style="{box_style}"></div>'

    return ""


def _slide_to_html(prs: Presentation, slide, target_size: Tuple[int, int] = (1920, 1080)) -> str:
    sw = float(prs.slide_width or 12192000)
    sh = float(prs.slide_height or 6858000)
    tw, th = target_size

    scale = min(tw / max(sw, 1.0), th / max(sh, 1.0))
    stage_w = max(1, int(round(sw * scale)))
    stage_h = max(1, int(round(sh * scale)))
    stage_left = (tw - stage_w) // 2
    stage_top = (th - stage_h) // 2

    slide_bg_css = "background: #ffffff;"
    try:
        fill = slide.background.fill
        if fill.type == MSO_FILL.SOLID and fill.fore_color and fill.fore_color.rgb:
            slide_bg_css = f"background: #{fill.fore_color.rgb};"
    except Exception:
        pass

    title_shape = slide.shapes.title
    elements = [_render_single_shape_html(shape, sw, sh, title_shape) for shape in slide.shapes]

    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8">
<style>
  html, body {{
    margin: 0; padding: 0; width: {tw}px; height: {th}px; overflow: hidden;
    font-family: "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", -apple-system, sans-serif;
    background: #0f172a;
  }}
  .slide-root {{
    position: absolute;
    left: {stage_left}px;
    top: {stage_top}px;
    width: {stage_w}px;
    height: {stage_h}px;
    overflow: hidden;
    {slide_bg_css}
  }}
</style></head>
<body><div class="slide-root">{''.join(elements)}</div></body></html>"""


def _render_pptx_via_chrome(prs: Presentation, out_dir: Path, target_size: Tuple[int, int] = (1920, 1080)) -> List[Path]:
    if len(prs.slides) == 0:
        raise ValueError("PPTX 课件没有任何幻灯片页")
    tw, th = target_size
    paths: List[Path] = []
    launch_kwargs = {"headless": True}
    if CHROME_MAC_PATH.exists():
        launch_kwargs["executable_path"] = str(CHROME_MAC_PATH)

    with sync_playwright() as p:
        browser = p.chromium.launch(**launch_kwargs)
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            _clean_old_slides(out_dir)
            page = browser.new_page(viewport={"width": tw, "height": th}, device_scale_factor=1)
            for idx, slide in enumerate(prs.slides, start=1):
                doc_html = _slide_to_html(prs, slide, target_size=target_size)
                page.set_content(doc_html, wait_until="load")
                out_p = out_dir / f"slide_{idx:03d}.png"
                page.screenshot(path=str(out_p), type="png")
                paths.append(out_p)
        finally:
            browser.close()
    return paths


def _build_fallback_draft_text(title: str, body_items: List[str]) -> str:
    segments: List[str] = []
    for raw in [title, *body_items[:4]]:
        cleaned = (raw or "").strip()
        if not cleaned:
            continue
        if cleaned[-1] not in SENTENCE_END_CHARS:
            cleaned += "。"
        segments.append(cleaned)
    return "".join(segments)


def ingest_ppt_preserve(
    deck_path: Path,
    project_dir: Path,
    tts_profile: str = "free",
) -> VideoScript:
    """Mode A: Render original PPT/PDF slides as high-res PNGs and scaffold slide_deck script.yaml."""
    deck_path = Path(deck_path).resolve()
    project_dir = Path(project_dir).resolve()
    if not deck_path.exists():
        raise FileNotFoundError(f"未找到课件文件: {deck_path}")

    slides_out_dir = project_dir / "work" / "ppt_slides"
    ext = deck_path.suffix.lower()

    slide_texts: List[Tuple[str, List[str], str]] = []
    slide_pngs: List[Path] = []
    approximate_render = False

    if ext == ".pdf":
        slide_pngs = _render_pdf_pages_to_png(deck_path, slides_out_dir)
        doc = fitz.open(deck_path)
        try:
            for page in doc:
                lines = [ln.strip() for ln in page.get_text("text").splitlines() if ln.strip()]
                raw_title = lines[0] if lines else ""
                body = lines[1:] if len(lines) > 1 else []
                slide_texts.append((raw_title, body, ""))
        finally:
            doc.close()
    elif ext == ".pptx":
        prs = Presentation(str(deck_path))
        expected_slides = len(prs.slides)
        if expected_slides == 0:
            raise ValueError(f"PPTX 课件没有任何幻灯片页: {deck_path}")
        for slide in prs.slides:
            raw_title = ""
            if slide.shapes.title and slide.shapes.title.text.strip():
                raw_title = slide.shapes.title.text.strip()
            body: List[str] = []
            for shp in _iter_leaf_shapes(slide.shapes):
                if slide.shapes.title is not None and shp == slide.shapes.title:
                    continue
                if getattr(shp, "has_text_frame", False):
                    for para in shp.text_frame.paragraphs:
                        t = para.text.strip()
                        if t:
                            body.append(t)
                elif getattr(shp, "has_table", False):
                    for row in shp.table.rows:
                        cells = [
                            re.sub(r"\s+", " ", c.text).strip()
                            for c in row.cells
                            if not getattr(c, "is_spanned", False) and c.text and c.text.strip()
                        ]
                        if cells:
                            body.append("，".join(cells))
            notes = ""
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                notes = slide.notes_slide.notes_text_frame.text.strip()
            slide_texts.append((raw_title, body, notes))

        companion_pdf = deck_path.with_suffix(".pdf")
        soffice = shutil.which("soffice") or shutil.which("libreoffice")
        if companion_pdf.exists():
            try:
                if _pdf_page_count(companion_pdf) == expected_slides:
                    slide_pngs = _render_pdf_pages_to_png(companion_pdf, slides_out_dir)
            except Exception:
                slide_pngs = []
        if not slide_pngs and soffice:
            try:
                with tempfile.TemporaryDirectory() as tmp_pdf_dir:
                    subprocess.run(
                        [soffice, "--headless", "--convert-to", "pdf", "--outdir", tmp_pdf_dir, str(deck_path)],
                        check=True,
                        capture_output=True,
                        timeout=60,
                    )
                    converted = Path(tmp_pdf_dir) / f"{deck_path.stem}.pdf"
                    if converted.exists() and _pdf_page_count(converted) == expected_slides:
                        slide_pngs = _render_pdf_pages_to_png(converted, slides_out_dir)
            except Exception:
                slide_pngs = []
        if not slide_pngs:
            approximate_render = True
            warnings.warn(
                "未能通过同名 PDF 或 LibreOffice 渲染 PPTX，正在使用简化重绘；"
                "复杂图表、字体和版式可能与原稿不同。建议从 PowerPoint/WPS 导出同名 PDF 后重新导入。",
                UserWarning,
                stacklevel=2,
            )
            slide_pngs = _render_pptx_via_chrome(prs, slides_out_dir)
    else:
        raise ValueError(f"不支持的课件格式: {deck_path.suffix}（请提供 .pptx 或 .pdf）")

    if not slide_pngs:
        raise ValueError(f"未能从课件导出任何页面: {deck_path}")

    scenes: List[Scene] = []
    context_md_lines = [
        f"# PPT 原画直录导入摘要：`{deck_path.name}`",
        "",
        f"- 总页数：**{len(slide_pngs)} 页**",
        "- 画面模式：**模式 A（原版 PPT 画面直录 `slide_deck` + 底部 12% 独立防遮挡字幕带）**",
        "",
    ]
    if approximate_render:
        context_md_lines.insert(4, "- 注意：本次采用简化重绘，画面可能与原 PPT 不同；建议提供同名 PDF。")

    for idx, (png_path, (raw_title, body_items, notes)) in enumerate(zip(slide_pngs, slide_texts), start=1):
        display_title = raw_title or f"第 {idx} 页"
        rel_png = png_path.relative_to(project_dir).as_posix()
        note_sentences = split_into_spoken_sentences(notes) if notes else []
        if note_sentences:
            sentences = note_sentences
            source_tag = "来自 PPT 原生演讲者备注"
        else:
            merged = _build_fallback_draft_text(raw_title, body_items)
            sentences = split_into_spoken_sentences(merged) if merged else [f"下面来看第 {idx} 页内容。"]
            source_tag = "本页无备注，已根据页面文字提取初稿（建议按口语润色）"

        if not sentences:
            sentences = [f"下面来看第 {idx} 页内容。"]

        spoken_lines = [SpokenLine(text=s) for s in sentences]
        scene = Scene(
            id=f"s{idx:02d}",
            template="slide_deck",
            title=display_title,
            slide_image=rel_png,
            framing="safe",
            beats=[Beat(id="b01", lines=spoken_lines)],
        )
        scenes.append(scene)
        context_md_lines.extend(
            [
                f"## 第 {idx:02d} 页：{display_title}",
                f"- 页面画布：`{rel_png}`",
                f"- 讲稿来源：{source_tag}",
                "- 口播初稿：",
                *[f"  - {ln.text}" for ln in spoken_lines],
                "",
            ]
        )

    deck_title = (slide_texts[0][0] if slide_texts and slide_texts[0][0] else "") or deck_path.stem
    script = VideoScript(
        meta=ScriptMeta(
            title=deck_title,
            aspect_ratio="16:9",
            theme="tech-dark",
            tts=TTSOptions(profile=tts_profile),
        ),
        scenes=scenes,
    )
    (project_dir / "ingested_context.md").write_text("\n".join(context_md_lines), encoding="utf-8")
    save_script(script, project_dir / "script.yaml")
    return script
