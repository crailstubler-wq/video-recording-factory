# knowledge-explainer（文档知识图解讲解 Skill）

## 适用场景

将技术文档、行业报告、长篇文章（`.md` / `.txt` / `.docx` / `.pdf` / `.html`）与可选配图自动梳理为结构化分镜，利用动态信息图模板（`hero`、`section`、`bullets`、`flow`、`comparison`、`split_media`、`quote_code`、`summary`）生成节奏清晰、逻辑直观的知识讲解视频。

## 核心约束

- **`source_visual: generated_from_templates`**：根据叙事逻辑与受众画幅（`16:9` / `9:16`）选择最合适的程序化舞台模板，呈现机制、流程与对比，而非简单堆砌大段文字。
- **`narration: creative_with_evidence`**：允许对原始材料进行口语化重组与科普讲解，但所有关键数值、结论与限制条件必须源自项目原始输入资料，严禁编造数据或客户案例。
- **`external_upload: deny_by_default`**：仅读取项目本地素材库，默认禁止未授权外部上传或联网抓取。

## 允许的工具白名单

`ingest_docs` → `extract_evidence` → `direct_script` → `polish_narration` → `synthesize_audio` → `build_timeline` → `render` → `qa`

## 质量门（Quality Gates）

1. `grounded_facts_with_sources`：分镜主张、指标数值与原文档一致，无臆造承诺。
2. `valid_template_assets`：所有引用配图均存在于本地项目目录并可通过解码检查。
3. `synchronized_cues`：字幕切分与 24kHz 音频采样时间轴精确同步。
4. `layout_integrity`：舞台内容不超出安全边界，无遮挡或溢出。
5. `full_decode`：成品 MP4 完整可解码并通过自动化质检。
