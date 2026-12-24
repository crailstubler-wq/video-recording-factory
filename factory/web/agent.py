from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
import warnings
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from factory.ai_director import generate_ai_script_from_inputs
from factory.ai_polish import detect_polish_backend, polish_scene, polish_script
from factory.config import FactoryConfig
from factory.draft_gen import generate_draft_from_inputs
from factory.ingest import DOC_EXTS, IMG_EXTS, ingest_project_inputs
from factory.ppt_ingest import ingest_ppt_preserve
from factory.ppt_narrator import generate_ppt_course_narration, load_ppt_structure
from factory.preview import render_script_preview
from factory.schema import load_script, save_script
from factory.skill_registry import get_skill, list_skills, recommend_skill
from factory.stage_gate import compute_stage_state, confirm_stage, reset_downstream
from factory.web.jobs import BuildJobManager

CHAT_UPLOAD_EXTS = DOC_EXTS | IMG_EXTS | {".pptx"}
SCENE_NUM_RE = re.compile(r"第\s*(\d{1,3})\s*[页屏幕节]")


class ChatSessionStore:
    """Thread-safe JSON store for conversational video-director sessions."""

    def __init__(self, root_dir: Path | str) -> None:
        self.root_dir = Path(root_dir).resolve()
        self.state_dir = self.root_dir / ".factory_state"
        self.file_path = self.state_dir / "chat_sessions.json"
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

    def list_sessions(self) -> List[Dict[str, Any]]:
        with self._lock:
            all_s = self._read_all()
            items = []
            for s in all_s.values():
                msgs = s.get("messages") or []
                last_preview = ""
                if msgs:
                    last_preview = str(msgs[-1].get("content") or "")[:90]
                items.append(
                    {
                        "id": s["id"],
                        "title": s.get("title") or "新视频制片对话",
                        "project_slug": s.get("project_slug") or "",
                        "skill_id": s.get("skill_id") or "auto",
                        "skill_mode": s.get("skill_mode") or "auto",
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
                if v is not None:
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


def _slugify_name(raw: str, projects_root: Path) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", (raw or "").strip()).strip("-_")
    base = (cleaned[:28] if cleaned else "video") or "video"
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
    # Check custom registered voice aliases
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
        if idx <= 6:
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
    """Execute one conversational turn with real factory tools (ingest, direct, polish, highlight, config, build)."""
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

    # Resolve target project slug & requested Skill
    active_slug = (explicit_project_slug or session.get("project_slug") or "").strip()
    if active_slug and not (projects_root / active_slug).is_dir():
        active_slug = ""

    installed_skills = list_skills(skills_root)
    installed_ids = {s["id"] for s in installed_skills}
    req_skill = (explicit_skill_id or "").strip()
    # Also detect if user explicitly named an installed skill in text
    if not req_skill or req_skill == "auto":
        for sid in installed_ids:
            if sid in user_text.lower():
                req_skill = sid
                break

    cards: List[Dict[str, Any]] = []
    actions: List[Dict[str, Any]] = []
    reply_parts: List[str] = []

    low_text = user_text.lower()
    wants_build = any(k in low_text for k in ("开始录制", "生成视频", "立即录制", "直接出片", "开始出片", "渲染视频", "渲染成片", "导出视频"))
    wants_highlight_only = any(k in low_text for k in ("只补重点", "只做重点", "只生成重点", "保留备注", "聚光框", "聚光灯", "重点标注", "highlight_only"))
    wants_polish = any(k in low_text for k in ("润色", "口语化", "优化讲稿", "改得更", "改写讲稿"))
    wants_status = any(k in low_text for k in ("状态", "进度", "做到哪", "查看脚本", "预览"))
    wants_help = (not uploaded_files and not active_slug and any(k in low_text for k in ("你能做什么", "怎么用", "有哪些skill", "有哪些 skill", "帮助", "你好", "hi", "hello")))

    tts_pref = _detect_tts_preference(user_text, cfg)
    aspect_pref = _detect_aspect_preference(user_text)
    theme_pref = _detect_theme_preference(user_text)

    # ------------------------------------------------------------------
    # CASE A: Files uploaded OR user gives a fresh creation brief without active project
    # ------------------------------------------------------------------
    creates_from_text_brief = (
        not uploaded_files
        and not active_slug
        and not wants_help
        and len(user_text) >= 12
        and any(k in low_text for k in ("做", "录", "生成", "制作", "讲", "视频", "科普", "介绍", "课程", "总结", "大纲"))
    )

    if uploaded_files or creates_from_text_brief:
        # Infer project slug if needed
        if not active_slug:
            seed_name = Path(uploaded_files[0][0]).stem if uploaded_files else user_text[:18]
            active_slug = _slugify_name(seed_name, projects_root)
        pdir = projects_root / active_slug
        (pdir / "inputs").mkdir(parents=True, exist_ok=True)

        saved_files: List[Path] = []
        for raw_name, raw_bytes in uploaded_files:
            safe_name = sanitize_filename_fn(raw_name, CHAT_UPLOAD_EXTS)
            dst = (pdir / "inputs" / safe_name).resolve()
            dst.write_bytes(raw_bytes)
            saved_files.append(dst)

        if creates_from_text_brief and not saved_files:
            brief_file = pdir / "inputs" / "brief.md"
            brief_file.write_text(f"# 视频制作需求\n\n{user_text}\n", encoding="utf-8")
            saved_files.append(brief_file)

        # Recommend or apply explicit Skill
        rec = recommend_skill(
            {
                "files": [str(p) for p in saved_files],
                "intent": user_text,
            },
            root_dir=skills_root,
        )
        if req_skill and req_skill != "auto" and req_skill in installed_ids:
            chosen_skill_id = req_skill
            chosen_skill_mode = "manual"
            skill_reason = f"已按你的指定绑定 Skill `{chosen_skill_id}`。"
        else:
            chosen_skill_id = rec["skill_id"]
            chosen_skill_mode = "auto"
            skill_reason = rec["reason"]

        pptx_files = [p for p in saved_files if p.suffix.lower() == ".pptx"]
        pdf_files = [p for p in saved_files if p.suffix.lower() == ".pdf"]
        md_files = [p for p in saved_files if p.suffix.lower() == ".md"]
        is_ppt_flow = bool(pptx_files) or (chosen_skill_id == "ppt-lecture" and bool(pdf_files))
        project_type = "ppt" if is_ppt_flow else ("markdown" if md_files else "document")

        save_project_meta_fn(
            pdir,
            project_type,
            chosen_skill_id,
            skill_mode=chosen_skill_mode,
        )

        # Default safe TTS profile: honor user preference, else draft/free
        init_tts = tts_pref or "free"
        if init_tts == "my-voice":
            try:
                cfg.resolve_voice(profile="my-voice")
            except Exception:
                init_tts = "free"

        if is_ppt_flow:
            deck_path = pptx_files[0] if pptx_files else pdf_files[0]
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                script = ingest_ppt_preserve(deck_path=deck_path, project_dir=pdir, tts_profile=init_tts)
            if aspect_pref:
                script.meta.aspect_ratio = aspect_pref
            if theme_pref:
                script.meta.theme = theme_pref
            save_script(script, pdir / "script.yaml")
            render_script_preview(script, pdir / "script_preview.md")
            reset_downstream(pdir, "ingest")

            extra_note = ""
            if wants_highlight_only and detect_polish_backend(cfg).get("backend") != "none":
                try:
                    res = generate_ppt_course_narration(
                        pdir,
                        cfg,
                        notes_policy="highlight_only",
                        requirements=user_text,
                    )
                    extra_note = f"\n- 已同步执行「锁定讲稿 + 自动重点聚光标注」，共标注 **{res.get('spotlights_set', 0)}** 处重点区域。"
                except Exception as exc:
                    extra_note = f"\n- 自动重点标注未能完成（已保留原讲稿）：{exc}"

            reply_parts.append(
                f"已为你创建 PPT 项目 **`{active_slug}`** 并完成原版幻灯片解析（共 **{len(script.scenes)} 页**）。\n"
                f"- **关联 Skill**：`{chosen_skill_id}`（{'自动匹配' if chosen_skill_mode == 'auto' else '手动指定'}）— {skill_reason}{extra_note}"
            )
        else:
            ingest_project_inputs(pdir)
            backend_info = detect_polish_backend(cfg)
            used_ai_director = False
            if backend_info.get("backend") != "none":
                try:
                    script = generate_ai_script_from_inputs(
                        pdir,
                        cfg,
                        requirements=user_text,
                        tts_profile=init_tts,
                        aspect_ratio=aspect_pref or "16:9",
                        theme=theme_pref or "tech-dark",
                    )
                    used_ai_director = True
                except Exception:
                    script = generate_draft_from_inputs(
                        pdir,
                        tts_profile=init_tts,
                        aspect_ratio=aspect_pref or "16:9",
                        theme=theme_pref or "tech-dark",
                    )
            else:
                script = generate_draft_from_inputs(
                    pdir,
                    tts_profile=init_tts,
                    aspect_ratio=aspect_pref or "16:9",
                    theme=theme_pref or "tech-dark",
                )
            render_script_preview(script, pdir / "script_preview.md")
            reset_downstream(pdir, "ingest")
            reply_parts.append(
                f"已为你创建视频项目 **`{active_slug}`** 并完成分镜编排（共 **{len(script.scenes)} 个分镜**，{'AI 智能编导' if used_ai_director else '规则快拆'}）。\n"
                f"- **关联 Skill**：`{chosen_skill_id}`（{'自动匹配' if chosen_skill_mode == 'auto' else '手动指定'}）— {skill_reason}"
            )

        # Update session title & binding
        new_title = session.get("title")
        if not session.get("project_slug") or new_title in ("", "新视频制片对话"):
            new_title = f"{active_slug}"
        session = store.update_session(
            session_id,
            title=new_title,
            project_slug=active_slug,
            skill_id=chosen_skill_id,
            skill_mode=chosen_skill_mode,
        )

        sc_card = _build_script_summary_card(pdir, active_slug, chosen_skill_id, chosen_skill_mode)
        if sc_card:
            cards.append(sc_card)

        actions.extend(
            [
                {"label": "打开 4 阶段工作台精修", "action": "open_project", "slug": active_slug},
                {"label": "直接开始录制视频", "action": "send_prompt", "prompt": "开始录制视频"},
                {"label": "润色全片讲稿", "action": "send_prompt", "prompt": "帮我把全片讲稿润色得更自然口语化"},
            ]
        )

    # ------------------------------------------------------------------
    # CASE B: Operations on an already bound project (edit/config/polish/highlight/build)
    # ------------------------------------------------------------------
    if active_slug and (projects_root / active_slug).is_dir():
        pdir = projects_root / active_slug
        pmeta = load_project_meta_fn(pdir)
        cur_skill = pmeta["skill_id"]
        cur_skill_mode = pmeta.get("skill_mode", "auto")

        # 1. Explicit Skill switch on existing project (without new uploads)
        if not uploaded_files and req_skill and req_skill != "auto" and req_skill in installed_ids and req_skill != cur_skill:
            pmeta = save_project_meta_fn(pdir, pmeta["project_type"], req_skill, skill_mode="manual")
            cur_skill = pmeta["skill_id"]
            cur_skill_mode = "manual"
            store.update_session(session_id, skill_id=cur_skill, skill_mode="manual")
            reply_parts.append(f"已将项目 **`{active_slug}`** 的关联 Skill 切换为 **`{cur_skill}`**。")

        # 2. Apply aspect / theme / TTS overrides if mentioned (and not already handled in fresh creation)
        script_path = pdir / "script.yaml"
        if script_path.is_file() and not uploaded_files and not creates_from_text_brief:
            script_changed = False
            sc = load_script(script_path)
            changes_desc: List[str] = []
            if aspect_pref and sc.meta.aspect_ratio != aspect_pref:
                sc.meta.aspect_ratio = aspect_pref
                script_changed = True
                changes_desc.append(f"画幅 → `{aspect_pref}`")
            if theme_pref and sc.meta.theme != theme_pref:
                sc.meta.theme = theme_pref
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

            # 3. Highlight-only on PPT project
            if wants_highlight_only:
                if load_ppt_structure(pdir):
                    try:
                        res = generate_ppt_course_narration(
                            pdir,
                            cfg,
                            notes_policy="highlight_only",
                            requirements=user_text,
                        )
                        reply_parts.append(
                            f"已完成「锁定讲稿，仅生成重点标注」：文字 100% 保持不变，新增/更新 **{res.get('spotlights_set', 0)}** 处聚光框定位。"
                        )
                    except Exception as exc:
                        reply_parts.append(f"执行自动重点标注时遇到问题：{exc}。你可以先在「模型配置」检查大模型连通性。")
                else:
                    reply_parts.append("当前项目不是已解析结构的 PPT 课件，无法直接匹配 PPT 元素坐标；你可以在工作台手动拖拽重点框。")

            # 4. Polish single scene or full script
            elif wants_polish:
                style = _detect_polish_style(user_text)
                m_num = SCENE_NUM_RE.search(user_text)
                try:
                    if m_num:
                        idx = max(1, int(m_num.group(1))) - 1
                        if idx < len(sc.scenes):
                            target_sid = sc.scenes[idx].id
                            polish_scene(pdir, target_sid, cfg, style=style)
                            reset_downstream(pdir, "script")
                            reply_parts.append(f"已按「{style}」风格润色第 **{idx + 1}** 页（`{target_sid}`）口播讲稿，并自动保留了撤销备份。")
                        else:
                            reply_parts.append(f"当前脚本共有 {len(sc.scenes)} 页，未找到第 {idx + 1} 页。")
                    else:
                        polish_script(pdir, cfg, style=style)
                        reset_downstream(pdir, "script")
                        reply_parts.append(f"已按「{style}」风格完成全片 {len(sc.scenes)} 页讲稿润色，你可以审阅或直接回复「开始录制」。")
                except Exception as exc:
                    reply_parts.append(f"AI 润色暂未成功：{exc}（可在「模型配置」确认大模型服务已就绪）。")

        # 5. Trigger real background build if user asked to record/render!
        if wants_build:
            if not script_path.is_file():
                reply_parts.append("当前项目还没有生成分镜脚本 `script.yaml`，请先上传 PPT/文档或描述你想录制的主题。")
            else:
                try:
                    sc = load_script(script_path)
                    # Honor explicit TTS override if specified in this same turn
                    eff_tts = tts_pref or sc.meta.tts.profile or "free"
                    if eff_tts != sc.meta.tts.profile:
                        sc.meta.tts.profile = eff_tts
                        sc.meta.tts.provider = ""
                        save_script(sc, script_path)
                    # Validate voice availability before submitting
                    cfg.resolve_voice(
                        profile=sc.meta.tts.profile,
                        explicit_provider=sc.meta.tts.provider,
                        explicit_voice=sc.meta.tts.voice,
                        explicit_resource_id=sc.meta.tts.resource_id,
                    )
                    # User explicitly confirmed recording via chat -> satisfy 4-stage gate cleanly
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
                        f"已启动后台录制任务（项目 **`{active_slug}`**，音色档位 `{sc.meta.tts.profile}`，画幅 `{sc.meta.aspect_ratio}`）。你可以在下方卡片实时查看配音、渲染与 QA 质检进度："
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

        # 6. Status / fallback summary for bound project if no mutation occurred
        if not reply_parts:
            st = compute_stage_state(pdir)
            sc_card = _build_script_summary_card(pdir, active_slug, cur_skill, cur_skill_mode)
            if sc_card:
                cards.append(sc_card)
            v_card = _build_video_card(pdir, active_slug)
            if v_card:
                cards.append(v_card)
            if wants_status:
                reply_parts.append(
                    f"项目 **`{active_slug}`** 当前处于阶段 `{st['current_stage']}`，绑定 Skill 为 **`{cur_skill}`**。"
                )
            else:
                reply_parts.append(
                    f"已定位到当前项目 **`{active_slug}`**（Skill: `{cur_skill}`）。你可以直接告诉我：\n"
                    f"- 「润色第 2 页讲稿」或「润色全片，换紧凑汇报风格」\n"
                    f"- 「保留备注只补聚光框重点」\n"
                    f"- 「换成竖屏 9:16 / 换免费语音 / 换我的克隆声音」\n"
                    f"- 「开始录制视频」立即生成成片并质检"
                )
            actions.extend(
                [
                    {"label": "打开 4 阶段工作台", "action": "open_project", "slug": active_slug},
                    {"label": "开始录制视频", "action": "send_prompt", "prompt": "开始录制视频"},
                ]
            )
        elif not actions:
            actions.append({"label": "打开 4 阶段工作台", "action": "open_project", "slug": active_slug})
            if not wants_build and script_path.is_file():
                actions.append({"label": "立即开始录制", "action": "send_prompt", "prompt": "开始录制视频"})

    # ------------------------------------------------------------------
    # CASE C: No project bound yet & user sent a greeting/question
    # ------------------------------------------------------------------
    if not reply_parts:
        skill_names = "、".join(f"`{s['id']}`（{s['name']}）" for s in installed_skills) or "暂无"
        reply_parts.append(
            f"你好！我是你的 **AI 视频制片导演**。目前工作台已加载 **{len(installed_skills)} 个 Skill**：{skill_names}。\n\n"
            f"你可以直接把 **PPTX / PDF / Word / Markdown / 配图** 拖进下方输入框，用自然语言告诉我你想录什么视频（例如「把这份 PPT 录成 5 分钟讲课视频，保留备注只补聚光灯，用免费语音」），我会自动匹配 Skill、编排分镜并启动录制！"
        )
        actions = [
            {"label": "用纯文字主题快速试录一条短片", "action": "fill_prompt", "prompt": "帮我制作一条 1 分钟的技术科普视频，介绍什么是 RAG 检索增强生成以及它的三大核心步骤，用草稿语音直接编排分镜。"},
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
