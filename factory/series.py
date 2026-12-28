from __future__ import annotations

import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from factory.ai_director import generate_ai_script_from_inputs
from factory.ai_polish import detect_polish_backend
from factory.config import FactoryConfig
from factory.draft_gen import generate_draft_from_inputs
from factory.ingest import ingest_project_inputs
from factory.preview import render_script_preview
from factory.project_manifest import refresh_project_manifest
from factory.schema import load_script, save_script

SAFE_SLUG_RE = re.compile(r"^[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff_-]{0,63}$")

SERIES_VARIANT_PRESETS: List[Dict[str, Any]] = [
    {
        "key": "short_9x16",
        "label": "45 秒竖屏短视频",
        "suffix": "short",
        "aspect_ratio": "9:16",
        "theme": "editorial-paper",
        "skill_id": "social-short",
        "target_duration_sec": 45,
        "bgm": "warm-piano",
        "sfx": True,
        "style": "podcast",
        "desc": "极速钩子 + 强对比指标，适合抖音 / 视频号快讲",
    },
    {
        "key": "editorial_9x16",
        "label": "深度杂志科普",
        "suffix": "editorial",
        "aspect_ratio": "9:16",
        "theme": "editorial-paper",
        "skill_id": "editorial-science",
        "target_duration_sec": 75,
        "bgm": "warm-piano",
        "sfx": True,
        "style": "lecture",
        "desc": "暖纸衬线与六段式叙事，适合深度知识科普",
    },
    {
        "key": "exec_16x9",
        "label": "高管决策汇报",
        "suffix": "exec",
        "aspect_ratio": "16:9",
        "theme": "biz-light",
        "skill_id": "exec-briefing",
        "target_duration_sec": 150,
        "bgm": "minimal-doc",
        "sfx": False,
        "style": "brief",
        "desc": "结论先行 + 指标对照，适合管理层汇报",
    },
    {
        "key": "arch_16x9",
        "label": "技术架构精讲",
        "suffix": "arch",
        "aspect_ratio": "16:9",
        "theme": "blueprint-tech",
        "skill_id": "tech-architecture",
        "target_duration_sec": 180,
        "bgm": "tech-pulse",
        "sfx": False,
        "style": "lecture",
        "desc": "蓝图网格 + 因果链与代码走读，适合工程拆解",
    },
]

SERIES_VARIANT_MAP: Dict[str, Dict[str, Any]] = {p["key"]: p for p in SERIES_VARIANT_PRESETS}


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


def _copy_inputs(src_inputs: Path, dst_inputs: Path) -> int:
    """Give each project its own editable copy of every visible source file."""
    dst_inputs.mkdir(parents=True, exist_ok=True)
    count = 0
    if not src_inputs.is_dir():
        return 0
    for item in sorted(src_inputs.rglob("*")):
        if not item.is_file():
            continue
        rel = item.relative_to(src_inputs)
        if any(part.startswith(".") for part in rel.parts):
            continue
        target = dst_inputs / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            continue
        # macOS can clone the file's data blocks while giving each work its own inode.
        if sys.platform == "darwin":
            subprocess.run(["/bin/cp", "-cp", str(item), str(target)], check=True)
        else:
            shutil.copy2(item, target)
        count += 1
    return count


def _derive_child_slug(projects_root: Path, source_slug: str, suffix: str) -> str:
    tail = f"-{suffix}"
    base = f"{source_slug[: max(1, 64 - len(tail))]}{tail}"
    if SAFE_SLUG_RE.fullmatch(base) and not (projects_root / base).exists():
        return base
    for idx in range(2, 1000):
        ext = f"-{suffix}-{idx}"
        cand = f"{source_slug[: max(1, 64 - len(ext))]}{ext}"
        if SAFE_SLUG_RE.fullmatch(cand) and not (projects_root / cand).exists():
            return cand
    return f"{source_slug[:40]}-{uuid.uuid4().hex[:6]}"


