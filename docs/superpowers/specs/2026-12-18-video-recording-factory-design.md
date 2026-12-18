# 视频录制工厂（Video Recording Factory）系统设计规格书

- **日期**：2026-12-18（v1.1 修订：新增 PPT 双模式直录/重排 & 免费+收费个人声音克隆双轨语音体系）
- **适用硬件与系统基线**：macOS（Apple M1 · 8GB 统一内存 · Python 3.14 · Google Chrome · FFmpeg `h264_videotoolbox`）
- **核心定位**：面向“多格式文档 / **PPT 幻灯片**素材 + 自然语言需求 → 带结构化动态图文（或原版 PPT 页面）、配音与毫秒级一一对应字幕的高清讲解视频”的本地确定性生产工厂，同时支持 **1~5 分钟常规视频**与 **20~30 分钟长视频**，支持 **`16:9` 横屏**与 **`9:16` 竖屏**双画幅切换。

---

## 1. 设计目标与边界（Goals & Non-Goals）

### 1.1 核心目标
1. **支持通用文档 + PPT 幻灯片的双模式输入与两阶段生产**：
   - **通用文档输入**：解析 Markdown、TXT、PDF、DOCX 与图片素材，自动编排分镜与逐句讲稿。
   - **PPT 专属双模式（`.pptx` 及 PPT 导出的 `.pdf`）**：
     - **原画直录模式（`preserve`）**：完整保留原 PPT 每页视觉画面，自动抽取页面文字与**演讲者备注（Speaker Notes）**生成或复用逐页讲稿；采用**“上方 88% 原版 PPT 画布 + 底部 12% 独立防遮挡字幕带”**布局（可选全屏模式），并支持随每句口播在 PPT 画面上打**局部高亮聚光框（Spotlight）**。
     - **动态重排模式（`remix`）**：无损提取 `.pptx` 每页标题、正文层级、表格、备注及**所有内嵌高清原图**，拆解重构为逐句弹卡片/图表的动态讲解画面（亦可将横屏 PPT 一键重排为 `9:16` 竖屏短视频）。
   - **两阶段可控流水线**：阶段一产出 `script.yaml` + 易读的 `script_preview.md` 供审阅确认（支持 `--auto` 一键直出）；阶段二自动配音、对齐、切片渲染与合片。
2. **“免费 + 收费（含个人声音复制/克隆）”双轨可插拔语音体系**：
   - **免费轨（零成本日常主力，免 API Key）**：
     - **`edge`（微软 Edge Neural TTS）**：完全免费、无需注册，提供高质量中文神经网络男/女声（云希/晓晓/云健等），不限时长零费用。
     - **`macos_say`（系统离线语音）**：断网可用，数秒合成 30 分钟长片草稿用于排期预览。
   - **收费高阶轨（高拟真播客级 + 个人语音复制/声音克隆）**：
     - **`volcengine`（火山引擎 · 豆包语音大模型 V3）**：支持 `seed-tts-2.0` 官方高表现力大模型音色，以及 **`seed-icl-2.0` 个人声音复刻大模型**（仅需录制 5~20 秒个人清晰语音，通过内置 `clone-voice` 命令即可复制你本人的声音并用你的声音录制整部视频）。
   - **一键切换档位**：每期视频甚至每个分镜均可自由指定 `--tts free`（免费 `edge`）、`--tts pro`（豆包精品音色）或 `--tts my-voice`（你克隆的个人音色）。
3. **“音-字-画”毫秒级零误差一一对应**：
   - 不论使用免费轨还是收费轨，所有单句音频统一归一化为 **24,000 Hz 16-bit 单声道 PCM WAV**，以真实采样点数反算全局唯一 `timeline.json`（彻底消除 MP3 帧头填充在 30 分钟长视频中的数秒累积漂移）。
   - 画面元素弹出/高亮框移动、底部烧录字幕、以及导出的独立 `.srt` 字幕共享同一份毫秒时间戳。
4. **20~30 分钟长视频在 M1 8GB 内存下的高性能与单句增量重渲**：
   - 采用**分镜切片（Scene Slice）+ 动画期 30fps 确定性截帧 + 朗读稳态期内存帧缓冲复用 + Apple `h264_videotoolbox` 硬件编码**，内存占用恒定，20~30 分钟 1080p 视频 1~3 分钟渲染完毕。
   - 单句语音与单页分镜视频均按内容 SHA-256 缓存；改 25 分钟视频里的一句话仅重配 1 句音频、重渲 1 个分镜切片，其余通过 `ffmpeg concat -c copy` 秒级无损合片。
