from __future__ import annotations

import base64
import re
import uuid
from pathlib import Path
from typing import Optional

import httpx

from factory.config import FactoryConfig

VOLC_V3_VOICE_CLONE_URL = "https://openspeech.bytedance.com/api/v3/tts/voice_clone"
CUSTOM_ID_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{6,254}[A-Za-z0-9]$")
RESERVED_CUSTOM_PREFIXES = ("S_", "ICL_", "MIX_")
RESERVED_CUSTOM_SUFFIXES = ("_tob", "_streaming", "_bigtts", "_cs_tob")
RESERVED_BV_RE = re.compile(r"^BV\d+", re.IGNORECASE)


def validate_custom_speaker_id(custom_speaker_id: str) -> str:
    """Validates Volcengine V3 postpaid custom_speaker_id syntax and reserved patterns."""
    cid = (custom_speaker_id or "").strip()
    if not CUSTOM_ID_PATTERN.match(cid):
        raise ValueError(
            "custom_speaker_id 长度需为 8~256 位，以英文字母开头，仅含字母/数字/-/_ 且不以 -/_ 结尾"
        )
    lower = cid.lower()
    upper = cid.upper()
    if lower == "custom_speaker_id":
        raise ValueError("custom_speaker_id 不能使用保留字面量 'custom_speaker_id'")
    if upper.startswith(RESERVED_CUSTOM_PREFIXES) or RESERVED_BV_RE.match(cid):
        raise ValueError(
            f"custom_speaker_id '{cid}' 不能使用系统保留前缀（S_ / ICL_ / MIX_ / BV<数字>）"
        )
    if lower.endswith(RESERVED_CUSTOM_SUFFIXES):
        raise ValueError(
            f"custom_speaker_id '{cid}' 不能使用系统保留后缀（_tob / _streaming / _bigtts / _cs_tob）"
        )
    return cid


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
    cleaned_custom_id = (custom_speaker_id or "").strip()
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

    resp = httpx.post(VOLC_V3_VOICE_CLONE_URL, headers=headers, json=payload, timeout=90.0)
    log_id = resp.headers.get("X-Tt-Logid", "")
    try:
        body = resp.json()
    except Exception as exc:
        raise RuntimeError(
            f"火山豆包声音复刻返回非 JSON 响应 (HTTP {resp.status_code}, logid={log_id}): {resp.text}"
        ) from exc

    if not isinstance(body, dict):
        raise RuntimeError(f"火山豆包声音复刻响应格式异常 (HTTP {resp.status_code}, logid={log_id}): {body}")

    code = body.get("code", 0)
    status = body.get("status")
    if resp.status_code != 200 or code not in (0, 20000000, None) or status == 3:
        raise RuntimeError(f"火山豆包声音复刻失败 (HTTP {resp.status_code}, logid={log_id}): {body}")

    returned_speaker = (body.get("speaker_id") or "").strip() if isinstance(body.get("speaker_id"), str) else ""
    if is_postpaid:
        effective_id = (
            returned_speaker
            if returned_speaker and returned_speaker != "custom_speaker_id"
            else cleaned_custom_id
        )
    else:
        effective_id = returned_speaker or cleaned_speaker_id

    demo_url: Optional[str] = None
    if isinstance(body.get("demo_audio"), str) and body["demo_audio"].startswith(("http://", "https://")):
        demo_url = body["demo_audio"]
    for st in body.get("speaker_status") or []:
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
                demo_file.write_bytes(dl.content)
                saved_demo = str(demo_file)
        except httpx.HTTPError:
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
