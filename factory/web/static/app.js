import { $, api, confirmDialog, esc, projectFileUrl, showToast } from "/static/api.js";
import {
  createDropdownMenuButton,
  createRadioGroup,
  createSegmentedControl,
  createSplitButton,
  createSwitch,
} from "/static/controls.js";
import {
  COPY,
  clearAutoDraft,
  humanizeCheckStatus,
  humanizeDeliverableStatus,
  humanizeEvalCheck,
  humanizeEvalDimension,
  humanizeEvalSeverity,
  humanizeQaTitle,
  loadAutoDraft,
  registerDirtyGuard,
  registerStudioShortcuts,
  saveAutoDraft,
} from "/static/guards.js";
import { StagePreviewController } from "/static/preview.js";
import { navigate, parseHash, startRouter } from "/static/router.js";
import {
  BGM_OPTIONS,
  LAUNCH_DURATION_LABELS,
  LAUNCH_THEME_META,
  LAUNCH_TIER_META,
  PROJECT_TYPE_META,
  STYLE_OPTIONS,
  TASK_KIND_META,
  TASK_STATUS_META,
  TEMPLATE_GROUPS,
  VOLC_CURATED_PRESETS,
  selectDefaultVoiceKey,
  selectProjectPresetSummary,
  selectProjectSkillLabel,
  state,
} from "/static/store.js";

const ctrls = {};
let preview = null;
let dashboardInFlight = null;
let impactPreviewTimer = null;
let seriesPresets = [];
let workspaceVersion = 0;
let editVersion = 0;
const scriptSaves = new Map();
let taskListRequest = 0;
const queueStreams = new Map();
const DEFAULT_SERIES_SELECTION = new Set(["short_9x16", "exec_16x9"]);
const MOTION_GEN_BANNER = "正在后台生成 60fps 专属动效（已完成部分会陆续刷新，请勿将临时草图误认为最终画面）";
const HARNESS_RUN_BANNER = "正在执行 Harness 全自动制片（6版型策划 → 60fps动效+Omni审图 → 录制合片 → 独立评审与自动自愈）";
let inlineTaskId = "";
let inlineTaskWorkspace = -1;
let inlineTaskScopes = new Set();
let inlineTaskBanner = "";
let inlineTaskData = null;
let inlineTaskAutoRefresh = false;
let inlineTaskOnSucceededList = [];
let inlineTaskOnFinishedList = [];
let inlineRefreshInFlight = false;
let inlineLastRefreshAt = 0;

function formatDuration(startSec, endSec) {
  if (!startSec) return "-";
  const end = endSec || Date.now() / 1000;
  const sec = Math.max(0, Math.round(end - startSec));
  if (sec < 60) return `${sec}s`;
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${m}m ${s}s`;
}

function formatTs(isoOrSec) {
  if (!isoOrSec) return "-";
  const d = typeof isoOrSec === "number" ? new Date(isoOrSec * 1000) : new Date(isoOrSec);
  if (Number.isNaN(d.getTime())) return String(isoOrSec);
  const pad = (n) => String(n).padStart(2, "0");
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

function normalizeProjectType(rawType, project = null) {
  const t = String(rawType || "").toLowerCase();
  if (t === "ppt" || t === "markdown" || t === "document") return t;
  if (project?.is_ppt_deck) return "ppt";
  return "markdown";
}

function isPptProject(project = state.project) {
  return normalizeProjectType(project?.project_type, project) === "ppt";
}

function renderSafeMarkdown(mdText) {
  const lines = String(mdText || "").replace(/\r\n/g, "\n").split("\n");
  const html = [];
  let inList = false;
  let inCode = false;
  const closeList = () => {
    if (inList) {
      html.push("</ul>");
      inList = false;
    }
  };
  for (const raw of lines) {
    const line = raw.trimEnd();
    if (line.trim().startsWith("```")) {
      closeList();
      if (!inCode) {
        html.push("<pre><code>");
        inCode = true;
      } else {
        html.push("</code></pre>");
        inCode = false;
      }
      continue;
    }
    if (inCode) {
      html.push(`${esc(raw)}\n`);
      continue;
    }
    if (!line.trim()) {
      closeList();
      continue;
    }
    if (line.startsWith("### ")) {
      closeList();
      html.push(`<h5>${esc(line.slice(4))}</h5>`);
    } else if (line.startsWith("## ")) {
      closeList();
      html.push(`<h4>${esc(line.slice(3))}</h4>`);
    } else if (line.startsWith("# ")) {
      closeList();
      html.push(`<h3>${esc(line.slice(2))}</h3>`);
    } else if (/^[-*]\s+/.test(line.trim())) {
      if (!inList) {
        html.push("<ul>");
        inList = true;
      }
      html.push(`<li>${esc(line.trim().replace(/^[-*]\s+/, ""))}</li>`);
    } else {
      closeList();
      html.push(`<p>${esc(line)}</p>`);
    }
  }
  closeList();
  if (inCode) html.push("</code></pre>");
  return html.join("") || `<p class="muted">暂无说明文档</p>`;
}

function stopSampleAudio() {
  if (state.sampleAudio) {
    state.sampleAudio.pause();
    state.sampleAudio.currentTime = 0;
    state.sampleAudio = null;
  }
  state.samplePlayingKey = "";
  document.querySelectorAll(".btn-voice-sample").forEach((btn) => {
    btn.disabled = false;
    btn.classList.remove("is-playing");
    btn.textContent = "▶ 试听";
  });
}

function stopAllAudioPreviews() {
  stopSampleAudio();
  preview?.stopAudio();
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

function mergeIncrementalLogs(accLogs, payload) {
  if (Array.isArray(payload.logs)) return payload.logs.slice();
  if (Array.isArray(payload.new_logs) && payload.new_logs.length) {
    return accLogs.concat(payload.new_logs);
  }
  return accLogs;
}

function scheduleImpactPreview() {
  const bar = $("script-impact-bar");
  if (!bar) return;
  clearTimeout(impactPreviewTimer);
  if (!state.dirty || !state.activeSlug || !state.script) {
    bar.hidden = true;
    bar.innerHTML = "";
    return;
  }
  const targetSlug = state.activeSlug;
  impactPreviewTimer = setTimeout(async () => {
    if (!state.dirty || !state.activeSlug || state.activeSlug !== targetSlug || !state.script) {
      bar.hidden = true;
      return;
    }
    try {
      const payload = state.yamlMode ? { yaml: $("yaml-textarea").value } : { script: state.script };
      const res = await api(`/api/projects/${encodeURIComponent(targetSlug)}/impact-preview`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!state.dirty) {
        bar.hidden = true;
        return;
      }
      const parts = [
        `影响：改 ${res.changed_count} 页`,
        `复用 ${res.reused_count} 页`,
        `预计重渲 ${res.estimated_rerender_pct}%`,
      ];
      if (res.narration_lock_will_clear) {
        parts.push(`<span class="badge badge-warn">将解除锁稿</span>`);
      } else if (state.project?.manifest_summary?.narration_locked) {
        parts.push(`<span class="badge badge-ok">保留锁稿</span>`);
      }
      bar.innerHTML = parts.join(" · ");
      bar.hidden = false;
    } catch {
      bar.hidden = true;
    }
  }, 280);
}

function markDirty(flag = true, { edited = true } = {}) {
  state.dirty = Boolean(flag);
  const saveBtn = $("btn-save-script");
  if (saveBtn) saveBtn.textContent = state.dirty ? "保存 *" : "保存";
  const hint = $("draft-autosave-hint");
  if (state.dirty && state.activeSlug && state.script) {
    if (edited) editVersion += 1;
    const stored = saveAutoDraft(state.activeSlug, state.script, {
      yaml: state.yamlMode ? $("yaml-textarea").value : undefined,
      base: draftBase(state.project),
    });
    if (hint) {
      hint.textContent = stored ? "已暂存本地草稿" : "无法暂存草稿，请保存后再离开";
      hint.hidden = false;
    }
  } else if (!state.dirty) {
    if (hint) hint.hidden = true;
  }
  scheduleImpactPreview();
}

function draftBase(project) {
  const stages = project?.stage_state?.stage_map;
  return JSON.stringify([stages?.script?.current_hash, stages?.voice?.current_hash]);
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
    const bar = $("works-running-bar");
    const txt = $("works-running-text");
    if (bar && txt) {
      if (runningTasks > 0) {
        txt.textContent = `当前有 ${runningTasks} 项后台制片任务正在运行`;
        bar.hidden = false;
      } else {
        bar.hidden = true;
      }
    }
  }
}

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
    <span class="env-pill" title="Chrome 渲染引擎"><span class="env-dot ${s.chrome ? "is-ok" : "is-warn"}"></span><span class="env-pill-text">Chrome</span></span>
    <span class="env-pill" title="LibreOffice PPT 渲染"><span class="env-dot ${s.libreoffice ? "is-ok" : "is-warn"}"></span><span class="env-pill-text">Office</span></span>
    <span class="env-pill" title="${esc(polishLabel)}"><span class="env-dot ${backend !== "none" ? "is-ok" : "is-warn"}"></span><span class="env-pill-text">AI</span></span>
  `;

  if ($("settings-polish-status")) {
    $("settings-polish-status").textContent = polishLabel;
    $("settings-polish-status").className = `badge ${backend !== "none" ? "badge-ok" : ""}`;
  }

  const hint = $("ppt-fidelity-hint");
  if (hint) {
    if (s.libreoffice) {
      hint.className = "callout callout-ok";
      hint.textContent = "已检测到 LibreOffice：直接拖入 .pptx 即可高清原版还原。";
    } else {
      hint.className = "callout callout-info";
      hint.textContent = "未安装 LibreOffice：如需 100% 保持原版排版，推荐将同名 .pptx 与导出的 .pdf 一起拖入。";
    }
  }

  ctrls.polishSplit?.setDisabled(backend === "none", "未启用 AI 服务，请前往「系统设置」开启");
  syncIngestGenUI();
}

function syncIngestGenUI() {
  const aiAvailable = state.status?.polish?.backend !== "none";
  const isExpress = state.project?.launch_config?.production_tier === "express";
  const mode = state.unifiedGenMode;
  const btn = $("btn-generate-unified-script");
  const harnessBtn = $("btn-harness-autopilot");
  const hint = $("unified-ai-unavailable-hint");
  if (hint) hint.hidden = !((mode === "ai" || mode === "agent") && !aiAvailable);
  if (harnessBtn) {
    harnessBtn.disabled = !aiAvailable;
  }
  if (btn) {
    if (isExpress) {
      btn.textContent = "一键自动制片 →";
      btn.disabled = false;
    } else if (mode === "agent") {
      btn.textContent = "🤖 策划剧本与视觉方案（关口 ①②）→";
      btn.disabled = !aiAvailable;
    } else if (mode === "ai") {
      btn.textContent = "生成分镜并进入编排 →";
      btn.disabled = !aiAvailable;
    } else {
      btn.textContent = "快速拆解分镜 →";
      btn.disabled = false;
    }
  }
}

/* ============================================================
   Navigation & Hash Routing
   ============================================================ */
function setActiveNavItem(viewName) {
  if (viewName !== "queue") {
    for (const es of queueStreams.values()) es.close();
    queueStreams.clear();
  }
  state.activeView = viewName;
  document.querySelectorAll(".nav-item[data-view]").forEach((btn) => {
    const active = btn.dataset.view === viewName;
    btn.classList.toggle("is-active", active);
    if (active) btn.setAttribute("aria-current", "page");
    else btn.removeAttribute("aria-current");
  });
  document.querySelectorAll(".view-panel").forEach((panel) => {
    panel.classList.toggle("is-active", panel.id === `view-${viewName}`);
  });
}

function switchAssetsTab(tab, { syncHash = true } = {}) {
  const next = tab === "skills" ? "skills" : "voices";
  state.assetsTab = next;
  $("tab-assets-voices")?.setAttribute("aria-selected", String(next === "voices"));
  $("tab-assets-voices")?.setAttribute("aria-checked", String(next === "voices"));
  $("tab-assets-skills")?.setAttribute("aria-selected", String(next === "skills"));
  $("tab-assets-skills")?.setAttribute("aria-checked", String(next === "skills"));
  $("assets-pane-voices").hidden = next !== "voices";
  $("assets-pane-skills").hidden = next !== "skills";
  if (syncHash) navigate({ view: "assets", assetsTab: next });
  if (next === "voices") renderVoicesView();
  else loadSkills().catch((e) => showToast(e.message, "err"));
}

function switchView(viewName, { skipFetch = false, syncHash = true, clearProject = false } = {}) {
  stopAllAudioPreviews();
  setActiveNavItem(viewName);

  if (viewName === "works" && clearProject) {
    workspaceVersion += 1;
    clearInlineTaskStream();
    state.activeSlug = null;
    state.project = null;
    state.script = null;
    state.yamlMode = false;
    markDirty(false);
    $("projects-list-view").hidden = false;
    $("project-workspace-view").hidden = true;
    renderWorksListView();
  }

  if (syncHash) {
    if (viewName === "works") {
      navigate({ view: "works", slug: clearProject ? "" : (state.activeSlug || ""), step: state.activeStep || "ingest" });
    } else if (viewName === "assets") {
      navigate({ view: "assets", assetsTab: state.assetsTab });
    } else {
      navigate({ view: viewName });
    }
  }

  if (skipFetch) return;
  if (viewName === "works") {
    loadDashboard().catch(() => {});
    api("/api/projects").then((d) => {
      state.projects = d.projects || [];
      renderWorksListView();
    }).catch(() => {});
  } else if (viewName === "queue") {
    loadTasks().catch((e) => showToast(e.message, "err"));
  } else if (viewName === "assets") {
    loadVoicesAndSettings().catch(() => {});
    if (state.assetsTab === "skills") loadSkills().catch(() => {});
  } else if (viewName === "settings") {
    $("btn-settings-return-work").hidden = !state.activeSlug;
    loadVoicesAndSettings().catch((e) => showToast(e.message, "err"));
  }
}

function switchStep(stepId, { syncHash = true } = {}) {
  const safe = ["ingest", "edit", "export"].includes(stepId) ? stepId : "ingest";
  stopAllAudioPreviews();
  state.activeStep = safe;

  document.querySelectorAll("#studio-step-bar .studio-step-tab").forEach((btn) => {
    const active = btn.dataset.step === safe;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", String(active));
  });
  for (const sid of ["ingest", "edit", "export"]) {
    const panel = $(`step-panel-${sid}`);
    if (panel) panel.classList.toggle("is-active", sid === safe);
  }

  if (syncHash && state.activeSlug && $("nav-works").getAttribute("aria-current") === "page") {
    const sc = state.script?.scenes?.[state.activeSceneIdx];
    navigate({
      view: "works",
      slug: state.activeSlug,
      step: safe,
      sceneId: safe === "edit" && sc ? sc.id : "",
    });
  }

  if (safe === "edit") {
    renderEditorPanels();
    if (state.script) requestAnimationFrame(() => refreshPreview());
  } else if (safe === "ingest") {
    syncActiveDirectorTaskProgress();
  } else if (safe === "export") {
    renderExportPanel();
  }
}

async function applyRoute(route) {
  if (!route) return;
  if (route.view === "works") {
    setActiveNavItem("works");
    if (route.slug) {
      if (state.activeSlug !== route.slug || !state.project) {
        await openProjectWorkspace(route.slug, route.step || "ingest", { syncHash: false, sceneId: route.sceneId || "" });
      } else {
        if (route.sceneId && state.script?.scenes) {
          const idx = state.script.scenes.findIndex((s) => s.id === route.sceneId);
          if (idx >= 0) state.activeSceneIdx = idx;
        }
        switchStep(route.step || "ingest", { syncHash: false });
      }
    } else {
      workspaceVersion += 1;
      clearInlineTaskStream();
      state.activeSlug = null;
      state.project = null;
      state.script = null;
      markDirty(false);
      $("projects-list-view").hidden = false;
      $("project-workspace-view").hidden = true;
      renderWorksListView();
    }
    return;
  }
  if (route.view === "queue") {
    switchView("queue", { syncHash: false });
    return;
  }
  if (route.view === "assets") {
    setActiveNavItem("assets");
    switchAssetsTab(route.assetsTab || "voices", { syncHash: false });
    return;
  }
  if (route.view === "settings") {
    switchView("settings", { syncHash: false });
  }
}

/* ============================================================
   Dashboard & Works Home
   ============================================================ */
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
      updateSidebarBadges({
        projectCount: dash.kpis?.total_projects ?? state.projects.length,
        runningTasks: dash.kpis?.running_tasks ?? state.taskStats.active ?? 0,
      });
      return dash;
    })
    .finally(() => {
      dashboardInFlight = null;
    });
  return dashboardInFlight;
}

function workStatusBadge(p) {
  const delivery = p.stage_state?.delivery;
  if (p.has_video && delivery?.video_status === "stale") return { text: "有旧片 · 待更新", cls: "badge-warn" };
  if (p.has_video && delivery?.qa_status === "passed") return { text: "已出片", cls: "badge-ok" };
  if (p.has_video && delivery?.qa_status === "warning") return { text: "已出片 · 有提示", cls: "badge-warn" };
  if (p.has_video) return { text: delivery?.qa_status === "failed" ? "成片质检异常" : "有成片 · 待核验", cls: "badge-warn" };
  if (p.has_script) return { text: "编排中", cls: "badge-accent" };
  return { text: "待导入", cls: "" };
}

function renderWorksListView() {
  const grid = $("projects-cards-grid");
  if (!grid) return;
  const query = state.projectSearch.trim().toLowerCase();
  const typeFilter = state.projectTypeFilter;
  const filtered = state.projects.filter((p) => {
    const pt = normalizeProjectType(p.project_type, p);
    if (typeFilter === "ppt" && pt !== "ppt") return false;
    if (typeFilter === "article" && pt === "ppt") return false;
    if (query) {
      const hay = `${p.slug} ${p.title || ""} ${p.skill_id || ""}`.toLowerCase();
      if (!hay.includes(query)) return false;
    }
    return true;
  });

  $("project-list-count").textContent = `${state.projects.length} 个作品`;
  $("btn-works-new-project").hidden = state.projects.length === 0;
  updateSidebarBadges({ projectCount: state.projects.length });

  grid.innerHTML = "";
  if (!filtered.length) {
    grid.innerHTML = `
      <div class="dash-empty" style="grid-column:1/-1;padding:48px 20px;">
        <div style="margin-bottom:12px;font-size:14px;">${
          state.projects.length ? "没有匹配筛选条件的作品" : "还没有任何作品，点击下方按钮开始创作你的第一部视频"
        }</div>
        ${state.projects.length ? "" : `<button type="button" class="btn btn-primary" id="btn-empty-new-work">+ 新建第一个作品</button>`}
      </div>`;
    grid.querySelector("#btn-empty-new-work")?.addEventListener("click", openNewProjectModal);
    return;
  }

  for (const p of filtered) {
    const pt = normalizeProjectType(p.project_type, p);
    const tm = PROJECT_TYPE_META[pt] || PROJECT_TYPE_META.markdown;
    const badge = workStatusBadge(p);
    const next = p.has_video ? "export" : p.has_script ? "edit" : "ingest";
    const nextLabel = p.has_video
      ? p.stage_state?.delivery?.video_status === "stale" ? "更新成片 →" : "查看交付 →"
      : p.has_script ? "继续编排 →" : "导入素材 →";
    const skillLabel = selectProjectSkillLabel(p, state.skills);
    const card = document.createElement("article");
    card.className = "project-card";
    card.dataset.projectCard = p.slug;
    card.innerHTML = `
      <div class="project-card-top">
        <div style="min-width:0;flex:1;">
          <div class="project-card-title-wrap">
            <h4 class="project-card-title">${esc(p.title || p.slug)}</h4>
            <span class="badge ${tm.cls}">${esc(tm.label)}</span>
          </div>
          <div class="project-card-slug">${p.scene_count || 0} 页 · ${esc(p.aspect_ratio || "16:9")} · ${esc(skillLabel)}</div>
        </div>
        <span class="badge ${badge.cls}">${esc(badge.text)}</span>
      </div>
      <div class="project-card-foot">
        <button type="button" class="btn btn-ghost btn-sm" data-del-proj="${esc(p.slug)}">删除</button>
        <button type="button" class="btn btn-primary btn-sm" data-open-proj="${esc(p.slug)}">${nextLabel}</button>
      </div>
    `;
    card.querySelector("[data-open-proj]").addEventListener("click", () => {
      openProjectWorkspace(p.slug, next).catch((err) => showToast(err.message, "err"));
    });
    card.querySelector("[data-del-proj]").addEventListener("click", () => deleteProjectWithConfirm(p.slug));
    grid.appendChild(card);
  }
}

/* ============================================================
   Project Workspace (1 Compact Top Bar + 3 Free Steps)
   ============================================================ */
function initProjectMoreMenu() {
  const host = $("ctrl-project-more-menu");
  if (!host) return;
  createDropdownMenuButton(host, {
    label: "⋯",
    ariaLabel: "作品更多操作",
    items: () => [
      {
        label: state.yamlMode ? "返回可视化编辑" : "高级源码编辑 (YAML)",
        disabled: !state.script,
        disabledReason: "需先生成分镜脚本",
        onSelect: async () => {
          if (state.dirty) {
            try {
              await saveCurrentScript(true);
            } catch (err) {
              showToast(err.message, "err");
              return;
            }
          }
          state.yamlMode = !state.yamlMode;
          if (state.yamlMode && state.project?.script_yaml) {
            $("yaml-textarea").value = state.project.script_yaml;
          }
          switchStep("edit");
          renderEditorViewMode();
        },
      },
      { divider: true },
      {
        label: "恢复上一次讲稿备份",
        disabled: !state.project?.has_polish_backup,
        onSelect: () => undoPolish(),
      },
      {
        label: "删除作品",
        danger: true,
        onSelect: () => {
          if (state.activeSlug) deleteProjectWithConfirm(state.activeSlug);
        },
      },
    ],
  });
}

async function openProjectWorkspace(slug, targetStep = "", { syncHash = true, sceneId = "" } = {}) {
  const opening = ++workspaceVersion;
  stopAllAudioPreviews();
  clearInlineTaskStream();
  state.buildES?.close();
  state.buildES = null;
  state.currentBuildJobId = null;
  if ($("ingest-task-progress")) $("ingest-task-progress").hidden = true;
  if ($("script-task-progress")) $("script-task-progress").hidden = true;
  if ($("cards-task-progress")) $("cards-task-progress").hidden = true;
  if (state.activeSlug !== slug) {
    state.pptFiles = [];
    if ($("ingest-url-input")) $("ingest-url-input").value = "";
    if ($("md-paste-content")) $("md-paste-content").value = "";
    $("ppt-file-input").value = "";
    $("ppt-selected-files").textContent = "推荐同名 .pptx 与导出的 .pdf 一起拖入，兼顾原画精度与备注";
    $("md-paste-filename").value = "article.md";
    $("ppt-auto-narrate").checked = false;
  }
  const project = await api(`/api/projects/${encodeURIComponent(slug)}`);
  if (workspaceVersion !== opening) return;
  state.activeSlug = slug;
  state.project = project;
  $("draft-brief").value = project.launch_config?.focus_brief || "";
  $("build-skip-clean").checked = project.launch_config?.production_tier === "preview";
  $("btn-ingest-ppt").disabled = false;
  $("btn-export-cards").disabled = false;
  $("btn-export-cards").textContent = "导出封面 + 图文卡";
  if (state.status?.polish?.backend === "none") {
    state.unifiedGenMode = "rule";
    ctrls.unifiedGenMode?.setValue("rule");
  }
  ctrls.polishSplit?.setBusy(false);
  state.script = state.project.script ? structuredClone(state.project.script) : null;
  state.activeSceneIdx = 0;
  state.activeBeatIdx = 0;
  state.activeLineIdx = 0;
  state.sceneSearch = "";
  state.filterAttentionOnly = false;
  state.unlockPptAdvanced = false;
  state.yamlMode = false;
  if ($("scene-search-input")) $("scene-search-input").value = "";
  markDirty(false);

  if (sceneId && state.script?.scenes) {
    const foundIdx = state.script.scenes.findIndex((s) => s.id === sceneId);
    if (foundIdx >= 0) state.activeSceneIdx = foundIdx;
  }

  // Restore local auto-draft notice if user had unsaved edits before closing
  const draft = loadAutoDraft(slug);
  if (draft && state.script) {
    const different = typeof draft.yaml === "string"
      ? draft.yaml !== project.script_yaml
      : JSON.stringify(draft.script) !== JSON.stringify(state.script);
    if (!different) {
      clearAutoDraft(slug);
    } else if (!draft.base || draft.base === draftBase(project) || await confirmDialog({
      title: "恢复本地草稿",
      message: "磁盘上的讲稿自暂存后已更新。可以将本地草稿载入编辑器，检查后再决定是否保存。",
      confirmLabel: "载入草稿",
      danger: false,
    })) {
      if (workspaceVersion !== opening) return;
      state.script = draft.script;
      state.yamlMode = typeof draft.yaml === "string";
      $("yaml-textarea").value = draft.yaml ?? project.script_yaml ?? "";
      markDirty(true);
      showToast("已恢复未保存的本地草稿。", "ok");
    }
  }
  if (workspaceVersion !== opening) return;

  $("projects-list-view").hidden = true;
  $("project-workspace-view").hidden = false;
  setActiveNavItem("works");
  renderProjectHeader();
  renderFocusedIngestCard();
  renderEditorPanels();
  renderExportPanel();

  const desiredStep = targetStep || (state.script ? "edit" : "ingest");
  switchStep(desiredStep, { syncHash });
  syncActiveDirectorTaskProgress();
}

function renderProjectHeader() {
  const p = state.project;
  if (!p) return;
  $("active-project-title").textContent = state.script?.meta?.title || p.slug;
  const skillBadge = $("active-project-skill-badge");
  if (skillBadge) {
    skillBadge.textContent = selectProjectSkillLabel(p, state.skills);
  }
  initProjectMoreMenu();
}

function renderFocusedIngestCard() {
  const p = state.project;
  if (!p) return;
  const pptMode = isPptProject(p);
  $("ingest-card-ppt").hidden = !pptMode;
  $("ingest-card-unified").hidden = pptMode;
  const harnessBtn = $("btn-harness-autopilot");
  if (harnessBtn) harnessBtn.hidden = pptMode;
  $("btn-ingest-ppt").textContent = p.launch_config?.production_tier === "express"
    ? "导入 PPT 并检查是否可直出 →"
    : "导入 PPT 并进入编排 →";

  const summary = selectProjectPresetSummary(p, state.script, state.skills, state);
  if ($("ingest-preset-summary")) $("ingest-preset-summary").textContent = summary;

  const inputs = p.inputs || [];
  $("inputs-count").textContent = `${inputs.length} 个已导入素材`;
  const drawer = $("ingest-assets-drawer");
  if (drawer) drawer.hidden = inputs.length === 0;
  $("inputs-file-list").innerHTML = inputs.length
    ? inputs.map((f) => `<li class="asset-row"><span>${esc(f.name)}</span><span class="mono muted">${(f.size / 1024).toFixed(1)} KB</span></li>`).join("")
    : `<li class="muted">暂无文件</li>`;
  $("ingested-context-view").textContent = p.ingested_context || "暂无解析摘要。";

  if ($("doc-upload-status")) {
    $("doc-upload-status").textContent = inputs.length
      ? `已导入：${inputs.map((f) => f.name).join("、")}`
      : "自动保留标题层级、表格、数据与约束结论";
  }

  $("btn-create-blank-script").textContent = state.script
    ? "替换为新分镜…"
    : "或跳过导入，直接创建空白分镜";
  renderUnifiedInputPane();
  renderDirectorPlanCard();
  syncIngestGenUI();
}

function collectDirectorPlanFromDOM() {
  const base = state.project?.director_plan ? structuredClone(state.project.director_plan) : { scenes: [] };
  base.title = ($("dp-title")?.value || "").trim() || base.title || state.activeSlug || "未命名策划案";
  base.hook = ($("dp-hook")?.value || "").trim();
  const rows = [...document.querySelectorAll("#dp-scenes-list .dp-scene-item")];
  base.scenes = rows.map((row, idx) => {
    const orig = (state.project?.director_plan?.scenes || [])[idx] || {};
    const sid = row.dataset.sceneId || orig.id || `s${String(idx + 1).padStart(2, "0")}`;
    const title = row.querySelector('[data-dp-field="title"]')?.value.trim() || `第 ${idx + 1} 幕`;
    const motion_tone = row.querySelector('[data-dp-field="motion_tone"]')?.value || "light";
    const visual_metaphor = row.querySelector('[data-dp-field="visual_metaphor"]')?.value.trim() || "";
    const spoken_raw = row.querySelector('[data-dp-field="spoken_lines"]')?.value || "";
    const spoken_lines = spoken_raw.split("\n").map((s) => s.trim()).filter(Boolean);
    return {
      ...orig,
      id: sid,
      title,
      motion_tone,
      visual_metaphor,
      spoken_lines: spoken_lines.length ? spoken_lines : [`下面介绍${title}。`],
    };
  });
  return base;
}

function renderDirectorPlanCard() {
  const card = $("director-plan-card");
  if (!card) return;
  const p = state.project;
  const plan = p && !isPptProject(p) ? p.director_plan : null;
  card.hidden = !plan || !Array.isArray(plan.scenes) || !plan.scenes.length;
  if (card.hidden) return;

  $("dp-meta-badge").textContent = `${plan.scenes.length} 幕 · ${plan.aspect_ratio || "3:4"} · ${plan.fps || 60}fps · ${plan.status === "approved" ? "已确认" : "待确认"}`;
  $("dp-title").value = plan.title || "";
  $("dp-hook").value = plan.hook || "";
  const listEl = $("dp-scenes-list");
  listEl.innerHTML = plan.scenes.map((sc, idx) => `
    <div class="dp-scene-item ${sc.motion_tone === "dark" ? "is-dark-tone" : "is-light-tone"}" data-scene-id="${esc(sc.id)}" data-dp-idx="${idx}">
      <div class="dp-scene-head">
        <span class="badge">${esc(sc.id)}</span>
        <input type="text" data-dp-field="title" value="${esc(sc.title || "")}" placeholder="本幕两段式短标题（如：先拆误区：网闸不是防火墙）" />
        <select data-dp-field="motion_tone" aria-label="画布明暗情绪">
          <option value="light" ${sc.motion_tone !== "dark" ? "selected" : ""}>暖石亮场</option>
          <option value="dark" ${sc.motion_tone === "dark" ? "selected" : ""}>炭黑暗场</option>
        </select>
        <button type="button" class="btn btn-ghost btn-sm" data-dp-del="${idx}" title="删除本幕">删除</button>
      </div>
      <div class="form-grid-2">
        <label class="field-stack">
          <span>本幕专属视觉隐喻（画面演什么、怎么动）</span>
          <textarea rows="3" data-dp-field="visual_metaphor" placeholder="描述具体图形与动态演进...">${esc(sc.visual_metaphor || "")}</textarea>
        </label>
        <label class="field-stack">
          <span>口播台词（每行一句，每句 12~24 字）</span>
          <textarea rows="3" data-dp-field="spoken_lines" placeholder="每行一句口播短句...">${esc((sc.spoken_lines || []).join("\n"))}</textarea>
        </label>
      </div>
    </div>
  `).join("");

  listEl.querySelectorAll("[data-dp-del]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = Number(btn.dataset.dpDel);
      const cur = collectDirectorPlanFromDOM();
      if (cur.scenes.length <= 1) {
        showToast("至少保留 1 幕分镜。", "warn");
        return;
      }
      cur.scenes.splice(idx, 1);
      state.project.director_plan = cur;
      renderDirectorPlanCard();
    });
  });
  listEl.querySelectorAll('[data-dp-field="motion_tone"]').forEach((sel) => {
    sel.addEventListener("change", () => {
      const item = sel.closest(".dp-scene-item");
      item?.classList.toggle("is-dark-tone", sel.value === "dark");
      item?.classList.toggle("is-light-tone", sel.value !== "dark");
    });
  });
}

function renderUnifiedInputPane() {
  const mode = state.unifiedInputMode;
  if ($("unified-url-pane")) $("unified-url-pane").hidden = mode !== "url";
  if ($("unified-upload-pane")) $("unified-upload-pane").hidden = mode !== "upload";
  if ($("unified-paste-pane")) $("unified-paste-pane").hidden = mode !== "paste";
  ctrls.unifiedInputMode?.setValue(mode);
}

/* ============================================================
   Step 2: 编排与配音 (Single Stage Iframe + Inline Voice Strip)
   ============================================================ */
function renderEditorViewMode() {
  $("visual-editor-wrap").hidden = state.yamlMode;
  $("yaml-editor-wrap").hidden = !state.yamlMode;
}

function buildVoiceOptions() {
  const options = [];
  const seenSpeakers = new Set();
  for (const c of state.voices.cloned || []) {
    seenSpeakers.add(c.speaker_id);
    const label = c.alias === "my-voice" ? "我的复刻声音" : c.alias;
    options.push({
      value: c.alias,
      label: c.confirmed_for_production ? `${label}（专属）` : `${label}（待激活）`,
    });
  }
  for (const b of state.voices.builtins || []) {
    if (b.profile === "pro") {
      if (b.configured) {
        options.push({ value: "pro", label: "豆包官方音色（默认）" });
        for (const v of VOLC_CURATED_PRESETS) {
          if (!seenSpeakers.has(v.voice)) {
            options.push({ value: `pro:${v.voice}:${v.resource}`, label: `豆包 · ${v.name}` });
          }
        }
      }
    } else if (b.profile === "qwen") {
      if (b.configured) {
        options.push({ value: "qwen", label: "阿里千问语音（默认）" });
        for (const v of state.qwenPresets || []) {
          options.push({ value: `qwen:${v.voice}:${v.model || "qwen3-tts-flash"}`, label: `千问 · ${v.name || v.voice}` });
        }
      }
    } else {
      const lblMap = {
        draft: "macOS 离线语音（免费）",
        free: "Edge 云端语音（免费）",
        "local-hd": "Kokoro 本地语音（免费）",
      };
      options.push({ value: b.profile, label: lblMap[b.profile] || b.label });
    }
  }
  return options;
}

function currentVoiceSelectValue() {
  const tts = state.script?.meta?.tts || {};
  const prof = tts.profile || "draft";
  if (prof === "pro" && tts.voice) return `pro:${tts.voice}:${tts.resource_id || "seed-tts-2.0"}`;
  if (prof === "qwen" && tts.voice) return `qwen:${tts.voice}:${tts.resource_id || "qwen3-tts-flash"}`;
  return prof;
}

function populateInlineVoiceSelect() {
  const sel = $("edit-voice-select");
  if (!sel) return;
  const opts = buildVoiceOptions();
  sel.innerHTML = opts.map((o) => `<option value="${esc(o.value)}">${esc(o.label)}</option>`).join("");
  if (state.script?.meta?.tts) {
    const targetVal = currentVoiceSelectValue();
    sel.value = opts.some((o) => o.value === targetVal) ? targetVal : (opts[0]?.value || "draft");
    const spd = Number(state.script.meta.tts.speed ?? 1.0);
    if ($("edit-voice-speed-range")) $("edit-voice-speed-range").value = String(spd);
    if ($("edit-voice-speed-label")) $("edit-voice-speed-label").textContent = `${spd.toFixed(2)}x`;
  }
}

function renderEditorPanels() {
  syncActiveDirectorTaskProgress();
  const hasScript = Boolean(state.script && Array.isArray(state.script.scenes) && state.script.scenes.length);
  $("edit-empty-state").hidden = hasScript;
  $("editor-content").hidden = !hasScript;
  if (!hasScript) return;

  $("yaml-textarea").value = state.project?.script_yaml || "";
  $("btn-highlight-only").hidden = !state.project?.is_ppt_deck;
  $("outline-footer").hidden = Boolean(state.project?.is_ppt_deck && !state.unlockPptAdvanced);
  renderEditorViewMode();
  populateInlineVoiceSelect();
  renderSceneOutline();
  renderSceneForm();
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
      ? `<div class="outline-empty">暂无需要处理的页面</div>`
      : `<div class="outline-empty">没有匹配「${esc(state.sceneSearch.trim())}」的页面</div>`;
    return;
  }

  listEl.innerHTML = filtered
    .map(({ sc, idx }) => {
      const lineCount = (sc.beats || []).reduce((acc, b) => acc + (b.lines?.length || 0), 0);
      const isSlide = sc.template === "slide_deck" && sc.slide_image;
      const ver = state.project?.asset_version || 0;
      const thumbUrl = isSlide ? `${projectFileUrl(state.activeSlug, sc.slide_image)}${ver ? `?v=${ver}` : ""}` : "";
      const thumbHtml = isSlide ? `<img class="outline-thumb" src="${thumbUrl}" alt="第 ${idx + 1} 页缩略图" loading="lazy" />` : "";
      const scDiags = diagMap[sc.id] || [];
      const hasErr = scDiags.some((d) => d.level === "error");
      const activeDirector = isActiveTask(state.project?.active_director_task);
      const motionBadge = sc.template === "code_motion" && sc.motion_code
        ? `<span class="badge badge-ok" title="已生成 60fps 专属动效代码" style="margin-left:4px;font-size:10px;padding:1px 5px;">60fps</span>`
        : activeDirector && sc.template === "motion_metaphor"
        ? `<span class="badge badge-accent" title="正在后台生成 60fps 专属动效" style="margin-left:4px;font-size:10px;padding:1px 5px;">生成中</span>`
        : "";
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
            <span>第 ${idx + 1} 页${motionBadge}${diagBadge}</span>
            <span>${lineCount} 句</span>
          </div>
          <div class="outline-item-title">${esc(sc.title || `第 ${idx + 1} 页`)}</div>
        </button>`;
    })
    .join("");

  listEl.querySelectorAll(".outline-item").forEach((btn) => {
    btn.addEventListener("click", () => selectSceneByIndex(Number(btn.dataset.sceneIdx)));
  });
}