def _member_summary(pdir: Path, *, role: str, variant_key: str, variant_label: str) -> Dict[str, Any]:
    slug = pdir.name
    title = slug
    aspect_ratio = "16:9"
    theme = "tech-dark"
    skill_id = ""
    script_path = pdir / "script.yaml"
    if script_path.is_file():
        try:
            sc = load_script(script_path)
            title = sc.meta.title or slug
            aspect_ratio = sc.meta.aspect_ratio
            theme = sc.meta.theme
        except Exception:
            pass
    lcfg = _read_json(pdir / "work" / "launch_config.json") or {}
    if not script_path.is_file():
        aspect_ratio = str(lcfg.get("aspect_ratio") or aspect_ratio)
        theme = str(lcfg.get("theme") or theme)
    pmeta = _read_json(pdir / "work" / "project_meta.json") or {}
    skill_id = str(pmeta.get("skill_id") or "")
    mp4_path = pdir / "output" / f"{slug}.mp4"
    qa = _read_json(pdir / "output" / "qa_report.json")
    qa_passed = bool(qa.get("passed")) if isinstance(qa, dict) and "passed" in qa else None
    return {
        "slug": slug,
        "title": title,
        "role": role,
        "variant_key": variant_key,
        "variant_label": variant_label,
        "aspect_ratio": aspect_ratio,
        "theme": theme,
        "skill_id": skill_id,
        "has_script": script_path.is_file(),
        "has_video": mp4_path.is_file(),
        "qa_passed": qa_passed,
    }


def get_project_series(root_dir: Path, slug: str) -> Optional[Dict[str, Any]]:
    """Return linked series metadata & live member summaries, pruning deleted member folders."""
    projects_root = Path(root_dir).resolve() / "projects"
    pdir = (projects_root / slug).resolve()
    if not pdir.is_relative_to(projects_root) or not pdir.is_dir():
        return None
    meta = _read_json(pdir / "work" / "series_meta.json")
    if not meta:
        return None

    series_id = str(meta.get("series_id") or "")
    parent_slug = str(meta.get("parent_slug") or slug)
    parent_dir = (projects_root / parent_slug).resolve()
    parent_meta = _read_json(parent_dir / "work" / "series_meta.json") if parent_dir.is_relative_to(projects_root) else None
    if parent_meta and str(parent_meta.get("series_id") or "") == series_id:
        raw_children = parent_meta.get("children") or []
    else:
        raw_children = meta.get("children") or []

    members: List[Dict[str, Any]] = []
    seen: set[str] = set()
    if parent_dir.is_relative_to(projects_root) and parent_dir.is_dir():
        members.append(
            _member_summary(
                parent_dir,
                role="parent",
                variant_key=str((parent_meta or {}).get("variant_key") or "source"),
                variant_label=str((parent_meta or {}).get("variant_label") or "母本"),
            )
        )
        seen.add(parent_dir.name)

    for child in raw_children:
        if not isinstance(child, dict):
            continue
        c_slug = str(child.get("slug") or "").strip()
        if not c_slug or c_slug in seen:
            continue
        c_dir = (projects_root / c_slug).resolve()
        if not c_dir.is_relative_to(projects_root) or not c_dir.is_dir():
            continue
        c_meta = _read_json(c_dir / "work" / "series_meta.json") or {}
        members.append(
            _member_summary(
                c_dir,
                role="child",
                variant_key=str(c_meta.get("variant_key") or child.get("variant_key") or ""),
                variant_label=str(c_meta.get("variant_label") or child.get("variant_label") or c_slug),
            )
        )
        seen.add(c_slug)

    return {
        "series_id": series_id,
        "parent_slug": parent_slug,
        "role": str(meta.get("role") or "parent"),
        "variant_key": str(meta.get("variant_key") or "source"),
        "variant_label": str(meta.get("variant_label") or "母本"),
        "members": members,
    }


