from __future__ import annotations

import base64
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import wave
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import httpx
from PIL import Image

from factory.config import FactoryConfig, parse_dotenv
from factory.ocr import _ensure_ocr_binary, ocr_image_offline

DASHSCOPE_COMPAT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_OMNI_MODEL = "qwen3.8-omni-flash"

# Dimensions supported by independent VLM reviewer
_VLM_DIMENSIONS = (
    "instruction_following",
    "factual_accuracy",
    "asset_fidelity",
    "narrative_value",
    "visual_motion",
    "audio_av_sync",
)

# Common non-numeric Chinese idioms that contain number characters
_CHINESE_NUM_STOP_IDIOMS = (
    "一起",
    "一般",
    "一直",
    "一定",
    "一点",
    "一下",
    "一些",
    "一样",
    "一种",
    "一切",
    "一向",
    "一旦",
    "一味",
    "一贯",
    "一边",
    "一面",
    "一致",
    "唯一",
    "统一",
    "单一",
    "万一",
    "千万",
    "十分",
    "十足",
    "十全",
    "百般",
    "千方百计",
    "一模一样",
    "一目了然",
    "一举两得",
    "一针见血",
    "一清二楚",
    "一方面",
    "另一方面",
)

_CN_DIGITS: Dict[str, int] = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}

_CN_SMALL_UNITS: Dict[str, int] = {
    "十": 10,
    "百": 100,
    "千": 1000,
}

_CN_BIG_UNITS: Dict[str, int] = {
    "万": 10_000,
    "亿": 100_000_000,
}

_CN_NUM_CHAR_CLASS = r"[零〇一二两三四五六七八九十百千万亿点]"
_ARABIC_NUM_RE = re.compile(r"(?<![A-Za-z0-9_.])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(%)?")
_CN_PERCENT_RE = re.compile(rf"百分之({_CN_NUM_CHAR_CLASS}+)")
_CN_COMPOUND_RE = re.compile(rf"({_CN_NUM_CHAR_CLASS}{{2,}})")
_CN_SINGLE_UNIT_RE = re.compile(
    r"(?<![第零〇一二两三四五六七八九十百千万亿点])([一二两三四五六七八九十])"
    r"(?=(?:分钟|秒钟|小时|毫秒|公里|分|秒|天|年|月|周|倍|个|次|条|页|幕|核|路|台|人|元|块|米|%|ms|fps))"
)
_STANDALONE_NUM_RE = re.compile(
    r"^\s*([+-]?\d+(?:,\d{3})*(?:\.\d+)?)\s*(%|分钟|分|秒钟|秒|小时|倍|个|x|X|ms|s|fps)?\s*$"
)
_FORMULA_OP_RE = re.compile(r"[+＋×÷/*=＝卡]")

_IDIOM_REGEX_PARTS = [
    r"(?<![一二两三四五六七八九])十分(?!钟)" if idiom == "十分" else re.escape(idiom)
    for idiom in sorted(_CHINESE_NUM_STOP_IDIOMS, key=len, reverse=True)
]
_CHINESE_IDIOM_RE = re.compile("|".join(_IDIOM_REGEX_PARTS))


def _cfg_get(config: Optional[FactoryConfig], key: str, default: str = "") -> str:
    if config is not None:
        return config.get(key, default).strip()
    return (os.environ.get(key) or default).strip()


def _resolve_dashscope_key(config: Optional[FactoryConfig]) -> str:
    """Prefer project `.env` DASHSCOPE_API_KEY over stale shell env when both exist."""
    if config is not None:
        dotenv_val = parse_dotenv(config.root_dir / ".env").get("DASHSCOPE_API_KEY", "").strip()
        if dotenv_val:
            return dotenv_val
        return config.get("DASHSCOPE_API_KEY", "").strip()
    return (os.environ.get("DASHSCOPE_API_KEY") or "").strip()


def _dashscope_thinking_extra(base_url: str, model: str) -> Dict[str, Any]:
    """Disable verbose reasoning chains on DashScope Qwen Omni/VL eval calls so responses return in ~3s."""
    if "dashscope" in (base_url or "").lower() and "qwen" in (model or "").lower():
        return {"enable_thinking": False}
    return {}


def _extract_chat_message_text(body: Any) -> str:
    if not isinstance(body, dict):
        return ""
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    first = choices[0] if isinstance(choices[0], dict) else {}
    msg = first.get("message") if isinstance(first.get("message"), dict) else {}
    raw_content = msg.get("content")
    if isinstance(raw_content, list):
        parts = [str(p.get("text") or "") for p in raw_content if isinstance(p, dict)]
        return "\n".join(p for p in parts if p).strip()
    if isinstance(raw_content, str):
        return raw_content.strip()
    return ""


def _has_bailian_credentials(config: Optional[FactoryConfig], explicit_key: str = "") -> bool:
    if explicit_key.strip():
        return True
    if _resolve_dashscope_key(config):
        return True
    bailian_cfg = Path.home() / ".bailian" / "config.json"
    return bailian_cfg.is_file()


def _detect_local_whisper_engine() -> Optional[str]:
    if importlib.util.find_spec("mlx_whisper") is not None:
        return "mlx_whisper"
    if importlib.util.find_spec("faster_whisper") is not None:
        return "faster_whisper"
    if shutil.which("whisper-cli"):
        return "whisper-cli"
    if shutil.which("whisper"):
        return "whisper"
    return None


def _extract_json_object(raw_text: str) -> Dict[str, Any]:
    txt = (raw_text or "").strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", txt)
    if m:
        txt = m.group(1).strip()
    start = txt.find("{")
    end = txt.rfind("}")
    if start >= 0 and end > start:
        txt = txt[start : end + 1]
    parsed = json.loads(txt)
    if not isinstance(parsed, dict):
        raise ValueError("Response is not a JSON object")
    return parsed


def detect_eval_vlm_backend(config: Optional[FactoryConfig]) -> Dict[str, Any]:
    """Detect dedicated, isolated Eval VLM backend (never falls back to generator LLM_*)."""
    mode = (_cfg_get(config, "EVAL_VLM_MODE", "auto") or "auto").strip().lower()
    if mode not in ("auto", "openai_compat", "bl_cli", "off"):
        mode = "auto"

    api_key = _cfg_get(config, "EVAL_VLM_API_KEY", "")
    base_url = _cfg_get(config, "EVAL_VLM_BASE_URL", "").rstrip("/")
    model = _cfg_get(config, "EVAL_VLM_MODEL", "")
    dashscope_key = _resolve_dashscope_key(config)
    llm_model = _cfg_get(config, "LLM_MODEL", "")
    llm_base_url = _cfg_get(config, "LLM_BASE_URL", "").rstrip("/")

    if mode == "off":
        return {
            "mode": "off",
            "backend": "none",
            "model": "",
            "base_url": "",
            "isolated": True,
            "configured": False,
            "reason": "已显式关闭独立 VLM 评审（EVAL_VLM_MODE=off）",
        }

    if mode == "openai_compat":
        if api_key and base_url and model:
            return {
                "mode": "openai_compat",
                "backend": "openai_compat",
                "model": model,
                "base_url": base_url,
                "isolated": True,
                "configured": True,
                "key_source": "EVAL_VLM_API_KEY",
                "reason": f"已配置独立 VLM API（{model}），与生成模型隔离",
            }
        return {
            "mode": "openai_compat",
            "backend": "none",
            "model": model,
            "base_url": base_url,
            "isolated": True,
            "configured": False,
            "reason": "EVAL_VLM_MODE=openai_compat 缺少 EVAL_VLM_API_KEY / EVAL_VLM_BASE_URL / EVAL_VLM_MODEL",
        }

    if mode == "bl_cli":
        bl_path = shutil.which("bl")
        if bl_path and _has_bailian_credentials(config, api_key):
            eff_model = model or "qwen3-vl-plus"
            return {
                "mode": "bl_cli",
                "backend": "bl_cli",
                "model": eff_model,
                "base_url": "",
                "isolated": True,
                "configured": True,
                "reason": f"已就绪本机百炼 bl CLI 视觉模型（{eff_model}），与生成模型隔离",
            }
        reason = (
            "未检测到 bl CLI 命令，请先安装百炼 CLI"
            if not bl_path
            else "未检测到百炼凭据（~/.bailian/config.json 或 EVAL_VLM_API_KEY / DASHSCOPE_API_KEY）"
        )
        return {
            "mode": "bl_cli",
            "backend": "none",
            "model": model or "qwen3-vl-plus",
            "base_url": "",
            "isolated": True,
            "configured": False,
            "reason": reason,
        }

    # mode == "auto"
    if api_key and base_url and model:
        return {
            "mode": "auto",
            "backend": "openai_compat",
            "model": model,
            "base_url": base_url,
            "isolated": True,
            "configured": True,
            "key_source": "EVAL_VLM_API_KEY",
            "reason": f"自动选用独立 VLM API（{model}），与生成模型隔离",
        }

    if dashscope_key:
        eff_model = model or DEFAULT_OMNI_MODEL
        isolated = (llm_model.strip().lower() != eff_model.strip().lower()) or (
            bool(llm_base_url) and "dashscope" not in llm_base_url.lower()
        )
        return {
            "mode": "auto",
            "backend": "openai_compat",
            "model": eff_model,
            "base_url": DASHSCOPE_COMPAT_BASE_URL,
            "isolated": isolated,
            "configured": True,
            "key_source": "DASHSCOPE_API_KEY",
            "reason": (
                f"自动复用 .env 千问 Key（{eff_model}），与生成模型隔离"
                if isolated
                else f"自动复用 .env 千问 Key（{eff_model}）"
            ),
        }

    if shutil.which("bl") and _has_bailian_credentials(config, api_key):
        eff_model = model or "qwen3-vl-plus"
        return {
            "mode": "auto",
            "backend": "bl_cli",
            "model": eff_model,
            "base_url": "",
            "isolated": True,
            "configured": True,
            "reason": f"自动选用本机百炼 bl CLI 视觉模型（{eff_model}），与生成模型隔离",
        }

    return {
        "mode": "auto",
        "backend": "none",
        "model": "",
        "base_url": "",
        "isolated": True,
        "configured": False,
        "reason": "未配置独立 VLM（需设置 EVAL_VLM_*、.env DASHSCOPE_API_KEY 或本机百炼 bl CLI；绝不将文本生成模型误作 VLM）",
    }


