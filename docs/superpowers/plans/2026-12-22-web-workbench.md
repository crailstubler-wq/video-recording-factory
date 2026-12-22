# Local Web Workbench Implementation Plan

> **For agentic workers:** Execute task-by-task with TDD, verifying every module with `unittest` and real Playwright browser checks before committing.

**Goal:** Add a lightweight, zero-build local Flask Web Workbench (`python3 -m factory.cli ui`) on top of the existing Video Recording Factory with drag-and-drop PPT/document import, free rule-based script scaffolding, optional AI spoken-script polishing (`LLM_API_KEY` OpenAI-compatible HTTP or local `bl` CLI), real `stage/index.html` live preview with interactive PPT spotlight drawing, single-concurrency SSE build streaming, MP4/SRT delivery, voice cloning management, and safe `.env` settings.

**Architecture:** `factory/draft_gen.py` and `factory/ai_polish.py` add pure Python document-to-script scaffolding and structure-preserving AI narration polishing. `factory/web/` adds a localhost-only Flask application (`server.py` + single-concurrency `jobs.py`) serving zero-build ES module frontend files (`static/index.html`, `app.css`, `app.js`, `preview.js`) and proxying `stage/` on the same origin so `preview.js` drives `window.__setupStage / __loadScene / __seek` directly.

**Tech Stack:** Python 3.14, Flask 3.1, Pydantic v2, PyYAML, httpx, Playwright Chrome, FFmpeg, vanilla HTML/CSS/ES Modules.

---

### Task 1: Rule-Based Draft Generator & Optional AI Polish Module

**Files:**
- Modify: `factory/config.py` (merge `LLM_` / `DASHSCOPE_` env prefixes)
- Modify: `.env.example` (add optional `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL`)
- Create: `factory/draft_gen.py`
- Create: `factory/ai_polish.py`
- Test: `tests/test_draft_and_polish.py`

- [ ] **Step 1: Write failing tests in `tests/test_draft_and_polish.py`** covering:
  - `generate_draft_from_inputs()` converting Markdown headings/lists + TXT + images into a valid `VideoScript` (`hero` -> `bullets` / `split_media` -> `summary`) and writing `script.yaml` + `script_preview.md`.
  - Empty `inputs/` raising a clear `ValueError`.
  - `polish_scene()` and `polish_script()` with mocked OpenAI-compatible `httpx.post` and mocked `bl text chat` subprocess: preserves `template`, `slide_image`, `media_path`, `spotlight`, `reveal_index`, `highlight_lines`; updates `beats/lines`; clears stale `tts_text` when line text changes; saves `work/script_backup.yaml` and supports undo.
  - Malformed JSON / mismatched scene or beat IDs failing safely without mutating the original script.
- [ ] **Step 2: Run tests to verify failure** (`python3 -m unittest tests.test_draft_and_polish -v`).
- [ ] **Step 3: Implement `factory/draft_gen.py`, `factory/ai_polish.py`, and update `factory/config.py` & `.env.example`**.
- [ ] **Step 4: Run tests and confirm green**.
- [ ] **Step 5: Commit**.

---

### Task 2: Local Flask Server, Single-Concurrency Job Queue & `ui` CLI Subcommand

**Files:**
- Modify: `requirements.txt` (add `Flask>=3,<4`)
- Modify: `factory/cli.py` (add `ui` subcommand: `--host`, `--port`, `--no-open`)
- Create: `factory/web/__init__.py`
- Create: `factory/web/jobs.py`
- Create: `factory/web/server.py`

- [ ] **Step 1: Implement `factory/web/jobs.py`**:
  - `BuildJobManager`: thread-safe single-concurrency job runner capturing step progress, log lines, warnings, final outputs, and QA report; exposes `submit()`, `get_job()`, `active_job()`, and SSE event generator `iter_events(job_id)`.