5. **免 `libass` 依赖的高清字幕交付**：
   - 针对本机 Homebrew FFmpeg 未编译 `libass` 的现状，在 HTML 视觉舞台底部直接内建高对比度毛玻璃字幕层（产出烧录版 `.mp4`），并同时产出纯净无烧录版 `.clean.mp4`（内封 `mov_text` 软字幕轨）与独立 `.srt` 字幕文件。

### 1.2 非目标（YAGNI 边界）
- 第一版不开发重型多租户 Web 后台（以 Agent 对话 + 清晰的 `script.yaml` / `script_preview.md` + CLI 工具链完成）。
- 不在本机 8GB 内存中驻留 4GB+ 的重型本地语音大模型（个人声音克隆走云端 `seed-icl-2.0`，不占本地内存）。
- 不依赖生图大模型画整页含小字的 PPT 图，保证中文字体锐利零错字。

---

## 2. 目录与资产结构

```text
视频录制工厂/
├── .env.example                    # 火山豆包语音 & 个人克隆音色配置示例（免费轨无需配置）
├── .gitignore                      # 忽略密钥、音色样本缓存及大体积中间媒体文件
├── README.md                       # 工厂快速上手、免费/收费切换、个人声音克隆与 PPT 录制指南
├── docs/superpowers/specs/         # 设计规格与实施计划文档
├── factory/                        # Python 核心引擎包
│   ├── __init__.py
│   ├── config.py                   # .env、预设档位（free / pro / my-voice）与音色档案管理
│   ├── schema.py                   # Pydantic v2 分镜脚本（9 类模板）与时间轴数据模型校验
│   ├── ingest.py                   # 通用文档提取器（MD/TXT/PDF/DOCX/图片元数据）
│   ├── ppt_ingest.py               # PPTX/幻灯片PDF 专用解析器（备注/图文拆解 & 高清幻灯片栅格化）
│   ├── preview.py                  # 从 script.yaml 生成人类审阅版 script_preview.md
│   ├── tts/
│   │   ├── __init__.py             # Provider 路由工厂（支持 free / pro / my-voice 别名解析）
│   │   ├── base.py                 # TTSProvider 抽象基类与 SHA-256 24kHz PCM WAV 缓存层
│   │   ├── edge.py                 # 【免费主力】微软 edge-tts 免 Key 驱动（转 24kHz PCM WAV）
│   │   ├── macos_say.py            # 【免费离线草稿】macOS say 秒级驱动（转 24kHz PCM WAV）
│   │   ├── volcengine.py           # 【收费高阶+克隆合成】豆包 Seed-TTS 2.0 / Seed-ICL 2.0 驱动
│   │   └── volc_clone.py           # 【个人声音复制】豆包 V3 声音复刻上传、状态查询与试听样音保存
│   ├── timeline.py                 # PCM 采样级拼接、800-sample 帧对齐补齐与 SRT 生成器
│   ├── renderer.py                 # Playwright Chrome 确定性帧步进 + 稳态帧复用 + 硬件编码器
│   ├── assembler.py                # FFmpeg 切片无损拼接、-16 LUFS 响度标准化、软字幕封装
│   ├── qa.py                       # 交付前自动质检与 Contact Sheet 缩略总览图生成
│   └── cli.py                      # 命令行总入口（init / ingest-ppt / clone-voice / preview / build / qa）
├── stage/                          # HTML/CSS 确定性视觉舞台
│   ├── index.html                  # 舞台入口（暴露 window.__setupStage / __loadScene / __seek）
│   ├── stage.css                   # 16:9 与 9:16 响应式栅格、PPT 防遮挡画布、底部字幕安全区
│   ├── themes.css                  # 3 套视觉主题：tech-dark / biz-light / warm-paper
│   └── stage.js                    # 9 类模板渲染器（含 slide_deck 原版 PPT 聚光灯模板）与确定性动画
├── voices/                         # 本地个人音色档案目录（保存声音克隆元数据与试听样音，忽略敏感音频）
└── projects/                       # 每期视频的独立工作目录
    └── <slug>/
        ├── inputs/                 # 用户原始素材（MD/PDF/DOCX/PPTX/图片）
        ├── ingested_context.md     # 自动提取的素材结构、PPT 逐页讲稿备注与图片清单
        ├── script.yaml             # 【阶段一核心真源】结构化分镜与逐句口播脚本
        ├── script_preview.md       # 【阶段一审阅稿】分镜画面 + 口播 + 语音档位 + 预估时长表
        ├── work/                   # 增量构建缓存区
        │   ├── ppt_slides/         # slide_001.png ...（PPT 原画直录导出的高清页图）
        │   ├── ppt_assets/         # slide_001_img_01.png ...（从 PPTX 提取的内嵌原图）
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

## 3. PPT（`.pptx` / 幻灯片 `.pdf`）双模式接入设计（`ppt_ingest.py`）

针对用户投喂 PPT 录制视频的场景，提供两种清晰可控的处理模式：

### 3.1 模式一：原版 PPT 画面直录模式（`--mode preserve`）
适用于已经做好视觉排版的成熟 PPT，要求画面 100% 或高保真沿用原 PPT 页面：
1. **逐页内容与备注抽取**：
   - 使用 `python-pptx` 提取每页标题、正文文本块、表格文本以及 **演讲者备注（`slide.notes_slide`）**。
   - 若某页自带备注讲稿，自动按自然短句切分为该页 `beats/lines` 口播初稿；若无备注，则在 `ingested_context.md` 中标记由 Agent 依据该页内容撰写口语化讲稿（避免生硬照念标题）。
2. **幻灯片高清页面图导出（三级无损/高保真降级链）**：
   - **优先级 1（PDF 矢量直出，100% 像素级还原）**：若用户同时提供了 PPT 导出的同名 `.pdf`（或直接输入幻灯片 `.pdf`），调用 `PyMuPDF (fitz)` 以 `2x~3x` 超采样栅格化为 `1920x1080` 高清 `work/ppt_slides/slide_NNN.png`。
   - **优先级 2（本地 Office 无头转 PDF 再超采样）**：若系统检测到已安装 LibreOffice (`soffice`)，自动无头将 `.pptx` 转为临时 PDF 后交由 `PyMuPDF` 导出高清 PNG。
   - **优先级 3（内置 `pptx-to-html` Chrome 高保真坐标还原器）**：在本机未装 LibreOffice 且仅提供 `.pptx` 时，直接通过 `python-pptx` 解析每页 Slide 的真实 EMU 尺寸、背景填充/背景图、所有 Shape 的精确坐标 `(left, top, width, height)`、字体大小/粗细/RGB 颜色、对齐方式、表格以及内嵌图片（Data URI / 本地文件），生成等比例 HTML 画布并由本机 Google Chrome 截取高清 `slide_NNN.png`。同时在 `ingested_context.md` 提示：若 PPT 含复杂 SmartArt/特殊艺术字，可在 WPS 中“另存为 PDF”放入 `inputs/` 获得 100% 像素级还原。
3. **防字幕遮挡与局部聚光灯（`slide_deck` 模板）**：
   - 默认采用 **`framing: "safe"`**：原版 PPT 页面等比缩放在舞台上方 `88%` 区域（带精致圆角与微投影），底部 `12%` 为专属高清字幕带，**彻底杜绝底部字幕遮挡原 PPT 页脚或最后两行正文**（亦可在 `script.yaml` 设 `framing: "full"` 切换为全屏铺满叠加字幕）。
   - 支持可选的 **`spotlight: {x, y, w, h}`**（百分比坐标 `0~100`）：当讲到 PPT 上的某张子图或某个数据框时，该区域平滑高亮聚焦、其余区域轻微压暗，实现真人讲课般的“指读”效果。

### 3.2 模式二：PPT 素材拆解动态重排模式（`--mode remix`）
适用于文字草稿型 PPT、大纲型 PPT，或希望把横屏 PPT 重制为 `9:16` 竖屏动态视频的场景：
- `python-pptx` 自动将每页文本结构与**所有内嵌图片**（无损导出至 `work/ppt_assets/slide_NNN_img_MM.<ext>`）提取到 `ingested_context.md`，随后编排为 `bullets`、`split_media`、`flow`、`comparison` 等动态逐句弹出模板。

---

## 4. 双轨语音体系：免费引擎 + 收费高拟真 & 个人声音克隆

### 4.1 统一语音档位（Profiles）与输出契约
用户在配置或命令行可通过直观档位一键切换，无需记忆底层参数：

| 档位别名 | 底层 Provider | 费用 | 适用场景 | 默认音色 / 资源 |
| :--- | :--- | :--- | :--- | :--- |
| **`free`**（未配收费 Key 时默认） | `edge`（微软 Edge TTS） | **0 元免费**（免 Key） | 日常普通录制、长视频低成本批量出片 | `zh-CN-YunxiNeural`（男）或 `zh-CN-XiaoxiaoNeural`（女） |
| **`draft`** | `macos_say` | **0 元免费**（纯离线） | 断网环境、20~30 分钟长片秒级排片试看 | macOS 系统中文语音（`Tingting`） |
| **`pro`** | `volcengine` | 火山字数包计费 | 对外正式发布、高拟真播客呼吸感讲解 | `seed-tts-2.0` + `zh_female_vv_uranus_bigtts` 等精品音色 |
| **`my-voice`** | `volcengine`（克隆） | 火山复刻计费 | **用你本人的复制声音录制个人 IP / 汇报视频** | `seed-icl-2.0` + 本地注册的个人 `speaker_id` |

- **统一输出与缓存**：无论哪一档，单句合成结果统一保存为 **`24000 Hz, 16-bit, Mono PCM WAV`**，按 `sha256(provider|resource_id|voice|speed|text)` 持久缓存，相同句子绝不重复请求或重复扣费。

### 4.2 火山引擎 / 豆包语音合成大模型（`volcengine.py`）
- **端点**：`POST https://openspeech.bytedance.com/api/v3/tts/unidirectional`
- **双鉴权兼容**：优先读取 `.env` 中的新版 `X-Api-Key: ${VOLC_API_KEY}`；若未设置则自动兼容旧版 `X-Api-App-Id` + `X-Api-Access-Key`。
- **Resource-Id 智能匹配**：
  - 使用官方 2.0 音色时自动发送 `X-Api-Resource-Id: seed-tts-2.0`；
  - 使用你的个人克隆音色（`S_` / `ICL_` 开头或在 `voices/profiles.json` 中登记为克隆音色）时，自动切换为 `X-Api-Resource-Id: seed-icl-2.0`（支持 `.env` 中通过 `VOLC_CLONE_RESOURCE_ID` 覆盖）。
