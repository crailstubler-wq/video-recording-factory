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
  ["comparison", "双栏对比 (comparison)"],
  ["quote_code", "金句 / 代码 (quote_code)"],
  ["summary", "指标总结 (summary)"],
];

const THEME_OPTIONS = [
  { value: "tech-dark", label: "深色科技", swatch: "#0f172a" },
  { value: "biz-light", label: "浅色商务", swatch: "#e2e8f0" },
  { value: "warm-paper", label: "暖色纸感", swatch: "#f5e6cc" },
];

const STYLE_OPTIONS = [
  { value: "lecture", label: "自然讲课" },
  { value: "brief", label: "紧凑汇报" },
  { value: "podcast", label: "轻松播客" },
];

const state = {
  status: null,
  projects: [],
  voices: { builtins: [], cloned: [] },
  settings: {},
  activeSlug: null,
  project: null,
  script: null,
  activeTab: "ingest",
  activeSceneIdx: 0,
  activeBeatIdx: 0,
  activeLineIdx: 0,
  sceneSearch: "",
  unlockPptAdvanced: false,
  yamlMode: false,
  dirty: false,
  pptFiles: [],
  docGenMode: "ai",
  directorStyle: "lecture",
  polishStyle: "lecture",
  previewBurnSubs: true,
  playbackVariant: "burned",
  cloneMode: "custom",
  volcResourceId: "seed-tts-2.0",
  llmMode: "bl_cli",
  currentJobId: null,
  eventSource: null,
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

function markDirty(flag = true) {
  state.dirty = flag;
  $("btn-save-script").textContent = flag ? "保存脚本 *" : "保存脚本";
}

function stopSceneAudioPreview() {
  preview.stopAudio(true);
  const btn = $("btn-preview-scene-audio");
  if (btn) {
    btn.disabled = false;
    btn.textContent = "▶ 试听本页";
  }
  const fill = $("audio-progress-fill");
  if (fill) fill.style.width = "0%";
  const label = $("audio-time-label");
  if (label) label.textContent = "0.0s / 0.0s";
}

function switchTab(tabName) {
  stopSceneAudioPreview();
  state.activeTab = tabName;
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    const active = btn.dataset.tab === tabName;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", String(active));
  });
  document.querySelectorAll(".tab-panel").forEach((panel) => {
    panel.classList.toggle("is-active", panel.id === `tab-${tabName}`);
  });
  if (tabName === "editor") {
    requestAnimationFrame(() => refreshPreview());
  }
}

