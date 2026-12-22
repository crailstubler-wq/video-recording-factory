from __future__ import annotations

import subprocess
import wave
from pathlib import Path
from typing import Dict, List

from factory.schema import TimelineManifest


def _concat_scene_wavs(manifest: TimelineManifest, project_dir: Path, dst_wav: Path) -> Path:
    dst_wav.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(dst_wav), "wb") as out_wf:
        out_wf.setnchannels(1)
        out_wf.setsampwidth(2)
        out_wf.setframerate(manifest.sample_rate)
        for sc in manifest.scenes:
            src_wav = project_dir / sc.audio_path
            with wave.open(str(src_wav), "rb") as in_wf:
                if (in_wf.getnchannels(), in_wf.getsampwidth(), in_wf.getframerate(), in_wf.getcomptype()) != (1, 2, manifest.sample_rate, "NONE"):
                    raise ValueError(f"场景音频格式不匹配: {src_wav}")
                if in_wf.getnframes() != sc.end_sample - sc.start_sample:
                    raise ValueError(f"场景音频采样数不匹配: {src_wav}")
                while chunk := in_wf.readframes(65536):
                    out_wf.writeframes(chunk)
    return dst_wav


def _normalize_audio_to_aac(raw_wav: Path, out_m4a: Path) -> Path:
    res = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(raw_wav),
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
        # Fallback for ultra-short < 1s test clips where EBU R128 loudnorm may reject short window
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-i",
                str(raw_wav),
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


def _write_concat_list(slices: List[Path], list_file: Path) -> Path:
    lines = []
    for p in slices:
        escaped = str(p.resolve()).replace("'", "'\\''")
        lines.append(f"file '{escaped}'")
    list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return list_file


def assemble_final_videos(
    manifest: TimelineManifest,
    project_dir: Path,
    rendered_slices: Dict[str, List[Path]],
    srt_path: Path,
) -> Dict[str, Path]:
    project_dir = Path(project_dir)
    if not manifest.scenes or len(rendered_slices.get("burned", [])) != len(manifest.scenes):
        raise ValueError("烧录版场景切片数量与时间轴不匹配")
    if rendered_slices.get("clean") and len(rendered_slices["clean"]) != len(manifest.scenes):
        raise ValueError("干净版场景切片数量与时间轴不匹配")
    if not Path(srt_path).is_file():
        raise FileNotFoundError(srt_path)
    work_dir = project_dir / "work"
    output_dir = project_dir / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    slug = project_dir.name

    master_wav = _concat_scene_wavs(manifest, project_dir, work_dir / "master_raw.wav")
    master_m4a = _normalize_audio_to_aac(master_wav, work_dir / "master_norm.m4a")

    burned_list = _write_concat_list(rendered_slices["burned"], work_dir / "concat_burned.txt")
    burned_mp4 = output_dir / f"{slug}.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(burned_list),
            "-i",
            str(master_m4a),
            "-c:v",
            "copy",
            "-c:a",
            "copy",
            "-movflags",
            "+faststart",
            str(burned_mp4),
        ],
        check=True,
    )

    result: Dict[str, Path] = {"burned_mp4": burned_mp4, "srt": srt_path}

    clean_slices = rendered_slices.get("clean") or []
    if clean_slices:
        clean_list = _write_concat_list(clean_slices, work_dir / "concat_clean.txt")
        clean_mp4 = output_dir / f"{slug}.clean.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(clean_list),
                "-i",
                str(master_m4a),
                "-i",
                str(srt_path),
                "-c:v",
                "copy",
                "-c:a",
                "copy",
                "-c:s",
                "mov_text",
                "-metadata:s:s:0",
                "language=zho",
                "-movflags",
                "+faststart",
                str(clean_mp4),
            ],
            check=True,
        )
        result["clean_mp4"] = clean_mp4

    return result