- **流式 PCM 解码与连接复用**：使用持久 `httpx.Client` 连接池请求 `audio_params: {"format": "pcm", "sample_rate": 24000, "speech_rate": round((speed - 1.0) * 100)}`，按行解析 NDJSON Base64 音频块直写 24kHz WAV，内置 3 次指数退避重试。

### 4.3 个人语音复制 / 声音克隆工作流（`volc_clone.py`）
基于火山豆包官方最新 **声音复刻 V3 接口**（`POST https://openspeech.bytedance.com/api/v3/tts/voice_clone`）：
1. **录音准备**：用户只需用手机或电脑麦克风在安静环境录制一段 **10~20 秒**的自然普通话音频（支持 `.wav` / `.mp3` / `.m4a`，小于 10MB）。
2. **一键注册与复刻命令**：
   ```bash
   # 方式 A：已在火山控制台购买预付费音色槽位（如 S_xxxxxx）
   python3 -m factory.cli clone-voice --audio my_sample.m4a --speaker-id S_xxxxxx --alias my-voice

   # 方式 B：使用后付费自定义音色代号（训练与下载试听样音免费，首次调用正式 TTS 合成时转正计费）
   python3 -m factory.cli clone-voice --audio my_sample.m4a --custom-id kunli_voice_v1 --alias my-voice
   ```
