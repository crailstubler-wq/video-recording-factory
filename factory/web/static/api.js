/**
 * Shared frontend HTTP helpers, toast notifications, and dialog utilities.
 */

export const $ = (id) => document.getElementById(id);

export function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function showToast(message, tone = "ok") {
  const el = $("global-toast");
  if (!el) return;
  el.textContent = message;
  el.className = `toast-banner is-${tone}`;
  el.hidden = false;
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => {
    el.hidden = true;
  }, 5500);
}

export async function api(url, options = {}) {
  const res = await fetch(url, options);
  const text = await res.text();
  let data = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { error: text || `HTTP ${res.status}` };
  }
  if (!res.ok) {
    const error = new Error(data.error || `请求失败 (HTTP ${res.status})`);
    error.code = data.code;
    throw error;
  }
  return data;
}

export function projectFileUrl(slug, relPath, download = false) {
  const encoded = relPath.split("/").map(encodeURIComponent).join("/");
  return `/api/projects/${encodeURIComponent(slug)}/files/${encoded}${download ? "?download=1" : ""}`;
}

export function confirmDialog({ title, message, confirmLabel = "确认删除", danger = true }) {
  return new Promise((resolve) => {
    const dlg = $("confirm-dialog");
    $("confirm-dialog-title").textContent = title;
    $("confirm-dialog-message").textContent = message;
    const okBtn = $("confirm-dialog-ok");
    const cancelBtn = $("confirm-dialog-cancel");
    okBtn.textContent = confirmLabel;
    okBtn.className = `btn ${danger ? "btn-danger" : "btn-primary"}`;

    const cleanup = (result) => {
      okBtn.removeEventListener("click", onOk);
      cancelBtn.removeEventListener("click", onCancel);
      dlg.removeEventListener("cancel", onCancel);
      if (dlg.open) dlg.close();
      resolve(result);
    };
    const onOk = () => cleanup(true);
    const onCancel = () => cleanup(false);

    okBtn.addEventListener("click", onOk);
    cancelBtn.addEventListener("click", onCancel);
    dlg.addEventListener("cancel", onCancel);
    dlg.showModal();
  });
}
