from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional


def parse_dotenv(dotenv_path: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    dotenv_path = Path(dotenv_path)
    if not dotenv_path.exists():
        return values
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        cleaned_val = val.strip()
        if len(cleaned_val) >= 2 and (
            (cleaned_val[0] == '"' and cleaned_val[-1] == '"')
            or (cleaned_val[0] == "'" and cleaned_val[-1] == "'")
        ):
            cleaned_val = cleaned_val[1:-1]
        values[key.strip()] = cleaned_val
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

    def register(
        self,
        alias: str,
        speaker_id: str,
        resource_id: str = "seed-icl-2.0",
        is_postpaid_custom: bool = False,
        confirmed_for_production: bool = True,
        demo_audio_path: str = "",
    ) -> dict:
        data = self.load_all()
        entry = {
            "alias": alias,
            "speaker_id": speaker_id,
            "resource_id": resource_id,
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
        if alias not in data:
            raise KeyError(f"未找到个人克隆音色档案: {alias}")
        data[alias]["confirmed_for_production"] = True
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return data[alias]

    def get(self, alias: str) -> Optional[dict]:
        return self.load_all().get(alias)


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
            if k.startswith(("VOLC_", "EDGE_", "VIDEO_FACTORY_")):
                merged[k] = v
        return cls(
            root_dir=root,
            env=merged,
            registry=VoiceRegistry(root / "voices" / "profiles.json"),
        )

    def get(self, key: str, default: str = "") -> str:
        return self.env.get(key, default)

    def resolve_voice(
        self,
        profile: str = "free",
        explicit_provider: str = "",
        explicit_voice: str = "",
        explicit_resource_id: str = "",
    ) -> ResolvedVoice:
        if explicit_provider:
            provider = explicit_provider
            voice = explicit_voice
            res_id = explicit_resource_id
            if provider == "edge" and not voice:
                voice = self.get("EDGE_DEFAULT_VOICE", "zh-CN-YunxiNeural")
            elif provider == "macos_say" and not voice:
                voice = "Tingting"
            elif provider == "volcengine":
                if not voice:
                    voice = self.get("VOLC_DEFAULT_SPEAKER", "zh_female_vv_uranus_bigtts")
                if not res_id:
                    res_id = (
                        self.get("VOLC_CLONE_RESOURCE_ID", "seed-icl-2.0")
                        if voice.startswith(("S_", "ICL_"))
                        else self.get("VOLC_RESOURCE_ID", "seed-tts-2.0")
                    )
            return ResolvedVoice(profile=profile, provider=provider, voice=voice, resource_id=res_id)

        raw_profile = (profile or "free").strip()
        norm = raw_profile.lower()
        if norm in ("free", "edge"):
            return ResolvedVoice(
                profile="free",
                provider="edge",
                voice=explicit_voice or self.get("EDGE_DEFAULT_VOICE", "zh-CN-YunxiNeural"),
            )
        if norm in ("draft", "say", "macos_say"):
            return ResolvedVoice(
                profile="draft",
                provider="macos_say",
                voice=explicit_voice or "Tingting",
            )
        if norm in ("pro", "volcengine", "doubao"):
            return ResolvedVoice(
                profile="pro",
                provider="volcengine",
                voice=explicit_voice or self.get("VOLC_DEFAULT_SPEAKER", "zh_female_vv_uranus_bigtts"),
                resource_id=explicit_resource_id or self.get("VOLC_RESOURCE_ID", "seed-tts-2.0"),
            )

        entry = self.registry.get(raw_profile) or self.registry.get(norm) or self.registry.get("my-voice")
        if entry and (norm == "my-voice" or entry["alias"].lower() == norm):
            if entry.get("is_postpaid_custom") and not entry.get("confirmed_for_production"):
                raise PermissionError(
                    f"克隆音色 '{entry['alias']}' 为后付费自定义音色，尚未确认激活。"
                    f"请先试听 {entry.get('demo_audio_path') or '试听样音'}，"
                    f"满意后运行 `python3 -m factory.cli confirm-voice --alias {entry['alias']}` 再正式合成。"
                )
            return ResolvedVoice(
                profile=norm,
                provider="volcengine",
                voice=explicit_voice or entry["speaker_id"],
                resource_id=explicit_resource_id or entry.get("resource_id", "seed-icl-2.0"),
            )

        env_clone = explicit_voice or self.get("VOLC_CLONE_SPEAKER_ID", "")
        if norm == "my-voice" and env_clone:
            return ResolvedVoice(
                profile="my-voice",
                provider="volcengine",
                voice=env_clone,
                resource_id=explicit_resource_id or self.get("VOLC_CLONE_RESOURCE_ID", "seed-icl-2.0"),
            )

        raise ValueError(
            f"未知或未配置的语音档位 '{profile}'。可选: free | draft | pro | my-voice（需先运行 clone-voice 或配置 VOLC_CLONE_SPEAKER_ID）。"
        )