function selectSceneByIndex(idx) {
  const scenes = state.script?.scenes || [];
  if (!scenes.length) return;
  const safe = Math.max(0, Math.min(scenes.length - 1, idx));
  stopAllAudioPreviews();
  state.activeSceneIdx = safe;
  state.activeBeatIdx = 0;
  state.activeLineIdx = 0;
  ctrls.spotlightSwitch?.setChecked(false);
  preview?.setSpotlightMode(false);
  $("spotlight-active-banner").hidden = true;
  if (state.activeSlug && state.activeStep === "edit") {
    navigate({ view: "works", slug: state.activeSlug, step: "edit", sceneId: scenes[safe].id }, { replace: true });
  }
  renderSceneOutline();
  renderSceneForm();
  refreshPreview();
}

function renderGroupedTemplateOptions(selectedTpl) {
  return TEMPLATE_GROUPS.map(
    (g) =>
      `<optgroup label="${esc(g.label)}">${g.options
        .map(([val, label]) => `<option value="${esc(val)}" ${selectedTpl === val ? "selected" : ""}>${esc(label)}</option>`)
        .join("")}</optgroup>`
  ).join("");
}

function syncCutawayStages() {
  const select = $("cutaway-stage-select");
  const engine = $("stage-iframe").contentWindow?.CutawayEngine;
  if (!select || !engine) return;
  const cutaway_preset = document.querySelector('[data-sc-field="cutaway_preset"]').value;
  for (const option of select.options) {
    option.textContent = option.value + " " + engine.stageName({cutaway_preset, cutaway_stage: option.value});
  }
}

