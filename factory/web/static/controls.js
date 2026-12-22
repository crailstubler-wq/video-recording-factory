/**
 * Zero-dependency semantic ARIA choice controls:
 * - SegmentedControl (role="radiogroup", arrow-key navigation)
 * - Switch (role="switch", immediate effect)
 * - RadioGroup (stacked native radios with 1-line explanations)
 * - DropdownMenu / SplitButton (role="menu", Esc & arrow keys, button keeps its own label)
 */

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

let _openMenuCleanup = null;

function closeAnyOpenMenu() {
  if (typeof _openMenuCleanup === "function") {
    const fn = _openMenuCleanup;
    _openMenuCleanup = null;
    fn();
  }
}

document.addEventListener("click", (e) => {
  if (!e.target.closest?.(".menu-anchor")) {
    closeAnyOpenMenu();
  }
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    closeAnyOpenMenu();
  }
});

/**
 * 2-5 short fixed options visible side-by-side. One click picks.
 */
export function createSegmentedControl(container, { label = "", options = [], value = "", onChange = () => {}, compact = false }) {
  let currentValue = value;
  const optsState = options.map((o) => ({ ...o }));

  function render() {
    container.innerHTML = "";
    container.className = `segmented-control ${compact ? "is-compact" : ""}`.trim();
    container.setAttribute("role", "radiogroup");
    if (label) container.setAttribute("aria-label", label);

    optsState.forEach((opt) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "seg-option";
      btn.dataset.value = opt.value;
      btn.setAttribute("role", "radio");
      const selected = opt.value === currentValue;
      btn.setAttribute("aria-checked", String(selected));
      btn.tabIndex = selected ? 0 : -1;
      if (opt.disabled) {
        btn.disabled = true;
        btn.title = opt.disabledReason || "当前不可用";
      } else if (opt.title) {
        btn.title = opt.title;
      }

      if (opt.swatch) {
        const dot = document.createElement("span");
        dot.className = "seg-swatch";
        dot.style.background = opt.swatch;
        dot.setAttribute("aria-hidden", "true");
        btn.appendChild(dot);
      }
      const span = document.createElement("span");
      span.textContent = opt.label;
      btn.appendChild(span);

      btn.addEventListener("click", () => {
        if (btn.disabled || opt.value === currentValue) return;
        currentValue = opt.value;
        syncSelection();
        onChange(currentValue);
      });

      btn.addEventListener("keydown", (e) => {
        const enabledBtns = [...container.querySelectorAll(".seg-option:not(:disabled)")];
        const idx = enabledBtns.indexOf(btn);
        if (idx === -1) return;
        let nextIdx = -1;
        if (e.key === "ArrowRight" || e.key === "ArrowDown") nextIdx = (idx + 1) % enabledBtns.length;
        else if (e.key === "ArrowLeft" || e.key === "ArrowUp") nextIdx = (idx - 1 + enabledBtns.length) % enabledBtns.length;
        else if (e.key === "Home") nextIdx = 0;
        else if (e.key === "End") nextIdx = enabledBtns.length - 1;
        if (nextIdx !== -1) {
          e.preventDefault();
          const target = enabledBtns[nextIdx];
          target.focus();
          target.click();
        }
      });

      container.appendChild(btn);
    });
  }

  function syncSelection() {
    container.querySelectorAll(".seg-option").forEach((btn) => {
      const selected = btn.dataset.value === currentValue;
      btn.setAttribute("aria-checked", String(selected));
      btn.tabIndex = selected ? 0 : -1;
    });
  }

  render();

  return {
    getValue: () => currentValue,
    setValue(val) {
      currentValue = val;
      syncSelection();
    },
    setOptionDisabled(val, disabled, reason = "") {
      const target = optsState.find((o) => o.value === val);
      if (target) {
        target.disabled = Boolean(disabled);
        target.disabledReason = reason;
        render();
      }
    },
  };
}

/**
 * Immediate on/off switch (role="switch"). Takes effect the moment it is flipped.
 */
