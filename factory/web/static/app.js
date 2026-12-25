import { $, api, confirmDialog, esc, projectFileUrl, showToast } from "/static/api.js";
import {
  createDropdownMenuButton,
  createRadioGroup,
  createSegmentedControl,
  createSplitButton,
  createSwitch,
} from "/static/controls.js";
import { StagePreviewController } from "/static/preview.js";

const TEMPLATES = [
  ["slide_deck", "原版 PPT 画布 (slide_deck)"],
  ["hero", "封面页 (hero)"],
  ["section", "章节过渡 (section)"],
  ["bullets", "要点卡片 (bullets)"],
  ["split_media", "图文对照 (split_media)"],
  ["flow", "流程步骤 (flow)"],
  ["timeline", "时间轴演进 (timeline)"],
  ["cause_chain", "因果链拆解 (cause_chain)"],
  ["metric_chart", "数据柱状图 (metric_chart)"],
  ["keyword_morph", "同位词替换 (keyword_morph)"],
  ["comparison", "双栏对比 (comparison)"],
  ["quote_code", "金句 / 代码 (quote_code)"],
  ["quote_excerpt", "原文真迹微距 (quote_excerpt)"],
  ["summary", "指标总结 (summary)"],
];

const LAUNCH_THEME_META = {
  auto: { label: "自动匹配", desc: "根据上传素材与讲解目标自动挑选最契合的视觉语言与排版风格。" },
  "editorial-paper": { label: "暖纸杂志", desc: "暖米纸纹理配宋体大字与陶土红撞色，适合深度热点与知识科普。" },
  "blueprint-tech": { label: "极简蓝图", desc: "深海工程蓝与精细毫米网格，锐利留白，适合系统架构与原理拆解。" },
  "tech-dark": { label: "深色科技", desc: "高对比深色舞台与清晰层级，适合技术课程与常规教程发布。" },
  "biz-light": { label: "浅色商务", desc: "克制浅灰网格与出版级排版，适合季度汇报、白皮书与培训。" },
  "warm-paper": { label: "暖色纸感", desc: "柔和米色调与温和对比度，适合轻松知识分享与故事讲解。" },
};

const LAUNCH_DURATION_LABELS = {
  "": "智能时长",
  "30": "30s 速览",
  "45": "45s 精讲",
  "75": "75s 深度",
};

const LAUNCH_TIER_META = {
  custom: { label: "自由定制", hint: "进入四阶段精细工作台，自由核对讲稿、重点聚光与配音试听" },
  express: { label: "精品快制", hint: "沿用预设风格、时长与音效方案进入制作，减少重复配置" },
  preview: { label: "快速预览", hint: "默认启用仅带字幕极速版（skip_clean），最快核对节奏与画面" },
};

const THEME_OPTIONS = [
  { value: "tech-dark", label: "深色科技", swatch: "#0f172a" },
  { value: "biz-light", label: "浅色商务", swatch: "#e2e8f0" },
  { value: "warm-paper", label: "暖色纸感", swatch: "#f5e6cc" },
  { value: "editorial-paper", label: "暖纸杂志", swatch: "#F4EFE6" },
  { value: "blueprint-tech", label: "极简蓝图", swatch: "#08172A" },
];

const STYLE_OPTIONS = [
  { value: "lecture", label: "自然讲课" },
  { value: "brief", label: "紧凑汇报" },
  { value: "podcast", label: "轻松播客" },
];

const PROJECT_TYPE_META = {
  ppt: { label: "PPT 课件", cls: "badge-accent", skill: "ppt-lecture" },
  markdown: { label: "Markdown", cls: "badge-ok", skill: "knowledge-explainer" },
  document: { label: "Word·PDF", cls: "badge-warn", skill: "knowledge-explainer" },
};

const TASK_KIND_META = {
  video_build: { label: "视频录制", cls: "badge-accent" },
  ppt_ingest: { label: "PPT导入", cls: "badge-accent" },
  ai_highlight: { label: "AI重点标注", cls: "badge-ok" },
  ai_narrate: { label: "AI讲稿", cls: "badge-accent" },
  ai_polish: { label: "AI润色", cls: "badge-accent" },
  ai_director: { label: "AI编导", cls: "badge-accent" },
};

const TASK_STATUS_META = {
  queued: { label: "排队中", cls: "badge-accent" },
  running: { label: "运行中", cls: "badge-accent" },
  succeeded: { label: "已完成", cls: "badge-ok" },
  failed: { label: "失败", cls: "badge-err" },
  cancelled: { label: "已取消", cls: "badge-warn" },
};

const STAGE_META = {
  ingest: { order: 1, label: "1. 导入素材" },
  script: { order: 2, label: "2. 讲稿与重点" },
  voice: { order: 3, label: "3. 配音与试听" },
  build: { order: 4, label: "4. 录制与交付" },
};

const VOLC_CURATED_PRESETS = [
  { voice: "multi_male_m191_v3_uranus_bigtts", name: "云舟 3.0", resource: "seed-tts-3.0", desc: "沉稳清晰课程首选，支持逐字毫秒时间戳" },
  { voice: "multi_male_ruyayichen_v3_uranus_bigtts", name: "儒雅奕辰 3.0", resource: "seed-tts-3.0", desc: "温润沉稳男声，适合体系课与架构解析" },
  { voice: "multi_male_jieshuoxiaoming_v3_uranus_bigtts", name: "解说小明 3.0", resource: "seed-tts-3.0", desc: "节奏明快清亮，适合技术科普与演示" },
  { voice: "multi_female_tuanzi_v3_uranus_bigtts", name: "团子 3.0", resource: "seed-tts-3.0", desc: "亲切自然女声，适合产品介绍与培训讲解" },
  { voice: "zh_male_m191_uranus_bigtts", name: "云舟 2.0", resource: "seed-tts-2.0", desc: "Seed-TTS 2.0 稳定课程教学男声" },
  { voice: "zh_female_cancan_uranus_bigtts", name: "知性灿灿 2.0", resource: "seed-tts-2.0", desc: "知性端庄讲解女声，适合汇报与专题课" },
];

const SKILL_TOOL_OPTIONS = [
  "parse_ppt",
  "read_notes",
  "map_elements",
  "annotate_beats",
  "ingest_docs",
  "extract_evidence",
  "direct_script",
  "polish_narration",
  "synthesize_audio",
  "build_timeline",
  "render",
  "qa",
];

const SKILL_GATE_OPTIONS = [
  "locked_text_unchanged",
  "original_slide_order",
  "valid_focus_targets",
  "grounded_facts_with_sources",
  "valid_template_assets",
  "synchronized_cues",
  "layout_integrity",
  "full_decode",
];

const state = {
  activeView: "dashboard",
  sidebarCollapsed: false,
  status: null,
  dashboard: null,
  projects: [],
  projectSearch: "",
  projectTypeFilter: "",
  newProjectType: "ppt",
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
  skills: [],
  selectedSkillId: "",
  selectedSkillDetail: null,
  // Project-grouped Task Queue & on-demand drill-down drawer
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
  // Project workspace & 4-stage pipeline
  activeSlug: null,
  project: null,
  script: null,
  activeStage: "ingest",
  activeSceneIdx: 0,
  activeBeatIdx: 0,
  activeLineIdx: 0,
  sceneSearch: "",
  filterAttentionOnly: false,
  newProjectSlugEdited: false,
  newProjectSkillEdited: false,
  unlockPptAdvanced: false,
  yamlMode: false,
  stageSettingsOpen: false,
  dirty: false,
  pptFiles: [],
  mdInputMode: "upload",
  mdGenMode: "ai",
  docGenMode: "ai",
  directorStyle: "lecture",
  polishStyle: "lecture",
  previewBurnSubs: true,
  voicePreviewBurnSubs: true,
  playbackVariant: "burned",
  cloneMode: "custom",
  volcResourceId: "seed-tts-2.0",
  llmMode: "bl_cli",
  activeModelProvider: "llm",
  // Active streams
  currentBuildJobId: null,
  buildES: null,
  inlineTaskES: null,
  inlineTaskScope: "",
};

const ctrls = {};

const preview = new StagePreviewController({
  outerEl: $("preview-viewport-outer"),
  boxEl: $("preview-stage-box"),
  iframeEl: $("stage-iframe"),
  overlayEl: $("spotlight-overlay"),
  draftBoxEl: $("spotlight-draft-box"),
  dimBadgeEl: $("preview-dim-badge"),
  onSpotlightChange(rect) {
    const scene = state.script?.scenes?.[state.activeSceneIdx];
    const beat = scene?.beats?.[state.activeBeatIdx];
    if (!scene || !beat) return;
    beat.spotlight = rect;
    markDirty();
    renderSceneForm();
    refreshPreview();
    showToast(`已更新聚光区域：x=${rect.x}%, y=${rect.y}%, w=${rect.w}%, h=${rect.h}%`, "ok");
  },
});

const voicePreview = new StagePreviewController({
  outerEl: $("voice-preview-viewport-outer"),
  boxEl: $("voice-preview-stage-box"),
  iframeEl: $("voice-stage-iframe"),
  overlayEl: $("voice-spotlight-overlay"),
  draftBoxEl: $("voice-spotlight-draft-box"),
  dimBadgeEl: $("voice-preview-dim-badge"),
  onSpotlightChange: null,
});

/* ============================================================
   Utilities & Safe Markdown Rendering
   ============================================================ */
function formatDuration(startSec, endSec) {
  if (!startSec) return "-";
  const end = endSec || Date.now() / 1000;
  const diff = Math.max(0, end - startSec);
  if (diff < 60) return `${diff.toFixed(1)}s`;
  const mins = Math.floor(diff / 60);
  const secs = Math.round(diff % 60);
  return `${mins}m ${secs}s`;
}

function formatTs(isoOrSec) {
  if (!isoOrSec) return "-";
  const d = typeof isoOrSec === "number" ? new Date(isoOrSec * 1000) : new Date(isoOrSec);
  if (Number.isNaN(d.getTime())) return String(isoOrSec);
  const pad = (n) => String(n).padStart(2, "0");
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

function normalizeProjectType(rawType, project = null) {
  if (rawType === "ppt" || rawType === "markdown" || rawType === "document") return rawType;
  if (project?.is_ppt_deck) return "ppt";
  const inputs = project?.inputs || [];
  if (inputs.some((f) => String(f.ext || "").toLowerCase() === ".md")) return "markdown";
  return "ppt";
}

function renderSafeMarkdown(mdText) {
  const lines = String(mdText || "").split(/\r?\n/);
  const out = [];
  let inList = false;
  const closeList = () => {
    if (inList) {
      out.push("</ul>");
      inList = false;
    }
  };
  const inlineFmt = (raw) =>
    esc(raw)
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");

  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line) {
      closeList();
      continue;
    }
    if (line.startsWith("### ")) {
      closeList();
      out.push(`<h3>${inlineFmt(line.slice(4))}</h3>`);
    } else if (line.startsWith("## ")) {
      closeList();
      out.push(`<h2>${inlineFmt(line.slice(3))}</h2>`);
    } else if (line.startsWith("# ")) {
      closeList();
      out.push(`<h1>${inlineFmt(line.slice(2))}</h1>`);
    } else if (/^[-*]\s+/.test(line)) {
      if (!inList) {
        out.push("<ul>");
        inList = true;
      }
      out.push(`<li>${inlineFmt(line.replace(/^[-*]\s+/, ""))}</li>`);
    } else {
      closeList();
      out.push(`<p style="margin:6px 0;">${inlineFmt(line)}</p>`);
    }
  }
  closeList();
  return out.join("") || `<p class="muted">暂无规范说明文档。</p>`;
}

function fallbackStageState(project) {
  const hasScript = Boolean(project?.script || project?.has_script);
  const hasPassed = Boolean(project?.qa_report?.passed || project?.qa_passed);
  const stages = [
    { id: "ingest", order: 1, label: "1. 导入素材", status: hasScript ? "completed" : "pending", unlocked: true, completed: hasScript, stale: false, reason: hasScript ? "已存在分镜脚本" : "请先导入素材" },
    { id: "script", order: 2, label: "2. 讲稿与重点", status: !hasScript ? "locked" : hasPassed ? "completed" : "needs_confirm", unlocked: hasScript, completed: hasPassed, stale: false, reason: !hasScript ? "请先完成「1. 导入素材」" : "请确认分镜讲稿" },
    { id: "voice", order: 3, label: "3. 配音与试听", status: hasPassed ? "completed" : "locked", unlocked: hasPassed, completed: hasPassed, stale: false, reason: "请先确认「2. 讲稿与重点」" },
    { id: "build", order: 4, label: "4. 录制与交付", status: hasPassed ? "completed" : "locked", unlocked: hasPassed, completed: hasPassed, stale: false, reason: "请先确认「3. 配音与试听」" },
  ];
  const stage_map = Object.fromEntries(stages.map((s) => [s.id, s]));
  const current_stage = hasPassed ? "build" : hasScript ? "script" : "ingest";
  return { current_stage, can_build: hasPassed, all_completed: hasPassed, legacy_completed: hasPassed, stages, stage_map };
}

function getStageState(project = state.project) {
  if (project?.stage_state?.stage_map) return project.stage_state;
  return fallbackStageState(project);
}

function stageBadgeForProject(p) {
  const ss = getStageState(p);
  if (ss.all_completed) return { text: "已交付 ✓", cls: "badge-ok" };
  const cur = ss.stage_map?.[ss.current_stage];
  if (ss.current_stage === "build") return { text: "待录制", cls: "badge-accent" };
  if (ss.current_stage === "voice") return { text: "3. 配音与试听", cls: "badge-accent" };
  if (ss.current_stage === "script") return { text: cur?.stale ? "2. 讲稿待重确认" : "2. 讲稿与重点", cls: "badge-warn" };
  return { text: "1. 导入素材", cls: "" };
}

