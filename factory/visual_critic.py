from __future__ import annotations

import base64
import io
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from PIL import Image

from factory.config import FactoryConfig
from factory.schema import VideoScript, load_script


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _atomic_write_json(dst: Path, payload: Dict[str, Any]) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=dst.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _read_json(path: Path) -> Optional[Dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _run_heuristic_critique(
    script: VideoScript,
    layout_audit: Optional[Dict[str, Any]],
    qa_report: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    suggestions: List[Dict[str, str]] = []
    penalty = 0

    # 1. Template monotony (>= 3 consecutive identical non-slide_deck templates)
    run_tpl = ""
    run_ids: List[str] = []
    for sc in list(script.scenes) + [None]:
        if sc is not None and sc.template != "slide_deck" and sc.template == run_tpl:
            run_ids.append(sc.id)
            continue
        if len(run_ids) >= 3:
            penalty += 8
            suggestions.append(
                {
                    "scene_id": run_ids[1],
                    "severity": "warn",
                    "dimension": "variety",
                    "issue": f"连续 {len(run_ids)} 幕使用相同模板「{run_tpl}」（{', '.join(run_ids[:4])}）",
                    "action": "建议改用 metric_chart、quote_excerpt、keyword_morph 或 cause_chain 增强视觉节奏变化",
                }
            )
        if sc is not None and sc.template != "slide_deck":
            run_tpl = sc.template
            run_ids = [sc.id]
        else:
            run_tpl = ""
            run_ids = []

    # 2. Text / item density & beat pacing
    for sc in script.scenes:
        item_count = len(sc.items or [])
        if item_count >= 6:
            penalty += 6
            suggestions.append(
                {
                    "scene_id": sc.id,
                    "severity": "warn",
                    "dimension": "density",
                    "issue": f"单页包含 {item_count} 条要点，视觉信息过密",
                    "action": "建议拆分为 2 幕或精简到 3~4 条核心要点",
                }
            )
        spoken_chars = sum(len(ln.text.strip()) for b in sc.beats for ln in b.lines)
        if spoken_chars > 160 and len(sc.beats) <= 1:
            penalty += 6
            suggestions.append(
                {
                    "scene_id": sc.id,
                    "severity": "warn",
                    "dimension": "pacing",
                    "issue": f"单节拍口播达 {spoken_chars} 字，画面缺少阶段变化",
                    "action": "建议拆分为多个节拍并配合逐项弹出或重点框",
                }
            )

    # 3. Layout & coverage audit findings
    if isinstance(layout_audit, dict):
        for sc in script.scenes:
            info = layout_audit.get(sc.id)
            if not isinstance(info, dict):
                continue
            cov = info.get("coverage")
            if isinstance(cov, dict):
                hidden = cov.get("hidden_indices") or []
                if cov.get("ok") is False or (isinstance(hidden, list) and len(hidden) > 0):
                    penalty += 15
                    suggestions.append(
                        {
                            "scene_id": sc.id,
                            "severity": "error",
                            "dimension": "coverage",
                            "issue": f"存在未展示的内容项（索引: {', '.join(str(x) for x in hidden[:6])}）",
                            "action": "补齐节拍 reveal_index 覆盖全部要点",
                        }
                    )
            cap = info.get("caption_metrics")
            if isinstance(cap, dict) and cap.get("below_floor"):
                penalty += 6
                suggestions.append(
                    {
                        "scene_id": sc.id,
                        "severity": "warn",
                        "dimension": "readability",
                        "issue": f"字幕字号偏小（{cap.get('min_caption_px')}px < {cap.get('floor_px')}px）",
                        "action": "将长字幕拆成 18~24 字短句以提高移动端可读性",
                    }
                )
            if not info.get("ok", True):
                issues = info.get("issues") or ["布局溢出或与字幕重叠"]
                non_cov = [str(i) for i in issues if "内容覆盖不全" not in str(i)]
                if non_cov:
                    penalty += 12
                    suggestions.append(
                        {
                            "scene_id": sc.id,
                            "severity": "error",
                            "dimension": "layout",
                            "issue": non_cov[0],
                            "action": "精简标题/卡片文案或调整排版模板",
                        }
                    )

    # 4. QA report signals (visual_pace, fact_grounding, duration target drift)
    if isinstance(qa_report, dict):
        checks = qa_report.get("checks") or {}
        vp = checks.get("visual_pace") if isinstance(checks, dict) else None
        if isinstance(vp, dict):
            for seg in (vp.get("weak_segments") or [])[:5]:
                if not isinstance(seg, dict):
                    continue
                penalty += 5
                dur = float(seg.get("duration_sec") or 0.0)
                suggestions.append(
                    {
                        "scene_id": str(seg.get("scene_id") or ""),
                        "severity": "warn",
                        "dimension": "pacing",
                        "issue": f"画面连续静止 {dur:.1f} 秒（{seg.get('start_sec')}s–{seg.get('end_sec')}s）",
                        "action": "补充聚光框、划线动画、图标锚点或拆分成两个节拍",
                    }
                )
        fg = checks.get("fact_grounding") if isinstance(checks, dict) else None
        if isinstance(fg, dict):
            ungrounded = fg.get("ungrounded_claims") or []
            if ungrounded:
                penalty += min(12, 4 * len(ungrounded))
                sample = ungrounded[0]
                loc = str(sample.get("location") or "") if isinstance(sample, dict) else ""
                sid = loc.split("/", 1)[0] if "/" in loc else ""
                raw_claim = str(sample.get("raw") or sample) if isinstance(sample, dict) else str(sample)
                suggestions.append(
                    {
                        "scene_id": sid,
                        "severity": "warn",
                        "dimension": "grounding",
                        "issue": f"发现 {len(ungrounded)} 处待核对数字断言（如 {raw_claim}）",
                        "action": "核对原始文档数据或补充 evidence 来源引用",
                    }
                )
        target_sec = script.meta.target_duration_sec
        ds = checks.get("duration_sync") if isinstance(checks, dict) else None
        if target_sec and isinstance(ds, dict) and float(ds.get("video_ms") or 0) > 0:
            actual_sec = float(ds["video_ms"]) / 1000.0
            drift_ratio = abs(actual_sec - target_sec) / float(target_sec)
            if drift_ratio > 0.25:
                penalty += 5
                suggestions.append(
                    {
                        "scene_id": "",
                        "severity": "warn",
                        "dimension": "duration",
                        "issue": f"实际时长 {actual_sec:.1f}s 与目标时长 {target_sec}s 偏差 {int(round(drift_ratio * 100))}%",
                        "action": "增减分镜台词或调整语速以贴合目标时长",
                    }
                )

    score = max(0, min(100, 100 - penalty))
    if not suggestions:
        summary = "确定性视觉巡检通过：排版多样、密度适中、节奏清晰，未发现明显视觉短板。"
    else:
        err_cnt = sum(1 for s in suggestions if s["severity"] == "error")
        warn_cnt = len(suggestions) - err_cnt
        summary = f"确定性视觉巡检发现 {err_cnt} 项严重问题、{warn_cnt} 项优化建议，综合评分 {score} 分。"

    return {
        "score": score,
        "summary": summary,
        "suggestions": suggestions,
    }


def _encode_contact_sheet_b64(sheet_path: Path, max_dim: int = 1280) -> str:
    with Image.open(sheet_path) as im:
        rgb = im.convert("RGB")
        if max(rgb.width, rgb.height) > max_dim:
            rgb.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=82)
        return base64.b64encode(buf.getvalue()).decode("ascii")


def _extract_json_payload(raw_text: str) -> Dict[str, Any]:
    txt = (raw_text or "").strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", txt)
    if m:
        txt = m.group(1).strip()
    start = txt.find("{")
    end = txt.rfind("}")
    if start >= 0 and end > start:
        txt = txt[start : end + 1]
    data = json.loads(txt)
    if not isinstance(data, dict):
        raise ValueError("VLM 返回结果不是 JSON 对象")
    return data


def _call_openai_compat_vlm(
    sheet_path: Path,
    script: VideoScript,
    config: FactoryConfig,
) -> Dict[str, Any]:
    base_url = config.get("LLM_BASE_URL").rstrip("/")
    api_key = config.get("LLM_API_KEY")
    model = config.get("LLM_MODEL")
    b64 = _encode_contact_sheet_b64(sheet_path, max_dim=1280)
    scene_list = ", ".join(f"{sc.id}({sc.template})" for sc in script.scenes[:24])
    prompt = (
        f"你是视频视觉设计总监。请审阅这张分镜联系表（contact sheet），当前主题为 {script.meta.theme}，"
        f"画幅 {script.meta.aspect_ratio}，分镜列表：{scene_list}。\n"
        "请只输出合法 JSON 对象，字段如下：\n"
        '{"score": 0-100整数, "summary": "一句话总评", '
        '"suggestions": [{"scene_id": "分镜ID或空", "severity": "error|warn|info", '
        '"dimension": "layout|variety|readability|pacing|contrast", "issue": "问题描述", "action": "可执行改进建议"}]}'
    )
    resp = httpx.post(
        f"{base_url}/chat/completions",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": model,
            "temperature": 0.2,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                    ],
                }
            ],
        },
        timeout=30.0,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"VLM 请求失败: HTTP {resp.status_code}")
    body = resp.json()
    content = (((body.get("choices") or [{}])[0].get("message") or {}).get("content")) or ""
    parsed = _extract_json_payload(str(content))
    raw_score = parsed.get("score")
    if isinstance(raw_score, bool) or not isinstance(raw_score, (int, float)):
        raise ValueError("VLM 返回缺少有效 score")
    score = max(0, min(100, int(round(float(raw_score)))))
    summary = str(parsed.get("summary") or "").strip() or f"VLM 视觉鉴赏完成，综合评分 {score} 分。"
    clean_sug: List[Dict[str, str]] = []
    for item in parsed.get("suggestions") or []:
        if not isinstance(item, dict):
            continue
        sev = str(item.get("severity") or "warn").strip().lower()
        if sev not in ("error", "warn", "info"):
            sev = "warn"
        clean_sug.append(
            {
                "scene_id": str(item.get("scene_id") or "").strip(),
                "severity": sev,
                "dimension": str(item.get("dimension") or "visual").strip()[:24],
                "issue": str(item.get("issue") or "").strip()[:200],
                "action": str(item.get("action") or "").strip()[:200],
            }
        )
    return {"score": score, "summary": summary, "suggestions": clean_sug}


