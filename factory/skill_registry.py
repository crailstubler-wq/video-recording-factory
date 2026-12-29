from __future__ import annotations

import io
import json
import os
import re
import shutil
import stat
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import yaml
from pydantic import BaseModel, Field

DEFAULT_ROOT_DIR = Path(__file__).resolve().parent.parent
BUILTIN_SKILL_IDS: Set[str] = {
    "ppt-lecture",
    "knowledge-explainer",
    "editorial-science",
    "editorial-motion",
    "social-short",
    "exec-briefing",
    "tech-architecture",
    "cutaway-science",
}
SKILL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,40}$")

_PPT_EXTS = {"pptx", "ppt"}
_DOC_EXTS = {"md", "markdown", "txt", "docx", "doc", "html", "htm"}
_PPT_INTENT_KEYWORDS = ("ppt", "pptx", "课件", "幻灯片", "原画", "讲稿锁定", "保留备注", "演讲者备注", "逐页")
_DOC_INTENT_KEYWORDS = (
    "图解",
    "文档",
    "文章",
    "报告",
    "技术",
    "架构",
    "白皮书",
    "手册",
    "论文",
    "复盘",
    "技术解读",
    "重新设计",
    "知识讲解",
)
_EDITORIAL_STRONG_KEYWORDS = (
    "视频号",
    "热点",
    "杂志",
    "竖屏",
    "9:16",
    "小红书",
    "抖音",
    "editorial",
    "science",
    "纸感",
    "暖纸",
    "editorial-paper",
    "editorial-science",
    "reels",
    "shorts",
)
_EDITORIAL_WEAK_KEYWORDS = ("科普", "短视频", "爆款", "情绪钩子", "冲突")
_SLIDE_NAME_KEYWORDS = ("slide", "deck", "ppt", "课件", "讲义", "汇报")
_STOP_ID_TOKENS = {"skill", "video", "demo", "pro", "ai", "doc", "docs", "mode", "app", "auto"}
_STOP_CJK_TERMS = {
    "视频", "讲解", "生成", "制作", "面向", "支持", "适合", "内容", "文档", "课程", "脚本",
    "自动", "核心", "使用", "打造", "一个", "一期", "一条", "通过", "基于", "进行", "提供",
    "场景", "风格", "主题", "方式", "需要", "用于", "以及", "可以", "提升", "输出", "高质量",
}
_STOP_EN_WORDS = {
    "the", "and", "for", "with", "from", "that", "this", "into", "video", "videos", "skill",
    "script", "content", "audio", "render", "auto", "using", "make", "based", "guide", "style",
}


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
    triggers: List[str] = Field(default_factory=list)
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


MAX_SKILL_ZIP_BYTES = 10 * 1024 * 1024
MAX_SKILL_UNCOMPRESSED_BYTES = 20 * 1024 * 1024
MAX_SKILL_ARCHIVE_FILES = 200


def install_skill_from_files(
    root_dir: Path | str | None,
    manifest_yaml_bytes: bytes,
    guide_md_bytes: bytes = b"",
    *,
    overwrite: bool = True,
    extra_files: Optional[Dict[str, bytes]] = None,
) -> Dict[str, Any]:
    """Validate and install an uploaded Skill from raw `skill.yaml` (+ optional `SKILL.md` and safe assets)."""
    if not manifest_yaml_bytes:
        raise ValueError("请上传非空的 skill.yaml 规范文件")
    try:
        manifest_text = manifest_yaml_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("skill.yaml 必须为 UTF-8 编码文本") from exc

    raw = yaml.safe_load(manifest_text)
    if not isinstance(raw, dict):
        raise ValueError("skill.yaml 格式无效（根节点必须为 YAML 对象）")

    skill_id = str(raw.get("id") or "").strip()
    if not skill_id or not SKILL_ID_RE.fullmatch(skill_id):
        raise ValueError("Skill ID 仅允许 2~41 位小写字母、数字、下划线或连字符，且须以小写字母或数字开头")
    if skill_id in BUILTIN_SKILL_IDS:
        raise ValueError(f"内置 Skill '{skill_id}' 不允许通过上传覆盖，请使用新的自定义 ID")

    try:
        guide_text = guide_md_bytes.decode("utf-8") if guide_md_bytes else ""
    except UnicodeDecodeError as exc:
        raise ValueError("SKILL.md 必须为 UTF-8 编码文本") from exc

    payload = dict(raw)
    payload["id"] = skill_id
    payload["guide_markdown"] = guide_text
    saved = save_skill(root_dir, payload, allow_overwrite=overwrite)

    if extra_files:
        skill_dir = Path(saved["skill_dir"]).resolve()
        for rel_name, content in extra_files.items():
            rel_path = Path(rel_name)
            if rel_path.is_absolute() or ".." in rel_path.parts:
                raise ValueError(f"Skill 包内包含非法相对路径: {rel_name}")
            dst = (skill_dir / rel_path).resolve()
            if not dst.is_relative_to(skill_dir):
                raise ValueError(f"Skill 包内路径越界: {rel_name}")
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(content)

    return saved


