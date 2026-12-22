from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
from urllib.parse import unquote, urlparse
from pathlib import Path
from typing import Dict, List, Optional

from playwright.sync_api import Page, sync_playwright

from factory.schema import Scene, SceneTimeline, TimelineManifest, VideoScript

CHROME_MAC_PATH = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
_VT_AVAILABLE: Optional[bool] = None


def supports_videotoolbox() -> bool:
    global _VT_AVAILABLE
    if _VT_AVAILABLE is not None:
        return _VT_AVAILABLE
    res = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=160x90:d=0.1",
            "-c:v",
            "h264_videotoolbox",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
    )
    _VT_AVAILABLE = res.returncode == 0
    return _VT_AVAILABLE


def is_frame_active(frame_idx: int, fps: int, scene_tl: SceneTimeline, total_scenes: int = 1) -> bool:
    """Returns True if visual animation or subtitle state can change on this frame; False when pixel-identical to frame_idx - 1."""
    if frame_idx <= 0:
        return True
    t_ms = (frame_idx * 1000.0) / fps
    prev_ms = ((frame_idx - 1) * 1000.0) / fps
    frame_step_ms = (1000.0 / fps) + 2.0
    dur = scene_tl.duration_ms

    # Scene fade-in (first 260ms) and fade-out (last 220ms)
    if t_ms <= 260.0 or t_ms >= max(0.0, dur - 220.0):
        return True

    # Beat entrance animation windows
    for b in scene_tl.beats:
        if prev_ms < b.local_end_ms <= t_ms:
            return True
        if (b.local_start_ms - frame_step_ms) <= t_ms <= (max(b.anim_end_ms, b.local_start_ms + 340) + frame_step_ms):
            return True

    # Subtitle boundary transitions (frame where a subtitle appears, changes, or hides)
    for s in scene_tl.subtitles:
        if prev_ms < s.local_start_ms <= t_ms:
            return True
        if prev_ms < s.local_end_ms <= t_ms:
            return True

    return False


def _resolve_scene_asset_uris(scene: Scene, project_dir: Path) -> dict:
    data = scene.model_dump()
    for field in ("slide_image", "media_path"):
        val = data.get(field, "")
        if val and not val.startswith(("http://", "https://", "file://", "data:")):
            candidate = (project_dir / val).resolve()
            if candidate.exists():
                data[field] = candidate.as_uri()
    return data