let impactPreviewTimer = null;
function scheduleImpactPreview() {
  const bar = $("script-impact-bar");
  if (!bar) return;
  if (!state.dirty || !state.activeSlug || !state.script) {
    bar.hidden = true;
    bar.innerHTML = "";
    return;
  }
  clearTimeout(impactPreviewTimer);
  impactPreviewTimer = setTimeout(async () => {
    try {
      const payload = state.yamlMode ? { yaml: $("yaml-textarea").value } : { script: state.script };
      const res = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/impact-preview`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!state.dirty) {
        bar.hidden = true;
        return;
      }
      const parts = [`影响：改 ${res.changed_count} 幕`, `复用 ${res.reused_count} 幕`, `预计重渲 ${res.estimated_rerender_pct}%`];
      if (res.narration_lock_will_clear) {
        parts.push(`<span class="badge badge-warn">将清除锁稿</span>`);
      } else if (state.project?.manifest_summary?.narration_locked) {
        parts.push(`<span class="badge badge-ok">保留锁稿</span>`);
      }
      if (res.script_reconfirm_needed) {
        parts.push(`<span class="badge badge-warn">需重确认讲稿</span>`);
      }
      if (res.voice_reconfirm_needed) {
        parts.push(`<span class="badge badge-warn">需重确认配音</span>`);
      }
      bar.innerHTML = parts.join(" · ");
      bar.hidden = false;
    } catch {
      bar.hidden = true;
    }
  }, 300);
}

function markDirty(flag = true) {
  state.dirty = flag;
  const saveBtn = $("btn-save-script");
  if (saveBtn) saveBtn.textContent = flag ? "保存脚本 *" : "保存脚本";
  scheduleImpactPreview();
}

function stopSampleAudio() {
  if (state.sampleAudio) {
    state.sampleAudio.pause();
    state.sampleAudio.currentTime = 0;
    state.sampleAudio = null;
  }
  state.samplePlayingKey = "";
  document.querySelectorAll(".btn-voice-sample").forEach((btn) => {
    btn.classList.remove("is-playing");
    btn.disabled = false;
    btn.textContent = "▶ 试听";
  });
}

function stopAllAudioPreviews() {
  stopSampleAudio();
  preview.stopAudio(true);
  voicePreview.stopAudio(true);
  const b1 = $("btn-preview-scene-audio");
  if (b1) {
    b1.disabled = false;
    b1.textContent = "▶ 试听本页";
  }
  const f1 = $("audio-progress-fill");
  if (f1) f1.style.width = "0%";
  const l1 = $("audio-time-label");
  if (l1) l1.textContent = "0.0s / 0.0s";

  const b2 = $("btn-voice-preview-audio");
  if (b2) {
    b2.disabled = false;
    b2.textContent = "▶ 试听本页";
  }
  const f2 = $("voice-audio-progress-fill");
  if (f2) f2.style.width = "0%";
  const l2 = $("voice-audio-time-label");
  if (l2) l2.textContent = "0.0s / 0.0s";
}

/* ============================================================
   Navigation & View Switching
   ============================================================ */
function switchView(viewName, { skipFetch = false } = {}) {
  const normalizedView = viewName === "logs" ? "tasks" : viewName;
  stopAllAudioPreviews();
  state.activeView = normalizedView;
  document.querySelectorAll(".nav-item[data-view]").forEach((btn) => {
    const active = btn.dataset.view === normalizedView;
    btn.classList.toggle("is-active", active);
    if (active) btn.setAttribute("aria-current", "page");
    else btn.removeAttribute("aria-current");
  });
  document.querySelectorAll(".view-panel").forEach((panel) => {
    panel.classList.toggle("is-active", panel.id === `view-${normalizedView}`);
  });

  if (normalizedView === "dashboard" && !skipFetch) {
    loadDashboard().catch(() => {});
  } else if (normalizedView === "projects") {
    if (state.activeSlug && state.project) {
      renderProjectWorkspace();
      if (state.activeStage === "script") requestAnimationFrame(() => refreshPreview());
      if (state.activeStage === "voice") requestAnimationFrame(() => refreshVoicePreview());
    } else {
      renderProjectsListView();
    }
  } else if (normalizedView === "tasks" && !skipFetch) {
    loadTasks().catch((e) => showToast(e.message, "err"));
  } else if (normalizedView === "voices" && !skipFetch) {
    loadVoicesAndSettings().catch((e) => showToast(e.message, "err"));
  } else if (normalizedView === "skills" && !skipFetch) {
    loadSkills().catch((e) => showToast(e.message, "err"));
  } else if (normalizedView === "models" && !skipFetch) {
    loadVoicesAndSettings().catch((e) => showToast(e.message, "err"));
  }
}

function switchStage(stageId, { force = false } = {}) {
  if (!state.project) return;
  const ss = getStageState(state.project);
  const info = ss.stage_map?.[stageId];
  if (!force && info && !info.unlocked) {
    showToast(info.reason || "请先完成并确认前置阶段后再进入此步骤。", "warn");
    return;
  }
  stopAllAudioPreviews();
  state.activeStage = stageId;
  renderStageGateBar();
  document.querySelectorAll(".stage-panel").forEach((panel) => {
    panel.classList.toggle("is-active", panel.id === `stage-panel-${stageId}`);
  });
  if (stageId === "script") {
    requestAnimationFrame(() => refreshPreview());
  } else if (stageId === "voice") {
    renderVoiceStagePanel();
    requestAnimationFrame(() => refreshVoicePreview());
  } else if (stageId === "build") {
    renderDeliverySection();
  }
}

/* ============================================================
   Initialize Controls (controls.js)
   ============================================================ */
function initStaticControls() {
  // Projects type filter pills
  ctrls.projectTypeFilter = createSegmentedControl($("ctrl-project-type-filter"), {
    label: "项目类型筛选",
    value: "",
    compact: true,
    options: [
      { value: "", label: "全部" },
      { value: "ppt", label: "PPT 课件" },
      { value: "markdown", label: "Markdown" },
      { value: "document", label: "Word·PDF 文档" },
    ],
    onChange(val) {
      state.projectTypeFilter = val;
      renderProjectsListView();
    },
  });

  // Stage 1: Markdown dual-tab & controls
  ctrls.mdInputMode = createSegmentedControl($("ctrl-md-input-mode"), {
    label: "Markdown 输入方式",
    value: "upload",
    options: [
      { value: "upload", label: "上传 .md 文件" },
      { value: "paste", label: "直接粘贴 Markdown 文本" },
    ],
    onChange(val) {
      state.mdInputMode = val;
      $("md-upload-pane").hidden = val !== "upload";
      $("md-paste-pane").hidden = val !== "paste";
    },
  });

  ctrls.mdGenMode = createSegmentedControl($("ctrl-md-gen-mode"), {
    label: "Markdown 分镜生成方式",
    value: state.mdGenMode,
    compact: true,
    options: [
      { value: "ai", label: "AI 智能编导" },
      { value: "rule", label: "免费规则快拆" },
    ],
    onChange(val) {
      state.mdGenMode = val;
      syncIngestGenUI();
    },
  });

  ctrls.mdAspect = createSegmentedControl($("ctrl-md-aspect"), {
    label: "Markdown 目标画幅",
    value: "16:9",
    compact: true,
    options: [
      { value: "16:9", label: "16:9 横屏" },
      { value: "9:16", label: "9:16 竖屏" },
    ],
  });

  // Stage 1: Document generation controls
  ctrls.docGenMode = createSegmentedControl($("ctrl-doc-gen-mode"), {
    label: "文档分镜生成方式",
    value: state.docGenMode,
    compact: true,
    options: [
      { value: "ai", label: "AI 智能导演" },
      { value: "rule", label: "免费规则快拆" },
    ],
    onChange(val) {
      state.docGenMode = val;
      syncIngestGenUI();
    },
  });

  ctrls.draftAspect = createSegmentedControl($("ctrl-draft-aspect"), {
    label: "目标画幅",
    value: "16:9",
    compact: true,
    options: [
      { value: "16:9", label: "16:9 横屏" },
      { value: "9:16", label: "9:16 竖屏" },
    ],
  });

  ctrls.directorStyle = createSegmentedControl($("ctrl-director-style"), {
    label: "编导口播口吻",
    value: state.directorStyle,
    options: STYLE_OPTIONS,
    compact: true,
    onChange(val) {
      state.directorStyle = val;
    },
  });

  // Stage 2: Editor controls
  ctrls.metaAspect = createSegmentedControl($("ctrl-meta-aspect"), {
    label: "脚本画幅",
    value: "16:9",
    compact: true,
    options: [
      { value: "16:9", label: "16:9" },
      { value: "9:16", label: "9:16" },
    ],
    onChange(val) {
      if (!state.script) return;
      state.script.meta.aspect_ratio = val;
      markDirty();
      refreshPreview();
    },
  });

  ctrls.metaTheme = createSegmentedControl($("ctrl-meta-theme"), {
    label: "脚本主题",
    value: "tech-dark",
    compact: true,
    options: THEME_OPTIONS,
    onChange(val) {
      if (!state.script) return;
      state.script.meta.theme = val;
      markDirty();
      refreshPreview();
    },
  });

  ctrls.polishStyle = createSegmentedControl($("ctrl-polish-style"), {
    label: "润色口吻",
    value: state.polishStyle,
    compact: true,
    options: STYLE_OPTIONS,
    onChange(val) {
      state.polishStyle = val;
    },
  });

  ctrls.polishSplit = createSplitButton($("ctrl-polish-split"), {
    primaryLabel: "AI 润色",
    onPrimary() {
      const sc = state.script?.scenes?.[state.activeSceneIdx];
      if (sc) runPolish(sc.id);
    },
    items: () => {
      const aiAvailable = state.status?.polish?.backend !== "none";
      const hasBackup = Boolean(state.project?.has_polish_backup);
      const isPpt = Boolean(state.project?.is_ppt_deck);
      const list = [
        {
          label: "AI 润色当前页讲稿",
          hint: "优化本页口语节奏与衔接",
          disabled: !aiAvailable,
          disabledReason: "未启用 AI 服务，请先在「模型配置」开启",
          onSelect: () => {
            const sc = state.script?.scenes?.[state.activeSceneIdx];
            if (sc) runPolish(sc.id);
          },
        },
        {
          label: "AI 润色全片讲稿",
          hint: "后台异步分批优化全片口语表达",
          disabled: !aiAvailable,
          disabledReason: "未启用 AI 服务，请先在「模型配置」开启",
          onSelect: () => runPolish(""),
        },
      ];
      if (isPpt) {
        list.push(
          {
            label: "✨ 仅自动标重点（锁稿不改字）",
            hint: "100% 锁定当前逐字台词，仅匹配同页图表/要点聚光框",
            disabled: !aiAvailable,
            disabledReason: "未启用 AI 服务，请先在「模型配置」开启",
            onSelect: () => runPptNarration({ notesPolicy: "highlight_only" }),
          },
          {
            label: "补全无备注 PPT 课程讲稿",
            hint: "保留原有备注不动，仅为空白备注页生成口语讲稿并聚光",
            disabled: !aiAvailable,
            disabledReason: "未启用 AI 服务，请先在「模型配置」开启",
            onSelect: () => runPptNarration({ notesPolicy: "preserve_notes" }),
          },
          {
            label: "全部 PPT 按课程口吻重写（含备注）",
            hint: "统一重整全套课件的讲课节奏与自动聚光区",
            disabled: !aiAvailable,
            disabledReason: "未启用 AI 服务，请先在「模型配置」开启",
            onSelect: () => runPptNarration({ notesPolicy: "rewrite_all" }),
          }
        );
      }
      list.push(
        { divider: true },
        {
          label: "撤销上次 AI 修改",
          hint: hasBackup ? "恢复生成/润色前的完整脚本快照" : "",
          disabled: !hasBackup,
          disabledReason: "暂无可撤销的修改备份",
          onSelect: () => undoPolish(),
        }
      );
      return list;
    },
  });

  ctrls.editorView = createSegmentedControl($("ctrl-editor-view"), {
    label: "编辑视图",
    value: "visual",
    compact: true,
    options: [
      { value: "visual", label: "可视化" },
      { value: "yaml", label: "YAML" },
    ],
    onChange(val) {
      const nextYaml = val === "yaml";
      if (nextYaml === state.yamlMode) return;
      if (state.dirty) {
        showToast("你有未保存的修改，切换视图前请先点击「保存脚本」。", "warn");
        ctrls.editorView.setValue(state.yamlMode ? "yaml" : "visual");
        return;
      }
      state.yamlMode = nextYaml;
      renderEditorViewMode();
    },
  });

  ctrls.previewSubs = createSwitch($("ctrl-preview-subs"), {
    label: "预览字幕层",
    checked: state.previewBurnSubs,
    onChange(checked) {
      state.previewBurnSubs = checked;
      refreshPreview();
    },
  });

  ctrls.spotlightSwitch = createSwitch($("ctrl-spotlight-switch"), {
    label: "框选聚光区",
    checked: false,
    onChange(checked) {
      preview.setSpotlightMode(checked);
      $("spotlight-active-banner").hidden = !checked;
    },
  });

  // Stage 3: Voice audition subtitle switch
  ctrls.voicePreviewSubs = createSwitch($("ctrl-voice-preview-subs"), {
    label: "预览字幕层",
    checked: state.voicePreviewBurnSubs,
    onChange(checked) {
      state.voicePreviewBurnSubs = checked;
      refreshVoicePreview();
    },
  });

  // Stage 4: Build & Playback controls
  ctrls.buildAspect = createSegmentedControl($("ctrl-build-aspect"), {
    label: "本次录制画幅覆盖",
    value: "",
    options: [
      { value: "", label: "跟随脚本" },
      { value: "16:9", label: "16:9" },
      { value: "9:16", label: "9:16" },
    ],
  });

  ctrls.playbackVariant = createSegmentedControl($("ctrl-playback-variant"), {
    label: "成片回放版本",
    value: "burned",
    compact: true,
    options: [
      { value: "burned", label: "带字幕成品" },
      { value: "clean", label: "纯净软字幕版" },
    ],
    onChange(val) {
      state.playbackVariant = val;
      syncPlaybackSource();
    },
  });

  // View 3: Task Status Filter
  ctrls.taskStatusFilter = createSegmentedControl($("ctrl-task-status-filter"), {
    label: "作业状态筛选",
    value: "",
    compact: true,
    options: [
      { value: "", label: "全部" },
      { value: "running", label: "运行中" },
      { value: "succeeded", label: "已完成" },
      { value: "failed", label: "失败" },
      { value: "cancelled", label: "已取消" },
    ],
    onChange(val) {
      state.taskStatusFilter = val;
      loadTasks().catch((e) => showToast(e.message, "err"));
    },
  });

  // View 4: Voice Library Filter Pills & Clone Mode
  ctrls.voiceFilter = createSegmentedControl($("ctrl-voice-filter"), {
    label: "音色库厂商筛选",
    value: "all",
    compact: true,
    options: [
      { value: "all", label: "全部" },
      { value: "cloned", label: "我的声音" },
      { value: "volc", label: "字节豆包" },
      { value: "qwen", label: "阿里千问" },
      { value: "free", label: "免费语音" },
    ],
    onChange(val) {
      state.voiceFilter = val;
      renderVoicesView();
    },
  });

  ctrls.cloneMode = createRadioGroup($("ctrl-clone-mode"), {
    name: "clone-billing-mode",
    label: "计费与激活方式",
    value: state.cloneMode,
    options: [
      {
        value: "custom",
        title: "后付费自定义代号（推荐先试听）",
        badge: "试听免费",
        badgeClass: "badge-ok",
        description: "上传训练与试听 demo 免费，满意后点击「确认激活」才允许用于正式录制计费。",
      },
      {
        value: "prepaid",
        title: "预付费音色槽位（S_xxx）",
        description: "使用已在火山引擎控制台购买的固定音色槽位 ID，复刻完成后立即可用于正式合成。",
      },
    ],
    onChange(val) {
      state.cloneMode = val;
      $("clone-custom-wrap").hidden = val !== "custom";
      $("clone-speaker-wrap").hidden = val !== "prepaid";
    },
  });

  // View 6: Volc Resource toggle
  ctrls.volcResource = createSegmentedControl($("ctrl-volc-resource"), {
    label: "豆包官方合成版本",
    value: state.volcResourceId,
    compact: true,
    options: [
      { value: "seed-tts-3.0", label: "Seed-TTS 3.0" },
      { value: "seed-tts-2.0", label: "Seed-TTS 2.0" },
    ],
    onChange(val) {
      state.volcResourceId = val;
      const presetSel = $("set-volc-speaker-preset");
      const cur = presetSel.value;
      if (val === "seed-tts-3.0" && !cur.endsWith("_v3_uranus_bigtts") && cur !== "__custom__") {
        presetSel.value = "multi_male_m191_v3_uranus_bigtts";
        $("set-volc-speaker").value = presetSel.value;
      } else if (val === "seed-tts-2.0" && cur.endsWith("_v3_uranus_bigtts")) {
        presetSel.value = "zh_male_m191_uranus_bigtts";
        $("set-volc-speaker").value = presetSel.value;
      }
    },
  });
}

/* ============================================================
   Sidebar Health & Badges
   ============================================================ */
function renderEnvStatus() {
  const s = state.status;
  if (!s) return;
  const backend = s.polish?.backend || "none";
  const polishLabel =
    backend === "openai_compat"
      ? `AI 已就绪 (${s.polish.model})`
      : backend === "bl_cli"
      ? "AI 已就绪 (bl)"
      : "AI 未启用";

  $("env-health-pills").innerHTML = `
    <span class="env-pill" title="FFmpeg 音视频引擎"><span class="env-dot ${s.ffmpeg ? "is-ok" : "is-err"}"></span><span class="env-pill-text">FFmpeg</span></span>
    <span class="env-pill" title="Chrome 无头渲染器"><span class="env-dot ${s.chrome ? "is-ok" : "is-warn"}"></span><span class="env-pill-text">Chrome</span></span>
    <span class="env-pill" title="LibreOffice PPT 渲染"><span class="env-dot ${s.libreoffice ? "is-ok" : "is-warn"}"></span><span class="env-pill-text">Office</span></span>
    <span class="env-pill" title="${esc(polishLabel)}"><span class="env-dot ${backend !== "none" ? "is-ok" : "is-warn"}"></span><span class="env-pill-text">AI</span></span>
  `;

  $("settings-polish-status").textContent = polishLabel;
  $("settings-polish-status").className = `badge ${backend !== "none" ? "badge-ok" : ""}`;

  const hint = $("ppt-fidelity-hint");
  if (hint) {
    if (s.libreoffice) {
      hint.className = "callout callout-ok";
      hint.textContent = "本机已检测到 LibreOffice：直接拖入 .pptx 即可高清原版还原，无需手动导 PDF。";
    } else {
      hint.className = "callout callout-info";
      hint.textContent =
        "本机未安装 LibreOffice：单独上传 .pptx 会使用简化重绘；如需 100% 保持原版排版，推荐将同名 .pptx 与导出的 .pdf 一起拖入。";
    }
  }

  ctrls.polishSplit?.setDisabled(backend === "none", "未启用 AI 服务，请前往「模型配置」开启");
  syncIngestGenUI();
}

function updateSidebarBadges({ projectCount, runningTasks } = {}) {
  if (typeof projectCount === "number") {
    const el = $("badge-project-count");
    if (el) {
      el.textContent = String(projectCount);
      el.hidden = projectCount <= 0;
    }
  }
  if (typeof runningTasks === "number") {
    const el = $("badge-running-tasks");
    if (el) {
      el.textContent = String(runningTasks);
      el.hidden = runningTasks <= 0;
    }
  }
}

function populateSkillSelects() {
  const skills = state.skills || [];
  const optionsHtml = skills
    .map((sk) => `<option value="${esc(sk.id)}">${esc(sk.name || sk.id)} (${esc(sk.id)})${sk.is_builtin ? "" : " · 自定义"}</option>`)
    .join("");

  const newSel = $("new-project-skill-select");
  if (newSel) {
    const prev = newSel.value || "auto";
    newSel.innerHTML = `<option value="auto">智能自动推荐（按素材类型自动匹配）</option>${optionsHtml}`;
    newSel.value = prev === "auto" || skills.some((s) => s.id === prev) ? prev : "auto";
  }

  const activeSel = $("active-project-skill-select");
  if (activeSel) {
    activeSel.innerHTML = `<option value="auto">Skill：自动匹配</option>${optionsHtml}`;
    if (state.project?.skill_id) {
      activeSel.value = skills.some((s) => s.id === state.project.skill_id) ? state.project.skill_id : "auto";
    }
  }
}

function syncIngestGenUI() {
  const aiAvailable = state.status?.polish?.backend !== "none";

  // Document card
  const docAI = state.docGenMode === "ai";
  const docHint = $("ai-director-unavailable-hint");
  if (docHint) docHint.hidden = !docAI || aiAvailable;
  const docBtn = $("btn-generate-doc-script");
  if (docBtn) {
    docBtn.textContent = docAI ? "一键 AI 智能导演生成 →" : "按免费规则快速生成分镜 →";
    docBtn.disabled = docAI && !aiAvailable;
  }

  // Markdown card
  const mdAI = state.mdGenMode === "ai";
  const mdHint = $("md-ai-unavailable-hint");
  if (mdHint) mdHint.hidden = !mdAI || aiAvailable;
  const mdBtn = $("btn-generate-md-script");
  if (mdBtn) {
    mdBtn.textContent = mdAI ? "生成 Markdown 动态分镜（AI）→" : "免费规则拆解 Markdown 分镜 →";
    mdBtn.disabled = mdAI && !aiAvailable;
  }
}

/* ============================================================
   VIEW 1: Dashboard (Compact 4 KPIs + 3 Recent Tasks + 3 Recent Projects)
   ============================================================ */
let dashboardInFlight = null;
async function loadDashboard() {
  if (dashboardInFlight) return dashboardInFlight;
  dashboardInFlight = api("/api/dashboard")
    .then((dash) => {
      state.dashboard = dash;
      state.taskStats = dash.task_stats || {};
      state.logStats = dash.log_stats || { INFO: 0, WARN: 0, ERROR: 0 };
      if (dash.env) {
        state.status = {
          ...(state.status || {}),
          ...dash.env,
          active_job: dash.active_job ?? state.status?.active_job ?? null,
          polish_styles: dash.polish_styles ?? state.status?.polish_styles ?? [],
        };
        renderEnvStatus();
      }
      renderDashboard();
      return dash;
    })
    .finally(() => {
      dashboardInFlight = null;
    });
  return dashboardInFlight;
}

function renderDashboard() {
  const dash = state.dashboard || {};
  const kpis = dash.kpis || {};
  const totalProjects = kpis.total_projects ?? state.projects.length;
  const deliveredProjects = kpis.delivered_projects ?? state.projects.filter((p) => p.has_video && p.qa_passed).length;
  const scriptedProjects = state.projects.filter((p) => p.has_script).length;
  const runningTasks = kpis.running_tasks ?? state.taskStats.active ?? 0;
  const completedTasks = state.taskStats.succeeded ?? 0;
  const errorLogs = kpis.error_logs_count ?? state.logStats.ERROR ?? 0;
  const warnLogs = state.logStats.WARN ?? 0;
  const skillsCount = kpis.skills_count ?? state.skills.length;

  $("kpi-total-projects").textContent = String(totalProjects);
  $("kpi-scripted-projects").textContent = String(scriptedProjects);
  $("kpi-delivered-projects").textContent = String(deliveredProjects);
  $("kpi-skills-count").textContent = String(skillsCount);
  $("kpi-running-tasks").textContent = String(runningTasks);
  $("kpi-completed-tasks").textContent = String(completedTasks);
  const errEl = $("kpi-error-logs");
  errEl.textContent = String(errorLogs);
  errEl.classList.toggle("is-err", errorLogs > 0);
  $("kpi-warn-logs").textContent = String(warnLogs);

  updateSidebarBadges({
    projectCount: totalProjects,
    runningTasks,
    errorLogs,
  });

  // Left: Running / Recent 3 Background Jobs
  const recentTasks = (dash.recent_tasks || []).slice(0, 3);
  const taskBox = $("dash-recent-tasks");
  if (!recentTasks.length) {
    taskBox.innerHTML = `<div class="dash-empty">当前暂无后台作业，导入素材或录制视频时会在此实时追踪。</div>`;
  } else {
    taskBox.innerHTML = recentTasks
      .map((t) => {
        const km = TASK_KIND_META[t.kind] || { label: t.kind, cls: "" };
        const sm = TASK_STATUS_META[t.status] || { label: t.status, cls: "" };
        const pct = Math.max(0, Math.min(100, Number(t.progress_pct || 0)));
        const fillCls = t.status === "succeeded" ? "is-done" : t.status === "failed" ? "is-fail" : t.status === "cancelled" ? "is-warn" : "";
        return `
          <div class="dash-item" style="cursor:pointer;" data-dash-open-task="${esc(t.id)}">
            <div class="dash-item-main">
              <div class="dash-item-title">
                <span class="badge ${km.cls}">${esc(km.label)}</span>
                <span>${esc(t.title || t.slug || t.id)}</span>
                <span class="badge ${sm.cls}">${esc(sm.label)}</span>
              </div>
              <div class="dash-item-meta">${esc(t.step_label || "等待处理")} · <span class="mono">${pct}%</span> · ${formatDuration(t.created_at, t.finished_at)}</div>
              <div class="progress-track" style="margin-top:6px;height:5px;">
                <div class="progress-fill ${fillCls}" style="width:${pct}%"></div>
              </div>
            </div>
          </div>`;
      })
      .join("");
    taskBox.querySelectorAll("[data-dash-open-task]").forEach((row) => {
      row.addEventListener("click", () => {
        const tid = row.dataset.dashOpenTask;
        switchView("tasks", { skipFetch: true });
        loadTasks().then(() => {
          if (tid) openTaskDetailDrawer(tid);
        }).catch(() => {});
      });
    });
  }

  // Right: Recent 3 Projects for Quick Resume
  const recentProjects = (dash.recent_projects || state.projects).slice(0, 3);
  const projBox = $("dash-recent-projects");
  if (!recentProjects.length) {
    projBox.innerHTML = `
      <div class="dash-empty">
        <div style="margin-bottom:10px;">还没有任何视频项目</div>
        <button type="button" class="btn btn-primary btn-sm empty-new-project-cta">+ 新建第一个项目</button>
      </div>`;
    projBox.querySelector(".empty-new-project-cta")?.addEventListener("click", openNewProjectModal);
  } else {
    projBox.innerHTML = recentProjects
      .map((p) => {
        const badge = stageBadgeForProject(p);
        const ptype = normalizeProjectType(p.project_type, p);
        const tm = PROJECT_TYPE_META[ptype] || PROJECT_TYPE_META.ppt;
        return `
          <div class="dash-item">
            <div class="dash-item-main">
              <div class="dash-item-title">
                <span class="badge ${tm.cls}">${esc(tm.label)}</span>
                <span>${esc(p.title || p.slug)}</span>
                <span class="badge ${badge.cls}">${esc(badge.text)}</span>
              </div>
              <div class="dash-item-meta mono">${esc(p.slug)} · ${p.scene_count || 0} 页 · ${esc(p.aspect_ratio || "16:9")}</div>
            </div>
            <button type="button" class="btn btn-secondary btn-sm" data-dash-open-project="${esc(p.slug)}">继续制作</button>
          </div>`;
      })
      .join("");
    projBox.querySelectorAll("[data-dash-open-project]").forEach((btn) => {
      btn.addEventListener("click", () => openProjectWorkspace(btn.dataset.dashOpenProject));
    });
  }
}

/* ============================================================
   VIEW 2: Projects List & 4-Stage Gated Pipeline
   ============================================================ */
function renderProjectQuickSelect() {
  const sel = $("project-quick-select");
  if (!sel) return;
  sel.innerHTML = `<option value="">— 切换视频项目 —</option>`;
  for (const p of state.projects) {
    const opt = document.createElement("option");
    opt.value = p.slug;
    opt.textContent = `${p.title || p.slug} (${p.scene_count || 0}页)`;
    sel.appendChild(opt);
  }
  sel.value = state.activeSlug || "";
}

function renderProjectsListView() {
  renderProjectQuickSelect();
  $("projects-list-view").hidden = false;
  $("project-workspace-view").hidden = true;

  const q = state.projectSearch.trim().toLowerCase();
  const typeFilter = state.projectTypeFilter;
  const filtered = state.projects.filter((p) => {
    const ptype = normalizeProjectType(p.project_type, p);
    if (typeFilter && ptype !== typeFilter) return false;
    if (!q) return true;
    return `${p.slug} ${p.title || ""} ${ptype}`.toLowerCase().includes(q);
  });
  $("project-list-count").textContent = `${filtered.length} 个项目`;

  const grid = $("projects-cards-grid");
  if (!filtered.length) {
    if (!state.projects.length) {
      grid.innerHTML = `
        <div class="dash-empty" style="grid-column:1/-1;padding:42px 20px;">
          <div style="font-size:15px;font-weight:700;color:var(--text-primary);margin-bottom:6px;">还没有任何视频项目</div>
          <div class="muted" style="margin-bottom:14px;">从 PPT 课件、Markdown 专栏或 Word/PDF 文档开始你的第一部讲解视频</div>
          <button type="button" class="btn btn-primary btn-sm empty-new-project-cta">+ 新建第一个项目</button>
        </div>`;
      grid.querySelector(".empty-new-project-cta")?.addEventListener("click", openNewProjectModal);
    } else {
      grid.innerHTML = `<div class="dash-empty" style="grid-column:1/-1;">没有符合当前筛选条件的项目</div>`;
    }
    return;
  }

  grid.innerHTML = "";
  for (const p of filtered) {
    const ss = getStageState(p);
    const badge = stageBadgeForProject(p);
    const ptype = normalizeProjectType(p.project_type, p);
    const tm = PROJECT_TYPE_META[ptype] || PROJECT_TYPE_META.ppt;
    const card = document.createElement("article");
    card.className = "project-card";
    card.dataset.projectCard = p.slug;
    card.dataset.projectType = ptype;
    const dotsHtml = (ss.stages || [])
      .map((st) => {
        const cls = st.completed ? "is-done" : st.id === ss.current_stage ? "is-active" : "";
        return `<span class="stage-mini-dot ${cls}" title="${esc(st.label)}：${esc(st.reason || st.status)}"></span>`;
      })
      .join("");

    card.innerHTML = `
      <div class="project-card-top">
        <div style="min-width:0;flex:1;">
          <div class="project-card-title-wrap">
            <h4 class="project-card-title">${esc(p.title || p.slug)}</h4>
            <span class="badge ${tm.cls}">${esc(tm.label)}</span>
          </div>
          <div class="project-card-slug">${esc(p.slug)} · ${p.scene_count || 0} 页 · ${esc(p.aspect_ratio || "16:9")} · Skill: ${esc(p.skill_id || tm.skill)}</div>
        </div>
        <span class="badge ${badge.cls}">${esc(badge.text)}</span>
      </div>
      <div class="project-stage-dots" aria-label="四阶段进度">${dotsHtml}</div>
      <div class="project-card-foot">
        <button type="button" class="btn btn-ghost btn-sm" data-del-proj="${esc(p.slug)}">删除</button>
        <button type="button" class="btn btn-primary btn-sm" data-open-proj="${esc(p.slug)}">进入制作 →</button>
      </div>
    `;
    card.querySelector("[data-open-proj]").addEventListener("click", () => openProjectWorkspace(p.slug));
    card.querySelector("[data-del-proj]").addEventListener("click", () => deleteProjectWithConfirm(p.slug));
    grid.appendChild(card);
  }
}

async function openProjectWorkspace(slug, targetStage = "") {
  stopAllAudioPreviews();
  state.activeSlug = slug;
  state.project = await api(`/api/projects/${encodeURIComponent(slug)}`);
  state.script = state.project.script ? structuredClone(state.project.script) : null;
  state.activeSceneIdx = 0;
  state.activeBeatIdx = 0;
  state.activeLineIdx = 0;
  state.sceneSearch = "";
  state.unlockPptAdvanced = false;
  state.yamlMode = false;
  state.stageSettingsOpen = false;
  $("scene-search-input").value = "";
  $("editor-settings-drawer").hidden = true;
  $("btn-toggle-stage-settings").setAttribute("aria-expanded", "false");
  $("btn-toggle-stage-settings").textContent = "画面与切页设置 ▾";
  ctrls.editorView.setValue("visual");
  markDirty(false);

  const ss = getStageState(state.project);
  if (targetStage && ss.stage_map?.[targetStage]?.unlocked) {
    state.activeStage = targetStage;
  } else {
    state.activeStage = ss.current_stage || (state.script ? "script" : "ingest");
  }

  switchView("projects", { skipFetch: true });
  renderProjectWorkspace();

  if (state.project.latest_job?.status === "running") {
    attachBuildStream(state.project.latest_job.id);
  }
}

function renderStageGateBar() {
  const ss = getStageState(state.project);
  const stateLabels = {
    completed: "已完成 ✓",
    needs_confirm: "待确认",
    pending: "待导入",
    ready: "已就绪",
    locked: "🔒 已锁定",
  };

  document.querySelectorAll("#stage-gate-bar .stage-step-btn").forEach((btn) => {
    const sid = btn.dataset.stage;
    const info = ss.stage_map?.[sid] || { unlocked: sid === "ingest", completed: false, status: "locked", reason: "" };
    const isCurrent = sid === state.activeStage;
    const isLocked = !info.unlocked;

    btn.classList.toggle("is-current", isCurrent);
    btn.classList.toggle("is-completed", Boolean(info.completed));
    btn.classList.toggle("is-locked", isLocked);
    btn.setAttribute("aria-selected", String(isCurrent));
    btn.setAttribute("aria-disabled", String(isLocked));
    btn.title = info.reason || "";

    const idxEl = btn.querySelector(".stage-step-idx");
    if (idxEl) idxEl.textContent = info.completed ? "✓" : String(STAGE_META[sid]?.order || "");
    const stEl = btn.querySelector(".stage-step-state");
    if (stEl) {
      if (info.stale) stEl.textContent = "已变更 · 需重确认";
      else stEl.textContent = stateLabels[info.status] || info.status;
    }
  });

  const curInfo = ss.stage_map?.[state.activeStage];
  const hintEl = $("stage-gate-hint");
  if (hintEl) {
    if (ss.legacy_completed) {
      hintEl.innerHTML = `<span class="badge badge-ok">历史成片已自动解锁全部阶段</span>`;
    } else if (curInfo?.stale) {
      hintEl.innerHTML = `<span class="badge badge-warn">${esc(curInfo.reason)}</span>`;
    } else if (curInfo?.reason) {
      hintEl.textContent = curInfo.reason;
    } else {
      hintEl.textContent = "";
    }
  }
}

function renderFocusedIngestCard() {
  const p = state.project;
  if (!p) return;
  const ptype = normalizeProjectType(p.project_type, p);
  $("ingest-card-ppt").hidden = ptype !== "ppt";
  $("ingest-card-markdown").hidden = ptype !== "markdown";
  $("ingest-card-document").hidden = ptype !== "document";
  if ($("ingest-url-bar")) $("ingest-url-bar").hidden = ptype === "ppt";

  const inputs = p.inputs || [];
  $("inputs-count").textContent = `${inputs.length} 个已上传素材`;
  const drawer = $("ingest-assets-drawer");
  drawer.hidden = inputs.length === 0;
  $("inputs-file-list").innerHTML = inputs.length
    ? inputs
        .map(
          (f) => `<li class="asset-row"><span>${esc(f.name)}</span><span class="mono muted">${(f.size / 1024).toFixed(1)} KB</span></li>`
        )
        .join("")
    : `<li class="muted">暂无文件</li>`;
  $("ingested-context-view").textContent = p.ingested_context || "暂无解析摘要。";

  if (inputs.length) {
    const names = inputs.map((f) => f.name).join("、");
    $("md-upload-status").textContent = `已上传：${names}`;
    $("doc-upload-status").textContent = `已上传：${names}`;
  } else {
    $("md-upload-status").textContent = "上传后自动解析标题层级与关键配图";
    $("doc-upload-status").textContent = "支持批量上传文档与图表截图";
  }

  const lc = p.launch_config || {};
  if (lc.aspect_ratio === "9:16" || lc.aspect_ratio === "16:9") {
    ctrls.mdAspect?.setValue(lc.aspect_ratio);
    ctrls.draftAspect?.setValue(lc.aspect_ratio);
  }
  if (lc.focus_brief && $("draft-brief") && !$("draft-brief").value.trim()) {
    $("draft-brief").value = lc.focus_brief;
  }
  const styleLabel = (LAUNCH_THEME_META[lc.theme] || LAUNCH_THEME_META.auto)?.label || "";
  for (const bid of ["md-launch-style-badge", "doc-launch-style-badge"]) {
    const badgeEl = $(bid);
    if (!badgeEl) continue;
    badgeEl.hidden = !styleLabel;
    badgeEl.textContent = styleLabel ? `视觉风格：${styleLabel}` : "";
  }

  syncIngestGenUI();
}

function renderProjectWorkspace() {
  const p = state.project;
  renderProjectQuickSelect();
  if (!p) {
    renderProjectsListView();
    return;
  }

  $("projects-list-view").hidden = true;
  $("project-workspace-view").hidden = false;

  const ptype = normalizeProjectType(p.project_type, p);
  const tm = PROJECT_TYPE_META[ptype] || PROJECT_TYPE_META.ppt;
  $("active-project-title").textContent = state.script?.meta?.title || p.slug;
  const badgeEl = $("active-project-type-badge");
  badgeEl.textContent = tm.label;
  badgeEl.className = `badge ${tm.cls}`;
  populateSkillSelects();
  const activeSkillSel = $("active-project-skill-select");
  if (activeSkillSel && p.skill_id) {
    if (![...activeSkillSel.options].some((o) => o.value === p.skill_id)) {
      const opt = document.createElement("option");
      opt.value = p.skill_id;
      opt.textContent = p.skill_id;
      activeSkillSel.appendChild(opt);
    }
    activeSkillSel.value = p.skill_id;
  }
  $("active-project-meta").textContent = `projects/${p.slug} · Skill: ${p.skill_id || tm.skill}（${p.skill_mode === "manual" ? "手动指定" : "自动匹配"}） · ${state.script ? `${state.script.scenes.length} 页分镜 · ${state.script.meta.aspect_ratio || "16:9"}` : "待导入素材"}`;

  const ss = getStageState(p);
  if (state.activeStage !== "ingest" && !ss.stage_map?.[state.activeStage]?.unlocked) {
    state.activeStage = ss.current_stage || "ingest";
  }

  renderStageGateBar();
  document.querySelectorAll(".stage-panel").forEach((panel) => {
    panel.classList.toggle("is-active", panel.id === `stage-panel-${state.activeStage}`);
  });

  // Stage 1: Strictly show only the 1 focused card for project_type
  renderFocusedIngestCard();

  // Stage 2: Script & Highlight Editor
  const hasScript = Boolean(state.script);
  if (hasScript) {
    syncMetaControls();
    $("yaml-textarea").value = p.script_yaml || "";
    renderEditorViewMode();
    $("outline-footer").hidden = Boolean(p.is_ppt_deck && !state.unlockPptAdvanced);
    const hlBtn = $("btn-highlight-only");
    if (hlBtn) {
      hlBtn.hidden = !p.is_ppt_deck;
      const aiAvailable = state.status?.polish?.backend !== "none";
      hlBtn.disabled = !aiAvailable;
      hlBtn.title = aiAvailable
        ? "100% 锁定当前台词原文不改一字，仅由纯文本 AI 匹配每页图表/要点生成精准聚光框"
        : "请先在「模型配置」开启文本大模型";
    }
    renderSceneOutline();
    renderSceneForm();
    if (state.activeStage === "script") requestAnimationFrame(() => refreshPreview());
  }

  // Stage 3: Voice & Audition
  if (hasScript) {
    renderVoiceStagePanel();
    if (state.activeStage === "voice") requestAnimationFrame(() => refreshVoicePreview());
  }

  // Stage 4: Build & Delivery
  renderDeliverySection();
  if (p.latest_job) {
    renderBuildJobState(p.latest_job);
  } else {
    state.currentBuildJobId = null;
    $("job-status-badge").textContent = "就绪";
    $("job-status-badge").className = "badge";
    $("build-progress-pct").textContent = "0%";
    $("build-progress-fill").style.width = "0%";
    $("build-progress-fill").className = "progress-fill";
    $("build-log-box").textContent = "点击「开始录制视频」启动四阶段流水线...";
    $("btn-start-build").disabled = false;
    $("btn-cancel-build").hidden = true;
    resetStepper();
  }
}

/* ============================================================
   Stage 2: Editor (Outline + Form + Real Stage Preview)
   ============================================================ */
function renderEditorViewMode() {
  $("visual-editor-wrap").hidden = state.yamlMode;
  $("yaml-editor-wrap").hidden = !state.yamlMode;
  ctrls.editorView.setValue(state.yamlMode ? "yaml" : "visual");
}

function syncMetaControls() {
  const meta = state.script.meta;
  $("meta-title").value = meta.title || "";
  ctrls.metaAspect.setValue(meta.aspect_ratio || "16:9");
  ctrls.metaTheme.setValue(meta.theme || "tech-dark");
  $("meta-transition").value = meta.transition || "fade";
  $("meta-transition-ms").value = meta.transition_ms ?? 420;
  if ($("meta-bgm")) $("meta-bgm").value = meta.bgm || "none";
  if ($("meta-sfx")) $("meta-sfx").checked = Boolean(meta.sfx);
  if ($("build-bgm-select")) $("build-bgm-select").value = meta.bgm || state.project?.launch_config?.bgm || "none";
  if ($("build-sfx-toggle")) $("build-sfx-toggle").checked = Boolean(meta.sfx ?? state.project?.launch_config?.sfx);
  if ($("build-skip-clean") && !state.project?.latest_job && state.project?.launch_config?.production_tier === "preview") {
    $("build-skip-clean").checked = true;
  }
}

function renderSceneOutline() {
  const scenes = state.script?.scenes || [];
  if (state.activeSceneIdx >= scenes.length) state.activeSceneIdx = Math.max(0, scenes.length - 1);
  const query = state.sceneSearch.trim().toLowerCase();
  const listEl = $("scene-outline-list");
  const diagMap = state.project?.scene_diagnostics || {};
  const attentionIds = new Set(Object.keys(diagMap).filter((sid) => (diagMap[sid] || []).length > 0));
  const attBtn = $("btn-filter-attention");
  const attCountEl = $("attention-filter-count");
  if (attCountEl) {
    attCountEl.textContent = String(attentionIds.size);
    attCountEl.className = `badge ${attentionIds.size > 0 ? "badge-warn" : ""}`;
  }
  if (attBtn) {
    attBtn.setAttribute("aria-pressed", String(state.filterAttentionOnly));
    attBtn.classList.toggle("is-active", state.filterAttentionOnly);
  }

  const filtered = scenes
    .map((sc, idx) => ({ sc, idx }))
    .filter(({ sc, idx }) => {
      if (state.filterAttentionOnly && !attentionIds.has(sc.id)) return false;
      if (!query) return true;
      const hay = `${sc.id} ${idx + 1} ${sc.title || ""} ${sc.template}`.toLowerCase();
      return hay.includes(query);
    });

  if (!filtered.length) {
    listEl.innerHTML = state.filterAttentionOnly
      ? `<div class="outline-empty">暂无需要处理的分镜问题</div>`
      : `<div class="outline-empty">没有匹配「${esc(state.sceneSearch.trim())}」的分镜</div>`;
    return;
  }

  listEl.innerHTML = filtered
    .map(({ sc, idx }) => {
      const lineCount = (sc.beats || []).reduce((acc, b) => acc + (b.lines?.length || 0), 0);
      const isSlide = sc.template === "slide_deck" && sc.slide_image;
      const ver = state.project?.asset_version || 0;
      const thumbUrl = isSlide ? `${projectFileUrl(state.activeSlug, sc.slide_image)}${ver ? `?v=${ver}` : ""}` : "";
      const thumbHtml = isSlide
        ? `<img class="outline-thumb" src="${thumbUrl}" alt="第 ${idx + 1} 页缩略图" loading="lazy" />`
        : "";
      const scDiags = diagMap[sc.id] || [];
      const hasErr = scDiags.some((d) => d.level === "error");
      const diagBadge = scDiags.length
        ? `<span class="badge ${hasErr ? "badge-err" : "badge-warn"}" title="${esc(scDiags.map((d) => d.message).join("；"))}" style="margin-left:4px;font-size:10px;padding:1px 5px;">${scDiags.length}</span>`
        : "";
      return `
        <button
          type="button"
          role="option"
          aria-selected="${idx === state.activeSceneIdx}"
          class="outline-item ${idx === state.activeSceneIdx ? "is-active" : ""}"
          data-scene-idx="${idx}"
        >
          ${thumbHtml}
          <div class="outline-item-head">
            <span>${esc(sc.id)} · ${isSlide ? "PPT" : esc(sc.template)}${diagBadge}</span>
            <span>${lineCount} 句</span>
          </div>
          <div class="outline-item-title">${esc(sc.title || `第 ${idx + 1} 页`)}</div>
        </button>`;
    })
    .join("");

  listEl.querySelectorAll(".outline-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      stopAllAudioPreviews();
      state.activeSceneIdx = Number(btn.dataset.sceneIdx);
      state.activeBeatIdx = 0;
      state.activeLineIdx = 0;
      ctrls.spotlightSwitch.setChecked(false);
      preview.setSpotlightMode(false);
      $("spotlight-active-banner").hidden = true;
      renderSceneOutline();
      renderSceneForm();
      refreshPreview();
    });
  });
}

function renderSceneForm() {
  const scenes = state.script?.scenes || [];
  const sc = scenes[state.activeSceneIdx];
  const container = $("scene-form-container");
  if (!sc) {
    container.innerHTML = "";
    return;
  }

  const imageAssets = (state.project?.inputs || []).filter((f) => f.is_image).map((f) => f.path);
  const slideAssets = state.project?.slides || [];
  const isSlideDeck = sc.template === "slide_deck";
  const isLockedPpt = isSlideDeck && !state.unlockPptAdvanced;

  $("ctrl-spotlight-switch").hidden = !isSlideDeck;
  $("btn-spotlight-clear").hidden = !isSlideDeck;

  const activeBeat = sc.beats?.[state.activeBeatIdx];
  const clearBtn = $("btn-spotlight-clear");
  const hasSpot = Boolean(activeBeat?.spotlight);
  clearBtn.disabled = !hasSpot;
  clearBtn.title = hasSpot ? "清除当前节拍的聚光框" : "当前节拍未设置聚光框";

  let headerExtraHtml = "";
  let bodyFieldsHtml = "";

  if (isLockedPpt) {
    const pm = state.project?.ppt_meta;
    const sm = pm?.slides_meta?.[sc.id];
    const aiAvailable = state.status?.polish?.backend !== "none";
    const sourceBadge = sm?.has_notes
      ? `<span class="badge badge-ok">来自你的演讲者备注</span>`
      : sm?.used_ocr
      ? `<span class="badge badge-accent">离线 OCR 提取 · ${sm.element_count} 个区块</span>`
      : sm
      ? `<span class="badge badge-warn">本页无备注 · ${sm.element_count} 个元素可自动聚光</span>`
      : "";
    const summaryText = pm
      ? `共 ${pm.total_slides} 页（${pm.notes_slides} 页有备注 / ${pm.missing_notes_slides} 页无备注）`
      : "画面内容保持不变，专注编辑讲稿与同步字幕";
    const approxNotice = pm?.approximate_render
      ? `<div class="callout callout-warn" style="margin-bottom:0;">当前页采用简化重绘，复杂排版建议从 WPS 导出同名 PDF 重新导入以 100% 保持原样。</div>`
      : "";

    const transitionOptsHtml = [
      ["auto", "跟随全局切换样式"],
      ["fade", "平滑淡化（零黑屏）"],
      ["push", "向左推进（PPT 经典）"],
      ["cover", "滑入覆盖"],
      ["wipe", "横向擦除"],
      ["zoom", "缩放叠化"],
      ["none", "无动画直切"],
    ]
      .map(([v, l]) => `<option value="${v}" ${(sc.transition || "auto") === v ? "selected" : ""}>${l}</option>`)
      .join("");
    const stepCount = (sc.beats || []).filter((b) => b.slide_image || (b.svg_effect_index !== null && b.svg_effect_index !== undefined)).length;
    const svgEngineBadge = sc.svg_deck
      ? `<span class="badge badge-ok" style="margin-left:6px;">原生 PPT 动画引擎已启用（SVG+SMIL${sc.svg_effect_count ? ` · ${sc.svg_effect_count} 步动效` : ""}）</span>`
      : stepCount > 1
      ? `<span class="badge badge-accent" style="margin-left:6px;">已自动展开 ${stepCount} 步点击动画</span>`
      : "";

    headerExtraHtml = `
      ${approxNotice}
      <div class="callout callout-info" style="margin-bottom:0;">
        <div>
          <strong>原版 PPT 画布已锁定</strong> ${sourceBadge}
          ${svgEngineBadge}
          <div class="muted" style="margin-top:2px;">${esc(summaryText)}</div>
        </div>
        <div class="btn-group">
          <button type="button" class="btn btn-highlight btn-sm" id="btn-ppt-highlight-scene" ${!aiAvailable ? "disabled title='请先在模型配置开启 AI'" : ""}>✨ 标重点(锁稿)</button>
          <button type="button" class="btn btn-secondary btn-sm" id="btn-ppt-narrate-scene" ${!aiAvailable ? "disabled title='请先在模型配置开启 AI'" : ""}>生成本页讲稿</button>
          ${
            pm && pm.missing_notes_slides > 0
              ? `<button type="button" class="btn btn-primary btn-sm" id="btn-ppt-narrate-missing" ${!aiAvailable ? "disabled title='请先在模型配置开启 AI'" : ""}>补全 ${pm.missing_notes_slides} 页无备注讲稿</button>`
              : ""
          }
          <button type="button" class="btn-link" id="btn-toggle-ppt-adv">高级字段</button>
        </div>
      </div>
      <div class="control-block">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
          <span class="control-label">PPT 画面与字幕构图</span>
          <button type="button" class="btn-link" id="btn-apply-framing-all">应用当前构图到全部 PPT 页</button>
        </div>
        <div id="ctrl-ppt-framing"></div>
      </div>
      <label class="field-stack">
        <span>本页入场切换样式</span>
        <div style="display:flex;gap:8px;align-items:center;">
          <select data-sc-field="transition" style="flex:1;max-width:300px;">${transitionOptsHtml}</select>
          <button type="button" class="btn btn-ghost btn-sm" id="btn-preview-transition" ${state.activeSceneIdx === 0 ? "disabled title='第 1 页无上一页可预览切换'" : ""}>▶ 预览切换</button>
        </div>
      </label>`;
  } else {
    let templateFieldsHtml = "";
    if (isSlideDeck) {
      const opts = [...new Set([sc.slide_image, ...slideAssets].filter(Boolean))];
      templateFieldsHtml = `
        <div class="callout callout-warn" style="margin-bottom:0;">
          <span>高级编辑模式：可修改模板或画布路径。</span>
          <button type="button" class="btn-link" id="btn-toggle-ppt-adv">返回 PPT 极简锁定模式</button>
        </div>
        <label class="field-stack">
          <span>幻灯片页面图 (slide_image)</span>
          <input data-sc-field="slide_image" list="slide-image-list" type="text" value="${esc(sc.slide_image)}" />
          <datalist id="slide-image-list">${opts.map((o) => `<option value="${esc(o)}"></option>`).join("")}</datalist>
        </label>
        <div class="control-block">
          <span class="control-label">PPT 画面与字幕构图</span>
          <div id="ctrl-ppt-framing"></div>
        </div>`;
    } else if (sc.template === "split_media") {
      const opts = [...new Set([sc.media_path, ...imageAssets].filter(Boolean))];
      templateFieldsHtml = `
        <div class="form-grid-2">
          <label class="field-stack">
            <span>配图路径 (media_path)</span>
            <input data-sc-field="media_path" list="media-asset-list" type="text" value="${esc(sc.media_path)}" />
            <datalist id="media-asset-list">${opts.map((o) => `<option value="${esc(o)}"></option>`).join("")}</datalist>
          </label>
          <div class="control-block">
            <span class="control-label">配图位置</span>
            <div id="ctrl-media-side"></div>
          </div>
        </div>
        <label class="field-stack">
          <span>配图说明 (media_caption)</span>
          <input data-sc-field="media_caption" type="text" value="${esc(sc.media_caption)}" />
        </label>`;
    } else if (sc.template === "quote_code") {
      templateFieldsHtml = `
        <label class="field-stack">
          <span>金句文本 (quote)</span>
          <input data-sc-field="quote" type="text" value="${esc(sc.quote)}" />
        </label>
        <div class="form-grid-2">
          <label class="field-stack"><span>出处 / 作者 (author)</span><input data-sc-field="author" type="text" value="${esc(sc.author)}" /></label>
          <label class="field-stack"><span>代码语言 (code_lang)</span><input data-sc-field="code_lang" type="text" value="${esc(sc.code_lang)}" /></label>
        </div>
        <label class="field-stack">
          <span>代码片段（选填）</span>
          <textarea data-sc-field="code" rows="4" class="mono">${esc(sc.code)}</textarea>
        </label>`;
    } else if (sc.template === "quote_excerpt") {
      const hlText = Array.isArray(sc.excerpt_highlights) ? sc.excerpt_highlights.join("\n") : "";
      templateFieldsHtml = `
        <label class="field-stack">
          <span>原文摘录（1~4 句，微距纸张呈现）</span>
          <textarea data-sc-field="quote" rows="3" placeholder="粘贴需要强调的报告/论文/规范原文段落...">${esc(sc.quote)}</textarea>
        </label>
        <label class="field-stack">
          <span>来源标题 / 页码 (excerpt_source)</span>
          <input data-sc-field="excerpt_source" type="text" placeholder="例如：2026 年度架构白皮书 · 第 12 页" value="${esc(sc.excerpt_source)}" />
        </label>
        <label class="field-stack">
          <span>逐段高亮原句片段（每行一条，随节拍依次划线）</span>
          <textarea id="excerpt-highlights-textarea" rows="3" placeholder="每行填写一个需要高亮扫过的原文短语">${esc(hlText)}</textarea>
        </label>`;
    } else if (sc.template === "metric_chart") {
      templateFieldsHtml = `
        <div class="form-grid-2">
          <label class="field-stack">
            <span>数值单位 (chart_unit，选填)</span>
            <input data-sc-field="chart_unit" type="text" placeholder="例如：% / ms / 倍" value="${esc(sc.chart_unit)}" />
          </label>
          <label class="field-stack">
            <span>最大值基准 (chart_max，选填)</span>
            <input id="chart-max-input" type="number" step="any" min="0" placeholder="自动取最大项" value="${sc.chart_max ?? ""}" />
          </label>
        </div>`;
    } else if (sc.template === "keyword_morph") {
      templateFieldsHtml = `
        <div class="form-grid-2">
          <label class="field-stack"><span>前缀锚词 (morph_prefix)</span><input data-sc-field="morph_prefix" type="text" placeholder="例如：模型不是在" value="${esc(sc.morph_prefix)}" /></label>
          <label class="field-stack"><span>后缀锚词 (morph_suffix)</span><input data-sc-field="morph_suffix" type="text" placeholder="例如：而是续写概率" value="${esc(sc.morph_suffix)}" /></label>
        </div>
        <div class="form-grid-2">
          <label class="field-stack"><span>原词（将被划线替换）</span><input data-sc-field="morph_from" type="text" placeholder="例如：查询事实" value="${esc(sc.morph_from)}" /></label>
          <label class="field-stack"><span>新词（替换呈现）</span><input data-sc-field="morph_to" type="text" placeholder="例如：预测下一个字" value="${esc(sc.morph_to)}" /></label>
        </div>`;
    } else if (sc.template === "comparison") {
      templateFieldsHtml = `
        <div class="form-grid-2">
          <label class="field-stack"><span>左栏标题</span><input data-sc-field="left_title" type="text" value="${esc(sc.left_title)}" /></label>
          <label class="field-stack"><span>右栏标题</span><input data-sc-field="right_title" type="text" value="${esc(sc.right_title)}" /></label>
        </div>`;
    }

    const showItems = ["bullets", "split_media", "flow", "timeline", "cause_chain", "metric_chart", "summary"].includes(sc.template);
    const itemsHtml = showItems
      ? `
        <div class="sub-card">
          <div class="sub-card-head">
            <span>画面卡片要点 (${(sc.items || []).length})</span>
            <button type="button" class="btn btn-ghost btn-sm" id="btn-add-item">+ 添加要点</button>
          </div>
          ${(sc.items || [])
            .map(
              (it, idx) => `
            <div class="form-grid-2" style="align-items:center;">
              <div style="display:flex;gap:6px;">
                <input type="text" style="width:82px;" data-item-idx="${idx}" data-item-field="icon" placeholder="图标key" title="可选 SVG 图标名，如 brain / cpu / shield / chart" value="${esc(it.icon || "")}" />
                <input type="text" style="flex:1;" data-item-idx="${idx}" data-item-field="title" placeholder="要点标题" value="${esc(it.title)}" />
              </div>
              <div style="display:flex;gap:6px;">
                ${
                  sc.template === "metric_chart"
                    ? `<input type="text" style="width:84px;" data-item-idx="${idx}" data-item-field="value" placeholder="数值" value="${esc(it.value || "")}" />`
                    : ""
                }
                <input type="text" style="flex:1;" data-item-idx="${idx}" data-item-field="detail" placeholder="详细说明" value="${esc(it.detail)}" />
                <button type="button" class="btn btn-danger btn-sm" data-del-item="${idx}">删</button>
              </div>
            </div>`
            )
            .join("")}
        </div>`
      : "";

    bodyFieldsHtml = `
      <div class="form-grid-2">
        <label class="field-stack">
          <span>视觉模板</span>
          <select data-sc-field="template">
            ${TEMPLATES.map(([val, label]) => `<option value="${val}" ${sc.template === val ? "selected" : ""}>${label}</option>`).join("")}
          </select>
        </label>
        <label class="field-stack">
          <span>分镜标题 (title)</span>
          <input data-sc-field="title" type="text" value="${esc(sc.title)}" />
        </label>
      </div>
      ${
        sc.template === "hero" || sc.template === "section"
          ? `<div class="form-grid-2">
              <label class="field-stack"><span>副标题 (subtitle)</span><input data-sc-field="subtitle" type="text" value="${esc(sc.subtitle)}" /></label>
              <label class="field-stack"><span>角标 / 章节号</span><input data-sc-field="${sc.template === "section" ? "chapter_number" : "tag"}" type="text" value="${esc(sc.template === "section" ? sc.chapter_number : sc.tag)}" /></label>
            </div>`
          : ""
      }
      ${templateFieldsHtml}
      ${itemsHtml}
    `;
  }

  const beatsHtml = (sc.beats || [])
    .map((b, bi) => {
      const spotText = b.spotlight
        ? `聚光框 x=${b.spotlight.x}% y=${b.spotlight.y}% w=${b.spotlight.w}% h=${b.spotlight.h}%`
        : "未设置聚光框";
      const hasStepTag = Boolean(b.slide_image) || (sc.svg_deck && sc.beats.length > 1 && b.svg_effect_index !== null && b.svg_effect_index !== undefined);
      const stepTag = hasStepTag
        ? `<span class="badge badge-accent" style="margin-left:6px;">${sc.svg_deck ? "原生动画" : "动画步骤"} ${bi + 1}/${sc.beats.length}</span>`
        : "";
      return `
        <div class="sub-card">
          <div class="sub-card-head">
            <span class="mono">节拍 ${esc(b.id)} ${isSlideDeck ? `· ${spotText}` : ""}${stepTag}</span>
            <div class="btn-group">
              <button type="button" class="btn btn-ghost btn-sm" data-focus-beat="${bi}">预览此节拍</button>
              <button type="button" class="btn btn-ghost btn-sm" data-add-line="${bi}">+ 加一句</button>
              ${sc.beats.length > 1 ? `<button type="button" class="btn btn-danger btn-sm" data-del-beat="${bi}">删节拍</button>` : ""}
            </div>
          </div>
          ${(b.lines || [])
            .map((ln, li) => {
              const len = (ln.text || "").trim().length;
              return `
                <div class="line-row">
                  <input type="text" data-beat-idx="${bi}" data-line-idx="${li}" value="${esc(ln.text)}" placeholder="输入单句口播与对应字幕（建议 ≤24 字）" />
                  <span class="char-count ${len > 26 ? "is-long" : ""}" title="超过 26 字渲染时会自动按标点分段">${len}/26字</span>
                  ${b.lines.length > 1 ? `<button type="button" class="btn btn-ghost btn-sm" data-del-line="${bi}:${li}" aria-label="删除此句">×</button>` : `<span></span>`}
                </div>`;
            })
            .join("")}
        </div>`;
    })
    .join("");

  const evidenceList = Array.isArray(sc.evidence) ? sc.evidence : [];
  const evidenceChipsHtml = evidenceList.length
    ? `<div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:6px;">
        ${evidenceList
          .map((ev) => {
            const rawSrc = String(ev?.source || "").trim();
            const baseName = rawSrc ? rawSrc.split("/").pop() : "来源";
            const pagePart = ev?.page ? ` · 第 ${esc(ev.page)} 页` : ev?.section ? ` · ${esc(ev.section)}` : "";
            return `<span class="badge" title="${esc(ev?.excerpt || rawSrc)}" style="font-weight:500;">来源：${esc(baseName)}${pagePart}</span>`;
          })
          .join("")}
      </div>`
    : "";
  const activeDiags = (state.project?.scene_diagnostics || {})[sc.id] || [];
  const diagStripHtml = activeDiags.length
    ? `<div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:6px;">
        ${activeDiags
          .map(
            (d) => `<span class="badge ${d.level === "error" ? "badge-err" : "badge-warn"}" style="font-weight:500;">${esc(d.message)}</span>`
          )
          .join("")}
      </div>`
    : "";

  container.innerHTML = `
    <div class="scene-card-head">
      <div>
        <strong class="mono">${esc(sc.id)}</strong>
        <span class="muted" style="margin-left:8px;">${esc(sc.title || `第 ${state.activeSceneIdx + 1} 页`)}</span>
      </div>
      <div class="btn-group">
        ${
          !isLockedPpt
            ? `<button type="button" class="btn btn-ghost btn-sm" id="btn-move-scene-up" ${state.activeSceneIdx === 0 ? "disabled title='已经是第一页'" : "title='上移此页'"}>↑</button>
               <button type="button" class="btn btn-ghost btn-sm" id="btn-move-scene-down" ${state.activeSceneIdx === scenes.length - 1 ? "disabled title='已经是最后一页'" : "title='下移此页'"}>↓</button>`
            : ""
        }
        <div id="ctrl-scene-more-menu"></div>
      </div>
    </div>
    ${evidenceChipsHtml}
    ${diagStripHtml}

    ${headerExtraHtml}
    ${bodyFieldsHtml}

    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
      <span style="font-size:13px;font-weight:700;">本页口播讲稿与同步字幕</span>
      <button type="button" class="btn btn-ghost btn-sm" id="btn-add-beat">+ 新增节拍 Beat</button>
    </div>
    ${beatsHtml}
  `;

  createDropdownMenuButton(container.querySelector("#ctrl-scene-more-menu"), {
    label: "…",
    ariaLabel: "当前分镜更多操作",
    items: () => [
      { label: "上移此页", disabled: state.activeSceneIdx === 0, disabledReason: "已经是第一页", onSelect: () => moveScene(-1) },
      { label: "下移此页", disabled: state.activeSceneIdx === scenes.length - 1, disabledReason: "已经是最后一页", onSelect: () => moveScene(1) },
      { label: "复制此页", hint: "在当前页后生成副本", onSelect: () => duplicateActiveScene() },
      { divider: true },
      {
        label: "删除此页",
        danger: true,
        disabled: scenes.length <= 1,
        disabledReason: "至少保留 1 页分镜",
        onSelect: () => {
          state.script.scenes.splice(state.activeSceneIdx, 1);
          state.activeSceneIdx = Math.max(0, state.activeSceneIdx - 1);
          markDirty();
          renderSceneOutline();
          renderSceneForm();
          refreshPreview();
        },
      },
    ],
  });

  const framingHost = container.querySelector("#ctrl-ppt-framing");
  if (framingHost) {
    createRadioGroup(framingHost, {
      name: `ppt-framing-${sc.id}`,
      label: "PPT 画面与字幕构图",
      value: sc.framing === "safe" ? "safe" : "full",
      options: [
        {
          value: "full",
          title: "全屏铺满叠加字幕（默认）",
          badge: "默认",
          badgeClass: "badge-accent",
          description: "原版 PPT 100% 全屏铺满画布，底部字幕悬浮叠在画面下方。",
        },
        {
          value: "safe",
          title: "安全防遮挡构图（可选）",
          description: "上方 88% 完整展示原版 PPT 画面，底部 12% 留给独立字幕带。",
        },
      ],
      onChange(val) {
        sc.framing = val;
        markDirty();
        refreshPreview();
      },
    });
  }
  container.querySelector("#btn-apply-framing-all")?.addEventListener("click", () => {
    const mode = sc.framing === "safe" ? "safe" : "full";
    let count = 0;
    for (const item of state.script?.scenes || []) {
      if (item.template === "slide_deck") {
        item.framing = mode;
        count++;
      }
    }
    markDirty();
    refreshPreview();
    showToast(`已将全部 ${count} 页 PPT 设为「${mode === "full" ? "全屏铺满叠加字幕" : "安全防遮挡构图"}」（请点保存）。`, "ok");
  });

  const mediaSideHost = container.querySelector("#ctrl-media-side");
  if (mediaSideHost) {
    createSegmentedControl(mediaSideHost, {
      label: "配图位置",
      value: sc.media_side === "left" ? "left" : "right",
      options: [
        { value: "left", label: "图在左" },
        { value: "right", label: "图在右" },
      ],
      onChange(val) {
        sc.media_side = val;
        markDirty();
        refreshPreview();
      },
    });
  }

  container.querySelector("#btn-toggle-ppt-adv")?.addEventListener("click", () => {
    state.unlockPptAdvanced = !state.unlockPptAdvanced;
    $("outline-footer").hidden = Boolean(state.project?.is_ppt_deck && !state.unlockPptAdvanced);
    renderSceneForm();
  });
  container.querySelector("#btn-ppt-highlight-scene")?.addEventListener("click", () => {
    runPptNarration({ sceneId: sc.id, notesPolicy: "highlight_only" });
  });
  container.querySelector("#btn-ppt-narrate-scene")?.addEventListener("click", () => {
    runPptNarration({ sceneId: sc.id, notesPolicy: "rewrite_all" });
  });
  container.querySelector("#btn-ppt-narrate-missing")?.addEventListener("click", () => {
    runPptNarration({ notesPolicy: "preserve_notes" });
  });
  container.querySelector("#btn-preview-transition")?.addEventListener("click", () => {
    preview.playTransitionPreview();
  });

  container.querySelector("#chart-max-input")?.addEventListener("input", (e) => {
    const raw = e.target.value.trim();
    sc.chart_max = raw === "" ? null : Number(raw);
    markDirty();
    refreshPreview();
  });

  container.querySelector("#excerpt-highlights-textarea")?.addEventListener("input", (e) => {
    sc.excerpt_highlights = e.target.value
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);
    markDirty();
    refreshPreview();
  });

  container.querySelectorAll("[data-sc-field]").forEach((el) => {
    const evt = el.tagName === "SELECT" ? "change" : "input";
    el.addEventListener(evt, () => {
      const field = el.dataset.scField;
      sc[field] = el.value;
      if (field === "template") {
        if (el.value === "slide_deck" && !sc.slide_image && slideAssets[0]) sc.slide_image = slideAssets[0];
        if (el.value === "split_media" && !sc.media_path && imageAssets[0]) sc.media_path = imageAssets[0];
        renderSceneOutline();
        renderSceneForm();
      } else if (field === "title") {
        renderSceneOutline();
      }
      markDirty();
      refreshPreview();
      if (field === "transition" && state.activeSceneIdx > 0) {
        preview.playTransitionPreview();
      }
    });
  });

  container.querySelectorAll("[data-item-idx]").forEach((el) => {
    el.addEventListener("input", () => {
      const idx = Number(el.dataset.itemIdx);
      sc.items[idx][el.dataset.itemField] = el.value;
      markDirty();
      refreshPreview();
    });
  });
  container.querySelector("#btn-add-item")?.addEventListener("click", () => {
    sc.items = sc.items || [];
    sc.items.push({ title: "新要点", detail: "", badge: String(sc.items.length + 1).padStart(2, "0"), value: "" });
    markDirty();
    renderSceneForm();
    refreshPreview();
  });
  container.querySelectorAll("[data-del-item]").forEach((btn) => {
    btn.addEventListener("click", () => {
      sc.items.splice(Number(btn.dataset.delItem), 1);
      markDirty();
      renderSceneForm();
      refreshPreview();
    });
  });

  container.querySelectorAll("[data-beat-idx][data-line-idx]").forEach((el) => {
    el.addEventListener("focus", () => {
      state.activeBeatIdx = Number(el.dataset.beatIdx);
      state.activeLineIdx = Number(el.dataset.lineIdx);
      refreshPreview();
    });
    el.addEventListener("input", () => {
      const bi = Number(el.dataset.beatIdx);
      const li = Number(el.dataset.lineIdx);
      sc.beats[bi].lines[li].text = el.value;
      const counter = el.nextElementSibling;
      if (counter) {
        const len = el.value.trim().length;
        counter.textContent = `${len}/26字`;
        counter.classList.toggle("is-long", len > 26);
      }
      state.activeBeatIdx = bi;
      state.activeLineIdx = li;
      markDirty();
      refreshPreview();
    });
  });

  container.querySelectorAll("[data-focus-beat]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.activeBeatIdx = Number(btn.dataset.focusBeat);
      state.activeLineIdx = 0;
      renderSceneForm();
      refreshPreview();
    });
  });

  container.querySelectorAll("[data-add-line]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const bi = Number(btn.dataset.addLine);
      sc.beats[bi].lines.push({ text: "新增一句口播说明。", tts_text: "" });
      state.activeBeatIdx = bi;
      state.activeLineIdx = sc.beats[bi].lines.length - 1;
      markDirty();
      renderSceneOutline();
      renderSceneForm();
      refreshPreview();
    });
  });

  container.querySelectorAll("[data-del-line]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const [bi, li] = btn.dataset.delLine.split(":").map(Number);
      sc.beats[bi].lines.splice(li, 1);
      state.activeLineIdx = Math.max(0, state.activeLineIdx - 1);
      markDirty();
      renderSceneOutline();
      renderSceneForm();
      refreshPreview();
    });
  });

  container.querySelector("#btn-add-beat")?.addEventListener("click", () => {
    const nextNum = sc.beats.length + 1;
    const showItems = ["bullets", "split_media", "flow", "timeline", "cause_chain", "metric_chart", "summary"].includes(sc.template);
    sc.beats.push({
      id: `b${String(nextNum).padStart(2, "0")}`,
      reveal_index: showItems ? Math.min(nextNum - 1, Math.max(0, (sc.items || []).length - 1)) : null,
      target: "",
      spotlight: null,
      highlight_lines: [],
      lines: [{ text: "新的节拍口播台词。", tts_text: "" }],
    });
    state.activeBeatIdx = sc.beats.length - 1;
    state.activeLineIdx = 0;
    markDirty();
    renderSceneOutline();
    renderSceneForm();
    refreshPreview();
  });

  container.querySelectorAll("[data-del-beat]").forEach((btn) => {
    btn.addEventListener("click", () => {
      sc.beats.splice(Number(btn.dataset.delBeat), 1);
      state.activeBeatIdx = Math.max(0, state.activeBeatIdx - 1);
      state.activeLineIdx = 0;
      markDirty();
      renderSceneOutline();
      renderSceneForm();
      refreshPreview();
    });
  });

  container.querySelector("#btn-move-scene-up")?.addEventListener("click", () => moveScene(-1));
  container.querySelector("#btn-move-scene-down")?.addEventListener("click", () => moveScene(1));
}

function nextUniqueSceneId() {
  const existingIds = new Set((state.script?.scenes || []).map((s) => s.id));
  let n = existingIds.size + 1;
  while (existingIds.has(`s${String(n).padStart(2, "0")}`)) n++;
  return `s${String(n).padStart(2, "0")}`;
}

function duplicateActiveScene() {
  const scenes = state.script?.scenes;
  if (!scenes) return;
  const copy = structuredClone(scenes[state.activeSceneIdx]);
  copy.id = nextUniqueSceneId();
  scenes.splice(state.activeSceneIdx + 1, 0, copy);
  state.activeSceneIdx += 1;
  markDirty();
  renderSceneOutline();
  renderSceneForm();
  refreshPreview();
}

function moveScene(delta) {
  const scenes = state.script.scenes;
  const idx = state.activeSceneIdx;
  const target = idx + delta;
  if (target < 0 || target >= scenes.length) return;
  [scenes[idx], scenes[target]] = [scenes[target], scenes[idx]];
  state.activeSceneIdx = target;
  markDirty();
  renderSceneOutline();
  renderSceneForm();
  refreshPreview();
}

function refreshPreview() {
  if (!state.script || !state.activeSlug) return;
  const sc = state.script.scenes[state.activeSceneIdx];
  if (!sc) return;
  const beats = sc.beats || [];
  if (state.activeBeatIdx >= beats.length) state.activeBeatIdx = Math.max(0, beats.length - 1);
  const lines = beats[state.activeBeatIdx]?.lines || [];
  if (state.activeLineIdx >= lines.length) state.activeLineIdx = Math.max(0, lines.length - 1);

  $("preview-beat-pills").innerHTML = beats
    .map(
      (b, bi) =>
        `<button type="button" class="cue-pill ${bi === state.activeBeatIdx ? "is-active" : ""}" data-pbeat="${bi}">${esc(b.id)}</button>`
    )
    .join("");
  $("preview-beat-pills").querySelectorAll("[data-pbeat]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.activeBeatIdx = Number(btn.dataset.pbeat);
      state.activeLineIdx = 0;
      renderSceneForm();
      refreshPreview();
    });
  });

  $("preview-line-pills").innerHTML = lines
    .map(
      (ln, li) =>
        `<button type="button" class="cue-pill ${li === state.activeLineIdx ? "is-active" : ""}" data-pline="${li}">${esc(ln.text || `第${li + 1}句`)}</button>`
    )
    .join("");
  $("preview-line-pills").querySelectorAll("[data-pline]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.activeLineIdx = Number(btn.dataset.pline);
      refreshPreview();
    });
  });

  const prevScene = state.activeSceneIdx > 0 ? state.script.scenes[state.activeSceneIdx - 1] : null;
  preview.render({
    slug: state.activeSlug,
    meta: state.script.meta,
    scene: sc,
    prevScene,
    sceneIndex: state.activeSceneIdx,
    totalScenes: state.script.scenes.length,
    beatIndex: state.activeBeatIdx,
    lineIndex: state.activeLineIdx,
    burnSubtitles: state.previewBurnSubs,
    assetVersion: state.project?.asset_version || 0,
  });
}

/* ============================================================
   Stage 3: Voice & Audition
   ============================================================ */
function buildVoiceOptions() {
  const options = [];
  const seenSpeakers = new Set();
  for (const c of state.voices.cloned || []) {
    seenSpeakers.add(c.speaker_id);
    const name = c.alias === "my-voice" ? "我的复刻声音" : `复刻声音 · ${c.alias}`;
    const suffix = c.is_postpaid_custom && !c.confirmed_for_production ? "（待确认激活）" : `（${c.speaker_id}）`;
    options.push({
      value: c.alias,
      label: `${name}${suffix}`,
      tag: "豆包复刻",
      sub: c.speaker_id,
      ready: Boolean(c.confirmed_for_production),
    });
  }
  for (const b of state.voices.builtins || []) {
    if (b.profile === "pro" && seenSpeakers.has(b.voice)) continue;
    const tag = b.profile === "qwen" ? "阿里千问" : b.profile === "pro" ? "豆包官方" : "免费语音";
    options.push({
      value: b.profile,
      label: b.label,
      tag,
      sub: b.model ? `${b.model} · ${b.voice}` : b.voice,
      ready: !b.requires_key || Boolean(b.configured),
    });
  }
  return options;
}

function preferredDefaultVoice() {
  const readyClone = (state.voices.cloned || []).find((c) => c.confirmed_for_production);
  if (readyClone) return readyClone.alias;
  const pro = (state.voices.builtins || []).find((b) => b.profile === "pro" && b.configured);
  if (pro) return "pro";
  return "draft";
}

function populateVoiceSelects() {
  const options = buildVoiceOptions();
  const defaultChoice = preferredDefaultVoice();
  const fill = (sel, includeEmpty = false) => {
    if (!sel) return;
    const current = sel.value;
    sel.innerHTML = "";
    if (includeEmpty) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "跟随脚本默认";
      sel.appendChild(opt);
    }
    for (const item of options) {
      const opt = document.createElement("option");
      opt.value = item.value;
      opt.textContent = item.label;
      sel.appendChild(opt);
    }
    if (current && [...sel.options].some((o) => o.value === current)) {
      sel.value = current;
    } else if (!includeEmpty && [...sel.options].some((o) => o.value === defaultChoice)) {
      sel.value = defaultChoice;
    }
  };

  fill($("ppt-tts-select"), false);
  fill($("md-tts-select"), false);
  fill($("doc-tts-select"), false);
  fill($("voice-tts-profile"), false);
  fill($("build-tts-select"), true);
}

function renderVoiceStagePanel() {
  if (!state.script) return;
  const tts = state.script.meta.tts || (state.script.meta.tts = { profile: "draft", speed: 1.0 });
  const currentProfile = tts.profile || "draft";
  const speed = tts.speed ?? 1.0;

  const sel = $("voice-tts-profile");
  if (sel) {
    if (![...sel.options].some((o) => o.value === currentProfile)) {
      const opt = document.createElement("option");
      opt.value = currentProfile;
      opt.textContent = currentProfile;
      sel.appendChild(opt);
    }
    sel.value = currentProfile;
  }
  $("voice-tts-speed").value = speed;
  $("voice-tts-speed-range").value = speed;

  const options = buildVoiceOptions();
  const cardsEl = $("voice-profile-cards");
  cardsEl.innerHTML = options
    .map(
      (opt) => `
      <button type="button" class="voice-pick-card ${opt.value === currentProfile ? "is-selected" : ""}" data-pick-voice="${esc(opt.value)}">
        <div class="voice-pick-head">
          <span>${esc(opt.label)}</span>
          <span class="badge ${opt.ready ? "badge-ok" : "badge-warn"}">${esc(opt.tag)}</span>
        </div>
        <div class="voice-pick-sub mono">${esc(opt.sub || opt.value)}</div>
      </button>`
    )
    .join("");
  cardsEl.querySelectorAll("[data-pick-voice]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.script.meta.tts.profile = btn.dataset.pickVoice;
      state.script.meta.tts.provider = "";
      markDirty();
      renderVoiceStagePanel();
    });
  });

  $("voice-gate-summary").textContent = `当前配音：${currentProfile} · 语速 ${Number(speed).toFixed(2)}x`;

  const scenes = state.script.scenes || [];
  $("voice-scene-count").textContent = `${scenes.length} 页`;
  const listEl = $("voice-scene-list");
  listEl.innerHTML = scenes
    .map((sc, idx) => {
      const firstLine = sc.beats?.[0]?.lines?.[0]?.text || "暂无台词";
      return `
        <div class="voice-scene-row ${idx === state.activeSceneIdx ? "is-active" : ""}" data-vscene="${idx}">
          <div style="min-width:0;flex:1;">
            <div style="font-size:12.5px;font-weight:700;"><span class="mono">${esc(sc.id)}</span> · ${esc(sc.title || `第 ${idx + 1} 页`)}</div>
            <div class="muted" style="font-size:11.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${esc(firstLine)}</div>
          </div>
          <button type="button" class="btn btn-secondary btn-sm" data-vscene-play="${idx}">▶ 试听</button>
        </div>`;
    })
    .join("");

  listEl.querySelectorAll("[data-vscene]").forEach((row) => {
    row.addEventListener("click", () => {
      stopAllAudioPreviews();
      state.activeSceneIdx = Number(row.dataset.vscene);
      state.activeBeatIdx = 0;
      state.activeLineIdx = 0;
      renderVoiceStagePanel();
      refreshVoicePreview();
    });
  });
  listEl.querySelectorAll("[data-vscene-play]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      state.activeSceneIdx = Number(btn.dataset.vscenePlay);
      state.activeBeatIdx = 0;
      state.activeLineIdx = 0;
      renderVoiceStagePanel();
      refreshVoicePreview();
      triggerSceneAudioPreview("voice");
    });
  });
}

function refreshVoicePreview() {
  if (!state.script || !state.activeSlug) return;
  const sc = state.script.scenes[state.activeSceneIdx];
  if (!sc) return;
  const beats = sc.beats || [];
  const lines = beats[0]?.lines || [];
  $("voice-active-scene-label").textContent = `${sc.id} · ${sc.title || `第 ${state.activeSceneIdx + 1} 页`}`;
  $("voice-preview-line-pills").innerHTML = lines
    .map(
      (ln, li) =>
        `<button type="button" class="cue-pill ${li === state.activeLineIdx ? "is-active" : ""}" data-vpline="${li}">${esc(ln.text || `第${li + 1}句`)}</button>`
    )
    .join("");
  $("voice-preview-line-pills").querySelectorAll("[data-vpline]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.activeLineIdx = Number(btn.dataset.vpline);
      refreshVoicePreview();
    });
  });

  const prevScene = state.activeSceneIdx > 0 ? state.script.scenes[state.activeSceneIdx - 1] : null;
  voicePreview.render({
    slug: state.activeSlug,
    meta: state.script.meta,
    scene: sc,
    prevScene,
    sceneIndex: state.activeSceneIdx,
    totalScenes: state.script.scenes.length,
    beatIndex: 0,
    lineIndex: state.activeLineIdx,
    burnSubtitles: state.voicePreviewBurnSubs,
    assetVersion: state.project?.asset_version || 0,
  });
}

async function triggerSceneAudioPreview(mode = "editor") {
  if (!state.activeSlug || !state.script) return;
  const ctrl = mode === "voice" ? voicePreview : preview;
  const btn = $(mode === "voice" ? "btn-voice-preview-audio" : "btn-preview-scene-audio");
  const fillEl = $(mode === "voice" ? "voice-audio-progress-fill" : "audio-progress-fill");
  const timeEl = $(mode === "voice" ? "voice-audio-time-label" : "audio-time-label");

  if (ctrl.isPlaying()) {
    stopAllAudioPreviews();
    return;
  }
  stopAllAudioPreviews();
  const sc = state.script.scenes[state.activeSceneIdx];
  if (!sc) return;
  btn.disabled = true;
  btn.textContent = "合成试听中...";
  try {
    const data = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/preview-scene-audio`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ scene: sc, meta: state.script.meta }),
    });
    const audioUrl = `${projectFileUrl(state.activeSlug, data.audio_rel_path)}?v=${Date.now()}`;
    btn.disabled = false;
    btn.textContent = "■ 停止试听";
    ctrl.playSyncedAudio({
      audioUrl,
      realTimeline: data.timeline,
      onProgress(curMs, totalMs) {
        const pct = Math.min(100, (curMs / Math.max(1, totalMs)) * 100);
        fillEl.style.width = `${pct.toFixed(1)}%`;
        timeEl.textContent = `${(curMs / 1000).toFixed(1)}s / ${(totalMs / 1000).toFixed(1)}s`;
      },
      onEnded() {
        btn.disabled = false;
        btn.textContent = "▶ 试听本页";
      },
    });
  } catch (err) {
    btn.disabled = false;
    btn.textContent = "▶ 试听本页";
    showToast(`单页试听失败：${err.message}`, "err");
  }
}

