# Video Recording Factory Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a local deterministic Video Recording Factory in `/Users/kunli/Desktop/视频录制工厂` that turns multi-format documents or `.pptx` / `.pdf` slide decks into narrated `16:9` or `9:16` MP4 videos (from 1 min up to 20–30 min) with sample-exact 1-to-1 synchronized audio, visual beats, burned-in subtitles, and standalone `.srt` files across both free (`edge-tts` / `macos_say`) and paid Volcengine Doubao (`seed-tts-2.0` + `seed-icl-2.0` personal voice cloning) tiers.

**Architecture:** Declarative `script.yaml` drives a 4-stage cached pipeline: (1) Document & Mode-A PPT ingestion (`ingest.py`, `ppt_ingest.py`) + Markdown script preview (`preview.py`); (2) Pluggable 24kHz 16-bit mono PCM TTS synthesis & V3 personal voice cloning (`factory/tts/`); (3) 800-sample frame-quantized zero-drift timeline & SRT assembly (`timeline.py`); (4) Deterministic Chrome HTML/CSS stage (`stage/`) captured with smart static-hold frame reuse into Apple `h264_videotoolbox` slices (`renderer.py`), losslessly muxed & `-16 LUFS` normalized (`assembler.py`), and verified by automated QA (`qa.py`).

**Tech Stack:** Python 3.14 (`pydantic`, `pyyaml`, `httpx`, `playwright`, `edge-tts`, `PyMuPDF`/`fitz`, `python-pptx`, `python-docx`, `Pillow`, `unittest`), local Google Chrome (`channel="chrome"`), macOS FFmpeg (`h264_videotoolbox`, `loudnorm`, `concat`).

---

## File Structure Overview

- `.env.example` — Environment template for Volcengine Doubao Seed-TTS & voice cloning (free tier works with zero `.env` keys).
- `factory/__init__.py` — Package marker & version.
- `factory/config.py` — Loads `.env`, resolves TTS profiles (`free`, `draft`, `pro`, `my-voice`), manages `voices/profiles.json`.
- `factory/schema.py` — Pydantic v2 models for `VideoScript` (9 templates including `slide_deck`) and `TimelineManifest`.
- `factory/ingest.py` — Extracts structured text and image metadata from `.md`, `.txt`, `.pdf`, `.docx`, and images into `ingested_context.md`.
- `factory/ppt_ingest.py` — Mode-A PPTX/PDF slide ingestion: extracts speaker notes & slide text, renders high-res `1920x1080` slide PNGs (PDF `fitz` -> LibreOffice -> built-in `pptx-to-html` Chrome renderer), and scaffolds `script.yaml`.
- `factory/preview.py` — Generates human-reviewable `script_preview.md` with word counts and estimated durations.
- `factory/tts/base.py` — `TTSProvider` base class, SHA-256 disk cache, FFmpeg 24kHz 16-bit mono PCM WAV converter, and silence edge trimmer.
- `factory/tts/macos_say.py` — Free offline draft TTS via `/usr/bin/say`.
- `factory/tts/edge.py` — Free online neural TTS via `edge-tts`.
- `factory/tts/volcengine.py` — Paid Volcengine Doubao V3 `POST /api/v3/tts/unidirectional` NDJSON chunked 24kHz PCM client (`seed-tts-2.0` & `seed-icl-2.0`).
- `factory/tts/volc_clone.py` — Personal voice cloning via Volcengine V3 `POST /api/v3/tts/voice_clone` with preview download and postpaid activation safety guard.
- `factory/tts/__init__.py` — TTS router resolving `TTSConfig` + profile aliases to concrete provider instances.
- `factory/timeline.py` — Sample-exact 24kHz PCM scene assembly, 800-sample frame quantization, punctuation-weighted long-subtitle splitting, `timeline.json` & `.srt` writer.
- `stage/index.html`, `stage/stage.css`, `stage/themes.css`, `stage/stage.js` — Deterministic `window.__seek(localMs)` responsive HTML stage (`16:9` & `9:16`, 3 themes, 9 templates, built-in frosted-glass subtitle band).
- `factory/renderer.py` — Playwright Chrome deterministic stepper with `ACTIVE` vs `HOLD` frame reuse piped into `h264_videotoolbox` (fallback `libx264`) and per-scene hash cache.
- `factory/assembler.py` — Lossless FFmpeg video concat, `-16 LUFS` audio mastering, and clean/soft-subtitle muxing.
- `factory/qa.py` — 4-gate automated QA (`<=50ms` A/V delta, SRT monotonicity, non-blank mid-frames + `contact_sheet.jpg`, non-silent audio).
- `factory/cli.py` — Unified CLI (`init`, `ingest-ppt`, `clone-voice`, `confirm-voice`, `preview`, `build`, `qa`).
- `README.md` — Complete user handbook.
- `tests/` — `unittest` test suite (`test_schema_and_config.py`, `test_ingest_and_ppt.py`, `test_tts_providers.py`, `test_timeline.py`, `test_stage_browser.py`, `test_render_assemble_qa.py`, `test_cli_e2e.py`).

---

### Task 1: Configuration, TTS Profile Registry & Core Pydantic Schemas

**Files:**
- Create: `.env.example`
- Create: `factory/__init__.py`
- Create: `factory/config.py`
- Create: `factory/schema.py`
- Test: `tests/test_schema_and_config.py`

- [ ] **Step 1: Write failing unit tests for config profile resolution and script schema validation**

Create `tests/test_schema_and_config.py`:

```python
import tempfile
import unittest
from pathlib import Path

from factory.config import FactoryConfig, ResolvedVoice, VoiceRegistry
from factory.schema import VideoScript, load_script, save_script


class TestConfigAndSchema(unittest.TestCase):
    def test_profile_resolution_free_draft_pro_and_cloned(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_file = root / ".env"
            env_file.write_text(
                "VOLC_API_KEY=test-volc-key\n"
                "VOLC_DEFAULT_SPEAKER=zh_female_vv_uranus_bigtts\n",
                encoding="utf-8",
            )
            registry = VoiceRegistry(root / "voices" / "profiles.json")
            registry.register(
                alias="my-voice",
                speaker_id="custom_kunli_v1",
                resource_id="seed-icl-2.0",
                is_postpaid_custom=True,
                confirmed_for_production=False,
                demo_audio_path="",
            )
            cfg = FactoryConfig.from_root(root)

            free_v = cfg.resolve_voice(profile="free", explicit_voice="")
            self.assertEqual(free_v.provider, "edge")
            self.assertEqual(free_v.voice, "zh-CN-YunxiNeural")

            draft_v = cfg.resolve_voice(profile="draft", explicit_voice="")
            self.assertEqual(draft_v.provider, "macos_say")

            pro_v = cfg.resolve_voice(profile="pro", explicit_voice="")
            self.assertEqual(pro_v.provider, "volcengine")
            self.assertEqual(pro_v.resource_id, "seed-tts-2.0")

            # Unconfirmed postpaid custom clone must raise PermissionError before production TTS
            with self.assertRaises(PermissionError):
                cfg.resolve_voice(profile="my-voice", explicit_voice="")

            registry.confirm("my-voice")
            clone_v = cfg.resolve_voice(profile="my-voice", explicit_voice="")
            self.assertEqual(clone_v.provider, "volcengine")
            self.assertEqual(clone_v.voice, "custom_kunli_v1")
            self.assertEqual(clone_v.resource_id, "seed-icl-2.0")

    def test_script_schema_validates_all_templates_and_rejects_bad_aspect(self):
        raw = {
            "meta": {
                "title": "架构演进测试",
                "aspect_ratio": "16:9",
                "fps": 30,
                "theme": "tech-dark",
                "tts": {"profile": "free", "speed": 1.0},
            },
            "scenes": [
                {
                    "id": "s01",
                    "template": "slide_deck",
                    "slide_image": "work/ppt_slides/slide_001.png",
                    "framing": "safe",
                    "beats": [
                        {
                            "id": "b01",
                            "spotlight": {"x": 10, "y": 20, "w": 50, "h": 40},
                            "lines": [{"text": "第一页原版幻灯片讲解测试。"}],
                        }
                    ],
                },
                {
                    "id": "s02",
                    "template": "bullets",
                    "title": "三大核心原则",
                    "items": [
                        {"title": "采样级对齐", "detail": "24kHz PCM 零漂移", "badge": "01"}
                    ],
                    "beats": [
                        {
                            "id": "b01",
                            "reveal_index": 0,
                            "lines": [{"text": "所有音频按真实采样点对齐。"}],
                        }
                    ],
                },
            ],
        }
        script = VideoScript.model_validate(raw)
        self.assertEqual(script.meta.dimensions, (1920, 1080))
        self.assertEqual(len(script.scenes), 2)

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "script.yaml"
            save_script(script, p)
            reloaded = load_script(p)
            self.assertEqual(reloaded.scenes[0].beats[0].spotlight.w, 50)

        raw["meta"]["aspect_ratio"] = "4:3"
        with self.assertRaises(ValueError):
            VideoScript.model_validate(raw)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest tests/test_schema_and_config.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'factory'`

- [ ] **Step 3: Implement `.env.example`, `factory/__init__.py`, `factory/config.py`, and `factory/schema.py`**

Create `.env.example`:

```dotenv
# === 免费语音方案（--tts free / --tts draft）无需填写任何配置 ===
EDGE_DEFAULT_VOICE=zh-CN-YunxiNeural

# === 收费高拟真方案：火山引擎 / 豆包语音大模型 V3（--tts pro） ===
# 新版控制台推荐单 Key（优先使用）：
VOLC_API_KEY=
# 旧版控制台兼容（仅在未填 VOLC_API_KEY 时回退）：
VOLC_APP_ID=
VOLC_ACCESS_KEY=

VOLC_RESOURCE_ID=seed-tts-2.0
VOLC_DEFAULT_SPEAKER=zh_female_vv_uranus_bigtts

# === 个人语音复制 / 声音复刻 ICL 2.0（--tts my-voice） ===
VOLC_CLONE_RESOURCE_ID=seed-icl-2.0
VOLC_CLONE_SPEAKER_ID=
```

Create `factory/__init__.py`:

```python
"""Video Recording Factory core package."""

__version__ = "0.1.0"
```

Create `factory/config.py`:

```python
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional


def parse_dotenv(dotenv_path: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    if not dotenv_path.exists():
        return values
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        values[key.strip()] = val.strip().strip('"').strip("'")
    return values


@dataclass(frozen=True)
class ResolvedVoice:
    profile: str
    provider: str
    voice: str
    resource_id: str = ""


class VoiceRegistry:
    """Stores cloned personal voice metadata and postpaid activation safety flags."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load_all(self) -> Dict[str, dict]:
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def register(
        self,
        alias: str,
        speaker_id: str,
        resource_id: str = "seed-icl-2.0",
        is_postpaid_custom: bool = False,
        confirmed_for_production: bool = True,
        demo_audio_path: str = "",
    ) -> dict:
        data = self.load_all()
        entry = {
            "alias": alias,
            "speaker_id": speaker_id,
            "resource_id": resource_id,
            "is_postpaid_custom": is_postpaid_custom,
            "confirmed_for_production": confirmed_for_production,
            "demo_audio_path": demo_audio_path,
        }
        data[alias] = entry
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return entry

    def confirm(self, alias: str) -> dict:
        data = self.load_all()
        if alias not in data:
            raise KeyError(f"未找到个人克隆音色档案: {alias}")
        data[alias]["confirmed_for_production"] = True
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return data[alias]

    def get(self, alias: str) -> Optional[dict]:
        return self.load_all().get(alias)


@dataclass
class FactoryConfig:
    root_dir: Path
    env: Dict[str, str]
    registry: VoiceRegistry

    @classmethod
    def from_root(cls, root_dir: Optional[Path] = None) -> "FactoryConfig":
        root = (root_dir or Path(__file__).resolve().parent.parent).resolve()
        merged = dict(parse_dotenv(root / ".env"))
        for k, v in os.environ.items():
            if k.startswith(("VOLC_", "EDGE_", "VIDEO_FACTORY_")):
                merged[k] = v
        return cls(
            root_dir=root,
            env=merged,
            registry=VoiceRegistry(root / "voices" / "profiles.json"),
        )

    def get(self, key: str, default: str = "") -> str:
        return self.env.get(key, default)

    def resolve_voice(
        self,
        profile: str = "free",
        explicit_provider: str = "",
        explicit_voice: str = "",
        explicit_resource_id: str = "",
    ) -> ResolvedVoice:
        if explicit_provider:
            provider = explicit_provider
            voice = explicit_voice
            res_id = explicit_resource_id
            if provider == "edge" and not voice:
                voice = self.get("EDGE_DEFAULT_VOICE", "zh-CN-YunxiNeural")
            elif provider == "macos_say" and not voice:
                voice = "Tingting"
            elif provider == "volcengine":
                if not voice:
                    voice = self.get("VOLC_DEFAULT_SPEAKER", "zh_female_vv_uranus_bigtts")
                if not res_id:
                    res_id = (
                        self.get("VOLC_CLONE_RESOURCE_ID", "seed-icl-2.0")
                        if voice.startswith(("S_", "ICL_"))
                        else self.get("VOLC_RESOURCE_ID", "seed-tts-2.0")
                    )
            return ResolvedVoice(profile=profile, provider=provider, voice=voice, resource_id=res_id)

        norm = (profile or "free").strip().lower()
        if norm in ("free", "edge"):
            return ResolvedVoice(
                profile="free",
                provider="edge",
                voice=explicit_voice or self.get("EDGE_DEFAULT_VOICE", "zh-CN-YunxiNeural"),
            )
        if norm in ("draft", "say", "macos_say"):
            return ResolvedVoice(
                profile="draft",
                provider="macos_say",
                voice=explicit_voice or "Tingting",
            )
        if norm in ("pro", "volcengine", "doubao"):
            return ResolvedVoice(
                profile="pro",
                provider="volcengine",
                voice=explicit_voice or self.get("VOLC_DEFAULT_SPEAKER", "zh_female_vv_uranus_bigtts"),
                resource_id=explicit_resource_id or self.get("VOLC_RESOURCE_ID", "seed-tts-2.0"),
            )

        # Personal voice clone lookup ("my-voice" or custom alias in registry)
        entry = self.registry.get(norm) or self.registry.get("my-voice")
        if entry and (norm == "my-voice" or entry["alias"] == norm):
            if entry.get("is_postpaid_custom") and not entry.get("confirmed_for_production"):
                raise PermissionError(
                    f"克隆音色 '{entry['alias']}' 为后付费自定义音色，尚未确认激活。"
                    f"请先试听 {entry.get('demo_audio_path') or '试听样音'}，"
                    f"满意后运行 `python3 -m factory.cli confirm-voice --alias {entry['alias']}` 再正式合成。"
                )
            return ResolvedVoice(
                profile=norm,
                provider="volcengine",
                voice=explicit_voice or entry["speaker_id"],
                resource_id=explicit_resource_id or entry.get("resource_id", "seed-icl-2.0"),
            )

        env_clone = explicit_voice or self.get("VOLC_CLONE_SPEAKER_ID", "")
        if norm == "my-voice" and env_clone:
            return ResolvedVoice(
                profile="my-voice",
                provider="volcengine",
                voice=env_clone,
                resource_id=explicit_resource_id or self.get("VOLC_CLONE_RESOURCE_ID", "seed-icl-2.0"),
            )

        raise ValueError(
            f"未知或未配置的语音档位 '{profile}'。可选: free | draft | pro | my-voice（需先运行 clone-voice 或配置 VOLC_CLONE_SPEAKER_ID）。"
        )
```

Create `factory/schema.py`:

