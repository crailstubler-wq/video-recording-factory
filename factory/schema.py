from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

SAFE_SCENE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
AUDIO_SAMPLE_RATE = 24000

TemplateType = Literal[
    "slide_deck",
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
]
AspectRatioType = Literal["16:9", "9:16", "3:4"]
ThemeType = Literal["tech-dark", "biz-light", "warm-paper", "editorial-paper", "blueprint-tech", "editorial-motion"]
BgmPresetType = Literal["none", "warm-piano", "tech-pulse", "minimal-doc"]
ProductionTierType = Literal["custom", "express", "preview"]
TransitionType = Literal["fade", "push", "cover", "wipe", "zoom", "none"]
SceneTransitionType = Literal["auto", "fade", "push", "cover", "wipe", "zoom", "none"]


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
    transition: TransitionType = "fade"
    transition_ms: int = Field(default=420, ge=0, le=1500)
    bgm: BgmPresetType = "none"
    bgm_volume: float = Field(default=0.14, ge=0.0, le=0.5)
    sfx: bool = False
    target_duration_sec: Optional[int] = Field(default=None, ge=15, le=1800)
    tts: TTSOptions = Field(default_factory=TTSOptions)
    pacing: PacingOptions = Field(default_factory=PacingOptions)

    @field_validator("fps")
    @classmethod
    def validate_fps_divides_sample_rate(cls, v: int) -> int:
        if AUDIO_SAMPLE_RATE % v != 0:
            raise ValueError(
                f"不支持的帧率 fps={v}：必须能整除 {AUDIO_SAMPLE_RATE}Hz 采样率（例如 24, 25, 30, 40, 48, 50, 60）"
            )
        return v

    @property
    def dimensions(self) -> Tuple[int, int]:
        if self.aspect_ratio == "16:9":
            return (1920, 1080)
        if self.aspect_ratio == "3:4":
            return (1080, 1440)
        return (1080, 1920)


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
        return (self.tts_text.strip() or self.text).strip()


class Beat(BaseModel):
    id: str
    reveal_index: Optional[int] = None
    target: str = ""
    slide_image: str = ""
    svg_effect_index: Optional[int] = None
    spotlight: Optional[SpotlightRect] = None
    highlight_lines: List[int] = Field(default_factory=list)
    lines: List[SpokenLine] = Field(min_length=1)


def _coerce_scalar_str(v):
    if v is None:
        return ""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return f"{v:g}" if isinstance(v, float) and v.is_integer() else str(v)
    return v


class BulletItem(BaseModel):
    title: str
    detail: str = ""
    badge: str = ""
    value: str = ""
    icon: str = ""

    @field_validator("title", "detail", "badge", "value", "icon", mode="before")
    @classmethod
    def coerce_item_strings(cls, v):
        return _coerce_scalar_str(v)


class ComparisonRow(BaseModel):
    dimension: str = ""
    left: str
    right: str

    @field_validator("dimension", "left", "right", mode="before")
    @classmethod
    def coerce_row_strings(cls, v):
        return _coerce_scalar_str(v)


class EvidenceRef(BaseModel):
    source: str
    section: str = ""
    page: Optional[int] = None
    excerpt: str = ""


