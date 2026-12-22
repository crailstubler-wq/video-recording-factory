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

const SETTINGS_META = [
  { key: "EDGE_DEFAULT_VOICE", label: "免费 Edge 默认音色", placeholder: "zh-CN-YunxiNeural" },
  { key: "VOLC_API_KEY", label: "火山豆包 API Key（推荐新版）", placeholder: "留空保持不变" },
  { key: "VOLC_DEFAULT_SPEAKER", label: "火山豆包默认精品音色", placeholder: "zh_female_vv_uranus_bigtts" },
  { key: "VOLC_APP_ID", label: "火山旧版 App ID（可选）", placeholder: "" },
  { key: "VOLC_ACCESS_KEY", label: "火山旧版 Access Key（可选）", placeholder: "留空保持不变" },
  { key: "VOLC_CLONE_RESOURCE_ID", label: "声音复刻 Resource ID", placeholder: "seed-icl-2.0" },
  { key: "LLM_API_KEY", label: "AI 润色 LLM API Key（可选）", placeholder: "未填时自动复用本机 bl CLI" },
  { key: "LLM_BASE_URL", label: "AI 润色 Base URL", placeholder: "https://dashscope.aliyuncs.com/compatible-mode/v1" },
  { key: "LLM_MODEL", label: "AI 润色模型名", placeholder: "qwen-plus" },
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
  yamlMode: false,
  dirty: false,
  pptFiles: [],
  currentJobId: null,
  eventSource: null,
};

const $ = (id) => document.getElementById(id);

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function showToast(message, tone = "ok") {
  const el = $("global-toast");
  el.textContent = message;
  el.className = `toast-banner is-${tone}`;
  el.hidden = false;
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => {
    el.hidden = true;
  }, 5500);
}

async function api(url, options = {}) {
  const res = await fetch(url, options);
  const text = await res.text();
  let data = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { error: text || `HTTP ${res.status}` };
  }
  if (!res.ok) {
    throw new Error(data.error || `请求失败 (HTTP ${res.status})`);
  }
  return data;
}

function projectFileUrl(slug, relPath, download = false) {
  const encoded = relPath.split("/").map(encodeURIComponent).join("/");
  return `/api/projects/${encodeURIComponent(slug)}/files/${encoded}${download ? "?download=1" : ""}`;
}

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
    showToast(`已更新聚光区域: x=${rect.x}%, y=${rect.y}%, w=${rect.w}%, h=${rect.h}%`, "ok");
  },
});

function markDirty(flag = true) {
  state.dirty = flag;
  $("btn-save-script").textContent = flag ? "保存脚本 *" : "保存脚本";
}

function switchTab(tabName) {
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

function populateVoiceSelects() {
  const options = [];
  for (const b of state.voices.builtins || []) {
    options.push({ value: b.profile, label: `${b.profile} — ${b.label}` });
  }
  for (const c of state.voices.cloned || []) {
    const tag = c.is_postpaid_custom && !c.confirmed_for_production ? "（待确认）" : "（我的声音）";
    options.push({ value: c.alias, label: `${c.alias} ${tag}` });
  }

  const fill = (sel, includeEmpty = false) => {
    const current = sel.value;
    sel.innerHTML = "";
    if (includeEmpty) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "保持脚本默认";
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
    }
  };

  fill($("ppt-tts-select"), false);
  fill($("meta-tts-profile"), false);
  fill($("build-tts-select"), true);
}

function renderEnvBadges() {
  const s = state.status;
  if (!s) return;
  const polishLabel =
    s.polish?.backend === "openai_compat"
      ? `AI润色: ${s.polish.model}`
      : s.polish?.backend === "bl_cli"
      ? "AI润色: 百炼 bl"
      : "AI润色: 未配置";
  $("env-badges").innerHTML = `
    <span class="badge ${s.ffmpeg ? "badge-ok" : "badge-err"}">FFmpeg ${s.ffmpeg ? "✓" : "✗"}</span>
    <span class="badge ${s.chrome ? "badge-ok" : "badge-warn"}">Chrome ${s.chrome ? "✓" : "回退"}</span>
    <span class="badge ${s.polish?.backend !== "none" ? "badge-accent" : ""}">${esc(polishLabel)}</span>
  `;
  $("settings-polish-status").textContent = polishLabel;
  $("settings-polish-status").className = `badge ${s.polish?.backend !== "none" ? "badge-ok" : ""}`;
}

