/**
 * Single centralized state tree and pure derived selectors (SSOT).
 */

export const TEMPLATE_GROUPS = [
  {
    label: "极简信息动效 (60fps)",
    options: [
      ["code_motion", "AI 专属动效代码 (code_motion)"],
      ["motion_metaphor", "视觉隐喻剧场 (撞墙/节点流/阶梯)"],
      ["motion_ui_card", "真实 UI 交互卡 (篡改/公告/证言)"],
      ["motion_matrix", "象形数量矩阵爆发 (1→N)"],
      ["motion_trend", "柱线趋势与多米诺 (亮/暗场)"],
    ],
  },
  {
    label: "常用排版",
    options: [
      ["slide_deck", "原版 PPT 画布"],
      ["hero", "封面页"],
      ["section", "章节过渡"],
      ["bullets", "要点卡片"],
      ["split_media", "图文对照"],
      ["comparison", "双栏对比"],
      ["summary", "指标总结"],
    ],
  },
  {
    label: "科普与图解",
    options: [
      ["flow", "流程步骤"],
      ["timeline", "时间轴演进"],
      ["cause_chain", "因果链拆解"],
      ["metric_chart", "数据柱状图"],
      ["keyword_morph", "同位词替换"],
      ["cutaway_3d", "3D 剖面动画 (cutaway_3d)"],
    ],
  },
  {
    label: "引用与代码",
    options: [
      ["quote_excerpt", "原文真迹微距"],
      ["quote_code", "金句与代码"],
    ],
  },
];

export const TEMPLATES = TEMPLATE_GROUPS.flatMap((g) => g.options);

export const THEME_OPTIONS = [
  { value: "editorial-motion", label: "极简动效", swatch: "#EAE6DE" },
  { value: "tech-dark", label: "深色科技", swatch: "#0f172a" },
  { value: "biz-light", label: "浅色商务", swatch: "#e2e8f0" },
  { value: "warm-paper", label: "暖色纸感", swatch: "#f5e6cc" },
  { value: "editorial-paper", label: "暖纸杂志", swatch: "#F4EFE6" },
  { value: "blueprint-tech", label: "极简蓝图", swatch: "#08172A" },
];

export const LAUNCH_THEME_META = {
  auto: { label: "自动匹配", desc: "根据素材与讲解目标自动挑选最契合的视觉语言与排版风格。" },
  "editorial-motion": { label: "极简动效", desc: "暖石纸底与炭黑暗场交替、无框裸字字幕与 60fps 弹簧隐喻动效，适合 3:4 爆款科普。" },
  "editorial-paper": { label: "暖纸杂志", desc: "暖米纸纹理配宋体大字与陶土红撞色，适合深度热点与知识科普。" },
  "blueprint-tech": { label: "极简蓝图", desc: "深海工程蓝与精细毫米网格，锐利留白，适合系统架构与原理拆解。" },
  "tech-dark": { label: "深色科技", desc: "高对比深色舞台与清晰层级，适合技术课程与常规教程发布。" },
  "biz-light": { label: "浅色商务", desc: "克制浅灰网格与出版级排版，适合季度汇报、白皮书与培训。" },
  "warm-paper": { label: "暖色纸感", desc: "柔和米色调与温和对比度，适合轻松知识分享与故事讲解。" },
};

export const LAUNCH_DURATION_LABELS = {
  "": "智能时长",
  "30": "30s 速览",
  "45": "45s 精讲",
  "75": "75s 深度",
};

export const LAUNCH_TIER_META = {
  custom: {
    label: "自由定制",
    cta: "创建并进入素材导入 →",
    hint: "逐步导入素材、精细编排画面与配音后，一键导出成片",
  },
  express: {
    label: "精品快制",
    cta: "进入一键自动制片 →",
    hint: "导入链接/文档/正文后自动生成分镜、自动配音并直出成片",
  },
  preview: {
    label: "快速预览",
    cta: "创建并进入快速预览 →",
    hint: "默认仅导出带字幕版（提速约 50%），最快核对节奏与画面",
  },
};

export const BGM_OPTIONS = [
  { value: "none", label: "无背景音" },
  { value: "warm-piano", label: "暖纸钢琴" },
  { value: "tech-pulse", label: "科技脉冲" },
  { value: "minimal-doc", label: "极简纪实" },
];

export const STYLE_OPTIONS = [
  { value: "lecture", label: "自然讲课" },
  { value: "brief", label: "紧凑汇报" },
  { value: "podcast", label: "轻松播客" },
];

export const PROJECT_TYPE_META = {
  ppt: { label: "PPT 原画录课", cls: "badge-accent", skill: "ppt-lecture" },
  markdown: { label: "文章 / 文档视频", cls: "badge-ok", skill: "knowledge-explainer" },
  document: { label: "文章 / 文档视频", cls: "badge-ok", skill: "knowledge-explainer" },
};

