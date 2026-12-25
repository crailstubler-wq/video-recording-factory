"""Reference video reverse-analysis and Skill template synthesis.

Wraps the zero-dependency `reverse_video_probe.py` engine from
`zhenbai123/GPT-code-video-skills` (MIT License) when installed locally
(e.g. `~/.agents/skills/video-code-studio/scripts/reverse_video_probe.py`),
with a clean pure-FFmpeg/ffprobe fallback when the external script is absent.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from factory.skill_registry import BUILTIN_SKILL_IDS, SKILL_ID_RE, save_skill

REFERENCE_REPORT_DIRNAME = "reference_report"
MAX_REF_VIDEO_BYTES = 120 * 1024 * 1024  # 120 MB safety cap


def locate_reverse_probe_script() -> Optional[Path]:
    """Locate local `reverse_video_probe.py` from env or standard Agent skill paths."""
    env_override = os.environ.get("VIDEO_REVERSE_PROBE_SCRIPT", "").strip()
    candidates: List[Path] = []
    if env_override:
        candidates.append(Path(env_override).expanduser())
    home = Path.home()
    candidates.extend(
        [
            home / ".agents" / "skills" / "video-code-studio" / "scripts" / "reverse_video_probe.py",
            home / ".claude" / "skills" / "video-code-studio" / "scripts" / "reverse_video_probe.py",
            home / ".codex" / "skills" / "video-code-studio" / "scripts" / "reverse_video_probe.py",
        ]
    )
    for cand in candidates:
        try:
            if cand.is_file():
                return cand.resolve()
        except OSError:
            continue
    return None


def _hex_to_rgb(hex_color: str) -> Optional[Tuple[int, int, int]]:
    cleaned = str(hex_color or "").strip().lstrip("#")
    if len(cleaned) != 6 or not re.fullmatch(r"[0-9a-fA-F]{6}", cleaned):
        return None
    return int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16)


def infer_factory_theme(
    dominant_hexes: List[str],
    *,
    dark_ratio: float = 0.0,
    light_ratio: float = 0.0,
) -> str:
    """Map dominant palette & luminance signals to the closest built-in factory theme."""
    rgbs = [rgb for h in dominant_hexes if (rgb := _hex_to_rgb(h)) is not None]
    if rgbs:
        avg_r = sum(c[0] for c in rgbs) / len(rgbs)
        avg_g = sum(c[1] for c in rgbs) / len(rgbs)
        avg_b = sum(c[2] for c in rgbs) / len(rgbs)
        luma = 0.299 * avg_r + 0.587 * avg_g + 0.114 * avg_b
        is_light = luma >= 155 or (light_ratio > dark_ratio + 0.15 and luma >= 130)
        if is_light:
            # Warm cream / parchment leans editorial-paper; cool bright leans biz-light
            if avg_r - avg_b >= 10:
                return "editorial-paper"
            return "biz-light"
        # Deep blue/navy leans blueprint-tech; neutral dark leans tech-dark
        if avg_b - avg_r >= 16:
            return "blueprint-tech"
        return "tech-dark"
    if light_ratio > dark_ratio:
        return "editorial-paper"
    return "tech-dark"


def _sanitize_skill_id(raw_id: str, fallback_stem: str) -> str:
    candidate = re.sub(r"[^a-z0-9_-]+", "-", str(raw_id or "").strip().lower()).strip("-_")
    if not candidate:
        stem_ascii = re.sub(r"[^a-z0-9_-]+", "-", str(fallback_stem or "").strip().lower()).strip("-_")
        candidate = f"ref-{stem_ascii}" if stem_ascii else "ref-video-style"
    if not candidate[0].isalnum():
        candidate = f"ref-{candidate}"
    candidate = candidate[:40].rstrip("-_")
    if len(candidate) < 2:
        candidate = "ref-video-style"
    if candidate in BUILTIN_SKILL_IDS:
        candidate = f"ref-{candidate}"[:40]
    if not SKILL_ID_RE.fullmatch(candidate):
        candidate = "ref-video-style"
    return candidate


def _fallback_probe_video(video_path: Path, out_dir: Path) -> Dict[str, Any]:
    """Lightweight pure-FFmpeg/ffprobe fallback when `reverse_video_probe.py` is unavailable."""
    out_dir.mkdir(parents=True, exist_ok=True)
    raw = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type,width,height,r_frame_rate",
            "-of",
            "json",
            str(video_path),
        ],
        text=True,
        timeout=30,
    )
    info = json.loads(raw)
    duration = float((info.get("format") or {}).get("duration") or 0.0)
    width, height, fps = 1920, 1080, 30.0
    has_audio = False
    for st in info.get("streams") or []:
        if st.get("codec_type") == "video":
            width = int(st.get("width") or 1920)
            height = int(st.get("height") or 1080)
            rate = str(st.get("r_frame_rate") or "30/1")
            if "/" in rate:
                num, den = rate.split("/", 1)
                if float(den) > 0:
                    fps = round(float(num) / float(den), 2)
        elif st.get("codec_type") == "audio":
            has_audio = True

    aspect_key = "portrait" if height > width else "landscape"
    aspect_label = "9:16 竖屏" if aspect_key == "portrait" else "16:9 横屏"
    storyboard = out_dir / "storyboard.jpg"
    try:
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-i",
                str(video_path),
                "-vf",
                "fps=1,scale=320:-1,tile=3x2",
                "-frames:v",
                "1",
                str(storyboard),
            ],
            check=False,
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        pass

    breakdown = {
        "schema_version": "fallback-1.0",
        "lang": "zh-CN",
        "metadata": {
            "filename": video_path.name,
            "duration": round(duration, 2),
            "width": width,
            "height": height,
            "aspect": aspect_label,
            "aspect_key": aspect_key,
            "fps": fps,
        },
        "rhythm": {
            "cuts_count": 0,
            "cuts_per_min": 0.0,
            "avg_shot_sec": round(duration, 2),
        },
        "audio": {"has_audio": has_audio, "bpm_est": None},
        "shots": [],
    }
    (out_dir / "breakdown.json").write_text(json.dumps(breakdown, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "report.html").write_text(
        f"<!doctype html><html lang='zh-CN'><meta charset='utf-8'><title>参考视频拆解 · {video_path.name}</title>"
        f"<body style='font-family:system-ui;padding:24px;max-width:860px;margin:auto'>"
        f"<h1>参考视频基础拆解：{video_path.name}</h1>"
        f"<p>画幅：{width}×{height}（{aspect_label}）· 时长：{duration:.2f}s · 帧率：{fps} fps</p>"
        f"{'<img src=\"storyboard.jpg\" style=\"max-width:100%;border-radius:8px\" />' if storyboard.is_file() else ''}"
        f"</body></html>",
        encoding="utf-8",
    )
    return breakdown


def _summarize_breakdown(bd: Dict[str, Any], out_dir: Path, engine: str) -> Dict[str, Any]:
    meta = bd.get("metadata") or {}
    rhythm = bd.get("rhythm") or {}
    audio = bd.get("audio") or {}
    shots = bd.get("shots") or []

    width = int(meta.get("width") or 1920)
    height = int(meta.get("height") or 1080)
    aspect_ratio = "9:16" if height > width else "16:9"
    duration_sec = round(float(meta.get("duration") or 0.0), 2)
    fps = round(float(meta.get("fps") or 30.0), 2)
    shots_count = max(len(shots), int(rhythm.get("cuts_count") or 0) + 1) if duration_sec > 0 else len(shots)
    avg_shot_sec = round(float(rhythm.get("avg_shot_sec") or (duration_sec / max(1, shots_count))), 2)
    cuts_per_min = round(float(rhythm.get("cuts_per_min") or 0.0), 1)
    bpm_est = audio.get("bpm_est")

    hex_counts: Dict[str, int] = {}
    dark_vals: List[float] = []
    light_vals: List[float] = []
    for sh in shots:
        if not isinstance(sh, dict):
            continue
        m = sh.get("metrics") or {}
        if isinstance(m.get("dark_ratio"), (int, float)):
            dark_vals.append(float(m["dark_ratio"]))
        if isinstance(m.get("light_ui_ratio"), (int, float)):
            light_vals.append(float(m["light_ui_ratio"]))
        for hx in m.get("dominant_hex") or []:
            hx_norm = str(hx or "").strip().lower()
            if _hex_to_rgb(hx_norm):
                hex_counts[hx_norm] = hex_counts.get(hx_norm, 0) + 1

    dominant_hexes = [h for h, _ in sorted(hex_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:6]]
    avg_dark = sum(dark_vals) / len(dark_vals) if dark_vals else 0.0
    avg_light = sum(light_vals) / len(light_vals) if light_vals else 0.0
    recommended_theme = infer_factory_theme(dominant_hexes, dark_ratio=avg_dark, light_ratio=avg_light)

    return {
        "engine": engine,
        "filename": str(meta.get("filename") or ""),
        "width": width,
        "height": height,
        "aspect_ratio": aspect_ratio,
        "duration_sec": duration_sec,
        "fps": fps,
        "shots_count": shots_count,
        "avg_shot_sec": avg_shot_sec,
        "cuts_per_min": cuts_per_min,
        "bpm_est": bpm_est,
        "has_audio": bool(audio.get("has_audio")),
        "dominant_hexes": dominant_hexes,
        "recommended_theme": recommended_theme,
        "has_report_html": (out_dir / "report.html").is_file(),
        "has_storyboard": (out_dir / "storyboard.jpg").is_file(),
        "has_audio_png": (out_dir / "audio.png").is_file(),
    }


def analyze_reference_video(
    video_path: Path | str,
    out_dir: Path | str,
    *,
    lang: str = "zh-CN",
    timeout: int = 120,
) -> Dict[str, Any]:
    """Run local zero-dependency reverse decomposition on a reference video."""
    vpath = Path(video_path).resolve()
    if not vpath.is_file():
        raise FileNotFoundError(f"参考视频不存在: {vpath}")
    odir = Path(out_dir).resolve()
    if odir.exists():
        shutil.rmtree(odir)
    odir.mkdir(parents=True, exist_ok=True)

    probe_script = locate_reverse_probe_script()
    engine = "ffmpeg_fallback"
    breakdown: Optional[Dict[str, Any]] = None
    if probe_script is not None:
        try:
            proc = subprocess.run(
                [sys.executable, str(probe_script), "decompose", str(vpath), "-o", str(odir), "--lang", lang],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            bd_file = odir / "breakdown.json"
            if proc.returncode == 0 and bd_file.is_file():
                breakdown = json.loads(bd_file.read_text(encoding="utf-8"))
                engine = "video_code_studio"
        except (OSError, subprocess.SubprocessError, ValueError):
            breakdown = None

    if breakdown is None:
        breakdown = _fallback_probe_video(vpath, odir)
        engine = "ffmpeg_fallback"

    summary = _summarize_breakdown(breakdown, odir, engine)
    (odir / "factory_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return summary


def get_skill_reference_report(skill_dir: Path | str, skill_id: str) -> Optional[Dict[str, Any]]:
    """Return reference-report URLs & summary metadata if a Skill was extracted from a video."""
    rep_dir = Path(skill_dir) / REFERENCE_REPORT_DIRNAME
    if not rep_dir.is_dir():
        return None
    summary: Dict[str, Any] = {}
    sum_file = rep_dir / "factory_summary.json"
    bd_file = rep_dir / "breakdown.json"
    if sum_file.is_file():
        try:
            summary = json.loads(sum_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            summary = {}
    elif bd_file.is_file():
        try:
            summary = _summarize_breakdown(json.loads(bd_file.read_text(encoding="utf-8")), rep_dir, "video_code_studio")
        except (OSError, ValueError):
            summary = {}

    return {
        "report_url": f"/api/skills/{skill_id}/report/report.html" if (rep_dir / "report.html").is_file() else "",
        "storyboard_url": f"/api/skills/{skill_id}/report/storyboard.jpg" if (rep_dir / "storyboard.jpg").is_file() else "",
        "audio_url": f"/api/skills/{skill_id}/report/audio.png" if (rep_dir / "audio.png").is_file() else "",
        "summary": summary,
    }


def build_skill_from_reference_video(
    root_dir: Path | str | None,
    video_path: Path | str,
    *,
    skill_id: str = "",
    skill_name: str = "",
    description: str = "",
    overwrite: bool = True,
) -> Dict[str, Any]:
    """Analyze a reference video and synthesize + install a reusable custom Skill with offline report."""
    vpath = Path(video_path).resolve()
    if not vpath.is_file():
        raise FileNotFoundError(f"参考视频不存在: {vpath}")
    if vpath.stat().st_size > MAX_REF_VIDEO_BYTES:
        raise ValueError("参考视频体积不能超过 120MB")

    eff_id = _sanitize_skill_id(skill_id, vpath.stem)
    if eff_id in BUILTIN_SKILL_IDS:
        raise ValueError(f"不允许覆盖内置 Skill: {eff_id}")

    base = Path(root_dir).resolve() if root_dir is not None else Path(__file__).resolve().parent.parent
    skill_dir = (base / "skills" / eff_id).resolve()
    report_dir = skill_dir / REFERENCE_REPORT_DIRNAME

    summary = analyze_reference_video(vpath, report_dir)

    eff_name = (skill_name or "").strip() or f"参考风格 · {vpath.stem[:18]}"
    theme = summary["recommended_theme"]
    aspect = summary["aspect_ratio"]
    avg_shot = summary["avg_shot_sec"]
    cuts_pm = summary["cuts_per_min"]
    dur = summary["duration_sec"]
    hexes = ", ".join(summary["dominant_hexes"]) if summary["dominant_hexes"] else "自动匹配"

    eff_desc = (description or "").strip() or (
        f"从参考视频《{vpath.name}》逆向提取的 {aspect} 制作模板（推荐主题 {theme}，平均单镜 {avg_shot}s，约 {cuts_pm} 刀/分）。"
    )

    pacing_hint = (
        "快节奏短视频剪辑：每幕控制在 2.5~4.5 秒，多用同位词替换、数据柱图和短句强钩子。"
        if avg_shot <= 3.5
        else (
            "中等解释型节奏：每幕控制在 4~8 秒，交替使用要点卡、因果链、原文微距划线与对比表。"
            if avg_shot <= 8.0
            else "沉稳深度讲解节奏：每幕 8~14 秒，通过分步 Beat 聚光与逐条揭示维持画面动态。"
        )
    )

    guide_md = f"""# {eff_name}（参考视频逆向模板）

