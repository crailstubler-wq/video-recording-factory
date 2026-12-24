from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
from urllib.parse import unquote, urlparse
from pathlib import Path
from typing import Callable, Dict, List, Optional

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


def is_frame_active(
    frame_idx: int,
    fps: int,
    scene_tl: SceneTimeline,
    total_scenes: int = 1,
    *,
    transition_ms: int = 0,
    video_frame_count: int = 0,
) -> bool:
    """Returns True if visual animation or subtitle state can change on this frame; False when pixel-identical to frame_idx - 1."""
    if frame_idx <= 0:
        return True
    if video_frame_count > 0 and frame_idx <= video_frame_count:
        return True
    t_ms = (frame_idx * 1000.0) / fps
    prev_ms = ((frame_idx - 1) * 1000.0) / fps
    frame_step_ms = (1000.0 / fps) + 2.0

    # Scene entrance or dual-layer PPT transition window (no black fade-out at scene end)
    enter_window_ms = max(260.0, float(transition_ms) + frame_step_ms)
    if t_ms <= enter_window_ms:
        return True

    # Beat entrance / click-step crossfade windows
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


def _to_asset_uri(val: str, project_dir: Path) -> str:
    if val and not val.startswith(("http://", "https://", "file://", "data:")):
        candidate = (project_dir / val).resolve()
        if candidate.exists():
            return candidate.as_uri()
    return val


def _resolve_scene_asset_uris(scene: Scene, project_dir: Path) -> dict:
    data = scene.model_dump()
    for field in ("slide_image", "media_path", "slide_video", "svg_deck"):
        val = data.get(field, "")
        if val:
            data[field] = _to_asset_uri(val, project_dir)
    for beat in data.get("beats") or []:
        if beat.get("slide_image"):
            beat["slide_image"] = _to_asset_uri(beat["slide_image"], project_dir)
    return data


def _resolve_scene_transition(scene: Scene, meta_dict: dict) -> tuple[str, int]:
    tr_style = scene.transition if scene.transition != "auto" else meta_dict.get("transition", "fade")
    tr_ms = scene.transition_ms if scene.transition_ms is not None else int(meta_dict.get("transition_ms", 420))
    if tr_style == "none" or tr_ms <= 0:
        return "none", 0
    return str(tr_style), int(tr_ms)


def _extract_slide_video_frames(video_path: Path, project_dir: Path, fps: int, max_frames: int) -> List[Path]:
    """Decode a single-slide native animated video into cached sequential JPEGs at exact fps."""
    if not video_path.is_file():
        raise FileNotFoundError(f"单页动画视频不存在: {video_path}")
    h = hashlib.sha256()
    with video_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    cache_root = project_dir / "work" / "video_frames" / f"{h.hexdigest()[:16]}_{fps}fps"
    manifest_file = cache_root / "manifest.json"
    if manifest_file.is_file():
        try:
            meta = json.loads(manifest_file.read_text(encoding="utf-8"))
            cached = [cache_root / name for name in meta.get("frames", [])]
            if cached and all(p.is_file() for p in cached):
                return cached[:max_frames]
        except (OSError, ValueError):
            pass

    cache_root.mkdir(parents=True, exist_ok=True)
    for old in cache_root.glob("frame_*.jpg"):
        old.unlink(missing_ok=True)

    # Cap extraction at 45s per single-slide animation to stay M1 memory/disk friendly
    cap_frames = max(1, min(max_frames, fps * 45))
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(video_path),
            "-vf",
            f"fps={fps}",
            "-frames:v",
            str(cap_frames),
            "-q:v",
            "3",
            str(cache_root / "frame_%06d.jpg"),
        ],
        check=True,
    )
    frames = sorted(cache_root.glob("frame_*.jpg"))
    if not frames:
        raise RuntimeError(f"无法从动画视频中解码画面帧: {video_path.name}")
    manifest_file.write_text(
        json.dumps({"frames": [p.name for p in frames]}, ensure_ascii=False),
        encoding="utf-8",
    )
    return frames[:max_frames]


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
            "renderer_version": 7,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]