export const TASK_KIND_META = {
  video_build: { label: "视频录制", cls: "badge-accent" },
  card_export: { label: "图文卡导出", cls: "badge-accent" },
  ppt_ingest: { label: "PPT导入", cls: "badge-accent" },
  ai_highlight: { label: "AI重点标注", cls: "badge-ok" },
  ai_narrate: { label: "AI讲稿", cls: "badge-accent" },
  ai_polish: { label: "AI润色", cls: "badge-accent" },
  ai_director: { label: "AI编导", cls: "badge-accent" },
};

export const TASK_STATUS_META = {
  queued: { label: "排队中", cls: "badge-accent" },
  running: { label: "运行中", cls: "badge-accent" },
  succeeded: { label: "已完成", cls: "badge-ok" },
  failed: { label: "失败", cls: "badge-err" },
  cancelled: { label: "已取消", cls: "badge-warn" },
};

export const VOLC_CURATED_PRESETS = [
  { voice: "multi_male_m191_v3_uranus_bigtts", name: "云舟 3.0", resource: "seed-tts-3.0", desc: "沉稳清晰课程首选，支持逐字毫秒时间戳" },
  { voice: "multi_male_ruyayichen_v3_uranus_bigtts", name: "儒雅奕辰 3.0", resource: "seed-tts-3.0", desc: "温润沉稳男声，适合体系课与架构解析" },
  { voice: "multi_male_jieshuoxiaoming_v3_uranus_bigtts", name: "解说小明 3.0", resource: "seed-tts-3.0", desc: "节奏明快清亮，适合技术科普与演示" },
  { voice: "multi_female_tuanzi_v3_uranus_bigtts", name: "团子 3.0", resource: "seed-tts-3.0", desc: "亲切自然女声，适合产品介绍与培训讲解" },
  { voice: "zh_male_m191_uranus_bigtts", name: "云舟 2.0", resource: "seed-tts-2.0", desc: "Seed-TTS 2.0 稳定课程教学男声" },
  { voice: "zh_female_cancan_uranus_bigtts", name: "知性灿灿 2.0", resource: "seed-tts-2.0", desc: "知性端庄讲解女声，适合汇报与专题课" },
];

export const state = {
  activeView: "works", // works | queue | assets | settings
  assetsTab: "voices", // voices | skills
  sidebarCollapsed: false,
  status: null,
  dashboard: null,
  projects: [],
  projectSearch: "",
  projectTypeFilter: "",
  // New project launchpad state
  newProjectMode: "ppt", // ppt | article
  newProjectType: "ppt", // ppt | markdown | document
  launchConfig: {
    theme: "auto",
    aspect_ratio: "16:9",
    target_duration_sec: null,
    production_tier: "custom",
    bgm: "none",
    sfx: false,
  },
  launchThemeEdited: false,
  launchAspectEdited: false,
  newProjectSlugEdited: false,
  newProjectSkillEdited: false,
  // Assets: voices & skills
  voices: { builtins: [], cloned: [] },
  voiceFilter: "all",
  defaultVoiceCardKey: "",
  sampleAudio: null,
  samplePlayingKey: "",
  sampleUrlCache: new Map(),
  settings: {},
  qwenPresets: [],
  qwenKeyDetected: false,
  qwenKeySource: "",
  llmMode: "auto",
  volcResourceId: "seed-tts-3.0",
  activeProviderPane: "llm",
  skills: [],
  selectedSkillId: "",
  selectedSkillDetail: null,
  // Queue
  tasks: [],
  taskGroups: [],
  taskProjectsList: [],
  taskStats: {},
  taskStatusFilter: "",
  taskKindFilter: "",
  taskProjectFilter: "",
  taskProjectSearch: "",
  selectedTaskId: "",
  taskDrawerOpen: false,
  taskDetailES: null,
  logStats: { INFO: 0, WARN: 0, ERROR: 0 },
  // Active project workspace (3 free steps: ingest | edit | export)
  activeSlug: null,
  project: null,
  script: null,
  activeStep: "ingest",
  activeSceneIdx: 0,
  activeBeatIdx: 0,
  activeLineIdx: 0,
  sceneSearch: "",
  filterAttentionOnly: false,
  unlockPptAdvanced: false,
  yamlMode: false,
  dirty: false,
  // Step 1 input state
  pptFiles: [],
  unifiedInputMode: "url", // url | upload | paste
  unifiedGenMode: "agent", // agent | ai | rule
  directorStyle: "lecture",
  polishStyle: "lecture",
  previewBurnSubs: true,
  playbackVariant: "burned",
  // Async streams
  inlineTaskES: null,
  inlineTaskScope: "",
  currentBuildJobId: null,
  buildES: null,
  cloneMode: "custom",
};

/**
 * Single deterministic priority chain for default voice card.
 * Guarantees AT MOST ONE voice card is ever marked `当前默认 ✓`.
 */
