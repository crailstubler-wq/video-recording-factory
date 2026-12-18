from __future__ import annotations

import subprocess
import tempfile
import time
from pathlib import Path

from factory.tts.base import TTSProvider, convert_media_to_24k_mono_wav


class EdgeTTSProvider(TTSProvider):
    """Zero-cost, no-API-key Microsoft Edge Neural TTS provider."""

    def _synthesize_to_wav(self, text: str, dst_wav: Path) -> None:
        pct = int(round((self.speed - 1.0) * 100))
        rate_str = f"{pct:+d}%"
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                with tempfile.TemporaryDirectory() as tmp:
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
                    convert_media_to_24k_mono_wav(mp3_path, dst_wav)
                    return
            except Exception as exc:
                last_err = exc
                if attempt < 2:
                    time.sleep(1.2 * (2**attempt))
        raise RuntimeError(f"edge-tts 合成失败（已重试 3 次）: {last_err}")