export function createSwitch(container, { label, checked = false, onChange = () => {}, disabled = false, disabledReason = "" }) {
  let isChecked = Boolean(checked);
  let isDisabled = Boolean(disabled);
  let reason = disabledReason;

  container.innerHTML = "";
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "switch-control";
  btn.setAttribute("role", "switch");
  btn.setAttribute("aria-checked", String(isChecked));
  btn.innerHTML = `
    <span class="switch-track" aria-hidden="true"><span class="switch-thumb"></span></span>
    <span class="switch-label">${esc(label)}</span>
  `;

  function sync() {
    btn.setAttribute("aria-checked", String(isChecked));
    btn.disabled = isDisabled;
    btn.title = isDisabled ? (reason || "当前不可用") : "";
  }

  btn.addEventListener("click", () => {
    if (isDisabled) return;
    isChecked = !isChecked;
    sync();
    onChange(isChecked);
  });

  sync();
  container.appendChild(btn);

  return {
    getChecked: () => isChecked,
    setChecked(flag) {
      isChecked = Boolean(flag);
      sync();
    },
    setDisabled(flag, nextReason = "") {
      isDisabled = Boolean(flag);
      reason = nextReason;
      sync();
    },
  };
}

/**
 * Stacked radio group where each option carries a 1-line explanation under its label.
 */
export function createRadioGroup(container, { name, label = "", options = [], value = "", onChange = () => {} }) {
  let currentValue = value;

  function render() {
    container.innerHTML = "";
    container.className = "radio-stack";
    container.setAttribute("role", "radiogroup");
    if (label) container.setAttribute("aria-label", label);

    options.forEach((opt, idx) => {
      const id = `${name}-${idx}-${opt.value}`;
      const row = document.createElement("label");
      row.className = `radio-card ${opt.value === currentValue ? "is-selected" : ""} ${opt.disabled ? "is-disabled" : ""}`.trim();
      row.setAttribute("for", id);
      if (opt.disabled && opt.disabledReason) {
        row.title = opt.disabledReason;
      }

      row.innerHTML = `
        <input id="${esc(id)}" type="radio" name="${esc(name)}" value="${esc(opt.value)}" ${opt.value === currentValue ? "checked" : ""} ${opt.disabled ? "disabled" : ""} />
        <span class="radio-body">
          <span class="radio-title-row">
            <span class="radio-title">${esc(opt.title)}</span>
            ${opt.badge ? `<span class="badge ${opt.badgeClass || ""}">${esc(opt.badge)}</span>` : ""}
          </span>
          ${opt.description ? `<span class="radio-desc">${esc(opt.description)}</span>` : ""}
        </span>
      `;

      const input = row.querySelector("input");
      input.addEventListener("change", () => {
        if (!input.checked) return;
        currentValue = opt.value;
        sync();
        onChange(currentValue);
      });
      container.appendChild(row);
    });
  }

  function sync() {
    container.querySelectorAll(".radio-card").forEach((row) => {
      const input = row.querySelector("input");
      const checked = input.value === currentValue;
      input.checked = checked;
      row.classList.toggle("is-selected", checked);
    });
  }

  render();

  return {
    getValue: () => currentValue,
    setValue(val) {
      currentValue = val;
      sync();
    },
  };
}

/**
 * Shared menu popup builder (role="menu") for both DropdownMenu and SplitButton.
 */
