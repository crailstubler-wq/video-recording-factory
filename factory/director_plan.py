from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from factory.ai_director import (
    MAX_SOURCE_CHARS,
    _collect_inputs,
    _sanitize_evidence,
    script_write_lock,
)
from factory.ai_polish import _call_llm_text, _extract_json_object
from factory.config import FactoryConfig
from factory.doc_digest import build_structured_source_digest
from factory.ingest import ingest_project_inputs
from factory.motion_coder import design_episode_code_motion
from factory.preview import render_script_preview
from factory.project_manifest import clear_narration_lock, record_skill_execution, refresh_project_manifest
from factory.schema import VideoScript, load_script, save_script
from factory.skill_registry import build_skill_runtime_context
from factory.stage_gate import confirm_stage

PLAN_FILENAME = "director_plan.json"

VISUAL_ARCHETYPES: Tuple[str, ...] = (
    "hero_statement",
    "stat_impact",
    "flow_mechanism",
    "split_contrast",
    "evidence_quote",
    "radial_summary",
)

VISUAL_ARCHETYPE_RULES: Dict[str, Dict[str, str]] = {
    "hero_statement": {
        "label": "反常识钩子/强冲突大字报",
        "rule": "超大焦点关键词 + 单一强视觉隐喻，禁止多卡片排排坐",
    },
    "stat_impact": {
        "label": "核心数据/金额/指标冲击",
        "rule": "M.heroStat 110–140px 巨型数字 + 右侧/下方权威依据卡",
    },
    "flow_mechanism": {
        "label": "业务链路/技术机制动态演进",
        "rule": "M.flowBand 或动态管道脉冲 + 异常缺口/回流闭环",
    },
    "split_contrast": {
        "label": "强烈对比/双轨对照",
        "rule": "M.splitStage 左右/上下鲜明冷暖对比，如表象 vs 真相、黑箱 vs 源码",
    },
    "evidence_quote": {
        "label": "政策/报告/案例原文剖析",
        "rule": "M.docCard 浮空文档 + 关键词划线高亮 + 印章定论",
    },
    "radial_summary": {
        "label": "全景闭环/体系收束",
        "rule": "中心枢纽 + 环形轨道/四象限验收刻度，禁止普通横排卡片",
    },
}

ARCHETYPE_DENSITY_BUDGETS: Dict[str, Dict[str, int]] = {
    "hero_statement": {"max_elements": 2, "max_label_chars": 10, "max_bullets_per_card": 2},
    "stat_impact": {"max_elements": 3, "max_label_chars": 12, "max_bullets_per_card": 3},
    "flow_mechanism": {"max_elements": 5, "max_label_chars": 8, "max_bullets_per_card": 1},
    "split_contrast": {"max_elements": 2, "max_label_chars": 10, "max_bullets_per_card": 3},
    "evidence_quote": {"max_elements": 4, "max_label_chars": 10, "max_bullets_per_card": 2},
    "radial_summary": {"max_elements": 5, "max_label_chars": 8, "max_bullets_per_card": 1},
}


def _sanitize_beat_actions(raw_actions: Any, lines: Sequence[str]) -> List[str]:
    """Sanitize optional beat_actions or derive concise default visual transitions from spoken_lines."""
    cleaned: List[str] = []
    if isinstance(raw_actions, list):
        for act in raw_actions:
            s = str(act or "").strip()
            if s:
                cleaned.append(s[:60])
    elif isinstance(raw_actions, str) and raw_actions.strip():
        cleaned = [x.strip()[:60] for x in raw_actions.splitlines() if x.strip()]

    if cleaned:
        return cleaned[:8]

    strip_punct = " \t\r\n。！？，、；：.,!?;:—-–·"
    clause_re = re.compile(r"[，,：:；;。！？!?—–]+")
    derived: List[str] = []
    total = len(lines)
    for idx, ln in enumerate(lines[:8]):
        s = str(ln or "").strip(strip_punct)
        clauses = [c.strip(strip_punct) for c in clause_re.split(s) if c.strip(strip_punct)]
        cue = (clauses[0] if clauses else s)[:16] or f"第{idx + 1}拍要点"
        if idx == 0:
            derived.append(f"主视觉登场：{cue}")
        elif total >= 2 and idx == total - 1:
            derived.append(f"底部结论收束：{cue}")
        else:
            derived.append(f"动态推进演进：{cue}")
    return derived or ["主视觉登场并动态演进"]

