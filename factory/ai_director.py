from __future__ import annotations

import json
import math
import os
import re
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from weakref import WeakValueDictionary

from PIL import Image

from factory.ai_polish import POLISH_STYLES, _call_llm_text, _extract_json_object
from factory.config import FactoryConfig
from factory.doc_digest import build_structured_source_digest
from factory.ingest import DOC_EXTS, IMG_EXTS, extract_docx_images, extract_text_from_file, ingest_project_inputs
from factory.preview import render_script_preview
from factory.project_manifest import clear_narration_lock, record_skill_execution, refresh_project_manifest
from factory.schema import (
    AspectRatioType,
    ThemeType,
    VideoScript,
    load_script,
    save_script,
)
from factory.skill_registry import build_skill_runtime_context

MAX_SOURCE_CHARS = 18000
ALLOWED_DIRECTOR_TEMPLATES = {
    "hero",
    "section",
    "bullets",
    "split_media",
    "flow",
    "timeline",
    "cause_chain",
    "comparison",
    "quote_code",
    "quote_excerpt",
    "metric_chart",
    "keyword_morph",
    "cutaway_3d",
    "motion_metaphor",
    "motion_ui_card",
    "motion_matrix",
    "motion_trend",
    "code_motion",
    "summary",
}
_ALLOWED_BGM_PRESETS = {"none", "warm-piano", "tech-pulse", "minimal-doc"}
_ICON_KEY_RE = re.compile(r"^[a-z0-9_]{1,32}$")
_CUTAWAY_PRESET_RE = re.compile(r"^[a-z0-9_-]{1,40}$")
_CUTAWAY_SPEC_KEYS = ("shell_label", "peel_from", "peel_to", "camera", "nodes", "flows")
_MOTION_TONES = {"auto", "light", "dark"}
_MOTION_VARIANTS = {
    "wall_bypass",
    "bridge_flow",
    "ladder_steps",
    "tamper_diff",
    "announcement",
    "social_quote",
    "combo",
    "line",
    "big_number",
}
_MOTION_SPEC_KEYS = {
    "wall_label",
    "blocked_label",
    "target_label",
    "bypass_label",
    "pass_label",
    "outcome_label",
    "card_title",
    "card_meta",
    "stamp_prefix",
    "stamp_word",
    "before_text",
    "after_text",
    "action_label",
    "result_label",
    "quote",
    "summary_bar",
    "dot_count",
    "from_count",
    "to_count",
    "unit",
    "from_label",
    "to_label",
    "footnote",
    "domino_count",
    "domino_label",
    "domino_start_ms",
}

_script_locks_guard = threading.Lock()
_script_locks: WeakValueDictionary[Path, threading.RLock] = WeakValueDictionary()


def script_write_lock(project_dir: Path) -> threading.RLock:
    """Serialize final script updates in this process, including manual saves."""
    project_dir = project_dir.resolve()
    with _script_locks_guard:
        lock = _script_locks.get(project_dir)
        if lock is None:
            lock = threading.RLock()
            _script_locks[project_dir] = lock
        return lock


@dataclass
class PreparedDirectorScript:
    script: VideoScript
    source_digest: Dict[str, Any]
    skill_context: Optional[Dict[str, Any]]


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


def _collect_inputs(project_dir: Path) -> Tuple[List[Tuple[str, str]], List[Dict[str, str]]]:
    inputs_dir = project_dir / "inputs"
    if not inputs_dir.exists():
        raise ValueError(f"未找到素材目录: {inputs_dir}")
    # Ensure embedded .docx images are extracted before collecting assets
    for docx_file in sorted(inputs_dir.rglob("*.docx")):
        if docx_file.is_file() and not any(part.startswith(".") for part in docx_file.relative_to(inputs_dir).parts):
            extract_docx_images(docx_file, inputs_dir)
    docs: List[Tuple[str, str]] = []
    images: List[Dict[str, str]] = []

    for item in sorted(inputs_dir.rglob("*")):
        if not item.is_file():
            continue
        if any(part.startswith(".") for part in item.relative_to(inputs_dir).parts):
            continue
        ext = item.suffix.lower()
        rel = item.relative_to(project_dir).as_posix()
        if ext in DOC_EXTS:
            try:
                text = extract_text_from_file(item)
            except Exception:
                continue
            if text.strip():
                docs.append((rel, text.strip()))
        elif ext in IMG_EXTS:
            dims = ""
            try:
                with Image.open(item) as im:
                    dims = f"{im.width}x{im.height}"
            except Exception:
                pass
            images.append({"path": rel, "name": item.stem, "dimensions": dims})
    return docs, images


