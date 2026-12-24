from __future__ import annotations

import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import yaml
from pydantic import BaseModel, Field

DEFAULT_ROOT_DIR = Path(__file__).resolve().parent.parent
BUILTIN_SKILL_IDS: Set[str] = {"ppt-lecture", "knowledge-explainer"}
SKILL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,40}$")

_PPT_EXTS = {"pptx", "ppt"}
_DOC_EXTS = {"md", "markdown", "txt", "docx", "doc", "html", "htm"}
_PPT_INTENT_KEYWORDS = ("ppt", "pptx", "课件", "幻灯片", "原画", "讲稿锁定", "保留备注", "演讲者备注", "逐页")
_DOC_INTENT_KEYWORDS = ("科普", "图解", "文档", "文章", "报告", "技术解读", "重新设计", "知识讲解")
_SLIDE_NAME_KEYWORDS = ("slide", "deck", "ppt", "课件", "讲义", "汇报")


class SkillInputs(BaseModel):
    accepted: List[str] = Field(default_factory=list)
    requirements: List[str] = Field(default_factory=list)


class SkillConstraints(BaseModel):
    source_visual: str = ""
    narration: str = ""
    external_upload: str = "deny_by_default"


class SkillTools(BaseModel):
    allow: List[str] = Field(default_factory=list)


class SkillWorkflowStep(BaseModel):
    id: str
    tool: str
    depends_on: List[str] = Field(default_factory=list)


class SkillManifest(BaseModel):
    id: str
    name: str = ""
    version: str
    description: str
    inputs: SkillInputs = Field(default_factory=SkillInputs)
    constraints: SkillConstraints = Field(default_factory=SkillConstraints)
    tools: SkillTools = Field(default_factory=SkillTools)
    workflow: List[SkillWorkflowStep] = Field(default_factory=list)
    outputs: List[str] = Field(default_factory=list)
    quality_gates: List[str] = Field(default_factory=list)


def _normalize_ext(raw: str) -> str:
    s = str(raw or "").strip().lower()
    if not s:
        return ""
    if "/" in s or "\\" in s or "." in s:
        suffix = Path(s).suffix.lower().lstrip(".")
        if suffix:
            return suffix
    return s.lstrip(".")


def _load_skill_manifest(manifest_path: Path) -> Dict[str, Any]:
    raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Skill 清单格式无效（必须为 YAML 映射）: {manifest_path}")
    manifest = SkillManifest.model_validate(raw)
    data = manifest.model_dump()
    if not data["name"]:
        data["name"] = data["id"]
    skill_dir = manifest_path.parent
    guide_path = skill_dir / "SKILL.md"
    data["is_builtin"] = manifest.id in BUILTIN_SKILL_IDS
    data["skill_dir"] = str(skill_dir)
    data["manifest_path"] = str(manifest_path)
    data["has_guide"] = guide_path.is_file()
    data["guide_path"] = str(guide_path) if guide_path.is_file() else ""
    return data


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp_path.write_text(text, encoding="utf-8")
        os.replace(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)


def save_skill(
    root_dir: Path | str | None,
    payload: Dict[str, Any],
    *,
    allow_overwrite: bool = True,
) -> Dict[str, Any]:
    """Validate and atomically save a skill's `skill.yaml` and `SKILL.md` under `<root_dir>/skills/<id>/`."""
    if not isinstance(payload, dict):
        raise ValueError("Skill 数据必须为对象")

    skill_id = str(payload.get("id") or "").strip()
    if not skill_id or not SKILL_ID_RE.fullmatch(skill_id):
        raise ValueError("Skill ID 仅允许 2~41 位小写字母、数字、下划线或连字符，且须以小写字母或数字开头")

    base = Path(root_dir).resolve() if root_dir is not None else DEFAULT_ROOT_DIR
    skills_root = (base / "skills").resolve()
    skill_dir = (skills_root / skill_id).resolve()
    if not skill_dir.is_relative_to(skills_root) or skill_dir == skills_root:
        raise ValueError(f"非法的 Skill 目录: {skill_id}")

    manifest_path = skill_dir / "skill.yaml"
    if not allow_overwrite and (manifest_path.exists() or skill_dir.exists()):
        raise FileExistsError(f"Skill '{skill_id}' 已存在")

    guide_markdown = str(payload.get("guide_markdown") or "")
    raw_manifest = {
        k: v
        for k, v in payload.items()
        if k not in {"guide_markdown", "skill_dir", "manifest_path", "has_guide", "guide_path", "is_builtin"}
    }
    raw_manifest["id"] = skill_id
    if "version" not in raw_manifest or raw_manifest["version"] == "":
        raw_manifest["version"] = "1.0.0"

    manifest = SkillManifest.model_validate(raw_manifest)
    manifest_data = manifest.model_dump()
    if not manifest_data["name"]:
        manifest_data["name"] = manifest_data["id"]

    yaml_text = yaml.safe_dump(manifest_data, allow_unicode=True, sort_keys=False)
    _atomic_write_text(manifest_path, yaml_text)
    _atomic_write_text(skill_dir / "SKILL.md", guide_markdown)

    saved = get_skill(base, skill_id)
    if saved is None:
        raise RuntimeError(f"保存 Skill 后未能重新读取: {skill_id}")
    return saved


