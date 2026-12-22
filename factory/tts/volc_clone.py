from __future__ import annotations

import base64
import re
import subprocess
import tempfile
import time
import uuid
import wave
from pathlib import Path
from typing import Callable, Optional

import httpx

from factory.config import FactoryConfig
from factory.tts.base import convert_media_to_24k_mono_wav, is_valid_wav

VOLC_V3_VOICE_CLONE_URL = "https://openspeech.bytedance.com/api/v3/tts/voice_clone"
VOLC_V3_VOICE_QUERY_URL = "https://openspeech.bytedance.com/api/v3/tts/get_voice"
VOICE_POLL_TIMEOUT = 90.0
VOICE_POLL_INTERVAL = 3.0
VOICE_QUERY_TIMEOUT = 10.0
CUSTOM_ID_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{6,254}[A-Za-z0-9]$")
RESERVED_CUSTOM_RE = re.compile(
    r"^(?:(?i:S_|ICL_|MIX_|DiT_|BV)|[a-z]{2}_|(?i:(?:wvae|moon|mercury|venus|earth|mars|jupiter|saturn|uranus|neptune|pluto|umm)_))|_(?i:bigtts|bigtts_cc|tob|cs_tob|streaming)$"
)


def validate_custom_speaker_id(custom_speaker_id: str) -> str:
    """Validates Volcengine V3 postpaid custom_speaker_id syntax and reserved patterns."""
    cid = custom_speaker_id or ""
    if not CUSTOM_ID_PATTERN.fullmatch(cid):
        raise ValueError(
            "custom_speaker_id 长度需为 8~256 位，以英文字母开头，仅含字母/数字/-/_ 且不以 -/_ 结尾"
        )
    lower = cid.lower()
    if lower == "custom_speaker_id":
        raise ValueError("custom_speaker_id 不能使用保留字面量 'custom_speaker_id'")
    if RESERVED_CUSTOM_RE.search(cid):
        raise ValueError(f"custom_speaker_id '{cid}' 使用了官方保留前缀或后缀")
    return cid


def _wait_for_voice(
    initial: dict, query_payload: dict, query: Callable[[dict, float], dict]
) -> dict:
    """Wait for an existing registration; query never uploads audio or retrains."""
    result = initial.copy()
    status = initial.get("status")
    deadline = time.monotonic() + VOICE_POLL_TIMEOUT
    identifier = query_payload.get("custom_speaker_id") or query_payload["speaker_id"]
    returned_id = initial.get("speaker_id")
    id_info = f"音色 ID={identifier}"
    if isinstance(returned_id, str) and returned_id and returned_id != identifier:
        id_info += f"，返回的 speaker_id={returned_id}"
    recovery = f"{id_info}；请到火山引擎控制台查看训练状态，暂勿重新上传训练"

    while status is None or (type(status) is int and status == 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"火山豆包音色训练查询超时；{recovery}")
        try:
            current = query(query_payload, min(VOICE_QUERY_TIMEOUT, remaining))
        except httpx.TimeoutException:
            current = None
        except (httpx.HTTPError, RuntimeError) as exc:
            raise RuntimeError(f"火山豆包音色状态查询失败；{recovery}") from exc
        if current is not None:
            status = current.get("status")
            # A query may omit the registered ID or demo; retain earlier useful data.
            result.update({k: v for k, v in current.items() if v is not None and v != "" and v != []})
            result["status"] = status
            if status is not None and not (type(status) is int and status == 1):
                break
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(VOICE_POLL_INTERVAL, remaining))

    if type(status) is not int or status not in (2, 4):
        raise RuntimeError(f"火山豆包音色尚不可用（status={status}）；{recovery}")
    return result