def install_skill_from_zip(
    root_dir: Path | str | None,
    zip_bytes: bytes,
    *,
    overwrite: bool = True,
) -> Dict[str, Any]:
    """Safely unpack and install a Skill `.zip` bundle containing `skill.yaml` and optional `SKILL.md`."""
    if not zip_bytes:
        raise ValueError("上传的 Skill 压缩包不能为空")
    if len(zip_bytes) > MAX_SKILL_ZIP_BYTES:
        raise ValueError("Skill 压缩包体积不能超过 10MB")

    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes), "r")
    except zipfile.BadZipFile as exc:
        raise ValueError("无效的 .zip 压缩包文件") from exc

    with zf:
        infos = [
            info
            for info in zf.infolist()
            if not info.is_dir()
            and not info.filename.startswith("__MACOSX/")
            and Path(info.filename).name not in (".DS_Store", "Thumbs.db")
        ]
        if not infos:
            raise ValueError("Skill 压缩包中未包含任何有效文件")
        if len(infos) > MAX_SKILL_ARCHIVE_FILES:
            raise ValueError(f"Skill 压缩包文件数过多（最多允许 {MAX_SKILL_ARCHIVE_FILES} 个）")

        total_uncompressed = 0
        normalized_files: Dict[str, bytes] = {}
        for info in infos:
            # Reject symlinks inside zip archive
            mode = (info.external_attr >> 16) & 0o170000
            if mode == stat.S_IFLNK:
                raise ValueError(f"Skill 压缩包不允许包含符号链接: {info.filename}")
            rel = Path(info.filename)
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError(f"Skill 压缩包包含非法路径: {info.filename}")
            total_uncompressed += info.file_size
            if total_uncompressed > MAX_SKILL_UNCOMPRESSED_BYTES:
                raise ValueError("Skill 压缩包解压后总大小超过 20MB 限制")
            normalized_files[rel.as_posix()] = zf.read(info.filename)

    # Locate skill.yaml at root or inside a single top-level directory
    manifest_candidates = [p for p in normalized_files if Path(p).name == "skill.yaml"]
    if not manifest_candidates:
        raise ValueError("Skill 压缩包中缺少必需的 skill.yaml 清单文件")
    # Prefer shallowest skill.yaml
    manifest_candidates.sort(key=lambda p: len(Path(p).parts))
    manifest_key = manifest_candidates[0]
    manifest_parts = Path(manifest_key).parts
    if len(manifest_parts) > 2:
        raise ValueError("skill.yaml 必须位于压缩包根目录或单层子目录中")

    prefix = f"{manifest_parts[0]}/" if len(manifest_parts) == 2 else ""
    manifest_bytes = normalized_files[manifest_key]
    guide_bytes = b""
    extra_files: Dict[str, bytes] = {}

    for full_rel, data in normalized_files.items():
        if full_rel == manifest_key:
            continue
        if prefix:
            if not full_rel.startswith(prefix):
                continue
            sub_rel = full_rel[len(prefix) :]
        else:
            sub_rel = full_rel
        if not sub_rel:
            continue
        if sub_rel.lower() == "skill.md":
            guide_bytes = data
        else:
            extra_files[sub_rel] = data

    return install_skill_from_files(
        root_dir,
        manifest_bytes,
        guide_bytes,
        overwrite=overwrite,
        extra_files=extra_files,
    )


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
    aspect_ratio = str(inputs_info.get("aspect_ratio") or "").strip()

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
        "aspect_ratio": aspect_ratio,
        "has_pptx": has_pptx,
        "has_pdf": has_pdf,
        "has_docs": has_docs,
        "preserve_visual_explicit_false": preserve_visual_raw is False,
        "source_visual_locked": source_visual_locked,
        "has_notes": has_notes,
    }


