from __future__ import annotations

import io
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from PIL import Image

from factory.ai_polish import _call_llm_text, _extract_json_object
from factory.config import FactoryConfig
from factory.preview import render_script_preview
from factory.renderer import CHROME_MAC_PATH
from factory.schema import Scene, VideoScript, load_script, save_script

FORBIDDEN_MOTION_CODE_RE = re.compile(
    r"\b(window|document|globalThis|self|top|parent|frames|fetch|XMLHttpRequest|WebSocket|"
    r"EventSource|Worker|SharedWorker|importScripts|eval|Function|localStorage|sessionStorage|"
    r"indexedDB|navigator|location|history|alert|confirm|prompt|setTimeout|setInterval|"
    r"requestAnimationFrame|Reflect|Proxy|constructor|__proto__|prototype|process|require|"
    r"module|exports)\b|import\s*\("
)
MAX_MOTION_CODE_CHARS = 14000

TOOLKIT_API_SPEC = """仅写 `function render(ctx, M)` 函数体纯 JS（禁 window/document/fetch/eval/setTimeout），画布已自动填底色，60fps 确定性运行。
工具箱 M：
- 坐标与安全区：M.W, M.H, M.cx, M.cy, M.isWide；主内容严格在 y∈[M.safeTop+20, M.safeBottom-20], x∈[M.safeLeft, M.safeRight]（底部留白给字幕）。
- 时间：M.t(ms), M.dur, M.p(0..1), M.beat(i)={start,end,dur}, M.activeBeat。
- 物理：M.spring(ms,"snappy"|"liquid"|"bouncy"|"gentle"), M.norm(t,t0,t1), M.clamp, M.lerp, M.ease, M.expo, M.shake(hitMs), M.wave(periodMs), M.counter(a,b,p,dec)。
- 4色 M.C：bg, surface, ink, muted, accent(陶土红), accentTint, slate(石板蓝), green(绿), white, dark。
- 原语：M.headline(p1,p2?), M.card(x,y,w,h,{fill,stroke,radius,alpha}), M.roundRect(x,y,w,h,r,fill,stroke,lw), M.pill(cx,cy,txt,{bg,color,size,alpha}), M.text(s,x,y,{size,weight,color,align,alpha,num}), M.strikethrough(x,y,w,p), M.path(ptsOrFn,p,{color,width,halo,dashed,dot,alpha}), M.wall(x,y,w,h,lbl,a), M.cursor(x,y,sc), M.arrow(x,y,ang,sc,col), M.icon(name,cx,cy,sz,col)[bank/server/shield/lock/book/coin/chip/globe/user/bolt/code/warning/check/gear/flame/lens/chart/rocket], M.ring(cx,cy,r,{fill,stroke,width})，另可直接调 ctx 2D 绘图。"""


