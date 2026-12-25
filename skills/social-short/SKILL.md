# social-short（60 秒竖屏短视频 Skill）

## 适用场景

将单点洞察、文章精华或热议概念浓缩为 **30～60 秒、`9:16` 竖屏** 快节奏知识短视频（适配抖音、小红书视频与视频号）。默认配套 `editorial-paper` 视觉主题：高对比衬线钩子、陶土红冲突关键词、同位词反转动画与极简短字幕。

## 核心约束

- **`source_visual: generated_from_templates`**：全程采用程序化舞台模板（`hero`、`keyword_morph`、`metric_chart`、`quote_excerpt`、`summary`），一屏仅承载 1 个强视觉焦点，禁止信息堆砌。
- **`narration: creative_with_evidence`**：允许强冲突提问与反差句式开场，但所有核心数据、对比与原话必须源自项目输入资料，严禁捏造统计数字。
- **`external_upload: deny_by_default`**：仅读取项目本地素材库。

## 四段式快节奏结构（30～60 秒）

1. **0～3s 冲突钩子（`hero`）**：第一句直接抛出反直觉结论或高频痛点，禁止“大家好今天聊……”式寒暄。主标题仅用 `**关键词**` 标记 1 个核心冲突词。
2. **误区反转（`keyword_morph`）**：用共享基线词替换（如把旧直觉划线替换为真实动作），一眼建立认知差。
3. **单一强证明（`metric_chart` 或 `quote_excerpt`）**：只挑 1 组最硬的数字对比或 1 段最有力原话划线，不贪多。
4. **一句带走（`summary`）**：沉淀 1～2 条可立刻执行的行动规则，干脆收束并回扣开场冲突。

## 文案与排版硬规矩

- **单行 ≤ 18 汉字**：每条口播短句控制在 10～18 个汉字以内，确保 `9:16` 字幕稳定 ≥ 30px、换屏节奏利落。
- **静音可读**：关掉声音只看主画面与字幕，观众依然能瞬间看懂钩子、反转与证据数字。
- **零废话过渡**：禁止只预告下一幕（“接下来看第二点”）或机械复读屏幕标签的空洞台词，每句话都必须推进新信息。
- **100% 要点覆盖**：每个条目、柱状图或划线片段必须绑定对应 `beat.reveal_index`。

## 推荐默认参数

- `meta.aspect_ratio`: `"9:16"`
- `meta.theme`: `"editorial-paper"`
- `meta.target_duration_sec`: `45`
- `meta.bgm`: `"warm-piano"`
- `meta.sfx`: `true`
- `meta.pacing`: `scene_lead_in_ms: 150`, `inter_line_ms: 120`, `scene_tail_out_ms: 240`

## 允许的工具白名单

`ingest_docs` → `extract_evidence` → `direct_script` → `polish_narration` → `synthesize_audio` → `build_timeline` → `render` → `qa`

## 质量门（Quality Gates）

1. `grounded_facts_with_sources`：数据与原话可追溯至本地输入资料。
2. `valid_template_assets`：引用资源存在且可正常解码。
3. `synchronized_cues`：字幕与 24kHz 音频采样精确同步。
4. `layout_integrity`：无溢出重叠，竖屏字幕可读字号达标。
5. `content_coverage`：所有动态要点与划线片段均完整展示。
6. `full_decode`：成品 MP4 经 FFmpeg 音视频完整解码零报错。
