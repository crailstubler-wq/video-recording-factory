import math
import struct
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from factory.assembler import assemble_final_videos
from factory.qa import run_qa_checks
from factory.renderer import is_frame_active, render_all_scenes, _render_single_scene_slice, _cached_slice_valid
from factory.schema import TimelineManifest, VideoScript


def fixture(root):
    script = VideoScript.model_validate({"meta": {"title": "测试", "fps": 30}, "scenes": [
        {"id": "s1", "template": "slide_deck", "slide_image": "asset.png", "beats": [{"id": "b1", "lines": [{"text": "测试"}]}]}
    ]})
    (root / "asset.png").write_bytes(b"asset one")
    wav = root / "scene.wav"
    with wave.open(str(wav), "wb") as w:
        w.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        w.writeframes(b"".join(struct.pack("<h", int(6000 * math.sin(2 * math.pi * 440 * n / 24000))) for n in range(48000)))
    cue = {"index": 1, "text": "测试", "local_start_ms": 300, "local_end_ms": 1500, "global_start_ms": 300, "global_end_ms": 1500}
    scene = {"scene_id": "s1", "scene_index": 0, "start_sample": 0, "end_sample": 48000, "start_ms": 0, "end_ms": 2000, "duration_ms": 2000, "frame_count": 60, "audio_path": "scene.wav", "beats": [{"beat_id": "b1", "beat_index": 0, "local_start_ms": 300, "local_end_ms": 1500, "anim_end_ms": 780}], "subtitles": [cue]}
    manifest = TimelineManifest.model_validate({"fps": 30, "width": 1920, "height": 1080, "total_samples": 48000, "total_duration_ms": 2000, "total_frames": 60, "scenes": [scene]})
    srt = root / "subtitle.srt"
    srt.write_text("1\n00:00:00,300 --> 00:00:01,500\n测试\n", encoding="utf-8")
    return script, manifest, srt


class StubPage:
    def __init__(self):
        self.calls = []
    def goto(self, *args, **kwargs):
        pass
    def evaluate(self, expression, arg=None):
        self.calls.append((expression, arg))
    def screenshot(self, **kwargs):
        from PIL import Image
        from io import BytesIO
        buf = BytesIO()
        Image.new("RGB", (160, 90), (50, 90, 160)).save(buf, format="JPEG")
        return buf.getvalue()


class StubBrowser:
    def __init__(self):
        self.page = StubPage()
    def new_page(self, **kwargs):
        return self.page
    def close(self):
        pass


class StubPlaywright:
    def __enter__(self):
        self.chromium = self
        return self
    def __exit__(self, *args):
        pass
    def launch(self, **kwargs):
        return StubBrowser()