def validate_motion_code(code: str) -> List[str]:
    """Static safety + Node.js syntax check for sandboxed code_motion render bodies."""
    errors: List[str] = []
    cleaned = str(code or "").strip()
    if not cleaned:
        return ["motion_code 不能为空"]
    if len(cleaned) > MAX_MOTION_CODE_CHARS:
        errors.append(f"motion_code 过长（{len(cleaned)} > {MAX_MOTION_CODE_CHARS} 字符）")
    bad = FORBIDDEN_MOTION_CODE_RE.search(cleaned)
    if bad:
        errors.append(f"包含沙箱禁用标识符: {bad.group(0)}")
    if errors:
        return errors

    wrapped = f'"use strict";\nfunction __motion_render(ctx, M) {{\n{cleaned}\n}}\n'
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
            tf.write(wrapped)
            tmp_path = tf.name
        try:
            res = subprocess.run(
                ["node", "--check", tmp_path],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if res.returncode != 0:
                msg = (res.stderr or res.stdout or "JavaScript 语法错误").strip().splitlines()
                errors.append("JS 语法错误: " + " | ".join(msg[:4]))
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    except FileNotFoundError:
        pass
    except subprocess.SubprocessError as exc:
        errors.append(f"语法校验异常: {exc}")
    return errors


def build_estimated_scene_timeline(scene: Scene, *, fps: int = 60) -> Dict[str, Any]:
    """Build deterministic millisecond beat timings from spoken text when timeline.json isn't built yet."""
    cursor = 250
    beats_tl: List[Dict[str, Any]] = []
    subs_tl: List[Dict[str, Any]] = []
    sub_idx = 1
    for bi, beat in enumerate(scene.beats):
        b_start = cursor
        for li, ln in enumerate(beat.lines):
            chars = max(4, len(ln.text.strip()))
            dur = max(1200, min(6500, int(chars * 235)))
            subs_tl.append(
                {
                    "index": sub_idx,
                    "beat_id": beat.id,
                    "local_start_ms": cursor,
                    "local_end_ms": cursor + dur,
                    "text": ln.text.strip(),
                }
            )
            sub_idx += 1
            cursor += dur + (180 if li + 1 < len(beat.lines) else 0)
        b_end = cursor
        beats_tl.append(
            {
                "beat_id": beat.id,
                "beat_index": bi,
                "reveal_index": beat.reveal_index,
                "local_start_ms": b_start,
                "local_end_ms": b_end,
                "anim_end_ms": min(b_end, b_start + 500),
            }
        )
        cursor += 220
    total_ms = max(2500, cursor + 200)
    return {
        "scene_id": scene.id,
        "scene_index": 0,
        "duration_ms": total_ms,
        "frame_count": max(1, int(round((total_ms / 1000.0) * fps))),
        "beats": beats_tl,
        "subtitles": subs_tl,
    }


def _load_real_scene_timeline(project_dir: Path, scene: Scene, *, fps: int = 60) -> Dict[str, Any]:
    tl_path = project_dir / "work" / "timeline.json"
    if tl_path.is_file():
        try:
            raw = json.loads(tl_path.read_text(encoding="utf-8"))
            for entry in raw.get("scenes") or []:
                if entry.get("scene_id") == scene.id and len(entry.get("beats") or []) == len(scene.beats):
                    return entry
        except Exception:
            pass
    return build_estimated_scene_timeline(scene, fps=fps)


def _image_stats_and_diff(png_a: bytes, png_b: bytes) -> Dict[str, float]:
    with Image.open(io.BytesIO(png_a)) as ia, Image.open(io.BytesIO(png_b)) as ib:
        # Exclude the bottom 16% subtitle band so subtitle swaps never mask a frozen canvas
        crop_a = ia.convert("RGB").crop((0, 0, ia.width, int(ia.height * 0.84)))
        crop_b = ib.convert("RGB").crop((0, 0, ib.width, int(ib.height * 0.84)))
        sa = crop_a.resize((180, 200))
        sb = crop_b.resize((180, 200))
        pa = list(sa.get_flattened_data() if hasattr(sa, "get_flattened_data") else sa.getdata())
        pb = list(sb.get_flattened_data() if hasattr(sb, "get_flattened_data") else sb.getdata())
    # Estimate canvas background from corners
    bg = pa[0]
    non_bg_a = sum(1 for r, g, b in pa if abs(r - bg[0]) + abs(g - bg[1]) + abs(b - bg[2]) > 24) / max(1, len(pa))
    non_bg_b = sum(1 for r, g, b in pb if abs(r - bg[0]) + abs(g - bg[1]) + abs(b - bg[2]) > 24) / max(1, len(pb))
    diff_mean = sum(
        (abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2])) / 3.0
        for a, b in zip(pa, pb)
    ) / max(1, len(pa))
    return {
        "non_bg_early": round(non_bg_a, 4),
        "non_bg_late": round(non_bg_b, 4),
        "mean_diff": round(diff_mean, 4),
    }


