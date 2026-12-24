from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
import uuid
import warnings
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from pptx import Presentation

from factory.ai_director import generate_ai_script_from_inputs
from factory.ai_polish import (
    _call_llm_text,
    _extract_json_object,
    detect_polish_backend,
    polish_scene,
    polish_script,
)
from factory.config import FactoryConfig
from factory.draft_gen import generate_draft_from_inputs
from factory.ingest import DOC_EXTS, IMG_EXTS, extract_text_from_file, ingest_project_inputs
from factory.ppt_ingest import ingest_ppt_preserve
from factory.ppt_narrator import generate_ppt_course_narration, load_ppt_structure
from factory.preview import render_script_preview
from factory.schema import load_script, save_script
from factory.skill_registry import list_skills, recommend_skill
from factory.stage_gate import compute_stage_state, confirm_stage, reset_downstream
from factory.web.jobs import BuildJobManager

CHAT_UPLOAD_EXTS = DOC_EXTS | IMG_EXTS | {".pptx"}
SCENE_NUM_RE = re.compile(r"第\s*(\d{1,3})\s*[页屏幕节]")
SAFE_SLUG_CHARS_RE = re.compile(r"[^\w\u4e00-\u9fff-]+")


class ChatSessionStore:
    """Thread-safe JSON store for conversational video-director sessions and staged plans."""

    def __init__(self, root_dir: Path | str) -> None:
        self.root_dir = Path(root_dir).resolve()
        self.state_dir = self.root_dir / ".factory_state"
        self.file_path = self.state_dir / "chat_sessions.json"
        self.uploads_root = self.state_dir / "chat_uploads"
        self._lock = threading.RLock()

    def _read_all(self) -> Dict[str, Dict[str, Any]]:
        if not self.file_path.is_file():
            return {}
        try:
            data = json.loads(self.file_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_all(self, data: Dict[str, Dict[str, Any]]) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.file_path.with_name(f".{self.file_path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
        try:
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.file_path)
        finally:
            tmp.unlink(missing_ok=True)

    def staging_dir(self, session_id: str) -> Path:
        d = (self.uploads_root / session_id).resolve()
        d.mkdir(parents=True, exist_ok=True)
        return d

    def list_sessions(self) -> List[Dict[str, Any]]:
        with self._lock:
            all_s = self._read_all()
            items = []
            for s in all_s.values():
                msgs = s.get("messages") or []
                last_preview = str(msgs[-1].get("content") or "")[:90] if msgs else ""
                items.append(
                    {
                        "id": s["id"],
                        "title": s.get("title") or "新视频制片对话",
                        "project_slug": s.get("project_slug") or "",
                        "skill_id": s.get("skill_id") or "auto",
                        "skill_mode": s.get("skill_mode") or "auto",
                        "has_pending_plan": bool(s.get("pending_plan")),
                        "message_count": len(msgs),
                        "last_preview": last_preview,
                        "created_at": float(s.get("created_at") or 0),
                        "updated_at": float(s.get("updated_at") or 0),
                    }
                )
            items.sort(key=lambda x: x["updated_at"], reverse=True)
            return items

    def create_session(
        self,
        *,
        title: str = "",
        project_slug: str = "",
        skill_id: str = "auto",
    ) -> Dict[str, Any]:
        now = time.time()
        sid = f"chat_{uuid.uuid4().hex[:10]}"
        eff_skill = (skill_id or "auto").strip() or "auto"
        session = {
            "id": sid,
            "title": (title or (f"项目 · {project_slug}" if project_slug else "新视频制片对话")).strip()[:64],
            "project_slug": (project_slug or "").strip(),
            "skill_id": eff_skill,
            "skill_mode": "auto" if eff_skill == "auto" else "manual",
            "pending_plan": None,
            "staged_files": [],
            "created_at": now,
            "updated_at": now,
            "messages": [],
        }
        with self._lock:
            data = self._read_all()
            data[sid] = session
            self._write_all(data)
        return session

    def get_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            s = self._read_all().get(str(session_id or "").strip())
            return dict(s) if isinstance(s, dict) else None

    def update_session(self, session_id: str, **updates: Any) -> Dict[str, Any]:
        with self._lock:
            data = self._read_all()
            if session_id not in data:
                raise FileNotFoundError(f"未找到对话会话: {session_id}")
            session = data[session_id]
            for k, v in updates.items():
                session[k] = v
            session["updated_at"] = time.time()
            data[session_id] = session
            self._write_all(data)
            return dict(session)

    def append_message(
        self,
        session_id: str,
        role: str,
        content: str,
        *,
        attachments: Optional[List[Dict[str, Any]]] = None,
        cards: Optional[List[Dict[str, Any]]] = None,
        actions: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        msg = {
            "id": f"msg_{uuid.uuid4().hex[:10]}",
            "role": role,
            "content": str(content or "").strip(),
            "attachments": attachments or [],
            "cards": cards or [],
            "actions": actions or [],
            "created_at": time.time(),
        }
        with self._lock:
            data = self._read_all()
            if session_id not in data:
                raise FileNotFoundError(f"未找到对话会话: {session_id}")
            session = data[session_id]
            session.setdefault("messages", []).append(msg)
            session["updated_at"] = msg["created_at"]
            data[session_id] = session
            self._write_all(data)
        return msg

    def delete_session(self, session_id: str) -> None:
        with self._lock:
            data = self._read_all()
            if session_id not in data:
                raise FileNotFoundError(f"未找到对话会话: {session_id}")
            del data[session_id]
            self._write_all(data)
        sdir = self.uploads_root / session_id
        if sdir.is_dir():
            shutil.rmtree(sdir, ignore_errors=True)


def _slugify_name(raw: str, projects_root: Path) -> str:
    cleaned = SAFE_SLUG_CHARS_RE.sub("-", (raw or "").strip()).strip("-_")
    base = (cleaned[:26] if cleaned else "video") or "video"
    if not re.match(r"^[A-Za-z0-9\u4e00-\u9fff]", base):
        base = f"v-{base}"
    candidate = base
    idx = 2
    while (projects_root / candidate).exists():
        candidate = f"{base}-{idx}"
        idx += 1
    return candidate


def _detect_tts_preference(text: str, cfg: FactoryConfig) -> Optional[str]:
    low = text.lower()
    if any(k in low for k in ("我的声音", "克隆声音", "克隆音色", "个人声音", "my-voice", "复刻")):
        return "my-voice"
    if any(k in low for k in ("豆包", "火山", "seed-tts", "收费语音", "高拟真")):
        return "pro"
    if any(k in low for k in ("千问", "qwen", "百炼语音")):
        return "qwen"
    if any(k in low for k in ("kokoro", "本地离线")):
        return "kokoro"
    if any(k in low for k in ("草稿语音", "系统语音", "macos say", "draft")):
        return "draft"
    if any(k in low for k in ("免费语音", "edge", "微软语音", "免费配音")):
        return "free"
    for alias in cfg.registry.load_all().keys():
        if alias and alias.lower() in low:
            return alias
    return None


def _detect_aspect_preference(text: str) -> Optional[str]:
    low = text.lower()
    if any(k in low for k in ("竖屏", "9:16", "短视频", "抖音", "小红书", "视频号")):
        return "9:16"
    if any(k in low for k in ("横屏", "16:9", "宽屏", "b站", "课程")):
        return "16:9"
    return None


def _detect_theme_preference(text: str) -> Optional[str]:
    low = text.lower()
    if any(k in low for k in ("浅色", "商务", "biz-light", "白底")):
        return "biz-light"
    if any(k in low for k in ("暖色", "纸感", "warm-paper", "米色")):
        return "warm-paper"
    if any(k in low for k in ("深色", "暗黑", "科技风", "tech-dark")):
        return "tech-dark"
    return None


def _detect_polish_style(text: str) -> str:
    low = text.lower()
    if any(k in low for k in ("汇报", "紧凑", "干练", "管理层", "brief")):
        return "brief"
    if any(k in low for k in ("播客", "轻松", "口语", "聊天", "podcast")):
        return "podcast"
    return "lecture"


def _extract_staged_materials_summary(staged_paths: List[Path]) -> Tuple[str, Dict[str, Any]]:
    """Summarize staged files (PPTX/PDF/MD/DOCX/Images) for AI requirements analysis."""
    snippets: List[str] = []
    info: Dict[str, Any] = {"ppt_slides": 0, "ppt_notes": 0, "has_pptx": False, "has_pdf": False, "has_md": False, "images": []}
    for p in staged_paths:
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        if ext == ".pptx":
            info["has_pptx"] = True
            try:
                prs = Presentation(str(p))
                info["ppt_slides"] = len(prs.slides)
                slide_lines = []
                for idx, slide in enumerate(prs.slides, start=1):
                    title = slide.shapes.title.text.strip() if slide.shapes.title and slide.shapes.title.text else f"第{idx}页"
                    notes = ""
                    if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                        notes = slide.notes_slide.notes_text_frame.text.strip()
                    if notes:
                        info["ppt_notes"] += 1
                    slide_lines.append(f"  - P{idx}: {title}（{'有备注' if notes else '无备注'}）")
                snippets.append(
                    f"【PPTX 课件 {p.name}：共 {len(prs.slides)} 页，其中 {info['ppt_notes']} 页含演讲者备注】\n"
                    + "\n".join(slide_lines[:20])
                )
            except Exception as exc:
                snippets.append(f"【PPTX 文件 {p.name}（解析摘要异常：{exc}）】")
        elif ext in DOC_EXTS:
            if ext == ".pdf":
                info["has_pdf"] = True
            if ext == ".md":
                info["has_md"] = True
            try:
                txt = extract_text_from_file(p)
                snippets.append(f"【文档 {p.name}】\n{txt[:2400]}")
            except Exception as exc:
                snippets.append(f"【文档 {p.name}（读取异常：{exc}）】")
        elif ext in IMG_EXTS:
            info["images"].append(p.name)
            snippets.append(f"【配图素材 {p.name}】")
    return "\n\n".join(snippets), info


def _analyze_request_and_plan(
    *,
    user_text: str,
    staged_paths: List[Path],
    prior_plan: Optional[Dict[str, Any]],
    installed_skills: List[Dict[str, Any]],
    rec_skill: Dict[str, Any],
    chosen_skill_id: str,
    chosen_skill_mode: str,
    cfg: FactoryConfig,
    projects_root: Path,
) -> Tuple[Dict[str, Any], bool, str]:
    """Use configured LLM to analyze user video requirements & produce an editable storyboard plan.

    Returns (plan_dict, used_llm, llm_error_or_empty).
    """
    materials_text, mat_info = _extract_staged_materials_summary(staged_paths)
    is_ppt_flow = bool(mat_info["has_pptx"]) or (chosen_skill_id == "ppt-lecture" and bool(mat_info["has_pdf"]))
    aspect_default = _detect_aspect_preference(user_text) or (prior_plan.get("aspect_ratio") if prior_plan else None) or "16:9"
    theme_default = _detect_theme_preference(user_text) or (prior_plan.get("theme") if prior_plan else None) or "tech-dark"
    style_default = _detect_polish_style(user_text) if any(k in user_text for k in ("汇报", "紧凑", "播客", "轻松", "口语", "讲课")) else ((prior_plan.get("style") if prior_plan else None) or "lecture")
    tts_default = _detect_tts_preference(user_text, cfg) or (prior_plan.get("tts_profile") if prior_plan else None) or "free"
    notes_policy_default = (
        "highlight_only"
        if any(k in user_text for k in ("只补重点", "只做重点", "只生成重点", "保留备注", "聚光框", "聚光灯"))
        else ((prior_plan.get("notes_policy") if prior_plan else None) or "preserve_notes")
    )

    skills_catalog = "\n".join(
        f"- {s['id']}（{s.get('name', s['id'])}）：{s.get('description', '')}"
        for s in installed_skills
    )

    backend_info = detect_polish_backend(cfg)
    if backend_info.get("backend") != "none":
        prior_block = (
            f"\n\n【上一版策划方案（请基于用户的新意见迭代修改）】\n{json.dumps(prior_plan, ensure_ascii=False, indent=2)}"
            if prior_plan
            else ""
        )
        prompt = f"""你是一位资深 AI 视频总导演兼分镜策划师。请深度解读用户的视频制作需求与已有素材，先给出一份专业、清晰、可确认的《视频分镜策划方案》（不要写寒暄废话，只返回严格 JSON）。

【当前已安装的可选制作 Skill】
{skills_catalog}

【系统根据素材初步推荐的 Skill】
- skill_id: {chosen_skill_id}（{'用户手动指定' if chosen_skill_mode == 'manual' else '系统自动匹配'}）
- 理由: {rec_skill.get('reason', '')}

【已上传素材摘要】
{materials_text or '（用户尚未上传外部文件，仅提供了纯文字主题需求）'}
{prior_block}

【用户本轮需求】
{user_text}

【输出要求】
请严格输出一个 JSON 对象，字段如下：
{{
  "project_slug": "简洁干净的项目短标识（仅用小写字母/数字/连字符，例如 rag-architecture-intro，长度 4~24 字符）",
  "title": "专业、有吸引力的视频标题（8~24字）",
  "audience": "目标受众画像",
  "estimated_seconds": 60,
  "aspect_ratio": "{aspect_default}",
  "theme": "{theme_default}",
  "style": "{style_default}",
  "tts_profile": "{tts_default}",
  "skill_id": "{chosen_skill_id}",
  "notes_policy": "{notes_policy_default}",
  "analysis": "2~4句专业需求解读：说明受众痛点、叙事主线、为何如此规划节奏与模板",
  "storyboard_plan": [
    {{
      "scene_no": 1,
      "template": "{'slide_deck' if is_ppt_flow else 'hero / section / bullets / split_media / flow / comparison / quote_code / summary 之一'}",
      "title": "本页分镜标题",
      "visual_plan": "本页画面呈现重点（展示什么卡片/流程/对比/配图或 PPT 聚光区）",
      "narration_focus": "本页口播核心讲什么（1~2句概括）",
      "est_seconds": 12
    }}
  ],
  "suggestions": ["可选的1~2条补充确认建议，例如音色/时长/是否需配图"]
}}
注意：
- 如果是 PPT 课件（共 {mat_info['ppt_slides']} 页），template 请统一写 "slide_deck"，storyboard_plan 列出核心章节或代表页的讲解策略与重点标注建议；
- 如果是文档/纯主题科普，storyboard_plan 必须拆出 4~8 页结构完整、模板丰富（涵盖 hero/bullets/flow/comparison/summary 等）的真实分镜规划。"""
        try:
            raw = _call_llm_text(prompt, cfg)
            parsed = _extract_json_object(raw)
            raw_slug = str(parsed.get("project_slug") or "").strip()
            slug = _slugify_name(raw_slug or str(parsed.get("title") or "video"), projects_root)
            aspect = str(parsed.get("aspect_ratio") or aspect_default)
            if aspect not in ("16:9", "9:16"):
                aspect = aspect_default
            theme = str(parsed.get("theme") or theme_default)
            if theme not in ("tech-dark", "biz-light", "warm-paper"):
                theme = theme_default
            style = str(parsed.get("style") or style_default)
            if style not in ("lecture", "brief", "podcast"):
                style = style_default
            sb = parsed.get("storyboard_plan")
            if not isinstance(sb, list) or not sb:
                raise ValueError("AI 返回的 storyboard_plan 为空")
            plan = {
                "project_slug": slug,
                "title": str(parsed.get("title") or user_text[:20]).strip(),
                "audience": str(parsed.get("audience") or "通用专业观众").strip(),
                "estimated_seconds": int(parsed.get("estimated_seconds") or 60),
                "aspect_ratio": aspect,
                "theme": theme,
                "style": style,
                "tts_profile": tts_default if _detect_tts_preference(user_text, cfg) else str(parsed.get("tts_profile") or tts_default),
                "skill_id": chosen_skill_id if chosen_skill_mode == "manual" else str(parsed.get("skill_id") or chosen_skill_id),
                "skill_mode": chosen_skill_mode,
                "notes_policy": notes_policy_default,
                "is_ppt_flow": is_ppt_flow,
                "analysis": str(parsed.get("analysis") or "").strip(),
                "storyboard_plan": sb[:20],
                "suggestions": [str(x) for x in (parsed.get("suggestions") or [])[:3] if str(x).strip()],
                "user_brief": user_text if not prior_plan else f"{prior_plan.get('user_brief', '')}\n补充要求：{user_text}".strip(),
                "used_llm": True,
            }
            return plan, True, ""
        except Exception as exc:
            llm_err = str(exc)
    else:
        llm_err = "当前未启用文本大模型（请在「模型配置」配置 LLM_API_KEY 或登录百炼 CLI）"

    # Deterministic fallback analysis (transparently labeled so user knows LLM wasn't used)
    seed_title = Path(staged_paths[0]).stem if staged_paths else re.sub(r"^(请)?(帮我)?(制作|做|录|生成)(一条|一份|一个)?", "", user_text).strip()[:22]
    slug = _slugify_name(seed_title or "video-plan", projects_root)
    if is_ppt_flow:
        sb_plan = [
            {
                "scene_no": 1,
                "template": "slide_deck",
                "title": f"原版 PPT 逐页导入（共 {mat_info['ppt_slides'] or '若干'} 页）",
                "visual_plan": "锁定原版 PPT 排版画面 + 底部独立防遮挡同步字幕带",
                "narration_focus": "优先保留原有演讲者备注，缺失页按页面正文补充口语讲稿",
                "est_seconds": max(30, (mat_info["ppt_slides"] or 5) * 15),
            }
        ]
    else:
        sb_plan = [
            {"scene_no": 1, "template": "hero", "title": seed_title or "开场主题引入", "visual_plan": "大字标题封面 + 核心问题钩子", "narration_focus": "3 秒抛出核心主题与观众收益", "est_seconds": 10},
            {"scene_no": 2, "template": "bullets", "title": "核心概念与背景拆解", "visual_plan": "3 张要点卡片随口播逐条弹出高亮", "narration_focus": "讲清核心背景与解决的痛点", "est_seconds": 18},
            {"scene_no": 3, "template": "flow", "title": "关键流程与实现步骤", "visual_plan": "步骤节点横向链路逐级点亮", "narration_focus": "按顺序拆解每一步具体怎么运作", "est_seconds": 20},
            {"scene_no": 4, "template": "summary", "title": "核心价值与行动总结", "visual_plan": "量化指标大字卡 + 一句话收束", "narration_focus": "总结核心结论与落地建议", "est_seconds": 12},
        ]

    fallback_plan = {
        "project_slug": slug,
        "title": seed_title or "新视频讲解项目",
        "audience": "通用观众",
        "estimated_seconds": sum(int(x.get("est_seconds") or 12) for x in sb_plan),
        "aspect_ratio": aspect_default,
        "theme": theme_default,
        "style": style_default,
        "tts_profile": tts_default,
        "skill_id": chosen_skill_id,
        "skill_mode": chosen_skill_mode,
        "notes_policy": notes_policy_default,
        "is_ppt_flow": is_ppt_flow,
        "analysis": f"已按规则初步拆解你的制作需求（目标画幅 {aspect_default}、预计约 {sum(int(x.get('est_seconds') or 12) for x in sb_plan)} 秒，匹配 Skill `{chosen_skill_id}`）。",
        "storyboard_plan": sb_plan,
        "suggestions": ["确认后将生成完整分镜脚本，也可直接回复补充时长、受众或增删页面。"],
        "user_brief": user_text if not prior_plan else f"{prior_plan.get('user_brief', '')}\n补充要求：{user_text}".strip(),
        "used_llm": False,
    }
    return fallback_plan, False, llm_err


def _build_script_summary_card(pdir: Path, slug: str, skill_id: str, skill_mode: str) -> Optional[Dict[str, Any]]:
    script_path = pdir / "script.yaml"
    if not script_path.is_file():
        return None
    try:
        sc = load_script(script_path)
    except Exception:
        return None
    scenes_preview = []
    total_lines = 0
    for idx, scene in enumerate(sc.scenes, start=1):
        lines = [ln.text for b in scene.beats for ln in b.lines]
        total_lines += len(lines)
        if idx <= 8:
            scenes_preview.append(
                {
                    "id": scene.id,
                    "index": idx,
                    "template": scene.template,
                    "title": scene.title or scene.section_title or f"第 {idx} 页",
                    "line_count": len(lines),
                    "first_line": lines[0] if lines else "",
                }
            )
    return {
        "type": "script_summary",
        "slug": slug,
        "title": sc.meta.title or slug,
        "skill_id": skill_id,
        "skill_mode": skill_mode,
        "aspect_ratio": sc.meta.aspect_ratio,
        "theme": sc.meta.theme,
        "tts_profile": sc.meta.tts.profile,
        "scene_count": len(sc.scenes),
        "line_count": total_lines,
        "scenes": scenes_preview,
    }


def _build_video_card(pdir: Path, slug: str) -> Optional[Dict[str, Any]]:
    mp4 = pdir / "output" / f"{slug}.mp4"
    if not mp4.is_file():
        return None
    qa_path = pdir / "output" / "qa_report.json"
    qa_passed = None
    if qa_path.is_file():
        try:
            qa_passed = bool(json.loads(qa_path.read_text(encoding="utf-8")).get("passed"))
        except Exception:
            qa_passed = None
    return {
        "type": "video_output",
        "slug": slug,
        "mp4_url": f"/api/projects/{slug}/files/output/{slug}.mp4",
        "srt_url": f"/api/projects/{slug}/files/output/{slug}.srt?download=1",
        "qa_passed": qa_passed,
    }


def _materialize_project_from_plan(
    *,
    plan: Dict[str, Any],
    staged_paths: List[Path],
    projects_root: Path,
    cfg: FactoryConfig,
    save_project_meta_fn: Callable[..., Dict[str, str]],
    force_rule_draft: bool = False,
) -> Tuple[str, Path, Dict[str, Any]]:
    """Create the real project directory and generate script.yaml using the confirmed AI storyboard plan."""
    slug = _slugify_name(plan.get("project_slug") or plan.get("title") or "video", projects_root)
    pdir = projects_root / slug
    inputs_dir = pdir / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)

    copied_files: List[Path] = []
    for sp in staged_paths:
        if sp.is_file():
            dst = inputs_dir / sp.name
            shutil.copy2(sp, dst)
            copied_files.append(dst)

    is_ppt_flow = bool(plan.get("is_ppt_flow"))
    chosen_skill_id = str(plan.get("skill_id") or ("ppt-lecture" if is_ppt_flow else "knowledge-explainer"))
    chosen_skill_mode = str(plan.get("skill_mode") or "auto")
    aspect_ratio = str(plan.get("aspect_ratio") or "16:9")
    theme = str(plan.get("theme") or "tech-dark")
    style = str(plan.get("style") or "lecture")
    notes_policy = str(plan.get("notes_policy") or "preserve_notes")

    init_tts = str(plan.get("tts_profile") or "free")
    if init_tts == "my-voice":
        try:
            cfg.resolve_voice(profile="my-voice")
        except Exception:
            init_tts = "free"

    pptx_files = [p for p in copied_files if p.suffix.lower() == ".pptx"]
    pdf_files = [p for p in copied_files if p.suffix.lower() == ".pdf"]
    md_files = [p for p in copied_files if p.suffix.lower() == ".md"]
    project_type = "ppt" if (is_ppt_flow and (pptx_files or pdf_files)) else ("markdown" if md_files or not copied_files else "document")

    save_project_meta_fn(pdir, project_type, chosen_skill_id, skill_mode=chosen_skill_mode)

    # Only synthesize inputs/director_plan_brief.md when the user provided a pure text brief (no uploaded docs)
    plan_outline_text = "\n".join(
        f"### {idx}. {item.get('title', f'第{idx}页')}（模板建议: {item.get('template', 'bullets')}）\n"
        f"- 画面重点：{item.get('visual_plan', '')}\n"
        f"- 讲解要点：{item.get('narration_focus', '')}"
        for idx, item in enumerate(plan.get("storyboard_plan") or [], start=1)
    )
    if not copied_files:
        brief_md = inputs_dir / "director_plan_brief.md"
        brief_md.write_text(
            f"# {plan.get('title') or slug}\n\n"
            f"## 制作需求与受众\n- 原始需求：{plan.get('user_brief', '')}\n- 目标受众：{plan.get('audience', '')}\n- 导演分析：{plan.get('analysis', '')}\n\n"
            f"## 已确认分镜大纲\n{plan_outline_text}\n",
            encoding="utf-8",
        )

    meta_report: Dict[str, Any] = {"engine": "", "warning": "", "scene_count": 0}

    if project_type == "ppt" and (pptx_files or pdf_files):
        deck_path = pptx_files[0] if pptx_files else pdf_files[0]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            script = ingest_ppt_preserve(deck_path=deck_path, project_dir=pdir, tts_profile=init_tts)
        script.meta.aspect_ratio = aspect_ratio  # type: ignore[assignment]
        script.meta.theme = theme  # type: ignore[assignment]
        save_script(script, pdir / "script.yaml")
        render_script_preview(script, pdir / "script_preview.md")
        reset_downstream(pdir, "ingest")
        meta_report["engine"] = "ppt_preserve"

        if not force_rule_draft and detect_polish_backend(cfg).get("backend") != "none" and notes_policy in ("highlight_only", "preserve_notes", "rewrite_all"):
            if notes_policy == "highlight_only" or any(k in str(plan.get("user_brief", "")) for k in ("重点", "聚光", "讲稿", "润色")):
                try:
                    new_sc, nar_stats = generate_ppt_course_narration(
                        script,
                        pdir,
                        config=cfg,
                        style=style,
                        notes_policy=notes_policy,
                        auto_spotlight=True,
                    )
                    save_script(new_sc, pdir / "script.yaml")
                    render_script_preview(new_sc, pdir / "script_preview.md")
                    script = new_sc
                    meta_report["engine"] = f"ppt_narrator:{notes_policy}"
                    meta_report["spotlights_set"] = nar_stats.get("spotlights_set", 0)
                except Exception as exc:
                    meta_report["warning"] = f"PPT 智能标注/讲稿生成未能完成（已保留原版 PPT 导入结果）：{exc}"
        meta_report["scene_count"] = len(script.scenes)
        return slug, pdir, meta_report

    # Document / Markdown / Pure-topic flow
    ingest_project_inputs(pdir)
    enriched_brief = (
        f"视频标题：{plan.get('title', '')}\n"
        f"受众：{plan.get('audience', '')}\n"
        f"预计时长：约 {plan.get('estimated_seconds', 60)} 秒\n"
        f"用户要求：{plan.get('user_brief', '')}\n"
        f"已确认的分镜策划大纲：\n{plan_outline_text}"
    )
    if not force_rule_draft and detect_polish_backend(cfg).get("backend") != "none":
        try:
            script = generate_ai_script_from_inputs(
                pdir,
                config=cfg,
                brief=enriched_brief,
                tts_profile=init_tts,
                aspect_ratio=aspect_ratio,  # type: ignore[arg-type]
                theme=theme,  # type: ignore[arg-type]
                style=style,
            )
            save_script(script, pdir / "script.yaml")
            render_script_preview(script, pdir / "script_preview.md")
            reset_downstream(pdir, "ingest")
            meta_report["engine"] = "ai_director"
            meta_report["scene_count"] = len(script.scenes)
            return slug, pdir, meta_report
        except Exception as exc:
            meta_report["warning"] = f"AI 智能编导调用异常（已自动回退为规则拆解初稿，便于你继续编辑）：{exc}"

    script = generate_draft_from_inputs(
        pdir,
        title=str(plan.get("title") or slug),
        tts_profile=init_tts,
        aspect_ratio=aspect_ratio,  # type: ignore[arg-type]
        theme=theme,  # type: ignore[arg-type]
    )
    save_script(script, pdir / "script.yaml")
    render_script_preview(script, pdir / "script_preview.md")
    reset_downstream(pdir, "ingest")
    meta_report["engine"] = "rule_draft"
    meta_report["scene_count"] = len(script.scenes)
    return slug, pdir, meta_report


def handle_agent_turn(
    *,
    root_dir: Path,
    skills_root: Path,
    stage_dir: Path,
    store: ChatSessionStore,
    jobs: BuildJobManager,
    session_id: str,
    message: str,
    uploaded_files: List[Tuple[str, bytes]],
    explicit_project_slug: str,
    explicit_skill_id: str,
    save_project_meta_fn: Callable[..., Dict[str, str]],
    load_project_meta_fn: Callable[..., Dict[str, str]],
    sanitize_filename_fn: Callable[[str, Any], str],
    log_api_fn: Callable[..., None],
) -> Dict[str, Any]:
    """Two-stage conversational Video Director Agent:
    Stage A: Analyze user request & materials with real LLM -> present editable storyboard plan card.
    Stage B: On confirmation (or explicit direct-generate request), materialize project & real AI script.
    Stage C: Multi-turn polish, highlight-only, settings updates, and real video build with live SSE.
    """
    t0 = time.monotonic()
    cfg = FactoryConfig.from_root(root_dir)
    projects_root = root_dir / "projects"
    projects_root.mkdir(parents=True, exist_ok=True)

    session = store.get_session(session_id)
    if session is None:
        raise FileNotFoundError(f"未找到对话会话: {session_id}")

    user_text = (message or "").strip()
    if not user_text and not uploaded_files:
        raise ValueError("请输入制作需求，或拖拽上传 PPT / 文档素材。")

    attachments_meta = [{"name": fn, "size": len(raw)} for fn, raw in uploaded_files]
    store.append_message(
        session_id,
        "user",
        user_text or f"上传了 {len(uploaded_files)} 个素材文件",
        attachments=attachments_meta,
    )

    active_slug = (explicit_project_slug or session.get("project_slug") or "").strip()
    if active_slug and not (projects_root / active_slug).is_dir():
        active_slug = ""

    installed_skills = list_skills(skills_root)
    installed_ids = {s["id"] for s in installed_skills}
    req_skill = (explicit_skill_id or "").strip()
    if not req_skill or req_skill == "auto":
        for sid in installed_ids:
            if sid in user_text.lower():
                req_skill = sid
                break

    cards: List[Dict[str, Any]] = []
    actions: List[Dict[str, Any]] = []
    reply_parts: List[str] = []

    low_text = user_text.lower()
    wants_confirm_plan = any(
        k in low_text
        for k in ("确认方案", "按这个方案", "按此方案", "同意方案", "确认生成", "生成完整分镜", "开始生成分镜", "生成脚本", "用规则快拆生成")
    ) or low_text in ("确认", "好的", "可以", "没问题", "同意", "ok", "go")
    wants_force_rule = "规则快拆" in low_text
    wants_direct_skip_plan = any(k in low_text for k in ("直接编排分镜", "直接生成分镜", "不用确认直接"))
    wants_build = any(k in low_text for k in ("开始录制", "生成视频", "立即录制", "直接出片", "开始出片", "渲染视频", "渲染成片", "导出视频"))
    wants_highlight_only = any(k in low_text for k in ("只补重点", "只做重点", "只生成重点", "保留备注", "聚光框", "聚光灯", "重点标注", "highlight_only"))
    wants_polish = any(k in low_text for k in ("润色", "口语化", "优化讲稿", "改得更", "改写讲稿"))
    wants_status = any(k in low_text for k in ("状态", "进度", "做到哪", "查看脚本", "预览"))
    wants_help = (
        not uploaded_files
        and not active_slug
        and not session.get("pending_plan")
        and any(k in low_text for k in ("你能做什么", "怎么用", "有哪些skill", "有哪些 skill", "帮助", "你好", "hi", "hello"))
    )

    tts_pref = _detect_tts_preference(user_text, cfg)
    aspect_pref = _detect_aspect_preference(user_text)
    theme_pref = _detect_theme_preference(user_text)

    pending_plan = session.get("pending_plan")
    staged_rel_list: List[str] = list(session.get("staged_files") or [])

    # Save any newly uploaded files into session staging dir (if no project yet) or directly into project inputs/
    if uploaded_files:
        if active_slug:
            pdir = projects_root / active_slug
            (pdir / "inputs").mkdir(parents=True, exist_ok=True)
            for raw_name, raw_bytes in uploaded_files:
                safe_name = sanitize_filename_fn(raw_name, CHAT_UPLOAD_EXTS)
                (pdir / "inputs" / safe_name).write_bytes(raw_bytes)
        else:
            sdir = store.staging_dir(session_id)
            for raw_name, raw_bytes in uploaded_files:
                safe_name = sanitize_filename_fn(raw_name, CHAT_UPLOAD_EXTS)
                dst = sdir / safe_name
                dst.write_bytes(raw_bytes)
                if safe_name not in staged_rel_list:
                    staged_rel_list.append(safe_name)
            store.update_session(session_id, staged_files=staged_rel_list)

    staged_paths = [store.staging_dir(session_id) / name for name in staged_rel_list if (store.staging_dir(session_id) / name).is_file()]

    # ------------------------------------------------------------------
    # STAGE B: Confirm pending plan -> Materialize project & run real AI Director!
    # ------------------------------------------------------------------
    if not active_slug and pending_plan and (wants_confirm_plan or wants_build):
        if req_skill and req_skill != "auto" and req_skill in installed_ids:
            pending_plan["skill_id"] = req_skill
            pending_plan["skill_mode"] = "manual"
        if tts_pref:
            pending_plan["tts_profile"] = tts_pref
        if aspect_pref:
            pending_plan["aspect_ratio"] = aspect_pref
        if theme_pref:
            pending_plan["theme"] = theme_pref

        slug, pdir, meta_rep = _materialize_project_from_plan(
            plan=pending_plan,
            staged_paths=staged_paths,
            projects_root=projects_root,
            cfg=cfg,
            save_project_meta_fn=save_project_meta_fn,
            force_rule_draft=wants_force_rule,
        )
        active_slug = slug
        session = store.update_session(
            session_id,
            title=pending_plan.get("title") or slug,
            project_slug=slug,
            skill_id=pending_plan["skill_id"],
            skill_mode=pending_plan.get("skill_mode", "auto"),
            pending_plan=None,
            staged_files=[],
        )

        engine_label = {
            "ai_director": "AI 智能导演编排",
            "rule_draft": "规则快拆初稿",
            "ppt_preserve": "PPT 原画锁定导入",
        }.get(meta_rep["engine"], meta_rep["engine"])
        warn_line = f"\n- ⚠️ {meta_rep['warning']}" if meta_rep.get("warning") else ""
        reply_parts.append(
            f"已按你确认的策划方案创建项目 **`{slug}`** 并生成完整分镜脚本（共 **{meta_rep['scene_count']} 页**，引擎：`{engine_label}`）。\n"
            f"- **关联 Skill**：`{pending_plan['skill_id']}`（{'手动指定' if pending_plan.get('skill_mode') == 'manual' else '自动匹配'}）{warn_line}"
        )
        sc_card = _build_script_summary_card(pdir, slug, pending_plan["skill_id"], pending_plan.get("skill_mode", "auto"))
        if sc_card:
            cards.append(sc_card)
        actions.extend(
            [
                {"label": "打开 4 阶段工作台精修", "action": "open_project", "slug": slug},
                {"label": "✨ 润色全片讲稿", "action": "send_prompt", "prompt": "帮我把全片讲稿润色得更自然口语化"},
                {"label": "🎬 立即开始录制", "action": "send_prompt", "prompt": "开始录制视频"},
            ]
        )

    # ------------------------------------------------------------------
    # STAGE A: No project yet -> Real AI Requirements Analysis & Storyboard Planning!
    # ------------------------------------------------------------------
    elif not active_slug and not wants_help:
        rec = recommend_skill(
            {
                "files": [str(p) for p in staged_paths],
                "intent": user_text,
            },
            root_dir=skills_root,
        )
        if req_skill and req_skill != "auto" and req_skill in installed_ids:
            chosen_skill_id = req_skill
            chosen_skill_mode = "manual"
        elif pending_plan and pending_plan.get("skill_mode") == "manual":
            chosen_skill_id = pending_plan["skill_id"]
            chosen_skill_mode = "manual"
        else:
            chosen_skill_id = rec["skill_id"]
            chosen_skill_mode = "auto"

        plan, used_llm, llm_err = _analyze_request_and_plan(
            user_text=user_text,
            staged_paths=staged_paths,
            prior_plan=pending_plan,
            installed_skills=installed_skills,
            rec_skill=rec,
            chosen_skill_id=chosen_skill_id,
            chosen_skill_mode=chosen_skill_mode,
            cfg=cfg,
            projects_root=projects_root,
        )

        # If user explicitly asked to skip confirmation ("直接编排分镜"), materialize immediately after planning
        if wants_direct_skip_plan:
            slug, pdir, meta_rep = _materialize_project_from_plan(
                plan=plan,
                staged_paths=staged_paths,
                projects_root=projects_root,
                cfg=cfg,
                save_project_meta_fn=save_project_meta_fn,
                force_rule_draft=wants_force_rule,
            )
            active_slug = slug
            session = store.update_session(
                session_id,
                title=plan.get("title") or slug,
                project_slug=slug,
                skill_id=plan["skill_id"],
                skill_mode=plan["skill_mode"],
                pending_plan=None,
                staged_files=[],
            )
            reply_parts.append(
                f"已完成需求分析并直接为你创建项目 **`{slug}`**（共 **{meta_rep['scene_count']} 页**分镜，Skill：`{plan['skill_id']}`）。\n"
                f"- **AI 需求解读**：{plan['analysis']}"
                + (f"\n- ⚠️ {meta_rep['warning']}" if meta_rep.get("warning") else "")
            )
            sc_card = _build_script_summary_card(pdir, slug, plan["skill_id"], plan["skill_mode"])
            if sc_card:
                cards.append(sc_card)
            actions.extend(
                [
                    {"label": "打开 4 阶段工作台精修", "action": "open_project", "slug": slug},
                    {"label": "✨ 润色全片讲稿", "action": "send_prompt", "prompt": "帮我把全片讲稿润色得更自然口语化"},
                    {"label": "🎬 立即开始录制", "action": "send_prompt", "prompt": "开始录制视频"},
                ]
            )
        else:
            session = store.update_session(
                session_id,
                title=plan.get("title") or session.get("title") or "新视频制片对话",
                skill_id=plan["skill_id"],
                skill_mode=plan["skill_mode"],
                pending_plan=plan,
            )
            header_tag = "AI 导演已解读你的需求并拟定《分镜策划方案》" if used_llm else "已按规则生成初步《分镜策划方案》"
            err_notice = (
                f"\n- ⚠️ **说明**：大模型分析未成功（`{llm_err}`），当前展示的是规则初稿；请检查「模型配置」中的 LLM Key/模型名。"
                if (not used_llm and llm_err)
                else ""
            )
            sugg_block = (
                "\n- **导演建议**：" + "；".join(plan["suggestions"])
                if plan.get("suggestions")
                else ""
            )
            reply_parts.append(
                f"**{header_tag}**\n\n"
                f"{plan['analysis']}\n\n"
                f"- **建议项目**：`{plan['project_slug']}`（{plan['title']}）\n"
                f"- **目标受众与规格**：{plan['audience']} · `{plan['aspect_ratio']}` · 约 `{plan['estimated_seconds']}s` · 音色 `{plan['tts_profile']}`\n"
                f"- **匹配 Skill**：`{plan['skill_id']}`（{'手动指定' if plan['skill_mode'] == 'manual' else '自动匹配'}）{sugg_block}{err_notice}\n\n"
                f"请先核对下方逐页分镜策划——你可以继续发消息提出修改意见（如增删页、改时长、换口吻或换 Skill），满意后点击 **「✅ 确认方案，生成完整分镜」**！"
            )
            cards.append({"type": "plan_proposal", "plan": plan})
            actions.extend(
                [
                    {"label": "✅ 确认方案，生成完整分镜", "action": "send_prompt", "prompt": "确认方案，生成完整分镜脚本"},
                    {"label": "改短到 60 秒竖屏", "action": "send_prompt", "prompt": "请把方案调整为 60 秒竖屏 9:16 短视频节奏"},
                    {"label": "换紧凑汇报风格", "action": "send_prompt", "prompt": "请把整体口吻调整为紧凑汇报风格"},
                ]
            )

    # ------------------------------------------------------------------
    # STAGE C: Operations on an already materialized project
    # ------------------------------------------------------------------
    if active_slug and (projects_root / active_slug).is_dir():
        pdir = projects_root / active_slug
        pmeta = load_project_meta_fn(pdir)
        cur_skill = pmeta["skill_id"]
        cur_skill_mode = pmeta.get("skill_mode", "auto")
        script_path = pdir / "script.yaml"

        # If files were uploaded into an already-bound project, re-ingest PPT or docs cleanly
        if uploaded_files and not reply_parts:
            pptx_uploaded = [pdir / "inputs" / sanitize_filename_fn(fn, CHAT_UPLOAD_EXTS) for fn, _ in uploaded_files if Path(fn).suffix.lower() == ".pptx"]
            if pptx_uploaded:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    sc = ingest_ppt_preserve(pptx_uploaded[0], pdir, tts_profile=tts_pref or "free")
                render_script_preview(sc, pdir / "script_preview.md")
                reset_downstream(pdir, "ingest")
                reply_parts.append(f"已将新上传的 PPT 导入项目 **`{active_slug}`**（共 {len(sc.scenes)} 页）。")
            else:
                ingest_project_inputs(pdir)
                reply_parts.append(f"已将 {len(uploaded_files)} 个新素材存入项目 **`{active_slug}`** 的 `inputs/` 并重新解析摘要。")

        # Skip redundant mutation if we JUST materialized the project on this turn (unless user also asked to build)
        just_materialized = bool(reply_parts) and not uploaded_files

        if not just_materialized:
            # 1. Explicit Skill switch
            if req_skill and req_skill != "auto" and req_skill in installed_ids and req_skill != cur_skill:
                pmeta = save_project_meta_fn(pdir, pmeta["project_type"], req_skill, skill_mode="manual")
                cur_skill = pmeta["skill_id"]
                cur_skill_mode = "manual"
                store.update_session(session_id, skill_id=cur_skill, skill_mode="manual")
                reply_parts.append(f"已将项目 **`{active_slug}`** 的关联 Skill 切换为 **`{cur_skill}`**。")

            if script_path.is_file():
                sc = load_script(script_path)
                script_changed = False
                changes_desc: List[str] = []
                if aspect_pref and sc.meta.aspect_ratio != aspect_pref:
                    sc.meta.aspect_ratio = aspect_pref  # type: ignore[assignment]
                    script_changed = True
                    changes_desc.append(f"画幅 → `{aspect_pref}`")
                if theme_pref and sc.meta.theme != theme_pref:
                    sc.meta.theme = theme_pref  # type: ignore[assignment]
                    script_changed = True
                    changes_desc.append(f"主题 → `{theme_pref}`")
                if tts_pref and sc.meta.tts.profile != tts_pref:
                    sc.meta.tts.profile = tts_pref
                    sc.meta.tts.provider = ""
                    script_changed = True
                    changes_desc.append(f"配音档位 → `{tts_pref}`")
                if script_changed:
                    save_script(sc, script_path)
                    render_script_preview(sc, pdir / "script_preview.md")
                    reset_downstream(pdir, "script")
                    reply_parts.append(f"已更新项目 **`{active_slug}`** 配置：{'、'.join(changes_desc)}。")

                # 2. Highlight-only on PPT project (exact signature!)
                if wants_highlight_only:
                    if load_ppt_structure(pdir):
                        try:
                            new_sc, nar_stats = generate_ppt_course_narration(
                                sc,
                                pdir,
                                config=cfg,
                                style=_detect_polish_style(user_text),
                                notes_policy="highlight_only",
                                auto_spotlight=True,
                            )
                            save_script(new_sc, script_path)
                            render_script_preview(new_sc, pdir / "script_preview.md")
                            reply_parts.append(
                                f"已完成「锁定讲稿，仅生成重点标注」：台词原文 100% 保持不变，新增/更新 **{nar_stats.get('spotlights_set', 0)}** 处聚光框定位。"
                            )
                            sc_card = _build_script_summary_card(pdir, active_slug, cur_skill, cur_skill_mode)
                            if sc_card:
                                cards.append(sc_card)
                        except Exception as exc:
                            reply_parts.append(f"自动重点标注失败：{exc}")
                    else:
                        reply_parts.append("当前项目不是已解析结构的 PPT 课件，无法自动匹配 PPT 元素坐标；你可以在 4 阶段工作台手动框选重点。")

                # 3. Polish single scene or full script (exact signatures!)
                elif wants_polish:
                    style = _detect_polish_style(user_text)
                    m_num = SCENE_NUM_RE.search(user_text)
                    try:
                        if m_num:
                            idx = max(1, int(m_num.group(1))) - 1
                            if idx < len(sc.scenes):
                                target_sid = sc.scenes[idx].id
                                polished = polish_scene(sc, target_sid, style=style, config=cfg, project_dir=pdir)
                                save_script(polished, script_path)
                                render_script_preview(polished, pdir / "script_preview.md")
                                reset_downstream(pdir, "script")
                                reply_parts.append(
                                    f"已按「{style}」风格完成第 **{idx + 1}** 页（`{target_sid}`）口播讲稿润色（已自动保存撤销备份）。"
                                )
                            else:
                                reply_parts.append(f"当前脚本共有 {len(sc.scenes)} 页，未找到第 {idx + 1} 页。")
                        else:
                            polished = polish_script(sc, style=style, config=cfg, project_dir=pdir)
                            save_script(polished, script_path)
                            render_script_preview(polished, pdir / "script_preview.md")
                            reset_downstream(pdir, "script")
                            reply_parts.append(
                                f"已按「{style}」风格完成全片 **{len(polished.scenes)} 页**口播讲稿润色（已保留撤销备份），下面是最新分镜预览："
                            )
                        sc_card = _build_script_summary_card(pdir, active_slug, cur_skill, cur_skill_mode)
                        if sc_card:
                            cards.append(sc_card)
                    except Exception as exc:
                        reply_parts.append(f"AI 润色暂未成功：{exc}（请在「模型配置」确认大模型连通性）。")

        # 4. Trigger real background build if requested
        if wants_build:
            if not script_path.is_file():
                reply_parts.append("当前项目还没有分镜脚本 `script.yaml`，请先确认策划方案生成分镜。")
            else:
                try:
                    sc = load_script(script_path)
                    eff_tts = tts_pref or sc.meta.tts.profile or "free"
                    if eff_tts != sc.meta.tts.profile:
                        sc.meta.tts.profile = eff_tts
                        sc.meta.tts.provider = ""
                        save_script(sc, script_path)
                    cfg.resolve_voice(
                        profile=sc.meta.tts.profile,
                        explicit_provider=sc.meta.tts.provider,
                        explicit_voice=sc.meta.tts.voice,
                        explicit_resource_id=sc.meta.tts.resource_id,
                    )
                    confirm_stage(pdir, "script")
                    confirm_stage(pdir, "voice")
                    job = jobs.submit(
                        slug=active_slug,
                        project_dir=pdir,
                        config=cfg,
                        tts_profile=sc.meta.tts.profile,
                        aspect=sc.meta.aspect_ratio,
                        skip_clean=("纯净版" not in user_text),
                    )
                    reply_parts.append(
                        f"已启动后台录制任务（项目 **`{active_slug}`**，音色 `{sc.meta.tts.profile}`，画幅 `{sc.meta.aspect_ratio}`）。下方卡片会实时同步配音、渲染与 QA 质检进度："
                    )
                    cards.append(
                        {
                            "type": "task_live",
                            "task_id": job["id"],
                            "slug": active_slug,
                            "kind": "video_build",
                            "title": job.get("title") or f"视频录制 · {active_slug}",
                            "status": job.get("status", "queued"),
                            "progress_pct": job.get("progress_pct", 0),
                            "step_label": job.get("step_label", "等待开始"),
                        }
                    )
                except Exception as exc:
                    reply_parts.append(f"启动录制失败：{exc}")

        # 5. Conversational LLM advisor on bound project if user asked an open question / review request
        if not reply_parts:
            sc_card = _build_script_summary_card(pdir, active_slug, cur_skill, cur_skill_mode)
            v_card = _build_video_card(pdir, active_slug)
            if wants_status:
                st = compute_stage_state(pdir)
                reply_parts.append(
                    f"项目 **`{active_slug}`** 当前处于阶段 `{st['current_stage']}`，绑定 Skill 为 **`{cur_skill}`**。"
                )
                if sc_card:
                    cards.append(sc_card)
                if v_card:
                    cards.append(v_card)
            elif detect_polish_backend(cfg).get("backend") != "none" and script_path.is_file():
                try:
                    sc = load_script(script_path)
                    outline = "\n".join(
                        f"- P{i} ({s.id}, {s.template}): {s.title} | 台词：{' / '.join(ln.text for b in s.beats for ln in b.lines)[:120]}"
                        for i, s in enumerate(sc.scenes[:12], start=1)
                    )
                    advisor_prompt = (
                        f"你是 AI 视频制片导演。当前正在制作项目 `{active_slug}`（Skill={cur_skill}，共 {len(sc.scenes)} 页，画幅 {sc.meta.aspect_ratio}，音色 {sc.meta.tts.profile}）。\n"
                        f"当前分镜概览：\n{outline}\n\n"
                        f"用户说：{user_text}\n\n"
                        f"请用简洁、有建设性的中文回复（不超过 220 字），分析用户的意见并告诉他可以直接回复哪句指令让我执行（如润色第几页、换画幅/音色、或开始录制）。"
                    )
                    reply_parts.append(_call_llm_text(advisor_prompt, cfg).strip())
                except Exception:
                    reply_parts.append(
                        f"已定位到项目 **`{active_slug}`**（Skill: `{cur_skill}`）。你可以直接告诉我：\n"
                        f"- 「润色第 2 页讲稿」或「润色全片，换紧凑汇报风格」\n"
                        f"- 「换成竖屏 9:16 / 换豆包语音 / 换我的克隆声音」\n"
                        f"- 「开始录制视频」"
                    )
            else:
                if sc_card:
                    cards.append(sc_card)
                if v_card:
                    cards.append(v_card)
                reply_parts.append(
                    f"已定位到项目 **`{active_slug}`**（Skill: `{cur_skill}`）。你可以直接告诉我润色讲稿、切换画幅/音色，或回复「开始录制视频」。"
                )
            actions.extend(
                [
                    {"label": "打开 4 阶段工作台精修", "action": "open_project", "slug": active_slug},
                    {"label": "✨ 润色全片讲稿", "action": "send_prompt", "prompt": "帮我把全片讲稿润色得更自然口语化"},
                    {"label": "🎬 立即开始录制", "action": "send_prompt", "prompt": "开始录制视频"},
                ]
            )
        elif not actions:
            actions.append({"label": "打开 4 阶段工作台精修", "action": "open_project", "slug": active_slug})
            if not wants_build and script_path.is_file():
                actions.append({"label": "🎬 立即开始录制", "action": "send_prompt", "prompt": "开始录制视频"})

    # ------------------------------------------------------------------
    # GREETING / HELP when no project & no plan yet
    # ------------------------------------------------------------------
    if not reply_parts:
        skill_names = "、".join(f"`{s['id']}`（{s['name']}）" for s in installed_skills) or "暂无"
        reply_parts.append(
            f"你好！我是你的 **AI 视频制片导演**。目前工作台已安装 **{len(installed_skills)} 个 Skill**：{skill_names}。\n\n"
            f"标准制片流程很简单：\n"
            f"1. **提出需求 / 拖入素材**（PPTX / PDF / Word / Markdown / 配图）→ 我先用 AI 解读你的目标受众、核心结构与逐页分镜策划；\n"
            f"2. **多轮讨论或一键确认方案** → 自动创建项目并生成完整分镜脚本；\n"
            f"3. **对话精修或进入 4 阶段工作台微调 → 开始录制出片**！"
        )
        actions = [
            {"label": "策划一条 1 分钟 RAG 科普视频", "action": "fill_prompt", "prompt": "帮我策划一条 1 分钟的技术科普视频，面向业务同学讲清什么是 RAG 检索增强生成以及它的三大核心步骤。"},
            {"label": "查看已安装 Skills", "action": "goto_view", "view": "skills"},
            {"label": "查看任务队列", "action": "goto_view", "view": "tasks"},
        ]

    assistant_msg = store.append_message(
        session_id,
        "assistant",
        "\n\n".join(reply_parts),
        cards=cards,
        actions=actions,
    )
    log_api_fn(
        "INFO",
        "ai",
        f"对话制片响应 ({session_id})",
        project=active_slug,
        t0=t0,
        detail={"session_id": session_id, "attachments": len(uploaded_files), "cards": [c["type"] for c in cards]},
    )
    return {
        "session": store.get_session(session_id),
        "assistant_message": assistant_msg,
    }