function renderSceneForm() {
  const scenes = state.script?.scenes || [];
  const sc = scenes[state.activeSceneIdx];
  const container = $("scene-form-container");
  if (!sc || !container) return;

  const imageAssets = (state.project?.inputs || []).filter((f) => f.is_image).map((f) => f.path);
  const slideAssets = state.project?.slides || [];
  const isSlideDeck = sc.template === "slide_deck";
  const isLockedPpt = isSlideDeck && !state.unlockPptAdvanced;

  $("ctrl-spotlight-switch").hidden = !isSlideDeck;
  $("btn-spotlight-clear").hidden = !isSlideDeck;

  const activeBeat = sc.beats?.[state.activeBeatIdx];
  const hasSpot = Boolean(activeBeat?.spotlight);
  $("btn-spotlight-clear").disabled = !hasSpot;

  let headerExtraHtml = "";
  let bodyFieldsHtml = "";

  if (isLockedPpt) {
    const pm = state.project?.ppt_meta;
    const sm = pm?.slides_meta?.[sc.id];
    const aiAvailable = state.status?.polish?.backend !== "none";
    const sourceBadge = sm?.has_notes
      ? `<span class="badge badge-ok">来自演讲者备注</span>`
      : sm?.used_ocr
      ? `<span class="badge badge-accent">OCR 提取</span>`
      : sm
      ? `<span class="badge badge-warn">无备注 · 可自动补稿</span>`
      : "";
    headerExtraHtml = `
      <div class="callout callout-info" style="margin-bottom:0;">
        <div>
          <strong>原版 PPT 画面已锁定</strong> ${sourceBadge}
        </div>
        <div class="btn-group">
          <button type="button" class="btn btn-highlight btn-sm" id="btn-ppt-highlight-scene" ${!aiAvailable ? "disabled" : ""}>✨ 标重点(锁稿)</button>
          <button type="button" class="btn btn-secondary btn-sm" id="btn-ppt-narrate-scene" ${!aiAvailable ? "disabled" : ""}>生成本页讲稿</button>
          <button type="button" class="btn-link" id="btn-toggle-ppt-adv">高级字段</button>
        </div>
      </div>
      <div class="form-grid-2">
        <label class="field-stack">
          <span>PPT 画面构图</span>
          <select data-sc-field="framing">
            <option value="full" ${(sc.framing || "full") === "full" ? "selected" : ""}>全屏铺满叠加字幕</option>
            <option value="safe" ${sc.framing === "safe" ? "selected" : ""}>安全留边防遮挡</option>
          </select>
        </label>
        <label class="field-stack">
          <span>切页动画</span>
          <select data-sc-field="transition">
            <option value="auto" ${(sc.transition || "auto") === "auto" ? "selected" : ""}>跟随作品设置</option>
            <option value="fade" ${sc.transition === "fade" ? "selected" : ""}>平滑淡化</option>
            <option value="push" ${sc.transition === "push" ? "selected" : ""}>向左推进</option>
            <option value="cover" ${sc.transition === "cover" ? "selected" : ""}>滑入覆盖</option>
            <option value="wipe" ${sc.transition === "wipe" ? "selected" : ""}>横向擦除</option>
            <option value="zoom" ${sc.transition === "zoom" ? "selected" : ""}>缩放叠化</option>
            <option value="none" ${sc.transition === "none" ? "selected" : ""}>无动画直切</option>
          </select>
        </label>
      </div>`;
  } else {
    let templateFieldsHtml = "";
    if (isSlideDeck) {
      const opts = [...new Set([sc.slide_image, ...slideAssets].filter(Boolean))];
      templateFieldsHtml = `
        <div class="callout callout-warn" style="margin-bottom:0;">
          <span>高级编辑模式</span>
          <button type="button" class="btn-link" id="btn-toggle-ppt-adv">返回 PPT 锁定模式</button>
        </div>
        <label class="field-stack">
          <span>幻灯片图片路径</span>
          <input data-sc-field="slide_image" list="slide-image-list" type="text" value="${esc(sc.slide_image)}" />
          <datalist id="slide-image-list">${opts.map((o) => `<option value="${esc(o)}"></option>`).join("")}</datalist>
        </label>`;
    } else if (sc.template === "split_media") {
      const opts = [...new Set([sc.media_path, ...imageAssets].filter(Boolean))];
      templateFieldsHtml = `
        <div class="form-grid-2">
          <label class="field-stack">
            <span>配图路径</span>
            <input data-sc-field="media_path" list="media-asset-list" type="text" value="${esc(sc.media_path)}" />
            <datalist id="media-asset-list">${opts.map((o) => `<option value="${esc(o)}"></option>`).join("")}</datalist>
          </label>
          <label class="field-stack">
            <span>配图说明</span>
            <input data-sc-field="media_caption" type="text" value="${esc(sc.media_caption)}" />
          </label>
        </div>`;
    } else if (sc.template === "quote_code") {
      templateFieldsHtml = `
        <label class="field-stack"><span>金句内容</span><input data-sc-field="quote" type="text" value="${esc(sc.quote)}" /></label>
        <div class="form-grid-2">
          <label class="field-stack"><span>出处 / 作者</span><input data-sc-field="author" type="text" value="${esc(sc.author)}" /></label>
          <label class="field-stack"><span>代码语言</span><input data-sc-field="code_lang" type="text" value="${esc(sc.code_lang)}" /></label>
        </div>
        <label class="field-stack"><span>代码片段（选填）</span><textarea data-sc-field="code" rows="4" class="mono">${esc(sc.code)}</textarea></label>`;
    } else if (sc.template === "quote_excerpt") {
      const hlText = Array.isArray(sc.excerpt_highlights) ? sc.excerpt_highlights.join("\n") : "";
      templateFieldsHtml = `
        <label class="field-stack"><span>原文摘录</span><textarea data-sc-field="quote" rows="3">${esc(sc.quote)}</textarea></label>
        <label class="field-stack"><span>来源标题与页码</span><input data-sc-field="excerpt_source" type="text" placeholder="例如：2026 年度报告 · 第 12 页" value="${esc(sc.excerpt_source)}" /></label>
        <label class="field-stack"><span>逐段高亮片段（每行一条）</span><textarea id="excerpt-highlights-textarea" rows="3">${esc(hlText)}</textarea></label>`;
    } else if (sc.template === "metric_chart") {
      templateFieldsHtml = `
        <div class="form-grid-2">
          <label class="field-stack"><span>数值单位（选填）</span><input data-sc-field="chart_unit" type="text" placeholder="例如：% / ms / 倍" value="${esc(sc.chart_unit)}" /></label>
          <label class="field-stack"><span>刻度上限（选填）</span><input id="chart-max-input" type="number" step="any" min="0" placeholder="自动取最大项" value="${sc.chart_max ?? ""}" /></label>
        </div>`;
    } else if (sc.template === "keyword_morph") {
      templateFieldsHtml = `
        <div class="form-grid-2">
          <label class="field-stack"><span>前缀锚词</span><input data-sc-field="morph_prefix" type="text" value="${esc(sc.morph_prefix)}" /></label>
          <label class="field-stack"><span>后缀锚词</span><input data-sc-field="morph_suffix" type="text" value="${esc(sc.morph_suffix)}" /></label>
        </div>
        <div class="form-grid-2">
          <label class="field-stack"><span>原词（将被划线替换）</span><input data-sc-field="morph_from" type="text" value="${esc(sc.morph_from)}" /></label>
          <label class="field-stack"><span>新词（替换呈现）</span><input data-sc-field="morph_to" type="text" value="${esc(sc.morph_to)}" /></label>
        </div>`;
    } else if (sc.template === "cutaway_3d") {
      const curPreset = sc.cutaway_preset || (sc.cutaway_spec ? "custom" : "ac_heat_pump");
      const curStage = Number(sc.cutaway_stage || 1);
      templateFieldsHtml = `
        <div class="form-grid-2">
          <label class="field-stack">
            <span>剖面预设</span>
            <select data-sc-field="cutaway_preset">
              <option value="ac_heat_pump" ${curPreset === "ac_heat_pump" ? "selected" : ""}>空调热量搬运（5 阶段内置）</option>
              <option value="jet_engine" ${curPreset === "jet_engine" ? "selected" : ""}>喷气式涡扇发动机（5 阶段内置）</option>
              <option value="heart_circulation" ${curPreset === "heart_circulation" ? "selected" : ""}>人体心脏双循环（5 阶段内置）</option>
              <option value="mechanical_watch" ${curPreset === "mechanical_watch" ? "selected" : ""}>机械表擒纵机构（5 阶段内置）</option>
              <option value="chip_transistor" ${curPreset === "chip_transistor" ? "selected" : ""}>芯片 MOSFET 晶体管（5 阶段内置）</option>
              <option value="custom" ${curPreset === "custom" ? "selected" : ""}>自定义 3D 剖面（JSON 规格）</option>
            </select>
          </label>
          <label class="field-stack">
            <span>剖面阶段</span>
            <select id="cutaway-stage-select">
              ${[1,2,3,4,5].map(n => `<option value="${n}" ${curStage === n ? "selected" : ""}>阶段 ${n}</option>`).join("")}
            </select>
          </label>
        </div>`;
    } else if (sc.template === "code_motion") {
      const curTone = sc.motion_tone || "auto";
      templateFieldsHtml = `
        <div class="form-grid-2">
          <label class="field-stack">
            <span>画布明暗情绪</span>
            <select data-sc-field="motion_tone">
              <option value="auto" ${curTone === "auto" ? "selected" : ""}>自动交替</option>
              <option value="light" ${curTone === "light" ? "selected" : ""}>暖石纸底（亮场）</option>
              <option value="dark" ${curTone === "dark" ? "selected" : ""}>炭黑转折（暗场）</option>
            </select>
          </label>
          <div class="field-stack" style="justify-content:flex-end;">
            <span>AI 专属动效（60fps 弹簧 + X-Ray 防压字自检）</span>
            <button type="button" class="btn btn-primary btn-sm" id="btn-gen-motion-code">✨ AI 重新生成本幕专属动效</button>
          </div>
        </div>
        <label class="field-stack">
          <span>视觉隐喻构思（可选，告诉 AI 这幕想画什么画面）</span>
          <input data-sc-field="motion_concept" type="text" placeholder="例如：光刻机多面镜片折射光束聚焦到 3nm 晶圆..." value="${esc(sc.motion_concept || "")}" />
        </label>
        <details style="margin-top:6px;">
          <summary class="muted" style="cursor:pointer;font-size:12.5px;">展开查看 / 微调本幕动效代码 (render(ctx, M))</summary>
          <textarea data-sc-field="motion_code" rows="9" class="mono" style="margin-top:6px;font-size:12px;line-height:1.45;" placeholder="M.headline(M.scene.title); ...">${esc(sc.motion_code || "")}</textarea>
        </details>`;
    } else if (["motion_metaphor", "motion_ui_card", "motion_matrix", "motion_trend"].includes(sc.template)) {
      const curTone = sc.motion_tone || "auto";
      const curVariant = sc.motion_variant || "";
      const variantOptions =
        sc.template === "motion_metaphor"
          ? [
              ["wall_bypass", "撞墙弹回与穿墙突破 (wall_bypass)"],
              ["bridge_flow", "极简无框节点流光 (bridge_flow)"],
              ["ladder_steps", "阶梯跃迁攀升 (ladder_steps)"],
            ]
          : sc.template === "motion_ui_card"
            ? [
                ["tamper_diff", "红线划除篡改 + 鼠标点击 (tamper_diff)"],
                ["announcement", "公告逐词显现 + 盖章 (announcement)"],
                ["social_quote", "社媒证言卡 + 人像圆点 (social_quote)"],
              ]
            : sc.template === "motion_trend"
              ? [
                  ["combo", "营收柱状 + 同比折线 + 多米诺 (combo)"],
                  ["line", "指数趋势曲线 (line)"],
                  ["big_number", "滚动大数字冲击 (big_number)"],
                ]
              : [["", "孤点裂变象形矩阵 + 飙升弧线"]];
      templateFieldsHtml = `
        <div class="form-grid-2">
          <label class="field-stack">
            <span>画布明暗情绪</span>
            <select data-sc-field="motion_tone">
              <option value="auto" ${curTone === "auto" ? "selected" : ""}>自动交替</option>
              <option value="light" ${curTone === "light" ? "selected" : ""}>暖石纸底（亮场）</option>
              <option value="dark" ${curTone === "dark" ? "selected" : ""}>炭黑转折（暗场）</option>
            </select>
          </label>
          <label class="field-stack">
            <span>动效形态</span>
            <select data-sc-field="motion_variant">
              ${variantOptions.map(([val, lbl]) => `<option value="${esc(val)}" ${curVariant === val ? "selected" : ""}>${esc(lbl)}</option>`).join("")}
            </select>
          </label>
        </div>
        ${sc.template === "motion_matrix" || sc.template === "motion_trend" ? `
        <div class="form-grid-2">
          <label class="field-stack"><span>数值单位（如 家 / 亿元）</span><input data-sc-field="chart_unit" type="text" value="${esc(sc.chart_unit)}" /></label>
          <label class="field-stack"><span>最大值上限（可选）</span><input data-sc-field="chart_max" type="number" step="any" value="${esc(sc.chart_max ?? "")}" /></label>
        </div>` : ""}`;
    } else if (sc.template === "comparison") {
      templateFieldsHtml = `
        <div class="form-grid-2">
          <label class="field-stack"><span>左栏标题</span><input data-sc-field="left_title" type="text" value="${esc(sc.left_title)}" /></label>
          <label class="field-stack"><span>右栏标题</span><input data-sc-field="right_title" type="text" value="${esc(sc.right_title)}" /></label>
        </div>`;
    }

    if (sc.template !== "slide_deck" && sc.template !== "code_motion") {
      templateFieldsHtml += `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-top:4px;padding:8px 12px;border-radius:10px;background:rgba(168,68,53,0.06);border:1px solid rgba(168,68,53,0.16);">
          <span style="font-size:12.5px;color:var(--text-muted);">想让这一幕摆脱通用模板，长出贴合主题的专属动效？</span>
          <button type="button" class="btn btn-secondary btn-sm" id="btn-gen-motion-code">✨ AI 定制本幕专属动效</button>
        </div>`;
    }

    const showItems = ["bullets", "split_media", "flow", "timeline", "cause_chain", "metric_chart", "cutaway_3d", "motion_metaphor", "motion_ui_card", "motion_matrix", "motion_trend", "summary"].includes(sc.template);
    const itemsHtml = showItems
      ? `
        <div class="sub-card">
          <div class="sub-card-head">
            <span>画面要点 (${(sc.items || []).length})</span>
            <button type="button" class="btn btn-ghost btn-sm" id="btn-add-item">+ 添加要点</button>
          </div>
          ${(sc.items || [])
            .map(
              (it, idx) => `
            <div class="form-grid-2" style="align-items:center;">
              <div style="display:flex;gap:6px;">
                <input type="text" style="width:78px;" data-item-idx="${idx}" data-item-field="icon" placeholder="图标" title="可选 SVG 图标名，如 brain / cpu / shield / chart" value="${esc(it.icon || "")}" />
                <input type="text" style="flex:1;" data-item-idx="${idx}" data-item-field="title" placeholder="要点标题" value="${esc(it.title)}" />
              </div>
              <div style="display:flex;gap:6px;">
                ${sc.template === "metric_chart" ? `<input type="text" style="width:82px;" data-item-idx="${idx}" data-item-field="value" placeholder="数值" value="${esc(it.value || "")}" />` : ""}
                <input type="text" style="flex:1;" data-item-idx="${idx}" data-item-field="detail" placeholder="说明" value="${esc(it.detail)}" />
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
          <span>版式模板</span>
          <select data-sc-field="template">${renderGroupedTemplateOptions(sc.template)}</select>
        </label>
        <label class="field-stack">
          <span>${COPY.sceneTitleLabel}</span>
          <input data-sc-field="title" type="text" value="${esc(sc.title)}" />
        </label>
      </div>
      ${
        sc.template === "hero" || sc.template === "section"
          ? `<div class="form-grid-2">
              <label class="field-stack"><span>${COPY.sceneSubtitleLabel}</span><input data-sc-field="subtitle" type="text" value="${esc(sc.subtitle)}" /></label>
              <label class="field-stack"><span>角标 / 章节号</span><input data-sc-field="${sc.template === "section" ? "chapter_number" : "tag"}" type="text" value="${esc(sc.template === "section" ? sc.chapter_number : sc.tag)}" /></label>
            </div>`
          : ""
      }
      ${templateFieldsHtml}
      ${itemsHtml}
    `;
  }

  const rawEvList = Array.isArray(sc.evidence) ? sc.evidence : [];
  const seenEv = new Set();
  const evidenceList = rawEvList.filter((ev) => {
    const k = `${String(ev?.source || "").trim()}|${String(ev?.section || "").trim()}|${ev?.page ?? ""}`;
    if (seenEv.has(k)) return false;
    seenEv.add(k);
    return true;
  });
  const firstSrcName = evidenceList.length
    ? (String(evidenceList[0]?.source || "").trim().split("/").pop() || "原文")
    : "";
  const evidenceChipsHtml = evidenceList.length
    ? `<details class="scene-evidence-details">
        <summary>依据出处（${evidenceList.length} 处 · ${esc(firstSrcName)}）</summary>
        <div class="scene-evidence-list">
          ${evidenceList
            .map((ev) => {
              const rawSrc = String(ev?.source || "").trim();
              const baseName = rawSrc ? rawSrc.split("/").pop() : "来源";
              const pagePart = ev?.page ? ` · 第 ${esc(ev.page)} 页` : ev?.section ? ` · ${esc(ev.section)}` : "";
              return `<span class="badge" title="${esc(ev?.excerpt || rawSrc)}" style="font-weight:500;">${esc(baseName)}${pagePart}</span>`;
            })
            .join("")}
        </div>
      </details>`
    : "";

  const activeDiags = (state.project?.scene_diagnostics || {})[sc.id] || [];
  const diagStripHtml = activeDiags.length
    ? `<div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:6px;">
        ${activeDiags
          .map((d) => `<span class="badge ${d.level === "error" ? "badge-err" : "badge-warn"}" style="font-weight:500;">${esc(d.message)}</span>`)
          .join("")}
      </div>`
    : "";

  const beatsHtml = (sc.beats || [])
    .map((b, bi) => {
      const spotText = b.spotlight ? ` · 聚光框已设置` : "";
      return `
        <div class="sub-card">
          <div class="sub-card-head">
            <span>${esc(COPY.beatLabel(bi))}${isSlideDeck ? spotText : ""}</span>
            <div class="btn-group">
              <button type="button" class="btn btn-ghost btn-sm" data-focus-beat="${bi}">预览此段</button>
              <button type="button" class="btn btn-ghost btn-sm" data-add-line="${bi}">+ 加一句</button>
              ${sc.beats.length > 1 ? `<button type="button" class="btn btn-danger btn-sm" data-del-beat="${bi}">删段</button>` : ""}
            </div>
          </div>
          ${(b.lines || [])
            .map((ln, li) => {
              const len = (ln.text || "").trim().length;
              return `
                <div class="line-row">
                  <input type="text" data-beat-idx="${bi}" data-line-idx="${li}" value="${esc(ln.text)}" placeholder="输入单句口播与字幕（建议 ≤24 字）" />
                  <span class="char-count ${len > 26 ? "is-long" : ""}">${len}/26字</span>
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
        <strong>第 ${state.activeSceneIdx + 1} 页</strong>
        <span class="muted" style="margin-left:8px;">${esc(sc.title || `第 ${state.activeSceneIdx + 1} 页`)}</span>
      </div>
      <div class="btn-group">
        ${
          !isLockedPpt
            ? `<button type="button" class="btn btn-ghost btn-sm" id="btn-move-scene-up" ${state.activeSceneIdx === 0 ? "disabled" : ""}>↑</button>
               <button type="button" class="btn btn-ghost btn-sm" id="btn-move-scene-down" ${state.activeSceneIdx === scenes.length - 1 ? "disabled" : ""}>↓</button>`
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
      <span style="font-size:13px;font-weight:700;">本页口播与字幕</span>
      <button type="button" class="btn btn-ghost btn-sm" id="btn-add-beat">+ 新增口播段</button>
    </div>
    ${beatsHtml}
  `;

  createDropdownMenuButton(container.querySelector("#ctrl-scene-more-menu"), {
    label: "…",
    ariaLabel: "当前页更多操作",
    items: () => [
      { label: "上移此页", disabled: state.activeSceneIdx === 0, onSelect: () => moveScene(-1) },
      { label: "下移此页", disabled: state.activeSceneIdx === scenes.length - 1, onSelect: () => moveScene(1) },
      { label: "复制此页", onSelect: () => duplicateActiveScene() },
      { divider: true },
      {
        label: "删除此页",
        danger: true,
        disabled: scenes.length <= 1,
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
  container.querySelector("#btn-move-scene-up")?.addEventListener("click", () => moveScene(-1));
  container.querySelector("#btn-move-scene-down")?.addEventListener("click", () => moveScene(1));

  container.querySelector("#chart-max-input")?.addEventListener("input", (e) => {
    const raw = e.target.value.trim();
    sc.chart_max = raw === "" ? null : Number(raw);
    markDirty();
    refreshPreview();
  });
  if (sc.template === "cutaway_3d") syncCutawayStages();
  container.querySelector("#cutaway-stage-select")?.addEventListener("change", (e) => {
    sc.cutaway_stage = Number(e.target.value) || 1;
    markDirty();
    refreshPreview();
  });
  container.querySelector("#excerpt-highlights-textarea")?.addEventListener("input", (e) => {
    sc.excerpt_highlights = e.target.value.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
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
      } else if (field === "cutaway_preset") {
        syncCutawayStages();
      } else if (field === "title") {
        renderSceneOutline();
      }
      markDirty();
      refreshPreview();
      if (field === "transition" && state.activeSceneIdx > 0) {
        preview?.playTransitionPreview();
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
  container.querySelector("#btn-gen-motion-code")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    if (!state.activeSlug || !sc?.id) return;
    const origText = btn.textContent;
    btn.disabled = true;
    btn.textContent = "AI 正在编写并验证 60fps 动效...";
    try {
      if (state.dirty) await saveCurrentScript(true);
      const res = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/scenes/${encodeURIComponent(sc.id)}/generate-motion-code`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ concept_hint: sc.motion_concept || "" }),
      });
      if (res.project) {
        state.project = res.project;
        if (res.project.script) state.script = structuredClone(res.project.script);
      }
      renderSceneOutline();
      renderSceneForm();
      refreshPreview();
      showToast(`本幕专属动效已生成并通过三帧动态验收（${res.attempts || 1} 轮）`, "ok");
    } catch (err) {
      showToast(err.message || "AI 动效生成失败", "err");
      btn.disabled = false;
      btn.textContent = origText;
    }
  });

  container.querySelector("#btn-add-item")?.addEventListener("click", () => {
    sc.items = sc.items || [];
    sc.items.push({ title: "新要点", detail: "", badge: String(sc.items.length + 1).padStart(2, "0"), value: "", icon: "" });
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
    el.addEventListener("input", () => {
      const bi = Number(el.dataset.beatIdx);
      const li = Number(el.dataset.lineIdx);
      sc.beats[bi].lines[li].text = el.value;
      state.activeBeatIdx = bi;
      state.activeLineIdx = li;
      const cnt = el.parentElement?.querySelector(".char-count");
      if (cnt) {
        const l = el.value.trim().length;
        cnt.textContent = `${l}/26字`;
        cnt.classList.toggle("is-long", l > 26);
      }
      markDirty();
      refreshPreview();
    });
    el.addEventListener("focus", () => {
      state.activeBeatIdx = Number(el.dataset.beatIdx);
      state.activeLineIdx = Number(el.dataset.lineIdx);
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
      sc.beats[bi].lines.push({ text: "新增字幕句子。" });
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
      state.activeLineIdx = 0;
      markDirty();
      renderSceneOutline();
      renderSceneForm();
      refreshPreview();
    });
  });
  container.querySelectorAll("[data-del-beat]").forEach((btn) => {
    btn.addEventListener("click", () => {
      sc.beats.splice(Number(btn.dataset.delBeat), 1);
      state.activeBeatIdx = 0;
      state.activeLineIdx = 0;
      markDirty();
      renderSceneOutline();
      renderSceneForm();
      refreshPreview();
    });
  });
  container.querySelector("#btn-add-beat")?.addEventListener("click", () => {
    const nextNum = (sc.beats?.length || 0) + 1;
    if (sc.template !== "slide_deck" && sc.template !== "code_motion") {
      templateFieldsHtml += `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-top:4px;padding:8px 12px;border-radius:10px;background:rgba(168,68,53,0.06);border:1px solid rgba(168,68,53,0.16);">
          <span style="font-size:12.5px;color:var(--text-muted);">想让这一幕摆脱通用模板，长出贴合主题的专属动效？</span>
          <button type="button" class="btn btn-secondary btn-sm" id="btn-gen-motion-code">✨ AI 定制本幕专属动效</button>
        </div>`;
    }

    const showItems = ["bullets", "split_media", "flow", "timeline", "cause_chain", "metric_chart", "cutaway_3d", "motion_metaphor", "motion_ui_card", "motion_matrix", "motion_trend", "summary"].includes(sc.template);
    sc.beats.push({
      id: `b${String(nextNum).padStart(2, "0")}`,
      reveal_index: showItems ? Math.min(nextNum - 1, Math.max(0, (sc.items || []).length - 1)) : null,
      lines: [{ text: "新增口播句子。" }],
    });
    state.activeBeatIdx = sc.beats.length - 1;
    state.activeLineIdx = 0;
    markDirty();
    renderSceneOutline();
    renderSceneForm();
    refreshPreview();
  });
}

function nextUniqueSceneId() {
  const existing = new Set((state.script?.scenes || []).map((s) => s.id));
  let n = existing.size + 1;
  while (existing.has(`s${String(n).padStart(2, "0")}`)) n++;
  return `s${String(n).padStart(2, "0")}`;
}

function duplicateActiveScene() {
  const sc = state.script?.scenes?.[state.activeSceneIdx];
  if (!sc) return;
  const copy = structuredClone(sc);
  copy.id = nextUniqueSceneId();
  state.script.scenes.splice(state.activeSceneIdx + 1, 0, copy);
  state.activeSceneIdx += 1;
  markDirty();
  renderSceneOutline();
  renderSceneForm();
  refreshPreview();
}

function moveScene(delta) {
  const scenes = state.script?.scenes || [];
  const next = state.activeSceneIdx + delta;
  if (next < 0 || next >= scenes.length) return;
  const [item] = scenes.splice(state.activeSceneIdx, 1);
  scenes.splice(next, 0, item);
  state.activeSceneIdx = next;
  markDirty();
  renderSceneOutline();
  renderSceneForm();
  refreshPreview();
}

function refreshPreview() {
  if (!state.script || !state.activeSlug || !preview) return;
  const sc = state.script.scenes[state.activeSceneIdx];
  if (!sc) return;
  const beats = sc.beats || [];
  if (state.activeBeatIdx >= beats.length) state.activeBeatIdx = Math.max(0, beats.length - 1);
  const lines = beats[state.activeBeatIdx]?.lines || [];
  if (state.activeLineIdx >= lines.length) state.activeLineIdx = Math.max(0, lines.length - 1);

  $("preview-beat-pills").innerHTML = beats
    .map(
      (b, bi) =>
        `<button type="button" class="cue-pill ${bi === state.activeBeatIdx ? "is-active" : ""}" data-pbeat="${bi}">${esc(COPY.beatLabel(bi))}</button>`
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

async function triggerSceneAudioPreview() {
  if (!state.activeSlug || !state.script || !preview) return;
  const btn = $("btn-preview-scene-audio");
  const fillEl = $("audio-progress-fill");
  const timeEl = $("audio-time-label");
  if (preview.isPlaying()) {
    stopAllAudioPreviews();
    return;
  }
  stopAllAudioPreviews();
  const sc = state.script.scenes[state.activeSceneIdx];
  if (!sc) return;
  btn.disabled = true;
  btn.textContent = "合成中...";
  try {
    const data = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/preview-scene-audio`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ scene: sc, meta: state.script.meta }),
    });
    const audioUrl = `${projectFileUrl(state.activeSlug, data.audio_rel_path)}?v=${Date.now()}`;
    btn.disabled = false;
    btn.textContent = "■ 停止";
    preview.playSyncedAudio({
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
    showToast(`试听失败：${err.message}`, "err");
  }
}

async function saveCurrentScript(silent = false) {
  if (!state.activeSlug) return;
  const slug = state.activeSlug;
  const workspace = workspaceVersion;
  const revision = editVersion;
  const yamlMode = state.yamlMode;
  const payload = yamlMode ? { yaml: $("yaml-textarea").value } : { script: state.script };
  const snapshot = structuredClone(payload);
  const initialYaml = state.project?.script_yaml || "";
  const previous = scriptSaves.get(slug);
  const promise = (async () => {
    const prior = previous ? await previous : null;
    const updated = await api(`/api/projects/${encodeURIComponent(slug)}/script`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...snapshot, expected_yaml: prior?.script_yaml ?? initialYaml }),
    });
    if (workspace !== workspaceVersion || state.activeSlug !== slug) return updated;
    state.project = updated;
    if (editVersion !== revision || state.yamlMode !== yamlMode) {
      if (state.dirty) markDirty(true, { edited: false });
      return updated;
    }
    // Form handlers keep references to the live scenes and beats.
    if (yamlMode || JSON.stringify(state.script) !== JSON.stringify(updated.script)) {
      state.script = structuredClone(updated.script);
      if (!yamlMode && state.activeStep === "edit") {
        const focused = document.activeElement;
        const selector = "#scene-form-container input, #scene-form-container textarea, #scene-form-container select";
        const index = [...document.querySelectorAll(selector)].indexOf(focused);
        const start = focused?.selectionStart;
        const end = focused?.selectionEnd;
        renderSceneForm();
        const replacement = document.querySelectorAll(selector)[index];
        replacement?.focus({ preventScroll: true });
        if (replacement?.selectionStart != null && start != null) replacement.setSelectionRange(start, end);
      }
    }
    $("yaml-textarea").value = updated.script_yaml || "";
    clearAutoDraft(slug);
    markDirty(false);
    renderProjectHeader();
    if (!silent) showToast("已保存。", "ok");
    api("/api/projects").then((d) => {
      state.projects = d.projects || [];
    }).catch(() => {});
    return updated;
  })();
  scriptSaves.set(slug, promise);
  try {
    await promise;
  } finally {
    if (scriptSaves.get(slug) === promise) scriptSaves.delete(slug);
  }
  if (silent && (workspace !== workspaceVersion || state.dirty)) {
    throw new Error("讲稿有更新，请保存后重试。");
  }
}

/* ============================================================
   Inline Async Task Streams (Incremental SSE)
   ============================================================ */
function isActiveTask(task) {
  return Boolean(task && (task.status === "running" || task.status === "queued"));
}

function directorTaskBannerText(task, scope = "") {
  if (!task) return "";
  if (task.kind === "harness_run") {
    return HARNESS_RUN_BANNER;
  }
  const title = String(task.title || "");
  const label = String(task.step_label || "");
  if (
    scope === "script" ||
    task.kind === "eval_repair" ||
    /60fps|专属动效|动效|编导|修复/.test(title) ||
    /60fps|动效/.test(label)
  ) {
    return MOTION_GEN_BANNER;
  }
  return label || title || MOTION_GEN_BANNER;
}

function clearInlineTaskStream() {
  if (state.inlineTaskES) {
    state.inlineTaskES.close();
    state.inlineTaskES = null;
  }
  state.inlineTaskScope = "";
  inlineTaskId = "";
  inlineTaskWorkspace = -1;
  inlineTaskScopes = new Set();
  inlineTaskBanner = "";
  inlineTaskData = null;
  inlineTaskAutoRefresh = false;
  inlineTaskOnSucceededList = [];
  inlineTaskOnFinishedList = [];
}

function showInlineTaskProgress(scope, task, { bannerText = "" } = {}) {
  if (scope === "cards") {
    const message = {
      queued: "图文卡已加入队列",
      running: "正在渲染图文卡，可离开此页",
      succeeded: "图文卡已就绪",
      failed: "图文卡导出失败",
      cancelled: "图文卡导出已取消",
    };
    $("cards-task-status").textContent = message[task.status] || "";
    $("cards-task-progress").hidden = false;
    return;
  }
  const prefix = scope === "ingest" ? "ingest-task" : scope === "eval" ? "eval-task" : "script-task";
  const card = $(`${prefix}-progress`);
  if (!card) return;
  card.hidden = false;
  const pct = Math.max(0, Math.min(100, Number(task.progress_pct || 0)));
  const sm = TASK_STATUS_META[task.status] || { label: task.status, cls: "badge-accent" };
  $(`${prefix}-badge`).textContent = sm.label;
  $(`${prefix}-badge`).className = `badge ${sm.cls}`;
  const isActive = isActiveTask(task);
  const resolvedBanner = isActive ? (bannerText || "") : "";
  $(`${prefix}-label`).textContent = resolvedBanner || task.step_label || task.title || "后台处理中...";
  $(`${prefix}-pct`).textContent = `${pct}%`;
  const bar = $(`${prefix}-bar`);
  bar.style.width = `${pct}%`;
  bar.className = `progress-fill ${task.status === "succeeded" ? "is-done" : task.status === "failed" ? "is-fail" : ""}`;
  const logs = task.logs || [];
  const latestLog = logs.length ? logs[logs.length - 1] : task.error || "";
  const stepHint = resolvedBanner && task.step_label ? `[${task.step_label}] ` : "";
  $(`${prefix}-log`).textContent = latestLog ? `${stepHint}${latestLog}` : (stepHint.trim() || "");
}

function renderInlineTaskToActiveScopes(taskPayload) {
  const scopes = inlineTaskScopes.size ? [...inlineTaskScopes] : [state.inlineTaskScope || "script"];
  for (const sc of scopes) {
    const defaultBanner =
      taskPayload?.kind === "harness_run"
        ? HARNESS_RUN_BANNER
        : sc === "script" && isActiveTask(taskPayload) && (taskPayload.kind === "ai_director" || taskPayload.kind === "eval_repair")
        ? MOTION_GEN_BANNER
        : "";
    const banner = inlineTaskBanner || (isActiveTask(taskPayload) ? defaultBanner : "");
    showInlineTaskProgress(sc, taskPayload, { bannerText: banner });
  }
}

async function syncWorkspaceSnapshotFromServer({ preserveSelection = true } = {}) {
  if (state.dirty || !state.activeSlug) return null;
  const workspace = workspaceVersion;
  const slug = state.activeSlug;
  const detail = await readCurrentWorkspace();
  if (!detail || workspace !== workspaceVersion || state.activeSlug !== slug || state.dirty) return null;
  const prevSceneId = preserveSelection ? state.script?.scenes?.[state.activeSceneIdx]?.id : "";
  state.project = detail;
  if (detail.script) {
    state.script = structuredClone(detail.script);
    if (prevSceneId && Array.isArray(state.script.scenes)) {
      const foundIdx = state.script.scenes.findIndex((s) => s.id === prevSceneId);
      state.activeSceneIdx = foundIdx >= 0 ? foundIdx : Math.min(state.activeSceneIdx, Math.max(0, state.script.scenes.length - 1));
    } else if (state.activeSceneIdx >= (state.script.scenes?.length || 0)) {
      state.activeSceneIdx = 0;
    }
  }
  renderProjectHeader();
  renderFocusedIngestCard();
  if (state.activeStep === "edit" && state.script) {
    renderEditorPanels();
    requestAnimationFrame(() => refreshPreview());
  } else if (state.activeStep === "export") {
    renderExportPanel();
  }
  return detail;
}

function syncActiveDirectorTaskProgress() {
  const task = state.project?.active_director_task;
  if (!isActiveTask(task) || !state.activeSlug) return;
  if (task.slug && task.slug !== state.activeSlug) return;
  const targetScopes = ["script", "ingest"];
  const primaryScope = state.activeStep === "ingest" ? "ingest" : "script";
  const banner = directorTaskBannerText(task, "script");
  const isHarness = task.kind === "harness_run";
  attachInlineTaskStream(task, primaryScope, {
    scopes: targetScopes,
    bannerText: banner,
    autoRefreshProject: true,
    async onSucceeded() {
      const detail = await syncWorkspaceSnapshotFromServer({ preserveSelection: true });
      if (detail) {
        if (isHarness) {
          renderExportPanel();
          switchStep("export");
          showToast("⚡ Harness 全自动制片完成！已完成成片录制、独立评审与自动自愈。", "ok");
        } else {
          showToast("60fps 专属动效已生成完成，分镜与预览已自动刷新！", "ok");
        }
      }
    },
    onFinished() {
      if (state.project?.active_director_task?.id === task.id) {
        state.project.active_director_task = null;
        if (state.activeStep === "edit" && state.script) renderSceneOutline();
      }
    },
  });
}

function attachInlineTaskStream(
  task,
  scope,
  { onSucceeded, onFinished, scopes = null, bannerText = "", autoRefreshProject = false } = {},
  initialLogs = null
) {
  if (!task || !task.id || !state.activeSlug || (task.slug && state.activeSlug !== task.slug)) return;
  const requestedScopes = Array.isArray(scopes) && scopes.length ? scopes : [scope];
  const sameLiveStream =
    state.inlineTaskES &&
    state.inlineTaskES.readyState !== EventSource.CLOSED &&
    inlineTaskId === task.id &&
    inlineTaskWorkspace === workspaceVersion;

  if (sameLiveStream) {
    state.inlineTaskScope = scope;
    for (const sc of requestedScopes) inlineTaskScopes.add(sc);
    if (bannerText) inlineTaskBanner = bannerText;
    if (autoRefreshProject) inlineTaskAutoRefresh = true;
    if (onSucceeded && !inlineTaskOnSucceededList.length) inlineTaskOnSucceededList.push(onSucceeded);
    if (onFinished && !inlineTaskOnFinishedList.length) inlineTaskOnFinishedList.push(onFinished);
    const snapshot = inlineTaskData || task;
    renderInlineTaskToActiveScopes(snapshot);
    return;
  }

  clearInlineTaskStream();
  state.inlineTaskScope = scope;
  inlineTaskId = task.id;
  inlineTaskWorkspace = workspaceVersion;
  inlineTaskScopes = new Set(requestedScopes);
  inlineTaskBanner = bannerText || "";
  inlineTaskAutoRefresh = Boolean(autoRefreshProject);
  if (onSucceeded) inlineTaskOnSucceededList.push(onSucceeded);
  if (onFinished) inlineTaskOnFinishedList.push(onFinished);

  let accLogs = Array.isArray(initialLogs)
    ? initialLogs.slice()
    : Array.isArray(task.logs)
    ? task.logs.slice()
    : [];
  let logCursor = accLogs.length;
  let lastProgressStep = Number(task.step ?? 0);
  let lastProgressPct = Number(task.progress_pct ?? 0);
  inlineTaskData = { ...task, logs: accLogs };
  renderInlineTaskToActiveScopes(inlineTaskData);

  const qs = logCursor > 0 ? `?since_log=${logCursor}` : "";
  const es = new EventSource(`/api/tasks/${encodeURIComponent(task.id)}/events${qs}`);
  state.inlineTaskES = es;
  const workspace = workspaceVersion;
  const current = () => workspaceVersion === workspace && state.inlineTaskES === es;
  const consume = async (cur) => {
    if (!current()) return;
    accLogs = mergeIncrementalLogs(accLogs, cur);
    logCursor = Number(cur.log_cursor ?? accLogs.length);
    const merged = { ...cur, logs: accLogs };
    inlineTaskData = merged;
    if (state.project?.active_director_task?.id === task.id) {
      state.project.active_director_task = isActiveTask(cur) ? merged : null;
    }
    if (!task.slug || state.activeSlug === task.slug) {
      renderInlineTaskToActiveScopes(merged);
    }

    const nextStep = Number(cur.step ?? 0);
    const nextPct = Number(cur.progress_pct ?? 0);
    const progressAdvanced = nextStep !== lastProgressStep || nextPct !== lastProgressPct;
    if (progressAdvanced) {
      lastProgressStep = nextStep;
      lastProgressPct = nextPct;
    }
    const waveLogHit =
      Array.isArray(cur.new_logs) &&
      cur.new_logs.some((ln) => /完成|升级|Wave|幕|code_motion|专属动效/i.test(String(ln)));
    if (
      inlineTaskAutoRefresh &&
      isActiveTask(cur) &&
      (progressAdvanced || waveLogHit) &&
      !state.dirty &&
      !inlineRefreshInFlight &&
      Date.now() - inlineLastRefreshAt >= 1200
    ) {
      inlineRefreshInFlight = true;
      inlineLastRefreshAt = Date.now();
      syncWorkspaceSnapshotFromServer({ preserveSelection: true })
        .catch(() => {})
        .finally(() => {
          inlineRefreshInFlight = false;
        });
    }

    if (cur.status === "succeeded" || cur.status === "failed" || cur.status === "cancelled") {
      es.close();
      const succeededCbs = inlineTaskOnSucceededList.slice();
      const finishedCbs = inlineTaskOnFinishedList.slice();
      try {
        if (cur.status === "succeeded") {
          for (const cb of succeededCbs) await cb(merged);
        } else if (cur.status === "cancelled") {
          showToast("任务已取消。", "warn");
        } else {
          showToast(`执行失败：${cur.error || "未知错误"}`, "err");
        }
      } catch (err) {
        if (current()) showToast(err.message, "err");
      } finally {
        if (current()) {
          clearInlineTaskStream();
          for (const cb of finishedCbs) cb(merged);
        }
      }
      loadDashboard().catch(() => {});
    }
  };
  es.onmessage = (event) => consume(JSON.parse(event.data));
  es.onerror = async () => {
    es.close();
    if (!current()) return;
    try {
      const latest = await api(`/api/tasks/${encodeURIComponent(task.id)}`);
      if (!current()) return;
      const nextLogs = Array.isArray(latest.logs) ? latest.logs : accLogs;
      if (latest.status === "running" || latest.status === "queued") {
        const savedScopes = [...inlineTaskScopes];
        const savedBanner = inlineTaskBanner;
        const savedAutoRefresh = inlineTaskAutoRefresh;
        const savedSucceeded = inlineTaskOnSucceededList.slice();
        const savedFinished = inlineTaskOnFinishedList.slice();
        setTimeout(() => {
          if (current()) {
            inlineTaskId = "";
            attachInlineTaskStream(
              latest,
              state.inlineTaskScope || scope,
              {
                scopes: savedScopes,
                bannerText: savedBanner,
                autoRefreshProject: savedAutoRefresh,
                onSucceeded: savedSucceeded.length
                  ? async (m) => { for (const cb of savedSucceeded) await cb(m); }
                  : undefined,
                onFinished: savedFinished.length
                  ? (m) => { for (const cb of savedFinished) cb(m); }
                  : undefined,
              },
              nextLogs
            );
          }
        }, 1200);
      } else {
        await consume({ ...latest, logs: nextLogs });
      }
    } catch {
      if (current()) {
        const finishedCbs = inlineTaskOnFinishedList.slice();
        clearInlineTaskStream();
        for (const cb of finishedCbs) cb();
        showToast("进度连接已断开，可在制片队列查看任务。", "warn");
      }
    }
  };
}

async function readCurrentWorkspace() {
  const workspace = workspaceVersion;
  const slug = state.activeSlug;
  const detail = await api(`/api/projects/${encodeURIComponent(slug)}`);
  return workspace === workspaceVersion && state.activeSlug === slug ? detail : null;
}

async function startVideoBuild({ skipClean = $("build-skip-clean").checked } = {}) {
  const slug = state.activeSlug;
  const workspace = workspaceVersion;
  if (!slug) return;
  if (state.dirty) await saveCurrentScript(true);
  const job = await api(`/api/projects/${encodeURIComponent(slug)}/build`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ skip_clean: skipClean, auto_confirm: true }),
  });
  if (workspaceVersion !== workspace) return;
  renderBuildJobState(job);
  attachBuildStream(job.id, job.logs || []);
}

async function runPolish(sceneId = "") {
  if (!state.activeSlug) return;
  try {
    if (state.dirty) await saveCurrentScript(true);
    ctrls.polishSplit?.setBusy(true, "润色中...");
    const res = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/polish`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ scene_id: sceneId, style: state.polishStyle, async: true }),
    });
    attachInlineTaskStream(res, "script", {
      async onSucceeded() {
        const detail = await readCurrentWorkspace();
        if (!detail || state.dirty) return;
        state.project = detail;
        state.script = structuredClone(state.project.script);
        renderEditorPanels();
        refreshPreview();
        showToast("AI 文案润色完成！可随时在下拉菜单中撤回。", "ok");
      },
      onFinished() {
        ctrls.polishSplit?.setBusy(false);
      },
    });
  } catch (err) {
    ctrls.polishSplit?.setBusy(false);
    showToast(err.message, "err");
  }
}

async function runPptNarration({ sceneId = "", notesPolicy = "preserve_notes" } = {}) {
  if (!state.activeSlug) return;
  const isHl = notesPolicy === "highlight_only";
  const hlBtn = $("btn-highlight-only");
  if (hlBtn) hlBtn.disabled = true;
  try {
    if (state.dirty) await saveCurrentScript(true);
    const res = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/narrate-ppt`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ scene_id: sceneId, style: state.polishStyle, notes_policy: notesPolicy, auto_spotlight: true, async: true }),
    });
    attachInlineTaskStream(res, "script", {
      async onSucceeded() {
        const detail = await readCurrentWorkspace();
        if (!detail || state.dirty) return;
        state.project = detail;
        state.script = structuredClone(state.project.script);
        renderEditorPanels();
        refreshPreview();
        showToast(isHl ? "已完成自动重点标注，讲稿原文已保持锁定！" : "PPT 讲稿生成完成！", "ok");
      },
      onFinished() {
        if (hlBtn) hlBtn.disabled = state.status?.polish?.backend === "none";
      },
    });
  } catch (err) {
    if (hlBtn) hlBtn.disabled = state.status?.polish?.backend === "none";
    showToast(err.message, "err");
  }
}