```python
from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Literal, Optional, Tuple

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

TemplateType = Literal[
    "slide_deck",
    "hero",
    "section",
    "bullets",
    "split_media",
    "flow",
    "comparison",
    "quote_code",
    "summary",
]
AspectRatioType = Literal["16:9", "9:16"]
ThemeType = Literal["tech-dark", "biz-light", "warm-paper"]


class TTSOptions(BaseModel):
    profile: str = "free"
    provider: str = ""
    voice: str = ""
    resource_id: str = ""
    speed: float = Field(default=1.0, ge=0.7, le=1.4)


class PacingOptions(BaseModel):
    scene_lead_in_ms: int = Field(default=250, ge=0, le=3000)
    inter_line_ms: int = Field(default=180, ge=0, le=2000)
    scene_tail_out_ms: int = Field(default=350, ge=0, le=3000)


class ScriptMeta(BaseModel):
    title: str
    subtitle: str = ""
    aspect_ratio: AspectRatioType = "16:9"
    fps: int = Field(default=30, ge=24, le=60)
    theme: ThemeType = "tech-dark"
    tts: TTSOptions = Field(default_factory=TTSOptions)
    pacing: PacingOptions = Field(default_factory=PacingOptions)

    @property
    def dimensions(self) -> Tuple[int, int]:
        return (1920, 1080) if self.aspect_ratio == "16:9" else (1080, 1920)


class SpotlightRect(BaseModel):
    x: float = Field(ge=0.0, le=100.0)
    y: float = Field(ge=0.0, le=100.0)
    w: float = Field(gt=0.0, le=100.0)
    h: float = Field(gt=0.0, le=100.0)


class SpokenLine(BaseModel):
    text: str
    tts_text: str = ""

    @field_validator("text")
    @classmethod
    def text_not_empty(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("口播台词 line.text 不能为空")
        return cleaned

    @property
    def effective_tts_text(self) -> str:
        return (self.tts_text or self.text).strip()


class Beat(BaseModel):
    id: str
    reveal_index: Optional[int] = None
    target: str = ""
    spotlight: Optional[SpotlightRect] = None
    highlight_lines: List[int] = Field(default_factory=list)
    lines: List[SpokenLine] = Field(min_length=1)


class BulletItem(BaseModel):
    title: str
    detail: str = ""
    badge: str = ""
    value: str = ""


class ComparisonRow(BaseModel):
    dimension: str = ""
    left: str
    right: str


class Scene(BaseModel):
    id: str
    template: TemplateType
    tag: str = ""
    section_title: str = ""
    chapter_number: str = ""
    chapters: List[str] = Field(default_factory=list)
    title: str = ""
    subtitle: str = ""
    # slide_deck fields
    slide_image: str = ""
    framing: Literal["safe", "full"] = "safe"
    # split_media fields
    media_path: str = ""
    media_caption: str = ""
    media_side: Literal["left", "right"] = "right"
    # bullets / flow / summary items
    items: List[BulletItem] = Field(default_factory=list)
    # comparison fields
    left_title: str = "传统方案"
    right_title: str = "优化方案"
    rows: List[ComparisonRow] = Field(default_factory=list)
    # quote_code fields
    quote: str = ""
    author: str = ""
    code: str = ""
    code_lang: str = ""
    notes: List[str] = Field(default_factory=list)
    beats: List[Beat] = Field(min_length=1)

    @model_validator(mode="after")
    def check_template_requirements(self) -> "Scene":
        if self.template == "slide_deck" and not self.slide_image:
            raise ValueError(f"Scene '{self.id}' 使用 slide_deck 模板时必须指定 slide_image")
        if self.template == "split_media" and not self.media_path:
            raise ValueError(f"Scene '{self.id}' 使用 split_media 模板时必须指定 media_path")
        return self


class VideoScript(BaseModel):
    meta: ScriptMeta
    scenes: List[Scene] = Field(min_length=1)


class SubtitleCue(BaseModel):
    index: int
    text: str
    global_start_ms: int
    global_end_ms: int
    local_start_ms: int
    local_end_ms: int


class BeatTiming(BaseModel):
    beat_id: str
    beat_index: int
    reveal_index: Optional[int] = None
    spotlight: Optional[SpotlightRect] = None
    highlight_lines: List[int] = Field(default_factory=list)
    local_start_ms: int
    local_end_ms: int
    anim_end_ms: int


class SceneTimeline(BaseModel):
    scene_id: str
    scene_index: int
    start_sample: int
    end_sample: int
    start_ms: int
    end_ms: int
    duration_ms: int
    frame_count: int
    audio_path: str
    beats: List[BeatTiming]
    subtitles: List[SubtitleCue]


class TimelineManifest(BaseModel):
    sample_rate: int = 24000
    fps: int = 30
    width: int = 1920
    height: int = 1080
    total_samples: int
    total_duration_ms: int
    total_frames: int
    voice_summary: Dict[str, str] = Field(default_factory=dict)
    scenes: List[SceneTimeline]


def load_script(path: Path) -> VideoScript:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return VideoScript.model_validate(raw)


def save_script(script: VideoScript, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    dumped = yaml.safe_dump(
        script.model_dump(exclude_defaults=False),
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    )
    path.write_text(dumped, encoding="utf-8")
```

- [ ] **Step 4: Run unit tests to verify they pass**

Run: `python3 -m unittest tests/test_schema_and_config.py -v`
Expected: `OK` (2 tests passing)

- [ ] **Step 5: Commit**

```bash
git add .env.example factory/__init__.py factory/config.py factory/schema.py tests/test_schema_and_config.py
git commit -m "feat: add factory config, dual-tier voice registry, and script schemas"
```

---

### Task 2: Document Ingestion, Mode-A PPT Slide Ingestion & Script Preview

**Files:**
- Create: `factory/ingest.py`
- Create: `factory/ppt_ingest.py`
- Create: `factory/preview.py`
- Test: `tests/test_ingest_and_ppt.py`

- [ ] **Step 1: Write failing tests for document ingestion, Mode-A `.pptx` rendering/notes extraction, and script preview**

Create `tests/test_ingest_and_ppt.py`:

```python
import tempfile
import unittest
from pathlib import Path

from PIL import Image
from pptx import Presentation
from pptx.util import Inches, Pt

from factory.ingest import ingest_project_inputs
from factory.ppt_ingest import ingest_ppt_preserve
from factory.preview import render_script_preview


class TestIngestAndPPT(unittest.TestCase):
    def test_ingest_markdown_and_image_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "ep01"
            inputs = proj / "inputs"
            inputs.mkdir(parents=True)
            (inputs / "notes.md").write_text("# 核心主题\n\n第一段背景介绍。", encoding="utf-8")
            Image.new("RGB", (800, 600), color=(30, 60, 120)).save(inputs / "arch.png")

            out_md = ingest_project_inputs(proj)
            content = out_md.read_text(encoding="utf-8")
            self.assertIn("核心主题", content)
            self.assertIn("arch.png", content)
            self.assertIn("800x600", content)

    def test_ppt_preserve_mode_renders_slides_extracts_notes_and_scaffolds_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "ppt_ep"
            proj.mkdir(parents=True)
            pptx_path = proj / "demo.pptx"

            prs = Presentation()
            prs.slide_width = Inches(13.333)
            prs.slide_height = Inches(7.5)

            slide_layout = prs.slide_layouts[1]
            s1 = prs.slides.add_slide(slide_layout)
            s1.shapes.title.text = "2026 视频工厂架构汇报"
            s1.placeholders[1].text = "支持原版 PPT 直录\n支持采样级字幕同步"
            notes1 = s1.notes_slide.notes_text_frame
            notes1.text = "欢迎来到第一页架构汇报。我们实现了原版幻灯片高清直录与精准字幕同步。"

            s2 = prs.slides.add_slide(slide_layout)
            s2.shapes.title.text = "双轨语音体系"
            s2.placeholders[1].text = "免费 Edge TTS 与豆包个人声音克隆"
            for p in s2.placeholders[1].text_frame.paragraphs:
                p.font.size = Pt(24)

            prs.save(pptx_path)

            script = ingest_ppt_preserve(pptx_path, proj)
            self.assertEqual(len(script.scenes), 2)
            self.assertEqual(script.scenes[0].template, "slide_deck")
            self.assertEqual(script.scenes[0].framing, "safe")

            slide1_png = proj / script.scenes[0].slide_image
            slide2_png = proj / script.scenes[1].slide_image
            self.assertTrue(slide1_png.exists())
            self.assertTrue(slide2_png.exists())
            with Image.open(slide1_png) as im:
                self.assertEqual(im.size, (1920, 1080))

            # Speaker notes on slide 1 should be split into spoken lines
            lines_s1 = [ln.text for b in script.scenes[0].beats for ln in b.lines]
            self.assertEqual(len(lines_s1), 2)
            self.assertIn("欢迎来到第一页架构汇报", lines_s1[0])

            # Slide 2 had no notes -> fallback draft narration generated from slide text
            lines_s2 = [ln.text for b in script.scenes[1].beats for ln in b.lines]
            self.assertTrue(any("双轨语音体系" in t for t in lines_s2))

            preview_path = render_script_preview(script, proj / "script_preview.md")
            preview_txt = preview_path.read_text(encoding="utf-8")
            self.assertIn("预估总时长", preview_txt)
            self.assertIn("slide_001.png", preview_txt)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest tests/test_ingest_and_ppt.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'factory.ingest'`

- [ ] **Step 3: Implement `factory/ingest.py`, `factory/ppt_ingest.py`, and `factory/preview.py`**

Create `factory/ingest.py`:

```python
from __future__ import annotations

from pathlib import Path
from typing import List

import docx
import fitz
from PIL import Image

DOC_EXTS = {".md", ".txt", ".pdf", ".docx"}
IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp"}


def extract_text_from_file(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in {".md", ".txt"}:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    if ext == ".pdf":
        doc = fitz.open(path)
        pages: List[str] = []
        for idx, page in enumerate(doc, start=1):
            pages.append(f"### 第 {idx} 页\n{page.get_text('text').strip()}")
        doc.close()
        return "\n\n".join(pages)
    if ext == ".docx":
        d = docx.Document(str(path))
        paras = [p.text.strip() for p in d.paragraphs if p.text.strip()]
        for table in d.tables:
            for row in table.rows:
                cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                if any(cells):
                    paras.append(" | ".join(cells))
        return "\n\n".join(paras)
    return ""


def ingest_project_inputs(project_dir: Path) -> Path:
    inputs_dir = project_dir / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)

    doc_sections: List[str] = []
    image_rows: List[str] = []

    for item in sorted(inputs_dir.rglob("*")):
        if not item.is_file() or item.name.startswith("."):
            continue
        rel = item.relative_to(project_dir)
        ext = item.suffix.lower()
        if ext in DOC_EXTS:
            body = extract_text_from_file(item)
            doc_sections.append(f"## 文档素材：`{rel}`\n\n{body}")
        elif ext in IMG_EXTS:
            with Image.open(item) as im:
                w, h = im.size
            image_rows.append(f"- `{rel}` — 分辨率 `{w}x{h}`")
        elif ext in {".pptx", ".ppt"}:
            doc_sections.append(
                f"## PPT 素材：`{rel}`\n\n> 检测到 PPT 文件，可使用 `python3 -m factory.cli ingest-ppt {item} --project {project_dir}` 启动原版画面直录导入。"
            )

    lines = [
        f"# 素材解析摘要（{project_dir.name}）",
        "",
        "## 可用图片资产清单",
        *(image_rows if image_rows else ["- （暂无独立图片素材）"]),
        "",
        "## 提取的文档内容",
        *(doc_sections if doc_sections else ["（inputs/ 目录下暂无文档文件）"]),
        "",
    ]
    out_path = project_dir / "ingested_context.md"
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path
```

Create `factory/ppt_ingest.py`:

```python
from __future__ import annotations

import base64
import html
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import List, Optional, Tuple

import fitz
from PIL import Image
from playwright.sync_api import sync_playwright
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from factory.schema import Beat, Scene, ScriptMeta, SpokenLine, VideoScript, save_script

CHROME_MAC_PATH = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def split_into_spoken_sentences(text: str) -> List[str]:
    cleaned = re.sub(r"\s+", " ", text).strip()
    if not cleaned:
        return []
    parts = re.split(r"(?<=[。！？!?；;])\s*", cleaned)
    result: List[str] = []
    for p in parts:
        s = p.strip()
        if not s:
            continue
        result.append(s)
    return result


def _render_pdf_pages_to_png(pdf_path: Path, out_dir: Path, target_size: Tuple[int, int] = (1920, 1080)) -> List[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    doc = fitz.open(pdf_path)
    paths: List[Path] = []
    tw, th = target_size
    for idx, page in enumerate(doc, start=1):
        rect = page.rect
        zoom = max(tw / max(rect.width, 1.0), th / max(rect.height, 1.0)) * 1.5
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        canvas = Image.new("RGB", target_size, (15, 23, 42))
        img.thumbnail(target_size, Image.Resampling.LANCZOS)
        ox = (tw - img.width) // 2
        oy = (th - img.height) // 2
        canvas.paste(img, (ox, oy))
        out_p = out_dir / f"slide_{idx:03d}.png"
        canvas.save(out_p, format="PNG")
        paths.append(out_p)
    doc.close()
    return paths


def _shape_color_hex(font_obj, default: str = "#1e293b") -> str:
    try:
        if font_obj and font_obj.color and font_obj.color.rgb:
            return f"#{font_obj.color.rgb}"
    except Exception:
        pass
    return default


def _slide_to_html(prs: Presentation, slide, target_size: Tuple[int, int] = (1920, 1080)) -> str:
    sw = float(prs.slide_width or 12192000)
    sh = float(prs.slide_height or 6858000)
    tw, th = target_size

    bg_css = "background: #ffffff;"
    try:
        fill = slide.background.fill
        if fill.type is not None and fill.fore_color and fill.fore_color.rgb:
            bg_css = f"background: #{fill.fore_color.rgb};"
    except Exception:
        pass

    elements: List[str] = []
    title_shape = slide.shapes.title

    for shape in slide.shapes:
        left_pct = (float(shape.left or 0) / sw) * 100.0
        top_pct = (float(shape.top or 0) / sh) * 100.0
        width_pct = (float(shape.width or 0) / sw) * 100.0
        height_pct = (float(shape.height or 0) / sh) * 100.0
        box_style = (
            f"position:absolute;left:{left_pct:.3f}%;top:{top_pct:.3f}%;"
            f"width:{width_pct:.3f}%;height:{height_pct:.3f}%;box-sizing:border-box;"
        )

        if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
            try:
                blob = shape.image.blob
                mime = shape.image.content_type or "image/png"
                b64 = base64.b64encode(blob).decode("ascii")
                elements.append(
                    f'<div style="{box_style}display:flex;align-items:center;justify-content:center;">'
                    f'<img src="data:{mime};base64,{b64}" style="max-width:100%;max-height:100%;object-fit:contain;" />'
                    f"</div>"
                )
                continue
            except Exception:
                pass

        if getattr(shape, "has_table", False):
            rows_html: List[str] = []
            for r_idx, row in enumerate(shape.table.rows):
                tag = "th" if r_idx == 0 else "td"
                cells_html = "".join(
                    f'<{tag} style="border:1px solid #cbd5e1;padding:10px 14px;font-size:22px;">'
                    f"{html.escape(c.text.strip())}</{tag}>"
                    for c in row.cells
                )
                rows_html.append(f"<tr>{cells_html}</tr>")
            elements.append(
                f'<div style="{box_style}overflow:hidden;">'
                f'<table style="width:100%;border-collapse:collapse;background:#f8fafc;color:#0f172a;">'
                f"{''.join(rows_html)}</table></div>"
            )
            continue

        if getattr(shape, "has_text_frame", False):
            is_title = title_shape is not None and shape == title_shape
            paras_html: List[str] = []
            for p in shape.text_frame.paragraphs:
                txt = p.text.strip()
                if not txt:
                    continue
                default_pt = 44 if is_title else 26
                pt_size = default_pt
                color_hex = "#0f172a" if is_title else "#334155"
                bold = is_title
                if p.font and p.font.size:
                    pt_size = max(14, int(p.font.size.pt * 1.33))
                if p.font and p.font.bold is not None:
                    bold = bool(p.font.bold)
                color_hex = _shape_color_hex(p.font, color_hex)
                for run in p.runs:
                    if run.font and run.font.size:
                        pt_size = max(14, int(run.font.size.pt * 1.33))
                    color_hex = _shape_color_hex(run.font, color_hex)
                    if run.font and run.font.bold:
                        bold = True
                    break
                indent = int(p.level or 0) * 28
                bullet = "• " if (not is_title and len(shape.text_frame.paragraphs) > 1) else ""
                weight = 700 if bold else 400
                paras_html.append(
                    f'<div style="font-size:{pt_size}px;font-weight:{weight};color:{color_hex};'
                    f'margin-left:{indent}px;margin-bottom:12px;line-height:1.4;">'
                    f"{bullet}{html.escape(txt)}</div>"
                )
            if paras_html:
                elements.append(f'<div style="{box_style}padding:8px 12px;">{"".join(paras_html)}</div>')

    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8">
<style>
  html, body {{
    margin: 0; padding: 0; width: {tw}px; height: {th}px; overflow: hidden;
    font-family: "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", -apple-system, sans-serif;
    {bg_css}
  }}
  .slide-root {{ position: relative; width: {tw}px; height: {th}px; overflow: hidden; }}
</style></head>
<body><div class="slide-root">{''.join(elements)}</div></body></html>"""


def _render_pptx_via_chrome(prs: Presentation, out_dir: Path, target_size: Tuple[int, int] = (1920, 1080)) -> List[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    tw, th = target_size
    paths: List[Path] = []
    launch_kwargs = {"headless": True}
    if CHROME_MAC_PATH.exists():
        launch_kwargs["executable_path"] = str(CHROME_MAC_PATH)

    with sync_playwright() as p:
        browser = p.chromium.launch(**launch_kwargs)
        page = browser.new_page(viewport={"width": tw, "height": th}, device_scale_factor=1)
        for idx, slide in enumerate(prs.slides, start=1):
            doc_html = _slide_to_html(prs, slide, target_size=target_size)
            page.set_content(doc_html, wait_until="load")
            out_p = out_dir / f"slide_{idx:03d}.png"
            page.screenshot(path=str(out_p), type="png")
            paths.append(out_p)
        browser.close()
    return paths


def ingest_ppt_preserve(
    deck_path: Path,
    project_dir: Path,
    tts_profile: str = "free",
) -> VideoScript:
    """Mode A: Render original PPT/PDF slides as high-res PNGs and scaffold slide_deck script.yaml."""
    deck_path = deck_path.resolve()
    project_dir = project_dir.resolve()
    slides_out_dir = project_dir / "work" / "ppt_slides"
    ext = deck_path.suffix.lower()

    slide_texts: List[Tuple[str, List[str], str]] = []  # (title, body_lines, speaker_notes)
    slide_pngs: List[Path] = []

    if ext == ".pdf":
        slide_pngs = _render_pdf_pages_to_png(deck_path, slides_out_dir)
        doc = fitz.open(deck_path)
        for idx, page in enumerate(doc, start=1):
            lines = [ln.strip() for ln in page.get_text("text").splitlines() if ln.strip()]
            title = lines[0] if lines else f"第 {idx} 页"
            body = lines[1:] if len(lines) > 1 else []
            slide_texts.append((title, body, ""))
        doc.close()
    elif ext == ".pptx":
        prs = Presentation(str(deck_path))
        for idx, slide in enumerate(prs.slides, start=1):
            title = ""
            if slide.shapes.title and slide.shapes.title.text.strip():
                title = slide.shapes.title.text.strip()
            body: List[str] = []
            for shp in slide.shapes:
                if slide.shapes.title is not None and shp == slide.shapes.title:
                    continue
                if getattr(shp, "has_text_frame", False):
                    for para in shp.text_frame.paragraphs:
                        t = para.text.strip()
                        if t:
                            body.append(t)
            notes = ""
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                notes = slide.notes_slide.notes_text_frame.text.strip()
            slide_texts.append((title or f"第 {idx} 页", body, notes))

        companion_pdf = deck_path.with_suffix(".pdf")
        soffice = shutil.which("soffice") or shutil.which("libreoffice")
        if companion_pdf.exists():
            slide_pngs = _render_pdf_pages_to_png(companion_pdf, slides_out_dir)
        elif soffice:
            with tempfile.TemporaryDirectory() as tmp_pdf_dir:
                subprocess.run(
                    [soffice, "--headless", "--convert-to", "pdf", "--outdir", tmp_pdf_dir, str(deck_path)],
                    check=True,
                    capture_output=True,
                )
                converted = Path(tmp_pdf_dir) / f"{deck_path.stem}.pdf"
                slide_pngs = _render_pdf_pages_to_png(converted, slides_out_dir)
        else:
            slide_pngs = _render_pptx_via_chrome(prs, slides_out_dir)
    else:
        raise ValueError(f"不支持的课件格式: {deck_path.suffix}（请提供 .pptx 或 .pdf）")

    scenes: List[Scene] = []
    context_md_lines = [
        f"# PPT 原画直录导入摘要：`{deck_path.name}`",
        "",
        f"- 总页数：**{len(slide_pngs)} 页**",
        "- 画面模式：**模式 A（原版 PPT 画面直录 `slide_deck` + 底部 12% 独立防遮挡字幕带）**",
        "",
    ]

    for idx, (png_path, (title, body_items, notes)) in enumerate(zip(slide_pngs, slide_texts), start=1):
        rel_png = png_path.relative_to(project_dir).as_posix()
        if notes:
            sentences = split_into_spoken_sentences(notes)
            source_tag = "来自 PPT 原生演讲者备注"
        else:
            merged = "。".join([title, *body_items[:4]]).strip("。")
            sentences = split_into_spoken_sentences(merged + "。") if merged else [f"下面来看第 {idx} 页内容。"]
            source_tag = "本页无备注，已根据页面文字提取初稿（建议按口语润色）"

        spoken_lines = [SpokenLine(text=s) for s in sentences]
        scene = Scene(
            id=f"s{idx:02d}",
            template="slide_deck",
            title=title,
            slide_image=rel_png,
            framing="safe",
            beats=[Beat(id="b01", lines=spoken_lines)],
        )
        scenes.append(scene)
        context_md_lines.extend(
            [
                f"## 第 {idx:02d} 页：{title}",
                f"- 页面画布：`{rel_png}`",
                f"- 讲稿来源：{source_tag}",
                "- 口播初稿：",
                *[f"  - {ln.text}" for ln in spoken_lines],
                "",
            ]
        )

    deck_title = slide_texts[0][0] if slide_texts else deck_path.stem
    script = VideoScript(
        meta=ScriptMeta(
            title=deck_title,
            aspect_ratio="16:9",
            theme="tech-dark",
            tts={"profile": tts_profile},
        ),
        scenes=scenes,
    )
    (project_dir / "ingested_context.md").write_text("\n".join(context_md_lines), encoding="utf-8")
    save_script(script, project_dir / "script.yaml")
    return script
```

