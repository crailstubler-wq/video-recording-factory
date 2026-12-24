# ppt-lecture（PPT 原画课程讲解 Skill）

## 适用场景

将已有 `.pptx` 或幻灯片 `.pdf` 课件转化为具备同步口播配音、底部字幕与精准元素聚光标注的专业课程视频，适用于企业培训、售前方案讲解、专业课程录制等要求**原画不变、原稿不被改写**的场景。

## 核心约束

- **`source_visual: locked`**：严格保持原 PPT/PDF 每页版式、顺序与原画渲染结果，不重新排版或篡改图表数据。
- **`narration: preserve_when_locked`**：
  - 使用 `highlight_only` 模式时，严格锁定当前分镜中全部台词原文（含用户手工修改的 `text` 与 `tts_text`），绝不用旧备注覆盖，绝不增删 Beat 或改写台词。
  - 使用 `preserve_notes` 模式时，已有演讲者备注的页面保持原稿，仅为无备注页补写自然课程口播。
- **零幻觉重点标注**：只接受同页 `ppt_structure.json` 中真实存在的 `element.id`，用已有几何 `bbox` 生成 `SpotlightRect`；元素不存在或目标不明确时退化为 `None`，绝不编造坐标。
- **`external_upload: deny_by_default`**：默认仅在本地处理，不未经授权上传原始课件。

## 允许的工具白名单

`parse_ppt` → `read_notes` / `map_elements` → `annotate_beats` → `synthesize_audio` → `build_timeline` → `render` → `qa`

> 注意：`tools.allow` 代表本 Skill 的能力边界，实际云端 TTS/LLM 调用仍须遵守用户项目配置与授权。

## 质量门（Quality Gates）

1. `locked_text_unchanged`：锁定台词逐字与读音覆盖 100% 不变。
2. `original_slide_order`：幻灯片页序与原画引用保持一致。
3. `valid_focus_targets`：所有聚光框均来自同页真实元素几何坐标，无越界或臆造目标。
4. `synchronized_cues`：字幕时间戳与 24kHz 音频时间轴严格对齐。
5. `full_decode`：成品 MP4 与纯净版完整可解码并通过 `factory.qa` 检查。