export function selectDefaultVoiceKey(st) {
  const cloned = st?.voices?.cloned || [];
  const builtins = (st?.voices?.builtins || []).filter((x) => !x.requires_key);
  const volcReady = Boolean(st?.settings?.VOLC_API_KEY?.configured);
  const qwenReady = Boolean(st?.qwenKeyDetected);
  const curVolcSpeaker = st?.settings?.VOLC_DEFAULT_SPEAKER?.value || "";
  const curQwenVoice = st?.settings?.QWEN_TTS_VOICE?.value || "";

  const availableKeys = new Set();
  for (const c of cloned) availableKeys.add(`cloned:${c.alias}`);
  for (const v of VOLC_CURATED_PRESETS) availableKeys.add(`volc:${v.voice}`);
  for (const q of st?.qwenPresets || []) availableKeys.add(`qwen:${q.voice}`);
  for (const b of builtins) availableKeys.add(`free:${b.profile}`);

  if (st?.defaultVoiceCardKey && availableKeys.has(st.defaultVoiceCardKey)) {
    return st.defaultVoiceCardKey;
  }
  const confirmedMine = cloned.find((c) => c.confirmed_for_production && c.alias === "my-voice");
  if (confirmedMine) return `cloned:${confirmedMine.alias}`;
  const anyConfirmed = cloned.find((c) => c.confirmed_for_production);
  if (anyConfirmed) return `cloned:${anyConfirmed.alias}`;

  if (volcReady) {
    if (curVolcSpeaker && availableKeys.has(`volc:${curVolcSpeaker}`)) return `volc:${curVolcSpeaker}`;
    if (VOLC_CURATED_PRESETS.length) return `volc:${VOLC_CURATED_PRESETS[0].voice}`;
  }
  if (qwenReady) {
    if (curQwenVoice && availableKeys.has(`qwen:${curQwenVoice}`)) return `qwen:${curQwenVoice}`;
    if ((st?.qwenPresets || []).length) return `qwen:${st.qwenPresets[0].voice}`;
  }
  if (availableKeys.has("free:draft")) return "free:draft";
  const first = availableKeys.values().next();
  return first.done ? "" : first.value;
}

/**
 * Dynamically resolve a project's bound Skill object & human-readable label.
 */
export function selectProjectSkill(project, skills = []) {
  const sid = String(project?.skill_id || "").trim();
  if (!sid) return null;
  return (skills || []).find((s) => s.id === sid) || null;
}

export function selectProjectSkillLabel(project, skills = []) {
  const sid = String(project?.skill_id || "").trim();
  if (!sid) return "自动匹配模板";
  const found = selectProjectSkill(project, skills);
  return found?.name || sid;
}

export function selectVoiceLabelFromMeta(scriptMeta, st) {
  const tts = scriptMeta?.tts || {};
  const prof = String(tts.profile || "").trim();
  const voice = String(tts.voice || "").trim();
  if (prof === "draft") return "macOS 离线语音";
  if (prof === "free") return voice ? `Edge (${voice})` : "Edge 免费语音";
  if (prof === "local-hd") return "Kokoro 本地神经语音";
  if (prof === "qwen") return voice ? `千问 (${voice})` : "阿里千问语音";
  if (prof === "pro") {
    const preset = VOLC_CURATED_PRESETS.find((v) => v.voice === voice);
    return preset ? `豆包 · ${preset.name}` : voice ? `豆包 (${voice})` : "豆包官方音色";
  }
  const cloned = (st?.voices?.cloned || []).find((c) => c.alias === prof || c.speaker_id === voice);
  if (cloned) return cloned.alias === "my-voice" ? "我的复刻声音" : cloned.alias;
  return prof || "默认免费语音";
}

export function selectProjectPresetSummary(project, script, skills, st) {
  const lc = project?.launch_config || {};
  const meta = script?.meta || {};
  const parts = [];
  const aspect = meta.aspect_ratio || lc.aspect_ratio || "16:9";
  parts.push(aspect);

  const isPpt = Boolean(project?.project_type === "ppt" || project?.is_ppt_deck);
  if (!isPpt) {
    const themeKey = meta.theme || lc.theme || "auto";
    parts.push((LAUNCH_THEME_META[themeKey] || LAUNCH_THEME_META.auto).label);
  } else {
    parts.push("原画锁定");
  }

  const dur = meta.target_duration_sec ?? lc.target_duration_sec;
  if (dur) {
    parts.push(LAUNCH_DURATION_LABELS[String(dur)] || `${dur}s`);
  }
  const bgm = meta.bgm || lc.bgm || "none";
  if (bgm && bgm !== "none") {
    const bgmObj = BGM_OPTIONS.find((b) => b.value === bgm);
    parts.push(`${bgmObj ? bgmObj.label : bgm} BGM`);
  }
  parts.push(selectProjectSkillLabel(project, skills));
  if (script?.meta?.tts) {
    parts.push(selectVoiceLabelFromMeta(script.meta, st));
  }
  return parts.join(" · ");
}
