from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import httpx

from factory.config import FactoryConfig, ResolvedVoice
from factory.tts.base import SAMPLE_RATE, TTSProvider, convert_media_to_24k_mono_wav

DASHSCOPE_TTS_URL = (
    "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
)
DEFAULT_QWEN_TTS_MODEL = "qwen3-tts-flash"
DEFAULT_QWEN_TTS_VOICE = "Ethan"
DEFAULT_QWEN_TTS_LANGUAGE = "Chinese"

QWEN_TTS_PRESET_VOICES: list[dict[str, str]] = [
    {
        "voice": "Ethan",
        "name": "Ethan（晨煦 · 阳光稳重男声）",
        "model": "qwen3-tts-flash",
        "gender": "male",
        "style": "标准普通话，阳光温暖、清晰稳重，适合技术讲解与课程录制",
    },
    {
        "voice": "Cherry",
        "name": "Cherry（芊悦 · 亲切自然女声）",
        "model": "qwen3-tts-flash",
        "gender": "female",
        "style": "阳光积极、亲切自然，适合产品介绍与知识科普",
    },
    {
        "voice": "Chelsie",
        "name": "Chelsie（千雪 · 知性柔和女声）",
        "model": "qwen3-tts-flash",
        "gender": "female",
        "style": "知性柔和、吐字清晰，适合轻松教程与解说",
    },
    {
        "voice": "Serena",
        "name": "Serena（苏瑶 · 温柔沉稳女声）",
        "model": "qwen3-tts-flash",
        "gender": "female",
        "style": "温柔沉稳、娓娓道来，适合深度分析与专题讲解",
    },
    {
        "voice": "Dylan",
        "name": "Dylan（晓东 · 自然对话男声）",
        "model": "qwen3-tts-flash",
        "gender": "male",
        "style": "自然随性、贴近日常表达，适合口语化科普与观点分享",
    },
    {
        "voice": "Marcus",
        "name": "Marcus（沉稳磁性男声）",
        "model": "qwen3-tts-flash",
        "gender": "male",
        "style": "低沉有磁性、专业克制，适合架构演讲与深度评测",
    },
    {
        "voice": "longanyang",
        "name": "龙安洋（CosyVoice · 阳光播讲男声）",
        "model": "cosyvoice-v3-flash",
        "gender": "male",
        "style": "CosyVoice 标杆男声，适合短视频口播与教学配音",
    },
    {
        "voice": "longxiaochun_v2",
        "name": "龙小淳 v2（CosyVoice · 知性讲解女声）",
        "model": "cosyvoice-v2",
        "gender": "female",
        "style": "CosyVoice 经典知性女声，节奏流畅，适合长篇课件讲解",
    },
]


def is_cosyvoice_model(model: str) -> bool:
    return (model or "").strip().lower().startswith("cosyvoice")


def _read_bailian_config_meta(bailian_config_path: Optional[Path] = None) -> Dict[str, str]:
    cfg_path = (
        Path(bailian_config_path)
        if bailian_config_path is not None
        else Path.home() / ".bailian" / "config.json"
    )
    if not cfg_path.is_file():
        return {"api_key": "", "base_url": ""}
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {"api_key": "", "base_url": ""}
    if not isinstance(raw, dict):
        return {"api_key": "", "base_url": ""}
    api_key = ""
    for field in ("api_key", "dashscope_api_key", "DASHSCOPE_API_KEY", "apiKey"):
        val = raw.get(field)
        if isinstance(val, str) and val.strip():
            api_key = val.strip()
            break
    base_url = ""
    for field in ("base_url", "baseUrl", "endpoint"):
        val = raw.get(field)
        if isinstance(val, str) and val.strip():
            base_url = val.strip()
            break
    return {"api_key": api_key, "base_url": base_url}


def _read_bailian_config_key(bailian_config_path: Optional[Path] = None) -> str:
    return _read_bailian_config_meta(bailian_config_path=bailian_config_path)["api_key"]