/* ============================================================
   Script Save, Stage Confirm & Inline Async Task Tracking
   ============================================================ */
async function saveCurrentScript(silent = false) {
  if (!state.activeSlug) return;
  const payload = state.yamlMode ? { yaml: $("yaml-textarea").value } : { script: state.script };
  const updated = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/script`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  state.project = updated;
  state.script = structuredClone(updated.script);
  $("yaml-textarea").value = updated.script_yaml || "";
  markDirty(false);
  if (!silent) showToast("分镜脚本已通过校验并保存。", "ok");
  const projList = await api("/api/projects");
  state.projects = projList.projects || [];
  renderProjectWorkspace();
}

async function confirmProjectStage(stageId, nextStage) {
  if (!state.activeSlug) return;
  try {
    if (state.dirty) await saveCurrentScript(true);
    const updated = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/stages/confirm`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ stage: stageId }),
    });
    state.project = updated;
    if (updated.script) state.script = structuredClone(updated.script);
    const projList = await api("/api/projects");
    state.projects = projList.projects || [];
    renderProjectWorkspace();
    switchStage(nextStage);
    showToast(stageId === "script" ? "分镜与讲稿已确认，已解锁「3. 配音与试听」！" : "配音方案已确认，已解锁「4. 录制与交付」！", "ok");
  } catch (err) {
    showToast(err.message, "err");
  }
}

