(() => {
  const state = {
    cfg: { width: 1920, height: 1080, aspect_ratio: "16:9", theme: "tech-dark", burn_subtitles: true, total_scenes: 1 },
    scene: null,
    timeline: null,
    sceneIndex: 0,
  };

  function clamp(v, min, max) {
    return Math.max(min, Math.min(max, v));
  }

  function easeOutCubic(x) {
    const t = clamp(x, 0, 1);
    return 1 - Math.pow(1 - t, 3);
  }

  function esc(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function renderHeader(sc) {
    if (!sc.title && !sc.section_title && !sc.tag) return "";
    return `
      <div class="scene-header">
        ${sc.tag ? `<div class="scene-tag">${esc(sc.tag)}</div>` : ""}
        ${sc.section_title ? `<div class="scene-section-kicker">${esc(sc.section_title)}</div>` : ""}
        ${sc.title ? `<h1 class="scene-title">${esc(sc.title)}</h1>` : ""}
      </div>
    `;
  }

  function buildSceneHTML(sc) {
    switch (sc.template) {
      case "slide_deck":
        return `
          <div class="deck-frame-wrap">
            <div class="deck-img-box">
              <img src="${esc(sc.slide_image)}" alt="${esc(sc.title)}" />
              <div id="deck-spotlight" class="deck-spotlight" style="display:none;"></div>
            </div>
          </div>
        `;

      case "hero":
        return `
          <div class="hero-wrap anim-block" data-reveal="0">
            ${sc.tag ? `<div class="scene-tag">${esc(sc.tag)}</div>` : ""}
            <h1 class="hero-title">${esc(sc.title)}</h1>
            ${sc.subtitle ? `<p class="hero-subtitle">${esc(sc.subtitle)}</p>` : ""}
          </div>
        `;

      case "section":
        return `
          <div class="section-wrap anim-block" data-reveal="0">
            ${sc.chapter_number ? `<div class="chapter-big-num">${esc(sc.chapter_number)}</div>` : ""}
            <h1 class="hero-title">${esc(sc.title)}</h1>
            ${sc.subtitle ? `<p class="hero-subtitle">${esc(sc.subtitle)}</p>` : ""}
            ${
              (sc.chapters || []).length
                ? `<div class="chapter-pills">${sc.chapters
                    .map(
                      (c) =>
                        `<span class="chapter-pill ${c === sc.title ? "is-current" : ""}">${esc(c)}</span>`
                    )
                    .join("")}</div>`
                : ""
            }
          </div>
        `;

      case "bullets":
        return `
          ${renderHeader(sc)}
          <div class="bullets-list">
            ${(sc.items || [])
              .map(
                (it, idx) => `
              <div class="bullet-card anim-item" data-idx="${idx}">
                <div class="bullet-badge">${esc(it.badge || String(idx + 1).padStart(2, "0"))}</div>
                <div>
                  <div class="bullet-title">${esc(it.title)}</div>
                  ${it.detail ? `<div class="bullet-detail">${esc(it.detail)}</div>` : ""}
                </div>
              </div>`
              )
              .join("")}
          </div>
        `;

      case "split_media": {
        const mediaHTML = `
          <div class="media-panel">
            <img src="${esc(sc.media_path)}" alt="${esc(sc.media_caption || sc.title)}" />
            ${sc.media_caption ? `<div class="media-caption">${esc(sc.media_caption)}</div>` : ""}
          </div>`;
        const listHTML = `
          <div class="bullets-list">
            ${(sc.items || [])
              .map(
                (it, idx) => `
              <div class="bullet-card anim-item" data-idx="${idx}">
                <div class="bullet-badge">${esc(it.badge || String(idx + 1).padStart(2, "0"))}</div>
                <div>
                  <div class="bullet-title">${esc(it.title)}</div>
                  ${it.detail ? `<div class="bullet-detail">${esc(it.detail)}</div>` : ""}
                </div>
              </div>`
              )
              .join("")}
          </div>`;
        return `
          ${renderHeader(sc)}
          <div class="split-grid">
            ${sc.media_side === "left" ? mediaHTML + listHTML : listHTML + mediaHTML}
          </div>
        `;
      }

      case "flow":
        return `
          ${renderHeader(sc)}
          <div class="flow-track">
            ${(sc.items || [])
              .map(
                (it, idx) => `
              <div class="flow-node anim-item" data-idx="${idx}">
                <div class="flow-step-num">STEP ${String(idx + 1).padStart(2, "0")}</div>
                <div class="bullet-title">${esc(it.title)}</div>
                ${it.detail ? `<div class="bullet-detail">${esc(it.detail)}</div>` : ""}
              </div>`
              )
              .join("")}
          </div>
        `;

      case "comparison":
        return `
          ${renderHeader(sc)}
          <div class="cmp-table">
            <div class="cmp-row">
              <div class="cmp-cell" style="font-weight:700;color:var(--text-muted);">对比维度</div>
              <div class="cmp-cell" style="font-weight:750;">${esc(sc.left_title || "传统方案")}</div>
              <div class="cmp-cell cmp-right" style="font-weight:800;">${esc(sc.right_title || "优化方案")}</div>
            </div>
            ${(sc.rows || [])
              .map(
                (r, idx) => `
              <div class="cmp-row anim-item" data-idx="${idx}">
                <div class="cmp-cell" style="font-weight:700;color:var(--text-secondary);">${esc(r.dimension)}</div>
                <div class="cmp-cell">${esc(r.left)}</div>
                <div class="cmp-cell cmp-right">${esc(r.right)}</div>
              </div>`
              )
              .join("")}
          </div>
        `;

      case "quote_code":
        if (sc.code) {
          const codeLines = String(sc.code).split("\n");
          return `
            ${renderHeader(sc)}
            <div class="code-layout">
              <div class="code-box">
                ${codeLines
                  .map(
                    (ln, i) =>
                      `<div class="code-line" data-line="${i + 1}">${esc(ln) || " "}</div>`
                  )
                  .join("")}
              </div>
              <div class="bullets-list">
                ${(sc.notes || [])
                  .map(
                    (n, idx) => `
                  <div class="bullet-card anim-item" data-idx="${idx}">
                    <div class="bullet-detail" style="color:var(--text-primary);font-size:29px;">${esc(n)}</div>
                  </div>`
                  )
                  .join("")}
              </div>
            </div>
          `;
        }
        return `
          ${renderHeader(sc)}
          <div class="quote-card anim-block" data-reveal="0">
            “${esc(sc.quote || sc.subtitle)}”
            ${sc.author ? `<div style="margin-top:24px;font-size:28px;color:var(--accent);">— ${esc(sc.author)}</div>` : ""}
          </div>
        `;

      case "summary":
      default:
        return `
          ${renderHeader(sc)}
          <div class="metrics-grid">
            ${(sc.items || [])
              .map(
                (it, idx) => `
              <div class="metric-card anim-item" data-idx="${idx}">
                ${it.value ? `<div class="metric-val">${esc(it.value)}</div>` : ""}
                <div class="bullet-title">${esc(it.title)}</div>
                ${it.detail ? `<div class="bullet-detail">${esc(it.detail)}</div>` : ""}
              </div>`
              )
              .join("")}
          </div>
        `;
    }
  }

  window.__setupStage = function (cfg) {
    Object.assign(state.cfg, cfg || {});
    const body = document.body;
    body.className = `theme-${state.cfg.theme || "tech-dark"} ${
      state.cfg.aspect_ratio === "9:16" ? "aspect-9-16" : "aspect-16-9"
    } ${state.cfg.burn_subtitles === false ? "no-subtitles" : ""}`.trim();
    body.classList.toggle("safe-deck", state.scene?.template === "slide_deck" && state.scene.framing !== "full");
  };

  function autoFitSceneCanvas(canvas, sceneData) {
    if (!canvas || !sceneData || sceneData.template === "slide_deck") return;
    const inner = canvas.querySelector(".scene-fit-inner");
    if (!inner) return;
    inner.style.transform = "";

    // Shrink code font size gracefully when code has many lines before falling back to scale
    const codeBox = inner.querySelector(".code-box");
    if (codeBox) {
      let fontPx = 26;
      codeBox.style.fontSize = `${fontPx}px`;
      while (fontPx > 14 && (codeBox.scrollHeight > codeBox.clientHeight || inner.scrollHeight > canvas.clientHeight)) {
        fontPx -= 2;
        codeBox.style.fontSize = `${fontPx}px`;
      }
    }

    const availH = canvas.clientHeight;
    const availW = canvas.clientWidth;
    if (availH <= 0 || availW <= 0) return;
    const contentH = inner.scrollHeight;
    const contentW = inner.scrollWidth;
    if (contentH > availH + 2 || contentW > availW + 2) {
      const ratio = Math.min(availH / Math.max(1, contentH), availW / Math.max(1, contentW));
      const scale = clamp(ratio, 0.56, 1.0);
      inner.style.transform = `scale(${scale.toFixed(4)})`;
    }
  }

  window.__auditLayout = function () {
    const canvas = document.getElementById("scene-canvas");
    const band = document.getElementById("subtitle-band");
    const sc = state.scene;
    const issues = [];
    if (!canvas || !sc) return { ok: true, overflow_px: 0, subtitle_overlap: false, issues };

    let overflowPx = 0;
    let subtitleOverlap = false;
    const isFullDeck = sc.template === "slide_deck" && sc.framing === "full";

    if (sc.template !== "slide_deck") {
      const inner = canvas.querySelector(".scene-fit-inner") || canvas;
      const cRect = canvas.getBoundingClientRect();
      const iRect = inner.getBoundingClientRect();
      const overTop = Math.max(0, Math.round(cRect.top - iRect.top));
      const overBottom = Math.max(0, Math.round(iRect.bottom - cRect.bottom));
      const overLeft = Math.max(0, Math.round(cRect.left - iRect.left));
      const overRight = Math.max(0, Math.round(iRect.right - cRect.right));
      overflowPx = Math.max(overTop, overBottom, overLeft, overRight);
      if (overflowPx > 6) {
        issues.push(`主画布内容超出安全区域 ${overflowPx}px`);
      }
      if (state.cfg.burn_subtitles !== false && band) {
        const bRect = band.getBoundingClientRect();
        if (bRect.height > 0 && iRect.bottom > bRect.top + 2) {
          subtitleOverlap = true;
          issues.push(`主画布底部与字幕区重叠 ${Math.round(iRect.bottom - bRect.top)}px`);
        }
      }
    } else if (!isFullDeck && state.cfg.burn_subtitles !== false && band) {
      const cRect = canvas.getBoundingClientRect();
      const bRect = band.getBoundingClientRect();
      if (bRect.height > 0 && cRect.bottom > bRect.top + 2) {
        subtitleOverlap = true;
        issues.push(`PPT 安全画布与底部字幕带重叠 ${Math.round(cRect.bottom - bRect.top)}px`);
      }
    }

    return {
      ok: issues.length === 0,
      overflow_px: overflowPx,
      subtitle_overlap: subtitleOverlap,
      issues,
    };
  };

  window.__loadScene = function (sceneData, sceneTimeline, sceneIndex) {
    state.scene = sceneData;
    state.timeline = sceneTimeline;
    state.sceneIndex = sceneIndex || 0;

    const canvas = document.getElementById("scene-canvas");
    const isFullDeck = sceneData.template === "slide_deck" && sceneData.framing === "full";
    canvas.className = sceneData.template === "slide_deck" ? (isFullDeck ? "deck-full" : "deck-safe") : "";
    document.body.classList.toggle("safe-deck", sceneData.template === "slide_deck" && !isFullDeck);
    const html = buildSceneHTML(sceneData);
    canvas.innerHTML = sceneData.template === "slide_deck" ? html : `<div class="scene-fit-inner">${html}</div>`;
    autoFitSceneCanvas(canvas, sceneData);
    window.__seek(0);
  };

  window.__seek = function (localMs) {
    const sc = state.scene;
    const tl = state.timeline;
    if (!sc || !tl) return;

    const dur = Math.max(1, tl.duration_ms || 1);
    const canvas = document.getElementById("scene-canvas");

    // Scene entrance & exit smooth fade (220ms fade-in, 180ms fade-out)
    const enterP = easeOutCubic(localMs / 220);
    const exitP = localMs > dur - 180 ? clamp((dur - localMs) / 180, 0, 1) : 1;
    canvas.style.opacity = String(clamp(Math.min(enterP, exitP), 0, 1));

    // Top overall video progress bar
    const totalScenes = Math.max(1, state.cfg.total_scenes || 1);
    const pct = (state.sceneIndex / totalScenes) * 100;
    document.getElementById("top-progress-bar").style.width = `${pct.toFixed(2)}%`;

    // Determine active beat
    const beats = tl.beats || [];
    let activeBeat = null;
    let maxRevealedIdx = -1;
    for (let i = 0; i < beats.length; i++) {
      const b = beats[i];
      if (localMs >= b.local_start_ms) {
        if (localMs < b.local_end_ms) activeBeat = b;
        const rIdx = b.reveal_index !== null && b.reveal_index !== undefined ? b.reveal_index : i;
        if (rIdx > maxRevealedIdx) maxRevealedIdx = rIdx;
      }
    }
    if (localMs < (beats[0]?.local_start_ms ?? 0) && beats.length > 0) {
      // Pre-reveal index 0 slightly during lead-in if there's only 1 beat
      if (beats.length === 1) maxRevealedIdx = 0;
    }

    // Update animated list items
    const items = canvas.querySelectorAll(".anim-item");
    items.forEach((el) => {
      const idx = parseInt(el.getAttribute("data-idx") || "0", 10);
      if (idx > maxRevealedIdx) {
        el.style.opacity = "0";
        el.style.transform = "translateY(22px)";
        el.classList.remove("is-active");
      } else {
        // Find beat responsible for revealing idx
        const matchingBeat = beats.find((b, bi) => (b.reveal_index ?? bi) >= idx);
        const p = matchingBeat
          ? easeOutCubic((localMs - matchingBeat.local_start_ms) / Math.max(1, matchingBeat.anim_end_ms - matchingBeat.local_start_ms))
          : 1;
        el.style.opacity = String(clamp(p, 0, 1));
        el.style.transform = `translateY(${((1 - p) * 22).toFixed(2)}px)`;
        if (idx === maxRevealedIdx && items.length > 1) {
          el.classList.add("is-active");
        } else {
          el.classList.remove("is-active");
        }
      }
    });

    // Update slide_deck spotlight if present
    const spotEl = document.getElementById("deck-spotlight");
    if (spotEl) {
      const sp = activeBeat?.spotlight;
      if (sp) {
        const p = easeOutCubic((localMs - activeBeat.local_start_ms) / Math.max(1, activeBeat.anim_end_ms - activeBeat.local_start_ms));
        const image = canvas.querySelector('.deck-img-box img');
        const box = image.parentElement;
        const scale = Math.min(box.clientWidth / (image.naturalWidth || box.clientWidth), box.clientHeight / (image.naturalHeight || box.clientHeight));
        const width = (image.naturalWidth || box.clientWidth) * scale;
        const height = (image.naturalHeight || box.clientHeight) * scale;
        const previous = beats.slice(0, beats.indexOf(activeBeat)).reverse().find(b => b.spotlight)?.spotlight;
        const rect = previous ? Object.fromEntries(['x', 'y', 'w', 'h'].map(key => [key, previous[key] + (sp[key] - previous[key]) * p])) : sp;
        spotEl.style.display = "block";
        spotEl.style.left = `${(box.clientWidth - width) / 2 + rect.x * width / 100}px`;
        spotEl.style.top = `${(box.clientHeight - height) / 2 + rect.y * height / 100}px`;
        spotEl.style.width = `${rect.w * width / 100}px`;
        spotEl.style.height = `${rect.h * height / 100}px`;
        spotEl.style.opacity = String(previous ? 1 : clamp(p, 0, 1));
      } else {
        spotEl.style.display = "none";
      }
    }

    // Update code line highlights if present
    const hlSet = new Set(activeBeat?.highlight_lines || []);
    canvas.querySelectorAll(".code-line").forEach((lineEl) => {
      const ln = parseInt(lineEl.getAttribute("data-line") || "0", 10);
      if (hlSet.size > 0 && hlSet.has(ln)) {
        lineEl.classList.add("is-hl");
      } else {
        lineEl.classList.remove("is-hl");
      }
    });

    // Update bottom subtitle pill strictly from timeline subtitles
    const pill = document.getElementById("subtitle-pill");
    const subs = tl.subtitles || [];
    let activeSub = null;
    for (let i = 0; i < subs.length; i++) {
      const s = subs[i];
      if (localMs >= s.local_start_ms && localMs < s.local_end_ms) {
        activeSub = s;
        break;
      }
    }
    if (state.cfg.burn_subtitles !== false && activeSub && activeSub.text) {
      pill.style.display = "inline-block";
      pill.textContent = activeSub.text;
      pill.style.fontSize = "";
      const band = document.getElementById("subtitle-band");
      let size = parseFloat(getComputedStyle(pill).fontSize);
      const fits = () => {
        const p = pill.getBoundingClientRect(), b = band.getBoundingClientRect();
        return p.left >= b.left - 0.1 && p.right <= b.right + 0.1 &&
          p.top >= b.top - 0.1 && p.bottom <= b.bottom + 0.1 &&
          pill.scrollWidth <= pill.clientWidth && pill.scrollHeight <= pill.clientHeight;
      };
      while (!fits() && size > 8) {
        size = Math.max(8, size - 1);
        pill.style.fontSize = `${size}px`;
      }
      if (!fits()) {
        pill.style.display = "none";
        throw new Error(`字幕无法完整放入安全区（场景 ${sc.id || sc.template}，字幕 ${activeSub.index ?? "?"}，${activeSub.local_start_ms}ms，最小字号 8px），请缩短或拆分字幕`);
      }
    } else {
      pill.style.display = "none";
      pill.textContent = "";
    }
  };
})();