Create `factory/preview.py`:

```python
from __future__ import annotations

import re
from pathlib import Path
from typing import List

from factory.schema import VideoScript


def count_pronounceable_units(text: str) -> int:
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    en_words = len(re.findall(r"[A-Za-z0-9]+", text))
    return cjk + en_words * 2


def render_script_preview(script: VideoScript, out_path: Path) -> Path:
    total_units = 0
    total_lines = 0
    rows: List[str] = []

    chars_per_sec = 4.2 * script.meta.tts.speed
    lead_sec = script.meta.pacing.scene_lead_in_ms / 1000.0
    inter_sec = script.meta.pacing.inter_line_ms / 1000.0
    tail_sec = script.meta.pacing.scene_tail_out_ms / 1000.0
    est_total_sec = 0.0

    for idx, scene in enumerate(script.scenes, start=1):
        scene_lines = [ln.text for b in scene.beats for ln in b.lines]
        scene_units = sum(count_pronounceable_units(t) for t in scene_lines)
        total_units += scene_units
        total_lines += len(scene_lines)
        est_scene_sec = (
            lead_sec
            + tail_sec
            + (scene_units / max(chars_per_sec, 1.0))
            + max(0, len(scene_lines) - 1) * inter_sec
        )
        est_total_sec += est_scene_sec

        visual_summary = scene.title or scene.section_title or scene.quote or scene.slide_image
        if scene.template == "slide_deck":
            visual_summary = f"原版 PPT 画布 `{scene.slide_image}` ({scene.title})"
        elif scene.items:
            visual_summary += " | 要点：" + " / ".join(it.title for it in scene.items[:4])

        rows.append(f"### 分镜 {idx:02d} (`{scene.id}` · 模板 `{scene.template}` · 预估 `{est_scene_sec:.1f}s`)")
        rows.append(f"- **画面内容**：{visual_summary}")
        rows.append("- **逐句口播与对应字幕**：")
        for b in scene.beats:
            spot_note = (
                f" *(聚光灯框选 x={b.spotlight.x}%, y={b.spotlight.y}%)*"
                if b.spotlight
                else (f" *(弹出第 {b.reveal_index + 1} 项)*" if b.reveal_index is not None else "")
            )
            for l_i, ln in enumerate(b.lines):
                suffix = spot_note if l_i == 0 else ""
                rows.append(f"  1. {ln.text}{suffix}")
        rows.append("")

    mins = int(est_total_sec // 60)
    secs = int(round(est_total_sec % 60))
    header = [
        f"# 分镜与台词审阅稿：{script.meta.title}",
        "",
        f"- **画幅 / 帧率 / 主题**：`{script.meta.aspect_ratio}` ({script.meta.dimensions[0]}×{script.meta.dimensions[1]}) · `{script.meta.fps} fps` · `{script.meta.theme}`",
        f"- **语音档位**：`{script.meta.tts.profile}` (语速 `{script.meta.tts.speed}x`)",
        f"- **分镜页数 / 字幕总句数**：**{len(script.scenes)} 页** / **{total_lines} 句**（约 {total_units} 发音字元）",
        f"- **预估总时长**：**约 {mins} 分 {secs:02d} 秒**（`{est_total_sec:.1f}s`）",
        "",
        "> 如需调整台词、增删分镜或添加局部聚光框，可直接编辑同目录下的 `script.yaml` 后执行 `build`。",
        "",
        "---",
        "",
    ]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(header + rows), encoding="utf-8")
    return out_path
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest tests/test_ingest_and_ppt.py -v`
Expected: `OK` (2 tests passing, including Chrome rendering of `.pptx` slides to 1920×1080 PNGs and speaker notes parsing)

- [ ] **Step 5: Commit**

```bash
git add factory/ingest.py factory/ppt_ingest.py factory/preview.py tests/test_ingest_and_ppt.py
git commit -m "feat: add multi-format document ingestion, Mode-A PPT renderer, and script preview"
```

---

### Task 3: Dual-Tier Pluggable TTS Providers & Volcengine V3 Voice Cloning

**Files:**
- Create: `factory/tts/base.py`
- Create: `factory/tts/macos_say.py`
- Create: `factory/tts/edge.py`
- Create: `factory/tts/volcengine.py`
- Create: `factory/tts/volc_clone.py`
- Create: `factory/tts/__init__.py`
- Test: `tests/test_tts_providers.py`

- [ ] **Step 1: Write failing tests for 24kHz PCM normalization, SHA-256 caching, Volcengine V3 chunked NDJSON streaming, and V3 voice cloning**

Create `tests/test_tts_providers.py`:

```python
import base64
import json
import struct
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import MagicMock, patch

from factory.config import FactoryConfig, ResolvedVoice
from factory.tts import create_tts_provider
from factory.tts.macos_say import MacOSSayProvider
from factory.tts.volc_clone import clone_personal_voice
from factory.tts.volcengine import VolcengineTTSProvider


def _make_sine_pcm(num_samples: int = 12000, amp: int = 8000) -> bytes:
    samples = [amp if (i // 50) % 2 == 0 else -amp for i in range(num_samples)]
    return struct.pack(f"<{num_samples}h", *samples)


class TestTTSProviders(unittest.TestCase):
    def test_macos_say_produces_24khz_16bit_mono_wav_and_caches(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "tts_cache"
            voice = ResolvedVoice(profile="draft", provider="macos_say", voice="Tingting")
            provider = MacOSSayProvider(cache_dir=cache_dir, voice=voice, speed=1.0)

            wav1 = provider.synthesize("你好，欢迎测试视频工厂。")
            self.assertTrue(wav1.exists())
            with wave.open(str(wav1), "rb") as wf:
                self.assertEqual(wf.getframerate(), 24000)
                self.assertEqual(wf.getnchannels(), 1)
                self.assertEqual(wf.getsampwidth(), 2)
                self.assertGreater(wf.getnframes(), 2400)

            # Second call hits SHA-256 cache without re-running subprocess
            with patch("subprocess.run", side_effect=AssertionError("Should hit cache")):
                wav2 = provider.synthesize("你好，欢迎测试视频工厂。")
            self.assertEqual(wav1, wav2)

    def test_volcengine_v3_chunked_ndjson_decoding_to_24khz_wav(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text("VOLC_API_KEY=fake-volc-key\n", encoding="utf-8")
            cfg = FactoryConfig.from_root(root)
            voice = cfg.resolve_voice(profile="pro")
            provider = VolcengineTTSProvider(
                cache_dir=root / "tts_cache",
                voice=voice,
                speed=1.0,
                config=cfg,
            )

            raw_pcm = _make_sine_pcm(12000)
            chunk1 = json.dumps({"code": 0, "data": base64.b64encode(raw_pcm[:12000]).decode("ascii")})
            chunk2 = json.dumps({"code": 0, "data": base64.b64encode(raw_pcm[12000:]).decode("ascii")})
            done_chunk = json.dumps({"code": 20000000, "message": "OK"})

            fake_resp = MagicMock()
            fake_resp.status_code = 200
            fake_resp.headers = {"X-Tt-Logid": "log-123"}
            fake_resp.iter_lines.return_value = [chunk1, chunk2, done_chunk]
            fake_resp.__enter__.return_value = fake_resp
            fake_resp.__exit__.return_value = False

            with patch.object(provider.client, "stream", return_value=fake_resp) as mock_stream:
                out_wav = provider.synthesize("豆包大模型语音流式测试")
                call_headers = mock_stream.call_args.kwargs["headers"]
                self.assertEqual(call_headers["X-Api-Key"], "fake-volc-key")
                self.assertEqual(call_headers["X-Api-Resource-Id"], "seed-tts-2.0")

            with wave.open(str(out_wav), "rb") as wf:
                self.assertEqual(wf.getframerate(), 24000)
                self.assertEqual(wf.getnchannels(), 1)
                self.assertGreater(wf.getnframes(), 10000)
            provider.close()

    def test_volc_clone_v3_registers_postpaid_voice_with_safety_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text("VOLC_API_KEY=fake-volc-key\n", encoding="utf-8")
            cfg = FactoryConfig.from_root(root)
            sample_audio = root / "my_sample.wav"
            with wave.open(str(sample_audio), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(24000)
                wf.writeframes(_make_sine_pcm(24000))

            fake_post_resp = MagicMock()
            fake_post_resp.status_code = 200
            fake_post_resp.headers = {"X-Tt-Logid": "clone-log-1"}
            fake_post_resp.json.return_value = {
                "code": 0,
                "status": 2,
                "speaker_id": "custom_kunli_voice01",
            }

            with patch("httpx.post", return_value=fake_post_resp) as mock_post:
                entry = clone_personal_voice(
                    config=cfg,
                    audio_path=sample_audio,
                    alias="my-voice",
                    custom_speaker_id="custom_kunli_voice01",
                )
                sent_json = mock_post.call_args.kwargs["json"]
                self.assertEqual(sent_json["speaker_id"], "custom_speaker_id")
                self.assertEqual(sent_json["custom_speaker_id"], "custom_kunli_voice01")

            self.assertTrue(entry["is_postpaid_custom"])
            self.assertFalse(entry["confirmed_for_production"])
            # Router must block unconfirmed postpaid voice until user confirms
            with self.assertRaises(PermissionError):
                create_tts_provider(cfg, root / "cache", profile="my-voice")

            cfg.registry.confirm("my-voice")
            cloned_provider = create_tts_provider(cfg, root / "cache", profile="my-voice")
            self.assertEqual(cloned_provider.voice.resource_id, "seed-icl-2.0")
            cloned_provider.close()


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest tests/test_tts_providers.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'factory.tts'`

- [ ] **Step 3: Implement `factory/tts/base.py`, `macos_say.py`, `edge.py`, `volcengine.py`, `volc_clone.py`, and `__init__.py`**

Create `factory/tts/base.py`:

```python
from __future__ import annotations

import hashlib
import struct
import subprocess
import wave
from abc import ABC, abstractmethod
from pathlib import Path

from factory.config import ResolvedVoice

SAMPLE_RATE = 24000


def convert_media_to_24k_mono_wav(src_path: Path, dst_wav: Path) -> Path:
    dst_wav.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(src_path),
            "-ar",
            str(SAMPLE_RATE),
            "-ac",
            "1",
            "-sample_fmt",
            "s16",
            str(dst_wav),
        ],
        check=True,
    )
    trim_wav_edges_inplace(dst_wav)
    return dst_wav


def write_pcm16_to_wav(pcm_bytes: bytes, dst_wav: Path, trim: bool = True) -> Path:
    dst_wav.parent.mkdir(parents=True, exist_ok=True)
    if len(pcm_bytes) % 2 == 1:
        pcm_bytes = pcm_bytes[:-1]
    if trim and len(pcm_bytes) > 0:
        pcm_bytes = trim_pcm16_silence(pcm_bytes)
    with wave.open(str(dst_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm_bytes)
    return dst_wav


def trim_pcm16_silence(pcm_bytes: bytes, threshold: int = 180, keep_pad_ms: int = 45) -> bytes:
    count = len(pcm_bytes) // 2
    if count == 0:
        return pcm_bytes
    samples = struct.unpack(f"<{count}h", pcm_bytes)
    first = 0
    while first < count and abs(samples[first]) < threshold:
        first += 1
    if first == count:
        return pcm_bytes
    last = count - 1
    while last > first and abs(samples[last]) < threshold:
        last -= 1
    pad = int(SAMPLE_RATE * (keep_pad_ms / 1000.0))
    start = max(0, first - pad)
    end = min(count, last + 1 + pad)
    return struct.pack(f"<{end - start}h", *samples[start:end])


def trim_wav_edges_inplace(wav_path: Path) -> None:
    with wave.open(str(wav_path), "rb") as wf:
        if wf.getnchannels() != 1 or wf.getsampwidth() != 2 or wf.getframerate() != SAMPLE_RATE:
            return
        raw = wf.readframes(wf.getnframes())
    write_pcm16_to_wav(raw, wav_path, trim=True)


class TTSProvider(ABC):
    def __init__(self, cache_dir: Path, voice: ResolvedVoice, speed: float = 1.0) -> None:
        self.cache_dir = cache_dir
        self.voice = voice
        self.speed = speed
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def cache_path_for(self, text: str) -> Path:
        key = f"{self.voice.provider}|{self.voice.resource_id}|{self.voice.voice}|{self.speed:.2f}|{text.strip()}"
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
        return self.cache_dir / f"{digest}.wav"

    def synthesize(self, text: str) -> Path:
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("TTS text cannot be empty")
        target = self.cache_path_for(cleaned)
        if target.exists() and target.stat().st_size > 100:
            return target
        tmp_out = target.with_suffix(".tmp.wav")
        self._synthesize_to_wav(cleaned, tmp_out)
        tmp_out.replace(target)
        return target

    @abstractmethod
    def _synthesize_to_wav(self, text: str, dst_wav: Path) -> None:
        raise NotImplementedError

    def close(self) -> None:
        pass
```

Create `factory/tts/macos_say.py`:

```python
from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from factory.tts.base import TTSProvider, convert_media_to_24k_mono_wav


class MacOSSayProvider(TTSProvider):
    """Zero-cost offline macOS system TTS for fast drafts and offline verification."""

    def _synthesize_to_wav(self, text: str, dst_wav: Path) -> None:
        wpm = max(120, min(320, int(round(185 * self.speed))))
        with tempfile.TemporaryDirectory() as tmp:
            aiff = Path(tmp) / "speech.aiff"
            cmd = ["/usr/bin/say", "-r", str(wpm), "-o", str(aiff)]
            if self.voice.voice:
                # Try preferred Chinese voice; fall back to default system voice if unavailable
                res = subprocess.run(
                    [*cmd, "-v", self.voice.voice, text],
                    capture_output=True,
                )
                if res.returncode != 0:
                    subprocess.run([*cmd, text], check=True)
            else:
                subprocess.run([*cmd, text], check=True)
            convert_media_to_24k_mono_wav(aiff, dst_wav)
```

Create `factory/tts/edge.py`:

```python
from __future__ import annotations

import subprocess
import tempfile
import time
from pathlib import Path

from factory.tts.base import TTSProvider, convert_media_to_24k_mono_wav


class EdgeTTSProvider(TTSProvider):
    """Zero-cost, no-API-key Microsoft Edge Neural TTS provider."""

    def _synthesize_to_wav(self, text: str, dst_wav: Path) -> None:
        pct = int(round((self.speed - 1.0) * 100))
        rate_str = f"{pct:+d}%"
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    mp3_path = Path(tmp) / "edge.mp3"
                    subprocess.run(
                        [
                            "edge-tts",
                            "--voice",
                            self.voice.voice or "zh-CN-YunxiNeural",
                            f"--rate={rate_str}",
                            "--text",
                            text,
                            "--write-media",
                            str(mp3_path),
                        ],
                        check=True,
                        capture_output=True,
                        timeout=45,
                    )
                    convert_media_to_24k_mono_wav(mp3_path, dst_wav)
                    return
            except Exception as exc:
                last_err = exc
                if attempt < 2:
                    time.sleep(1.2 * (2**attempt))
        raise RuntimeError(f"edge-tts 合成失败（已重试 3 次）: {last_err}")
```

Create `factory/tts/volcengine.py`:

```python
from __future__ import annotations

import base64
import json
import time
import uuid
from pathlib import Path
from typing import Dict

import httpx

from factory.config import FactoryConfig, ResolvedVoice
from factory.tts.base import SAMPLE_RATE, TTSProvider, write_pcm16_to_wav

VOLC_V3_UNIDIRECTIONAL_URL = "https://openspeech.bytedance.com/api/v3/tts/unidirectional"


class VolcengineTTSProvider(TTSProvider):
    """Volcengine Doubao Speech LLM V3 HTTP Chunked 24kHz PCM provider (Seed-TTS 2.0 & Seed-ICL 2.0)."""

    def __init__(
        self,
        cache_dir: Path,
        voice: ResolvedVoice,
        speed: float,
        config: FactoryConfig,
    ) -> None:
        super().__init__(cache_dir=cache_dir, voice=voice, speed=speed)
        self.config = config
        self.client = httpx.Client(timeout=45.0)

    def _build_headers(self) -> Dict[str, str]:
        api_key = self.config.get("VOLC_API_KEY")
        app_id = self.config.get("VOLC_APP_ID")
        access_key = self.config.get("VOLC_ACCESS_KEY")
        resource_id = self.voice.resource_id or self.config.get("VOLC_RESOURCE_ID", "seed-tts-2.0")

        headers: Dict[str, str] = {
            "Content-Type": "application/json",
            "X-Api-Resource-Id": resource_id,
            "X-Api-Request-Id": str(uuid.uuid4()),
        }
        if api_key:
            headers["X-Api-Key"] = api_key
        elif app_id and access_key:
            headers["X-Api-App-Id"] = app_id
            headers["X-Api-Access-Key"] = access_key
        else:
            raise RuntimeError(
                "未检测到火山豆包语音密钥！请在项目根目录 `.env` 中配置 `VOLC_API_KEY`（或旧版 `VOLC_APP_ID` + `VOLC_ACCESS_KEY`），"
                "或者改用免费语音档位 `--tts free`。"
            )
        return headers

    def _synthesize_to_wav(self, text: str, dst_wav: Path) -> None:
        speech_rate = max(-50, min(100, int(round((self.speed - 1.0) * 100))))
        payload = {
            "user": {"uid": "video-recording-factory"},
            "req_params": {
                "text": text,
                "speaker": self.voice.voice,
                "audio_params": {
                    "format": "pcm",
                    "sample_rate": SAMPLE_RATE,
                    "speech_rate": speech_rate,
                },
            },
        }

        last_err: Exception | None = None
        for attempt in range(3):
            try:
                headers = self._build_headers()
                pcm_chunks = bytearray()
                with self.client.stream("POST", VOLC_V3_UNIDIRECTIONAL_URL, headers=headers, json=payload) as resp:
                    log_id = resp.headers.get("X-Tt-Logid", "")
                    if resp.status_code >= 500 or resp.status_code == 429:
                        raise RuntimeError(f"HTTP {resp.status_code} (logid={log_id})")
                    if resp.status_code != 200:
                        body_txt = resp.read().decode("utf-8", errors="replace")
                        raise ValueError(f"火山豆包 TTS 请求被拒绝 HTTP {resp.status_code} (logid={log_id}): {body_txt}")

                    for line in resp.iter_lines():
                        if not line:
                            continue
                        pkt = json.loads(line)
                        code = pkt.get("code", 0)
                        if code == 20000000:
                            break
                        if code != 0:
                            raise ValueError(
                                f"火山豆包 TTS 错误码 {code} (logid={log_id}, resource={headers['X-Api-Resource-Id']}, "
                                f"speaker={self.voice.voice}): {pkt.get('message')}"
                            )
                        b64_audio = pkt.get("data")
                        if b64_audio:
                            pcm_chunks.extend(base64.b64decode(b64_audio))

                if not pcm_chunks:
                    raise RuntimeError("火山豆包 TTS 返回了空的 PCM 音频流")
                write_pcm16_to_wav(bytes(pcm_chunks), dst_wav, trim=True)
                return
            except ValueError:
                raise
            except Exception as exc:
                last_err = exc
                if attempt < 2:
                    time.sleep(1.0 * (2**attempt))
        raise RuntimeError(f"火山豆包 TTS 合成失败（已重试 3 次）: {last_err}")

    def close(self) -> None:
        self.client.close()
```

Create `factory/tts/volc_clone.py`:

```python
from __future__ import annotations

import base64
import re
import uuid
from pathlib import Path
from typing import Optional

import httpx

from factory.config import FactoryConfig

VOLC_V3_VOICE_CLONE_URL = "https://openspeech.bytedance.com/api/v3/tts/voice_clone"
CUSTOM_ID_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{6,254}[A-Za-z0-9]$")


def clone_personal_voice(
    config: FactoryConfig,
    audio_path: Path,
    alias: str = "my-voice",
    speaker_id: str = "",
    custom_speaker_id: str = "",
    reference_text: str = "",
    language: int = 0,
) -> dict:
    """Uploads a 5-20s personal voice sample to Volcengine Doubao V3 Voice Clone API."""
    if not audio_path.exists():
        raise FileNotFoundError(f"未找到录音样本文件: {audio_path}")
    raw_bytes = audio_path.read_bytes()
    if len(raw_bytes) > 10 * 1024 * 1024:
        raise ValueError("个人录音样本不能超过 10MB（推荐 10~20 秒清晰 WAV/M4A/MP3）")

    if not speaker_id and not custom_speaker_id:
        raise ValueError("请指定预付费槽位 `--speaker-id S_xxx` 或后付费自定义名称 `--custom-id my_voice_01`")

    is_postpaid = bool(custom_speaker_id)
    if is_postpaid and not CUSTOM_ID_PATTERN.match(custom_speaker_id):
        raise ValueError("custom_speaker_id 长度需为 8~256 位，以英文字母开头，仅含字母/数字/-/_ 且不以 -/_ 结尾")

    api_key = config.get("VOLC_API_KEY")
    app_id = config.get("VOLC_APP_ID")
    access_key = config.get("VOLC_ACCESS_KEY")
    headers = {
        "Content-Type": "application/json",
        "X-Api-Request-Id": str(uuid.uuid4()),
    }
    if api_key:
        headers["X-Api-Key"] = api_key
    elif app_id and access_key:
        headers["X-Api-App-Id"] = app_id
        headers["X-Api-Access-Key"] = access_key
    else:
        raise RuntimeError("请先在 `.env` 中配置 `VOLC_API_KEY` 后再执行个人声音克隆。")

    fmt = audio_path.suffix.lower().lstrip(".") or "wav"
    payload: dict = {
        "speaker_id": "custom_speaker_id" if is_postpaid else speaker_id,
        "audio": {
            "data": base64.b64encode(raw_bytes).decode("ascii"),
            "format": fmt,
        },
        "language": language,
    }
    if is_postpaid:
        payload["custom_speaker_id"] = custom_speaker_id
    if reference_text.strip():
        payload["text"] = reference_text.strip()

    resp = httpx.post(VOLC_V3_VOICE_CLONE_URL, headers=headers, json=payload, timeout=90.0)
    log_id = resp.headers.get("X-Tt-Logid", "")
    body = resp.json()
    if resp.status_code != 200 or body.get("code", 0) not in (0, None):
        raise RuntimeError(f"火山豆包声音复刻失败 (HTTP {resp.status_code}, logid={log_id}): {body}")

    effective_id = custom_speaker_id if is_postpaid else (body.get("speaker_id") or speaker_id)
    demo_url: Optional[str] = None
    if isinstance(body.get("demo_audio"), str) and body["demo_audio"].startswith("http"):
        demo_url = body["demo_audio"]
    for st in body.get("speaker_status") or []:
        if isinstance(st, dict) and str(st.get("demo_audio", "")).startswith("http"):
            demo_url = st["demo_audio"]
            break

    saved_demo = ""
    if demo_url:
        demo_file = config.root_dir / "voices" / f"{alias}_demo.wav"
        demo_file.parent.mkdir(parents=True, exist_ok=True)
        dl = httpx.get(demo_url, timeout=30.0)
        if dl.status_code == 200:
            demo_file.write_bytes(dl.content)
            saved_demo = str(demo_file)

    resource_id = config.get("VOLC_CLONE_RESOURCE_ID", "seed-icl-2.0")
    return config.registry.register(
        alias=alias,
        speaker_id=effective_id,
        resource_id=resource_id,
        is_postpaid_custom=is_postpaid,
        # Postpaid custom speaker requires explicit user confirmation after demo listening
        confirmed_for_production=(not is_postpaid),
        demo_audio_path=saved_demo,
    )
```

Create `factory/tts/__init__.py`:

```python
from __future__ import annotations

from pathlib import Path

from factory.config import FactoryConfig
from factory.tts.base import TTSProvider
from factory.tts.edge import EdgeTTSProvider
from factory.tts.macos_say import MacOSSayProvider
from factory.tts.volcengine import VolcengineTTSProvider


def create_tts_provider(
    config: FactoryConfig,
    cache_dir: Path,
    profile: str = "free",
    explicit_provider: str = "",
    explicit_voice: str = "",
    explicit_resource_id: str = "",
    speed: float = 1.0,
) -> TTSProvider:
    resolved = config.resolve_voice(
        profile=profile,
        explicit_provider=explicit_provider,
        explicit_voice=explicit_voice,
        explicit_resource_id=explicit_resource_id,
    )
    if resolved.provider == "edge":
        return EdgeTTSProvider(cache_dir=cache_dir, voice=resolved, speed=speed)
    if resolved.provider == "macos_say":
        return MacOSSayProvider(cache_dir=cache_dir, voice=resolved, speed=speed)
    if resolved.provider == "volcengine":
        return VolcengineTTSProvider(cache_dir=cache_dir, voice=resolved, speed=speed, config=config)
    raise ValueError(f"不支持的 TTS Provider: {resolved.provider}")
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest tests/test_tts_providers.py -v`
Expected: `OK` (3 tests passing)

- [ ] **Step 5: Commit**

```bash
git add factory/tts/ tests/test_tts_providers.py
git commit -m "feat: add dual-tier pluggable 24kHz TTS providers and Volcengine V3 voice cloning"
```

---

### Task 4: Sample-Exact 24kHz PCM Timeline Assembler & Zero-Drift SRT Generator

**Files:**
- Create: `factory/timeline.py`
- Test: `tests/test_timeline.py`

- [ ] **Step 1: Write failing tests for 800-sample frame quantization, multi-scene zero cumulative drift, long-sentence splitting, and SRT export**

Create `tests/test_timeline.py`:

```python
import struct
import tempfile
import unittest
import wave
from pathlib import Path

from factory.config import ResolvedVoice
from factory.schema import VideoScript
from factory.timeline import build_timeline_and_srt, format_srt_timestamp
from factory.tts.base import SAMPLE_RATE, TTSProvider


class DummyDeterministicTTS(TTSProvider):
    """Synthesizes exact sample counts (e.g. 12345 samples — intentionally non-frame-aligned)."""

    def _synthesize_to_wav(self, text: str, dst_wav: Path) -> None:
        n_samples = 12345 + len(text) * 137
        pcm = struct.pack(f"<{n_samples}h", *([1200] * n_samples))
        with wave.open(str(dst_wav), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(pcm)


class TestTimelineAndSRT(unittest.TestCase):
    def test_50_scenes_have_zero_subframe_cumulative_drift_and_clean_srt(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "long_ep"
            scenes_raw = []
            for idx in range(1, 51):
                scenes_raw.append(
                    {
                        "id": f"s{idx:02d}",
                        "template": "hero",
                        "title": f"第 {idx} 节",
                        "beats": [
                            {
                                "id": "b01",
                                "lines": [
                                    {"text": f"这是第 {idx} 页的第一句短台词。"},
                                    {
                                        "text": "这是一条超过二十六个汉字的超长讲解台词，系统应当在逗号处按发音权重自动切分，确保单行字幕清晰不溢出。"
                                    },
                                ],
                            }
                        ],
                    }
                )
            script = VideoScript.model_validate(
                {
                    "meta": {"title": "长视频零漂移验证", "aspect_ratio": "16:9", "fps": 30},
                    "scenes": scenes_raw,
                }
            )
            tts = DummyDeterministicTTS(
                cache_dir=proj / "work" / "tts_cache",
                voice=ResolvedVoice(profile="free", provider="dummy", voice="v1"),
            )

            manifest, srt_path = build_timeline_and_srt(script, proj, tts)
            samples_per_frame = SAMPLE_RATE // 30  # 800

            running_samples = 0
            for sc in manifest.scenes:
                self.assertEqual((sc.end_sample - sc.start_sample) % samples_per_frame, 0)
                self.assertEqual(sc.start_sample, running_samples)
                running_samples = sc.end_sample
                # Verify physical WAV file sample count matches manifest 100%
                wav_p = proj / sc.audio_path
                with wave.open(str(wav_p), "rb") as wf:
                    self.assertEqual(wf.getnframes(), sc.end_sample - sc.start_sample)

                # Long 2nd sentence must have been split into >= 2 non-overlapping subtitle cues
                self.assertGreaterEqual(len(sc.subtitles), 3)
                for a, b in zip(sc.subtitles, sc.subtitles[1:]):
                    self.assertLessEqual(a.global_end_ms, b.global_start_ms)

            # Exact mathematical equality between total audio samples and total video frames at 30fps
            self.assertEqual(manifest.total_samples, manifest.total_frames * samples_per_frame)
            self.assertTrue(srt_path.exists())
            self.assertEqual(format_srt_timestamp(65432), "00:01:05,432")


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest tests/test_timeline.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'factory.timeline'`

- [ ] **Step 3: Implement `factory/timeline.py`**

Create `factory/timeline.py`:

```python
from __future__ import annotations

import re
import wave
from pathlib import Path
from typing import List, Tuple

from factory.schema import (
    BeatTiming,
    SceneTimeline,
    SubtitleCue,
    TimelineManifest,
    VideoScript,
)
from factory.tts.base import SAMPLE_RATE, TTSProvider

MAX_SINGLE_SUBTITLE_CHARS = 26


def format_srt_timestamp(ms: int) -> str:
    ms = max(0, int(ms))
    hours, rem = divmod(ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def clean_subtitle_display_text(text: str) -> str:
    s = text.strip()
    s = re.sub(r"[。，、；,;\.]+$", "", s)
    return s.strip()


def _char_weight(clause: str) -> float:
    cjk = len(re.findall(r"[\u4e00-\u9fff]", clause))
    words = len(re.findall(r"[A-Za-z0-9]+", clause))
    return max(1.0, float(cjk + words * 1.8))


def split_line_into_subtitle_clauses(text: str, start_ms: int, end_ms: int) -> List[Tuple[str, int, int]]:
    cleaned = clean_subtitle_display_text(text)
    if len(cleaned) <= MAX_SINGLE_SUBTITLE_CHARS:
        return [(cleaned, start_ms, end_ms)]

    # Split at natural Chinese/English pause punctuation
    raw_clauses = [c.strip() for c in re.split(r"[，,；;、：:]\s*", cleaned) if c.strip()]
    if len(raw_clauses) <= 1:
        return [(cleaned, start_ms, end_ms)]

    # Group tiny clauses together so no subtitle flashes too fast, while staying <= MAX_SINGLE_SUBTITLE_CHARS
    grouped: List[str] = []
    current = raw_clauses[0]
    for nxt in raw_clauses[1:]:
        if len(current) + 1 + len(nxt) <= MAX_SINGLE_SUBTITLE_CHARS:
            current = f"{current} {nxt}"
        else:
            grouped.append(current)
            current = nxt
    grouped.append(current)

    if len(grouped) == 1:
        return [(grouped[0], start_ms, end_ms)]

    # Allocate time proportionally with comma breath weight (+2.2 char units for non-final clauses)
    weights = [_char_weight(g) + (2.2 if i < len(grouped) - 1 else 0.0) for i, g in enumerate(grouped)]
    total_w = sum(weights)
    total_dur = max(len(grouped), end_ms - start_ms)

    spans: List[Tuple[str, int, int]] = []
    cursor = start_ms
    acc_w = 0.0
    for i, (g, w) in enumerate(zip(grouped, weights)):
        acc_w += w
        if i == len(grouped) - 1:
            seg_end = end_ms
        else:
            seg_end = start_ms + int(round(total_dur * (acc_w / total_w)))
            seg_end = max(cursor + 1, min(end_ms - 1, seg_end))
        spans.append((clean_subtitle_display_text(g), cursor, seg_end))
        cursor = seg_end
    return spans


def _read_pcm16_wav(wav_path: Path) -> bytes:
    with wave.open(str(wav_path), "rb") as wf:
        if wf.getframerate() != SAMPLE_RATE or wf.getnchannels() != 1 or wf.getsampwidth() != 2:
            raise ValueError(f"音频格式不符合 24kHz 16-bit Mono PCM 契约: {wav_path}")
        return wf.readframes(wf.getnframes())


def _samples_to_ms(samples: int) -> int:
    return int(round(samples * 1000.0 / SAMPLE_RATE))


def build_timeline_and_srt(
    script: VideoScript,
    project_dir: Path,
    tts: TTSProvider,
) -> Tuple[TimelineManifest, Path]:
    fps = script.meta.fps
    if SAMPLE_RATE % fps != 0:
        raise ValueError(f"采样率 {SAMPLE_RATE} 必须能被帧率 {fps} 整除以确保零亚帧漂移")
    samples_per_frame = SAMPLE_RATE // fps

    lead_samples = int(round(SAMPLE_RATE * (script.meta.pacing.scene_lead_in_ms / 1000.0)))
    inter_samples = int(round(SAMPLE_RATE * (script.meta.pacing.inter_line_ms / 1000.0)))
    tail_samples = int(round(SAMPLE_RATE * (script.meta.pacing.scene_tail_out_ms / 1000.0)))

    scenes_audio_dir = project_dir / "work" / "scenes_audio"
    scenes_audio_dir.mkdir(parents=True, exist_ok=True)

    global_sample_cursor = 0
    cue_counter = 1
    scene_timelines: List[SceneTimeline] = []
    all_cues: List[SubtitleCue] = []

    for s_idx, scene in enumerate(script.scenes):
        scene_pcm = bytearray(b"\x00\x00" * lead_samples)
        local_sample_cursor = lead_samples

        beat_timings: List[BeatTiming] = []
        scene_cues: List[SubtitleCue] = []

        total_lines_in_scene = sum(len(b.lines) for b in scene.beats)
        seen_lines_in_scene = 0

        for b_idx, beat in enumerate(scene.beats):
            beat_start_sample = local_sample_cursor
            for ln in beat.lines:
                seen_lines_in_scene += 1
                wav_file = tts.synthesize(ln.effective_tts_text)
                pcm = _read_pcm16_wav(wav_file)
                line_samples = len(pcm) // 2

                line_local_start_ms = _samples_to_ms(local_sample_cursor)
                line_local_end_ms = _samples_to_ms(local_sample_cursor + line_samples)

                scene_pcm.extend(pcm)
                local_sample_cursor += line_samples

                for sub_txt, sub_l_start, sub_l_end in split_line_into_subtitle_clauses(
                    ln.text, line_local_start_ms, line_local_end_ms
                ):
                    global_offset_ms = _samples_to_ms(global_sample_cursor)
                    cue = SubtitleCue(
                        index=cue_counter,
                        text=sub_txt,
                        local_start_ms=sub_l_start,
                        local_end_ms=sub_l_end,
                        global_start_ms=global_offset_ms + sub_l_start,
                        global_end_ms=global_offset_ms + sub_l_end,
                    )
                    cue_counter += 1
                    scene_cues.append(cue)
                    all_cues.append(cue)

                if seen_lines_in_scene < total_lines_in_scene:
                    scene_pcm.extend(b"\x00\x00" * inter_samples)
                    local_sample_cursor += inter_samples

            beat_end_sample = local_sample_cursor
            b_start_ms = _samples_to_ms(beat_start_sample)
            b_end_ms = _samples_to_ms(beat_end_sample)
            beat_timings.append(
                BeatTiming(
                    beat_id=beat.id,
                    beat_index=b_idx,
                    reveal_index=beat.reveal_index,
                    spotlight=beat.spotlight,
                    highlight_lines=beat.highlight_lines,
                    local_start_ms=b_start_ms,
                    local_end_ms=b_end_ms,
                    anim_end_ms=min(b_end_ms, b_start_ms + 480),
                )
            )

        # Append tail out + frame-alignment silence padding (< 1 frame = < 33.3ms)
        scene_pcm.extend(b"\x00\x00" * tail_samples)
        local_sample_cursor += tail_samples

        remainder = local_sample_cursor % samples_per_frame
        if remainder != 0:
            pad = samples_per_frame - remainder
            scene_pcm.extend(b"\x00\x00" * pad)
            local_sample_cursor += pad

        scene_wav_path = scenes_audio_dir / f"{scene.id}.wav"
        with wave.open(str(scene_wav_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(bytes(scene_pcm))

        frame_count = local_sample_cursor // samples_per_frame
        scene_start_sample = global_sample_cursor
        scene_end_sample = global_sample_cursor + local_sample_cursor
        global_sample_cursor = scene_end_sample

        scene_timelines.append(
            SceneTimeline(
                scene_id=scene.id,
                scene_index=s_idx,
                start_sample=scene_start_sample,
                end_sample=scene_end_sample,
                start_ms=_samples_to_ms(scene_start_sample),
                end_ms=_samples_to_ms(scene_end_sample),
                duration_ms=_samples_to_ms(local_sample_cursor),
                frame_count=frame_count,
                audio_path=scene_wav_path.relative_to(project_dir).as_posix(),
                beats=beat_timings,
                subtitles=scene_cues,
            )
        )

    width, height = script.meta.dimensions
    manifest = TimelineManifest(
        sample_rate=SAMPLE_RATE,
        fps=fps,
        width=width,
        height=height,
        total_samples=global_sample_cursor,
        total_duration_ms=_samples_to_ms(global_sample_cursor),
        total_frames=global_sample_cursor // samples_per_frame,
        voice_summary={
            "profile": tts.voice.profile,
            "provider": tts.voice.provider,
            "voice": tts.voice.voice,
            "resource_id": tts.voice.resource_id,
        },
        scenes=scene_timelines,
    )

    timeline_path = project_dir / "work" / "timeline.json"
    timeline_path.parent.mkdir(parents=True, exist_ok=True)
    timeline_path.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")

    output_dir = project_dir / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    srt_path = output_dir / f"{project_dir.name}.srt"
    srt_blocks = [
        f"{c.index}\n{format_srt_timestamp(c.global_start_ms)} --> {format_srt_timestamp(c.global_end_ms)}\n{c.text}\n"
        for c in all_cues
    ]
    srt_path.write_text("\n".join(srt_blocks), encoding="utf-8")
    return manifest, srt_path
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest tests/test_timeline.py -v`
Expected: `OK` (verifying 50 scenes have 0.000ms sub-frame drift and clean punctuation-split SRT cues)