def _scene_cache_hash(
    scene_dict: dict,
    scene_tl: SceneTimeline,
    meta_dict: dict,
    burn_subtitles: bool,
    total_scenes: int,
    stage_digest: str = "",
    asset_digest: str = "",
    encoder: str = "",
) -> str:
    payload = json.dumps(
        {
            "scene": scene_dict,
            "tl": scene_tl.model_dump(),
            "aspect": meta_dict["aspect_ratio"],
            "fps": meta_dict["fps"],
            "theme": meta_dict["theme"],
            "burn": burn_subtitles,
            "scene_index": scene_tl.scene_index,
            "total_scenes": total_scenes,
            "stage_digest": stage_digest,
            "asset_digest": asset_digest,
            "encoder": encoder,
            "renderer_version": 4,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]


def _render_single_scene_slice(
    page: Page,
    scene_dict: dict,
    scene_tl: SceneTimeline,
    width: int,
    height: int,
    fps: int,
    out_mp4: Path,
    total_scenes: int = 1,
    encoder: str = "libx264",
) -> None:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    tmp_mp4 = out_mp4.with_suffix(".tmp.mp4")

    encoder_args = (
        ["-c:v", "h264_videotoolbox", "-b:v", "8M"]
        if encoder == "h264_videotoolbox"
        else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18"]
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "-r",
        str(fps),
        "-i",
        "-",
        *encoder_args,
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(fps),
        "-frames:v",
        str(scene_tl.frame_count),
        str(tmp_mp4),
    ]

    page.evaluate(
        "args => window.__loadScene(args.scene, args.tl, args.idx)",
        {"scene": scene_dict, "tl": scene_tl.model_dump(), "idx": scene_tl.scene_index},
    )
    # `complete` is also true for broken images. Decode every image and
    # reject zero-sized resources before starting ffmpeg or taking frame 0.
    image_errors = page.evaluate("""async () => {
        const results = await Promise.all(Array.from(document.images, async img => {
            const src = img.currentSrc || img.src || img.getAttribute('src') || '(空图片地址)';
            try {
                await img.decode();
            } catch (error) {
                return `${src}: 图片解码失败 (${error.message || error})`;
            }
            if (!img.naturalWidth || !img.naturalHeight) {
                return `${src}: 图片尺寸无效 (${img.naturalWidth}x${img.naturalHeight})`;
            }
            return null;
        }));
        return results.filter(Boolean);
    }""")
    if image_errors:
        raise ValueError(f"场景 {scene_tl.scene_id} 图片加载失败: {'; '.join(image_errors)}")

    errors = tempfile.TemporaryFile()
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=errors)
    assert proc.stdin is not None
    last_jpeg: bytes = b""
    mid_frame = max(0, min(scene_tl.frame_count - 1, int(scene_tl.frame_count * 0.55)))
    layout_audit: Optional[dict] = None

    try:
        for f_idx in range(scene_tl.frame_count):
            if f_idx == 0 or is_frame_active(f_idx, fps, scene_tl, total_scenes) or not last_jpeg:
                t_ms = (f_idx * 1000.0) / fps
                page.evaluate("ms => window.__seek(ms)", t_ms)
                last_jpeg = page.screenshot(type="jpeg", quality=94)
            if f_idx == mid_frame:
                layout_audit = page.evaluate(
                    "() => typeof window.__auditLayout === 'function' ? window.__auditLayout() : null"
                )
            proc.stdin.write(last_jpeg)
        proc.stdin.close()
        ret = proc.wait()
        errors.seek(0)
        stderr_bytes = errors.read()
        if ret != 0:
            raise RuntimeError(f"FFmpeg 场景切片编码失败 ({out_mp4.name}): {stderr_bytes.decode('utf-8', 'replace')}")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        errors.close()
        if proc.returncode != 0:
            tmp_mp4.unlink(missing_ok=True)

    tmp_mp4.replace(out_mp4)
    return layout_audit


def _files_digest(paths: List[Path], root: Path) -> str:
    h = hashlib.sha256()
    for path in sorted(paths):
        h.update(str(path.relative_to(root)).encode())
        h.update(b"\0")
        h.update(path.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


def _asset_digest(scene_dict: dict) -> str | None:
    h = hashlib.sha256()
    for field in ("slide_image", "media_path"):
        value = scene_dict.get(field, "")
        if not value or value.startswith("data:"):
            continue
        parsed = urlparse(value)
        if parsed.scheme in ("http", "https"):
            return None  # Remote content can change without its URL changing.
        path = Path(unquote(parsed.path)) if parsed.scheme == "file" else Path(value)
        if not path.is_file():
            raise FileNotFoundError(f"场景素材不存在: {value}")
        h.update(field.encode())
        h.update(path.read_bytes())
    return h.hexdigest()


def _cached_slice_valid(path: Path, frames: int, width: int, height: int, fps: int) -> bool:
    if not path.is_file() or path.stat().st_size <= 512:
        return False
    try:
        output = subprocess.check_output(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=codec_name,width,height,nb_frames,avg_frame_rate", "-of", "json", str(path)],
            text=True, stderr=subprocess.DEVNULL,
        )
        stream = json.loads(output)["streams"][0]
        numerator, denominator = map(int, stream["avg_frame_rate"].split("/"))
        return (stream["codec_name"] == "h264" and int(stream["width"]) == width
                and int(stream["height"]) == height and int(stream["nb_frames"]) == frames
                and denominator > 0 and numerator == fps * denominator)
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError):
        return False


