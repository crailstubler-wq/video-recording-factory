# 视频录制工厂（Video Recording Factory）系统设计规格书

- **日期**：2026-12-18
- **适用硬件与系统基线**：macOS（Apple M1 · 8GB 统一内存 · Python 3.14 · Google Chrome · FFmpeg `h264_videotoolbox`）
- **核心定位**：面向“多格式文档素材 + 自然语言需求 → 带结构化动态图文、拟真语音与毫秒级一一对应字幕的高清讲解视频”的本地确定性生产工厂，同时支持 **1~5 分钟常规视频**与 **20~30 分钟长视频**，支持 **`16:9` 横屏**与 **`9:16` 竖屏**双画幅切换。

---

## 1. 设计目标与边界（Goals & Non-Goals）

### 1.1 核心目标
1. **两阶段可控生产（支持一键直出）**：
   - **阶段一（素材解析与分镜编导）**：解析用户提供的 Markdown、TXT、PDF、DOCX 与图片素材，结合用户需求生成唯一分镜真源 `script.yaml` 及人类易读的 `script_preview.md`（含每页模板、画面文字、逐句口播与预估时长），供用户在消耗 TTS 额度与渲染算力前审阅确认；同时支持 `--auto` 参数跳过确认直接出片。
   - **阶段二（自动配音、对齐与切片渲染）**：全自动完成逐句语音合成、采样级时间轴计算、确定性分镜切片渲染、无损合片与自动质检。
2. **“音-字-画”毫秒级零误差一一对应**：
   - 以合成语音的 **24,000 Hz 16-bit 单声道 PCM 真实采样数**作为唯一时间轴基准（彻底消除 MP3 编码帧填充在 30 分钟长视频中造成的数秒累积漂移）。
   - 画面上的要点卡片/流程节点弹出时机、画面底部烧录字幕、以及导出的独立 `.srt` 字幕共享同一份 `timeline.json` 毫秒时间戳。
3. **火山引擎 / 豆包语音大模型（Seed-TTS 2.0）原生接入 + 多引擎可插拔**：
   - 默认主力采用火山豆包语音合成大模型 V3 HTTP 单向流式接口（`seed-tts-2.0` / `seed-icl-2.0`），原生获取 `24000Hz PCM` 音频流。
   - 内置 `edge-tts`（免费免 Key 在线神经语音）与 `macos_say`（系统离线秒级草稿合成）作为可插拔备选与无 Key 测试引擎。
4. **20~30 分钟长视频在 M1 8GB 内存下的高性能与增量重渲**：
   - 采用**分镜切片（Scene Slice）+ 动画期 30fps 确定性截帧 + 朗读稳态期内存帧缓冲复用 + Apple `h264_videotoolbox` 硬件编码**，保证内存占用恒定，20~30 分钟 1080p 视频在 1~3 分钟内完成渲染。
   - 单句语音与单页分镜视频均按内容 SHA-256 哈希缓存；修改任意一句话仅重配该句音频、重渲该页分镜切片，其余切片通过 `ffmpeg concat -c copy` 秒级无损合片。
5. **免 `libass` 依赖的高清字幕交付**：
   - 针对 macOS Homebrew 默认 FFmpeg 未编译 `libass` / `drawtext` 的环境现状，在 HTML 视觉舞台底部直接内建高对比度毛玻璃字幕层（驱动烧录版 `.mp4`），并同时产出纯净无烧录版 `.clean.mp4`（内封 `mov_text` 软字幕轨）与独立 `.srt` 字幕文件。

### 1.2 非目标（YAGNI 边界）
- 第一版不开发重型在线多租户 Web 后台管理界面（交互以 Agent 对话 + 清晰的 `script.yaml` / `script_preview.md` + CLI 工具链完成）。
- 不在本机 8GB 内存中驻留 4GB+ 的重型本地 TTS 大模型或重型扩散生成式视频模型。
- 不依赖生成式 AI 画整页含文字的 PPT 图片（避免中文错字、模糊与不可局部编辑问题），所有结构化文字与图表均由 HTML/CSS/SVG 确定性渲染。

---

## 2. 目录与资产结构