def detect_eval_asr_backend(config: Optional[FactoryConfig]) -> Dict[str, Any]:
    """Detect dedicated Eval ASR backend (`openai_compat` | `local_whisper` | `omni_audio` | `bl_cli` | `none`)."""
    mode = (_cfg_get(config, "EVAL_ASR_MODE", "auto") or "auto").strip().lower()
    if mode not in ("auto", "openai_compat", "omni_audio", "bl_cli", "local_whisper", "off"):
        mode = "auto"

    api_key = _cfg_get(config, "EVAL_ASR_API_KEY", "")
    base_url = _cfg_get(config, "EVAL_ASR_BASE_URL", "").rstrip("/")
    model = _cfg_get(config, "EVAL_ASR_MODEL", "")
    dashscope_key = _resolve_dashscope_key(config)

    if mode == "off":
        return {
            "mode": "off",
            "backend": "none",
            "model": "",
            "base_url": "",
            "configured": False,
            "reason": "已显式关闭独立 ASR 语音听审（EVAL_ASR_MODE=off）",
        }

    if mode == "openai_compat":
        if api_key and base_url:
            eff_model = model or "whisper-1"
            return {
                "mode": "openai_compat",
                "backend": "openai_compat",
                "model": eff_model,
                "base_url": base_url,
                "configured": True,
                "key_source": "EVAL_ASR_API_KEY",
                "reason": f"已配置独立 ASR API（{eff_model}）",
            }
        return {
            "mode": "openai_compat",
            "backend": "none",
            "model": model,
            "base_url": base_url,
            "configured": False,
            "reason": "EVAL_ASR_MODE=openai_compat 缺少 EVAL_ASR_API_KEY 或 EVAL_ASR_BASE_URL",
        }

    if mode == "omni_audio":
        eff_key = dashscope_key or api_key
        if eff_key:
            eff_model = model or DEFAULT_OMNI_MODEL
            return {
                "mode": "omni_audio",
                "backend": "omni_audio",
                "model": eff_model,
                "base_url": base_url or DASHSCOPE_COMPAT_BASE_URL,
                "configured": True,
                "key_source": "DASHSCOPE_API_KEY" if dashscope_key else "EVAL_ASR_API_KEY",
                "reason": f"已配置千问原生听音转写（{eff_model}）",
            }
        return {
            "mode": "omni_audio",
            "backend": "none",
            "model": model or DEFAULT_OMNI_MODEL,
            "base_url": base_url or DASHSCOPE_COMPAT_BASE_URL,
            "configured": False,
            "reason": "EVAL_ASR_MODE=omni_audio 缺少 DASHSCOPE_API_KEY 或 EVAL_ASR_API_KEY",
        }

    if mode == "local_whisper":
        engine = _detect_local_whisper_engine()
        if engine:
            eff_model = model or "small"
            return {
                "mode": "local_whisper",
                "backend": "local_whisper",
                "model": eff_model,
                "base_url": "",
                "configured": True,
                "reason": f"已就绪本地 Whisper 引擎（{engine}, model={eff_model}）",
            }
        return {
            "mode": "local_whisper",
            "backend": "none",
            "model": model,
            "base_url": "",
            "configured": False,
            "reason": "未检测到本地 Whisper（mlx_whisper / faster_whisper / whisper-cli / whisper）",
        }

    if mode == "bl_cli":
        bl_path = shutil.which("bl")
        if bl_path and _has_bailian_credentials(config, api_key):
            eff_model = model or "fun-asr"
            return {
                "mode": "bl_cli",
                "backend": "bl_cli",
                "model": eff_model,
                "base_url": "",
                "configured": True,
                "reason": f"已就绪本机百炼 bl CLI 语音识别（{eff_model}）",
            }
        reason = (
            "未检测到 bl CLI 命令"
            if not bl_path
            else "未检测到百炼凭据（~/.bailian/config.json 或 EVAL_ASR_API_KEY / DASHSCOPE_API_KEY）"
        )
        return {
            "mode": "bl_cli",
            "backend": "none",
            "model": model or "fun-asr",
            "base_url": "",
            "configured": False,
            "reason": reason,
        }

    # mode == "auto"
    if api_key and base_url:
        eff_model = model or "whisper-1"
        return {
            "mode": "auto",
            "backend": "openai_compat",
            "model": eff_model,
            "base_url": base_url,
            "configured": True,
            "key_source": "EVAL_ASR_API_KEY",
            "reason": f"自动选用独立 ASR API（{eff_model}）",
        }

    engine = _detect_local_whisper_engine()
    if engine:
        eff_model = model or "small"
        return {
            "mode": "auto",
            "backend": "local_whisper",
            "model": eff_model,
            "base_url": "",
            "configured": True,
            "reason": f"自动选用本地 Whisper 引擎（{engine}, model={eff_model}）",
        }

    if dashscope_key:
        eff_model = model or DEFAULT_OMNI_MODEL
        return {
            "mode": "auto",
            "backend": "omni_audio",
            "model": eff_model,
            "base_url": DASHSCOPE_COMPAT_BASE_URL,
            "configured": True,
            "key_source": "DASHSCOPE_API_KEY",
            "reason": f"自动复用 .env 千问 Key（{eff_model} 原生听音转写）",
        }

    if shutil.which("bl") and _has_bailian_credentials(config, api_key):
        eff_model = model or "fun-asr"
        return {
            "mode": "auto",
            "backend": "bl_cli",
            "model": eff_model,
            "base_url": "",
            "configured": True,
            "reason": f"自动选用本机百炼 bl CLI 语音识别（{eff_model}）",
        }

    return {
        "mode": "auto",
        "backend": "none",
        "model": "",
        "base_url": "",
        "configured": False,
        "reason": "未配置独立 ASR 后端（支持 EVAL_ASR_* API、本地 Whisper、.env DASHSCOPE_API_KEY 或本机百炼 bl CLI）",
    }


def _coerce_score_1_5(val: Any) -> Optional[int]:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return max(1, min(5, int(round(float(val)))))
    try:
        return max(1, min(5, int(round(float(str(val).strip())))))
    except ValueError:
        return None


def _sanitize_vlm_issues(raw_issues: Any) -> List[Dict[str, Any]]:
    clean: List[Dict[str, Any]] = []
    if not isinstance(raw_issues, list):
        return clean
    for item in raw_issues:
        if not isinstance(item, dict):
            continue
        sev = str(item.get("severity") or "review").strip().lower()
        if sev not in ("major", "review", "info"):
            sev = "review"
        t0 = item.get("time_start_s")
        t1 = item.get("time_end_s")
        t0_f = float(t0) if isinstance(t0, (int, float)) and not isinstance(t0, bool) else None
        t1_f = float(t1) if isinstance(t1, (int, float)) and not isinstance(t1, bool) else t0_f
        bbox = item.get("bbox_xywh")
        clean_bbox = None
        if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
            try:
                clean_bbox = [round(max(0.0, min(1.0, float(v))), 4) for v in bbox]
            except (TypeError, ValueError):
                clean_bbox = None
        dim = str(item.get("dimension") or "visual_motion").strip()
        if dim not in _VLM_DIMENSIONS:
            dim = "visual_motion"
        evidence = str(item.get("evidence") or "").strip()[:300]
        if not evidence:
            continue
        clean.append(
            {
                "scene_id": str(item.get("scene_id") or "").strip(),
                "time_start_s": t0_f,
                "time_end_s": t1_f,
                "bbox_xywh": clean_bbox,
                "severity": sev,
                "dimension": dim,
                "evidence": evidence,
                "action": str(item.get("action") or "核查该片段画面与语义一致性").strip()[:300],
                "verification": str(item.get("verification") or "对该时间窗进行密集抽帧复查").strip()[:200],
            }
        )
    return clean