_ARCHETYPE_STAT_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:%|％|亿|万|倍|美元|元|Mbps|Gbps|KB|MB|GB|ms|秒|分钟|小时|天|年|次|个)"
)


def _match_archetype_affinities(
    title: str,
    metaphor: str,
    lines: Sequence[str],
    *,
    index: int,
    total: int,
) -> List[str]:
    text = f"{title} {metaphor} {' '.join(lines)}"
    low = text.lower()
    matches: List[str] = []

    has_hook = any(k in text for k in ("？", "?", "吗", "误区", "反常识", "偷工减料", "其实", "并非", "钩子", "居然"))
    has_summary = any(k in text for k in ("总结", "闭环", "收束", "体系", "清单", "落地", "全景", "原则", "验收", "四象限", "环形", "枢纽"))
    has_contrast = any(
        k in text for k in ("对比", "对照", "双轨", "表象", "反差", "左右", "上下", "黑箱", "源码", "区别", "传统", "一边")
    ) or (" vs " in low or "vs." in low or "vs" in title.lower())
    has_evidence = any(
        k in text for k in ("规范", "政策", "报告", "公告", "白皮书", "原文", "条款", "案例", "标准", "央行", "证言", "引述", "文件", "审计", "印章")
    )
    has_stat = bool(_ARCHETYPE_STAT_RE.search(text)) or any(
        k in text for k in ("数据", "金额", "占比", "峰值", "指标", "千兆", "零点", "百万", "亿元", "巨型数字")
    )
    has_flow = any(
        k in text for k in ("流程", "链路", "管道", "机制", "步骤", "路径", "节点", "切换", "心跳", "绕过", "回流", "演进", "传输", "架构", "篡改", "审批", "放行")
    )

    if index == 0 and has_hook:
        matches.append("hero_statement")
    if total >= 2 and index == total - 1 and has_summary:
        matches.append("radial_summary")
    if has_contrast:
        matches.append("split_contrast")
    if has_evidence:
        matches.append("evidence_quote")
    if has_stat:
        matches.append("stat_impact")
    if has_flow:
        matches.append("flow_mechanism")
    if has_summary and "radial_summary" not in matches:
        matches.append("radial_summary")
    if has_hook and "hero_statement" not in matches:
        matches.append("hero_statement")
    return matches


def _infer_visual_archetype(
    title: str,
    metaphor: str,
    lines: Sequence[str],
    *,
    index: int,
    total: int,
) -> str:
    matches = _match_archetype_affinities(title, metaphor, lines, index=index, total=total)
    if matches:
        return matches[0]
    if index == 0:
        return "hero_statement"
    if total >= 3 and index == total - 1:
        return "radial_summary"
    return VISUAL_ARCHETYPES[index % len(VISUAL_ARCHETYPES)]


def _pick_non_duplicate_archetype(
    prev_arch: str,
    next_explicit: Optional[str],
    title: str,
    metaphor: str,
    lines: Sequence[str],
    *,
    index: int,
    total: int,
) -> str:
    affinities = [
        a for a in _match_archetype_affinities(title, metaphor, lines, index=index, total=total) if a != prev_arch
    ]
    for cand in affinities:
        if cand != next_explicit:
            return cand
    if affinities:
        return affinities[0]

    # Deterministic rotation avoiding both prev_arch and next_explicit
    n = len(VISUAL_ARCHETYPES)
    rotated = [VISUAL_ARCHETYPES[(index + offset) % n] for offset in range(n)]
    for cand in rotated:
        if cand != prev_arch and cand != next_explicit:
            return cand
    for cand in rotated:
        if cand != prev_arch:
            return cand
    return VISUAL_ARCHETYPES[0]


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def plan_path(project_dir: Path) -> Path:
    return Path(project_dir).resolve() / "work" / PLAN_FILENAME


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


