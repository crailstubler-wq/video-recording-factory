from __future__ import annotations

import array
import json
import math
import os
import re
import tempfile
import wave
from contextlib import contextmanager
from pathlib import Path
from typing import List, Optional, Tuple

from factory.schema import BeatTiming, SAFE_SCENE_ID_RE, SceneTimeline, SubtitleCue, TimelineManifest, VideoScript
from factory.tts.base import SAMPLE_RATE, TTSProvider, read_word_timestamps

MAX_SINGLE_SUBTITLE_CHARS = 26
MIN_SEGMENT_CHARS = 8


def format_srt_timestamp(ms: int) -> str:
    hours, rem = divmod(max(0, int(ms)), 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def clean_subtitle_display_text(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return re.sub(r"[。，、；,;\.]+$", "", text).strip() or text


_CLOSING_PUNCT_SET = set("”’」』》）)\"'】]")
_SPEAKABLE_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbfA-Za-z0-9]")


def _split_text(text: str) -> list[str]:
    """Split at pauses where possible, retaining all spoken punctuation and closing quotes."""
    text = text.strip()
    parts: list[str] = []
    while len(text) > MAX_SINGLE_SUBTITLE_CHARS:
        window = text[:MAX_SINGLE_SUBTITLE_CHARS]
        cuts = [m.end() for m in re.finditer(r"[，,；;、：:。！？!?\s]", window)
                if m.end() >= MIN_SEGMENT_CHARS and len(text) - m.end() >= MIN_SEGMENT_CHARS]
        cut = cuts[-1] if cuts else min(MAX_SINGLE_SUBTITLE_CHARS, len(text) - MIN_SEGMENT_CHARS)
        while cut < len(text) and text[cut] in _CLOSING_PUNCT_SET:
            cut += 1
        part = text[:cut].strip()
        if part:
            parts.append(part)
        text = text[cut:].strip()
    if text:
        if parts and not _SPEAKABLE_RE.search(text):
            parts[-1] = f"{parts[-1]}{text}"
        else:
            parts.append(text)
    return parts


def _read_pcm16_wav(wav_path: Path) -> bytes:
    with wave.open(str(wav_path), "rb") as wf:
        if (wf.getframerate(), wf.getnchannels(), wf.getsampwidth(), wf.getcomptype()) != (SAMPLE_RATE, 1, 2, "NONE"):
            raise ValueError(f"音频格式不符合 24kHz 16-bit Mono PCM 契约: {wav_path}")
        frames = wf.getnframes()
        pcm = wf.readframes(frames)
    if len(pcm) != frames * 2:
        raise ValueError(f"音频数据不完整: {wav_path}")
    if frames < SAMPLE_RATE // 1000:
        raise ValueError(f"TTS 音频为空或不足 1 毫秒: {wav_path}")
    return pcm


def _samples_to_ms(samples: int) -> int:
    return (samples * 1000 + SAMPLE_RATE // 2) // SAMPLE_RATE


def _safe_output(root: Path, *parts: str) -> Path:
    path = root.joinpath(*parts)
    current = root
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"输出路径不允许符号链接: {current}")
    if not path.resolve().is_relative_to(root):
        raise ValueError(f"输出路径超出项目目录: {path}")
    return path


@contextmanager
def _atomic_output(path: Path):
    """Publish a complete file by replacing the directory entry, never its inode."""
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            yield output
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _segment_duration_weight(text: str) -> float:
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    en_words = len(re.findall(r"[A-Za-z0-9]+", text))
    pauses = len(re.findall(r"[，,；;、：:。！？!?]", text))
    return max(1.0, cjk * 1.0 + en_words * 1.8 + pauses * 1.6)


def _find_acoustic_valley_sample(
    samples: array.array,
    pred_sample: int,
    lo_sample: int,
    hi_sample: int,
) -> int:
    """Snap a predicted clause boundary to the deepest real silence/breath valley in the 24kHz PCM waveform."""
    lo = max(0, lo_sample)
    hi = min(len(samples), hi_sample)
    if hi <= lo:
        return max(0, min(len(samples), pred_sample))

    win = SAMPLE_RATE // 50  # 20ms analysis window (480 samples)
    step = SAMPLE_RATE // 100  # 10ms hop (240 samples)
    if hi - lo <= win:
        return max(lo, min(hi, pred_sample))

    span = max(1, hi - lo)
    best_pos = max(lo, min(hi, pred_sample))
    best_score = float("inf")

    for start in range(lo, hi - win + 1, step):
        center = start + win // 2
        energy = 0.0
        for s in samples[start : start + win]:
            energy += s * s
        rms = math.sqrt(energy / win)
        # Gentle tie-breaking preference toward the predicted center so flat silence picks its midpoint
        dist_penalty = abs(center - pred_sample) / span
        score = rms + dist_penalty * 45.0
        if score < best_score:
            best_score = score
            best_pos = center
    return best_pos


def _align_whole_line_segments(
    pcm: bytes,
    segments: List[str],
    word_timestamps: Optional[List[dict]] = None,
) -> List[Tuple[int, int]]:
    """Partition a whole-sentence PCM buffer into seamless sample ranges per subtitle clause."""
    total_samples = len(pcm) // 2
    n = len(segments)
    if n <= 1:
        return [(0, total_samples)]

    min_seg_samples = max(1, min(SAMPLE_RATE // 5, total_samples // (n * 2)))

    # 1. Prefer native word-level timestamps when the TTS provider supplied them
    if word_timestamps:
        norm_words = [
            (re.sub(r"\s+", "", str(w.get("word") or "")), int(w.get("end_ms", 0)))
            for w in word_timestamps
            if str(w.get("word") or "").strip()
        ]
        if norm_words:
            cum_word_chars: List[Tuple[int, int]] = []
            acc = 0
            for w_txt, end_ms in norm_words:
                acc += len(w_txt)
                cum_word_chars.append((acc, int(round(end_ms * SAMPLE_RATE / 1000.0))))

            boundaries = [0]
            seg_acc = 0
            valid = True
            for idx, seg in enumerate(segments[:-1]):
                seg_acc += len(re.sub(r"[\s，,；;、：:。！？!?]+", "", seg))
                matched_sample = None
                for w_chars, w_sample in cum_word_chars:
                    if w_chars >= seg_acc:
                        matched_sample = w_sample
                        break
                if matched_sample is None:
                    valid = False
                    break
                lo = boundaries[-1] + min_seg_samples
                hi = total_samples - min_seg_samples * (n - 1 - idx)
                if hi < lo:
                    valid = False
                    break
                boundaries.append(max(lo, min(hi, matched_sample)))
            if valid:
                boundaries.append(total_samples)
                return list(zip(boundaries, boundaries[1:]))

    # 2. Acoustic breath-valley alignment on the real 24kHz PCM waveform
    samples = array.array("h")
    samples.frombytes(pcm)
    weights = [_segment_duration_weight(s) for s in segments]
    total_weight = sum(weights)
    search_radius = int(SAMPLE_RATE * 0.55)  # +/- 550ms around proportional prediction

    boundaries = [0]
    cum_w = 0.0
    for idx, w in enumerate(weights[:-1]):
        cum_w += w
        pred = int(round(total_samples * (cum_w / total_weight)))
        lo = max(boundaries[-1] + min_seg_samples, pred - search_radius)
        hi = min(total_samples - min_seg_samples * (n - 1 - idx), pred + search_radius)
        cut = _find_acoustic_valley_sample(samples, pred, lo, hi)
        cut = max(boundaries[-1] + min_seg_samples, min(total_samples - min_seg_samples * (n - 1 - idx), cut))
        boundaries.append(cut)
    boundaries.append(total_samples)
    return list(zip(boundaries, boundaries[1:]))


def _local_ms(scene_start_sample: int, local_sample: int) -> int:
    # Round absolute positions once, then derive local time from the same origin.
    return _samples_to_ms(scene_start_sample + local_sample) - _samples_to_ms(scene_start_sample)


def build_timeline_and_srt(script: VideoScript, project_dir: Path, tts: TTSProvider) -> tuple[TimelineManifest, Path]:
    root = Path(project_dir).resolve()
    fps = script.meta.fps
    if fps <= 0 or SAMPLE_RATE % fps:
        raise ValueError(f"采样率 {SAMPLE_RATE} 必须能被帧率 {fps} 整除")
    ids = [scene.id for scene in script.scenes]
    if any(not SAFE_SCENE_ID_RE.fullmatch(scene_id) for scene_id in ids) or len(set(ids)) != len(ids):
        raise ValueError("场景 ID 非法或重复")
    # Different TTS and display text provide no word-level alignment. Require the
    # author to split an oversized display line into explicitly paired lines.
    for scene in script.scenes:
        for beat in scene.beats:
            for line in beat.lines:
                if (line.effective_tts_text != line.text and
                        len(clean_subtitle_display_text(line.text)) > MAX_SINGLE_SUBTITLE_CHARS):
                    raise ValueError(
                        f"场景 {scene.id} 的 tts_text 覆盖字幕超过 {MAX_SINGLE_SUBTITLE_CHARS} 字符；"
                        "请将显示文本和对应的 tts_text 拆成多条 line，确保逐条对齐"
                    )
    per_frame = SAMPLE_RATE // fps
    pacing = script.meta.pacing
    lead, inter, tail = (SAMPLE_RATE * ms // 1000 for ms in (pacing.scene_lead_in_ms, pacing.inter_line_ms, pacing.scene_tail_out_ms))
    audio_dir = _safe_output(root, "work", "scenes_audio")
    timeline_path = _safe_output(root, "work", "timeline.json")
    provenance_path = _safe_output(root, "work", "voice_provenance.json")
    srt_path = _safe_output(root, "output", f"{root.name}.srt")
    audio_paths = [_safe_output(root, "work", "scenes_audio", f"{scene.id}.wav") for scene in script.scenes]
    audio_dir.mkdir(parents=True, exist_ok=True)
    srt_path.parent.mkdir(parents=True, exist_ok=True)

    voice = tts.voice
    global_cursor = 0
    all_cues: list[SubtitleCue] = []
    scenes: list[SceneTimeline] = []
    actual_voice_counts: dict[tuple[str, str], int] = {}
    provenance_events: list[dict] = []
    provenance_scenes: list[dict] = []

    def _synthesize_tracked(text: str, scene_id: str, beat_id: str, line_index: int, segment_index: int | None) -> tuple[Path, dict]:
        fb_list = getattr(tts, "fallback_events", None)
        prev_len = len(fb_list) if isinstance(fb_list, list) else 0
        wav_path = tts.synthesize(text)
        used = getattr(tts, "last_used_voice", None)
        if isinstance(used, (tuple, list)) and len(used) == 2:
            actual_provider, actual_voice = str(used[0]), str(used[1])
        else:
            actual_provider, actual_voice = str(voice.provider), str(voice.voice)
        key = (actual_provider, actual_voice)
        actual_voice_counts[key] = actual_voice_counts.get(key, 0) + 1

        new_events: list[dict] = []
        if isinstance(fb_list, list) and len(fb_list) > prev_len:
            for ev in fb_list[prev_len:]:
                enriched = dict(ev) if isinstance(ev, dict) else {"reason": str(ev)}
                enriched.setdefault("requested_provider", voice.provider)
                enriched.setdefault("requested_voice", voice.voice)
                enriched.setdefault("actual_provider", actual_provider)
                enriched.setdefault("actual_voice", actual_voice)
                enriched["scene_id"] = scene_id
                enriched["beat_id"] = beat_id
                enriched["line_index"] = line_index
                if segment_index is not None:
                    enriched["segment_index"] = segment_index
                new_events.append(enriched)
        elif actual_provider != str(voice.provider):
            new_events.append(
                {
                    "requested_provider": voice.provider,
                    "requested_voice": voice.voice,
                    "actual_provider": actual_provider,
                    "actual_voice": actual_voice,
                    "reason": "provider_mismatch",
                    "text_preview": text.strip()[:40],
                    "scene_id": scene_id,
                    "beat_id": beat_id,
                    "line_index": line_index,
                    **({"segment_index": segment_index} if segment_index is not None else {}),
                }
            )
        provenance_events.extend(new_events)
        return wav_path, {
            "provider": actual_provider,
            "voice": actual_voice,
            "fallback": bool(new_events),
        }

    for scene_index, (scene, audio_path) in enumerate(zip(script.scenes, audio_paths)):
        pcm = bytearray(b"\0\0" * lead)
        cursor = lead
        cues: list[SubtitleCue] = []
        beats: list[BeatTiming] = []
        scene_lines_prov: list[dict] = []
        scene_actual_pairs: set[tuple[str, str]] = set()
        scene_fb_count = 0
        line_count = sum(len(beat.lines) for beat in scene.beats)
        seen = 0
        for beat_index, beat in enumerate(scene.beats):
            beat_start = cursor
            for line_index, line in enumerate(beat.lines):
                spoken = line.effective_tts_text
                segments = _split_text(spoken) if spoken == line.text else [spoken]
                seg_provs: list[dict] = []
                if spoken == line.text and len(segments) > 1 and getattr(tts, "supports_whole_line_alignment", False):
                    wav_path, seg_prov = _synthesize_tracked(spoken, scene.id, beat.id, line_index, None)
                    seg_provs.append(seg_prov)
                    scene_actual_pairs.add((seg_prov["provider"], seg_prov["voice"]))
                    if seg_prov["fallback"]:
                        scene_fb_count += 1
                    audio = _read_pcm16_wav(wav_path)
                    word_ts = read_word_timestamps(wav_path)
                    ranges = _align_whole_line_segments(audio, segments, word_ts)
                    for segment, (seg_start, seg_end) in zip(segments, ranges):
                        cue = SubtitleCue(
                            index=len(all_cues) + 1,
                            text=clean_subtitle_display_text(segment),
                            local_start_ms=_local_ms(global_cursor, cursor + seg_start),
                            local_end_ms=_local_ms(global_cursor, cursor + seg_end),
                            global_start_ms=_samples_to_ms(global_cursor + cursor + seg_start),
                            global_end_ms=_samples_to_ms(global_cursor + cursor + seg_end),
                        )
                        cues.append(cue)
                        all_cues.append(cue)
                    pcm.extend(audio)
                    cursor += len(audio) // 2
                else:
                    for seg_index, segment in enumerate(segments):
                        wav_path, seg_prov = _synthesize_tracked(segment, scene.id, beat.id, line_index, seg_index)
                        seg_provs.append(seg_prov)
                        scene_actual_pairs.add((seg_prov["provider"], seg_prov["voice"]))
                        if seg_prov["fallback"]:
                            scene_fb_count += 1
                        audio = _read_pcm16_wav(wav_path)
                        end = cursor + len(audio) // 2
                        display = segment if spoken == line.text else line.text
                        cue = SubtitleCue(index=len(all_cues) + 1, text=clean_subtitle_display_text(display),
                            local_start_ms=_local_ms(global_cursor, cursor), local_end_ms=_local_ms(global_cursor, end),
                            global_start_ms=_samples_to_ms(global_cursor + cursor), global_end_ms=_samples_to_ms(global_cursor + end))
                        cues.append(cue)
                        all_cues.append(cue)
                        pcm.extend(audio)
                        cursor = end
                scene_lines_prov.append(
                    {
                        "beat_id": beat.id,
                        "line_index": line_index,
                        "segments": seg_provs,
                    }
                )
                seen += 1
                if seen < line_count:
                    pcm.extend(b"\0\0" * inter)
                    cursor += inter
            start_ms, end_ms = _local_ms(global_cursor, beat_start), _local_ms(global_cursor, cursor)
            beats.append(BeatTiming(beat_id=beat.id, beat_index=beat_index, reveal_index=beat.reveal_index,
                spotlight=beat.spotlight, highlight_lines=beat.highlight_lines, local_start_ms=start_ms,
                local_end_ms=end_ms, anim_end_ms=min(end_ms, start_ms + 480)))
        provenance_scenes.append(
            {
                "scene_id": scene.id,
                "actual_voices": [
                    {"provider": p, "voice": v} for p, v in sorted(scene_actual_pairs)
                ],
                "fallback_count": scene_fb_count,
                "lines": scene_lines_prov,
            }
        )
        padding = tail + (-(cursor + tail) % per_frame)
        pcm.extend(b"\0\0" * padding)
        cursor += padding
        with _atomic_output(audio_path) as output:
            with wave.open(output, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(SAMPLE_RATE)
                wf.writeframes(pcm)
        start, end = global_cursor, global_cursor + cursor
        scenes.append(SceneTimeline(scene_id=scene.id, scene_index=scene_index, start_sample=start, end_sample=end,
            start_ms=_samples_to_ms(start), end_ms=_samples_to_ms(end), duration_ms=_local_ms(start, cursor),
            frame_count=cursor // per_frame, audio_path=audio_path.relative_to(root).as_posix(), beats=beats, subtitles=cues))
        global_cursor = end

    width, height = script.meta.dimensions
    manifest = TimelineManifest(sample_rate=SAMPLE_RATE, fps=fps, width=width, height=height,
        total_samples=global_cursor, total_duration_ms=_samples_to_ms(global_cursor), total_frames=global_cursor // per_frame,
        voice_summary={"profile": voice.profile, "provider": voice.provider, "voice": voice.voice, "resource_id": voice.resource_id}, scenes=scenes)
    voice_provenance = {
        "schema_version": 1,
        "requested": {
            "profile": voice.profile,
            "provider": voice.provider,
            "voice": voice.voice,
            "resource_id": voice.resource_id,
            "speed": float(getattr(tts, "speed", script.meta.tts.speed) or 1.0),
        },
        "actual_voices": [
            {"provider": p, "voice": v, "segments": count}
            for (p, v), count in sorted(actual_voice_counts.items())
        ],
        "has_fallback": bool(provenance_events),
        "fallback_events": provenance_events,
        "scenes": provenance_scenes,
    }
    with _atomic_output(timeline_path) as output:
        output.write(manifest.model_dump_json(indent=2).encode("utf-8"))
    with _atomic_output(provenance_path) as output:
        output.write(json.dumps(voice_provenance, ensure_ascii=False, indent=2).encode("utf-8"))
    srt = "\n".join(f"{cue.index}\n{format_srt_timestamp(cue.global_start_ms)} --> {format_srt_timestamp(cue.global_end_ms)}\n{cue.text}\n" for cue in all_cues)
    with _atomic_output(srt_path) as output:
        output.write(srt.encode("utf-8"))
    return manifest, srt_path
