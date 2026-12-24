from __future__ import annotations

import base64
import html
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import warnings
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

import fitz
from PIL import Image
from playwright.sync_api import sync_playwright
from pptx import Presentation
from pptx.enum.dml import MSO_FILL
from pptx.enum.shapes import MSO_SHAPE_TYPE

from factory.ocr import ocr_image_offline
from factory.schema import Beat, Scene, ScriptMeta, SpokenLine, TTSOptions, VideoScript, save_script

CHROME_MAC_PATH = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
SENTENCE_END_CHARS = "。！？!?；;"
CLOSING_PUNCT_CHARS = "”’」』》）)\"'】\\]"
SPEAKABLE_CHAR_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbfA-Za-z0-9]")
CLOSING_PUNCT_ONLY_RE = re.compile(rf"^[{CLOSING_PUNCT_CHARS}]+$")
SENTENCE_CHUNK_RE = re.compile(
    rf"[^{SENTENCE_END_CHARS}]+(?:[{SENTENCE_END_CHARS}]+[{CLOSING_PUNCT_CHARS}]*)?"
    rf"|[{SENTENCE_END_CHARS}{CLOSING_PUNCT_CHARS}]+"
)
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
        for match in SENTENCE_CHUNK_RE.finditer(cleaned):
            stripped = match.group(0).strip()
            if not stripped:
                continue
            if not SPEAKABLE_CHAR_RE.search(stripped):
                if result and CLOSING_PUNCT_ONLY_RE.match(stripped):
                    result[-1] = f"{result[-1]}{stripped}"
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


def _clamp_bbox(x: float, y: float, w: float, h: float) -> Dict[str, float]:
    cx = max(0.0, min(99.0, x))
    cy = max(0.0, min(99.0, y))
    cw = max(1.0, min(100.0 - cx, w))
    ch = max(1.0, min(100.0 - cy, h))
    return {
        "x": round(cx, 1),
        "y": round(cy, 1),
        "w": round(cw, 1),
        "h": round(ch, 1),
    }


def _extract_chart_summary(shape) -> str:
    try:
        chart = shape.chart
    except Exception:
        return ""
    parts: List[str] = []
    try:
        if chart.has_title and chart.chart_title and chart.chart_title.has_text_frame:
            t = re.sub(r"\s+", " ", chart.chart_title.text_frame.text).strip()
            if t:
                parts.append(f"图表「{t}」")
    except Exception:
        pass
    try:
        plots = list(chart.plots)
        if plots:
            plot = plots[0]
            cats = [str(c).strip() for c in (getattr(plot, "categories", None) or [])][:12]
            series_strs: List[str] = []
            for idx, ser in enumerate(list(plot.series)[:6], start=1):
                sname = str(getattr(ser, "name", "") or f"系列{idx}").strip()
                vals = [v for v in (getattr(ser, "values", None) or [])][:12]
                if cats and len(cats) == len(vals):
                    pairs = [f"{c}={v}" for c, v in zip(cats, vals) if v is not None]
                    if pairs:
                        series_strs.append(f"{sname}: {', '.join(pairs)}")
                elif vals:
                    non_null = [str(v) for v in vals if v is not None]
                    if non_null:
                        series_strs.append(f"{sname}: {', '.join(non_null)}")
            if series_strs:
                parts.append("；".join(series_strs))
    except Exception:
        pass
    return " ".join(parts).strip() or "内嵌数据图表"


def _extract_pptx_slide_elements(
    shapes,
    sw: float,
    sh: float,
    title_shape,
    transform: Tuple[float, float, float, float, float, float] = (0.0, 0.0, 1.0, 1.0, 0.0, 0.0),
    out: Optional[List[dict]] = None,
) -> List[dict]:
    if out is None:
        out = []
    ch_ox, ch_oy, sx, sy, dst_ox, dst_oy = transform
    for shp in shapes:
        if shp.shape_type == MSO_SHAPE_TYPE.GROUP and hasattr(shp, "shapes"):
            child_tf = _group_child_transform(shp, transform)
            _extract_pptx_slide_elements(shp.shapes, sw, sh, title_shape, child_tf, out)
            continue

        raw_left = dst_ox + (float(shp.left or 0) - ch_ox) * sx
        raw_top = dst_oy + (float(shp.top or 0) - ch_oy) * sy
        raw_width = float(shp.width or 0) * sx
        raw_height = float(shp.height or 0) * sy
        if raw_width <= 0 or raw_height <= 0:
            continue
        bbox = _clamp_bbox(
            (raw_left / max(sw, 1.0)) * 100.0,
            (raw_top / max(sh, 1.0)) * 100.0,
            (raw_width / max(sw, 1.0)) * 100.0,
            (raw_height / max(sh, 1.0)) * 100.0,
        )

        kind = ""
        text_summary = ""
        if getattr(shp, "has_chart", False):
            kind = "chart"
            text_summary = _extract_chart_summary(shp)
        elif getattr(shp, "has_table", False):
            kind = "table"
            rows_txt = []
            for row in shp.table.rows:
                cells = [
                    re.sub(r"\s+", " ", c.text).strip()
                    for c in row.cells
                    if not getattr(c, "is_spanned", False) and c.text and c.text.strip()
                ]
                if cells:
                    rows_txt.append(" | ".join(cells))
            text_summary = "；".join(rows_txt[:8])
        elif getattr(shp, "has_text_frame", False):
            lines = [re.sub(r"\s+", " ", p.text).strip() for p in shp.text_frame.paragraphs if p.text and p.text.strip()]
            if lines:
                kind = "title" if (title_shape is not None and shp == title_shape) else "text"
                text_summary = " / ".join(lines)
        elif shp.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(shp, "image"):
            kind = "picture"
            alt = re.sub(r"\s+", " ", getattr(shp, "name", "") or "").strip()
            text_summary = f"配图元素（{alt}）" if alt else "配图元素"

        if kind and text_summary:
            out.append(
                {
                    "id": f"el_{len(out) + 1:02d}",
                    "kind": kind,
                    "text": text_summary[:400],
                    "bbox": bbox,
                }
            )
    return out


_PML_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
_DML_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_P14_NS = "http://schemas.microsoft.com/office/powerpoint/2010/main"
_SLIDE_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.slide+xml"
_SLIDE_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide"