def load_director_plan(project_dir: Path) -> Optional[Dict[str, Any]]:
    path = plan_path(project_dir)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) and isinstance(raw.get("scenes"), list) else None
    except (OSError, ValueError):
        return None


def sanitize_director_plan(
    raw: Dict[str, Any],
    *,
    default_title: str = "未命名策划案",
    aspect_ratio: str = "3:4",
    theme: str = "editorial-motion",
    fps: int = 60,
    target_duration_sec: Optional[int] = None,
    valid_sources: Optional[set[str]] = None,
    existing_revisions: Optional[List[str]] = None,
) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("导演策划案必须为 JSON 对象")
    raw_scenes = raw.get("scenes")
    if not isinstance(raw_scenes, list) or not raw_scenes:
        raise ValueError("导演策划案至少需要包含 1 幕分镜")

    valid_items = [item for item in raw_scenes if isinstance(item, dict)]
    total_valid = len(valid_items)
    explicit_archs: List[Optional[str]] = []
    for item in valid_items:
        ra = str(item.get("visual_archetype") or "").strip().lower()
        explicit_archs.append(ra if ra in VISUAL_ARCHETYPES else None)

    cleaned_scenes: List[Dict[str, Any]] = []
    used_ids: set[str] = set()
    for pos, item in enumerate(valid_items):
        idx = pos + 1
        sid = str(item.get("id") or f"s{idx:02d}").strip()
        if not sid or sid in used_ids:
            sid = f"s{idx:02d}"
        while sid in used_ids:
            idx += 1
            sid = f"s{idx:02d}"
        used_ids.add(sid)

        title = str(item.get("title") or f"第 {len(cleaned_scenes) + 1} 幕").strip()[:60]
        tone = str(item.get("motion_tone") or "light").strip().lower()
        if tone not in ("light", "dark", "auto"):
            tone = "light"
        metaphor = str(item.get("visual_metaphor") or item.get("motion_concept") or "").strip()[:320]
        if not metaphor:
            metaphor = f"围绕「{title}」用极简几何图形与弹簧动效演进核心机制。"

        raw_lines = item.get("spoken_lines")
        lines: List[str] = []
        if isinstance(raw_lines, list):
            for ln in raw_lines:
                s = str(ln or "").strip()
                if s:
                    lines.append(s[:120])
        elif isinstance(raw_lines, str) and raw_lines.strip():
            lines = [x.strip()[:120] for x in raw_lines.splitlines() if x.strip()]
        if not lines:
            lines = [f"下面看{title}的核心逻辑。"]

        arch = explicit_archs[pos] or _infer_visual_archetype(
            title, metaphor, lines, index=pos, total=total_valid
        )
        if cleaned_scenes and arch == cleaned_scenes[-1]["visual_archetype"]:
            next_exp = explicit_archs[pos + 1] if pos + 1 < total_valid else None
            arch = _pick_non_duplicate_archetype(
                cleaned_scenes[-1]["visual_archetype"],
                next_exp,
                title,
                metaphor,
                lines,
                index=pos,
                total=total_valid,
            )

        ev = _sanitize_evidence(item.get("evidence"), valid_sources) if valid_sources is not None else (
            item.get("evidence") if isinstance(item.get("evidence"), list) else []
        )
        capped_lines = lines[:8]
        density_budget = dict(ARCHETYPE_DENSITY_BUDGETS[arch])
        beat_actions = _sanitize_beat_actions(item.get("beat_actions"), capped_lines)
        cleaned_scenes.append(
            {
                "id": sid,
                "title": title,
                "motion_tone": tone,
                "visual_archetype": arch,
                "visual_metaphor": metaphor,
                "density_budget": density_budget,
                "beat_actions": beat_actions,
                "spoken_lines": capped_lines,
                "evidence": ev,
            }
        )

    if not cleaned_scenes:
        raise ValueError("导演策划案有效分镜为空")

    ar = str(raw.get("aspect_ratio") or aspect_ratio or "3:4").strip()
    if ar not in ("16:9", "9:16", "3:4"):
        ar = "3:4"
    eff_theme = str(raw.get("theme") or theme or "editorial-motion").strip()
    if eff_theme not in ("tech-dark", "biz-light", "warm-paper", "editorial-paper", "blueprint-tech", "editorial-motion"):
        eff_theme = "editorial-motion"
    try:
        eff_fps = int(raw.get("fps") or fps or 60)
    except (TypeError, ValueError):
        eff_fps = 60
    if eff_fps not in (24, 25, 30, 48, 50, 60):
        eff_fps = 60 if eff_theme == "editorial-motion" else 30

    raw_dur = raw.get("target_duration_sec", target_duration_sec)
    eff_dur: Optional[int] = None
    if raw_dur is not None and str(raw_dur).strip() != "":
        try:
            eff_dur = max(15, min(1800, int(raw_dur)))
        except (TypeError, ValueError):
            eff_dur = target_duration_sec

    revs = list(existing_revisions or [])
    if isinstance(raw.get("revision_notes"), list):
        for r in raw["revision_notes"]:
            sr = str(r or "").strip()
            if sr and sr not in revs:
                revs.append(sr)

    return {
        "schema_version": 1,
        "status": str(raw.get("status") or "draft"),
        "title": str(raw.get("title") or default_title).strip()[:80] or default_title,
        "subtitle": str(raw.get("subtitle") or "").strip()[:120],
        "hook": str(raw.get("hook") or "").strip()[:240],
        "audience": str(raw.get("audience") or "").strip()[:120],
        "aspect_ratio": ar,
        "theme": eff_theme,
        "fps": eff_fps,
        "target_duration_sec": eff_dur,
        "revision_notes": revs[-12:],
        "updated_at": _utc_now(),
        "scenes": cleaned_scenes,
    }


