from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from factory.config import FactoryConfig
from factory.preview import render_script_preview
from factory.project_manifest import clear_narration_lock, record_skill_execution
from factory.schema import Scene, SpokenLine, VideoScript, load_script, save_script
from factory.skill_registry import build_skill_runtime_context

DEFAULT_LLM_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_LLM_MODEL = "qwen-plus"
DEFAULT_BL_MODEL = "qwen3.6-plus"
POLISH_BATCH_SIZE = 6

POLISH_STYLES: Dict[str, str] = {
    "lecture": "自然讲课风格：清晰有条理，像专业讲师对着屏幕娓娓道来，有自然的承上启下。",
    "brief": "紧凑汇报风格：节奏干练，重点突出，适合项目复盘、方案评审与管理层汇报。",
    "podcast": "轻松播客风格：亲切口语化，像面对面聊天分享干货，避免生硬书面语和念标题。",
}


def detect_polish_backend(config: FactoryConfig) -> Dict[str, str]:
    mode = (config.get("LLM_MODE", "auto") or "auto").strip().lower()
    api_key = config.get("LLM_API_KEY")
    has_bl = bool(shutil.which("bl"))
    base_url = config.get("LLM_BASE_URL", DEFAULT_LLM_BASE_URL).rstrip("/")

    if mode == "disabled":
        return {"backend": "none", "mode": "disabled", "model": "", "base_url": "", "has_bl": has_bl}
    if mode == "bl_cli":
        if has_bl:
            return {
                "backend": "bl_cli",
                "mode": "bl_cli",
                "model": config.get("LLM_MODEL", DEFAULT_BL_MODEL),
                "base_url": "",
                "has_bl": True,
            }
        return {"backend": "none", "mode": "bl_cli", "model": "", "base_url": "", "has_bl": False}
    if mode == "openai_compat":
        if api_key:
            return {
                "backend": "openai_compat",
                "mode": "openai_compat",
                "model": config.get("LLM_MODEL", DEFAULT_LLM_MODEL),
                "base_url": base_url,
                "has_bl": has_bl,
            }
        return {"backend": "none", "mode": "openai_compat", "model": "", "base_url": base_url, "has_bl": has_bl}

    # auto mode
    if api_key:
        return {
            "backend": "openai_compat",
            "mode": "auto",
            "model": config.get("LLM_MODEL", DEFAULT_LLM_MODEL),
            "base_url": base_url,
            "has_bl": has_bl,
        }
    if has_bl:
        return {
            "backend": "bl_cli",
            "mode": "auto",
            "model": config.get("LLM_MODEL", DEFAULT_BL_MODEL),
            "base_url": "",
            "has_bl": True,
        }
    return {"backend": "none", "mode": "auto", "model": "", "base_url": "", "has_bl": False}


def _extract_json_object(raw_text: str) -> dict:
    cleaned = (raw_text or "").strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise ValueError("AI 返回结果中未包含合法 JSON 对象")
    try:
        parsed = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"AI 返回的 JSON 解析失败: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("AI 返回的 JSON 根节点必须是对象")
    return parsed


def _build_polish_prompt(
    script_title: str,
    scenes: List[Scene],
    style: str,
    skill_context: Optional[Dict[str, Any]] = None,
) -> str:
    style_desc = POLISH_STYLES.get(style, POLISH_STYLES["lecture"])
    compact_scenes = []
    for sc in scenes:
        visual_hints: List[str] = []
        if sc.title:
            visual_hints.append(f"标题: {sc.title}")
        if sc.subtitle:
            visual_hints.append(f"副标题: {sc.subtitle}")
        if sc.items:
            visual_hints.append("要点: " + "；".join(f"{it.title}({it.detail})" if it.detail else it.title for it in sc.items))
        if sc.quote:
            visual_hints.append(f"金句: {sc.quote}")
        if sc.notes:
            visual_hints.append("代码注解: " + "；".join(sc.notes))
        compact_scenes.append(
            {
                "id": sc.id,
                "template": sc.template,
                "visual_context": " | ".join(visual_hints) or sc.slide_image or sc.template,
                "beats": [
                    {
                        "id": b.id,
                        "has_spotlight": b.spotlight is not None,
                        "lines": [ln.text for ln in b.lines],
                    }
                    for b in sc.beats
                ],
            }
        )

    skill_block = f"\n{skill_context['prompt_block']}\n" if skill_context and skill_context.get("prompt_block") else ""
    return (
        "你是中文视频讲解撰稿专家。请将下方视频分镜中的口播台词润色为更自然、顺口的中文口播稿。\n"
        f"视频主题：{script_title}\n"
        f"目标口吻：{style_desc}\n"
        f"{skill_block}"
        "严格要求：\n"
        "1. 保留原有事实与专业术语，不要胡编未出现的数据；\n"
        "2. 每条字幕短句控制在 10~24 个汉字以内，适合底部单行字幕和语音自然停顿；\n"
        "3. 必须严格保留所有 scene.id 和 beat.id，不能增删 scene 或 beat；\n"
        "4. 只输出严格 JSON，不要输出任何额外说明，格式为：\n"
        '{"scenes": [{"id": "s01", "beats": [{"id": "b01", "lines": ["第一句。", "第二句。"]}]}]}\n\n'
        "待润色数据：\n"
        + json.dumps({"scenes": compact_scenes}, ensure_ascii=False, indent=2)
    )


