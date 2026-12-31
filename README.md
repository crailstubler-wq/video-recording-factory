# Video Recording Factory

A local deterministic AI-native video production studio and **Video Production Harness** that turns documents, articles, web pages, and `.pptx` / `.pdf` slide decks into broadcast-grade narrated videos (`3:4`, `9:16`, `16:9` @ `30fps` / `60fps`) with **6-archetype AI orchestration**, **4-Zone hard layout slot isolation**, **60fps spring-physics custom motion graphics (`code_motion`)**, **multi-timepoint X-Ray + independent VLM/ASR evaluation (`Video Eval V1.1`)**, and **slice-cached localized auto-repair**.

Ships with both a **local Web Workbench** (`python3 -m factory.cli ui`) and a **headless CLI** (`python3 -m factory.cli`) sharing the exact same rendering, timeline, TTS, BGM ducking, evaluation, and repair engine.

---

## Core Capabilities

### 1. Video Production Harness V1 (End-to-End AI Orchestration + Self-Healing)
- **6-Archetype AI Visual Director & Density Budgets**: Ingests Markdown, TXT, HTML, PDF, DOCX (with automatic embedded image extraction), or public web URLs, then plans a structured **Director Plan** assigning distinct visual archetypes (`hero_statement`, `stat_impact`, `flow_mechanism`, `split_contrast`, `evidence_quote`, `radial_summary`) with **zero consecutive repetition**, strict per-archetype element/label density budgets, and per-beat visual action contracts.
- **4-Zone Hard Layout Slot Isolation**: Divides the canvas into four non-overlapping zones (`Zone A` Headline 0–16%, `Zone B` Main Visual Stage 18.5–72.5%, `Zone C` Callout 74.5–82.5%, `Zone D` Subtitles 84–98%) with built-in high-impact editorial primitives (`M.heroStat`, `M.flowBand`, `M.splitStage`, `M.docCard`, `M.boxNode`, `M.pipe`, `M.grid`, `M.callout`, 18 vector icons).
- **7-Way Parallel `code_motion` + Dual-Judge Gate**: Synthesizes speech first to lock exact millisecond beat timings, writes deterministic 60fps Canvas 2D motion code in parallel waves with incremental persistence, and gates every scene through:
  1. **Multi-Timepoint X-Ray Geometry Judge**: Checks early/mid/late + beat-midpoint snapshots for text collisions, callout/shape-over-text occlusion (critical blocker >= 15%), Zone C intrusion, minimum font size (`>= 20px`), and safe-zone visual fullness;
  2. **Independent Open-Eyes VLM Art Director**: Sends rendered frames to an isolated multimodal reviewer (e.g. `qwen3.8-omni-flash`, separate from the generator LLM) to reject generic card rows or low-aesthetics layouts and auto-regenerate with concrete visual fix instructions.
- **Pre-Delivery Auto-Heal Loop (`factory/harness.py`)**: Runs `Plan → Generate → Render → Independent Eval → Localized Single-Scene Auto-Repair` automatically, preserving untouched scene slices and audio hashes via incremental caching.

### 2. Independent Deliverable Evaluation (`Video Eval V1.1`) & Surgical Repair
- **Independent Post-Render Audit (`output/eval_report.json`)**: Evaluates the actual rendered `.mp4`, `.srt`, pre-mix reference narration WAV (`work/master_raw.wav`), source manifest, and multi-timepoint audit snapshots—never trusting generator self-approval flags.
- **Four-State Checks & Deliverable State Machine**: Every check reports `PASS | FAIL | UNVERIFIED | REVIEW` (missing evidence never silently passes); deliverables track `RENDERED | TECH_VERIFIED | REVIEW_REQUIRED | ACCEPTED | REJECTED`.
- **6 Independent Dimensions (Non-Offsetting Blocker Rule)**: Evaluates `instruction_following`, `factual_accuracy`, `asset_fidelity`, `narrative_value`, `visual_motion`, and `audio_av_sync` independently (1–5 scale with mode-specific weights). Any P0 blocking failure forces `REJECTED` and cannot be offset by high scores elsewhere.
- **12 Independent Programmatic & Multimodal Checks**:
  - FFmpeg `-xerror` full decode, 16kHz audio energy & cue-by-cue waveform alignment against pre-mix reference narration, A/V sync (`<= 80ms`), SRT exact match;
  - 4fps top-82% (subtitle-excluded) low-motion cadence with reading-dwell denoising, multi-timepoint X-Ray collision detection, source & PPT lock fidelity, numeric fact grounding;
  - **Offline Native Apple Vision OCR Screen-Number Sync** (`factory/ocr.py` + `factory/eval_multimodal.py`): cross-checks prominent on-screen numbers against spoken subtitles to catch lagged animation numbers offline at zero API cost;
  - **Isolated VLM & Independent ASR (`qwen3.8-omni-flash` / OpenAI-compatible / `bl` CLI / local Whisper)**: supports both independent contact-sheet visual review and direct audio semantic transcription (`CER` + numeric accuracy -> `ASR_VERIFIED`).