> 本模板由本地视频逆向引擎自动提取（融合 `zhenbai123/GPT-code-video-skills` MIT 拆片能力）。

## 参考片量化画像
- **来源参考片**：`{vpath.name}`
- **推荐画幅**：`{aspect}`（原始 {summary['width']}×{summary['height']} @ {summary['fps']}fps）
- **参考总时长**：约 `{dur}s`（共 `{summary['shots_count']}` 个镜头，平均单镜 `{avg_shot}s`，剪辑密度 `{cuts_pm}` 刀/分）
- **主色板取样**：`{hexes}`
- **推荐工厂视觉主题**：`{theme}`

## 编导与视觉规范
1. **节奏复刻**：{pacing_hint}
2. **模板组合**：开场 3 秒用 `hero` 抛核心冲突；中间段按内容语义交替使用 `metric_chart`、`keyword_morph`、`quote_excerpt`、`cause_chain`、`bullets` 与 `comparison`，避免连续两幕重复同一版式。
3. **静音可读与去废话**：每幕标题精炼在 12 字以内，删除仅预告下一幕或复读屏幕标签的口播废话；确保静音看画面也能读懂核心结论。
4. **事实依据**：核心数据、引文与结论严格依据输入素材，不编造出处。
"""

    triggers = [eff_id, vpath.stem[:20], aspect, theme]
    if aspect == "9:16":
        triggers.extend(["竖屏", "短视频", "参考复刻"])
    else:
        triggers.extend(["横屏", "讲解", "参考复刻"])

    payload: Dict[str, Any] = {
        "id": eff_id,
        "name": eff_name,
        "version": "1.0.0",
        "description": eff_desc,
        "triggers": list(dict.fromkeys(t for t in triggers if t)),
        "inputs": {
            "accepted": ["md", "txt", "docx", "pdf", "html"],
            "requirements": ["根据参考片节奏与视觉调性组织动态分镜与口播"],
        },
        "constraints": {
            "source_visual": "generated_from_templates",
            "narration": "creative_with_evidence",
            "external_upload": "deny_by_default",
        },
        "tools": {
            "allow": [
                "ingest_docs",
                "extract_evidence",
                "direct_script",
                "polish_narration",
                "synthesize_audio",
                "build_timeline",
                "render",
                "qa",
            ]
        },
        "workflow": [
            {"id": "ingest", "tool": "ingest_docs"},
            {"id": "direct", "tool": "direct_script"},
            {"id": "polish", "tool": "polish_narration"},
            {"id": "audio", "tool": "synthesize_audio"},
            {"id": "timeline", "tool": "build_timeline"},
            {"id": "render", "tool": "render"},
            {"id": "qa", "tool": "qa"},
        ],
        "outputs": ["burned_mp4", "clean_mp4", "srt", "qa_report"],
        "quality_gates": [
            "grounded_facts_with_sources",
            "valid_template_assets",
            "synchronized_cues",
            "layout_integrity",
            "content_coverage",
            "full_decode",
        ],
        "guide_markdown": guide_md,
    }

    saved = save_skill(base, payload, allow_overwrite=overwrite)
    rep = get_skill_reference_report(saved["skill_dir"], saved["id"])
    saved["has_reference_report"] = bool(rep)
    saved["reference_report"] = rep
    return saved