```text
视频录制工厂/
├── .env.example                    # 环境变量配置示例（火山豆包语音 Key、音色等）
├── .gitignore                      # 忽略密钥、缓存及大体积中间媒体文件
├── README.md                       # 工厂快速上手、音色配置与日常投喂指南
├── docs/superpowers/specs/         # 设计规格与实施计划文档
├── factory/                        # Python 核心引擎包
│   ├── __init__.py
│   ├── config.py                   # .env 与运行参数加载（支持项目级覆盖）
│   ├── schema.py                   # Pydantic v2 分镜脚本与时间轴数据模型及校验器
│   ├── ingest.py                   # 多格式素材提取器（MD/TXT/PDF/DOCX/图片尺寸元数据）
│   ├── preview.py                  # 从 script.yaml 生成人类审阅版 script_preview.md
│   ├── tts/
│   │   ├── __init__.py
│   │   ├── base.py                 # TTSProvider 抽象基类与 SHA-256 PCM WAV 缓存层
│   │   ├── volcengine.py           # 火山豆包 Seed-TTS V3 HTTP Chunked 原生 PCM 驱动
│   │   ├── edge.py                 # 微软 edge-tts 免费免 Key 驱动（统一转 24kHz PCM WAV）
│   │   └── macos_say.py            # macOS say 离线秒级草稿驱动（统一转 24kHz PCM WAV）
│   ├── timeline.py                 # PCM 采样级拼接、时间轴计算与 SRT 生成器
│   ├── renderer.py                 # Playwright Chrome 确定性帧步进 + 稳态帧复用 + 硬件编码器
│   ├── assembler.py                # FFmpeg 切片无损拼接、-16 LUFS 响度标准化、软字幕封装
│   ├── qa.py                       # 交付前自动质检与 Contact Sheet 缩略总览图生成
│   └── cli.py                      # 命令行总入口（python3 -m factory.cli ...）
├── stage/                          # HTML/CSS 确定性视觉舞台
│   ├── index.html                  # 舞台入口（暴露 window.__ loadScene / window.__seek）
│   ├── stage.css                   # 16:9 与 9:16 响应式栅格、字体排版、底部字幕安全区
│   ├── themes.css                  # 3 套视觉主题：tech-dark / biz-light / warm-paper
│   └── stage.js                    # 8 类动态图文模板渲染器与确定性时间轴插值动画引擎
├── tests/                          # 自动化单元测试与端到端集成测试
└── projects/                       # 每期视频的独立工作目录
    └── <slug>/
        ├── inputs/                 # 用户原始素材（文档、截图、配图）
        ├── ingested_context.md     # ingest 自动提取的结构化素材摘要与图片清单
        ├── script.yaml             # 【阶段一核心真源】结构化分镜与逐句口播脚本
        ├── script_preview.md       # 【阶段一审阅稿】分镜画面 + 口播 + 预估时长对照表
        ├── work/                   # 增量构建缓存区
        │   ├── tts_cache/          # <sha256>.wav (24kHz 16-bit Mono PCM)
        │   ├── scenes_audio/       # <scene_id>.wav (帧对齐后的每页完整 PCM WAV)
        │   ├── scenes_video/       # <scene_id>_<hash>.mp4 (含烧录字幕) & clean 切片
        │   └── timeline.json       # 全局采样级精确时间轴清单
        └── output/                 # 【阶段二标准交付物】
            ├── <slug>.mp4          # 带底部同步高清烧录字幕的成品 MP4
            ├── <slug>.clean.mp4    # 无烧录字幕纯净画面版（内嵌 mov_text 软字幕轨）
            ├── <slug>.srt          # 毫秒级一一对应的独立标准字幕文件
            ├── contact_sheet.jpg   # 全片各分镜关键帧缩略总览图
            └── qa_report.json      # 自动化质检报告
```

---

## 3. 核心数据契约（Schemas）

### 3.1 分镜脚本真源：`script.yaml`

采用**三层同步结构**：`Scene（一页画面） → Beat（一个画面视觉状态/元素揭示动作） → Line（单句口播 = 单条底部字幕）`。