def _extract_bl_text(stdout: str) -> str:
    raw = (stdout or "").strip()
    if not raw:
        return ""
    try:
        parsed = json.loads(raw)
    except ValueError:
        return raw
    if isinstance(parsed, str):
        return parsed
    if isinstance(parsed, dict):
        # Common bl CLI JSON shapes
        for key in ("content", "text", "description", "output", "result", "message"):
            v = parsed.get(key)
            if isinstance(v, str) and v.strip():
                return v.strip()
            if isinstance(v, dict):
                for subk in ("content", "text", "message"):
                    sv = v.get(subk)
                    if isinstance(sv, str) and sv.strip():
                        return sv.strip()
                choices = v.get("choices")
                if isinstance(choices, list) and choices:
                    msg = (choices[0] or {}).get("message") or {}
                    c = msg.get("content")
                    if isinstance(c, str) and c.strip():
                        return c.strip()
                    if isinstance(c, list):
                        parts = [str(p.get("text") or "") for p in c if isinstance(p, dict)]
                        if any(parts):
                            return "\n".join(parts).strip()
        choices = parsed.get("choices")
        if isinstance(choices, list) and choices:
            msg = (choices[0] or {}).get("message") or {}
            c = msg.get("content")
            if isinstance(c, str) and c.strip():
                return c.strip()
    return raw


def call_independent_eval_vlm(
    config: Optional[FactoryConfig],
    *,
    contact_sheets: List[Path],
    srt_text: str,
    user_goal: str,
    script_summary: str,
    coverage_note: str,
) -> Dict[str, Any]:
    """Call isolated Eval VLM backend (`openai_compat` or `bl_cli`). Never crashes."""
    info = detect_eval_vlm_backend(config)
    base_unverified = {
        "available": False,
        "status": "UNVERIFIED",
        "backend": info["backend"],
        "model": info["model"],
        "isolated_from_generator": bool(info.get("isolated", True)),
        "narrative_score_1_to_5": None,
        "visual_score_1_to_5": None,
        "summary": "",
        "issues": [],
        "dimensions": {},
        "error": "",
    }

    if not info["configured"]:
        base_unverified["error"] = info["reason"]
        return base_unverified

    valid_sheets = [Path(p) for p in (contact_sheets or []) if Path(p).is_file()]
    if not valid_sheets:
        base_unverified["error"] = "缺少可供 VLM 评审的联系表截图"
        return base_unverified

    prompt = (
        "你是一位独立的视频交付质检评审员（与视频生成模型完全隔离，不参考任何生成器自评）。\n"
        f"【覆盖范围声明】{coverage_note or '仅看到 1Hz 带时间戳联系表截图与字幕文本，未连续观看或听审音频。'}\n"
        f"【用户目标】{(user_goal or '')[:1000]}\n"
        f"【分镜大纲】{(script_summary or '')[:1500]}\n"
        f"【字幕文本】{(srt_text or '')[:2000]}\n\n"
        "请只输出严格合法 JSON，包含以下字段：\n"
        '{"narrative_score_1_to_5": 1-5整数, "visual_score_1_to_5": 1-5整数, "summary": "简明结论", '
        '"dimensions": {"narrative_value": {"score_1_to_5": 1-5整数, "evidence": "..."}, '
        '"visual_motion": {"score_1_to_5": 1-5整数, "evidence": "..."}, '
        '"factual_accuracy": {"score_1_to_5": 1-5整数, "evidence": "..."}}, '
        '"issues": [{"scene_id": "分镜ID或空", "time_start_s": 秒数, "time_end_s": 秒数, '
        '"bbox_xywh": [x,y,w,h]或null, "severity": "major|review|info", '
        '"dimension": "factual_accuracy|narrative_value|visual_motion|instruction_following", '
        '"evidence": "画面与字幕的具体问题", "action": "最小局部修改建议", "verification": "复验时间窗"}]}'
    )

    raw_reply = ""
    try:
        if info["backend"] == "openai_compat":
            content_parts: List[Dict[str, Any]] = [{"type": "text", "text": prompt}]
            for sp in valid_sheets[:3]:
                with Image.open(sp) as im:
                    rgb = im.convert("RGB")
                    if max(rgb.width, rgb.height) > 1280:
                        rgb.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
                    buf = io.BytesIO()
                    rgb.save(buf, format="JPEG", quality=80)
                    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
                content_parts.append(
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}
                )

            if info.get("key_source") == "DASHSCOPE_API_KEY":
                api_key = _resolve_dashscope_key(config) or _cfg_get(config, "EVAL_VLM_API_KEY", "")
            else:
                api_key = _cfg_get(config, "EVAL_VLM_API_KEY", "") or _resolve_dashscope_key(config)
            resp = httpx.post(
                f"{info['base_url']}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": info["model"],
                    "temperature": 0.1,
                    "max_tokens": 1600,
                    **_dashscope_thinking_extra(info["base_url"], info["model"]),
                    "messages": [{"role": "user", "content": content_parts}],
                },
                timeout=60.0,
            )
            if resp.status_code != 200:
                base_unverified["error"] = f"VLM HTTP {resp.status_code}: {resp.text[:200]}"
                return base_unverified
            body = resp.json()
            raw_reply = _extract_chat_message_text(body)
            if not raw_reply:
                base_unverified["error"] = "独立 VLM 返回空内容（可能因输出被截断）"
                return base_unverified

        elif info["backend"] == "bl_cli":
            cmd = [
                "bl",
                "vision",
                "describe",
                "--image",
                str(valid_sheets[0]),
                "--prompt",
                prompt,
                "--model",
                info["model"],
                "--output",
                "json",
                "--quiet",
                "--non-interactive",
            ]
            eval_key = _cfg_get(config, "EVAL_VLM_API_KEY", "")
            if eval_key:
                cmd.extend(["--api-key", eval_key])
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=90, check=False)
            if res.returncode != 0:
                err_msg = (res.stderr or res.stdout or "").strip()[:240]
                base_unverified["error"] = f"bl vision describe 失败 (rc={res.returncode}): {err_msg}"
                return base_unverified
            raw_reply = _extract_bl_text(res.stdout or "")
        else:
            base_unverified["error"] = info["reason"]
            return base_unverified

        parsed = _extract_json_object(raw_reply)
    except Exception as exc:
        base_unverified["error"] = f"独立 VLM 调用或解析异常: {exc}"
        return base_unverified

    dims = parsed.get("dimensions") if isinstance(parsed.get("dimensions"), dict) else {}
    narr_score = _coerce_score_1_5(parsed.get("narrative_score_1_to_5"))
    if narr_score is None and isinstance(dims.get("narrative_value"), dict):
        narr_score = _coerce_score_1_5(dims["narrative_value"].get("score_1_to_5"))
    vis_score = _coerce_score_1_5(parsed.get("visual_score_1_to_5"))
    if vis_score is None and isinstance(dims.get("visual_motion"), dict):
        vis_score = _coerce_score_1_5(dims["visual_motion"].get("score_1_to_5"))

    summary = str(parsed.get("summary") or "").strip()[:500]
    if narr_score is not None and "narrative_value" not in dims:
        dims["narrative_value"] = {"score_1_to_5": narr_score, "evidence": summary or "独立 VLM 叙事评估"}
    if vis_score is not None and "visual_motion" not in dims:
        dims["visual_motion"] = {"score_1_to_5": vis_score, "evidence": summary or "独立 VLM 视觉评估"}

    clean_issues = _sanitize_vlm_issues(parsed.get("issues"))
    low_score = any(s is not None and s <= 3 for s in (narr_score, vis_score))
    status = "REVIEW" if (clean_issues or low_score) else "PASS"

    return {
        "available": True,
        "status": status,
        "backend": info["backend"],
        "model": info["model"],
        "isolated_from_generator": bool(info.get("isolated", True)),
        "narrative_score_1_to_5": narr_score,
        "visual_score_1_to_5": vis_score,
        "summary": summary,
        "issues": clean_issues,
        "dimensions": dims,
        "error": "",
    }