- **Surgical Localized Scene Repair (`factory/eval_repair.py`)**: Pinpoints issues by `scene_id`, timestamp range, and normalized `bbox_xywh`, repairs only affected scenes (hard-capped at 2 rounds, strictly protecting locked original PPT slides), reuses untouched scene video slices and audio hashes with zero TTS re-synthesis, and re-verifies affected time windows at 2fps.
- **10-Task Benchmark & Blind AB/BA Suite (`evals/`)**: Includes a 10-task benchmark manifest across 5 categories, historical/synthetic negative regression runner, JSONL metrics ledger, and randomized blind AB/BA comparison pack generator.

### 3. Original-PPT Slide-Locked Lecture Recording & Knowledge Cards
- Preserves original `.pptx` / `.pdf` slide visuals (supporting paired `.pptx` + `.pdf` imports for pixel-faithful layout plus speaker notes) and locks speaker notes verbatim.
- Supports per-slide native animations, smooth transitions, interactive spotlight highlight boxes, one-click `3:4` cover + carousel card ZIP export, one-source multi-video series derivation, 8 built-in Skills, and reference MP4 reverse-probing.

### 4. Deterministic 24kHz Audio & Broadcast Mixing
- **24kHz Sample-Accurate Timeline**: Zero A/V drift across burned-in subtitles, standalone `.srt`, and beat-synced visual triggers.
- **Multi-Provider TTS & Voice Cloning**: Offline macOS `say` (`draft`), Edge TTS (`free`), local Kokoro (`local-hd`), Alibaba Qwen TTS (`qwen`), and Volcengine Doubao (`seed-tts-2.0` / `seed-tts-3.0` + `seed-icl-2.0` personal voice cloning with safety confirmation gates).
- **Broadcast Audio Mixing**: Procedural BGM presets (`minimal-doc`, `warm-piano`, `tech-pulse`) with sidechain voice ducking, transition micro-SFX, and `-16 LUFS` loudness normalization.

---

## Quick Start

### Prerequisites
- Python 3.10+
- `ffmpeg` and `ffprobe` in `PATH`
- Google Chrome / Chromium (Playwright)
- Node.js (used for JS syntax validation of generated `code_motion` scenes)
- Optional: LibreOffice (for direct `.pptx` rendering when no paired `.pdf` is provided)

### Installation

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
python3 -m playwright install chromium
cp .env.example .env
# Fill in your LLM_API_KEY / LLM_BASE_URL / LLM_MODEL (plus optional DASHSCOPE_API_KEY / EVAL_VLM_* / TTS keys) in .env
```

### Launch the Local Web Workbench

```bash
python3 -m factory.cli ui
```

Opens `http://127.0.0.1:8765` locally (bound to `127.0.0.1` only; supports `--port` and `--no-open`).

---

## CLI Workflows

### Full Video Production Harness (Plan → Generate → Omni Review → Render → Eval → Auto-Heal)

```bash
python3 -m factory.cli harness projects/demo --aspect 16:9 --tts draft --max-heal 1
```

### Independent Deliverable Eval, Localized Repair & Benchmark

```bash
python3 -m factory.cli eval projects/demo --use-vlm --enable-asr --json
python3 -m factory.cli eval-repair projects/demo --scene s02 --max-rounds 2 --skip-clean
python3 -m factory.cli eval-bench --list
python3 -m factory.cli eval-bench --regression
```

### Standard Document / PPT Build

```bash
python3 -m factory.cli init projects/demo
python3 -m factory.cli preview projects/demo
python3 -m factory.cli build projects/demo --tts draft --skip-clean
python3 -m factory.cli qa projects/demo

python3 -m factory.cli ingest-ppt /path/to/deck.pptx --project projects/slides --tts draft
python3 -m factory.cli build projects/slides --tts draft
```

---

## Testing

```bash
python3 -m unittest discover -s tests -v
```

---

## Notes & Security
- Never commit `.env`, API credentials, or private documents under `projects/` (all ignored via `.gitignore`).
- Cloud LLM, multimodal evaluator, and paid TTS providers require valid credentials and active service quotas; verify script, voice choice, and provider terms before production builds.