function showInlineTaskProgress(scope, task) {
  const prefix = scope === "ingest" ? "ingest-task" : "script-task";
  const card = $(`${prefix}-progress`);
  if (!card) return;
  card.hidden = false;
  const pct = Math.max(0, Math.min(100, Number(task.progress_pct || 0)));
  const sm = TASK_STATUS_META[task.status] || { label: task.status, cls: "badge-accent" };
  $(`${prefix}-badge`).textContent = sm.label;
  $(`${prefix}-badge`).className = `badge ${sm.cls}`;
  $(`${prefix}-label`).textContent = task.step_label || task.title || "后台处理中...";
  $(`${prefix}-pct`).textContent = `${pct}%`;
  const bar = $(`${prefix}-bar`);
  bar.style.width = `${pct}%`;
  bar.className = `progress-fill ${task.status === "succeeded" ? "is-done" : task.status === "failed" ? "is-fail" : ""}`;
  const logs = task.logs || [];
  $(`${prefix}-log`).textContent = logs.length ? logs[logs.length - 1] : task.error || "";
}

function mergeIncrementalLogs(accLogs, payload) {
  if (Array.isArray(payload.logs)) return payload.logs.slice();
  if (Array.isArray(payload.new_logs) && payload.new_logs.length) {
    return accLogs.concat(payload.new_logs);
  }
  return accLogs;
}

function attachInlineTaskStream(task, scope, { onSucceeded, onFinished } = {}, initialLogs = null) {
  if (state.inlineTaskES) {
    state.inlineTaskES.close();
    state.inlineTaskES = null;
  }
  state.inlineTaskScope = scope;
  let accLogs = Array.isArray(initialLogs)
    ? initialLogs.slice()
    : Array.isArray(task.logs)
    ? task.logs.slice()
    : [];
  let logCursor = accLogs.length;
  showInlineTaskProgress(scope, { ...task, logs: accLogs });

  const qs = logCursor > 0 ? `?since_log=${logCursor}` : "";
  const es = new EventSource(`/api/tasks/${encodeURIComponent(task.id)}/events${qs}`);
  state.inlineTaskES = es;

  es.onmessage = async (event) => {
    const cur = JSON.parse(event.data);
    accLogs = mergeIncrementalLogs(accLogs, cur);
    logCursor = Number(cur.log_cursor ?? accLogs.length);
    const merged = { ...cur, logs: accLogs };
    showInlineTaskProgress(scope, merged);
    if (cur.status === "succeeded" || cur.status === "failed" || cur.status === "cancelled") {
      es.close();
      state.inlineTaskES = null;
      if (cur.status === "succeeded") {
        await onSucceeded?.(merged);
      } else if (cur.status === "cancelled") {
        showToast("后台作业已取消。", "warn");
      } else {
        showToast(`作业执行失败：${cur.error || "未知错误"}`, "err");
      }
      onFinished?.(merged);
      loadDashboard().catch(() => {});
    }
  };
  es.onerror = async () => {
    es.close();
    state.inlineTaskES = null;
    try {
      const latest = await api(`/api/tasks/${encodeURIComponent(task.id)}`);
      const nextLogs = Array.isArray(latest.logs) ? latest.logs : accLogs;
      showInlineTaskProgress(scope, { ...latest, logs: nextLogs });
      if (latest.status === "running" || latest.status === "queued") {
        setTimeout(() => attachInlineTaskStream(latest, scope, { onSucceeded, onFinished }, nextLogs), 1200);
      } else {
        if (latest.status === "succeeded") await onSucceeded?.(latest);
        onFinished?.(latest);
      }
    } catch {
      onFinished?.();
    }
  };
}