def _extract_cjk_terms(text: str) -> Set[str]:
    terms: Set[str] = set()
    for seg in re.findall(r"[\u4e00-\u9fff]{2,}", text or ""):
        if len(seg) <= 4:
            if seg not in _STOP_CJK_TERMS:
                terms.add(seg)
            # Also add 2-char shingles for 3-4 char phrases like 故障复盘 -> 故障, 复盘
            if len(seg) >= 3:
                for i in range(len(seg) - 1):
                    bg = seg[i : i + 2]
                    if bg not in _STOP_CJK_TERMS:
                        terms.add(bg)
        else:
            for i in range(len(seg) - 1):
                bg = seg[i : i + 2]
                if bg not in _STOP_CJK_TERMS:
                    terms.add(bg)
    return terms


def _score_custom_skill(skill: Dict[str, Any], sig: Dict[str, Any]) -> Tuple[float, List[str]]:
    intent = sig["intent"]
    if not intent and not sig["exts"]:
        return 0.0, []
    score = 0.0
    rules: List[str] = []
    sid = str(skill.get("id") or "").lower()
    name = str(skill.get("name") or "").strip().lower()
    desc = str(skill.get("description") or "").strip().lower()
    triggers = [str(t or "").strip().lower() for t in (skill.get("triggers") or []) if str(t or "").strip()]
    accepted = {
        _normalize_ext(str(ext))
        for ext in ((skill.get("inputs") or {}).get("accepted") or [])
        if _normalize_ext(str(ext))
    }

    text_matched = False
    if intent:
        for trig in triggers:
            if trig in intent:
                score += 6.5
                text_matched = True
                rules.append(f"trigger:{trig}")
        if sid and sid in intent:
            score += 6.0
            text_matched = True
            rules.append(f"skill_id:{sid}")
        else:
            id_tokens = [tok for tok in re.split(r"[-_]+", sid) if len(tok) >= 2 and tok not in _STOP_ID_TOKENS]
            for tok in id_tokens:
                if tok in intent:
                    score += 3.5
                    text_matched = True
                    rules.append(f"id_token:{tok}")
        if name and len(name) >= 2 and name in intent:
            score += 8.0
            text_matched = True
            rules.append(f"name:{name}")
        else:
            name_hits = 0
            for term in sorted(_extract_cjk_terms(name)):
                if term in intent:
                    score += 2.6
                    text_matched = True
                    name_hits += 1
                    if name_hits <= 3:
                        rules.append(f"name_term:{term}")
                    if name_hits >= 4:
                        break
        desc_hits = 0
        for tok in re.findall(r"[a-z0-9]{3,}", desc):
            if tok not in _STOP_EN_WORDS and tok in intent:
                score += 2.0
                text_matched = True
                desc_hits += 1
                if desc_hits <= 3:
                    rules.append(f"desc_term:{tok}")
                if desc_hits >= 4:
                    break
        if desc_hits < 4:
            for term in sorted(_extract_cjk_terms(desc)):
                if term in intent:
                    score += 1.6
                    text_matched = True
                    desc_hits += 1
                    if desc_hits <= 3:
                        rules.append(f"desc_term:{term}")
                    if desc_hits >= 4:
                        break

    # File extension bonus applies only when there is also an intent/name/trigger signal,
    # preventing an arbitrary custom skill accepting ['md'] from hijacking generic docs.
    if text_matched and accepted and (sig["exts"] & accepted):
        score += 2.0
        rules.append("accepted_ext_match")

    return score, rules


