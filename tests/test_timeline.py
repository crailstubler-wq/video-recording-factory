import os
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from factory.config import ResolvedVoice
from factory.schema import TimelineManifest, VideoScript
from factory.timeline import build_timeline_and_srt, format_srt_timestamp
from factory.tts.base import SAMPLE_RATE


def make_script(lines, scene_count=1, fps=30):
    return VideoScript.model_validate({
        "meta": {"title": "测试", "fps": fps, "pacing": {
            "scene_lead_in_ms": 0, "inter_line_ms": 7, "scene_tail_out_ms": 0}},
        "scenes": [{"id": f"s{i}", "template": "hero", "beats": [
            {"id": "b1", "lines": lines}]} for i in range(scene_count)],
    })


class FakeTTS:
    voice = ResolvedVoice(profile="free", provider="fake", voice="test")

    def __init__(self, root, counts=(1001, 2402, 3999)):
        self.root = root
        self.counts = counts
        self.calls = []

    def synthesize(self, text):
        index = len(self.calls)
        self.calls.append(text)
        path = self.root / f"input-{index}.wav"
        with wave.open(str(path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(b"\x01\x00" * self.counts[index % len(self.counts)])
        return path


class TimelineTests(unittest.TestCase):
    def test_segment_audio_drives_cues_and_frame_exact_scenes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            text = "第一段讲解内容比较长一些，需要在自然停顿处分段合成，再通过实际音频长度计算字幕时间，保证每段对齐。"
            script = make_script([{"text": text}, {"text": "结尾。"}], 50)
            tts = FakeTTS(root)
            manifest, srt_path = build_timeline_and_srt(script, root, tts)
            self.assertEqual(format_srt_timestamp(65432), "00:01:05,432")
            self.assertEqual(manifest.total_samples, manifest.total_frames * 800)
            position = 0
            call = 0
            for scene in manifest.scenes:
                self.assertEqual(scene.start_sample, position)
                self.assertEqual((scene.end_sample - position) % 800, 0)
                self.assertGreaterEqual(len(scene.subtitles), 3)
                cursor = 0
                for cue_index, cue in enumerate(scene.subtitles):
                    if cue_index == len(scene.subtitles) - 1:
                        cursor += 168  # 7 ms between the two original lines
                    count = tts.counts[call % len(tts.counts)]
                    self.assertEqual(cue.local_start_ms, ((position + cursor) * 1000 + 12000) // 24000 - scene.start_ms)
                    self.assertEqual(cue.global_start_ms, ((position + cursor) * 1000 + 12000) // 24000)
                    cursor += count
                    self.assertEqual(cue.global_end_ms, ((position + cursor) * 1000 + 12000) // 24000)
                    call += 1
                with wave.open(str(root / scene.audio_path), "rb") as wf:
                    self.assertEqual(wf.getnframes(), scene.end_sample - position)
                position = scene.end_sample
            self.assertEqual("".join(tts.calls[:len(manifest.scenes[0].subtitles)-1]), text)
            self.assertEqual(TimelineManifest.model_validate_json((root / "work/timeline.json").read_text()), manifest)
            self.assertIn("00:00:00,000 -->", srt_path.read_text())

    def test_override_is_one_cue_with_actual_audio_duration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            display = "显示文本"
            script = make_script([{"text": display, "tts_text": "另一种读法" * 12}])
            tts = FakeTTS(root, (24000,))
            manifest, _ = build_timeline_and_srt(script, root, tts)
            self.assertEqual(tts.calls, ["另一种读法" * 12])
            cue, = manifest.scenes[0].subtitles
            self.assertEqual((cue.text, cue.global_start_ms, cue.global_end_ms), (display, 0, 1000))

    def test_long_override_requires_explicit_paired_lines_before_synthesis(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tts = FakeTTS(root)
            script = make_script([{"text": "显示文本很长" * 12, "tts_text": "另一种读法"}])
            with self.assertRaisesRegex(ValueError, "拆成多条 line"):
                build_timeline_and_srt(script, root, tts)
            self.assertEqual(tts.calls, [])
            self.assertFalse((root / "work").exists())

    def test_empty_audio_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaisesRegex(ValueError, "音频为空"):
                build_timeline_and_srt(make_script([{"text": "你好"}]), root, FakeTTS(root, (0,)))
            self.assertFalse((root / "output" / f"{root.name}.srt").exists())

    def test_unsafe_scene_id_and_symlink_output_rejected(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
            root = Path(tmp)
            script = make_script([{"text": "你好"}])
            script.scenes[0].id = "../escape"
            with self.assertRaisesRegex(ValueError, "场景 ID"):
                build_timeline_and_srt(script, root, FakeTTS(root))
            script.scenes[0].id = "s0"
            (root / "work").symlink_to(outside, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "符号链接"):
                build_timeline_and_srt(script, root, FakeTTS(root))
            self.assertEqual(list(Path(outside).iterdir()), [])

    def test_long_unpunctuated_text_and_global_rounding(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            text = "字" * 60
            tts = FakeTTS(root, (1000,))
            manifest, _ = build_timeline_and_srt(make_script([{"text": text}], 3, fps=30), root, tts)
            self.assertEqual(tts.calls[:3], ["字" * 26, "字" * 26, "字" * 8])
            for scene in manifest.scenes:
                for previous, following in zip(scene.subtitles, scene.subtitles[1:]):
                    self.assertEqual(previous.global_end_ms, following.global_start_ms)
                    self.assertLess(previous.global_start_ms, previous.global_end_ms)


    def test_early_punctuation_does_not_create_tiny_segments(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            text = "好，" + "长" * 51 + "。"
            tts = FakeTTS(root)
            build_timeline_and_srt(make_script([{"text": text}]), root, tts)
            self.assertEqual("".join(tts.calls), text)
            self.assertTrue(all(8 <= len(part) <= 26 for part in tts.calls))
            self.assertTrue(tts.calls[0].startswith("好，"))

    def test_atomic_replace_does_not_modify_hard_link_targets(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as other:
            root, outside = Path(tmp), Path(other)
            (root / "work/scenes_audio").mkdir(parents=True)
            (root / "output").mkdir()
            destinations = [root / "work/scenes_audio/s0.wav", root / "work/timeline.json", root / "output" / f"{root.name}.srt"]
            originals = []
            for i, dest in enumerate(destinations):
                original = outside / str(i)
                original.write_bytes(b"original content")
                os.link(original, dest)
                originals.append(original)
            build_timeline_and_srt(make_script([{"text": "你好"}]), root, FakeTTS(root))
            for original, dest in zip(originals, destinations):
                self.assertEqual(original.read_bytes(), b"original content")
                self.assertNotEqual(original.stat().st_ino, dest.stat().st_ino)

    def test_failed_atomic_replace_preserves_destination_and_cleans_temp(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            audio_dir = root / "work/scenes_audio"
            audio_dir.mkdir(parents=True)
            target = audio_dir / "s0.wav"
            target.write_bytes(b"old")
            with patch("factory.timeline.os.replace", side_effect=OSError("replace failed")):
                with self.assertRaisesRegex(OSError, "replace failed"):
                    build_timeline_and_srt(make_script([{"text": "你好"}]), root, FakeTTS(root))
            self.assertEqual(target.read_bytes(), b"old")
            self.assertEqual(list(audio_dir.iterdir()), [target])

    def test_local_times_derive_from_rounded_global_positions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = make_script([{"text": "第一句"}, {"text": "第二句"}], 10, fps=30)
            manifest, _ = build_timeline_and_srt(script, root, FakeTTS(root, (1001, 2003)))
            self.assertEqual(manifest.total_duration_ms, manifest.scenes[-1].end_ms)
            self.assertEqual(sum(sc.duration_ms for sc in manifest.scenes), manifest.total_duration_ms)
            for sc in manifest.scenes:
                self.assertEqual(sc.duration_ms, sc.end_ms - sc.start_ms)
                for cue in sc.subtitles:
                    self.assertEqual(cue.local_start_ms + sc.start_ms, cue.global_start_ms)
                    self.assertEqual(cue.local_end_ms + sc.start_ms, cue.global_end_ms)
                self.assertEqual(sc.beats[0].local_start_ms, sc.subtitles[0].local_start_ms)
                self.assertEqual(sc.beats[0].local_end_ms, sc.subtitles[-1].local_end_ms)


if __name__ == "__main__":
    unittest.main()