async function runPolish(sceneId = "") {
  if (!state.activeSlug) return;
  if (state.dirty) await saveCurrentScript(true);
  ctrls.polishSplit.setBusy(true, sceneId ? "润色本页中..." : "润色全片中...");
  try {
    const res = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/polish`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ scene_id: sceneId, style: state.polishStyle, async: true }),
    });
    if (res.id && res.status) {
      attachInlineTaskStream(res, "script", {
        async onSucceeded() {
          state.project = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}`);
          state.script = structuredClone(state.project.script);
          markDirty(false);
          renderProjectWorkspace();
          showToast(sceneId ? `分镜 ${sceneId} 口语润色完成。` : "全片口语讲稿润色完成。", "ok");
        },
        onFinished() {
          ctrls.polishSplit.setBusy(false);
        },
      });
    } else {
      state.project = res;
      state.script = structuredClone(res.script);
      markDirty(false);
      renderProjectWorkspace();
      ctrls.polishSplit.setBusy(false);
      showToast("口语讲稿润色完成。", "ok");
    }
  } catch (err) {
    ctrls.polishSplit.setBusy(false);
    showToast(err.message, "err");
  }
}

async function runPptNarration({ sceneId = "", notesPolicy = "preserve_notes" } = {}) {
  if (!state.activeSlug) return;
  if (state.dirty) await saveCurrentScript(true);
  const busyText =
    notesPolicy === "highlight_only"
      ? "正在标重点(锁稿)..."
      : sceneId
      ? "生成本页讲稿..."
      : "生成课程讲稿...";
  ctrls.polishSplit.setBusy(true, busyText);
  const hlBtn = $("btn-highlight-only");
  if (hlBtn && notesPolicy === "highlight_only") hlBtn.disabled = true;

  try {
    const res = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/narrate-ppt`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        scene_id: sceneId,
        style: state.polishStyle,
        notes_policy: notesPolicy,
        auto_spotlight: true,
        async: true,
      }),
    });
    if (res.id && res.status) {
      attachInlineTaskStream(res, "script", {
        async onSucceeded(doneTask) {
          state.project = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}`);
          state.script = structuredClone(state.project.script);
          markDirty(false);
          renderProjectWorkspace();
          const summary = doneTask.outputs?.narration_summary || {};
          if (notesPolicy === "highlight_only") {
            showToast(
              `锁稿重点标注完成：100% 保持原台词未改字，共标出 ${summary.spotlights_added ?? 0} 处精准聚光区！`,
              "ok"
            );
          } else {
            showToast(
              `课程讲稿处理完成（新增 ${summary.generated_scenes ?? 0} 页，保留 ${summary.preserved_notes_scenes ?? 0} 页原备注，聚光 ${summary.spotlights_added ?? 0} 处）。`,
              "ok"
            );
          }
        },
        onFinished() {
          ctrls.polishSplit.setBusy(false);
          if (hlBtn) hlBtn.disabled = state.status?.polish?.backend === "none";
        },
      });
    } else {
      state.project = res;
      state.script = structuredClone(res.script);
      markDirty(false);
      renderProjectWorkspace();
      ctrls.polishSplit.setBusy(false);
      if (hlBtn) hlBtn.disabled = state.status?.polish?.backend === "none";
      showToast(notesPolicy === "highlight_only" ? "锁稿自动标重点完成！" : "PPT 课程讲稿处理完成。", "ok");
    }
  } catch (err) {
    ctrls.polishSplit.setBusy(false);
    if (hlBtn) hlBtn.disabled = state.status?.polish?.backend === "none";
    showToast(err.message, "err");
  }
}

async function undoPolish() {
  if (!state.activeSlug) return;
  try {
    const detail = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/polish/undo`, { method: "POST" });
    state.project = detail;
    state.script = structuredClone(detail.script);
    markDirty(false);
    renderProjectWorkspace();
    showToast("已撤销上次 AI 修改，恢复原讲稿。", "ok");
  } catch (err) {
    showToast(err.message, "err");
  }
}

/* ============================================================
   Stage 4: Build & Delivery
   ============================================================ */
function resetStepper() {
  document.querySelectorAll("#job-stepper .step-item").forEach((el) => {
    el.classList.remove("is-active", "is-done", "is-fail");
  });
}

function renderBuildJobState(job) {
  state.currentBuildJobId = job.id || state.currentBuildJobId;
  const badge = $("job-status-badge");
  const statusMap = {
    queued: ["排队中", "badge-accent"],
    running: [job.cancel_requested ? "正在取消..." : `执行中 · ${job.step_label || ""}`, job.cancel_requested ? "badge-warn" : "badge-accent"],
    succeeded: ["录制完成并通过质检", "badge-ok"],
    failed: ["执行失败", "badge-err"],
    cancelled: ["已取消", "badge-warn"],
  };
  const [label, cls] = statusMap[job.status] || [job.status, ""];
  badge.textContent = label;
  badge.className = `badge ${cls}`;

  const pct = job.status === "succeeded" ? 100 : Math.max(0, Math.min(100, Number(job.progress_pct ?? (job.step ? job.step * 22 : 0))));
  $("build-progress-pct").textContent = `${pct}%`;
  const fill = $("build-progress-fill");
  fill.style.width = `${pct}%`;
  fill.className = `progress-fill ${job.status === "succeeded" ? "is-done" : job.status === "failed" ? "is-fail" : job.status === "cancelled" ? "is-warn" : ""}`;

  resetStepper();
  document.querySelectorAll("#job-stepper .step-item").forEach((el) => {
    const stepNum = Number(el.dataset.step);
    if (job.status === "succeeded" || stepNum < job.step) el.classList.add("is-done");
    else if (stepNum === job.step) el.classList.add(job.status === "failed" || job.status === "cancelled" ? "is-fail" : "is-active");
  });

  const logBox = $("build-log-box");
  logBox.textContent = (job.logs || []).join("\n") || "等待日志输出...";
  logBox.scrollTop = logBox.scrollHeight;
  const isBusy = job.status === "running" || job.status === "queued";
  $("btn-start-build").disabled = isBusy;
  const cancelBtn = $("btn-cancel-build");
  cancelBtn.hidden = !isBusy;
  cancelBtn.disabled = Boolean(job.cancel_requested);
  cancelBtn.textContent = job.cancel_requested ? "正在取消..." : "取消录制";
}

function attachBuildStream(jobId, initialLogs = []) {
  if (state.buildES) state.buildES.close();
  state.currentBuildJobId = jobId;
  let accLogs = Array.isArray(initialLogs) ? initialLogs.slice() : [];
  let logCursor = accLogs.length;
  const qs = logCursor > 0 ? `?since_log=${logCursor}` : "";
  const es = new EventSource(`/api/jobs/${encodeURIComponent(jobId)}/events${qs}`);
  state.buildES = es;
  es.onmessage = async (event) => {
    const job = JSON.parse(event.data);
    accLogs = mergeIncrementalLogs(accLogs, job);
    logCursor = Number(job.log_cursor ?? accLogs.length);
    renderBuildJobState({ ...job, logs: accLogs });
    if (job.status === "succeeded" || job.status === "failed" || job.status === "cancelled") {
      es.close();
      state.buildES = null;
      if (state.activeSlug) {
        state.project = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}`);
        renderStageGateBar();
        renderDeliverySection();
        const projList = await api("/api/projects");
        state.projects = projList.projects || [];
        renderProjectQuickSelect();
      }
      loadDashboard().catch(() => {});
      if (job.status === "succeeded") showToast("视频录制完成并通过全部 5 项 QA 质检！", "ok");
      else if (job.status === "cancelled") showToast("已取消当前录制任务。", "warn");
      else showToast(`录制失败：${job.error}`, "err");
    }
  };
  es.onerror = async () => {
    es.close();
    state.buildES = null;
    try {
      const latest = await api(`/api/jobs/${encodeURIComponent(jobId)}`);
      const nextLogs = Array.isArray(latest.logs) ? latest.logs : accLogs;
      renderBuildJobState({ ...latest, logs: nextLogs });
      if (latest.status === "running" || latest.status === "queued") {
        setTimeout(() => attachBuildStream(jobId, nextLogs), 1500);
      }
    } catch {
      $("job-status-badge").textContent = "连接已断开";
      $("job-status-badge").className = "badge badge-warn";
      $("btn-start-build").disabled = false;
      $("btn-cancel-build").hidden = true;
    }
  };
}

function syncPlaybackSource() {
  const p = state.project;
  const outputs = p?.outputs || {};
  const player = $("output-video-player");
  const target = state.playbackVariant === "clean" && outputs.clean_mp4 ? outputs.clean_mp4 : outputs.burned_mp4;
  if (target) {
    player.src = `${projectFileUrl(p.slug, target)}?v=${Date.now()}`;
  }
}

function renderDeliverySection() {
  const p = state.project;
  const outputs = p?.outputs || {};
  const hasVideo = Boolean(outputs.burned_mp4);
  if ($("cards-export-card")) {
    $("cards-export-card").hidden = !Boolean(state.script || p?.has_script);
  }
  if (p?.slug) renderCardsPackPreview(p.slug, p?.cards_pack);
  $("delivery-section").hidden = !hasVideo && !p?.qa_report;
  if (!hasVideo && !p?.qa_report) return;

  const hasClean = Boolean(outputs.clean_mp4);
  ctrls.playbackVariant.setOptionDisabled("clean", !hasClean, "本次录制已跳过纯净版");
  if (!hasClean && state.playbackVariant === "clean") {
    state.playbackVariant = "burned";
  }
  ctrls.playbackVariant.setValue(state.playbackVariant);
  syncPlaybackSource();

  const links = [];
  if (outputs.burned_mp4) links.push(`<a class="btn btn-primary btn-sm" href="${projectFileUrl(p.slug, outputs.burned_mp4, true)}">下载带字幕 MP4</a>`);
  if (outputs.clean_mp4) links.push(`<a class="btn btn-secondary btn-sm" href="${projectFileUrl(p.slug, outputs.clean_mp4, true)}">下载纯净版 MP4</a>`);
  if (outputs.srt) links.push(`<a class="btn btn-ghost btn-sm" href="${projectFileUrl(p.slug, outputs.srt, true)}">下载 SRT 字幕</a>`);
  $("download-links").innerHTML = links.join("");

  const qa = p.qa_report;
  if (qa) {
    $("qa-overall-badge").textContent = qa.passed ? "全部通过 ✓" : "存在异常 ✗";
    $("qa-overall-badge").className = `badge ${qa.passed ? "badge-ok" : "badge-err"}`;
    const checkTitles = {
      duration_sync: "音画时长同步",
      subtitles_integrity: "SRT 字幕一致性",
      visual_frames: "分镜画面非黑屏",
      full_decode: "成片完整解码校验",
      audio_non_silent: "音频有效非静音",
      layout_integrity: "画面防溢字与防遮挡",
      content_coverage: "要点完整覆盖",
      voice_consistency: "全片音色一致性",
      source_and_lock_integrity: "素材指纹与原稿保护",
      fact_grounding: "引用证据与数值核对",
      visual_pace: "视觉节奏检测",
    };
    $("qa-checks-grid").innerHTML = Object.entries(qa.checks || {})
      .map(([k, v]) => {
        let detail = "";
        if (k === "duration_sync") detail = `音画差 ${v.av_delta_ms ?? "-"}ms · 时间轴差 ${v.timeline_delta_ms ?? "-"}ms`;
        else if (k === "subtitles_integrity") detail = `共 ${v.cue_count ?? 0} 条字幕${v.errors?.length ? ` · ${v.errors[0]}` : ""}`;
        else if (k === "visual_frames") detail = v.passed ? "抽帧全部正常" : (v.blank_scenes?.join(", ") || v.errors?.[0] || "异常");
        else if (k === "full_decode") detail = v.passed ? "音视频流零错误完整解码" : (v.errors?.[0] || "解码异常");
        else if (k === "audio_non_silent") detail = `峰值电平 ${v.peak ?? 0}`;
        else if (k === "layout_integrity") detail = v.passed ? `已检测 ${v.audited_scenes ?? 0} 页，无溢出或遮挡` : (v.issues?.[0] || "存在溢字或遮挡");
        else if (k === "content_coverage") detail = v.passed ? "全部要点已完整呈现" : (v.errors?.[0] || "存在未展示要点");
        else if (k === "voice_consistency") detail = v.passed ? "无降级回退，音色一致" : (v.errors?.[0] || "检测到中途音色回退");
        else if (k === "fact_grounding") detail = v.passed ? (v.ungrounded_claims?.length ? `有 ${v.ungrounded_claims.length} 处数值待人工核对` : "证据与数值核对通过") : (v.errors?.[0] || "引用来源缺失");
        else if (k === "visual_pace") detail = v.weak_segments?.length ? `检测到 ${v.weak_segments.length} 段长静止画面（最长 ${v.max_static_sec ?? 0}s）` : `画面节奏流畅（最长静止 ${v.max_static_sec ?? 0}s）`;
        else if (k === "source_and_lock_integrity") {
          if (v.passed) {
            const parts = [];
            if (v.skill_id) parts.push(`Skill ${v.skill_id}@${v.skill_version || "1.0.0"}`);
            if (v.sources_verified) parts.push(`源文件指纹 ${v.sources_verified}/${v.sources_total}`);
            if (v.slide_order_verified) parts.push("PPT页序一致");
            if (v.narration_lock_verified) parts.push("锁稿逐字一致");
            detail = parts.join(" · ") || "校验通过";
          } else {
            detail = v.errors?.[0] || "原稿或源文件完整性校验未通过";
          }
        }
        return `
          <div class="qa-card ${v.passed ? "is-pass" : "is-fail"}">
            <div style="display:flex;justify-content:space-between;font-weight:700;margin-bottom:4px;">
              <span>${checkTitles[k] || k}</span>
              <span>${v.passed ? "✓" : "✗"}</span>
            </div>
            <div class="mono muted">${esc(detail)}</div>
          </div>`;
      })
      .join("");
  }

  if (outputs.contact_sheet) {
    $("contact-sheet-wrap").hidden = false;
    $("contact-sheet-img").src = `${projectFileUrl(p.slug, outputs.contact_sheet)}?v=${Date.now()}`;
  } else {
    $("contact-sheet-wrap").hidden = true;
  }

  renderCardsPackPreview(p.slug, p.cards_pack);
}

function renderCardsPackPreview(slug, pack) {
  const box = $("cards-export-preview");
  if (!box) return;
  if (!pack || !pack.zip_path) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  const thumbs = (pack.cards || [])
    .slice(0, 12)
    .map(
      (rel) => `<a href="${projectFileUrl(slug, rel)}" target="_blank" rel="noopener"><img src="${projectFileUrl(slug, rel)}?v=${Date.now()}" alt="图文卡 ${esc(rel)}" loading="lazy" /></a>`
    )
    .join("");
  box.innerHTML = `
    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
      <span class="muted" style="font-size:12px;">已导出 ${pack.count || (pack.cards || []).length} 张图文卡${pack.aspect ? `（${esc(pack.aspect)}）` : ""}</span>
      <a class="btn btn-primary btn-sm" href="${projectFileUrl(slug, pack.zip_path, true)}">↓ 下载图文卡包 (.zip)</a>
    </div>
    ${thumbs ? `<div class="cards-thumb-grid">${thumbs}</div>` : ""}
  `;
  box.hidden = false;
}

const rehearseState = {
  items: [],
  idx: 0,
  paused: false,
  timer: null,
};

const REHEARSE_FILLERS = ["接下来我们看", "下面我们来看", "这一页讲的是", "如图所示", "我们可以看到", "简单来说就是"];

function stopRehearseTimer() {
  if (rehearseState.timer) {
    clearTimeout(rehearseState.timer);
    rehearseState.timer = null;
  }
}

function renderRehearseStep() {
  const items = rehearseState.items;
  if (!items.length) return;
  rehearseState.idx = Math.max(0, Math.min(items.length - 1, rehearseState.idx));
  const cur = items[rehearseState.idx];
  $("rehearse-counter").textContent = `${rehearseState.idx + 1} / ${items.length}`;
  $("rehearse-progress-fill").style.width = `${Math.round(((rehearseState.idx + 1) / items.length) * 100)}%`;
  $("rehearse-scene-meta").textContent = `${cur.sceneId} · ${cur.template} · 预计 ${cur.durSec.toFixed(1)}s`;
  $("rehearse-headline").textContent = cur.title || cur.sceneId;
  $("rehearse-line").textContent = cur.text;
  const warnBox = $("rehearse-warnings");
  if (cur.warnings.length) {
    warnBox.innerHTML = cur.warnings.map((w) => `<span class="badge badge-warn">${esc(w)}</span>`).join("");
    warnBox.hidden = false;
  } else {
    warnBox.hidden = true;
    warnBox.innerHTML = "";
  }
  $("btn-rehearse-toggle").textContent = rehearseState.paused ? "继续" : "暂停";
}

function scheduleRehearseAdvance() {
  stopRehearseTimer();
  if (rehearseState.paused || !$("rehearse-dialog")?.open) return;
  const cur = rehearseState.items[rehearseState.idx];
  if (!cur) return;
  rehearseState.timer = setTimeout(() => {
    if (rehearseState.idx + 1 < rehearseState.items.length) {
      rehearseState.idx += 1;
      renderRehearseStep();
      scheduleRehearseAdvance();
    } else {
      rehearseState.paused = true;
      renderRehearseStep();
    }
  }, Math.max(1200, Math.round(cur.durSec * 1000)));
}

function openMuteRehearsal() {
  const scenes = state.script?.scenes || [];
  const items = [];
  for (const sc of scenes) {
    const title = String(sc.title || "").trim();
    for (const b of sc.beats || []) {
      for (const ln of b.lines || []) {
        const text = String(ln.text || "").trim();
        if (!text) continue;
        const warnings = [];
        if (REHEARSE_FILLERS.some((f) => text.includes(f))) warnings.push("含口水预告/过渡词，可更直接");
        if (title && text === title) warnings.push("机械复读屏幕标题");
        if (text.length > 28) warnings.push(`偏长 (${text.length}字)`);
        items.push({
          sceneId: sc.id,
          template: sc.template,
          title,
          text,
          durSec: Math.max(1.4, text.length / 3.8),
          warnings,
        });
      }
    }
  }
  if (!items.length) {
    showToast("当前脚本暂无可彩排的口播台词。", "warn");
    return;
  }
  rehearseState.items = items;
  rehearseState.idx = 0;
  rehearseState.paused = false;
  renderRehearseStep();
  $("rehearse-dialog").showModal();
  scheduleRehearseAdvance();
}

/* ============================================================
   VIEW 3: Task Queue (Project-Grouped + On-Demand Drill-Down Drawer)
   ============================================================ */
async function loadTasks() {
  const qs = new URLSearchParams();
  if (state.taskStatusFilter) qs.set("status", state.taskStatusFilter);
  if (state.taskKindFilter) qs.set("kind", state.taskKindFilter);
  if (state.taskProjectFilter) qs.set("slug", state.taskProjectFilter);
  if (state.taskProjectSearch.trim()) qs.set("q", state.taskProjectSearch.trim());
  qs.set("limit", "150");
  const data = await api(`/api/tasks?${qs.toString()}`);
  state.tasks = data.tasks || [];
  state.taskGroups = data.groups || [];
  state.taskProjectsList = data.projects || [];
  state.taskStats = data.stats || {};
  updateSidebarBadges({ runningTasks: state.taskStats.active || 0 });
  populateTaskProjectSelect();
  renderTaskProjectGroups();

  // Keep drill-down drawer closed unless explicitly opened by user clicking "详情"
  if (!state.taskDrawerOpen) {
    closeTaskDetailDrawer();
  }
}

function populateTaskProjectSelect() {
  const sel = $("task-project-filter");
  if (!sel) return;
  const slugs = new Set([...state.taskProjectsList, ...state.taskGroups.map((g) => g.slug).filter((s) => s && s !== "_system")]);
  const prev = state.taskProjectFilter || "";
  sel.innerHTML =
    `<option value="">全部项目</option>` +
    [...slugs]
      .sort()
      .map((slug) => `<option value="${esc(slug)}">${esc(slug)}</option>`)
      .join("");
  sel.value = slugs.has(prev) ? prev : "";
}

function renderTaskProjectGroups() {
  const container = $("tasks-project-groups");
  if (!container) return;
  $("tasks-total-badge").textContent = `${state.taskGroups.length} 个项目 · ${state.tasks.length} 条作业`;

  if (!state.taskGroups.length) {
    container.innerHTML = `<div class="dash-empty" style="padding:36px 20px;">暂无匹配的项目后台作业记录</div>`;
    return;
  }

  container.innerHTML = state.taskGroups
    .map((grp) => {
      const osm = TASK_STATUS_META[grp.overall_status] || { label: grp.overall_status || "-", cls: "" };
      const ptMeta = PROJECT_TYPE_META[grp.project_type] || null;
      const rowsHtml = (grp.tasks || [])
        .map((t) => {
          const km = TASK_KIND_META[t.kind] || { label: t.kind, cls: "" };
          const sm = TASK_STATUS_META[t.status] || { label: t.status, cls: "" };
          const pct = Math.max(0, Math.min(100, Number(t.progress_pct || 0)));
          const fillCls = t.status === "succeeded" ? "is-done" : t.status === "failed" ? "is-fail" : t.status === "cancelled" ? "is-warn" : "";
          const isBusy = t.status === "running" || t.status === "queued";
          const logCount = Number(t.log_count ?? (t.logs ? t.logs.length : 0));
          return `
            <tr class="${state.taskDrawerOpen && t.id === state.selectedTaskId ? "is-selected" : ""}" data-task-row="${esc(t.id)}">
              <td><span class="badge ${km.cls}">${esc(km.label)}</span></td>
              <td class="cell-truncate" title="${esc(t.step_label || t.title)}">
                ${esc(t.step_label || t.title || "-")}
                ${logCount > 0 ? `<span class="badge mono muted" style="margin-left:6px;font-size:10.5px;">${logCount} 日志</span>` : ""}
              </td>
              <td style="width:165px;">
                <div style="display:flex;align-items:center;gap:8px;">
                  <div class="progress-track" style="flex:1;height:6px;"><div class="progress-fill ${fillCls}" style="width:${pct}%"></div></div>
                  <span class="mono" style="font-size:11.5px;min-width:34px;text-align:right;">${pct}%</span>
                </div>
              </td>
              <td><span class="badge ${sm.cls}">${esc(sm.label)}</span></td>
              <td class="mono" style="font-size:12px;">${formatDuration(t.created_at, t.finished_at)}</td>
              <td class="mono muted" style="font-size:11.5px;">${formatTs(t.created_at)}</td>
              <td style="width:132px;">
                <div class="btn-group">
                  ${isBusy ? `<button type="button" class="btn btn-danger btn-sm" data-task-cancel="${esc(t.id)}">取消</button>` : ""}
                  <button type="button" class="btn btn-secondary btn-sm" data-task-view="${esc(t.id)}">详情</button>
                </div>
              </td>
            </tr>`;
        })
        .join("");

      return `
        <article class="task-project-card" data-task-project-group="${esc(grp.slug)}">
          <div class="task-project-head">
            <div class="task-project-head-left">
              <span class="task-project-title">${esc(grp.project_title || grp.slug)}</span>
              <span class="mono muted" style="font-size:12px;">${esc(grp.slug)}</span>
              ${ptMeta ? `<span class="badge ${ptMeta.cls}">${esc(ptMeta.label)}</span>` : ""}
              ${grp.skill_id ? `<span class="badge">Skill: ${esc(grp.skill_id)}</span>` : ""}
              <span class="badge ${osm.cls}">${esc(osm.label)}</span>
            </div>
            <div class="task-project-head-right">
              <span class="muted" style="font-size:12px;">
                共 ${grp.counts.total} 项（成功 ${grp.counts.succeeded}${grp.counts.failed ? ` · 失败 ${grp.counts.failed}` : ""}${grp.counts.active ? ` · 运行中 ${grp.counts.active}` : ""}${grp.counts.total > (grp.tasks || []).length ? ` · 显示最近 ${(grp.tasks || []).length} 条` : ""}）
              </span>
              ${grp.project_exists ? `<button type="button" class="btn btn-ghost btn-sm" data-group-open-project="${esc(grp.slug)}">打开项目 →</button>` : ""}
            </div>
          </div>
          <div class="data-table-wrap">
            <table class="data-table" aria-label="项目 ${esc(grp.slug)} 的具体作业列表">
              <thead>
                <tr>
                  <th style="width:118px;">作业类型</th>
                  <th>当前阶段 / 摘要</th>
                  <th style="width:165px;">执行进度</th>
                  <th style="width:88px;">状态</th>
                  <th style="width:84px;">耗时</th>
                  <th style="width:130px;">发起时间</th>
                  <th style="width:132px;">操作</th>
                </tr>
              </thead>
              <tbody>${rowsHtml}</tbody>
            </table>
          </div>
        </article>`;
    })
    .join("");

  container.querySelectorAll("[data-task-view]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      openTaskDetailDrawer(btn.dataset.taskView);
    });
  });
  container.querySelectorAll("[data-task-cancel]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      cancelTaskById(btn.dataset.taskCancel);
    });
  });
  container.querySelectorAll("[data-group-open-project]").forEach((btn) => {
    btn.addEventListener("click", () => openProjectWorkspace(btn.dataset.groupOpenProject));
  });
}