function renderProjectList() {
  const ul = $("project-list");
  if (!state.projects.length) {
    ul.innerHTML = `<li class="muted" style="padding:8px 4px;">暂无任务，上方输入名称即可新建。</li>`;
    return;
  }
  ul.innerHTML = state.projects
    .map((p) => {
      const dotCls = p.qa_passed === true ? "dot-ok" : p.qa_passed === false ? "dot-err" : p.has_script ? "dot-ready" : "";
      const activeCls = p.slug === state.activeSlug ? "is-active" : "";
      return `
        <li>
          <button type="button" class="project-item ${activeCls}" data-slug="${esc(p.slug)}">
            <div class="project-item-row">
              <span class="project-item-title">${esc(p.title || p.slug)}</span>
              <span class="status-dot ${dotCls}" title="${p.has_video ? "已有成片" : p.has_script ? "已备分镜" : "空项目"}"></span>
            </div>
            <div class="project-item-meta">${esc(p.slug)} · ${p.scene_count}页 · ${esc(p.aspect_ratio)}</div>
          </button>
        </li>`;
    })
    .join("");

  ul.querySelectorAll(".project-item").forEach((btn) => {
    btn.addEventListener("click", () => selectProject(btn.dataset.slug));
  });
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

  renderEnvBadges();
  populateVoiceSelects();
  renderProjectList();
  renderVoicesTab();
  renderSettingsForm();

  if (state.activeSlug && state.projects.some((p) => p.slug === state.activeSlug)) {
    await selectProject(state.activeSlug);
  } else if (state.projects.length && !state.activeSlug) {
    await selectProject(state.projects[0].slug);
  } else {
    renderProjectWorkspace();
  }
}

async function selectProject(slug) {
  state.activeSlug = slug;
  state.project = await api(`/api/projects/${encodeURIComponent(slug)}`);
  state.script = state.project.script ? structuredClone(state.project.script) : null;
  state.activeSceneIdx = 0;
  state.activeBeatIdx = 0;
  state.activeLineIdx = 0;
  state.yamlMode = false;
  markDirty(false);
  renderProjectList();
  renderProjectWorkspace();

  if (state.project.latest_job?.status === "running") {
    attachJobStream(state.project.latest_job.id);
  }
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

  $("active-project-title").textContent = state.script?.meta?.title || p.slug;
  $("active-project-meta").textContent = `projects/${p.slug} · ${state.script ? `${state.script.scenes.length} 页分镜` : "待导入素材"}`;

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
    $("btn-polish-undo").hidden = !p.has_polish_backup;
    $("yaml-textarea").value = p.script_yaml || "";
    $("visual-editor-wrap").hidden = state.yamlMode;
    $("yaml-editor-wrap").hidden = !state.yamlMode;
    $("btn-toggle-yaml").classList.toggle("is-active", state.yamlMode);
    renderSceneTabs();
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
    $("job-status-badge").textContent = "就绪";
    $("job-status-badge").className = "badge";
    $("build-log-box").textContent = "点击「开始录制视频」启动四阶段流水线...";
    resetStepper();
  }
}

