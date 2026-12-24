import base64
import io
import json
import os
import struct
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import MagicMock, patch

from factory.config import FactoryConfig, ResolvedVoice
from factory.tts import QwenTTSProvider, create_tts_provider
from factory.tts.base import SAMPLE_RATE, is_valid_wav
from factory.tts.qwen import (
    DASHSCOPE_TTS_URL,
    QWEN_TTS_PRESET_VOICES,
    resolve_dashscope_api_key,
    test_qwen_tts_key,
)


def _make_wav_bytes(
    sample_rate: int = 24000,
    channels: int = 1,
    num_frames: int = 12000,
    amp: int = 7000,
) -> bytes:
    samples = []
    for i in range(num_frames):
        val = amp if (i // 40) % 2 == 0 else -amp
        for _ in range(channels):
            samples.append(val)
    pcm = struct.pack(f"<{len(samples)}h", *samples)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


def _make_http_response(
    status_code: int = 200,
    json_body=None,
    content: bytes = b"",
    headers=None,
    text: str = "",
):
    resp = MagicMock()
    resp.status_code = status_code
    resp.headers = dict(headers or {})
    resp.content = content
    if json_body is not None:
        resp.json.return_value = json_body
        resp.text = text or json.dumps(json_body, ensure_ascii=False)
    else:
        resp.json.side_effect = ValueError("not json")
        resp.text = text
    return resp


class TestQwenTTSProvider(unittest.TestCase):
    def setUp(self) -> None:
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(
                ("VOLC_", "EDGE_", "VIDEO_FACTORY_", "DASHSCOPE_", "QWEN_")
            )
        }
        self._env_patcher = patch.dict(os.environ, clean_env, clear=True)
        self._env_patcher.start()

    def tearDown(self) -> None:
        self._env_patcher.stop()

    def test_config_resolve_voice_and_factory_registration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = FactoryConfig.from_root(root)

            # Default qwen profile
            default_v = cfg.resolve_voice(profile="qwen")
            self.assertEqual(
                default_v,
                ResolvedVoice(
                    profile="qwen",
                    provider="qwen",
                    voice="Ethan",
                    resource_id="qwen3-tts-flash",
                ),
            )

            # Custom .env model & voice
            (root / ".env").write_text(
                "QWEN_TTS_MODEL=qwen3-tts-instruct-flash\n"
                "QWEN_TTS_VOICE=Serena\n",
                encoding="utf-8",
            )
            cfg_custom = FactoryConfig.from_root(root)
            custom_v = cfg_custom.resolve_voice(profile="qwen")
            self.assertEqual(custom_v.provider, "qwen")
            self.assertEqual(custom_v.resource_id, "qwen3-tts-instruct-flash")
            self.assertEqual(custom_v.voice, "Serena")

            # explicit_provider="qwen" with overrides
            override_v = cfg_custom.resolve_voice(
                profile="free",
                explicit_provider="qwen",
                explicit_voice="Cherry",
                explicit_resource_id="cosyvoice-v3-flash",
            )
            self.assertEqual(override_v.provider, "qwen")
            self.assertEqual(override_v.voice, "Cherry")
            self.assertEqual(override_v.resource_id, "cosyvoice-v3-flash")

            # Factory instantiation & whole-line alignment flag
            with create_tts_provider(cfg_custom, root / "cache", profile="qwen") as p:
                self.assertIsInstance(p, QwenTTSProvider)
                self.assertTrue(p.supports_whole_line_alignment)
                self.assertEqual(p.model_name, "qwen3-tts-instruct-flash")
                self.assertEqual(p.voice_name, "Serena")
            self.assertTrue(p.client.is_closed)

    def test_qwen3_tts_url_download_resamples_to_24k_mono_wav_and_caches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text("DASHSCOPE_API_KEY=sk-test-url-key\n", encoding="utf-8")
            cfg = FactoryConfig.from_root(root)

            stereo_44k_wav = _make_wav_bytes(sample_rate=44100, channels=2, num_frames=22050)
            api_resp = _make_http_response(
                status_code=200,
                json_body={
                    "status_code": 200,
                    "request_id": "req-url-001",
                    "code": "",
                    "message": "",
                    "output": {
                        "audio": {
                            "data": "",
                            "url": "https://oss.example.com/qwen_out.wav",
                        }
                    },
                },
            )
            dl_resp = _make_http_response(status_code=200, content=stereo_44k_wav)

            with create_tts_provider(cfg, root / "cache", profile="qwen") as provider:
                with patch.object(provider.client, "post", return_value=api_resp) as mock_post, \
                     patch.object(provider.client, "get", return_value=dl_resp) as mock_get:
                    wav1 = provider.synthesize("阿里云百炼千问语音测试。")
                    mock_post.assert_called_once()
                    self.assertEqual(mock_post.call_args.args[0], DASHSCOPE_TTS_URL)
                    headers = mock_post.call_args.kwargs["headers"]
                    self.assertEqual(headers["Authorization"], "Bearer sk-test-url-key")
                    self.assertEqual(headers["Content-Type"], "application/json")
                    body = mock_post.call_args.kwargs["json"]
                    self.assertEqual(
                        body,
                        {
                            "model": "qwen3-tts-flash",
                            "input": {
                                "text": "阿里云百炼千问语音测试。",
                                "voice": "Ethan",
                                "language_type": "Chinese",
                            },
                        },
                    )
                    mock_get.assert_called_once_with(
                        "https://oss.example.com/qwen_out.wav", follow_redirects=True
                    )

                self.assertTrue(is_valid_wav(wav1))
                with wave.open(str(wav1), "rb") as wf:
                    self.assertEqual(wf.getframerate(), SAMPLE_RATE)
                    self.assertEqual(wf.getnchannels(), 1)
                    self.assertEqual(wf.getsampwidth(), 2)
                    self.assertGreater(wf.getnframes(), 8000)

                # Second synthesis hits cache
                with patch.object(
                    provider.client, "post", side_effect=AssertionError("Should hit cache")
                ):
                    wav2 = provider.synthesize("阿里云百炼千问语音测试。")
                self.assertEqual(wav1, wav2)

    def test_qwen3_tts_base64_decode_and_instruct_field(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text(
                "QWEN_TTS_API_KEY=sk-test-b64-key\n"
                "QWEN_TTS_MODEL=qwen3-tts-instruct-flash\n"
                "QWEN_TTS_VOICE=Cherry\n"
                "QWEN_TTS_INSTRUCTION=语速适中，语气专业清晰\n",
                encoding="utf-8",
            )
            cfg = FactoryConfig.from_root(root)
            raw_wav = _make_wav_bytes(sample_rate=16000, channels=1, num_frames=8000)
            b64_wav = base64.b64encode(raw_wav).decode("ascii")

            api_resp = _make_http_response(
                status_code=200,
                json_body={
                    "request_id": "req-b64-002",
                    "output": {"audio": {"data": b64_wav, "url": ""}},
                },
            )

            with create_tts_provider(cfg, root / "cache", profile="qwen") as provider:
                with patch.object(provider.client, "post", return_value=api_resp) as mock_post, \
                     patch.object(
                         provider.client, "get", side_effect=AssertionError("Should not download URL")
                     ):
                    out_wav = provider.synthesize("指令控制与 base64 解码测试。")
                    sent_json = mock_post.call_args.kwargs["json"]
                    self.assertEqual(sent_json["model"], "qwen3-tts-instruct-flash")
                    self.assertEqual(sent_json["input"]["voice"], "Cherry")
                    self.assertEqual(
                        sent_json["input"]["instructions"], "语速适中，语气专业清晰"
                    )

                self.assertTrue(is_valid_wav(out_wav))
                with wave.open(str(out_wav), "rb") as wf:
                    self.assertEqual(wf.getframerate(), SAMPLE_RATE)
                    self.assertEqual(wf.getnchannels(), 1)

                # Changing instruction yields a distinct cache path
                cfg_other = FactoryConfig(
                    root_dir=root,
                    env={**cfg.env, "QWEN_TTS_INSTRUCTION": "语速偏快，激情澎湃"},
                    registry=cfg.registry,
                )
                with create_tts_provider(cfg_other, root / "cache", profile="qwen") as other_p:
                    self.assertNotEqual(
                        provider.cache_path_for("指令控制与 base64 解码测试。"),
                        other_p.cache_path_for("指令控制与 base64 解码测试。"),
                    )

    def test_qwen3_tts_fast_fail_on_401_403_400_with_request_id_and_missing_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing_bailian = root / "no_bailian.json"

            # Missing API key fails fast without sleeping
            cfg_empty = FactoryConfig.from_root(root)
            with patch("factory.tts.qwen.Path.home", return_value=root / "empty_home"), \
                 patch("factory.tts.qwen.time.sleep") as mock_sleep:
                with create_tts_provider(cfg_empty, root / "cache_empty", profile="qwen") as p:
                    with self.assertRaises(RuntimeError):
                        p.synthesize("无密钥测试")
                mock_sleep.assert_not_called()
            self.assertFalse(missing_bailian.exists())

            # HTTP 401 / 403 / 400 fail immediately with ValueError containing request_id
            (root / ".env").write_text("DASHSCOPE_API_KEY=sk-invalid-key\n", encoding="utf-8")
            cfg = FactoryConfig.from_root(root)
            cache_dir = root / "cache_err"
            with create_tts_provider(cfg, cache_dir, profile="qwen") as provider:
                for status_code, req_id in (
                    (401, "req-401-aaa"),
                    (403, "req-403-bbb"),
                    (400, "req-400-ccc"),
                ):
                    with self.subTest(status_code=status_code):
                        err_resp = _make_http_response(
                            status_code=status_code,
                            json_body={
                                "request_id": req_id,
                                "code": "InvalidApiKey",
                                "message": "Access denied",
                            },
                        )
                        with patch("factory.tts.qwen.time.sleep") as mock_sleep, \
                             patch.object(provider.client, "post", return_value=err_resp) as mock_post:
                            with self.assertRaises(ValueError) as caught:
                                provider.synthesize(f"状态码 {status_code} 快速失败")
                            self.assertIn(req_id, str(caught.exception))
                            self.assertIn(str(status_code), str(caught.exception))
                            self.assertEqual(mock_post.call_count, 1)
                            mock_sleep.assert_not_called()

                self.assertEqual(list(cache_dir.glob("*.tmp.wav")), [])

    def test_qwen3_tts_retries_5xx_and_429_up_to_3_attempts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text("DASHSCOPE_API_KEY=sk-retry-key\n", encoding="utf-8")
            cfg = FactoryConfig.from_root(root)
            cache_dir = root / "cache_retry"
            b64_wav = base64.b64encode(_make_wav_bytes()).decode("ascii")

            with create_tts_provider(cfg, cache_dir, profile="qwen") as provider:
                # 500 -> 429 -> 200 succeeds on 3rd attempt
                resps = [
                    _make_http_response(500, json_body={"request_id": "req-500"}),
                    _make_http_response(429, json_body={"request_id": "req-429"}),
                    _make_http_response(
                        200,
                        json_body={
                            "request_id": "req-200",
                            "output": {"audio": {"data": b64_wav}},
                        },
                    ),
                ]
                real_sleep = __import__("time").sleep
                backoff_sleeps = []

                def record_backoff(secs: float) -> None:
                    if secs >= 0.5:
                        backoff_sleeps.append(secs)
                    else:
                        real_sleep(secs)

                with patch("factory.tts.qwen.time.sleep", side_effect=record_backoff), \
                     patch.object(provider.client, "post", side_effect=resps) as mock_post:
                    out_wav = provider.synthesize("5xx 和 429 自动重试测试")
                    self.assertEqual(mock_post.call_count, 3)
                    self.assertEqual(backoff_sleeps, [1.0, 2.0])
                    self.assertTrue(is_valid_wav(out_wav))

                # 3 consecutive 5xx failures raise RuntimeError
                always_500 = [
                    _make_http_response(500, json_body={"request_id": "r1"}),
                    _make_http_response(503, json_body={"request_id": "r2"}),
                    _make_http_response(429, json_body={"request_id": "r3"}),
                ]
                with patch("factory.tts.qwen.time.sleep") as mock_sleep, \
                     patch.object(provider.client, "post", side_effect=always_500) as mock_post:
                    with self.assertRaises(RuntimeError):
                        provider.synthesize("三次连续失败测试")
                    self.assertEqual(mock_post.call_count, 3)
                    self.assertEqual(mock_sleep.call_count, 2)

                self.assertEqual(list(cache_dir.glob("*.tmp.wav")), [])

    def test_cosyvoice_bl_cli_path_and_missing_bl_error(self):
        real_run = subprocess.run
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text(
                "DASHSCOPE_API_KEY=sk-cosy-key\n"
                "QWEN_TTS_MODEL=cosyvoice-v3-flash\n"
                "QWEN_TTS_VOICE=longanyang\n",
                encoding="utf-8",
            )
            cfg = FactoryConfig.from_root(root)
            captured_cmds = []

            def fake_run(cmd, *args, **kwargs):
                if cmd and cmd[0] == "/usr/local/bin/bl":
                    captured_cmds.append(list(cmd))
                    out_idx = cmd.index("--out") + 1
                    Path(cmd[out_idx]).write_bytes(
                        _make_wav_bytes(sample_rate=44100, channels=2, num_frames=16000)
                    )
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                return real_run(cmd, *args, **kwargs)

            with create_tts_provider(cfg, root / "cache_cosy", profile="qwen", speed=1.15) as p:
                with patch("factory.tts.qwen.shutil.which", return_value="/usr/local/bin/bl"), \
                     patch("factory.tts.qwen.subprocess.run", side_effect=fake_run):
                    out_wav = p.synthesize("CosyVoice 百炼命令行合成测试")

                self.assertEqual(len(captured_cmds), 1)
                cmd = captured_cmds[0]
                self.assertEqual(cmd[:3], ["/usr/local/bin/bl", "speech", "synthesize"])
                self.assertEqual(cmd[cmd.index("--model") + 1], "cosyvoice-v3-flash")
                self.assertEqual(cmd[cmd.index("--voice") + 1], "longanyang")
                self.assertEqual(cmd[cmd.index("--text") + 1], "CosyVoice 百炼命令行合成测试")
                self.assertEqual(cmd[cmd.index("--format") + 1], "wav")
                self.assertEqual(cmd[cmd.index("--sample-rate") + 1], "24000")
                self.assertEqual(cmd[cmd.index("--rate") + 1], "1.15")
                self.assertTrue(is_valid_wav(out_wav))
                with wave.open(str(out_wav), "rb") as wf:
                    self.assertEqual(wf.getframerate(), SAMPLE_RATE)
                    self.assertEqual(wf.getnchannels(), 1)

                # Missing `bl` produces a clear error message
                with patch("factory.tts.qwen.shutil.which", return_value=None):
                    with self.assertRaises(RuntimeError) as caught:
                        p.synthesize("找不到 bl 命令测试")
                    self.assertIn("bl", str(caught.exception))

    def test_bailian_config_json_auto_reuse_and_key_precedence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_home = root / "home"
            bailian_dir = fake_home / ".bailian"
            bailian_dir.mkdir(parents=True)
            (bailian_dir / "config.json").write_text(
                json.dumps({"api_key": "sk-from-bailian-json"}),
                encoding="utf-8",
            )

            cfg_no_env = FactoryConfig.from_root(root)
            with patch("factory.tts.qwen.Path.home", return_value=fake_home):
                key, src = resolve_dashscope_api_key(cfg_no_env)
                self.assertEqual(key, "sk-from-bailian-json")
                self.assertEqual(src, "~/.bailian/config.json")

                # Provider automatically sends key from ~/.bailian/config.json
                b64_wav = base64.b64encode(_make_wav_bytes()).decode("ascii")
                ok_resp = _make_http_response(
                    200,
                    json_body={"request_id": "req-auto", "output": {"audio": {"data": b64_wav}}},
                )
                with create_tts_provider(cfg_no_env, root / "cache_auto", profile="qwen") as p:
                    with patch.object(p.client, "post", return_value=ok_resp) as mock_post:
                        out_wav = p.synthesize("复用本机百炼配置测试")
                        self.assertEqual(
                            mock_post.call_args.kwargs["headers"]["Authorization"],
                            "Bearer sk-from-bailian-json",
                        )
                    self.assertTrue(is_valid_wav(out_wav))

                # Explicit .env QWEN_TTS_API_KEY overrides ~/.bailian/config.json
                (root / ".env").write_text("QWEN_TTS_API_KEY=sk-from-qwen-env\n", encoding="utf-8")
                cfg_qwen = FactoryConfig.from_root(root)
                self.assertEqual(
                    resolve_dashscope_api_key(cfg_qwen),
                    ("sk-from-qwen-env", "QWEN_TTS_API_KEY"),
                )

                # Explicit .env DASHSCOPE_API_KEY takes highest priority
                (root / ".env").write_text(
                    "DASHSCOPE_API_KEY=sk-from-dashscope-env\n"
                    "QWEN_TTS_API_KEY=sk-from-qwen-env\n",
                    encoding="utf-8",
                )
                cfg_dash = FactoryConfig.from_root(root)
                self.assertEqual(
                    resolve_dashscope_api_key(cfg_dash),
                    ("sk-from-dashscope-env", "DASHSCOPE_API_KEY"),
                )

    def test_preset_voices_and_test_qwen_tts_key(self):
        voice_ids = {item["voice"] for item in QWEN_TTS_PRESET_VOICES}
        for required in (
            "Ethan",
            "Cherry",
            "Chelsie",
            "Serena",
            "Dylan",
            "Marcus",
            "longanyang",
            "longxiaochun_v2",
        ):
            self.assertIn(required, voice_ids)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_empty = FactoryConfig.from_root(root)
            with patch("factory.tts.qwen.Path.home", return_value=root / "no_home"):
                res_missing = test_qwen_tts_key(cfg_empty)
                self.assertEqual(
                    set(res_missing.keys()),
                    {"granted", "status", "message", "model", "voice", "key_source"},
                )
                self.assertFalse(res_missing["granted"])
                self.assertEqual(res_missing["status"], 0)
                self.assertEqual(res_missing["key_source"], "")

            (root / ".env").write_text("DASHSCOPE_API_KEY=sk-probe-key\n", encoding="utf-8")
            cfg = FactoryConfig.from_root(root)

            ok_resp = _make_http_response(
                200,
                json_body={
                    "request_id": "req-probe-ok",
                    "output": {"audio": {"url": "https://oss.example.com/probe.wav"}},
                },
            )
            fake_client = MagicMock()
            fake_client.__enter__.return_value = fake_client
            fake_client.__exit__.return_value = False
            fake_client.post.return_value = ok_resp

            with patch("factory.tts.qwen.httpx.Client", return_value=fake_client):
                res_ok = test_qwen_tts_key(cfg)
                self.assertTrue(res_ok["granted"])
                self.assertEqual(res_ok["status"], 200)
                self.assertEqual(res_ok["model"], "qwen3-tts-flash")
                self.assertEqual(res_ok["voice"], "Ethan")
                self.assertEqual(res_ok["key_source"], "DASHSCOPE_API_KEY")

            err_resp = _make_http_response(
                401,
                json_body={
                    "request_id": "req-probe-401",
                    "code": "InvalidApiKey",
                    "message": "Invalid API-key provided.",
                },
            )
            fake_client.post.return_value = err_resp
            with patch("factory.tts.qwen.httpx.Client", return_value=fake_client):
                res_401 = test_qwen_tts_key(cfg)
                self.assertFalse(res_401["granted"])
                self.assertEqual(res_401["status"], 401)
                self.assertIn("req-probe-401", res_401["message"])

            # Unsaved api_key_override takes precedence over config/.bailian
            ok_resp = _make_http_response(
                200,
                json_body={"request_id": "req-override", "output": {"audio": {"url": "https://example.com/a.wav"}}},
            )
            fake_client.post.return_value = ok_resp
            with patch("factory.tts.qwen.httpx.Client", return_value=fake_client):
                res_ov = test_qwen_tts_key(cfg, api_key_override="sk-unsaved-input-key")
                self.assertTrue(res_ov["granted"])
                self.assertEqual(res_ov["key_source"], "输入框（未保存）")
                sent_headers = fake_client.post.call_args.kwargs["headers"]
                self.assertEqual(sent_headers["Authorization"], "Bearer sk-unsaved-input-key")

            # Non-DashScope ~/.bailian/config.json base_url emits clear 401 endpoint-mismatch hint
            bailian_dir = root / "home" / ".bailian"
            bailian_dir.mkdir(parents=True)
            (bailian_dir / "config.json").write_text(
                json.dumps(
                    {
                        "api_key": "sk-edu-router-key",
                        "base_url": "https://model-router.edu-aliyun.com/v1/chat/completions",
                    }
                ),
                encoding="utf-8",
            )
            bailian_root = root / "bailian_proj"
            bailian_root.mkdir()
            cfg_bailian = FactoryConfig.from_root(bailian_root)
            fake_client.post.return_value = err_resp
            with (
                patch("factory.tts.qwen.Path.home", return_value=root / "home"),
                patch("factory.tts.qwen.httpx.Client", return_value=fake_client),
            ):
                res_b401 = test_qwen_tts_key(cfg_bailian)
                self.assertFalse(res_b401["granted"])
                self.assertEqual(res_b401["key_source"], "~/.bailian/config.json")
                self.assertIn("model-router.edu-aliyun.com", res_b401["message"])

            # API endpoint forwards unsaved api_key without writing .env or leaking key into logs
            from factory.web.server import create_app

            app = create_app(root_dir=bailian_root)
            client = app.test_client()
            fake_client.post.return_value = ok_resp
            with patch("factory.tts.qwen.httpx.Client", return_value=fake_client):
                api_res = client.post(
                    "/api/voices/test-qwen",
                    json={"model": "qwen3-tts-flash", "voice": "Ethan", "api_key": "sk-live-secret-not-saved"},
                )
            self.assertEqual(api_res.status_code, 200)
            body = api_res.get_json()
            self.assertTrue(body["granted"])
            self.assertEqual(body["key_source"], "输入框（未保存）")
            self.assertFalse((bailian_root / ".env").exists())
            logs_raw = client.get("/api/logs?limit=50").get_data(as_text=True)
            self.assertNotIn("sk-live-secret-not-saved", logs_raw)


if __name__ == "__main__":
    unittest.main()