function closeTaskDetailDrawer() {
  if (state.taskDetailES) {
    state.taskDetailES.close();
    state.taskDetailES = null;
  }
  state.taskDrawerOpen = false;
  state.selectedTaskId = "";
  const drawer = $("task-detail-drawer");
  const backdrop = $("task-detail-backdrop");
  if (drawer) drawer.hidden = true;
  if (backdrop) backdrop.hidden = true;
  document.querySelectorAll("#tasks-project-groups tr[data-task-row]").forEach((tr) => tr.classList.remove("is-selected"));
}

function levelBadgeClass(lv) {
  if (lv === "ERROR") return "badge-err";
  if (lv === "WARN") return "badge-warn";
  return "badge-accent";
}

function renderTaskDetailDrawer(task) {
  const drawer = $("task-detail-drawer");
  const backdrop = $("task-detail-backdrop");
  if (drawer) drawer.hidden = false;
  if (backdrop) backdrop.hidden = false;

  const km = TASK_KIND_META[task.kind] || { label: task.kind, cls: "" };
  const sm = TASK_STATUS_META[task.status] || { label: task.status, cls: "" };
  const pct = Math.max(0, Math.min(100, Number(task.progress_pct || 0)));
  const fillCls = task.status === "succeeded" ? "is-done" : task.status === "failed" ? "is-fail" : task.status === "cancelled" ? "is-warn" : "";

  $("task-detail-kind").textContent = km.label;
  $("task-detail-kind").className = `badge ${km.cls}`;
  $("task-detail-status").textContent = sm.label;
  $("task-detail-status").className = `badge ${sm.cls}`;
  $("task-detail-title").textContent = task.title || `${km.label} · ${task.slug}`;
  $("task-detail-id").textContent = task.id;
  $("task-detail-step-label").textContent = task.step_label || "-";
  $("task-detail-pct").textContent = `${pct}%`;
  const bar = $("task-detail-bar");
  bar.style.width = `${pct}%`;
  bar.className = `progress-fill ${fillCls}`;

  $("task-detail-kv").innerHTML = `
    <dt>所属项目</dt><dd class="mono">${esc(task.slug || "-")}</dd>
    <dt>步骤进度</dt><dd class="mono">${task.step || 0} / ${task.total_steps || 1}</dd>
    <dt>创建时间</dt><dd class="mono">${formatTs(task.created_at)}</dd>
    <dt>结束时间</dt><dd class="mono">${task.finished_at ? formatTs(task.finished_at) : "进行中"}</dd>
    <dt>执行耗时</dt><dd class="mono">${formatDuration(task.created_at, task.finished_at)}</dd>
  `;

  const errEl = $("task-detail-error");
  if (task.error) {
    errEl.textContent = task.error;
    errEl.hidden = false;
  } else {
    errEl.hidden = true;
  }

  const logEl = $("task-detail-logs");
  logEl.textContent = (task.logs || []).join("\n") || "暂无执行日志...";
  logEl.scrollTop = logEl.scrollHeight;

  const opsBox = $("task-detail-ops-logs");
  const opsEntries = (task.ops_logs && task.ops_logs.length ? task.ops_logs : task.project_ops_logs) || [];
  if (!opsEntries.length) {
    opsBox.innerHTML = `<div class="muted" style="font-size:12px;">暂无关联系统审计日志</div>`;
  } else {
    opsBox.innerHTML = opsEntries
      .slice(0, 30)
      .map(
        (entry) => `
        <div class="ops-drill-item">
          <div class="ops-drill-head">
            <span class="badge ${levelBadgeClass(entry.level)}">${esc(entry.level)}</span>
            <span class="badge mono">${esc(entry.module)}</span>
            <span class="mono muted">${formatTs(entry.ts)}</span>
            ${entry.duration_ms != null ? `<span class="mono muted">${entry.duration_ms}ms</span>` : ""}
          </div>
          <div>${esc(entry.message || "")}</div>
          ${
            entry.detail
              ? `<details style="margin-top:4px;"><summary class="muted" style="cursor:pointer;">展开脱敏载荷</summary><pre class="ops-drill-detail">${esc(
                  JSON.stringify(entry.detail, null, 2)
                )}</pre></details>`
              : ""
          }
        </div>`
      )
      .join("");
  }

  const isBusy = task.status === "running" || task.status === "queued";
  $("btn-task-cancel-detail").hidden = !isBusy;
  $("btn-task-cancel-detail").disabled = Boolean(task.cancel_requested);
  $("btn-task-open-project").hidden = !task.slug;
}

async function openTaskDetailDrawer(taskId) {
  state.selectedTaskId = taskId;
  state.taskDrawerOpen = true;
  document.querySelectorAll("#tasks-project-groups tr[data-task-row]").forEach((tr) => {
    tr.classList.toggle("is-selected", tr.dataset.taskRow === taskId);
  });

  try {
    const task = await api(`/api/tasks/${encodeURIComponent(taskId)}`);
    renderTaskDetailDrawer(task);

    if (state.taskDetailES) {
      state.taskDetailES.close();
      state.taskDetailES = null;
    }
    if (task.status === "running" || task.status === "queued") {
      let accLogs = Array.isArray(task.logs) ? task.logs.slice() : [];
      const es = new EventSource(`/api/tasks/${encodeURIComponent(task.id)}/events?since_log=${accLogs.length}`);
      state.taskDetailES = es;
      es.onmessage = (event) => {
        const updated = JSON.parse(event.data);
        accLogs = mergeIncrementalLogs(accLogs, updated);
        const slimUpdate = { ...updated, logs: [] };
        const idx = state.tasks.findIndex((t) => t.id === updated.id);
        if (idx >= 0) state.tasks[idx] = { ...state.tasks[idx], ...slimUpdate };
        if (state.taskDrawerOpen && state.selectedTaskId === updated.id) {
          renderTaskDetailDrawer({ ...task, ...updated, logs: accLogs });
        }
        if (updated.status === "succeeded" || updated.status === "failed" || updated.status === "cancelled") {
          es.close();
          state.taskDetailES = null;
          loadTasks().catch(() => {});
          loadDashboard().catch(() => {});
        }
      };
      es.onerror = () => {
        es.close();
        state.taskDetailES = null;
      };
    }
  } catch (err) {
    closeTaskDetailDrawer();
    showToast(err.message, "err");
  }
}

async function cancelTaskById(taskId) {
  try {
    await api(`/api/tasks/${encodeURIComponent(taskId)}/cancel`, { method: "POST" });
    showToast("已发送作业取消请求。", "warn");
    await loadTasks();
  } catch (err) {
    showToast(err.message, "err");
  }
}

/* ============================================================
   VIEW 4: Voice Library (Filter Pills + 3-Col Clean Cards + Sample Play)
   ============================================================ */
function buildVoiceCatalogCards() {
  const cards = [];
  const curVolcSpeaker = state.settings?.VOLC_DEFAULT_SPEAKER?.value || "zh_male_m191_uranus_bigtts";
  const curQwenVoice = state.settings?.QWEN_TTS_VOICE?.value || "Ethan";
  const curEdgeVoice = state.settings?.EDGE_DEFAULT_VOICE?.value || "zh-CN-YunxiNeural";

  // 1. Personal Cloned Voices
  for (const c of state.voices.cloned || []) {
    const key = `cloned:${c.alias}`;
    cards.push({
      key,
      category: "cloned",
      name: c.alias === "my-voice" ? "我的复刻声音" : c.alias,
      vendor: "我的声音",
      vendorCls: "badge-ok",
      style: c.confirmed_for_production
        ? `豆包 ICL 2.0 个人专属音色 (${c.speaker_id})`
        : `待试听激活 (${c.speaker_id})`,
      profile: c.alias,
      voice: c.speaker_id,
      resource_id: c.resource_id || "seed-icl-2.0",
      isDefault: state.defaultVoiceCardKey === key || (!state.defaultVoiceCardKey && c.confirmed_for_production && c.alias === "my-voice"),
      needsConfirm: Boolean(c.is_postpaid_custom && !c.confirmed_for_production),
      hasDemo: Boolean(c.has_demo),
      alias: c.alias,
    });
  }

  const volcReady = Boolean(state.settings?.VOLC_API_KEY?.configured);
  const qwenReady = Boolean(state.qwenKeyDetected);

  // 2. ByteDance Doubao Presets
  for (const v of VOLC_CURATED_PRESETS) {
    const key = `volc:${v.voice}`;
    cards.push({
      key,
      category: "volc",
      name: v.name,
      vendor: `字节豆包 · ${v.resource === "seed-tts-3.0" ? "3.0" : "2.0"}`,
      vendorCls: "badge-accent",
      style: v.desc,
      profile: "pro",
      voice: v.voice,
      resource_id: v.resource,
      isDefault: state.defaultVoiceCardKey ? state.defaultVoiceCardKey === key : volcReady && v.voice === curVolcSpeaker,
    });
  }

  // 3. Alibaba Qwen Presets
  for (const v of state.qwenPresets || []) {
    const key = `qwen:${v.voice}`;
    cards.push({
      key,
      category: "qwen",
      name: v.name || v.voice,
      vendor: "阿里千问",
      vendorCls: "badge-warn",
      style: v.style || `${v.model} 教学与播讲音色`,
      profile: "qwen",
      voice: v.voice,
      resource_id: v.model || "qwen3-tts-flash",
      isDefault: state.defaultVoiceCardKey ? state.defaultVoiceCardKey === key : qwenReady && !volcReady && v.voice === curQwenVoice,
    });
  }

  // 4. Free Local / Cloud Voices
  for (const b of (state.voices.builtins || []).filter((x) => !x.requires_key)) {
    const key = `free:${b.profile}`;
    const descMap = {
      draft: "macOS 本机零延迟离线语音，断网可用",
      free: `微软 Edge 免费云端神经语音 (${b.voice || curEdgeVoice})`,
      "local-hd": "Kokoro-82M 本地离线免费神经网络语音",
    };
    const nameMap = {
      draft: "macOS 离线语音 (Tingting)",
      free: "Edge 云端免费语音",
      "local-hd": "Kokoro-82M 本地神经语音",
    };
    cards.push({
      key,
      category: "free",
      name: nameMap[b.profile] || b.label,
      vendor: "免费语音",
      vendorCls: "badge-ok",
      style: descMap[b.profile] || b.voice,
      profile: b.profile,
      voice: b.voice || "",
      resource_id: "",
      isDefault: state.defaultVoiceCardKey === key || (b.profile === "draft" && !state.defaultVoiceCardKey && !state.settings?.VOLC_API_KEY?.configured && !state.qwenKeyDetected),
    });
  }

  return cards;
}

async function playVoiceSampleCard(card, btnEl) {
  if (state.samplePlayingKey === card.key) {
    stopSampleAudio();
    return;
  }
  stopSampleAudio();
  btnEl.disabled = true;
  btnEl.textContent = "试听中...";

  try {
    let audioUrl = state.sampleUrlCache.get(card.key);
    if (!audioUrl) {
      if (card.category === "cloned" && card.needsConfirm && card.hasDemo) {
        audioUrl = `/api/voices/${encodeURIComponent(card.alias)}/demo?v=${Date.now()}`;
      } else {
        const resp = await fetch("/api/voices/preview-sample", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            profile: card.profile,
            voice: card.voice,
            resource_id: card.resource_id,
          }),
        });
        if (!resp.ok) {
          let errMsg = `试听失败 (HTTP ${resp.status})`;
          try {
            const j = await resp.json();
            if (j?.error) errMsg = j.error;
          } catch {}
          throw new Error(errMsg);
        }
        const blob = await resp.blob();
        audioUrl = URL.createObjectURL(blob);
        state.sampleUrlCache.set(card.key, audioUrl);
      }
    }

    const audio = new Audio(audioUrl);
    state.sampleAudio = audio;
    state.samplePlayingKey = card.key;
    btnEl.disabled = false;
    btnEl.classList.add("is-playing");
    btnEl.textContent = "■ 停止";
    audio.addEventListener("ended", () => stopSampleAudio());
    audio.addEventListener("error", () => {
      stopSampleAudio();
      showToast("浏览器无法播放该音频样本", "err");
    });
    await audio.play();
  } catch (err) {
    stopSampleAudio();
    showToast(err.message || "试听失败", "err");
  }
}

async function setVoiceCardAsDefault(card) {
  try {
    if (card.category === "qwen") {
      await api("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          values: {
            QWEN_TTS_VOICE: card.voice,
            QWEN_TTS_MODEL: card.resource_id || "qwen3-tts-flash",
          },
        }),
      });
    } else if (card.category === "volc") {
      await api("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          values: {
            VOLC_DEFAULT_SPEAKER: card.voice,
            VOLC_RESOURCE_ID: card.resource_id || "seed-tts-2.0",
          },
        }),
      });
    } else if (card.category === "free" && card.profile === "free" && card.voice) {
      await api("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ values: { EDGE_DEFAULT_VOICE: card.voice } }),
      });
    }
    state.defaultVoiceCardKey = card.key;
    await loadVoicesAndSettings();
    showToast(`已将「${card.name}」设为默认音色`, "ok");
  } catch (err) {
    showToast(err.message, "err");
  }
}

function renderVoicesView() {
  const allCards = buildVoiceCatalogCards();
  const filtered = state.voiceFilter === "all" ? allCards : allCards.filter((c) => c.category === state.voiceFilter);
  $("voices-grid-count").textContent = `${filtered.length} 个音色`;

  const grid = $("voices-card-grid");
  if (!filtered.length) {
    grid.innerHTML = `
      <div class="dash-empty" style="grid-column:1/-1;padding:42px 20px;">
        <div style="margin-bottom:10px;">${
          state.voiceFilter === "cloned" ? "还没有复刻个人声音，点击右上角「+ 复刻我的声音」开始创建" : "当前分类下暂无音色"
        }</div>
        ${state.voiceFilter === "cloned" ? `<button type="button" class="btn btn-primary btn-sm" id="btn-empty-open-clone">+ 复刻我的声音</button>` : ""}
      </div>`;
    grid.querySelector("#btn-empty-open-clone")?.addEventListener("click", () => $("clone-voice-dialog").showModal());
    return;
  }

  grid.innerHTML = "";
  for (const card of filtered) {
    const el = document.createElement("article");
    el.className = `voice-grid-card ${card.isDefault ? "is-default" : ""}`;
    el.dataset.voiceCard = card.key;
    el.dataset.voiceCategory = card.category;

    const rightBtnHtml = card.needsConfirm
      ? `<button type="button" class="btn btn-primary btn-sm" data-confirm-voice="${esc(card.alias)}">确认激活</button>`
      : `<button type="button" class="btn ${card.isDefault ? "btn-primary" : "btn-ghost"} btn-sm" data-set-default="${esc(card.key)}">${
          card.isDefault ? "当前默认 ✓" : "设为默认"
        }</button>`;

    el.innerHTML = `
      <div class="voice-card-header">
        <div class="voice-card-name">${esc(card.name)}</div>
        <span class="badge ${card.vendorCls}">${esc(card.vendor)}</span>
      </div>
      <div class="voice-card-style" title="${esc(card.style)}">${esc(card.style)}</div>
      <div class="voice-card-actions">
        <button type="button" class="btn btn-secondary btn-sm btn-voice-sample" data-sample-key="${esc(card.key)}">▶ 试听</button>
        ${rightBtnHtml}
      </div>
    `;

    el.querySelector(".btn-voice-sample").addEventListener("click", (e) => {
      playVoiceSampleCard(card, e.currentTarget);
    });
    el.querySelector("[data-set-default]")?.addEventListener("click", () => setVoiceCardAsDefault(card));
    el.querySelector("[data-confirm-voice]")?.addEventListener("click", async () => {
      try {
        await api(`/api/voices/${encodeURIComponent(card.alias)}/confirm`, { method: "POST" });
        await loadVoicesAndSettings();
        showToast(`个人音色「${card.alias}」已激活！`, "ok");
      } catch (err) {
        showToast(err.message, "err");
      }
    });

    grid.appendChild(el);
  }
}

/* ============================================================
   VIEW 6: Model Config (Master-Detail: 240px 4 Cards + Focused Right)
   ============================================================ */
async function loadVoicesAndSettings() {
  const [status, voicesData, settingsData] = await Promise.all([
    api("/api/status"),
    api("/api/voices"),
    api("/api/settings"),
  ]);
  state.status = status;
  state.voices = voicesData;
  state.settings = settingsData.settings || {};
  state.qwenPresets = settingsData.qwen_presets || [];
  state.qwenKeyDetected = Boolean(settingsData.qwen_key_detected);
  state.qwenKeySource = settingsData.qwen_key_source || "";

  renderEnvStatus();
  populateVoiceSelects();
  renderVoicesView();
  renderModelsView();
}

function selectModelProvider(providerId) {
  state.activeModelProvider = providerId;
  document.querySelectorAll(".provider-nav-card[data-provider]").forEach((btn) => {
    btn.classList.toggle("is-active", btn.dataset.provider === providerId);
  });
  document.querySelectorAll(".model-pane").forEach((pane) => {
    pane.classList.toggle("is-active", pane.id === `model-pane-${providerId}`);
  });
  $("btn-test-volc-key").hidden = providerId !== "volc";
  $("btn-test-qwen-key").hidden = providerId !== "qwen";
}

function setProviderStatusPill(elId, ready, label) {
  const el = $(elId);
  if (!el) return;
  el.classList.toggle("is-ready", Boolean(ready));
  el.innerHTML = `<span class="status-dot ${ready ? "is-ok" : ""}"></span><span>${esc(label)}</span>`;
}

function renderModelsView() {
  const s = state.settings || {};
  const polish = state.status?.polish || {};

  // Provider readiness dots on left 240px rail
  const llmReady = polish.backend && polish.backend !== "none";
  const volcConfigured = Boolean(s.VOLC_API_KEY?.configured || (s.VOLC_APP_ID?.value && s.VOLC_ACCESS_KEY?.configured));
  const qwenReady = Boolean(state.qwenKeyDetected);

  setProviderStatusPill("provider-status-llm", llmReady, llmReady ? "已就绪" : "未配置");
  setProviderStatusPill("provider-status-volc", volcConfigured, volcConfigured ? "已就绪" : "未配置");
  setProviderStatusPill("provider-status-qwen", qwenReady, qwenReady ? "已就绪" : "未配置");
  setProviderStatusPill("provider-status-free", true, "已就绪");

  selectModelProvider(state.activeModelProvider || "llm");

  // Pane 1: Text LLM
  const savedMode = (s.LLM_MODE?.value || "").trim().toLowerCase();
  const hasBl = Boolean(polish.has_bl);
  const llmKeyConfigured = Boolean(s.LLM_API_KEY?.configured);
  let effectiveRadio = "disabled";
  if (savedMode === "disabled") effectiveRadio = "disabled";
  else if (savedMode === "openai_compat" || (savedMode !== "bl_cli" && llmKeyConfigured)) effectiveRadio = "openai_compat";
  else if (savedMode === "bl_cli" || hasBl) effectiveRadio = "bl_cli";
  state.llmMode = effectiveRadio;

  ctrls.llmMode = createRadioGroup($("ctrl-llm-mode"), {
    name: "llm-provider-mode",
    label: "AI 服务来源",
    value: effectiveRadio,
    options: [
      {
        value: "bl_cli",
        title: "自动复用本机百炼 bl CLI",
        badge: hasBl ? "已检测到 bl" : "未安装",
        badgeClass: hasBl ? "badge-ok" : "badge-warn",
        description: hasBl
          ? "免填 API Key，直接调用本机已登录的阿里云百炼账号。"
          : "本机未检测到 bl 命令，请选择下方自定义兼容接口。",
        disabled: !hasBl,
        disabledReason: "本机未检测到 bl 命令",
      },
      {
        value: "openai_compat",
        title: "自定义兼容 OpenAI 接口（DeepSeek / 通义千问 / OpenAI）",
        badge: llmKeyConfigured ? "已配置 Key" : "",
        badgeClass: "badge-ok",
        description: "支持任意标准 Chat Completions 接口，填写 API Key、Base URL 与模型名。",
      },
      {
        value: "disabled",
        title: "暂不启用文本大模型",
        description: "纯离线模式，使用免费规则拆解文档与手动编辑讲稿。",
      },
    ],
    onChange(val) {
      state.llmMode = val;
      $("llm-custom-fields").hidden = val !== "openai_compat";
    },
  });

  $("llm-custom-fields").hidden = effectiveRadio !== "openai_compat";
  $("badge-llm-key").hidden = !llmKeyConfigured;
  $("set-llm-api-key").value = "";
  $("set-llm-api-key").placeholder = llmKeyConfigured
    ? `已配置 (${s.LLM_API_KEY.masked})，留空保持不变`
    : "输入 API Key（如 sk-...）";
  $("set-llm-base-url").value = s.LLM_BASE_URL?.value || "";
  $("set-llm-model").value = s.LLM_MODEL?.value || "";

  // Pane 2: Volcengine Doubao
  $("badge-volc-key").hidden = !s.VOLC_API_KEY?.configured;
  $("set-volc-api-key").value = "";
  $("set-volc-api-key").placeholder = s.VOLC_API_KEY?.configured
    ? `已配置 (${s.VOLC_API_KEY.masked})，留空保持不变`
    : "输入 VOLC_API_KEY（解锁豆包官方音色与声音复刻）";
  const currentSpeaker = s.VOLC_DEFAULT_SPEAKER?.value || "zh_male_m191_uranus_bigtts";
  const presetSel = $("set-volc-speaker-preset");
  const hasPreset = [...presetSel.options].some((o) => o.value === currentSpeaker && o.value !== "__custom__");
  presetSel.value = hasPreset ? currentSpeaker : "__custom__";
  $("volc-custom-speaker-wrap").hidden = hasPreset;
  $("set-volc-speaker").value = currentSpeaker;

  const savedRes = (s.VOLC_RESOURCE_ID?.value || "seed-tts-2.0").trim();
  state.volcResourceId = savedRes === "seed-tts-3.0" ? "seed-tts-3.0" : "seed-tts-2.0";
  ctrls.volcResource.setValue(state.volcResourceId);

  $("set-volc-clone-speaker").value = s.VOLC_CLONE_SPEAKER_ID?.value || "";
  $("set-volc-app-id").value = s.VOLC_APP_ID?.value || "";
  $("badge-volc-access").hidden = !s.VOLC_ACCESS_KEY?.configured;
  $("set-volc-access-key").value = "";
  $("set-volc-access-key").placeholder = s.VOLC_ACCESS_KEY?.configured
    ? `已配置 (${s.VOLC_ACCESS_KEY.masked})，留空保持不变`
    : "仅旧版控制台需要";
  $("set-volc-clone-res").value = s.VOLC_CLONE_RESOURCE_ID?.value || "";

  // Pane 3: Alibaba Qwen TTS
  const dashKeyCfg = Boolean(s.DASHSCOPE_API_KEY?.configured);
  $("badge-dashscope-key").hidden = !dashKeyCfg;
  $("set-dashscope-api-key").value = "";
  $("set-dashscope-api-key").placeholder = dashKeyCfg
    ? `已配置 (${s.DASHSCOPE_API_KEY.masked})，留空保持不变`
    : "留空则自动复用本机 ~/.bailian/config.json 或环境变量";

  const qCallout = $("qwen-key-status-callout");
  if (state.qwenKeyDetected) {
    qCallout.className = "callout callout-ok";
    qCallout.textContent = `千问语音凭据已就绪（来源：${state.qwenKeySource || "本机配置"}），可直接在音色库试听与录制。`;
  } else {
    qCallout.className = "callout callout-info";
    qCallout.textContent = "未检测到 DashScope API Key：请填写下方 Key，或登录本机百炼 bl CLI 后自动复用。";
  }

  const qModel = s.QWEN_TTS_MODEL?.value || "qwen3-tts-flash";
  const qModelSel = $("set-qwen-tts-model");
  if (![...qModelSel.options].some((o) => o.value === qModel)) {
    const opt = document.createElement("option");
    opt.value = qModel;
    opt.textContent = qModel;
    qModelSel.appendChild(opt);
  }
  qModelSel.value = qModel;

  const qVoiceSel = $("set-qwen-tts-voice");
  const curQwenVoice = s.QWEN_TTS_VOICE?.value || "Ethan";
  qVoiceSel.innerHTML = "";
  for (const item of state.qwenPresets || []) {
    const opt = document.createElement("option");
    opt.value = item.voice;
    opt.textContent = `${item.name || item.voice} (${item.model})`;
    qVoiceSel.appendChild(opt);
  }
  if (![...qVoiceSel.options].some((o) => o.value === curQwenVoice)) {
    const opt = document.createElement("option");
    opt.value = curQwenVoice;
    opt.textContent = curQwenVoice;
    qVoiceSel.appendChild(opt);
  }
  qVoiceSel.value = curQwenVoice;
  $("set-qwen-tts-instruction").value = s.QWEN_TTS_INSTRUCTION?.value || "";
  $("qwen-instruction-wrap").style.opacity = qModel.includes("instruct") ? "1" : "0.72";

  // Pane 4: Free Local Voice
  $("set-edge-voice").value = s.EDGE_DEFAULT_VOICE?.value || "";
  const freeBuiltins = (state.voices.builtins || []).filter((b) => !b.requires_key);
  $("free-voice-status-cards").innerHTML = freeBuiltins
    .map(
      (b) => `
      <div class="voice-card">
        <div class="voice-card-top">
          <strong>${esc(b.label)}</strong>
          <span class="badge badge-ok">已就绪</span>
        </div>
        <div class="muted mono">${esc(b.profile)} · ${esc(b.voice)}</div>
      </div>`
    )
    .join("");

  const readyProviders = [volcConfigured ? "豆包" : "", qwenReady ? "千问" : ""].filter(Boolean);
  $("voice-cfg-badge").textContent = readyProviders.length ? `免费 + ${readyProviders.join("/")}已就绪` : "免费语音就绪";
}

