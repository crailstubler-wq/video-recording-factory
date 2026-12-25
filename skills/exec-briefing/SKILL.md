# exec-briefing（高管决策汇报 Skill）

## 适用场景

将经营分析、季度复盘、项目立项材料或战略报告（`.md` / `.txt` / `.docx` / `.pdf` / `.html`）提炼为 **16:9 横屏** 高管决策简报视频（推荐 90～180 秒）。默认配套 `biz-light` 浅色出版主题：克制网格、高对比数据层级、零多余修饰。

## 核心约束

- **`source_visual: generated_from_templates`**：优先使用高信息效率商业模板（`hero`、`metric_chart`、`comparison`、`quote_excerpt`、`flow`、`summary`），一页讲清一个判断。
- **`narration: creative_with_evidence`**：所有 KPI、财务口径、里程碑与限制条件必须严格源自输入资料；无来源数字严禁编造或外推。
- **`external_upload: deny_by_default`**：严禁未经授权将经营资料上传外部服务。

## 金字塔汇报结构

1. **结论先行（`hero` 或 `summary`）**：开场直接陈述核心判断与本次需要拍板的决策事项，不要先铺陈漫长背景。
2. **核心 KPI 影响（`metric_chart`）**：量化变化幅度、同比/环比或成本收益对比，标明单位与数据口径。
3. **方案权衡（`comparison`）**：用结构化对比表呈现备选方案在收益、成本、周期与风险上的取舍。
4. **约束与风险出处（`quote_excerpt`）**：直接引用报告中的关键限制条件、合规边界或例外条款，并标明来源与页码。
5. **决策与下一步（`flow` / `summary`）**：明确负责人、关键节点与验收指标，确保听完即可行动。

## 表达规范

- **克制、精准、去寒暄**：避免夸张营销形容词、空洞口号与情绪渲染；用事实和权衡说话。
- **静音可读**：管理层在会议间隙静音浏览时，仅凭标题结论与图表数值就能抓到核心信息。
- **证据绑定**：关键指标幕尽量附上 `evidence` 来源路径、章节或页码，方便会后追查。
- **100% 要点覆盖**：每个对比行、图表条目与行动步骤均须对应 `beat.reveal_index`。

## 推荐默认参数

- `meta.aspect_ratio`: `"16:9"`
- `meta.theme`: `"biz-light"`
- `meta.target_duration_sec`: `150`
- `meta.bgm`: `"minimal-doc"`
- `meta.sfx`: `false`

## 允许的工具白名单

`ingest_docs` → `extract_evidence` → `direct_script` → `polish_narration` → `synthesize_audio` → `build_timeline` → `render` → `qa`

## 质量门（Quality Gates）

1. `grounded_facts_with_sources`：KPI 与判断全部来自项目输入材料，不虚构口径。
2. `valid_template_assets`：所有配图素材本地存在且可解码。
3. `synchronized_cues`：字幕与 24kHz 音频采样精准同步。
4. `layout_integrity`：版式无溢出遮挡，横屏字幕清晰易读。
5. `content_coverage`：所有对比行与图表条目均完整展示。
6. `full_decode`：成品 MP4 完整音视频解码零报错。