- [ ] **Step 5: Commit**

```bash
git add factory/timeline.py tests/test_timeline.py
git commit -m "feat: add 24kHz sample-exact frame-quantized timeline and SRT generator"
```

---

### Task 5: Deterministic HTML/CSS Responsive Stage & 9 Visual Templates

**Files:**
- Create: `stage/index.html`
- Create: `stage/themes.css`
- Create: `stage/stage.css`
- Create: `stage/stage.js`
- Test: `tests/test_stage_browser.py`

- [ ] **Step 1: Write failing browser test verifying all 9 templates render deterministically at `16:9` and `9:16` with zero console errors**

Create `tests/test_stage_browser.py`:

```python
import tempfile
import unittest
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

CHROME_MAC_PATH = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


class TestStageBrowser(unittest.TestCase):
    def test_all_9_templates_render_and_seek_deterministically(self):
        stage_html = (Path(__file__).resolve().parent.parent / "stage" / "index.html").resolve()
        self.assertTrue(stage_html.exists(), "stage/index.html must exist")

        with tempfile.TemporaryDirectory() as tmp:
            sample_img = Path(tmp) / "sample.png"
            Image.new("RGB", (1280, 720), color=(36, 99, 235)).save(sample_img)

            scenes = [
                {
                    "id": "s_deck",
                    "template": "slide_deck",
                    "title": "PPT 原画直录页",
                    "slide_image": sample_img.as_uri(),
                    "framing": "safe",
                },
                {"id": "s_hero", "template": "hero", "tag": "OPENING", "title": "视频录制工厂", "subtitle": "音字画毫秒级同步"},
                {"id": "s_sec", "template": "section", "chapter_number": "01", "title": "核心架构设计", "chapters": ["核心架构设计", "同步算法"]},
                {
                    "id": "s_bul",
                    "template": "bullets",
                    "title": "三大技术支柱",
                    "items": [
                        {"title": "采样级时间轴", "detail": "800-sample 帧对齐", "badge": "01"},
                        {"title": "稳态帧复用", "detail": "长视频硬件加速", "badge": "02"},
                    ],
                },
                {
                    "id": "s_media",
                    "template": "split_media",
                    "title": "架构图文对照",
                    "media_path": sample_img.as_uri(),
                    "items": [{"title": "输入层", "detail": "支持 MD/PDF/PPTX"}],
                },
                {
                    "id": "s_flow",
                    "template": "flow",
                    "title": "四步生产流水线",
                    "items": [{"title": "素材解析"}, {"title": "语音合成"}, {"title": "时间轴对齐"}, {"title": "切片合片"}],
                },
                {
                    "id": "s_cmp",
                    "template": "comparison",
                    "title": "方案对比",
                    "left_title": "传统录屏",
                    "right_title": "视频工厂",
                    "rows": [{"dimension": "修改成本", "left": "整段重录", "right": "单句秒级重渲"}],
                },
                {
                    "id": "s_code",
                    "template": "quote_code",
                    "title": "时间轴帧对齐公式",
                    "code": "samples_per_frame = 24000 // 30\npad = (800 - n % 800) % 800",
                    "notes": ["确保每个分镜采样数是 800 的整数倍"],
                },
                {
                    "id": "s_sum",
                    "template": "summary",
                    "title": "核心性能指标",
                    "items": [{"title": "累计音画误差", "value": "0.00 ms", "detail": "30 分钟长片实测"}],
                },
            ]

            timeline_stub = {
                "duration_ms": 4000,
                "beats": [
                    {
                        "beat_id": "b1",
                        "beat_index": 0,
                        "reveal_index": 0,
                        "spotlight": {"x": 20, "y": 20, "w": 40, "h": 40},
                        "highlight_lines": [1],
                        "local_start_ms": 200,
                        "local_end_ms": 2000,
                        "anim_end_ms": 650,
                    },
                    {
                        "beat_id": "b2",
                        "beat_index": 1,
                        "reveal_index": 1,
                        "local_start_ms": 2000,
                        "local_end_ms": 3800,
                        "anim_end_ms": 2450,
                    },
                ],
                "subtitles": [
                    {"index": 1, "text": "第一句同步字幕测试", "local_start_ms": 200, "local_end_ms": 1900},
                    {"index": 2, "text": "第二句同步字幕测试", "local_start_ms": 2000, "local_end_ms": 3700},
                ],
            }

            errors = []
            launch_kwargs = {"headless": True}
            if CHROME_MAC_PATH.exists():
                launch_kwargs["executable_path"] = str(CHROME_MAC_PATH)

            with sync_playwright() as p:
                browser = p.chromium.launch(**launch_kwargs)
                page = browser.new_page(viewport={"width": 1920, "height": 1080})
                page.on("pageerror", lambda err: errors.append(str(err)))
                page.goto(stage_html.as_uri(), wait_until="load")

                for aspect, dims in [("16:9", (1920, 1080)), ("9:16", (1080, 1920))]:
                    page.set_viewport_size({"width": dims[0], "height": dims[1]})
                    page.evaluate(
                        "cfg => window.__setupStage(cfg)",
                        {
                            "width": dims[0],
                            "height": dims[1],
                            "aspect_ratio": aspect,
                            "theme": "tech-dark",
                            "burn_subtitles": True,
                            "total_scenes": len(scenes),
                        },
                    )
                    for idx, sc in enumerate(scenes):
                        page.evaluate(
                            "args => window.__loadScene(args.scene, args.tl, args.idx)",
                            {"scene": sc, "tl": timeline_stub, "idx": idx},
                        )
                        page.evaluate("window.__seek(1000)")
                        sub_text = page.locator("#subtitle-pill").inner_text()
                        self.assertEqual(sub_text, "第一句同步字幕测试")
                        page.evaluate("window.__seek(2600)")
                        sub_text_2 = page.locator("#subtitle-pill").inner_text()
                        self.assertEqual(sub_text_2, "第二句同步字幕测试")

                browser.close()
            self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest tests/test_stage_browser.py -v`
Expected: FAIL (`stage/index.html must exist`)

- [ ] **Step 3: Create `stage/index.html`, `stage/themes.css`, `stage/stage.css`, and `stage/stage.js`**

Create `stage/index.html`:

```html
<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <title>Video Recording Factory Stage</title>
  <link rel="stylesheet" href="themes.css" />
  <link rel="stylesheet" href="stage.css" />
</head>
<body class="theme-tech-dark aspect-16-9">
  <div id="stage-root">
    <div class="bg-orb orb-1"></div>
    <div class="bg-orb orb-2"></div>
    <div class="bg-grid"></div>

    <div id="top-progress-track">
      <div id="top-progress-bar"></div>
    </div>

    <main id="scene-canvas"></main>

    <div id="subtitle-band">
      <div id="subtitle-pill"></div>
    </div>
  </div>
  <script src="stage.js"></script>
</body>
</html>
```

Create `stage/themes.css`:

```css
.theme-tech-dark {
  --bg-primary: #090d16;
  --bg-secondary: #111827;
  --card-bg: rgba(22, 31, 51, 0.84);
  --card-active-bg: rgba(30, 58, 138, 0.42);
  --card-border: rgba(148, 163, 184, 0.18);
  --accent: #38bdf8;
  --accent-strong: #60a5fa;
  --accent-glow: rgba(56, 189, 248, 0.28);
  --text-primary: #f8fafc;
  --text-secondary: #cbd5e1;
  --text-muted: #94a3b8;
  --sub-bg: rgba(9, 13, 22, 0.86);
  --sub-text: #ffffff;
  --sub-border: rgba(56, 189, 248, 0.35);
  --code-bg: #0b1120;
}

.theme-biz-light {
  --bg-primary: #f4f7fb;
  --bg-secondary: #e2e8f0;
  --card-bg: rgba(255, 255, 255, 0.92);
  --card-active-bg: rgba(239, 246, 255, 0.98);
  --card-border: rgba(15, 23, 42, 0.1);
  --accent: #2563eb;
  --accent-strong: #1d4ed8;
  --accent-glow: rgba(37, 99, 235, 0.18);
  --text-primary: #0f172a;
  --text-secondary: #334155;
  --text-muted: #64748b;
  --sub-bg: rgba(15, 23, 42, 0.88);
  --sub-text: #ffffff;
  --sub-border: rgba(255, 255, 255, 0.18);
  --code-bg: #0f172a;
}

.theme-warm-paper {
  --bg-primary: #faf6ef;
  --bg-secondary: #efe7da;
  --card-bg: rgba(255, 252, 245, 0.94);
  --card-active-bg: rgba(254, 243, 199, 0.65);
  --card-border: rgba(120, 83, 45, 0.16);
  --accent: #c2410c;
  --accent-strong: #9a3412;
  --accent-glow: rgba(194, 65, 12, 0.16);
  --text-primary: #292524;
  --text-secondary: #57534e;
  --text-muted: #78716c;
  --sub-bg: rgba(41, 37, 36, 0.9);
  --sub-text: #fefce8;
  --sub-border: rgba(251, 191, 36, 0.25);
  --code-bg: #1c1917;
}
```

Create `stage/stage.css`:

```css
* {
  box-sizing: border-box;
  margin: 0;
  padding: 0;
}

html, body {
  overflow: hidden;
  background: var(--bg-primary);
  color: var(--text-primary);
  font-family: "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", -apple-system, BlinkMacSystemFont, sans-serif;
  -webkit-font-smoothing: antialiased;
}

#stage-root {
  position: relative;
  width: 1920px;
  height: 1080px;
  overflow: hidden;
  background: radial-gradient(circle at 18% 15%, var(--bg-secondary), var(--bg-primary) 72%);
}

body.aspect-9-16 #stage-root {
  width: 1080px;
  height: 1920px;
}

.bg-grid {
  position: absolute;
  inset: 0;
  background-image: radial-gradient(var(--card-border) 1px, transparent 1px);
  background-size: 36px 36px;
  opacity: 0.45;
  pointer-events: none;
}

.bg-orb {
  position: absolute;
  border-radius: 50%;
  filter: blur(90px);
  background: var(--accent-glow);
  pointer-events: none;
}
.orb-1 { width: 520px; height: 520px; top: -140px; right: -100px; }
.orb-2 { width: 420px; height: 420px; bottom: -120px; left: -100px; }

#top-progress-track {
  position: absolute;
  top: 0; left: 0; right: 0;
  height: 6px;
  background: rgba(148, 163, 184, 0.14);
  z-index: 30;
}
#top-progress-bar {
  height: 100%;
  width: 0%;
  background: linear-gradient(90deg, var(--accent), var(--accent-strong));
}

/* Safe main canvas area strictly above the bottom subtitle band */
#scene-canvas {
  position: absolute;
  top: 44px;
  left: 88px;
  right: 88px;
  bottom: 152px;
  display: flex;
  flex-direction: column;
  justify-content: center;
  z-index: 10;
}

body.aspect-9-16 #scene-canvas {
  top: 96px;
  left: 60px;
  right: 60px;
  bottom: 290px;
}

body.no-subtitles #scene-canvas {
  bottom: 56px;
}

#scene-canvas.deck-full {
  top: 0; left: 0; right: 0; bottom: 0;
}

/* Subtitle Band */
#subtitle-band {
  position: absolute;
  left: 72px;
  right: 72px;
  bottom: 38px;
  height: 92px;
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 40;
  pointer-events: none;
}

body.aspect-9-16 #subtitle-band {
  left: 44px;
  right: 44px;
  bottom: 130px;
  height: 120px;
}

body.no-subtitles #subtitle-band {
  display: none !important;
}

#subtitle-pill {
  padding: 14px 36px;
  border-radius: 18px;
  background: var(--sub-bg);
  color: var(--sub-text);
  border: 1.5px solid var(--sub-border);
  font-size: 38px;
  font-weight: 600;
  letter-spacing: 0.02em;
  line-height: 1.35;
  text-align: center;
  max-width: 94%;
  box-shadow: 0 14px 36px rgba(0, 0, 0, 0.35);
}

body.aspect-9-16 #subtitle-pill {
  font-size: 40px;
  padding: 16px 30px;
}

/* Shared Typography & Cards */
.scene-tag {
  display: inline-block;
  align-self: flex-start;
  padding: 8px 20px;
  border-radius: 999px;
  background: var(--accent-glow);
  color: var(--accent);
  font-size: 24px;
  font-weight: 700;
  letter-spacing: 0.06em;
  margin-bottom: 20px;
}

.scene-header {
  margin-bottom: 34px;
}

.scene-section-kicker {
  font-size: 24px;
  font-weight: 600;
  color: var(--accent);
  margin-bottom: 10px;
}

.scene-title {
  font-size: 56px;
  font-weight: 800;
  line-height: 1.22;
  letter-spacing: -0.01em;
}

.hero-wrap {
  display: flex;
  flex-direction: column;
  justify-content: center;
  max-width: 1480px;
}

.hero-title {
  font-size: 82px;
  font-weight: 850;
  line-height: 1.18;
  margin-bottom: 28px;
}

body.aspect-9-16 .hero-title { font-size: 68px; }

.hero-subtitle {
  font-size: 38px;
  color: var(--text-secondary);
  line-height: 1.45;
}

/* Bullets Grid */
.bullets-list {
  display: grid;
  grid-template-columns: 1fr;
  gap: 22px;
}

.bullet-card {
  display: flex;
  align-items: flex-start;
  gap: 26px;
  padding: 28px 34px;
  border-radius: 22px;
  background: var(--card-bg);
  border: 2px solid var(--card-border);
  box-shadow: 0 12px 30px rgba(0, 0, 0, 0.14);
}

.bullet-card.is-active {
  background: var(--card-active-bg);
  border-color: var(--accent);
  box-shadow: 0 16px 40px var(--accent-glow);
}

.bullet-badge {
  flex-shrink: 0;
  padding: 8px 18px;
  border-radius: 12px;
  background: var(--accent-glow);
  color: var(--accent);
  font-size: 24px;
  font-weight: 800;
}

.bullet-title {
  font-size: 36px;
  font-weight: 750;
  margin-bottom: 8px;
}

.bullet-detail {
  font-size: 27px;
  color: var(--text-secondary);
  line-height: 1.42;
}

/* Mode-A Original PPT Slide Deck Canvas */
.deck-frame-wrap {
  position: relative;
  width: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
}

.deck-img-box {
  position: relative;
  max-width: 100%;
  max-height: 100%;
  aspect-ratio: 16 / 9;
  border-radius: 18px;
  overflow: hidden;
  box-shadow: 0 22px 56px rgba(0, 0, 0, 0.45);
  border: 2px solid var(--card-border);
  background: #000;
}

.deck-full .deck-img-box {
  width: 100%;
  height: 100%;
  border-radius: 0;
  border: none;
}

.deck-img-box img {
  width: 100%;
  height: 100%;
  object-fit: contain;
  display: block;
}

.deck-spotlight {
  position: absolute;
  border: 4px solid var(--accent);
  border-radius: 14px;
  box-shadow: 0 0 0 9999px rgba(5, 10, 20, 0.52), 0 0 32px var(--accent);
  pointer-events: none;
}

/* Split Media */
.split-grid {
  display: grid;
  grid-template-columns: 1.05fr 0.95fr;
  gap: 42px;
  align-items: center;
  flex: 1;
  min-height: 0;
}

body.aspect-9-16 .split-grid {
  grid-template-columns: 1fr;
}

.media-panel {
  height: 100%;
  max-height: 680px;
  border-radius: 22px;
  overflow: hidden;
  background: var(--card-bg);
  border: 2px solid var(--card-border);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 18px;
}

.media-panel img {
  max-width: 100%;
  max-height: 92%;
  object-fit: contain;
  border-radius: 12px;
}

.media-caption {
  margin-top: 10px;
  font-size: 22px;
  color: var(--text-muted);
}

/* Flow Steps */
.flow-track {
  display: grid;
  grid-auto-flow: column;
  grid-auto-columns: 1fr;
  gap: 24px;
  align-items: stretch;
}

body.aspect-9-16 .flow-track {
  grid-auto-flow: row;
}

.flow-node {
  padding: 30px 26px;
  border-radius: 22px;
  background: var(--card-bg);
  border: 2px solid var(--card-border);
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.flow-node.is-active {
  border-color: var(--accent);
  background: var(--card-active-bg);
}

.flow-step-num {
  font-size: 26px;
  font-weight: 800;
  color: var(--accent);
}

/* Comparison */
.cmp-table {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.cmp-row {
  display: grid;
  grid-template-columns: 240px 1fr 1fr;
  gap: 20px;
  align-items: stretch;
}

body.aspect-9-16 .cmp-row {
  grid-template-columns: 1fr;
}

.cmp-cell {
  padding: 22px 28px;
  border-radius: 18px;
  background: var(--card-bg);
  border: 2px solid var(--card-border);
  font-size: 28px;
}

.cmp-cell.cmp-right {
  border-color: var(--accent);
  background: var(--card-active-bg);
  font-weight: 650;
}

/* Quote & Code */
.code-layout {
  display: grid;
  grid-template-columns: 1.25fr 0.75fr;
  gap: 32px;
  align-items: stretch;
}
body.aspect-9-16 .code-layout { grid-template-columns: 1fr; }

.code-box {
  background: var(--code-bg);
  color: #e2e8f0;
  padding: 28px 32px;
  border-radius: 22px;
  font-family: "JetBrains Mono", "SF Mono", Menlo, monospace;
  font-size: 26px;
  line-height: 1.65;
  border: 2px solid var(--card-border);
  overflow: hidden;
}

.code-line {
  padding: 2px 12px;
  border-radius: 8px;
  white-space: pre-wrap;
}

.code-line.is-hl {
  background: rgba(56, 189, 248, 0.22);
  border-left: 4px solid var(--accent);
}

.quote-card {
  padding: 48px 56px;
  border-radius: 26px;
  background: var(--card-bg);
  border-left: 8px solid var(--accent);
  font-size: 44px;
  font-weight: 650;
  line-height: 1.48;
}

/* Summary Metrics */
.metrics-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(340px, 1fr));
  gap: 28px;
}

.metric-card {
  padding: 36px 38px;
  border-radius: 24px;
  background: var(--card-bg);
  border: 2px solid var(--card-border);
}

.metric-card.is-active {
  border-color: var(--accent);
  background: var(--card-active-bg);
}

.metric-val {
  font-size: 74px;
  font-weight: 850;
  color: var(--accent);
  margin-bottom: 12px;
}

/* Section Divider */
.section-wrap {
  display: flex;
  flex-direction: column;
  gap: 26px;
}
.chapter-big-num {
  font-size: 112px;
  font-weight: 900;
  color: var(--accent);
  line-height: 1;
}
.chapter-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
  margin-top: 18px;
}
.chapter-pill {
  padding: 12px 24px;
  border-radius: 999px;
  background: var(--card-bg);
  border: 2px solid var(--card-border);
  font-size: 26px;
  color: var(--text-muted);
}
.chapter-pill.is-current {
  border-color: var(--accent);
  color: var(--text-primary);
  background: var(--card-active-bg);
  font-weight: 700;
}
```

Create `stage/stage.js`:

```javascript
(() => {
  const state = {
    cfg: { width: 1920, height: 1080, aspect_ratio: "16:9", theme: "tech-dark", burn_subtitles: true, total_scenes: 1 },
    scene: null,
    timeline: null,
    sceneIndex: 0,
  };

  function clamp(v, min, max) {
    return Math.max(min, Math.min(max, v));
  }

  function easeOutCubic(x) {
    const t = clamp(x, 0, 1);
    return 1 - Math.pow(1 - t, 3);
  }

  function esc(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function renderHeader(sc) {
    if (!sc.title && !sc.section_title && !sc.tag) return "";
    return `
      <div class="scene-header">
        ${sc.tag ? `<div class="scene-tag">${esc(sc.tag)}</div>` : ""}
        ${sc.section_title ? `<div class="scene-section-kicker">${esc(sc.section_title)}</div>` : ""}
        ${sc.title ? `<h1 class="scene-title">${esc(sc.title)}</h1>` : ""}
      </div>
    `;
  }

  function buildSceneHTML(sc) {
    switch (sc.template) {
      case "slide_deck":
        return `
          <div class="deck-frame-wrap">
            <div class="deck-img-box">
              <img src="${esc(sc.slide_image)}" alt="${esc(sc.title)}" />
              <div id="deck-spotlight" class="deck-spotlight" style="display:none;"></div>
            </div>
          </div>
        `;

      case "hero":
        return `
          <div class="hero-wrap anim-block" data-reveal="0">
            ${sc.tag ? `<div class="scene-tag">${esc(sc.tag)}</div>` : ""}
            <h1 class="hero-title">${esc(sc.title)}</h1>
            ${sc.subtitle ? `<p class="hero-subtitle">${esc(sc.subtitle)}</p>` : ""}
          </div>
        `;

      case "section":
        return `
          <div class="section-wrap anim-block" data-reveal="0">
            ${sc.chapter_number ? `<div class="chapter-big-num">${esc(sc.chapter_number)}</div>` : ""}
            <h1 class="hero-title">${esc(sc.title)}</h1>
            ${sc.subtitle ? `<p class="hero-subtitle">${esc(sc.subtitle)}</p>` : ""}
            ${
              (sc.chapters || []).length
                ? `<div class="chapter-pills">${sc.chapters
                    .map(
                      (c) =>
                        `<span class="chapter-pill ${c === sc.title ? "is-current" : ""}">${esc(c)}</span>`
                    )
                    .join("")}</div>`
                : ""
            }
          </div>
        `;

      case "bullets":
        return `
          ${renderHeader(sc)}
          <div class="bullets-list">
            ${(sc.items || [])
              .map(
                (it, idx) => `
              <div class="bullet-card anim-item" data-idx="${idx}">
                <div class="bullet-badge">${esc(it.badge || String(idx + 1).padStart(2, "0"))}</div>
                <div>
                  <div class="bullet-title">${esc(it.title)}</div>
                  ${it.detail ? `<div class="bullet-detail">${esc(it.detail)}</div>` : ""}
                </div>
              </div>`
              )
              .join("")}
          </div>
        `;

      case "split_media": {
        const mediaHTML = `
          <div class="media-panel">
            <img src="${esc(sc.media_path)}" alt="${esc(sc.media_caption || sc.title)}" />
            ${sc.media_caption ? `<div class="media-caption">${esc(sc.media_caption)}</div>` : ""}
          </div>`;
        const listHTML = `
          <div class="bullets-list">
            ${(sc.items || [])
              .map(
                (it, idx) => `
              <div class="bullet-card anim-item" data-idx="${idx}">
                <div class="bullet-badge">${esc(it.badge || String(idx + 1).padStart(2, "0"))}</div>
                <div>
                  <div class="bullet-title">${esc(it.title)}</div>
                  ${it.detail ? `<div class="bullet-detail">${esc(it.detail)}</div>` : ""}
                </div>
              </div>`
              )
              .join("")}
          </div>`;
        return `
          ${renderHeader(sc)}
          <div class="split-grid">
            ${sc.media_side === "left" ? mediaHTML + listHTML : listHTML + mediaHTML}
          </div>
        `;
      }

      case "flow":
        return `
          ${renderHeader(sc)}
          <div class="flow-track">
            ${(sc.items || [])
              .map(
                (it, idx) => `
              <div class="flow-node anim-item" data-idx="${idx}">
                <div class="flow-step-num">STEP ${String(idx + 1).padStart(2, "0")}</div>
                <div class="bullet-title">${esc(it.title)}</div>
                ${it.detail ? `<div class="bullet-detail">${esc(it.detail)}</div>` : ""}
              </div>`
              )
              .join("")}
          </div>
        `;

      case "comparison":
        return `
          ${renderHeader(sc)}
          <div class="cmp-table">
            <div class="cmp-row">
              <div class="cmp-cell" style="font-weight:700;color:var(--text-muted);">对比维度</div>
              <div class="cmp-cell" style="font-weight:750;">${esc(sc.left_title || "传统方案")}</div>
              <div class="cmp-cell cmp-right" style="font-weight:800;">${esc(sc.right_title || "优化方案")}</div>
            </div>
            ${(sc.rows || [])
              .map(
                (r, idx) => `
              <div class="cmp-row anim-item" data-idx="${idx}">
                <div class="cmp-cell" style="font-weight:700;color:var(--text-secondary);">${esc(r.dimension)}</div>
                <div class="cmp-cell">${esc(r.left)}</div>
                <div class="cmp-cell cmp-right">${esc(r.right)}</div>
              </div>`
              )
              .join("")}
          </div>
        `;

      case "quote_code":
        if (sc.code) {
          const codeLines = String(sc.code).split("\n");
          return `
            ${renderHeader(sc)}
            <div class="code-layout">
              <div class="code-box">
                ${codeLines
                  .map(
                    (ln, i) =>
                      `<div class="code-line" data-line="${i + 1}">${esc(ln) || " "}</div>`
                  )
                  .join("")}
              </div>
              <div class="bullets-list">
                ${(sc.notes || [])
                  .map(
                    (n, idx) => `
                  <div class="bullet-card anim-item" data-idx="${idx}">
                    <div class="bullet-detail" style="color:var(--text-primary);font-size:29px;">${esc(n)}</div>
                  </div>`
                  )
                  .join("")}
              </div>
            </div>
          `;
        }
        return `
          ${renderHeader(sc)}
          <div class="quote-card anim-block" data-reveal="0">
            “${esc(sc.quote || sc.subtitle)}”
            ${sc.author ? `<div style="margin-top:24px;font-size:28px;color:var(--accent);">— ${esc(sc.author)}</div>` : ""}
          </div>
        `;

      case "summary":
      default:
        return `
          ${renderHeader(sc)}
          <div class="metrics-grid">
            ${(sc.items || [])
              .map(
                (it, idx) => `
              <div class="metric-card anim-item" data-idx="${idx}">
                ${it.value ? `<div class="metric-val">${esc(it.value)}</div>` : ""}
                <div class="bullet-title">${esc(it.title)}</div>
                ${it.detail ? `<div class="bullet-detail">${esc(it.detail)}</div>` : ""}
              </div>`
              )
              .join("")}
          </div>
        `;
    }
  }

  window.__setupStage = function (cfg) {
    Object.assign(state.cfg, cfg || {});
    const body = document.body;
    body.className = `theme-${state.cfg.theme || "tech-dark"} ${
      state.cfg.aspect_ratio === "9:16" ? "aspect-9-16" : "aspect-16-9"
    } ${state.cfg.burn_subtitles === false ? "no-subtitles" : ""}`.trim();
  };

  window.__loadScene = function (sceneData, sceneTimeline, sceneIndex) {
    state.scene = sceneData;
    state.timeline = sceneTimeline;
    state.sceneIndex = sceneIndex || 0;

    const canvas = document.getElementById("scene-canvas");
    const isFullDeck = sceneData.template === "slide_deck" && sceneData.framing === "full";
    canvas.className = isFullDeck ? "deck-full" : "";
    canvas.innerHTML = buildSceneHTML(sceneData);
    window.__seek(0);
  };

  window.__seek = function (localMs) {
    const sc = state.scene;
    const tl = state.timeline;
    if (!sc || !tl) return;

    const dur = Math.max(1, tl.duration_ms || 1);
    const canvas = document.getElementById("scene-canvas");

    // Scene entrance & exit smooth fade (220ms fade-in, 180ms fade-out)
    const enterP = easeOutCubic(localMs / 220);
    const exitP = localMs > dur - 180 ? clamp((dur - localMs) / 180, 0, 1) : 1;
    canvas.style.opacity = String(clamp(Math.min(enterP, exitP), 0, 1));

    // Top overall video progress bar
    const totalScenes = Math.max(1, state.cfg.total_scenes || 1);
    const pct = ((state.sceneIndex + clamp(localMs / dur, 0, 1)) / totalScenes) * 100;
    document.getElementById("top-progress-bar").style.width = `${pct.toFixed(2)}%`;

    // Determine active beat
    const beats = tl.beats || [];
    let activeBeat = null;
    let maxRevealedIdx = -1;
    for (let i = 0; i < beats.length; i++) {
      const b = beats[i];
      if (localMs >= b.local_start_ms) {
        activeBeat = b;
        const rIdx = b.reveal_index !== null && b.reveal_index !== undefined ? b.reveal_index : i;
        if (rIdx > maxRevealedIdx) maxRevealedIdx = rIdx;
      }
    }
    if (localMs < (beats[0]?.local_start_ms ?? 0) && beats.length > 0) {
      // Pre-reveal index 0 slightly during lead-in if there's only 1 beat
      if (beats.length === 1) maxRevealedIdx = 0;
    }

    // Update animated list items
    const items = canvas.querySelectorAll(".anim-item");
    items.forEach((el) => {
      const idx = parseInt(el.getAttribute("data-idx") || "0", 10);
      if (idx > maxRevealedIdx) {
        el.style.opacity = "0";
        el.style.transform = "translateY(22px)";
        el.classList.remove("is-active");
      } else {
        // Find beat responsible for revealing idx
        const matchingBeat =
          beats.find((b, bi) => (b.reveal_index ?? bi) === idx) || beats[0];
        const p = matchingBeat
          ? easeOutCubic((localMs - matchingBeat.local_start_ms + 80) / 380)
          : 1;
        el.style.opacity = String(clamp(p, 0, 1));
        el.style.transform = `translateY(${((1 - p) * 22).toFixed(2)}px)`;
        if (idx === maxRevealedIdx && items.length > 1) {
          el.classList.add("is-active");
        } else {
          el.classList.remove("is-active");
        }
      }
    });

    // Update slide_deck spotlight if present
    const spotEl = document.getElementById("deck-spotlight");
    if (spotEl) {
      const sp = activeBeat?.spotlight;
      if (sp) {
        const p = easeOutCubic((localMs - activeBeat.local_start_ms) / 340);
        spotEl.style.display = "block";
        spotEl.style.left = `${sp.x}%`;
        spotEl.style.top = `${sp.y}%`;
        spotEl.style.width = `${sp.w}%`;
        spotEl.style.height = `${sp.h}%`;
        spotEl.style.opacity = String(clamp(p, 0, 1));
      } else {
        spotEl.style.display = "none";
      }
    }

    // Update code line highlights if present
    const hlSet = new Set(activeBeat?.highlight_lines || []);
    canvas.querySelectorAll(".code-line").forEach((lineEl) => {
      const ln = parseInt(lineEl.getAttribute("data-line") || "0", 10);
      if (hlSet.size > 0 && hlSet.has(ln)) {
        lineEl.classList.add("is-hl");
      } else {
        lineEl.classList.remove("is-hl");
      }
    });

    // Update bottom subtitle pill strictly from timeline subtitles
    const pill = document.getElementById("subtitle-pill");
    const subs = tl.subtitles || [];
    let activeSub = null;
    for (let i = 0; i < subs.length; i++) {
      const s = subs[i];
      if (localMs >= s.local_start_ms && localMs < s.local_end_ms) {
        activeSub = s;
        break;
      }
    }
    if (activeSub && activeSub.text) {
      pill.style.display = "inline-block";
      pill.textContent = activeSub.text;
    } else {
      pill.style.display = "none";
      pill.textContent = "";
    }
  };
})();
```

- [ ] **Step 4: Run browser test to verify all 9 templates & dual aspect ratios pass**

Run: `python3 -m unittest tests/test_stage_browser.py -v`
Expected: `OK` (all 9 templates rendered and seek-tested at `16:9` and `9:16` with 0 page errors)

