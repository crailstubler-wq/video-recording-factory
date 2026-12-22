import base64
import json
import math
import struct
import sys
import tempfile
import types
import unittest
import wave
from pathlib import Path
from unittest.mock import MagicMock, patch

from factory.config import FactoryConfig, ResolvedVoice
from factory.schema import VideoScript
from factory.timeline import _align_whole_line_segments, build_timeline_and_srt
from factory.tts import create_tts_provider
from factory.tts.base import SAMPLE_RATE, TTSProvider, read_word_timestamps, write_pcm16_to_wav, write_word_timestamps
from factory.tts.kokoro import KokoroTTSProvider
from factory.tts.volcengine import VolcengineTTSProvider


def _tone_pcm(num_samples: int, amp: int = 8000) -> bytes:
    samples = [int(amp * math.sin(2 * math.pi * 320 * i / SAMPLE_RATE)) for i in range(num_samples)]
    return struct.pack(f"<{num_samples}h", *samples)


def _silence_pcm(num_samples: int) -> bytes:
    return b"\x00\x00" * num_samples


class WholeLineStubTTS(TTSProvider):
    supports_whole_line_alignment = True

    def __init__(self, cache_dir: Path, pcm_bytes: bytes, words: list[dict] | None = None):
        super().__init__(cache_dir, ResolvedVoice(profile="pro", provider="volcengine", voice="stub"))
        self._pcm = pcm_bytes
        self._words = words
        self.calls: list[str] = []

    def _synthesize_to_wav(self, text: str, dst_wav: Path) -> None:
        self.calls.append(text)
        write_pcm16_to_wav(self._pcm, dst_wav, trim=False)
        if self._words:
            write_word_timestamps(dst_wav, self._words)