3. **费用安全门禁（防误扣费保护）**：
   - `clone-voice` 上传音频训练完成后（若返回 `demo_audio` 试听链接，自动下载至 `voices/<alias>_demo.wav`），把音色信息写入本地 `voices/profiles.json`。
   - 若为后付费 `custom_speaker_id`，系统默认标记 `confirmed_for_production: false`，提示用户先试听 `voices/<alias>_demo.wav`，执行 `--confirm-activate`（或在对话中确认满意）后才允许用于正式视频批量合成，避免试听不满意却误触发火山后付费槽位转正扣费。

---

## 5. 核心数据契约与采样级“音-字-画”零误差对齐

### 5.1 `script.yaml` 结构契约
```yaml
meta:
  title: "企业级 RAG 架构演进实战"
  subtitle: "从原型验证到千万级文档生产落地"
  aspect_ratio: "16:9"          # "16:9" (1920x1080) 或 "9:16" (1080x1920)
  fps: 30
  theme: "tech-dark"            # "tech-dark" | "biz-light" | "warm-paper"
  tts:
    profile: "free"             # "free" | "draft" | "pro" | "my-voice"（也可显式指定 provider/voice）
    voice: ""                   # 留空则使用该 profile 的默认音色，也可填具体音色 ID
    speed: 1.0
  pacing:
    scene_lead_in_ms: 250
    inter_line_ms: 180
    scene_tail_out_ms: 350

scenes:
  - id: "s01"
    template: "slide_deck"      # 原版 PPT 直录模板示例（其余 8 类动态模板同见 6.2 节）
    slide_image: "work/ppt_slides/slide_001.png"
    framing: "safe"             # "safe"（上方 88% 防遮挡）| "full"（全屏铺满）
    beats:
      - id: "b01"
        lines:
          - text: "大家好，今天我们结合这份架构课件，拆解核心落地方案。"
      - id: "b02"
        spotlight: { x: 52, y: 24, w: 42, h: 55 }  # 讲到第 2 句时自动框选高亮 PPT 右侧架构图区域
        lines:
          - text: "请重点看右侧这张数据流图，检索层被拆成了两级流水线。"
```

