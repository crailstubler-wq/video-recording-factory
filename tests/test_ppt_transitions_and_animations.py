from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Inches

from factory.ppt_ingest import (
    _extract_pptx_click_step_hidden_sets,
    _parse_pptx_transition,
    _unroll_pptx_animation_steps,
    ingest_ppt_preserve,
)
from factory.renderer import is_frame_active, render_all_scenes
from factory.schema import Beat, Scene, ScriptMeta, SpokenLine, TTSOptions, VideoScript
from factory.timeline import build_timeline_and_srt
from factory.tts.base import SAMPLE_RATE, TTSProvider, write_pcm16_to_wav
from factory.web.server import create_app


class _SilentStubTTS(TTSProvider):
    def _synthesize_to_wav(self, text: str, dst_wav: Path) -> None:
        # 0.8s deterministic tone/silence
        write_pcm16_to_wav(b"\x10\x00" * int(SAMPLE_RATE * 0.8), dst_wav, trim=False)


def _create_animated_pptx(dst: Path) -> Path:
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank_layout = prs.slide_layouts[6]

    # Slide 1: plain white slide with blue box and push transition
    s1 = prs.slides.add_slide(blank_layout)
    tb1 = s1.shapes.add_textbox(Inches(1), Inches(1), Inches(8), Inches(1.5))
    tb1.text_frame.text = "第一页标题"
    s1.notes_slide.notes_text_frame.text = "欢迎来到第一页。"

    # Slide 2: two click-animated colored rectangles + native <p:transition><p:push/>
    s2 = prs.slides.add_slide(blank_layout)
    base_tb = s2.shapes.add_textbox(Inches(1), Inches(0.6), Inches(8), Inches(1.0))
    base_tb.text_frame.text = "第二页分步动画"
    box_a = s2.shapes.add_shape(1, Inches(1), Inches(2.2), Inches(4), Inches(3))
    box_a.fill.solid()
    box_a.fill.fore_color.rgb = RGBColor(0x25, 0x63, 0xEB)
    box_b = s2.shapes.add_shape(1, Inches(6), Inches(2.2), Inches(4), Inches(3))
    box_b.fill.solid()
    box_b.fill.fore_color.rgb = RGBColor(0x10, 0xB9, 0x81)
    # Clear PowerPoint's default theme drop-shadow (effectRef idx="2") so LibreOffice 26.8
    # doesn't rasterize identical shape shadows and hit its upstream dangling #bitmap(...) dedup bug.
    for box in (box_a, box_b):
        for eff in box._element.findall(".//{http://schemas.openxmlformats.org/drawingml/2006/main}effectRef"):
            eff.set("idx", "0")
    s2.notes_slide.notes_text_frame.text = "先看背景。第一步出现蓝色模块。第二步出现绿色模块。"

    spid_a = str(box_a.shape_id)
    spid_b = str(box_b.shape_id)
    prs.save(str(dst))

    # Inject OOXML <p:transition> and <p:timing> into slide2.xml
    transition_xml = '<p:transition spd="med"><p:push dir="l"/></p:transition>'
    timing_xml = f"""
    <p:timing>
      <p:tnLst>
        <p:par>
          <p:cTn id="1" dur="indefinite" restart="never" nodeType="tmRoot">
            <p:childTnLst>
              <p:seq concurrent="1" nextAc="seek">
                <p:cTn id="2" dur="indefinite" nodeType="mainSeq">
                  <p:childTnLst>
                    <p:par>
                      <p:cTn id="3" fill="hold">
                        <p:childTnLst>
                          <p:par>
                            <p:cTn id="4" presetID="10" presetClass="entr" presetSubtype="0" fill="hold" nodeType="clickEffect">
                              <p:childTnLst>
                                <p:set>
                                  <p:cBhvr>
                                    <p:cTn id="5" dur="1" fill="hold"/>
                                    <p:tgtEl><p:spTgt spid="{spid_a}"/></p:tgtEl>
                                    <p:attrNameLst><p:attrName>style.visibility</p:attrName></p:attrNameLst>
                                  </p:cBhvr>
                                  <p:to><p:strVal val="visible"/></p:to>
                                </p:set>
                                <p:animEffect transition="in" filter="fade">
                                  <p:cBhvr><p:cTn id="51" dur="400" fill="hold"/><p:tgtEl><p:spTgt spid="{spid_a}"/></p:tgtEl></p:cBhvr>
                                </p:animEffect>
                              </p:childTnLst>
                            </p:cTn>
                          </p:par>
                        </p:childTnLst>
                      </p:cTn>
                    </p:par>
                    <p:par>
                      <p:cTn id="6" fill="hold">
                        <p:childTnLst>
                          <p:par>
                            <p:cTn id="7" presetID="10" presetClass="entr" presetSubtype="0" fill="hold" nodeType="clickEffect">
                              <p:childTnLst>
                                <p:set>
                                  <p:cBhvr>
                                    <p:cTn id="8" dur="1" fill="hold"/>
                                    <p:tgtEl><p:spTgt spid="{spid_b}"/></p:tgtEl>
                                    <p:attrNameLst><p:attrName>style.visibility</p:attrName></p:attrNameLst>
                                  </p:cBhvr>
                                  <p:to><p:strVal val="visible"/></p:to>
                                </p:set>
                                <p:animEffect transition="in" filter="fade">
                                  <p:cBhvr><p:cTn id="81" dur="400" fill="hold"/><p:tgtEl><p:spTgt spid="{spid_b}"/></p:tgtEl></p:cBhvr>
                                </p:animEffect>
                              </p:childTnLst>
                            </p:cTn>
                          </p:par>
                        </p:childTnLst>
                      </p:cTn>
                    </p:par>
                  </p:childTnLst>
                </p:cTn>
              </p:seq>
            </p:childTnLst>
          </p:cTn>
        </p:par>
      </p:tnLst>
    </p:timing>
    """

    patched = dst.with_suffix(".patched.pptx")
    with zipfile.ZipFile(dst, "r") as zin, zipfile.ZipFile(patched, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "ppt/slides/slide2.xml":
                xml_str = data.decode("utf-8")
                xml_str = xml_str.replace("</p:sld>", f"{transition_xml}{timing_xml}</p:sld>")
                data = xml_str.encode("utf-8")
            zout.writestr(item, data)
    patched.replace(dst)
    return dst


class TestPptTransitionsAndAnimations(unittest.TestCase):
    def test_parse_pptx_transitions(self):
        ns = 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:p14="http://schemas.microsoft.com/office/powerpoint/2010/main"'
        self.assertEqual(
            _parse_pptx_transition(f'<p:sld {ns}><p:transition spd="fast"><p:push dir="l"/></p:transition></p:sld>'.encode()),
            ("push", 280),
        )
        self.assertEqual(
            _parse_pptx_transition(f'<p:sld {ns}><p:transition p14:dur="650"><p:wipe dir="l"/></p:transition></p:sld>'.encode()),
            ("wipe", 650),
        )
        self.assertEqual(
            _parse_pptx_transition(f'<p:sld {ns}><p:transition><p:cut/></p:transition></p:sld>'.encode()),
            ("none", None),
        )
        self.assertEqual(_parse_pptx_transition(f"<p:sld {ns}/>".encode()), ("auto", None))

    def test_click_step_unrolling_and_libreoffice_ingest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            deck = _create_animated_pptx(root / "anim_deck.pptx")

            with zipfile.ZipFile(deck, "r") as zf:
                s2_xml = zf.read("ppt/slides/slide2.xml")
            states = _extract_pptx_click_step_hidden_sets(s2_xml)
            self.assertEqual(len(states), 3)
            self.assertEqual(len(states[0]), 2)  # both hidden at step 0
            self.assertEqual(len(states[1]), 1)  # box_a visible, box_b hidden
            self.assertEqual(len(states[2]), 0)  # all visible

            unrolled, page_map = _unroll_pptx_animation_steps(deck, [[set()], states], root)
            self.assertTrue(unrolled.is_file())
            self.assertEqual(page_map, [(1, 0), (2, 0), (2, 1), (2, 2)])

            proj = root / "proj"
            script = ingest_ppt_preserve(deck, proj, tts_profile="draft")
            self.assertEqual(len(script.scenes), 2)
            self.assertEqual(script.scenes[1].transition, "push")
            self.assertEqual(script.scenes[1].transition_ms, 450)
            # When LibreOffice is installed, slide 2 expands into 3 distinct step images
            if len(script.scenes[1].beats) == 3:
                step_paths = [proj / b.slide_image for b in script.scenes[1].beats]
                self.assertTrue(all(p.is_file() for p in step_paths))
                hashes = [p.read_bytes() for p in step_paths]
                self.assertEqual(len(set(hashes)), 3, "Each click animation step must render distinct pixels")

    def test_zero_black_transition_and_slide_video_render(self):
        stage_dir = Path(__file__).resolve().parent.parent / "stage"
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "p1"
            slides = proj / "work" / "ppt_slides"
            slides.mkdir(parents=True)

            # Two bright slides (light cream & light blue) — any black flash at seam would drop brightness sharply
            img1 = slides / "slide_001.png"
            img2 = slides / "slide_002.png"
            Image.new("RGB", (1920, 1080), (245, 245, 240)).save(img1)
            Image.new("RGB", (1920, 1080), (235, 244, 255)).save(img2)

            # Also create a 1.0s synthetic MP4 animation clip for slide 3
            vid_dir = proj / "work" / "slide_videos"
            vid_dir.mkdir(parents=True)
            vid_path = vid_dir / "s03_anim.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=0xEEF6FF:s=1280x720:d=0.6:r=30",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    str(vid_path),
                ],
                check=True,
            )

            script = VideoScript(
                meta=ScriptMeta(
                    title="转场零黑屏测试",
                    aspect_ratio="16:9",
                    fps=30,
                    transition="fade",
                    transition_ms=420,
                    tts=TTSOptions(profile="draft"),
                ),
                scenes=[
                    Scene(
                        id="s01",
                        template="slide_deck",
                        title="第一页",
                        slide_image="work/ppt_slides/slide_001.png",
                        framing="full",
                        beats=[Beat(id="b01", lines=[SpokenLine(text="第一页正常展示。")])],
                    ),
                    Scene(
                        id="s02",
                        template="slide_deck",
                        title="第二页",
                        slide_image="work/ppt_slides/slide_002.png",
                        framing="full",
                        transition="push",
                        transition_ms=400,
                        beats=[Beat(id="b01", lines=[SpokenLine(text="第二页无缝推入。")])],
                    ),
                    Scene(
                        id="s03",
                        template="slide_deck",
                        title="第三页动画视频",
                        slide_image="work/ppt_slides/slide_002.png",
                        slide_video="work/slide_videos/s03_anim.mp4",
                        framing="full",
                        beats=[Beat(id="b01", lines=[SpokenLine(text="第三页原生动画视频播完自动定格。")])],
                    ),
                ],
            )
            from factory.config import ResolvedVoice

            voice = ResolvedVoice(profile="draft", provider="stub", voice="stub", resource_id="")
            tts = _SilentStubTTS(proj / "work" / "tts_cache", voice)
            manifest, _ = build_timeline_and_srt(script, proj, tts)
            slices = render_all_scenes(script, manifest, proj, stage_dir, include_clean=False)
            self.assertEqual(len(slices["burned"]), 3)

            # Inspect last frame of s01 and first + mid-transition frames of s02: MUST NOT BE BLACK!
            def _frame_mean_luma(mp4: Path, frame_idx: int) -> float:
                out = subprocess.check_output(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-i",
                        str(mp4),
                        "-vf",
                        f"select=eq(n\\,{frame_idx})",
                        "-vframes",
                        "1",
                        "-f",
                        "image2pipe",
                        "-vcodec",
                        "png",
                        "-",
                    ]
                )
                im = Image.open(io.BytesIO(out)).convert("L")
                # Check upper 75% (above subtitle pill)
                crop = im.crop((0, 0, im.width, int(im.height * 0.75)))
                pixels = list(crop.getdata())
                return sum(pixels) / len(pixels)

            s1_last_luma = _frame_mean_luma(slices["burned"][0], manifest.scenes[0].frame_count - 1)
            s2_first_luma = _frame_mean_luma(slices["burned"][1], 0)
            s2_mid_tr_luma = _frame_mean_luma(slices["burned"][1], 6)
            self.assertGreater(s1_last_luma, 200.0, f"Slide 1 last frame dipped dark! luma={s1_last_luma}")
            self.assertGreater(s2_first_luma, 200.0, f"Slide 2 frame 0 dipped dark! luma={s2_first_luma}")
            self.assertGreater(s2_mid_tr_luma, 200.0, f"Slide 2 mid-transition dipped dark! luma={s2_mid_tr_luma}")

            # Verify slide 3 video rendered valid MP4
            self.assertGreater(slices["burned"][2].stat().st_size, 5000)

    def test_dangling_svg_bitmap_refs_guard_and_hidden_progress_bar_on_slide_deck(self):
        from factory.ppt_ingest import _find_dangling_svg_bitmap_refs

        broken_svg = '<svg><use xlink:href="#bitmap(1175449107)"/><use href="#bitmap(2558209667)"/></svg>'
        self.assertEqual(
            _find_dangling_svg_bitmap_refs(broken_svg),
            ["bitmap(1175449107)", "bitmap(2558209667)"],
        )
        valid_svg = '<svg><defs><image id="bitmap(1175449107)"/></defs><use xlink:href="#bitmap(1175449107)"/></svg>'
        self.assertEqual(_find_dangling_svg_bitmap_refs(valid_svg), [])

        # Confirm #top-progress-track is hidden on slide_deck in real browser stage
        from playwright.sync_api import sync_playwright

        stage_index = (Path(__file__).resolve().parent.parent / "stage" / "index.html").resolve()
        chrome = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
            img = Path(tmp) / "s.png"
            Image.new("RGB", (640, 360), (255, 255, 255)).save(img)
            kw = {"headless": True}
            if chrome.exists():
                kw["executable_path"] = str(chrome)
            browser = pw.chromium.launch(**kw)
            page = browser.new_page(viewport={"width": 1280, "height": 720})
            page.goto(stage_index.as_uri(), wait_until="load")
            page.evaluate("() => window.__setupStage({width:1280,height:720,aspect_ratio:'16:9',theme:'tech-dark',burn_subtitles:true,total_scenes:5})")
            page.evaluate(
                "u => window.__loadScene({template:'slide_deck',slide_image:u,framing:'full',beats:[{id:'b01',lines:[{text:'测试'}]}]},{duration_ms:2000,beats:[],subtitles:[]},2)",
                img.as_uri(),
            )
            page.evaluate("() => window.__seek(500)")
            self.assertFalse(page.locator("#top-progress-track").is_visible())
            browser.close()

    def test_svg_smil_native_animation_ingest_and_real_mp4_render(self):
        import shutil

        if not (shutil.which("soffice") or shutil.which("libreoffice")):
            self.skipTest("LibreOffice not installed")

        stage_dir = Path(__file__).resolve().parent.parent / "stage"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            deck = _create_animated_pptx(root / "native_anim.pptx")
            proj = root / "proj_svg"

            script = ingest_ppt_preserve(deck, proj, tts_profile="draft")
            self.assertEqual(len(script.scenes), 2)
            self.assertEqual(script.scenes[0].svg_deck, "work/ppt_slides/deck_animated.svg")
            self.assertEqual(script.scenes[1].svg_deck, "work/ppt_slides/deck_animated.svg")
            self.assertEqual(script.scenes[1].svg_slide_index, 1)
            self.assertEqual(script.scenes[1].svg_effect_count, 2)
            self.assertEqual([b.svg_effect_index for b in script.scenes[1].beats], [0, 1, 2])
            self.assertTrue((proj / "work" / "ppt_slides" / "deck_animated.svg").is_file())

            from factory.config import ResolvedVoice

            voice = ResolvedVoice(profile="draft", provider="stub", voice="stub", resource_id="")
            tts = _SilentStubTTS(proj / "work" / "tts_cache", voice)
            manifest, _ = build_timeline_and_srt(script, proj, tts)
            slices = render_all_scenes(script, manifest, proj, stage_dir, include_clean=False)
            self.assertEqual(len(slices["burned"]), 2)

            def _extract_frame(mp4: Path, frame_idx: int) -> Image.Image:
                out = subprocess.check_output(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-i",
                        str(mp4),
                        "-vf",
                        f"select=eq(n\\,{frame_idx})",
                        "-vframes",
                        "1",
                        "-f",
                        "image2pipe",
                        "-vcodec",
                        "png",
                        "-",
                    ]
                )
                return Image.open(io.BytesIO(out)).convert("RGB")

            s2_tl = manifest.scenes[1]
            s2_mp4 = slices["burned"][1]
            # Check beat 0 (before click 1), beat 1 (blue box), beat 2 (blue + green box)
            f_b0 = min(s2_tl.frame_count - 1, int((s2_tl.beats[0].local_end_ms - 100) * 30 / 1000))
            f_b1 = min(s2_tl.frame_count - 1, int((s2_tl.beats[1].local_end_ms - 100) * 30 / 1000))
            f_b2 = min(s2_tl.frame_count - 1, int((s2_tl.beats[2].local_end_ms - 100) * 30 / 1000))

            im0 = _extract_frame(s2_mp4, f_b0)
            im1 = _extract_frame(s2_mp4, f_b1)
            im2 = _extract_frame(s2_mp4, f_b2)

            # Blue box is around left-center (x ~ 22%, y ~ 50%), green box is around right-center (x ~ 60%, y ~ 50%)
            px_left_0 = im0.getpixel((int(im0.width * 0.22), int(im0.height * 0.50)))
            px_right_0 = im0.getpixel((int(im0.width * 0.60), int(im0.height * 0.50)))
            px_left_1 = im1.getpixel((int(im1.width * 0.22), int(im1.height * 0.50)))
            px_right_1 = im1.getpixel((int(im1.width * 0.60), int(im1.height * 0.50)))
            px_left_2 = im2.getpixel((int(im2.width * 0.22), int(im2.height * 0.50)))
            px_right_2 = im2.getpixel((int(im2.width * 0.60), int(im2.height * 0.50)))

            # Step 0: both white background
            self.assertGreater(px_left_0[0], 220, f"Step 0 left should be white, got {px_left_0}")
            self.assertGreater(px_right_0[0], 220, f"Step 0 right should be white, got {px_right_0}")
            # Step 1: left is blue (#2563EB -> B >> R), right still white
            self.assertGreater(px_left_1[2] - px_left_1[0], 100, f"Step 1 left should be blue, got {px_left_1}")
            self.assertGreater(px_right_1[0], 220, f"Step 1 right should still be white, got {px_right_1}")
            # Step 2: left is blue, right is green (#10B981 -> G >> R)
            self.assertGreater(px_left_2[2] - px_left_2[0], 100, f"Step 2 left should stay blue, got {px_left_2}")
            self.assertGreater(px_right_2[1] - px_right_2[0], 80, f"Step 2 right should be green, got {px_right_2}")

            # Zero black flash at transition seam between slide 1 and slide 2
            s1_last = _extract_frame(slices["burned"][0], manifest.scenes[0].frame_count - 1).convert("L")
            s2_first = _extract_frame(s2_mp4, 0).convert("L")
            s2_mid = _extract_frame(s2_mp4, 6).convert("L")
            for label, im in [("s1_last", s1_last), ("s2_first", s2_first), ("s2_mid", s2_mid)]:
                crop = im.crop((0, 0, im.width, int(im.height * 0.75)))
                luma = sum(crop.getdata()) / (crop.width * crop.height)
                self.assertGreater(luma, 190.0, f"{label} dipped black! luma={luma}")

    def test_upload_slide_video_endpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(root)
            client = app.test_client()
            resp = client.post("/api/projects", json={"slug": "vidproj"})
            self.assertEqual(resp.status_code, 201)

            clip = root / "sample.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=blue:s=320x180:d=0.5:r=24",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    str(clip),
                ],
                check=True,
            )
            with clip.open("rb") as fh:
                up = client.post(
                    "/api/projects/vidproj/upload-slide-video",
                    data={"scene_id": "s02", "file": (fh, "morph_anim.mp4")},
                    content_type="multipart/form-data",
                )
            self.assertEqual(up.status_code, 200, up.get_data(as_text=True))
            data = up.get_json()
            self.assertTrue(data["slide_video"].startswith("work/slide_videos/s02_"))
            self.assertTrue(data["poster_image"].endswith("_poster.png"))
            self.assertGreater(data["duration_sec"], 0.2)


if __name__ == "__main__":
    unittest.main()
