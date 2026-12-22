# 视频录制工厂本地 Web 工作台（Web Workbench）设计规格书

- **日期**：2026-12-22
- **适用底座**：现有 `视频录制工厂`（Python 3.14 · Flask 3.1 · Playwright Chrome · FFmpeg · `stage/` 确定性舞台）
- **核心定位**：为现有命令行视频录制工厂增加零构建、低内存占用的本地单机 Web 工作台（`python3 -m factory.cli ui`），提供拖拽导入文档/PPT、免费规则拆解初稿、可选「AI 一键润色口语讲稿」、真实 `stage/` 实时预览与 PPT 聚光框绘制、异步出片日志流与成片回放，以及个人声音克隆管理。

---

## 1. 设计目标与边界（Goals & Non-Goals）

### 1.1 核心目标
1. **零构建轻量单机运行**：
   - 基于本机已安装的 `Flask` 提供本地 Web 服务（默认绑定 `127.0.0.1:8765`，启动后自动打开浏览器，支持 `--port` 与 `--no-open`）。
   - 前端使用纯原生 HTML / CSS / ES Modules，不引入 Node.js / Vite / Electron，常驻内存占用低（适配 Apple M1 8GB）。
2. **完整串联现有工厂能力且 100% 与 CLI 互通**：
   - 读写同一个 `projects/<slug>/` 目录契约（`inputs/`、`ingested_context.md`、`script.yaml`、`script_preview.md`、`work/`、`output/`），CLI 与 Web 可无缝交替使用。
3. **素材导入与双轨讲稿生成（免费规则 + 可选 AI 润色）**：
   - **PPT / PDF 课件直录**：支持单独上传 `.pptx` / `.pdf`，或同时上传同名 `.pptx` + `.pdf`（优先走高精度 PDF 渲染），一键调用 `ingest_ppt_preserve` 生成逐页画布与初稿（如触发简化重绘，界面明确展示警告）。
   - **普通文档与配图**：上传 `.md` / `.txt` / `.pdf` / `.docx` / 图片后自动调用 `ingest_project_inputs`，并提供**免费规则拆解器（`factory/draft_gen.py`）**一键生成可编辑 `script.yaml` 初稿。
   - **可选 AI 口语润色（`factory/ai_polish.py`）**：支持「润色本页」与「润色全片」，可选口吻（`lecture` 自然讲课 / `brief` 紧凑汇报 / `podcast` 轻松播客）；支持 `.env` 配置 OpenAI 兼容 HTTP 接口，未配置时若本机存在百炼 `bl` CLI 则自动复用 `bl text chat`；不配置任何 AI 服务时所有其余功能完全正常离线使用。
