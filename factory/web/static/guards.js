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