function syncMetaControls() {
  const meta = state.script.meta;
  $("meta-title").value = meta.title || "";
  $("meta-aspect").value = meta.aspect_ratio || "16:9";
  $("meta-theme").value = meta.theme || "tech-dark";
  $("meta-tts-speed").value = meta.tts?.speed ?? 1.0;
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

function renderSceneTabs() {
  const scenes = state.script?.scenes || [];
  if (state.activeSceneIdx >= scenes.length) state.activeSceneIdx = Math.max(0, scenes.length - 1);
  $("scene-tabs").innerHTML = scenes
    .map(
      (sc, idx) =>
        `<button type="button" class="scene-tab-btn ${idx === state.activeSceneIdx ? "is-active" : ""}" data-idx="${idx}">${esc(sc.id)} · ${esc(sc.template)}</button>`
    )
    .join("");
  $("scene-tabs").querySelectorAll(".scene-tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.activeSceneIdx = Number(btn.dataset.idx);
      state.activeBeatIdx = 0;
      state.activeLineIdx = 0;
      preview.setSpotlightMode(false);
      $("btn-spotlight-mode").classList.remove("is-active");
      renderSceneTabs();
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
  $("btn-spotlight-mode").hidden = !isSlideDeck;
  $("btn-spotlight-clear").hidden = !isSlideDeck;

  let templateFieldsHtml = "";
  if (sc.template === "slide_deck") {
    const opts = [...new Set([sc.slide_image, ...slideAssets].filter(Boolean))];
    templateFieldsHtml = `
      <div class="form-grid-2">
        <label class="field-stack">
          <span>幻灯片页面图 (slide_image)</span>
          <input data-sc-field="slide_image" list="slide-image-list" type="text" value="${esc(sc.slide_image)}" />
          <datalist id="slide-image-list">${opts.map((o) => `<option value="${esc(o)}"></option>`).join("")}</datalist>
        </label>
        <label class="field-stack">
          <span>防遮挡构图 (framing)</span>
          <select data-sc-field="framing">
            <option value="safe" ${sc.framing !== "full" ? "selected" : ""}>safe（上方88%原画 + 底部12%字幕带）</option>
            <option value="full" ${sc.framing === "full" ? "selected" : ""}>full（全屏铺满叠加字幕）</option>
          </select>
        </label>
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
        <label class="field-stack">
          <span>配图位置</span>
          <select data-sc-field="media_side">
            <option value="right" ${sc.media_side !== "left" ? "selected" : ""}>右侧</option>
            <option value="left" ${sc.media_side === "left" ? "selected" : ""}>左侧</option>
          </select>
        </label>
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
        <label class="field-stack">
          <span>出处 / 作者 (author)</span>
          <input data-sc-field="author" type="text" value="${esc(sc.author)}" />
        </label>
        <label class="field-stack">
          <span>代码语言 (code_lang)</span>
          <input data-sc-field="code_lang" type="text" value="${esc(sc.code_lang)}" />
        </label>
      </div>
      <label class="field-stack">
        <span>代码片段（可选，填代码时切换为代码走读版式）</span>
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

  const beatsHtml = (sc.beats || [])
    .map((b, bi) => {
      const spotText = b.spotlight
        ? `聚光框 x=${b.spotlight.x}% y=${b.spotlight.y}% w=${b.spotlight.w}% h=${b.spotlight.h}%`
        : "未设置聚光框";
      return `
        <div class="sub-card">
          <div class="sub-card-head">
            <span class="mono">Beat ${esc(b.id)} ${isSlideDeck ? `· ${spotText}` : ""}</span>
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
                  ${b.lines.length > 1 ? `<button type="button" class="btn btn-ghost btn-sm" data-del-line="${bi}:${li}">×</button>` : `<span></span>`}
                </div>`;
            })
            .join("")}
        </div>`;
    })
    .join("");

  container.innerHTML = `
    <div class="scene-card-head">
      <div style="display:flex;align-items:center;gap:8px;">
        <strong class="mono">${esc(sc.id)}</strong>
        <button type="button" class="btn btn-ghost btn-sm" id="btn-move-scene-up" ${state.activeSceneIdx === 0 ? "disabled" : ""}>↑</button>
        <button type="button" class="btn btn-ghost btn-sm" id="btn-move-scene-down" ${state.activeSceneIdx === scenes.length - 1 ? "disabled" : ""}>↓</button>
        ${scenes.length > 1 ? `<button type="button" class="btn btn-danger btn-sm" id="btn-delete-scene">删除此页</button>` : ""}
      </div>
      <button type="button" class="btn btn-secondary btn-sm" id="btn-polish-scene">AI 润色本页</button>
    </div>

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

    ${sc.template === "hero" || sc.template === "section" ? `
      <div class="form-grid-2">
        <label class="field-stack"><span>副标题 (subtitle)</span><input data-sc-field="subtitle" type="text" value="${esc(sc.subtitle)}" /></label>
        <label class="field-stack"><span>角标 / 章节号</span><input data-sc-field="${sc.template === "section" ? "chapter_number" : "tag"}" type="text" value="${esc(sc.template === "section" ? sc.chapter_number : sc.tag)}" /></label>
      </div>` : ""}

    ${templateFieldsHtml}
    ${itemsHtml}

    <div style="display:flex;align-items:center;justify-content:space-between;">
      <span style="font-size:13px;font-weight:700;">口播台词与同步字幕节拍</span>
      <button type="button" class="btn btn-ghost btn-sm" id="btn-add-beat">+ 新增节拍 Beat</button>
    </div>
    ${beatsHtml}
  `;

  // Bind scene field inputs
  container.querySelectorAll("[data-sc-field]").forEach((el) => {
    const evt = el.tagName === "SELECT" ? "change" : "input";
    el.addEventListener(evt, () => {
      const field = el.dataset.scField;
      sc[field] = el.value;
      if (field === "template") {
        if (el.value === "slide_deck" && !sc.slide_image && slideAssets[0]) sc.slide_image = slideAssets[0];
        if (el.value === "split_media" && !sc.media_path && imageAssets[0]) sc.media_path = imageAssets[0];
        renderSceneTabs();
        renderSceneForm();
      }
      markDirty();
      refreshPreview();
    });
  });

  // Bind item inputs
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

  // Bind beat & line controls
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
      renderSceneForm();
      refreshPreview();
    });
  });

  container.querySelector("#btn-add-beat")?.addEventListener("click", () => {
    const nextNum = sc.beats.length + 1;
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
    renderSceneForm();
    refreshPreview();
  });

  container.querySelectorAll("[data-del-beat]").forEach((btn) => {
    btn.addEventListener("click", () => {
      sc.beats.splice(Number(btn.dataset.delBeat), 1);
      state.activeBeatIdx = Math.max(0, state.activeBeatIdx - 1);
      state.activeLineIdx = 0;
      markDirty();
      renderSceneForm();
      refreshPreview();
    });
  });

  container.querySelector("#btn-move-scene-up")?.addEventListener("click", () => moveScene(-1));
  container.querySelector("#btn-move-scene-down")?.addEventListener("click", () => moveScene(1));
  container.querySelector("#btn-delete-scene")?.addEventListener("click", () => {
    state.script.scenes.splice(state.activeSceneIdx, 1);
    state.activeSceneIdx = Math.max(0, state.activeSceneIdx - 1);
    markDirty();
    renderSceneTabs();
    renderSceneForm();
    refreshPreview();
  });
  container.querySelector("#btn-polish-scene")?.addEventListener("click", () => runPolish(sc.id));
}