4. **所见即所得的真实舞台预览 + PPT 聚光框交互**：
   - 编辑器右侧直接嵌入真实 [stage/index.html](file:///Users/kunli/Desktop/视频录制工厂/stage/index.html) `<iframe>`，通过 `window.__setupStage / __loadScene / __seek` 实时驱动画面与底部字幕显示。
   - 在 `slide_deck` 模板下，支持在预览区鼠标拖拽框选，直接写入当前 Beat 的 `spotlight: {x, y, w, h}` 百分比坐标。
5. **单并发安全构建与成片交付**：
   - 同一时间仅允许 1 个后台视频构建任务运行（避免 8GB M1 多进程 Chrome 渲染爆内存），通过 SSE（Server-Sent Events）实时推送 4 阶段日志与状态。
   - 成品区支持 HTTP Range 视频播放（带字幕版 / 纯净版切换）、`contact_sheet.jpg` 浏览、`qa_report.json` 4 项质检结果展示与 `.mp4` / `.clean.mp4` / `.srt` 下载。
6. **声音克隆与本地密钥安全管理**：
   - 支持上传个人录音发起火山豆包 V3 复刻、页面内 `<audio>` 试听 `voices/<alias>_demo.wav`、一键确认激活后付费音色；支持更新本地 `.env`（仅返回配置状态与脱敏掩码，绝不回传明文密钥）。

### 1.2 非目标（Non-Goals）
- 不做多用户账号、公网部署或云端对象存储（严禁默认监听 `0.0.0.0`）。
- 不做帧级多轨非线性视频剪辑器（时间轴与动画继续由 `script.yaml` + `timeline.py` 确定性生成）。
- 不修改现有 `timeline.py` / `renderer.py` / `assembler.py` / `qa.py` 的核心同步与编码契约。

---

## 2. 模块划分与文件结构

```text
视频录制工厂/
├── .env.example                    # 补充可选 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL 示例
├── factory/
│   ├── cli.py                      # 新增 `ui` 子命令（--host 127.0.0.1 --port 8765 --no-open）
│   ├── draft_gen.py                # 普通文档免费规则拆解 -> VideoScript 初稿
│   ├── ai_polish.py                # 可选 AI 口语润色（OpenAI 兼容 HTTP + bl CLI 自动回退 + 严格结构校验）
│   └── web/
│       ├── __init__.py             # 导出 create_app(config)
│       ├── server.py               # Flask 路由：项目/素材/脚本/AI润色/构建/声音/设置/Stage代理/媒体流
│       ├── jobs.py                 # 单并发后台构建队列、stdout/日志采集与 SSE 订阅管理器
│       └── static/
│           ├── index.html          # 单页播控台入口（左栏项目列表 + 右侧 4 视图工作区）
│           ├── app.css             # 播控台暗石板 + 暖琥珀设计系统（高对比度、无障碍焦点、响应式）
│           ├── app.js              # 前端状态管理、API 客户端、分镜表单/YAML切换、构建日志、声音页
│           └── preview.js          # stage/index.html iframe 驱动器 + PPT 聚光框鼠标拖拽交互层
└── tests/
    ├── test_draft_and_polish.py    # 规则拆解器 + AI 润色器（HTTP/bl mock、畸形输出保护）单测
    └── test_web_workbench.py       # Flask API 集成测试 + 真实浏览器控制台零报错验收
```

---

## 3. 核心业务模块设计

### 3.1 普通文档免费规则拆解器（`factory/draft_gen.py`）
- **输入**：`project_dir`（读取 `inputs/` 下的文档文本与图片资产列表）、可选 `title` / `tts_profile` / `aspect_ratio` / `theme`。
- **拆解规则**：
  1. 从 `inputs/` 中的 `.md` / `.txt` / `.pdf` / `.docx` 提取结构化章节：Markdown 按 `#`/`##` 标题分节；TXT/PDF/DOCX 按分页或空行段落聚合。
  2. 生成封面页（`hero`），使用项目名或首个一级标题作为主标题、首段摘要作为开场口播。
  3. 对每个内容章节：
     - 若章节包含多条列表项或短句，映射为 `bullets` 模板（最多 4 条要点卡，每条对应一个 `Beat` 并设置 `reveal_index`）；
     - 若 `inputs/` 中存在图片素材且尚未展示，为首个图文合适章节分配 `split_media` 模板并绑定图片相对路径；
     - 超过 24 字的长句自动按中文标点切成自然短句，确保字幕清晰易读。
  4. 末尾生成 `summary` 总结页。
  5. 通过 `VideoScript.model_validate` 严格校验后写入 `script.yaml` 并刷新 `script_preview.md`。

### 3.2 可选 AI 口语润色器（`factory/ai_polish.py`）
- **支持范围**：
  - `polish_scene(script, scene_id, style, config)`：仅润色指定一页分镜的台词；
  - `polish_script(script, style, config)`：逐批润色全片分镜台词（按每批最多 6 页分批，防止长视频超出上下文或超时）。
- **Provider 选择优先级**：
  1. 若 `.env` 中配置了 `LLM_API_KEY`：通过 `httpx.post` 调用 `${LLM_BASE_URL}/chat/completions`（默认 `https://dashscope.aliyuncs.com/compatible-mode/v1`，默认模型 `LLM_MODEL=qwen-plus`）。
  2. 否则若本机检测到 `bl` 可执行文件（`shutil.which("bl")`）：通过 `subprocess.run(["bl", "text", "chat", "--message", prompt, "--non-interactive", "--output", "json"], timeout=90)` 调用百炼 CLI，并解析返回文本。
  3. 二者均不可用时，抛出明确中文提示错误（指导用户在「声音与设置」页填写 `LLM_API_KEY` 或登录 `bl`）。
- **结构安全契约**：
  - 向模型仅发送目标分镜的画面摘要与当前 `beats -> lines` 列表，要求严格返回 JSON：`{"scenes": [{"id": "s01", "beats": [{"id": "b01", "lines": ["短句1", "短句2"]}]}]}`。
  - 校验返回的 `scene.id` 与 `beat.id` 完整匹配且每条台词非空；**只替换 `lines` 文本（清空过期的 `tts_text` 仅在原句被修改时）**，严禁改动 `template`、`slide_image`、`media_path`、`spotlight`、`reveal_index`、`highlight_lines` 等视觉字段。
  - 每次润色前自动在 `work/script_backup.yaml` 保存快照，前端提供「撤销上次润色」接口一键恢复。

### 3.3 本地 Flask API 与安全设计（`factory/web/server.py` & `jobs.py`）
- **路径与输入校验**：
  - `slug` 必须匹配 `^[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff_-]{0,63}$` 且解析后严格位于 `projects/` 目录下（防止 `..` 穿越与符号链接逃逸）。
  - 上传文件仅允许扩展名白名单：文档/课件（`.pptx`, `.pdf`, `.md`, `.txt`, `.docx`）、图片（`.png`, `.jpg`, `.jpeg`, `.webp`）、录音样本（`.wav`, `.mp3`, `.m4a`）；文件名剥离目录部分并做安全清洗。
  - 单次请求体限制 `200MB`（满足高分辨率 PPTX/PDF 课件），录音样本限制 `10MB`（与火山 V3 限制一致）。
- **核心端点一览**：
  - `GET /` & `/static/*`：工作台前端页面与静态资源。
  - `GET /stage/<path>`：代理项目根目录 `stage/` 静态文件，供同源 `<iframe>` 实时预览舞台。
  - `GET /api/status`：返回本机环境探测（`ffmpeg`、Chrome、LibreOffice、AI 润色可用后端、当前构建任务状态）。
  - `GET /api/projects` / `POST /api/projects`：列出或新建项目。
  - `GET /api/projects/<slug>`：读取项目详情（`inputs` 清单、`ingested_context.md`、`script` JSON + 原始 YAML、`script_preview.md`、是否有润色备份、现有 `output/` 交付物与 `qa_report.json`）。
  - `POST /api/projects/<slug>/upload`：上传文档/配图并自动刷新 `ingested_context.md`。
  - `POST /api/projects/<slug>/ingest-ppt`：上传 `.pptx` 和/或 `.pdf`（支持同时上传同名 PPTX+PDF），执行 `ingest_ppt_preserve` 并返回生成的脚本与警告信息。
  - `POST /api/projects/<slug>/generate-draft`：调用 `draft_gen.py` 基于 `inputs/` 一键生成免费规则分镜初稿。
  - `PUT /api/projects/<slug>/script`：接收结构化 JSON 或原始 YAML 文本，执行 `VideoScript.model_validate`，校验通过后落盘 `script.yaml` 并刷新 `script_preview.md`（校验失败返回具体字段错误行）。
  - `POST /api/projects/<slug>/polish` & `POST /api/projects/<slug>/polish/undo`：调用 `ai_polish.py` 润色单页或全片，或恢复润色前备份。
  - `POST /api/projects/<slug>/build`：提交单并发后台构建任务（支持 `tts`、`aspect`、`skip_clean` 参数）；若已有任务在跑返回 `409 Conflict`。
  - `GET /api/jobs/<job_id>` & `GET /api/jobs/<job_id>/events`：查询构建状态或通过 SSE 实时订阅进度与日志行。
  - `GET /api/projects/<slug>/files/<subpath>`：安全读取项目内 `inputs/`、`work/ppt_slides/`、`output/` 文件（支持视频 `conditional=True` HTTP Range 拖拽播放与 `?download=1` 下载）。
  - `GET /api/voices` / `POST /api/voices/clone` / `POST /api/voices/<alias>/confirm` / `GET /api/voices/<alias>/demo`：音色档位列表、个人声音复刻上传、确认激活、试听 `demo.wav`。
  - `GET /api/settings` / `PUT /api/settings`：读取 `.env` 配置状态（密钥仅返回 `configured: true/false` 与前后 4 位脱敏掩码）并安全写入/更新本地 `.env`。

---

## 4. 前端视觉与交互设计（`factory/web/static/`）

- **视觉方向（Studio Broadcast Workbench）**：
  - **配色系统**：深石板画布 `#0e1116`、卡片表面 `#161b22` / `#1c222b`、细线边框 `#2b3340`、主文字 `#edf2f7`、次级文字 `#94a3b8`、主操作强调色（播控暖琥珀）`#e89b3c`（hover `#f5ad52`）、状态语义色（质检通过 `#22c55e`、警告 `#f59e0b`、错误 `#ef4444`、聚光/激活 `#38bdf8`）。
  - **字体层次**：正文使用清晰无衬线中文字体栈（`"PingFang SC", "Hiragino Sans GB", -apple-system, sans-serif`），时间码、字数统计、YAML 与构建日志使用等宽数字字体（`"SF Mono", "JetBrains Mono", Menlo, monospace`，`font-variant-numeric: tabular-nums`）。
- **核心特色交互（Signature Experience）**：
  - **真舞台同步预览**：右侧预览面板加载 `/stage/index.html`，构造与真实渲染一致的模拟 `sceneTimeline`（将资源相对路径映射为 `/api/projects/<slug>/files/...`），用户输入文字、切换模板、切换主题/横竖屏、点击某条 Beat/台词时，实时调用 `iframe.contentWindow.__seek(ms)` 精确展示画面动画状态和底部字幕是否贴合安全区。
  - **PPT 聚光框所见即所得绘制**：选中 `slide_deck` 分镜和任意 Beat 后，开启「框选聚光区」模式，在预览画面上鼠标按住拖拽即可实时计算图片内真实相对坐标 `{x, y, w, h}`（扣除 `object-fit: contain` 留白区域）并写入当前 Beat，同时支持一键清除聚光框。
- **可访问性与健壮性**：
  - 所有操作控件使用语义化 `<button>` / `<label>` / `<input>`，保留清晰键盘焦点轮廓（`:focus-visible`）；
  - 明确的空状态（无项目、无脚本、无成片）与中文错误提示横幅（展示可操作的修复建议，不静默吞错）。

---

## 5. 验收与测试标准

1. **后端单元测试（`tests/test_draft_and_polish.py`）**：
   - 验证 Markdown/TXT/图片素材经 `draft_gen.py` 生成合法 `VideoScript`（含 `hero`、`bullets`、`split_media`、`summary`）并落盘 `script.yaml`。
   - 验证 `ai_polish.py` 在 OpenAI 兼容 HTTP 与 `bl` CLI 两条路径下均能正确替换台词且保留 `template`/`slide_image`/`spotlight`/`reveal_index` 不变；验证畸形 JSON 或缺失 ID 时报错且不破坏原脚本。
2. **Web API 集成测试（`tests/test_web_workbench.py`）**：
   - 使用 Flask `test_client()` 测试：项目新建与路径穿越拦截、文件上传、PPTX 导入（含简化重绘告警透传）、规则生成初稿、脚本校验保存（含非法 YAML 报错）、AI 润色与撤销快照、`.env` 密钥写入与脱敏不泄密、声音克隆/确认激活流程、以及单并发构建状态机（含 409 并发互斥）与真实端到端 `draft` 出片 + 成品 MP4/SRT 下载。
3. **真实浏览器界面验证**：
   - 启动本地 Flask 服务并用 Playwright 打开页面，验证零 `console.error` / `pageerror`，验证创建项目、上传/预览真舞台 `iframe` 渲染正常、切换 Tab 与编辑保存流畅。
4. **回归验证**：
   - 全量 `python3 -m unittest discover -s tests -v` 全部通过，且在 `requirements.txt` 中补齐 `Flask>=3,<4`。