def resolve_dashscope_api_key(
    config: Optional[FactoryConfig] = None,
    bailian_config_path: Optional[Path] = None,
) -> Tuple[str, str]:
    """Resolve DashScope API key and its source.

    Precedence:
    1) config.get("DASHSCOPE_API_KEY") or config.get("QWEN_TTS_API_KEY")
    2) ~/.bailian/config.json or os.environ["DASHSCOPE_API_KEY"] / ["QWEN_TTS_API_KEY"]
    """
    if config is not None:
        key = config.get("DASHSCOPE_API_KEY")
        if key:
            return key, "DASHSCOPE_API_KEY"
        key = config.get("QWEN_TTS_API_KEY")
        if key:
            return key, "QWEN_TTS_API_KEY"

    bailian_key = _read_bailian_config_key(bailian_config_path=bailian_config_path)
    if bailian_key:
        return bailian_key, "~/.bailian/config.json"

    for env_name in ("DASHSCOPE_API_KEY", "QWEN_TTS_API_KEY"):
        env_val = os.environ.get(env_name, "").strip()
        if env_val:
            return env_val, f"env:{env_name}"

    return "", ""


def _extract_request_id(resp: httpx.Response, body: Any = None) -> str:
    if isinstance(body, dict):
        rid = body.get("request_id")
        if isinstance(rid, str) and rid.strip():
            return rid.strip()
    for header in ("X-DashScope-Request-Id", "x-dashscope-request-id", "x-request-id", "X-Request-Id"):
        val = resp.headers.get(header)
        if val and str(val).strip():
            return str(val).strip()
    return ""


def _safe_json(resp: httpx.Response) -> Any:
    try:
        return resp.json()
    except ValueError:
        return None


def _build_qwen_payload(
    *,
    model: str,
    voice: str,
    text: str,
    language_type: str = DEFAULT_QWEN_TTS_LANGUAGE,
    instruction: str = "",
) -> Dict[str, Any]:
    input_obj: Dict[str, Any] = {
        "text": text,
        "voice": voice,
        "language_type": language_type or DEFAULT_QWEN_TTS_LANGUAGE,
    }
    if "instruct" in model.lower() and instruction:
        input_obj["instructions"] = instruction
    return {
        "model": model,
        "input": input_obj,
    }


def _decode_audio_base64(b64_data: str) -> bytes:
    cleaned = b64_data.strip()
    if cleaned.startswith("data:") and "," in cleaned:
        cleaned = cleaned.split(",", 1)[1].strip()
    return base64.b64decode(cleaned)