function moveScene(delta) {
  const scenes = state.script.scenes;
  const idx = state.activeSceneIdx;
  const target = idx + delta;
  if (target < 0 || target >= scenes.length) return;
  [scenes[idx], scenes[target]] = [scenes[target], scenes[idx]];
  state.activeSceneIdx = target;
  markDirty();
  renderSceneTabs();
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

  preview.render({
    slug: state.activeSlug,
    meta: state.script.meta,
    scene: sc,
    sceneIndex: state.activeSceneIdx,
    totalScenes: state.script.scenes.length,
    beatIndex: state.activeBeatIdx,
    lineIndex: state.activeLineIdx,
    burnSubtitles: $("preview-burn-subs").checked,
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
  if (state.dirty) {
    await saveCurrentScript(true);
  }
  const style = $("polish-style-select").value;
  const btn = sceneId ? $("btn-polish-scene") : $("btn-polish-all");
  const prevText = btn?.textContent;
  if (btn) {
    btn.disabled = true;
    btn.textContent = "润色中...";
  }
  try {
    const updated = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/polish`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ scene_id: sceneId, style }),
    });
    state.project = updated;
    state.script = structuredClone(updated.script);
    markDirty(false);
    renderProjectWorkspace();
    showToast(sceneId ? `分镜 ${sceneId} 口语润色完成（可随时撤销）。` : "全片口语讲稿润色完成（可随时撤销）。", "ok");
  } catch (err) {
    showToast(err.message, "err");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = prevText;
    }
  }
}

function resetStepper() {
  document.querySelectorAll("#job-stepper .step-item").forEach((el) => {
    el.classList.remove("is-active", "is-done", "is-fail");
  });
}

function renderJobState(job) {
  const badge = $("job-status-badge");
  const statusMap = {
    queued: ["排队中", "badge-accent"],
    running: [`执行中 · ${job.step_label}`, "badge-accent"],
    succeeded: ["录制完成并通过质检", "badge-ok"],
    failed: ["执行失败", "badge-err"],
  };
  const [label, cls] = statusMap[job.status] || [job.status, ""];
  badge.textContent = label;
  badge.className = `badge ${cls}`;

  resetStepper();
  document.querySelectorAll("#job-stepper .step-item").forEach((el) => {
    const stepNum = Number(el.dataset.step);
    if (job.status === "succeeded" || stepNum < job.step) {
      el.classList.add("is-done");
    } else if (stepNum === job.step) {
      el.classList.add(job.status === "failed" ? "is-fail" : "is-active");
    }
  });

  const logBox = $("build-log-box");
  logBox.textContent = (job.logs || []).join("\n") || "等待日志输出...";
  logBox.scrollTop = logBox.scrollHeight;
  $("btn-start-build").disabled = job.status === "running" || job.status === "queued";
}

function attachJobStream(jobId) {
  if (state.eventSource) {
    state.eventSource.close();
  }
  state.currentJobId = jobId;
  const es = new EventSource(`/api/jobs/${encodeURIComponent(jobId)}/events`);
  state.eventSource = es;
  es.onmessage = async (event) => {
    const job = JSON.parse(event.data);
    renderJobState(job);
    if (job.status === "succeeded" || job.status === "failed") {
      es.close();
      state.eventSource = null;
      if (state.activeSlug) {
        state.project = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}`);
        renderDeliverySection();
        const projList = await api("/api/projects");
        state.projects = projList.projects || [];
        renderProjectList();
      }
      showToast(job.status === "succeeded" ? "视频录制完成并通过全部质检！" : `录制失败：${job.error}`, job.status === "succeeded" ? "ok" : "err");
    }
  };
  es.onerror = () => {
    es.close();
    state.eventSource = null;
  };
}