class TestPhase3ProsodyAndKokoro(unittest.TestCase):
    def test_acoustic_breath_valley_snaps_subtitle_cut_to_real_pause(self):
        # Clause 1 active tone: 0.00s..1.10s (26400 samples)
        # Real breath silence gap: 1.10s..1.30s (4800 samples, midpoint 1.20s = 28800)
        # Clause 2 active tone: 1.30s..2.00s (16800 samples)
        # Equal-length clauses would naively predict 1.00s (24000), but acoustic valley MUST snap inside 1.10s..1.30s!
        pcm = _tone_pcm(26400) + _silence_pcm(4800) + _tone_pcm(16800)
        segments = ["这是前半段讲解内容，", "这是后半段讲解内容。"]
        ranges = _align_whole_line_segments(pcm, segments, word_timestamps=None)
        self.assertEqual(len(ranges), 2)
        self.assertEqual(ranges[0][0], 0)
        self.assertEqual(ranges[0][1], ranges[1][0])
        self.assertEqual(ranges[1][1], 48000)
        cut_sample = ranges[0][1]
        self.assertGreaterEqual(cut_sample, 26400)
        self.assertLessEqual(cut_sample, 31200)

    def test_whole_line_synthesis_calls_tts_once_and_uses_native_word_timestamps(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            text = "大家好，今天我们来拆解企业级智能安全检测方案，看它如何实现查得广与判得准。"
            pcm = _tone_pcm(SAMPLE_RATE * 4)  # 4.0s
            # Supply native word timestamps putting clause 1 end at 1400ms, clause 2 end at 2800ms
            words = [
                {"word": "大家好今天我们来拆解企业级智能安全检测方案", "start_ms": 0, "end_ms": 1400},
                {"word": "看它如何实现查得广与判得准", "start_ms": 1450, "end_ms": 3900},
            ]
            tts = WholeLineStubTTS(root / "cache", pcm, words=words)
            script = VideoScript.model_validate(
                {
                    "meta": {"title": "整句韵律测试", "fps": 30, "pacing": {"scene_lead_in_ms": 0, "inter_line_ms": 0, "scene_tail_out_ms": 0}},
                    "scenes": [{"id": "s01", "template": "hero", "beats": [{"id": "b01", "lines": [{"text": text}]}]}],
                }
            )
            manifest, srt_path = build_timeline_and_srt(script, root, tts)
            # Synthesized the ENTIRE sentence in ONE single TTS request (prosody preserved!)
            self.assertEqual(tts.calls, [text])
            cues = manifest.scenes[0].subtitles
            self.assertGreaterEqual(len(cues), 2)
            self.assertEqual(cues[0].local_start_ms, 0)
            self.assertEqual(cues[0].local_end_ms, 1400)
            self.assertEqual(cues[1].local_start_ms, 1400)
            self.assertEqual(cues[-1].local_end_ms, 4000)
            self.assertEqual(manifest.total_samples % 800, 0)
            self.assertTrue(srt_path.is_file())

    def test_volcengine_captures_word_timestamps_with_trim_offset(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text("VOLC_API_KEY=fake-key\n", encoding="utf-8")
            cfg = FactoryConfig.from_root(root)
            provider = VolcengineTTSProvider(root / "cache", cfg.resolve_voice(profile="pro"), 1.0, cfg)

            # 200ms leading silence (4800 samples) + 500ms tone (12000 samples)
            raw_pcm = _silence_pcm(4800) + _tone_pcm(12000)
            lines = [
                json.dumps({"code": 0, "data": base64.b64encode(raw_pcm).decode("ascii")}),
                json.dumps(
                    {
                        "code": 0,
                        "sentence": {
                            "text": "你好世界",
                            "words": [
                                {"word": "你好", "startTime": 0.2, "endTime": 0.45},
                                {"word": "世界", "startTime": 0.45, "endTime": 0.70},
                            ],
                        },
                    }
                ),
                json.dumps({"code": 20000000, "message": "OK"}),
            ]
            fake_resp = MagicMock(status_code=200, headers={"X-Tt-Logid": "ts-1"})
            fake_resp.iter_lines.return_value = lines
            fake_resp.__enter__.return_value = fake_resp
            fake_resp.__exit__.return_value = False

            with patch.object(provider.client, "stream", return_value=fake_resp):
                wav = provider.synthesize("你好世界")

            ts = read_word_timestamps(wav)
            self.assertIsNotNone(ts)
            self.assertEqual(len(ts), 2)
            # Trimming keeps 45ms pad from 200ms lead -> shifted by ~155ms
            self.assertLess(ts[0]["end_ms"], 400)
            self.assertGreater(ts[1]["end_ms"], ts[0]["end_ms"])
            provider.close()

    def test_volcengine_tts3_streaming_protocol_and_alignment_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text(
                "VOLC_API_KEY=fake-key\nVOLC_RESOURCE_ID=seed-tts-3.0\nVOLC_DEFAULT_SPEAKER=multi_male_m191_v3_uranus_bigtts\n",
                encoding="utf-8",
            )
            cfg = FactoryConfig.from_root(root)
            provider = VolcengineTTSProvider(root / "cache", cfg.resolve_voice(profile="pro"), 1.15, cfg)
            self.assertTrue(provider._use_tts3)

            raw_pcm = _tone_pcm(12000)
            lines = [
                json.dumps({"event": "ready", "session_id": "s1"}),
                json.dumps({"event": "audio", "audio": base64.b64encode(raw_pcm).decode("ascii")}),
                json.dumps(
                    {
                        "event": "alignment",
                        "text": "你好世界",
                        "words": [
                            {"word": "你", "startTime": 0.05, "endTime": 0.15},
                            {"word": "好", "startTime": 0.15, "endTime": 0.25},
                            {"word": "世", "startTime": 0.25, "endTime": 0.35},
                            {"word": "界", "startTime": 0.35, "endTime": 0.48},
                        ],
                    }
                ),
                json.dumps({"event": "final", "is_final": True}),
            ]
            fake_resp = MagicMock(status_code=200, headers={})
            fake_resp.iter_lines.return_value = lines
            fake_resp.__enter__.return_value = fake_resp
            fake_resp.__exit__.return_value = False

            with patch.object(provider.client, "stream", return_value=fake_resp) as mock_stream:
                wav = provider.synthesize("你好世界")
                called_url = mock_stream.call_args.args[1]
                sent_body = mock_stream.call_args.kwargs["json"]
                self.assertIn("voice.cn-beijing.volces.com/api/v3/text-to-speech/multi_male_m191_v3_uranus_bigtts/streaming", called_url)
                self.assertEqual(sent_body["model_id"], "doubao-seed-tts-3.0")
                self.assertEqual(sent_body["voice_settings"]["speed"], 1.15)
                self.assertTrue(sent_body["enable_subtitle"])

            ts = read_word_timestamps(wav)
            self.assertIsNotNone(ts)
            self.assertEqual(len(ts), 4)
            self.assertEqual(ts[0]["word"], "你")
            provider.close()

    def test_kokoro_provider_resolution_missing_weights_and_mocked_synthesis(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = FactoryConfig.from_root(root)
            voice = cfg.resolve_voice(profile="local-hd")
            self.assertEqual(voice.provider, "kokoro")
            self.assertEqual(voice.voice, "zm_yunjian")

            provider = create_tts_provider(cfg, root / "cache", profile="local-hd")
            self.assertIsInstance(provider, KokoroTTSProvider)
            self.assertTrue(provider.supports_whole_line_alignment)

            # Missing model files yields clear setup hint
            fake_mod = types.ModuleType("kokoro_onnx")
            class FakeKokoro:
                def __init__(self, m, v):
                    self.m, self.v = m, v
                def create(self, text, voice, speed, lang):
                    return [0.4 * math.sin(2 * math.pi * 440 * i / 24000) for i in range(6000)], 24000
            fake_mod.Kokoro = FakeKokoro

            with patch.dict(sys.modules, {"kokoro_onnx": fake_mod}):
                with self.assertRaisesRegex(RuntimeError, "Kokoro-82M"):
                    provider.synthesize("本地神经语音测试")

                # Once model files exist, synthesis writes a valid 24kHz 16-bit mono WAV
                kdir = root / "voices" / "kokoro"
                kdir.mkdir(parents=True)
                (kdir / "kokoro-v1.1-zh.onnx").write_bytes(b"stub")
                (kdir / "voices-v1.1-zh.bin").write_bytes(b"stub")
                wav = provider.synthesize("本地神经语音测试")
                with wave.open(str(wav), "rb") as wf:
                    self.assertEqual((wf.getframerate(), wf.getnchannels(), wf.getsampwidth()), (24000, 1, 2))
                    self.assertGreater(wf.getnframes(), 2400)

    def test_closing_quote_splitter_and_non_speakable_tts_guard(self):
        from factory.ppt_ingest import split_into_spoken_sentences

        text = "安全负责人说，“这里面有几条高危。明天会上，我到底该怎么讲？”\n下一句继续。"
        parts = split_into_spoken_sentences(text)
        self.assertEqual(
            parts,
            [
                "安全负责人说，“这里面有几条高危。",
                "明天会上，我到底该怎么讲？”",
                "下一句继续。",
            ],
        )
        # Standalone closing quote on next line merges back instead of becoming an orphan
        merged = split_into_spoken_sentences("明天会上，我到底该怎么讲？\n”\n...")
        self.assertEqual(merged, ["明天会上，我到底该怎么讲？”"])

        # Pure punctuation sent to TTSProvider must emit a valid short silent WAV without calling API
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            voice = ResolvedVoice(profile="test", provider="fake", voice="v1", resource_id="")

            class ExplodingProvider(TTSProvider):
                def _synthesize_to_wav(self, text: str, dst_wav: Path) -> None:
                    raise AssertionError(f"Should not call TTS API for non-speakable text: {text!r}")

            prov = ExplodingProvider(root / "cache", voice, speed=1.0)
            wav = prov.synthesize("”")
            with wave.open(str(wav), "rb") as wf:
                self.assertEqual((wf.getframerate(), wf.getnchannels(), wf.getsampwidth()), (24000, 1, 2))
                self.assertEqual(wf.getnframes(), 24000 * 120 // 1000)

    def test_volcengine_tts3_retries_transient_internal_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text(
                "VOLC_API_KEY=test-key\nVOLC_RESOURCE_ID=seed-tts-3.0\nVOLC_DEFAULT_SPEAKER=multi_male_m191_v3_uranus_bigtts\n",
                encoding="utf-8",
            )
            cfg = FactoryConfig.from_root(root)
            provider = create_tts_provider(cfg, root / "cache", profile="pro", speed=1.0)
            pcm = _tone_pcm(4800)

            err_resp = MagicMock(status_code=200, headers={"X-Tt-Logid": "log-err"})
            err_resp.iter_lines.return_value = [
                json.dumps({"event": "error", "error": {"type": "internal_error", "code": "internal_error", "message": "oops"}})
            ]
            err_resp.__enter__.return_value = err_resp
            err_resp.__exit__.return_value = False

            ok_resp = MagicMock(status_code=200, headers={"X-Tt-Logid": "log-ok"})
            ok_resp.iter_lines.return_value = [
                json.dumps({"event": "audio", "audio": base64.b64encode(pcm).decode("ascii")}),
                json.dumps({"event": "final", "is_final": True}),
            ]
            ok_resp.__enter__.return_value = ok_resp
            ok_resp.__exit__.return_value = False

            with patch.object(provider.client, "stream", side_effect=[err_resp, ok_resp]) as mock_stream, \
                 patch("factory.tts.volcengine.time.sleep") as mock_sleep:
                wav = provider.synthesize("重试测试")
                self.assertEqual(mock_stream.call_count, 2)
                mock_sleep.assert_called_once()
                self.assertTrue(wav.is_file())
            provider.close()


if __name__ == "__main__":
    unittest.main()
