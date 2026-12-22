from __future__ import annotations

import base64
import json
import time
import uuid
from pathlib import Path
from typing import Dict

import httpx

from factory.config import FactoryConfig, ResolvedVoice
from factory.tts.base import (
    SAMPLE_RATE,
    TTSProvider,
    trim_pcm16_silence_with_offset,
    write_pcm16_to_wav,
    write_word_timestamps,
)

VOLC_V3_UNIDIRECTIONAL_URL = "https://openspeech.bytedance.com/api/v3/tts/unidirectional"
VOLC_TTS_3_STREAMING_TEMPLATE = "https://voice.cn-beijing.volces.com/api/v3/text-to-speech/{voice_id}/streaming"
TTS3_RESOURCE_IDS = {"seed-tts-3.0", "doubao-seed-tts-3.0", "seed-icl-3.0"}


def is_tts3_voice(resource_id: str, voice: str) -> bool:
    res = (resource_id or "").strip().lower()
    spk = (voice or "").strip()
    return res in TTS3_RESOURCE_IDS or spk.endswith("_v3_uranus_bigtts")


class VolcengineTTSProvider(TTSProvider):
    """Volcengine Doubao Speech LLM provider supporting both Seed-TTS 3.0 and 2.0 (incl. voice cloning)."""

    supports_whole_line_alignment: bool = True

    def __init__(
        self,
        cache_dir: Path,
        voice: ResolvedVoice,
        speed: float,
        config: FactoryConfig,
    ) -> None:
        super().__init__(cache_dir=cache_dir, voice=voice, speed=speed)
        self.config = config
        self._use_tts3 = is_tts3_voice(self.voice.resource_id, self.voice.voice)
        # Bypass HTTP proxy for voice.cn-beijing.volces.com when using 3.0 to avoid proxy TLS resets
        self.client = httpx.Client(timeout=45.0, trust_env=(not self._use_tts3))

    def _build_headers(self) -> Dict[str, str]:
        api_key = self.config.get("VOLC_API_KEY")
        app_id = self.config.get("VOLC_APP_ID")
        access_key = self.config.get("VOLC_ACCESS_KEY")
        resource_id = self.voice.resource_id or self.config.get("VOLC_RESOURCE_ID", "seed-tts-2.0")

        headers: Dict[str, str] = {
            "Content-Type": "application/json",
            "X-Api-Resource-Id": resource_id,
            "X-Api-Request-Id": str(uuid.uuid4()),
        }
        if api_key:
            headers["X-Api-Key"] = api_key
        elif app_id and access_key:
            headers["X-Api-App-Id"] = app_id
            headers["X-Api-Access-Key"] = access_key
        else:
            raise RuntimeError(
                "未检测到火山豆包语音密钥！请在项目根目录 `.env` 中配置 `VOLC_API_KEY`（或旧版 `VOLC_APP_ID` + `VOLC_ACCESS_KEY`），"
                "或者改用免费语音档位 `--tts free`。"
            )
        return headers

    def _synthesize_tts3_to_wav(self, text: str, dst_wav: Path) -> None:
        api_key = self.config.get("VOLC_API_KEY")
        if not api_key:
            raise RuntimeError(
                "豆包语音合成 3.0 需要新版单密钥 `VOLC_API_KEY`。请在「4. 声音与设置」中填写火山豆包语音 API Key。"
            )
        url = VOLC_TTS_3_STREAMING_TEMPLATE.format(voice_id=self.voice.voice)
        speed = max(0.2, min(3.0, round(float(self.speed), 2)))
        payload = {
            "model_id": "doubao-seed-tts-3.0",
            "text": text,
            "enable_subtitle": True,
            "voice_settings": {"speed": speed},
            "output_format": {
                "format": "pcm",
                "sample_rate": SAMPLE_RATE,
            },
        }
        headers = {
            "X-Api-Key": api_key,
            "Content-Type": "application/json",
        }

        last_err: Exception | None = None
        for attempt in range(3):
            try:
                pcm_chunks = bytearray()
                raw_words: list[dict] = []
                completed = False
                with self.client.stream("POST", url, headers=headers, json=payload) as resp:
                    log_id = resp.headers.get("X-Tt-Logid", "")
                    if resp.status_code >= 500 or resp.status_code == 429:
                        raise RuntimeError(f"HTTP {resp.status_code} (logid={log_id})")
                    if resp.status_code != 200:
                        raw_body = resp.read()
                        body_txt = (
                            raw_body.decode("utf-8", errors="replace")
                            if isinstance(raw_body, (bytes, bytearray))
                            else str(raw_body)
                        )
                        raise ValueError(
                            f"豆包 Seed-TTS 3.0 请求被拒绝 HTTP {resp.status_code} (logid={log_id}, speaker={self.voice.voice}): {body_txt}"
                        )

                    for raw_line in resp.iter_lines():
                        line = (
                            raw_line.decode("utf-8", errors="replace")
                            if isinstance(raw_line, (bytes, bytearray))
                            else raw_line
                        ).strip()
                        if not line:
                            continue
                        pkt = json.loads(line)
                        ev = pkt.get("event")
                        if ev == "error":
                            err = pkt.get("error") or pkt
                            err_type = str(
                                (err.get("type") or err.get("code") or "")
                                if isinstance(err, dict)
                                else ""
                            ).lower()
                            msg = f"豆包 Seed-TTS 3.0 合成错误 (speaker={self.voice.voice}): {err}"
                            if err_type in {
                                "internal_error",
                                "server_error",
                                "service_unavailable",
                                "rate_limit_exceeded",
                                "timeout",
                            }:
                                raise RuntimeError(msg)
                            raise ValueError(msg)
                        if ev == "audio" or pkt.get("audio"):
                            b64_audio = pkt.get("audio")
                            if b64_audio:
                                pcm_chunks.extend(base64.b64decode(b64_audio))
                        elif ev == "alignment" or isinstance(pkt.get("words"), list):
                            for w in pkt.get("words") or []:
                                if isinstance(w, dict) and (w.get("word") or w.get("text")):
                                    s_val = float(w.get("startTime", w.get("start_time", 0.0)))
                                    e_val = float(w.get("endTime", w.get("end_time", 0.0)))
                                    raw_words.append(
                                        {
                                            "word": str(w.get("word") or w.get("text")),
                                            "start_ms": max(0, int(round(s_val * 1000))),
                                            "end_ms": max(0, int(round(e_val * 1000))),
                                        }
                                    )
                        elif ev == "final" or pkt.get("is_final") is True:
                            completed = True
                            break

                if not completed:
                    raise ValueError(f"豆包 Seed-TTS 3.0 音频流未收到完成标记 (logid={log_id})")
                if not pcm_chunks:
                    raise RuntimeError("豆包 Seed-TTS 3.0 返回了空的 PCM 音频流")
                trimmed_pcm, lead_samples = trim_pcm16_silence_with_offset(bytes(pcm_chunks))
                write_pcm16_to_wav(trimmed_pcm, dst_wav, trim=False)
                if raw_words:
                    shift_ms = int(round(lead_samples * 1000.0 / SAMPLE_RATE))
                    shifted = [
                        {
                            "word": w["word"],
                            "start_ms": max(0, w["start_ms"] - shift_ms),
                            "end_ms": max(1, w["end_ms"] - shift_ms),
                        }
                        for w in raw_words
                    ]
                    write_word_timestamps(dst_wav, shifted)
                return
            except ValueError:
                raise
            except Exception as exc:
                last_err = exc
                if attempt < 2:
                    time.sleep(1.0 * (2**attempt))
        raise RuntimeError(f"豆包 Seed-TTS 3.0 合成失败（已重试 3 次）: {last_err}")

    def _synthesize_to_wav(self, text: str, dst_wav: Path) -> None:
        if self._use_tts3:
            self._synthesize_tts3_to_wav(text, dst_wav)
            return
        speech_rate = max(-50, min(100, int(round((self.speed - 1.0) * 100))))
        payload = {
            "user": {"uid": "video-recording-factory"},
            "req_params": {
                "text": text,
                "speaker": self.voice.voice,
                "audio_params": {
                    "format": "pcm",
                    "sample_rate": SAMPLE_RATE,
                    "speech_rate": speech_rate,
                    "enable_timestamp": True,
                },
            },
        }

        # Fail fast without retry sleep if credentials are not configured
        initial_headers = self._build_headers()

        last_err: Exception | None = None
        for attempt in range(3):
            try:
                headers = initial_headers if attempt == 0 else self._build_headers()
                pcm_chunks = bytearray()
                raw_words: list[dict] = []
                completed = False
                with self.client.stream("POST", VOLC_V3_UNIDIRECTIONAL_URL, headers=headers, json=payload) as resp:
                    log_id = resp.headers.get("X-Tt-Logid", "")
                    if resp.status_code >= 500 or resp.status_code == 429:
                        raise RuntimeError(f"HTTP {resp.status_code} (logid={log_id})")
                    if resp.status_code != 200:
                        raw_body = resp.read()
                        body_txt = (
                            raw_body.decode("utf-8", errors="replace")
                            if isinstance(raw_body, (bytes, bytearray))
                            else str(raw_body)
                        )
                        raise ValueError(
                            f"火山豆包 TTS 请求被拒绝 HTTP {resp.status_code} (logid={log_id}): {body_txt}"
                        )

                    for raw_line in resp.iter_lines():
                        line = (
                            raw_line.decode("utf-8", errors="replace")
                            if isinstance(raw_line, (bytes, bytearray))
                            else raw_line
                        ).strip()
                        if not line:
                            continue
                        pkt = json.loads(line)
                        code = pkt.get("code", 0)
                        if code == 20000000:
                            completed = True
                            break
                        if code != 0:
                            raise ValueError(
                                f"火山豆包 TTS 错误码 {code} (logid={log_id}, resource={headers['X-Api-Resource-Id']}, "
                                f"speaker={self.voice.voice}): {pkt.get('message')}"
                            )
                        sent = pkt.get("sentence")
                        if isinstance(sent, dict) and isinstance(sent.get("words"), list) and sent["words"]:
                            for w in sent["words"]:
                                if isinstance(w, dict) and (w.get("word") or w.get("text")):
                                    s_val = w.get("startTime", w.get("start_time", 0.0))
                                    e_val = w.get("endTime", w.get("end_time", 0.0))
                                    # Volcengine returns seconds (float) or milliseconds (int); normalize to ms
                                    s_ms = int(round(float(s_val) * 1000)) if float(e_val) < 600 else int(round(float(s_val)))
                                    e_ms = int(round(float(e_val) * 1000)) if float(e_val) < 600 else int(round(float(e_val)))
                                    raw_words.append(
                                        {
                                            "word": str(w.get("word") or w.get("text")),
                                            "start_ms": max(0, s_ms),
                                            "end_ms": max(0, e_ms),
                                        }
                                    )
                        b64_audio = pkt.get("data")
                        if b64_audio:
                            pcm_chunks.extend(base64.b64decode(b64_audio))

                if not completed:
                    raise ValueError(f"火山豆包 TTS 音频流未收到完成标记 (logid={log_id})")
                if not pcm_chunks:
                    raise RuntimeError("火山豆包 TTS 返回了空的 PCM 音频流")
                trimmed_pcm, lead_samples = trim_pcm16_silence_with_offset(bytes(pcm_chunks))
                write_pcm16_to_wav(trimmed_pcm, dst_wav, trim=False)
                if raw_words:
                    shift_ms = int(round(lead_samples * 1000.0 / SAMPLE_RATE))
                    shifted = [
                        {
                            "word": w["word"],
                            "start_ms": max(0, w["start_ms"] - shift_ms),
                            "end_ms": max(1, w["end_ms"] - shift_ms),
                        }
                        for w in raw_words
                    ]
                    write_word_timestamps(dst_wav, shifted)
                return
            except ValueError:
                raise
            except Exception as exc:
                last_err = exc
                if attempt < 2:
                    time.sleep(1.0 * (2**attempt))
        raise RuntimeError(f"火山豆包 TTS 合成失败（已重试 3 次）: {last_err}")

    def close(self) -> None:
        self.client.close()