### 5.2 800-Sample 帧对齐零累积漂移算法（`timeline.py`）
1. 每个分镜内按真实 `24000 Hz` PCM 采样拼接：`[lead_in 静音] + Line_1 + [inter_line 静音] + Line_2 + ... + [tail_out 静音]`。
2. **帧整数倍补齐**：在 `30fps` 下，每帧严格对应 `24000 / 30 = 800` 个音频采样点。每个分镜末尾自动补齐 `< 800` 个静音采样点，使分镜总采样数严格为 `800` 的整数倍。
3. **数学零漂移保证**：由此每个分镜的音频时长与视频帧时长达到 **0.000ms 硬件采样级恒等**，即使连续拼接 30 分钟（400+ 句、80+ 页分镜），首尾音画与字幕累计误差严格为 **`0.000ms`**。
4. **超长句自动拆分子字幕**：若单条 `line.text` 超过 26 个汉字宽度且含逗号/分号，自动按发音字符数 + 标点停顿权重（逗号折算 2.5 字）无缝拆分为多段单行 `SubtitleCue`，首尾仍严格锁死在该句真实 PCM 起止采样点上。

---

## 6. 视觉舞台与 9 类响应式模板（`16:9` & `9:16`）

### 6.1 确定性帧时钟协议
舞台页面不运行任何自发定时器，暴露纯函数 `window.__setupStage(cfg)`、`window.__loadScene(scene, timeline)` 与 `window.__seek(localMs)`，任何时刻 `t` 的元素动画插值、聚光框位置与底部毛玻璃字幕文本完全由 `localMs` 唯一决定，支持任意乱序跳转与并发切片渲染。

### 6.2 9 类内置模板清单

| 模板名 | 适用场景 | 随每句/每 Beat 开口的动态行为 |
| :--- | :--- | :--- |
| `slide_deck` | **原版 PPT / PDF 课件直录** | 上方安全区展示高清原版幻灯片（绝不挡字幕），支持按 `spotlight` 平滑移动局部高亮聚焦框 |
| `hero` | 视频开场封面、核心主题页 | 标签、主副标题与装饰几何背景平滑上浮聚焦 |
| `section` | 20~30 分钟长视频大章节过渡页 | 大号章节号与全片目录进度高亮切换至当前章节 |
| `bullets` | 3~5 条核心观点、方法论清单 | 已讲卡片保持可见，正讲的第 `N` 张要点卡片滑入并呈主题色描边高亮 |
| `split_media` | 本地截图/PPT 提取配图 + 要点解读 | 一侧展示配图（支持缩放聚焦），另一侧文字解读卡随口播逐条弹出 |
| `flow` | 操作步骤、链路架构（3~6 步） | 流程节点与连接箭头按口播节奏逐级点亮推进 |
| `comparison` | 方案优劣对照、前后变革对比 | 双栏对照维度按讲解进度逐行展开 |
| `quote_code` | 核心金句引述、代码/配置逐段走读 | 代码块随口播移动 `highlight_lines` 高亮行遮罩与旁注说明 |
| `summary` | 关键量化数据指标卡或全片总结页 | 核心数字指标卡片依次弹出并收束行动结论 |

