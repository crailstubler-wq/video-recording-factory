/**
 * Safety guards (beforeunload dirty warning, localStorage auto-draft snapshots,
 * studio keyboard shortcuts) and creator-friendly Chinese copy dictionary.
 */

export const COPY = {
  skipCleanLabel: "仅导出带字幕版（提速约 50%）",
  skipCleanDesc: "跳过无字幕纯净版导出，大幅缩短渲染等待时间",
  stepTts: "语音合成",
  stepRender: "渲染画面",
  stepAssemble: "混音与合片",
  stepQa: "自动质检",
  qaTitle: "全链路自动质检",
  sceneTitleLabel: "画面标题",
  sceneSubtitleLabel: "副标题",
  beatLabel: (idx) => `第 ${idx + 1} 段口播`,
  needScriptHint: "请先在「① 素材」导入并生成分镜，再进入此步骤。",
};

export const QA_CHECK_TITLES = {
  duration_sync: "音画时长同步",
  subtitles_integrity: "字幕时间轴一致性",
  visual_frames: "画面非黑屏检查",
  full_decode: "成片完整解码校验",
  audio_non_silent: "音轨有效非静音",
  layout_integrity: "版面防溢字与防遮挡",
  content_coverage: "要点完整呈现",
  voice_consistency: "全片音色一致性",
  source_and_lock_integrity: "素材指纹与原稿保护",
  fact_grounding: "引用来源与数值核对",
  visual_pace: "视觉节奏流畅度",
  duration_target: "目标时长偏差核查",
};

export function humanizeQaTitle(key) {
  return QA_CHECK_TITLES[key] || key;
}

export const EVAL_DELIVERABLE_STATUSES = {
  RENDERED: { label: "已渲染", cls: "badge" },
  TECH_VERIFIED: { label: "技术通过", cls: "badge-info" },
  REVIEW_REQUIRED: { label: "待人工复核", cls: "badge-warn" },
  ACCEPTED: { label: "已验收", cls: "badge-ok" },
  REJECTED: { label: "已驳回", cls: "badge-err" },
};

export const EVAL_CHECK_STATUSES = {
  PASS: { label: "通过", cls: "badge-ok" },
  FAIL: { label: "失败", cls: "badge-err" },
  REVIEW: { label: "需复核", cls: "badge-warn" },
  UNVERIFIED: { label: "未验证", cls: "badge" },
  HUMAN_REVIEWED: { label: "人工已听审", cls: "badge-ok" },
  ASR_VERIFIED: { label: "ASR 已核验", cls: "badge-ok" },
};

export const EVAL_SEVERITIES = {
  blocker: { label: "阻断", cls: "badge-err" },
  major: { label: "严重", cls: "badge-err" },
  review: { label: "复核", cls: "badge-warn" },
  info: { label: "提示", cls: "badge-info" },
};

export const EVAL_DIMENSION_TITLES = {
  instruction_following: "指令遵循",
  factual_accuracy: "事实与表达准确",
  asset_fidelity: "素材保真",
  narrative_value: "叙事与教学价值",
  visual_motion: "画面与动效表达",
  audio_av_sync: "旁白与音画同步",
  semantic_accuracy: "语义与数值准确",
};

export const EVAL_CHECK_TITLES = {
  full_decode: "成片全量解码",
  audio_stream_energy: "音轨与响度能量",
  audio_reference_alignment: "旁白参考波形对齐",
  av_duration_sync: "音画时长同步",
  subtitles_integrity: "字幕文本与时间轴",
  visual_motion_4fps: "4fps 视觉动态与非黑屏",
  xray_dynamic_collision: "多时刻 X-Ray 动态防遮挡",
  asset_and_lock_fidelity: "素材指纹与原PPT锁稿",
  factual_grounding_and_citations: "引用证据与数值核对",
  instruction_adherence: "画幅帧率与目标时长",
  speech_semantics_review: "旁白语义与自然度听审",
  screen_number_ocr_sync: "画数时序核查",
};

export function humanizeDeliverableStatus(status) {
  const key = String(status || "").trim().toUpperCase();
  return EVAL_DELIVERABLE_STATUSES[key] || { label: key || "未评审", cls: "badge" };
}

export function humanizeCheckStatus(status) {
  const key = String(status || "").trim().toUpperCase();
  return EVAL_CHECK_STATUSES[key] || { label: key || "未知", cls: "badge" };
}

export function humanizeEvalSeverity(severity) {
  const key = String(severity || "").trim().toLowerCase();
  return EVAL_SEVERITIES[key] || { label: key || "提示", cls: "badge" };
}

export function humanizeEvalDimension(dimId) {
  return EVAL_DIMENSION_TITLES[dimId] || dimId;
}

export function humanizeEvalCheck(checkId) {
  return EVAL_CHECK_TITLES[checkId] || QA_CHECK_TITLES[checkId] || checkId;
}

export function registerDirtyGuard(isDirtyFn) {
  const handler = (event) => {
    if (isDirtyFn()) {
      event.preventDefault();
      event.returnValue = "当前作品还有未保存的修改，确定要离开吗？";
      return event.returnValue;
    }
    return undefined;
  };
  window.addEventListener("beforeunload", handler);
  return () => window.removeEventListener("beforeunload", handler);
}

function draftKey(slug) {
  return `vf_draft_${slug}`;
}

export function saveAutoDraft(slug, scriptObj, { yaml, base } = {}) {
  if (!slug || !scriptObj) return;
  try {
    window.localStorage.setItem(
      draftKey(slug),
      JSON.stringify({ savedAt: Date.now(), script: scriptObj, yaml, base })
    );
    return true;
  } catch {
    return false;
  }
}

export function loadAutoDraft(slug) {
  if (!slug) return null;
  try {
    const raw = window.localStorage.getItem(draftKey(slug));
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === "object" && parsed.script && Array.isArray(parsed.script.scenes)) {
      return parsed;
    }
  } catch {
    return null;
  }
  return null;
}

export function clearAutoDraft(slug) {
  if (!slug) return;
  try {
    window.localStorage.removeItem(draftKey(slug));
  } catch {
    // Ignore
  }
}

export function registerStudioShortcuts({ onSave, onPrevScene, onNextScene, isEditing }) {
  const handler = (event) => {
    const mod = event.metaKey || event.ctrlKey;
    if (mod && event.key.toLowerCase() === "s") {
      if (isEditing()) {
        event.preventDefault();
        onSave?.();
      }
      return;
    }
    if (event.altKey && !mod && isEditing()) {
      const tag = (event.target?.tagName || "").toLowerCase();
      if (tag === "textarea") return;
      if (event.key === "ArrowUp") {
        event.preventDefault();
        onPrevScene?.();
      } else if (event.key === "ArrowDown") {
        event.preventDefault();
        onNextScene?.();
      }
    }
  };
  document.addEventListener("keydown", handler);
  return () => document.removeEventListener("keydown", handler);
}
