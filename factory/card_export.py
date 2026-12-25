from __future__ import annotations

import os
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

from playwright.sync_api import sync_playwright

from factory.schema import Scene, VideoScript, load_script

CHROME_MAC_PATH = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")

ASPECT_DIMENSIONS: Dict[str, Tuple[int, int, str]] = {
    "3:4": (1080, 1440, "9:16"),
    "9:16": (1080, 1920, "9:16"),
    "16:9": (1920, 1080, "16:9"),
}


def _to_asset_uri(val: str, project_dir: Path) -> str:
    if val and not val.startswith(("http://", "https://", "file://", "data:")):
        candidate = (project_dir / val).resolve()
        if candidate.exists():
            return candidate.as_uri()
    return val


def _prepare_scene_dict(scene: Scene, project_dir: Path) -> dict:
    data = scene.model_dump()
    for field in ("slide_image", "media_path", "slide_video", "svg_deck"):
        val = data.get(field, "")
        if val:
            data[field] = _to_asset_uri(val, project_dir)
    for beat in data.get("beats") or []:
        if beat.get("slide_image"):
            beat["slide_image"] = _to_asset_uri(beat["slide_image"], project_dir)
    return data


def _build_steady_timeline(scene: Scene, scene_index: int) -> dict:
    beats_raw = scene.beats or []
    lead_ms = 200
    beat_span_ms = 900
    beats = []
    for i, b in enumerate(beats_raw):
        start_ms = lead_ms + i * beat_span_ms
        end_ms = start_ms + beat_span_ms - 50
        beats.append(
            {
                "beat_id": b.id,
                "beat_index": i,
                "reveal_index": b.reveal_index,
                "spotlight": b.spotlight.model_dump() if b.spotlight else None,
                "highlight_lines": list(b.highlight_lines or []),
                "local_start_ms": start_ms,
                "local_end_ms": end_ms,
                "anim_end_ms": start_ms + 420,
            }
        )
    duration_ms = max(2400, lead_ms + len(beats) * beat_span_ms + 400)
    return {
        "scene_id": scene.id,
        "scene_index": scene_index,
        "duration_ms": duration_ms,
        "beats": beats,
        "subtitles": [],
    }


def _atomic_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=dst.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        shutil.copy2(src, tmp_path)
        os.replace(tmp_path, dst)
    finally:
        tmp_path.unlink(missing_ok=True)


def export_knowledge_cards(
    project_dir: Path,
    stage_dir: Path,
    *,
    aspect: str = "3:4",
) -> Dict[str, Any]:
    """Render clean subtitle-free knowledge card PNGs, cover.png, and cards_pack.zip."""
    if aspect not in ASPECT_DIMENSIONS:
        supported = ", ".join(ASPECT_DIMENSIONS.keys())
        raise ValueError(f"不支持的图文卡画幅 '{aspect}'，仅支持: {supported}")

    project_dir = Path(project_dir).resolve()
    stage_dir = Path(stage_dir).resolve()
    script_path = project_dir / "script.yaml"
    if not script_path.is_file():
        raise FileNotFoundError(f"未找到项目脚本: {script_path}")

    stage_index = stage_dir / "index.html"
    if not stage_index.is_file():
        raise FileNotFoundError(f"未找到舞台页面: {stage_index}")

    width, height, stage_aspect = ASPECT_DIMENSIONS[aspect]
    script: VideoScript = load_script(script_path)
    total_scenes = len(script.scenes)

    output_dir = project_dir / "output"
    cards_dir = output_dir / "cards"
    cards_dir.mkdir(parents=True, exist_ok=True)
    for old_png in cards_dir.glob("card_*.png"):
        old_png.unlink(missing_ok=True)

    launch_kwargs: dict = {
        "headless": True,
        "args": ["--allow-file-access-from-files"],
    }
    if CHROME_MAC_PATH.exists():
        launch_kwargs["executable_path"] = str(CHROME_MAC_PATH)

    exported_rel: List[str] = []
    exported_abs: List[Path] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(**launch_kwargs)
        try:
            page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
            page.goto(stage_index.as_uri(), wait_until="load")
            page.evaluate(
                "cfg => window.__setupStage(cfg)",
                {
                    "width": width,
                    "height": height,
                    "aspect_ratio": stage_aspect,
                    "theme": script.meta.theme,
                    "burn_subtitles": False,
                    "total_scenes": total_scenes,
                },
            )
            if aspect == "3:4":
                page.add_style_tag(
                    content="""
                    #stage-root { width: 1080px !important; height: 1440px !important; }
                    body.aspect-9-16 #scene-canvas { top: 88px !important; bottom: 88px !important; left: 74px !important; right: 74px !important; }
                    body.theme-editorial-paper.aspect-9-16 #scene-canvas { top: 96px !important; bottom: 96px !important; left: 82px !important; right: 82px !important; }
                    body.theme-editorial-paper.aspect-9-16 #stage-root::after { inset: 38px 34px !important; }
                    body.theme-blueprint-tech.aspect-9-16 #stage-root::after { inset: 36px 32px !important; }
                    """
                )

            for idx, scene in enumerate(script.scenes):
                sc_dict = _prepare_scene_dict(scene, project_dir)
                tl_dict = _build_steady_timeline(scene, idx)
                page.evaluate(
                    "args => window.__loadScene(args.scene, args.tl, args.idx)",
                    {"scene": sc_dict, "tl": tl_dict, "idx": idx},
                )
                page.evaluate(
                    """async () => {
                        await Promise.all(Array.from(document.images, async img => {
                            if (!img.getAttribute('src')) return;
                            try { await img.decode(); } catch (_) {}
                        }));
                    }"""
                )
                seek_ms = max(0, int(tl_dict["duration_ms"]) - 100)
                page.evaluate("ms => window.__seek(ms)", seek_ms)

                card_name = f"card_{idx + 1:02d}.png"
                dst = cards_dir / card_name
                fd, tmp_name = tempfile.mkstemp(prefix=f".{card_name}.", suffix=".tmp.png", dir=cards_dir)
                os.close(fd)
                tmp_png = Path(tmp_name)
                try:
                    page.screenshot(path=str(tmp_png), type="png", animations="disabled")
                    os.replace(tmp_png, dst)
                finally:
                    tmp_png.unlink(missing_ok=True)
                exported_abs.append(dst)
                exported_rel.append(f"output/cards/{card_name}")
        finally:
            browser.close()

    cover_dst = output_dir / "cover.png"
    if exported_abs:
        _atomic_copy(exported_abs[0], cover_dst)

    zip_dst = output_dir / "cards_pack.zip"
    fd, tmp_zip_name = tempfile.mkstemp(prefix=".cards_pack.", suffix=".tmp", dir=output_dir)
    os.close(fd)
    tmp_zip = Path(tmp_zip_name)
    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            if cover_dst.is_file():
                zf.write(cover_dst, arcname="cover.png")
            for p in exported_abs:
                zf.write(p, arcname=f"cards/{p.name}")
        os.replace(tmp_zip, zip_dst)
    finally:
        tmp_zip.unlink(missing_ok=True)

    return {
        "aspect": aspect,
        "width": width,
        "height": height,
        "cover_path": "output/cover.png",
        "cards": exported_rel,
        "zip_path": "output/cards_pack.zip",
        "count": len(exported_rel),
    }