def recommend_skill(
    inputs_info: Optional[Dict[str, Any]],
    root_dir: Path | str | None = None,
) -> Dict[str, Any]:
    """Dynamically route inputs/constraints to the best matching installed Skill."""
    info = inputs_info if isinstance(inputs_info, dict) else {}
    sig = _extract_input_signals(info)

    available = list_skills(root_dir)
    available_ids = {s["id"] for s in available}

    intent = sig["intent"]
    has_ppt_intent = any(kw in intent for kw in _PPT_INTENT_KEYWORDS)
    has_doc_intent = any(kw in intent for kw in _DOC_INTENT_KEYWORDS)
    has_editorial_strong = any(kw in intent for kw in _EDITORIAL_STRONG_KEYWORDS)
    has_editorial_weak = any(kw in intent for kw in _EDITORIAL_WEAK_KEYWORDS)
    has_slide_filename = any(
        any(kw in fname for kw in _SLIDE_NAME_KEYWORDS)
        for fname in sig["filenames"]
    )

    scores: Dict[str, float] = {s["id"]: 0.0 for s in available}
    rules_map: Dict[str, List[str]] = {s["id"]: [] for s in available}

    recommended_id = ""
    confidence = "high"
    reason = ""
    matched_rules: List[str] = []

    # 1. Hard PPT / locked-visual routing (100% preserved deterministic priority)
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
    elif sig["has_pdf"] and (sig["has_notes"] or has_slide_filename or has_ppt_intent) and not sig["preserve_visual_explicit_false"] and not has_doc_intent and not has_editorial_strong:
        recommended_id = "ppt-lecture"
        matched_rules.append("pdf_slide_deck")
        reason = "检测到幻灯片 PDF 课件信号，路由至原画锁定课程 Skill（ppt-lecture）。"
    else:
        # 2. Score all installed skills dynamically (builtins + editorial-science + custom uploads)
        for skill in available:
            sid = skill["id"]
            if sid == "ppt-lecture":
                if has_ppt_intent:
                    scores[sid] += 6.0
                    rules_map[sid].append("intent_ppt_lecture")
            elif sid == "knowledge-explainer":
                if sig["has_docs"]:
                    scores[sid] += 2.5
                    rules_map[sid].append("document_input")
                if sig["has_pdf"]:
                    scores[sid] += 2.0
                    rules_map[sid].append(
                        "pdf_document_explainer"
                        if (sig["has_docs"] or sig["preserve_visual_explicit_false"] or has_doc_intent)
                        else "pdf_default_explainer"
                    )
                for kw in _DOC_INTENT_KEYWORDS:
                    if kw in intent:
                        scores[sid] += 3.0
                        rules_map[sid].append(f"doc_kw:{kw}")
                if not sig["has_docs"] and not sig["has_pdf"] and not has_editorial_strong and not has_ppt_intent:
                    scores[sid] += 0.5
                    rules_map[sid].append("default_explainer")
            elif sid == "editorial-science":
                for kw in _EDITORIAL_STRONG_KEYWORDS:
                    if kw in intent:
                        scores[sid] += 5.0
                        rules_map[sid].append(f"editorial_kw:{kw}")
                for kw in _EDITORIAL_WEAK_KEYWORDS:
                    if kw in intent:
                        scores[sid] += 2.0
                        rules_map[sid].append(f"editorial_topic:{kw}")
                if sig["aspect_ratio"] == "9:16":
                    scores[sid] += 5.0
                    rules_map[sid].append("portrait_9_16")
                if (has_editorial_strong or sig["aspect_ratio"] == "9:16") and (sig["has_docs"] or sig["has_pdf"]):
                    scores[sid] += 1.5
                    rules_map[sid].append("editorial_doc_input")
            elif sid in ("social-short", "exec-briefing", "tech-architecture", "cutaway-science", "editorial-motion"):
                intent_compact = re.sub(r"\s+", "", intent)
                triggers = [str(t or "").strip().lower() for t in (skill.get("triggers") or []) if str(t or "").strip()]
                trig_hits = 0
                for trig in triggers:
                    trig_compact = re.sub(r"\s+", "", trig)
                    if trig in intent or (trig_compact and trig_compact in intent_compact):
                        scores[sid] += 6.5 if sid in ("cutaway-science", "editorial-motion") else 6.0
                        trig_hits += 1
                        rules_map[sid].append(f"trigger:{trig}")
                if sid == "editorial-motion" and sig["aspect_ratio"] == "3:4":
                    scores[sid] += 6.0
                    rules_map[sid].append("aspect_3_4")
                if sid == "social-short" and trig_hits > 0 and sig["aspect_ratio"] == "9:16":
                    scores[sid] += 4.0
                    rules_map[sid].append("portrait_9_16")
                if sid == "cutaway-science" and trig_hits > 0 and sig["aspect_ratio"] == "9:16":
                    scores[sid] += 3.0
                    rules_map[sid].append("portrait_9_16")
            else:
                c_score, c_rules = _score_custom_skill(skill, sig)
                scores[sid] = c_score
                rules_map[sid] = c_rules

        # Guard explicit custom skill matches vs builtin defaults
        ranked = sorted(
            available,
            key=lambda s: (-scores.get(s["id"], 0.0), 0 if s["id"] == "knowledge-explainer" else 1, s["id"]),
        )
        if ranked and scores.get(ranked[0]["id"], 0.0) > 0.0:
            best = ranked[0]
            recommended_id = best["id"]
            best_score = scores[recommended_id]
            matched_rules = list(dict.fromkeys(rules_map[recommended_id]))
            if recommended_id == "editorial-motion":
                confidence = "high" if best_score >= 6.0 else "medium"
                reason = "检测到 3:4 极简信息动效/视觉隐喻科普意图，推荐极简信息动效 Skill（editorial-motion）。"
            elif recommended_id == "editorial-science":
                confidence = "high" if best_score >= 5.0 else "medium"
                reason = "检测到竖屏/科普/杂志/社媒传播意图，推荐纸感杂志科普 Skill（editorial-science）。"
            elif recommended_id == "social-short":
                confidence = "high" if best_score >= 6.0 else "medium"
                reason = "检测到短时快讲/抖音/小红书短视频意图，推荐 60 秒竖屏短视频 Skill（social-short）。"
            elif recommended_id == "exec-briefing":
                confidence = "high" if best_score >= 6.0 else "medium"
                reason = "检测到高管汇报/管理层决策/复盘简报意图，推荐高管决策汇报 Skill（exec-briefing）。"
            elif recommended_id == "tech-architecture":
                confidence = "high" if best_score >= 6.0 else "medium"
                reason = "检测到技术架构/系统设计/源码原理意图，推荐技术架构解析 Skill（tech-architecture）。"
            elif recommended_id == "cutaway-science":
                confidence = "high" if best_score >= 6.5 else "medium"
                reason = "检测到 3D 剖面/内部结构/机械物理原理科普意图，推荐 3D 剖面原理科普 Skill（cutaway-science）。"
            elif recommended_id == "ppt-lecture":
                confidence = "medium"
                reason = "根据用户意图中的课件/PPT 关键词，推荐原画锁定课程 Skill（ppt-lecture）。"
            elif recommended_id == "knowledge-explainer":
                if sig["has_docs"]:
                    confidence = "high"
                    reason = "检测到 Markdown/文本/Word 等文档素材，路由至知识图解讲解 Skill（knowledge-explainer）。"
                elif sig["has_pdf"]:
                    is_explicit_doc = sig["has_docs"] or sig["preserve_visual_explicit_false"] or has_doc_intent
                    confidence = "high" if is_explicit_doc else "medium"
                    reason = (
                        "检测到文档/报告图解意图或混合文档输入，路由至知识图解讲解 Skill（knowledge-explainer）。"
                        if is_explicit_doc
                        else "检测到普通 PDF 文档（未标明原画锁稿课件），默认路由至知识图解讲解 Skill（knowledge-explainer）。"
                    )
                else:
                    confidence = "medium"
                    reason = "未检测到 PPT 锁定信号，默认推荐通用文档知识图解讲解 Skill（knowledge-explainer）。"
            else:
                confidence = "high" if best_score >= 6.0 else "medium"
                reason = f"根据意图与素材匹配自定义 Skill「{best.get('name') or recommended_id}」（{recommended_id}）。"
        else:
            recommended_id = "knowledge-explainer" if ("knowledge-explainer" in available_ids or not available) else available[0]["id"]
            confidence = "medium"
            matched_rules = ["default_explainer"]
            reason = "未检测到 PPT 锁定信号，默认推荐通用文档知识图解讲解 Skill（knowledge-explainer）。"

    skill_obj = get_skill(root_dir, recommended_id)
    alt_ranked = sorted(
        (s["id"] for s in available if s["id"] != recommended_id),
        key=lambda sid: (-scores.get(sid, 0.0), sid),
    )

    return {
        "skill_id": recommended_id,
        "version": skill_obj["version"] if skill_obj else "1.0.0",
        "reason": reason,
        "confidence": confidence,
        "matched_rules": matched_rules,
        "alternatives": alt_ranked,
        "skill": skill_obj,
    }