def save_director_plan(project_dir: Path, plan: Dict[str, Any]) -> Dict[str, Any]:
    existing = load_director_plan(project_dir) or {}
    clean = sanitize_director_plan(
        plan,
        default_title=existing.get("title") or Path(project_dir).name,
        aspect_ratio=existing.get("aspect_ratio") or "3:4",
        theme=existing.get("theme") or "editorial-motion",
        fps=int(existing.get("fps") or 60),
        target_duration_sec=existing.get("target_duration_sec"),
        existing_revisions=existing.get("revision_notes"),
    )
    _atomic_write_json(plan_path(project_dir), clean)
    return clean


def generate_director_plan(
    project_dir: Path,
    *,
    config: FactoryConfig,
    brief: str = "",
    target_duration_sec: Optional[int] = None,
    aspect_ratio: str = "3:4",
    theme: str = "editorial-motion",
    fps: int = 60,
) -> Dict[str, Any]:
    """Gate 1 & 2: Read source docs and co-plan a concise script + per-scene custom visual metaphors."""
    project_dir = Path(project_dir).resolve()
    docs, _ = _collect_inputs(project_dir)
    if not docs:
        raise ValueError("请先上传文档、抓取网页或粘贴正文素材，再启动制片智能体策划")

    digest_info = build_structured_source_digest(docs, max_chars=min(MAX_SOURCE_CHARS, 12000))
    source_text = digest_info.get("digest_text") or ""
    valid_sources = {rel for rel, _ in docs}
    valid_list = "、".join(sorted(valid_sources))
    dur_hint = f"约 {int(target_duration_sec)} 秒" if target_duration_sec else "约 90~120 秒（5~7 幕）"
    focus_hint = brief.strip() or "提炼最抓人的反常识冲突、底层原理与硬核证据，让观众一眼看懂。"

    archetype_spec_lines = "\n".join(
        f"   - `{k}`：{VISUAL_ARCHETYPE_RULES[k]['label']}（{VISUAL_ARCHETYPE_RULES[k]['rule']}）"
        for k in VISUAL_ARCHETYPES
    )

    prompt = f"""你是顶级科普短视频制片导演（参考 stormzhang / Vox 极简信息动效风格）。
先不要写代码，请通读素材，帮用户策划一份**结构清晰、逻辑递进、每幕都有量身定制视觉隐喻与专属构图原型**的导演策划案 JSON，直接快速输出 JSON，不要多余解释。

【目标】时长：{dur_hint} | 画幅：{aspect_ratio} | 讲解侧重点：{focus_hint}
【可用原文路径（仅能引用这里面的路径）】{valid_list}

【策划铁律】
1. **反常识钩子开场**：第 1 幕先抛观众最容易误解的问题或冲突，再层层拆解，最后收口闭环。
2. **每幕必填 `visual_archetype`（6 大视觉构图原型，严格按内容本质选型）**：
{archetype_spec_lines}
   - 选型硬准则：反常识钩子 -> `hero_statement`；核心大数字/金额/指标 -> `stat_impact`；多步业务链路/技术机制 -> `flow_mechanism`；强烈对比/双轨对照 -> `split_contrast`；政策/报告/案例原文剖析 -> `evidence_quote`；收尾体系/全景闭环 -> `radial_summary`。
   - **HARD RULE（绝对红线）**：相邻两幕绝对禁止使用相同的 `visual_archetype`！严禁连续多幕套用同一种卡片排布！
3. **每幕专属视觉隐喻与分拍动作（严禁套话、严禁列表卡片）**：`visual_metaphor` 必须具体写出这一幕画什么物体、怎么动、怎么随口播变化（例如“上半区防火墙双粗管数据洪流 vs 下半区网闸机械摆渡开关左右交替通断”“千兆粗管道里飘过一粒 0.002% 蓝色脉冲点”）；可选填 `beat_actions` 数组（与 `spoken_lines` 一一对应的简短画面动作，每拍 10~24 字）。
4. **明暗情绪节奏**：整体以 `light`（暖石纸底）为主，在数据冲击、危机转折或收尾闭环安排 1~2 幕 `dark`（炭黑暗场）。
5. **口播自然简短**：每幕 `spoken_lines` 放 3~4 句口语短句，每句 12~24 汉字，全部事实数据严格忠于原文。

仅输出严格 JSON：
{{
  "title": "吸引人的主标题",
  "subtitle": "一句话副标题",
  "hook": "一句话说明整片反常识钩子与叙事主线",
  "audience": "目标观众画像",
  "scenes": [
    {{
      "id": "s01",
      "title": "两段式短标题（可用，或：分隔，后半句高亮）",
      "motion_tone": "light 或 dark",
      "visual_archetype": "hero_statement | stat_impact | flow_mechanism | split_contrast | evidence_quote | radial_summary",
      "visual_metaphor": "35~90字具体描述本幕定制画面与动态演进过程",
      "beat_actions": ["第1拍简短画面动作", "第2拍简短画面动作", "第3拍简短画面动作"],
      "spoken_lines": ["第1句口播短句。", "第2句口播短句。", "第3句口播短句。"],
      "evidence": [{{"source": "{next(iter(sorted(valid_sources)))}", "section": "章节", "excerpt": "简短原文依据"}}]
    }}
  ]
}}

素材摘要：
{source_text}
"""
    raw_reply = _call_llm_text(prompt, config)
    parsed = _extract_json_object(raw_reply)
    plan = sanitize_director_plan(
        parsed,
        default_title=project_dir.name,
        aspect_ratio=aspect_ratio,
        theme=theme,
        fps=fps,
        target_duration_sec=target_duration_sec,
        valid_sources=valid_sources,
    )
    _atomic_write_json(plan_path(project_dir), plan)
    return plan