def _build_director_prompt(
    *,
    project_name: str,
    brief: str,
    style: str,
    aspect_ratio: str,
    docs: List[Tuple[str, str]],
    images: List[Dict[str, str]],
    skill_context: Optional[Dict[str, Any]] = None,
    digest: Optional[Dict[str, Any]] = None,
    target_duration_sec: Optional[int] = None,
) -> str:
    style_desc = POLISH_STYLES.get(style, POLISH_STYLES["lecture"])
    digest_info = digest if digest is not None else build_structured_source_digest(docs, max_chars=MAX_SOURCE_CHARS)
    source_block = digest_info.get("digest_text") or ""
    valid_doc_list = "\n".join(f"- {rel}" for rel, _ in docs) or "（无）"

    img_block = (
        json.dumps(images, ensure_ascii=False, indent=2)
        if images
        else "（无独立图片素材，请勿使用 split_media 模板）"
    )
    user_brief = brief.strip() or "提炼文档核心价值，做成逻辑清晰、节奏流畅的高质量中文讲解视频。"
    skill_section = f"\n\n{skill_context['prompt_block']}\n" if skill_context and skill_context.get("prompt_block") else ""
    duration_section = ""
    if target_duration_sec is not None:
        sec = max(15, min(1800, int(target_duration_sec)))
        min_chars = max(40, int(round(sec * 3.4)))
        max_chars = max(min_chars + 20, int(round(sec * 4.2)))
        min_scenes = max(3, min(12, sec // 12))
        max_scenes = max(min_scenes + 1, min(16, int(round(sec / 7.5))))
        duration_section = (
            f"\n目标成片时长：约 {sec} 秒；全片总口播控制在 ~{min_chars}~{max_chars} 汉字、"
            f"约 {min_scenes}~{max_scenes} 幕，每幕紧凑直奔核心。"
        )

    return f"""你是顶级中文知识讲解视频编导。请通读用户提供的素材文档与图片清单，结合用户的录制需求，编排一份完整的结构化视频分镜脚本 JSON。

项目名称：{project_name}
画幅比例：{aspect_ratio}
用户录制需求：{user_brief}
口播口吻：{style_desc}{duration_section}{skill_section}

可用配图清单（只有清单中存在的 path 才能填进 split_media.media_path）：
{img_block}

可用文档清单（只有清单中存在的 path 才能填进 scene.evidence[].source）：
{valid_doc_list}

核心编导要求：
1. **彻底分离“画面视觉文字”与“口播讲解台词”**：
   - 画面标题/要点卡/流程节点/对比表格必须极度精炼（每条标题 4~12 字，detail ≤ 24 字），绝不把大段文档直接糊到屏幕上；
   - 口播台词（beats[].lines[].text）必须像真人对着屏幕自然讲解，每条短句控制在 10~24 个汉字，便于底部字幕单行清晰呈现与采样级同步。
2. **智能选用全部 18 类动态图文模板（强制视觉多样性：纯文字卡 bullets/summary/section 占比不超过 30%，优先使用极简弹簧动效与数据可视化！）**：
   - `motion_metaphor`（强推·机制/攻防/系统链路）：极简物理弹簧隐喻动效（motion_tone: "light"|"dark", motion_variant: "wall_bypass" 撞墙弹回与穿墙突破 | "bridge_flow" 极简无框节点流光 | "ladder_steps" 阶梯跃迁；motion_spec 可填 {{wall_label, blocked_label, target_label, bypass_label, pass_label, outcome_label}}，items 填步骤节点）
   - `motion_ui_card`（强推·公告/篡改/对话/证言）：真实 UI 卡片微动效（motion_tone: "light"|"dark", motion_variant: "tamper_diff" 红线划除篡改+鼠标点击 | "announcement" 公告逐词显现盖章 | "social_quote" 社媒证言卡+底部实体圆点；motion_spec 可填 {{card_title, card_meta, stamp_prefix, stamp_word, before_text, after_text, action_label, result_label, quote, summary_bar, dot_count}}）
   - `motion_matrix`（强推·数量级暴增/比例对比）：孤点裂变象形矩阵 + 指数飙升弧线 + 口径退淡提示（motion_tone: "light"|"dark", chart_unit, motion_spec: {{from_count, to_count, unit, from_label, to_label, footnote}}）
   - `motion_trend`（强推·时间序列营收/增速/拐点）：亮/暗双场极简柱状 + 同比折线 + 连降/连涨多米诺块（motion_tone: "dark"|"light", chart_unit, chart_max, items: [{{title, value, detail: "含%同比如 -8.0%"}}], motion_spec: {{domino_count, domino_label, footnote}}）
   - `hero`：开场封面（tag, title, subtitle, 可选 icon）
   - `section`：大章节过渡（chapter_number, title, subtitle, chapters, 可选 icon）
   - `bullets`：递进要点卡（title, items: [{{title, detail, badge, icon}}]，每个 beat 通过 reveal_index=0,1,2... 逐条弹出）
   - `split_media`：图文对照（title, media_path 必须严格来自上方配图清单, media_caption, media_side: "left"|"right", items, beats）
   - `flow`：流程/架构步骤（title, items: [{{title, detail, icon}}]，beats 按 reveal_index 逐级点亮）
   - `timeline`：时间轴演进（title, items: [{{value/badge, title, detail, icon}}]，按时间或阶段推进）
   - `cause_chain`：因果链拆解（title, items: [{{badge/value, title, detail, icon}}]，展示原因→机制→结果）
   - `comparison`：方案/前后对比表（title, left_title, right_title, rows: [{{dimension, left, right}}]，beats 按 reveal_index 逐行展开）
   - `quote_code`：金句（quote, author）或代码走读（code, code_lang, notes, beats[].highlight_lines）
   - `quote_excerpt`：原文真迹微距（title, tag, quote: 原文摘录 1~3 句, excerpt_source: 来源标题/页码, excerpt_highlights: 1~3 个随口播逐段高亮的原句片段, beats 按 reveal_index=0,1,2 触发划线）
   - `metric_chart`：动态数据柱状图（title, chart_unit, chart_max, items: [{{title, value, detail, badge, icon}}]，beats 按 reveal_index 逐项增长动画）
   - `keyword_morph`：同位词替换转折（title, morph_prefix, morph_from, morph_to, morph_suffix, subtitle, 保留上下文稳态仅高亮替换核心词）
   - `cutaway_3d`：3D 剖面原理动画（**仅限实体机械/物理/生物结构**如空调/发动机/心脏/手表/芯片，软件或网络攻防链路严禁使用 cutaway_3d，请改用 motion_metaphor！cutaway_preset: "ac_heat_pump" | "jet_engine" | "heart_circulation" | "mechanical_watch" | "chip_transistor" | "custom", cutaway_stage: 1..5, cutaway_spec, items）
   - `summary`：关键数据/行动总结（title, items: [{{value, title, detail, icon}}]，beats）
   - 可选 `icon` 图标键（简洁几何图标）：`brain, cpu, shield, lock, database, bolt, warning, chart, layers, spark, search, check, clock, book, code, target, globe, link, eye, rocket`
3. **证据引用与事实核验**：
   - 涉及文档事实或数据的分镜，请附带可选 `evidence: [{{"source": "inputs/...", "section": "小节名", "page": null, "excerpt": "简短原文依据"}}]`；`source` 必须严格来自上方可用文档清单，严禁编造路径或数据。
4. **严格合法 JSON 输出**（只输出 JSON 对象，不要任何解释文字）：
{{
  "title": "视频主标题",
  "subtitle": "副标题",
  "scenes": [
    {{
      "id": "s01",
      "template": "hero",
      "tag": "TOPIC",
      "title": "精炼封面主标题",
      "subtitle": "一句话价值点",
      "evidence": [
        {{"source": "inputs/example.md", "section": "概览", "page": null, "excerpt": "原文核心依据"}}
      ],
      "beats": [
        {{
          "id": "b01",
          "lines": [{{"text": "大家好，今天我们用几分钟讲透这套方案。"}}]
        }}
      ]
    }}
  ]
}}

结构化文档素材摘要（覆盖全部文档，总计 {digest_info.get("digest_chars", len(source_block))}/{digest_info.get("total_source_chars", len(source_block))} 字符）：
{source_block}
"""


def _sanitize_evidence(raw_evidence: object, valid_sources: Optional[set[str]]) -> List[Dict[str, Any]]:
    if not isinstance(raw_evidence, list):
        return []
    cleaned: List[Dict[str, Any]] = []
    for item in raw_evidence:
        if not isinstance(item, dict):
            continue
        source = str(item.get("source") or "").replace("\\", "/").strip()
        if source.startswith("./"):
            source = source[2:]
        if not source:
            continue
        if valid_sources is not None and source not in valid_sources:
            # Drop hallucinated/non-existent document citations.
            continue
        raw_page = item.get("page")
        page: Optional[int] = None
        if isinstance(raw_page, int) and not isinstance(raw_page, bool) and raw_page > 0:
            page = raw_page
        elif isinstance(raw_page, str) and raw_page.strip().isdigit():
            parsed_page = int(raw_page.strip())
            if parsed_page > 0:
                page = parsed_page
        cleaned.append(
            {
                "source": source,
                "section": str(item.get("section") or "").strip()[:120],
                "page": page,
                "excerpt": str(item.get("excerpt") or "").strip()[:240],
            }
        )
    return cleaned


def _sanitize_ai_scenes(
    raw_scenes: object,
    valid_images: set[str],
    valid_sources: Optional[set[str]] = None,
) -> List[dict]:
    if not isinstance(raw_scenes, list) or not raw_scenes:
        raise ValueError("AI 编导未返回有效的 scenes 分镜列表")

    cleaned: List[dict] = []
    used_ids: set[str] = set()

    for idx, item in enumerate(raw_scenes, start=1):
        if not isinstance(item, dict):
            continue
        sc = dict(item)
        template = str(sc.get("template") or "bullets").strip()
        if template not in ALLOWED_DIRECTOR_TEMPLATES:
            template = "bullets"
        if template == "split_media":
            media_path = str(sc.get("media_path") or "").strip()
            if media_path not in valid_images:
                # Gracefully degrade to bullets instead of failing on an ungrounded image path
                template = "bullets"
                sc.pop("media_path", None)
        sc["template"] = template

        raw_id = str(sc.get("id") or f"s{idx:02d}").strip()
        sid = raw_id if raw_id and raw_id not in used_ids else f"s{idx:02d}"
        while sid in used_ids:
            idx += 1
            sid = f"s{idx:02d}"
        used_ids.add(sid)
        sc["id"] = sid

        raw_beats = sc.get("beats")
        if not isinstance(raw_beats, list) or not raw_beats:
            fallback_line = str(sc.get("title") or f"下面我们看第 {len(cleaned) + 1} 部分。").strip()
            sc["beats"] = [{"id": "b01", "lines": [{"text": fallback_line}]}]
        else:
            norm_beats = []
            for bi, b in enumerate(raw_beats, start=1):
                if not isinstance(b, dict):
                    continue
                nb = dict(b)
                nb["id"] = str(nb.get("id") or f"b{bi:02d}").strip() or f"b{bi:02d}"
                raw_lines = nb.get("lines") or []
                norm_lines = []
                for ln in raw_lines:
                    if isinstance(ln, str) and ln.strip():
                        norm_lines.append({"text": ln.strip()})
                    elif isinstance(ln, dict) and str(ln.get("text") or "").strip():
                        norm_lines.append({"text": str(ln["text"]).strip(), "tts_text": str(ln.get("tts_text") or "").strip()})
                if norm_lines:
                    nb["lines"] = norm_lines
                    norm_beats.append(nb)
            if not norm_beats:
                norm_beats = [{"id": "b01", "lines": [{"text": str(sc.get("title") or "继续看下一页内容。")}]}]
            sc["beats"] = norm_beats
        if "icon" in sc:
            ic = str(sc.get("icon") or "").strip().lower()
            if _ICON_KEY_RE.match(ic):
                sc["icon"] = ic
            else:
                sc.pop("icon", None)
        if isinstance(sc.get("items"), list):
            clean_items = []
            for it in sc["items"]:
                if not isinstance(it, dict):
                    continue
                nit = dict(it)
                for fk in ("title", "detail", "badge", "value"):
                    if fk in nit:
                        raw_v = nit.get(fk)
                        if raw_v is None:
                            nit[fk] = ""
                        elif isinstance(raw_v, (int, float)) and not isinstance(raw_v, bool):
                            nit[fk] = f"{raw_v:g}" if isinstance(raw_v, float) and raw_v.is_integer() else str(raw_v)
                        else:
                            nit[fk] = str(raw_v).strip()
                if not str(nit.get("title") or "").strip():
                    fallback_t = str(nit.get("value") or nit.get("detail") or "").strip()
                    if not fallback_t:
                        continue
                    nit["title"] = fallback_t
                if "icon" in nit:
                    ic = str(nit.get("icon") or "").strip().lower()
                    if _ICON_KEY_RE.match(ic):
                        nit["icon"] = ic
                    else:
                        nit.pop("icon", None)
                clean_items.append(nit)
            sc["items"] = clean_items
        if isinstance(sc.get("rows"), list):
            clean_rows = []
            for r in sc["rows"]:
                if not isinstance(r, dict):
                    continue
                nr = {}
                for rk in ("dimension", "left", "right"):
                    rv = r.get(rk)
                    nr[rk] = "" if rv is None else str(rv).strip()
                if nr["left"] or nr["right"]:
                    clean_rows.append(nr)
            sc["rows"] = clean_rows
        for list_key in ("notes", "chapters"):
            if isinstance(sc.get(list_key), list):
                sc[list_key] = [str(x).strip() for x in sc[list_key] if x is not None and str(x).strip()]
        for str_key in ("tag", "section_title", "chapter_number", "title", "subtitle", "quote", "author"):
            if str_key in sc:
                sv = sc.get(str_key)
                sc[str_key] = "" if sv is None else str(sv).strip()
        if "chart_unit" in sc:
            unit = str(sc.get("chart_unit") or "").strip()[:16]
            if unit:
                sc["chart_unit"] = unit
            else:
                sc.pop("chart_unit", None)
        if "chart_max" in sc:
            raw_max = sc.get("chart_max")
            try:
                fmax = float(raw_max)
                if not math.isfinite(fmax) or fmax <= 0 or isinstance(raw_max, bool):
                    raise ValueError("invalid")
                sc["chart_max"] = fmax
            except (TypeError, ValueError):
                sc.pop("chart_max", None)
        for mk in ("morph_prefix", "morph_from", "morph_to", "morph_suffix"):
            if mk in sc:
                mv = str(sc.get(mk) or "").strip()[:80]
                if mv:
                    sc[mk] = mv
                else:
                    sc.pop(mk, None)
        if "cutaway_preset" in sc:
            preset = str(sc.get("cutaway_preset") or "").strip().lower()
            if _CUTAWAY_PRESET_RE.match(preset):
                sc["cutaway_preset"] = preset
            else:
                sc.pop("cutaway_preset", None)
        if "cutaway_stage" in sc:
            raw_stage = sc.get("cutaway_stage")
            if isinstance(raw_stage, bool):
                sc.pop("cutaway_stage", None)
            else:
                try:
                    st_val = int(raw_stage)
                    sc["cutaway_stage"] = max(1, min(5, st_val))
                except (TypeError, ValueError):
                    sc.pop("cutaway_stage", None)
        if "cutaway_spec" in sc:
            raw_spec = sc.get("cutaway_spec")
            if isinstance(raw_spec, dict):
                clean_spec: Dict[str, Any] = {}
                for k in _CUTAWAY_SPEC_KEYS:
                    if k not in raw_spec:
                        continue
                    v = raw_spec[k]
                    if k in ("nodes", "flows"):
                        if isinstance(v, list):
                            clean_spec[k] = [dict(entry) for entry in v if isinstance(entry, dict)]
                    elif k == "camera":
                        if isinstance(v, dict):
                            clean_spec[k] = dict(v)
                    else:
                        clean_spec[k] = v
                if clean_spec:
                    sc["cutaway_spec"] = clean_spec
                else:
                    sc.pop("cutaway_spec", None)
            else:
                sc.pop("cutaway_spec", None)
        if "motion_tone" in sc:
            mt = str(sc.get("motion_tone") or "auto").strip().lower()
            sc["motion_tone"] = mt if mt in _MOTION_TONES else "auto"
        if "motion_variant" in sc:
            mv = str(sc.get("motion_variant") or "").strip().lower()
            if mv in _MOTION_VARIANTS:
                sc["motion_variant"] = mv
            else:
                sc.pop("motion_variant", None)
        if "motion_spec" in sc:
            raw_mspec = sc.get("motion_spec")
            if isinstance(raw_mspec, dict):
                clean_mspec: Dict[str, Any] = {}
                for k, v in raw_mspec.items():
                    if k not in _MOTION_SPEC_KEYS or v is None:
                        continue
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        clean_mspec[k] = v
                    else:
                        sval = str(v).strip()[:160]
                        if sval:
                            clean_mspec[k] = sval
                if clean_mspec:
                    sc["motion_spec"] = clean_mspec
                else:
                    sc.pop("motion_spec", None)
            else:
                sc.pop("motion_spec", None)
        if "motion_concept" in sc:
            sc["motion_concept"] = str(sc.get("motion_concept") or "").strip()[:200]
        if "motion_code" in sc:
            raw_code = str(sc.get("motion_code") or "").strip()
            if raw_code:
                from factory.motion_coder import validate_motion_code

                if validate_motion_code(raw_code):
                    sc.pop("motion_code", None)
                    if sc.get("template") == "code_motion":
                        sc["template"] = "motion_metaphor"
                else:
                    sc["motion_code"] = raw_code
            else:
                sc.pop("motion_code", None)
                if sc.get("template") == "code_motion":
                    sc["template"] = "motion_metaphor"
        if "excerpt_source" in sc:
            sc["excerpt_source"] = str(sc.get("excerpt_source") or "").strip()[:160]
        if "excerpt_highlights" in sc:
            raw_hl = sc.get("excerpt_highlights")
            if isinstance(raw_hl, list):
                cleaned_hl = [str(h).strip() for h in raw_hl if isinstance(h, str) and h.strip()][:4]
                if cleaned_hl:
                    sc["excerpt_highlights"] = cleaned_hl
                else:
                    sc.pop("excerpt_highlights", None)
            else:
                sc.pop("excerpt_highlights", None)
        if "evidence" in sc:
            valid_ev = _sanitize_evidence(sc.get("evidence"), valid_sources)
            if valid_ev:
                sc["evidence"] = valid_ev
            else:
                sc.pop("evidence", None)
        cleaned.append(sc)

    if not cleaned:
        raise ValueError("AI 编导生成的分镜全部为空，请重试或改用规则快拆")
    return cleaned


def prepare_ai_script_from_inputs(
    project_dir: Path,
    *,
    config: FactoryConfig,
    brief: str = "",
    tts_profile: str = "draft",
    aspect_ratio: AspectRatioType = "16:9",
    theme: ThemeType = "tech-dark",
    style: str = "lecture",
    skill_context: Optional[Dict[str, Any]] = None,
    target_duration_sec: Optional[int] = None,
    bgm: str = "none",
    sfx: bool = False,
    fps: Optional[int] = None,
) -> PreparedDirectorScript:
    """Prepare AI-generated script and metadata without writing project files."""
    project_dir = Path(project_dir).resolve()
    docs, images = _collect_inputs(project_dir)
    if not docs:
        raise ValueError("inputs/ 目录下未找到可解析的文档素材（支持 .md / .txt / .pdf / .docx）")

    eff_target_sec: Optional[int] = None
    if target_duration_sec is not None:
        eff_target_sec = max(15, min(1800, int(target_duration_sec)))
    eff_bgm = str(bgm or "none").strip().lower() or "none"
    if eff_bgm not in _ALLOWED_BGM_PRESETS:
        raise ValueError(f"不支持的 BGM 预设 '{bgm}'，可选: {', '.join(sorted(_ALLOWED_BGM_PRESETS))}")
    eff_sfx = bool(sfx)

    eff_skill_ctx = (
        skill_context
        if skill_context is not None
        else build_skill_runtime_context(project_dir, root_dir=config.root_dir)
    )
    digest_info = build_structured_source_digest(docs, max_chars=MAX_SOURCE_CHARS)
    prompt = _build_director_prompt(
        project_name=project_dir.name,
        brief=brief,
        style=style,
        aspect_ratio=aspect_ratio,
        docs=docs,
        images=images,
        skill_context=eff_skill_ctx,
        digest=digest_info,
        target_duration_sec=eff_target_sec,
    )
    raw_reply = _call_llm_text(prompt, config)
    parsed = _extract_json_object(raw_reply)

    valid_images = {img["path"] for img in images}
    valid_sources = {rel for rel, _ in docs}
    scenes = _sanitize_ai_scenes(parsed.get("scenes"), valid_images, valid_sources=valid_sources)
    title = str(parsed.get("title") or project_dir.name).strip() or project_dir.name
    subtitle = str(parsed.get("subtitle") or "").strip()

    eff_fps = int(fps) if fps in (24, 25, 30, 40, 48, 50, 60) else (60 if theme == "editorial-motion" else 30)
    script = VideoScript.model_validate(
        {
            "meta": {
                "title": title,
                "subtitle": subtitle,
                "aspect_ratio": aspect_ratio,
                "fps": eff_fps,
                "theme": theme,
                "bgm": eff_bgm,
                "sfx": eff_sfx,
                "target_duration_sec": eff_target_sec,
                "tts": {"profile": tts_profile, "speed": 1.0},
            },
            "scenes": scenes,
        }
    )

    return PreparedDirectorScript(script, digest_info, eff_skill_ctx)


def publish_ai_script(
    project_dir: Path,
    prepared: PreparedDirectorScript,
    *,
    config: FactoryConfig,
    style: str,
) -> None:
    """Publish a prepared script while the caller holds the script write lock."""
    script = prepared.script
    digest_info = prepared.source_digest
    eff_skill_ctx = prepared.skill_context
    ingest_project_inputs(project_dir)
    script_path = project_dir / "script.yaml"
    if script_path.is_file():
        try:
            old_script = load_script(script_path)
            save_script(old_script, project_dir / "work" / "script_backup.yaml")
        except Exception:
            pass

    # Prepare both files before replacing the live script. Readers of script.yaml
    # always see a complete revision, including during replacement.
    with tempfile.TemporaryDirectory(prefix=".director-", dir=project_dir) as staging:
        staged_script = Path(staging) / script_path.name
        staged_preview = Path(staging) / "script_preview.md"
        save_script(script, staged_script)
        render_script_preview(script, staged_preview)
        os.replace(staged_script, script_path)
        os.replace(staged_preview, project_dir / staged_preview.name)
    digest_warnings: List[str] = []
    for meta in digest_info["sources_meta"]:
        if meta["truncated"]:
            pct = int(round(meta["coverage_ratio"] * 100))
            digest_warnings.append(
                f"文档 {meta['path']} 超出单次摘要预算，已按高信号结构抽取（覆盖率 {pct}%）"
            )
    _atomic_write_json(
        project_dir / "work" / "source_digest.json",
        {
            "schema_version": 1,
            "max_chars": MAX_SOURCE_CHARS,
            "total_source_chars": digest_info["total_source_chars"],
            "digest_chars": digest_info["digest_chars"],
            "omitted_chars": digest_info["omitted_chars"],
            "coverage_by_source": digest_info["coverage_by_source"],
            "sources_meta": digest_info["sources_meta"],
            "numeric_tokens_count": len(digest_info["numeric_tokens"]),
            "warnings": digest_warnings,
        },
    )
    clear_narration_lock(project_dir)
    if eff_skill_ctx is not None:
        record_skill_execution(
            project_dir,
            action="ai_director",
            skill_id=eff_skill_ctx["skill_id"],
            skill_version=eff_skill_ctx["version"],
            skills_root=config.root_dir,
            detail={"scene_count": len(script.scenes), "style": style},
        )
    else:
        refresh_project_manifest(project_dir, skills_root=config.root_dir)


def generate_ai_script_from_inputs(
    project_dir: Path,
    *,
    config: FactoryConfig,
    brief: str = "",
    tts_profile: str = "draft",
    aspect_ratio: AspectRatioType = "16:9",
    theme: ThemeType = "tech-dark",
    style: str = "lecture",
    skill_context: Optional[Dict[str, Any]] = None,
    target_duration_sec: Optional[int] = None,
    bgm: str = "none",
    sfx: bool = False,
    fps: Optional[int] = None,
) -> VideoScript:
    """Generate and publish a script for callers that own the project."""
    project_dir = Path(project_dir).resolve()
    prepared = prepare_ai_script_from_inputs(
        project_dir,
        config=config,
        brief=brief,
        tts_profile=tts_profile,
        aspect_ratio=aspect_ratio,
        theme=theme,
        style=style,
        skill_context=skill_context,
        target_duration_sec=target_duration_sec,
        bgm=bgm,
        sfx=sfx,
        fps=fps,
    )
    with script_write_lock(project_dir):
        publish_ai_script(project_dir, prepared, config=config, style=style)
    return prepared.script