```yaml
meta:
  title: "企业级 RAG 架构演进实战"
  subtitle: "从原型验证到千万级文档生产落地"
  aspect_ratio: "16:9"          # 可选 "16:9" (1920x1080) 或 "9:16" (1080x1920)
  fps: 30                       # 默认 30
  theme: "tech-dark"            # 可选 "tech-dark" | "biz-light" | "warm-paper"
  tts:
    provider: "volcengine"      # 可选 "volcengine" | "edge" | "macos_say"
    voice: "zh_female_vv_uranus_bigtts"
    resource_id: "seed-tts-2.0" # 声音复刻可设 "seed-icl-2.0"
    speed: 1.0                  # 语速倍率 0.8 ~ 1.3
  pacing:
    scene_lead_in_ms: 250       # 每页开场留白毫秒数
    inter_line_ms: 180          # 句间自然呼吸停顿毫秒数
    scene_tail_out_ms: 350      # 每页结束留白毫秒数

scenes:
  - id: "s01"
    template: "hero"            # 8 类模板之一
    tag: "架构专题 · 01"
    title: "为什么 80% 的 RAG 原型上不了生产？"
    subtitle: "拆解检索精度、延迟与权限隔离三大生死线"
    beats:
      - id: "b01"
        target: "hero_main"     # 对应模板内揭示/高亮的元素槽位
        lines:
          - text: "很多团队用三天就能搭出一个知识库问答原型。"
          - text: "但一旦接入上万份真实业务文档，准确率就会断崖式下跌。"

  - id: "s02"
    template: "bullets"
    section_title: "一、生产级检索的三大核心瓶颈"
    title: "传统固定切片为什么会失效？"
    items:
      - title: "语义跨段断裂"
        detail: "按固定 500 字硬切，把表格表头与数据行拆散"
        badge: "痛点 01"
      - title: "专有名词召回丢失"
        detail: "纯向量检索对内部型号、错误码极不敏感"
        badge: "痛点 02"
      - title: "缺少层级上下文"
        detail: "丢失章节归属后，相似条款极易张冠李戴"
        badge: "痛点 03"
    beats:
      - id: "b01"
        reveal_index: 0         # 第 1 句开口瞬间，动画弹出第 1 张要点卡并高亮
        lines:
          - text: "第一个常见陷阱是固定字数硬切，它会直接切断表格和上下文。"
      - id: "b02"
        reveal_index: 1         # 开口瞬间，第 2 张要点卡滑入并切换焦点高亮
        lines:
          - text: "第二，纯向量检索面对内部型号和报错代码时经常漏召回。"
      - id: "b03"
        reveal_index: 2
        lines:
          - text: "第三，切片一旦脱离原来的章节标题，大模型就容易张冠李戴。"
```

**Schema 静态校验规则**：
1. `aspect_ratio` 仅允许 `"16:9"` 或 `"9:16"`；`template` 必须属于 8 类注册模板之一，且必填槽位字段完整（如 `split_media` 校验 `media_path` 文件存在性）。
2. 每条 `line.text` 为口播原文；若 `tts_text` 可选字段存在（如专有名词读音纠偏），则送入 TTS 合成采用 `tts_text`，屏幕字幕依然显示 `line.text`。
3. 单条 `line.text` 推荐长度 10~28 字；若超过 28 个有效字符，时间轴生成器会自动在逗号/分号处按字符发音权重拆分为多条子字幕（`SubtitleCue`），防止底部单行字幕溢出或字号缩得过小。

### 3.2 全局时间轴真源：`timeline.json`

由 `timeline.py` 读取各句 `24000Hz 16-bit Mono PCM` 真实采样数计算生成：

```json
{
  "sample_rate": 24000,
  "fps": 30,
  "width": 1920,
  "height": 1080,
  "total_samples": 36048000,
  "total_duration_ms": 1502000,
  "total_frames": 45060,
  "scenes": [
    {
      "scene_id": "s01",
      "scene_index": 0,
      "start_sample": 0,
      "end_sample": 196800,
      "start_ms": 0,
      "end_ms": 8200,
      "duration_ms": 8200,
      "frame_count": 246,
      "audio_path": "work/scenes_audio/s01.wav",
      "beats": [
        {
          "beat_id": "b01",
          "reveal_index": 0,
          "local_start_ms": 250,
          "local_end_ms": 7850,
          "anim_end_ms": 750
        }
      ],
      "subtitles": [
        {
          "index": 1,
          "text": "很多团队用三天就能搭出一个知识库问答原型",
          "global_start_ms": 250,
          "global_end_ms": 3650,
          "local_start_ms": 250,
          "local_end_ms": 3650
        }
      ]
    }
  ]
}
```

---

## 4. 语音合成层与火山豆包 Seed-TTS 2.0 规范