def delete_skill(root_dir: Path | str | None, skill_id: str) -> None:
    """Delete a custom skill directory under `<root_dir>/skills/<skill_id>`. Builtin skills cannot be deleted."""
    sid = str(skill_id or "").strip()
    if not sid or not SKILL_ID_RE.fullmatch(sid):
        raise ValueError(f"非法的 Skill ID: {skill_id}")
    if sid in BUILTIN_SKILL_IDS:
        raise ValueError("内置 Skill 不允许删除")

    base = Path(root_dir).resolve() if root_dir is not None else DEFAULT_ROOT_DIR
    skills_root = (base / "skills").resolve()
    skill_dir = (skills_root / sid).resolve()
    if not skill_dir.is_relative_to(skills_root) or skill_dir == skills_root:
        raise ValueError(f"非法的 Skill 路径: {skill_id}")
    if not skill_dir.is_dir() or not (skill_dir / "skill.yaml").is_file():
        raise FileNotFoundError(f"未找到 Skill: {sid}")
    shutil.rmtree(skill_dir)


def list_skills(root_dir: Path | str | None = None) -> List[Dict[str, Any]]:
    """Scan `<root_dir>/skills/*/skill.yaml` and return validated skill manifests sorted by id."""
    base = Path(root_dir).resolve() if root_dir is not None else DEFAULT_ROOT_DIR
    skills_root = base / "skills"
    if not skills_root.is_dir():
        return []

    skills: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()
    for manifest_path in sorted(skills_root.glob("*/skill.yaml")):
        if not manifest_path.is_file():
            continue
        item = _load_skill_manifest(manifest_path)
        sid = item["id"]
        if sid in seen_ids:
            raise ValueError(f"发现重复的 Skill ID: {sid} ({manifest_path})")
        seen_ids.add(sid)
        skills.append(item)

    skills.sort(key=lambda s: s["id"])
    return skills


def get_skill(root_dir: Path | str | None, skill_id: str) -> Optional[Dict[str, Any]]:
    """Load a single skill by `id` (or `id@version`), including its SKILL.md guide markdown."""
    target = str(skill_id or "").strip()
    if not target:
        return None

    want_id, _, want_ver = target.partition("@")
    for item in list_skills(root_dir):
        if item["id"] != want_id:
            continue
        if want_ver and item["version"] != want_ver:
            continue
        enriched = dict(item)
        guide_path = Path(enriched["guide_path"]) if enriched.get("guide_path") else None
        enriched["guide_markdown"] = (
            guide_path.read_text(encoding="utf-8")
            if guide_path is not None and guide_path.is_file()
            else ""
        )
        return enriched
    return None


def _extract_input_signals(inputs_info: Dict[str, Any]) -> Dict[str, Any]:
    exts: Set[str] = set()
    filenames: List[str] = []
    locked_source = False

    for key in ("extensions", "exts", "file_types"):
        val = inputs_info.get(key)
        if isinstance(val, str):
            norm = _normalize_ext(val)
            if norm:
                exts.add(norm)
        elif isinstance(val, (list, tuple, set)):
            for item in val:
                norm = _normalize_ext(str(item))
                if norm:
                    exts.add(norm)

    for key in ("files", "file_paths", "sources"):
        val = inputs_info.get(key)
        if isinstance(val, (str, Path)):
            val = [val]
        if not isinstance(val, (list, tuple, set)):
            continue
        for item in val:
            if isinstance(item, dict):
                if item.get("locked"):
                    locked_source = True
                kind = _normalize_ext(str(item.get("kind") or item.get("ext") or ""))
                if kind:
                    exts.add(kind)
                raw_path = str(item.get("path") or item.get("name") or item.get("filename") or "")
                if raw_path:
                    filenames.append(Path(raw_path).name.lower())
                    p_ext = _normalize_ext(raw_path)
                    if p_ext:
                        exts.add(p_ext)
            else:
                raw_path = str(item)
                if raw_path:
                    filenames.append(Path(raw_path).name.lower())
                    p_ext = _normalize_ext(raw_path)
                    if p_ext:
                        exts.add(p_ext)

    intent_parts = [
        str(inputs_info.get(k) or "").strip()
        for k in ("intent", "goal", "prompt", "description")
        if inputs_info.get(k)
    ]
    intent_text = " ".join(intent_parts).lower()

    has_pptx = bool(inputs_info.get("has_pptx")) or bool(exts & _PPT_EXTS)
    has_pdf = bool(inputs_info.get("has_pdf")) or ("pdf" in exts)
    has_docs = bool(inputs_info.get("has_docs")) or bool(exts & _DOC_EXTS)
    preserve_visual_raw = inputs_info.get("preserve_visual")
    source_visual_locked = bool(
        locked_source
        or inputs_info.get("source_visual_locked")
        or preserve_visual_raw is True
        or inputs_info.get("locked_visual")
        or inputs_info.get("is_slide_deck")
        or inputs_info.get("template") == "slide_deck"
    )
    has_notes = bool(
        inputs_info.get("has_notes")
        or inputs_info.get("preserve_narration")
        or inputs_info.get("locked_narration")
        or inputs_info.get("notes_policy") in ("preserve_notes", "highlight_only")
    )

    return {
        "exts": exts,
        "filenames": filenames,
        "intent": intent_text,
        "has_pptx": has_pptx,
        "has_pdf": has_pdf,
        "has_docs": has_docs,
        "preserve_visual_explicit_false": preserve_visual_raw is False,
        "source_visual_locked": source_visual_locked,
        "has_notes": has_notes,
    }