def verify_motion_code_in_browser(
    scene_dict: Dict[str, Any],
    timeline_dict: Dict[str, Any],
    *,
    stage_dir: Path,
    width: int = 1080,
    height: int = 1440,
    aspect_ratio: str = "3:4",
    theme: str = "editorial-motion",
) -> Dict[str, Any]:
    """Render 3 timestamps of a code_motion scene on the real stage and verify runtime, non-blank, and motion."""
    from playwright.sync_api import sync_playwright

    stage_uri = (Path(stage_dir) / "index.html").resolve().as_uri()
    launch_kw: Dict[str, Any] = {"headless": True, "args": ["--allow-file-access-from-files"]}
    if CHROME_MAC_PATH.exists():
        launch_kw["executable_path"] = str(CHROME_MAC_PATH)

    errors: List[str] = []
    page_errors: List[str] = []
    dur_ms = max(1200, int(timeline_dict.get("duration_ms") or 4000))
    t_early = int(dur_ms * 0.22)
    t_mid = int(dur_ms * 0.58)
    t_late = int(dur_ms * 0.88)

    with sync_playwright() as p:
        browser = p.chromium.launch(**launch_kw)
        try:
            page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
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
                    "total_scenes": 4,
                },
            )
            page.evaluate(
                "args => window.__loadScene(args.sc, args.tl, 0)",
                {"sc": scene_dict, "tl": timeline_dict},
            )

            snaps: Dict[str, bytes] = {}
            for label, ts in (("early", t_early), ("mid", t_mid), ("late", t_late)):
                page.evaluate("ms => window.__seek(ms)", ts)
                m_err = page.evaluate("() => window.__lastMotionError || null")
                if m_err:
                    errors.append(f"t={ts}ms 运行错误: {m_err}")
                if label in ("early", "late"):
                    snaps[label] = page.screenshot(type="png")

            audit = page.evaluate("() => window.__auditLayout()")
            if not audit.get("ok"):
                errors.append(f"布局审计未通过: {'; '.join(audit.get('issues') or [])}")
        finally:
            browser.close()

    if page_errors:
        errors.extend([f"页面异常: {e}" for e in page_errors[:3]])

    stats = _image_stats_and_diff(snaps["early"], snaps["late"]) if "early" in snaps and "late" in snaps else {}
    if stats:
        if stats["non_bg_late"] < 0.012:
            errors.append(f"画面几乎空白（有效图形像素仅 {stats['non_bg_late'] * 100:.2f}%）")
        if stats["mean_diff"] < 0.25:
            errors.append(f"画面缺少随时间演进的动态变化（早/晚帧像素差异 {stats['mean_diff']:.2f} < 0.25）")

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "stats": stats,
    }


def _extract_code_payload(raw_reply: str) -> Dict[str, Any]:
    """Parse JSON response or fall back to extracting a fenced JS block."""
    try:
        parsed = _extract_json_object(raw_reply)
        if isinstance(parsed, dict) and str(parsed.get("motion_code") or "").strip():
            return parsed
    except Exception:
        pass
    m = re.search(r"```(?:javascript|js)?\s*\n(.*?)```", raw_reply, re.DOTALL | re.IGNORECASE)
    if m:
        return {"motion_code": m.group(1).strip(), "motion_concept": "", "motion_tone": "auto"}
    raise ValueError("AI 动效设计师未返回有效的 motion_code")