function renderDeliverySection() {
  const p = state.project;
  const outputs = p?.outputs || {};
  const hasVideo = Boolean(outputs.burned_mp4);
  $("delivery-section").hidden = !hasVideo && !p?.qa_report;
  if (!hasVideo && !p?.qa_report) return;

  const player = $("output-video-player");
  const burnedUrl = outputs.burned_mp4 ? `${projectFileUrl(p.slug, outputs.burned_mp4)}?v=${Date.now()}` : "";
  const cleanUrl = outputs.clean_mp4 ? `${projectFileUrl(p.slug, outputs.clean_mp4)}?v=${Date.now()}` : "";

  if (burnedUrl) {
    player.src = burnedUrl;
  }
  $("btn-play-clean").hidden = !cleanUrl;
  $("btn-play-burned").onclick = () => {
    if (burnedUrl) player.src = burnedUrl;
    $("btn-play-burned").classList.add("is-selected");
    $("btn-play-clean").classList.remove("is-selected");
  };
  $("btn-play-clean").onclick = () => {
    if (cleanUrl) player.src = cleanUrl;
    $("btn-play-clean").classList.add("is-selected");
    $("btn-play-burned").classList.remove("is-selected");
  };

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
    };
    $("qa-checks-grid").innerHTML = Object.entries(qa.checks || {})
      .map(([k, v]) => {
        let detail = "";
        if (k === "duration_sync") detail = `音画差 ${v.av_delta_ms ?? "-"}ms · 时间轴差 ${v.timeline_delta_ms ?? "-"}ms`;
        else if (k === "subtitles_integrity") detail = `共 ${v.cue_count ?? 0} 条字幕${v.errors?.length ? ` · ${v.errors[0]}` : ""}`;
        else if (k === "visual_frames") detail = v.passed ? "抽帧全部正常" : (v.blank_scenes?.join(", ") || v.errors?.[0] || "异常");
        else if (k === "audio_non_silent") detail = `峰值电平 ${v.peak ?? 0}`;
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
          <strong>${esc(b.profile)}</strong>
          <span class="badge ${b.requires_key ? (b.configured ? "badge-ok" : "badge-warn") : "badge-ok"}">${
            b.requires_key ? (b.configured ? "已配置密钥" : "需配置密钥") : "免费即用"
          }</span>
        </div>
        <div class="muted">${esc(b.label)} · <span class="mono">${esc(b.voice)}</span></div>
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
            <strong>${esc(c.alias)} <span class="mono muted">(${esc(c.speaker_id)})</span></strong>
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
    : `<div class="muted">暂无个人克隆音色，右侧上传 10~20 秒录音即可复刻。</div>`;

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

function renderSettingsForm() {
  const form = $("settings-form");
  form.innerHTML = SETTINGS_META.map((item) => {
    const info = state.settings[item.key] || {};
    if (info.is_secret) {
      const ph = info.configured ? `已配置 (${info.masked})，留空保持不变` : item.placeholder;
      return `
        <label class="field-stack">
          <span>${esc(item.label)} ${info.configured ? '<span class="badge badge-ok">已填</span>' : ""}</span>
          <input type="password" data-env-key="${item.key}" placeholder="${esc(ph)}" autocomplete="off" />
        </label>`;
    }
    return `
      <label class="field-stack">
        <span>${esc(item.label)}</span>
        <input type="text" data-env-key="${item.key}" value="${esc(info.value || "")}" placeholder="${esc(item.placeholder)}" />
      </label>`;
  }).join("");
}

function bindEvents() {
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  $("btn-refresh-projects").addEventListener("click", () => loadBootstrap().catch((e) => showToast(e.message, "err")));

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
      : "支持同时选择同名 PPTX + PDF 伴随文件";
  };
  pptZone.addEventListener("click", () => pptInput.click());
  pptZone.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pptInput.click(); } });
  pptInput.addEventListener("change", () => setPptFiles(pptInput.files));
  pptZone.addEventListener("dragover", (e) => { e.preventDefault(); pptZone.classList.add("is-dragover"); });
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
      showToast(`PPT 导入成功，共生成 ${state.script.scenes.length} 页分镜！`, "ok");
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "导入 PPT 并生成分镜";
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
  docZone.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); docInput.click(); } });
  docInput.addEventListener("change", () => uploadDocs(docInput.files));
  docZone.addEventListener("dragover", (e) => { e.preventDefault(); docZone.classList.add("is-dragover"); });
  docZone.addEventListener("dragleave", () => docZone.classList.remove("is-dragover"));
  docZone.addEventListener("drop", (e) => {
    e.preventDefault();
    docZone.classList.remove("is-dragover");
    uploadDocs(e.dataTransfer.files);
  });

  $("btn-generate-draft").addEventListener("click", async () => {
    if (!state.activeSlug) return;
    try {
      const detail = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/generate-draft`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          tts_profile: $("ppt-tts-select").value || "draft",
          aspect_ratio: $("draft-aspect-select").value,
          theme: $("draft-theme-select").value,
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
      showToast(`已按规则生成 ${state.script.scenes.length} 页可编辑分镜初稿！`, "ok");
    } catch (err) {
      showToast(err.message, "err");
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
        tts: { profile: "draft", provider: "", voice: "", resource_id: "", speed: 1.0 },
        pacing: { scene_lead_in_ms: 250, inter_line_ms: 180, scene_tail_out_ms: 350 },
      },
      scenes: [
        {
          id: "s01",
          template: "hero",
          tag: "OPENING",
          title: state.activeSlug,
          subtitle: "点击左侧表单直接修改标题与口播台词",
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

  // Meta toolbar bindings
  $("meta-title").addEventListener("input", (e) => { state.script.meta.title = e.target.value; markDirty(); });
  $("meta-aspect").addEventListener("change", (e) => { state.script.meta.aspect_ratio = e.target.value; markDirty(); refreshPreview(); });
  $("meta-theme").addEventListener("change", (e) => { state.script.meta.theme = e.target.value; markDirty(); refreshPreview(); });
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

  $("btn-add-scene").addEventListener("click", () => {
    if (!state.script) return;
    const existingIds = new Set(state.script.scenes.map((s) => s.id));
    let n = state.script.scenes.length + 1;
    while (existingIds.has(`s${String(n).padStart(2, "0")}`)) n++;
    state.script.scenes.push({
      id: `s${String(n).padStart(2, "0")}`,
      template: "bullets",
      title: `新分镜 ${n}`,
      items: [{ title: "核心要点", detail: "在此填写补充说明", badge: "01", value: "" }],
      beats: [{ id: "b01", reveal_index: 0, lines: [{ text: "这里是新分镜的口播内容。", tts_text: "" }] }],
    });
    state.activeSceneIdx = state.script.scenes.length - 1;
    state.activeBeatIdx = 0;
    state.activeLineIdx = 0;
    markDirty();
    renderSceneTabs();
    renderSceneForm();
    refreshPreview();
  });

  $("btn-toggle-yaml").addEventListener("click", async () => {
    if (!state.yamlMode && state.dirty) {
      try {
        await saveCurrentScript(true);
      } catch (err) {
        return showToast(err.message, "err");
      }
    }
    state.yamlMode = !state.yamlMode;
    renderProjectWorkspace();
  });

  $("yaml-textarea").addEventListener("input", () => markDirty());
  $("btn-save-script").addEventListener("click", () => saveCurrentScript(false).catch((e) => showToast(e.message, "err")));
  $("btn-polish-all").addEventListener("click", () => runPolish(""));
  $("btn-polish-undo").addEventListener("click", async () => {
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
  });

  $("preview-burn-subs").addEventListener("change", () => refreshPreview());
  $("btn-spotlight-mode").addEventListener("click", () => {
    const next = !preview.spotlightMode;
    preview.setSpotlightMode(next);
    $("btn-spotlight-mode").classList.toggle("is-active", next);
    if (next) showToast("请在右侧 PPT 预览画面上按住鼠标左键拖拽，框选需要聚焦的区域。", "ok");
  });
  $("btn-spotlight-clear").addEventListener("click", () => {
    const beat = state.script?.scenes?.[state.activeSceneIdx]?.beats?.[state.activeBeatIdx];
    if (!beat) return;
    beat.spotlight = null;
    markDirty();
    renderSceneForm();
    refreshPreview();
  });

  // Build Tab
  $("btn-start-build").addEventListener("click", async () => {
    if (!state.activeSlug) return;
    try {
      if (state.dirty) await saveCurrentScript(true);
      const job = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/build`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          tts: $("build-tts-select").value,
          aspect: $("build-aspect-select").value,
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

  $("clone-mode").addEventListener("change", (e) => {
    const isCustom = e.target.value === "custom";
    $("clone-custom-wrap").hidden = !isCustom;
    $("clone-speaker-wrap").hidden = isCustom;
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
      if ($("clone-mode").value === "custom") {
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

  $("btn-save-settings").addEventListener("click", async () => {
    const values = {};
    document.querySelectorAll("#settings-form [data-env-key]").forEach((el) => {
      values[el.dataset.envKey] = el.value;
    });
    try {
      const data = await api("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ values }),
      });
      state.settings = data.settings || {};
      state.status = await api("/api/status");
      state.voices = await api("/api/voices");
      renderEnvBadges();
      renderSettingsForm();
      renderVoicesTab();
      populateVoiceSelects();
      showToast("配置已安全保存至本地 .env。", "ok");
    } catch (err) {
      showToast(err.message, "err");
    }
  });
}

bindEvents();
loadBootstrap().catch((err) => showToast(`初始化失败：${err.message}`, "err"));