class QwenTTSProvider(TTSProvider):
    """Aliyun Bailian (DashScope) Qwen3-TTS & CosyVoice speech synthesis provider."""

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
        self.client = httpx.Client(timeout=45.0)

    @property
    def model_name(self) -> str:
        return (
            (self.voice.resource_id or "").strip()
            or self.config.get("QWEN_TTS_MODEL", DEFAULT_QWEN_TTS_MODEL)
            or DEFAULT_QWEN_TTS_MODEL
        )

    @property
    def voice_name(self) -> str:
        return (
            (self.voice.voice or "").strip()
            or self.config.get("QWEN_TTS_VOICE", DEFAULT_QWEN_TTS_VOICE)
            or DEFAULT_QWEN_TTS_VOICE
        )

    def _effective_instruction(self) -> str:
        if "instruct" in self.model_name.lower():
            return self.config.get("QWEN_TTS_INSTRUCTION", "")
        return ""

    def cache_path_for(self, text: str) -> Path:
        instruction = self._effective_instruction()
        if not instruction:
            return super().cache_path_for(text)
        import hashlib

        key = json.dumps(
            [
                self.voice.provider,
                self.voice.resource_id,
                self.voice.voice,
                self.speed.hex(),
                instruction,
                text.strip(),
            ],
            ensure_ascii=False,
        )
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
        return self.cache_dir / f"{digest}.wav"

    def _resolve_api_key(self) -> Tuple[str, str]:
        api_key, source = resolve_dashscope_api_key(self.config)
        if not api_key:
            raise RuntimeError(
                "未检测到阿里云百炼 API Key！请在项目根目录 `.env` 中配置 `DASHSCOPE_API_KEY`（或 `QWEN_TTS_API_KEY`），"
                "或通过百炼 CLI 登录写入 `~/.bailian/config.json`。"
            )
        return api_key, source

    def _synthesize_cosyvoice_to_wav(self, text: str, dst_wav: Path) -> None:
        bl_bin = shutil.which("bl")
        if not bl_bin:
            raise RuntimeError(
                "未找到本机阿里云百炼 CLI 命令 `bl`。使用 CosyVoice 系列模型需先安装并登录 `bl` CLI，"
                "或将 `QWEN_TTS_MODEL` 切换为 `qwen3-tts-flash`。"
            )

        rate = max(0.5, min(2.0, round(float(self.speed), 2)))
        rate_str = f"{rate:.2f}".rstrip("0").rstrip(".")
        if "." not in rate_str:
            rate_str = f"{rate_str}.0"

        env = dict(os.environ)
        api_key, _ = resolve_dashscope_api_key(self.config)
        if api_key:
            env["DASHSCOPE_API_KEY"] = api_key

        with tempfile.TemporaryDirectory() as tmp:
            tmp_wav = Path(tmp) / "cosyvoice_raw.wav"
            cmd = [
                bl_bin,
                "speech",
                "synthesize",
                "--model",
                self.model_name,
                "--voice",
                self.voice_name,
                "--text",
                text,
                "--format",
                "wav",
                "--sample-rate",
                str(SAMPLE_RATE),
                "--rate",
                rate_str,
                "--out",
                str(tmp_wav),
            ]
            try:
                proc = subprocess.run(
                    cmd,
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=60,
                    env=env,
                )
            except FileNotFoundError as exc:
                raise RuntimeError(
                    "未找到本机阿里云百炼 CLI 命令 `bl`。使用 CosyVoice 系列模型需先安装并登录 `bl` CLI。"
                ) from exc
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError(f"CosyVoice (`bl speech synthesize`) 合成超时: {exc}") from exc

            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or "").strip()
                if api_key and api_key in detail:
                    detail = detail.replace(api_key, "***")
                raise RuntimeError(
                    f"CosyVoice (`bl speech synthesize`) 合成失败（exit={proc.returncode}, model={self.model_name}, "
                    f"voice={self.voice_name}）: {detail[:240]}"
                )
            if not tmp_wav.is_file() or tmp_wav.stat().st_size == 0:
                raise RuntimeError(
                    f"CosyVoice (`bl speech synthesize`) 未生成有效音频文件 (model={self.model_name}, voice={self.voice_name})"
                )
            convert_media_to_24k_mono_wav(tmp_wav, dst_wav)

    def _synthesize_qwen_rest_to_wav(self, text: str, dst_wav: Path) -> None:
        api_key, _ = self._resolve_api_key()
        model = self.model_name
        voice = self.voice_name
        language_type = self.config.get("QWEN_TTS_LANGUAGE", DEFAULT_QWEN_TTS_LANGUAGE)
        instruction = self._effective_instruction()

        payload = _build_qwen_payload(
            model=model,
            voice=voice,
            text=text,
            language_type=language_type,
            instruction=instruction,
        )
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        last_err: Exception | None = None
        for attempt in range(3):
            try:
                resp = self.client.post(DASHSCOPE_TTS_URL, headers=headers, json=payload)
                body = _safe_json(resp)
                request_id = _extract_request_id(resp, body)

                if resp.status_code >= 500 or resp.status_code == 429:
                    raise RuntimeError(
                        f"千问 TTS HTTP {resp.status_code} (request_id={request_id})"
                    )
                if resp.status_code != 200:
                    err_msg = ""
                    if isinstance(body, dict):
                        code = body.get("code", "")
                        msg = body.get("message", "")
                        err_msg = f"{code}: {msg}".strip(": ")
                    if not err_msg:
                        err_msg = (resp.text or "")[:240]
                    raise ValueError(
                        f"千问 TTS 请求被拒绝 HTTP {resp.status_code} "
                        f"(request_id={request_id}, model={model}, voice={voice}): {err_msg}"
                    )

                if not isinstance(body, dict):
                    raise ValueError(
                        f"千问 TTS 返回了非 JSON 响应 (request_id={request_id})"
                    )
                if body.get("code"):
                    raise ValueError(
                        f"千问 TTS 业务错误 {body.get('code')} "
                        f"(request_id={request_id}, model={model}, voice={voice}): {body.get('message', '')}"
                    )

                output = body.get("output") or {}
                audio = output.get("audio") if isinstance(output, dict) else None
                if not isinstance(audio, dict):
                    raise ValueError(
                        f"千问 TTS 响应缺少 output.audio 字段 (request_id={request_id})"
                    )

                audio_data = str(audio.get("data") or "").strip()
                audio_url = str(audio.get("url") or "").strip()

                with tempfile.TemporaryDirectory() as tmp:
                    if audio_data:
                        try:
                            raw_bytes = _decode_audio_base64(audio_data)
                        except Exception as exc:
                            raise ValueError(
                                f"千问 TTS audio.data base64 解码失败 (request_id={request_id}): {exc}"
                            ) from exc
                        if not raw_bytes:
                            raise ValueError(
                                f"千问 TTS 返回了空的 audio.data (request_id={request_id})"
                            )
                        raw_path = Path(tmp) / "qwen_audio.bin"
                        raw_path.write_bytes(raw_bytes)
                    elif audio_url:
                        dl_resp = self.client.get(audio_url, follow_redirects=True)
                        if dl_resp.status_code >= 500 or dl_resp.status_code == 429:
                            raise RuntimeError(
                                f"千问 TTS 音频下载失败 HTTP {dl_resp.status_code} (request_id={request_id})"
                            )
                        if dl_resp.status_code != 200 or not dl_resp.content:
                            raise ValueError(
                                f"千问 TTS 音频下载被拒绝 HTTP {dl_resp.status_code} (request_id={request_id})"
                            )
                        suffix = ".mp3" if ".mp3" in audio_url.lower().split("?", 1)[0] else ".wav"
                        raw_path = Path(tmp) / f"qwen_audio{suffix}"
                        raw_path.write_bytes(dl_resp.content)
                    else:
                        raise ValueError(
                            f"千问 TTS 响应中既无 audio.url 也无 audio.data (request_id={request_id})"
                        )

                    convert_media_to_24k_mono_wav(raw_path, dst_wav)
                return
            except ValueError:
                raise
            except Exception as exc:
                last_err = exc
                if attempt < 2:
                    time.sleep(1.0 * (2**attempt))

        raise RuntimeError(f"千问 TTS 合成失败（已重试 3 次）: {last_err}")

    def _synthesize_to_wav(self, text: str, dst_wav: Path) -> None:
        if is_cosyvoice_model(self.model_name):
            self._synthesize_cosyvoice_to_wav(text, dst_wav)
            return
        self._synthesize_qwen_rest_to_wav(text, dst_wav)

    def close(self) -> None:
        self.client.close()