def _build_video_encoder_args(
    encoder: str,
    scene_dict: dict,
    video_frames: Optional[List[Path]] = None,
) -> List[str]:
    if encoder == "h264_videotoolbox":
        if scene_dict.get("template") == "slide_deck" and not video_frames:
            return ["-c:v", "h264_videotoolbox", "-b:v", "2800k", "-maxrate", "4500k", "-bufsize", "6000k"]
        return ["-c:v", "h264_videotoolbox", "-b:v", "5M"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18"]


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
    video_frames: Optional[List[Path]] = None,
    prev_svg_slide_index: Optional[int] = None,
) -> Optional[dict]:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    tmp_mp4 = out_mp4.with_suffix(".tmp.mp4")

    encoder_args = _build_video_encoder_args(encoder, scene_dict, video_frames)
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

    svg_active_mode = False
    svg_was_active = False
    svg_slide_idx = scene_dict.get("svg_slide_index")
    if scene_dict.get("_svg_deck_url") and svg_slide_idx is not None:
        ready = page.evaluate("() => window.__svgDeck.ensureReady(15000)")
        if ready and ready.get("ok"):
            use_native_tr = (
                prev_svg_slide_index is not None
                and scene_dict.get("_transition") != "none"
            )
            prep = page.evaluate(
                "args => window.__svgDeck.prepareSlide(args)",
                {
                    "slideIndex": int(svg_slide_idx),
                    "prevSlideIndex": prev_svg_slide_index,
                    "useNativeTransition": use_native_tr,
                },
            )
            if prep and prep.get("ok"):
                svg_active_mode = True
                svg_was_active = bool(prep.get("active"))
                if prep.get("nativeTransitionActive"):
                    # Let LibreOffice native SVG transition drive the slide change directly
                    scene_dict["_use_css_transition"] = False
                    page.evaluate("() => { if (window.__setCssTransition) window.__setCssTransition(false); }")
                    page.evaluate(
                        "args => { const s = args.scene; s._use_css_transition = false; window.__loadScene(s, args.tl, args.idx); }",
                        {"scene": scene_dict, "tl": scene_tl.model_dump(), "idx": scene_tl.scene_index},
                    )
    # `complete` is also true for broken images. Decode every image and
    # reject zero-sized resources before starting ffmpeg or taking frame 0.
    image_errors = page.evaluate("""async () => {
        const results = await Promise.all(Array.from(document.images, async img => {
            if (!img.getAttribute('src') && img.parentElement && img.parentElement.style.display === 'none') {
                return null;
            }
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
    tr_ms = (
        int(scene_dict.get("_transition_ms") or 0)
        if scene_dict.get("_prev_slide_image") and scene_dict.get("_use_css_transition", True)
        else 0
    )
    vframes = video_frames or []
    vframe_count = len(vframes)
    beat_effect_schedule: List[tuple[int, int]] = []
    if svg_active_mode:
        raw_beats = scene_dict.get("beats") or []
        for bi, b_tl in enumerate(scene_tl.beats):
            eff_idx = raw_beats[bi].get("svg_effect_index") if bi < len(raw_beats) else None
            if eff_idx is not None and int(eff_idx) > 0:
                beat_effect_schedule.append((int(b_tl.local_start_ms), int(eff_idx)))
    last_target_eff = 0
    svg_just_settled = False

    try:
        for f_idx in range(scene_tl.frame_count):
            t_ms = (f_idx * 1000.0) / fps
            target_eff = 0
            if beat_effect_schedule:
                for start_ms, eff_idx in beat_effect_schedule:
                    if t_ms >= start_ms:
                        target_eff = max(target_eff, eff_idx)

            svg_needs_tick = svg_active_mode and (
                f_idx == 0
                or svg_was_active
                or svg_just_settled
                or target_eff > last_target_eff
            )
            active = (
                f_idx == 0
                or svg_needs_tick
                or is_frame_active(
                    f_idx,
                    fps,
                    scene_tl,
                    total_scenes,
                    transition_ms=tr_ms,
                    video_frame_count=vframe_count,
                )
                or not last_jpeg
            )
            if active:
                if svg_active_mode:
                    svg_res = page.evaluate(
                        "args => window.__svgDeck.stepTo(args)",
                        {
                            "deltaMs": 0.0 if f_idx == 0 else (1000.0 / fps),
                            "targetEffects": target_eff,
                        },
                    )
                    now_active = bool(svg_res.get("active")) if isinstance(svg_res, dict) else False
                    svg_just_settled = svg_was_active and not now_active
                    svg_was_active = now_active
                    last_target_eff = max(last_target_eff, target_eff)
                if vframe_count > 0:
                    vf_idx = min(f_idx, vframe_count - 1)
                    page.evaluate("src => window.__setVideoFrame(src)", vframes[vf_idx].as_uri())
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
    asset_entries: List[tuple[str, str]] = []
    for field in ("slide_image", "media_path", "slide_video", "svg_deck", "_prev_slide_image"):
        value = scene_dict.get(field, "")
        if value:
            asset_entries.append((field, value))
    for bi, beat in enumerate(scene_dict.get("beats") or []):
        b_img = beat.get("slide_image", "")
        if b_img:
            asset_entries.append((f"beat_{bi}_slide_image", b_img))

    for field, value in asset_entries:
        if not value or value.startswith("data:"):
            continue
        parsed = urlparse(value)
        if parsed.scheme in ("http", "https"):
            return None  # Remote content can change without its URL changing.
        path = Path(unquote(parsed.path)) if parsed.scheme == "file" else Path(value)
        if not path.is_file():
            raise FileNotFoundError(f"场景素材不存在: {value}")
        h.update(field.encode())
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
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
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    check_cancelled: Optional[Callable[[], None]] = None,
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

    launch_kwargs: dict = {
        "headless": True,
        "args": ["--allow-file-access-from-files"],
    }
    if CHROME_MAC_PATH.exists():
        launch_kwargs["executable_path"] = str(CHROME_MAC_PATH)

    with sync_playwright() as p:
        browser = p.chromium.launch(**launch_kwargs)
        page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
        # Pre-intercept LibreOffice SVG SlideShow timers inside child iframes before onload fires
        if hasattr(page, "add_init_script"):
            page.add_init_script("""
              (() => {
                if (window === window.top) return;
                window.__vNow = 1000.0;
                const origSetTimeout = window.setTimeout.bind(window);
                window.setTimeout = function(fn, delay) {
                  const s = typeof fn === "string" ? fn : String(fn);
                  if (s.includes("aSlideShow.update") || s.includes("switchSlide")) return 0;
                  return origSetTimeout(fn, delay);
                };
              })();
            """)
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

        total_slices = len(variants) * total_scenes
        done_slices = 0

        for tag, burn_flag, target_list in variants:
            tag_label = "带字幕版" if burn_flag else "纯净版"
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
            prev_slide_visual_uri: str = ""
            prev_svg_deck_uri: str = ""
            prev_svg_slide_idx: Optional[int] = None
            for scene, scene_tl in zip(script.scenes, manifest.scenes):
                if check_cancelled is not None:
                    check_cancelled()
                scene_dict = _resolve_scene_asset_uris(scene, project_dir)
                video_frames: List[Path] = []
                use_svg_deck = (
                    scene.template == "slide_deck"
                    and bool(scene.svg_deck.strip())
                    and scene.svg_slide_index is not None
                    and not scene.slide_video.strip()
                )
                if use_svg_deck:
                    svg_file = (project_dir / scene.svg_deck).resolve()
                    if svg_file.is_file():
                        scene_dict["_svg_deck_url"] = svg_file.as_uri()
                    else:
                        use_svg_deck = False

                if scene.template == "slide_deck" and scene.slide_video.strip():
                    vid_path = (project_dir / scene.slide_video).resolve()
                    video_frames = _extract_slide_video_frames(vid_path, project_dir, fps, scene_tl.frame_count)
                    scene_dict["_video_frame_mode"] = True
                    if not scene_dict.get("slide_image"):
                        scene_dict["slide_image"] = video_frames[0].as_uri()

                if scene.template == "slide_deck" and prev_slide_visual_uri:
                    tr_style, tr_ms = _resolve_scene_transition(scene, meta_dict)
                    if tr_style != "none" and tr_ms > 0:
                        scene_dict["_prev_slide_image"] = prev_slide_visual_uri
                        scene_dict["_transition"] = tr_style
                        scene_dict["_transition_ms"] = tr_ms
                    else:
                        scene_dict["_transition"] = "none"
                        scene_dict["_transition_ms"] = 0

                same_svg_prev = (
                    prev_svg_slide_idx
                    if use_svg_deck and prev_svg_deck_uri == scene_dict.get("_svg_deck_url")
                    else None
                )

                asset_digest = _asset_digest(scene_dict)
                digest = _scene_cache_hash(scene_dict, scene_tl, meta_dict, burn_flag, total_scenes, stage_digest, asset_digest or "remote", encoder)
                slice_mp4 = slices_dir / f"{scene.id}_{tag}_{digest}.mp4"
                cache_hit = asset_digest is not None and _cached_slice_valid(slice_mp4, scene_tl.frame_count, width, height, fps)
                if not cache_hit:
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
                            video_frames=video_frames,
                            prev_svg_slide_index=same_svg_prev,
                        )
                        if burn_flag and isinstance(audit, dict):
                            layout_audits[scene.id] = audit
                    except (RuntimeError, BrokenPipeError):
                        if encoder != "h264_videotoolbox":
                            raise
                        browser.close()
                        return render_all_scenes(
                            script,
                            manifest,
                            project_dir,
                            stage_dir,
                            include_clean,
                            _force_software=True,
                            on_progress=on_progress,
                            check_cancelled=check_cancelled,
                        )
                done_slices += 1
                if on_progress is not None:
                    status_tag = "命中缓存" if cache_hit else "已渲染"
                    on_progress(
                        done_slices,
                        total_slices,
                        f"[2/4] 渲染进度 {done_slices}/{total_slices} · {scene.id}（{tag_label} · {status_tag}）",
                    )
                target_list.append(slice_mp4)

                # Track final visible slide frame for the next slide's zero-black dual-layer transition
                if scene.template == "slide_deck":
                    if video_frames:
                        prev_slide_visual_uri = video_frames[-1].as_uri()
                    else:
                        beat_imgs = [b.get("slide_image") for b in (scene_dict.get("beats") or []) if b.get("slide_image")]
                        prev_slide_visual_uri = beat_imgs[-1] if beat_imgs else scene_dict.get("slide_image", "")
                    if use_svg_deck:
                        prev_svg_deck_uri = scene_dict.get("_svg_deck_url", "")
                        prev_svg_slide_idx = int(scene.svg_slide_index)
                    else:
                        prev_svg_deck_uri = ""
                        prev_svg_slide_idx = None
                else:
                    prev_slide_visual_uri = ""
                    prev_svg_deck_uri = ""
                    prev_svg_slide_idx = None

        browser.close()

    if layout_audits:
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        audit_path.write_text(json.dumps(layout_audits, ensure_ascii=False, indent=2), encoding="utf-8")

    return {"burned": burned_paths, "clean": clean_paths}