### 4.1 统一输出契约与缓存
- 所有 `TTSProvider.synthesize(text, voice_config) -> Path` 最终落盘格式统一为 **`24000 Hz, 16-bit, Mono PCM WAV`**。
- **缓存键**：`sha256(f"{provider}|{resource_id}|{voice}|{speed}|{instruction}|{effective_text}")`。命中 `work/tts_cache/<hash>.wav`（或全局共享 `~/.cache/video-factory/tts/` 软链/复用）时直接跳过网络请求。

### 4.2 火山引擎 / 豆包语音大模型（`VolcengineTTSProvider`）
- **端点**：`POST https://openspeech.bytedance.com/api/v3/tts/unidirectional`
- **连接复用与重试**：使用持久 `httpx.Client(timeout=30.0)` 复用 TCP/TLS 连接（配合火山 60 秒 Keep-Alive，大幅加速 20~30 分钟长视频的数百句合成）；遇 HTTP 429 / 5xx / 网络闪断自动执行 3 次指数退避重试（`1s -> 2s -> 4s`）。
- **双模式鉴权兼容**（从 `.env` 读取）：
  1. **新版控制台 API Key 模式（优先）**：携带 `X-Api-Key: ${VOLC_API_KEY}`、`X-Api-Resource-Id: ${VOLC_RESOURCE_ID:-seed-tts-2.0}`、`X-Api-Request-Id: <uuid4>`。
  2. **旧版控制台 AppID 模式（兼容回退）**：当未设 `VOLC_API_KEY` 而设有 `VOLC_APP_ID` + `VOLC_ACCESS_KEY` 时，携带 `X-Api-App-Id`、`X-Api-Access-Key`、`X-Api-Resource-Id`、`X-Api-Request-Id`。
- **请求负载与流式解码**：
  - `req_params.audio_params`: `{"format": "pcm", "sample_rate": 24000, "speech_rate": round((speed - 1.0) * 100)}`（火山 V3 `speech_rate` 取值 `-50 ~ 100`，`0` 对应 `1.0x` 原速）。
  - 逐行读取 HTTP Chunked NDJSON 响应：对 `code == 0` 且含 `data` 的分片做 Base64 解码追加至内存 PCM 字节流；收到 `code == 20000000` 标记合成正常完成；若收到非零错误码（如音色与 `X-Api-Resource-Id` 不匹配），抛出携带 `X-Tt-Logid` 与具体修复建议的清晰异常。
  - 首尾静音微裁切（去除超过 `80ms` 的纯零/底噪空白头尾），随后写入标准 `24000Hz 16-bit Mono WAV` 文件。

### 4.3 备选与草稿引擎（`EdgeTTSProvider` & `MacOSSayProvider`）
- `edge`：调用本机 `edge-tts` 生成音频后通过 `ffmpeg -ar 24000 -ac 1 -sample_fmt s16` 转为标准 24kHz PCM WAV。
- `macos_say`：调用 `/usr/bin/say -v Tingting`（或系统可用中文语音）导出 AIFF 后转为标准 24kHz PCM WAV，用于离线测试与 30 分钟长片秒级草稿排期验证。

---

## 5. 采样级“音-字-画”零误差对齐算法

1. **分镜内 PCM 采样级拼装**：
   - 每个 `Scene` 的音频由 Python `wave` 标准库在纯 PCM 字节层面拼接：`[scene_lead_in 静音采样] + Line_1 PCM + [inter_line 静音采样] + Line_2 PCM + ... + [scene_tail_out 静音采样]`。
   - **帧对齐补齐（Frame-Quantized Scene Padding）**：为了保证多个分镜视频切片在 `30fps` 下拼接时音轨与画轨也没有亚帧（Sub-frame）累计误差，每个分镜的总采样数自动向上补齐到单帧采样数 `24000 / 30 = 800 samples`（即 `33.333ms`）的整数倍！
   - 这一步从数学上彻底锁死：**任意分镜的音频时长与视频帧时长恒等（误差 = 0 个采样点 = `0.000ms`），即使拼接 500 个分镜（60 分钟），全片音画累计漂移依然严格为 `0.000ms`**。
2. **字幕清洁化与超长句智能切分**：
   - 屏幕显示字幕默认去除句末句号/逗号（保留问号、感叹号、引号与书名号），视觉更清爽专业。
   - 若单句超过 26 个汉字宽度且包含逗号/分号/顿号，按各子句发音字符数 + 标点停顿权重（逗号折算 2.5 字时长）将 `[line_start_ms, line_end_ms]` 无缝切分为多段不重叠的 `SubtitleCue`，首尾仍严格锚定该句真实 PCM 边界。