class Scene(BaseModel):
    id: str
    template: TemplateType
    tag: str = ""
    section_title: str = ""
    chapter_number: str = ""
    chapters: List[str] = Field(default_factory=list)
    title: str = ""
    subtitle: str = ""
    icon: str = ""
    # slide_deck fields
    slide_image: str = ""
    slide_video: str = ""
    svg_deck: str = ""
    svg_slide_index: Optional[int] = None
    svg_effect_count: int = 0
    framing: Literal["safe", "full"] = "full"
    transition: SceneTransitionType = "auto"
    transition_ms: Optional[int] = Field(default=None, ge=0, le=1500)
    # split_media fields
    media_path: str = ""
    media_caption: str = ""
    media_side: Literal["left", "right"] = "right"
    # bullets / flow / summary / metric_chart items
    items: List[BulletItem] = Field(default_factory=list)
    chart_unit: str = ""
    chart_max: Optional[float] = None
    # keyword_morph (Cinetic shared-baseline morph) fields
    morph_prefix: str = ""
    morph_from: str = ""
    morph_to: str = ""
    morph_suffix: str = ""
    # cutaway_3d (3D Studio Cutaway Explainer) fields
    cutaway_preset: str = ""
    cutaway_stage: Optional[int] = Field(default=None, ge=1, le=5)
    cutaway_spec: Optional[Dict[str, Any]] = None
    # editorial-motion (60fps Spring-Physics Minimal Infographic) fields
    motion_tone: Literal["auto", "light", "dark"] = "auto"
    motion_variant: str = ""
    motion_spec: Optional[Dict[str, Any]] = None
    motion_concept: str = ""
    motion_code: str = ""
    # comparison fields
    left_title: str = "传统方案"
    right_title: str = "优化方案"
    rows: List[ComparisonRow] = Field(default_factory=list)
    # quote_code / quote_excerpt fields
    quote: str = ""
    author: str = ""
    excerpt_source: str = ""
    excerpt_highlights: List[str] = Field(default_factory=list)
    code: str = ""
    code_lang: str = ""
    notes: List[str] = Field(default_factory=list)
    evidence: List[EvidenceRef] = Field(default_factory=list)
    beats: List[Beat] = Field(min_length=1)

    @field_validator(
        "tag",
        "section_title",
        "chapter_number",
        "title",
        "subtitle",
        "quote",
        "author",
        "excerpt_source",
        "chart_unit",
        "morph_prefix",
        "morph_from",
        "morph_to",
        "morph_suffix",
        "cutaway_preset",
        "motion_variant",
        "motion_concept",
        "motion_code",
        mode="before",
    )
    @classmethod
    def coerce_scene_strings(cls, v):
        return _coerce_scalar_str(v)

    @field_validator("id")
    @classmethod
    def validate_scene_id(cls, v: str) -> str:
        if not v or not SAFE_SCENE_ID_RE.match(v):
            raise ValueError(
                f"Scene id '{v}' 非法：必须非空且仅包含字母、数字、下划线或连字符（匹配 ^[A-Za-z0-9][A-Za-z0-9_-]*$）"
            )
        return v

    @model_validator(mode="after")
    def check_template_requirements(self) -> "Scene":
        if self.template == "slide_deck" and not self.slide_image.strip() and not self.slide_video.strip():
            raise ValueError(f"Scene '{self.id}' 使用 slide_deck 模板时必须指定 slide_image 或 slide_video")
        if self.template == "split_media" and not self.media_path.strip():
            raise ValueError(f"Scene '{self.id}' 使用 split_media 模板时必须指定 media_path")
        return self


class VideoScript(BaseModel):
    meta: ScriptMeta
    scenes: List[Scene] = Field(min_length=1)

    @model_validator(mode="after")
    def check_unique_scene_ids(self) -> "VideoScript":
        seen: set[str] = set()
        duplicates: List[str] = []
        for scene in self.scenes:
            if scene.id in seen and scene.id not in duplicates:
                duplicates.append(scene.id)
            seen.add(scene.id)
        if duplicates:
            dup_str = ", ".join(duplicates)
            raise ValueError(f"VideoScript 中存在重复的 scene.id: {dup_str}")
        return self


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
    sample_rate: int = AUDIO_SAMPLE_RATE
    fps: int = 30
    width: int = 1920
    height: int = 1080
    total_samples: int
    total_duration_ms: int
    total_frames: int
    voice_summary: Dict[str, str] = Field(default_factory=dict)
    scenes: List[SceneTimeline]


def load_script(path: Path) -> VideoScript:
    p = Path(path)
    raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    return VideoScript.model_validate(raw)


def save_script(script: VideoScript, path: Path) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    dumped = yaml.safe_dump(
        script.model_dump(exclude_defaults=False),
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    )
    p.write_text(dumped, encoding="utf-8")