def revise_director_plan(
    project_dir: Path,
    *,
    config: FactoryConfig,
    feedback: str,
    current_plan: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Revise an existing DirectorPlan according to user's natural-language feedback."""
    project_dir = Path(project_dir).resolve()
    fb = str(feedback or "").strip()
    if not fb:
        raise ValueError("请输入你对策划案的修改意见")

    base = current_plan or load_director_plan(project_dir)
    if not base:
        raise ValueError("尚未生成导演策划案，请先生成初版策划案")

    docs, _ = _collect_inputs(project_dir)
    valid_sources = {rel for rel, _ in docs} if docs else None

    prompt = f"""你是制片导演，请严格按照用户的修改意见，调整下面的视频导演策划案 JSON（保留未提及修改的优秀部分，只改用户要求改的地方；每幕必须保留有效的 `visual_archetype` 且相邻两幕不得重复），仅输出更新后的完整 JSON：

【用户修改意见】
{fb}

【当前策划案 JSON】
{json.dumps(base, ensure_ascii=False)}
"""
    raw_reply = _call_llm_text(prompt, config)
    parsed = _extract_json_object(raw_reply)
    revs = list(base.get("revision_notes") or [])
    revs.append(fb[:160])
    updated = sanitize_director_plan(
        parsed,
        default_title=base.get("title") or project_dir.name,
        aspect_ratio=base.get("aspect_ratio") or "3:4",
        theme=base.get("theme") or "editorial-motion",
        fps=int(base.get("fps") or 60),
        target_duration_sec=base.get("target_duration_sec"),
        valid_sources=valid_sources,
        existing_revisions=revs,
    )
    _atomic_write_json(plan_path(project_dir), updated)
    return updated


def _parse_tts_spec(raw_profile: str, speed: float = 1.04) -> Dict[str, Any]:
    """Normalize composite UI voice keys like 'volc:<speaker>' or 'qwen:<voice>' into TTSOptions dict."""
    val = str(raw_profile or "draft").strip() or "draft"
    if val.startswith("volc:"):
        voice = val[len("volc:"):].strip()
        res_id = "seed-tts-3.0" if "_v3_" in voice or "uranus" in voice else "seed-tts-2.0"
        return {
            "profile": "pro",
            "provider": "volcengine",
            "voice": voice,
            "resource_id": res_id,
            "speed": speed,
        }
    if val.startswith("qwen:"):
        voice = val[len("qwen:"):].strip()
        return {
            "profile": "qwen",
            "provider": "qwen",
            "voice": voice,
            "resource_id": "",
            "speed": speed,
        }
    if val.startswith("clone:"):
        alias = val[len("clone:"):].strip() or "my-voice"
        return {"profile": alias, "speed": speed}
    return {"profile": val, "speed": speed}


def _build_skeleton_items(sc: Dict[str, Any]) -> List[Dict[str, str]]:
    """Derive 2-4 real structured items from spoken_lines/visual_metaphor so skeleton previews never show placeholders."""
    metaphor = str(sc.get("visual_metaphor") or sc.get("motion_concept") or "").strip()
    metaphor_short = metaphor[:24].strip()
    raw_lines = [str(ln or "").strip() for ln in (sc.get("spoken_lines") or []) if str(ln or "").strip()]
    strip_punct = " \t\r\n。！？，、；：.,!?;:—-–·"
    clause_re = re.compile(r"[，,：:；;。！？!?—–]+")

    items: List[Dict[str, str]] = []
    for ln in raw_lines[:4]:
        cleaned = ln.strip(strip_punct)
        if not cleaned:
            continue
        clauses = [c.strip(strip_punct) for c in clause_re.split(cleaned) if c.strip(strip_punct)]
        if len(clauses) >= 2 and 2 <= len(clauses[0]) <= 14:
            title = clauses[0]
            detail = "，".join(clauses[1:]).strip(strip_punct)[:24]
        elif len(cleaned) <= 14:
            title = cleaned
            detail = metaphor_short
        else:
            title = cleaned[:14].rstrip(strip_punct) or cleaned[:14]
            detail = cleaned[len(title):].lstrip(strip_punct)[:24]
        if len(detail) < 2 and metaphor_short:
            detail = metaphor_short
        items.append({"title": title[:14], "detail": detail[:24].strip()})

    if len(items) < 2:
        if len(raw_lines) == 1:
            cleaned = raw_lines[0].strip(strip_punct)
            clauses = [c.strip(strip_punct) for c in clause_re.split(cleaned) if c.strip(strip_punct)]
            if len(clauses) >= 2:
                second_title = clauses[1][:14].rstrip(strip_punct) or clauses[1][:14]
                second_detail = "，".join(clauses[2:]).strip(strip_punct)[:24] or metaphor_short
                items.append({"title": second_title, "detail": second_detail[:24].strip()})
        if len(items) < 2:
            fallback_src = metaphor or str(sc.get("title") or "核心机制").strip(strip_punct)
            m_clauses = [c.strip(strip_punct) for c in clause_re.split(fallback_src) if c.strip(strip_punct)]
            fb_title = (m_clauses[0] if m_clauses else fallback_src)[:14].rstrip(strip_punct) or "核心要点"
            fb_detail = (
                "，".join(m_clauses[1:]).strip(strip_punct)[:24]
                if len(m_clauses) >= 2
                else fallback_src[len(fb_title):].lstrip(strip_punct)[:24]
            )
            if not fb_detail:
                fb_detail = str(sc.get("title") or "")[:24]
            items.append({"title": fb_title[:14], "detail": fb_detail[:24].strip()})

    return items[:4]


def commit_director_plan(
    project_dir: Path,
    *,
    config: FactoryConfig,
    plan: Optional[Dict[str, Any]] = None,
    tts_profile: str = "draft",
    bgm: str = "minimal-doc",
    bgm_volume: float = 0.12,
    sfx: bool = True,
    synthesize_audio: bool = True,
    generate_code: bool = True,
    verify_in_browser: bool = True,
    enable_vlm_review: bool = True,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    check_cancelled: Optional[Callable[[], None]] = None,
) -> Dict[str, Any]:
    """Gate 3 entry: Commit approved plan -> script.yaml -> optional TTS timeline -> per-scene 60fps code_motion."""
    project_dir = Path(project_dir).resolve()
    raw_plan = plan or load_director_plan(project_dir)
    if not raw_plan:
        raise ValueError("未找到可确认的导演策划案")

    clean_plan = save_director_plan(project_dir, {**raw_plan, "status": "approved"})
    ingest_project_inputs(project_dir)

    script_scenes: List[Dict[str, Any]] = []
    for sc in clean_plan["scenes"]:
        beats = [
            {"id": f"b{bi:02d}", "lines": [{"text": ln}]}
            for bi, ln in enumerate(sc["spoken_lines"], start=1)
        ]
        arch = str(sc.get("visual_archetype") or "").strip().lower()
        motion_variant = arch if arch in VISUAL_ARCHETYPES else "bridge_flow"
        eff_budget = dict(
            sc.get("density_budget")
            or ARCHETYPE_DENSITY_BUDGETS.get(arch, ARCHETYPE_DENSITY_BUDGETS["flow_mechanism"])
        )
        eff_actions = list(sc.get("beat_actions") or _sanitize_beat_actions(None, sc["spoken_lines"]))
        script_scenes.append(
            {
                "id": sc["id"],
                "template": "motion_metaphor",
                "title": sc["title"],
                "motion_tone": sc["motion_tone"],
                "motion_variant": motion_variant,
                "motion_concept": sc["visual_metaphor"],
                "motion_spec": {
                    "visual_archetype": sc["visual_archetype"],
                    "density_budget": eff_budget,
                    "beat_actions": eff_actions,
                },
                "items": _build_skeleton_items(sc),
                "evidence": sc.get("evidence") or [],
                "beats": beats,
            }
        )

    eff_theme = clean_plan["theme"]
    eff_fps = int(clean_plan["fps"] or (60 if eff_theme == "editorial-motion" else 30))
    script = VideoScript.model_validate(
        {
            "meta": {
                "title": clean_plan["title"],
                "subtitle": clean_plan.get("subtitle") or clean_plan.get("hook") or "",
                "aspect_ratio": clean_plan["aspect_ratio"],
                "fps": eff_fps,
                "theme": eff_theme,
                "transition": "fade",
                "transition_ms": 220,
                "bgm": bgm,
                "bgm_volume": max(0.0, min(0.5, float(bgm_volume))),
                "sfx": bool(sfx),
                "target_duration_sec": clean_plan.get("target_duration_sec"),
                "tts": _parse_tts_spec(tts_profile, speed=1.04),
            },
            "scenes": script_scenes,
        }
    )

    script_path = project_dir / "script.yaml"
    with script_write_lock(project_dir):
        if script_path.is_file():
            try:
                save_script(load_script(script_path), project_dir / "work" / "script_backup.yaml")
            except Exception:
                pass
        save_script(script, script_path)
        render_script_preview(script, project_dir / "script_preview.md")
        clear_narration_lock(project_dir)

    eff_skill_ctx = build_skill_runtime_context(project_dir, root_dir=config.root_dir)
    if eff_skill_ctx is not None:
        record_skill_execution(
            project_dir,
            action="director_plan_commit",
            skill_id=eff_skill_ctx["skill_id"],
            skill_version=eff_skill_ctx["version"],
            skills_root=config.root_dir,
            detail={"scene_count": len(script.scenes), "generate_code": bool(generate_code)},
        )
    else:
        refresh_project_manifest(project_dir, skills_root=config.root_dir)

    total_steps = len(script.scenes) + (1 if synthesize_audio else 0)
    done_steps = 0

    if check_cancelled is not None:
        check_cancelled()

    timeline_ready = False
    duration_sec = 0.0
    if synthesize_audio:
        if on_progress is not None:
            on_progress(0, max(1, total_steps), "正在合成配音并计算精确毫秒时间轴...")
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
            manifest, _ = build_timeline_and_srt(script, project_dir, tts)
            timeline_ready = True
            duration_sec = round(manifest.total_duration_ms / 1000.0, 2)
        finally:
            tts.close()
        done_steps += 1

    motion_summary: Dict[str, Any] = {
        "total_targeted": 0,
        "upgraded_count": 0,
        "failed_count": 0,
        "upgraded": [],
        "failed": [],
    }
    if generate_code:
        if check_cancelled is not None:
            check_cancelled()
        motion_summary = design_episode_code_motion(
            project_dir,
            config=config,
            scene_ids=[sc.id for sc in script.scenes],
            max_scenes=len(script.scenes),
            synthesize_timeline_first=False,
            verify_in_browser=verify_in_browser,
            enable_vlm_review=enable_vlm_review,
            on_progress=(
                (lambda c, t, msg: on_progress(done_steps + c, max(1, total_steps), msg))
                if on_progress is not None
                else None
            ),
            check_cancelled=check_cancelled,
        )

    confirm_stage(project_dir, "script")
    if timeline_ready:
        confirm_stage(project_dir, "voice")

    return {
        "ok": True,
        "scene_count": len(script.scenes),
        "timeline_ready": timeline_ready,
        "duration_sec": duration_sec,
        "upgraded_count": motion_summary["upgraded_count"],
        "failed_count": motion_summary["failed_count"],
        "upgraded": motion_summary["upgraded"],
        "failed": motion_summary["failed"],
    }
