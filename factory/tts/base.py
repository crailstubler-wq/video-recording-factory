from __future__ import annotations

import hashlib
import fcntl
import json
import math
import os
import re
import struct
import subprocess
import uuid
import wave
from abc import ABC, abstractmethod
from pathlib import Path

from factory.config import ResolvedVoice

SAMPLE_RATE = 24000
SPEAKABLE_CHAR_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbfA-Za-z0-9]")


def is_valid_wav(path: Path) -> bool:
    """Check format and ensure the declared audio frames are actually present."""
    try:
        with wave.open(str(path), "rb") as wf:
            if (wf.getnchannels(), wf.getsampwidth(), wf.getframerate(), wf.getcomptype()) != (1, 2, SAMPLE_RATE, "NONE"):
                return False
            frames = wf.getnframes()
            if frames <= 0:
                return False
            remaining = frames
            while remaining:
                chunk = wf.readframes(min(remaining, 65536))
                if not chunk or len(chunk) % 2:
                    return False
                remaining -= len(chunk) // 2
            return True
    except (OSError, EOFError, wave.Error, ValueError):
        return False


def convert_media_to_24k_mono_wav(src_path: Path, dst_wav: Path) -> Path:
    src_path = Path(src_path)
    dst_wav = Path(dst_wav)
    dst_wav.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(src_path),
            "-ar",
            str(SAMPLE_RATE),
            "-ac",
            "1",
            "-sample_fmt",
            "s16",
            str(dst_wav),
        ],
        check=True,
        timeout=60,
    )
    trim_wav_edges_inplace(dst_wav)
    return dst_wav


def write_pcm16_to_wav(pcm_bytes: bytes, dst_wav: Path, trim: bool = True) -> Path:
    dst_wav = Path(dst_wav)
    dst_wav.parent.mkdir(parents=True, exist_ok=True)
    if len(pcm_bytes) % 2 == 1:
        pcm_bytes = pcm_bytes[:-1]
    if trim and len(pcm_bytes) > 0:
        pcm_bytes = trim_pcm16_silence(pcm_bytes)
    with wave.open(str(dst_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm_bytes)
    return dst_wav


def timestamp_sidecar_path(wav_path: Path) -> Path:
    return Path(wav_path).with_suffix(".ts.json")


def write_word_timestamps(wav_path: Path, words: list[dict]) -> None:
    if not words:
        return
    sidecar = timestamp_sidecar_path(wav_path)
    tmp = sidecar.with_suffix(".tmp.json")
    try:
        tmp.write_text(json.dumps(words, ensure_ascii=False), encoding="utf-8")
        tmp.replace(sidecar)
    finally:
        tmp.unlink(missing_ok=True)


def read_word_timestamps(wav_path: Path) -> list[dict] | None:
    sidecar = timestamp_sidecar_path(wav_path)
    if not sidecar.is_file():
        return None
    try:
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        if isinstance(data, list) and data and all(isinstance(x, dict) and "end_ms" in x for x in data):
            return data
    except (OSError, ValueError):
        return None
    return None


def trim_pcm16_silence_with_offset(
    pcm_bytes: bytes,
    threshold: int = 180,
    keep_pad_ms: int = 45,
) -> tuple[bytes, int]:
    count = len(pcm_bytes) // 2
    if count == 0:
        return b"", 0
    aligned = pcm_bytes[: count * 2]
    samples = struct.unpack(f"<{count}h", aligned)
    first = 0
    while first < count and abs(samples[first]) < threshold:
        first += 1
    if first == count:
        return aligned, 0
    last = count - 1
    while last > first and abs(samples[last]) < threshold:
        last -= 1
    pad = int(SAMPLE_RATE * (keep_pad_ms / 1000.0))
    start = max(0, first - pad)
    end = min(count, last + 1 + pad)
    return struct.pack(f"<{end - start}h", *samples[start:end]), start


def trim_pcm16_silence(pcm_bytes: bytes, threshold: int = 180, keep_pad_ms: int = 45) -> bytes:
    trimmed, _ = trim_pcm16_silence_with_offset(pcm_bytes, threshold=threshold, keep_pad_ms=keep_pad_ms)
    return trimmed


def trim_wav_edges_inplace(wav_path: Path) -> None:
    wav_path = Path(wav_path)
    with wave.open(str(wav_path), "rb") as wf:
        if wf.getnchannels() != 1 or wf.getsampwidth() != 2 or wf.getframerate() != SAMPLE_RATE:
            return
        raw = wf.readframes(wf.getnframes())
    write_pcm16_to_wav(raw, wav_path, trim=True)


class TTSProvider(ABC):
    supports_whole_line_alignment: bool = False

    def __init__(self, cache_dir: Path, voice: ResolvedVoice, speed: float = 1.0) -> None:
        if not math.isfinite(speed) or speed <= 0:
            raise ValueError(f"TTS speed must be a finite positive number, got {speed}")
        self.cache_dir = Path(cache_dir)
        self.voice = voice
        self.speed = float(speed)
        self.fallback_events: list[dict] = []
        self.last_used_voice: tuple[str, str] | None = None
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def __enter__(self) -> "TTSProvider":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def cache_path_for(self, text: str) -> Path:
        key = json.dumps([self.voice.provider, self.voice.resource_id, self.voice.voice, self.speed.hex(), text.strip()], ensure_ascii=False)
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
        return self.cache_dir / f"{digest}.wav"

    def synthesize(self, text: str) -> Path:
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("TTS text cannot be empty")
        target = self.cache_path_for(cleaned)
        # Keep lock files: deleting one while another process waits can split the lock.
        with target.with_suffix(".lock").open("a+b") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            if is_valid_wav(target):
                self.last_used_voice = (self.voice.provider, self.voice.voice)
                return target
            tmp_out = target.with_name(f"{target.stem}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp.wav")
            try:
                if not SPEAKABLE_CHAR_RE.search(cleaned):
                    # Pure punctuation / non-speakable text (e.g. orphan quote "”"):
                    # emit a short 120ms silent WAV instead of crashing cloud TTS APIs.
                    silent_samples = SAMPLE_RATE * 120 // 1000
                    write_pcm16_to_wav(b"\x00\x00" * silent_samples, tmp_out, trim=False)
                else:
                    self._synthesize_to_wav(cleaned, tmp_out)
                if not is_valid_wav(tmp_out):
                    raise RuntimeError(f"TTS provider produced empty or invalid WAV output for: {cleaned[:32]}")
                tmp_sidecar = timestamp_sidecar_path(tmp_out)
                if tmp_sidecar.is_file():
                    tmp_sidecar.replace(timestamp_sidecar_path(target))
                tmp_out.replace(target)
                self.last_used_voice = (self.voice.provider, self.voice.voice)
            finally:
                tmp_out.unlink(missing_ok=True)
                timestamp_sidecar_path(tmp_out).unlink(missing_ok=True)
        return target

    @abstractmethod
    def _synthesize_to_wav(self, text: str, dst_wav: Path) -> None:
        raise NotImplementedError

    def close(self) -> None:
        pass
