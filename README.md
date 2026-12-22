# 视频录制工厂

将讲稿与画面素材编排为配音视频，或导入 PPTX / 幻灯片 PDF 生成初稿。支持**本地 Web 可视化工作台**（`python3 -m factory.cli ui`）与命令行（`python3 -m factory.cli`）双入口，两者共享同一套项目目录与渲染引擎。

## 快速启动本地 Web 工作台

```bash
python3 -m factory.cli ui
```

默认仅监听本机 `http://127.0.0.1:8765` 并自动打开浏览器（支持 `--port` 与 `--no-open`），提供：
- **PPT 原画锁定讲解模式**：拖入 PPTX / 幻灯片 PDF（支持同时拖入同名 `.pptx` + `.pdf`），锁定原版 PPT 画面不动，左侧缩略页码目录 + 右侧真实舞台预览与拖拽聚光框，专注写/润色讲稿与同步字幕；
- **普通文档双模式编导**：上传 MD / TXT / PDF / DOCX 与配图后，支持**AI 智能编导**（输入录制需求，自动选用 8 类动态图文模板、分离画面卡片与口语讲稿并调度配图）或**免费规则快拆**；
- **AI 口语润色**：支持「润色本页 / 润色全片 / 一键撤销」，在「声音与设置」页精简为「语音服务配置」与「AI 润色与编导配置」两张清晰卡片（本机已登录百炼 `bl` CLI 时免填 Key 自动可用，也支持自定义 OpenAI 兼容接口或完全关闭）；
- **录制与成片交付**：单并发防爆内存后台构建 + SSE 实时四阶段日志、在线播放成片（带字幕/纯净版切换）、4 项质检报告、`contact_sheet.jpg` 与 MP4/SRT 下载；
- **个人声音克隆**：上传 10~20 秒个人录音，后付费/预付费说明清晰展开，支持页面试听样音与确认激活。

## 安装与运行环境

使用 Python 3.10+，在项目根目录执行：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m playwright install chromium
python -m factory.cli --help
```

还需要 PATH 中有 `ffmpeg` 和 `ffprobe`。渲染方案使用 Chrome/Playwright 和 FFmpeg；当前计划实现面向 macOS，使用系统 `say` 和 VideoToolbox 编码器。`draft` 语音需要 macOS；`free` 使用需要联网的 Edge TTS；`pro` 和个人声音使用火山引擎，需要有效凭据和相应服务权限。网络、云服务可用性、价格及速度均不作保证，请以服务商当前条件和实际运行结果为准。

## 普通文档工作流

把 MD、TXT、PDF、DOCX 和图片放入项目的 `inputs/`，再执行：

```bash
python -m factory.cli init projects/demo
```

这一步扫描素材并写入 `ingested_context.md`，**不会自动生成讲稿**。需由人工或 Agent 根据摘要编写 `projects/demo/script.yaml`。例如：

```yaml
meta:
  title: 示例讲解
  tts:
    profile: draft
scenes:
  - id: s01
    template: hero
    title: 欢迎
    beats:
      - id: b01
        lines:
          - text: 欢迎观看这段讲解。
```

```bash
python -m factory.cli preview projects/demo
# 审阅并修改 script.yaml 和 script_preview.md 后：
python -m factory.cli build projects/demo --tts draft
python -m factory.cli qa projects/demo
```

`preview` 校验脚本并生成审阅稿；应编辑 `script.yaml`，再重新生成预览。`build --aspect 9:16` 可覆盖画幅，`--skip-clean` 跳过纯净版视频；覆盖选项会写回脚本。构建预期在 `output/` 产生 MP4、SRT、缩略总览和质检报告，默认还生成含软字幕的纯净版。构建自动执行质检，失败时返回非零状态。

## PPT / PDF 工作流

```bash
python -m factory.cli ingest-ppt /path/to/deck.pptx --project projects/slides --tts draft
python -m factory.cli preview projects/slides
# 审阅、修改 script.yaml 后：
python -m factory.cli build projects/slides --tts draft
```

PPTX 优先读取演讲者备注，缺少备注时从页面文字生成讲稿初稿；PDF 从页面文字生成初稿。请逐页核对画面与讲稿。同目录同名 PDF 且页数一致时优先作为 PPTX 画面；否则尝试 LibreOffice 转换，最后使用浏览器简化重绘。字体、复杂对象和布局可能不同，PDF 也不保证像素级还原。重新导入会覆盖生成的脚本和页面素材，请先备份需要保留的修改。

## 语音配置

`--tts free` 优先使用联网的 Edge TTS；在 macOS 上如果 Edge 不可用，会提示并切换到系统语音，音色会发生变化。`--tts draft` 使用 macOS 系统语音，`--tts pro` 使用火山语音；也可指定已注册的声音别名。火山配置参考 `.env.example`，复制为项目根目录的 `.env` 后填写凭据，不要提交该文件。个人声音复刻示例：

```bash
python -m factory.cli clone-voice --audio /path/to/voice.wav --speaker-id S_xxxxxx --alias my-voice
# 或使用后付费自定义 ID：
python -m factory.cli clone-voice --audio /path/to/voice.wav --custom-id my_voice_01 --alias my-voice
python -m factory.cli confirm-voice --alias my-voice
python -m factory.cli build projects/demo --tts my-voice
```

复刻和收费语音的真实请求需要可用凭据、服务权限与网络，需另行联调；后付费音色应先试听再确认。生成视频前请审阅讲稿与音色，并根据实际服务条款确认费用。
