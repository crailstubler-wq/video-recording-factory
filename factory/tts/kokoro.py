from __future__ import annotations

import importlib
import struct
from pathlib import Path
from typing import Optional, Tuple

from factory.config import FactoryConfig, ResolvedVoice
from factory.tts.base import SAMPLE_RATE, TTSProvider, write_pcm16_to_wav

DEFAULT_KOKORO_VOICE = "zm_yunjian"


def find_kokoro_assets(root_dir: Path, override_dir: str = "") -> Optional[Tuple[Path, Path]]:
    """Locate local Kokoro-82M ONNX model and voices binary if installed."""
    candidates = []
    if override_dir:
        candidates.append(Path(override_dir).expanduser())
    candidates.append(Path(root_dir) / "voices" / "kokoro")

    model_names = ("kokoro-v1.1-zh.onnx", "kokoro-v1.0.onnx", "kokoro.onnx")
    voice_names = ("voices-v1.1-zh.bin", "voices-v1.0.bin", "voices.bin")

    for base in candidates:
        if not base.is_dir():
            continue
        model_path = next((base / m for m in model_names if (base / m).is_file()), None)
        voices_path = next((base / v for v in voice_names if (base / v).is_file()), None)
        if model_path and voices_path:
            return model_path, voices_path
    return None


def is_kokoro_ready(root_dir: Path, override_dir: str = "") -> bool:
    try:
        importlib.import_module("kokoro_onnx")
    except ImportError:
        return False
    return find_kokoro_assets(root_dir, override_dir) is not None


class KokoroTTSProvider(TTSProvider):
    """Zero-cost local offline neural TTS powered by Kokoro-82M ONNX (~300MB RAM on Apple Silicon)."""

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
        self._engine = None

    def _get_engine(self):
        if self._engine is not None:
            return self._engine
        try:
            kokoro_mod = importlib.import_module("kokoro_onnx")
        except ImportError as exc:
            raise RuntimeError(
                "未安装 `kokoro-onnx` 依赖。请运行 `python3 -m pip install kokoro-onnx`，"
                "并将 Kokoro-82M 模型文件放入 `voices/kokoro/` 目录后即可免费离线使用。"
            ) from exc

        assets = find_kokoro_assets(self.config.root_dir, self.config.get("KOKORO_MODEL_DIR", ""))
        if not assets:
            target_dir = self.config.root_dir / "voices" / "kokoro"
            raise RuntimeError(
                f"未检测到本地 Kokoro-82M 模型权重。请将 `kokoro-v1.1-zh.onnx` 与 `voices-v1.1-zh.bin` "
                f"放入 `{target_dir}`（或通过 `.env` 的 `KOKORO_MODEL_DIR` 指定路径）。"
            )
        model_path, voices_path = assets
        self._engine = kokoro_mod.Kokoro(str(model_path), str(voices_path))
        return self._engine

    def _synthesize_to_wav(self, text: str, dst_wav: Path) -> None:
        engine = self._get_engine()
        voice_name = self.voice.voice or DEFAULT_KOKORO_VOICE
        lang = "cmn" if any("\u4e00" <= ch <= "\u9fff" for ch in text) else "en-us"
        samples, sr = engine.create(text, voice=voice_name, speed=self.speed, lang=lang)
        if not len(samples):
            raise RuntimeError("Kokoro-82M 本地合成返回空音频")

        # Convert float32 [-1.0, 1.0] samples to 16-bit PCM; resample via linear interp if sr != 24000
        float_list = list(samples)
        if int(sr) != SAMPLE_RATE and int(sr) > 0:
            ratio = int(sr) / float(SAMPLE_RATE)
            out_len = max(1, int(round(len(float_list) / ratio)))
            resampled = []
            last_idx = len(float_list) - 1
            for i in range(out_len):
                pos = i * ratio
                lo = min(last_idx, int(pos))
                hi = min(last_idx, lo + 1)
                frac = pos - lo
                resampled.append(float_list[lo] * (1.0 - frac) + float_list[hi] * frac)
            float_list = resampled

        pcm16 = [max(-32768, min(32767, int(round(float(x) * 32767.0)))) for x in float_list]
        raw_bytes = struct.pack(f"<{len(pcm16)}h", *pcm16)
        write_pcm16_to_wav(raw_bytes, dst_wav, trim=True)