_PPTX_TRANSITION_MAP = {
    "fade": "fade",
    "dissolve": "fade",
    "push": "push",
    "cover": "cover",
    "pull": "cover",
    "strips": "cover",
    "comb": "cover",
    "split": "cover",
    "wipe": "wipe",
    "blinds": "wipe",
    "checker": "wipe",
    "wedge": "wipe",
    "wheel": "wipe",
    "plus": "wipe",
    "diamond": "wipe",
    "circle": "wipe",
    "zoom": "zoom",
    "morph": "zoom",
    "cut": "none",
}
_PPTX_SPD_MS = {"fast": 280, "med": 450, "slow": 700}


def _parse_pptx_transition(slide_xml: bytes) -> Tuple[str, Optional[int]]:
    """Extract native slide transition style and duration (ms) from a slide XML."""
    try:
        root = ET.fromstring(slide_xml)
    except ET.ParseError:
        return "auto", None
    tr = root.find(f".//{{{_PML_NS}}}transition")
    if tr is None:
        return "auto", None

    style = "fade"
    for child in tr:
        tag = child.tag.split("}")[-1].lower()
        if tag == "sndac":
            continue
        if tag == "prsttrans":
            prst = (child.attrib.get("prst") or "").lower()
            if "morph" in prst or "zoom" in prst:
                style = "zoom"
            elif "push" in prst:
                style = "push"
            elif "wipe" in prst:
                style = "wipe"
            else:
                style = "fade"
            break
        if tag in _PPTX_TRANSITION_MAP:
            style = _PPTX_TRANSITION_MAP[tag]
            break

    dur_ms: Optional[int] = None
    raw_dur = tr.attrib.get(f"{{{_P14_NS}}}dur") or tr.attrib.get("dur")
    if raw_dur and str(raw_dur).isdigit():
        dur_ms = max(180, min(1200, int(raw_dur)))
    elif tr.attrib.get("spd") in _PPTX_SPD_MS:
        dur_ms = _PPTX_SPD_MS[tr.attrib["spd"]]
    return style, dur_ms


def _top_level_spid_map(root: ET.Element) -> Dict[str, ET.Element]:
    """Map shape IDs (spid) to direct child elements of <p:spTree>."""
    sp_tree = root.find(f".//{{{_PML_NS}}}cSld/{{{_PML_NS}}}spTree")
    if sp_tree is None:
        return {}
    mapping: Dict[str, ET.Element] = {}
    for child in sp_tree:
        tag = child.tag.split("}")[-1]
        if tag in {"nvGrpSpPr", "grpSpPr"}:
            continue
        c_nv_pr = child.find(f".//{{{_PML_NS}}}cNvPr")
        if c_nv_pr is not None and c_nv_pr.attrib.get("id"):
            mapping[c_nv_pr.attrib["id"]] = child
    return mapping


def _extract_pptx_click_step_hidden_sets(slide_xml: bytes, max_steps: int = 8) -> List[set[str]]:
    """Return a list of hidden-spid sets for each click build step (len == 1 means no click animations)."""
    try:
        root = ET.fromstring(slide_xml)
    except ET.ParseError:
        return [set()]

    valid_spids = set(_top_level_spid_map(root).keys())
    if not valid_spids:
        return [set()]

    timing = root.find(f"{{{_PML_NS}}}timing")
    if timing is None:
        return [set()]

    main_seq_ctn = None
    for ctn in timing.iter(f"{{{_PML_NS}}}cTn"):
        if ctn.attrib.get("nodeType") == "mainSeq":
            main_seq_ctn = ctn
            break
    if main_seq_ctn is None:
        return [set()]

    child_lst = main_seq_ctn.find(f"{{{_PML_NS}}}childTnLst")
    if child_lst is None:
        return [set()]

    click_ops: List[Tuple[set[str], set[str]]] = []
    for click_par in child_lst.findall(f"{{{_PML_NS}}}par"):
        entr_ids: set[str] = set()
        exit_ids: set[str] = set()
        for ctn in click_par.iter(f"{{{_PML_NS}}}cTn"):
            pcls = ctn.attrib.get("presetClass")
            if pcls not in {"entr", "exit"}:
                continue
            for sp_tgt in ctn.iter(f"{{{_PML_NS}}}spTgt"):
                spid = sp_tgt.attrib.get("spid")
                if spid and spid in valid_spids:
                    if pcls == "entr":
                        entr_ids.add(spid)
                    else:
                        exit_ids.add(spid)
        if entr_ids or exit_ids:
            click_ops.append((entr_ids, exit_ids))
        if len(click_ops) >= max_steps:
            break

    if not click_ops:
        return [set()]

    all_entr: set[str] = set()
    for entr_ids, _ in click_ops:
        all_entr.update(entr_ids)

    states: List[set[str]] = [set(all_entr)]
    current_hidden = set(all_entr)
    for entr_ids, exit_ids in click_ops:
        current_hidden = (current_hidden - entr_ids) | exit_ids
        if current_hidden != states[-1]:
            states.append(set(current_hidden))

    return states if len(states) > 1 else [set()]


def _serialize_ooxml(root: ET.Element, default_ns: str = "") -> bytes:
    """Serialize OOXML XML preserving standard Office namespace prefixes so LibreOffice/PowerPoint load cleanly."""
    if default_ns:
        ET.register_namespace("", default_ns)
    ET.register_namespace("p", _PML_NS)
    ET.register_namespace("a", _DML_NS)
    ET.register_namespace("r", _REL_NS)
    ET.register_namespace("p14", _P14_NS)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _hide_spids_in_slide_xml(slide_xml: bytes, hidden_spids: set[str]) -> bytes:
    if not hidden_spids:
        return slide_xml
    root = ET.fromstring(slide_xml)
    sp_tree = root.find(f".//{{{_PML_NS}}}cSld/{{{_PML_NS}}}spTree")
    if sp_tree is None:
        return slide_xml
    for child in list(sp_tree):
        tag = child.tag.split("}")[-1]
        if tag in {"nvGrpSpPr", "grpSpPr"}:
            continue
        c_nv_pr = child.find(f".//{{{_PML_NS}}}cNvPr")
        if c_nv_pr is not None and c_nv_pr.attrib.get("id") in hidden_spids:
            sp_tree.remove(child)
    return _serialize_ooxml(root)