async function undoPolish() {
  if (!state.activeSlug) return;
  const slug = state.activeSlug;
  const workspace = workspaceVersion;
  if (!await confirmDialog({
    title: "恢复讲稿备份",
    message: "将用上次备份替换当前分镜和讲稿。",
    confirmLabel: "恢复备份",
  }) || workspaceVersion !== workspace) return;
  try {
    const detail = await api(`/api/projects/${encodeURIComponent(slug)}/polish/undo`, { method: "POST" });
    if (workspaceVersion !== workspace) return;
    state.project = detail;
    state.script = structuredClone(detail.script);
    state.yamlMode = false;
    clearAutoDraft(slug);
    markDirty(false);
    renderEditorPanels();
    refreshPreview();
    showToast("已恢复上一次讲稿备份。", "ok");
  } catch (err) {
    showToast(err.message, "err");
  }
}

/* ============================================================
   Step 3: 导出与交付 (Pre-flight + Side-by-Side Video & Cards)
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
    succeeded: ["已完成", "badge-ok"],
    failed: ["失败", "badge-err"],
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
}

function attachBuildStream(jobId, initialLogs = []) {
  if (state.buildES) state.buildES.close();
  state.currentBuildJobId = jobId;
  let accLogs = Array.isArray(initialLogs) ? initialLogs.slice() : [];
  let logCursor = accLogs.length;
  const qs = logCursor > 0 ? `?since_log=${logCursor}` : "";
  const es = new EventSource(`/api/jobs/${encodeURIComponent(jobId)}/events${qs}`);
  state.buildES = es;
  const workspace = workspaceVersion;
  const current = () => workspaceVersion === workspace && state.buildES === es;
  const consume = async (job) => {
    if (!current()) return;
    accLogs = mergeIncrementalLogs(accLogs, job);
    logCursor = Number(job.log_cursor ?? accLogs.length);
    renderBuildJobState({ ...job, logs: accLogs });
    if (job.status === "succeeded" || job.status === "failed" || job.status === "cancelled") {
      es.close();
      try {
        const detail = await readCurrentWorkspace();
        if (!current() || !detail) return;
        state.project = detail;
        renderExportPanel();
      } finally {
        if (current()) state.buildES = null;
      }
      loadDashboard().catch(() => {});
      if (job.status === "succeeded") {
        const freshness = state.project?.qa_status;
        if (freshness === "stale" || state.dirty) showToast("已录制上次版本。讲稿或素材已更新，可重新录制。", "warn");
        else if (freshness === "warning") showToast("录制完成，质检有提示。", "warn");
        else showToast("录制完成，成片可下载。", "ok");
      }
      else if (job.status === "cancelled") showToast("已取消当前录制。", "warn");
      else showToast(`录制失败：${job.error}`, "err");
    }
  };
  es.onmessage = (event) => consume(JSON.parse(event.data)).catch((err) => {
    if (workspace === workspaceVersion) showToast(err.message, "err");
  });
  es.onerror = async () => {
    es.close();
    if (!current()) return;
    try {
      const latest = await api(`/api/jobs/${encodeURIComponent(jobId)}`);
      if (!current()) return;
      const nextLogs = Array.isArray(latest.logs) ? latest.logs : accLogs;
      if (latest.status === "running" || latest.status === "queued") {
        setTimeout(() => {
          if (current()) attachBuildStream(jobId, nextLogs);
        }, 1500);
      } else await consume({ ...latest, logs: nextLogs });
    } catch {
      if (!current()) return;
      state.buildES = null;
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
  if (!player) return;
  const target = state.playbackVariant === "clean" && outputs.clean_mp4 ? outputs.clean_mp4 : outputs.burned_mp4;
  if (target) {
    player.src = `${projectFileUrl(p.slug, target)}?v=${Date.now()}`;
  }
}

function renderCardsPackPreview(slug, pack, status = "current") {
  const box = $("cards-export-preview");
  const empty = $("cards-export-empty");
  if (!box) return;
  if (!pack || !pack.zip_path) {
    box.hidden = true;
    box.innerHTML = "";
    if (empty) empty.hidden = false;
    return;
  }
  if (empty) empty.hidden = true;
  const version = status === "stale" ? "上次图文卡 · 内容已更新" : status === "unknown" ? "历史图文卡 · 版本待核验" : "当前图文卡";
  const thumbs = (pack.cards || [])
    .slice(0, 12)
    .map(
      (rel) => `<a href="${projectFileUrl(slug, rel)}" target="_blank" rel="noopener"><img src="${projectFileUrl(slug, rel)}?v=${Date.now()}" alt="图文卡" loading="lazy" /></a>`
    )
    .join("");
  box.innerHTML = `
    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
      <span class="muted" style="font-size:12px;">${version} · ${pack.count || (pack.cards || []).length} 张${pack.aspect ? `（${esc(pack.aspect)}）` : ""}</span>
      <a class="btn btn-primary btn-sm" href="${projectFileUrl(slug, pack.zip_path, true)}">↓ 下载图文卡包 (.zip)</a>
    </div>
    ${thumbs ? `<div class="cards-thumb-grid">${thumbs}</div>` : ""}
  `;
  box.hidden = false;
}

function renderExportPanel() {
  const p = state.project;
  const hasScript = Boolean(state.script && Array.isArray(state.script.scenes) && state.script.scenes.length);
  $("export-empty-state").hidden = hasScript;
  $("export-content").hidden = !hasScript;
  if (!hasScript || !p) return;

  // Pre-flight bar
  const pf = p.preflight || {};
  const badges = [];
  badges.push(`<span class="badge ${pf.ready_for_cards !== false ? "badge-ok" : "badge-warn"}">分镜${pf.ready_for_cards !== false ? "就绪 ✓" : "待完善"}</span>`);
  badges.push(`<span class="badge ${pf.ready_for_video !== false ? "badge-ok" : "badge-err"}">${pf.ready_for_video !== false ? "音色与素材就绪 ✓" : "存在阻塞项"}</span>`);
  const warns = pf.warnings || [];
  const blockers = pf.blockers || [];
  if (blockers.length) {
    badges.push(`<span class="badge badge-err">${esc(blockers[0])}</span>`);
  } else if (warns.length) {
    badges.push(`<span class="badge badge-warn">${esc(warns[0])}</span>`);
  } else if (p.manifest_summary?.narration_locked) {
    badges.push(`<span class="badge badge-ok">锁稿与素材完整 ✓</span>`);
  }
  $("export-preflight-badges").innerHTML = badges.join("");
  $("export-config-summary").textContent = `当前配置：${selectProjectPresetSummary(p, state.script, state.skills, state)}`;

  if (p.latest_job) {
    renderBuildJobState(p.latest_job);
    if ((p.latest_job.status === "running" || p.latest_job.status === "queued") && !state.buildES) {
      attachBuildStream(p.latest_job.id, p.latest_job.logs || []);
    }
  } else {
    state.currentBuildJobId = null;
    $("job-status-badge").textContent = "就绪";
    $("job-status-badge").className = "badge";
    $("build-progress-pct").textContent = "0%";
    $("build-progress-fill").style.width = "0%";
    $("build-progress-fill").className = "progress-fill";
    $("build-log-box").textContent = "点击「开始录制视频」启动流水线...";
    $("btn-start-build").disabled = false;
    $("btn-cancel-build").hidden = true;
    resetStepper();
  }

  const outputs = p.outputs || {};
  const delivery = p.stage_state?.delivery || {};
  const hasVideo = Boolean(outputs.burned_mp4);
  $("delivery-section").hidden = !hasVideo && !p.qa_report && !p.eval_report;
  if (hasVideo || p.qa_report) {
    const hasClean = Boolean(outputs.clean_mp4);
    ctrls.playbackVariant?.setOptionDisabled("clean", !hasClean, "已跳过纯净版导出");
    if (!hasClean && state.playbackVariant === "clean") state.playbackVariant = "burned";
    ctrls.playbackVariant?.setValue(state.playbackVariant);
    syncPlaybackSource();

    const links = [];
    const version = (status) => state.dirty || status === "stale" ? "上次" : status === "current" ? "" : "历史";
    if (outputs.burned_mp4) links.push(`<a class="btn btn-primary btn-sm" href="${projectFileUrl(p.slug, outputs.burned_mp4, true)}">下载${version(delivery.video_status)}带字幕 MP4</a>`);
    if (outputs.clean_mp4) links.push(`<a class="btn btn-secondary btn-sm" href="${projectFileUrl(p.slug, outputs.clean_mp4, true)}">下载${version(delivery.clean_video_status)}纯净版 MP4</a>`);
    if (outputs.srt) links.push(`<a class="btn btn-ghost btn-sm" href="${projectFileUrl(p.slug, outputs.srt, true)}">下载${version(delivery.subtitle_status)} SRT 字幕</a>`);
    $("download-links").innerHTML = links.join("");

    const qa = p.qa_report;
    const qaStatus = state.dirty ? "stale" : delivery.qa_status;
    const [qaLabel, qaTone] = {
      passed: ["全部通过 ✓", "badge-ok"],
      warning: ["已通过 · 有提示", "badge-warn"],
      failed: ["存在异常 ✗", "badge-err"],
      stale: ["上次成片 · 需重新录制", "badge-warn"],
      missing: ["无质检报告", "badge-warn"],
    }[qaStatus] || ["历史成片 · 版本待核验", "badge-warn"];
    $("qa-overall-badge").textContent = qaLabel;
    $("qa-overall-badge").className = `badge ${qaTone}`;
    $("qa-checks-grid").innerHTML = "";
    if (qa && ["passed", "warning", "failed"].includes(qaStatus)) {
      $("qa-checks-grid").innerHTML = Object.entries(qa.checks || {})
        .map(([k, v]) => {
          let detail = v.passed ? "通过" : (v.errors?.[0] || v.issues?.[0] || "未通过");
          if (k === "duration_sync") detail = `音画差 ${v.av_delta_ms ?? "-"}ms`;
          else if (k === "subtitles_integrity") detail = `共 ${v.cue_count ?? 0} 条字幕`;
          else if (k === "audio_non_silent") detail = `峰值 ${v.peak ?? 0}`;
          else if (k === "visual_pace") detail = v.weak_segments?.length ? `检测到 ${v.weak_segments.length} 段长静止画面` : `节奏流畅（最长 ${v.max_static_sec ?? 0}s）`;
          else if (k === "fact_grounding" && v.passed) detail = v.ungrounded_claims?.length ? `${v.ungrounded_claims.length} 处数值待核对` : "证据与数值核对通过";
          else if (k === "duration_target" && String(v.status || "").endsWith("_warning")) detail = (v.warnings || [])[0] || "实际时长偏离目标";
          return `
            <div class="qa-card ${v.passed ? "is-pass" : "is-fail"}">
              <div style="display:flex;justify-content:space-between;font-weight:700;margin-bottom:4px;">
                <span>${esc(humanizeQaTitle(k))}</span>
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

  renderCardsPackPreview(p.slug, p.cards_pack, state.dirty ? "stale" : delivery.cards_status);
  renderVisualCriticBox(p);
  renderVideoEvalSection(p);
  renderSeriesDeriveCard(p);
}

function formatEvalTime(sec) {
  if (sec === null || sec === undefined || Number.isNaN(Number(sec))) return "";
  const total = Math.max(0, Math.floor(Number(sec)));
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function formatEvalTimeSpan(startS, endS) {
  const sStr = formatEvalTime(startS);
  if (!sStr) return "";
  const eStr = formatEvalTime(endS);
  if (!eStr || Math.abs(Number(endS) - Number(startS)) < 0.5) return sStr;
  return `${sStr} – ${eStr}`;
}

function seekDeliveryPlayer(seconds) {
  const player = $("output-video-player");
  if (!player) return;
  const target = Math.max(0, Number(seconds) || 0);
  player.scrollIntoView({ behavior: "smooth", block: "center" });
  const applySeek = () => {
    try {
      player.currentTime = target;
      player.play?.().catch(() => {});
    } catch {
      // Ignore seek errors before metadata loads
    }
  };
  if (player.readyState >= 1) {
    applySeek();
  } else {
    player.addEventListener("loadedmetadata", applySeek, { once: true });
    player.load?.();
  }
}

function renderVideoEvalSection(project) {
  const block = $("eval-section-block");
  if (!block) return;
  const rep = project?.eval_report || null;
  const history = Array.isArray(project?.eval_repair_history) ? project.eval_repair_history : [];
  const harnessHistory = Array.isArray(project?.harness_history) ? project.harness_history : [];
  const lastHarness = harnessHistory.length ? harnessHistory[harnessHistory.length - 1] : null;
  const harnessSummaryEl = $("eval-last-repair-summary");
  if (harnessSummaryEl) {
    if (lastHarness) {
      const hDur = Number(lastHarness.total_duration_s || 0).toFixed(1);
      const hHealed = Array.isArray(lastHarness.auto_healed_scenes) ? lastHarness.auto_healed_scenes.length : 0;
      const hKept = Array.isArray(lastHarness.preserved_scenes) ? lastHarness.preserved_scenes.length : 0;
      const hStatus = humanizeDeliverableStatus(lastHarness.deliverable_status || lastHarness.after_eval_status || "");
      harnessSummaryEl.innerHTML = `<span class="badge ${hStatus.cls}" style="margin-right:6px;">⚡ Harness</span><span class="mono">最近 Harness 制片：耗时 ${esc(hDur)}s · 自愈 ${hHealed} 幕 · 保留 ${hKept} 幕缓存</span>`;
      harnessSummaryEl.hidden = false;
    } else {
      harnessSummaryEl.hidden = true;
      harnessSummaryEl.innerHTML = "";
    }
  }
  const hasVideo = Boolean(project?.outputs?.burned_mp4);

  const statusMeta = rep
    ? humanizeDeliverableStatus(rep.deliverable_status)
    : hasVideo
    ? humanizeDeliverableStatus("RENDERED")
    : { label: "待评审", cls: "badge" };
  const badge = $("eval-deliverable-badge");
  badge.textContent = statusMeta.label;
  badge.className = `badge ${statusMeta.cls}`;

  const freshBadge = $("eval-freshness-badge");
  if (freshBadge) {
    freshBadge.hidden = !(rep && rep.report_freshness === "stale");
  }

  const blockerBanner = $("eval-blocker-banner");
  const covStrip = $("eval-coverage-strip");
  const dimGrid = $("eval-dimensions-grid");
  const issuesList = $("eval-issues-list");
  const reviewBar = $("eval-human-review-bar");
  const repairAllBtn = $("btn-repair-all-eval");

  if (!rep) {
    blockerBanner.hidden = true;
    covStrip.hidden = true;
    repairAllBtn.hidden = true;
    reviewBar.hidden = true;
    dimGrid.innerHTML = "";
    issuesList.innerHTML = `<div class="eval-empty-hint muted">尚未运行独立交付评审。点击右上角「运行独立评审」对已导出的 MP4 执行全量解码、音轨波形对齐、4fps 动态采样与多时刻 X-Ray 独立校验。</div>`;
    return;
  }

  const issues = Array.isArray(rep.issues) ? rep.issues : [];
  const repairableIssues = issues.filter((iss) => iss && iss.repairable && iss.status !== "resolved");
  if (repairAllBtn) {
    repairAllBtn.hidden = repairableIssues.length === 0;
    repairAllBtn.textContent = `修复可修问题 (${repairableIssues.length})`;
  }

  const hasBlocker = Boolean(rep.has_blocking_failure);
  if (hasBlocker) {
    const ids = (rep.blocking_issue_ids || []).join("、");
    blockerBanner.innerHTML = `<strong>P0 阻断缺陷未通过</strong>：存在严重硬门槛问题${ids ? `（${esc(ids)}）` : ""}，<strong>其他维度高分不能抵消阻断项</strong>，请先局部精准修复后再验收。`;
    blockerBanner.hidden = false;
  } else {
    blockerBanner.hidden = true;
  }

  // Coverage transparency strip (never claim unverified speech semantics are verified)
  const cov = rep.coverage || {};
  const decodeSt = humanizeCheckStatus(cov.decode || "UNVERIFIED");
  const speechSt = humanizeCheckStatus(cov.speech_semantics || "UNVERIFIED");
  const fpsVal = cov.frames_fps ? `${cov.frames_fps}fps 采样` : "帧采样未记录";
  const ocrSt = cov.screen_number_ocr ? humanizeCheckStatus(cov.screen_number_ocr) : null;
  const vlmSt = cov.vlm_review ? humanizeCheckStatus(cov.vlm_review) : null;
  const vlmIsoTip = cov.vlm_backend ? `独立评审后端: ${cov.vlm_backend}` : "独立评审模型与生成模型隔离";
  covStrip.innerHTML = `
    <span class="eval-cov-item">解码 <span class="badge ${decodeSt.cls}">${esc(decodeSt.label)}</span></span>
    <span class="eval-cov-item">画面覆盖 <span class="badge">${esc(fpsVal)}</span></span>
    ${ocrSt ? `<span class="eval-cov-item">画数 OCR <span class="badge ${ocrSt.cls}">${esc(ocrSt.label)}</span></span>` : ""}
    <span class="eval-cov-item">旁白语义/听审 <span class="badge ${speechSt.cls}">${esc(speechSt.label)}</span></span>
    ${vlmSt ? `<span class="eval-cov-item">独立模型复核 <span class="badge ${vlmSt.cls}">${esc(vlmSt.label)}</span></span>` : ""}
    ${cov.vlm_isolated ? `<span class="eval-cov-item"><span class="badge badge-ok" title="${esc(vlmIsoTip)}">模型隔离 ✓</span></span>` : ""}
  `;
  covStrip.hidden = false;

  // 6-Dimension independent grid
  const dims = rep.dimensions && typeof rep.dimensions === "object" ? Object.entries(rep.dimensions) : [];
  dimGrid.innerHTML = dims
    .map(([dimKey, d]) => {
      const st = humanizeCheckStatus(d.status);
      const label = d.label || humanizeEvalDimension(dimKey);
      const score = d.score_1_to_5 ?? "-";
      const weightPct = typeof d.weight === "number" ? `${Math.round(d.weight * 100)}%` : "";
      const unverified = Array.isArray(d.unverified_items) && d.unverified_items.length
        ? `<div class="eval-dim-unverified">未验证：${esc(d.unverified_items.map(humanizeEvalCheck).join("、"))}</div>`
        : "";
      const cardTone = d.blocking_failed || d.status === "FAIL" ? "is-fail" : d.status === "PASS" ? "is-pass" : d.status === "REVIEW" ? "is-review" : "is-unverified";
      return `
        <div class="eval-dim-card ${cardTone}">
          <div class="eval-dim-head">
            <span class="eval-dim-title">${esc(label)}</span>
            <span class="badge ${st.cls}">${esc(st.label)}</span>
          </div>
          <div class="eval-dim-meta">
            <strong class="eval-dim-score mono">${esc(String(score))} / 5</strong>
            ${weightPct ? `<span class="eval-dim-weight mono">权重 ${esc(weightPct)}</span>` : ""}
          </div>
          ${d.evidence ? `<div class="eval-dim-evidence">${esc(d.evidence)}</div>` : ""}
          ${unverified}
        </div>`;
    })
    .join("");

  // Timestamped Issue List
  if (!issues.length) {
    issuesList.innerHTML = `<div class="eval-empty-hint muted">程序化检查未发现定位问题。请完成人工听审/画面抽查后在下方记录验收结论。</div>`;
  } else {
    const validScenes = new Set((state.script?.scenes || []).map((sc) => sc.id));
    issuesList.innerHTML = issues
      .map((iss) => {
        const sev = humanizeEvalSeverity(iss.severity);
        const sid = String(iss.scene_id || "").trim();
        const span = formatEvalTimeSpan(iss.time_start_s, iss.time_end_s);
        const hasTime = iss.time_start_s !== null && iss.time_start_s !== undefined;
        const bbox = Array.isArray(iss.bbox_xywh) && iss.bbox_xywh.length === 4
          ? `<span class="eval-bbox-badge mono" title="归一化区域 [x, y, w, h]">区域 ${iss.bbox_xywh.map((n) => Number(n).toFixed(2)).join(",")}</span>`
          : "";
        const thumbHtml = iss.evidence_frame
          ? `<a class="eval-issue-thumb-link" href="${projectFileUrl(project.slug, iss.evidence_frame)}" target="_blank" rel="noopener" title="点击查看大图证据"><img class="eval-issue-thumb" src="${projectFileUrl(project.slug, iss.evidence_frame)}?v=${Date.now()}" alt="问题证据帧" loading="lazy" /></a>`
          : "";
        const canEditScene = sid && validScenes.has(sid);
        const dimName = humanizeEvalDimension(iss.dimension || "");
        return `
          <div class="eval-issue-row is-sev-${esc(String(iss.severity || "info").toLowerCase())}">
            <div class="eval-issue-main">
              <div class="eval-issue-badges">
                <span class="badge ${sev.cls}">${esc(sev.label)}</span>
                <span class="mono eval-issue-id">${esc(iss.id || "")}</span>
                ${sid ? `<span class="badge">${esc(sid)}</span>` : ""}
                ${hasTime ? `<button type="button" class="eval-ts-chip mono" data-eval-seek="${esc(String(iss.time_start_s))}" title="点击跳转至成片对应时间点">▶ ${esc(span)}</button>` : ""}
                ${bbox}
                ${dimName ? `<span class="muted" style="font-size:11.5px;">${esc(dimName)}</span>` : ""}
              </div>
              <div class="eval-issue-evidence">${esc(iss.evidence || "")}</div>
              ${iss.action ? `<div class="eval-issue-action">建议：${esc(iss.action)}${iss.verification ? ` · 复验：${esc(iss.verification)}` : ""}</div>` : ""}
              <div class="eval-issue-actions">
                ${canEditScene ? `<button type="button" class="btn btn-ghost btn-sm" data-eval-goto-scene="${esc(sid)}">去该幕编辑</button>` : ""}
                ${iss.repairable ? `<button type="button" class="btn btn-secondary btn-sm" data-eval-repair-issue="${esc(iss.id)}">局部精准修复</button>` : ""}
              </div>
            </div>
            ${thumbHtml}
          </div>`;
      })
      .join("");

    issuesList.querySelectorAll("[data-eval-seek]").forEach((btn) => {
      btn.addEventListener("click", () => seekDeliveryPlayer(Number(btn.dataset.evalSeek)));
    });
    issuesList.querySelectorAll("[data-eval-goto-scene]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const sid = btn.dataset.evalGotoScene;
        const idx = (state.script?.scenes || []).findIndex((sc) => sc.id === sid);
        if (idx >= 0) {
          switchStep("edit");
          selectSceneByIndex(idx);
        }
      });
    });
    issuesList.querySelectorAll("[data-eval-repair-issue]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const iid = btn.dataset.evalRepairIssue;
        if (iid) triggerEvalRepair({ issueIds: [iid] });
      });
    });
  }

  // Human Review Bar & Last Repair Summary
  reviewBar.hidden = false;
  const statusParts = [];
  const hr = rep.human_review;
  if (hr && hr.decision) {
    const hrMeta = humanizeDeliverableStatus(hr.decision);
    const rwText = hr.rework_minutes !== null && hr.rework_minutes !== undefined ? ` · 返工 ${hr.rework_minutes} 分钟` : "";
    const noteText = hr.notes ? ` · 批注：${hr.notes}` : "";
    statusParts.push(`人工复核：<span class="badge ${hrMeta.cls}">${esc(hrMeta.label)}</span>${esc(rwText)}${esc(noteText)}`);
  }
  const lastRepair = history.length ? history[history.length - 1] : null;
  if (lastRepair) {
    const kept = (lastRepair.preserved_scenes || []).length;
    const rer = (lastRepair.rerendered_scenes || []).length;
    const dur = Number(lastRepair.rework_duration_s || 0).toFixed(1);
    statusParts.push(
      `<span class="eval-repair-summary mono">上次局修：保留 ${kept} 幕缓存 · 仅重渲 ${rer} 幕 · 耗时 ${dur}s</span>`
    );
  }
  $("eval-review-status-line").innerHTML = statusParts.length
    ? statusParts.join("<span class='muted'> | </span>")
    : `<span class="muted">请核对上方程序化证据与实际旁白听审后，记录最终人工验收结论。</span>`;

  const acceptBtn = $("btn-eval-accept");
  if (acceptBtn) {
    acceptBtn.disabled = hasBlocker;
    acceptBtn.title = hasBlocker ? "存在 P0 阻断缺陷，不能抵消或跳过，请先修复阻断问题" : "确认成片符合交付标准";
  }
}

function renderVisualCriticBox(project) {
  const box = $("visual-critic-box");
  if (!box) return;
  const vc = project?.visual_critic;
  if (!vc || typeof vc !== "object") {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  const modeLabel = vc.mode === "vlm" ? "VLM 视觉鉴赏" : "确定性巡检";
  const score = vc.score ?? "-";
  const scoreCls = Number(score) >= 85 ? "badge-ok" : Number(score) >= 65 ? "badge-warn" : "badge-err";
  const suggestions = Array.isArray(vc.suggestions) ? vc.suggestions : [];
  const noteHtml = vc.vlm_note ? `<span class="muted" style="font-size:11.5px;">${esc(vc.vlm_note)}</span>` : "";
  const listHtml = suggestions.length
    ? `<div class="critic-sug-list">${suggestions
        .map((s, i) => {
          const sid = String(s.scene_id || "").trim();
          const sevCls = ["error", "high", "critical"].includes(String(s.severity || "").toLowerCase())
            ? "badge-err"
            : "badge-warn";
          const actionText = s.action ? ` · 建议：${s.action}` : "";
          return `<button type="button" class="critic-sug-row" data-critic-idx="${i}" data-critic-scene="${esc(sid)}">
            <span class="badge ${sevCls}" style="flex-shrink:0;">${esc(sid || s.dimension || "全局")}</span>
            <span>${esc(s.issue || s.message || "")}${esc(actionText)}</span>
          </button>`;
        })
        .join("")}</div>`
    : `<div class="muted" style="font-size:12px;">未发现明显版式或节奏问题。</div>`;
  box.innerHTML = `
    <div class="critic-head-row">
      <div class="btn-group" style="align-items:center;">
        <span class="badge ${scoreCls}">${esc(String(score))} / 100 · ${esc(modeLabel)}</span>
        ${noteHtml}
      </div>
    </div>
    ${vc.summary ? `<p class="critic-summary-text">${esc(vc.summary)}</p>` : ""}
    ${listHtml}
  `;
  box.querySelectorAll("[data-critic-scene]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const sid = btn.dataset.criticScene;
      if (!sid || !state.script?.scenes) return;
      const idx = state.script.scenes.findIndex((sc) => sc.id === sid);
      if (idx >= 0) {
        switchStep("edit");
        selectSceneByIndex(idx);
      }
    });
  });
  box.hidden = false;
}

function renderSeriesDeriveCard(project) {
  const card = $("series-derive-card");
  const chipsEl = $("series-variant-chips");
  const membersBar = $("series-members-bar");
  if (!card || !chipsEl || !membersBar) return;

  const series = project?.series;
  const members = Array.isArray(series?.members) ? series.members : [];
  if (members.length) {
    membersBar.innerHTML =
      `<span class="muted" style="font-size:11.5px;font-weight:700;">同系列版本</span>` +
      members
        .map((m) => {
          const isCur = m.slug === project.slug;
          const stText = m.has_video ? (m.qa_passed ? "已出片 ✓" : "已出片") : m.has_script ? "编排中" : "待导入";
          return `<button type="button" class="series-member-pill ${isCur ? "is-current" : ""}" data-series-slug="${esc(m.slug)}" ${isCur ? 'aria-current="true"' : ""}>
            <span>${esc(m.variant_label || m.slug)}</span>
            <span class="mono muted">${esc(m.aspect_ratio || "")}</span>
            <span class="badge ${m.has_video ? "badge-ok" : ""}" style="font-size:10.5px;padding:1px 6px;">${esc(stText)}</span>
          </button>`;
        })
        .join("");
    membersBar.querySelectorAll("[data-series-slug]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const targetSlug = btn.dataset.seriesSlug;
        if (!targetSlug || targetSlug === state.activeSlug) return;
        const member = members.find((x) => x.slug === targetSlug);
        openProjectWorkspace(targetSlug, member?.has_script ? "edit" : "ingest");
      });
    });
    membersBar.hidden = false;
  } else {
    membersBar.hidden = true;
    membersBar.innerHTML = "";
  }

  if (!seriesPresets.length) {
    chipsEl.innerHTML = `<div class="muted" style="font-size:12px;">正在加载衍生预设...</div>`;
    return;
  }
  const existingKeys = new Set(
    Array.from(chipsEl.querySelectorAll('input[type="checkbox"]:checked')).map((el) => el.value)
  );
  const selected = chipsEl.dataset.initialized === "1" ? existingKeys : DEFAULT_SERIES_SELECTION;
  chipsEl.dataset.initialized = "1";
  chipsEl.innerHTML = seriesPresets
    .map((p) => {
      const checked = selected.has(p.key);
      return `<label class="series-chip ${checked ? "is-checked" : ""}">
        <input type="checkbox" name="series-variant" value="${esc(p.key)}" ${checked ? "checked" : ""} />
        <span class="series-chip-body">
          <span class="series-chip-title">${esc(p.label)}</span>
          <span class="series-chip-meta mono">${esc(p.aspect_ratio)} · ${esc(p.target_duration_sec ? `${p.target_duration_sec}s` : "")}</span>
          <span class="series-chip-meta">${esc(p.desc || "")}</span>
        </span>
      </label>`;
    })
    .join("");
  chipsEl.querySelectorAll(".series-chip input[type='checkbox']").forEach((inp) => {
    inp.addEventListener("change", () => {
      inp.closest(".series-chip")?.classList.toggle("is-checked", inp.checked);
    });
  });
}

/* ============================================================
   Mute Script Rehearsal Dialog
   ============================================================ */