function initStaticControls() {
  // Tab 1: Document generation controls (C1, C2 + AI/Rule mode)
  ctrls.docGenMode = createSegmentedControl($("ctrl-doc-gen-mode"), {
    label: "分镜生成方式",
    value: state.docGenMode,
    options: [
      { value: "ai", label: "AI 智能编导" },
      { value: "rule", label: "免费规则快拆" },
    ],
    onChange(val) {
      state.docGenMode = val;
      syncDocGenModeUI();
    },
  });

  ctrls.draftAspect = createSegmentedControl($("ctrl-draft-aspect"), {
    label: "目标画幅",
    value: "16:9",
    options: [
      { value: "16:9", label: "16:9 横屏" },
      { value: "9:16", label: "9:16 竖屏" },
    ],
  });

  ctrls.draftTheme = createSegmentedControl($("ctrl-draft-theme"), {
    label: "视觉主题",
    value: "tech-dark",
    options: THEME_OPTIONS,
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

  // Tab 2: Editor toolbar controls (C3, C4, B5, B2, A1, A2)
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
    primaryLabel: "AI 润色本页",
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
          label: "AI 润色全片讲稿",
          hint: "分批优化全部页面的口语表达，保留画面结构",
          disabled: !aiAvailable,
          disabledReason: "未启用 AI 服务，请先在「声音与设置」开启",
          onSelect: () => runPolish(""),
        },
      ];
      if (isPpt) {
        list.push(
          {
            label: "为无备注 PPT 自动写课程讲稿",
            hint: "保留你原有备注不动，基于图表/文字生成讲稿并自动聚光",
            disabled: !aiAvailable,
            disabledReason: "未启用 AI 服务，请先在「声音与设置」开启",
            onSelect: () => runPptNarration({ notesPolicy: "preserve_notes" }),
          },
          {
            label: "全部 PPT 按课程口吻重写（含备注）",
            hint: "统一重整全套课件的讲课节奏与自动聚光区",
            disabled: !aiAvailable,
            disabledReason: "未启用 AI 服务，请先在「声音与设置」开启",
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
        const actionMsg = nextYaml
          ? "你有未保存的可视化修改，切到 YAML 前请先点击「保存脚本」同步最新内容。"
          : "你有未保存的 YAML 修改，切回可视化前请先点击「保存脚本」校验并同步。";
        showToast(actionMsg, "warn");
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

  // Tab 3: Build & Playback controls (C6, B3)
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

  // Tab 4: Volcengine official resource ID segmented control (3.0 / 2.0)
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

  // Tab 4: Voice Clone billing mode Radio Group (D1)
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
}

function syncDocGenModeUI() {
  const isAI = state.docGenMode === "ai";
  const aiAvailable = state.status?.polish?.backend !== "none";
  $("ai-director-options").hidden = !isAI;
  $("ai-director-unavailable-hint").hidden = !isAI || aiAvailable;
  const btn = $("btn-generate-doc-script");
  btn.textContent = isAI ? "AI 智能编导生成分镜" : "按免费规则生成初稿";
  btn.disabled = isAI && !aiAvailable;
  btn.title = btn.disabled ? "当前未启用 AI 服务，可切换为「免费规则快拆」或前往设置开启 AI" : "";
}

function preferredDefaultVoice() {
  const readyClone = (state.voices.cloned || []).find((c) => c.confirmed_for_production);
  if (readyClone) return readyClone.alias;
  const pro = (state.voices.builtins || []).find((b) => b.profile === "pro" && b.configured);
  if (pro) return "pro";
  return "draft";
}

function populateVoiceSelects() {
  const options = [];
  const seenSpeakers = new Set();
  for (const c of state.voices.cloned || []) {
    seenSpeakers.add(c.speaker_id);
    const name = c.alias === "my-voice" ? "我的复刻声音" : `复刻声音 · ${c.alias}`;
    const suffix = c.is_postpaid_custom && !c.confirmed_for_production ? "（待确认激活）" : `（${c.speaker_id}）`;
    options.push({ value: c.alias, label: `${name}${suffix}` });
  }
  for (const b of state.voices.builtins || []) {
    if (b.profile === "pro" && seenSpeakers.has(b.voice)) continue;
    options.push({ value: b.profile, label: b.label });
  }

  const defaultChoice = preferredDefaultVoice();
  const fill = (sel, includeEmpty = false) => {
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
  fill($("doc-tts-select"), false);
  fill($("meta-tts-profile"), false);
  fill($("build-tts-select"), true);
}

function renderEnvStatus() {
  const s = state.status;
  if (!s) return;
  const backend = s.polish?.backend || "none";
  const polishLabel =
    backend === "openai_compat"
      ? `AI 已就绪 (${s.polish.model})`
      : backend === "bl_cli"
      ? "AI 已就绪 (本机 bl)"
      : "AI 未启用";

  $("env-badges").innerHTML = `
    <span class="badge ${s.ffmpeg ? "badge-ok" : "badge-err"}">FFmpeg ${s.ffmpeg ? "✓" : "✗"}</span>
    <span class="badge ${s.chrome ? "badge-ok" : "badge-warn"}">Chrome ${s.chrome ? "✓" : "回退"}</span>
    <span class="badge ${backend !== "none" ? "badge-accent" : ""}">${esc(polishLabel)}</span>
  `;

  $("settings-polish-status").textContent = polishLabel;
  $("settings-polish-status").className = `badge ${backend !== "none" ? "badge-ok" : ""}`;

  // PPT fidelity status banner in Tab 1
  const hint = $("ppt-fidelity-hint");
  if (s.libreoffice) {
    hint.className = "callout callout-ok";
    hint.textContent = "本机已检测到 LibreOffice：直接拖入 .pptx 即可高清原版还原，无需手动导 PDF。";
  } else {
    hint.className = "callout callout-info";
    hint.textContent =
      "本机未安装 LibreOffice：单独上传 .pptx 会使用浏览器简化重绘；如需 100% 保持原版排版与图表，建议在 WPS/PowerPoint 中「另存为 PDF」后直接上传 PDF（或与同名 .pptx 一起拖入）。";
  }

  ctrls.polishSplit?.setDisabled(backend === "none", "未启用 AI 服务，请前往「声音与设置」开启");
  syncDocGenModeUI();
}

function renderProjectList() {
  const ul = $("project-list");
  if (!state.projects.length) {
    ul.innerHTML = `<li class="muted" style="padding:8px 4px;">暂无任务，上方输入名称即可新建。</li>`;
    return;
  }
  ul.innerHTML = "";
  for (const p of state.projects) {
    const li = document.createElement("li");
    const row = document.createElement("div");
    row.className = `project-row-wrap ${p.slug === state.activeSlug ? "is-active" : ""}`;

    const dotCls = p.qa_passed === true ? "dot-ok" : p.qa_passed === false ? "dot-err" : p.has_script ? "dot-ready" : "";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "project-item";
    btn.dataset.slug = p.slug;
    btn.innerHTML = `
      <div class="project-item-row">
        <span class="project-item-title">${esc(p.title || p.slug)}</span>
        <span class="status-dot ${dotCls}" title="${p.has_video ? "已有成片" : p.has_script ? "已备分镜" : "空项目"}"></span>
      </div>
      <div class="project-item-meta">${esc(p.slug)} · ${p.scene_count}页 · ${esc(p.aspect_ratio)}</div>
    `;
    btn.addEventListener("click", () => selectProject(p.slug));

    const menuHost = document.createElement("div");
    createDropdownMenuButton(menuHost, {
      label: "…",
      ariaLabel: `任务 ${p.slug} 更多操作`,
      align: "right",
      className: "btn btn-ghost btn-sm",
      items: () => [
        {
          label: "删除此任务",
          hint: "删除该任务的素材、脚本和已生成文件",
          danger: true,
          onSelect: () => deleteProjectWithConfirm(p.slug),
        },
      ],
    });

    row.appendChild(btn);
    row.appendChild(menuHost);
    li.appendChild(row);
    ul.appendChild(li);
  }
}

async function deleteProjectWithConfirm(slug) {
  const ok = await confirmDialog({
    title: `删除任务「${slug}」？`,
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
      stopSceneAudioPreview();
      state.activeSlug = null;
      state.project = null;
      state.script = null;
      if (state.projects.length) {
        await selectProject(state.projects[0].slug);
      } else {
        renderProjectList();
        renderProjectWorkspace();
      }
    } else {
      renderProjectList();
    }
    showToast(`已删除任务：${slug}`, "ok");
  } catch (err) {
    showToast(err.message, "err");
  }
}

async function loadBootstrap() {
  const [status, projData, voicesData, settingsData] = await Promise.all([
    api("/api/status"),
    api("/api/projects"),
    api("/api/voices"),
    api("/api/settings"),
  ]);
  state.status = status;
  state.projects = projData.projects || [];
  state.voices = voicesData;
  state.settings = settingsData.settings || {};

  renderEnvStatus();
  populateVoiceSelects();
  renderProjectList();
  renderVoicesTab();
  renderSettingsPanel();

  if (state.activeSlug && state.projects.some((p) => p.slug === state.activeSlug)) {
    await selectProject(state.activeSlug);
  } else if (state.projects.length && !state.activeSlug) {
    await selectProject(state.projects[0].slug);
  } else {
    renderProjectWorkspace();
  }
}

async function selectProject(slug) {
  stopSceneAudioPreview();
  state.activeSlug = slug;
  state.project = await api(`/api/projects/${encodeURIComponent(slug)}`);
  state.script = state.project.script ? structuredClone(state.project.script) : null;
  state.activeSceneIdx = 0;
  state.activeBeatIdx = 0;
  state.activeLineIdx = 0;
  state.sceneSearch = "";
  state.unlockPptAdvanced = false;
  state.yamlMode = false;
  $("scene-search-input").value = "";
  ctrls.editorView.setValue("visual");
  markDirty(false);
  renderProjectList();
  renderProjectWorkspace();

  if (state.project.latest_job?.status === "running") {
    attachJobStream(state.project.latest_job.id);
  }
}

function renderEditorViewMode() {
  $("visual-editor-wrap").hidden = state.yamlMode;
  $("yaml-editor-wrap").hidden = !state.yamlMode;
  ctrls.editorView.setValue(state.yamlMode ? "yaml" : "visual");
}

function renderProjectWorkspace() {
  const p = state.project;
  if (!p) {
    $("active-project-title").textContent = "未选择任务";
    $("active-project-meta").textContent = "请在左侧新建或选择一个视频任务";
    $("ingest-empty").hidden = false;
    $("ingest-content").hidden = true;
    $("editor-empty").hidden = false;
    $("editor-content").hidden = true;
    $("build-empty").hidden = false;
    $("build-content").hidden = true;
    return;
  }

  const modeTag = p.is_ppt_deck ? "PPT 原画讲解模式" : "动态图文模式";
  $("active-project-title").textContent = state.script?.meta?.title || p.slug;
  $("active-project-meta").textContent = `projects/${p.slug} · ${state.script ? `${modeTag} · ${state.script.scenes.length} 页` : "待导入素材"}`;

  // Tab 1: Ingest
  $("ingest-empty").hidden = true;
  $("ingest-content").hidden = false;
  $("inputs-count").textContent = `${p.inputs.length} 个文件`;
  $("inputs-file-list").innerHTML = p.inputs.length
    ? p.inputs
        .map(
          (f) => `<li class="asset-row"><span>${esc(f.name)}</span><span class="mono muted">${(f.size / 1024).toFixed(1)} KB</span></li>`
        )
        .join("")
    : `<li class="muted">inputs/ 目录暂无文件</li>`;
  $("ingested-context-view").textContent = p.ingested_context || "暂无解析摘要，上传素材后自动生成。";

  // Tab 2: Editor
  const hasScript = Boolean(state.script);
  $("editor-empty").hidden = hasScript;
  $("editor-content").hidden = !hasScript;
  if (hasScript) {
    syncMetaControls();
    $("yaml-textarea").value = p.script_yaml || "";
    renderEditorViewMode();
    $("outline-footer").hidden = Boolean(p.is_ppt_deck && !state.unlockPptAdvanced);
    renderSceneOutline();
    renderSceneForm();
    refreshPreview();
  }

  // Tab 3: Build & Delivery
  $("build-empty").hidden = !hasScript;
  $("build-content").hidden = !hasScript;
  renderDeliverySection();
  if (p.latest_job) {
    renderJobState(p.latest_job);
  } else {
    state.currentJobId = null;
    $("job-status-badge").textContent = "就绪";
    $("job-status-badge").className = "badge";
    $("build-log-box").textContent = "点击「开始录制视频」启动四阶段流水线...";
    $("btn-start-build").disabled = false;
    $("btn-cancel-build").hidden = true;
    resetStepper();
  }
}

function syncMetaControls() {
  const meta = state.script.meta;
  $("meta-title").value = meta.title || "";
  ctrls.metaAspect.setValue(meta.aspect_ratio || "16:9");
  ctrls.metaTheme.setValue(meta.theme || "tech-dark");
  $("meta-tts-speed").value = meta.tts?.speed ?? 1.0;
  $("meta-transition").value = meta.transition || "fade";
  $("meta-transition-ms").value = meta.transition_ms ?? 420;
  const sel = $("meta-tts-profile");
  const profile = meta.tts?.profile || "draft";
  if (![...sel.options].some((o) => o.value === profile)) {
    const opt = document.createElement("option");
    opt.value = profile;
    opt.textContent = profile;
    sel.appendChild(opt);
  }
  sel.value = profile;
}

function renderSceneOutline() {
  const scenes = state.script?.scenes || [];
  if (state.activeSceneIdx >= scenes.length) state.activeSceneIdx = Math.max(0, scenes.length - 1);
  const query = state.sceneSearch.trim().toLowerCase();
  const listEl = $("scene-outline-list");

  const filtered = scenes
    .map((sc, idx) => ({ sc, idx }))
    .filter(({ sc, idx }) => {
      if (!query) return true;
      const hay = `${sc.id} ${idx + 1} ${sc.title || ""} ${sc.template}`.toLowerCase();
      return hay.includes(query);
    });

  if (!filtered.length) {
    listEl.innerHTML = `<div class="outline-empty">没有匹配「${esc(state.sceneSearch.trim())}」的分镜</div>`;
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
            <span>${esc(sc.id)} · ${isSlide ? "PPT" : esc(sc.template)}</span>
            <span>${lineCount} 句</span>
          </div>
          <div class="outline-item-title">${esc(sc.title || `第 ${idx + 1} 页`)}</div>
        </button>`;
    })
    .join("");

  listEl.querySelectorAll(".outline-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      stopSceneAudioPreview();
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
    const hasSlideVideo = Boolean(sc.slide_video);
    const slideVideoName = hasSlideVideo ? sc.slide_video.split("/").pop() : "";
    const stepCount = (sc.beats || []).filter((b) => b.slide_image).length;

    headerExtraHtml = `
      ${approxNotice}
      <div class="callout callout-info" style="margin-bottom:0;">
        <div>
          <strong>原版 PPT 画布已锁定</strong> ${sourceBadge}
          ${stepCount > 1 ? `<span class="badge badge-accent" style="margin-left:6px;">已自动展开 ${stepCount} 步点击动画</span>` : ""}
          <div class="muted" style="margin-top:2px;">${esc(summaryText)}</div>
        </div>
        <div class="btn-group">
          <button type="button" class="btn btn-secondary btn-sm" id="btn-ppt-narrate-scene" ${!aiAvailable ? "disabled title='请先在声音与设置开启 AI'" : ""}>生成本页课程讲稿</button>
          ${
            pm && pm.missing_notes_slides > 0
              ? `<button type="button" class="btn btn-primary btn-sm" id="btn-ppt-narrate-missing" ${!aiAvailable ? "disabled title='请先在声音与设置开启 AI'" : ""}>补全 ${pm.missing_notes_slides} 页无备注讲稿</button>`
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
      <div class="form-grid-2" style="align-items:end;">
        <label class="field-stack">
          <span>本页入场切换样式</span>
          <div style="display:flex;gap:8px;align-items:center;">
            <select data-sc-field="transition" style="flex:1;">${transitionOptsHtml}</select>
            <button type="button" class="btn btn-ghost btn-sm" id="btn-preview-transition" ${state.activeSceneIdx === 0 ? "disabled title='第 1 页无上一页可预览切换'" : ""}>▶ 预览切换</button>
          </div>
        </label>
        <div class="field-stack">
          <span>原版复杂动画视频底画（选填，Morph / 复杂动效兜底）</span>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
            <input type="file" id="input-slide-video" accept=".mp4,.mov,.webm,.m4v" hidden />
            <button type="button" class="btn btn-secondary btn-sm" id="btn-upload-slide-video">${hasSlideVideo ? "更换动画视频" : "上传本页 .mp4/.mov"}</button>
            ${
              hasSlideVideo
                ? `<span class="badge badge-ok" title="${esc(sc.slide_video)}">已绑定：${esc(slideVideoName)}</span>
                   <button type="button" class="btn btn-ghost btn-sm" id="btn-clear-slide-video">恢复静态原图</button>`
                : `<span class="muted" style="font-size:12px;">播完自动定格到本页讲完</span>`
            }
          </div>
        </div>
      </div>`;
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
          <span class="control-label">PPT 防遮挡构图</span>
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
          <span>代码片段（选填，填代码时切换为代码走读版式）</span>
          <textarea data-sc-field="code" rows="4" class="mono">${esc(sc.code)}</textarea>
        </label>`;
    } else if (sc.template === "comparison") {
      templateFieldsHtml = `
        <div class="form-grid-2">
          <label class="field-stack"><span>左栏标题</span><input data-sc-field="left_title" type="text" value="${esc(sc.left_title)}" /></label>
          <label class="field-stack"><span>右栏标题</span><input data-sc-field="right_title" type="text" value="${esc(sc.right_title)}" /></label>
        </div>`;
    }

    const showItems = ["bullets", "split_media", "flow", "summary"].includes(sc.template);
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
              <input type="text" data-item-idx="${idx}" data-item-field="title" placeholder="要点标题" value="${esc(it.title)}" />
              <div style="display:flex;gap:6px;">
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
      const stepTag = b.slide_image
        ? `<span class="badge badge-accent" style="margin-left:6px;">动画步骤 ${bi + 1}/${sc.beats.length}</span>`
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

    ${headerExtraHtml}
    ${bodyFieldsHtml}

    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
      <span style="font-size:13px;font-weight:700;">本页口播讲稿与同步字幕</span>
      <button type="button" class="btn btn-ghost btn-sm" id="btn-add-beat">+ 新增节拍 Beat</button>
    </div>
    ${beatsHtml}
  `;

  // Mount scene card "…" dropdown menu (B4)
  createDropdownMenuButton(container.querySelector("#ctrl-scene-more-menu"), {
    label: "…",
    ariaLabel: "当前分镜更多操作",
    items: () => [
      {
        label: "上移此页",
        disabled: state.activeSceneIdx === 0,
        disabledReason: "已经是第一页",
        onSelect: () => moveScene(-1),
      },
      {
        label: "下移此页",
        disabled: state.activeSceneIdx === scenes.length - 1,
        disabledReason: "已经是最后一页",
        onSelect: () => moveScene(1),
      },
      {
        label: "复制此页",
        hint: "在当前页后生成副本",
        onSelect: () => duplicateActiveScene(),
      },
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

  // Mount PPT framing Radio Group (C7 — default: full-screen overlay, safe-band optional)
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
          description: "原版 PPT 100% 全屏铺满画布，底部字幕悬浮叠在画面下方，视觉最饱满大气。",
        },
        {
          value: "safe",
          title: "安全防遮挡构图（可选）",
          description: "上方 88% 完整展示原版 PPT 画面，底部 12% 留给独立字幕带，适合底部有密集页脚文字的课件。",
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
    showToast(`已将全部 ${count} 页 PPT 设为「${mode === "full" ? "全屏铺满叠加字幕" : "安全防遮挡构图"}」（记得点保存）。`, "ok");
  });

  // Mount split_media side Segmented Control (C5)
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
  container.querySelector("#btn-ppt-narrate-scene")?.addEventListener("click", () => {
    runPptNarration({ sceneId: sc.id, notesPolicy: "rewrite_all" });
  });
  container.querySelector("#btn-ppt-narrate-missing")?.addEventListener("click", () => {
    runPptNarration({ notesPolicy: "preserve_notes" });
  });
  container.querySelector("#btn-preview-transition")?.addEventListener("click", () => {
    preview.playTransitionPreview();
  });
  const slideVidInput = container.querySelector("#input-slide-video");
  container.querySelector("#btn-upload-slide-video")?.addEventListener("click", () => {
    slideVidInput?.click();
  });
  slideVidInput?.addEventListener("change", async () => {
    const file = slideVidInput.files?.[0];
    if (!file || !state.activeSlug) return;
    const fd = new FormData();
    fd.append("file", file);
    fd.append("scene_id", sc.id);
    try {
      showToast("正在上传并解析本页动画视频...", "info");
      const res = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/upload-slide-video`, {
        method: "POST",
        body: fd,
      });
      sc.slide_video = res.slide_video;
      if (!sc.slide_image && res.poster_image) {
        sc.slide_image = res.poster_image;
      }
      if (state.project && res.asset_version) {
        state.project.asset_version = res.asset_version;
      }
      markDirty();
      renderSceneForm();
      refreshPreview();
      const durHint = res.duration_sec ? `（${res.duration_sec}s，播完自动定格）` : "";
      showToast(`已为 ${sc.id} 绑定动画视频${durHint}，记得点「保存脚本」。`, "ok");
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      slideVidInput.value = "";
    }
  });
  container.querySelector("#btn-clear-slide-video")?.addEventListener("click", () => {
    sc.slide_video = "";
    markDirty();
    renderSceneForm();
    refreshPreview();
    showToast(`已移除 ${sc.id} 的动画视频底画，恢复原版静态 PPT 画面。`, "ok");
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
    const showItems = ["bullets", "split_media", "flow", "summary"].includes(sc.template);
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
  renderProjectList();
  renderProjectWorkspace();
}

async function runPolish(sceneId = "") {
  if (!state.activeSlug) return;
  if (state.dirty) await saveCurrentScript(true);
  ctrls.polishSplit.setBusy(true, sceneId ? "润色本页中..." : "润色全片中...");
  try {
    const updated = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/polish`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ scene_id: sceneId, style: state.polishStyle }),
    });
    state.project = updated;
    state.script = structuredClone(updated.script);
    markDirty(false);
    renderProjectWorkspace();
    showToast(sceneId ? `分镜 ${sceneId} 口语润色完成（可在下拉菜单撤销）。` : "全片口语讲稿润色完成（可在下拉菜单撤销）。", "ok");
  } catch (err) {
    showToast(err.message, "err");
  } finally {
    ctrls.polishSplit.setBusy(false);
  }
}

async function runPptNarration({ sceneId = "", notesPolicy = "preserve_notes" } = {}) {
  if (!state.activeSlug) return;
  if (state.dirty) await saveCurrentScript(true);
  ctrls.polishSplit.setBusy(true, sceneId ? "生成本页讲稿..." : "生成课程讲稿...");
  try {
    const updated = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/narrate-ppt`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        scene_id: sceneId,
        style: state.polishStyle,
        notes_policy: notesPolicy,
        auto_spotlight: true,
      }),
    });
    state.project = updated;
    state.script = structuredClone(updated.script);
    markDirty(false);
    renderProjectWorkspace();
    const s = updated.narration_summary || {};
    if (!s.generated_scenes) {
      showToast(`全部 ${s.preserved_notes_scenes || 0} 页都已有你的演讲者备注，已完整保留未改动。`, "ok");
    } else {
      showToast(
        `已为 ${s.generated_scenes} 页生成课程讲稿（保留 ${s.preserved_notes_scenes || 0} 页原有备注，自动标出 ${s.spotlights_added || 0} 处精准聚光区，可随时撤销）。`,
        "ok"
      );
    }
  } catch (err) {
    showToast(err.message, "err");
  } finally {
    ctrls.polishSplit.setBusy(false);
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
    showToast("已撤销上次 AI 润色，恢复原讲稿。", "ok");
  } catch (err) {
    showToast(err.message, "err");
  }
}