/* ============================================================
   VIEW 5: Skills Center (List + Online Editor & Create/Delete)
   ============================================================ */
async function loadSkills() {
  const data = await api("/api/skills");
  state.skills = data.skills || [];
  populateSkillSelects();
  renderSkillsList();
  if (state.selectedSkillId && state.skills.some((s) => s.id === state.selectedSkillId)) {
    await selectSkillCard(state.selectedSkillId);
  } else if (state.skills.length) {
    await selectSkillCard(state.skills[0].id);
  } else {
    state.selectedSkillId = "";
    state.selectedSkillDetail = null;
    $("skill-detail-empty").hidden = false;
    $("skill-detail-body").hidden = true;
  }
}

function renderSkillsList() {
  $("skills-total-badge").textContent = `${state.skills.length} 个`;
  const box = $("skills-card-list");
  if (!state.skills.length) {
    box.innerHTML = `<div class="dash-empty">暂无 Skill 工作流包</div>`;
    return;
  }
  box.innerHTML = state.skills
    .map((sk) => {
      const isBuiltin = Boolean(sk.is_builtin);
      const selected = sk.id === state.selectedSkillId;
      return `
        <button type="button" class="skill-card ${selected ? "is-selected" : ""}" data-skill-id="${esc(sk.id)}">
          <div class="skill-card-head">
            <span class="skill-card-title">${esc(sk.name || sk.id)}</span>
            <span class="badge ${isBuiltin ? "badge-accent" : "badge-ok"}">${isBuiltin ? "内置" : "上传"}</span>
          </div>
          <div class="mono muted" style="margin:0;font-size:11.5px;">${esc(sk.id)} · v${esc(sk.version)}</div>
          <div class="skill-card-desc">${esc(sk.description || "")}</div>
        </button>`;
    })
    .join("");

  box.querySelectorAll("[data-skill-id]").forEach((card) => {
    card.addEventListener("click", () => selectSkillCard(card.dataset.skillId));
  });
}

async function selectSkillCard(skillId) {
  state.selectedSkillId = skillId;
  renderSkillsList();
  try {
    const detail = await api(`/api/skills/${encodeURIComponent(skillId)}`);
    state.selectedSkillDetail = detail;
    renderSkillDetailPanel();
  } catch (err) {
    showToast(err.message, "err");
  }
}

function renderSkillDetailPanel() {
  const detail = state.selectedSkillDetail;
  if (!detail) {
    $("skill-detail-empty").hidden = false;
    $("skill-detail-body").hidden = true;
    return;
  }

  $("skill-detail-empty").hidden = true;
  $("skill-detail-body").hidden = false;

  const isBuiltin = Boolean(detail.is_builtin);
  $("skill-detail-name").textContent = detail.name || detail.id;
  $("skill-detail-origin-badge").textContent = isBuiltin ? "内置" : "已上传";
  $("skill-detail-origin-badge").className = `badge ${isBuiltin ? "badge-accent" : "badge-ok"}`;
  $("skill-detail-version").textContent = `v${detail.version}`;
  $("skill-detail-id-line").textContent = `ID: ${detail.id}`;
  $("btn-delete-skill").hidden = isBuiltin;
  $("skill-builtin-notice").hidden = !isBuiltin;

  $("skill-detail-desc").textContent = detail.description || "暂无简介";
  const exts = (detail.inputs?.accepted || []).map((e) => `<span class="badge mono">.${esc(e)}</span>`).join("");
  $("skill-detail-constraints").innerHTML = `
    <span class="badge badge-warn">原画策略：${esc(detail.constraints?.source_visual || "-")}</span>
    <span class="badge badge-ok">讲稿策略：${esc(detail.constraints?.narration || "-")}</span>
    ${exts}
  `;
  $("skill-detail-workflow").innerHTML = (detail.workflow || []).length
    ? (detail.workflow || [])
        .map((step, i) => `${i > 0 ? `<span class="stage-step-arrow">→</span>` : ""}<span class="workflow-node">${esc(step.id)} (${esc(step.tool)})</span>`)
        .join("")
    : `<span class="muted">按工具白名单自动编排</span>`;
  const gatesHtml = (detail.quality_gates || []).map((g) => `<span class="badge badge-ok">✓ ${esc(g)}</span>`).join("");
  const toolsHtml = (detail.tools?.allow || []).map((t) => `<span class="badge mono">${esc(t)}</span>`).join("");
  $("skill-detail-gates").innerHTML = `${gatesHtml}${toolsHtml}`;
  $("skill-detail-markdown").innerHTML = renderSafeMarkdown(detail.guide_markdown || "");
}

async function submitUploadSkillForm(e) {
  e.preventDefault();
  const input = $("upload-skill-files");
  const files = [...(input.files || [])];
  if (!files.length) {
    showToast("请选择要上传的 .zip Skill 包或 skill.yaml 文件", "warn");
    return;
  }
  const btn = $("btn-submit-upload-skill");
  btn.disabled = true;
  btn.textContent = "校验并安装中...";
  try {
    const fd = new FormData();
    for (const f of files) fd.append("files", f);
    fd.append("overwrite", $("upload-skill-overwrite").checked ? "true" : "false");
    const saved = await api("/api/skills/upload", { method: "POST", body: fd });
    $("upload-skill-dialog").close();
    input.value = "";
    state.selectedSkillId = saved.id;
    state.selectedSkillDetail = saved;
    await loadSkills();
    showToast(`已成功上传并安装 Skill：${saved.name} (${saved.id})`, "ok");
  } catch (err) {
    showToast(err.message, "err");
  } finally {
    btn.disabled = false;
    btn.textContent = "校验并安装 Skill";
  }
}

async function deleteActiveCustomSkill() {
  const detail = state.selectedSkillDetail;
  if (!detail || detail.is_builtin) return;
  const ok = await confirmDialog({
    title: `卸载自定义 Skill「${detail.name || detail.id}」？`,
    message: `将永久移除 skills/${detail.id}/ 下的工作流包文件，此操作不可恢复。`,
    confirmLabel: "确认卸载",
    danger: true,
  });
  if (!ok) return;
  try {
    await api(`/api/skills/${encodeURIComponent(detail.id)}`, { method: "DELETE" });
    state.selectedSkillId = "";
    state.selectedSkillDetail = null;
    await loadSkills();
    showToast(`已卸载自定义 Skill：${detail.id}`, "ok");
  } catch (err) {
    showToast(err.message, "err");
  }
}

/* ============================================================
   Project Deletion & Bootstrap
   ============================================================ */
async function deleteProjectWithConfirm(slug) {
  const ok = await confirmDialog({
    title: `删除项目「${slug}」？`,
    message: `将永久删除 projects/${slug} 下的素材、脚本和成片文件，且不可恢复。`,
    confirmLabel: "确认删除",
    danger: true,
  });
  if (!ok) return;
  try {
    await api(`/api/projects/${encodeURIComponent(slug)}`, { method: "DELETE" });
    const listData = await api("/api/projects");
    state.projects = listData.projects || [];
    if (state.activeSlug === slug) {
      stopAllAudioPreviews();
      state.activeSlug = null;
      state.project = null;
      state.script = null;
      renderProjectsListView();
    } else if (state.activeView === "projects" && !state.activeSlug) {
      renderProjectsListView();
    }
    loadDashboard().catch(() => {});
    showToast(`已删除视频项目：${slug}`, "ok");
  } catch (err) {
    showToast(err.message, "err");
  }
}

async function loadBootstrap() {
  const [dash, projData, voicesData, settingsData, skillsData] = await Promise.all([
    api("/api/dashboard"),
    api("/api/projects"),
    api("/api/voices"),
    api("/api/settings"),
    api("/api/skills"),
  ]);
  state.dashboard = dash;
  state.taskStats = dash.task_stats || {};
  state.logStats = dash.log_stats || { INFO: 0, WARN: 0, ERROR: 0 };
  state.status = {
    ...(dash.env || {}),
    active_job: dash.active_job ?? null,
    polish_styles: dash.polish_styles ?? [],
  };
  state.projects = projData.projects || [];
  state.voices = voicesData;
  state.settings = settingsData.settings || {};
  state.qwenPresets = settingsData.qwen_presets || [];
  state.qwenKeyDetected = Boolean(settingsData.qwen_key_detected);
  state.qwenKeySource = settingsData.qwen_key_source || "";
  state.skills = skillsData.skills || [];

  renderEnvStatus();
  populateVoiceSelects();
  populateSkillSelects();
  renderProjectQuickSelect();
  renderVoicesView();
  renderModelsView();
  renderDashboard();
}

/* ============================================================
   New Project Modal & Type Switching Helpers
   ============================================================ */
function setNewProjectType(type) {
  state.newProjectType = type;
  document.querySelectorAll("#new-project-type-cards .type-select-card").forEach((card) => {
    const selected = card.dataset.projectType === type;
    card.classList.toggle("is-selected", selected);
    card.setAttribute("aria-checked", String(selected));
  });
}

function updateLaunchModalUI() {
  const lc = state.launchConfig;
  document.querySelectorAll("#launch-theme-grid [data-launch-theme]").forEach((btn) => {
    const selected = btn.dataset.launchTheme === lc.theme;
    btn.classList.toggle("is-selected", selected);
    btn.setAttribute("aria-checked", String(selected));
  });
  const themeMeta = LAUNCH_THEME_META[lc.theme] || LAUNCH_THEME_META.auto;
  if ($("launch-theme-desc")) $("launch-theme-desc").textContent = themeMeta.desc;

  document.querySelectorAll("#launch-aspect-pills [data-launch-aspect]").forEach((btn) => {
    const active = btn.dataset.launchAspect === lc.aspect_ratio;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-checked", String(active));
  });

  const durKey = lc.target_duration_sec ? String(lc.target_duration_sec) : "";
  document.querySelectorAll("#launch-duration-pills [data-launch-duration]").forEach((btn) => {
    const active = btn.dataset.launchDuration === durKey;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-checked", String(active));
  });

  document.querySelectorAll("#launch-tier-pills [data-launch-tier]").forEach((btn) => {
    const active = btn.dataset.launchTier === lc.production_tier;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-checked", String(active));
  });
  const tierMeta = LAUNCH_TIER_META[lc.production_tier] || LAUNCH_TIER_META.custom;
  if ($("launch-tier-hint")) $("launch-tier-hint").textContent = tierMeta.hint;
  if ($("launch-bgm-select")) $("launch-bgm-select").value = lc.bgm || "none";
  if ($("launch-sfx-toggle")) $("launch-sfx-toggle").checked = Boolean(lc.sfx);

  const durLabel = LAUNCH_DURATION_LABELS[durKey] || `${durKey}s`;
  if ($("launch-summary-line")) {
    $("launch-summary-line").textContent = `${lc.aspect_ratio} · ${durLabel} · ${themeMeta.label} · ${tierMeta.label}`;
  }
}

function openNewProjectModal() {
  const dlg = $("new-project-dialog");
  $("new-project-slug").value = "";
  if ($("new-project-intent")) $("new-project-intent").value = "";
  if ($("new-project-rec-hint")) {
    $("new-project-rec-hint").hidden = true;
    $("new-project-rec-hint").textContent = "";
  }
  state.newProjectSlugEdited = false;
  state.newProjectSkillEdited = false;
  state.launchThemeEdited = false;
  state.launchAspectEdited = false;
  state.launchConfig = {
    theme: "auto",
    aspect_ratio: "16:9",
    target_duration_sec: null,
    production_tier: "custom",
    bgm: "none",
    sfx: false,
  };
  setNewProjectType("ppt");
  populateSkillSelects();
  if ($("new-project-skill-select")) $("new-project-skill-select").value = "auto";
  updateLaunchModalUI();
  dlg.showModal();
  $("new-project-slug").focus();
}

function openSwitchTypeModal() {
  if (!state.project) return;
  const curType = normalizeProjectType(state.project.project_type, state.project);
  document.querySelectorAll("#switch-type-options .type-switch-row").forEach((btn) => {
    btn.classList.toggle("is-active", btn.dataset.switchType === curType);
  });
  $("switch-type-dialog").showModal();
}

async function applySwitchProjectType(nextType) {
  if (!state.activeSlug) return;
  try {
    const detail = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/meta`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ project_type: nextType }),
    });
    state.project = detail;
    const listData = await api("/api/projects");
    state.projects = listData.projects || [];
    $("switch-type-dialog").close();
    renderProjectWorkspace();
    showToast(`已切换为「${PROJECT_TYPE_META[nextType]?.label || nextType}」模式`, "ok");
  } catch (err) {
    showToast(err.message, "err");
  }
}

async function runDocOrMarkdownScriptGen({ mode, ttsProfile, aspectRatio, theme, style, brief, btnEl, defaultText }) {
  if (!state.activeSlug) return;
  const isAI = mode === "ai";
  btnEl.disabled = true;
  btnEl.textContent = isAI ? "AI 正在生成分镜..." : "正在按规则拆解...";
  try {
    const endpoint = isAI
      ? `/api/projects/${encodeURIComponent(state.activeSlug)}/generate-ai-script`
      : `/api/projects/${encodeURIComponent(state.activeSlug)}/generate-draft`;
    const payload = {
      brief: brief || "",
      tts_profile: ttsProfile || "draft",
      aspect_ratio: aspectRatio || state.project?.launch_config?.aspect_ratio || "16:9",
      style: style || "lecture",
      async: isAI,
    };
    if (theme && theme !== "auto") {
      payload.theme = theme;
    }
    const res = await api(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const finishDoc = async () => {
      const detail = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}`);
      state.project = detail;
      state.script = structuredClone(detail.script);
      state.activeSceneIdx = 0;
      const listData = await api("/api/projects");
      state.projects = listData.projects || [];
      renderProjectWorkspace();
      switchStage("script");
      showToast(
        isAI ? `AI 智能导演已生成 ${state.script.scenes.length} 页动态分镜！` : `已生成 ${state.script.scenes.length} 页分镜初稿！`,
        "ok"
      );
    };
    if (res.id && res.status) {
      attachInlineTaskStream(res, "ingest", {
        async onSucceeded() {
          await finishDoc();
        },
        onFinished() {
          btnEl.disabled = false;
          btnEl.textContent = defaultText;
          syncIngestGenUI();
        },
      });
    } else {
      await finishDoc();
      btnEl.disabled = false;
      btnEl.textContent = defaultText;
      syncIngestGenUI();
    }
  } catch (err) {
    btnEl.disabled = false;
    btnEl.textContent = defaultText;
    syncIngestGenUI();
    showToast(err.message, "err");
  }
}

/* ============================================================
   Event Bindings
   ============================================================ */