const rehearseState = { items: [], idx: 0, paused: false, timer: null };
const REHEARSE_FILLERS = ["接下来我们看", "下面我们来看", "这一页讲的是", "如图所示", "我们可以看到"];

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
  $("rehearse-scene-meta").textContent = `第 ${cur.sceneNum} 页 · 预计 ${cur.durSec.toFixed(1)}s`;
  $("rehearse-headline").textContent = cur.title || `第 ${cur.sceneNum} 页`;
  $("rehearse-line").textContent = cur.text;
  const warnBox = $("rehearse-warnings");
  if (cur.warnings.length) {
    warnBox.innerHTML = cur.warnings.map((w) => `<span class="badge badge-warn">${esc(w)}</span>`).join("");
    warnBox.hidden = false;
  } else {
    warnBox.hidden = true;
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
  scenes.forEach((sc, sIdx) => {
    const title = String(sc.title || "").trim();
    for (const b of sc.beats || []) {
      for (const ln of b.lines || []) {
        const text = String(ln.text || "").trim();
        if (!text) continue;
        const warnings = [];
        if (REHEARSE_FILLERS.some((f) => text.includes(f))) warnings.push("含口水过渡词");
        if (title && text === title) warnings.push("机械复读画面标题");
        if (text.length > 28) warnings.push(`偏长 (${text.length}字)`);
        items.push({ sceneNum: sIdx + 1, title, text, durSec: Math.max(1.4, text.length / 3.8), warnings });
      }
    }
  });
  if (!items.length) {
    showToast("当前脚本暂无可彩排的口播。", "warn");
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
   VIEW 2: 制片队列 (Slim List + Incremental SSE Drawer)
   ============================================================ */
async function loadTasks() {
  const requestId = ++taskListRequest;
  const qs = new URLSearchParams();
  if (state.taskStatusFilter) qs.set("status", state.taskStatusFilter);
  if (state.taskKindFilter) qs.set("kind", state.taskKindFilter);
  if (state.taskProjectFilter) qs.set("slug", state.taskProjectFilter);
  if (state.taskProjectSearch.trim()) qs.set("q", state.taskProjectSearch.trim());
  qs.set("limit", "150");
  const data = await api(`/api/tasks?${qs.toString()}`);
  if (requestId !== taskListRequest) return;
  state.tasks = data.tasks || [];
  state.taskGroups = data.groups || [];
  state.taskProjectsList = data.projects || [];
  state.taskStats = data.stats || {};
  updateSidebarBadges({ runningTasks: state.taskStats.active || 0 });
  populateTaskProjectSelect();
  renderTaskProjectGroups();
  if ($("nav-queue").getAttribute("aria-current") === "page") watchQueueTasks();
  if (!state.taskDrawerOpen) closeTaskDetailDrawer();
}

function watchQueueTasks() {
  const active = new Set(state.taskGroups
    .flatMap((group) => group.tasks || [])
    .filter((task) => ["queued", "running"].includes(task.status))
    .map((task) => task.id));
  for (const [id, es] of queueStreams) {
    if (!active.has(id)) {
      es.close();
      queueStreams.delete(id);
    }
  }
  for (const id of active) {
    if (queueStreams.has(id)) continue;
    const es = new EventSource(`/api/tasks/${encodeURIComponent(id)}/events?since_log=0`);
    queueStreams.set(id, es);
    es.onmessage = (event) => {
      const task = JSON.parse(event.data);
      if (["queued", "running"].includes(task.status)) return;
      if (queueStreams.get(id) !== es) return;
      es.close();
      queueStreams.delete(id);
      loadTasks().catch(() => {});
    };
    es.onerror = () => {
      es.close();
      if (queueStreams.get(id) === es) queueStreams.delete(id);
    };
  }
}

function populateTaskProjectSelect() {
  const sel = $("task-project-filter");
  if (!sel) return;
  const slugs = new Set([...state.taskProjectsList, ...state.taskGroups.map((g) => g.slug).filter((s) => s && s !== "_system")]);
  const prev = state.taskProjectFilter || "";
  sel.innerHTML = `<option value="">全部作品</option>` + [...slugs].sort().map((s) => `<option value="${esc(s)}">${esc(s)}</option>`).join("");
  sel.value = slugs.has(prev) ? prev : "";
}

function renderTaskProjectGroups() {
  const container = $("tasks-project-groups");
  if (!container) return;
  $("tasks-total-badge").textContent = `${state.taskGroups.length} 个作品 · ${state.tasks.length} 条作业`;
  if (!state.taskGroups.length) {
    container.innerHTML = `<div class="dash-empty" style="padding:36px 20px;">暂无匹配的制片任务记录</div>`;
    return;
  }

  container.innerHTML = state.taskGroups
    .map((grp) => {
      const osm = TASK_STATUS_META[grp.overall_status] || { label: grp.overall_status || "-", cls: "" };
      const rowsHtml = (grp.tasks || [])
        .map((t) => {
          const km = TASK_KIND_META[t.kind] || (t.kind === "video_eval" ? { label: "交付评审", cls: "badge-info" } : t.kind === "eval_repair" ? { label: "局部修复", cls: "badge-warn" } : { label: t.kind, cls: "" });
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
              ${grp.skill_id ? `<span class="badge">${esc(grp.skill_id)}</span>` : ""}
              <span class="badge ${osm.cls}">${esc(osm.label)}</span>
            </div>
            <div class="task-project-head-right">
              <span class="muted" style="font-size:12px;">
                共 ${grp.counts.total} 项（成功 ${grp.counts.succeeded}${grp.counts.failed ? ` · 失败 ${grp.counts.failed}` : ""}${grp.counts.active ? ` · 运行中 ${grp.counts.active}` : ""}${grp.counts.total > (grp.tasks || []).length ? ` · 显示最近 ${(grp.tasks || []).length} 条` : ""}）
              </span>
              ${grp.project_exists ? `<button type="button" class="btn btn-ghost btn-sm" data-group-open-project="${esc(grp.slug)}">打开作品 →</button>` : ""}
            </div>
          </div>
          <div class="data-table-wrap">
            <table class="data-table">
              <thead>
                <tr>
                  <th style="width:118px;">作业类型</th>
                  <th>当前阶段</th>
                  <th style="width:165px;">进度</th>
                  <th style="width:88px;">状态</th>
                  <th style="width:84px;">耗时</th>
                  <th style="width:130px;">时间</th>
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
    btn.addEventListener("click", () => openProjectWorkspace(btn.dataset.groupOpenProject, "edit"));
  });
}

function closeTaskDetailDrawer() {
  if (state.taskDetailES) {
    state.taskDetailES.close();
    state.taskDetailES = null;
  }
  state.taskDrawerOpen = false;
  state.selectedTaskId = "";
  $("task-detail-drawer").hidden = true;
  $("task-detail-backdrop").hidden = true;
}

function renderTaskDetailDrawer(task) {
  $("task-detail-drawer").hidden = false;
  $("task-detail-backdrop").hidden = false;
  const km = TASK_KIND_META[task.kind] || (task.kind === "video_eval" ? { label: "交付评审", cls: "badge-info" } : task.kind === "eval_repair" ? { label: "局部修复", cls: "badge-warn" } : { label: task.kind, cls: "" });
  const sm = TASK_STATUS_META[task.status] || { label: task.status, cls: "" };
  const pct = Math.max(0, Math.min(100, Number(task.progress_pct || 0)));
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
  bar.className = `progress-fill ${task.status === "succeeded" ? "is-done" : task.status === "failed" ? "is-fail" : ""}`;
  $("task-detail-kv").innerHTML = `
    <dt>所属作品</dt><dd class="mono">${esc(task.slug || "-")}</dd>
    <dt>创建时间</dt><dd class="mono">${formatTs(task.created_at)}</dd>
    <dt>结束时间</dt><dd class="mono">${task.finished_at ? formatTs(task.finished_at) : "进行中"}</dd>
    <dt>耗时</dt><dd class="mono">${formatDuration(task.created_at, task.finished_at)}</dd>
  `;
  const errEl = $("task-detail-error");
  errEl.hidden = !task.error;
  errEl.textContent = task.error || "";
  const logEl = $("task-detail-logs");
  logEl.textContent = (task.logs || []).join("\n") || "暂无执行日志...";
  logEl.scrollTop = logEl.scrollHeight;
  const opsEntries = (task.ops_logs?.length ? task.ops_logs : task.project_ops_logs) || [];
  $("task-detail-ops-logs").innerHTML = opsEntries.length
    ? opsEntries
        .slice(0, 30)
        .map((e) => `<div class="ops-drill-item"><div class="ops-drill-head"><span class="badge ${e.level === "ERROR" ? "badge-err" : e.level === "WARN" ? "badge-warn" : "badge-accent"}">${esc(e.level)}</span><span class="mono muted">${formatTs(e.ts)}</span></div><div>${esc(e.message || "")}</div></div>`)
        .join("")
    : `<div class="muted" style="font-size:12px;">暂无关联诊断日志</div>`;
  const isBusy = task.status === "running" || task.status === "queued";
  $("btn-task-cancel-detail").hidden = !isBusy;
  $("btn-task-open-project").hidden = !task.slug;
}

async function openTaskDetailDrawer(taskId) {
  state.selectedTaskId = taskId;
  state.taskDrawerOpen = true;
  try {
    const task = await api(`/api/tasks/${encodeURIComponent(taskId)}`);
    if (!state.taskDrawerOpen || state.selectedTaskId !== taskId) return;
    renderTaskDetailDrawer(task);
    if (state.taskGroups.some((group) => group.tasks.some((row) => row.id === taskId && row.status !== task.status))) {
      loadTasks().catch(() => {});
    }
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
        if (state.taskDrawerOpen && state.selectedTaskId === updated.id) {
          renderTaskDetailDrawer({ ...task, ...updated, logs: accLogs });
        }
        if (updated.status === "succeeded" || updated.status === "failed" || updated.status === "cancelled") {
          es.close();
          state.taskDetailES = null;
          loadTasks().catch(() => {});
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
    showToast("已发送取消请求。", "warn");
    await loadTasks();
  } catch (err) {
    showToast(err.message, "err");
  }
}

/* ============================================================
   VIEW 3: 创作资产 (Voices with SINGLE Default Selector + Skills)
   ============================================================ */
function buildVoiceCatalogCards() {
  const defaultKey = selectDefaultVoiceKey(state);
  const cards = [];
  const curEdgeVoice = state.settings?.EDGE_DEFAULT_VOICE?.value || "zh-CN-YunxiNeural";

  for (const c of state.voices.cloned || []) {
    const key = `cloned:${c.alias}`;
    cards.push({
      key,
      category: "cloned",
      name: c.alias === "my-voice" ? "我的复刻声音" : c.alias,
      vendor: "我的声音",
      vendorCls: "badge-ok",
      style: c.confirmed_for_production ? `个人专属音色 (${c.speaker_id})` : `待试听激活 (${c.speaker_id})`,
      profile: c.alias,
      voice: c.speaker_id,
      resource_id: c.resource_id || "seed-icl-2.0",
      isDefault: defaultKey === key,
      needsConfirm: Boolean(c.is_postpaid_custom && !c.confirmed_for_production),
      hasDemo: Boolean(c.has_demo),
      alias: c.alias,
    });
  }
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
      isDefault: defaultKey === key,
    });
  }
  for (const v of state.qwenPresets || []) {
    const key = `qwen:${v.voice}`;
    cards.push({
      key,
      category: "qwen",
      name: v.name || v.voice,
      vendor: "阿里千问",
      vendorCls: "badge-warn",
      style: v.style || `${v.model} 讲解音色`,
      profile: "qwen",
      voice: v.voice,
      resource_id: v.model || "qwen3-tts-flash",
      isDefault: defaultKey === key,
    });
  }
  for (const b of (state.voices.builtins || []).filter((x) => !x.requires_key)) {
    const key = `free:${b.profile}`;
    const descMap = {
      draft: "macOS 本机零延迟离线语音，断网可用",
      free: `微软 Edge 免费云端神经语音 (${b.voice || curEdgeVoice})`,
      "local-hd": "Kokoro-82M 本地免费神经网络语音",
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
      isDefault: defaultKey === key,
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
          body: JSON.stringify({ profile: card.profile, voice: card.voice, resource_id: card.resource_id }),
        });
        if (!resp.ok) {
          let errMsg = `试听失败 (HTTP ${resp.status})`;
          try { errMsg = (await resp.json()).error || errMsg; } catch {}
          throw new Error(errMsg);
        }
        audioUrl = URL.createObjectURL(await resp.blob());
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
    await audio.play();
  } catch (err) {
    stopSampleAudio();
    showToast(err.message || "试听失败", "err");
  }
}

async function setVoiceCardAsDefault(card) {
  try {
    if (card.category === "qwen") {
      await api("/api/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ values: { QWEN_TTS_VOICE: card.voice, QWEN_TTS_MODEL: card.resource_id || "qwen3-tts-flash" } }) });
    } else if (card.category === "volc") {
      await api("/api/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ values: { VOLC_DEFAULT_SPEAKER: card.voice, VOLC_RESOURCE_ID: card.resource_id || "seed-tts-2.0" } }) });
    } else if (card.category === "free" && card.profile === "free" && card.voice) {
      await api("/api/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ values: { EDGE_DEFAULT_VOICE: card.voice } }) });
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
  if ($("voices-grid-count")) $("voices-grid-count").textContent = `${filtered.length} 个音色`;
  const grid = $("voices-card-grid");
  if (!grid) return;
  if (!filtered.length) {
    grid.innerHTML = `<div class="dash-empty" style="grid-column:1/-1;padding:42px 20px;">当前分类下暂无音色</div>`;
    return;
  }
  grid.innerHTML = "";
  for (const card of filtered) {
    const el = document.createElement("article");
    el.className = `voice-grid-card ${card.isDefault ? "is-default" : ""}`;
    el.dataset.voiceCard = card.key;
    const rightBtnHtml = card.needsConfirm
      ? `<button type="button" class="btn btn-primary btn-sm" data-confirm-voice="${esc(card.alias)}">确认激活</button>`
      : `<button type="button" class="btn ${card.isDefault ? "btn-primary" : "btn-ghost"} btn-sm" data-set-default="${esc(card.key)}">${card.isDefault ? "当前默认 ✓" : "设为默认"}</button>`;
    el.innerHTML = `
      <div class="voice-card-header">
        <div class="voice-card-name">${esc(card.name)}</div>
        <span class="badge ${card.vendorCls}">${esc(card.vendor)}</span>
      </div>
      <div class="voice-card-style">${esc(card.style)}</div>
      <div class="voice-card-actions">
        <button type="button" class="btn btn-secondary btn-sm btn-voice-sample" data-sample-key="${esc(card.key)}">▶ 试听</button>
        ${rightBtnHtml}
      </div>
    `;
    el.querySelector(".btn-voice-sample").addEventListener("click", (e) => playVoiceSampleCard(card, e.currentTarget));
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

/* Skills Tab */
function populateSkillSelects() {
  const skills = state.skills || [];
  const optionsHtml =
    `<option value="auto">智能自动推荐</option>` +
    skills.map((s) => `<option value="${esc(s.id)}">${esc(s.name || s.id)}（${esc(s.id)}）</option>`).join("");
  if ($("new-project-skill-select")) $("new-project-skill-select").innerHTML = optionsHtml;
  if ($("ps-skill-select")) $("ps-skill-select").innerHTML = optionsHtml;
}

async function loadSkills() {
  const data = await api("/api/skills");
  state.skills = data.skills || [];
  populateSkillSelects();
  renderSkillsList();
  if (state.skills.length && (!state.selectedSkillId || !state.skills.some((s) => s.id === state.selectedSkillId))) {
    await selectSkillCard(state.skills[0].id);
  }
}

function renderSkillsList() {
  const listEl = $("skills-card-list");
  if (!listEl) return;
  if ($("skills-total-badge")) $("skills-total-badge").textContent = `${state.skills.length} 个`;
  listEl.innerHTML = state.skills
    .map(
      (s) => `
      <button type="button" class="skill-card ${s.id === state.selectedSkillId ? "is-selected" : ""}" data-skill-id="${esc(s.id)}">
        <div class="skill-card-head">
          <h4 class="skill-card-title">${esc(s.name || s.id)}</h4>
          <span class="badge ${s.is_builtin ? "badge-accent" : "badge-ok"}">${s.is_builtin ? "内置" : "自定义"}</span>
        </div>
        <div class="mono muted" style="font-size:11px;">${esc(s.id)}</div>
        <div class="skill-card-desc">${esc(s.description || "")}</div>
      </button>`
    )
    .join("");
  listEl.querySelectorAll("[data-skill-id]").forEach((btn) => {
    btn.addEventListener("click", () => selectSkillCard(btn.dataset.skillId));
  });
}

async function selectSkillCard(skillId) {
  state.selectedSkillId = skillId;
  renderSkillsList();
  try {
    state.selectedSkillDetail = await api(`/api/skills/${encodeURIComponent(skillId)}`);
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
  $("skill-detail-origin-badge").textContent = isBuiltin ? "内置" : "自定义";
  $("skill-detail-origin-badge").className = `badge ${isBuiltin ? "badge-accent" : "badge-ok"}`;
  $("skill-detail-version").textContent = `v${detail.version}`;
  $("skill-detail-id-line").textContent = `标识：${detail.id}`;
  $("btn-delete-skill").hidden = isBuiltin;
  $("skill-builtin-notice").hidden = !isBuiltin;
  $("skill-detail-desc").textContent = detail.description || "暂无简介";

  const visualMap = { locked: "原画锁定保持原样", generated_from_templates: "自动生成图解版式" };
  const narrationMap = { preserve_when_locked: "锁稿时逐字保护原话", creative_with_evidence: "依据素材自由组织口播" };
  const extsLabel = (detail.inputs?.accepted || []).map((e) => `.${e}`).join(" / ") || "通用";
  $("skill-human-summary").innerHTML = `
    <div class="skill-human-card"><div class="skill-human-label">适用场景与素材</div><div class="skill-human-value">${esc(extsLabel)}</div></div>
    <div class="skill-human-card"><div class="skill-human-label">视觉风格</div><div class="skill-human-value">${esc(visualMap[detail.constraints?.source_visual] || detail.constraints?.source_visual || "智能编排")}</div></div>
    <div class="skill-human-card"><div class="skill-human-label">叙事特点</div><div class="skill-human-value">${esc(narrationMap[detail.constraints?.narration] || detail.constraints?.narration || "自然讲解")}</div></div>
  `;

  const refBox = $("skill-ref-report-box");
  if (refBox) {
    const rep = detail.reference_report;
    if (detail.has_reference_report && rep) {
      const s = rep.summary || {};
      const swatches = (s.dominant_hexes || [])
        .map((hx) => `<span title="${esc(hx)}" style="display:inline-block;width:16px;height:16px;border-radius:4px;border:1px solid rgba(0,0,0,0.12);background:${esc(hx)};vertical-align:middle;"></span>`)
        .join(" ");
      refBox.hidden = false;
      refBox.innerHTML = `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:8px;">
          <div>
            <strong>参考视频逆向拆片报告</strong>
            <span class="muted" style="font-size:12px;margin-left:8px;">${esc(s.aspect_ratio || "")} · ${esc(String(s.duration_sec || 0))}s · ${s.engine === "ffmpeg_fallback" ? "基础探测 · 镜头未分析" : `${esc(String(s.shots_count || 0))} 镜头（均 ${esc(String(s.avg_shot_sec || 0))}s/镜）`} · 推荐主题 ${esc(s.recommended_theme || "-")}</span>
          </div>
          ${rep.report_url ? `<a class="btn btn-secondary btn-sm" href="${esc(rep.report_url)}" target="_blank" rel="noopener">查看完整拆片报告 ↗</a>` : ""}
        </div>
        ${swatches ? `<div style="display:flex;align-items:center;gap:6px;font-size:12px;margin-bottom:8px;"><span class="muted">提取主色板：</span>${swatches}</div>` : ""}
        ${rep.storyboard_url ? `<img src="${esc(rep.storyboard_url)}" alt="参考视频故事板" style="width:100%;max-height:220px;object-fit:contain;border-radius:8px;border:1px solid var(--border);background:#0f172a;" />` : ""}
      `;
    } else {
      refBox.hidden = true;
      refBox.innerHTML = "";
    }
  }

  $("skill-detail-constraints").innerHTML = `
    <span class="badge badge-warn">视觉策略：${esc(detail.constraints?.source_visual || "-")}</span>
    <span class="badge badge-ok">讲稿策略：${esc(detail.constraints?.narration || "-")}</span>
  `;
  $("skill-detail-workflow").innerHTML = (detail.workflow || []).length
    ? (detail.workflow || []).map((step, i) => `${i > 0 ? `<span class="stage-step-arrow">→</span>` : ""}<span class="workflow-node">${esc(step.id)}</span>`).join("")
    : `<span class="muted">自动编排</span>`;
  const gatesHtml = (detail.quality_gates || []).map((g) => `<span class="badge badge-ok">✓ ${esc(g)}</span>`).join("");
  const toolsHtml = (detail.tools?.allow || []).map((t) => `<span class="badge mono">${esc(t)}</span>`).join("");
  $("skill-detail-gates").innerHTML = `${gatesHtml}${toolsHtml}`;
  $("skill-detail-markdown").innerHTML = renderSafeMarkdown(detail.guide_markdown || "");
}

/* ============================================================
   VIEW 4: 系统设置 (Models & Local Providers)
   ============================================================ */
async function loadVoicesAndSettings() {
  const [statusData, voicesData, settingsData] = await Promise.all([
    api("/api/status"),
    api("/api/voices"),
    api("/api/settings"),
  ]);
  state.status = statusData;
  state.voices = voicesData;
  state.settings = settingsData.settings || {};
  state.evalVlm = settingsData.eval_vlm || null;
  state.evalAsr = settingsData.eval_asr || null;
  state.qwenPresets = settingsData.qwen_presets || [];
  state.qwenKeyDetected = Boolean(settingsData.qwen_key_detected);
  state.qwenKeySource = settingsData.qwen_key_source || "";
  renderEnvStatus();
  populateInlineVoiceSelect();
  renderVoicesView();
  renderModelsView();
}

function selectModelProvider(providerId) {
  state.activeProviderPane = providerId;
  document.querySelectorAll(".provider-nav-card").forEach((c) => c.classList.toggle("is-active", c.dataset.provider === providerId));
  document.querySelectorAll(".model-pane").forEach((p) => p.classList.toggle("is-active", p.id === `model-pane-${providerId}`));
  $("btn-test-volc-key").hidden = providerId !== "volc";
  $("btn-test-qwen-key").hidden = providerId !== "qwen";
}

function setProviderStatusPill(elId, ready, label) {
  const el = $(elId);
  if (!el) return;
  el.classList.toggle("is-ready", ready);
  el.innerHTML = `<span class="status-dot ${ready ? "is-ok" : ""}"></span><span>${esc(label)}</span>`;
}

function renderModelsView() {
  const s = state.settings || {};
  const llmReady = state.status?.polish?.backend !== "none";
  const volcReady = Boolean(s.VOLC_API_KEY?.configured);
  const qwenReady = Boolean(state.qwenKeyDetected);
  const vlmReady = Boolean(state.evalVlm && state.evalVlm.backend && state.evalVlm.backend !== "none");
  const asrReady = Boolean(state.evalAsr && state.evalAsr.backend && state.evalAsr.backend !== "none");
  const evalReady = vlmReady || asrReady;
  const evalLabel = evalReady
    ? vlmReady && asrReady
      ? "VLM + ASR 就绪"
      : vlmReady
      ? "VLM 已就绪"
      : "ASR 已就绪"
    : "未配置";
  setProviderStatusPill("provider-status-llm", llmReady, llmReady ? "已就绪" : "未启用");
  setProviderStatusPill("provider-status-volc", volcReady, volcReady ? "已配置" : "未配置");
  setProviderStatusPill("provider-status-qwen", qwenReady, qwenReady ? "已检测到凭据" : "未配置");
  setProviderStatusPill("provider-status-eval", evalReady, evalLabel);

  if ($("badge-llm-key")) $("badge-llm-key").hidden = !s.LLM_API_KEY?.configured;
  if ($("badge-volc-key")) $("badge-volc-key").hidden = !volcReady;
  if ($("badge-volc-access")) $("badge-volc-access").hidden = !s.VOLC_ACCESS_KEY?.configured;
  if ($("badge-dashscope-key")) $("badge-dashscope-key").hidden = !s.DASHSCOPE_API_KEY?.configured;
  if ($("badge-eval-vlm-key")) $("badge-eval-vlm-key").hidden = !s.EVAL_VLM_API_KEY?.configured;
  if ($("badge-eval-asr-key")) $("badge-eval-asr-key").hidden = !s.EVAL_ASR_API_KEY?.configured;

  state.llmMode = s.LLM_MODE?.value || "auto";
  ctrls.llmMode?.setValue(state.llmMode);
  if ($("llm-custom-fields")) $("llm-custom-fields").hidden = state.llmMode !== "openai_compat";
  if ($("set-llm-base-url")) $("set-llm-base-url").value = s.LLM_BASE_URL?.value || "";
  if ($("set-llm-model")) $("set-llm-model").value = s.LLM_MODEL?.value || "";

  state.evalVlmMode = s.EVAL_VLM_MODE?.value || "auto";
  ctrls.evalVlmMode?.setValue(state.evalVlmMode);
  if ($("eval-vlm-custom-fields")) $("eval-vlm-custom-fields").hidden = state.evalVlmMode !== "openai_compat";
  if ($("set-eval-vlm-base-url")) $("set-eval-vlm-base-url").value = s.EVAL_VLM_BASE_URL?.value || "";
  if ($("set-eval-vlm-model")) $("set-eval-vlm-model").value = s.EVAL_VLM_MODEL?.value || "";

  state.evalAsrMode = s.EVAL_ASR_MODE?.value || "auto";
  ctrls.evalAsrMode?.setValue(state.evalAsrMode);
  if ($("eval-asr-custom-fields")) $("eval-asr-custom-fields").hidden = state.evalAsrMode !== "openai_compat";
  if ($("set-eval-asr-base-url")) $("set-eval-asr-base-url").value = s.EVAL_ASR_BASE_URL?.value || "";
  if ($("set-eval-asr-model")) $("set-eval-asr-model").value = s.EVAL_ASR_MODEL?.value || "";

  state.volcResourceId = s.VOLC_RESOURCE_ID?.value || "seed-tts-3.0";
  ctrls.volcResource?.setValue(state.volcResourceId);
  const curSpk = s.VOLC_DEFAULT_SPEAKER?.value || "multi_male_m191_v3_uranus_bigtts";
  const spkSel = $("set-volc-speaker-preset");
  if (spkSel) {
    const known = [...spkSel.options].some((o) => o.value === curSpk);
    spkSel.value = known ? curSpk : "__custom__";
    $("volc-custom-speaker-wrap").hidden = known;
    $("set-volc-speaker").value = curSpk;
  }
  if ($("set-volc-clone-speaker")) $("set-volc-clone-speaker").value = s.VOLC_CLONE_SPEAKER_ID?.value || "";
  if ($("set-volc-app-id")) $("set-volc-app-id").value = s.VOLC_APP_ID?.value || "";
  if ($("set-volc-clone-res")) $("set-volc-clone-res").value = s.VOLC_CLONE_RESOURCE_ID?.value || "seed-icl-2.0";

  const qSel = $("set-qwen-tts-voice");
  if (qSel) {
    qSel.innerHTML = (state.qwenPresets || []).map((v) => `<option value="${esc(v.voice)}">${esc(v.name || v.voice)}</option>`).join("");
    qSel.value = s.QWEN_TTS_VOICE?.value || "Ethan";
  }
  if ($("set-qwen-tts-model")) $("set-qwen-tts-model").value = s.QWEN_TTS_MODEL?.value || "qwen3-tts-flash";
  if ($("set-qwen-tts-instruction")) $("set-qwen-tts-instruction").value = s.QWEN_TTS_INSTRUCTION?.value || "";
  if ($("qwen-key-status-callout")) {
    $("qwen-key-status-callout").className = `callout ${qwenReady ? "callout-ok" : "callout-info"}`;
    $("qwen-key-status-callout").textContent = qwenReady
      ? `千问凭据来自 ${state.qwenKeySource || "本地配置"}，可运行连通测试。`
      : "尚未检测到 DashScope API Key，填写上方密钥或登录本机百炼 CLI 后即可使用。";
  }
  if ($("set-edge-voice")) $("set-edge-voice").value = s.EDGE_DEFAULT_VOICE?.value || "zh-CN-YunxiNeural";
  const freeCards = (state.voices.builtins || []).filter((x) => !x.requires_key);
  if ($("free-voice-status-cards")) {
    $("free-voice-status-cards").innerHTML = freeCards
      .map((b) => `<div class="skill-human-card"><div class="skill-human-label">${esc(b.provider)}</div><div class="skill-human-value">${esc(b.label)}</div></div>`)
      .join("");
  }
  selectModelProvider(state.activeProviderPane || "llm");
}

/* ============================================================
   New Project Launchpad (2 Modes, PPT hides dynamic style/aspect/duration)
   ============================================================ */
function setLaunchMode(mode) {
  const isPpt = mode === "ppt";
  state.newProjectMode = isPpt ? "ppt" : "article";
  state.newProjectType = isPpt ? "ppt" : "markdown";

  // Apply clean mode-specific defaults when the user hasn't manually customized them yet
  if (!isPpt) {
    if (!state.launchThemeEdited) state.launchConfig.theme = "editorial-motion";
    if (!state.launchAspectEdited) state.launchConfig.aspect_ratio = "3:4";
    if (!state.launchBgmEdited) state.launchConfig.bgm = "minimal-doc";
    if (!state.launchSfxEdited) state.launchConfig.sfx = true;
    state.launchConfig.fps = state.launchConfig.theme === "editorial-motion" ? 60 : 30;
    const skillSel = $("new-project-skill-select");
    if (skillSel && !state.newProjectSkillEdited && [...skillSel.options].some((o) => o.value === "editorial-motion")) {
      skillSel.value = "editorial-motion";
    }
  } else {
    if (!state.launchThemeEdited) state.launchConfig.theme = "auto";
    if (!state.launchAspectEdited) state.launchConfig.aspect_ratio = "16:9";
    if (!state.launchBgmEdited) state.launchConfig.bgm = "none";
    if (!state.launchSfxEdited) state.launchConfig.sfx = false;
    state.launchConfig.fps = 30;
    const skillSel = $("new-project-skill-select");
    if (skillSel && !state.newProjectSkillEdited) skillSel.value = "auto";
  }

  document.querySelectorAll("#new-project-type-cards [data-launch-mode]").forEach((btn) => {
    const selected = btn.dataset.launchMode === state.newProjectMode;
    btn.classList.toggle("is-selected", selected);
    btn.setAttribute("aria-checked", String(selected));
  });

  $("launch-ppt-note").hidden = !isPpt;
  $("launch-theme-section").hidden = isPpt;
  $("launch-aspect-row").hidden = isPpt;
  $("launch-duration-row").hidden = isPpt;
  updateLaunchModalUI();
}

function updateLaunchModalUI() {
  const isPpt = state.newProjectMode === "ppt";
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
  if ($("launch-tier-hint")) $("launch-tier-hint").textContent = isPpt && lc.production_tier === "express"
    ? "备注齐全且通过预检时自动录制，否则进入编排核对讲稿。"
    : tierMeta.hint;
  if ($("btn-submit-new-project")) $("btn-submit-new-project").textContent = tierMeta.cta;
  if ($("launch-bgm-select")) $("launch-bgm-select").value = lc.bgm || "none";
  if ($("launch-sfx-toggle")) $("launch-sfx-toggle").checked = Boolean(lc.sfx);

  const durLabel = LAUNCH_DURATION_LABELS[durKey] || `${durKey}s`;
  const fpsTag = Number(lc.fps || 30) === 60 ? " · 60fps" : "";
  if ($("launch-summary-line")) {
    $("launch-summary-line").textContent = isPpt
      ? `PPT 原画录课 · ${tierMeta.label}`
      : `${lc.aspect_ratio} · ${durLabel} · ${themeMeta.label}${fpsTag} · ${tierMeta.label}`;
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
  state.launchBgmEdited = false;
  state.launchSfxEdited = false;
  state.launchConfig = {
    theme: "auto",
    aspect_ratio: "16:9",
    fps: 30,
    target_duration_sec: null,
    production_tier: "custom",
    bgm: "none",
    sfx: false,
  };
  populateSkillSelects();
  if ($("new-project-skill-select")) $("new-project-skill-select").value = "auto";
  setLaunchMode("ppt");
  dlg.showModal();
  $("new-project-slug").focus();
}

function openProjectSettingsDialog() {
  const p = state.project;
  if (!p) return;
  const lc = p.launch_config || {};
  const meta = state.script?.meta || {};
  populateSkillSelects();
  $("ps-theme-wrap").hidden = isPptProject(p);
  $("ps-theme-select").value = meta.theme || lc.theme || "auto";
  $("ps-aspect-select").value = meta.aspect_ratio || lc.aspect_ratio || "16:9";
  if ($("ps-fps-select")) {
    $("ps-fps-select").value = String(meta.fps || lc.fps || (meta.theme === "editorial-motion" ? 60 : 30));
  }
  const dur = meta.target_duration_sec ?? lc.target_duration_sec;
  const durationSelect = $("ps-duration-select");
  durationSelect.querySelector("[data-current-duration]")?.remove();
  if (dur && ![...durationSelect.options].some((option) => Number(option.value) === dur)) {
    const option = new Option(`${dur} 秒`, String(dur));
    option.dataset.currentDuration = "";
    durationSelect.add(option);
  }
  durationSelect.value = dur ? String(dur) : "";
  $("ps-bgm-select").value = meta.bgm || lc.bgm || "none";
  $("ps-transition-select").value = meta.transition || "fade";
  $("ps-sfx-toggle").checked = Boolean(meta.sfx ?? lc.sfx);
  $("ps-skill-select").value = p.skill_mode === "manual" ? p.skill_id : "auto";
  $("project-settings-dialog").showModal();
}

async function deleteProjectWithConfirm(slug) {
  const ok = await confirmDialog({
    title: "删除作品",
    message: `确定永久删除「${slug}」及其全部素材与成片吗？此操作无法撤销。`,
    confirmLabel: "确认删除",
    danger: true,
  });
  if (!ok) return;
  try {
    await api(`/api/projects/${encodeURIComponent(slug)}`, { method: "DELETE" });
    clearAutoDraft(slug);
    const listData = await api("/api/projects");
    state.projects = listData.projects || [];
    if (state.activeSlug === slug) {
      switchView("works", { clearProject: true, skipFetch: true });
    } else {
      renderWorksListView();
    }
    loadDashboard().catch(() => {});
    showToast(`已删除作品：${slug}`, "ok");
  } catch (err) {
    showToast(err.message, "err");
  }
}

/* ============================================================
   Static Controls & Event Bindings
   ============================================================ */
function initStaticControls() {
  $("stage-iframe").addEventListener("load", syncCutawayStages);
  preview = new StagePreviewController({
    outerEl: $("preview-viewport-outer"),
    boxEl: $("preview-stage-box"),
    iframeEl: $("stage-iframe"),
    overlayEl: $("spotlight-overlay"),
    draftBoxEl: $("spotlight-draft-box"),
    dimBadgeEl: $("preview-dim-badge"),
    onSpotlightChange(rect) {
      const sc = state.script?.scenes?.[state.activeSceneIdx];
      if (!sc) return;
      if (!sc.beats[state.activeBeatIdx]) return;
      sc.beats[state.activeBeatIdx].spotlight = rect;
      markDirty();
      renderSceneForm();
      refreshPreview();
    },
  });

  ctrls.projectTypeFilter = createSegmentedControl($("ctrl-project-type-filter"), {
    label: "筛选作品类型",
    value: "",
    compact: true,
    options: [
      { value: "", label: "全部" },
      { value: "ppt", label: "PPT 录课" },
      { value: "article", label: "文章 / 文档" },
    ],
    onChange(val) {
      state.projectTypeFilter = val;
      renderWorksListView();
    },
  });

  ctrls.unifiedInputMode = createSegmentedControl($("ctrl-unified-input-mode"), {
    label: "输入方式",
    value: "url",
    options: [
      { value: "url", label: "粘贴网页链接" },
      { value: "upload", label: "上传文档 / HTML" },
      { value: "paste", label: "粘贴正文" },
    ],
    onChange(val) {
      state.unifiedInputMode = val;
      renderUnifiedInputPane();
    },
  });

  ctrls.unifiedGenMode = createSegmentedControl($("ctrl-unified-gen-mode"), {
    label: "拆解方式",
    value: "agent",
    compact: true,
    options: [
      { value: "agent", label: "🤖 制片智能体（全 AI 定制）" },
      { value: "ai", label: "AI 一步编导" },
      { value: "rule", label: "离线规则兜底" },
    ],
    onChange(val) {
      state.unifiedGenMode = val;
      syncIngestGenUI();
    },
  });

  ctrls.polishSplit = createSplitButton($("ctrl-polish-split"), {
    primaryLabel: "AI 润色",
    align: "left",
    onPrimary: () => runPolish(state.script?.scenes?.[state.activeSceneIdx]?.id || ""),
    items: () => [
      { label: "润色当前页", onSelect: () => runPolish(state.script?.scenes?.[state.activeSceneIdx]?.id || "") },
      { label: "润色全部页面", onSelect: () => runPolish("") },
      { divider: true },
      { label: "撤回上次润色", disabled: !state.project?.has_polish_backup, onSelect: () => undoPolish() },
    ],
  });

  ctrls.previewSubs = createSwitch($("ctrl-preview-subs"), {
    label: "字幕层",
    checked: true,
    onChange(checked) {
      state.previewBurnSubs = checked;
      refreshPreview();
    },
  });

  ctrls.spotlightSwitch = createSwitch($("ctrl-spotlight-switch"), {
    label: "框选聚光",
    checked: false,
    onChange(checked) {
      preview?.setSpotlightMode(checked);
      $("spotlight-active-banner").hidden = !checked;
    },
  });

  ctrls.playbackVariant = createSegmentedControl($("ctrl-playback-variant"), {
    label: "成片版本",
    value: "burned",
    compact: true,
    options: [
      { value: "burned", label: "带字幕版" },
      { value: "clean", label: "纯净版" },
    ],
    onChange(val) {
      state.playbackVariant = val;
      syncPlaybackSource();
    },
  });

  ctrls.voiceFilter = createSegmentedControl($("ctrl-voice-filter"), {
    label: "音色分类筛选",
    value: "all",
    compact: true,
    options: [
      { value: "all", label: "全部" },
      { value: "cloned", label: "我的声音" },
      { value: "volc", label: "豆包" },
      { value: "qwen", label: "千问" },
      { value: "free", label: "免费离线" },
    ],
    onChange(val) {
      state.voiceFilter = val;
      renderVoicesView();
    },
  });

  ctrls.llmMode = createSegmentedControl($("ctrl-llm-mode"), {
    label: "文本大模型来源",
    value: "auto",
    options: [
      { value: "auto", label: "自动检测" },
      { value: "bl_cli", label: "本机百炼 bl" },
      { value: "openai_compat", label: "自定义 API" },
      { value: "off", label: "关闭" },
    ],
    onChange(val) {
      state.llmMode = val;
      $("llm-custom-fields").hidden = val !== "openai_compat";
    },
  });

  if ($("ctrl-eval-vlm-mode")) {
    ctrls.evalVlmMode = createSegmentedControl($("ctrl-eval-vlm-mode"), {
      label: "独立视觉评审模型（VLM）来源",
      value: "auto",
      options: [
        { value: "auto", label: "自动检测" },
        { value: "bl_cli", label: "本机百炼 bl" },
        { value: "openai_compat", label: "自定义 API" },
        { value: "off", label: "关闭" },
      ],
      onChange(val) {
        state.evalVlmMode = val;
        if ($("eval-vlm-custom-fields")) $("eval-vlm-custom-fields").hidden = val !== "openai_compat";
      },
    });
  }

  if ($("ctrl-eval-asr-mode")) {
    ctrls.evalAsrMode = createSegmentedControl($("ctrl-eval-asr-mode"), {
      label: "独立语音听审模型（ASR）来源",
      value: "auto",
      options: [
        { value: "auto", label: "自动检测" },
        { value: "bl_cli", label: "本机百炼 bl" },
        { value: "openai_compat", label: "自定义 API" },
        { value: "local_whisper", label: "本地 Whisper" },
        { value: "off", label: "关闭" },
      ],
      onChange(val) {
        state.evalAsrMode = val;
        if ($("eval-asr-custom-fields")) $("eval-asr-custom-fields").hidden = val !== "openai_compat";
      },
    });
  }

  ctrls.volcResource = createSegmentedControl($("ctrl-volc-resource"), {
    label: "豆包语音版本",
    value: "seed-tts-3.0",
    options: [
      { value: "seed-tts-3.0", label: "3.0（逐字时间戳）" },
      { value: "seed-tts-2.0", label: "2.0" },
    ],
    onChange(val) {
      state.volcResourceId = val;
    },
  });

  ctrls.cloneMode = createRadioGroup($("ctrl-clone-mode"), {
    name: "clone-mode",
    label: "计费与激活方式",
    value: "custom",
    options: [
      { value: "custom", title: "自定义代号（需试听激活）", description: "按用量计费，自动生成试听音频确认后再启用" },
      { value: "prepaid", title: "预付费槽位（S_xxx）", description: "绑定已在火山控制台购买的复刻槽位 ID" },
    ],
    onChange(val) {
      state.cloneMode = val;
      $("clone-custom-wrap").hidden = val !== "custom";
      $("clone-speaker-wrap").hidden = val !== "prepaid";
    },
  });
}

function bindEvents() {
  // 4 Global Sidebar Menus (clicking 我的作品 ALWAYS clears activeSlug -> zero dead ends!)
  $("nav-works").addEventListener("click", () => switchView("works", { clearProject: true }));
  $("nav-queue").addEventListener("click", () => switchView("queue"));
  $("nav-assets").addEventListener("click", () => switchView("assets"));
  $("nav-settings").addEventListener("click", () => switchView("settings"));

  $("btn-toggle-sidebar").addEventListener("click", () => {
    state.sidebarCollapsed = !state.sidebarCollapsed;
    $("platform-shell").classList.toggle("is-sidebar-collapsed", state.sidebarCollapsed);
    $("btn-toggle-sidebar").setAttribute("aria-expanded", String(!state.sidebarCollapsed));
  });

  // Assets Segmented Tabs
  $("tab-assets-voices").addEventListener("click", () => switchAssetsTab("voices"));
  $("tab-assets-skills").addEventListener("click", () => switchAssetsTab("skills"));

  // Works Home
  $("btn-open-new-project").addEventListener("click", openNewProjectModal);
  $("btn-works-new-project").addEventListener("click", openNewProjectModal);
  $("btn-works-goto-queue").addEventListener("click", () => switchView("queue"));
  $("btn-refresh-projects").addEventListener("click", async () => {
    const [d] = await Promise.all([api("/api/projects"), loadDashboard()]);
    state.projects = d.projects || [];
    renderWorksListView();
  });
  $("project-list-search").addEventListener("input", (e) => {
    state.projectSearch = e.target.value;
    renderWorksListView();
  });

  // Workspace Top Bar & 3 Free Steps
  $("btn-back-project-list").addEventListener("click", () => switchView("works", { clearProject: true }));
  document.querySelectorAll("#studio-step-bar .studio-step-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchStep(btn.dataset.step));
  });
  $("btn-open-project-settings").addEventListener("click", openProjectSettingsDialog);
  $("btn-ingest-open-settings").addEventListener("click", openProjectSettingsDialog);
  $("btn-export-open-settings").addEventListener("click", openProjectSettingsDialog);
  $("btn-edit-goto-ingest").addEventListener("click", () => switchStep("ingest"));
  $("btn-export-goto-ingest").addEventListener("click", () => switchStep("ingest"));
  $("btn-goto-export-from-edit").addEventListener("click", () => switchStep("export"));
  $("btn-exit-yaml-mode").addEventListener("click", () => {
    state.yamlMode = false;
    renderEditorViewMode();
  });

  // New Project Launchpad
  $("btn-cancel-new-project").addEventListener("click", () => $("new-project-dialog").close());
  document.querySelectorAll("#new-project-type-cards [data-launch-mode]").forEach((btn) => {
    btn.addEventListener("click", () => setLaunchMode(btn.dataset.launchMode));
  });
  document.querySelectorAll("#launch-theme-grid [data-launch-theme]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.launchThemeEdited = true;
      state.launchConfig.theme = btn.dataset.launchTheme;
      state.launchConfig.fps = btn.dataset.launchTheme === "editorial-motion" ? 60 : 30;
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
  $("launch-bgm-select").addEventListener("change", (e) => {
    state.launchBgmEdited = true;
    state.launchConfig.bgm = e.target.value;
    updateLaunchModalUI();
  });
  $("launch-sfx-toggle").addEventListener("change", (e) => {
    state.launchSfxEdited = true;
    state.launchConfig.sfx = Boolean(e.target.checked);
    updateLaunchModalUI();
  });
  $("new-project-slug").addEventListener("input", () => {
    state.newProjectSlugEdited = Boolean($("new-project-slug").value.trim());
  });
  $("new-project-skill-select").addEventListener("change", () => {
    state.newProjectSkillEdited = $("new-project-skill-select").value !== "auto";
  });
  let recTimer = null;
  $("new-project-intent").addEventListener("input", () => {
    const intent = $("new-project-intent").value.trim();
    const hintEl = $("new-project-rec-hint");
    clearTimeout(recTimer);
    if (!intent) {
      hintEl.hidden = true;
      return;
    }
    recTimer = setTimeout(async () => {
      try {
        const rec = await api("/api/projects/recommend-defaults", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ intent }),
        });
        hintEl.innerHTML = `推荐：<strong>${esc(rec.skill_id)}</strong>${state.newProjectMode === "ppt" ? "" : ` · ${esc(rec.aspect_ratio)} · ${esc((LAUNCH_THEME_META[rec.theme] || {}).label || rec.theme)}`} — ${esc(rec.skill_reason || "")}`;
        hintEl.hidden = false;
        const skillSel = $("new-project-skill-select");
        if (!state.newProjectSkillEdited && [...skillSel.options].some((o) => o.value === rec.skill_id)) {
          skillSel.value = rec.skill_id;
        }
        if (state.newProjectMode !== "ppt") {
          if (!state.launchAspectEdited && rec.aspect_ratio) state.launchConfig.aspect_ratio = rec.aspect_ratio;
          if (!state.launchThemeEdited && rec.theme) state.launchConfig.theme = rec.theme;
          updateLaunchModalUI();
        }
      } catch {
        hintEl.hidden = true;
      }
    }, 240);
  });

  $("create-project-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const slug = $("new-project-slug").value.trim(); // OPTIONAL! Server auto-generates if blank
    const focus_brief = $("new-project-intent").value.trim();
    const skill_id = $("new-project-skill-select").value || "auto";
    const project_type = state.newProjectMode === "ppt" ? "ppt" : "markdown";
    const launch_config = { ...state.launchConfig, focus_brief };
    try {
      const created = await api("/api/projects", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ slug, project_type, skill_id, title: focus_brief || slug, launch_config }),
      });
      $("new-project-dialog").close();
      const listData = await api("/api/projects");
      state.projects = listData.projects || [];
      await openProjectWorkspace(created.slug, "ingest");
      loadDashboard().catch(() => {});
      showToast(`已创建作品：${created.slug}`, "ok");
    } catch (err) {
      showToast(err.message, "err");
    }
  });

  // Single SSOT 作品设置 Dialog
  $("btn-cancel-project-settings").addEventListener("click", () => $("project-settings-dialog").close());
  $("project-settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.activeSlug) return;
    const rawDur = $("ps-duration-select").value;
    const chosenSkill = $("ps-skill-select").value || "auto";
    const patch = {
      aspect_ratio: $("ps-aspect-select").value,
      fps: $("ps-fps-select") ? Number($("ps-fps-select").value) : 30,
      target_duration_sec: rawDur ? Number(rawDur) : null,
      bgm: $("ps-bgm-select").value,
      sfx: Boolean($("ps-sfx-toggle").checked),
      transition: $("ps-transition-select").value,
    };
    if (!isPptProject(state.project)) {
      patch.theme = $("ps-theme-select").value;
    }
    try {
      if (state.dirty) await saveCurrentScript(true);
      await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/meta`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ project_type: normalizeProjectType(state.project.project_type, state.project), skill_id: chosenSkill }),
      });
      const detail = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/launch-config`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...patch, sync_script: true }),
      });
      state.project = detail;
      if (detail.script) state.script = structuredClone(detail.script);
      $("project-settings-dialog").close();
      renderProjectHeader();
      renderFocusedIngestCard();
      if (state.activeStep === "edit") {
        renderEditorPanels();
        refreshPreview();
      } else if (state.activeStep === "export") {
        renderExportPanel();
      }
      showToast("作品设置已保存并同步至分镜。", "ok");
    } catch (err) {
      showToast(err.message, "err");
    }
  });

  // Step 1: PPT Dropzone & Import
  const pptDz = $("ppt-dropzone");
  const pptInput = $("ppt-file-input");
  const setPptFiles = (files) => {
    state.pptFiles = [...files];
    $("ppt-selected-files").textContent = state.pptFiles.length
      ? `已选：${state.pptFiles.map((f) => f.name).join("、")}`
      : "推荐同名 .pptx 与导出的 .pdf 一起拖入，兼顾原画精度与备注";
  };
  pptDz.addEventListener("click", () => pptInput.click());
  pptInput.addEventListener("change", () => setPptFiles(pptInput.files));
  pptDz.addEventListener("dragover", (e) => { e.preventDefault(); pptDz.classList.add("is-dragover"); });
  pptDz.addEventListener("dragleave", () => pptDz.classList.remove("is-dragover"));
  pptDz.addEventListener("drop", (e) => { e.preventDefault(); pptDz.classList.remove("is-dragover"); setPptFiles(e.dataTransfer.files); });

  $("btn-ingest-ppt").addEventListener("click", async () => {
    if (!state.activeSlug || !state.pptFiles.length) {
      showToast("请先选择 .pptx 或 .pdf 文件。", "warn");
      return;
    }
    const btn = $("btn-ingest-ppt");
    const workspace = workspaceVersion;
    const slug = state.activeSlug;
    btn.disabled = true;
    const fd = new FormData();
    state.pptFiles.forEach((f) => fd.append("files", f));
    try {
      const task = await api(`/api/projects/${encodeURIComponent(slug)}/ingest-ppt?async=1`, { method: "POST", body: fd });
      if (workspaceVersion !== workspace) return;
      attachInlineTaskStream(task, "ingest", {
        async onSucceeded() {
          const detail = await readCurrentWorkspace();
          if (!detail || state.dirty) return;
          state.project = detail;
          state.script = structuredClone(detail.script);
          state.activeSceneIdx = 0;
          renderProjectHeader();
          renderFocusedIngestCard();
          renderEditorPanels();
          if (detail.launch_config?.production_tier === "express" &&
              detail.ppt_meta?.missing_notes_slides === 0 && detail.preflight?.ready_for_video) {
            switchStep("export");
            await startVideoBuild();
            return;
          }
          switchStep("edit");
          const missingNotes = Object.entries(detail.ppt_meta?.slides_meta || {})
            .find(([id, slide]) => !slide.has_notes)?.[0];
          const missingIndex = detail.script?.scenes?.findIndex((sc) => sc.id === missingNotes);
          if (missingIndex >= 0) selectSceneByIndex(missingIndex);
          if ($("ppt-auto-narrate").checked && state.status?.polish?.backend !== "none") {
            runPptNarration({ notesPolicy: "preserve_notes" });
          } else {
            showToast(missingNotes ? "PPT 已导入，请先核对缺少备注页的讲稿。" : "PPT 导入完成！", "ok");
          }
        },
        onFinished() { btn.disabled = false; },
      });
    } catch (err) {
      if (workspaceVersion !== workspace) return;
      btn.disabled = false;
      showToast(err.message, "err");
    }
  });

  // Step 1: Unified URL / Upload / Paste
  const docDz = $("doc-dropzone");
  const docInput = $("doc-file-input");
  const uploadDocFiles = async (files) => {
    if (!state.activeSlug || !files.length) return;
    const workspace = workspaceVersion;
    const fd = new FormData();
    [...files].forEach((f) => fd.append("files", f));
    try {
      const detail = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/upload`, { method: "POST", body: fd });
      if (workspace !== workspaceVersion) return;
      state.project = detail;
      renderFocusedIngestCard();
      showToast(`已上传 ${files.length} 个素材文件。`, "ok");
    } catch (err) {
      showToast(err.message, "err");
    }
  };
  docDz.addEventListener("click", () => docInput.click());
  docInput.addEventListener("change", () => uploadDocFiles(docInput.files));
  docDz.addEventListener("dragover", (e) => { e.preventDefault(); docDz.classList.add("is-dragover"); });
  docDz.addEventListener("dragleave", () => docDz.classList.remove("is-dragover"));
  docDz.addEventListener("drop", (e) => { e.preventDefault(); docDz.classList.remove("is-dragover"); uploadDocFiles(e.dataTransfer.files); });

  $("btn-import-url").addEventListener("click", async () => {
    if (!state.activeSlug) return;
    const url = $("ingest-url-input").value.trim();
    if (!url) {
      showToast("请先粘贴文章网页链接。", "warn");
      return;
    }
    const btn = $("btn-import-url");
    const workspace = workspaceVersion;
    btn.disabled = true;
    btn.textContent = "抓取中...";
    try {
      const detail = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/import-url`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
      });
      if (workspace !== workspaceVersion) return;
      state.project = detail;
      $("ingest-url-input").value = "";
      renderFocusedIngestCard();
      showToast(`已抽取「${detail.extracted?.title || url}」`, "ok");
    } catch (err) {
      if (workspace === workspaceVersion) showToast(`${err.message}。也可以改用粘贴正文或上传 HTML。`, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "仅抓取素材";
    }
  });

  $("btn-generate-unified-script").addEventListener("click", async () => {
    if (!state.activeSlug) return;
    const slug = state.activeSlug;
    const workspace = workspaceVersion;
    const path = `/api/projects/${encodeURIComponent(slug)}`;
    const btn = $("btn-generate-unified-script");
    const brief = $("draft-brief").value.trim();
    const isExpress = state.project?.launch_config?.production_tier === "express";
    const mode = state.unifiedGenMode;
    const urlVal = state.unifiedInputMode === "url" ? $("ingest-url-input").value.trim() : "";
    const pasteVal = state.unifiedInputMode === "paste" ? $("md-paste-content").value.trim() : "";
    const pasteName = $("md-paste-filename").value.trim() || "article.md";

    if (!isExpress && mode !== "agent" && state.script && !await confirmDialog({
      title: "重新生成分镜",
      message: `将根据当前素材重新生成，现有 ${state.script.scenes.length} 页将备份。`,
      confirmLabel: "重新生成",
    })) return;
    if (workspace !== workspaceVersion) return;
    btn.disabled = true;
    $("ingest-task-progress").hidden = true;
    try {
      if (state.dirty) await saveCurrentScript(true);
      if (isExpress) {
        const requestBuild = (regenerate = false) => api(`${path}/express-run`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            url: urlVal || undefined,
            markdown_content: pasteVal || undefined,
            filename: pasteName,
            brief,
            mode: mode === "rule" ? "rule" : "auto",
            regenerate,
          }),
        });
        let res;
        try {
          res = await requestBuild();
        } catch (err) {
          if (err.code !== "regenerate_required" || workspaceVersion !== workspace) throw err;
          const replace = await confirmDialog({
            title: "根据新素材重新生成",
            message: "素材或制片设置已变更。继续会备份现有讲稿，再用新素材生成分镜并录制。",
            confirmLabel: "备份并重新制片",
          });
          if (workspaceVersion !== workspace) return;
          if (!replace) {
            syncIngestGenUI();
            return;
          }
          res = await requestBuild(true);
        }
        if (workspaceVersion !== workspace) return;
        attachInlineTaskStream(res, "ingest", {
          async onSucceeded() {
            const detail = await readCurrentWorkspace();
            if (!detail || state.dirty) return;
            state.project = detail;
            state.script = structuredClone(detail.script);
            renderProjectHeader();
            renderFocusedIngestCard();
            renderExportPanel();
            switchStep("export");
            showToast("一键自动制片完成！", "ok");
          },
          onFinished() { btn.disabled = false; syncIngestGenUI(); },
        });
        return;
      }

      if (urlVal) {
        const detail = await api(`${path}/import-url`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ url: urlVal }),
        });
        if (workspaceVersion !== workspace) return;
        state.project = detail;
        $("ingest-url-input").value = "";
      } else if (pasteVal) {
        const detail = await api(`${path}/save-markdown`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ filename: pasteName, content: pasteVal }),
        });
        if (workspaceVersion !== workspace) return;
        state.project = detail;
      }

      if (mode === "agent") {
        const res = await api(`${path}/director-plan`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ brief, async: true }),
        });
        if (workspaceVersion !== workspace) return;
        if (state.project) state.project.active_director_task = res;
        attachInlineTaskStream(res, "ingest", {
          async onSucceeded() {
            const detail = await readCurrentWorkspace();
            if (!detail) return;
            state.project = detail;
            renderFocusedIngestCard();
            $("director-plan-card")?.scrollIntoView({ behavior: "smooth", block: "start" });
            showToast("导演策划案已生成！请审阅剧本与每幕视觉隐喻后再确认生成。", "ok");
          },
          onFinished() {
            if (state.project?.active_director_task?.id === res.id) {
              state.project.active_director_task = null;
            }
            btn.disabled = false;
            syncIngestGenUI();
          },
        });
        return;
      }

      const endpoint = mode === "ai" ? `${path}/generate-ai-script` : `${path}/generate-draft`;
      const res = await api(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ brief, async: mode === "ai", backup: Boolean(state.script) }),
      });
      if (workspaceVersion !== workspace) return;

      const finish = async () => {
        const detail = await readCurrentWorkspace();
        if (!detail || state.dirty) return;
        state.project = detail;
        state.script = structuredClone(detail.script);
        state.activeSceneIdx = 0;
        renderProjectHeader();
        renderFocusedIngestCard();
        renderEditorPanels();
        switchStep("edit");
        showToast(`已生成 ${state.script.scenes.length} 页分镜！`, "ok");
      };
      if (res.id && res.status) {
        attachInlineTaskStream(res, "ingest", {
          async onSucceeded() { await finish(); },
          onFinished() { btn.disabled = false; syncIngestGenUI(); },
        });
      } else {
        await finish();
        btn.disabled = false;
        syncIngestGenUI();
      }
    } catch (err) {
      if (workspaceVersion !== workspace) return;
      btn.disabled = false;
      syncIngestGenUI();
      showToast(urlVal ? `${err.message}。也可以改用粘贴正文或上传 HTML。` : err.message, "err");
    }
  });

  $("btn-harness-autopilot")?.addEventListener("click", async () => {
    if (!state.activeSlug || isPptProject(state.project)) return;
    const slug = state.activeSlug;
    const workspace = workspaceVersion;
    const path = `/api/projects/${encodeURIComponent(slug)}`;
    const btn = $("btn-harness-autopilot");
    const genBtn = $("btn-generate-unified-script");
    const brief = $("draft-brief")?.value.trim() || "";
    const urlVal = state.unifiedInputMode === "url" ? ($("ingest-url-input")?.value.trim() || "") : "";
    const pasteVal = state.unifiedInputMode === "paste" ? ($("md-paste-content")?.value.trim() || "") : "";
    const pasteName = $("md-paste-filename")?.value.trim() || "article.md";
    const defaultVoice = selectDefaultVoiceKey(state.voices, state.settings, state.script) || "draft";

    btn.disabled = true;
    if (genBtn) genBtn.disabled = true;
    $("ingest-task-progress").hidden = true;
    try {
      if (state.dirty) await saveCurrentScript(true);
      if (urlVal) {
        const detail = await api(`${path}/import-url`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ url: urlVal }),
        });
        if (workspaceVersion !== workspace) return;
        state.project = detail;
        if ($("ingest-url-input")) $("ingest-url-input").value = "";
      } else if (pasteVal) {
        const detail = await api(`${path}/save-markdown`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ filename: pasteName, content: pasteVal }),
        });
        if (workspaceVersion !== workspace) return;
        state.project = detail;
      }

      const res = await api(`${path}/harness-run`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          brief,
          tts_profile: defaultVoice,
        }),
      });
      if (workspaceVersion !== workspace) return;
      if (state.project) state.project.active_director_task = res;
      attachInlineTaskStream(res, "ingest", {
        scopes: ["ingest", "script"],
        bannerText: HARNESS_RUN_BANNER,
        autoRefreshProject: true,
        async onSucceeded() {
          const detail = await readCurrentWorkspace();
          if (!detail) return;
          state.project = detail;
          if (!state.dirty && detail.script) {
            state.script = structuredClone(detail.script);
            if (state.activeSceneIdx >= state.script.scenes.length) state.activeSceneIdx = 0;
          }
          renderProjectHeader();
          renderFocusedIngestCard();
          renderExportPanel();
          switchStep("export");
          showToast("⚡ Harness 全自动制片完成！已生成成片与 6 维独立评审报告。", "ok");
        },
        onFinished() {
          if (state.project?.active_director_task?.id === res.id) {
            state.project.active_director_task = null;
          }
          btn.disabled = false;
          syncIngestGenUI();
        },
      });
    } catch (err) {
      if (workspaceVersion !== workspace) return;
      btn.disabled = false;
      syncIngestGenUI();
      showToast(err.message || "启动 Harness 全自动制片失败", "err");
    }
  });

  // Director Agent Co-Planning Gate (Gate 1 & Gate 2) Actions
  $("btn-dp-add-scene")?.addEventListener("click", () => {
    if (!state.project) return;
    const cur = collectDirectorPlanFromDOM();
    const nextIdx = cur.scenes.length + 1;
    cur.scenes.push({
      id: `s${String(nextIdx).padStart(2, "0")}`,
      title: `第 ${nextIdx} 幕：新增要点`,
      motion_tone: "light",
      visual_metaphor: "用极简几何图形与动态连线清晰呈现这一幕的核心对比。",
      spoken_lines: ["这里填写这一幕的口播讲解短句。"],
      evidence: [],
    });
    state.project.director_plan = cur;
    renderDirectorPlanCard();
  });

  $("btn-dp-save")?.addEventListener("click", async () => {
    if (!state.activeSlug) return;
    const btn = $("btn-dp-save");
    btn.disabled = true;
    try {
      const plan = collectDirectorPlanFromDOM();
      const res = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/director-plan`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ plan }),
      });
      if (res.project) state.project = res.project;
      renderDirectorPlanCard();
      showToast("导演策划案修改已保存。", "ok");
    } catch (err) {
      showToast(err.message || "保存策划案失败", "err");
    } finally {
      btn.disabled = false;
    }
  });

  $("btn-dp-revise")?.addEventListener("click", async () => {
    if (!state.activeSlug) return;
    const feedback = ($("dp-feedback-input")?.value || "").trim();
    if (!feedback) {
      showToast("请先输入你对策划案的修改意见。", "warn");
      return;
    }
    const workspace = workspaceVersion;
    const btn = $("btn-dp-revise");
    btn.disabled = true;
    try {
      const plan = collectDirectorPlanFromDOM();
      const res = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/director-plan/revise`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ feedback, plan, async: true }),
      });
      if (workspaceVersion !== workspace) return;
      if (state.project) state.project.active_director_task = res;
      attachInlineTaskStream(res, "ingest", {
        async onSucceeded() {
          const detail = await readCurrentWorkspace();
          if (!detail) return;
          state.project = detail;
          if ($("dp-feedback-input")) $("dp-feedback-input").value = "";
          renderFocusedIngestCard();
          showToast("策划案已按你的意见调整完成！", "ok");
        },
        onFinished() {
          if (state.project?.active_director_task?.id === res.id) {
            state.project.active_director_task = null;
          }
          btn.disabled = false;
        },
      });
    } catch (err) {
      btn.disabled = false;
      showToast(err.message || "调整策划案失败", "err");
    }
  });

  $("btn-dp-commit")?.addEventListener("click", async () => {
    if (!state.activeSlug) return;
    const workspace = workspaceVersion;
    const slug = state.activeSlug;
    const plan = collectDirectorPlanFromDOM();
    if (state.script && !await confirmDialog({
      title: "确认策划案并生成新分镜",
      message: `将按当前 ${plan.scenes.length} 幕策划案生成分镜并制作专属动效，原有 ${state.script.scenes.length} 页将自动备份。`,
      confirmLabel: "确认并开始制作",
    })) return;
    if (workspaceVersion !== workspace) return;
    const btn = $("btn-dp-commit");
    btn.disabled = true;
    const genCode = Boolean($("dp-gen-code-toggle")?.checked ?? true);
    const defaultVoice = selectDefaultVoiceKey(state.voices, state.settings, state.script);
    try {
      const res = await api(`/api/projects/${encodeURIComponent(slug)}/director-plan/commit`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          plan,
          tts_profile: defaultVoice || "draft",
          synthesize_audio: true,
          generate_code: genCode,
          async: true,
        }),
      });
      if (workspaceVersion !== workspace) return;
      if (state.project) state.project.active_director_task = res;
      attachInlineTaskStream(res, "ingest", {
        scopes: ["ingest", "script"],
        bannerText: MOTION_GEN_BANNER,
        autoRefreshProject: true,
        async onSucceeded() {
          const detail = await readCurrentWorkspace();
          if (!detail) return;
          state.project = detail;
          if (!state.dirty && detail.script) {
            state.script = structuredClone(detail.script);
            if (state.activeSceneIdx >= state.script.scenes.length) state.activeSceneIdx = 0;
          }
          renderProjectHeader();
          renderFocusedIngestCard();
          renderEditorPanels();
          if (state.activeStep === "ingest") switchStep("edit");
          else if (state.activeStep === "edit" && state.script) requestAnimationFrame(() => refreshPreview());
          showToast(`策划案已落地为 ${state.script?.scenes?.length || 0} 幕分镜与 60fps 专属动效！`, "ok");
        },
        onFinished() {
          if (state.project?.active_director_task?.id === res.id) {
            state.project.active_director_task = null;
          }
          btn.disabled = false;
        },
      });
    } catch (err) {
      btn.disabled = false;
      showToast(err.message || "确认策划案失败", "err");
    }
  });

  $("btn-create-blank-script").addEventListener("click", async () => {
    if (!state.activeSlug) return;
    const workspace = workspaceVersion;
    const slug = state.activeSlug;
    const project = state.project;
    const replacing = Boolean(state.script);
    if (replacing && !await confirmDialog({
      title: "替换当前分镜",
      message: `将当前 ${state.script.scenes.length} 页替换为 1 页空白分镜。当前讲稿将先保存并备份，可从作品菜单恢复。`,
      confirmLabel: "备份并替换",
    })) return;
    if (workspace !== workspaceVersion) return;
    const config = project.launch_config || {};
    const starter = {
      meta: state.script ? { ...state.script.meta } : {
        title: slug,
        aspect_ratio: config.aspect_ratio || "16:9",
        theme: config.theme && config.theme !== "auto" ? config.theme : "tech-dark",
        target_duration_sec: config.target_duration_sec ?? null,
        bgm: config.bgm || "none", bgm_volume: config.bgm_volume ?? 0.14,
        sfx: config.sfx ?? false, transition: config.transition || "fade",
        tts: { profile: "draft", speed: 1.0 },
      },
      scenes: [{ id: "s01", template: "hero", title: slug, subtitle: "副标题", beats: [{ id: "b01", lines: [{ text: "欢迎来到视频录制工厂。" }] }] }],
    };
    try {
      if (state.dirty) await saveCurrentScript(true);
      const updated = await api(`/api/projects/${encodeURIComponent(slug)}/script`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ script: starter, backup: replacing, expected_yaml: state.project.script_yaml || "" }),
      });
      if (workspace !== workspaceVersion) return;
      state.project = updated;
      state.script = structuredClone(updated.script);
      state.activeSceneIdx = state.activeBeatIdx = state.activeLineIdx = 0;
      state.yamlMode = false;
      clearAutoDraft(slug);
      markDirty(false);
      renderProjectHeader();
      renderFocusedIngestCard();
      renderEditorPanels();
      switchStep("edit");
    } catch (err) {
      showToast(err.message, "err");
    }
  });

  $("btn-ingest-goto-tasks").addEventListener("click", () => switchView("queue"));
  $("btn-script-goto-tasks").addEventListener("click", () => switchView("queue"));
  document.querySelectorAll(".btn-goto-settings-inline").forEach((b) => b.addEventListener("click", () => switchView("settings")));
  $("btn-settings-return-work").addEventListener("click", () => switchView("works"));

  // Step 2: Editor + Inline Voice Strip
  $("btn-save-script").addEventListener("click", () => saveCurrentScript(false).catch((e) => showToast(e.message, "err")));
  $("btn-highlight-only").addEventListener("click", () => runPptNarration({ notesPolicy: "highlight_only" }));
  $("btn-rehearse-words").addEventListener("click", openMuteRehearsal);
  $("btn-rehearse-prev").addEventListener("click", () => { rehearseState.idx = Math.max(0, rehearseState.idx - 1); renderRehearseStep(); scheduleRehearseAdvance(); });
  $("btn-rehearse-next").addEventListener("click", () => { rehearseState.idx = Math.min(rehearseState.items.length - 1, rehearseState.idx + 1); renderRehearseStep(); scheduleRehearseAdvance(); });
  $("btn-rehearse-toggle").addEventListener("click", () => { rehearseState.paused = !rehearseState.paused; renderRehearseStep(); scheduleRehearseAdvance(); });
  $("btn-rehearse-close").addEventListener("click", () => { stopRehearseTimer(); $("rehearse-dialog").close(); });
  $("rehearse-dialog").addEventListener("close", stopRehearseTimer);

  $("scene-search-input").addEventListener("input", (e) => { state.sceneSearch = e.target.value; renderSceneOutline(); });
  $("btn-filter-attention").addEventListener("click", () => { state.filterAttentionOnly = !state.filterAttentionOnly; renderSceneOutline(); });
  $("btn-add-scene").addEventListener("click", () => {
    if (!state.script) return;
    state.script.scenes.push({ id: nextUniqueSceneId(), template: "bullets", title: "新页面", items: [{ title: "要点 1", detail: "说明内容" }], beats: [{ id: "b01", reveal_index: 0, lines: [{ text: "新增一页的讲解内容。" }] }] });
    state.activeSceneIdx = state.script.scenes.length - 1;
    markDirty();
    renderSceneOutline();
    renderSceneForm();
    refreshPreview();
  });
  $("yaml-textarea").addEventListener("input", () => markDirty());

  $("edit-voice-select").addEventListener("change", (e) => {
    if (!state.script) return;
    const val = e.target.value;
    if (val.startsWith("pro:")) {
      const [, spk, res] = val.split(":");
      state.script.meta.tts.profile = "pro";
      state.script.meta.tts.provider = "volcengine";
      state.script.meta.tts.voice = spk;
      state.script.meta.tts.resource_id = res || "seed-tts-2.0";
    } else if (val.startsWith("qwen:")) {
      const [, voice, model] = val.split(":");
      state.script.meta.tts.profile = "qwen";
      state.script.meta.tts.provider = "qwen";
      state.script.meta.tts.voice = voice;
      state.script.meta.tts.resource_id = model || "qwen3-tts-flash";
    } else {
      state.script.meta.tts.profile = val;
      state.script.meta.tts.provider = "";
      state.script.meta.tts.voice = "";
      state.script.meta.tts.resource_id = "";
    }
    markDirty();
  });
  $("edit-voice-speed-range").addEventListener("input", (e) => {
    if (!state.script) return;
    const v = Number(e.target.value);
    state.script.meta.tts.speed = v;
    $("edit-voice-speed-label").textContent = `${v.toFixed(2)}x`;
    markDirty();
  });
  $("btn-preview-scene-audio").addEventListener("click", triggerSceneAudioPreview);
  $("btn-spotlight-clear").addEventListener("click", () => {
    const beat = state.script?.scenes?.[state.activeSceneIdx]?.beats?.[state.activeBeatIdx];
    if (!beat) return;
    beat.spotlight = null;
    markDirty();
    renderSceneForm();
    refreshPreview();
  });

  // Step 3: Export Video (1-click auto_confirm: true!) & Knowledge Cards
  $("btn-start-build").addEventListener("click", async () => {
    try {
      await startVideoBuild();
    } catch (err) {
      showToast(err.message || "启动录制失败", "err");
    }
  });
  $("btn-cancel-build").addEventListener("click", async () => {
    if (!state.currentBuildJobId) return;
    try {
      renderBuildJobState(await api(`/api/jobs/${encodeURIComponent(state.currentBuildJobId)}/cancel`, { method: "POST" }));
      showToast("已发送取消请求。", "warn");
    } catch (err) {
      showToast(err.message, "err");
    }
  });
  $("btn-mute-review").addEventListener("click", () => {
    const player = $("output-video-player");
    const btn = $("btn-mute-review");
    player.muted = !player.muted;
    btn.classList.toggle("is-mute-active", player.muted);
    btn.setAttribute("aria-pressed", String(player.muted));
    $("mute-review-badge").hidden = !player.muted;
  });
  $("btn-export-cards").addEventListener("click", async () => {
    if (!state.activeSlug) return;
    const slug = state.activeSlug;
    const workspace = workspaceVersion;
    const btn = $("btn-export-cards");
    const aspect = $("cards-aspect-select").value || "3:4";
    btn.disabled = true;
    btn.textContent = "导出中...";
    try {
      if (state.dirty) await saveCurrentScript(true);
      const res = await api(`/api/projects/${encodeURIComponent(slug)}/export-cards`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ aspect, async: true }),
      });
      if (workspaceVersion !== workspace) return;
      attachInlineTaskStream(res, "cards", {
        async onSucceeded(task) {
          const detail = await readCurrentWorkspace();
          if (!detail) return;
          state.project = detail;
          renderCardsPackPreview(slug, detail.cards_pack, state.dirty ? "stale" : detail.cards_status);
          showToast(`已导出 ${task.outputs?.count || 0} 张图文卡！`, "ok");
        },
        onFinished() {
          btn.disabled = false;
          btn.textContent = "导出封面 + 图文卡";
        },
      });
    } catch (err) {
      if (workspaceVersion !== workspace) return;
      showToast(err.message, "err");
      btn.disabled = false;
      btn.textContent = "导出封面 + 图文卡";
    }
  });
  $("btn-cards-goto-tasks").addEventListener("click", () => switchView("queue"));

  async function runVisualCritic(useVlm) {
    if (!state.activeSlug) return;
    const workspace = workspaceVersion;
    if (useVlm && !await confirmDialog({
      title: "云端视觉复核",
      message: "当前作品的画面缩略图及巡检信息将发送给已配置的模型服务。",
      confirmLabel: "发送并复核",
      danger: false,
    })) return;
    if (workspace !== workspaceVersion) return;
    const btn = $(useVlm ? "btn-run-cloud-critic" : "btn-run-visual-critic");
    const originalLabel = btn.textContent;
    btn.disabled = true;
    btn.textContent = "巡检中...";
    try {
      if (state.dirty) await saveCurrentScript(true);
      const report = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/visual-critic`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ use_vlm: useVlm }),
      });
      if (workspace !== workspaceVersion) return;
      const detail = await readCurrentWorkspace();
      if (!detail) return;
      state.project = detail;
      renderVisualCriticBox(detail);
      renderSceneOutline();
      showToast(`视觉审美巡检完成：${report.score ?? "-"} 分`, "ok");
    } catch (err) {
      showToast(`视觉巡检失败：${err.message}`, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = originalLabel;
    }
  }
  $("btn-run-visual-critic")?.addEventListener("click", () => runVisualCritic(false));
  $("btn-run-cloud-critic")?.addEventListener("click", () => runVisualCritic(true));

  async function runVideoEval(useVlm = false, enableAsr = false) {
    if (!state.activeSlug) return;
    const workspace = workspaceVersion;
    const btnMain = $("btn-run-video-eval");
    const btnDeep = $("btn-run-video-eval-deep");
    const activeBtn = useVlm || enableAsr ? (btnDeep || btnMain) : btnMain;
    const origMain = btnMain?.textContent || "运行独立评审";
    const origDeep = btnDeep?.textContent || "含 VLM/ASR 深度评审";
    if (btnMain) btnMain.disabled = true;
    if (btnDeep) btnDeep.disabled = true;
    if (activeBtn) activeBtn.textContent = useVlm || enableAsr ? "深度评审中..." : "评审中...";
    try {
      const res = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/eval`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ use_vlm: useVlm, enable_asr: enableAsr }),
      });
      if (workspace !== workspaceVersion) return;
      if (res.project) {
        state.project = res.project;
      } else {
        const detail = await readCurrentWorkspace();
        if (detail) state.project = detail;
      }
      renderExportPanel();
      const stMeta = humanizeDeliverableStatus(res.report?.deliverable_status);
      showToast(`独立交付评审完成：${stMeta.label}`, res.report?.has_blocking_failure ? "warn" : "ok");
    } catch (err) {
      showToast(`独立评审失败：${err.message}`, "err");
    } finally {
      if (btnMain) {
        btnMain.disabled = false;
        btnMain.textContent = origMain;
      }
      if (btnDeep) {
        btnDeep.disabled = false;
        btnDeep.textContent = origDeep;
      }
    }
  }

  async function triggerEvalRepair({ issueIds = null, sceneIds = null } = {}) {
    if (!state.activeSlug) return;
    const slug = state.activeSlug;
    const workspace = workspaceVersion;
    const btnAll = $("btn-repair-all-eval");
    const btnEval = $("btn-run-video-eval");
    const btnEvalDeep = $("btn-run-video-eval-deep");
    if (btnAll) btnAll.disabled = true;
    if (btnEval) btnEval.disabled = true;
    if (btnEvalDeep) btnEvalDeep.disabled = true;
    try {
      const payload = { max_rounds: 2, allow_llm: true };
      if (Array.isArray(issueIds) && issueIds.length) payload.issue_ids = issueIds;
      if (Array.isArray(sceneIds) && sceneIds.length) payload.scene_ids = sceneIds;
      const task = await api(`/api/projects/${encodeURIComponent(slug)}/eval/repair`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (workspace !== workspaceVersion) return;
      attachInlineTaskStream(task, "eval", {
        async onSucceeded(doneTask) {
          const detail = await readCurrentWorkspace();
          if (!detail) return;
          state.project = detail;
          if (detail.script) state.script = detail.script;
          renderExportPanel();
          renderSceneOutline();
          const out = doneTask.outputs || {};
          const kept = (out.preserved_scenes || []).length;
          const rer = (out.rerendered_scenes || []).length;
          const dur = Number(out.rework_duration_s || 0).toFixed(1);
          showToast(`局部修复完成：保留 ${kept} 幕缓存 · 仅重渲 ${rer} 幕 · 耗时 ${dur}s`, "ok");
        },
        onFinished() {
          if (btnAll) btnAll.disabled = false;
          if (btnEval) btnEval.disabled = false;
          if (btnEvalDeep) btnEvalDeep.disabled = false;
        },
      });
    } catch (err) {
      if (btnAll) btnAll.disabled = false;
      if (btnEval) btnEval.disabled = false;
      if (btnEvalDeep) btnEvalDeep.disabled = false;
      showToast(`局部修复启动失败：${err.message}`, "err");
    }
  }

  async function submitHumanEvalReview(decision) {
    if (!state.activeSlug) return;
    const workspace = workspaceVersion;
    const notes = $("eval-review-notes")?.value.trim() || "";
    const rwRaw = $("eval-rework-minutes")?.value.trim() || "";
    const payload = { decision, notes };
    if (rwRaw !== "") payload.rework_minutes = Number(rwRaw);
    const btnAcc = $("btn-eval-accept");
    const btnRej = $("btn-eval-reject");
    if (btnAcc) btnAcc.disabled = true;
    if (btnRej) btnRej.disabled = true;
    try {
      const res = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/eval/review`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (workspace !== workspaceVersion) return;
      if (res.project) {
        state.project = res.project;
      } else {
        const detail = await readCurrentWorkspace();
        if (detail) state.project = detail;
      }
      renderVideoEvalSection(state.project);
      const stMeta = humanizeDeliverableStatus(res.report?.deliverable_status || decision);
      showToast(`已记录人工结论：${stMeta.label}`, decision === "ACCEPTED" ? "ok" : "warn");
    } catch (err) {
      showToast(`提交验收结论失败：${err.message}`, "err");
      renderVideoEvalSection(state.project);
    } finally {
      if (btnRej) btnRej.disabled = false;
    }
  }

  $("btn-run-video-eval")?.addEventListener("click", () => runVideoEval(false, false));
  $("btn-run-video-eval-deep")?.addEventListener("click", () => runVideoEval(true, true));
  $("btn-repair-all-eval")?.addEventListener("click", () => triggerEvalRepair());
  $("btn-eval-accept")?.addEventListener("click", () => submitHumanEvalReview("ACCEPTED"));
  $("btn-eval-reject")?.addEventListener("click", () => submitHumanEvalReview("REJECTED"));

  $("btn-derive-series")?.addEventListener("click", async () => {
    if (!state.activeSlug) return;
    const checked = Array.from(
      document.querySelectorAll('#series-variant-chips input[type="checkbox"]:checked')
    ).map((el) => el.value);
    if (!checked.length) {
      showToast("请至少选择一个衍生版本。", "warn");
      return;
    }
    const btn = $("btn-derive-series");
    btn.disabled = true;
    btn.textContent = "衍生生成中...";
    try {
      if (state.dirty) await saveCurrentScript(true);
      const res = await api(`/api/projects/${encodeURIComponent(state.activeSlug)}/derive-series`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ variants: checked, mode: "auto", generate_scripts: true }),
      });
      if (state.project) state.project.series = res.series || null;
      renderSeriesDeriveCard(state.project);
      const listData = await api("/api/projects").catch(() => null);
      if (listData) {
        state.projects = listData.projects || [];
        renderWorksListView();
        updateSidebarBadges({ projectCount: state.projects.length });
      }
      const count = (res.created || []).length;
      showToast(`已生成 ${count} 个衍生版本，点击上方版本标签即可切换编辑！`, "ok");
    } catch (err) {
      showToast(`衍生失败：${err.message}`, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "生成衍生草稿";
    }
  });

  // Queue View
  $("btn-refresh-tasks").addEventListener("click", () => loadTasks().catch((e) => showToast(e.message, "err")));
  $("task-kind-filter").addEventListener("change", (e) => { state.taskKindFilter = e.target.value; loadTasks().catch(() => {}); });
  $("task-project-filter").addEventListener("change", (e) => { state.taskProjectFilter = e.target.value; loadTasks().catch(() => {}); });
  let qTimer = null;
  $("task-project-search").addEventListener("input", (e) => {
    state.taskProjectSearch = e.target.value;
    clearTimeout(qTimer);
    qTimer = setTimeout(() => loadTasks().catch(() => {}), 220);
  });
  $("btn-close-task-drawer").addEventListener("click", closeTaskDetailDrawer);
  $("task-detail-backdrop").addEventListener("click", closeTaskDetailDrawer);
  $("btn-task-cancel-detail").addEventListener("click", () => { if (state.selectedTaskId) cancelTaskById(state.selectedTaskId); });
  $("btn-task-open-project").addEventListener("click", () => {
    const t = state.tasks.find((x) => x.id === state.selectedTaskId);
    if (t?.slug) {
      closeTaskDetailDrawer();
      openProjectWorkspace(t.slug, "edit");
    }
  });

  // Assets: Voices & Skills
  $("btn-voices-goto-models").addEventListener("click", () => switchView("settings"));
  $("btn-open-clone-modal").addEventListener("click", () => $("clone-voice-dialog").showModal());
  $("btn-cancel-clone-modal").addEventListener("click", () => $("clone-voice-dialog").close());
  $("clone-voice-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const audio = $("clone-audio-input").files?.[0];
    if (!audio) return;
    const btn = $("btn-submit-clone");
    btn.disabled = true;
    const fd = new FormData();
    fd.append("audio", audio);
    fd.append("alias", $("clone-alias").value.trim() || "my-voice");
    fd.append("text", $("clone-ref-text").value.trim());
    if (state.cloneMode === "prepaid") fd.append("speaker_id", $("clone-speaker-id").value.trim());
    else fd.append("custom_id", $("clone-custom-id").value.trim());
    try {
      await api("/api/voices/clone", { method: "POST", body: fd });
      $("clone-voice-dialog").close();
      await loadVoicesAndSettings();
      showToast("声音复刻完成！", "ok");
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
    }
  });

  $("btn-refresh-skills").addEventListener("click", () => loadSkills().catch((e) => showToast(e.message, "err")));
  $("btn-open-video-skill")?.addEventListener("click", () => {
    $("video-skill-form")?.reset();
    $("video-skill-dialog")?.showModal();
  });
  $("btn-cancel-video-skill")?.addEventListener("click", () => $("video-skill-dialog")?.close());
  $("video-skill-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = $("video-skill-file")?.files?.[0];
    if (!f) return;
    const btn = $("btn-submit-video-skill");
    const origText = btn.textContent;
    btn.disabled = true;
    btn.textContent = "正在逆向拆片与生成模板...";
    const fd = new FormData();
    fd.append("video", f);
    const nameVal = $("video-skill-name")?.value.trim() || "";
    const idVal = $("video-skill-id")?.value.trim() || "";
    if (nameVal) fd.append("name", nameVal);
    if (idVal) fd.append("skill_id", idVal);
    fd.append("overwrite", "true");
    try {
      const skill = await api("/api/skills/from-video", { method: "POST", body: fd });
      $("video-skill-dialog")?.close();
      await loadSkills();
      await selectSkillCard(skill.id);
      showToast(`已从参考视频提取模板「${skill.name || skill.id}」`, "ok");
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = origText;
    }
  });
  $("btn-open-upload-skill").addEventListener("click", () => $("upload-skill-dialog").showModal());
  $("btn-cancel-upload-skill").addEventListener("click", () => $("upload-skill-dialog").close());
  $("upload-skill-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const files = [...($("upload-skill-files").files || [])];
    if (!files.length) return;
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f));
    fd.append("overwrite", $("upload-skill-overwrite").checked ? "true" : "false");
    try {
      const skill = await api("/api/skills/upload", { method: "POST", body: fd });
      $("upload-skill-dialog").close();
      await loadSkills();
      await selectSkillCard(skill.id);
      showToast(`已安装模板「${skill.name || skill.id}」`, "ok");
    } catch (err) {
      showToast(err.message, "err");
    }
  });
  $("btn-delete-skill").addEventListener("click", async () => {
    const sid = state.selectedSkillId;
    if (!sid) return;
    const ok = await confirmDialog({ title: "卸载模板", message: `确定卸载自定义模板「${sid}」吗？`, confirmLabel: "确认卸载", danger: true });
    if (!ok) return;
    try {
      await api(`/api/skills/${encodeURIComponent(sid)}`, { method: "DELETE" });
      state.selectedSkillId = "";
      state.selectedSkillDetail = null;
      await loadSkills();
      showToast(`已卸载模板：${sid}`, "ok");
    } catch (err) {
      showToast(err.message, "err");
    }
  });

  // Settings View
  document.querySelectorAll(".provider-nav-card").forEach((c) => {
    c.addEventListener("click", () => selectModelProvider(c.dataset.provider));
  });
  $("set-volc-speaker-preset").addEventListener("change", (e) => {
    $("volc-custom-speaker-wrap").hidden = e.target.value !== "__custom__";
  });
  $("btn-test-volc-key").addEventListener("click", async () => {
    const out = $("volc-key-probe-result");
    try {
      const res = await api("/api/voices/test-key", { method: "POST" });
      out.innerHTML = `<span class="badge ${res.official_3_0?.granted ? "badge-ok" : "badge-warn"}">3.0: ${res.official_3_0?.granted ? "可用" : "未开通"}</span> <span class="badge ${res.clone_2_0?.granted ? "badge-ok" : "badge-warn"}">复刻: ${res.clone_2_0?.granted ? "可用" : "未开通"}</span>`;
    } catch (err) {
      showToast(err.message, "err");
    }
  });
  $("btn-test-qwen-key").addEventListener("click", async () => {
    const out = $("qwen-key-probe-result");
    const model = $("set-qwen-tts-model").value;
    const voice = $("set-qwen-tts-voice").value;
    const apiKey = $("set-dashscope-api-key").value;
    out.textContent = "正在测试…";
    try {
      const res = await api("/api/voices/test-qwen", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model, voice, api_key: apiKey }),
      });
      if (model !== $("set-qwen-tts-model").value || voice !== $("set-qwen-tts-voice").value || apiKey !== $("set-dashscope-api-key").value) return;
      out.innerHTML = `<span class="badge ${res.granted ? "badge-ok" : "badge-err"}">${res.granted ? "连通成功" : "连通失败"}</span> ${esc([model, voice, res.key_source, new Date().toLocaleTimeString(), res.message].filter(Boolean).join(" · "))}`;
    } catch (err) {
      out.textContent = "测试未完成";
      showToast(err.message, "err");
    }
  });
  for (const id of ["set-qwen-tts-model", "set-qwen-tts-voice", "set-dashscope-api-key"]) {
    $(id).addEventListener("input", () => {
      $("qwen-key-probe-result").textContent = "配置已变更，请重新测试。";
    });
  }
  $("btn-save-settings").addEventListener("click", async () => {
    const presetVal = $("set-volc-speaker-preset").value;
    const values = {
      VOLC_API_KEY: $("set-volc-api-key").value,
      VOLC_RESOURCE_ID: state.volcResourceId,
      VOLC_DEFAULT_SPEAKER: presetVal === "__custom__" ? $("set-volc-speaker").value.trim() : presetVal,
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
      EVAL_VLM_MODE: state.evalVlmMode || "auto",
      EVAL_VLM_API_KEY: $("set-eval-vlm-api-key")?.value || "",
      EVAL_VLM_BASE_URL: $("set-eval-vlm-base-url")?.value || "",
      EVAL_VLM_MODEL: $("set-eval-vlm-model")?.value || "",
      EVAL_ASR_MODE: state.evalAsrMode || "auto",
      EVAL_ASR_API_KEY: $("set-eval-asr-api-key")?.value || "",
      EVAL_ASR_BASE_URL: $("set-eval-asr-base-url")?.value || "",
      EVAL_ASR_MODEL: $("set-eval-asr-model")?.value || "",
    };
    try {
      await api("/api/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ values }) });
      await loadVoicesAndSettings();
      showToast("配置已保存。", "ok");
    } catch (err) {
      showToast(err.message, "err");
    }
  });

  // Guards & Keyboard Shortcuts
  registerDirtyGuard(() => state.dirty);
  registerStudioShortcuts({
    isEditing: () => state.activeView === "works" && Boolean(state.activeSlug) && state.activeStep === "edit",
    onSave: () => saveCurrentScript(false).catch((e) => showToast(e.message, "err")),
    onPrevScene: () => selectSceneByIndex(state.activeSceneIdx - 1),
    onNextScene: () => selectSceneByIndex(state.activeSceneIdx + 1),
  });
}

async function loadBootstrap() {
  const [dash, projData, voicesData, settingsData, skillsData, seriesPresetsData] = await Promise.all([
    api("/api/dashboard"),
    api("/api/projects"),
    api("/api/voices"),
    api("/api/settings"),
    api("/api/skills"),
    api("/api/series/presets").catch(() => ({ presets: [] })),
  ]);
  seriesPresets = Array.isArray(seriesPresetsData?.presets) ? seriesPresetsData.presets : [];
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
  state.evalVlm = settingsData.eval_vlm || null;
  state.evalAsr = settingsData.eval_asr || null;
  state.qwenPresets = settingsData.qwen_presets || [];
  state.qwenKeyDetected = Boolean(settingsData.qwen_key_detected);
  state.qwenKeySource = settingsData.qwen_key_source || "";
  state.skills = skillsData.skills || [];

  renderEnvStatus();
  populateSkillSelects();
  renderWorksListView();
  renderVoicesView();
  renderModelsView();
  updateSidebarBadges({
    projectCount: state.projects.length,
    runningTasks: dash.kpis?.running_tasks ?? state.taskStats.active ?? 0,
  });

  startRouter((route) => {
    applyRoute(route).catch((err) => showToast(err.message, "err"));
  });
  await applyRoute(parseHash(window.location.hash));
}

initStaticControls();
bindEvents();
loadBootstrap().catch((err) => showToast(`初始化失败：${err.message}`, "err"));
