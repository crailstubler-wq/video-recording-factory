# Video Recording Factory

A local deterministic AI video production studio that turns documents, articles, web pages, and `.pptx` / `.pdf` slide decks into broadcast-grade narrated videos (`3:4`, `9:16`, `16:9` @ `30fps` / `60fps`) with **24kHz sample-accurate audio-subtitle synchronization**, **AI Director co-planning**, **60fps spring-physics custom motion graphics (`code_motion`)**, **X-Ray layout self-repair**, and **12-check automated QA**.

Ships with both a **local Web Workbench** (`python3 -m factory.cli ui`) and a **headless CLI** (`python3 -m factory.cli`) sharing the exact same rendering, timeline, TTS, BGM ducking, and QA engine.

---

## Core Capabilities

### 1. Document / Article / Web URL → Editorial-Motion Explainer Videos (AI-First)
- **Interactive AI Director Co-Planning Gate (Gate 1 & 2)**: Ingests Markdown, TXT, HTML, PDF, DOCX (with automatic embedded image extraction), or public web URLs, then drafts an editable **Director Plan** (anti-intuitive hook, scene structure, light/dark mood rhythm, bespoke visual metaphor per scene, and concise spoken lines). Review, edit inline, or revise with natural-language feedback before rendering.
- **60fps Spring-Physics Sandboxed `code_motion` Engine**: After plan approval, synthesizes speech first to lock exact millisecond beat timings, then runs a **4-way parallel AI motion coder** to write deterministic 60fps Canvas 2D visual metaphors using the built-in `M` spring-physics toolkit (`M.spring`, sub-pixel `M.path`, `M.headline`, `M.boxNode`, `M.pipe`, `M.grid`, `M.docCard`, `M.callout`, 18 vector icons).
- **X-Ray Overlap & Bounds Self-Repair**: Instruments every rendered text box, pill, and card inside a shared headless browser verifier to catch text collisions, subtitle-zone intrusion, missing headlines, frozen canvases, and runtime exceptions—automatically feeding precise diagnostics back to the LLM for self-repair.
- **Multi-Aspect & Knowledge Cards**: Native `3:4` (`1080×1440`, ideal for Xiaohongshu / WeChat Channels), `9:16` (`1080×1920`), and `16:9` (`1920×1080`), plus one-click `3:4` cover + carousel card ZIP export and one-source multi-video series derivation.

### 2. Original-PPT Slide-Locked Lecture Recording
- Preserves original `.pptx` / `.pdf` slide visuals (supporting paired `.pptx` + `.pdf` imports for pixel-faithful layout plus speaker notes).
- Locks original speaker notes verbatim while optionally generating spoken narration and interactive spotlight highlight boxes for slides without notes.
- Supports per-slide native animations, smooth transitions, and live WYSIWYG preview.

### 3. Deterministic Audio, Visual Engine & Automated QA
- **24kHz Sample-Accurate Timeline**: Zero A/V drift across burned-in subtitles, standalone `.srt`, and beat-synced visual triggers.
- **Multi-Provider TTS & Voice Cloning**: Supports offline macOS `say` (`draft`), Edge TTS (`free`), local Kokoro (`local-hd`), Alibaba Qwen TTS (`qwen`), and Volcengine Doubao (`seed-tts-2.0` / `seed-tts-3.0` + `seed-icl-2.0` personal voice cloning with safety confirmation gates).
- **Broadcast Audio Mixing**: Procedural BGM presets (`minimal-doc`, `warm-piano`, `tech-pulse`) with sidechain voice ducking, transition micro-SFX, and `-16 LUFS` loudness normalization.
- **12-Check Automated QA**: Verifies A/V duration sync, SRT monotonicity, non-blank frames, full decode, non-silent audio, layout & caption safe-zone integrity, content coverage, voice consistency, source/lock integrity, fact grounding, visual pacing, and target duration drift.
- **Reusable Skills & Reference Video Reverse-Engineering**: Includes 8 built-in production Skills (`editorial-motion`, `cutaway-science`, `ppt-lecture`, `knowledge-explainer`, `editorial-science`, `social-short`, `exec-briefing`, `tech-architecture`) plus reference MP4 reverse-probing to extract color palettes, shot cadence, and reusable custom Skills.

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
# Fill in your LLM_API_KEY / LLM_BASE_URL / LLM_MODEL (and optional TTS keys) in .env
```

### Launch the Local Web Workbench

```bash
python3 -m factory.cli ui
```

Opens `http://127.0.0.1:8765` locally (bound to `127.0.0.1` only; supports `--port` and `--no-open`).

---

## CLI Workflows

### Document / Explainer Video

```bash
python3 -m factory.cli init projects/demo
python3 -m factory.cli preview projects/demo
python3 -m factory.cli build projects/demo --tts draft --skip-clean
python3 -m factory.cli qa projects/demo
```

### PPT / PDF Slide-Locked Lecture

```bash
python3 -m factory.cli ingest-ppt /path/to/deck.pptx --project projects/slides --tts draft
python3 -m factory.cli preview projects/slides
python3 -m factory.cli build projects/slides --tts draft
```

### Voice Cloning (Optional, Volcengine)

```bash
python3 -m factory.cli clone-voice --audio /path/to/voice.wav --speaker-id S_xxxxxx --alias my-voice
python3 -m factory.cli confirm-voice --alias my-voice
python3 -m factory.cli build projects/demo --tts my-voice
```

---

## Testing

```bash
python3 -m unittest discover -s tests -v
```

---

## Notes & Security
- Never commit `.env`, API credentials, or private documents under `projects/` (all ignored via `.gitignore`).
- Cloud LLM and paid TTS providers require valid credentials and active service quotas; verify script, voice choice, and provider terms before production builds.