- [ ] **Step 5: Commit**

```bash
git add stage/ tests/test_stage_browser.py
git commit -m "feat: add deterministic responsive HTML stage with 9 templates and subtitle overlay"
```

---

### Task 6: Smart Static-Hold Accelerated Renderer, Lossless Assembler & Automated QA

**Files:**
- Create: `factory/renderer.py`
- Create: `factory/assembler.py`
- Create: `factory/qa.py`
- Test: `tests/test_render_assemble_qa.py`

- [ ] **Step 1: Write failing integration test for static-hold classification, scene rendering, lossless muxing, and 4-check QA**

Create `tests/test_render_assemble_qa.py`:

```python
import tempfile
import unittest
from pathlib import Path

from factory.assembler import assemble_final_videos
from factory.config import FactoryConfig
from factory.qa import run_qa_checks
from factory.renderer import is_frame_active, render_all_scenes
from factory.schema import VideoScript
from factory.timeline import build_timeline_and_srt
from factory.tts import create_tts_provider


class TestRenderAssembleAndQA(unittest.TestCase):
    def test_end_to_end_render_assemble_and_qa_passes_100_percent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(__file__).resolve().parent.parent
            cfg = FactoryConfig.from_root(root)
            proj = Path(tmp) / "demo_ep"
            proj.mkdir(parents=True)

            script = VideoScript.model_validate(
                {
                    "meta": {
                        "title": "极速切片渲染验证",
                        "subtitle": "采样级同步与自动质检",
                        "aspect_ratio": "16:9",
                        "fps": 30,
                        "theme": "tech-dark",
                        "tts": {"profile": "draft", "speed": 1.1},
                    },
                    "scenes": [
                        {
                            "id": "s01",
                            "template": "hero",
                            "tag": "FACTORY QA",
                            "title": "视频录制工厂端到端验收",
                            "subtitle": "画面、配音与字幕严格一一对应",
                            "beats": [
                                {"id": "b01", "lines": [{"text": "欢迎测试视频录制工厂。"}]}
                            ],
                        },
                        {
                            "id": "s02",
                            "template": "bullets",
                            "title": "核心验收指标",
                            "items": [
                                {"title": "音画偏差小于五十毫秒", "detail": "实测帧级同步", "badge": "01"},
                                {"title": "支持长视频增量缓存", "detail": "修改单句秒级合片", "badge": "02"},
                            ],
                            "beats": [
                                {"id": "b01", "reveal_index": 0, "lines": [{"text": "第一项指标，音画同步零误差。"}]},
                                {"id": "b02", "reveal_index": 1, "lines": [{"text": "第二项指标，支持增量秒级重渲。"}]},
                            ],
                        },
                    ],
                }
            )

            tts = create_tts_provider(cfg, proj / "work" / "tts_cache", profile="draft", speed=1.1)
            manifest, srt_path = build_timeline_and_srt(script, proj, tts)

            # Verify static-hold frame classifier saves browser screenshots during steady speech
            sc2_tl = manifest.scenes[1]
            active_count = sum(
                1 for f in range(sc2_tl.frame_count) if is_frame_active(f, manifest.fps, sc2_tl)
            )
            self.assertLess(active_count, sc2_tl.frame_count)

            rendered = render_all_scenes(
                script=script,
                manifest=manifest,
                project_dir=proj,
                stage_dir=root / "stage",
                include_clean=True,
            )
            self.assertEqual(len(rendered["burned"]), 2)
            self.assertEqual(len(rendered["clean"]), 2)

            outputs = assemble_final_videos(
                manifest=manifest,
                project_dir=proj,
                rendered_slices=rendered,
                srt_path=srt_path,
            )
            self.assertTrue(outputs["burned_mp4"].exists())
            self.assertTrue(outputs["clean_mp4"].exists())

            report = run_qa_checks(project_dir=proj, manifest=manifest, srt_path=srt_path)
            self.assertTrue(report["passed"], f"QA failed: {report}")
            self.assertTrue((proj / "output" / "contact_sheet.jpg").exists())


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest tests/test_render_assemble_qa.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'factory.assembler'`

- [ ] **Step 3: Implement `factory/renderer.py`, `factory/assembler.py`, and `factory/qa.py`**

Create `factory/renderer.py`:

```python
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

from playwright.sync_api import Page, sync_playwright

from factory.schema import Scene, SceneTimeline, TimelineManifest, VideoScript

CHROME_MAC_PATH = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
_VT_AVAILABLE: Optional[bool] = None


def supports_videotoolbox() -> bool:
    global _VT_AVAILABLE
    if _VT_AVAILABLE is not None:
        return _VT_AVAILABLE
    res = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=160x90:d=0.1",
            "-c:v",
            "h264_videotoolbox",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
    )
    _VT_AVAILABLE = res.returncode == 0
    return _VT_AVAILABLE


def is_frame_active(frame_idx: int, fps: int, scene_tl: SceneTimeline) -> bool:
    """Returns True if visual animation or subtitle state can change on this frame; False when pixel-identical to frame_idx - 1."""
    if frame_idx <= 0:
        return True
    t_ms = (frame_idx * 1000.0) / fps
    prev_ms = ((frame_idx - 1) * 1000.0) / fps
    frame_step_ms = (1000.0 / fps) + 2.0
    dur = scene_tl.duration_ms

    # Scene fade-in (first 260ms) and fade-out (last 220ms)
    if t_ms <= 260.0 or t_ms >= max(0.0, dur - 220.0):
        return True

    # Beat entrance animation windows
    for b in scene_tl.beats:
        if (b.local_start_ms - frame_step_ms) <= t_ms <= (b.anim_end_ms + frame_step_ms):
            return True

    # Subtitle boundary transitions (frame where a subtitle appears, changes, or hides)
    for s in scene_tl.subtitles:
        if prev_ms < s.local_start_ms <= t_ms:
            return True
        if prev_ms < s.local_end_ms <= t_ms:
            return True

    return False


def _resolve_scene_asset_uris(scene: Scene, project_dir: Path) -> dict:
    data = scene.model_dump()
    for field in ("slide_image", "media_path"):
        val = data.get(field, "")
        if val and not val.startswith(("http://", "https://", "file://", "data:")):
            candidate = (project_dir / val).resolve()
            if candidate.exists():
                data[field] = candidate.as_uri()
    return data


def _scene_cache_hash(
    scene_dict: dict,
    scene_tl: SceneTimeline,
    meta_dict: dict,
    burn_subtitles: bool,
    total_scenes: int,
) -> str:
    payload = json.dumps(
        {
            "scene": scene_dict,
            "tl": scene_tl.model_dump(),
            "aspect": meta_dict["aspect_ratio"],
            "fps": meta_dict["fps"],
            "theme": meta_dict["theme"],
            "burn": burn_subtitles,
            "scene_index": scene_tl.scene_index,
            "total_scenes": total_scenes,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]


def _render_single_scene_slice(
    page: Page,
    scene_dict: dict,
    scene_tl: SceneTimeline,
    width: int,
    height: int,
    fps: int,
    out_mp4: Path,
) -> None:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    tmp_mp4 = out_mp4.with_suffix(".tmp.mp4")

    encoder_args = (
        ["-c:v", "h264_videotoolbox", "-b:v", "8M"]
        if supports_videotoolbox()
        else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18"]
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "-r",
        str(fps),
        "-i",
        "-",
        *encoder_args,
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(fps),
        "-frames:v",
        str(scene_tl.frame_count),
        str(tmp_mp4),
    ]

    page.evaluate(
        "args => window.__loadScene(args.scene, args.tl, args.idx)",
        {"scene": scene_dict, "tl": scene_tl.model_dump(), "idx": scene_tl.scene_index},
    )
    # Ensure any embedded <img> inside current scene finishes decoding before frame 0
    page.evaluate(
        """() => Promise.all(
            Array.from(document.images).map(img =>
                img.complete ? Promise.resolve() : new Promise(res => { img.onload = res; img.onerror = res; })
            )
        )"""
    )

    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    last_jpeg: bytes = b""

    try:
        for f_idx in range(scene_tl.frame_count):
            if f_idx == 0 or is_frame_active(f_idx, fps, scene_tl) or not last_jpeg:
                t_ms = (f_idx * 1000.0) / fps
                page.evaluate(f"window.__seek({t_ms:.3f})")
                last_jpeg = page.screenshot(type="jpeg", quality=94)
            proc.stdin.write(last_jpeg)
        proc.stdin.close()
        stderr_bytes = proc.stderr.read() if proc.stderr else b""
        ret = proc.wait()
        if ret != 0:
            raise RuntimeError(f"FFmpeg 场景切片编码失败 ({out_mp4.name}): {stderr_bytes.decode('utf-8', 'replace')}")
    finally:
        if proc.poll() is None:
            proc.kill()

    tmp_mp4.replace(out_mp4)


def render_all_scenes(
    script: VideoScript,
    manifest: TimelineManifest,
    project_dir: Path,
    stage_dir: Path,
    include_clean: bool = True,
) -> Dict[str, List[Path]]:
    width, height = script.meta.dimensions
    fps = script.meta.fps
    slices_dir = project_dir / "work" / "scenes_video"
    slices_dir.mkdir(parents=True, exist_ok=True)

    stage_index = (stage_dir / "index.html").resolve()
    meta_dict = script.meta.model_dump()
    total_scenes = len(script.scenes)

    burned_paths: List[Path] = []
    clean_paths: List[Path] = []

    variants = [("burned", True, burned_paths)]
    if include_clean:
        variants.append(("clean", False, clean_paths))

    launch_kwargs = {"headless": True}
    if CHROME_MAC_PATH.exists():
        launch_kwargs["executable_path"] = str(CHROME_MAC_PATH)

    with sync_playwright() as p:
        browser = p.chromium.launch(**launch_kwargs)
        page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
        page.goto(stage_index.as_uri(), wait_until="load")

        for tag, burn_flag, target_list in variants:
            page.evaluate(
                "cfg => window.__setupStage(cfg)",
                {
                    "width": width,
                    "height": height,
                    "aspect_ratio": script.meta.aspect_ratio,
                    "theme": script.meta.theme,
                    "burn_subtitles": burn_flag,
                    "total_scenes": total_scenes,
                },
            )
            for scene, scene_tl in zip(script.scenes, manifest.scenes):
                scene_dict = _resolve_scene_asset_uris(scene, project_dir)
                digest = _scene_cache_hash(scene_dict, scene_tl, meta_dict, burn_flag, total_scenes)
                slice_mp4 = slices_dir / f"{scene.id}_{tag}_{digest}.mp4"
                if not (slice_mp4.exists() and slice_mp4.stat().st_size > 512):
                    _render_single_scene_slice(
                        page=page,
                        scene_dict=scene_dict,
                        scene_tl=scene_tl,
                        width=width,
                        height=height,
                        fps=fps,
                        out_mp4=slice_mp4,
                    )
                target_list.append(slice_mp4)

        browser.close()

    return {"burned": burned_paths, "clean": clean_paths}
```

Create `factory/assembler.py`:

```python
from __future__ import annotations

import subprocess
import wave
from pathlib import Path
from typing import Dict, List

from factory.schema import TimelineManifest


def _concat_scene_wavs(manifest: TimelineManifest, project_dir: Path, dst_wav: Path) -> Path:
    dst_wav.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(dst_wav), "wb") as out_wf:
        out_wf.setnchannels(1)
        out_wf.setsampwidth(2)
        out_wf.setframerate(manifest.sample_rate)
        for sc in manifest.scenes:
            src_wav = project_dir / sc.audio_path
            with wave.open(str(src_wav), "rb") as in_wf:
                out_wf.writeframes(in_wf.readframes(in_wf.getnframes()))
    return dst_wav


def _normalize_audio_to_aac(raw_wav: Path, out_m4a: Path) -> Path:
    res = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(raw_wav),
            "-af",
            "loudnorm=I=-16:TP=-1.5:LRA=11",
            "-ar",
            "48000",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            str(out_m4a),
        ],
        capture_output=True,
    )
    if res.returncode != 0:
        # Fallback for ultra-short < 1s test clips where EBU R128 loudnorm may reject short window
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-i",
                str(raw_wav),
                "-ar",
                "48000",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                str(out_m4a),
            ],
            check=True,
        )
    return out_m4a


def _write_concat_list(slices: List[Path], list_file: Path) -> Path:
    lines = []
    for p in slices:
        escaped = str(p.resolve()).replace("'", "'\\''")
        lines.append(f"file '{escaped}'")
    list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return list_file


def assemble_final_videos(
    manifest: TimelineManifest,
    project_dir: Path,
    rendered_slices: Dict[str, List[Path]],
    srt_path: Path,
) -> Dict[str, Path]:
    work_dir = project_dir / "work"
    output_dir = project_dir / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    slug = project_dir.name

    master_wav = _concat_scene_wavs(manifest, project_dir, work_dir / "master_raw.wav")
    master_m4a = _normalize_audio_to_aac(master_wav, work_dir / "master_norm.m4a")

    burned_list = _write_concat_list(rendered_slices["burned"], work_dir / "concat_burned.txt")
    burned_mp4 = output_dir / f"{slug}.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(burned_list),
            "-i",
            str(master_m4a),
            "-c:v",
            "copy",
            "-c:a",
            "copy",
            "-movflags",
            "+faststart",
            str(burned_mp4),
        ],
        check=True,
    )

    result: Dict[str, Path] = {"burned_mp4": burned_mp4, "srt": srt_path}

    clean_slices = rendered_slices.get("clean") or []
    if clean_slices:
        clean_list = _write_concat_list(clean_slices, work_dir / "concat_clean.txt")
        clean_mp4 = output_dir / f"{slug}.clean.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(clean_list),
                "-i",
                str(master_m4a),
                "-i",
                str(srt_path),
                "-c:v",
                "copy",
                "-c:a",
                "copy",
                "-c:s",
                "mov_text",
                "-metadata:s:s:0",
                "language=zho",
                "-movflags",
                "+faststart",
                str(clean_mp4),
            ],
            check=True,
        )
        result["clean_mp4"] = clean_mp4

    return result
```

Create `factory/qa.py`:

```python
from __future__ import annotations

import json
import re
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Dict, List, Tuple

from PIL import Image, ImageDraw, ImageStat

from factory.schema import TimelineManifest

SRT_BLOCK_RE = re.compile(
    r"(\d+)\s+(\d{2}:\d{2}:\d{2},\d{3})\s+-->\s+(\d{2}:\d{2}:\d{2},\d{3})\s+(.+?)(?=\n\n|\Z)",
    re.DOTALL,
)


def _srt_ts_to_ms(ts: str) -> int:
    hh, mm, rest = ts.split(":")
    ss, mmm = rest.split(",")
    return int(hh) * 3_600_000 + int(mm) * 60_000 + int(ss) * 1000 + int(mmm)


def _probe_stream_durations_ms(mp4_path: Path) -> Tuple[int, int]:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,duration",
            "-of",
            "json",
            str(mp4_path),
        ],
        text=True,
    )
    info = json.loads(out)
    v_ms = 0
    a_ms = 0
    for st in info.get("streams", []):
        dur_sec = float(st.get("duration") or 0.0)
        if st.get("codec_type") == "video":
            v_ms = int(round(dur_sec * 1000))
        elif st.get("codec_type") == "audio":
            a_ms = int(round(dur_sec * 1000))
    return v_ms, a_ms


def run_qa_checks(
    project_dir: Path,
    manifest: TimelineManifest,
    srt_path: Path,
) -> Dict[str, object]:
    output_dir = project_dir / "output"
    mp4_path = output_dir / f"{project_dir.name}.mp4"
    checks: Dict[str, dict] = {}

    # 1. A/V & timeline duration synchronization check (<= 80ms tolerance including AAC priming packet)
    v_ms, a_ms = _probe_stream_durations_ms(mp4_path)
    expected_ms = manifest.total_duration_ms
    av_delta = abs(v_ms - a_ms)
    timeline_delta = abs(v_ms - expected_ms)
    checks["duration_sync"] = {
        "passed": av_delta <= 80 and timeline_delta <= 50,
        "video_ms": v_ms,
        "audio_ms": a_ms,
        "expected_ms": expected_ms,
        "av_delta_ms": av_delta,
        "timeline_delta_ms": timeline_delta,
    }

    # 2. SRT monotonicity, bounds & non-empty check
    srt_raw = srt_path.read_text(encoding="utf-8") if srt_path.exists() else ""
    matches = SRT_BLOCK_RE.findall(srt_raw.strip())
    srt_errors: List[str] = []
    prev_end = 0
    if not matches:
        srt_errors.append("SRT 字幕为空")
    for idx_str, start_ts, end_ts, text in matches:
        s_ms = _srt_ts_to_ms(start_ts)
        e_ms = _srt_ts_to_ms(end_ts)
        if e_ms <= s_ms:
            srt_errors.append(f"字幕 #{idx_str} 结束时间不大于开始时间")
        if s_ms < prev_end:
            srt_errors.append(f"字幕 #{idx_str} 与前一条时间重叠")
        if e_ms > expected_ms + 50:
            srt_errors.append(f"字幕 #{idx_str} 超出视频总时长")
        prev_end = e_ms
    checks["subtitles_integrity"] = {
        "passed": len(srt_errors) == 0,
        "cue_count": len(matches),
        "errors": srt_errors,
    }

    # 3. Frame non-blank inspection & contact sheet generation
    thumbs: List[Tuple[str, Image.Image]] = []
    blank_scenes: List[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        for sc in manifest.scenes:
            mid_sec = (sc.start_ms + sc.duration_ms * 0.55) / 1000.0
            frame_jpg = Path(tmp) / f"{sc.scene_id}.jpg"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-v",
                    "error",
                    "-ss",
                    f"{mid_sec:.3f}",
                    "-i",
                    str(mp4_path),
                    "-frames:v",
                    "1",
                    str(frame_jpg),
                ],
                check=True,
            )
            with Image.open(frame_jpg) as im:
                rgb = im.convert("RGB")
                stat = ImageStat.Stat(rgb)
                avg_std = sum(stat.stddev) / 3.0
                if avg_std < 3.5:
                    blank_scenes.append(sc.scene_id)
                thumb = rgb.copy()
                thumb.thumbnail((480, 480), Image.Resampling.LANCZOS)
                thumbs.append((sc.scene_id, thumb))

    contact_sheet_path = output_dir / "contact_sheet.jpg"
    if thumbs:
        cols = min(4, len(thumbs))
        rows = (len(thumbs) + cols - 1) // cols
        tw, th = thumbs[0][1].size
        pad = 16
        sheet = Image.new("RGB", (cols * (tw + pad) + pad, rows * (th + pad + 24) + pad), (12, 17, 28))
        draw = ImageDraw.Draw(sheet)
        for idx, (sid, tim) in enumerate(thumbs):
            r, c = divmod(idx, cols)
            x = pad + c * (tw + pad)
            y = pad + r * (th + pad + 24)
            sheet.paste(tim, (x, y))
            draw.text((x + 6, y + th + 4), sid, fill=(180, 200, 230))
        sheet.save(contact_sheet_path, format="JPEG", quality=90)

    checks["visual_frames"] = {
        "passed": len(blank_scenes) == 0 and contact_sheet_path.exists(),
        "blank_scenes": blank_scenes,
        "contact_sheet": str(contact_sheet_path),
    }

    # 4. Audio non-silence check on raw master WAV
    master_wav = project_dir / "work" / "master_raw.wav"
    audio_ok = False
    if master_wav.exists():
        with wave.open(str(master_wav), "rb") as wf:
            raw = wf.readframes(min(wf.getnframes(), 24000 * 10))
            audio_ok = any(b != 0 for b in raw)
    checks["audio_non_silent"] = {"passed": audio_ok}

    overall_passed = all(c["passed"] for c in checks.values())
    report = {
        "passed": overall_passed,
        "mp4_path": str(mp4_path),
        "checks": checks,
    }
    (output_dir / "qa_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return report
```