def _call_llm_text(prompt: str, config: FactoryConfig) -> str:
    info = detect_polish_backend(config)
    backend = info["backend"]
    if backend == "openai_compat":
        url = f"{info['base_url']}/chat/completions"
        headers = {
            "Authorization": f"Bearer {config.get('LLM_API_KEY')}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": info["model"],
            "messages": [
                {"role": "system", "content": "你只返回严格合法的 JSON，不输出多余解释。"},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.4,
        }
        resp = httpx.post(url, headers=headers, json=payload, timeout=90.0)
        if resp.status_code != 200:
            raise RuntimeError(f"AI 润色接口调用失败 (HTTP {resp.status_code}): {resp.text[:240]}")
        data = resp.json()
        choices = data.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            raise ValueError("AI 润色接口未返回 choices 内容")
        msg = choices[0].get("message") or {}
        content = msg.get("content", "")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("AI 润色接口返回内容为空")
        return content

    if backend == "bl_cli":
        cmd = [
            "bl",
            "text",
            "chat",
            "--message",
            prompt,
            "--non-interactive",
            "--output",
            "json",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "").strip()[:240]
            raise RuntimeError(f"百炼 CLI (`bl text chat`) 调用失败: {err}")
        raw = (res.stdout or "").strip()
        try:
            envelope = json.loads(raw)
        except json.JSONDecodeError:
            return raw
        if isinstance(envelope, dict):
            for key in ("content", "text", "reply", "message"):
                val = envelope.get(key)
                if isinstance(val, str) and val.strip():
                    return val
            output = envelope.get("output")
            if isinstance(output, dict) and isinstance(output.get("text"), str):
                return output["text"]
            choices = envelope.get("choices")
            if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                msg = choices[0].get("message")
                if isinstance(msg, dict) and isinstance(msg.get("content"), str):
                    return msg["content"]
        return raw

    raise RuntimeError(
        "未检测到可用的 AI 润色后端。请在「声音与设置」页面配置 `LLM_API_KEY`（兼容阿里云百炼 / OpenAI / DeepSeek），"
        "或在本机登录百炼 CLI (`bl auth login`)。"
    )


def _apply_polished_batch(target_scenes: List[Scene], parsed: dict) -> Dict[str, Dict[str, List[str]]]:
    returned_scenes = parsed.get("scenes")
    if not isinstance(returned_scenes, list):
        raise ValueError("AI 返回结果缺少 scenes 列表")

    by_scene: Dict[str, Dict[str, List[str]]] = {}
    for item in returned_scenes:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            raise ValueError("AI 返回的分镜项格式错误")
        beats = item.get("beats")
        if not isinstance(beats, list):
            raise ValueError(f"AI 返回的分镜 {item['id']} 缺少 beats 列表")
        beat_map: Dict[str, List[str]] = {}
        for beat in beats:
            if not isinstance(beat, dict) or not isinstance(beat.get("id"), str):
                raise ValueError(f"AI 返回的分镜 {item['id']} 中 beat 格式错误")
            raw_lines = beat.get("lines")
            if not isinstance(raw_lines, list) or not raw_lines:
                raise ValueError(f"AI 返回的 {item['id']}/{beat['id']} 台词列表为空")
            cleaned = [str(x).strip() for x in raw_lines if str(x).strip()]
            if not cleaned:
                raise ValueError(f"AI 返回的 {item['id']}/{beat['id']} 台词内容全为空")
            beat_map[beat["id"]] = cleaned
        by_scene[item["id"]] = beat_map

    for sc in target_scenes:
        if sc.id not in by_scene:
            raise ValueError(f"AI 返回结果遗漏了分镜 '{sc.id}'")
        for b in sc.beats:
            if b.id not in by_scene[sc.id]:
                raise ValueError(f"AI 返回结果遗漏了分镜 '{sc.id}' 的节拍 '{b.id}'")
    return by_scene


def _save_backup(script: VideoScript, project_dir: Optional[Path]) -> None:
    if project_dir is None:
        return
    backup_path = Path(project_dir) / "work" / "script_backup.yaml"
    save_script(script, backup_path)


def restore_polish_backup(project_dir: Path) -> VideoScript:
    project_dir = Path(project_dir).resolve()
    backup_path = project_dir / "work" / "script_backup.yaml"
    if not backup_path.is_file():
        raise FileNotFoundError("未找到润色前的脚本备份")
    restored = load_script(backup_path)
    save_script(restored, project_dir / "script.yaml")
    render_script_preview(restored, project_dir / "script_preview.md")
    backup_path.unlink(missing_ok=True)
    return restored


def _merge_polished_lines(script: VideoScript, replacements: Dict[str, Dict[str, List[str]]]) -> VideoScript:
    cloned = script.model_copy(deep=True)
    for sc in cloned.scenes:
        if sc.id not in replacements:
            continue
        for b in sc.beats:
            if b.id not in replacements[sc.id]:
                continue
            old_map = {ln.text: ln.tts_text for ln in b.lines}
            new_texts = replacements[sc.id][b.id]
            b.lines = [SpokenLine(text=t, tts_text=old_map.get(t, "")) for t in new_texts]
    return VideoScript.model_validate(cloned.model_dump())


def polish_scene(
    script: VideoScript,
    scene_id: str,
    *,
    style: str = "lecture",
    config: FactoryConfig,
    project_dir: Optional[Path] = None,
    skill_context: Optional[Dict[str, Any]] = None,
) -> VideoScript:
    target = next((s for s in script.scenes if s.id == scene_id), None)
    if target is None:
        raise ValueError(f"未找到分镜 ID: {scene_id}")
    eff_skill_ctx = (
        skill_context
        if skill_context is not None
        else (build_skill_runtime_context(project_dir, root_dir=config.root_dir) if project_dir is not None else None)
    )
    prompt = _build_polish_prompt(script.meta.title, [target], style, skill_context=eff_skill_ctx)
    raw_reply = _call_llm_text(prompt, config)
    parsed = _extract_json_object(raw_reply)
    replacements = _apply_polished_batch([target], parsed)
    updated = _merge_polished_lines(script, replacements)
    _save_backup(script, project_dir)
    if project_dir is not None:
        save_script(updated, Path(project_dir) / "script.yaml")
        render_script_preview(updated, Path(project_dir) / "script_preview.md")
        clear_narration_lock(project_dir)
        if eff_skill_ctx is not None:
            record_skill_execution(
                project_dir,
                action="polish_scene",
                skill_id=eff_skill_ctx["skill_id"],
                skill_version=eff_skill_ctx["version"],
                skills_root=config.root_dir,
                detail={"scene_id": scene_id, "style": style},
            )
    return updated


def polish_script(
    script: VideoScript,
    *,
    style: str = "lecture",
    config: FactoryConfig,
    project_dir: Optional[Path] = None,
    skill_context: Optional[Dict[str, Any]] = None,
) -> VideoScript:
    eff_skill_ctx = (
        skill_context
        if skill_context is not None
        else (build_skill_runtime_context(project_dir, root_dir=config.root_dir) if project_dir is not None else None)
    )
    all_replacements: Dict[str, Dict[str, List[str]]] = {}
    scenes = script.scenes
    for start in range(0, len(scenes), POLISH_BATCH_SIZE):
        batch = scenes[start : start + POLISH_BATCH_SIZE]
        prompt = _build_polish_prompt(script.meta.title, batch, style, skill_context=eff_skill_ctx)
        raw_reply = _call_llm_text(prompt, config)
        parsed = _extract_json_object(raw_reply)
        all_replacements.update(_apply_polished_batch(batch, parsed))
    updated = _merge_polished_lines(script, all_replacements)
    _save_backup(script, project_dir)
    if project_dir is not None:
        save_script(updated, Path(project_dir) / "script.yaml")
        render_script_preview(updated, Path(project_dir) / "script_preview.md")
        clear_narration_lock(project_dir)
        if eff_skill_ctx is not None:
            record_skill_execution(
                project_dir,
                action="polish_script",
                skill_id=eff_skill_ctx["skill_id"],
                skill_version=eff_skill_ctx["version"],
                skills_root=config.root_dir,
                detail={"scene_count": len(scenes), "style": style},
            )
    return updated