function resetStepper() {
  document.querySelectorAll("#job-stepper .step-item").forEach((el) => {
    el.classList.remove("is-active", "is-done", "is-fail");
  });
}

function renderJobState(job) {
  state.currentJobId = job.id || state.currentJobId;
  const badge = $("job-status-badge");
  const statusMap = {
    queued: ["排队中", "badge-accent"],
    running: [job.cancel_requested ? "正在取消..." : `执行中 · ${job.step_label}`, job.cancel_requested ? "badge-warn" : "badge-accent"],
    succeeded: ["录制完成并通过质检", "badge-ok"],
    failed: ["执行失败", "badge-err"],
    cancelled: ["已取消", "badge-warn"],
  };
  const [label, cls] = statusMap[job.status] || [job.status, ""];
  badge.textContent = label;
  badge.className = `badge ${cls}`;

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

function attachJobStream(jobId) {
  if (state.eventSource) state.eventSource.close();
  state.currentJobId = jobId;
  const es = new EventSource(`/api/jobs/${encodeURIComponent(jobId)}/events`);
  state.eventSource = es;
  es.onmessage = async (event) => {
    const job = JSON.parse(event.data);
    renderJobState(job);
    if (job.status === "succeeded" || job.status === "failed" || job.status === "cancelled") {
      es.close();
      state.eventSource = null;
      if (state.activeSlug) {
        state.project = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}`);
        renderDeliverySection();
        const projList = await api("/api/projects");
        state.projects = projList.projects || [];
        renderProjectList();
      }
      if (job.status === "succeeded") showToast("视频录制完成并通过全部质检！", "ok");
      else if (job.status === "cancelled") showToast("已取消当前录制任务。", "warn");
      else showToast(`录制失败：${job.error}`, "err");
    }
  };
  es.onerror = () => {
    es.close();
    state.eventSource = null;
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
      audio_non_silent: "音频有效非静音",
      layout_integrity: "画面防溢字与防遮挡",
    };
    $("qa-checks-grid").innerHTML = Object.entries(qa.checks || {})
      .map(([k, v]) => {
        let detail = "";
        if (k === "duration_sync") detail = `音画差 ${v.av_delta_ms ?? "-"}ms · 时间轴差 ${v.timeline_delta_ms ?? "-"}ms`;
        else if (k === "subtitles_integrity") detail = `共 ${v.cue_count ?? 0} 条字幕${v.errors?.length ? ` · ${v.errors[0]}` : ""}`;
        else if (k === "visual_frames") detail = v.passed ? "抽帧全部正常" : (v.blank_scenes?.join(", ") || v.errors?.[0] || "异常");
        else if (k === "audio_non_silent") detail = `峰值电平 ${v.peak ?? 0}`;
        else if (k === "layout_integrity") detail = v.passed ? `已检测 ${v.audited_scenes ?? 0} 页，无溢出或遮挡` : (v.issues?.[0] || "存在溢字或遮挡");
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
}

function renderVoicesTab() {
  $("builtin-voices-list").innerHTML = (state.voices.builtins || [])
    .map(
      (b) => `
      <div class="voice-card">
        <div class="voice-card-top">
          <strong>${esc(b.label)}</strong>
          <span class="badge ${b.requires_key ? (b.configured ? "badge-ok" : "badge-warn") : "badge-ok"}">${
            b.requires_key ? (b.configured ? "已配置密钥" : "需配置密钥") : "免费即用"
          }</span>
        </div>
        <div class="muted">默认音色：<span class="mono">${esc(b.voice)}</span></div>
      </div>`
    )
    .join("");

  const cloned = state.voices.cloned || [];
  $("cloned-voices-list").innerHTML = cloned.length
    ? cloned
        .map(
          (c) => `
        <div class="voice-card">
          <div class="voice-card-top">
            <strong>${esc(c.alias === "my-voice" ? "我的复刻声音" : c.alias)} <span class="mono muted">(${esc(c.speaker_id)})</span></strong>
            <span class="badge ${c.confirmed_for_production ? "badge-ok" : "badge-warn"}">
              ${c.confirmed_for_production ? "已激活可用" : "待试听确认"}
            </span>
          </div>
          ${c.has_demo ? `<audio controls src="/api/voices/${encodeURIComponent(c.alias)}/demo" style="width:100%;height:34px;"></audio>` : ""}
          ${
            c.is_postpaid_custom && !c.confirmed_for_production
              ? `<div><button type="button" class="btn btn-primary btn-sm" data-confirm-voice="${esc(c.alias)}">确认激活用于正式录制</button></div>`
              : ""
          }
        </div>`
        )
        .join("")
    : `<div class="muted">暂无个人复刻音色；可在上方直接填写控制台已有的 S_xxx 音色 ID，或在右侧上传 10~20 秒录音新建复刻。</div>`;

  $("cloned-voices-list").querySelectorAll("[data-confirm-voice]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await api(`/api/voices/${encodeURIComponent(btn.dataset.confirmVoice)}/confirm`, { method: "POST" });
        state.voices = await api("/api/voices");
        populateVoiceSelects();
        renderVoicesTab();
        showToast(`音色 ${btn.dataset.confirmVoice} 已确认激活！`, "ok");
      } catch (err) {
        showToast(err.message, "err");
      }
    });
  });
}

function renderSettingsPanel() {
  const s = state.settings || {};
  const polish = state.status?.polish || {};

  // Card 1: Voice Settings
  const volcConfigured = Boolean(s.VOLC_API_KEY?.configured);
  $("badge-volc-key").hidden = !volcConfigured;
  $("set-volc-api-key").value = "";
  $("set-volc-api-key").placeholder = volcConfigured
    ? `已配置 (${s.VOLC_API_KEY.masked})，留空保持不变`
    : "填写后解锁 pro 精品音色与个人声音复刻";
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
  $("set-edge-voice").value = s.EDGE_DEFAULT_VOICE?.value || "";

  $("voice-cfg-badge").textContent = volcConfigured ? "免费 + 豆包已就绪" : "免费语音就绪";

  // Card 2: AI Polish & Director Settings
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
          ? "免填任何 API Key，直接调用本机已登录的阿里云百炼账号（qwen3.6-plus）。"
          : "本机未检测到 bl 命令，请安装登录或选择下方自定义接口。",
        disabled: !hasBl,
        disabledReason: "本机未检测到 bl 命令",
      },
      {
        value: "openai_compat",
        title: "自定义兼容 OpenAI 接口",
        badge: llmKeyConfigured ? "已配置 Key" : "",
        badgeClass: "badge-ok",
        description: "支持阿里云百炼兼容模式、DeepSeek、OpenAI 等任意标准 Chat Completions 接口。",
      },
      {
        value: "disabled",
        title: "暂不启用 AI 能力",
        description: "完全离线运行，使用免费规则拆解文档与手动编辑讲稿，绝不发起大模型请求。",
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
}

function bindEvents() {
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && preview.spotlightMode) {
      ctrls.spotlightSwitch.setChecked(false);
      preview.setSpotlightMode(false);
      $("spotlight-active-banner").hidden = true;
    }
  });

  $("btn-refresh-projects").addEventListener("click", () => loadBootstrap().catch((e) => showToast(e.message, "err")));
  $("btn-goto-ai-settings").addEventListener("click", () => switchTab("voices"));

  $("create-project-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const slug = $("new-project-slug").value.trim();
    if (!slug) return;
    try {
      await api("/api/projects", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ slug }),
      });
      $("new-project-slug").value = "";
      const listData = await api("/api/projects");
      state.projects = listData.projects || [];
      await selectProject(slug);
      switchTab("ingest");
      showToast(`已创建视频任务：${slug}`, "ok");
    } catch (err) {
      showToast(err.message, "err");
    }
  });

  // PPT Dropzone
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
    btn.textContent = "正在解析页面...";
    try {
      const fd = new FormData();
      for (const f of state.pptFiles) fd.append("files", f);
      fd.append("tts_profile", $("ppt-tts-select").value || "draft");
      const detail = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/ingest-ppt`, { method: "POST", body: fd });
      state.project = detail;
      state.script = structuredClone(detail.script);
      state.activeSceneIdx = 0;
      state.activeBeatIdx = 0;
      state.activeLineIdx = 0;
      state.unlockPptAdvanced = false;
      const warnBox = $("ppt-warnings-box");
      if (detail.warnings?.length) {
        warnBox.textContent = `提示：${detail.warnings.join(" ")}`;
        warnBox.hidden = false;
      } else {
        warnBox.hidden = true;
      }
      const listData = await api("/api/projects");
      state.projects = listData.projects || [];
      renderProjectList();
      renderProjectWorkspace();
      switchTab("editor");
      if ($("ppt-auto-narrate").checked && state.status?.polish?.backend !== "none") {
        showToast(`PPT 导入完成（${state.script.scenes.length} 页），正在为无备注页自动生成课程讲稿...`, "ok");
        await runPptNarration({ notesPolicy: "preserve_notes" });
      } else {
        showToast(`PPT 导入完成（${state.script.scenes.length} 页），已锁定原版画面，直接编辑或一键生成课程讲稿即可！`, "ok");
      }
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "导入 PPT 并进入讲稿编辑";
    }
  });

  // Doc Dropzone
  const docZone = $("doc-dropzone");
  const docInput = $("doc-file-input");
  const uploadDocs = async (files) => {
    if (!state.activeSlug || !files?.length) return;
    const fd = new FormData();
    for (const f of Array.from(files)) fd.append("files", f);
    try {
      const detail = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/upload`, { method: "POST", body: fd });
      state.project = detail;
      renderProjectWorkspace();
      showToast(`已上传 ${detail.uploaded?.length || 0} 个素材文件并更新摘要。`, "ok");
    } catch (err) {
      showToast(err.message, "err");
    }
  };
  docZone.addEventListener("click", () => docInput.click());
  docZone.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      docInput.click();
    }
  });
  docInput.addEventListener("change", () => uploadDocs(docInput.files));
  docZone.addEventListener("dragover", (e) => {
    e.preventDefault();
    docZone.classList.add("is-dragover");
  });
  docZone.addEventListener("dragleave", () => docZone.classList.remove("is-dragover"));
  docZone.addEventListener("drop", (e) => {
    e.preventDefault();
    docZone.classList.remove("is-dragover");
    uploadDocs(e.dataTransfer.files);
  });

  $("btn-generate-doc-script").addEventListener("click", async () => {
    if (!state.activeSlug) return;
    const isAI = state.docGenMode === "ai";
    const btn = $("btn-generate-doc-script");
    const prev = btn.textContent;
    btn.disabled = true;
    btn.textContent = isAI ? "AI 编导正在规划分镜..." : "正在拆解文档...";
    try {
      const endpoint = isAI
        ? `/api/projects/${encodeURIComponent(state.activeSlug)}/generate-ai-script`
        : `/api/projects/${encodeURIComponent(state.activeSlug)}/generate-draft`;
      const detail = await api(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          brief: $("draft-brief").value.trim(),
          tts_profile: $("doc-tts-select").value || "draft",
          aspect_ratio: ctrls.draftAspect.getValue(),
          theme: ctrls.draftTheme.getValue(),
          style: state.directorStyle,
        }),
      });
      state.project = detail;
      state.script = structuredClone(detail.script);
      state.activeSceneIdx = 0;
      const listData = await api("/api/projects");
      state.projects = listData.projects || [];
      renderProjectList();
      renderProjectWorkspace();
      switchTab("editor");
      showToast(
        isAI
          ? `AI 智能编导已生成 ${state.script.scenes.length} 页多模板动态分镜，可逐页预览微调！`
          : `已按免费规则拆解生成 ${state.script.scenes.length} 页分镜初稿！`,
        "ok"
      );
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = prev;
      syncDocGenModeUI();
    }
  });

  $("btn-create-blank-script").addEventListener("click", async () => {
    if (!state.activeSlug) return;
    state.script = {
      meta: {
        title: state.activeSlug,
        subtitle: "",
        aspect_ratio: "16:9",
        fps: 30,
        theme: "tech-dark",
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
      await saveCurrentScript(false);
    } catch (err) {
      showToast(err.message, "err");
    }
  });

  $("meta-title").addEventListener("input", (e) => {
    state.script.meta.title = e.target.value;
    markDirty();
  });
  $("meta-tts-profile").addEventListener("change", (e) => {
    state.script.meta.tts.profile = e.target.value;
    state.script.meta.tts.provider = "";
    markDirty();
  });
  $("meta-tts-speed").addEventListener("input", (e) => {
    const v = Number(e.target.value);
    if (!Number.isNaN(v)) state.script.meta.tts.speed = v;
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

  $("btn-spotlight-clear").addEventListener("click", () => {
    const beat = state.script?.scenes?.[state.activeSceneIdx]?.beats?.[state.activeBeatIdx];
    if (!beat || !beat.spotlight) return;
    beat.spotlight = null;
    markDirty();
    renderSceneForm();
    refreshPreview();
  });

  $("btn-preview-scene-audio").addEventListener("click", async () => {
    if (!state.activeSlug || !state.script) return;
    if (preview.isPlaying()) {
      stopSceneAudioPreview();
      return;
    }
    const sc = state.script.scenes[state.activeSceneIdx];
    if (!sc) return;
    const btn = $("btn-preview-scene-audio");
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
      preview.playSyncedAudio({
        audioUrl,
        realTimeline: data.timeline,
        onProgress(curMs, totalMs) {
          const pct = Math.min(100, (curMs / Math.max(1, totalMs)) * 100);
          $("audio-progress-fill").style.width = `${pct.toFixed(1)}%`;
          $("audio-time-label").textContent = `${(curMs / 1000).toFixed(1)}s / ${(totalMs / 1000).toFixed(1)}s`;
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
  });

  // Build Tab
  $("btn-cancel-build").addEventListener("click", async () => {
    if (!state.currentJobId) return;
    try {
      const job = await api(`/api/jobs/${encodeURIComponent(state.currentJobId)}/cancel`, { method: "POST" });
      renderJobState(job);
      showToast("已发送取消请求，等待当前步骤安全退出。", "warn");
    } catch (err) {
      showToast(err.message, "err");
    }
  });

  $("btn-start-build").addEventListener("click", async () => {
    if (!state.activeSlug) return;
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
      renderJobState(job);
      attachJobStream(job.id);
    } catch (err) {
      showToast(err.message, "err");
    }
  });

  // Voices & Settings Tab
  $("btn-refresh-voices").addEventListener("click", async () => {
    state.voices = await api("/api/voices");
    populateVoiceSelects();
    renderVoicesTab();
  });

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
      state.voices = await api("/api/voices");
      populateVoiceSelects();
      renderVoicesTab();
      const entry = res.entry;
      showToast(
        entry.is_postpaid_custom && !entry.confirmed_for_production
          ? `音色 ${entry.alias} 复刻成功！请先试听样音，满意后再点「确认激活」。`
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

  $("btn-test-volc-key").addEventListener("click", async () => {
    const btn = $("btn-test-volc-key");
    const out = $("volc-key-probe-result");
    btn.disabled = true;
    btn.textContent = "检测中...";
    try {
      const res = await api("/api/voices/test-key", { method: "POST" });
      const cOk = res.clone_2_0?.granted;
      const o2Ok = res.official_2_0?.granted;
      const o3Ok = res.official_3_0?.granted;
      out.innerHTML = `
        <span class="badge ${cOk ? "badge-ok" : "badge-warn"}">声音复刻 2.0：${cOk ? "可用 ✓" : "未开通"}</span>
        <span class="badge ${o2Ok ? "badge-ok" : "badge-warn"}">合成 2.0：${o2Ok ? "可用 ✓" : "未开通"}</span>
        <span class="badge ${o3Ok ? "badge-ok" : "badge-warn"}">合成 3.0：${o3Ok ? "可用 ✓" : "未开通"}</span>
      `;
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "检测 Key 开通权限";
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
      EDGE_DEFAULT_VOICE: $("set-edge-voice").value,
      LLM_MODE: state.llmMode,
      LLM_API_KEY: $("set-llm-api-key").value,
      LLM_BASE_URL: $("set-llm-base-url").value,
      LLM_MODEL: $("set-llm-model").value,
    };
    try {
      const data = await api("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ values }),
      });
      state.settings = data.settings || {};
      state.status = await api("/api/status");
      state.voices = await api("/api/voices");
      renderEnvStatus();
      renderSettingsPanel();
      renderVoicesTab();
      populateVoiceSelects();
      showToast("语音与 AI 配置已安全保存至本地 .env。", "ok");
    } catch (err) {
      showToast(err.message, "err");
    }
  });
}

initStaticControls();
bindEvents();
loadBootstrap().catch((err) => showToast(`初始化失败：${err.message}`, "err"));