- [ ] **Step 2: Implement `factory/web/server.py` and `factory/web/__init__.py`**:
  - Strict `slug` validation (`^[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff_-]{0,63}$`) + resolved path boundary & symlink checks.
  - Endpoints: `/`, `/stage/<path>`, `/api/status`, `/api/projects`, `/api/projects/<slug>`, `/api/projects/<slug>/upload`, `/api/projects/<slug>/ingest-ppt`, `/api/projects/<slug>/generate-draft`, `/api/projects/<slug>/script`, `/api/projects/<slug>/polish`, `/api/projects/<slug>/polish/undo`, `/api/projects/<slug>/build`, `/api/jobs/<job_id>`, `/api/jobs/<job_id>/events`, `/api/projects/<slug>/files/<path:subpath>` (HTTP Range enabled via `send_file(..., conditional=True)`), `/api/voices`, `/api/voices/clone`, `/api/voices/<alias>/confirm`, `/api/voices/<alias>/demo`, `/api/settings`.
  - `.env` updates preserve comments/unknown keys and never echo plaintext secret values in `GET /api/settings`.
- [ ] **Step 3: Wire `ui` command in `factory/cli.py` and add `Flask>=3,<4` to `requirements.txt`**.
- [ ] **Step 4: Verify server boots cleanly and `python3 -m factory.cli ui --help` passes**.

---

### Task 3: Zero-Build Studio Broadcast Frontend & Live Stage Preview

**Files:**
- Create: `factory/web/static/index.html`
- Create: `factory/web/static/app.css`
- Create: `factory/web/static/preview.js`
- Create: `factory/web/static/app.js`

- [ ] **Step 1: Build `index.html` and `app.css`**:
  - Studio Broadcast Workbench visual system: matte obsidian slate `#0e1116`, elevated surfaces `#161b22`/`#1c222b`, crisp `1px solid #2b3340` borders, warm broadcast amber `#e89b3c` primary cue, tabular monospace numbers, responsive layout, clear keyboard focus states, meaningful empty/error states.
  - Left project rail + right 4-tab workspace (`素材导入` / `分镜与预览` / `录制与成片` / `声音与设置`).
- [ ] **Step 2: Build `preview.js`**:
  - Manages `/stage/index.html` iframe scaling (`16:9` & `9:16`), constructs live preview `sceneTimeline`, maps relative asset paths to `/api/projects/<slug>/files/...`, drives `__setupStage / __loadScene / __seek`, and implements interactive PPT spotlight rectangle drawing on `slide_deck` scenes (compensating for `object-fit: contain` letterboxing).
- [ ] **Step 3: Build `app.js`**:
  - Project list & creation, drag-and-drop PPT/PDF & document uploads, free rule draft generation, visual scene/beat/line editor with character counter warnings (`>26` chars), raw YAML toggle, single-scene & full-script AI polish with style selector and one-click undo, SSE live build log console, HTML5 MP4 player (burned/clean toggle), contact sheet viewer, QA report breakdown, voice cloning + audio preview + postpaid confirmation, and masked `.env` settings form.

---

### Task 4: Comprehensive API + Real Browser Tests, Docs & GitHub Push

**Files:**
- Create: `tests/test_web_workbench.py`
- Modify: `README.md` (document `python3 -m factory.cli ui` and optional AI polish configuration)

- [ ] **Step 1: Write `tests/test_web_workbench.py`** covering:
  - Flask `test_client()` tests for project CRUD, slug path-traversal rejection, file upload & draft generation, PPTX import with warning forwarding, script save & validation error reporting, AI polish + undo, `.env` masked settings read/write, voice clone + confirm endpoints, single-concurrency `409 Conflict` guard, and real end-to-end `draft` video build + Range MP4/SRT serving.
  - Real Playwright browser test against a live ephemeral localhost Flask thread: verifies zero `console.error` / `pageerror`, creating a project, generating a draft, loading the real `stage/index.html` preview iframe with visible rendered scene & subtitle, and toggling tabs.
- [ ] **Step 2: Update `README.md`** with concise Web Workbench startup & usage instructions.
- [ ] **Step 3: Run full test suite (`python3 -m unittest discover -s tests -v`)** and confirm 100% pass.
- [ ] **Step 4: Commit cleanly and push `main` to GitHub (`origin`)**.