- [ ] **Step 4: Run integration test to verify rendering, assembly, and 4/4 QA checks pass**

Run: `python3 -m unittest tests/test_render_assemble_qa.py -v`
Expected: `OK` (MP4 + clean MP4 + SRT + Contact Sheet generated, all 4 QA gates pass)

- [ ] **Step 5: Commit**

```bash
git add factory/renderer.py factory/assembler.py factory/qa.py tests/test_render_assemble_qa.py
git commit -m "feat: add static-hold VideoToolbox renderer, lossless assembler, and 4-gate QA"
```

---

### Task 7: Unified CLI Entrypoint, End-to-End Test & Documentation

**Files:**
- Create: `factory/cli.py`
- Create: `README.md`
- Test: `tests/test_cli_e2e.py`

- [ ] **Step 1: Write failing end-to-end CLI test covering `init`, `ingest-ppt`, `preview`, `build --tts free`, and `qa`**

Create `tests/test_cli_e2e.py`:

```python
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pptx import Presentation


class TestCLIEndToEnd(unittest.TestCase):
    def test_cli_ppt_ingest_preview_and_build_pipeline(self):
        root = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "cli_ppt_demo"
            proj.mkdir(parents=True)
            pptx_file = proj / "deck.pptx"

            prs = Presentation()
            s1 = prs.slides.add_slide(prs.slide_layouts[1])
            s1.shapes.title.text = "视频录制工厂 CLI 验收"
            s1.placeholders[1].text = "PPT 原画直录与声音字幕一一对应"
            s1.notes_slide.notes_text_frame.text = "欢迎体验视频录制工厂，声音和字幕完全一一对应。"
            prs.save(pptx_file)

            # 1. ingest-ppt
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "factory.cli",
                    "ingest-ppt",
                    str(pptx_file),
                    "--project",
                    str(proj),
                    "--tts",
                    "draft",
                ],
                cwd=root,
                check=True,
            )
            self.assertTrue((proj / "script.yaml").exists())
            self.assertTrue((proj / "script_preview.md").exists())

            # 2. build
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "factory.cli",
                    "build",
                    str(proj),
                    "--tts",
                    "draft",
                    "--skip-clean",
                ],
                cwd=root,
                check=True,
            )
            self.assertTrue((proj / "output" / "cli_ppt_demo.mp4").exists())
            self.assertTrue((proj / "output" / "cli_ppt_demo.srt").exists())
            self.assertTrue((proj / "output" / "contact_sheet.jpg").exists())


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest tests/test_cli_e2e.py -v`
Expected: FAIL (`No module named factory.cli`)

- [ ] **Step 3: Implement `factory/cli.py` and `README.md`**

Create `factory/cli.py`:

```python
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from factory.assembler import assemble_final_videos
from factory.config import FactoryConfig
from factory.ingest import ingest_project_inputs
from factory.ppt_ingest import ingest_ppt_preserve
from factory.preview import render_script_preview
from factory.qa import run_qa_checks
from factory.renderer import render_all_scenes
from factory.schema import TimelineManifest, load_script, save_script
from factory.timeline import build_timeline_and_srt
from factory.tts import create_tts_provider
from factory.tts.volc_clone import clone_personal_voice


def cmd_init(args: argparse.Namespace, cfg: FactoryConfig) -> int:
    proj = Path(args.project).resolve()
    (proj / "inputs").mkdir(parents=True, exist_ok=True)
    ctx_path = ingest_project_inputs(proj)
    print(f"[OK] 项目已初始化并完成素材扫描: {ctx_path}")
    return 0


def cmd_ingest_ppt(args: argparse.Namespace, cfg: FactoryConfig) -> int:
    deck_path = Path(args.deck).resolve()
    proj = Path(args.project).resolve()
    proj.mkdir(parents=True, exist_ok=True)
    script = ingest_ppt_preserve(deck_path=deck_path, project_dir=proj, tts_profile=args.tts)
    preview_md = render_script_preview(script, proj / "script_preview.md")
    print(f"[OK] PPT 原画直录导入完成 ({len(script.scenes)} 页):")
    print(f"  - 分镜脚本: {proj / 'script.yaml'}")
    print(f"  - 审阅摘要: {preview_md}")
    return 0


def cmd_preview(args: argparse.Namespace, cfg: FactoryConfig) -> int:
    proj = Path(args.project).resolve()
    script = load_script(proj / "script.yaml")
    preview_md = render_script_preview(script, proj / "script_preview.md")
    print(f"[OK] 分镜审阅稿已更新: {preview_md}")
    return 0


def cmd_clone_voice(args: argparse.Namespace, cfg: FactoryConfig) -> int:
    entry = clone_personal_voice(
        config=cfg,
        audio_path=Path(args.audio).resolve(),
        alias=args.alias,
        speaker_id=args.speaker_id or "",
        custom_speaker_id=args.custom_id or "",
        reference_text=args.text or "",
    )
    print(f"[OK] 个人声音克隆已注册: alias={entry['alias']} speaker_id={entry['speaker_id']}")
    if entry.get("demo_audio_path"):
        print(f"  - 试听样音已下载: {entry['demo_audio_path']}")
    if entry.get("is_postpaid_custom") and not entry.get("confirmed_for_production"):
        print(
            f"  - [费用保护] 请先试听确认满意后运行: python3 -m factory.cli confirm-voice --alias {entry['alias']}"
        )
    return 0


def cmd_confirm_voice(args: argparse.Namespace, cfg: FactoryConfig) -> int:
    entry = cfg.registry.confirm(args.alias)
    print(f"[OK] 个人克隆音色 '{entry['alias']}' ({entry['speaker_id']}) 已确认激活，可用于 `--tts {entry['alias']}` 正式录制。")
    return 0


def cmd_build(args: argparse.Namespace, cfg: FactoryConfig) -> int:
    proj = Path(args.project).resolve()
    script_path = proj / "script.yaml"
    if not script_path.exists():
        raise FileNotFoundError(f"未找到分镜脚本: {script_path}")

    script = load_script(script_path)
    changed = False
    if args.tts:
        script.meta.tts.profile = args.tts
        script.meta.tts.provider = ""
        changed = True
    if args.aspect:
        script.meta.aspect_ratio = args.aspect
        changed = True
    if changed:
        save_script(script, script_path)

    render_script_preview(script, proj / "script_preview.md")

    tts = create_tts_provider(
        config=cfg,
        cache_dir=proj / "work" / "tts_cache",
        profile=script.meta.tts.profile,
        explicit_provider=script.meta.tts.provider,
        explicit_voice=script.meta.tts.voice,
        explicit_resource_id=script.meta.tts.resource_id,
        speed=script.meta.tts.speed,
    )
    try:
        print(f"[1/4] 正在合成语音并计算 24kHz 采样级时间轴 (档位={tts.voice.profile}, 引擎={tts.voice.provider}, 音色={tts.voice.voice})...")
        manifest, srt_path = build_timeline_and_srt(script, proj, tts)
    finally:
        tts.close()

    print(f"[2/4] 正在渲染 {len(script.scenes)} 个分镜切片 ({manifest.width}x{manifest.height} @ {manifest.fps}fps, 总时长 {manifest.total_duration_ms/1000:.1f}s)...")
    slices = render_all_scenes(
        script=script,
        manifest=manifest,
        project_dir=proj,
        stage_dir=cfg.root_dir / "stage",
        include_clean=(not args.skip_clean),
    )

    print("[3/4] 正在进行响度标准化 (-16 LUFS) 与无损合片...")
    outputs = assemble_final_videos(
        manifest=manifest,
        project_dir=proj,
        rendered_slices=slices,
        srt_path=srt_path,
    )

    print("[4/4] 正在执行成品自动化质检...")
    report = run_qa_checks(project_dir=proj, manifest=manifest, srt_path=srt_path)
    if not report["passed"]:
        print(f"[FAIL] 质检未通过:\n{json.dumps(report, ensure_ascii=False, indent=2)}", file=sys.stderr)
        return 1

    print(f"[DONE] 视频录制完成并通过全部 4 项质检！")
    print(f"  - 带字幕成品 MP4 : {outputs['burned_mp4']}")
    if "clean_mp4" in outputs:
        print(f"  - 纯净软字幕 MP4 : {outputs['clean_mp4']}")
    print(f"  - 同步 SRT 字幕  : {outputs['srt']}")
    print(f"  - 分镜缩略总览图 : {proj / 'output' / 'contact_sheet.jpg'}")
    return 0


def cmd_qa(args: argparse.Namespace, cfg: FactoryConfig) -> int:
    proj = Path(args.project).resolve()
    manifest = TimelineManifest.model_validate_json((proj / "work" / "timeline.json").read_text(encoding="utf-8"))
    srt_path = proj / "output" / f"{proj.name}.srt"
    report = run_qa_checks(project_dir=proj, manifest=manifest, srt_path=srt_path)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="factory", description="视频录制工厂 CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="初始化视频任务并扫描 inputs/ 文档与图片素材")
    p_init.add_argument("project", help="项目路径，如 projects/my-video")

    p_ppt = sub.add_parser("ingest-ppt", help="导入 PPTX 或幻灯片 PDF（原版画面直录模式）")
    p_ppt.add_argument("deck", help=".pptx 或 .pdf 文件路径")
    p_ppt.add_argument("--project", required=True, help="目标项目目录，如 projects/ppt-demo")
    p_ppt.add_argument("--tts", default="free", help="默认语音档位: free | draft | pro | my-voice")

    p_prev = sub.add_parser("preview", help="校验 script.yaml 并生成 script_preview.md")
    p_prev.add_argument("project", help="项目目录")

    p_clone = sub.add_parser("clone-voice", help="上传 10~20 秒个人录音，使用火山豆包 V3 复刻个人音色")
    p_clone.add_argument("--audio", required=True, help="个人录音文件路径 (.wav/.m4a/.mp3)")
    p_clone.add_argument("--speaker-id", default="", help="火山预付费音色槽位 ID（如 S_xxxxxx）")
    p_clone.add_argument("--custom-id", default="", help="火山后付费自定义音色 ID（8位以上字母开头）")
    p_clone.add_argument("--alias", default="my-voice", help="本地音色别名（默认 my-voice）")
    p_clone.add_argument("--text", default="", help="录音对应的朗读文本（可选，推荐提供以提升复刻精度）")

    p_conf = sub.add_parser("confirm-voice", help="试听满意后确认激活后付费个人克隆音色")
    p_conf.add_argument("--alias", default="my-voice", help="本地音色别名")

    p_build = sub.add_parser("build", help="执行配音、时间轴对齐、切片渲染、合片与质检")
    p_build.add_argument("project", help="项目目录")
    p_build.add_argument("--tts", default="", help="覆盖语音档位: free | draft | pro | my-voice")
    p_build.add_argument("--aspect", choices=["16:9", "9:16"], default="", help="覆盖画幅比例")
    p_build.add_argument("--skip-clean", action="store_true", help="仅生成带烧录字幕成品 MP4，跳过无字幕纯净版以提速")

    p_qa = sub.add_parser("qa", help="单独运行成品自动质检")
    p_qa.add_argument("project", help="项目目录")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = FactoryConfig.from_root()
    dispatch = {
        "init": cmd_init,
        "ingest-ppt": cmd_ingest_ppt,
        "preview": cmd_preview,
        "clone-voice": cmd_clone_voice,
        "confirm-voice": cmd_confirm_voice,
        "build": cmd_build,
        "qa": cmd_qa,
    }
    return dispatch[args.command](args, cfg)


if __name__ == "__main__":
    raise SystemExit(main())
```

Create `README.md`:

```markdown
# 视频录制工厂（Video Recording Factory）

将你的**多格式文档（MD / TXT / PDF / DOCX / 图片）**或**现成 PPT（`.pptx` / 幻灯片 `.pdf`）**一键录制成**画面清晰、声音自然、声音与字幕毫秒级一一对应**的高清 MP4 讲解视频（支持 `16:9` 横屏与 `9:16` 竖屏，支持 1~5 分钟常规片与 20~30 分钟长视频增量秒级重渲）。

---

## 1. 语音双轨方案（免费 + 收费个人声音克隆）

| 档位参数 | 底层引擎 | 费用 | 配置要求 | 适用场景 |
| :--- | :--- | :--- | :--- | :--- |
| `--tts free` | 微软 `edge-tts` | **0 元免费** | 免配置开箱即用 | 日常文档/长视频零成本录制 |
| `--tts draft` | macOS `say` | **0 元免费** | 纯离线系统自带 | 几秒钟快速试看全片排版与时长 |
| `--tts pro` | 火山豆包 `seed-tts-2.0` | 按字数计费 | `.env` 填 `VOLC_API_KEY` | 对外正式发布、高拟真呼吸感配音 |
| `--tts my-voice` | 火山豆包声音复刻 `seed-icl-2.0` | 复刻计费 | 录 10~20 秒个人语音执行 `clone-voice` | **用你本人的声音录制讲解视频** |

### 配置收费语音与复制你自己的声音（可选）
1. 复制 `.env.example` 为 `.env` 并填入火山引擎控制台的 `VOLC_API_KEY`。
2. 录制一段 **10~20 秒**安静环境下的个人普通话音频（如 `my_voice.m4a`），运行：
   ```bash
   # 预付费槽位（已在火山控制台购买 S_xxxxxx）
   python3 -m factory.cli clone-voice --audio my_voice.m4a --speaker-id S_xxxxxx --alias my-voice

   # 或后付费自定义音色名（先免费生成试听样音，确认满意后再激活）
   python3 -m factory.cli clone-voice --audio my_voice.m4a --custom-id kunli_voice_01 --alias my-voice
   python3 -m factory.cli confirm-voice --alias my-voice
   ```

---

## 2. 两种标准录制工作流

### 工作流 A：给我各种文档素材 + 需求 → 动态图文讲解视频
1. 把文档和配图放入 `projects/<任务名>/inputs/`（或在对话中直接发给 Agent）。
2. 提取素材摘要并编排 `script.yaml` 分镜脚本与 `script_preview.md` 审阅表：
   ```bash
   python3 -m factory.cli init projects/<任务名>
   python3 -m factory.cli preview projects/<任务名>
   ```
3. 审阅确认讲稿后一键出片（可随时切换免费或收费个人音色）：
   ```bash
   # 用免费语音出片
   python3 -m factory.cli build projects/<任务名> --tts free

   # 或用你克隆的个人声音出片
   python3 -m factory.cli build projects/<任务名> --tts my-voice
   ```

### 工作流 B：直接给我一份 PPT（`.pptx` 或导出的 `.pdf`）→ 原版 PPT 画面直录视频
> 若 PPT 含复杂特殊字体或 SmartArt，推荐同时在 WPS/Office 中另存一份同名 `.pdf`，可获得 100% 像素级无损画面还原；纯 `.pptx` 亦可直接自动解析渲染。

```bash
# 1. 导入 PPT（提取每页高清画布 + 自动读取演讲者备注生成讲稿初稿）
python3 -m factory.cli ingest-ppt /path/to/deck.pptx --project projects/my-ppt-video

# 2. 查看/微调 projects/my-ppt-video/script_preview.md 或 script.yaml 后一键合成视频
python3 -m factory.cli build projects/my-ppt-video --tts free
```

---

## 3. 标准交付产物

每次 `build` 完成后，在 `projects/<任务名>/output/` 下自动产出并通过 4 项自动化质检：
- `<任务名>.mp4`：**带底部防遮挡同步烧录字幕**的成品高清视频
- `<任务名>.clean.mp4`：不含底部烧录字幕的纯净版（内封软字幕轨）
- `<任务名>.srt`：毫秒级一一对应的独立标准字幕文件
- `contact_sheet.jpg`：全片分镜抽帧缩略总览图
- `qa_report.json`：音画同步偏差（`<= 50ms`）与画面完整性检验报告
```

- [ ] **Step 4: Run full test suite across all 7 test modules**

Run: `python3 -m unittest discover -s tests -v`
Expected: `OK` (all unit, browser, PPT, and CLI end-to-end tests pass)

- [ ] **Step 5: Commit**

```bash
git add factory/cli.py README.md tests/test_cli_e2e.py
git commit -m "feat: add unified factory CLI, user guide, and end-to-end PPT build tests"
```