class RenderAssembleQA(unittest.TestCase):
    def test_classifier_tracks_subtitle_and_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, manifest, _ = fixture(Path(tmp))
            sc = manifest.scenes[0]
            self.assertTrue(is_frame_active(9, 30, sc))
            self.assertTrue(is_frame_active(45, 30, sc))
            # Scene progress is fixed; steady frames must be reused.
            self.assertFalse(is_frame_active(40, 30, sc, 1))
            # Beat ending changes highlights/spotlight even without a subtitle edge.
            sc.subtitles = []
            self.assertTrue(is_frame_active(45, 30, sc))

    def test_stage_and_asset_edits_invalidate_cache_and_variants(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script, manifest, _ = fixture(root)
            stage = root / "stage"
            stage.mkdir()
            (stage / "index.html").write_text("stage 1")
            calls = []
            def render(**kwargs):
                calls.append(kwargs)
                kwargs["out_mp4"].write_bytes(b'x' * 1024)
            with patch("factory.renderer.sync_playwright", StubPlaywright), patch("factory.renderer.supports_videotoolbox", return_value=False), patch("factory.renderer._render_single_scene_slice", side_effect=render), patch("factory.renderer._cached_slice_valid", side_effect=lambda p, *args: p.exists()):
                first = render_all_scenes(script, manifest, root, stage)
                self.assertEqual(len(calls), 2)
                self.assertNotEqual(first['burned'], first['clean'])
                self.assertEqual(render_all_scenes(script, manifest, root, stage), first)
                self.assertEqual(len(calls), 2)
                (root / "asset.png").write_bytes(b"asset two")
                second = render_all_scenes(script, manifest, root, stage)
                self.assertNotEqual(first, second)
                (stage / "index.html").write_text("stage 2")
                third = render_all_scenes(script, manifest, root, stage, include_clean=False)
                self.assertNotEqual(second['burned'], third['burned'])
                self.assertEqual(third['clean'], [])
                self.assertEqual(len(calls), 5)

    def test_actual_ffmpeg_render_assembly_and_qa(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, manifest, srt = fixture(root)
            page = StubPage()
            rendered = root / "slice.mp4"
            _render_single_scene_slice(page, {}, manifest.scenes[0], 160, 90, 30, rendered, encoder="libx264")
            probe = subprocess.check_output(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", str(rendered)], text=True)
            self.assertEqual(int(probe.strip()), 60)
            self.assertTrue(_cached_slice_valid(rendered, 60, 160, 90, 30))
            self.assertFalse(_cached_slice_valid(rendered, 59, 160, 90, 30))
            corrupt = root / "corrupt.mp4"
            corrupt.write_bytes(b"x" * 1024)
            self.assertFalse(_cached_slice_valid(corrupt, 60, 160, 90, 30))
            # Use a visibly non-uniform video for visual QA.
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=30:duration=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(rendered)], check=True)
            outputs = assemble_final_videos(manifest, root, {"burned": [rendered], "clean": [rendered]}, srt)
            self.assertTrue(outputs['clean_mp4'].exists())
            report = run_qa_checks(root, manifest, srt)
            self.assertTrue(report['passed'], report)
            self.assertTrue(report['checks']['layout_integrity']['passed'])
            (root / 'work').mkdir(exist_ok=True)
            (root / 'work/layout_audit.json').write_text('{"s1": {"ok": false, "issues": ["主画布内容超出安全区域 40px"]}}', encoding='utf-8')
            bad_layout_report = run_qa_checks(root, manifest, srt)
            self.assertFalse(bad_layout_report['checks']['layout_integrity']['passed'])
            (root / 'work/layout_audit.json').unlink()
            srt.write_text("1\n00:00:00,300 --> 00:00:01,500\n错误\n\ninvalid", encoding="utf-8")
            report = run_qa_checks(root, manifest, srt)
            self.assertFalse(report['checks']['subtitles_integrity']['passed'])
            # Replace the delivered audio with silence while leaving source WAV intact.
            mp4 = outputs['burned_mp4']
            silent = root / 'silent.mp4'
            subprocess.run(['ffmpeg', '-y', '-v', 'error', '-i', str(mp4), '-f', 'lavfi', '-i', 'anullsrc=r=24000:cl=mono', '-map', '0:v', '-map', '1:a', '-c:v', 'copy', '-c:a', 'aac', '-t', '2', str(silent)], check=True)
            silent.replace(mp4)
            report = run_qa_checks(root, manifest, srt)
            self.assertFalse(report['checks']['audio_non_silent']['passed'])

    def test_browser_stub_renders_burned_and_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script, manifest, _ = fixture(root)
            stage = root / "stage"
            stage.mkdir()
            (stage / "index.html").write_text("""<!doctype html><style>
            body { margin:0; background: #204060; } #sub { position:absolute; left:0; top:0;
            width:100%; height:200px; background: red; display:none; }</style><div id="sub"></div>
            <script>let burn = false; window.__setupStage = c => burn = c.burn_subtitles;
            window.__loadScene = () => {}; window.__seek = t => {
            document.getElementById('sub').style.display = burn && t >= 100 ? 'block' : 'none'; };</script>""")
            manifest.scenes[0].frame_count = 8
            with patch("factory.renderer.supports_videotoolbox", return_value=False):
                result = render_all_scenes(script, manifest, root, stage)
            colors = []
            from PIL import Image
            from io import BytesIO
            for variant in ("burned", "clean"):
                image = subprocess.check_output(["ffmpeg", "-v", "error", "-ss", "0.16", "-i", str(result[variant][0]), "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"])
                with Image.open(BytesIO(image)) as im:
                    colors.append(im.getpixel((20, 20))[:3])
            self.assertGreater(colors[0][0], 200)
            self.assertLess(colors[1][0], 100)

    def test_actual_stage_inactive_frames_are_pixel_identical(self):
        stage = Path(__file__).resolve().parent.parent / "stage" / "index.html"
        if not stage.exists():
            self.skipTest("并行开发的 stage 尚未提供")
        from playwright.sync_api import sync_playwright
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script, manifest, _ = fixture(root)
            scene = script.scenes[0].model_dump()
            scene.update(template="hero", title="测试", slide_image="")
            timeline = manifest.scenes[0]
            with sync_playwright() as p:
                chrome = Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
                browser = p.chromium.launch(headless=True, **({'executable_path': str(chrome)} if chrome.exists() else {}))
                page = browser.new_page(viewport={'width': 480, 'height': 270}, device_scale_factor=1)
                page.goto(stage.resolve().as_uri(), wait_until='load')
                page.evaluate("cfg => window.__setupStage(cfg)", {'width': 480, 'height': 270, 'aspect_ratio': '16:9', 'theme': 'tech-dark', 'burn_subtitles': True, 'total_scenes': 1})
                page.evaluate("arg => window.__loadScene(arg.scene, arg.tl, 0)", {'scene': scene, 'tl': timeline.model_dump()})
                previous = None
                reused = 0
                for frame in range(timeline.frame_count):
                    page.evaluate('ms => window.__seek(ms)', frame * 1000 / manifest.fps)
                    image = page.screenshot(type='png', animations='disabled')
                    if not is_frame_active(frame, manifest.fps, timeline):
                        self.assertEqual(image, previous, f"frame {frame} changed during an inactive interval")
                        reused += 1
                    previous = image
                browser.close()
            self.assertGreater(reused, 5)

    def test_broken_images_fail_before_encoding(self):
        from playwright.sync_api import sync_playwright
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, manifest, _ = fixture(root)
            image_path = root / "asset.png"
            with sync_playwright() as p:
                chrome = Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
                browser = p.chromium.launch(headless=True, **({'executable_path': str(chrome)} if chrome.exists() else {}))
                page = browser.new_page(viewport={'width': 160, 'height': 90})
                index = root / 'index.html'
                index.write_text('<!doctype html>')
                page.goto(index.as_uri())
                page.set_content("""<script>
                    window.__loadScene = scene => {
                        const img = document.createElement('img');
                        img.src = scene.src;
                        if (scene.zeroSize) {
                            img.decode = async () => {};
                            Object.defineProperty(img, 'naturalWidth', {get: () => 0});
                            Object.defineProperty(img, 'naturalHeight', {get: () => 0});
                        }
                        document.body.replaceChildren(img);
                    };
                    window.__seek = () => {};
                </script>""")
                output = root / 'slice.mp4'
                with patch('factory.renderer.subprocess.Popen') as popen:
                    for scene, error in (({'src': image_path.as_uri()}, '图片解码失败'),
                                         ({'src': image_path.as_uri(), 'zeroSize': True}, '图片尺寸无效')):
                        with self.subTest(error=error), self.assertRaisesRegex(ValueError, error) as raised:
                            _render_single_scene_slice(page, scene, manifest.scenes[0], 160, 90, 30, output)
                        self.assertIn('s1', str(raised.exception))
                        self.assertIn('asset.png', str(raised.exception))
                        self.assertFalse(output.exists())
                    popen.assert_not_called()

                # A valid image must pass the same decode path and reach encoding.
                image_path = root / 'valid.png'
                Image.new('RGB', (2, 2), 'red').save(image_path)
                manifest.scenes[0].frame_count = 1
                _render_single_scene_slice(page, {'src': image_path.as_uri()}, manifest.scenes[0], 160, 90, 30, output)
                self.assertTrue(output.exists())
                browser.close()

    def test_hardware_failure_restarts_all_slices_in_software(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script, manifest, _ = fixture(root)
            stage = root / "stage"
            stage.mkdir()
            (stage / "index.html").write_text("stub")
            encoders = []
            def render(**kwargs):
                encoders.append(kwargs['encoder'])
                if kwargs['encoder'] == 'h264_videotoolbox':
                    raise RuntimeError('encoder failed')
                kwargs['out_mp4'].write_bytes(b'x' * 1024)
            with patch("factory.renderer.sync_playwright", StubPlaywright), patch("factory.renderer.supports_videotoolbox", return_value=True), patch("factory.renderer._render_single_scene_slice", side_effect=render):
                result = render_all_scenes(script, manifest, root, stage)
            self.assertEqual(encoders, ['h264_videotoolbox', 'libx264', 'libx264'])
            self.assertTrue(result['clean'][0].exists())

    def test_assembler_rejects_bad_audio_and_missing_slices(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, manifest, srt = fixture(root)
            with self.assertRaises(ValueError):
                assemble_final_videos(manifest, root, {'burned': []}, srt)
            manifest.scenes[0].end_sample -= 1
            with self.assertRaises(ValueError):
                assemble_final_videos(manifest, root, {'burned': [root / 'x.mp4']}, srt)


if __name__ == '__main__':
    unittest.main()