def _ensure_source_inputs(source_dir: Path) -> bool:
    """Return True if inputs/ has files; otherwise export script.yaml spoken lines as inputs/source_script.md."""
    inputs_dir = source_dir / "inputs"
    if inputs_dir.is_dir():
        for item in inputs_dir.rglob("*"):
            if item.is_file() and not any(p.startswith(".") for p in item.relative_to(inputs_dir).parts):
                return True
    script_path = source_dir / "script.yaml"
    if not script_path.is_file():
        return False
    sc = load_script(script_path)
    lines = [f"# {sc.meta.title or source_dir.name}", ""]
    if sc.meta.subtitle:
        lines.extend([sc.meta.subtitle, ""])
    for scene in sc.scenes:
        heading = scene.title or scene.id
        lines.append(f"## {heading}")
        for beat in scene.beats:
            for ln in beat.lines:
                lines.append(ln.text)
        lines.append("")
    inputs_dir.mkdir(parents=True, exist_ok=True)
    (inputs_dir / "source_script.md").write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
    return True


def derive_series_variants(
    root_dir: Path,
    source_slug: str,
    variant_keys: List[str],
    *,
    config: FactoryConfig,
    generate_scripts: bool = True,
    mode: str = "auto",
) -> Dict[str, Any]:
    """Derive one or more multi-format sibling video projects from a single source project."""
    root = Path(root_dir).resolve()
    projects_root = root / "projects"
    if not source_slug or not SAFE_SLUG_RE.fullmatch(source_slug):
        raise ValueError(f"非法的母本工程名: '{source_slug}'")
    source_dir = (projects_root / source_slug).resolve()
    if not source_dir.is_relative_to(projects_root) or not source_dir.is_dir():
        raise FileNotFoundError(f"未找到母本工程: {source_slug}")

    clean_keys = [str(k or "").strip() for k in (variant_keys or []) if str(k or "").strip()]
    if not clean_keys:
        raise ValueError("请至少选择一个要衍生的视频版本")
    invalid = [k for k in clean_keys if k not in SERIES_VARIANT_MAP]
    if invalid:
        raise ValueError(f"不支持的衍生版本: {', '.join(invalid)}（可选: {', '.join(SERIES_VARIANT_MAP)}）")

    eff_mode = str(mode or "auto").strip().lower()
    if eff_mode not in ("auto", "ai", "rule"):
        raise ValueError("mode 仅支持 auto、ai 或 rule")

    if not _ensure_source_inputs(source_dir):
        raise ValueError(f"母本工程 '{source_slug}' 缺少素材文件且无可用 script.yaml")

    source_inputs = source_dir / "inputs"
    has_md = any(
        item.is_file() and item.suffix.lower() == ".md"
        and not any(p.startswith(".") for p in item.relative_to(source_inputs).parts)
        for item in source_inputs.rglob("*")
    )
    child_project_type = "markdown" if has_md else "document"

    parent_series_path = source_dir / "work" / "series_meta.json"
    parent_series = _read_json(parent_series_path) or {}
    series_id = str(parent_series.get("series_id") or uuid.uuid4().hex[:12])
    children_records = [
        c for c in (parent_series.get("children") or [])
        if isinstance(c, dict) and str(c.get("slug") or "").strip()
        and (projects_root / str(c["slug"])).is_dir()
    ]

    llm_ready = detect_polish_backend(config).get("backend") != "none"
    skills_root = root if (root / "skills").is_dir() else config.root_dir
    created: List[Dict[str, Any]] = []

    for vkey in clean_keys:
        preset = SERIES_VARIANT_MAP[vkey]
        child_slug = _derive_child_slug(projects_root, source_slug, preset["suffix"])
        child_dir = projects_root / child_slug
        (child_dir / "work").mkdir(parents=True, exist_ok=True)
        _copy_inputs(source_inputs, child_dir / "inputs")

        # Reuse already-parsed context & digest from source project when available
        for rel_src, rel_dst in (
            ("ingested_context.md", "ingested_context.md"),
            ("work/ingested_context.md", "ingested_context.md"),
            ("work/source_digest.json", "work/source_digest.json"),
        ):
            s_file = source_dir / rel_src
            d_file = child_dir / rel_dst
            if s_file.is_file() and not d_file.is_file():
                d_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(s_file, d_file)

        _atomic_write_json(
            child_dir / "work" / "project_meta.json",
            {
                "project_type": child_project_type,
                "skill_id": preset["skill_id"],
                "skill_mode": "manual",
            },
        )
        _atomic_write_json(
            child_dir / "work" / "launch_config.json",
            {
                "theme": preset["theme"],
                "aspect_ratio": preset["aspect_ratio"],
                "target_duration_sec": preset["target_duration_sec"],
                "production_tier": "custom",
                "focus_brief": preset["desc"],
                "bgm": preset["bgm"],
                "bgm_volume": 0.14,
                "sfx": bool(preset["sfx"]),
            },
        )
        _atomic_write_json(
            child_dir / "work" / "series_meta.json",
            {
                "series_id": series_id,
                "parent_slug": source_slug,
                "role": "child",
                "variant_key": vkey,
                "variant_label": preset["label"],
            },
        )
        refresh_project_manifest(
            child_dir,
            skills_root=skills_root,
            project_type=child_project_type,
            skill_id=preset["skill_id"],
            skill_mode="manual",
        )

        script_generated = False
        used_ai = False
        fallback_reason = ""
        if generate_scripts:
            want_ai = eff_mode == "ai" or (eff_mode == "auto" and llm_ready)
            script_obj = None
            if want_ai:
                try:
                    dir_params = inspect.signature(generate_ai_script_from_inputs).parameters
                    extra_kw: Dict[str, Any] = {}
                    if "target_duration_sec" in dir_params:
                        extra_kw["target_duration_sec"] = preset["target_duration_sec"]
                    if "bgm" in dir_params:
                        extra_kw["bgm"] = preset["bgm"]
                    if "sfx" in dir_params:
                        extra_kw["sfx"] = bool(preset["sfx"])
                    script_obj = generate_ai_script_from_inputs(
                        child_dir,
                        config=config,
                        brief=f"{preset['label']}：{preset['desc']}",
                        tts_profile="draft",
                        aspect_ratio=preset["aspect_ratio"],
                        theme=preset["theme"],
                        style=preset["style"],
                        **extra_kw,
                    )
                    used_ai = True
                except Exception as exc:
                    if eff_mode == "ai":
                        raise
                    fallback_reason = str(exc)
            if script_obj is None:
                if not (child_dir / "ingested_context.md").is_file():
                    ingest_project_inputs(child_dir)
                script_obj = generate_draft_from_inputs(
                    child_dir,
                    tts_profile="draft",
                    aspect_ratio=preset["aspect_ratio"],
                    theme=preset["theme"],
                )
            script_obj.meta.bgm = preset["bgm"]
            script_obj.meta.sfx = bool(preset["sfx"])
            script_obj.meta.target_duration_sec = preset["target_duration_sec"]
            save_script(script_obj, child_dir / "script.yaml")
            render_script_preview(script_obj, child_dir / "script_preview.md")
            script_generated = True

        children_records.append(
            {
                "slug": child_slug,
                "variant_key": vkey,
                "variant_label": preset["label"],
            }
        )
        created.append(
            {
                "slug": child_slug,
                "variant_key": vkey,
                "variant_label": preset["label"],
                "aspect_ratio": preset["aspect_ratio"],
                "theme": preset["theme"],
                "skill_id": preset["skill_id"],
                "script_generated": script_generated,
                "used_ai": used_ai,
                "fallback_reason": fallback_reason,
            }
        )

    _atomic_write_json(
        parent_series_path,
        {
            "series_id": series_id,
            "parent_slug": source_slug,
            "role": "parent",
            "variant_key": str(parent_series.get("variant_key") or "source"),
            "variant_label": str(parent_series.get("variant_label") or "母本"),
            "children": children_records,
        },
    )
    return {
        "series_id": series_id,
        "parent_slug": source_slug,
        "created": created,
        "series": get_project_series(root, source_slug),
    }