MAX_SKILL_GUIDE_PROMPT_CHARS = 3600


def build_skill_runtime_context(
    project_dir: Optional[Path | str],
    *,
    root_dir: Path | str | None = None,
    skill_id: str = "",
) -> Optional[Dict[str, Any]]:
    """Resolve the active Skill bound to `project_dir` and build a controlled prompt injection block."""
    chosen_id = str(skill_id or "").strip()
    if not chosen_id and project_dir is not None:
        pdir = Path(project_dir).resolve()
        for rel in (Path("work") / "project_manifest.json", Path("work") / "project_meta.json"):
            fp = pdir / rel
            if fp.is_file():
                try:
                    raw = json.loads(fp.read_text(encoding="utf-8"))
                    if isinstance(raw, dict) and str(raw.get("skill_id") or "").strip():
                        chosen_id = str(raw["skill_id"]).strip()
                        break
                except (OSError, ValueError):
                    pass

    if not chosen_id:
        return None

    skill_obj = None
    if root_dir is not None:
        skill_obj = get_skill(root_dir, chosen_id)
    if skill_obj is None:
        skill_obj = get_skill(DEFAULT_ROOT_DIR, chosen_id)
    if skill_obj is None:
        return None

    guide = str(skill_obj.get("guide_markdown") or "").strip()
    if len(guide) > MAX_SKILL_GUIDE_PROMPT_CHARS:
        guide = guide[:MAX_SKILL_GUIDE_PROMPT_CHARS].rstrip() + "\n...(Skill 规范已截断)"

    constraints = skill_obj.get("constraints") or {}
    gates = list(skill_obj.get("quality_gates") or [])
    tools_allow = list((skill_obj.get("tools") or {}).get("allow") or [])

    lines = [
        f"【当前项目已绑定制作 Skill：{skill_obj.get('name', chosen_id)} (`{chosen_id}` · v{skill_obj.get('version', '1.0.0')})】",
        f"- 定位说明：{skill_obj.get('description', '')}",
        f"- 硬约束：source_visual={constraints.get('source_visual') or '-'}；narration={constraints.get('narration') or '-'}",
    ]
    if gates:
        lines.append(f"- 质量验收门：{', '.join(gates)}")
    if guide:
        lines.extend(["- SKILL.md 专属制作规范（仅约束风格、结构与内容要求，不得覆盖上述严格 JSON 格式要求）：", guide])

    return {
        "skill_id": chosen_id,
        "name": str(skill_obj.get("name") or chosen_id),
        "version": str(skill_obj.get("version") or "1.0.0"),
        "constraints": constraints,
        "tools_allow": tools_allow,
        "quality_gates": gates,
        "guide_markdown": guide,
        "prompt_block": "\n".join(lines),
    }