def review_scene_frame_with_vlm(
    png_bytes: bytes,
    *,
    config: Optional[FactoryConfig],
    scene_title: str,
    visual_metaphor: str,
    visual_archetype: str,
    spoken_lines: Sequence[str],
    aspect_ratio: str = "16:9",
) -> Dict[str, Any]:
    """Per-scene 'Open-Eyes' editorial Art Director VLM critique for motion generation loop."""
    info = detect_eval_vlm_backend(config)
    if not info.get("configured") or info.get("mode") == "off":
        return {
            "available": False,
            "passed": True,
            "status": "UNVERIFIED",
            "backend": "none",
            "model": "",
            "scores": {},
            "is_generic_cards": False,
            "summary": "",
            "fix_instruction": "",
        }

    if not png_bytes:
        return {
            "available": False,
            "passed": True,
            "status": "UNVERIFIED",
            "backend": info["backend"],
            "model": info["model"],
            "scores": {},
            "is_generic_cards": False,
            "summary": "",
            "fix_instruction": "",
            "error": "缺少待审画面 PNG 数据",
        }

    lines_clean = [str(line).strip() for line in (spoken_lines or []) if str(line).strip()]
    spoken_block = "\n".join(f"- {ln}" for ln in lines_clean[:12]) or "（无旁白文本）"

    prompt = (
        "你是一位严苛的顶尖编辑部动态平面艺术总监（Editorial Motion Art Director），"
        "负责对刚渲染出来的单幕关键帧进行『睁眼审片』，严防平庸的圆角卡片排排坐、空洞装饰、文不对图或阅读困难。\n"
        f"【画幅比例】{aspect_ratio}\n"
        f"【本幕标题】{scene_title or '未命名'}\n"
        f"【要求视觉原型 (visual_archetype)】{visual_archetype or '未指定'}\n"
        f"【要求视觉隐喻 (visual_metaphor)】{visual_metaphor or '未指定'}\n"
        f"【本幕旁白台词】\n{spoken_block}\n\n"
        "请直接观察截图，从以下维度严格打分并输出唯一一个合法 JSON 对象（不要输出 Markdown 以外的解释）：\n"
        "{\n"
        '  "content_fit": 1-5整数（画面隐喻是否真正贴合台词核心与指定原型，而非无关图形或空框）,\n'
        '  "aesthetics": 1-5整数（构图张力、主次层次、留白节奏与配色是否达到编辑级动效审美）,\n'
        '  "legibility": 1-5整数（字体大小、对比度、边距与无遮挡可读性是否达标）,\n'
        '  "is_generic_cards": true或false（是否沦为千篇一律的通用圆角信息卡排排坐/套模板）,\n'
        '  "summary": "一句话评价当前画面表现",\n'
        '  "fix_instruction": "若任一项<4分或is_generic_cards为true，给出具体可执行的画面/构图/字号重构指令；若全部达标则输出空字符串"\n'
        "}"
    )

    tmp_jpeg_path: Optional[Path] = None
    try:
        with Image.open(io.BytesIO(png_bytes)) as im:
            rgb = im.convert("RGB")
            if max(rgb.width, rgb.height) > 1024:
                rgb.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=82)
            jpeg_bytes = buf.getvalue()

        raw_reply = ""
        if info["backend"] == "openai_compat":
            b64 = base64.b64encode(jpeg_bytes).decode("ascii")
            if info.get("key_source") == "DASHSCOPE_API_KEY":
                api_key = _resolve_dashscope_key(config) or _cfg_get(config, "EVAL_VLM_API_KEY", "")
            else:
                api_key = _cfg_get(config, "EVAL_VLM_API_KEY", "") or _resolve_dashscope_key(config)
            resp = httpx.post(
                f"{info['base_url']}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": info["model"],
                    "temperature": 0.1,
                    "max_tokens": 1400,
                    **_dashscope_thinking_extra(info["base_url"], info["model"]),
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": prompt},
                                {
                                    "type": "image_url",
                                    "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
                                },
                            ],
                        }
                    ],
                },
                timeout=35.0,
            )
            if resp.status_code != 200:
                raise RuntimeError(f"VLM HTTP {resp.status_code}: {resp.text[:200]}")
            raw_reply = _extract_chat_message_text(resp.json())
            if not raw_reply:
                raise ValueError("VLM 返回空内容（可能因输出被截断）")

        elif info["backend"] == "bl_cli":
            fd, tmp_str = tempfile.mkstemp(prefix="scene_vlm_", suffix=".jpg")
            os.close(fd)
            tmp_jpeg_path = Path(tmp_str)
            tmp_jpeg_path.write_bytes(jpeg_bytes)
            cmd = [
                "bl",
                "vision",
                "describe",
                "--image",
                str(tmp_jpeg_path),
                "--prompt",
                prompt,
                "--model",
                info["model"],
                "--output",
                "json",
                "--quiet",
                "--non-interactive",
            ]
            eval_key = _cfg_get(config, "EVAL_VLM_API_KEY", "")
            if eval_key:
                cmd.extend(["--api-key", eval_key])
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=35, check=False)
            if res.returncode != 0:
                err_msg = (res.stderr or res.stdout or "").strip()[:240]
                raise RuntimeError(f"bl vision describe 失败 (rc={res.returncode}): {err_msg}")
            raw_reply = _extract_bl_text(res.stdout or "")
        else:
            raise RuntimeError(info.get("reason") or "不支持的 VLM 后端")

        parsed = _extract_json_object(raw_reply)
        content_fit = _coerce_score_1_5(parsed.get("content_fit"))
        aesthetics = _coerce_score_1_5(parsed.get("aesthetics"))
        legibility = _coerce_score_1_5(parsed.get("legibility"))
        if content_fit is None or aesthetics is None or legibility is None:
            raise ValueError("VLM 响应缺少必需的 1-5 评分字段")

        raw_generic = parsed.get("is_generic_cards")
        if isinstance(raw_generic, bool):
            is_generic_cards = raw_generic
        else:
            is_generic_cards = str(raw_generic or "").strip().lower() in ("true", "1", "yes")

        passed = (
            content_fit >= 4
            and aesthetics >= 4
            and legibility >= 4
            and not is_generic_cards
        )
        summary = str(parsed.get("summary") or "").strip()[:400]
        raw_fix = str(parsed.get("fix_instruction") or "").strip()[:800]
        if passed:
            fix_instruction = ""
        else:
            if raw_fix:
                fix_instruction = raw_fix
            else:
                weak_parts: List[str] = []
                if is_generic_cards:
                    weak_parts.append("打破通用卡片排排坐模板")
                if content_fit < 4:
                    weak_parts.append(f"强化视觉隐喻与原型 {visual_archetype or '构图'} 贴合度")
                if aesthetics < 4:
                    weak_parts.append("提升版式构图张力与主次视觉焦点")
                if legibility < 4:
                    weak_parts.append("增大主标题与关键信息字号并拉开留白避免拥挤")
                fix_instruction = "；".join(weak_parts) or "请重构本幕画面构图与层次以达到编辑级标准"

        return {
            "available": True,
            "passed": passed,
            "status": "PASS" if passed else "REVIEW",
            "backend": info["backend"],
            "model": info["model"],
            "scores": {
                "content_fit": content_fit,
                "aesthetics": aesthetics,
                "legibility": legibility,
            },
            "is_generic_cards": is_generic_cards,
            "summary": summary,
            "fix_instruction": fix_instruction,
        }
    except Exception as exc:
        return {
            "available": False,
            "passed": True,
            "status": "UNVERIFIED",
            "backend": info["backend"],
            "model": info["model"],
            "scores": {},
            "is_generic_cards": False,
            "summary": "",
            "fix_instruction": "",
            "error": str(exc),
        }
    finally:
        if tmp_jpeg_path is not None:
            tmp_jpeg_path.unlink(missing_ok=True)


def _parse_bl_asr_json(raw_stdout: str) -> Tuple[str, List[Dict[str, Any]]]:
    raw = (raw_stdout or "").strip()
    if not raw:
        return "", []
    parsed = json.loads(raw)
    segments: List[Dict[str, Any]] = []
    texts: List[str] = []

    def _walk(obj: Any) -> None:
        if isinstance(obj, dict):
            transcripts = obj.get("transcripts")
            if isinstance(transcripts, list):
                for tr in transcripts:
                    if not isinstance(tr, dict):
                        continue
                    t_txt = str(tr.get("text") or "").strip()
                    if t_txt:
                        texts.append(t_txt)
                    for sent in tr.get("sentences") or []:
                        if not isinstance(sent, dict):
                            continue
                        st = str(sent.get("text") or "").strip()
                        if not st:
                            continue
                        b_ms = float(sent.get("begin_time") or sent.get("start_ms") or 0.0)
                        e_ms = float(sent.get("end_time") or sent.get("end_ms") or b_ms)
                        segments.append(
                            {
                                "start_s": round(b_ms / 1000.0, 3),
                                "end_s": round(e_ms / 1000.0, 3),
                                "text": st,
                            }
                        )
            segs = obj.get("segments")
            if isinstance(segs, list) and not segments:
                for sg in segs:
                    if not isinstance(sg, dict):
                        continue
                    st = str(sg.get("text") or "").strip()
                    if not st:
                        continue
                    segments.append(
                        {
                            "start_s": round(float(sg.get("start_s", sg.get("start", 0.0)) or 0.0), 3),
                            "end_s": round(float(sg.get("end_s", sg.get("end", 0.0)) or 0.0), 3),
                            "text": st,
                        }
                    )
            for k in ("result", "output", "data"):
                if k in obj:
                    _walk(obj[k])
            if not texts and isinstance(obj.get("text"), str) and obj["text"].strip():
                texts.append(obj["text"].strip())
        elif isinstance(obj, list):
            for item in obj:
                _walk(item)

    _walk(parsed)
    full_text = " ".join(texts).strip()
    if not full_text and segments:
        full_text = " ".join(s["text"] for s in segments).strip()
    return full_text, segments


