from __future__ import annotations

import array
import math
import os
import random
import struct
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import List, Optional, Tuple

from factory.schema import TimelineManifest

SAMPLE_RATE = 24000
BGM_PRESETS = ("none", "warm-piano", "tech-pulse", "minimal-doc")
_MAX_SFX_PEAK = 0.11  # <= -19 dBFS (strictly below -18 dBFS target)


def _atomic_write_wav(dst_wav: Path, samples: array.array) -> Path:
    dst_wav = Path(dst_wav)
    dst_wav.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{dst_wav.name}.", suffix=".tmp.wav", dir=dst_wav.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            with wave.open(fh, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(SAMPLE_RATE)
                wf.writeframes(samples.tobytes())
        os.replace(tmp, dst_wav)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return dst_wav


def _floats_to_pcm16(buf: List[float], target_peak: float = 0.34) -> array.array:
    peak = 0.0
    for v in buf:
        if not math.isfinite(v):
            continue
        av = abs(v)
        if av > peak:
            peak = av
    gain = (target_peak / peak) if peak > 1e-6 else 0.0
    out = array.array("h")
    for v in buf:
        sv = (v * gain) if math.isfinite(v) else 0.0
        if sv > 0.95:
            sv = 0.95
        elif sv < -0.95:
            sv = -0.95
        out.append(int(round(sv * 32767.0)))
    return out


def _one_pole_lowpass(buf: List[float], cutoff_hz: float, sr: int = SAMPLE_RATE) -> List[float]:
    if not buf:
        return buf
    rc = 1.0 / (2.0 * math.pi * max(40.0, cutoff_hz))
    dt = 1.0 / sr
    alpha = dt / (rc + dt)
    out = [0.0] * len(buf)
    prev = 0.0
    for i, x in enumerate(buf):
        if not math.isfinite(x):
            x = 0.0
        prev = prev + alpha * (x - prev)
        out[i] = prev
    return out


def _apply_simple_room_tail(buf: List[float], delays_ms: Tuple[Tuple[float, float], ...]) -> List[float]:
    n = len(buf)
    if n == 0:
        return buf
    out = list(buf)
    for delay_ms, gain in delays_ms:
        d = int(round(SAMPLE_RATE * delay_ms / 1000.0))
        if d <= 0 or d >= n:
            continue
        # Wrap around modulo n so looped beds stay seamless across boundaries.
        for i in range(n):
            out[i] += buf[(i - d) % n] * gain
    return out