function attachMenuPopup(anchorEl, triggerBtn, getItems, align = "right") {
  let menuEl = null;

  function close() {
    if (menuEl) {
      menuEl.remove();
      menuEl = null;
    }
    triggerBtn.setAttribute("aria-expanded", "false");
  }

  function open() {
    closeAnyOpenMenu();
    const items = typeof getItems === "function" ? getItems() : getItems;
    menuEl = document.createElement("div");
    menuEl.className = `dropdown-menu align-${align}`;
    menuEl.setAttribute("role", "menu");

    items.forEach((item) => {
      if (item.divider) {
        const hr = document.createElement("div");
        hr.className = "menu-divider";
        hr.setAttribute("role", "separator");
        menuEl.appendChild(hr);
        return;
      }
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `menu-item ${item.danger ? "is-danger" : ""}`.trim();
      btn.setAttribute("role", "menuitem");
      btn.disabled = Boolean(item.disabled);
      btn.innerHTML = `
        <span class="menu-item-label">${esc(item.label)}</span>
        ${item.hint ? `<span class="menu-item-hint">${esc(item.hint)}</span>` : ""}
      `;
      if (item.disabled && item.disabledReason) {
        btn.title = item.disabledReason;
        const reasonSpan = document.createElement("span");
        reasonSpan.className = "menu-item-hint";
        reasonSpan.textContent = item.disabledReason;
        if (!item.hint) btn.appendChild(reasonSpan);
      }

      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (btn.disabled) return;
        close();
        _openMenuCleanup = null;
        item.onSelect?.();
      });

      btn.addEventListener("keydown", (e) => {
        const activeItems = [...menuEl.querySelectorAll(".menu-item:not(:disabled)")];
        const idx = activeItems.indexOf(btn);
        if (e.key === "ArrowDown") {
          e.preventDefault();
          activeItems[(idx + 1) % activeItems.length]?.focus();
        } else if (e.key === "ArrowUp") {
          e.preventDefault();
          activeItems[(idx - 1 + activeItems.length) % activeItems.length]?.focus();
        } else if (e.key === "Escape") {
          e.preventDefault();
          close();
          triggerBtn.focus();
        }
      });

      menuEl.appendChild(btn);
    });

    anchorEl.appendChild(menuEl);
    triggerBtn.setAttribute("aria-expanded", "true");
    _openMenuCleanup = close;
    const first = menuEl.querySelector(".menu-item:not(:disabled)");
    first?.focus();
  }

  triggerBtn.setAttribute("aria-haspopup", "menu");
  triggerBtn.setAttribute("aria-expanded", "false");
  triggerBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    if (menuEl) {
      close();
      _openMenuCleanup = null;
    } else {
      open();
    }
  });
}

export function createDropdownMenuButton(container, { label = "…", ariaLabel = "更多操作", items, align = "right", className = "btn btn-ghost" }) {
  container.innerHTML = "";
  const anchor = document.createElement("div");
  anchor.className = "menu-anchor";
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = `${className} menu-trigger-btn`.trim();
  btn.setAttribute("aria-label", ariaLabel);
  btn.textContent = label;
  anchor.appendChild(btn);
  attachMenuPopup(anchor, btn, items, align);
  container.appendChild(anchor);
  return { button: btn };
}

export function createSplitButton(container, { primaryLabel, onPrimary, items, align = "right" }) {
  container.innerHTML = "";
  const anchor = document.createElement("div");
  anchor.className = "menu-anchor split-btn";

  const primaryBtn = document.createElement("button");
  primaryBtn.type = "button";
  primaryBtn.className = "btn btn-secondary split-main";
  primaryBtn.textContent = primaryLabel;
  primaryBtn.addEventListener("click", () => {
    if (!primaryBtn.disabled) onPrimary?.();
  });

  const caretBtn = document.createElement("button");
  caretBtn.type = "button";
  caretBtn.className = "btn btn-secondary split-caret";
  caretBtn.setAttribute("aria-label", `${primaryLabel}更多操作`);
  caretBtn.innerHTML = `<span aria-hidden="true">▾</span>`;

  anchor.appendChild(primaryBtn);
  anchor.appendChild(caretBtn);
  attachMenuPopup(anchor, caretBtn, items, align);
  container.appendChild(anchor);

  return {
    setBusy(busy, busyText = "处理中...") {
      primaryBtn.disabled = busy;
      caretBtn.disabled = busy;
      primaryBtn.textContent = busy ? busyText : primaryLabel;
    },
    setDisabled(disabled, reason = "") {
      primaryBtn.disabled = Boolean(disabled);
      primaryBtn.title = disabled ? reason : "";
    },
  };
}
