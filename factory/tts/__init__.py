from __future__ import annotations

from pathlib import Path

from factory.config import FactoryConfig
from factory.tts.base import TTSProvider
from factory.tts.edge import EdgeTTSProvider
from factory.tts.kokoro import KokoroTTSProvider
from factory.tts.macos_say import MacOSSayProvider
from factory.tts.qwen import QwenTTSProvider
from factory.tts.volcengine import VolcengineTTSProvider

__all__ = [
    "TTSProvider",
    "EdgeTTSProvider",
    "KokoroTTSProvider",
    "MacOSSayProvider",
    "QwenTTSProvider",
    "VolcengineTTSProvider",
    "create_tts_provider",
]


def create_tts_provider(
    config: FactoryConfig,
    cache_dir: Path,
    profile: str = "free",
    explicit_provider: str = "",
    explicit_voice: str = "",
    explicit_resource_id: str = "",
    speed: float = 1.0,
) -> TTSProvider:
    resolved = config.resolve_voice(
        profile=profile,
        explicit_provider=explicit_provider,
        explicit_voice=explicit_voice,
        explicit_resource_id=explicit_resource_id,
    )
    if resolved.provider == "edge":
        return EdgeTTSProvider(cache_dir=cache_dir, voice=resolved, speed=speed)
    if resolved.provider == "macos_say":
        return MacOSSayProvider(cache_dir=cache_dir, voice=resolved, speed=speed)
    if resolved.provider == "kokoro":
        return KokoroTTSProvider(cache_dir=cache_dir, voice=resolved, speed=speed, config=config)
    if resolved.provider == "qwen":
        return QwenTTSProvider(cache_dir=cache_dir, voice=resolved, speed=speed, config=config)
    if resolved.provider == "volcengine":
        return VolcengineTTSProvider(cache_dir=cache_dir, voice=resolved, speed=speed, config=config)
    raise ValueError(f"不支持的 TTS Provider: {resolved.provider}")
