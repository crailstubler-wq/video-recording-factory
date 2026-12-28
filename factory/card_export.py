from __future__ import annotations

import fcntl
import os
import shutil
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

from playwright.sync_api import sync_playwright

from factory.project_manifest import _atomic_write_json
from factory.schema import Scene, VideoScript, load_script

from factory.stage_gate import (
    _inspect_script,
    delivery_file_signature,
    delivery_source_snapshot,
    inspect_cards_delivery,
    script_hashes,
)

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


def _render_cards(
    project_dir: Path,
    stage_index: Path,
    script: VideoScript,
    cards_dir: Path,
    aspect: str,
    check_cancelled: Callable[[], None] | None,
) -> List[Path]:
    width, height, stage_aspect = ASPECT_DIMENSIONS[aspect]
    total_scenes = len(script.scenes)
    launch_kwargs: dict = {
        "headless": True,
        "args": ["--allow-file-access-from-files"],
    }
    if CHROME_MAC_PATH.exists():
        launch_kwargs["executable_path"] = str(CHROME_MAC_PATH)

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
                if check_cancelled is not None:
                    check_cancelled()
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
                page.screenshot(path=str(dst), type="png", animations="disabled")
                exported_abs.append(dst)
        finally:
            browser.close()
    return exported_abs


@dataclass
class PreparedCards:
    directory: tempfile.TemporaryDirectory
    project_dir: Path
    project_inode: int
    record: Dict[str, Any]
    results: Dict[str, Any]


def prepare_knowledge_cards(
    project_dir: Path,
    stage_dir: Path,
    *,
    aspect: str = "3:4",
    check_cancelled: Callable[[], None] | None = None,
) -> PreparedCards:
    if aspect not in ASPECT_DIMENSIONS:
        supported = ", ".join(ASPECT_DIMENSIONS.keys())
        raise ValueError(f"不支持的图文卡画幅 '{aspect}'，仅支持: {supported}")
    project_dir = Path(project_dir).resolve()
    project_inode = project_dir.stat().st_ino
    stage_index = Path(stage_dir).resolve() / "index.html"
    if not stage_index.is_file():
        raise FileNotFoundError(f"未找到舞台页面: {stage_index}")

    sources, _ = delivery_source_snapshot(project_dir)
    script = load_script(project_dir / "script.yaml")
    script_hash, _ = script_hashes(script.model_dump())
    directory = tempfile.TemporaryDirectory(prefix="factory-cards-")
    try:
        staging = Path(directory.name)
        cards_dir = staging / "cards"
        cards_dir.mkdir()
        cards = _render_cards(project_dir, stage_index, script, cards_dir, aspect, check_cancelled)
        cover = staging / "cover.png"
        shutil.copy2(cards[0], cover)
        zip_path = staging / "cards_pack.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as pack:
            pack.write(cover, arcname="cover.png")
            for path in cards:
                if check_cancelled is not None:
                    check_cancelled()
                pack.write(path, arcname=f"cards/{path.name}")
        width, height, _ = ASPECT_DIMENSIONS[aspect]
        return PreparedCards(directory, project_dir, project_inode, {
            "aspect": aspect,
            "script_hash": script_hash,
            "sources": sources,
            "zip_signature": list(delivery_file_signature(zip_path)),
        }, {
            "aspect": aspect,
            "width": width,
            "height": height,
            "cover_path": "output/cover.png",
            "cards": [f"output/cards/{path.name}" for path in cards],
            "zip_path": "output/cards_pack.zip",
            "count": len(cards),
        })
    except BaseException:
        directory.cleanup()
        raise


def publish_knowledge_cards(prepared: PreparedCards) -> Dict[str, Any]:
    project_dir = prepared.project_dir
    staging = Path(prepared.directory.name)
    result = prepared.results
    try:
        if project_dir.stat().st_ino != prepared.project_inode:
            raise FileNotFoundError("图文卡导出期间作品已被替换")
        # Keep publication of the preview files, ZIP and its version record ordered.
        with (project_dir / ".cards-export.lock").open("a+b") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            if project_dir.stat().st_ino != prepared.project_inode:
                raise FileNotFoundError("图文卡导出期间作品已被替换")
            for rel in (*result["cards"], result["cover_path"], result["zip_path"]):
                _atomic_copy(staging / Path(rel).relative_to("output"), project_dir / rel)
            cards_dir = project_dir / "output" / "cards"
            names = {Path(rel).name for rel in result["cards"]}
            for extra in cards_dir.glob("card_*.png"):
                if extra.name not in names:
                    extra.unlink(missing_ok=True)
            _atomic_write_json(project_dir / "work" / "cards_delivery.json", prepared.record)
            _, _, script_hash, _ = _inspect_script(project_dir)
            source_hash, _ = delivery_source_snapshot(project_dir)
            result.update(inspect_cards_delivery(project_dir, script_hash, source_hash))
        return result
    finally:
        prepared.directory.cleanup()


def export_knowledge_cards(
    project_dir: Path,
    stage_dir: Path,
    *,
    aspect: str = "3:4",
) -> Dict[str, Any]:
    """Render and publish subtitle-free cards, a cover and the downloadable ZIP."""
    return publish_knowledge_cards(prepare_knowledge_cards(project_dir, stage_dir, aspect=aspect))