def critique_contact_sheet(
    project_dir: Path,
    *,
    config: Optional[FactoryConfig] = None,
    use_vlm: bool = True,
) -> Dict[str, Any]:
    """Run deterministic visual critique plus optional single-image VLM review on `output/contact_sheet.jpg`."""
    pdir = Path(project_dir).resolve()
    script_path = pdir / "script.yaml"
    if not script_path.is_file():
        raise FileNotFoundError(f"未找到分镜脚本: {script_path}")

    script = load_script(script_path)
    sheet_path = pdir / "output" / "contact_sheet.jpg"
    sheet_present = sheet_path.is_file()
    layout_audit = _read_json(pdir / "work" / "layout_audit.json")
    qa_report = _read_json(pdir / "output" / "qa_report.json")

    heuristic = _run_heuristic_critique(script, layout_audit, qa_report)
    mode = "heuristic"
    vlm_note = ""
    result_core = heuristic

    vlm_ready = bool(
        use_vlm
        and config is not None
        and sheet_present
        and config.get("LLM_MODE") == "openai_compat"
        and config.get("LLM_API_KEY")
        and config.get("LLM_BASE_URL")
        and config.get("LLM_MODEL")
    )
    if vlm_ready and config is not None:
        try:
            result_core = _call_openai_compat_vlm(sheet_path, script, config)
            mode = "vlm"
        except Exception:
            mode = "heuristic"
            vlm_note = "当前模型不支持多模态识图或请求失败，已自动使用确定性视觉巡检"
    elif use_vlm and not sheet_present:
        vlm_note = "尚未生成联系表（output/contact_sheet.jpg），已使用确定性视觉巡检"

    payload: Dict[str, Any] = {
        "score": int(result_core["score"]),
        "mode": mode,
        "summary": str(result_core["summary"]),
        "suggestions": list(result_core["suggestions"]),
        "contact_sheet_present": sheet_present,
        "vlm_note": vlm_note,
        "checked_at": _utc_now_iso(),
    }
    _atomic_write_json(pdir / "work" / "visual_critic.json", payload)
    return payload
