#!/usr/bin/env python3
"""
Deterministic pre-render audit & visual contact-sheet tool for `code_motion` projects.

Validates every `code_motion` scene's JS safety & syntax, loads the real stage/index.html
with project timeline timings, verifies zero runtime errors & clean layout audit, and
captures 2 frames per scene (mid-action + climax) plus a composite `audit_grid.jpg`
so the Director Agent can visually inspect every frame before launching a 60fps build.
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

REPO_ROOT = Path(__file__).resolve().parents[4]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from factory.motion_coder import (
    _image_stats_and_diff,
    _load_real_scene_timeline,
    validate_motion_code,
)
from factory.renderer import CHROME_MAC_PATH
from factory.schema import load_script


def audit_project_motion_scenes(
    project_dir: Path,
    out_dir: Path,
    *,
    stage_dir: Path | None = None,
    mid_ratio: float = 0.54,
    end_ratio: float = 0.89,
    min_diff: float = 0.20,
) -> Dict[str, Any]:
    project_dir = Path(project_dir).resolve()
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    eff_stage_dir = Path(stage_dir).resolve() if stage_dir is not None else (REPO_ROOT / "stage")

    script_path = project_dir / "script.yaml"
    if not script_path.is_file():
        raise FileNotFoundError(f"未找到分镜脚本: {script_path}")

    script = load_script(script_path)
    width, height = script.meta.dimensions
    aspect_ratio = script.meta.aspect_ratio
    theme = script.meta.theme
    fps = script.meta.fps

    results: List[Dict[str, Any]] = []
    all_ok = True

    # 1. Static validation first for all code_motion scenes
    static_map: Dict[str, List[str]] = {}
    for sc in script.scenes:
        if sc.template == "code_motion":
            errs = validate_motion_code(sc.motion_code)
            static_map[sc.id] = errs
            if errs:
                all_ok = False

    # 2. Real Chromium multi-timestamp render & frame extraction
    from playwright.sync_api import sync_playwright

    stage_uri = (eff_stage_dir / "index.html").resolve().as_uri()
    launch_kw: Dict[str, Any] = {"headless": True, "args": ["--allow-file-access-from-files"]}
    if CHROME_MAC_PATH.exists():
        launch_kw["executable_path"] = str(CHROME_MAC_PATH)

    png_paths: List[Path] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(**launch_kw)
        try:
            page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
            page_errors: List[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.goto(stage_uri, wait_until="load")
            page.evaluate(
                "cfg => window.__setupStage(cfg)",
                {
                    "width": width,
                    "height": height,
                    "aspect_ratio": aspect_ratio,
                    "theme": theme,
                    "burn_subtitles": True,
                    "total_scenes": len(script.scenes),
                },
            )

            for idx, sc in enumerate(script.scenes):
                page_errors.clear()
                tl = _load_real_scene_timeline(project_dir, sc, fps=fps)
                dur = max(1200, int(tl.get("duration_ms") or 4000))
                sc_errs = list(static_map.get(sc.id, []))

                page.evaluate(
                    "args => window.__loadScene(args.sc, args.tl, args.idx)",
                    {"sc": sc.model_dump(), "tl": tl, "idx": idx},
                )

                early_png_bytes = b""
                late_png_bytes = b""
                t_early = int(dur * 0.20)
                t_mid = int(dur * mid_ratio)
                t_end = int(dur * end_ratio)

                # Early sample for motion delta measurement
                page.evaluate("ms => window.__seek(ms)", t_early)
                err_early = page.evaluate("() => window.__lastMotionError || null")
                if err_early:
                    sc_errs.append(f"t={t_early}ms 运行错误: {err_early}")
                early_png_bytes = page.screenshot(type="png")

                # Mid sample saved to disk
                page.evaluate("ms => window.__seek(ms)", t_mid)
                err_mid = page.evaluate("() => window.__lastMotionError || null")
                if err_mid:
                    sc_errs.append(f"t={t_mid}ms 运行错误: {err_mid}")
                mid_path = out_dir / f"{sc.id}_mid.png"
                page.screenshot(path=str(mid_path), type="png")
                png_paths.append(mid_path)

                # End sample saved to disk + used for motion delta
                page.evaluate("ms => window.__seek(ms)", t_end)
                err_end = page.evaluate("() => window.__lastMotionError || null")
                if err_end:
                    sc_errs.append(f"t={t_end}ms 运行错误: {err_end}")
                end_path = out_dir / f"{sc.id}_end.png"
                late_png_bytes = page.screenshot(path=str(end_path), type="png")
                png_paths.append(end_path)

                audit = page.evaluate("() => window.__auditLayout()")
                if not audit.get("ok"):
                    sc_errs.append(f"布局审计未通过: {'; '.join(audit.get('issues') or [])}")
                if page_errors:
                    sc_errs.extend([f"页面异常: {e}" for e in page_errors[:2]])

                stats = _image_stats_and_diff(early_png_bytes, late_png_bytes)
                if sc.template == "code_motion":
                    if stats["non_bg_late"] < 0.012:
                        sc_errs.append(f"画面几乎空白（有效像素 {stats['non_bg_late'] * 100:.2f}%）")
                    if stats["mean_diff"] < min_diff:
                        sc_errs.append(f"缺少动态变化（早晚帧差 {stats['mean_diff']:.2f} < {min_diff}）")

                scene_ok = len(sc_errs) == 0
                if not scene_ok:
                    all_ok = False
                results.append(
                    {
                        "scene_id": sc.id,
                        "template": sc.template,
                        "ok": scene_ok,
                        "errors": sc_errs,
                        "stats": stats,
                        "mid_png": str(mid_path),
                        "end_png": str(end_path),
                    }
                )
        finally:
            browser.close()

    # 3. Compose grid image (up to 4 columns) via FFmpeg for fast true-eye review
    grid_path = out_dir / "audit_grid.jpg"
    if png_paths:
        cols = min(4, len(png_paths))
        rows = math.ceil(len(png_paths) / cols)
        tile_w = 420 if width <= height else 480
        cmd = ["ffmpeg", "-y", "-v", "error"]
        for fp in png_paths:
            cmd.extend(["-i", str(fp)])
        filters = [f"[{i}:v]scale={tile_w}:-1[v{i}]" for i in range(len(png_paths))]
        row_labels = []
        for r in range(rows):
            chunk = [f"[v{r * cols + c}]" for c in range(cols) if r * cols + c < len(png_paths)]
            if len(chunk) == 1:
                row_labels.append(chunk[0])
            else:
                lbl = f"[r{r}]"
                filters.append(f"{''.join(chunk)}hstack=inputs={len(chunk)}{lbl}")
                row_labels.append(lbl)
        if len(row_labels) == 1:
            final_map = row_labels[0]
        else:
            # Pad last row only when uneven by using xstack/vstack only on equal widths
            if len(png_paths) % cols == 0:
                filters.append(f"{''.join(row_labels)}vstack=inputs={len(row_labels)}[grid]")
                final_map = "[grid]"
            else:
                # Simple horizontal strip fallback for odd scene counts
                filters = [f"[{i}:v]scale=360:-1[v{i}]" for i in range(len(png_paths))]
                filters.append(f"{''.join(f'[v{i}]' for i in range(len(png_paths)))}hstack=inputs={len(png_paths)}[grid]")
                final_map = "[grid]"
        cmd.extend(["-filter_complex", ";".join(filters), "-map", final_map, "-frames:v", "1", str(grid_path)])
        subprocess.run(cmd, check=True)

    report = {
        "ok": all_ok,
        "project": str(project_dir),
        "aspect_ratio": aspect_ratio,
        "dimensions": [width, height],
        "fps": fps,
        "scene_count": len(script.scenes),
        "grid_image": str(grid_path) if grid_path.is_file() else "",
        "scenes": results,
    }
    (out_dir / "audit_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Pre-render visual & safety audit for code_motion projects.")
    parser.add_argument("--project", required=True, help="Path to project directory containing script.yaml")
    parser.add_argument("--out-dir", required=True, help="Output directory for PNG frames, audit_grid.jpg, and audit_report.json")
    parser.add_argument("--stage-dir", default=None, help="Optional override path to stage/ directory")
    args = parser.parse_args()

    report = audit_project_motion_scenes(
        Path(args.project),
        Path(args.out_dir),
        stage_dir=Path(args.stage_dir) if args.stage_dir else None,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