def clone_personal_voice(
    config: FactoryConfig,
    audio_path: Path,
    alias: str = "my-voice",
    speaker_id: str = "",
    custom_speaker_id: str = "",
    reference_text: str = "",
    language: int = 0,
) -> dict:
    """Uploads a 5-20s personal voice sample to Volcengine Doubao V3 Voice Clone API."""
    config.registry._validate_alias(alias)

    audio_path = Path(audio_path)
    if not audio_path.exists():
        raise FileNotFoundError(f"未找到录音样本文件: {audio_path}")
    raw_bytes = audio_path.read_bytes()
    if not raw_bytes:
        raise ValueError(f"个人录音样本文件为空: {audio_path}")
    if len(raw_bytes) > 10 * 1024 * 1024:
        raise ValueError("个人录音样本不能超过 10MB（推荐 10~20 秒清晰 WAV/M4A/MP3）")

    cleaned_speaker_id = (speaker_id or "").strip()
    cleaned_custom_id = custom_speaker_id or ""
    if not cleaned_speaker_id and not cleaned_custom_id:
        raise ValueError("请指定预付费槽位 `--speaker-id S_xxx` 或后付费自定义名称 `--custom-id my_voice_01`")
    if cleaned_speaker_id and cleaned_custom_id:
        raise ValueError("不能同时指定预付费 `--speaker-id` 与后付费 `--custom-id`，请二选一")

    is_postpaid = bool(cleaned_custom_id)
    if is_postpaid:
        cleaned_custom_id = validate_custom_speaker_id(cleaned_custom_id)

    resource_id = config.get("VOLC_CLONE_RESOURCE_ID", "seed-icl-2.0")
    api_key = config.get("VOLC_API_KEY")
    app_id = config.get("VOLC_APP_ID")
    access_key = config.get("VOLC_ACCESS_KEY")
    headers = {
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
            "请先在 `.env` 中配置 `VOLC_API_KEY`（或旧版 `VOLC_APP_ID` + `VOLC_ACCESS_KEY`）后再执行个人声音克隆。"
        )

    fmt = audio_path.suffix.lower().lstrip(".") or "wav"
    payload: dict = {
        "speaker_id": "custom_speaker_id" if is_postpaid else cleaned_speaker_id,
        "audio": {
            "data": base64.b64encode(raw_bytes).decode("ascii"),
            "format": fmt,
        },
        "language": language,
    }
    if is_postpaid:
        payload["custom_speaker_id"] = cleaned_custom_id
    if reference_text.strip():
        payload["text"] = reference_text.strip()

    def request(url: str, request_payload: dict, timeout: float = 90.0) -> dict:
        request_headers = {**headers, "X-Api-Request-Id": str(uuid.uuid4())}
        resp = httpx.post(url, headers=request_headers, json=request_payload, timeout=timeout)
        log_id = resp.headers.get("X-Tt-Logid", "")
        try:
            body = resp.json()
        except Exception as exc:
            raise RuntimeError(f"火山豆包声音复刻返回非 JSON 响应 (HTTP {resp.status_code}, logid={log_id})") from exc
        if not isinstance(body, dict) or resp.status_code != 200 or body.get("code", 0) not in (0, 20000000):
            raise RuntimeError(f"火山豆包声音复刻请求失败 (HTTP {resp.status_code}, logid={log_id}): {body}")
        return body

    body = request(VOLC_V3_VOICE_CLONE_URL, payload)
    query_payload = {"speaker_id": payload["speaker_id"]}
    if is_postpaid:
        query_payload["custom_speaker_id"] = cleaned_custom_id
    body = _wait_for_voice(
        body, query_payload, lambda data, timeout: request(VOLC_V3_VOICE_QUERY_URL, data, timeout)
    )

    returned_speaker = (body.get("speaker_id") or "").strip() if isinstance(body.get("speaker_id"), str) else ""
    if is_postpaid:
        effective_id = (
            returned_speaker
            if returned_speaker and returned_speaker != "custom_speaker_id"
            else cleaned_custom_id
        )
    else:
        if returned_speaker and returned_speaker != cleaned_speaker_id:
            raise RuntimeError("火山豆包返回的音色 ID 与请求不一致")
        effective_id = returned_speaker or cleaned_speaker_id

    demo_url: Optional[str] = None
    if isinstance(body.get("demo_audio"), str) and body["demo_audio"].startswith(("http://", "https://")):
        demo_url = body["demo_audio"]
    speaker_status = body.get("speaker_status")
    for st in speaker_status if isinstance(speaker_status, list) else []:
        if isinstance(st, dict) and str(st.get("demo_audio", "")).startswith(("http://", "https://")):
            demo_url = st["demo_audio"]
            break

    saved_demo = ""
    if demo_url:
        demo_file = config.root_dir / "voices" / f"{alias}_demo.wav"
        demo_file.parent.mkdir(parents=True, exist_ok=True)
        try:
            dl = httpx.get(demo_url, follow_redirects=True, timeout=30.0)
            if dl.status_code == 200 and dl.content:
                with tempfile.TemporaryDirectory(dir=demo_file.parent) as tmp:
                    source = Path(tmp) / "preview.media"
                    output = Path(tmp) / "preview.wav"
                    source.write_bytes(dl.content)
                    convert_media_to_24k_mono_wav(source, output)
                    if is_valid_wav(output):
                        output.replace(demo_file)
                        saved_demo = str(demo_file)
        except (httpx.HTTPError, OSError, subprocess.SubprocessError, ValueError, EOFError, wave.Error):
            saved_demo = ""

    return config.registry.register(
        alias=alias,
        speaker_id=effective_id,
        resource_id=resource_id,
        is_postpaid_custom=is_postpaid,
        # Postpaid custom speaker requires explicit user confirmation after demo listening
        confirmed_for_production=(not is_postpaid),
        demo_audio_path=saved_demo,
    )