def _build_motion_designer_prompt(
    scene: Scene,
    timeline_dict: Dict[str, Any],
    *,
    aspect_ratio: str,
    theme: str,
    concept_hint: str = "",
    prev_error: str = "",
    prev_code: str = "",
) -> str:
    beat_lines = []
    beats_tl = timeline_dict.get("beats") or []
    for bi, beat in enumerate(scene.beats):
        bt = beats_tl[bi] if bi < len(beats_tl) else {}
        s_ms = bt.get("local_start_ms", 0)
        e_ms = bt.get("local_end_ms", timeline_dict.get("duration_ms", 4000))
        spoken = " ".join(ln.text.strip() for ln in beat.lines)
        beat_lines.append(f"- Beat {bi} [{s_ms}ms .. {e_ms}ms]: 「{spoken}」")
    items_desc = json.dumps([it.model_dump() for it in scene.items], ensure_ascii=False) if scene.items else "[]"

    repair_block = ""
    if prev_error:
        repair_block = f"""
【上轮自动验收失败，必须修复以下错误】
错误信息：{prev_error}
上轮代码（请修复后完整重出）：
```js
{prev_code[:4000]}
```
"""

    hint_line = f"构思提示：{concept_hint.strip()}\n" if concept_hint.strip() else ""
    return f"""你是 stormzhang/Vox 风格极简信息动效设计师。请为下面一幕构思**贴题专属视觉隐喻**并写 35~65 行简洁 60fps 动效代码，直接快速输出 JSON，不要冗长推演。

画幅：{aspect_ratio} | 标题：{scene.title} | 副标题：{scene.subtitle} | 时长：{timeline_dict.get('duration_ms', 4000)}ms
{hint_line}精确逐拍口播（动效踩在每拍 start 上演进）：
{chr(10).join(beat_lines)}

硬约束：大留白极简 4 色、禁止文字列表卡、每拍有明确动态演进、文字零重叠、所有图形严格在 safeTop..safeBottom 内。
{TOOLKIT_API_SPEC}
{repair_block}
仅输出 JSON：{{"motion_concept":"20~40字构思","motion_tone":"light|dark","motion_code":"JS函数体"}}"""


def generate_motion_code_for_scene(
    scene: Scene,
    *,
    config: FactoryConfig,
    aspect_ratio: str = "3:4",
    theme: str = "editorial-motion",
    timeline_dict: Optional[Dict[str, Any]] = None,
    concept_hint: str = "",
    stage_dir: Optional[Path] = None,
    max_repairs: int = 2,
    verify_in_browser: bool = True,
) -> Dict[str, Any]:
    """Generate, validate, browser-verify, and auto-repair bespoke code_motion JS for one scene."""
    tl = timeline_dict or build_estimated_scene_timeline(scene, fps=60)
    eff_stage_dir = Path(stage_dir) if stage_dir is not None else (config.root_dir / "stage")
    width, height = (1920, 1080) if aspect_ratio == "16:9" else ((1080, 1440) if aspect_ratio == "3:4" else (1080, 1920))

    prev_err = ""
    prev_code = ""
    attempts = 0
    last_errors: List[str] = []

    for attempt in range(max_repairs + 1):
        attempts = attempt + 1
        prompt = _build_motion_designer_prompt(
            scene,
            tl,
            aspect_ratio=aspect_ratio,
            theme=theme,
            concept_hint=concept_hint or scene.motion_concept,
            prev_error=prev_err,
            prev_code=prev_code,
        )
        raw_reply = _call_llm_text(prompt, config)
        payload = _extract_code_payload(raw_reply)
        code = str(payload.get("motion_code") or "").strip()
        concept = str(payload.get("motion_concept") or concept_hint or scene.motion_concept or "").strip()[:200]
        tone = str(payload.get("motion_tone") or scene.motion_tone or "auto").strip().lower()
        if tone not in ("auto", "light", "dark"):
            tone = "auto"

        static_errs = validate_motion_code(code)
        if static_errs:
            last_errors = static_errs
            prev_err = "; ".join(static_errs)
            prev_code = code
            continue

        stats: Dict[str, Any] = {}
        if verify_in_browser and (eff_stage_dir / "index.html").is_file():
            sc_dict = scene.model_dump()
            sc_dict["template"] = "code_motion"
            sc_dict["motion_code"] = code
            sc_dict["motion_concept"] = concept
            sc_dict["motion_tone"] = tone
            ver = verify_motion_code_in_browser(
                sc_dict,
                tl,
                stage_dir=eff_stage_dir,
                width=width,
                height=height,
                aspect_ratio=aspect_ratio,
                theme=theme,
            )
            stats = ver.get("stats") or {}
            if not ver["ok"]:
                last_errors = ver["errors"]
                prev_err = "; ".join(ver["errors"])
                prev_code = code
                continue

        return {
            "ok": True,
            "motion_code": code,
            "motion_concept": concept,
            "motion_tone": tone,
            "attempts": attempts,
            "stats": stats,
            "errors": [],
        }

    return {
        "ok": False,
        "motion_code": prev_code,
        "motion_concept": concept_hint or scene.motion_concept,
        "motion_tone": scene.motion_tone,
        "attempts": attempts,
        "stats": {},
        "errors": last_errors or ["动效代码校验未通过"],
    }


