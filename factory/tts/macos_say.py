from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from factory.tts.base import TTSProvider, convert_media_to_24k_mono_wav


class MacOSSayProvider(TTSProvider):
    """Zero-cost offline macOS system TTS for fast drafts and offline verification."""

    def _synthesize_to_wav(self, text: str, dst_wav: Path) -> None:
        wpm = max(120, min(320, int(round(185 * self.speed))))
        with tempfile.TemporaryDirectory() as tmp:
            txt_path = Path(tmp) / "input.txt"
            txt_path.write_text(text, encoding="utf-8")
            aiff = Path(tmp) / "speech.aiff"
            base_cmd = ["/usr/bin/say", "-r", str(wpm), "-o", str(aiff), "-f", str(txt_path)]
            if self.voice.voice:
                res = subprocess.run(
                    [
                        "/usr/bin/say",
                        "-r",
                        str(wpm),
                        "-v",
                        self.voice.voice,
                        "-o",
                        str(aiff),
                        "-f",
                        str(txt_path),
                    ],
                    capture_output=True,
                    timeout=60,
                )
                if res.returncode != 0:
                    subprocess.run(base_cmd, check=True, capture_output=True, timeout=60)
            else:
                subprocess.run(base_cmd, check=True, capture_output=True, timeout=60)
            convert_media_to_24k_mono_wav(aiff, dst_wav)
