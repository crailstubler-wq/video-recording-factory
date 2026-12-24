from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from factory.renderer import (
    _local_visual_timeline_payload,
    _render_single_scene_slice,
    _scene_cache_hash,
    is_frame_active,
    render_all_scenes,
)
from factory.schema import (
    Beat,
    BeatTiming,
    BulletItem,
    Scene,
    SceneTimeline,
    ScriptMeta,
    SpokenLine,
    SpotlightRect,
    SubtitleCue,
    TimelineManifest,
    VideoScript,
)


def _build_scene_manifest(
    fps: int,
    durations_ms: list[int],
    *,
    extra_sub_scene: int | None = None,
    audio_suffix: str = "",
) -> tuple[VideoScript, TimelineManifest]:
    scenes: list[Scene] = []
    tls: list[SceneTimeline] = []
    sample_cursor = 0
    ms_cursor = 0
    sub_idx = 1
    sr = 24000
    for i, dur_ms in enumerate(durations_ms):
        sid = f"s{i + 1:03d}"
        frames = max(1, round(dur_ms * fps / 1000))
        actual_dur_ms = round(frames * 1000 / fps)
        end_sample = sample_cursor + frames * (sr // fps)
        end_ms = ms_cursor + actual_dur_ms
        beats = [Beat(id="b1", reveal_index=0, lines=[SpokenLine(text=f"第{i + 1}场台词")])]
        b_tls = [
            BeatTiming(
                beat_id="b1",
                beat_index=0,
                reveal_index=0,
                local_start_ms=250,
                local_end_ms=actual_dur_ms - 350,
                anim_end_ms=730,
            )
        ]
        subs: list[SubtitleCue] = []
        if extra_sub_scene == i:
            subs.append(
                SubtitleCue(
                    index=sub_idx,
                    text="新增插播句",
                    global_start_ms=ms_cursor + 250,
                    global_end_ms=ms_cursor + 900,
                    local_start_ms=250,
                    local_end_ms=900,
                )
            )
            sub_idx += 1
            subs.append(
                SubtitleCue(
                    index=sub_idx,
                    text=f"第{i + 1}场字幕",
                    global_start_ms=ms_cursor + 1000,
                    global_end_ms=ms_cursor + actual_dur_ms - 350,
                    local_start_ms=1000,
                    local_end_ms=actual_dur_ms - 350,
                )
            )
            sub_idx += 1
        else:
            subs.append(
                SubtitleCue(
                    index=sub_idx,
                    text=f"第{i + 1}场字幕",
                    global_start_ms=ms_cursor + 250,
                    global_end_ms=ms_cursor + actual_dur_ms - 350,
                    local_start_ms=250,
                    local_end_ms=actual_dur_ms - 350,
                )
            )
            sub_idx += 1
        scenes.append(
            Scene(
                id=sid,
                template="bullets",
                title=f"场景 {i + 1}",
                items=[BulletItem(title=f"条目 {i + 1}", detail="说明")],
                beats=beats,
            )
        )
        tls.append(
            SceneTimeline(
                scene_id=sid,
                scene_index=i,
                start_sample=sample_cursor,
                end_sample=end_sample,
                start_ms=ms_cursor,
                end_ms=end_ms,
                duration_ms=actual_dur_ms,
                frame_count=frames,
                audio_path=f"work/tts/{sid}{audio_suffix}.wav",
                beats=b_tls,
                subtitles=subs,
            )
        )
        sample_cursor = end_sample
        ms_cursor = end_ms
    meta = ScriptMeta(title="100场景增量测试", fps=fps, aspect_ratio="16:9", theme="tech-dark")
    script = VideoScript(meta=meta, scenes=scenes)
    manifest = TimelineManifest(
        fps=fps,
        width=1920,
        height=1080,
        total_samples=sample_cursor,
        total_duration_ms=ms_cursor,
        total_frames=sum(t.frame_count for t in tls),
        scenes=tls,
    )
    return script, manifest


class _StubPage:
    def goto(self, *args, **kwargs):
        pass

    def evaluate(self, expression, arg=None):
        if "__auditLayout" in expression:
            return {"ok": True, "overflow_px": 0, "subtitle_overlap": False, "issues": []}
        return None

    def screenshot(self, **kwargs):
        buf = BytesIO()
        Image.new("RGB", (160, 90), (40, 80, 140)).save(buf, format="JPEG")
        return buf.getvalue()


class _StubBrowser:
    def new_page(self, **kwargs):
        return _StubPage()

    def close(self):
        pass


class _StubPlaywright:
    def __enter__(self):
        self.chromium = self
        return self

    def __exit__(self, *args):
        pass

    def launch(self, **kwargs):
        return _StubBrowser()


class TestM13IncrementalCache(unittest.TestCase):
    def test_local_visual_timeline_payload_excludes_global_fields(self):
        _, manifest = _build_scene_manifest(30, [4000, 4000])
        tl = manifest.scenes[1]
        tl.beats[0].spotlight = SpotlightRect(x=10, y=20, w=30, h=40)
        tl.beats[0].highlight_lines = [2, 3]
        payload = _local_visual_timeline_payload(tl)
        self.assertEqual(
            set(payload.keys()),
            {"scene_id", "duration_ms", "frame_count", "beats", "subtitles"},
        )
        self.assertEqual(
            set(payload["beats"][0].keys()),
            {
                "beat_id",
                "local_start_ms",
                "local_end_ms",
                "anim_end_ms",
                "reveal_index",
                "spotlight",
                "highlight_lines",
            },
        )
        self.assertEqual(
            set(payload["subtitles"][0].keys()),
            {"local_start_ms", "local_end_ms", "text"},
        )
        for forbidden in ("start_ms", "end_ms", "start_sample", "end_sample", "audio_path"):
            self.assertNotIn(forbidden, payload)
        self.assertNotIn("index", payload["subtitles"][0])
        self.assertNotIn("global_start_ms", payload["subtitles"][0])
        self.assertNotIn("global_end_ms", payload["subtitles"][0])

    def test_100_scene_ripple_elimination_across_supported_fps(self):
        for fps in (24, 25, 30, 48, 60):
            with self.subTest(fps=fps):
                base_durs = [4000] * 100
                s0, m0 = _build_scene_manifest(fps, base_durs)
                meta = s0.meta.model_dump()
                h0 = [
                    _scene_cache_hash(s.model_dump(), tl, meta, True, 100, "stg", "ast", "libx264")
                    for s, tl in zip(s0.scenes, m0.scenes)
                ]

                for edit_idx in (0, 17, 50):
                    durs = list(base_durs)
                    durs[edit_idx] += 1000
                    s1, m1 = _build_scene_manifest(
                        fps, durs, extra_sub_scene=edit_idx if edit_idx > 0 else None
                    )
                    h1 = [
                        _scene_cache_hash(s.model_dump(), tl, meta, True, 100, "stg", "ast", "libx264")
                        for s, tl in zip(s1.scenes, m1.scenes)
                    ]
                    changed = [i for i, (a, b) in enumerate(zip(h0, h1)) if a != b]
                    self.assertEqual(
                        changed,
                        [edit_idx],
                        f"fps={fps} edit_idx={edit_idx} unexpectedly invalidated {len(changed)} scenes: {changed[:10]}",
                    )

    def test_local_visual_fields_and_progress_metadata_invalidate_hash(self):
        script, manifest = _build_scene_manifest(30, [4000, 4000])
        meta = script.meta.model_dump()
        sc = script.scenes[1].model_dump()
        tl = manifest.scenes[1]
        base = _scene_cache_hash(sc, tl, meta, True, 2, "stg", "ast", "libx264")

        # Pure audio path change and global offset shifts do NOT invalidate
        tl_shifted = tl.model_copy(
            update={
                "start_sample": tl.start_sample + 24000,
                "end_sample": tl.end_sample + 24000,
                "start_ms": tl.start_ms + 1000,
                "end_ms": tl.end_ms + 1000,
                "audio_path": "work/tts/other_voice.wav",
                "subtitles": [
                    tl.subtitles[0].model_copy(
                        update={
                            "index": 99,
                            "global_start_ms": tl.subtitles[0].global_start_ms + 1000,
                            "global_end_ms": tl.subtitles[0].global_end_ms + 1000,
                        }
                    )
                ],
            }
        )
        self.assertEqual(_scene_cache_hash(sc, tl_shifted, meta, True, 2, "stg", "ast", "libx264"), base)

        # Real visual dependencies MUST invalidate
        mutations = [
            tl.model_copy(update={"duration_ms": tl.duration_ms + 1}),
            tl.model_copy(update={"frame_count": tl.frame_count + 1}),
            tl.model_copy(update={"scene_index": 0}),
            tl.model_copy(update={"beats": [tl.beats[0].model_copy(update={"spotlight": SpotlightRect(x=1, y=2, w=30, h=40)})]}),
            tl.model_copy(update={"beats": [tl.beats[0].model_copy(update={"highlight_lines": [1]})]}),
            tl.model_copy(update={"beats": [tl.beats[0].model_copy(update={"reveal_index": 2})]}),
            tl.model_copy(update={"beats": [tl.beats[0].model_copy(update={"anim_end_ms": 900})]}),
            tl.model_copy(update={"subtitles": [tl.subtitles[0].model_copy(update={"text": "改字幕"})]}),
            tl.model_copy(update={"subtitles": [tl.subtitles[0].model_copy(update={"local_end_ms": 2000})]}),
        ]
        for mut in mutations:
            self.assertNotEqual(_scene_cache_hash(sc, mut, meta, True, 2, "stg", "ast", "libx264"), base)

        # total_scenes (#top-progress-bar) and prev_svg_slide_index invalidate
        self.assertNotEqual(_scene_cache_hash(sc, tl, meta, True, 3, "stg", "ast", "libx264"), base)
        self.assertNotEqual(
            _scene_cache_hash(sc, tl, meta, True, 2, "stg", "ast", "libx264", prev_svg_slide_index=0),
            base,
        )

    def test_slide_deck_image_change_invalidates_next_transition_slice_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stage = root / "stage"
            stage.mkdir()
            (stage / "index.html").write_text("<!doctype html>")
            for name, color in (("s1.png", "red"), ("s2.png", "green"), ("s3.png", "blue")):
                Image.new("RGB", (64, 36), color).save(root / name)

            script = VideoScript(
                meta=ScriptMeta(title="转场依赖", fps=30, transition="fade", transition_ms=400),
                scenes=[
                    Scene(
                        id="s1", template="slide_deck", slide_image="s1.png",
                        beats=[Beat(id="b1", lines=[SpokenLine(text="第一页")])],
                    ),
                    Scene(
                        id="s2", template="slide_deck", slide_image="s2.png", transition="push",
                        beats=[Beat(id="b1", lines=[SpokenLine(text="第二页")])],
                    ),
                    Scene(
                        id="s3", template="slide_deck", slide_image="s3.png", transition="none",
                        beats=[Beat(id="b1", lines=[SpokenLine(text="第三页")])],
                    ),
                ],
            )
            manifest = TimelineManifest(
                fps=30, width=1920, height=1080,
                total_samples=72000, total_duration_ms=3000, total_frames=90,
                scenes=[
                    SceneTimeline(
                        scene_id=f"s{i + 1}", scene_index=i,
                        start_sample=i * 24000, end_sample=(i + 1) * 24000,
                        start_ms=i * 1000, end_ms=(i + 1) * 1000,
                        duration_ms=1000, frame_count=30, audio_path=f"s{i + 1}.wav",
                        beats=[BeatTiming(beat_id="b1", beat_index=0, local_start_ms=100, local_end_ms=900, anim_end_ms=580)],
                        subtitles=[],
                    )
                    for i in range(3)
                ],
            )
            rendered_ids: list[str] = []

            def fake_render(**kwargs):
                rendered_ids.append(kwargs["scene_tl"].scene_id)
                kwargs["out_mp4"].write_bytes(b"x" * 1024)
                return {"ok": True, "overflow_px": 0, "subtitle_overlap": False, "issues": []}

            with (
                patch("factory.renderer.sync_playwright", _StubPlaywright),
                patch("factory.renderer.supports_videotoolbox", return_value=False),
                patch("factory.renderer._render_single_scene_slice", side_effect=fake_render),
                patch("factory.renderer._cached_slice_valid", side_effect=lambda p, *_: p.is_file()),
            ):
                render_all_scenes(script, manifest, root, stage, include_clean=False)
                self.assertEqual(rendered_ids, ["s1", "s2", "s3"])

                # Changing s1.png invalidates s1 and s2 (CSS transition from s1), NOT s3
                rendered_ids.clear()
                Image.new("RGB", (64, 36), "yellow").save(root / "s1.png")
                render_all_scenes(script, manifest, root, stage, include_clean=False)
                self.assertEqual(rendered_ids, ["s1", "s2"])

                # Changing s2.png invalidates ONLY s2 because s3 has transition="none"
                rendered_ids.clear()
                Image.new("RGB", (64, 36), "purple").save(root / "s2.png")
                render_all_scenes(script, manifest, root, stage, include_clean=False)
                self.assertEqual(rendered_ids, ["s2"])

    def test_zero_browser_full_cache_hit_and_audit_sidecar_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stage = root / "stage"
            stage.mkdir()
            (stage / "index.html").write_text("<!doctype html>")
            script, manifest = _build_scene_manifest(30, [2000, 2000])

            def fake_render(**kwargs):
                kwargs["out_mp4"].write_bytes(b"x" * 1024)
                return {
                    "ok": True,
                    "overflow_px": 0,
                    "subtitle_overlap": False,
                    "issues": [],
                    "scene_marker": kwargs["scene_tl"].scene_id,
                }

            with (
                patch("factory.renderer.sync_playwright", _StubPlaywright),
                patch("factory.renderer.supports_videotoolbox", return_value=False),
                patch("factory.renderer._render_single_scene_slice", side_effect=fake_render),
                patch("factory.renderer._cached_slice_valid", side_effect=lambda p, *_: p.is_file()),
            ):
                first = render_all_scenes(script, manifest, root, stage, include_clean=True)

            # Sidecars must exist next to each burned slice
            for p in first["burned"]:
                self.assertTrue(p.with_suffix(".audit.json").is_file())
            audit_path = root / "work" / "layout_audit.json"
            expected_audit = json.loads(audit_path.read_text(encoding="utf-8"))
            self.assertEqual(set(expected_audit.keys()), {"s001", "s002"})

            # Delete layout_audit.json and re-run: MUST NOT launch Chromium, MUST restore layout_audit.json
            audit_path.unlink()
            progress_msgs: list[str] = []
            cancel_calls = 0

            def on_cancel():
                nonlocal cancel_calls
                cancel_calls += 1

            with (
                patch("factory.renderer.sync_playwright", side_effect=AssertionError("Browser must not launch on 100% cache hit")),
                patch("factory.renderer.supports_videotoolbox", return_value=False),
                patch("factory.renderer._cached_slice_valid", side_effect=lambda p, *_: p.is_file()),
            ):
                second = render_all_scenes(
                    script,
                    manifest,
                    root,
                    stage,
                    include_clean=True,
                    on_progress=lambda d, t, m: progress_msgs.append(m),
                    check_cancelled=on_cancel,
                )

            self.assertEqual(second, first)
            self.assertEqual(len(progress_msgs), 4)
            self.assertTrue(all("命中缓存" in m for m in progress_msgs))
            self.assertGreaterEqual(cancel_calls, 4)
            restored = json.loads(audit_path.read_text(encoding="utf-8"))
            self.assertEqual(restored, expected_audit)

    def test_slide_video_cache_hit_skips_ffmpeg_redecode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stage = root / "stage"
            stage.mkdir()
            (stage / "index.html").write_text("<!doctype html>")
            Image.new("RGB", (64, 36), "white").save(root / "poster.png")
            vid = root / "anim.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "error",
                    "-f", "lavfi", "-i", "color=c=blue:s=160x90:d=0.4:r=30",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(vid),
                ],
                check=True,
            )
            script = VideoScript(
                meta=ScriptMeta(title="视频页缓存", fps=30),
                scenes=[
                    Scene(
                        id="s1", template="slide_deck", slide_image="poster.png", slide_video="anim.mp4",
                        beats=[Beat(id="b1", lines=[SpokenLine(text="动画")])],
                    )
                ],
            )
            manifest = TimelineManifest(
                fps=30, width=1920, height=1080,
                total_samples=12000, total_duration_ms=500, total_frames=15,
                scenes=[
                    SceneTimeline(
                        scene_id="s1", scene_index=0,
                        start_sample=0, end_sample=12000, start_ms=0, end_ms=500,
                        duration_ms=500, frame_count=15, audio_path="s1.wav",
                        beats=[BeatTiming(beat_id="b1", beat_index=0, local_start_ms=0, local_end_ms=500, anim_end_ms=480)],
                        subtitles=[],
                    )
                ],
            )
            with (
                patch("factory.renderer.sync_playwright", _StubPlaywright),
                patch("factory.renderer.supports_videotoolbox", return_value=False),
                patch("factory.renderer._render_single_scene_slice", side_effect=lambda **kw: kw["out_mp4"].write_bytes(b"x" * 1024)),
                patch("factory.renderer._cached_slice_valid", side_effect=lambda p, *_: p.is_file()),
            ):
                render_all_scenes(script, manifest, root, stage, include_clean=False)

            # Even if work/video_frames is cleared, valid slice with slide_image skips both ffmpeg & browser
            import shutil

            shutil.rmtree(root / "work" / "video_frames", ignore_errors=True)
            with (
                patch("factory.renderer.sync_playwright", side_effect=AssertionError("Must skip browser")),
                patch("factory.renderer._extract_slide_video_frames", side_effect=AssertionError("Must skip video decode")),
                patch("factory.renderer.supports_videotoolbox", return_value=False),
                patch("factory.renderer._cached_slice_valid", side_effect=lambda p, *_: p.is_file()),
            ):
                render_all_scenes(script, manifest, root, stage, include_clean=False)

    def test_cancel_cleans_tmp_mp4_and_skips_software_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stage = root / "stage"
            stage.mkdir()
            (stage / "index.html").write_text("<!doctype html>")
            script, manifest = _build_scene_manifest(30, [2000])
            out_mp4 = root / "slice.mp4"
            tmp_mp4 = out_mp4.with_suffix(".tmp.mp4")

            calls = 0

            def cancel_on_frame_2():
                nonlocal calls
                calls += 1
                if calls >= 2:
                    raise RuntimeError("cancelled by test")

            with self.assertRaisesRegex(RuntimeError, "cancelled"):
                _render_single_scene_slice(
                    _StubPage(),
                    script.scenes[0].model_dump(),
                    manifest.scenes[0],
                    160,
                    90,
                    30,
                    out_mp4,
                    encoder="libx264",
                    check_cancelled=cancel_on_frame_2,
                )
            self.assertFalse(tmp_mp4.exists())
            self.assertFalse(out_mp4.exists())

            # In render_all_scenes, cancellation raising RuntimeError must NOT retry with libx264
            encoders: list[str] = []

            def fake_cancel():
                raise RuntimeError("user cancelled")

            with (
                patch("factory.renderer.sync_playwright", _StubPlaywright),
                patch("factory.renderer.supports_videotoolbox", return_value=True),
                patch("factory.renderer._render_single_scene_slice", side_effect=lambda **kw: encoders.append(kw["encoder"])),
            ):
                with self.assertRaisesRegex(RuntimeError, "user cancelled"):
                    render_all_scenes(script, manifest, root, stage, check_cancelled=fake_cancel)
            self.assertEqual(encoders, [])

    def test_is_frame_active_precision(self):
        _, manifest = _build_scene_manifest(30, [4000])
        sc = manifest.scenes[0]
        sc.beats = [
            BeatTiming(
                beat_id="b1", beat_index=0, reveal_index=0,
                local_start_ms=2000, local_end_ms=3500, anim_end_ms=2480,
            )
        ]
        sc.subtitles = [
            SubtitleCue(
                index=1, text="测试字幕",
                global_start_ms=1000, global_end_ms=1500,
                local_start_ms=1000, local_end_ms=1500,
            )
        ]
        # Entrance 220ms window settles on frame 7 (t=233.3ms), skips frame 8
        self.assertTrue(is_frame_active(7, 30, sc, transition_ms=0))
        self.assertFalse(is_frame_active(8, 30, sc, transition_ms=0))
        # Slide transition 400ms settles on frame 12 (t=400.0ms), skips frame 13
        self.assertTrue(is_frame_active(12, 30, sc, transition_ms=400))
        self.assertFalse(is_frame_active(13, 30, sc, transition_ms=400))
        # Video hold frame skips frame == video_frame_count
        self.assertTrue(is_frame_active(17, 30, sc, video_frame_count=18))
        self.assertFalse(is_frame_active(18, 30, sc, video_frame_count=18))
        # Subtitle edge fires when burned, skips when clean
        self.assertTrue(is_frame_active(30, 30, sc, burn_subtitles=True))
        self.assertFalse(is_frame_active(30, 30, sc, burn_subtitles=False))
        # Beat pre-start frame skipped; start & settle fired; post-settle skipped
        self.assertFalse(is_frame_active(59, 30, sc))
        self.assertTrue(is_frame_active(60, 30, sc))
        self.assertTrue(is_frame_active(75, 30, sc))
        self.assertFalse(is_frame_active(76, 30, sc))


if __name__ == "__main__":
    unittest.main()