def transcribe_mp4_audio(
    mp4_path: Path,
    *,
    config: Optional[FactoryConfig] = None,
    work_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Extract 16kHz mono WAV and transcribe with detected independent ASR backend."""
    info = detect_eval_asr_backend(config)
    unverified = {
        "available": False,
        "status": "UNVERIFIED",
        "backend": info["backend"],
        "model": info["model"],
        "text": "",
        "segments": [],
        "error": "",
    }
    if not info["configured"]:
        unverified["error"] = info["reason"]
        return unverified

    mp4 = Path(mp4_path)
    if not mp4.is_file():
        unverified["error"] = f"视频文件不存在: {mp4}"
        return unverified

    tmp_parent = Path(work_dir) if work_dir is not None else Path(tempfile.gettempdir())
    tmp_parent.mkdir(parents=True, exist_ok=True)
    fd, wav_str = tempfile.mkstemp(prefix="eval_asr_", suffix=".wav", dir=str(tmp_parent))
    os.close(fd)
    wav_path = Path(wav_str)

    try:
        ext = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-i",
                str(mp4),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "pcm_s16le",
                str(wav_path),
            ],
            capture_output=True,
            timeout=120,
            check=False,
        )
        if ext.returncode != 0 or not wav_path.is_file() or wav_path.stat().st_size == 0:
            err = (ext.stderr or b"").decode("utf-8", errors="replace").strip()
            unverified["error"] = f"提取 16kHz 音频失败: {err or ext.returncode}"
            return unverified

        full_text = ""
        segments: List[Dict[str, Any]] = []

        if info["backend"] == "openai_compat":
            api_key = _cfg_get(config, "EVAL_ASR_API_KEY", "")
            with wav_path.open("rb") as fh:
                resp = httpx.post(
                    f"{info['base_url']}/audio/transcriptions",
                    headers={"Authorization": f"Bearer {api_key}"},
                    data={
                        "model": info["model"],
                        "response_format": "verbose_json",
                        "language": "zh",
                    },
                    files={"file": (wav_path.name, fh, "audio/wav")},
                    timeout=120.0,
                )
            if resp.status_code != 200:
                unverified["error"] = f"ASR HTTP {resp.status_code}: {resp.text[:200]}"
                return unverified
            data = resp.json()
            full_text = str(data.get("text") or "").strip()
            for sg in data.get("segments") or []:
                if isinstance(sg, dict) and str(sg.get("text") or "").strip():
                    segments.append(
                        {
                            "start_s": round(float(sg.get("start") or 0.0), 3),
                            "end_s": round(float(sg.get("end") or 0.0), 3),
                            "text": str(sg["text"]).strip(),
                        }
                    )

        elif info["backend"] == "omni_audio":
            if info.get("key_source") == "EVAL_ASR_API_KEY":
                api_key = _cfg_get(config, "EVAL_ASR_API_KEY", "") or _resolve_dashscope_key(config)
            else:
                api_key = _resolve_dashscope_key(config) or _cfg_get(config, "EVAL_ASR_API_KEY", "")

            with wave.open(str(wav_path), "rb") as wf:
                n_channels = wf.getnchannels()
                sampwidth = wf.getsampwidth()
                framerate = wf.getframerate()
                total_frames = wf.getnframes()
                chunk_max_frames = max(1, int(framerate * 30))
                wav_chunks: List[Tuple[float, float, bytes]] = []
                offset_frames = 0
                while offset_frames < total_frames:
                    frames_to_read = min(chunk_max_frames, total_frames - offset_frames)
                    raw_pcm = wf.readframes(frames_to_read)
                    if not raw_pcm:
                        break
                    start_s = round(offset_frames / float(framerate), 3)
                    end_s = round((offset_frames + frames_to_read) / float(framerate), 3)
                    # Skip negligible trailing silence slivers (<50ms) when previous chunks exist
                    if wav_chunks and (end_s - start_s) < 0.05:
                        offset_frames += frames_to_read
                        continue
                    cbuf = io.BytesIO()
                    with wave.open(cbuf, "wb") as out_wf:
                        out_wf.setnchannels(n_channels)
                        out_wf.setsampwidth(sampwidth)
                        out_wf.setframerate(framerate)
                        out_wf.writeframes(raw_pcm)
                    wav_chunks.append((start_s, end_s, cbuf.getvalue()))
                    offset_frames += frames_to_read

            if not wav_chunks:
                unverified["error"] = "提取的 16kHz 音频为空"
                return unverified

            chunk_texts: List[str] = []
            for start_s, end_s, wav_bytes in wav_chunks:
                b64_audio = base64.b64encode(wav_bytes).decode("ascii")
                resp = httpx.post(
                    f"{info['base_url']}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": info["model"],
                        "temperature": 0.0,
                        "max_tokens": 1000,
                        **_dashscope_thinking_extra(info["base_url"], info["model"]),
                        "messages": [
                            {
                                "role": "user",
                                "content": [
                                    {
                                        "type": "input_audio",
                                        "input_audio": {
                                            "data": f"data:audio/wav;base64,{b64_audio}",
                                            "format": "wav",
                                        },
                                    },
                                    {
                                        "type": "text",
                                        "text": (
                                            "请逐字准确转写这段中文视频旁白，保留原始数字与专有名词，"
                                            "只输出转写文本本身，不要添加解释或标点修饰说明。"
                                        ),
                                    },
                                ],
                            }
                        ],
                    },
                    timeout=90.0,
                )
                if resp.status_code != 200:
                    unverified["error"] = f"Omni Audio HTTP {resp.status_code}: {resp.text[:200]}"
                    return unverified
                chunk_text = _extract_chat_message_text(resp.json())
                if chunk_text:
                    chunk_texts.append(chunk_text)
                    segments.append(
                        {
                            "start_s": start_s,
                            "end_s": end_s,
                            "text": chunk_text,
                        }
                    )
            full_text = " ".join(chunk_texts).strip()

        elif info["backend"] == "bl_cli":
            cmd = [
                "bl",
                "speech",
                "recognize",
                "--url",
                str(wav_path),
                "--language",
                "zh",
                "--output",
                "json",
                "--quiet",
                "--non-interactive",
            ]
            if info["model"]:
                cmd.extend(["--model", info["model"]])
            asr_key = _cfg_get(config, "EVAL_ASR_API_KEY", "")
            if asr_key:
                cmd.extend(["--api-key", asr_key])
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=180, check=False)
            if res.returncode != 0:
                err_msg = (res.stderr or res.stdout or "").strip()[:240]
                unverified["error"] = f"bl speech recognize 失败 (rc={res.returncode}): {err_msg}"
                return unverified
            full_text, segments = _parse_bl_asr_json(res.stdout or "")

        elif info["backend"] == "local_whisper":
            engine = _detect_local_whisper_engine()
            if engine == "mlx_whisper":
                import mlx_whisper  # type: ignore

                out = mlx_whisper.transcribe(str(wav_path), language="zh")
                full_text = str((out or {}).get("text") or "").strip()
                for sg in (out or {}).get("segments") or []:
                    if isinstance(sg, dict) and str(sg.get("text") or "").strip():
                        segments.append(
                            {
                                "start_s": round(float(sg.get("start") or 0.0), 3),
                                "end_s": round(float(sg.get("end") or 0.0), 3),
                                "text": str(sg["text"]).strip(),
                            }
                        )
            elif engine == "faster_whisper":
                from faster_whisper import WhisperModel  # type: ignore

                wm = WhisperModel(info["model"] or "small", compute_type="int8")
                segs_iter, _ = wm.transcribe(str(wav_path), language="zh")
                parts = []
                for sg in segs_iter:
                    st = str(getattr(sg, "text", "") or "").strip()
                    if st:
                        parts.append(st)
                        segments.append(
                            {
                                "start_s": round(float(getattr(sg, "start", 0.0)), 3),
                                "end_s": round(float(getattr(sg, "end", 0.0)), 3),
                                "text": st,
                            }
                        )
                full_text = " ".join(parts).strip()
            elif engine in ("whisper-cli", "whisper"):
                out_dir = Path(tempfile.mkdtemp(prefix="eval_whisper_out_", dir=str(tmp_parent)))
                try:
                    if engine == "whisper-cli":
                        cmd = ["whisper-cli", "-f", str(wav_path), "-l", "zh", "-oj", "-of", str(out_dir / "out")]
                        res = subprocess.run(cmd, capture_output=True, text=True, timeout=180, check=False)
                        json_out = out_dir / "out.json"
                        if res.returncode == 0 and json_out.is_file():
                            wdata = json.loads(json_out.read_text(encoding="utf-8"))
                            for item in wdata.get("transcription") or []:
                                st = str(item.get("text") or "").strip()
                                if st:
                                    offsets = item.get("offsets") or {}
                                    segments.append(
                                        {
                                            "start_s": round(float(offsets.get("from", 0.0)) / 1000.0, 3),
                                            "end_s": round(float(offsets.get("to", 0.0)) / 1000.0, 3),
                                            "text": st,
                                        }
                                    )
                            full_text = " ".join(s["text"] for s in segments).strip()
                        else:
                            full_text = (res.stdout or "").strip()
                    else:
                        cmd = [
                            "whisper",
                            str(wav_path),
                            "--language",
                            "zh",
                            "--output_format",
                            "json",
                            "--output_dir",
                            str(out_dir),
                        ]
                        res = subprocess.run(cmd, capture_output=True, text=True, timeout=180, check=False)
                        json_out = out_dir / f"{wav_path.stem}.json"
                        if res.returncode == 0 and json_out.is_file():
                            wdata = json.loads(json_out.read_text(encoding="utf-8"))
                            full_text = str(wdata.get("text") or "").strip()
                            for sg in wdata.get("segments") or []:
                                st = str(sg.get("text") or "").strip()
                                if st:
                                    segments.append(
                                        {
                                            "start_s": round(float(sg.get("start") or 0.0), 3),
                                            "end_s": round(float(sg.get("end") or 0.0), 3),
                                            "text": st,
                                        }
                                    )
                finally:
                    shutil.rmtree(out_dir, ignore_errors=True)
            else:
                unverified["error"] = "本地 Whisper 不可用"
                return unverified
        else:
            unverified["error"] = info["reason"]
            return unverified

        if not full_text:
            unverified["error"] = "ASR 返回空转写文本"
            return unverified

        return {
            "available": True,
            "status": "PASS",
            "backend": info["backend"],
            "model": info["model"],
            "text": full_text,
            "segments": segments,
            "error": "",
        }
    except Exception as exc:
        unverified["error"] = f"ASR 转写异常: {exc}"
        return unverified
    finally:
        wav_path.unlink(missing_ok=True)


def _parse_chinese_number(raw: str) -> Optional[str]:
    """Convert Chinese numeral string (e.g. '七十', '五十五', '一百', '三点五') to canonical Arabic string."""
    s = (raw or "").strip()
    if not s:
        return None
    if not all(ch in _CN_DIGITS or ch in _CN_SMALL_UNITS or ch in _CN_BIG_UNITS or ch == "点" for ch in s):
        return None
    # Reject bare unit/decimal with no digits (except standalone '十' -> 10)
    if s == "点" or s.startswith("点") or s.endswith("点") or s.count("点") > 1:
        return None
    if s in ("百", "千", "万", "亿"):
        return None

    int_part_str, _, frac_part_str = s.partition("点")

    def _parse_int(seg: str) -> Optional[int]:
        if not seg:
            return None
        total = 0
        section = 0
        num = 0
        has_num = False
        for ch in seg:
            if ch in _CN_DIGITS:
                num = _CN_DIGITS[ch]
                has_num = True
            elif ch in _CN_SMALL_UNITS:
                unit = _CN_SMALL_UNITS[ch]
                if not has_num:
                    if unit == 10 and section == 0 and total == 0:
                        num = 1
                    else:
                        return None
                section += num * unit
                num = 0
                has_num = False
            elif ch in _CN_BIG_UNITS:
                unit = _CN_BIG_UNITS[ch]
                section += num
                if section == 0:
                    return None
                total += section * unit
                section = 0
                num = 0
                has_num = False
            else:
                return None
        return total + section + num

    int_val = _parse_int(int_part_str)
    if int_val is None:
        return None

    if frac_part_str:
        frac_digits: List[str] = []
        for ch in frac_part_str:
            if ch not in _CN_DIGITS:
                return None
            frac_digits.append(str(_CN_DIGITS[ch]))
        return f"{int_val}.{''.join(frac_digits)}"
    return str(int_val)


def _mask_chinese_idioms(text: str) -> str:
    return _CHINESE_IDIOM_RE.sub(lambda m: "□" * len(m.group(0)), str(text or ""))


def _canonical_num_core(token: str) -> str:
    t = str(token or "").strip().replace(",", "")
    if t.endswith("%"):
        t = t[:-1]
    if "." in t:
        try:
            f = float(t)
            if f.is_integer():
                return str(int(f))
            return f"{f:g}"
        except ValueError:
            pass
    # Strip leading zeros on multi-digit integers like "04" -> "4"
    if t.isdigit():
        return str(int(t))
    return t


def extract_numeric_tokens(text: str) -> List[str]:
    """Extract numeric tokens (Arabic digits/decimals/percentages + normalized Chinese numerals)."""
    if not text:
        return []
    masked = _mask_chinese_idioms(str(text))
    found: List[Tuple[int, str]] = []
    consumed_spans: List[Tuple[int, int]] = []

    def _overlaps(start: int, end: int) -> bool:
        return any(not (end <= cs or start >= ce) for cs, ce in consumed_spans)

    # 1. Chinese percentages: 百分之三十 -> 30%
    for m in _CN_PERCENT_RE.finditer(masked):
        val = _parse_chinese_number(m.group(1))
        if val is not None:
            found.append((m.start(), f"{val}%"))
            consumed_spans.append((m.start(), m.end()))

    # 2. Arabic numbers / decimals / percentages
    for m in _ARABIC_NUM_RE.finditer(masked):
        if _overlaps(m.start(), m.end()):
            continue
        int_s = m.group(1).replace(",", "")
        frac_s = m.group(2)
        pct = m.group(3) or ""
        tok = f"{int_s}.{frac_s}{pct}" if frac_s else f"{int_s}{pct}"
        found.append((m.start(), tok))
        consumed_spans.append((m.start(), m.end()))

    # 3. Compound Chinese numerals (>= 2 chars, e.g. 七十, 五十五, 一百, 三点五)
    for m in _CN_COMPOUND_RE.finditer(masked):
        if _overlaps(m.start(), m.end()):
            continue
        raw_cn = m.group(1)
        # Skip pure repeated non-unit strings like "一一" unless valid decimal/unit numeral
        if not any(u in raw_cn for u in ("十", "百", "千", "万", "亿", "点")):
            continue
        val = _parse_chinese_number(raw_cn)
        if val is not None:
            found.append((m.start(), val))
            consumed_spans.append((m.start(), m.end()))

    # 4. Single Chinese digits (and '十') paired with explicit units (e.g. 两个, 四个, 十分钟, 三倍)
    for m in _CN_SINGLE_UNIT_RE.finditer(masked):
        if _overlaps(m.start(1), m.end(1)):
            continue
        ch = m.group(1)
        if ch == "十":
            found.append((m.start(1), "10"))
            consumed_spans.append((m.start(1), m.end(1)))
        elif ch in _CN_DIGITS:
            found.append((m.start(1), str(_CN_DIGITS[ch])))
            consumed_spans.append((m.start(1), m.end(1)))

    found.sort(key=lambda pair: pair[0])
    ordered: List[str] = []
    seen = set()
    for _, tok in found:
        if tok not in seen:
            seen.add(tok)
            ordered.append(tok)
    return ordered


def _normalize_text_for_cer(text: str) -> str:
    """Normalize Chinese numerals -> Arabic digits (preserving idioms verbatim) and keep lowercase CJK + ASCII alnum."""
    src = str(text or "")
    # Protect idioms with unique placeholders so real characters are preserved in CER
    saved_idioms: List[str] = []

    def _stash_idiom(m: re.Match[str]) -> str:
        idx = len(saved_idioms)
        saved_idioms.append(m.group(0))
        return f"\uE000{idx}\uE001"

    protected = _CHINESE_IDIOM_RE.sub(_stash_idiom, src)
    protected = _CN_PERCENT_RE.sub(lambda m: f"{_parse_chinese_number(m.group(1)) or m.group(1)}%", protected)
    protected = _CN_COMPOUND_RE.sub(
        lambda m: (
            _parse_chinese_number(m.group(1))
            if any(u in m.group(1) for u in ("十", "百", "千", "万", "亿", "点"))
            and _parse_chinese_number(m.group(1)) is not None
            else m.group(0)
        ),
        protected,
    )
    protected = _CN_SINGLE_UNIT_RE.sub(
        lambda m: "10" if m.group(1) == "十" else str(_CN_DIGITS[m.group(1)]),
        protected,
    )
    restored = re.sub(r"\uE000(\d+)\uE001", lambda m: saved_idioms[int(m.group(1))], protected)
    chars: List[str] = []
    for ch in restored.lower():
        if ("\u4e00" <= ch <= "\u9fff") or ("a" <= ch <= "z") or ("0" <= ch <= "9"):
            chars.append(ch)
    return "".join(chars)


def _levenshtein_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if la == 0:
        return lb
    if lb == 0:
        return la
    if la < lb:
        a, b = b, a
        la, lb = lb, la
    prev = list(range(lb + 1))
    for i, ca in enumerate(a, 1):
        curr = [i] + [0] * lb
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
        prev = curr
    return prev[lb]


def _normalize_srt_cues(srt_cues: Sequence[Any]) -> List[Dict[str, Any]]:
    norm: List[Dict[str, Any]] = []
    for item in srt_cues or []:
        if isinstance(item, dict):
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            if "start_s" in item:
                s_s = float(item.get("start_s") or 0.0)
            else:
                s_s = float(item.get("start_ms", item.get("global_start_ms", 0.0)) or 0.0) / 1000.0
            if "end_s" in item:
                e_s = float(item.get("end_s") or s_s)
            else:
                e_s = float(item.get("end_ms", item.get("global_end_ms", s_s * 1000.0)) or 0.0) / 1000.0
            norm.append({"start_s": round(s_s, 3), "end_s": round(max(s_s, e_s), 3), "text": text})
        elif isinstance(item, (list, tuple)) and len(item) >= 3:
            s_ms, e_ms, text = item[0], item[1], str(item[2] or "").strip()
            if not text:
                continue
            s_s = float(s_ms) / 1000.0
            e_s = float(e_ms) / 1000.0
            norm.append({"start_s": round(s_s, 3), "end_s": round(max(s_s, e_s), 3), "text": text})
    return norm


def compare_asr_with_srt(
    asr_result: Dict[str, Any],
    srt_cues: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Compute normalized CJK+alnum CER and verify numeric tokens between ASR transcript and SRT cues."""
    if not isinstance(asr_result, dict) or not asr_result.get("available"):
        return {
            "status": "UNVERIFIED",
            "cer": None,
            "expected_numbers": [],
            "missing_numbers": [],
            "evidence": str((asr_result or {}).get("error") or "独立 ASR 不可用，未执行语音文本核验"),
            "issues": [],
        }

    asr_text = str(asr_result.get("text") or "").strip()
    cues = _normalize_srt_cues(srt_cues)
    if not asr_text or not cues:
        return {
            "status": "UNVERIFIED",
            "cer": None,
            "expected_numbers": [],
            "missing_numbers": [],
            "evidence": "ASR 转写文本或 SRT 字幕为空，无法比对",
            "issues": [],
        }

    srt_full = " ".join(c["text"] for c in cues)
    ref_norm = _normalize_text_for_cer(srt_full)
    hyp_norm = _normalize_text_for_cer(asr_text)

    if not ref_norm:
        cer = 0.0
    elif len(ref_norm) <= 1200 and len(hyp_norm) <= 1200:
        dist = _levenshtein_distance(ref_norm, hyp_norm)
        cer = round(dist / float(len(ref_norm)), 4)
    else:
        ratio = SequenceMatcher(None, ref_norm, hyp_norm).ratio()
        cer = round(max(0.0, 1.0 - ratio), 4)

    asr_tokens = extract_numeric_tokens(asr_text)
    asr_cores = {_canonical_num_core(t) for t in asr_tokens}
    # Add scale-unit equivalents (e.g. "一千八百万" -> 18000000 <-> "1800万元" -> 1800)
    expanded_asr_cores = set(asr_cores)
    for c in list(asr_cores):
        try:
            fv = float(c)
            for scale in (10_000.0, 100_000_000.0):
                if fv >= scale and (fv / scale).is_integer():
                    expanded_asr_cores.add(str(int(fv / scale)))
                if 0 < fv < 100_000 and (fv * scale).is_integer():
                    expanded_asr_cores.add(str(int(fv * scale)))
        except ValueError:
            pass

    expected_numbers: List[str] = []
    expected_seen = set()
    missing_numbers: List[str] = []
    missing_seen = set()
    issues: List[Dict[str, Any]] = []

    for cue in cues:
        cue_nums = extract_numeric_tokens(cue["text"])
        for num in cue_nums:
            core = _canonical_num_core(num)
            if num not in expected_seen:
                expected_seen.add(num)
                expected_numbers.append(num)
            if core not in expanded_asr_cores and num not in missing_seen:
                missing_seen.add(num)
                missing_numbers.append(num)
                issues.append(
                    {
                        "time_start_s": cue["start_s"],
                        "time_end_s": cue["end_s"],
                        "severity": "major",
                        "dimension": "factual_accuracy",
                        "evidence": (
                            f"SRT 字幕提到数值「{num}」（{cue['start_s']:.1f}s–{cue['end_s']:.1f}s），"
                            "但独立 ASR 听写未识别到该数值"
                        ),
                        "action": "人工试听该时段旁白，确认配音是否正确读出该数字且无吞字/错读",
                        "verification": f"试听 {cue['start_s']:.1f}s–{cue['end_s']:.1f}s 并核对数字读音",
                    }
                )

    if cer > 0.35:
        status = "FAIL"
        issues.insert(
            0,
            {
                "time_start_s": cues[0]["start_s"],
                "time_end_s": cues[-1]["end_s"],
                "severity": "major",
                "dimension": "audio_av_sync",
                "evidence": f"独立 ASR 转写与 SRT 字幕字符错误率偏高（CER={cer:.3f} > 0.35）",
                "action": "排查音轨错配、TTS 严重吞字或字幕与旁白不一致问题",
                "verification": "人工听审全片并重新核对 ASR 与 SRT 文本一致性",
            },
        )
        evidence = (
            f"独立 ASR 核验未通过：CER={cer:.3f} > 0.35"
            + (f"，缺失数字 {missing_numbers}" if missing_numbers else "")
        )
    elif missing_numbers or cer > 0.15:
        status = "REVIEW"
        parts = [f"独立 ASR 核验需复核（CER={cer:.3f}"]
        if missing_numbers:
            parts.append(f"，未在口播中匹配到的数字: {', '.join(missing_numbers)}")
        parts.append("）")
        evidence = "".join(parts)
        if cer > 0.15 and not any("CER=" in i["evidence"] for i in issues):
            issues.append(
                {
                    "time_start_s": cues[0]["start_s"],
                    "time_end_s": cues[-1]["end_s"],
                    "severity": "review",
                    "dimension": "audio_av_sync",
                    "evidence": f"独立 ASR 转写与字幕存在一定差异（CER={cer:.3f} > 0.15）",
                    "action": "抽听关键句子核对专有名词发音与字幕一致性",
                    "verification": "人工听审差异片段确认无口播错误",
                }
            )
    else:
        status = "PASS"
        evidence = (
            f"独立 ASR 语义核验通过（CER={cer:.3f}，已核对 {len(expected_numbers)} 个数值全部命中）"
        )

    return {
        "status": status,
        "cer": cer,
        "expected_numbers": expected_numbers,
        "missing_numbers": missing_numbers,
        "evidence": evidence,
        "issues": issues,
    }


def _is_header_index_or_year(text: str, bbox: Dict[str, float]) -> bool:
    y = float(bbox.get("y", 0.0))
    h = float(bbox.get("h", 0.0))
    # Small top-bar metadata / year (e.g. "AMDAHL / 1967" at y=4.0, h=3.4) or tiny testsrc2 counter
    if y < 8.0 and h < 5.0:
        return True
    # Small slide/section badge (e.g. "04／ 并行执行•2个 Agent" at y=11.1, h=3.7)
    if y < 14.0 and h < 5.0:
        return True
    return False


def _extract_prominent_display_number(block: Dict[str, Any]) -> Optional[str]:
    """Return canonical numeric string if OCR block is a prominent display number on main canvas."""
    txt = str(block.get("text") or "").strip()
    bbox = block.get("bbox")
    if not txt or not isinstance(bbox, dict):
        return None
    y = float(bbox.get("y", 0.0))
    h = float(bbox.get("h", 0.0))
    if y >= 82.0:
        return None
    if _is_header_index_or_year(txt, bbox):
        return None
    # Formula expressions like "60+2+40" / "60÷4+40" / "60卡4+40" are not standalone headline result numbers
    if _FORMULA_OP_RE.search(txt):
        return None
    m = _STANDALONE_NUM_RE.fullmatch(txt)
    if not m:
        return None
    if h < 5.0:
        return None
    raw_num = m.group(1).replace(",", "")
    return _canonical_num_core(raw_num)


def check_frame_number_sync(
    image_path: Path,
    spoken_text: str,
    *,
    timestamp_s: float = 0.0,
    scene_id: str = "",
    ocr_fn: Optional[Callable[[Path], List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Cross-check prominent display numbers on a video frame against spoken/SRT numeric tokens."""
    img = Path(image_path)
    runner = ocr_fn or ocr_image_offline
    blocks = runner(img) if img.is_file() else []

    spoken_numbers = extract_numeric_tokens(spoken_text)
    spoken_cores = [_canonical_num_core(t) for t in spoken_numbers]
    spoken_core_set = set(spoken_cores)

    main_blocks = [
        b
        for b in (blocks or [])
        if isinstance(b, dict)
        and isinstance(b.get("bbox"), dict)
        and float(b["bbox"].get("y", 100.0)) < 82.0
    ]

    all_screen_numbers: List[str] = []
    all_screen_cores = set()
    prominent_entries: List[Dict[str, Any]] = []

    for b in main_blocks:
        txt = str(b.get("text") or "").strip()
        bbox = b["bbox"]
        for num in extract_numeric_tokens(txt):
            core = _canonical_num_core(num)
            if core not in all_screen_cores:
                all_screen_cores.add(core)
                all_screen_numbers.append(num)
        prom_val = _extract_prominent_display_number(b)
        if prom_val is not None:
            prominent_entries.append(
                {
                    "value": prom_val,
                    "raw": txt,
                    "bbox": bbox,
                    "h": float(bbox.get("h", 0.0)),
                }
            )

    # Check whether any spoken target number is absent from main-canvas OCR
    missing_spoken = [
        tok for tok, core in zip(spoken_numbers, spoken_cores) if core not in all_screen_cores
    ]

    # Conflicting prominent display numbers not mentioned in spoken_text
    conflicting_prominent = [
        pe for pe in prominent_entries if pe["value"] not in spoken_core_set
    ]

    if missing_spoken and conflicting_prominent:
        # Prefer the largest prominent display number (highest bbox h) and the concluding spoken target number
        conflicting_prominent.sort(key=lambda e: e["h"], reverse=True)
        chosen = conflicting_prominent[0]
        target_spoken = missing_spoken[-1]
        bb = chosen["bbox"]
        x = max(0.0, min(100.0, float(bb.get("x", 0.0))))
        y = max(0.0, min(100.0, float(bb.get("y", 0.0))))
        w = max(0.0, min(100.0 - x, float(bb.get("w", 0.0))))
        h = max(0.0, min(100.0 - y, float(bb.get("h", 0.0))))
        bbox_xywh = [round(x / 100.0, 4), round(y / 100.0, 4), round(w / 100.0, 4), round(h / 100.0, 4)]
        evidence = f"口播/字幕已提到 {target_spoken}，画面主数字仍显示 {chosen['value']}"
        return {
            "mismatch": True,
            "timestamp_s": round(float(timestamp_s), 3),
            "scene_id": scene_id,
            "spoken_numbers": spoken_numbers,
            "screen_numbers": all_screen_numbers,
            "prominent_numbers": [p["value"] for p in prominent_entries],
            "missing_spoken_number": target_spoken,
            "conflicting_number": chosen["value"],
            "bbox_xywh": bbox_xywh,
            "evidence": evidence,
        }

    return {
        "mismatch": False,
        "timestamp_s": round(float(timestamp_s), 3),
        "scene_id": scene_id,
        "spoken_numbers": spoken_numbers,
        "screen_numbers": all_screen_numbers,
        "prominent_numbers": [p["value"] for p in prominent_entries],
        "missing_spoken_number": None,
        "conflicting_number": None,
        "bbox_xywh": None,
        "evidence": "画面主数字与口播/字幕数值未见冲突",
    }


def _scene_id_at_time(t_s: float, timeline_scenes: Optional[Sequence[Dict[str, Any]]]) -> str:
    if not timeline_scenes:
        return ""
    t_ms = int(round(t_s * 1000.0))
    for sc in timeline_scenes:
        s_ms = int(sc.get("start_ms") or 0)
        e_ms = int(sc.get("end_ms") or (s_ms + int(sc.get("duration_ms") or 0)))
        if s_ms <= t_ms < e_ms:
            return str(sc.get("scene_id") or "")
    return str(timeline_scenes[-1].get("scene_id") or "")


def check_screen_number_sync(
    mp4_path: Path,
    srt_cues: List[Dict[str, Any]],
    *,
    timeline_scenes: Optional[List[Dict[str, Any]]] = None,
    max_cues: int = 8,
    ocr_fn: Optional[Callable[[Path], List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Sample frames for numeric SRT cues and cross-check displayed main numbers via offline OCR."""
    mp4 = Path(mp4_path)
    if ocr_fn is None and _ensure_ocr_binary() is None:
        return {
            "status": "UNVERIFIED",
            "cues_checked": 0,
            "mismatches": [],
            "evidence": "当前环境不支持本地离线 Apple Vision OCR（需 macOS + swiftc），画数时序核查未执行",
        }
    if not mp4.is_file():
        return {
            "status": "UNVERIFIED",
            "cues_checked": 0,
            "mismatches": [],
            "evidence": f"视频文件不存在，跳过画数时序核查: {mp4}",
        }

    cues = _normalize_srt_cues(srt_cues)
    numeric_cues = [c for c in cues if extract_numeric_tokens(c["text"])]
    if not numeric_cues:
        return {
            "status": "UNVERIFIED",
            "cues_checked": 0,
            "mismatches": [],
            "evidence": "字幕中未包含待核验的数值表达，无需画数时序 OCR 核查",
        }

    cap = max(1, int(max_cues))
    if len(numeric_cues) > cap:
        # Evenly sample across timeline to keep full coverage
        idxs = [int(round(i * (len(numeric_cues) - 1) / float(cap - 1))) for i in range(cap)]
        selected_cues = [numeric_cues[i] for i in dict.fromkeys(idxs)]
    else:
        selected_cues = numeric_cues

    mismatches: List[Dict[str, Any]] = []
    frames_checked = 0

    with tempfile.TemporaryDirectory(prefix="eval_ocr_sync_") as tmpdir:
        tmp_path = Path(tmpdir)
        for ci, cue in enumerate(selected_cues):
            s_s = cue["start_s"]
            e_s = cue["end_s"]
            dur = max(0.2, e_s - s_s)
            sample_times = [round(s_s + 0.30 * dur, 3), round(s_s + 0.85 * dur, 3)]
            cue_mismatch: Optional[Dict[str, Any]] = None

            for si, ts in enumerate(sample_times):
                frame_png = tmp_path / f"cue_{ci:02d}_{si}.png"
                res = subprocess.run(
                    [
                        "ffmpeg",
                        "-y",
                        "-v",
                        "error",
                        "-ss",
                        f"{max(0.0, ts):.3f}",
                        "-i",
                        str(mp4),
                        "-frames:v",
                        "1",
                        str(frame_png),
                    ],
                    capture_output=True,
                    timeout=45,
                    check=False,
                )
                if res.returncode != 0 or not frame_png.is_file():
                    continue
                frames_checked += 1
                sid = _scene_id_at_time(ts, timeline_scenes)
                chk = check_frame_number_sync(
                    frame_png,
                    cue["text"],
                    timestamp_s=ts,
                    scene_id=sid,
                    ocr_fn=ocr_fn,
                )
                if chk.get("mismatch"):
                    if cue_mismatch is None:
                        cue_mismatch = {
                            **chk,
                            "time_start_s": ts,
                            "time_end_s": round(e_s, 3),
                            "cue_text": cue["text"],
                        }
                    else:
                        cue_mismatch["time_end_s"] = max(float(cue_mismatch["time_end_s"]), ts)

            if cue_mismatch is not None:
                mismatches.append(cue_mismatch)

    cues_checked = len(selected_cues)
    if frames_checked == 0:
        return {
            "status": "UNVERIFIED",
            "cues_checked": 0,
            "mismatches": [],
            "evidence": "未能从成片抽取含数字字幕对应帧，画数时序核查未完成",
        }
    if mismatches:
        return {
            "status": "REVIEW",
            "cues_checked": cues_checked,
            "mismatches": mismatches,
            "evidence": (
                f"本地离线 OCR 画数时序核查发现 {len(mismatches)} 处口播数字与画面主数字不一致"
                f"（抽查 {cues_checked} 条含数字字幕 / {frames_checked} 帧）"
            ),
        }
    return {
        "status": "PASS",
        "cues_checked": cues_checked,
        "mismatches": [],
        "evidence": (
            f"本地离线 OCR 画数时序核查通过（抽查 {cues_checked} 条含数字字幕 / {frames_checked} 帧，未发现主数字滞后或冲突）"
        ),
    }
