import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from factory.qa import run_qa_checks
from factory.schema import (
    BeatTiming,
    SceneTimeline,
    SubtitleCue,
    TimelineManifest,
    VideoScript,
    save_script,
)
from factory.video_reverse import build_skill_from_reference_video, infer_factory_theme
from factory.web.server import create_app


def _make_ref_video(dst: Path, *, width: int = 720, height: int = 1280, color1: str = "0xF4EFE6", color2: str = "0xFAF6EF") -> Path:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=c={color1}:s={width}x{height}:d=1.5",
            "-f",
            "lavfi",
            "-i",
            f"color=c={color2}:s={width}x{height}:d=1.5",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=3",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0[v]",
            "-map",
            "[v]",
            "-map",
            "2:a",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(dst),
        ],
        check=True,
    )
    return dst


class TestVideoReverseAndDurationQA(unittest.TestCase):
    def test_infer_factory_theme_from_palettes(self):
        self.assertEqual(infer_factory_theme(["#f4efe6", "#faf6ef"]), "editorial-paper")
        self.assertEqual(infer_factory_theme(["#f0f5fc", "#e6eef8"]), "biz-light")
        self.assertEqual(infer_factory_theme(["#08172a", "#0d2240"]), "blueprint-tech")
        self.assertEqual(infer_factory_theme(["#141416", "#1f2024"]), "tech-dark")

    def test_from_video_api_installs_skill_serves_report_blocks_traversal_and_deletes_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref_mp4 = _make_ref_video(root / "sample_ref.mp4", width=720, height=1280, color1="0xF4EFE6", color2="0xEFE7DA")

            app = create_app(root_dir=root)
            client = app.test_client()

            with ref_mp4.open("rb") as fh:
                res = client.post(
                    "/api/skills/from-video",
                    data={
                        "video": (io.BytesIO(fh.read()), "sample_ref.mp4"),
                        "name": "暖纸科普参考风",
                        "skill_id": "ref-warm-demo",
                    },
                    content_type="multipart/form-data",
                )
            self.assertEqual(res.status_code, 201, res.get_json())
            body = res.get_json()
            self.assertEqual(body["id"], "ref-warm-demo")
            self.assertEqual(body["name"], "暖纸科普参考风")
            self.assertTrue(body["has_reference_report"])
            rep = body["reference_report"]
            self.assertEqual(rep["summary"]["aspect_ratio"], "9:16")
            self.assertEqual(rep["summary"]["recommended_theme"], "editorial-paper")
            self.assertTrue(rep["report_url"].endswith("/api/skills/ref-warm-demo/report/report.html"))

            # GET /api/skills/<id> includes reference_report metadata
            detail = client.get("/api/skills/ref-warm-demo").get_json()
            self.assertTrue(detail["has_reference_report"])
            self.assertTrue(detail["reference_report"]["report_url"])

            # Report HTML & storyboard are servable, while path traversal is blocked
            r_html = client.get("/api/skills/ref-warm-demo/report/report.html")
            self.assertEqual(r_html.status_code, 200)
            self.assertIn("html", r_html.get_data(as_text=True).lower())
            r_trav = client.get("/api/skills/ref-warm-demo/report/../../etc/passwd")
            self.assertIn(r_trav.status_code, (400, 404))

            # Uninstalling custom skill cleans up its reference_report directory cleanly
            del_res = client.delete("/api/skills/ref-warm-demo")
            self.assertEqual(del_res.status_code, 200)
            self.assertFalse((root / "skills" / "ref-warm-demo").exists())

    def test_qa_duration_target_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "dur-proj"
            (pdir / "output").mkdir(parents=True)
            mp4 = _make_ref_video(pdir / "output" / "dur-proj.mp4", width=320, height=180)
            srt = pdir / "output" / "dur-proj.srt"
            srt.write_text("1\n00:00:00,000 --> 00:00:03,000\n测试字幕\n", encoding="utf-8")

            manifest = TimelineManifest(
                fps=30,
                width=320,
                height=180,
                total_samples=24000 * 3,
                total_duration_ms=3000,
                total_frames=90,
                scenes=[
                    SceneTimeline(
                        scene_id="s01",
                        scene_index=0,
                        start_sample=0,
                        end_sample=24000 * 3,
                        start_ms=0,
                        end_ms=3000,
                        duration_ms=3000,
                        frame_count=90,
                        audio_path="work/s01.wav",
                        beats=[BeatTiming(beat_id="b01", beat_index=0, local_start_ms=0, local_end_ms=3000, anim_end_ms=300)],
                        subtitles=[
                            SubtitleCue(
                                index=1,
                                text="测试字幕",
                                global_start_ms=0,
                                global_end_ms=3000,
                                local_start_ms=0,
                                local_end_ms=3000,
                            )
                        ],
                    )
                ],
            )

            # 1) No target_duration_sec -> no_target
            script_no_target = VideoScript.model_validate(
                {
                    "meta": {"title": "无目标时长"},
                    "scenes": [{"id": "s01", "template": "hero", "title": "测试", "beats": [{"id": "b01", "lines": [{"text": "测试字幕"}]}]}],
                }
            )
            save_script(script_no_target, pdir / "script.yaml")
            rep0 = run_qa_checks(pdir, manifest, srt)
            self.assertEqual(rep0["checks"]["duration_target"]["status"], "no_target")
            self.assertTrue(rep0["checks"]["duration_target"]["passed"])

            # 2) Target 45s vs actual ~3s -> duration_drift_warning (advisory passed=True)
            script_far = VideoScript.model_validate(
                {
                    "meta": {"title": "目标偏差", "target_duration_sec": 45},
                    "scenes": [{"id": "s01", "template": "hero", "title": "测试", "beats": [{"id": "b01", "lines": [{"text": "测试字幕"}]}]}],
                }
            )
            save_script(script_far, pdir / "script.yaml")
            rep1 = run_qa_checks(pdir, manifest, srt)
            dt1 = rep1["checks"]["duration_target"]
            self.assertEqual(dt1["status"], "duration_drift_warning")
            self.assertTrue(dt1["passed"])
            self.assertTrue(dt1["warnings"])


if __name__ == "__main__":
    unittest.main()
