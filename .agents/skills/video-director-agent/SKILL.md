---
name: video-director-agent
description: >
  Human-in-the-loop Director Agent workflow for turning documents, reports, articles, or topics into
  stormzhang-style 3:4 60fps editorial-motion explainer videos using the video-recording-factory
  rendering, TTS, BGM ducking, and QA engine. MUST USE when the user wants to turn a document/topic
  into a bespoke animated explainer, asks for "制片智能体", "按四关口做一期视频", "先规划剧本再做动效",
  or wants stormzhang/Vox-style custom visual metaphors instead of rigid form templates.
  NOT for original-PPT slide-locked lecture recording (use the Web UI / ppt-lecture workflow directly).
---

# Video Director Agent — 四关口制片智能体工作流

将「**创意大脑（读料剪裁、策划剧本、定制每幕视觉隐喻、写 60fps 动效代码、真眼审图精修）**」交给智能体，将「**工业手脚（24kHz 采样级配音与静音裁剪、时间轴、60fps 渲染、BGM 闪避、12 项自动质检）**」交给本仓库底层执行引擎。

## 适用边界与“自动剪裁/剪片”说明

- **本 Skill 负责**：
  1. **内容智能剪裁**：将长文档/报告/网页提炼剪裁为紧凑的 5~8 幕（~60~150 秒）反常识高密度剧本，并可按需再剪裁为 3:4 小红书版 / 9:16 60 秒快讲版 / 16:9 横屏版；
  2. **逐幕定制 60fps 视觉隐喻**：每幕使用 `code_motion`（基于 `stage/motion_engine.js` 的受限沙箱与高阶弹簧画笔库 `M`）按当期内容量身编写动效代码，**严禁把上一期视频的隐喻硬套到新选题**；
  3. **全自动声画剪辑合片**：由工厂自动完成 24kHz 采样级静音裁剪、转场拼接、BGM 侧链闪避、转场微音效与裸字字幕同步。
- **本 Skill 不负责**：
  - 原版 PPT 锁稿录课（走 Web 工作台 `http://127.0.0.1:8765` 的 `ppt-lecture` 流水线）；
  - 对已有实拍长视频做画面切片/删气口剪辑（如需处理实拍素材需另建视频剪辑流程）。

---

## 硬性四关口执行协议（严禁跳关！）

### 关口 ①｜通读素材 → 内容剪裁 & 剧本共创（不写代码、不渲染）
1. 完整阅读用户提供的原始素材（若为 `.docx` / `.pdf`，先调用 `factory.ingest.ingest_project_inputs(project_dir)` 提取正文与内嵌原图）。
2. 提炼一个清晰的**核心冲突 / 反常识钩子**，把素材剪裁成 **5~8 幕**、结构递进的口播剧本（默认目标 90~120 秒，或严格按用户指定时长），每条字幕短句控制在 **10~24 汉字**，且所有事实与数字必须附带原文 `evidence` 依据。
3. **停下来向用户交付剧本大纲，等待确认。**

### 关口 ②｜逐幕量身定制“视觉隐喻分镜”（不硬套旧模板）
1. 与关口 ① 一起或紧随其后，用自然语言向用户说明**每一幕演什么具象画面**、为什么贴合这一幕的核心逻辑，以及整片的**暖石纸底（`light`）↔ 炭黑暗场（`dark`）**情绪交替节奏。
2. 检查清单：
   - 每幕只演 **1 个核心视觉隐喻**，杜绝 50 字以上的文字列表卡；
   - 严禁复用与本题语义无关的旧隐喻（例如把“攻防穿墙”套到“物理隔离架构”）；
   - 明确确认画幅（默认 `3:4` `1080×1440`、`60fps`、`editorial-motion`、`minimal-doc` BGM + 微音效）与配音音色（未经授权不切换付费高危通道，优先复用用户已配置音色）。
3. **用户明确回复确认后，才允许进入关口 ③。**

### 关口 ③｜先配音拿毫秒轴 → 逐幕写 60fps 动效代码 → 真眼逐帧审图精修
1. **必须先合成语音拿到精确时间轴**：
   - 在 `projects/<独立新作品名>/` 创建独立项目（不覆盖用户旧作品），写入已确认口播的 `script.yaml`，运行 `build_timeline_and_srt` 生成精确到毫秒的 `work/timeline.json`（每幕每一拍 `[local_start_ms..local_end_ms]`）。
2. **对照精确毫秒时间轴编写 `code_motion`**：
   - 详细 API 见 [references/motion-toolkit-m.md](references/motion-toolkit-m.md)；
   - 每幕动效必须精确踩在 `M.beat(0)`、`M.beat(1)`… 的 `start` 毫秒点上发生演进；
   - 顶部标题统一用 `M.headline(part1, part2)`，所有主图形与标签严格留在安全区 `y ∈ [M.safeTop + 20, M.safeBottom - 20]`，底部给裸字字幕留足呼吸空间；
   - 所有位移、缩放用 `M.spring(...)`，曲线用 `M.path(...)` 亚像素连续绘制。
3. **强制真眼审图闭环（渲染全片 MP4 前必做！）**：
   运行配套审图脚本校验语法、沙箱安全、布局零溢出，并导出每幕中段+高潮两帧拼图：
   ```bash
   python3 .agents/skills/video-director-agent/scripts/audit_code_motion.py \
     --project "projects/<作品名>" \
     --out-dir "<临时审图目录>"
   ```
   - **必须用 `read_file` 亲自肉眼检查生成的 `audit_grid.jpg`（以及复杂幕的高清原图）**；
   - 凡发现哪怕 1 处文字压线、胶囊被卡片遮挡、元素过于稀疏或语义不清，**立即修改对应幕的 `motion_code` 并重跑 `audit_code_motion.py` 复核**，直到全部镜头零瑕疵！

### 关口 ④｜工厂一键 60fps 合片 + 12 项自动质检 + 交付复核
1. 确认脚本与配音阶段锁后，调用工厂正式构建命令（默认 `--skip-clean` 提速；若用户需要纯净版则去掉该参数）：
   ```bash
   python3 -m factory.cli build "projects/<作品名>" --skip-clean
   ```
2. 核查 `output/qa_report.json`：确保 `passed: true`、`duration_sync` 达标、`layout_integrity` 零重叠、`visual_pace: ok`、`voice_consistency` 零意外回退、`fact_grounding` 全部核验。
3. 若需独立交付终审，联动仓库内 [video-verify](../video-verify/SKILL.md) 技能校验最终成片音画与字幕。
4. 向用户交付可点击的成品 MP4、SRT 字幕、审图总览图及本地工作台预览入口（`http://127.0.0.1:8765`）。

---

## 铁律与常见踩坑避雷

- **严禁跳过关口 ①② 直接出片**：未经用户确认剧本与每幕隐喻，绝不直接渲染整片。
- **严禁在 `code_motion` 里使用禁用全局对象**：禁止 `window` / `document` / `fetch` / `eval` / `setTimeout` / `constructor` 等，只调用 `(ctx, M, Math)`。
- **先配音再定动效踩点**：不要盲猜秒数，必须读取真实 `work/timeline.json` 的 `local_start_ms` 或在代码里始终通过 `M.beat(i).start` 驱动，这样即便微调语速或换音色，声画依然 100% 精准踩点。
- **浏览器规则**：若需在浏览器中打开页面验收，严格遵循仓库 `AGENTS.md` 使用 `ego-browser`（仓库既有 `factory/renderer.py` 与 `audit_code_motion.py` 内部离线渲染流程除外）。