def _make_seamless_loop(buf: List[float], fade_ms: float = 180.0) -> List[float]:
    """Crossfade the tail into the start for click-free infinite tiling."""
    n = len(buf)
    fade = min(n // 8, int(round(SAMPLE_RATE * fade_ms / 1000.0)))
    if fade <= 1:
        return buf
    out = list(buf)
    for i in range(fade):
        t = i / float(fade)
        # Smooth cosine blend
        w_start = 0.5 - 0.5 * math.cos(math.pi * t)
        w_end = 1.0 - w_start
        tail_idx = n - fade + i
        blended = buf[i] * w_start + buf[tail_idx] * w_end
        out[i] = blended
        out[tail_idx] = buf[tail_idx] * w_start + buf[i] * w_end
    return out


def _midi_hz(midi: float) -> float:
    return 440.0 * (2.0 ** ((midi - 69.0) / 12.0))


def _synthesize_warm_piano_loop(loop_sec: float = 16.0) -> array.array:
    """Warm felt-piano/Rhodes ambient bed: Fmaj7 -> Dm7 -> Bbmaj7 -> C6/9."""
    total = int(round(SAMPLE_RATE * loop_sec))
    buf = [0.0] * total
    chords = [
        # (start_sec, duration_sec, midi notes)
        (0.0, 4.0, (53, 60, 64, 67, 69)),   # Fmaj7(9)
        (4.0, 4.0, (50, 57, 60, 64, 67)),   # Dm9
        (8.0, 4.0, (46, 53, 57, 60, 62)),   # Bbmaj9
        (12.0, 4.0, (48, 55, 60, 62, 64)),  # C6/9
    ]
    scale_t = loop_sec / 16.0
    for c_start, c_dur, notes in chords:
        for idx, note in enumerate(notes):
            freq = _midi_hz(note)
            onset = (c_start + idx * 0.14) * scale_t
            dur = (c_dur + 0.55) * scale_t
            start_i = int(round(onset * SAMPLE_RATE))
            dur_i = int(round(dur * SAMPLE_RATE))
            vel = 0.24 if idx == 0 else (0.14 if idx < 3 else 0.10)
            attack = int(round(0.045 * SAMPLE_RATE))
            release = int(round(0.45 * SAMPLE_RATE))
            decay_tau = 2.6 * scale_t
            two_pi_f = 2.0 * math.pi * freq
            for j in range(dur_i):
                t = j / SAMPLE_RATE
                if j < attack:
                    env = 0.5 - 0.5 * math.cos(math.pi * j / max(1, attack))
                else:
                    env = math.exp(-(t - 0.045) / decay_tau)
                if j >= dur_i - release:
                    rem = (dur_i - j) / float(max(1, release))
                    env *= 0.5 - 0.5 * math.cos(math.pi * max(0.0, rem))
                # Soft Rhodes/felt harmonics
                tone = (
                    math.sin(two_pi_f * t)
                    + 0.18 * math.sin(2.0 * two_pi_f * t) * math.exp(-t * 1.4)
                    + 0.04 * math.sin(3.0 * two_pi_f * t) * math.exp(-t * 2.5)
                )
                pos = (start_i + j) % total
                buf[pos] += tone * env * vel

    buf = _one_pole_lowpass(buf, 1350.0)
    buf = _apply_simple_room_tail(buf, ((125.0, 0.22), (210.0, 0.14), (330.0, 0.08)))
    buf = _make_seamless_loop(buf, 220.0)
    return _floats_to_pcm16(buf, target_peak=0.34)


def _synthesize_tech_pulse_loop(loop_sec: float = 16.0) -> array.array:
    """Clean blueprint/engineering ambient synth pad with very gentle muted pulse."""
    total = int(round(SAMPLE_RATE * loop_sec))
    buf = [0.0] * total
    chords = [
        (0.0, 4.0, (45, 52, 55, 59, 64)),   # Am9
        (4.0, 4.0, (41, 48, 52, 57, 60)),   # Fmaj7
        (8.0, 4.0, (48, 55, 59, 62, 64)),   # Cmaj9
        (12.0, 4.0, (43, 50, 55, 57, 62)),  # G6sus2
    ]
    scale_t = loop_sec / 16.0
    # Warm slow pad
    for c_start, c_dur, notes in chords:
        s_i = int(round(c_start * scale_t * SAMPLE_RATE))
        d_i = int(round(c_dur * scale_t * SAMPLE_RATE))
        fade = int(round(0.35 * scale_t * SAMPLE_RATE))
        for idx, note in enumerate(notes):
            f = _midi_hz(note)
            amp = 0.08 if idx == 0 else 0.045
            # Slight detune for subtle analog width without phase harshness
            w1 = 2.0 * math.pi * f
            w2 = 2.0 * math.pi * (f * 1.0022)
            for j in range(d_i):
                t = j / SAMPLE_RATE
                env = 1.0
                if j < fade:
                    env = 0.5 - 0.5 * math.cos(math.pi * j / max(1, fade))
                elif j > d_i - fade:
                    env = 0.5 - 0.5 * math.cos(math.pi * (d_i - j) / max(1, fade))
                val = 0.5 * (math.sin(w1 * t) + math.sin(w2 * t)) + 0.10 * math.sin(2.0 * w1 * t)
                buf[(s_i + j) % total] += val * env * amp

    # Soft muted 120 BPM pulse (gentle sub thump on quarter notes + airy pluck on off-beats)
    step_sec = 0.5 * scale_t
    num_steps = int(round(loop_sec / max(0.1, step_sec)))
    pluck_notes = (64, 67, 71, 69, 60, 64, 67, 72)
    pulse_len = int(round(0.16 * SAMPLE_RATE))
    for st in range(num_steps):
        onset = int(round(st * step_sec * SAMPLE_RATE))
        # Subtle low heartbeat on every beat
        if st % 2 == 0:
            for j in range(pulse_len):
                t = j / SAMPLE_RATE
                env = math.exp(-t * 24.0) * (1.0 - math.exp(-t * 260.0))
                f_inst = 54.0 + 38.0 * math.exp(-t * 36.0)
                buf[(onset + j) % total] += math.sin(2.0 * math.pi * f_inst * t) * env * 0.13
        # Delicate muted synth pluck
        pn = pluck_notes[st % len(pluck_notes)]
        pf = _midi_hz(pn)
        p_len = int(round(0.24 * SAMPLE_RATE))
        for j in range(p_len):
            t = j / SAMPLE_RATE
            env = math.exp(-t * 14.0) * (1.0 - math.exp(-t * 220.0))
            buf[(onset + j) % total] += math.sin(2.0 * math.pi * pf * t) * env * 0.055

    buf = _one_pole_lowpass(buf, 1750.0)
    buf = _apply_simple_room_tail(buf, ((125.0, 0.18), (250.0, 0.11)))
    buf = _make_seamless_loop(buf, 180.0)
    return _floats_to_pcm16(buf, target_peak=0.33)


def _synthesize_minimal_doc_loop(loop_sec: float = 16.0) -> array.array:
    """Airy minimalist documentary cello/drone bed with slow breath modulation."""
    total = int(round(SAMPLE_RATE * loop_sec))
    buf = [0.0] * total
    # Integer harmonic cycle frequencies relative to loop_sec so loop boundary is mathematically exact.
    sections = [
        (0.0, 8.0, (38, 45, 50, 57, 64)),  # Dsus2/Dmin9 open fifths
        (8.0, 8.0, (41, 48, 55, 57, 62)),  # F6/9 warm lift
    ]
    scale_t = loop_sec / 16.0
    for s_start, s_dur, notes in sections:
        si = int(round(s_start * scale_t * SAMPLE_RATE))
        di = int(round(s_dur * scale_t * SAMPLE_RATE))
        fade = int(round(1.4 * scale_t * SAMPLE_RATE))
        for idx, note in enumerate(notes):
            f = _midi_hz(note)
            amp = 0.10 if idx == 0 else (0.065 if idx <= 2 else 0.032)
            w = 2.0 * math.pi * f
            for j in range(di):
                t = j / SAMPLE_RATE
                global_t = (si + j) / SAMPLE_RATE
                env = 1.0
                if j < fade:
                    env = 0.5 - 0.5 * math.cos(math.pi * j / max(1, fade))
                elif j > di - fade:
                    env = 0.5 - 0.5 * math.cos(math.pi * (di - j) / max(1, fade))
                breath = 0.78 + 0.22 * math.sin(2.0 * math.pi * (global_t / loop_sec) * 2.0)
                tone = (
                    math.sin(w * t)
                    + 0.24 * math.sin(2.0 * w * t)
                    + 0.07 * math.sin(3.0 * w * t)
                )
                buf[(si + j) % total] += tone * env * breath * amp

    buf = _one_pole_lowpass(buf, 920.0)
    buf = _apply_simple_room_tail(buf, ((190.0, 0.24), (340.0, 0.16)))
    buf = _make_seamless_loop(buf, 320.0)
    return _floats_to_pcm16(buf, target_peak=0.30)


def generate_bgm_loop_wav(dst_wav: Path, preset: str, *, loop_sec: float = 16.0) -> Path:
    """Synthesize a seamless tileable 24kHz mono 16-bit PCM ambient BGM loop WAV."""
    clean = str(preset or "").strip().lower()
    if clean == "warm-piano":
        pcm = _synthesize_warm_piano_loop(loop_sec)
    elif clean == "tech-pulse":
        pcm = _synthesize_tech_pulse_loop(loop_sec)
    elif clean == "minimal-doc":
        pcm = _synthesize_minimal_doc_loop(loop_sec)
    else:
        raise ValueError(f"不支持的 BGM 预设 '{preset}'，可选: {', '.join(BGM_PRESETS)}")
    return _atomic_write_wav(dst_wav, pcm)


def ensure_bgm_loop_wav(cache_dir: Path, preset: str, *, loop_sec: float = 16.0) -> Path:
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    loop_path = cache_dir / f"bgm_loop_{preset}_{SAMPLE_RATE}hz_{int(round(loop_sec))}s.wav"
    if loop_path.is_file() and loop_path.stat().st_size > 1000:
        return loop_path
    return generate_bgm_loop_wav(loop_path, preset, loop_sec=loop_sec)


def generate_transition_sfx_wav(dst_wav: Path, style: str = "soft_click") -> Path:
    """Synthesize a subtle ~90ms micro transition SFX capped <= -18 dBFS."""
    dur_sec = 0.09
    total = int(round(SAMPLE_RATE * dur_sec))
    rng = random.Random(42 if style == "soft_click" else 1337)
    raw = [0.0] * total
    prev_noise = 0.0
    for i in range(total):
        t = i / SAMPLE_RATE
        # Smooth soft attack (6ms) + exponential decay
        attack = 0.5 - 0.5 * math.cos(math.pi * min(1.0, t / 0.006))
        body_env = attack * math.exp(-t * 48.0)
        # Warm damped wooden/bell drop (340Hz -> 165Hz)
        f_inst = 165.0 + 175.0 * math.exp(-t * 55.0)
        body = math.sin(2.0 * math.pi * f_inst * t) * body_env
        # Gentle filtered air puff
        wn = rng.uniform(-1.0, 1.0)
        prev_noise = prev_noise + 0.16 * (wn - prev_noise)
        puff_env = attack * math.exp(-t * 38.0)
        raw[i] = body * 0.72 + prev_noise * puff_env * 0.28

    raw = _one_pole_lowpass(raw, 1800.0)
    # Taper tail cleanly to zero
    tail = min(total // 4, int(round(SAMPLE_RATE * 0.015)))
    for k in range(tail):
        raw[total - tail + k] *= (tail - k - 1) / float(max(1, tail))
    pcm = _floats_to_pcm16(raw, target_peak=_MAX_SFX_PEAK)
    return _atomic_write_wav(dst_wav, pcm)


def _read_wav_pcm16(path: Path) -> array.array:
    with wave.open(str(path), "rb") as wf:
        if (wf.getnchannels(), wf.getsampwidth(), wf.getframerate(), wf.getcomptype()) != (1, 2, SAMPLE_RATE, "NONE"):
            raise ValueError(f"SFX 音频格式不符合 24kHz 16-bit Mono PCM 契约: {path}")
        data = wf.readframes(wf.getnframes())
    arr = array.array("h")
    arr.frombytes(data)
    return arr


def _wav_duration_sec(path: Path) -> float:
    with wave.open(str(path), "rb") as wf:
        return wf.getnframes() / float(wf.getframerate() or SAMPLE_RATE)


def build_sfx_track_wav(
    manifest: TimelineManifest,
    dst_wav: Path,
    *,
    sfx_wav: Path,
    sfx_volume: float = 0.85,
) -> Path:
    """Stream-mix subtle transition micro-SFX at `sc.start_sample` for scenes[1:] in O(1) memory."""
    dst_wav = Path(dst_wav)
    dst_wav.parent.mkdir(parents=True, exist_ok=True)
    sfx_samples = _read_wav_pcm16(sfx_wav)
    sfx_len = len(sfx_samples)
    total = int(manifest.total_samples)
    offsets = [int(sc.start_sample) for sc in manifest.scenes[1:] if 0 <= int(sc.start_sample) < total]
    gain = max(0.0, min(1.0, float(sfx_volume)))

    chunk_size = 65536
    fd, tmp = tempfile.mkstemp(prefix=f".{dst_wav.name}.", suffix=".tmp.wav", dir=dst_wav.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            with wave.open(fh, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(SAMPLE_RATE)
                for c_start in range(0, total, chunk_size):
                    c_end = min(total, c_start + chunk_size)
                    length = c_end - c_start
                    chunk = array.array("h", [0]) * length
                    for off in offsets:
                        h_start = max(c_start, off)
                        h_end = min(c_end, off + sfx_len)
                        if h_start >= h_end:
                            continue
                        for pos in range(h_start, h_end):
                            val = chunk[pos - c_start] + int(round(sfx_samples[pos - off] * gain))
                            if val > 32767:
                                val = 32767
                            elif val < -32767:
                                val = -32767
                            chunk[pos - c_start] = val
                    wf.writeframes(chunk.tobytes())
        os.replace(tmp, dst_wav)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return dst_wav


def _encode_with_loudnorm_fallback(
    cmd_prefix: List[str],
    filter_graph: str,
    mixed_label: str,
    out_m4a: Path,
    *,
    max_duration_sec: Optional[float] = None,
) -> Path:
    out_m4a.parent.mkdir(parents=True, exist_ok=True)
    trim_tail = f",atrim=0:{max_duration_sec:.6f},asetpts=PTS-STARTPTS" if max_duration_sec else ""
    with_norm = (
        cmd_prefix
        + [
            "-filter_complex",
            f"{filter_graph};{mixed_label}loudnorm=I=-16:TP=-1.5:LRA=11{trim_tail}[out]",
            "-map",
            "[out]",
            "-ar",
            "48000",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            str(out_m4a),
        ]
    )
    res = subprocess.run(with_norm, capture_output=True)
    if res.returncode != 0:
        no_norm = (
            cmd_prefix
            + [
                "-filter_complex",
                filter_graph,
                "-map",
                mixed_label,
                "-ar",
                "48000",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                str(out_m4a),
            ]
        )
        subprocess.run(no_norm, check=True)
    return out_m4a


def render_ducked_bgm_wav(
    voice_wav: Path,
    loop_wav: Path,
    dst_wav: Path,
    *,
    bgm_volume: float = 0.14,
) -> Path:
    """Render the sidechain-ducked BGM stem alone (useful for metering and QA)."""
    dur_sec = max(0.05, _wav_duration_sec(voice_wav))
    fade_in = min(0.4, dur_sec * 0.25)
    fade_out = min(0.6, dur_sec * 0.35)
    fade_out_start = max(0.0, dur_sec - fade_out)
    vol = max(0.0, min(0.5, float(bgm_volume)))
    filter_graph = (
        f"[1:a]atrim=0:{dur_sec:.6f},asetpts=PTS-STARTPTS,"
        f"volume={vol:.4f},afade=t=in:st=0:d={fade_in:.3f},"
        f"afade=t=out:st={fade_out_start:.3f}:d={fade_out:.3f}[bgm_raw];"
        f"[bgm_raw][0:a]sidechaincompress=threshold=0.015:ratio=8:attack=25:release=280:makeup=1[bgm_duck]"
    )
    dst_wav = Path(dst_wav)
    dst_wav.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(voice_wav),
            "-stream_loop",
            "-1",
            "-t",
            f"{dur_sec:.6f}",
            "-i",
            str(loop_wav),
            "-filter_complex",
            filter_graph,
            "-map",
            "[bgm_duck]",
            "-ar",
            str(SAMPLE_RATE),
            "-ac",
            "1",
            "-sample_fmt",
            "s16",
            str(dst_wav),
        ],
        check=True,
    )
    return dst_wav


def build_mixed_audio_m4a(
    voice_wav: Path,
    out_m4a: Path,
    *,
    manifest: TimelineManifest,
    work_dir: Path,
    bgm: str = "none",
    bgm_volume: float = 0.14,
    sfx: bool = False,
) -> Path:
    """Mix voice with optional sidechain-ducked procedural BGM and scene-transition micro-SFX."""
    voice_wav = Path(voice_wav)
    out_m4a = Path(out_m4a)
    work_dir = Path(work_dir)
    fx_dir = work_dir / "audio_fx"
    fx_dir.mkdir(parents=True, exist_ok=True)

    eff_bgm = str(bgm or "none").strip().lower() or "none"
    if eff_bgm not in BGM_PRESETS:
        raise ValueError(f"不支持的 BGM 预设 '{bgm}'，可选: {', '.join(BGM_PRESETS)}")
    vol = max(0.0, min(0.5, float(bgm_volume if bgm_volume is not None else 0.14)))
    use_bgm = eff_bgm != "none" and vol > 0.0
    use_sfx = bool(sfx) and len(manifest.scenes) > 1

    dur_sec = max(0.05, _wav_duration_sec(voice_wav))
    sfx_track: Optional[Path] = None
    if use_sfx:
        sfx_unit = fx_dir / "sfx_soft_click_24000hz.wav"
        if not sfx_unit.is_file() or sfx_unit.stat().st_size < 200:
            generate_transition_sfx_wav(sfx_unit, style="soft_click")
        sfx_track = build_sfx_track_wav(manifest, fx_dir / "sfx_track.wav", sfx_wav=sfx_unit)

    if use_bgm:
        loop_wav = ensure_bgm_loop_wav(fx_dir, eff_bgm)
        fade_in = min(0.4, dur_sec * 0.25)
        fade_out = min(0.6, dur_sec * 0.35)
        fade_out_start = max(0.0, dur_sec - fade_out)
        cmd_prefix = [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(voice_wav),
            "-stream_loop",
            "-1",
            "-t",
            f"{dur_sec:.6f}",
            "-i",
            str(loop_wav),
        ]
        bgm_chain = (
            f"[0:a]asplit=2[voice_sc][voice_mix];"
            f"[1:a]atrim=0:{dur_sec:.6f},asetpts=PTS-STARTPTS,"
            f"volume={vol:.4f},afade=t=in:st=0:d={fade_in:.3f},"
            f"afade=t=out:st={fade_out_start:.3f}:d={fade_out:.3f}[bgm_raw];"
            f"[bgm_raw][voice_sc]sidechaincompress=threshold=0.015:ratio=8:attack=25:release=280:makeup=1[bgm_duck];"
        )
        if sfx_track is not None:
            cmd_prefix.extend(["-i", str(sfx_track)])
            filter_graph = bgm_chain + "[voice_mix][bgm_duck][2:a]amix=inputs=3:duration=first:dropout_transition=0:normalize=0[mixed]"
        else:
            filter_graph = bgm_chain + "[voice_mix][bgm_duck]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[mixed]"
        return _encode_with_loudnorm_fallback(cmd_prefix, filter_graph, "[mixed]", out_m4a, max_duration_sec=dur_sec)

    if sfx_track is not None:
        cmd_prefix = ["ffmpeg", "-y", "-v", "error", "-i", str(voice_wav), "-i", str(sfx_track)]
        filter_graph = "[0:a][1:a]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[mixed]"
        return _encode_with_loudnorm_fallback(cmd_prefix, filter_graph, "[mixed]", out_m4a, max_duration_sec=dur_sec)

    # Fallback when sfx=True on a 1-scene video and bgm=none: plain loudness normalize
    res = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(voice_wav),
            "-af",
            "loudnorm=I=-16:TP=-1.5:LRA=11",
            "-ar",
            "48000",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            str(out_m4a),
        ],
        capture_output=True,
    )
    if res.returncode != 0:
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-i",
                str(voice_wav),
                "-ar",
                "48000",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                str(out_m4a),
            ],
            check=True,
        )
    return out_m4a
