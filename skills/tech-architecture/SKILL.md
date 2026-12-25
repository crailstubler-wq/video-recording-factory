# tech-architecture（技术架构解析 Skill）

## 适用场景

将系统设计文档、RFC、技术白皮书、源码分析或性能复盘（`.md` / `.txt` / `.docx` / `.pdf` / `.html`）转化为 **16:9 横屏** 工程蓝图风技术讲解视频（推荐 120～240 秒）。默认配套 `blueprint-tech` 深海军蓝毫米网格主题：等宽索引、青琥珀双色标注与清晰因果图解。

## 核心约束

- **`source_visual: generated_from_templates`**：优先采用工程化图解模板（`hero`、`cause_chain`、`flow`、`quote_code`、`metric_chart`、`timeline`、`comparison`），拒绝空洞口号式排版。
- **`narration: creative_with_evidence`**：所有延迟数据、吞吐量、缓存命中率、边界条件与代码片段必须源自项目本地文档或实测输出，严禁凭空捏造 benchmark 数字。
- **`external_upload: deny_by_default`**：仅读取项目本地源码与技术文档。

## 五段式工程叙事结构

1. **系统瓶颈（`hero`）**：直指最核心的性能、可靠性或耦合瓶颈，明确约束与目标。
2. **根因拆解（`cause_chain`）**：按 `原因 → 机制 → 影响` 串联故障或低效传导路径，定位真正根因。
3. **架构流转（`flow`）**：用 3～4 步清晰展示改造后的数据流、控制流或缓存隔离边界。
4. **代码与基准证据（`quote_code` / `metric_chart`）**：关键代码逐行高亮走读，并用实测前后对比柱状图量化收益。
5. **演进路线（`timeline`）**：用时间轴梳理分阶段落地、兼容性约束与后续优化重点。

## 视觉图标与表达规范

- **克制使用技术 SVG 图标**：为关键模块选配内置工程图标（如 `cpu`、`database`、`git_branch`、`shield`、`layers`、`lock`、`bolt`、`terminal`、`network`），强化模块语义而不喧宾夺主。
- **严谨精确**：保留真实字段名、协议名与单位（如 `ms`、`24kHz`、`MiB`、`p99`），避免模糊含混的类比代替机制解释。
- **静音可读 + 零废话**：代码高亮行与图表数值独立自明；口播解释“为什么这样设计”而非逐字朗读屏幕标签。
- **100% 要点覆盖**：每个因果节点、流程步骤、图表条目与时间轴节点必须绑定对应 `beat.reveal_index`。

## 推荐默认参数

- `meta.aspect_ratio`: `"16:9"`
- `meta.theme`: `"blueprint-tech"`
- `meta.target_duration_sec`: `180`
- `meta.bgm`: `"tech-pulse"`
- `meta.sfx`: `false`

## 允许的工具白名单

`ingest_docs` → `extract_evidence` → `direct_script` → `polish_narration` → `synthesize_audio` → `build_timeline` → `render` → `qa`

## 质量门（Quality Gates）

1. `grounded_facts_with_sources`：指标、边界与代码引用与本地文档/实测一致。
2. `valid_template_assets`：引用图片与素材存在且可正常解码。
3. `synchronized_cues`：字幕与 24kHz 音频采样精确同步。
4. `layout_integrity`：代码自动缩字与图解无溢出重叠。
5. `content_coverage`：所有流程、因果与基准条目均完整覆盖展示。
6. `full_decode`：成品 MP4 完整音视频解码零报错。