def render_all_scenes(
    script: VideoScript,
    manifest: TimelineManifest,
    project_dir: Path,
    stage_dir: Path,
    include_clean: bool = True,
    *,
    _force_software: bool = False,
) -> Dict[str, List[Path]]:
    project_dir, stage_dir = Path(project_dir), Path(stage_dir)
    width, height = script.meta.dimensions
    if (manifest.fps, manifest.width, manifest.height) != (script.meta.fps, width, height):
        raise ValueError("脚本和时间轴的帧率或分辨率不一致")
    if len(script.scenes) != len(manifest.scenes) or any(
        scene.id != tl.scene_id or tl.scene_index != i or tl.frame_count <= 0
        for i, (scene, tl) in enumerate(zip(script.scenes, manifest.scenes))
    ):
        raise ValueError("脚本与时间轴场景不匹配")
    fps = script.meta.fps
    slices_dir = project_dir / "work" / "scenes_video"
    slices_dir.mkdir(parents=True, exist_ok=True)

    stage_index = (stage_dir / "index.html").resolve()
    stage_digest = _files_digest([p for p in stage_dir.rglob("*") if p.is_file()], stage_dir)
    meta_dict = script.meta.model_dump()
    encoder = "h264_videotoolbox" if not _force_software and supports_videotoolbox() else "libx264"
    total_scenes = len(script.scenes)

    burned_paths: List[Path] = []
    clean_paths: List[Path] = []
    layout_audits: Dict[str, dict] = {}
    audit_path = project_dir / "work" / "layout_audit.json"
    if audit_path.is_file():
        try:
            loaded_audits = json.loads(audit_path.read_text(encoding="utf-8"))
            if isinstance(loaded_audits, dict):
                layout_audits = loaded_audits
        except (OSError, ValueError):
            layout_audits = {}

    variants = [("burned", True, burned_paths)]
    if include_clean:
        variants.append(("clean", False, clean_paths))

    launch_kwargs = {"headless": True}
    if CHROME_MAC_PATH.exists():
        launch_kwargs["executable_path"] = str(CHROME_MAC_PATH)

    with sync_playwright() as p:
        browser = p.chromium.launch(**launch_kwargs)
        page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
        page.goto(stage_index.as_uri(), wait_until="load")
        # Keep progress constant within a scene, including with older stages whose
        # __seek updates it continuously. Other stage animations remain intact.
        page.evaluate("""() => {
            let index = 0, total = 1;
            const setup = window.__setupStage, load = window.__loadScene, seek = window.__seek;
            window.__setupStage = cfg => { total = Math.max(1, cfg.total_scenes || 1); return setup(cfg); };
            window.__loadScene = (scene, tl, idx) => { index = idx || 0; return load(scene, tl, idx); };
            window.__seek = ms => {
                const result = seek(ms);
                const bar = document.getElementById('top-progress-bar');
                if (bar) bar.style.width = `${(index / total * 100).toFixed(2)}%`;
                return result;
            };
        }""")

        for tag, burn_flag, target_list in variants:
            page.evaluate(
                "cfg => window.__setupStage(cfg)",
                {
                    "width": width,
                    "height": height,
                    "aspect_ratio": script.meta.aspect_ratio,
                    "theme": script.meta.theme,
                    "burn_subtitles": burn_flag,
                    "total_scenes": total_scenes,
                },
            )
            for scene, scene_tl in zip(script.scenes, manifest.scenes):
                scene_dict = _resolve_scene_asset_uris(scene, project_dir)
                asset_digest = _asset_digest(scene_dict)
                digest = _scene_cache_hash(scene_dict, scene_tl, meta_dict, burn_flag, total_scenes, stage_digest, asset_digest or "remote", encoder)
                slice_mp4 = slices_dir / f"{scene.id}_{tag}_{digest}.mp4"
                if asset_digest is None or not _cached_slice_valid(slice_mp4, scene_tl.frame_count, width, height, fps):
                    try:
                        audit = _render_single_scene_slice(
                            page=page,
                            scene_dict=scene_dict,
                            scene_tl=scene_tl,
                            width=width,
                            height=height,
                            fps=fps,
                            out_mp4=slice_mp4,
                            total_scenes=total_scenes,
                            encoder=encoder,
                        )
                        if burn_flag and isinstance(audit, dict):
                            layout_audits[scene.id] = audit
                    except (RuntimeError, BrokenPipeError):
                        if encoder != "h264_videotoolbox":
                            raise
                        browser.close()
                        return render_all_scenes(script, manifest, project_dir, stage_dir, include_clean, _force_software=True)
                target_list.append(slice_mp4)

        browser.close()

    if layout_audits:
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        audit_path.write_text(json.dumps(layout_audits, ensure_ascii=False, indent=2), encoding="utf-8")

    return {"burned": burned_paths, "clean": clean_paths}