---

## 6. 视觉舞台与 8 类响应式动态图文模板

### 6.1 舞台纯函数协议（`stage/index.html`）
- 页面无任何 `setInterval` / `requestAnimationFrame` 自发计时器，也不使用无种子 `Math.random()`；所有入场过渡、进度指示器与字幕显隐完全是当前毫秒时间 `tMs` 的**确定性纯函数**：
  - `window.__setupStage(config)`：设置分辨率（`1920x1080` 或 `1080x1920`）、主题类名、是否显示底部内建烧录字幕层（`burnSubtitles: true | false`）。
  - `window.__loadScene(sceneData, sceneTimeline)`：挂载当前分镜 DOM 与时间表。
  - `window.__seek(localMs)`：计算各 `Beat` 的揭示进度 `progress = clamp((localMs - beatStartMs) / 450, 0, 1)`（采用 `cubicOut` 缓动驱动位移、透明度与高亮态），并精确更新底部字幕条内容及顶部/底部细线章节进度条。

### 6.2 8 类内置动态图文模板（全量适配 `16:9` 与 `9:16`）
所有模板均严格遵守**底部字幕安全区约束**（`16:9` 下主体内容限定在 `y <= 880px`，底部 `880~1040px` 专供毛玻璃字幕条；`9:16` 下主体内容限定在 `y <= 1560px`）：

| 模板名 | 适用内容 | 动态联动行为（随每个 Beat 开口触发） |
| :--- | :--- | :--- |
| `hero` | 视频开场封面、核心悬念问题 | 顶部标签、主标题、副标题与装饰几何光斑依次平滑上浮聚焦 |
| `section` | 长视频（20~30 分钟）大章节转场 | 大号章节序号、当前章标题及全片章节路线图高亮切换到当前章 |
| `bullets` | 3~5 条核心观点、方法论清单 | 已讲卡片保持清晰可见，当前正讲的第 `N` 张要点卡片滑入并呈主题色描边高亮 |
| `split_media` | 本地截图/架构配图 + 侧边/下方要点解读 | 支持图片缩放聚焦框（Spotlight/Zoom）与旁侧文字解读卡逐条联动弹出 |
| `flow` | 操作步骤、数据流向、阶段演进（3~6 步） | 流程节点与连接箭头按口播进度逐级点亮推进 |
| `comparison` | 方案 A vs 方案 B、传统做法 vs 优化做法 | 左右（横屏）或上下（竖屏）双栏对照行按讲解节奏逐行展开对比 |
| `quote_code` | 核心金句引述、配置/代码片段逐段走读 | 代码块支持按 `highlight_lines` 随每句口播移动高亮行遮罩与旁注气泡 |
| `summary` | 关键量化指标大字报（1~4 个数字）或全片总结 | 数字指标卡片伴随数值滚动过渡弹出，收束核心行动建议 |

---

## 7. M1 8GB 长视频极速切片渲染与合片管线

### 7.1 智能稳态帧复用（Smart Static-Hold Acceleration）
在知识讲解视频中，每个 `Beat` 的视觉入场/切换动画集中在开头 `0 ~ 500ms`（约 15 帧），以及页面首尾转场淡入淡出（各 `300ms`，约 9 帧）；其余约 75%~85% 的朗读时间内，当前画面元素与当前短句字幕均处于**视觉稳态**。
- `renderer.py` 根据 `sceneTimeline` 自动标记每一帧 `f` 属于 **`ACTIVE`（动画/字幕切换帧）** 还是 **`HOLD`（与上一帧像素完全一致的稳态帧）**：
  - 若 `ACTIVE`：调用 `page.evaluate(f"window.__seek({t_ms})")` 并截取高质量 JPEG 字节流（`quality=95`），缓存为 `last_frame_bytes` 并写入 `ffmpeg` 标准输入管道。
  - 若 `HOLD`：跳过浏览器 IPC 与截图开销，直接把内存中的 `last_frame_bytes` 写入 `ffmpeg` 管道（耗时 `< 0.05ms`）。