def _strip_notes_rel(rels_xml: bytes) -> bytes:
    root = ET.fromstring(rels_xml)
    for rel in list(root):
        if "notesSlide" in (rel.attrib.get("Type") or ""):
            root.remove(rel)
    return _serialize_ooxml(root, default_ns=_PKG_REL_NS)


def _unroll_pptx_animation_steps(
    pptx_path: Path,
    slide_step_hidden_sets: List[List[set[str]]],
    out_dir: Path,
) -> Tuple[Path, List[Tuple[int, int]]]:
    """Expand animated slides into sequential step slides inside a temp PPTX for one-shot LibreOffice render."""
    out_pptx = out_dir / f"{pptx_path.stem}_unrolled.pptx"
    page_map: List[Tuple[int, int]] = []

    with zipfile.ZipFile(pptx_path, "r") as zin:
        pres_xml = ET.fromstring(zin.read("ppt/presentation.xml"))
        pres_rels = ET.fromstring(zin.read("ppt/_rels/presentation.xml.rels"))
        ct_xml = ET.fromstring(zin.read("[Content_Types].xml"))

        rid_to_target: Dict[str, str] = {}
        max_rid_num = 0
        for rel in pres_rels.findall(f"{{{_PKG_REL_NS}}}Relationship"):
            rid = rel.attrib.get("Id", "")
            rid_to_target[rid] = rel.attrib.get("Target", "")
            m = re.match(r"rId(\d+)$", rid)
            if m:
                max_rid_num = max(max_rid_num, int(m.group(1)))

        sld_id_lst = pres_xml.find(f"{{{_PML_NS}}}sldIdLst")
        if sld_id_lst is None:
            return pptx_path, [(i + 1, 0) for i in range(len(slide_step_hidden_sets))]

        orig_sld_elems = list(sld_id_lst.findall(f"{{{_PML_NS}}}sldId"))
        max_sld_id = max((int(el.attrib.get("id", "256")) for el in orig_sld_elems), default=256)

        extra_files: Dict[str, bytes] = {}
        overridden_files: Dict[str, bytes] = {}
        new_sld_elems: List[ET.Element] = []
        next_slide_file_num = 1000

        for idx, (sld_el, hidden_states) in enumerate(zip(orig_sld_elems, slide_step_hidden_sets), start=1):
            rid = sld_el.attrib.get(f"{{{_REL_NS}}}id", "")
            target = rid_to_target.get(rid, "").lstrip("/")
            slide_zip_path = target if target.startswith("ppt/") else f"ppt/{target}"
            slide_xml = zin.read(slide_zip_path)
            rels_zip_path = f"ppt/slides/_rels/{Path(slide_zip_path).name}.rels"
            rels_bytes = zin.read(rels_zip_path) if rels_zip_path in zin.namelist() else None

            if len(hidden_states) <= 1:
                new_sld_elems.append(sld_el)
                page_map.append((idx, 0))
                continue

            overridden_files[slide_zip_path] = _hide_spids_in_slide_xml(slide_xml, hidden_states[0])
            new_sld_elems.append(sld_el)
            page_map.append((idx, 0))

            for step_i, hidden_set in enumerate(hidden_states[1:], start=1):
                next_slide_file_num += 1
                max_rid_num += 1
                max_sld_id += 1
                new_rid = f"rId{max_rid_num}"
                new_name = f"slide{next_slide_file_num}.xml"
                new_zip_path = f"ppt/slides/{new_name}"
                extra_files[new_zip_path] = _hide_spids_in_slide_xml(slide_xml, hidden_set)
                if rels_bytes is not None:
                    extra_files[f"ppt/slides/_rels/{new_name}.rels"] = _strip_notes_rel(rels_bytes)

                rel_el = ET.Element(f"{{{_PKG_REL_NS}}}Relationship")
                rel_el.attrib["Id"] = new_rid
                rel_el.attrib["Type"] = _SLIDE_REL_TYPE
                rel_el.attrib["Target"] = f"slides/{new_name}"
                pres_rels.append(rel_el)

                ov_el = ET.Element(f"{{{_CT_NS}}}Override")
                ov_el.attrib["PartName"] = f"/{new_zip_path}"
                ov_el.attrib["ContentType"] = _SLIDE_CONTENT_TYPE
                ct_xml.append(ov_el)

                clone_sld_el = ET.Element(f"{{{_PML_NS}}}sldId")
                clone_sld_el.attrib["id"] = str(max_sld_id)
                clone_sld_el.attrib[f"{{{_REL_NS}}}id"] = new_rid
                new_sld_elems.append(clone_sld_el)
                page_map.append((idx, step_i))

        for old_el in list(sld_id_lst):
            sld_id_lst.remove(old_el)
        for new_el in new_sld_elems:
            sld_id_lst.append(new_el)

        overridden_files["ppt/presentation.xml"] = _serialize_ooxml(pres_xml)
        overridden_files["ppt/_rels/presentation.xml.rels"] = _serialize_ooxml(pres_rels, default_ns=_PKG_REL_NS)
        overridden_files["[Content_Types].xml"] = _serialize_ooxml(ct_xml, default_ns=_CT_NS)

        with zipfile.ZipFile(out_pptx, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                zout.writestr(item, overridden_files.get(item.filename, zin.read(item.filename)))
            for fname, payload in extra_files.items():
                zout.writestr(fname, payload)

    return out_pptx, page_map


def _render_unrolled_pdf_pages_to_png(
    pdf_path: Path,
    page_map: List[Tuple[int, int]],
    out_dir: Path,
    target_size: Tuple[int, int] = (1920, 1080),
) -> Tuple[List[Path], Dict[int, List[Path]]]:
    """Render unrolled PDF pages into slide_XXX.png and per-slide step PNG lists."""
    doc = fitz.open(pdf_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    step_groups: Dict[int, List[Path]] = {}
    try:
        for page, (slide_idx, step_idx) in zip(doc, page_map):
            rect = page.rect
            scale_x = target_size[0] / max(rect.width, 1.0)
            scale_y = target_size[1] / max(rect.height, 1.0)
            scale = min(scale_x, scale_y, 4.0)
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
            out_png = out_dir / f"slide_{slide_idx:03d}_step{step_idx:02d}.png"
            pix.save(str(out_png))
            step_groups.setdefault(slide_idx, []).append(out_png)
    finally:
        doc.close()

    canonical_pngs: List[Path] = []
    for slide_idx in sorted(step_groups.keys()):
        steps = step_groups[slide_idx]
        canonical = out_dir / f"slide_{slide_idx:03d}.png"
        shutil.copyfile(steps[-1], canonical)
        canonical_pngs.append(canonical)
        if len(steps) == 1:
            steps[0].unlink(missing_ok=True)
            step_groups[slide_idx] = [canonical]
    return canonical_pngs, step_groups


def _has_any_pptx_animation(slide_xml: bytes) -> bool:
    """Return True if slide XML contains any entrance/emphasis/exit/motion animation in <p:timing>."""
    try:
        root = ET.fromstring(slide_xml)
    except ET.ParseError:
        return False
    timing = root.find(f"{{{_PML_NS}}}timing")
    if timing is None:
        return False
    for ctn in timing.iter(f"{{{_PML_NS}}}cTn"):
        if ctn.attrib.get("presetClass") in {"entr", "emph", "exit", "path"}:
            return True
    return False


def _count_pptx_click_effects(slide_xml: bytes, max_steps: int = 12) -> int:
    """Count top-level interactive click effect steps in <p:timing> mainSeq."""
    try:
        root = ET.fromstring(slide_xml)
    except ET.ParseError:
        return 0
    timing = root.find(f"{{{_PML_NS}}}timing")
    if timing is None:
        return 0
    main_seq_ctn = None
    for ctn in timing.iter(f"{{{_PML_NS}}}cTn"):
        if ctn.attrib.get("nodeType") == "mainSeq":
            main_seq_ctn = ctn
            break
    if main_seq_ctn is None:
        return 0
    child_lst = main_seq_ctn.find(f"{{{_PML_NS}}}childTnLst")
    if child_lst is None:
        return 0
    count = 0
    for click_par in child_lst.findall(f"{{{_PML_NS}}}par"):
        has_click = any(
            ctn.attrib.get("nodeType") == "clickEffect"
            for ctn in click_par.iter(f"{{{_PML_NS}}}cTn")
        )
        if has_click:
            count += 1
            if count >= max_steps:
                break
    return count


def _distribute_lines_across_steps(
    spoken_lines: List[SpokenLine],
    step_rel_paths: List[str],
    svg_effect_count: int = 0,
) -> List[Beat]:
    """Map slide spoken lines across click-animation steps / SVG SMIL effects without empty beats."""
    n_steps = max(len(step_rel_paths), (svg_effect_count + 1) if svg_effect_count > 0 else 1)
    if n_steps <= 1:
        return [Beat(id="b01", svg_effect_index=0 if svg_effect_count == 0 else None, lines=spoken_lines)]

    def _img_for(step_idx: int) -> str:
        if len(step_rel_paths) > 1 and step_idx < len(step_rel_paths):
            return step_rel_paths[step_idx]
        return ""

    n_lines = len(spoken_lines)
    if n_lines >= n_steps:
        beats: List[Beat] = []
        base, rem = divmod(n_lines, n_steps)
        cursor = 0
        for i in range(n_steps):
            take = base + (1 if i < rem else 0)
            beats.append(
                Beat(
                    id=f"b{i + 1:02d}",
                    slide_image=_img_for(i),
                    svg_effect_index=min(i, svg_effect_count) if svg_effect_count > 0 else None,
                    lines=spoken_lines[cursor : cursor + take],
                )
            )
            cursor += take
        return beats

    if n_lines == 1:
        return [
            Beat(
                id="b01",
                slide_image=_img_for(n_steps - 1),
                svg_effect_index=svg_effect_count if svg_effect_count > 0 else None,
                lines=spoken_lines,
            )
        ]
    chosen_indices = [round(i * (n_steps - 1) / (n_lines - 1)) for i in range(n_lines)]
    return [
        Beat(
            id=f"b{i + 1:02d}",
            slide_image=_img_for(idx),
            svg_effect_index=min(idx, svg_effect_count) if svg_effect_count > 0 else None,
            lines=[spoken_lines[i]],
        )
        for i, idx in enumerate(chosen_indices)
    ]


def _prepare_pptx_for_libreoffice(pptx_path: Path, out_dir: Path) -> Path:
    """Create a temp PPTX copy that prevents LibreOffice from forcibly wrapping top-level `wrap=\"none\"` text shapes."""
    patched = out_dir / f"{pptx_path.stem}__lo_prepared.pptx"
    if patched.resolve() == pptx_path.resolve():
        patched = out_dir / f"{pptx_path.stem}__lo_prepared_2.pptx"
    try:
        with zipfile.ZipFile(pptx_path, "r") as zin, zipfile.ZipFile(patched, "w", zipfile.ZIP_DEFLATED) as zout:
            slide_w = 12192000
            if "ppt/presentation.xml" in zin.namelist():
                pres = ET.fromstring(zin.read("ppt/presentation.xml"))
                sld_sz = pres.find(f".//{{{_PML_NS}}}sldSz")
                if sld_sz is not None and sld_sz.attrib.get("cx"):
                    slide_w = max(1, int(sld_sz.attrib["cx"]))

            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename.startswith("ppt/slides/slide") and item.filename.endswith(".xml"):
                    root = ET.fromstring(data)
                    changed = False
                    # Only inspect direct children of <p:spTree> (slide-level EMU coords).
                    # Never alter shapes inside <p:grpSp> where coords are group-local.
                    sp_tree = root.find(f".//{{{_PML_NS}}}cSld/{{{_PML_NS}}}spTree")
                    candidates = list(sp_tree.findall(f"{{{_PML_NS}}}sp")) if sp_tree is not None else []
                    for sp in candidates:
                        body_pr = sp.find(f".//{{{_DML_NS}}}bodyPr")
                        if body_pr is None or body_pr.attrib.get("wrap") != "none":
                            continue
                        # Skip vertical text orientations
                        if body_pr.attrib.get("vert") not in (None, "", "horz"):
                            continue
                        sp_pr = sp.find(f"{{{_PML_NS}}}spPr")
                        if sp_pr is None:
                            continue
                        # Only widen explicitly transparent text boxes (<a:noFill/>, no visible outline)
                        # with >= 4 characters so filled/group-filled shapes and number badges stay exact.
                        if sp_pr.find(f"{{{_DML_NS}}}noFill") is None:
                            continue
                        ln = sp_pr.find(f"{{{_DML_NS}}}ln")
                        has_vis_ln = ln is not None and ln.find(f"{{{_DML_NS}}}noFill") is None and len(list(ln)) > 0
                        if has_vis_ln:
                            continue
                        plain_txt = "".join(sp.itertext()).strip()
                        if len(plain_txt) < 4:
                            continue
                        xfrm = sp_pr.find(f"{{{_DML_NS}}}xfrm")
                        if xfrm is None or xfrm.attrib.get("rot") not in (None, "", "0"):
                            continue
                        off = xfrm.find(f"{{{_DML_NS}}}off")
                        ext = xfrm.find(f"{{{_DML_NS}}}ext")
                        if off is None or ext is None:
                            continue
                        x = int(off.attrib.get("x", "0"))
                        cx = int(ext.attrib.get("cx", "0"))
                        if cx <= 0:
                            continue
                        ppr = sp.find(f".//{{{_DML_NS}}}pPr")
                        algn = (ppr.attrib.get("algn") if ppr is not None else None) or "l"
                        extra = max(int(cx * 0.35), 1_500_000)
                        if algn == "r":
                            right = x + cx
                            new_x = max(0, x - extra)
                            off.attrib["x"] = str(new_x)
                            ext.attrib["cx"] = str(max(cx, right - new_x))
                        elif algn == "ctr":
                            center = x + cx // 2
                            half = min(center, slide_w - center, (cx + extra) // 2)
                            if half * 2 > cx:
                                off.attrib["x"] = str(center - half)
                                ext.attrib["cx"] = str(half * 2)
                        else:
                            new_cx = min(slide_w - x, cx + extra)
                            ext.attrib["cx"] = str(max(cx, new_cx))
                        changed = True
                    if changed:
                        data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
                zout.writestr(item, data)
        return patched
    except Exception:
        return pptx_path


_CJK_FONT_HINT_RE = re.compile(
    r"source\s*han|noto.*cjk|pingfang|yahei|heiti|songti|kaiti|fangsong|hiragino|simsun|simhei|dengxian|alibaba|fzlth|stsong|stheiti|stkaiti|stfangsong|yuanti|weibei|xingkai|lan\s*ting|cid|uni",
    re.IGNORECASE,
)


def _check_pdf_cjk_font_health(pdf_path: Path, slide_texts: List[Tuple[str, List[str], str]]) -> List[int]:
    """Return 1-based page indices that contain CJK text in source but lack any CJK font in exported PDF."""
    suspect_pages: List[int] = []
    try:
        doc = fitz.open(pdf_path)
        try:
            for idx, (page, (title, body, _notes)) in enumerate(zip(doc, slide_texts), start=1):
                combined = f"{title} {' '.join(body)}"
                if not re.search(r"[\u4e00-\u9fff]", combined):
                    continue
                fonts = page.get_fonts() or []
                if not fonts:
                    continue
                font_names = [str(f[3] or "") for f in fonts]
                if not any(_CJK_FONT_HINT_RE.search(name) for name in font_names):
                    suspect_pages.append(idx)
        finally:
            doc.close()
    except Exception:
        return []
    return suspect_pages


def _build_libreoffice_env(out_dir: Path, profile_name: str = "lo_profile") -> Tuple[Path, Dict[str, str]]:
    """Build an isolated LibreOffice profile with macOS font symlinks + CJK Fontconfig fallback."""
    shared_fonts_dir = out_dir / "shared_fonts"
    shared_fonts_dir.mkdir(parents=True, exist_ok=True)
    lo_profile = out_dir / profile_name
    fonts_dir = lo_profile / "user" / "fonts"
    fonts_dir.parent.mkdir(parents=True, exist_ok=True)
    run_env = os.environ.copy()

    if sys.platform == "darwin":
        fc_conf = out_dir / "fonts.conf"
        if not fc_conf.is_file():
            font_roots: List[Path] = [
                Path.home() / "Library" / "Fonts",
                Path("/Library/Fonts"),
                Path("/System/Library/Fonts"),
                Path("/System/Library/Fonts/Supplemental"),
            ]
            assets_root = Path("/System/Library/AssetsV2")
            if assets_root.is_dir():
                for asset_data in assets_root.glob("com_apple_MobileAsset_Font*/*/AssetData"):
                    if asset_data.is_dir():
                        font_roots.append(asset_data)

            seen_names: set[str] = {p.name for p in shared_fonts_dir.iterdir()}
            for src_dir in font_roots:
                if not src_dir.is_dir():
                    continue
                try:
                    for font_file in src_dir.iterdir():
                        if (
                            font_file.is_file()
                            and font_file.suffix.lower() in (".ttf", ".otf", ".ttc")
                            and font_file.name not in seen_names
                        ):
                            (shared_fonts_dir / font_file.name).symlink_to(font_file)
                            seen_names.add(font_file.name)
                except OSError:
                    continue

            fc_cache_dir = Path(tempfile.gettempdir()) / "video_recording_factory_fc_cache"
            fc_cache_dir.mkdir(parents=True, exist_ok=True)
            fc_conf.write_text(
                f"""<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">
<fontconfig>
  <dir>{html.escape(str(shared_fonts_dir))}</dir>
  <cachedir>{html.escape(str(fc_cache_dir))}</cachedir>
  <alias>
    <family>sans-serif</family>
    <prefer>
      <family>Source Han Sans CN</family>
      <family>PingFang SC</family>
      <family>Microsoft YaHei</family>
      <family>Hiragino Sans GB</family>
      <family>Heiti SC</family>
    </prefer>
  </alias>
  <alias>
    <family>serif</family>
    <prefer>
      <family>Songti SC</family>
      <family>Source Han Sans CN</family>
      <family>PingFang SC</family>
    </prefer>
  </alias>
  <match target="pattern">
    <test qual="any" name="family"><string>等线</string></test>
    <edit name="family" mode="prepend" binding="strong"><string>Source Han Sans CN</string></edit>
  </match>
  <match target="pattern">
    <test qual="any" name="family"><string>等线 Light</string></test>
    <edit name="family" mode="prepend" binding="strong"><string>Source Han Sans CN</string></edit>
  </match>
  <match target="pattern">
    <test qual="any" name="family"><string>黑体</string></test>
    <edit name="family" mode="prepend" binding="strong"><string>Source Han Sans CN</string></edit>
  </match>
  <match target="pattern">
    <test qual="any" name="family"><string>SimHei</string></test>
    <edit name="family" mode="prepend" binding="strong"><string>Source Han Sans CN</string></edit>
  </match>
  <match target="pattern">
    <test qual="any" name="family"><string>宋体</string></test>
    <edit name="family" mode="prepend" binding="strong"><string>Songti SC</string></edit>
  </match>
  <match target="pattern">
    <test qual="any" name="family"><string>SimSun</string></test>
    <edit name="family" mode="prepend" binding="strong"><string>Songti SC</string></edit>
  </match>
  <match target="pattern">
    <test qual="any" name="family"><string>仿宋</string></test>
    <edit name="family" mode="prepend" binding="strong"><string>Songti SC</string></edit>
  </match>
  <match target="pattern">
    <test qual="any" name="family"><string>FangSong</string></test>
    <edit name="family" mode="prepend" binding="strong"><string>Songti SC</string></edit>
  </match>
  <match target="pattern">
    <test qual="any" name="family"><string>楷体</string></test>
    <edit name="family" mode="prepend" binding="strong"><string>Kaiti SC</string></edit>
  </match>
  <match target="pattern">
    <test qual="any" name="family"><string>KaiTi</string></test>
    <edit name="family" mode="prepend" binding="strong"><string>Kaiti SC</string></edit>
  </match>
  <match target="pattern">
    <test qual="any" name="family"><string>苹方-简</string></test>
    <edit name="family" mode="prepend" binding="strong"><string>PingFang SC</string></edit>
  </match>
  <match target="pattern">
    <test qual="any" name="family"><string>Microsoft YaHei UI</string></test>
    <edit name="family" mode="prepend" binding="strong"><string>Microsoft YaHei</string></edit>
  </match>
  <match target="pattern">
    <test qual="any" name="family"><string>微软雅黑 Light</string></test>
    <edit name="family" mode="prepend" binding="strong"><string>Source Han Sans CN</string></edit>
  </match>
  <match target="pattern">
    <edit name="family" mode="append_last" binding="weak">
      <string>Source Han Sans CN</string>
      <string>PingFang SC</string>
      <string>Hiragino Sans GB</string>
    </edit>
  </match>
</fontconfig>
""",
                encoding="utf-8",
            )
        if not fonts_dir.exists():
            fonts_dir.symlink_to(shared_fonts_dir)
        run_env["FONTCONFIG_FILE"] = str(fc_conf)
    return lo_profile, run_env


def _convert_pptx_via_libreoffice(soffice: str, pptx_path: Path, out_dir: Path) -> Optional[Path]:
    """Convert PPTX to PDF via headless LibreOffice with macOS fonts + CJK Fontconfig fallback."""
    lo_profile, run_env = _build_libreoffice_env(out_dir, profile_name=f"lo_pdf_{pptx_path.stem}")
    source_pptx = _prepare_pptx_for_libreoffice(pptx_path, out_dir)
    subprocess.run(
        [
            soffice,
            f"-env:UserInstallation={lo_profile.as_uri()}",
            "--headless",
            "--convert-to",
            "pdf",
            "--outdir",
            str(out_dir),
            str(source_pptx),
        ],
        check=True,
        capture_output=True,
        timeout=90,
        env=run_env,
    )
    converted = out_dir / f"{source_pptx.stem}.pdf"
    return converted if converted.is_file() else None


def _find_dangling_svg_bitmap_refs(svg_text: str) -> List[str]:
    """Detect upstream LibreOffice SVG export bug where <use xlink:href='#bitmap(...)'> omits the target id."""
    uses = set(re.findall(r'(?:xlink:)?href="#(bitmap\([^"]+\))"', svg_text))
    if not uses:
        return []
    defined = set(re.findall(r'id="(bitmap\([^"]+\))"', svg_text))
    return sorted(uses - defined)


def _export_pptx_svg_smil(
    soffice: str,
    pptx_path: Path,
    dst_svg: Path,
    tmp_dir: Path,
    expected_slides: int,
) -> Optional[Path]:
    """Export PPTX to LibreOffice interactive SVG+SMIL presentation preserving native animations & transitions."""
    lo_profile, run_env = _build_libreoffice_env(tmp_dir, profile_name=f"lo_svg_{pptx_path.stem}")
    source_pptx = _prepare_pptx_for_libreoffice(pptx_path, tmp_dir)
    svg_out_dir = tmp_dir / "svg_out"
    svg_out_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            soffice,
            f"-env:UserInstallation={lo_profile.as_uri()}",
            "--headless",
            "--convert-to",
            "svg:impress_svg_Export",
            "--outdir",
            str(svg_out_dir),
            str(source_pptx),
        ],
        check=True,
        capture_output=True,
        timeout=90,
        env=run_env,
    )
    exported = svg_out_dir / f"{source_pptx.stem}.svg"
    if not exported.is_file() or exported.stat().st_size < 4096:
        return None
    head_check = exported.read_text(encoding="utf-8", errors="replace")
    if "function SlideShow(" not in head_check or head_check.count('class="Slide"') < expected_slides:
        return None
    # Reject SVGs with LibreOffice's dangling #bitmap(...) dedup bug so backgrounds/logos never vanish
    if _find_dangling_svg_bitmap_refs(head_check):
        return None
    dst_svg.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(exported, dst_svg)
    return dst_svg


def _convert_pptx_via_keynote(pptx_path: Path, out_pdf: Path) -> bool:
    """Use macOS Keynote AppleScript headless export when Keynote is installed."""
    if sys.platform != "darwin" or not Path("/Applications/Keynote.app").exists():
        return False
    script = (
        f'tell application "Keynote"\n'
        f'  set doc to open POSIX file "{pptx_path}"\n'
        f'  export doc to POSIX file "{out_pdf}" as PDF\n'
        f'  close doc saving no\n'
        f'end tell\n'
    )
    try:
        res = subprocess.run(["osascript", "-e", script], capture_output=True, timeout=60)
        return res.returncode == 0 and out_pdf.is_file()
    except (OSError, subprocess.SubprocessError):
        return False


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
    slide_elements_list: List[List[dict]] = []
    slide_used_ocr: List[bool] = []
    slide_transitions: List[Tuple[str, Optional[int]]] = []
    slide_click_counts: List[int] = []
    slide_step_pngs: Dict[int, List[Path]] = {}
    slide_pngs: List[Path] = []
    svg_deck_rel = ""
    approximate_render = False
    render_method = "pdf"

    if ext == ".pdf":
        render_method = "pdf"
        slide_pngs = _render_pdf_pages_to_png(deck_path, slides_out_dir)
        doc = fitz.open(deck_path)
        try:
            for idx, page in enumerate(doc):
                pw = max(float(page.rect.width), 1.0)
                ph = max(float(page.rect.height), 1.0)
                blocks = page.get_text("blocks") or []
                elements: List[dict] = []
                lines: List[str] = []
                for blk in sorted(blocks, key=lambda b: (round(b[1], 1), round(b[0], 1))):
                    if len(blk) < 5:
                        continue
                    txt = re.sub(r"\s+", " ", str(blk[4])).strip()
                    if not txt:
                        continue
                    lines.append(txt)
                    bbox = _clamp_bbox(
                        (float(blk[0]) / pw) * 100.0,
                        (float(blk[1]) / ph) * 100.0,
                        ((float(blk[2]) - float(blk[0])) / pw) * 100.0,
                        ((float(blk[3]) - float(blk[1])) / ph) * 100.0,
                    )
                    elements.append(
                        {
                            "id": f"el_{len(elements) + 1:02d}",
                            "kind": "title" if len(elements) == 0 else "text",
                            "text": txt[:400],
                            "bbox": bbox,
                        }
                    )

                used_ocr = False
                if len("".join(lines)) < 4 and idx < len(slide_pngs):
                    ocr_blocks = ocr_image_offline(slide_pngs[idx])
                    if ocr_blocks:
                        used_ocr = True
                        lines = [str(b["text"]) for b in ocr_blocks]
                        elements = [
                            {
                                "id": f"el_{i:02d}",
                                "kind": "title" if i == 1 else "text",
                                "text": str(b["text"])[:400],
                                "bbox": b["bbox"],
                            }
                            for i, b in enumerate(ocr_blocks, start=1)
                        ]

                raw_title = lines[0] if lines else ""
                body = lines[1:] if len(lines) > 1 else []
                slide_texts.append((raw_title, body, ""))
                slide_elements_list.append(elements)
                slide_used_ocr.append(used_ocr)
                slide_transitions.append(("auto", None))
                slide_click_counts.append(0)
        finally:
            doc.close()
    elif ext == ".pptx":
        prs = Presentation(str(deck_path))
        expected_slides = len(prs.slides)
        if expected_slides == 0:
            raise ValueError(f"PPTX 课件没有任何幻灯片页: {deck_path}")
        sw = float(prs.slide_width or 12192000)
        sh = float(prs.slide_height or 6858000)
        slide_step_hidden_sets: List[List[set[str]]] = []
        has_any_xml_anim = False
        for slide in prs.slides:
            raw_title = ""
            if slide.shapes.title and slide.shapes.title.text.strip():
                raw_title = slide.shapes.title.text.strip()
            body: List[str] = []
            for shp in _iter_leaf_shapes(slide.shapes):
                if slide.shapes.title is not None and shp == slide.shapes.title:
                    continue
                if getattr(shp, "has_chart", False):
                    chart_desc = _extract_chart_summary(shp)
                    if chart_desc:
                        body.append(chart_desc)
                elif getattr(shp, "has_text_frame", False):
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
            slide_elements_list.append(_extract_pptx_slide_elements(slide.shapes, sw, sh, slide.shapes.title))
            slide_used_ocr.append(False)
            slide_xml_bytes = slide.part.blob
            slide_transitions.append(_parse_pptx_transition(slide_xml_bytes))
            slide_step_hidden_sets.append(_extract_pptx_click_step_hidden_sets(slide_xml_bytes))
            slide_click_counts.append(_count_pptx_click_effects(slide_xml_bytes))
            if _has_any_pptx_animation(slide_xml_bytes):
                has_any_xml_anim = True

        has_click_animations = any(len(states) > 1 for states in slide_step_hidden_sets)
        # Only activate SVG+SMIL engine when slides actually contain element animations.
        # Transition-only decks stay on 100%-fidelity PDF PNGs + zero-black dual-layer stage transitions.
        has_any_svg_motion = has_any_xml_anim or has_click_animations
        companion_pdf = deck_path.with_suffix(".pdf")
        soffice = shutil.which("soffice") or shutil.which("libreoffice")
        if companion_pdf.exists():
            try:
                if _pdf_page_count(companion_pdf) == expected_slides:
                    slide_pngs = _render_pdf_pages_to_png(companion_pdf, slides_out_dir)
                    render_method = "companion_pdf"
            except Exception:
                slide_pngs = []
        if not slide_pngs and soffice:
            try:
                with tempfile.TemporaryDirectory() as tmp_pdf_dir:
                    tmp_dir = Path(tmp_pdf_dir)
                    # Remove any stale SVG deck from prior ingests before attempting export
                    dst_svg = slides_out_dir / "deck_animated.svg"
                    dst_svg.unlink(missing_ok=True)
                    # Try LibreOffice SVG+SMIL interactive export whenever native animations exist
                    if has_any_svg_motion:
                        try:
                            exported_svg = _export_pptx_svg_smil(
                                soffice, deck_path, dst_svg, tmp_dir, expected_slides
                            )
                            if exported_svg:
                                svg_deck_rel = exported_svg.relative_to(project_dir).as_posix()
                        except Exception:
                            svg_deck_rel = ""

                    if has_click_animations:
                        unrolled_pptx, page_map = _unroll_pptx_animation_steps(
                            deck_path, slide_step_hidden_sets, tmp_dir
                        )
                        converted = _convert_pptx_via_libreoffice(soffice, unrolled_pptx, tmp_dir)
                        if converted and _pdf_page_count(converted) == len(page_map):
                            slide_pngs, slide_step_pngs = _render_unrolled_pdf_pages_to_png(
                                converted, page_map, slides_out_dir
                            )
                            render_method = "libreoffice_svg_smil" if svg_deck_rel else "libreoffice_animated_steps"
                    if not slide_pngs:
                        converted = _convert_pptx_via_libreoffice(soffice, deck_path, tmp_dir)
                        if converted and _pdf_page_count(converted) == expected_slides:
                            missing_cjk_pages = _check_pdf_cjk_font_health(converted, slide_texts)
                            if missing_cjk_pages:
                                page_str = ", ".join(str(p) for p in missing_cjk_pages[:8])
                                warnings.warn(
                                    f"检测到第 {page_str} 页导出的 PDF 未嵌入中文字体，可能存在字体缺失或方框风险；"
                                    "建议在 macOS「字体册」安装对应字体，或从 WPS 导出同名 PDF 导入。",
                                    UserWarning,
                                    stacklevel=2,
                                )
                            slide_pngs = _render_pdf_pages_to_png(converted, slides_out_dir)
                            render_method = "libreoffice_svg_smil" if svg_deck_rel else "libreoffice"
            except Exception:
                slide_pngs = []
        if not slide_pngs:
            try:
                with tempfile.TemporaryDirectory() as tmp_kn_dir:
                    kn_pdf = Path(tmp_kn_dir) / f"{deck_path.stem}.pdf"
                    if _convert_pptx_via_keynote(deck_path, kn_pdf) and _pdf_page_count(kn_pdf) == expected_slides:
                        slide_pngs = _render_pdf_pages_to_png(kn_pdf, slides_out_dir)
                        render_method = "keynote"
            except Exception:
                slide_pngs = []
        if not slide_pngs:
            approximate_render = True
            render_method = "approximate_html"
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
    structure_slides: List[dict] = []
    context_md_lines = [
        f"# PPT 原画直录导入摘要：`{deck_path.name}`",
        "",
        f"- 总页数：**{len(slide_pngs)} 页**",
        f"- 画面渲染方式：`{render_method}`",
        "- 画面模式：**模式 A（原版 PPT 全屏铺满直录 `slide_deck` + 底部悬浮同步字幕，可选切回 88% 安全防遮挡构图）**",
        "",
    ]
    if approximate_render:
        context_md_lines.insert(4, "- 注意：本次采用简化重绘，画面可能与原 PPT 不同；建议提供同名 PDF。")

    for idx, (png_path, (raw_title, body_items, notes), elements, used_ocr) in enumerate(
        zip(slide_pngs, slide_texts, slide_elements_list, slide_used_ocr), start=1
    ):
        display_title = raw_title or f"第 {idx} 页"
        rel_png = png_path.relative_to(project_dir).as_posix()
        step_paths = slide_step_pngs.get(idx, [png_path])
        step_rels = [p.relative_to(project_dir).as_posix() for p in step_paths]
        tr_style, tr_ms = slide_transitions[idx - 1] if idx - 1 < len(slide_transitions) else ("auto", None)
        note_sentences = split_into_spoken_sentences(notes) if notes else []
        has_notes = bool(note_sentences)
        if has_notes:
            sentences = note_sentences
            source_tag = "来自 PPT 原生演讲者备注"
        else:
            merged = _build_fallback_draft_text(raw_title, body_items)
            sentences = split_into_spoken_sentences(merged) if merged else [f"下面来看第 {idx} 页内容。"]
            source_tag = (
                "本页为图片型 PDF，已通过 macOS 原生离线 OCR 提取文字生成初稿"
                if used_ocr
                else "本页无备注，已根据页面文字/图表提取初稿（支持一键生成课程讲解稿）"
            )

        if not sentences:
            sentences = [f"下面来看第 {idx} 页内容。"]

        scene_id = f"s{idx:02d}"
        spoken_lines = [SpokenLine(text=s) for s in sentences]
        click_cnt = slide_click_counts[idx - 1] if idx - 1 < len(slide_click_counts) else 0
        scene_beats = _distribute_lines_across_steps(
            spoken_lines,
            step_rels,
            svg_effect_count=click_cnt if svg_deck_rel else 0,
        )
        scene = Scene(
            id=scene_id,
            template="slide_deck",
            title=display_title,
            slide_image=rel_png,
            svg_deck=svg_deck_rel,
            svg_slide_index=(idx - 1) if svg_deck_rel else None,
            svg_effect_count=click_cnt if svg_deck_rel else 0,
            framing="full",
            transition=tr_style,
            transition_ms=tr_ms,
            beats=scene_beats,
        )
        scenes.append(scene)
        structure_slides.append(
            {
                "scene_id": scene_id,
                "slide_index": idx,
                "slide_image": rel_png,
                "svg_deck": svg_deck_rel,
                "svg_effect_count": click_cnt if svg_deck_rel else 0,
                "step_images": step_rels if len(step_rels) > 1 else [],
                "transition": tr_style,
                "transition_ms": tr_ms,
                "title": display_title,
                "has_notes": has_notes,
                "notes": notes,
                "used_ocr": used_ocr,
                "elements": elements,
            }
        )
        context_md_lines.extend(
            [
                f"## 第 {idx:02d} 页：{display_title}",
                f"- 页面画布：`{rel_png}`",
                f"- 讲稿来源：{source_tag}",
                f"- 解析元素数：{len(elements)} 个（含精确坐标）",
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
    structure_path = project_dir / "work" / "ppt_structure.json"
    structure_path.parent.mkdir(parents=True, exist_ok=True)
    structure_path.write_text(
        json.dumps(
            {
                "source_file": deck_path.name,
                "render_method": render_method,
                "approximate_render": approximate_render,
                "slides": structure_slides,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (project_dir / "ingested_context.md").write_text("\n".join(context_md_lines), encoding="utf-8")
    save_script(script, project_dir / "script.yaml")
    try:
        from factory.project_manifest import record_ppt_baseline

        record_ppt_baseline(project_dir, script)
    except Exception:
        pass
    return script