function bindEvents() {
  // Sidebar navigation & collapse
  document.querySelectorAll(".nav-item[data-view]").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });

  $("btn-toggle-sidebar").addEventListener("click", () => {
    state.sidebarCollapsed = !state.sidebarCollapsed;
    $("platform-shell").classList.toggle("is-sidebar-collapsed", state.sidebarCollapsed);
    $("btn-toggle-sidebar").setAttribute("aria-expanded", String(!state.sidebarCollapsed));
  });

  // Single persistent "+ 新建项目" entry
  $("btn-open-new-project")?.addEventListener("click", openNewProjectModal);
  $("btn-cancel-new-project").addEventListener("click", () => $("new-project-dialog").close());

  document.querySelectorAll("#new-project-type-cards .type-select-card").forEach((card) => {
    card.addEventListener("click", () => setNewProjectType(card.dataset.projectType));
  });

  document.querySelectorAll("#launch-theme-grid [data-launch-theme]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.launchThemeEdited = true;
      state.launchConfig.theme = btn.dataset.launchTheme;
      updateLaunchModalUI();
    });
  });
  document.querySelectorAll("#launch-aspect-pills [data-launch-aspect]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.launchAspectEdited = true;
      state.launchConfig.aspect_ratio = btn.dataset.launchAspect;
      updateLaunchModalUI();
    });
  });
  document.querySelectorAll("#launch-duration-pills [data-launch-duration]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const raw = btn.dataset.launchDuration;
      state.launchConfig.target_duration_sec = raw ? Number(raw) : null;
      updateLaunchModalUI();
    });
  });
  document.querySelectorAll("#launch-tier-pills [data-launch-tier]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.launchConfig.production_tier = btn.dataset.launchTier;
      updateLaunchModalUI();
    });
  });
  $("launch-bgm-select")?.addEventListener("change", (e) => {
    state.launchConfig.bgm = e.target.value;
    updateLaunchModalUI();
  });
  $("launch-sfx-toggle")?.addEventListener("change", (e) => {
    state.launchConfig.sfx = Boolean(e.target.checked);
    updateLaunchModalUI();
  });

  $("new-project-slug")?.addEventListener("input", () => {
    state.newProjectSlugEdited = Boolean($("new-project-slug").value.trim());
  });
  $("new-project-skill-select")?.addEventListener("change", () => {
    state.newProjectSkillEdited = $("new-project-skill-select").value !== "auto";
  });
  let newProjRecTimer = null;
  $("new-project-intent")?.addEventListener("input", () => {
    const intent = $("new-project-intent").value.trim();
    const hintEl = $("new-project-rec-hint");
    clearTimeout(newProjRecTimer);
    if (!intent) {
      if (hintEl) hintEl.hidden = true;
      return;
    }
    newProjRecTimer = setTimeout(async () => {
      try {
        const rec = await api("/api/projects/recommend-defaults", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ intent }),
        });
        if (hintEl) {
          hintEl.innerHTML = `推荐：<strong>${esc(rec.skill_id)}</strong> · ${esc(rec.aspect_ratio)} · ${esc(rec.theme)} — ${esc(rec.skill_reason || "")}`;
          hintEl.hidden = false;
        }
        const skillSel = $("new-project-skill-select");
        if (skillSel && !state.newProjectSkillEdited && [...skillSel.options].some((o) => o.value === rec.skill_id)) {
          skillSel.value = rec.skill_id;
        }
        const slugInput = $("new-project-slug");
        if (slugInput && !state.newProjectSlugEdited && rec.suggested_slug) {
          slugInput.value = rec.suggested_slug;
        }
        if (rec.project_type) setNewProjectType(rec.project_type);
        if (!state.launchAspectEdited && rec.aspect_ratio) {
          state.launchConfig.aspect_ratio = rec.aspect_ratio;
        }
        if (!state.launchThemeEdited && rec.theme) {
          state.launchConfig.theme = rec.theme;
        }
        updateLaunchModalUI();
      } catch {
        if (hintEl) hintEl.hidden = true;
      }
    }, 240);
  });

  $("btn-filter-attention")?.addEventListener("click", () => {
    state.filterAttentionOnly = !state.filterAttentionOnly;
    renderSceneOutline();
  });

  // Phase B: One-click Web URL article import
  const triggerUrlImport = async () => {
    if (!state.activeSlug) return;
    const input = $("ingest-url-input");
    const btn = $("btn-import-url");
    const url = input?.value.trim() || "";
    if (!url) {
      showToast("请先粘贴文章网页链接（http:// 或 https://）。", "warn");
      return;
    }
    btn.disabled = true;
    btn.textContent = "抓取中...";
    try {
      const detail = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/import-url`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
      });
      state.project = detail;
      input.value = "";
      renderFocusedIngestCard();
      const ex = detail.extracted || {};
      showToast(`已抓取「${ex.title || url}」并保存为 ${ex.saved_file || "inputs/*.md"}`, "ok");
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "抓取文章";
    }
  };
  $("btn-import-url")?.addEventListener("click", triggerUrlImport);
  $("ingest-url-input")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      triggerUrlImport();
    }
  });

  // Phase B: Cinetic mute script rehearsal dialog
  $("btn-rehearse-words")?.addEventListener("click", openMuteRehearsal);
  $("btn-rehearse-prev")?.addEventListener("click", () => {
    rehearseState.idx = Math.max(0, rehearseState.idx - 1);
    renderRehearseStep();
    scheduleRehearseAdvance();
  });
  $("btn-rehearse-next")?.addEventListener("click", () => {
    rehearseState.idx = Math.min(rehearseState.items.length - 1, rehearseState.idx + 1);
    renderRehearseStep();
    scheduleRehearseAdvance();
  });
  $("btn-rehearse-toggle")?.addEventListener("click", () => {
    rehearseState.paused = !rehearseState.paused;
    renderRehearseStep();
    scheduleRehearseAdvance();
  });
  $("btn-rehearse-close")?.addEventListener("click", () => {
    stopRehearseTimer();
    $("rehearse-dialog").close();
  });
  $("rehearse-dialog")?.addEventListener("close", stopRehearseTimer);

  // Phase B: Mute review toggle & Knowledge Card PNG Pack export
  $("btn-mute-review")?.addEventListener("click", () => {
    const player = $("output-video-player");
    const btn = $("btn-mute-review");
    const badge = $("mute-review-badge");
    if (!player || !btn) return;
    player.muted = !player.muted;
    btn.classList.toggle("is-mute-active", player.muted);
    btn.setAttribute("aria-pressed", String(player.muted));
    if (badge) badge.hidden = !player.muted;
  });
  $("btn-export-cards")?.addEventListener("click", async () => {
    if (!state.activeSlug) return;
    const btn = $("btn-export-cards");
    const aspect = $("cards-aspect-select")?.value || "3:4";
    btn.disabled = true;
    btn.textContent = "导出中...";
    try {
      if (state.dirty) await saveCurrentScript(true);
      const res = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/export-cards`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ aspect }),
      });
      if (state.project) state.project.cards_pack = res;
      renderCardsPackPreview(state.activeSlug, res);
      showToast(`已导出 ${res.count || 0} 张图文卡（${aspect}）与封面！`, "ok");
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "导出封面 + 图文卡";
    }
  });

  $("create-project-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const slug = $("new-project-slug").value.trim();
    if (!slug) return;
    const project_type = state.newProjectType || "ppt";
    const skill_id = $("new-project-skill-select")?.value || "auto";
    const focus_brief = $("new-project-intent")?.value.trim() || "";
    const launch_config = {
      ...state.launchConfig,
      focus_brief,
    };
    try {
      await api("/api/projects", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ slug, project_type, skill_id, launch_config }),
      });
      $("new-project-dialog").close();
      const listData = await api("/api/projects");
      state.projects = listData.projects || [];
      await openProjectWorkspace(slug, "ingest");
      loadDashboard().catch(() => {});
      showToast(`已创建「${PROJECT_TYPE_META[project_type]?.label || project_type}」项目：${slug}`, "ok");
    } catch (err) {
      showToast(err.message, "err");
    }
  });

  // Active project Skill binding selector & open-in-chat shortcut
  $("active-project-skill-select")?.addEventListener("change", async (e) => {
    if (!state.activeSlug || !state.project) return;
    const nextSkill = e.target.value;
    try {
      const detail = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/meta`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          project_type: normalizeProjectType(state.project.project_type, state.project),
          skill_id: nextSkill,
        }),
      });
      state.project = detail;
      const listData = await api("/api/projects");
      state.projects = listData.projects || [];
      renderProjectWorkspace();
      showToast(`已更新项目关联 Skill：${detail.skill_id}（${detail.skill_mode === "manual" ? "手动指定" : "自动匹配"}）`, "ok");
    } catch (err) {
      showToast(err.message, "err");
    }
  });

  // Switch project type modal in Stage 1
  document.querySelectorAll(".btn-switch-type-trigger").forEach((btn) => {
    btn.addEventListener("click", openSwitchTypeModal);
  });
  $("btn-cancel-switch-type").addEventListener("click", () => $("switch-type-dialog").close());
  document.querySelectorAll("#switch-type-options .type-switch-row").forEach((btn) => {
    btn.addEventListener("click", () => applySwitchProjectType(btn.dataset.switchType));
  });

  // Dashboard quick links
  $("btn-refresh-dashboard").addEventListener("click", () => loadBootstrap().catch((e) => showToast(e.message, "err")));
  $("btn-dash-all-projects").addEventListener("click", () => {
    state.activeSlug = null;
    state.project = null;
    switchView("projects");
  });
  $("btn-dash-all-tasks").addEventListener("click", () => switchView("tasks"));
  $("kpi-card-tasks").addEventListener("click", () => switchView("tasks"));
  $("kpi-card-logs").addEventListener("click", () => {
    if ((state.logStats.ERROR || 0) > 0) {
      state.taskStatusFilter = "failed";
      ctrls.taskStatusFilter.setValue("failed");
    }
    switchView("tasks");
  });

  // Projects topbar & list controls
  $("btn-back-project-list").addEventListener("click", () => {
    stopAllAudioPreviews();
    state.activeSlug = null;
    state.project = null;
    state.script = null;
    renderProjectsListView();
  });

  $("project-quick-select").addEventListener("change", (e) => {
    const slug = e.target.value;
    if (!slug) {
      state.activeSlug = null;
      state.project = null;
      state.script = null;
      renderProjectsListView();
    } else {
      openProjectWorkspace(slug).catch((err) => showToast(err.message, "err"));
    }
  });

  $("btn-delete-active-project").addEventListener("click", () => {
    if (state.activeSlug) deleteProjectWithConfirm(state.activeSlug);
  });

  $("project-list-search").addEventListener("input", (e) => {
    state.projectSearch = e.target.value;
    renderProjectsListView();
  });

  $("btn-refresh-projects").addEventListener("click", async () => {
    const data = await api("/api/projects");
    state.projects = data.projects || [];
    renderProjectsListView();
  });

  // 4-stage gated stepper buttons
  document.querySelectorAll("#stage-gate-bar .stage-step-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchStage(btn.dataset.stage));
  });

  $("btn-ingest-goto-tasks").addEventListener("click", () => switchView("tasks"));
  $("btn-script-goto-tasks").addEventListener("click", () => switchView("tasks"));
  $("btn-goto-ai-settings").addEventListener("click", () => {
    state.activeModelProvider = "llm";
    switchView("models");
  });
  document.querySelectorAll(".btn-goto-models-inline").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.activeModelProvider = "llm";
      switchView("models");
    });
  });
  $("btn-voice-goto-models").addEventListener("click", () => {
    state.activeModelProvider = "qwen";
    switchView("models");
  });
  $("btn-voices-goto-models").addEventListener("click", () => {
    state.activeModelProvider = "volc";
    switchView("models");
  });

  // Global Esc for spotlight mode
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && preview.spotlightMode) {
      ctrls.spotlightSwitch.setChecked(false);
      preview.setSpotlightMode(false);
      $("spotlight-active-banner").hidden = true;
    }
  });

  // Stage 1A: PPT Dropzone & Async Ingest
  const pptZone = $("ppt-dropzone");
  const pptInput = $("ppt-file-input");
  const setPptFiles = (files) => {
    state.pptFiles = Array.from(files || []);
    $("ppt-selected-files").textContent = state.pptFiles.length
      ? `已选：${state.pptFiles.map((f) => f.name).join(" + ")}`
      : "推荐：同名 .pptx + 导出的 .pdf 一起拖入，100% 保持原版画质且保留演讲者备注";
  };
  pptZone.addEventListener("click", () => pptInput.click());
  pptZone.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      pptInput.click();
    }
  });
  pptInput.addEventListener("change", () => setPptFiles(pptInput.files));
  pptZone.addEventListener("dragover", (e) => {
    e.preventDefault();
    pptZone.classList.add("is-dragover");
  });
  pptZone.addEventListener("dragleave", () => pptZone.classList.remove("is-dragover"));
  pptZone.addEventListener("drop", (e) => {
    e.preventDefault();
    pptZone.classList.remove("is-dragover");
    setPptFiles(e.dataTransfer.files);
  });

  $("btn-ingest-ppt").addEventListener("click", async () => {
    if (!state.activeSlug) return;
    if (!state.pptFiles.length) return showToast("请先选择或拖入 .pptx / .pdf 文件", "warn");
    const btn = $("btn-ingest-ppt");
    btn.disabled = true;
    btn.textContent = "正在提交异步导入...";
    try {
      const fd = new FormData();
      for (const f of state.pptFiles) fd.append("files", f);
      fd.append("tts_profile", $("ppt-tts-select").value || "draft");
      const res = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/ingest-ppt?async=1`, {
        method: "POST",
        body: fd,
      });

      const finishIngest = async (warnings = []) => {
        const detail = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}`);
        state.project = detail;
        state.script = structuredClone(detail.script);
        state.activeSceneIdx = 0;
        state.activeBeatIdx = 0;
        state.activeLineIdx = 0;
        state.unlockPptAdvanced = false;
        const warnBox = $("ppt-warnings-box");
        const allWarnings = warnings.length ? warnings : detail.warnings || [];
        if (allWarnings.length) {
          warnBox.textContent = `提示：${allWarnings.join(" ")}`;
          warnBox.hidden = false;
        } else {
          warnBox.hidden = true;
        }
        const listData = await api("/api/projects");
        state.projects = listData.projects || [];
        renderProjectWorkspace();
        switchStage("script");
        if ($("ppt-auto-narrate").checked && state.status?.polish?.backend !== "none") {
          showToast(`PPT 导入完成（${state.script.scenes.length} 页），正在为无备注页自动生成课程讲稿...`, "ok");
          await runPptNarration({ notesPolicy: "preserve_notes" });
        } else {
          showToast(`PPT 导入完成（${state.script.scenes.length} 页），已自动进入「2. 讲稿与重点」！`, "ok");
        }
      };

      if (res.id && res.status) {
        attachInlineTaskStream(res, "ingest", {
          async onSucceeded(doneTask) {
            await finishIngest(doneTask.outputs?.warnings || []);
          },
          onFinished() {
            btn.disabled = false;
            btn.textContent = "导入 PPT 并进入阶段 2 →";
          },
        });
      } else {
        await finishIngest(res.warnings || []);
        btn.disabled = false;
        btn.textContent = "导入 PPT 并进入阶段 2 →";
      }
    } catch (err) {
      btn.disabled = false;
      btn.textContent = "导入 PPT 并进入阶段 2 →";
      showToast(err.message, "err");
    }
  });

  // Shared upload helper for Markdown & Document dropzones
  const uploadInputFiles = async (files) => {
    if (!state.activeSlug || !files?.length) return;
    const fd = new FormData();
    for (const f of Array.from(files)) fd.append("files", f);
    try {
      const detail = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/upload`, { method: "POST", body: fd });
      state.project = detail;
      renderProjectWorkspace();
      showToast(`已上传 ${detail.uploaded?.length || 0} 个素材文件并更新解析摘要。`, "ok");
    } catch (err) {
      showToast(err.message, "err");
    }
  };

  const bindDropzone = (zoneEl, inputEl) => {
    zoneEl.addEventListener("click", () => inputEl.click());
    zoneEl.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        inputEl.click();
      }
    });
    inputEl.addEventListener("change", () => uploadInputFiles(inputEl.files));
    zoneEl.addEventListener("dragover", (e) => {
      e.preventDefault();
      zoneEl.classList.add("is-dragover");
    });
    zoneEl.addEventListener("dragleave", () => zoneEl.classList.remove("is-dragover"));
    zoneEl.addEventListener("drop", (e) => {
      e.preventDefault();
      zoneEl.classList.remove("is-dragover");
      uploadInputFiles(e.dataTransfer.files);
    });
  };
  bindDropzone($("md-dropzone"), $("md-file-input"));
  bindDropzone($("doc-dropzone"), $("doc-file-input"));

  // Stage 1B: Markdown Generate (supports direct paste save-markdown + generate)
  $("btn-generate-md-script").addEventListener("click", async () => {
    if (!state.activeSlug) return;
    if (state.mdInputMode === "paste") {
      const content = $("md-paste-content").value.trim();
      if (!content) return showToast("请先粘贴 Markdown 文本内容", "warn");
      const filename = $("md-paste-filename").value.trim() || "article.md";
      try {
        const detail = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/save-markdown`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ filename, content }),
        });
        state.project = detail;
        renderFocusedIngestCard();
      } catch (err) {
        return showToast(`保存 Markdown 失败：${err.message}`, "err");
      }
    }
    await runDocOrMarkdownScriptGen({
      mode: state.mdGenMode,
      ttsProfile: $("md-tts-select").value || "draft",
      aspectRatio: ctrls.mdAspect.getValue(),
      theme: state.project?.launch_config?.theme || "",
      style: "lecture",
      brief: state.project?.launch_config?.focus_brief || "",
      btnEl: $("btn-generate-md-script"),
      defaultText: state.mdGenMode === "ai" ? "生成 Markdown 动态分镜（AI）→" : "免费规则拆解 Markdown 分镜 →",
    });
  });

  // Stage 1C: Document Generate
  $("btn-generate-doc-script").addEventListener("click", async () => {
    await runDocOrMarkdownScriptGen({
      mode: state.docGenMode,
      ttsProfile: $("doc-tts-select").value || "draft",
      aspectRatio: ctrls.draftAspect.getValue(),
      theme: state.project?.launch_config?.theme || "",
      style: state.directorStyle,
      brief: $("draft-brief").value.trim(),
      btnEl: $("btn-generate-doc-script"),
      defaultText: state.docGenMode === "ai" ? "一键 AI 智能导演生成 →" : "按免费规则快速生成分镜 →",
    });
  });

  $("btn-create-blank-script").addEventListener("click", async () => {
    if (!state.activeSlug) return;
    const lc = state.project?.launch_config || {};
    const resolvedTheme = lc.theme && lc.theme !== "auto" ? lc.theme : "tech-dark";
    state.script = {
      meta: {
        title: state.activeSlug,
        subtitle: "",
        aspect_ratio: lc.aspect_ratio === "9:16" ? "9:16" : "16:9",
        fps: 30,
        theme: resolvedTheme,
        bgm: lc.bgm || "none",
        sfx: Boolean(lc.sfx),
        tts: { profile: preferredDefaultVoice(), provider: "", voice: "", resource_id: "", speed: 1.0 },
        pacing: { scene_lead_in_ms: 250, inter_line_ms: 180, scene_tail_out_ms: 350 },
      },
      scenes: [
        {
          id: "s01",
          template: "hero",
          tag: "OPENING",
          title: state.activeSlug,
          subtitle: "点击中间表单直接修改标题与口播台词",
          beats: [{ id: "b01", lines: [{ text: "欢迎来到视频录制工厂。", tts_text: "" }] }],
        },
      ],
    };
    try {
      await saveCurrentScript(true);
      switchStage("script");
      showToast("已创建空白分镜脚本并进入「2. 讲稿与重点」。", "ok");
    } catch (err) {
      showToast(err.message, "err");
    }
  });

  // Stage 2: Collapsible Stage Settings Drawer
  $("btn-toggle-stage-settings").addEventListener("click", () => {
    state.stageSettingsOpen = !state.stageSettingsOpen;
    $("editor-settings-drawer").hidden = !state.stageSettingsOpen;
    $("btn-toggle-stage-settings").setAttribute("aria-expanded", String(state.stageSettingsOpen));
    $("btn-toggle-stage-settings").textContent = state.stageSettingsOpen ? "画面与切页设置 ▴" : "画面与切页设置 ▾";
  });

  $("meta-title").addEventListener("input", (e) => {
    state.script.meta.title = e.target.value;
    markDirty();
  });
  $("meta-transition").addEventListener("change", (e) => {
    state.script.meta.transition = e.target.value;
    markDirty();
    refreshPreview();
    if (state.activeSceneIdx > 0) preview.playTransitionPreview();
  });
  $("meta-transition-ms").addEventListener("input", (e) => {
    const v = Number(e.target.value);
    if (!Number.isNaN(v)) {
      state.script.meta.transition_ms = Math.max(0, Math.min(1500, Math.round(v)));
      markDirty();
      refreshPreview();
    }
  });
  $("meta-bgm")?.addEventListener("change", (e) => {
    if (!state.script) return;
    state.script.meta.bgm = e.target.value;
    if ($("build-bgm-select")) $("build-bgm-select").value = e.target.value;
    markDirty();
  });
  $("meta-sfx")?.addEventListener("change", (e) => {
    if (!state.script) return;
    state.script.meta.sfx = Boolean(e.target.checked);
    if ($("build-sfx-toggle")) $("build-sfx-toggle").checked = Boolean(e.target.checked);
    markDirty();
  });
  $("build-bgm-select")?.addEventListener("change", (e) => {
    if (!state.script) return;
    state.script.meta.bgm = e.target.value;
    if ($("meta-bgm")) $("meta-bgm").value = e.target.value;
    markDirty();
  });
  $("build-sfx-toggle")?.addEventListener("change", (e) => {
    if (!state.script) return;
    state.script.meta.sfx = Boolean(e.target.checked);
    if ($("meta-sfx")) $("meta-sfx").checked = Boolean(e.target.checked);
    markDirty();
  });

  $("btn-highlight-only").addEventListener("click", () => {
    runPptNarration({ notesPolicy: "highlight_only" });
  });

  $("scene-search-input").addEventListener("input", (e) => {
    state.sceneSearch = e.target.value;
    renderSceneOutline();
  });

  $("btn-add-scene").addEventListener("click", () => {
    if (!state.script) return;
    const newId = nextUniqueSceneId();
    state.script.scenes.push({
      id: newId,
      template: "bullets",
      title: `新分镜 ${newId}`,
      items: [{ title: "核心要点", detail: "在此填写补充说明", badge: "01", value: "" }],
      beats: [{ id: "b01", reveal_index: 0, lines: [{ text: "这里是新分镜的口播内容。", tts_text: "" }] }],
    });
    state.activeSceneIdx = state.script.scenes.length - 1;
    state.activeBeatIdx = 0;
    state.activeLineIdx = 0;
    markDirty();
    renderSceneOutline();
    renderSceneForm();
    refreshPreview();
  });

  $("yaml-textarea").addEventListener("input", () => markDirty());
  $("btn-save-script").addEventListener("click", () => saveCurrentScript(false).catch((e) => showToast(e.message, "err")));
  $("btn-confirm-script").addEventListener("click", () => confirmProjectStage("script", "voice"));

  $("btn-spotlight-clear").addEventListener("click", () => {
    const beat = state.script?.scenes?.[state.activeSceneIdx]?.beats?.[state.activeBeatIdx];
    if (!beat || !beat.spotlight) return;
    beat.spotlight = null;
    markDirty();
    renderSceneForm();
    refreshPreview();
  });

  $("btn-preview-scene-audio").addEventListener("click", () => triggerSceneAudioPreview("editor"));

  // Stage 3: Voice & Audition controls
  $("voice-tts-profile").addEventListener("change", (e) => {
    if (!state.script) return;
    state.script.meta.tts.profile = e.target.value;
    state.script.meta.tts.provider = "";
    markDirty();
    renderVoiceStagePanel();
  });

  const syncSpeed = (rawVal) => {
    if (!state.script) return;
    const v = Math.max(0.7, Math.min(1.4, Number(rawVal)));
    if (Number.isNaN(v)) return;
    state.script.meta.tts.speed = Number(v.toFixed(2));
    $("voice-tts-speed").value = state.script.meta.tts.speed;
    $("voice-tts-speed-range").value = state.script.meta.tts.speed;
    $("voice-gate-summary").textContent = `当前配音：${state.script.meta.tts.profile || "draft"} · 语速 ${state.script.meta.tts.speed.toFixed(2)}x`;
    markDirty();
  };
  $("voice-tts-speed").addEventListener("input", (e) => syncSpeed(e.target.value));
  $("voice-tts-speed-range").addEventListener("input", (e) => syncSpeed(e.target.value));

  $("btn-voice-preview-audio").addEventListener("click", () => triggerSceneAudioPreview("voice"));
  $("btn-confirm-voice").addEventListener("click", () => confirmProjectStage("voice", "build"));

  // Stage 4: Build & Delivery
  $("btn-cancel-build").addEventListener("click", async () => {
    if (!state.currentBuildJobId) return;
    try {
      const job = await api(`/api/jobs/${encodeURIComponent(state.currentBuildJobId)}/cancel`, { method: "POST" });
      renderBuildJobState(job);
      showToast("已发送取消请求，等待当前步骤安全退出。", "warn");
    } catch (err) {
      showToast(err.message, "err");
    }
  });

  $("btn-start-build").addEventListener("click", async () => {
    if (!state.activeSlug) return;
    const ss = getStageState(state.project);
    if (!ss.can_build) {
      showToast("请先完成并确认「3. 配音与试听」后再开始录制。", "warn");
      return;
    }
    try {
      if (state.dirty) await saveCurrentScript(true);
      const job = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/build`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          tts: $("build-tts-select").value,
          aspect: ctrls.buildAspect.getValue(),
          skip_clean: $("build-skip-clean").checked,
        }),
      });
      renderBuildJobState(job);
      attachBuildStream(job.id, job.logs || []);
    } catch (err) {
      const msg = String(err?.message || "录制启动失败");
      const isGateError = msg.includes("阶段") || msg.includes("前置") || msg.includes("确认");
      showToast(msg, isGateError ? "warn" : "err");
      if (isGateError && state.activeSlug) {
        api(`/api/projects/${encodeURIComponent(state.activeSlug)}`)
          .then((detail) => {
            state.project = detail;
            renderStageGateBar();
          })
          .catch(() => {});
      }
    }
  });

  // View 3: Project-Grouped Task Queue & Slide-over Drill-Down Drawer
  $("btn-refresh-tasks").addEventListener("click", () => loadTasks().catch((e) => showToast(e.message, "err")));
  $("task-kind-filter").addEventListener("change", (e) => {
    state.taskKindFilter = e.target.value;
    loadTasks().catch((err) => showToast(err.message, "err"));
  });
  $("task-project-filter").addEventListener("change", (e) => {
    state.taskProjectFilter = e.target.value;
    loadTasks().catch((err) => showToast(err.message, "err"));
  });
  let taskSearchTimer = null;
  $("task-project-search").addEventListener("input", (e) => {
    state.taskProjectSearch = e.target.value;
    clearTimeout(taskSearchTimer);
    taskSearchTimer = setTimeout(() => loadTasks().catch(() => {}), 220);
  });
  $("btn-close-task-drawer").addEventListener("click", closeTaskDetailDrawer);
  $("task-detail-backdrop").addEventListener("click", closeTaskDetailDrawer);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && state.taskDrawerOpen) closeTaskDetailDrawer();
  });
  $("btn-task-cancel-detail").addEventListener("click", () => {
    if (state.selectedTaskId) cancelTaskById(state.selectedTaskId);
  });
  $("btn-task-open-project").addEventListener("click", () => {
    const task = state.tasks.find((t) => t.id === state.selectedTaskId);
    if (task?.slug) {
      closeTaskDetailDrawer();
      openProjectWorkspace(task.slug);
    }
  });

  // View 4: Voices Library & Clone Modal
  $("btn-open-clone-modal").addEventListener("click", () => $("clone-voice-dialog").showModal());
  $("btn-cancel-clone-modal").addEventListener("click", () => $("clone-voice-dialog").close());
  $("clone-voice-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const file = $("clone-audio-input").files?.[0];
    if (!file) return showToast("请选择个人录音样本文件", "warn");
    const btn = $("btn-submit-clone");
    btn.disabled = true;
    btn.textContent = "上传并复刻中...";
    try {
      const fd = new FormData();
      fd.append("audio", file);
      fd.append("alias", $("clone-alias").value.trim() || "my-voice");
      if (state.cloneMode === "custom") {
        fd.append("custom_id", $("clone-custom-id").value.trim());
      } else {
        fd.append("speaker_id", $("clone-speaker-id").value.trim());
      }
      fd.append("text", $("clone-ref-text").value.trim());
      const res = await api("/api/voices/clone", { method: "POST", body: fd });
      $("clone-voice-dialog").close();
      await loadVoicesAndSettings();
      const entry = res.entry;
      showToast(
        entry.is_postpaid_custom && !entry.confirmed_for_production
          ? `音色 ${entry.alias} 复刻成功！点击卡片试听，满意后再点「确认激活」。`
          : `音色 ${entry.alias} 复刻成功并可立即使用！`,
        "ok"
      );
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "上传并开始声音复刻";
    }
  });

  // View 5: Skills Upload-Only & Read-Only Inspection
  $("btn-refresh-skills").addEventListener("click", () => loadSkills().catch((e) => showToast(e.message, "err")));
  $("btn-open-upload-skill").addEventListener("click", () => $("upload-skill-dialog").showModal());
  $("btn-cancel-upload-skill").addEventListener("click", () => $("upload-skill-dialog").close());
  $("upload-skill-form").addEventListener("submit", submitUploadSkillForm);
  $("btn-delete-skill").addEventListener("click", deleteActiveCustomSkill);

  // View 6: Model Config Master-Detail
  document.querySelectorAll(".provider-nav-card[data-provider]").forEach((btn) => {
    btn.addEventListener("click", () => selectModelProvider(btn.dataset.provider));
  });

  $("set-volc-speaker-preset").addEventListener("change", (e) => {
    const val = e.target.value;
    const isCustom = val === "__custom__";
    $("volc-custom-speaker-wrap").hidden = !isCustom;
    if (!isCustom) {
      $("set-volc-speaker").value = val;
      if (val.endsWith("_v3_uranus_bigtts")) {
        state.volcResourceId = "seed-tts-3.0";
        ctrls.volcResource.setValue("seed-tts-3.0");
      } else if (val.endsWith("_uranus_bigtts")) {
        state.volcResourceId = "seed-tts-2.0";
        ctrls.volcResource.setValue("seed-tts-2.0");
      }
    }
  });

  $("set-qwen-tts-model").addEventListener("change", (e) => {
    const m = e.target.value;
    $("qwen-instruction-wrap").style.opacity = m.includes("instruct") ? "1" : "0.72";
    const voiceSel = $("set-qwen-tts-voice");
    if (m.startsWith("cosyvoice") && !voiceSel.value.startsWith("long")) {
      const match = (state.qwenPresets || []).find((p) => p.model.startsWith("cosyvoice"));
      if (match) voiceSel.value = match.voice;
    } else if (!m.startsWith("cosyvoice") && voiceSel.value.startsWith("long")) {
      const match = (state.qwenPresets || []).find((p) => !p.model.startsWith("cosyvoice"));
      if (match) voiceSel.value = match.voice;
    }
  });

  $("btn-test-volc-key").addEventListener("click", async () => {
    const btn = $("btn-test-volc-key");
    const out = $("volc-key-probe-result");
    btn.disabled = true;
    btn.textContent = "测试中...";
    try {
      const res = await api("/api/voices/test-key", { method: "POST" });
      const cOk = res.clone_2_0?.granted;
      const o2Ok = res.official_2_0?.granted;
      const o3Ok = res.official_3_0?.granted;
      out.innerHTML = `
        <span class="badge ${cOk ? "badge-ok" : "badge-warn"}">复刻 2.0：${cOk ? "可用 ✓" : "未开通"}</span>
        <span class="badge ${o2Ok ? "badge-ok" : "badge-warn"}">合成 2.0：${o2Ok ? "可用 ✓" : "未开通"}</span>
        <span class="badge ${o3Ok ? "badge-ok" : "badge-warn"}">合成 3.0：${o3Ok ? "可用 ✓" : "未开通"}</span>
      `;
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "测试连通";
    }
  });

  $("btn-test-qwen-key").addEventListener("click", async () => {
    const btn = $("btn-test-qwen-key");
    const out = $("qwen-key-probe-result");
    const rawKey = $("set-dashscope-api-key").value.trim();
    btn.disabled = true;
    btn.textContent = "测试中...";
    try {
      const payload = {
        model: $("set-qwen-tts-model").value,
        voice: $("set-qwen-tts-voice").value,
        ...(rawKey ? { api_key: rawKey } : {}),
      };
      const res = await api("/api/voices/test-qwen", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const srcNote = res.key_source ? `（凭据来源：${res.key_source}）` : "";
      const saveHint = res.granted && rawKey ? " 请点击「保存配置」写入 .env。" : "";
      out.innerHTML = `
        <span class="badge ${res.granted ? "badge-ok" : "badge-err"}">${res.granted ? "千问语音连通 ✓" : `连通失败 (${res.status || "ERR"})`}</span>
        <span class="muted">${esc(`${res.message || ""}${srcNote}${saveHint}`)}</span>
      `;
    } catch (err) {
      out.innerHTML = `<span class="badge badge-err">测试失败</span> <span class="muted">${esc(err.message)}</span>`;
    } finally {
      btn.disabled = false;
      btn.textContent = "测试连通";
    }
  });

  $("btn-save-settings").addEventListener("click", async () => {
    const presetVal = $("set-volc-speaker-preset").value;
    const chosenSpeaker = presetVal === "__custom__" ? $("set-volc-speaker").value.trim() : presetVal;
    const values = {
      VOLC_API_KEY: $("set-volc-api-key").value,
      VOLC_RESOURCE_ID: state.volcResourceId,
      VOLC_DEFAULT_SPEAKER: chosenSpeaker,
      VOLC_CLONE_SPEAKER_ID: $("set-volc-clone-speaker").value,
      VOLC_APP_ID: $("set-volc-app-id").value,
      VOLC_ACCESS_KEY: $("set-volc-access-key").value,
      VOLC_CLONE_RESOURCE_ID: $("set-volc-clone-res").value,
      DASHSCOPE_API_KEY: $("set-dashscope-api-key").value,
      QWEN_TTS_MODEL: $("set-qwen-tts-model").value,
      QWEN_TTS_VOICE: $("set-qwen-tts-voice").value,
      QWEN_TTS_INSTRUCTION: $("set-qwen-tts-instruction").value,
      EDGE_DEFAULT_VOICE: $("set-edge-voice").value,
      LLM_MODE: state.llmMode,
      LLM_API_KEY: $("set-llm-api-key").value,
      LLM_BASE_URL: $("set-llm-base-url").value,
      LLM_MODEL: $("set-llm-model").value,
    };
    try {
      await api("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ values }),
      });
      await loadVoicesAndSettings();
      showToast("当前模型配置已安全保存至本地 .env。", "ok");
    } catch (err) {
      showToast(err.message, "err");
    }
  });
}

initStaticControls();
bindEvents();
loadBootstrap().catch((err) => showToast(`初始化失败：${err.message}`, "err"));