def design_episode_code_motion(
    project_dir: Path,
    *,
    config: FactoryConfig,
    scene_ids: Optional[Sequence[str]] = None,
    max_scenes: int = 6,
    synthesize_timeline_first: bool = False,
    verify_in_browser: bool = True,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    check_cancelled: Optional[Callable[[], None]] = None,
) -> Dict[str, Any]:
    """Upgrade selected core scenes of a project into verified, timeline-synced code_motion scenes."""
    project_dir = Path(project_dir).resolve()
    script_path = project_dir / "script.yaml"
    if not script_path.is_file():
        raise FileNotFoundError(f"未找到分镜脚本: {script_path}")

    script = load_script(script_path)
    if synthesize_timeline_first:
        from factory.timeline import build_timeline_and_srt
        from factory.tts import create_tts_provider

        tts = create_tts_provider(
            config,
            cache_dir=project_dir / "work" / "tts_cache",
            profile=script.meta.tts.profile,
            explicit_provider=script.meta.tts.provider,
            explicit_voice=script.meta.tts.voice,
            explicit_resource_id=script.meta.tts.resource_id,
            speed=script.meta.tts.speed,
        )
        try:
            build_timeline_and_srt(script, project_dir, tts)
        finally:
            tts.close()

    skip_templates = {"slide_deck", "hero", "quote_excerpt", "split_media"}
    if scene_ids:
        wanted = set(scene_ids)
        targets = [sc for sc in script.scenes if sc.id in wanted and sc.template != "slide_deck"]
    else:
        targets = [sc for sc in script.scenes if sc.template not in skip_templates][: max(1, int(max_scenes))]

    total = len(targets)
    upgraded: List[Dict[str, Any]] = []
    failed: List[Dict[str, Any]] = []

    for idx, sc in enumerate(targets, start=1):
        if check_cancelled is not None:
            check_cancelled()
        if on_progress is not None:
            on_progress(idx - 1, max(1, total), f"正在为 {sc.id}「{sc.title or sc.template}」设计专属动效代码 ({idx}/{total})...")
        tl = _load_real_scene_timeline(project_dir, sc, fps=script.meta.fps)
        res = generate_motion_code_for_scene(
            sc,
            config=config,
            aspect_ratio=script.meta.aspect_ratio,
            theme=script.meta.theme,
            timeline_dict=tl,
            verify_in_browser=verify_in_browser,
        )
        if res["ok"]:
            sc.template = "code_motion"
            sc.motion_code = res["motion_code"]
            sc.motion_concept = res["motion_concept"]
            if res["motion_tone"] in ("auto", "light", "dark"):
                sc.motion_tone = res["motion_tone"]
            upgraded.append(
                {
                    "scene_id": sc.id,
                    "concept": sc.motion_concept,
                    "tone": sc.motion_tone,
                    "attempts": res["attempts"],
                }
            )
        else:
            failed.append({"scene_id": sc.id, "errors": res["errors"]})

    if upgraded:
        try:
            old_sc = load_script(script_path)
            save_script(old_sc, project_dir / "work" / "script_backup.yaml")
        except Exception:
            pass
        save_script(script, script_path)
        render_script_preview(script, project_dir / "script_preview.md")

    if on_progress is not None:
        on_progress(total, max(1, total), f"AI 专属动效设计完成：成功 {len(upgraded)} 幕，保留原模板 {len(failed)} 幕")

    return {
        "total_targeted": total,
        "upgraded_count": len(upgraded),
        "failed_count": len(failed),
        "upgraded": upgraded,
        "failed": failed,
    }