---

## 7. M1 8GB 长视频极速切片渲染与无损合片

1. **智能稳态帧复用（Smart Static-Hold Acceleration）**：
   - `renderer.py` 自动识别每页分镜内的**动画活跃窗口**（页面转场、卡片/聚光框过渡约 `450ms` 及字幕切换帧）与**朗读稳态窗口**（画面与当句字幕静止期，占长视频 75%~85% 帧数）。
   - 活跃帧调用本机 Google Chrome (`channel="chrome"`) `window.__seek(t_ms)` 截取高质量帧；稳态帧直接在 Python 内存中零拷贝复用上一帧字节流推入 `ffmpeg` 管道。
   - 编码优先启用 Apple M1 硬件编码 `h264_videotoolbox -b:v 8M -pix_fmt yuv420p`（自动回退 `libx264`），使 20~30 分钟 1080p 视频在 8GB 内存机器上仅需 1~3 分钟即可稳定渲染完成。
2. **无损拼接与响度标准化（`assembler.py`）**：
   - 全片 WAV 母带执行 `loudnorm=I=-16:TP=-1.5:LRA=11` 统一口播响度，编码 `AAC 192k`；
   - 所有分镜视频流通过 `ffmpeg concat -c:v copy` 秒级无损合片，同时产出带烧录字幕的 `<slug>.mp4`、内封软字幕的 `<slug>.clean.mp4`（可通过 `--skip-clean` 跳过以提速）与独立 `<slug>.srt`。

---

## 8. CLI 接口与自动化质检验收

### 8.1 CLI 命令全集
```bash
# 1. 初始化新项目并解析 inputs/ 下的通用文档（MD/TXT/PDF/DOCX/图片）
python3 -m factory.cli init projects/<slug>

# 2. 导入 PPTX 或幻灯片 PDF（支持 preserve 原画直录模式 / remix 动态重排模式）
python3 -m factory.cli ingest-ppt <deck.pptx|deck.pdf> --project projects/<slug> [--mode preserve|remix]

# 3. 个人语音复制（上传 10~20 秒个人录音，复刻专属音色并保存试听样音）
python3 -m factory.cli clone-voice --audio <my_voice.m4a> [--speaker-id S_xxx | --custom-id my_voice_01] [--alias my-voice]

# 4. 校验 script.yaml 并生成供人工确认的 script_preview.md
python3 -m factory.cli preview projects/<slug>

# 5. 一键配音、对齐、切片渲染、合片与自动质检（可随时用 --tts 切换免费/收费/个人克隆音色）
python3 -m factory.cli build projects/<slug> [--tts free|draft|pro|my-voice] [--aspect 16:9|9:16] [--skip-clean]

# 6. 单独执行成品自动质检
python3 -m factory.cli qa projects/<slug>
```

### 8.2 自动化质检门禁（`qa.py`）与测试覆盖
- **质检 4 项硬指标**：① 音轨、画轨与 `timeline.json` 总时长最大偏差 `<= 50ms`；② `.srt` 字幕时间戳严格递增无重叠无越界；③ 各分镜中点抽帧非黑屏/白屏并自动拼出 `output/contact_sheet.jpg`；④ 音频流有效非静音。
- **自动化测试套件**：覆盖 9 类模板 Schema 校验、PPTX 解析（标题/备注/内嵌图提取 + `pptx-to-html` 页面还原）、`timeline.py` 800-sample 零漂移数学验证、豆包 V3 合成与 V3 声音复刻接口协议测试，以及免费轨 `edge` 端到端实测出片验收。
