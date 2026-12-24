from __future__ import annotations

import subprocess
import re
import sys
import tempfile
import time
from pathlib import Path

from factory.config import ResolvedVoice
from factory.tts.base import TTSProvider, convert_media_to_24k_mono_wav
from factory.tts.macos_say import MacOSSayProvider


class _EdgeSynthesisError(RuntimeError):
    pass


def _diagnostic(exc: Exception) -> str:
    """Extract useful stderr facts without printing URLs, headers or credentials."""
    if isinstance(exc, subprocess.CalledProcessError):
        stderr = exc.stderr or b""
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        names = re.findall(r"(?m)^(?:[\w.]+\.)?([\w]*(?:Error|Exception))(?::|$)", stderr)
        status = re.search(r"\b([45]\d\d), message=", stderr)
        details = [f"退出码 {exc.returncode}"]
        if names:
            details.append(names[-1])
        if status:
            details.append(f"HTTP {status.group(1)}")
        return "; ".join(details)
    if isinstance(exc, subprocess.TimeoutExpired):
        return "请求超时"
    if isinstance(exc, FileNotFoundError):
        return "找不到 edge-tts 命令"
    return type(exc).__name__


class EdgeTTSProvider(TTSProvider):
    """Zero-cost, no-API-key Microsoft Edge Neural TTS provider."""

    def __init__(self, cache_dir: Path, voice: ResolvedVoice, speed: float = 1.0) -> None:
        super().__init__(cache_dir, voice, speed)
        self._edge_failure: str | None = None

    def synthesize(self, text: str) -> Path:
        if self._edge_failure is None:
            try:
                out = super().synthesize(text)
                self.last_used_voice = (self.voice.provider, self.voice.voice)
                return out
            except _EdgeSynthesisError as exc:
                if sys.platform != "darwin":
                    raise
                self._edge_failure = str(exc)
        print(f"{self._edge_failure}；本实例使用 macOS 本机免费语音 Tingting（音色不同，不再重试 Edge）。", file=sys.stderr)
        fallback_voice = ResolvedVoice(profile="draft", provider="macos_say", voice="Tingting")
        fallback = MacOSSayProvider(
            cache_dir=self.cache_dir,
            voice=fallback_voice,
            speed=self.speed,
        )
        try:
            out = fallback.synthesize(text)
        except Exception as fallback_exc:
            raise RuntimeError(f"{self._edge_failure}；macOS 本机语音降级也失败：{type(fallback_exc).__name__}") from None
        self.last_used_voice = (fallback_voice.provider, fallback_voice.voice)
        self.fallback_events.append(
            {
                "requested_provider": self.voice.provider,
                "requested_voice": self.voice.voice,
                "actual_provider": fallback_voice.provider,
                "actual_voice": fallback_voice.voice,
                "reason": self._edge_failure or "",
                "text_preview": text.strip()[:40],
            }
        )
        return out

    def _synthesize_to_wav(self, text: str, dst_wav: Path) -> None:
        pct = int(round((self.speed - 1.0) * 100))
        rate_str = f"{pct:+d}%"
        last_err: Exception | None = None
        with tempfile.TemporaryDirectory() as tmp:
            for attempt in range(3):
                try:
                    txt_path = Path(tmp) / "input.txt"
                    txt_path.write_text(text, encoding="utf-8")
                    mp3_path = Path(tmp) / "edge.mp3"
                    subprocess.run(
                        [
                            "edge-tts",
                            "--voice",
                            self.voice.voice or "zh-CN-YunxiNeural",
                            f"--rate={rate_str}",
                            "--file",
                            str(txt_path),
                            "--write-media",
                            str(mp3_path),
                        ],
                        check=True,
                        capture_output=True,
                        timeout=45,
                    )
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError) as exc:
                    last_err = exc
                    if attempt < 2:
                        time.sleep(1.2 * (2**attempt))
                else:
                    convert_media_to_24k_mono_wav(mp3_path, dst_wav)
                    return
        raise _EdgeSynthesisError(f"edge-tts 合成失败（尝试 3 次）：{_diagnostic(last_err)}") from None
