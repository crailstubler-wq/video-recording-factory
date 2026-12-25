# editorial-science（纸感杂志科普讲解 Skill）

## 适用场景

将科普文章、技术原理解析、研究报告或行业洞察（`.md` / `.txt` / `.docx` / `.pdf` / `.html`）改编为 **60～90 秒、`9:16` 竖屏** 的精品杂志风科普讲解视频。默认配套 `editorial-paper` 视觉主题：暖米白纸感底纹、衬线标题、陶土红（`#B93822`）冲突关键词强调、极简细线分割与高对比底部字幕条。

## 核心约束

- **`source_visual: generated_from_templates`**：完全使用程序化舞台模板（`hero`、`bullets`、`flow`、`comparison`、`quote_code`、`summary`）生成扁平印刷感画面，拒绝高饱和霓虹渐变与圆角卡片堆砌。
- **`narration: creative_with_evidence`**：允许采用提问、类比与反直觉开场降低理解门槛，但所有核心机制、数据与事实结论必须有输入资料依据；类比必须明确作为比喻，严禁编造论文、数据或实验数字。
- **`external_upload: deny_by_default`**：仅读取项目本地素材，默认禁止未授权外部上传或联网抓取。

## 六段式叙事结构（建议总时长 60～90 秒）

1. **冲突钩子（0～5s，`hero`）**：前 3 秒抛出一个反直觉问题或认知冲突，主标题仅高亮 1～2 个陶土红关键词（使用 `**关键词**` 或 `[[关键词]]` 标记）。
2. **具象案例（5～18s，`bullets`）**：给出 2～3 个观众在生活中真遇到过的典型现象，每个要点标题短促有力。
3. **机制拆解（18～38s，`flow`）**：用 3 步线性因果链（STEP 01 → 02 → 03）讲清楚“为什么会这样”。
4. **误区对照（38～55s，`comparison`）**：用双栏细线对比表破除最常见的 2～3 个错误直觉，右侧栏点出真实机制。
5. **关键洞察（55～70s，`quote_code` 引言模式 或 `bullets`）**：沉淀一句值得截图转发的判断，留白克制。
6. **行动收束与回扣（70～90s，`summary`）**：提炼 2～3 条可立刻上手的行动规则，最后一句话回扣开场问题。

## 视觉焦点与排版规范

- **一屏一个视觉焦点**：每页只承担一个核心认知任务；避免同时塞入长段背景与多组数据。
- **字体与留白**：主标题与金句使用衬线体，标签与说明使用无衬线体；保持充裕边距与呼吸感。
- **陶土红克制强调**：每张标题或要点最多突出 1 个冲突词（如 `**猜下一个字**`、`[[一本正经]]`），禁止整句染红。
- **100% 要点覆盖**：凡使用 `bullets`、`flow`、`comparison`、`summary`，每个 `item`/`row` 必须配置对应 `beat.reveal_index`，不得遗漏未展示条目。
- **竖屏字幕节奏**：单条字幕控制在 10～18 个汉字以内，短句快切，确保 `9:16` 字幕字号稳定 ≥ 24px（推荐 34～40px），严禁长段落塞满字幕带。
- **静音可读**：关掉声音只看画面与短字幕，观众也必须能立刻抓到核心结论、数据变化与因果转折。
- **禁止废话旁白**：严禁只预告下一幕（如“下面我们来看第二点”）或机械复读屏幕标签的空洞台词；每句话都必须推进新信息、新证据或新判断。

## 推荐默认参数

- `meta.aspect_ratio`: `"9:16"`
- `meta.theme`: `"editorial-paper"`
- `meta.fps`: `30`
- `meta.pacing`: `scene_lead_in_ms: 200`, `inter_line_ms: 140`, `scene_tail_out_ms: 300`

## 允许的工具白名单

`ingest_docs` → `extract_evidence` → `direct_script` → `polish_narration` → `synthesize_audio` → `build_timeline` → `render` → `qa`

## 质量门（Quality Gates）

1. `grounded_facts_with_sources`：关键机制与事实均有资料依据，不虚构数据或引用。
2. `valid_template_assets`：如使用配图，本地文件存在且可正常解码。
3. `synchronized_cues`：字幕与 24kHz 音频采样时间轴精确同步。
4. `layout_integrity`：无画面溢出、无字幕重叠，竖屏字幕字号可读性 telemetry 达标。
5. `content_coverage`：每个动态场景的所有要点条目均被时间轴 beat 完整覆盖展示。
6. `full_decode`：成品 MP4 经 FFmpeg 完整音视频解码通过零报错。