def test_qwen_tts_key(
    config: FactoryConfig,
    model: str = "",
    voice: str = "",
    api_key_override: str = "",
) -> Dict[str, Any]:
    """Probe DashScope Qwen-TTS / CosyVoice availability with current or unsaved credentials."""
    resolved_model = (
        (model or "").strip()
        or config.get("QWEN_TTS_MODEL", DEFAULT_QWEN_TTS_MODEL)
        or DEFAULT_QWEN_TTS_MODEL
    )
    resolved_voice = (
        (voice or "").strip()
        or config.get("QWEN_TTS_VOICE", DEFAULT_QWEN_TTS_VOICE)
        or DEFAULT_QWEN_TTS_VOICE
    )
    override_key = (api_key_override or "").strip()
    if override_key:
        api_key, key_source = override_key, "输入框（未保存）"
    else:
        api_key, key_source = resolve_dashscope_api_key(config)
    if not api_key:
        return {
            "granted": False,
            "status": 0,
            "message": "未检测到阿里云百炼 API Key，请配置 DASHSCOPE_API_KEY / QWEN_TTS_API_KEY 或登录 ~/.bailian/config.json",
            "model": resolved_model,
            "voice": resolved_voice,
            "key_source": "",
        }

    if is_cosyvoice_model(resolved_model):
        bl_bin = shutil.which("bl")
        if not bl_bin:
            return {
                "granted": False,
                "status": 0,
                "message": "未找到本机 `bl` CLI，无法验证 CosyVoice 模型",
                "model": resolved_model,
                "voice": resolved_voice,
                "key_source": key_source,
            }
        env = dict(os.environ)
        env["DASHSCOPE_API_KEY"] = api_key
        with tempfile.TemporaryDirectory() as tmp:
            probe_wav = Path(tmp) / "probe.wav"
            try:
                proc = subprocess.run(
                    [
                        bl_bin,
                        "speech",
                        "synthesize",
                        "--model",
                        resolved_model,
                        "--voice",
                        resolved_voice,
                        "--text",
                        "你好",
                        "--format",
                        "wav",
                        "--sample-rate",
                        str(SAMPLE_RATE),
                        "--rate",
                        "1.0",
                        "--out",
                        str(probe_wav),
                    ],
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    env=env,
                )
            except Exception as exc:
                return {
                    "granted": False,
                    "status": 0,
                    "message": f"CosyVoice 检测失败: {type(exc).__name__}",
                    "model": resolved_model,
                    "voice": resolved_voice,
                    "key_source": key_source,
                }
            if proc.returncode == 0 and probe_wav.is_file() and probe_wav.stat().st_size > 0:
                return {
                    "granted": True,
                    "status": 200,
                    "message": f"CosyVoice 已连通（{resolved_model} / {resolved_voice}）",
                    "model": resolved_model,
                    "voice": resolved_voice,
                    "key_source": key_source,
                }
            detail = (proc.stderr or proc.stdout or "").strip()
            if api_key in detail:
                detail = detail.replace(api_key, "***")
            return {
                "granted": False,
                "status": proc.returncode or 0,
                "message": detail[:180] or "CosyVoice 合成探活失败",
                "model": resolved_model,
                "voice": resolved_voice,
                "key_source": key_source,
            }

    instruction = config.get("QWEN_TTS_INSTRUCTION", "") if "instruct" in resolved_model.lower() else ""
    payload = _build_qwen_payload(
        model=resolved_model,
        voice=resolved_voice,
        text="你好",
        language_type=config.get("QWEN_TTS_LANGUAGE", DEFAULT_QWEN_TTS_LANGUAGE),
        instruction=instruction,
    )
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    try:
        with httpx.Client(timeout=20.0) as client:
            resp = client.post(DASHSCOPE_TTS_URL, headers=headers, json=payload)
        body = _safe_json(resp)
        request_id = _extract_request_id(resp, body)
        if resp.status_code == 200 and isinstance(body, dict):
            if body.get("code"):
                return {
                    "granted": False,
                    "status": 200,
                    "message": f"{body.get('code')}: {body.get('message', '')} (request_id={request_id})".strip(),
                    "model": resolved_model,
                    "voice": resolved_voice,
                    "key_source": key_source,
                }
            audio = (body.get("output") or {}).get("audio") or {}
            if audio.get("url") or audio.get("data"):
                return {
                    "granted": True,
                    "status": 200,
                    "message": f"千问语音合成已连通（{resolved_model} / {resolved_voice}）",
                    "model": resolved_model,
                    "voice": resolved_voice,
                    "key_source": key_source,
                }
            return {
                "granted": False,
                "status": 200,
                "message": f"响应缺少音频数据 (request_id={request_id})",
                "model": resolved_model,
                "voice": resolved_voice,
                "key_source": key_source,
            }

        err_msg = ""
        if isinstance(body, dict):
            err_msg = f"{body.get('code', '')}: {body.get('message', '')}".strip(": ")
        if not err_msg:
            err_msg = (resp.text or "")[:180]
        if request_id:
            err_msg = f"{err_msg} (request_id={request_id})"
        if resp.status_code == 401 and key_source == "~/.bailian/config.json":
            from urllib.parse import urlparse

            bailian_base = _read_bailian_config_meta()["base_url"]
            host = urlparse(bailian_base).netloc if bailian_base else ""
            if host and "dashscope.aliyuncs.com" not in host.lower():
                err_msg = (
                    f"{err_msg}；当前测试的是 ~/.bailian/config.json（其端点为 {host}，"
                    "非标准阿里云百炼语音端点 dashscope.aliyuncs.com），请填入标准 DashScope API Key 并点击「保存配置」。"
                )
        return {
            "granted": False,
            "status": resp.status_code,
            "message": err_msg,
            "model": resolved_model,
            "voice": resolved_voice,
            "key_source": key_source,
        }
    except Exception as exc:
        return {
            "granted": False,
            "status": 0,
            "message": f"连接失败: {type(exc).__name__}",
            "model": resolved_model,
            "voice": resolved_voice,
            "key_source": key_source,
        }
