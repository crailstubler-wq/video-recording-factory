from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional

SAFE_ALIAS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


def parse_dotenv(dotenv_path: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    dotenv_path = Path(dotenv_path)
    if not dotenv_path.exists():
        return values
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(("export ", "export\t")):
            line = line[len("export") :].strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        cleaned_key = key.strip()
        if not cleaned_key:
            continue
        cleaned_val = val.strip()
        if len(cleaned_val) >= 2 and (
            (cleaned_val[0] == '"' and cleaned_val[-1] == '"')
            or (cleaned_val[0] == "'" and cleaned_val[-1] == "'")
        ):
            cleaned_val = cleaned_val[1:-1]
        values[cleaned_key] = cleaned_val
    return values


@dataclass(frozen=True)
class ResolvedVoice:
    profile: str
    provider: str
    voice: str
    resource_id: str = ""


class VoiceRegistry:
    """Stores cloned personal voice metadata and postpaid activation safety flags."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def load_all(self) -> Dict[str, dict]:
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text(encoding="utf-8"))

    @staticmethod
    def _validate_alias(alias: str) -> str:
        if not isinstance(alias, str) or not alias or not SAFE_ALIAS_RE.match(alias):
            raise ValueError(
                f"音色别名 '{alias}' 非法：必须非空且仅包含字母、数字、下划线或连字符（匹配 ^[A-Za-z0-9][A-Za-z0-9_-]*$）"
            )
        return alias

    @staticmethod
    def _find_key_case_insensitive(data: Dict[str, dict], alias: str) -> Optional[str]:
        if not alias:
            return None
        if alias in data:
            return alias
        target = alias.strip().lower()
        if not target:
            return None
        for key, entry in data.items():
            if key.lower() == target or str(entry.get("alias", "")).lower() == target:
                return key
        return None

    def register(
        self,
        alias: str,
        speaker_id: str,
        resource_id: str = "seed-icl-2.0",
        is_postpaid_custom: bool = False,
        confirmed_for_production: bool = True,
        demo_audio_path: str = "",
    ) -> dict:
        self._validate_alias(alias)
        cleaned_speaker = (speaker_id or "").strip()
        if not cleaned_speaker:
            raise ValueError("speaker_id 不能为空")
        data = self.load_all()
        existing_key = self._find_key_case_insensitive(data, alias)
        if existing_key and existing_key != alias:
            del data[existing_key]
        entry = {
            "alias": alias,
            "speaker_id": cleaned_speaker,
            "resource_id": (resource_id or "").strip() or "seed-icl-2.0",
            "is_postpaid_custom": is_postpaid_custom,
            "confirmed_for_production": confirmed_for_production,
            "demo_audio_path": demo_audio_path,
        }
        data[alias] = entry
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return entry

    def confirm(self, alias: str) -> dict:
        data = self.load_all()
        matched_key = self._find_key_case_insensitive(data, alias)
        if matched_key is None:
            raise KeyError(f"未找到个人克隆音色档案: {alias}")
        data[matched_key]["confirmed_for_production"] = True
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return data[matched_key]

    def get(self, alias: str, data: Optional[Dict[str, dict]] = None) -> Optional[dict]:
        entries = data if data is not None else self.load_all()
        matched_key = self._find_key_case_insensitive(entries, alias)
        return entries[matched_key] if matched_key is not None else None

    def find_by_speaker_id(
        self,
        speaker_id: str,
        data: Optional[Dict[str, dict]] = None,
    ) -> Optional[dict]:
        target = (speaker_id or "").strip()
        if not target:
            return None
        entries = data if data is not None else self.load_all()
        first_match: Optional[dict] = None
        for entry in entries.values():
            if entry.get("speaker_id") == target:
                if entry.get("is_postpaid_custom") and not entry.get("confirmed_for_production"):
                    return entry
                if first_match is None:
                    first_match = entry
        return first_match


@dataclass
class FactoryConfig:
    root_dir: Path
    env: Dict[str, str]
    registry: VoiceRegistry

    @classmethod
    def from_root(cls, root_dir: Optional[Path] = None) -> "FactoryConfig":
        root = (Path(root_dir) if root_dir is not None else Path(__file__).resolve().parent.parent).resolve()
        merged = dict(parse_dotenv(root / ".env"))
        for k, v in os.environ.items():
            if k.startswith(("VOLC_", "EDGE_", "VIDEO_FACTORY_", "LLM_", "DASHSCOPE_", "QWEN_", "EVAL_")) and v.strip():
                merged[k] = v
        return cls(
            root_dir=root,
            env=merged,
            registry=VoiceRegistry(root / "voices" / "profiles.json"),
        )

    def get(self, key: str, default: str = "") -> str:
        val = self.env.get(key)
        if val is None:
            return default
        cleaned = val.strip()
        return cleaned if cleaned else default

    def _finalize_volcengine_voice(
        self,
        resolved_profile: str,
        voice: str,
        explicit_resource_id: str,
        entries: Dict[str, dict],
        fallback_entry: Optional[dict] = None,
        is_clone: bool = False,
    ) -> ResolvedVoice:
        matched_entry = self.registry.find_by_speaker_id(voice, data=entries)
        if matched_entry is None and fallback_entry and fallback_entry.get("speaker_id") == voice:
            matched_entry = fallback_entry

        if (
            matched_entry
            and matched_entry.get("is_postpaid_custom")
            and not matched_entry.get("confirmed_for_production")
        ):
            raise PermissionError(
                f"克隆音色 '{matched_entry['alias']}' 为后付费自定义音色，尚未确认激活。"
                f"请先试听 {matched_entry.get('demo_audio_path') or '试听样音'}，"
                f"满意后运行 `python3 -m factory.cli confirm-voice --alias {matched_entry['alias']}` 再正式合成。"
            )

        res_id = explicit_resource_id
        if not res_id:
            if matched_entry or is_clone or voice.startswith(("S_", "ICL_")):
                entry_res = (matched_entry.get("resource_id") or "").strip() if matched_entry else ""
                res_id = entry_res or self.get("VOLC_CLONE_RESOURCE_ID", "seed-icl-2.0")
            else:
                res_id = self.get("VOLC_RESOURCE_ID", "seed-tts-2.0")

        return ResolvedVoice(
            profile=resolved_profile,
            provider="volcengine",
            voice=voice,
            resource_id=res_id,
        )

    def resolve_voice(
        self,
        profile: str = "free",
        explicit_provider: str = "",
        explicit_voice: str = "",
        explicit_resource_id: str = "",
    ) -> ResolvedVoice:
        provider_override = (explicit_provider or "").strip().lower()
        voice_override = (explicit_voice or "").strip()
        res_override = (explicit_resource_id or "").strip()
        raw_profile = (profile or "free").strip()
        norm = raw_profile.lower()

        if provider_override:
            if provider_override == "edge":
                voice = voice_override or self.get("EDGE_DEFAULT_VOICE", "zh-CN-YunxiNeural")
                return ResolvedVoice(
                    profile=profile,
                    provider="edge",
                    voice=voice,
                    resource_id=res_override,
                )
            if provider_override == "macos_say":
                voice = voice_override or "Tingting"
                return ResolvedVoice(
                    profile=profile,
                    provider="macos_say",
                    voice=voice,
                    resource_id=res_override,
                )
            if provider_override == "kokoro":
                voice = voice_override or self.get("KOKORO_DEFAULT_VOICE", "zm_yunjian")
                return ResolvedVoice(
                    profile=profile,
                    provider="kokoro",
                    voice=voice,
                    resource_id=res_override,
                )
            if provider_override == "qwen":
                voice = voice_override or self.get("QWEN_TTS_VOICE", "Ethan")
                model = res_override or self.get("QWEN_TTS_MODEL", "qwen3-tts-flash")
                return ResolvedVoice(
                    profile=profile,
                    provider="qwen",
                    voice=voice,
                    resource_id=model,
                )
            if provider_override == "volcengine":
                entries = self.registry.load_all()
                profile_entry = self.registry.get(raw_profile, data=entries)
                is_clone = False
                if voice_override:
                    voice = voice_override
                elif profile_entry:
                    voice = profile_entry["speaker_id"]
                    is_clone = True
                elif norm == "my-voice" and self.get("VOLC_CLONE_SPEAKER_ID", ""):
                    voice = self.get("VOLC_CLONE_SPEAKER_ID", "")
                    is_clone = True
                else:
                    voice = self.get("VOLC_DEFAULT_SPEAKER", "zh_female_vv_uranus_bigtts")
                return self._finalize_volcengine_voice(
                    resolved_profile=profile,
                    voice=voice,
                    explicit_resource_id=res_override,
                    entries=entries,
                    fallback_entry=profile_entry if not voice_override else None,
                    is_clone=is_clone,
                )
            return ResolvedVoice(
                profile=profile,
                provider=provider_override,
                voice=voice_override,
                resource_id=res_override,
            )

        if norm in ("free", "edge"):
            return ResolvedVoice(
                profile="free",
                provider="edge",
                voice=voice_override or self.get("EDGE_DEFAULT_VOICE", "zh-CN-YunxiNeural"),
            )
        if norm in ("draft", "say", "macos_say"):
            return ResolvedVoice(
                profile="draft",
                provider="macos_say",
                voice=voice_override or "Tingting",
            )
        if norm in ("local-hd", "kokoro"):
            return ResolvedVoice(
                profile="local-hd",
                provider="kokoro",
                voice=voice_override or self.get("KOKORO_DEFAULT_VOICE", "zm_yunjian"),
            )
        if norm in ("qwen", "qwen-tts", "bailian", "dashscope"):
            voice = voice_override or self.get("QWEN_TTS_VOICE", "Ethan")
            model = res_override or self.get("QWEN_TTS_MODEL", "qwen3-tts-flash")
            return ResolvedVoice(
                profile="qwen",
                provider="qwen",
                voice=voice,
                resource_id=model,
            )

        entries = self.registry.load_all()

        if norm in ("pro", "volcengine", "doubao"):
            voice = voice_override or self.get("VOLC_DEFAULT_SPEAKER", "zh_female_vv_uranus_bigtts")
            return self._finalize_volcengine_voice(
                resolved_profile="pro",
                voice=voice,
                explicit_resource_id=res_override,
                entries=entries,
            )

        entry = self.registry.get(raw_profile, data=entries)
        if entry:
            if entry.get("is_postpaid_custom") and not entry.get("confirmed_for_production"):
                raise PermissionError(
                    f"克隆音色 '{entry['alias']}' 为后付费自定义音色，尚未确认激活。"
                    f"请先试听 {entry.get('demo_audio_path') or '试听样音'}，"
                    f"满意后运行 `python3 -m factory.cli confirm-voice --alias {entry['alias']}` 再正式合成。"
                )
            voice = voice_override or entry["speaker_id"]
            return self._finalize_volcengine_voice(
                resolved_profile=norm,
                voice=voice,
                explicit_resource_id=res_override,
                entries=entries,
                fallback_entry=entry if not voice_override else None,
                is_clone=not voice_override or norm == "my-voice",
            )

        env_clone = voice_override or self.get("VOLC_CLONE_SPEAKER_ID", "")
        if norm == "my-voice" and env_clone:
            return self._finalize_volcengine_voice(
                resolved_profile="my-voice",
                voice=env_clone,
                explicit_resource_id=res_override,
                entries=entries,
                is_clone=True,
            )

        raise ValueError(
            f"未知或未配置的语音档位 '{profile}'。可选: free | draft | local-hd | qwen | pro | my-voice（需先运行 clone-voice 或配置 VOLC_CLONE_SPEAKER_ID）。"
        )