- **编码参数**：优先使用 Apple Silicon 硬件编码 `-c:v h264_videotoolbox -b:v 8M -pix_fmt yuv420p -r 30`（若环境不支持则自动回退 `libx264 -preset veryfast -crf 18`），配合当前分镜的 `sXX.wav` 一次编码出分镜切片 `.mp4`。
- **双版本零成本复用或按需导出**：默认渲染带内建字幕的主成品切片；当需要 `.clean.mp4` 时，在稳态区间同样享受帧复用加速（也可通过 `--skip-clean` 仅输出烧录字幕版以进一步提速一倍）。

### 7.2 无损拼接与响度标准化（`assembler.py`）
1. 将所有分镜的 `24kHz PCM WAV` 合并为全片母带音频，执行 `ffmpeg loudnorm=I=-16:TP=-1.5:LRA=11` 标准化广播级口播响度，编码为 `AAC 192kbps 48kHz`。
2. 使用 `ffmpeg -f concat -safe 0 -i scenes.txt -c:v copy` 秒级无损拼接所有视频流切片，并与标准化后的母带音轨（及 `.clean.mp4` 的 `-c:s mov_text` 软字幕轨）一次封装输出最终成品。

---

## 8. 异常处理与自动化交付质检（QA Gate）

### 8.1 异常处理
- **配置缺失提示**：选择 `volcengine` 但 `.env` 未配置 `VOLC_API_KEY`（或 `VOLC_APP_ID` + `VOLC_ACCESS_KEY`）时，启动前立即给出明确的 `.env` 填写指引，不产生半成品脏数据。
- **单分镜断点续跑**：任意分镜 TTS 或渲染中断后，已生成的单句 `.wav` 与已完成的 `scene_XXX_<hash>.mp4` 均保留在 `work/` 中，修复后重跑自动跳过已完成项。
- **图片素材缺失/超尺寸保护**：`ingest` 与 `schema` 提前校验本地配图路径是否存在，渲染舞台对任意比例用户配图自动采用 `object-fit: contain` 加圆角阴影容器，绝不拉伸变形或撑破版面。

### 8.2 自动化质检项（`qa.py`，全部通过才算构建成功）
1. **音画同步时长校验**：用 `ffprobe` 实测成品 `.mp4` 的视频流时长、音频流时长与 `timeline.json` 理论总时长，三者最大偏差必须 **`<= 50ms`**（约 1.5 帧以内）。
2. **字幕完整性与边界校验**：校验 `.srt` 条目数量非空、时间戳严格单调递增无重叠、最后一条字幕结束时间不超过视频总时长、单条显示文本长度不超过安全上限。
3. **黑屏/白屏异常抽检**：从每个分镜切片抽取中点帧，计算亮度均值与方差确保画面正常渲染非纯黑/纯白崩溃帧，并自动拼合生成 `output/contact_sheet.jpg` 供肉眼一秒总览全片排版。
4. **音频响度与静音死区检查**：确保音频轨非空且有效峰值正常（非全静音流）。

---

## 9. CLI 命令接口与测试验收计划

### 9.1 CLI 命令契约
```bash
# 1. 初始化新视频任务并提取 inputs/ 下的多格式文档素材摘要
python3 -m factory.cli init projects/<slug>

# 2. 校验 script.yaml 并生成供人工审阅的 script_preview.md（含字数与预估时长）
python3 -m factory.cli preview projects/<slug>

# 3. 执行完整录制流水线（TTS -> Timeline/SRT -> 切片渲染 -> 无损合片 -> QA 质检）
python3 -m factory.cli build projects/<slug> [--provider volcengine|edge|macos_say] [--aspect 16:9|9:16] [--skip-clean]

# 4. 单独重跑质检
python3 -m factory.cli qa projects/<slug>
```

### 9.2 测试与验收标准
1. **单元测试（`pytest` / `unittest`）**：
   - `script.yaml` Schema 校验与非法字段拦截测试；
   - `timeline.py` 24kHz PCM 采样拼接、800-sample 帧对齐补齐（验证多场景拼接 0.00ms 漂移）、超长句标点拆分与 `.srt` 时间戳格式化测试；
   - `volcengine.py` HTTP Chunked NDJSON 流式 Base64 PCM 解码与错误码解析单元测试（Mock 服务端流响应）。
2. **端到端真机集成验收**：
   - 构建一套覆盖全部 8 类动态图文模板的示例工程（同时测试 `16:9` 与 `9:16`），实测生成带声画同步字幕的 `.mp4`、`.clean.mp4`、`.srt` 与 `contact_sheet.jpg`，并确保 `qa.py` 全部质检项 100% `PASS`。
