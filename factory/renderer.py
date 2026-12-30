from __future__ import annotations

from datetime import datetime, timezone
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
CONTINUOUS_ANIMATION_TEMPLATES = frozenset(
    {
        "cutaway_3d",
        "motion_metaphor",
        "motion_ui_card",
        "motion_matrix",
        "motion_trend",
        "code_motion",
    }
)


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
    burn_subtitles: bool = True,
    continuous_animation: bool = False,
) -> bool:
    """Returns True if visual animation or subtitle state can change on this frame; False when pixel-identical to frame_idx - 1."""
    if continuous_animation or frame_idx <= 0:
        return True
    if video_frame_count > 0 and frame_idx < video_frame_count:
        return True
    t_ms = (frame_idx * 1000.0) / fps
    prev_ms = ((frame_idx - 1) * 1000.0) / fps

    # Scene entrance (non-PPT templates: 220ms fade-in) or dual-layer PPT transition window.
    # Keep the 220ms window for all scenes (including slide_deck stubs whose __seek updates
    # overlays before 220ms). Settles on the first frame with t_ms >= window duration.
    if prev_ms < max(220.0, float(transition_ms)):
        return True

    # Beat entrance / click-step crossfade windows (skip redundant pre-start and post-settle frames).
    for b in scene_tl.beats:
        if prev_ms < b.local_end_ms <= t_ms:
            return True
        anim_finish_ms = max(b.anim_end_ms, b.local_start_ms + 340)
        if b.local_start_ms <= t_ms and prev_ms < anim_finish_ms:
            return True

    # Subtitle boundary transitions (skip on clean variant where subtitles are never rendered).
    if burn_subtitles:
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


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
        delete=False,
    ) as tmp:
        tmp_path = Path(tmp.name)
        try:
            json.dump(payload, tmp, ensure_ascii=False, indent=2)
            tmp.flush()
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
    try:
        tmp_path.replace(path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _read_json_dict(path: Path) -> Optional[dict]:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _find_cached_slide_video_frames(
    video_hash: str,
    project_dir: Path,
    fps: int,
    max_frames: int,
) -> Optional[List[Path]]:
    cache_root = project_dir / "work" / "video_frames" / f"{video_hash[:16]}_{fps}fps"
    manifest_file = cache_root / "manifest.json"
    if not manifest_file.is_file():
        return None
    try:
        meta = json.loads(manifest_file.read_text(encoding="utf-8"))
        cached = [cache_root / name for name in meta.get("frames", [])]
        if cached and all(p.is_file() for p in cached):
            return cached[:max_frames]
    except (OSError, ValueError):
        pass
    return None


def _extract_slide_video_frames(
    video_path: Path,
    project_dir: Path,
    fps: int,
    max_frames: int,
    *,
    video_hash: Optional[str] = None,
) -> List[Path]:
    """Decode a single-slide native animated video into cached sequential JPEGs at exact fps."""
    if not video_path.is_file():
        raise FileNotFoundError(f"单页动画视频不存在: {video_path}")
    digest = video_hash or _file_sha256(video_path)
    cached = _find_cached_slide_video_frames(digest, project_dir, fps, max_frames)
    if cached is not None:
        return cached
    cache_root = project_dir / "work" / "video_frames" / f"{digest[:16]}_{fps}fps"
    manifest_file = cache_root / "manifest.json"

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


def _local_visual_timeline_payload(scene_tl: SceneTimeline) -> dict:
    """Return only scene-local timeline fields that can affect rendered slice pixels."""
    return {
        "scene_id": scene_tl.scene_id,
        "duration_ms": scene_tl.duration_ms,
        "frame_count": scene_tl.frame_count,
        "beats": [
            {
                "beat_id": b.beat_id,
                "local_start_ms": b.local_start_ms,
                "local_end_ms": b.local_end_ms,
                "anim_end_ms": b.anim_end_ms,
                "reveal_index": b.reveal_index,
                "spotlight": b.spotlight.model_dump() if b.spotlight is not None else None,
                "highlight_lines": list(b.highlight_lines),
            }
            for b in scene_tl.beats
        ],
        "subtitles": [
            {
                "local_start_ms": s.local_start_ms,
                "local_end_ms": s.local_end_ms,
                "text": s.text,
            }
            for s in scene_tl.subtitles
        ],
    }


def _scene_cache_hash(
    scene_dict: dict,
    scene_tl: SceneTimeline,
    meta_dict: dict,
    burn_subtitles: bool,
    total_scenes: int,
    stage_digest: str = "",
    asset_digest: str = "",
    encoder: str = "",
    prev_svg_slide_index: Optional[int] = None,
) -> str:
    payload = json.dumps(
        {
            "scene": scene_dict,
            "tl": _local_visual_timeline_payload(scene_tl),
            "aspect": meta_dict["aspect_ratio"],
            "fps": meta_dict["fps"],
            "theme": meta_dict["theme"],
            "burn": burn_subtitles,
            "scene_index": scene_tl.scene_index,
            "total_scenes": total_scenes,
            "stage_digest": stage_digest,
            "asset_digest": asset_digest,
            "encoder": encoder,
            "prev_svg_slide_index": prev_svg_slide_index,
            "renderer_version": 8,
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
    *,
    burn_subtitles: bool = True,
    check_cancelled: Optional[Callable[[], None]] = None,
) -> Optional[dict]:
    scene_dict = dict(scene_dict)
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
    max_frame_idx = max(0, scene_tl.frame_count - 1)
    mid_frame = max(0, min(max_frame_idx, int(scene_tl.frame_count * 0.55)))
    raw_audit_frames = [
        int(scene_tl.frame_count * 0.18),
        mid_frame,
        int(scene_tl.frame_count * 0.88),
    ]
    for b_tl in scene_tl.beats:
        beat_mid_ms = (float(b_tl.local_start_ms) + float(b_tl.local_end_ms)) / 2.0
        raw_audit_frames.append(int(round((beat_mid_ms * fps) / 1000.0)))
    sampled_audit_frames = sorted({max(0, min(max_frame_idx, idx)) for idx in raw_audit_frames})
    audit_frame_set = set(sampled_audit_frames)
    layout_audit: Optional[dict] = None
    extra_audit_issues: List[str] = []
    extra_overflow_px = 0
    extra_subtitle_overlap = False
    motion_xray_snapshots: List[dict] = []
    tr_ms = (
        int(scene_dict.get("_transition_ms") or 0)
        if scene_dict.get("_prev_slide_image") and scene_dict.get("_use_css_transition", True)
        else 0
    )
    vframes = video_frames or []
    vframe_count = len(vframes)
    continuous_anim = scene_dict.get("template") in CONTINUOUS_ANIMATION_TEMPLATES
    beat_effect_schedule: List[tuple[int, int]] = []
    if svg_active_mode:
        raw_beats = scene_dict.get("beats") or []
        for bi, b_tl in enumerate(scene_tl.beats):
            eff_idx = raw_beats[bi].get("svg_effect_index") if bi < len(raw_beats) else None
            if eff_idx is not None and int(eff_idx) > 0:
                beat_effect_schedule.append((int(b_tl.local_start_ms), int(eff_idx)))
    last_target_eff = 0
    svg_just_settled = False
    committed = False

    try:
        for f_idx in range(scene_tl.frame_count):
            if check_cancelled is not None:
                check_cancelled()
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
                    burn_subtitles=burn_subtitles,
                    continuous_animation=continuous_anim,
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
            if f_idx in audit_frame_set:
                frame_audit = page.evaluate(
                    "() => typeof window.__auditLayout === 'function' ? window.__auditLayout() : null"
                )
                if isinstance(frame_audit, dict):
                    if f_idx == mid_frame or layout_audit is None:
                        layout_audit = dict(frame_audit)
                    if not frame_audit.get("ok", True):
                        for msg in frame_audit.get("issues") or []:
                            if msg and msg not in extra_audit_issues:
                                extra_audit_issues.append(msg)
                    extra_overflow_px = max(extra_overflow_px, int(frame_audit.get("overflow_px") or 0))
                    if frame_audit.get("subtitle_overlap"):
                        extra_subtitle_overlap = True
                snap = page.evaluate(
                    "() => ({telemetry: window.__motionTelemetry || null, motion_error: window.__lastMotionError || null})"
                )
                if isinstance(snap, dict) and (
                    scene_dict.get("template") == "code_motion"
                    or snap.get("telemetry") is not None
                    or snap.get("motion_error") is not None
                ):
                    motion_xray_snapshots.append(
                        {
                            "frame_idx": f_idx,
                            "t_ms": round(t_ms, 2),
                            "telemetry": snap.get("telemetry"),
                            "motion_error": snap.get("motion_error"),
                        }
                    )
            proc.stdin.write(last_jpeg)
        proc.stdin.close()
        ret = proc.wait()
        errors.seek(0)
        stderr_bytes = errors.read()
        if ret != 0:
            raise RuntimeError(f"FFmpeg 场景切片编码失败 ({out_mp4.name}): {stderr_bytes.decode('utf-8', 'replace')}")
        tmp_mp4.replace(out_mp4)
        committed = True
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        if proc.stdin and not proc.stdin.closed:
            try:
                proc.stdin.close()
            except OSError:
                pass
        errors.close()
        if not committed:
            tmp_mp4.unlink(missing_ok=True)

    if isinstance(layout_audit, dict):
        merged_issues = list(layout_audit.get("issues") or [])
        for msg in extra_audit_issues:
            if msg not in merged_issues:
                merged_issues.append(msg)
        layout_audit["issues"] = merged_issues
        if extra_audit_issues:
            layout_audit["ok"] = False
        layout_audit["overflow_px"] = max(int(layout_audit.get("overflow_px") or 0), extra_overflow_px)
        layout_audit["subtitle_overlap"] = bool(layout_audit.get("subtitle_overlap")) or extra_subtitle_overlap
        layout_audit["sampled_audit_frames"] = sampled_audit_frames
        layout_audit["motion_xray_snapshots"] = motion_xray_snapshots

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


def _next_scene_uses_prev_slide(scenes: List[Scene], idx: int, meta_dict: dict) -> bool:
    if idx + 1 >= len(scenes):
        return False
    nxt = scenes[idx + 1]
    if nxt.template != "slide_deck":
        return False
    tr_style, tr_ms = _resolve_scene_transition(nxt, meta_dict)
    return tr_style != "none" and tr_ms > 0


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
    audit_path = project_dir / "work" / "layout_audit.json"
    existing_audits: Dict[str, dict] = _read_json_dict(audit_path) or {}
    layout_audits: Dict[str, dict] = {}

    variants = [("burned", True, burned_paths)]
    if include_clean:
        variants.append(("clean", False, clean_paths))

    cancelled = False

    def _check_cancel() -> None:
        nonlocal cancelled
        if check_cancelled is None:
            return
        try:
            check_cancelled()
        except BaseException:
            cancelled = True
            raise

    # Pre-plan all (variant, scene) slices before launching Chromium so a 100% cache hit
    # never starts a browser process. Memoize file digests and video frames within this call.
    video_hash_cache: Dict[Path, str] = {}
    video_frames_cache: Dict[tuple[Path, int], List[Path]] = {}
    asset_digest_cache: Dict[int, str | None] = {}
    planned_variants: List[tuple[str, bool, List[Path], List[dict]]] = []

    for tag, burn_flag, target_list in variants:
        planned_slices: List[dict] = []
        prev_slide_visual_uri: str = ""
        prev_svg_deck_uri: str = ""
        prev_svg_slide_idx: Optional[int] = None

        for idx, (scene, scene_tl) in enumerate(zip(script.scenes, manifest.scenes)):
            _check_cancel()
            scene_dict = _resolve_scene_asset_uris(scene, project_dir)
            video_frames: Optional[List[Path]] = []
            vid_path: Optional[Path] = None
            vid_hash: Optional[str] = None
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
                if not vid_path.is_file():
                    raise FileNotFoundError(f"单页动画视频不存在: {vid_path}")
                vid_hash = video_hash_cache.get(vid_path)
                if vid_hash is None:
                    vid_hash = _file_sha256(vid_path)
                    video_hash_cache[vid_path] = vid_hash
                cache_key = (vid_path, scene_tl.frame_count)
                if cache_key in video_frames_cache:
                    video_frames = video_frames_cache[cache_key]
                else:
                    cached_vf = _find_cached_slide_video_frames(vid_hash, project_dir, fps, scene_tl.frame_count)
                    need_frames_now = (
                        not scene_dict.get("slide_image")
                        or _next_scene_uses_prev_slide(script.scenes, idx, meta_dict)
                    )
                    if cached_vf is not None:
                        video_frames = cached_vf
                        video_frames_cache[cache_key] = cached_vf
                    elif need_frames_now:
                        video_frames = _extract_slide_video_frames(
                            vid_path, project_dir, fps, scene_tl.frame_count, video_hash=vid_hash
                        )
                        video_frames_cache[cache_key] = video_frames
                    else:
                        video_frames = None
                scene_dict["_video_frame_mode"] = True
                if not scene_dict.get("slide_image") and video_frames:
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

            if idx in asset_digest_cache:
                asset_digest = asset_digest_cache[idx]
            else:
                asset_digest = _asset_digest(scene_dict)
                asset_digest_cache[idx] = asset_digest

            digest = _scene_cache_hash(
                scene_dict,
                scene_tl,
                meta_dict,
                burn_flag,
                total_scenes,
                stage_digest,
                asset_digest or "remote",
                encoder,
                prev_svg_slide_index=same_svg_prev,
            )
            slice_mp4 = slices_dir / f"{scene.id}_{tag}_{digest}.mp4"
            audit_sidecar = slice_mp4.with_suffix(".audit.json")
            cache_hit = asset_digest is not None and _cached_slice_valid(
                slice_mp4, scene_tl.frame_count, width, height, fps
            )
            planned_slices.append(
                {
                    "scene": scene,
                    "scene_tl": scene_tl,
                    "scene_dict": scene_dict,
                    "vid_path": vid_path,
                    "vid_hash": vid_hash,
                    "video_frames": video_frames,
                    "same_svg_prev": same_svg_prev,
                    "slice_mp4": slice_mp4,
                    "audit_sidecar": audit_sidecar,
                    "cache_hit": cache_hit,
                }
            )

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

        planned_variants.append((tag, burn_flag, target_list, planned_slices))

    total_slices = sum(len(items) for _, _, _, items in planned_variants)
    done_slices = 0
    cache_hits = sum(
        1
        for _, _, _, items in planned_variants
        for item in items
        if item["cache_hit"]
    )
    cache_misses = total_slices - cache_hits
    scene_had_miss = {
        item["scene"].id
        for _, _, _, items in planned_variants
        for item in items
        if not item["cache_hit"]
    }
    preserved_scenes = [sc.id for sc in script.scenes if sc.id not in scene_had_miss]
    rerendered_scenes = [sc.id for sc in script.scenes if sc.id in scene_had_miss]
    render_stats_path = project_dir / "work" / "last_render_stats.json"

    def _write_render_stats() -> None:
        _write_json_atomic(
            render_stats_path,
            {
                "preserved_scenes": preserved_scenes,
                "rerendered_scenes": rerendered_scenes,
                "total_scenes": total_scenes,
                "cache_hits": cache_hits,
                "cache_misses": cache_misses,
                "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            },
        )

    has_cache_miss = cache_misses > 0

    if not has_cache_miss:
        # 100% cache hit: skip Chromium launch entirely while preserving progress, cancellation, and layout audit output.
        for tag, burn_flag, target_list, planned_slices in planned_variants:
            tag_label = "带字幕版" if burn_flag else "纯净版"
            for item in planned_slices:
                _check_cancel()
                scene = item["scene"]
                if burn_flag:
                    sidecar = _read_json_dict(item["audit_sidecar"])
                    if sidecar is not None:
                        layout_audits[scene.id] = sidecar
                    elif isinstance(existing_audits.get(scene.id), dict):
                        layout_audits[scene.id] = existing_audits[scene.id]
                done_slices += 1
                if on_progress is not None:
                    on_progress(
                        done_slices,
                        total_slices,
                        f"[2/4] 渲染进度 {done_slices}/{total_slices} · {scene.id}（{tag_label} · 命中缓存）",
                    )
                target_list.append(item["slice_mp4"])
        if layout_audits:
            _write_json_atomic(audit_path, layout_audits)
        _write_render_stats()
        return {"burned": burned_paths, "clean": clean_paths}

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

        for tag, burn_flag, target_list, planned_slices in planned_variants:
            tag_label = "带字幕版" if burn_flag else "纯净版"
            variant_has_miss = any(not item["cache_hit"] for item in planned_slices)
            if variant_has_miss:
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
            for item in planned_slices:
                _check_cancel()
                scene = item["scene"]
                scene_tl = item["scene_tl"]
                scene_dict = item["scene_dict"]
                slice_mp4 = item["slice_mp4"]
                audit_sidecar = item["audit_sidecar"]
                cache_hit = item["cache_hit"]

                if cache_hit:
                    if burn_flag:
                        sidecar = _read_json_dict(audit_sidecar)
                        if sidecar is not None:
                            layout_audits[scene.id] = sidecar
                        elif isinstance(existing_audits.get(scene.id), dict):
                            layout_audits[scene.id] = existing_audits[scene.id]
                else:
                    video_frames = item["video_frames"]
                    if video_frames is None and item["vid_path"] is not None:
                        cache_key = (item["vid_path"], scene_tl.frame_count)
                        video_frames = video_frames_cache.get(cache_key)
                        if video_frames is None:
                            video_frames = _extract_slide_video_frames(
                                item["vid_path"],
                                project_dir,
                                fps,
                                scene_tl.frame_count,
                                video_hash=item["vid_hash"],
                            )
                            video_frames_cache[cache_key] = video_frames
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
                            video_frames=video_frames or [],
                            prev_svg_slide_index=item["same_svg_prev"],
                            burn_subtitles=burn_flag,
                            check_cancelled=_check_cancel,
                        )
                        if burn_flag:
                            if isinstance(audit, dict):
                                _write_json_atomic(audit_sidecar, audit)
                                layout_audits[scene.id] = audit
                            else:
                                layout_audits.pop(scene.id, None)
                    except (RuntimeError, BrokenPipeError):
                        if cancelled or encoder != "h264_videotoolbox":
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

        browser.close()

    if layout_audits:
        _write_json_atomic(audit_path, layout_audits)
    _write_render_stats()

    return {"burned": burned_paths, "clean": clean_paths}