def recommend_skill(
    inputs_info: Optional[Dict[str, Any]],
    root_dir: Path | str | None = None,
) -> Dict[str, Any]:
    """Deterministically route inputs/constraints to the best matching Skill."""
    info = inputs_info if isinstance(inputs_info, dict) else {}
    sig = _extract_input_signals(info)

    matched_rules: List[str] = []
    confidence = "high"

    intent = sig["intent"]
    has_ppt_intent = any(kw in intent for kw in _PPT_INTENT_KEYWORDS)
    has_doc_intent = any(kw in intent for kw in _DOC_INTENT_KEYWORDS)
    has_slide_filename = any(
        any(kw in fname for kw in _SLIDE_NAME_KEYWORDS)
        for fname in sig["filenames"]
    )

    if sig["has_pptx"]:
        recommended_id = "ppt-lecture"
        matched_rules.append("pptx_input")
        if sig["has_notes"]:
            matched_rules.append("speaker_notes_present")
        if sig["source_visual_locked"]:
            matched_rules.append("source_visual_locked")
        reason = "检测到 PPTX 演示文稿输入，优先使用原画锁定课程 Skill（ppt-lecture）保留版式与讲稿。"
    elif sig["source_visual_locked"] and not sig["preserve_visual_explicit_false"]:
        recommended_id = "ppt-lecture"
        matched_rules.append("source_visual_locked")
        reason = "输入显式要求锁定原画或按幻灯片模式呈现，路由至 ppt-lecture。"
    elif sig["has_pdf"]:
        if (sig["has_notes"] or has_slide_filename or has_ppt_intent) and not sig["preserve_visual_explicit_false"] and not has_doc_intent:
            recommended_id = "ppt-lecture"
            matched_rules.append("pdf_slide_deck")
            reason = "检测到幻灯片 PDF 课件信号，路由至原画锁定课程 Skill（ppt-lecture）。"
        elif sig["has_docs"] or sig["preserve_visual_explicit_false"] or has_doc_intent:
            recommended_id = "knowledge-explainer"
            matched_rules.append("pdf_document_explainer")
            reason = "检测到文档/报告图解意图或混合文档输入，路由至知识图解讲解 Skill（knowledge-explainer）。"
        else:
            recommended_id = "knowledge-explainer"
            confidence = "medium"
            matched_rules.append("pdf_default_explainer")
            reason = "检测到普通 PDF 文档（未标明原画锁稿课件），默认路由至知识图解讲解 Skill（knowledge-explainer）。"
    elif sig["has_docs"]:
        recommended_id = "knowledge-explainer"
        matched_rules.append("document_input")
        reason = "检测到 Markdown/文本/Word 等文档素材，路由至知识图解讲解 Skill（knowledge-explainer）。"
    elif has_ppt_intent:
        recommended_id = "ppt-lecture"
        confidence = "medium"
        matched_rules.append("intent_ppt_lecture")
        reason = "根据用户意图中的课件/PPT 关键词，推荐原画锁定课程 Skill（ppt-lecture）。"
    else:
        recommended_id = "knowledge-explainer"
        confidence = "medium"
        matched_rules.append("default_explainer")
        reason = "未检测到 PPT 锁定信号，默认推荐通用文档知识图解讲解 Skill（knowledge-explainer）。"

    available = list_skills(root_dir)
    skill_obj = get_skill(root_dir, recommended_id)
    alternatives = [s["id"] for s in available if s["id"] != recommended_id]

    return {
        "skill_id": recommended_id,
        "version": skill_obj["version"] if skill_obj else "1.0.0",
        "reason": reason,
        "confidence": confidence,
        "matched_rules": matched_rules,
        "alternatives": alternatives,
        "skill": skill_obj,
    }
