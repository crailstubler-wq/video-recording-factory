import base64
import json
import io
import os
import struct
import subprocess
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest.mock import MagicMock, patch

from factory.config import FactoryConfig, ResolvedVoice
from factory.tts import create_tts_provider
from factory.tts.base import SAMPLE_RATE, trim_pcm16_silence
from factory.tts.edge import EdgeTTSProvider
from factory.tts.macos_say import MacOSSayProvider
from factory.tts.volc_clone import clone_personal_voice, validate_custom_speaker_id
from factory.tts.volcengine import VolcengineTTSProvider


def _make_sine_pcm(num_samples: int = 12000, amp: int = 8000) -> bytes:
    samples = [amp if (i // 50) % 2 == 0 else -amp for i in range(num_samples)]
    return struct.pack(f"<{num_samples}h", *samples)


def _make_mock_stream_resp(status_code: int = 200, lines=None, body_bytes: bytes = b"", logid: str = "log-123"):
    fake_resp = MagicMock()
    fake_resp.status_code = status_code
    fake_resp.headers = {"X-Tt-Logid": logid}
    fake_resp.iter_lines.return_value = lines or []
    fake_resp.read.return_value = body_bytes
    fake_resp.__enter__.return_value = fake_resp
    fake_resp.__exit__.return_value = False
    return fake_resp


class TestTTSProviders(unittest.TestCase):
    def setUp(self) -> None:
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("VOLC_", "EDGE_", "VIDEO_FACTORY_"))
        }
        self._env_patcher = patch.dict(os.environ, clean_env, clear=True)
        self._env_patcher.start()

    def tearDown(self) -> None:
        self._env_patcher.stop()

    def test_macos_say_produces_24khz_16bit_mono_wav_and_caches(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "tts_cache"
            voice = ResolvedVoice(profile="draft", provider="macos_say", voice="Tingting")
            provider = MacOSSayProvider(cache_dir=cache_dir, voice=voice, speed=1.0)

            wav1 = provider.synthesize("你好，欢迎测试视频工厂。")
            self.assertTrue(wav1.exists())
            with wave.open(str(wav1), "rb") as wf:
                self.assertEqual(wf.getframerate(), 24000)
                self.assertEqual(wf.getnchannels(), 1)
                self.assertEqual(wf.getsampwidth(), 2)
                self.assertGreater(wf.getnframes(), 2400)

            # Second call hits SHA-256 cache without re-running subprocess
            with patch("subprocess.run", side_effect=AssertionError("Should hit cache")):
                wav2 = provider.synthesize("你好，欢迎测试视频工厂。")
            self.assertEqual(wav1, wav2)

            # Flag-like leading text (-v ...) must not inject CLI flags into /usr/bin/say
            wav_dash = provider.synthesize("-v NonExistentFlag 测试横杠开头防注入")
            self.assertTrue(wav_dash.exists())
            with wave.open(str(wav_dash), "rb") as wf:
                self.assertEqual(wf.getframerate(), 24000)
                self.assertEqual(wf.getnchannels(), 1)
                self.assertGreater(wf.getnframes(), 2400)

    def test_edge_tts_provider_converts_to_24khz_wav_and_retries_transient_errors(self):
        real_run = subprocess.run
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "edge_cache"
            voice = ResolvedVoice(profile="free", provider="edge", voice="zh-CN-YunxiNeural")
            provider = EdgeTTSProvider(cache_dir=cache_dir, voice=voice, speed=1.2)

            edge_calls = []

            def fake_run(cmd, *args, **kwargs):
                if cmd and cmd[0] == "edge-tts":
                    edge_calls.append(list(cmd))
                    if len(edge_calls) == 1:
                        raise subprocess.CalledProcessError(1, cmd, stderr=b"transient websocket reset")
                    file_idx = cmd.index("--file") + 1
                    media_idx = cmd.index("--write-media") + 1
                    spoken_txt = Path(cmd[file_idx]).read_text(encoding="utf-8")
                    self.assertEqual(spoken_txt, "-16 LUFS 响度标准化测试")
                    self.assertIn("--rate=+20%", cmd)
                    # Write a 44.1kHz stereo WAV into media path so real ffmpeg downmixes & resamples to 24kHz mono
                    out_media = Path(cmd[media_idx])
                    stereo_44k = _make_sine_pcm(44100 * 2, amp=7000)
                    with wave.open(str(out_media), "wb") as wf:
                        wf.setnchannels(2)
                        wf.setsampwidth(2)
                        wf.setframerate(44100)
                        wf.writeframes(stereo_44k)
                    return subprocess.CompletedProcess(cmd, 0, b"", b"")
                return real_run(cmd, *args, **kwargs)

            real_sleep = time.sleep
            backoff_sleeps = []

            def fast_sleep(secs: float) -> None:
                if secs >= 0.5:
                    backoff_sleeps.append(secs)
                else:
                    real_sleep(secs)

            with patch("factory.tts.edge.time.sleep", side_effect=fast_sleep), patch(
                "factory.tts.edge.subprocess.run", side_effect=fake_run
            ):
                out_wav = provider.synthesize("-16 LUFS 响度标准化测试")
                self.assertEqual(len(edge_calls), 2)
                self.assertEqual(backoff_sleeps, [1.2])

            with wave.open(str(out_wav), "rb") as wf:
                self.assertEqual(wf.getframerate(), 24000)
                self.assertEqual(wf.getnchannels(), 1)
                self.assertEqual(wf.getsampwidth(), 2)
                self.assertGreater(wf.getnframes(), 18000)

            # Verify 3 consecutive failures raise RuntimeError and leave no .tmp.wav behind
            with patch("factory.tts.edge.sys.platform", "linux"), patch("factory.tts.edge.time.sleep"), patch(
                "factory.tts.edge.subprocess.run",
                side_effect=subprocess.CalledProcessError(1, ["edge-tts"], stderr=b"offline"),
            ):
                with self.assertRaises(RuntimeError):
                    provider.synthesize("必定失败的测试句子")
            leftover_tmps = list(cache_dir.glob("*.tmp.wav"))
            self.assertEqual(leftover_tmps, [])

    def test_edge_failure_reports_safe_diagnostic_and_uses_separate_macos_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            provider = EdgeTTSProvider(Path(tmp), ResolvedVoice("free", "edge", "zh-CN-YunxiNeural"))
            stderr = (b"aiohttp.client_exceptions.WSServerHandshakeError: 403, "
                      b"message='Invalid response status', url='https://example.test/?token=secret-value'\n")
            error = subprocess.CalledProcessError(1, ["edge-tts"], stderr=stderr)
            fallback_path = Path(tmp) / "fallback.wav"
            with patch("factory.tts.edge.sys.platform", "darwin"), patch("factory.tts.edge.time.sleep"), \
                 patch("factory.tts.edge.subprocess.run", side_effect=error), \
                 patch("factory.tts.edge.MacOSSayProvider.synthesize", return_value=fallback_path) as fallback, \
                 patch("sys.stderr") as output:
                self.assertEqual(provider.synthesize("测试"), fallback_path)
                fallback.assert_called_once_with("测试")
                notice = "".join(call.args[0] for call in output.write.call_args_list)
                self.assertIn("HTTP 403", notice)
                self.assertIn("WSServerHandshakeError", notice)
                self.assertIn("Tingting", notice)
                self.assertNotIn("secret-value", notice)
                self.assertFalse(provider.cache_path_for("测试").exists())

            with patch("factory.tts.edge.sys.platform", "linux"), patch("factory.tts.edge.time.sleep"), \
                 patch("factory.tts.edge.subprocess.run", side_effect=error):
                provider = EdgeTTSProvider(Path(tmp), ResolvedVoice("free", "edge", "zh-CN-YunxiNeural"))
                with self.assertRaises(RuntimeError) as caught:
                    provider.synthesize("测试")
                self.assertIn("HTTP 403", str(caught.exception))
                self.assertNotIn("secret-value", str(caught.exception))

    def test_edge_failed_instance_uses_local_voice_and_cache_for_later_segments(self):
        with tempfile.TemporaryDirectory() as tmp:
            voice = ResolvedVoice("free", "edge", "zh-CN-YunxiNeural")
            provider = EdgeTTSProvider(Path(tmp), voice)
            error = subprocess.CalledProcessError(1, ["edge-tts"], stderr=b"WSServerHandshakeError: 403, message='failed'")

            def make_local_wav(_provider, _text, dst):
                with wave.open(str(dst), "wb") as wav:
                    wav.setnchannels(1)
                    wav.setsampwidth(2)
                    wav.setframerate(24000)
                    wav.writeframes(_make_sine_pcm())

            with patch("factory.tts.edge.sys.platform", "darwin"), patch("factory.tts.edge.time.sleep"), \
                 patch("factory.tts.edge.subprocess.run", side_effect=error) as run, \
                 patch.object(MacOSSayProvider, "_synthesize_to_wav", autospec=True, side_effect=make_local_wav) as local, \
                 patch("sys.stderr") as output:
                first = provider.synthesize("第一句")
                second = provider.synthesize("第二句")
                self.assertEqual(provider.synthesize("第二句"), second)
                self.assertEqual(run.call_count, 3)
                self.assertEqual(local.call_count, 2)
                self.assertNotEqual(first, provider.cache_path_for("第一句"))
                self.assertNotEqual(second, provider.cache_path_for("第二句"))
                self.assertIn("不再重试 Edge", "".join(call.args[0] for call in output.write.call_args_list))
                EdgeTTSProvider(Path(tmp), voice).synthesize("第三句")
                self.assertEqual(run.call_count, 6)

    def test_edge_fallback_failure_does_not_leak_subprocess_details(self):
        with tempfile.TemporaryDirectory() as tmp:
            provider = EdgeTTSProvider(Path(tmp), ResolvedVoice("free", "edge", "voice"))
            with patch("factory.tts.edge.sys.platform", "darwin"), patch("factory.tts.edge.time.sleep"), \
                 patch("factory.tts.edge.subprocess.run", side_effect=FileNotFoundError()), \
                 patch("factory.tts.edge.MacOSSayProvider.synthesize", side_effect=RuntimeError("secret-value")), \
                 patch("sys.stderr"):
                with self.assertRaises(RuntimeError) as caught:
                    provider.synthesize("测试")
                self.assertIn("降级也失败", str(caught.exception))
                self.assertNotIn("secret-value", str(caught.exception))

    def test_volcengine_v3_chunked_ndjson_decoding_to_24khz_wav(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text("VOLC_API_KEY=fake-volc-key\n", encoding="utf-8")
            cfg = FactoryConfig.from_root(root)
            voice = cfg.resolve_voice(profile="pro")
            provider = VolcengineTTSProvider(
                cache_dir=root / "tts_cache",
                voice=voice,
                speed=1.0,
                config=cfg,
            )

            raw_pcm = _make_sine_pcm(12000)
            chunk1 = json.dumps({"code": 0, "data": base64.b64encode(raw_pcm[:6000]).decode("ascii")})
            chunk2 = json.dumps({"code": 0, "data": base64.b64encode(raw_pcm[6000:]).decode("ascii")})
            done_chunk = json.dumps({"code": 20000000, "message": "OK"})

            fake_resp = _make_mock_stream_resp(200, lines=[chunk1, chunk2, done_chunk])

            with patch.object(provider.client, "stream", return_value=fake_resp) as mock_stream:
                out_wav = provider.synthesize("豆包大模型语音流式测试")
                call_headers = mock_stream.call_args.kwargs["headers"]
                self.assertEqual(call_headers["X-Api-Key"], "fake-volc-key")
                self.assertEqual(call_headers["X-Api-Resource-Id"], "seed-tts-2.0")

            with wave.open(str(out_wav), "rb") as wf:
                self.assertEqual(wf.getframerate(), 24000)
                self.assertEqual(wf.getnchannels(), 1)
                self.assertGreater(wf.getnframes(), 10000)
            provider.close()

    def test_volcengine_retries_500_429_and_supports_legacy_app_access_headers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text(
                "VOLC_APP_ID=legacy-app-123\nVOLC_ACCESS_KEY=legacy-secret-456\n",
                encoding="utf-8",
            )
            cfg = FactoryConfig.from_root(root)
            with create_tts_provider(cfg, root / "tts_cache", profile="pro", speed=1.1) as provider:
                self.assertIsInstance(provider, VolcengineTTSProvider)
                raw_pcm = _make_sine_pcm(12000)
                ok_lines = [
                    json.dumps({"code": 0, "data": base64.b64encode(raw_pcm).decode("ascii")}),
                    json.dumps({"code": 20000000, "message": "OK"}),
                ]
                resps = [
                    _make_mock_stream_resp(500, logid="err-500"),
                    _make_mock_stream_resp(429, logid="err-429"),
                    _make_mock_stream_resp(200, lines=ok_lines, logid="ok-200"),
                ]
                with patch("factory.tts.volcengine.time.sleep") as mock_sleep, patch.object(
                    provider.client, "stream", side_effect=resps
                ) as mock_stream:
                    out_wav = provider.synthesize("旧版双密钥与退避重试测试")
                    self.assertEqual(mock_stream.call_count, 3)
                    self.assertEqual(mock_sleep.call_count, 2)
                    req_ids = set()
                    for call in mock_stream.call_args_list:
                        hdrs = call.kwargs["headers"]
                        self.assertNotIn("X-Api-Key", hdrs)
                        self.assertEqual(hdrs["X-Api-App-Id"], "legacy-app-123")
                        self.assertEqual(hdrs["X-Api-Access-Key"], "legacy-secret-456")
                        req_ids.add(hdrs["X-Api-Request-Id"])
                    self.assertEqual(len(req_ids), 3)
                    self.assertTrue(out_wav.exists())

    def test_volcengine_immediate_value_error_on_auth_or_api_code_and_missing_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. Missing credentials fails fast without sleeping
            cfg_no_key = FactoryConfig.from_root(root)
            with create_tts_provider(cfg_no_key, root / "cache1", profile="pro") as p_nokey:
                with patch("factory.tts.volcengine.time.sleep") as mock_sleep:
                    with self.assertRaises(RuntimeError):
                        p_nokey.synthesize("无密钥快速失败")
                    mock_sleep.assert_not_called()

            # 2. HTTP 401/403 raises ValueError immediately without retry
            (root / ".env").write_text("VOLC_API_KEY=bad-key\n", encoding="utf-8")
            cfg = FactoryConfig.from_root(root)
            cache_dir = root / "cache2"
            with create_tts_provider(cfg, cache_dir, profile="pro") as provider:
                resp_401 = _make_mock_stream_resp(401, body_bytes=b'{"message":"unauthorized"}', logid="auth-fail")
                with patch("factory.tts.volcengine.time.sleep") as mock_sleep, patch.object(
                    provider.client, "stream", return_value=resp_401
                ) as mock_stream:
                    with self.assertRaises(ValueError):
                        provider.synthesize("鉴权拒绝不重试")
                    self.assertEqual(mock_stream.call_count, 1)
                    mock_sleep.assert_not_called()

                # 3. Stream packet non-zero business error code raises ValueError immediately without retry
                err_pkt = json.dumps({"code": 45000001, "message": "speaker resource mismatch"})
                resp_pkt_err = _make_mock_stream_resp(200, lines=[err_pkt], logid="biz-err")
                with patch("factory.tts.volcengine.time.sleep") as mock_sleep, patch.object(
                    provider.client, "stream", return_value=resp_pkt_err
                ) as mock_stream:
                    with self.assertRaises(ValueError):
                        provider.synthesize("业务错误码不重试")
                    self.assertEqual(mock_stream.call_count, 1)
                    mock_sleep.assert_not_called()

                self.assertEqual(list(cache_dir.glob("*.tmp.wav")), [])

    def test_volc_clone_v3_registers_postpaid_voice_with_safety_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text("VOLC_API_KEY=fake-volc-key\n", encoding="utf-8")
            cfg = FactoryConfig.from_root(root)
            sample_audio = root / "my_sample.wav"
            with wave.open(str(sample_audio), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(24000)
                wf.writeframes(_make_sine_pcm(24000))

            fake_post_resp = MagicMock()
            fake_post_resp.status_code = 200
            fake_post_resp.headers = {"X-Tt-Logid": "clone-log-1"}
            fake_post_resp.json.return_value = {
                "code": 0,
                "status": 2,
                "speaker_id": "custom_kunli_voice01",
            }

            with patch("httpx.post", return_value=fake_post_resp) as mock_post:
                entry = clone_personal_voice(
                    config=cfg,
                    audio_path=sample_audio,
                    alias="my-voice",
                    custom_speaker_id="custom_kunli_voice01",
                )
                sent_json = mock_post.call_args.kwargs["json"]
                self.assertEqual(sent_json["speaker_id"], "custom_speaker_id")
                self.assertEqual(sent_json["custom_speaker_id"], "custom_kunli_voice01")

            self.assertTrue(entry["is_postpaid_custom"])
            self.assertFalse(entry["confirmed_for_production"])
            # Router must block unconfirmed postpaid voice until user confirms
            with self.assertRaises(PermissionError):
                create_tts_provider(cfg, root / "cache", profile="my-voice")

            cfg.registry.confirm("my-voice")
            cloned_provider = create_tts_provider(cfg, root / "cache", profile="my-voice")
            self.assertEqual(cloned_provider.voice.resource_id, "seed-icl-2.0")
            cloned_provider.close()

    def test_volc_clone_prepaid_demo_download_and_custom_id_validation(self):
        # Validate Volcengine forbidden custom_speaker_id rules
        for bad_id in (
            "short1",
            "1starts_with_digit",
            "ends_with_underscore_",
            "ends_with_hyphen-",
            "custom_speaker_id",
            "S_reserved_slot01",
            "ICL_reserved_clone",
            "MIX_reserved_voice",
            "BV700_streaming_v1",
            "kunli_voice_tob",
            "kunli_voice_streaming",
            "kunli_voice_bigtts",
        ):
            with self.assertRaises(ValueError, msg=f"Expected ValueError for {bad_id}"):
                validate_custom_speaker_id(bad_id)

        self.assertEqual(validate_custom_speaker_id("kunli_voice_v1"), "kunli_voice_v1")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text("VOLC_API_KEY=fake-volc-key\n", encoding="utf-8")
            cfg = FactoryConfig.from_root(root)
            sample_audio = root / "sample.m4a"
            sample_audio.write_bytes(b"fake-m4a-audio-payload")

            # Reject path-traversal alias before any network call
            with patch("httpx.post") as mock_post:
                with self.assertRaises(ValueError):
                    clone_personal_voice(
                        config=cfg,
                        audio_path=sample_audio,
                        alias="../escape",
                        speaker_id="S_slot_001",
                    )
                # Reject passing both speaker_id and custom_speaker_id
                with self.assertRaises(ValueError):
                    clone_personal_voice(
                        config=cfg,
                        audio_path=sample_audio,
                        alias="my-voice",
                        speaker_id="S_slot_001",
                        custom_speaker_id="kunli_voice_01",
                    )
                mock_post.assert_not_called()

            fake_post_resp = MagicMock()
            fake_post_resp.status_code = 200
            fake_post_resp.headers = {"X-Tt-Logid": "clone-prepaid-1"}
            fake_post_resp.json.return_value = {
                "code": 0,
                "status": 2,
                "speaker_id": "S_prepaid_888",
                "speaker_status": [
                    {"speaker_id": "S_prepaid_888", "demo_audio": "https://example.com/demo.wav"}
                ],
            }

            demo_buf = io.BytesIO()
            with wave.open(demo_buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(24000)
                wf.writeframes(_make_sine_pcm(2400))
            demo_wav_bytes = demo_buf.getvalue()
            fake_get_resp = MagicMock()
            fake_get_resp.status_code = 200
            fake_get_resp.content = demo_wav_bytes

            with patch("httpx.post", return_value=fake_post_resp) as mock_post, patch(
                "httpx.get", return_value=fake_get_resp
            ) as mock_get:
                entry = clone_personal_voice(
                    config=cfg,
                    audio_path=sample_audio,
                    alias="vip-voice",
                    speaker_id="S_prepaid_888",
                    reference_text="这是一段用于声音复刻对齐的参考文本。",
                )
                sent_json = mock_post.call_args.kwargs["json"]
                self.assertEqual(sent_json["speaker_id"], "S_prepaid_888")
                self.assertNotIn("custom_speaker_id", sent_json)
                self.assertEqual(sent_json["audio"]["format"], "m4a")
                self.assertEqual(sent_json["text"], "这是一段用于声音复刻对齐的参考文本。")
                mock_get.assert_called_once_with(
                    "https://example.com/demo.wav", follow_redirects=True, timeout=30.0
                )

            self.assertFalse(entry["is_postpaid_custom"])
            self.assertTrue(entry["confirmed_for_production"])
            demo_path = Path(entry["demo_audio_path"])
            self.assertTrue(demo_path.exists())
            with wave.open(str(demo_path), "rb") as wf:
                self.assertEqual(wf.getnchannels(), 1)
                self.assertEqual(wf.getframerate(), 24000)
                self.assertGreater(wf.getnframes(), 0)

            # Prepaid voice is immediately usable without confirm()
            with create_tts_provider(cfg, root / "cache", profile="vip-voice") as provider:
                self.assertEqual(provider.voice.voice, "S_prepaid_888")
                self.assertEqual(provider.voice.resource_id, "seed-icl-2.0")

    def test_context_manager_cleanup_and_silence_trimming_hygiene(self):
        # Silence trimmer trims edge silence while preserving 45ms (1080 samples) pad
        lead_silence = struct.pack("<2000h", *([0] * 2000))
        active_tone = _make_sine_pcm(4000, amp=6000)
        tail_silence = struct.pack("<3000h", *([0] * 3000))
        trimmed = trim_pcm16_silence(lead_silence + active_tone + tail_silence)
        trimmed_samples = len(trimmed) // 2
        expected_pad = int(SAMPLE_RATE * 0.045)
        self.assertEqual(trimmed_samples, 4000 + 2 * expected_pad)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text("VOLC_API_KEY=fake-key\n", encoding="utf-8")
            cfg = FactoryConfig.from_root(root)

            # Invalid non-positive / NaN speed must fail cleanly without leaking client
            for bad_speed in (0.0, -1.0, float("nan"), float("inf")):
                with self.assertRaises(ValueError):
                    create_tts_provider(cfg, root / "cache", profile="pro", speed=bad_speed)

            # Context manager closes underlying httpx.Client even when an exception occurs
            captured_provider = None
            with self.assertRaises(ValueError):
                with create_tts_provider(cfg, root / "cache", profile="pro") as p:
                    captured_provider = p
                    p.synthesize("   ")
            self.assertIsNotNone(captured_provider)
            self.assertTrue(captured_provider.client.is_closed)


if __name__ == "__main__":
    unittest.main()
