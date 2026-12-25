(() => {
  const state = {
    cfg: { width: 1920, height: 1080, aspect_ratio: "16:9", theme: "tech-dark", burn_subtitles: true, total_scenes: 1 },
    scene: null,
    timeline: null,
    sceneIndex: 0,
    minCaptionPx: null,
    captionFloorPx: 20,
    fullDeckSpotOverlap: false,
    fullDeckSpotOverlapPx: 0,
    fullDeckSubOverlap: false,
    fullDeckSubOverlapPx: 0,
  };

  function getCaptionFloorPx() {
    return state.cfg.aspect_ratio === "9:16" ? 24 : 20;
  }

  function computeMaxRevealIndex(beats) {
    if (!Array.isArray(beats) || beats.length === 0) return -1;
    let maxIdx = -1;
    for (let i = 0; i < beats.length; i++) {
      const b = beats[i];
      const rIdx = b && b.reveal_index !== null && b.reveal_index !== undefined ? Number(b.reveal_index) : i;
      if (Number.isFinite(rIdx) && rIdx > maxIdx) maxIdx = rIdx;
    }
    return maxIdx;
  }

  function rectsIntersect(a, b, pad = 0) {
    if (!a || !b || a.width <= 0 || a.height <= 0 || b.width <= 0 || b.height <= 0) return false;
    return a.right > b.left + pad && a.left < b.right - pad && a.bottom > b.top + pad && a.top < b.bottom - pad;
  }

  function getFittedMediaRect(mediaEl) {
    if (!mediaEl) return null;
    const box = mediaEl.parentElement;
    if (!box) return null;
    const bRect = box.getBoundingClientRect();
    const natW = mediaEl.naturalWidth || mediaEl.videoWidth || bRect.width;
    const natH = mediaEl.naturalHeight || mediaEl.videoHeight || bRect.height;
    if (natW <= 0 || natH <= 0 || bRect.width <= 0 || bRect.height <= 0) return null;
    const scale = Math.min(bRect.width / natW, bRect.height / natH);
    const width = natW * scale;
    const height = natH * scale;
    const left = bRect.left + (bRect.width - width) / 2;
    const top = bRect.top + (bRect.height - height) / 2;
    return { left, top, right: left + width, bottom: top + height, width, height };
  }

  function getActiveSlideMediaEl(canvas) {
    return (
      canvas.querySelector("#deck-curr-layer .deck-step-img[style*='z-index: 2']") ||
      canvas.querySelector("#deck-curr-layer img") ||
      canvas.querySelector("#deck-curr-layer video") ||
      canvas.querySelector("#deck-curr-layer iframe.deck-svg-frame") ||
      canvas.querySelector(".deck-img-box img")
    );
  }

  function isBlankBottomMargin(mediaEl, overlapRatio) {
    // Best-effort check: skip warning when the overlapped bottom strip of an image is uniform blank margin.
    if (!mediaEl || mediaEl.tagName !== "IMG" || !mediaEl.complete || !mediaEl.naturalWidth || !mediaEl.naturalHeight) {
      return false;
    }
    try {
      const sw = 64;
      const sh = Math.max(2, Math.min(24, Math.round(64 * overlapRatio)));
      const off = document.createElement("canvas");
      off.width = sw;
      off.height = sh;
      const ctx = off.getContext("2d");
      if (!ctx) return false;
      const srcH = Math.max(1, Math.round(mediaEl.naturalHeight * overlapRatio));
      ctx.drawImage(mediaEl, 0, mediaEl.naturalHeight - srcH, mediaEl.naturalWidth, srcH, 0, 0, sw, sh);
      const data = ctx.getImageData(0, 0, sw, sh).data;
      let sumR = 0, sumG = 0, sumB = 0;
      const count = sw * sh;
      for (let i = 0; i < data.length; i += 4) {
        sumR += data[i];
        sumG += data[i + 1];
        sumB += data[i + 2];
      }
      const meanR = sumR / count, meanG = sumG / count, meanB = sumB / count;
      let variance = 0;
      for (let i = 0; i < data.length; i += 4) {
        const dr = data[i] - meanR;
        const dg = data[i + 1] - meanG;
        const db = data[i + 2] - meanB;
        variance += (dr * dr + dg * dg + db * db) / 3;
      }
      const stddev = Math.sqrt(variance / count);
      return stddev < 2.0;
    } catch (_) {
      return false;
    }
  }

  function resolveExcerptSource(sc) {
    if (sc && String(sc.excerpt_source || "").trim()) {
      return String(sc.excerpt_source).trim();
    }
    if (sc && String(sc.author || "").trim()) {
      return String(sc.author).trim();
    }
    const ev = sc && Array.isArray(sc.evidence) && sc.evidence.length > 0 ? sc.evidence[0] : null;
    if (ev && String(ev.source || "").trim()) {
      const parts = [String(ev.source).trim()];
      if (String(ev.section || "").trim()) parts.push(String(ev.section).trim());
      if (ev.page !== null && ev.page !== undefined && String(ev.page).trim() !== "") {
        parts.push(`第 ${String(ev.page).trim()} 页`);
      }
      return parts.join(" · ");
    }
    return "";
  }

  function populateQuoteExcerpt(canvas, sc) {
    if (!canvas || !sc || sc.template !== "quote_excerpt") return;
    const srcEl = canvas.querySelector("[data-excerpt-source]");
    const quoteEl = canvas.querySelector("[data-excerpt-quote]");
    const metaEl = canvas.querySelector("[data-excerpt-meta]");
    const srcText = resolveExcerptSource(sc);
    if (srcEl) srcEl.textContent = srcText;
    if (!quoteEl) return;

    while (quoteEl.firstChild) quoteEl.removeChild(quoteEl.firstChild);
    const rawQuote = String(sc.quote || sc.subtitle || "").trim();
    if (!rawQuote) return;

    const rawHighlights = Array.isArray(sc.excerpt_highlights)
      ? sc.excerpt_highlights.map((s) => String(s || "").trim()).filter(Boolean)
      : [];

    const appendMark = (text, idx) => {
      const mark = document.createElement("mark");
      mark.className = "excerpt-hl anim-item";
      mark.setAttribute("data-idx", String(idx));
      mark.style.backgroundSize = "0% 100%";
      mark.style.setProperty("--hl-progress", "0");
      mark.textContent = text;
      quoteEl.appendChild(mark);
    };

    let markCount = 0;
    if (rawHighlights.length > 0) {
      const spans = [];
      let cursor = 0;
      const overlaps = (start, end) => spans.some((sp) => start < sp.end && end > sp.start);
      rawHighlights.forEach((phrase, idx) => {
        let pos = rawQuote.indexOf(phrase, cursor);
        if (pos === -1 || overlaps(pos, pos + phrase.length)) {
          pos = rawQuote.indexOf(phrase, 0);
          while (pos !== -1 && overlaps(pos, pos + phrase.length)) {
            pos = rawQuote.indexOf(phrase, pos + 1);
          }
        }
        if (pos !== -1) {
          spans.push({ start: pos, end: pos + phrase.length, idx, text: phrase });
          cursor = Math.max(cursor, pos + phrase.length);
        }
      });
      spans.sort((a, b) => a.start - b.start);
      let outCursor = 0;
      spans.forEach((sp) => {
        if (sp.start > outCursor) {
          quoteEl.appendChild(document.createTextNode(rawQuote.slice(outCursor, sp.start)));
        }
        appendMark(sp.text, sp.idx);
        outCursor = sp.end;
      });
      if (outCursor < rawQuote.length) {
        quoteEl.appendChild(document.createTextNode(rawQuote.slice(outCursor)));
      }
      markCount = spans.length;
    } else if (rawQuote.includes("**") || rawQuote.includes("[[")) {
      const MARK_RE = /\*\*([^*\n]+?)\*\*|\[\[([^\]\n]+?)\]\]/g;
      let lastIdx = 0;
      let match;
      while ((match = MARK_RE.exec(rawQuote)) !== null) {
        if (match.index > lastIdx) {
          quoteEl.appendChild(document.createTextNode(rawQuote.slice(lastIdx, match.index)));
        }
        appendMark(match[1] !== undefined ? match[1] : match[2], markCount);
        markCount += 1;
        lastIdx = MARK_RE.lastIndex;
      }
      if (lastIdx < rawQuote.length) {
        quoteEl.appendChild(document.createTextNode(rawQuote.slice(lastIdx)));
      }
    } else {
      appendMark(rawQuote, 0);
      markCount = 1;
    }

    if (metaEl) {
      if (markCount > 0) {
        metaEl.textContent =
          state.cfg.theme === "blueprint-tech"
            ? `HIGHLIGHTS // ${String(markCount).padStart(2, "0")}`
            : `核心划线 · ${markCount} 处`;
      } else {
        metaEl.textContent = "";
      }
    }
  }

  function applyEditorialHighlights(root) {
    if (!root || state.cfg.theme !== "editorial-paper") return;
    const MARK_RE = /\*\*([^*\n]+?)\*\*|\[\[([^\]\n]+?)\]\]/g;
    const targets = root.querySelectorAll(
      ".hero-title, .hero-subtitle, .scene-title, .bullet-title, .bullet-detail, .quote-card, .cmp-cell"
    );
    targets.forEach((el) => {
      const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
      const textNodes = [];
      let node;
      while ((node = walker.nextNode())) {
        if (node.nodeValue && (node.nodeValue.includes("**") || node.nodeValue.includes("[["))) {
          textNodes.push(node);
        }
      }
      textNodes.forEach((tNode) => {
        const text = tNode.nodeValue || "";
        MARK_RE.lastIndex = 0;
        let lastIdx = 0;
        let match;
        let changed = false;
        const frag = document.createDocumentFragment();
        while ((match = MARK_RE.exec(text)) !== null) {
          changed = true;
          if (match.index > lastIdx) {
            frag.appendChild(document.createTextNode(text.slice(lastIdx, match.index)));
          }
          const span = document.createElement("span");
          span.className = "ed-accent";
          span.textContent = match[1] !== undefined ? match[1] : match[2];
          frag.appendChild(span);
          lastIdx = MARK_RE.lastIndex;
        }
        if (changed) {
          if (lastIdx < text.length) {
            frag.appendChild(document.createTextNode(text.slice(lastIdx)));
          }
          if (tNode.parentNode) {
            tNode.parentNode.replaceChild(frag, tNode);
          }
        }
      });
    });
  }

  function checkFullDeckOcclusion(canvas, band, sc, tl) {
    if (!canvas || !band || !sc || sc.template !== "slide_deck" || sc.framing !== "full") return;
    if (state.cfg.burn_subtitles === false) return;
    const bRect = band.getBoundingClientRect();
    if (bRect.height <= 0 || bRect.width <= 0) return;

    const spotEl = document.getElementById("deck-spotlight");
    if (spotEl && spotEl.style.display !== "none") {
      const sRect = spotEl.getBoundingClientRect();
      if (rectsIntersect(sRect, bRect, 2)) {
        const ovPx = Math.round(Math.min(sRect.bottom, bRect.bottom) - Math.max(sRect.top, bRect.top));
        state.fullDeckSpotOverlap = true;
        state.fullDeckSpotOverlapPx = Math.max(state.fullDeckSpotOverlapPx, ovPx);
      }
    }

    const pill = document.getElementById("subtitle-pill");
    const hasSubs = Boolean((tl && Array.isArray(tl.subtitles) && tl.subtitles.length > 0) || (pill && pill.style.display !== "none"));
    if (!hasSubs) return;

    const mediaEl = getActiveSlideMediaEl(canvas);
    const mRect = getFittedMediaRect(mediaEl);
    if (!mRect) return;
    const targetRect = (pill && pill.style.display !== "none") ? pill.getBoundingClientRect() : bRect;
    if (rectsIntersect(mRect, targetRect, 2)) {
      const ovPx = Math.round(Math.min(mRect.bottom, targetRect.bottom) - Math.max(mRect.top, targetRect.top));
      const overlapRatio = clamp(ovPx / Math.max(1, mRect.height), 0.02, 0.35);
      if (!isBlankBottomMargin(mediaEl, overlapRatio)) {
        state.fullDeckSubOverlap = true;
        state.fullDeckSubOverlapPx = Math.max(state.fullDeckSubOverlapPx, ovPx);
      }
    }
  }

  function clamp(v, min, max) {
    return Math.max(min, Math.min(max, v));
  }

  function easeOutCubic(x) {
    const t = clamp(x, 0, 1);
    return 1 - Math.pow(1 - t, 3);
  }

  function easeInOutCubic(x) {
    const t = clamp(x, 0, 1);
    return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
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
      case "slide_deck": {
        const beatStepUrls = [];
        const seenUrls = new Set();
        const addUrl = (u) => {
          if (u && !seenUrls.has(u)) {
            seenUrls.add(u);
            beatStepUrls.push(u);
          }
        };
        (sc.beats || []).forEach((b) => addUrl(b.slide_image));
        addUrl(sc.slide_image);
        const primaryUrl = beatStepUrls[0] || sc.slide_image || "";
        const prevLayerHTML = sc._prev_slide_image
          ? `<div id="deck-prev-layer" class="deck-layer deck-prev-layer"><img src="${esc(sc._prev_slide_image)}" alt="上一页" /></div>`
          : `<div id="deck-prev-layer" class="deck-layer deck-prev-layer" style="display:none;"></div>`;
        let currMediaHTML = "";
        if (sc._svg_deck_url) {
          currMediaHTML = `<iframe id="deck-svg-frame" class="deck-svg-frame" data-svg-src="${esc(sc._svg_deck_url)}" src="${esc(sc._svg_deck_url)}" title="PPT 交互动画舞台"></iframe>`;
        } else if (sc._live_video_url) {
          currMediaHTML = `<video id="deck-live-video" src="${esc(sc._live_video_url)}" muted playsinline preload="auto" poster="${esc(primaryUrl)}"></video>`;
        } else if (sc._video_frame_mode) {
          currMediaHTML = `<img id="deck-video-frame" src="${esc(primaryUrl)}" alt="${esc(sc.title)}" />`;
        } else if (beatStepUrls.length > 1) {
          currMediaHTML = beatStepUrls
            .map(
              (u, i) =>
                `<img class="deck-step-img" data-step-src="${esc(u)}" src="${esc(u)}" alt="${esc(sc.title)}" style="opacity:${i === 0 ? 1 : 0};z-index:${i === 0 ? 2 : 0};" />`
            )
            .join("");
        } else {
          currMediaHTML = `<img src="${esc(primaryUrl)}" alt="${esc(sc.title)}" />`;
        }
        return `
          <div class="deck-frame-wrap">
            <div class="deck-img-box">
              ${prevLayerHTML}
              <div id="deck-curr-layer" class="deck-layer deck-curr-layer">
                ${currMediaHTML}
                <div id="deck-spotlight" class="deck-spotlight" style="display:none;"></div>
              </div>
            </div>
          </div>
        `;
      }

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

      case "timeline": {
        const items = sc.items || [];
        return `
          ${renderHeader(sc)}
          <div class="timeline-track ${items.length <= 4 ? "is-compact" : "is-dense"}">
            ${items
              .map(
                (it, idx) => `
              <div class="timeline-item anim-item" data-idx="${idx}">
                <div class="timeline-marker">
                  <span class="timeline-year">${esc(it.value || it.badge || String(idx + 1).padStart(2, "0"))}</span>
                  <span class="timeline-dot"></span>
                </div>
                <div class="timeline-content">
                  <div class="bullet-title">${esc(it.title)}</div>
                  ${it.detail ? `<div class="bullet-detail">${esc(it.detail)}</div>` : ""}
                </div>
              </div>`
              )
              .join("")}
          </div>
        `;
      }

      case "cause_chain": {
        const items = sc.items || [];
        return `
          ${renderHeader(sc)}
          <div class="cause-chain-track">
            ${items
              .map((it, idx) => {
                const defaultRole =
                  idx === 0 ? "原因" : idx === items.length - 1 ? "结果" : "机制";
                const role = it.badge || it.value || defaultRole;
                return `
              <div class="cause-node anim-item" data-idx="${idx}" data-role="${esc(role)}">
                <div class="cause-meta">
                  <span class="cause-role">${esc(role)}</span>
                  <span class="cause-seq">${String(idx + 1).padStart(2, "0")}</span>
                </div>
                <div class="cause-body">
                  <div class="bullet-title">${esc(it.title)}</div>
                  ${it.detail ? `<div class="bullet-detail">${esc(it.detail)}</div>` : ""}
                </div>
              </div>`;
              })
              .join("")}
          </div>
        `;
      }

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

      case "quote_excerpt": {
        const kicker = sc.tag || (state.cfg.theme === "blueprint-tech" ? "REF // SOURCE EXCERPT" : "原文摘录");
        return `
          ${sc.title || sc.section_title ? renderHeader({ section_title: sc.section_title, title: sc.title }) : ""}
          <div class="excerpt-stage">
            <article class="excerpt-card">
              <div class="excerpt-masthead">
                <span class="excerpt-kicker">${esc(kicker)}</span>
                <span class="excerpt-source" data-excerpt-source="1"></span>
              </div>
              <div class="excerpt-body-wrap">
                <blockquote class="excerpt-quote" data-excerpt-quote="1"></blockquote>
              </div>
              <div class="excerpt-footer">
                <span class="excerpt-rule-mark"></span>
                <span class="excerpt-meta-note" data-excerpt-meta="1"></span>
              </div>
            </article>
          </div>
        `;
      }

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
    state.captionFloorPx = getCaptionFloorPx();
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
    const tl = state.timeline;
    const issues = [];
    const captionWarnings = [];
    const floorPx = getCaptionFloorPx();
    const framingMode = sc && sc.template === "slide_deck" ? (sc.framing === "full" ? "full" : "safe") : "dynamic";
    if (!canvas || !sc) {
      return {
        ok: true,
        overflow_px: 0,
        subtitle_overlap: false,
        framing_mode: framingMode,
        coverage: { expected: 0, visible: 0, hidden_indices: [], ok: true },
        caption_metrics: { min_caption_px: null, floor_px: floorPx, below_floor: false },
        caption_warnings: captionWarnings,
        issues,
      };
    }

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
    } else if (isFullDeck && state.cfg.burn_subtitles !== false && band) {
      checkFullDeckOcclusion(canvas, band, sc, tl);
      if (state.fullDeckSpotOverlap) {
        subtitleOverlap = true;
        issues.push(`PPT 全画幅高亮框与底部字幕区重叠 ${state.fullDeckSpotOverlapPx}px，请上移高亮区域或切换 framing="safe"`);
      }
      if (state.fullDeckSubOverlap) {
        captionWarnings.push(`PPT 全画幅（framing="full"）底部字幕覆盖幻灯片画面底部 ${state.fullDeckSubOverlapPx}px，若底部含关键文字建议切换 framing="safe"`);
      }
    }

    // Deterministic full-scene content coverage audit based on all beats in timeline
    const animItems = Array.from(canvas.querySelectorAll(".anim-item"));
    const maxRevealedAcrossScene = computeMaxRevealIndex((tl && tl.beats) || []);
    const hiddenIndices = [];
    animItems.forEach((el) => {
      const idx = parseInt(el.getAttribute("data-idx") || "0", 10);
      if (idx > maxRevealedAcrossScene) hiddenIndices.push(idx);
    });
    const coverage = {
      expected: animItems.length,
      visible: animItems.length - hiddenIndices.length,
      hidden_indices: hiddenIndices,
      ok: hiddenIndices.length === 0,
    };
    if (!coverage.ok) {
      issues.push(
        `内容覆盖不全：共 ${coverage.expected} 个要点，仅展示 ${coverage.visible} 个（未展示索引: ${coverage.hidden_indices.join(", ")}）`
      );
    }

    // Minimum readable caption font floor telemetry
    const minCaptionPx = state.minCaptionPx;
    const belowFloor = minCaptionPx !== null && minCaptionPx < floorPx;
    const captionMetrics = {
      min_caption_px: minCaptionPx,
      floor_px: floorPx,
      below_floor: belowFloor,
    };
    if (belowFloor) {
      captionWarnings.push(
        `字幕最小字号 ${minCaptionPx}px 低于推荐可读下限 ${floorPx}px（建议缩短或拆分长句）`
      );
    }

    return {
      ok: issues.length === 0,
      overflow_px: overflowPx,
      subtitle_overlap: subtitleOverlap,
      framing_mode: framingMode,
      coverage,
      caption_metrics: captionMetrics,
      caption_warnings: captionWarnings,
      issues,
    };
  };

  window.__loadScene = function (sceneData, sceneTimeline, sceneIndex) {
    state.scene = sceneData;
    state.timeline = sceneTimeline;
    state.sceneIndex = sceneIndex || 0;
    state.minCaptionPx = null;
    state.captionFloorPx = getCaptionFloorPx();
    state.fullDeckSpotOverlap = false;
    state.fullDeckSpotOverlapPx = 0;
    state.fullDeckSubOverlap = false;
    state.fullDeckSubOverlapPx = 0;

    const canvas = document.getElementById("scene-canvas");
    const isSlideDeck = sceneData.template === "slide_deck";
    const isFullDeck = isSlideDeck && sceneData.framing === "full";
    canvas.className = isSlideDeck ? (isFullDeck ? "deck-full" : "deck-safe") : "";
    document.body.classList.toggle("is-slide-deck", isSlideDeck);
    document.body.classList.toggle("safe-deck", isSlideDeck && !isFullDeck);

    // Keep persistent SVG+SMIL iframe mounted across consecutive slides in the same deck
    const existingSvg = document.getElementById("deck-svg-frame");
    if (
      sceneData.template === "slide_deck" &&
      sceneData._svg_deck_url &&
      existingSvg &&
      existingSvg.getAttribute("data-svg-src") === sceneData._svg_deck_url
    ) {
      const prevLayer = document.getElementById("deck-prev-layer");
      if (prevLayer) {
        if (sceneData._prev_slide_image) {
          let prevImg = prevLayer.querySelector("img");
          if (!prevImg) {
            prevImg = document.createElement("img");
            prevImg.alt = "上一页";
            prevLayer.appendChild(prevImg);
          }
          prevImg.src = sceneData._prev_slide_image;
        } else {
          prevLayer.innerHTML = "";
          prevLayer.style.display = "none";
        }
      }
      const spotEl = document.getElementById("deck-spotlight");
      if (spotEl) spotEl.style.display = "none";
      window.__seek(0);
      return;
    }

    const html = buildSceneHTML(sceneData);
    canvas.innerHTML = sceneData.template === "slide_deck" ? html : `<div class="scene-fit-inner">${html}</div>`;
    populateQuoteExcerpt(canvas, sceneData);
    applyEditorialHighlights(canvas);
    autoFitSceneCanvas(canvas, sceneData);
    window.__seek(0);
  };

  window.__svgDeck = {
    _getWin() {
      const frame = document.getElementById("deck-svg-frame");
      return frame ? frame.contentWindow : null;
    },

    async ensureReady(timeoutMs = 15000) {
      const start = Date.now();
      while (Date.now() - start < timeoutMs) {
        const w = this._getWin();
        try {
          if (w && w.aSlideShow && w.theMetaDoc && w.theMetaDoc.nNumberOfSlides > 0) {
            if (!w.__factoryClockPatched) {
              w.__vNow = typeof w.__vNow === "number" ? w.__vNow : 1000.0;
              const origSetTimeout = w.setTimeout.bind(w);
              w.setTimeout = function (fn, delay) {
                const s = typeof fn === "string" ? fn : String(fn);
                if (s.includes("aSlideShow.update") || s.includes("switchSlide")) return 0;
                return origSetTimeout(fn, delay);
              };
              w.getCurrentSystemTime = () => w.__vNow;
              if (w.FrameSynchronization && w.FrameSynchronization.prototype) {
                w.FrameSynchronization.prototype.synchronize = function () {};
              }
              w.aSlideShow.aTimer.reset();
              const rootSvg = w.document && w.document.documentElement;
              if (rootSvg) {
                rootSvg.style.width = "100%";
                rootSvg.style.height = "100%";
                rootSvg.style.display = "block";
              }
              w.__factoryClockPatched = true;
            }
            return {
              ok: true,
              slides: w.theMetaDoc.nNumberOfSlides,
              animated: Boolean(w.theMetaDoc.bIsAnimated),
            };
          }
        } catch (_) {
          // Wait until same-origin iframe finishes loading
        }
        await new Promise((r) => setTimeout(r, 25));
      }
      return { ok: false, slides: 0, animated: false };
    },

    prepareSlide({ slideIndex, prevSlideIndex = null, useNativeTransition = false }) {
      const w = this._getWin();
      if (!w || !w.aSlideShow || !w.theMetaDoc) {
        return { ok: false, nativeTransitionActive: false, effectCount: 0 };
      }
      const ss = w.aSlideShow;
      const total = w.theMetaDoc.nNumberOfSlides || 0;
      if (slideIndex < 0 || slideIndex >= total) {
        return { ok: false, nativeTransitionActive: false, effectCount: 0 };
      }

      if (useNativeTransition && prevSlideIndex !== null && prevSlideIndex !== undefined && prevSlideIndex >= 0 && prevSlideIndex < total && prevSlideIndex !== slideIndex) {
        ss.displaySlide(prevSlideIndex, true);
        ss.update();
        let guard = 0;
        while (ss.aNextEffectEventArray && ss.nCurrentEffect < ss.aNextEffectEventArray.size() && guard++ < 25) {
          ss.nextEffect();
          ss.update();
          if (ss.isAnyEffectPlaying()) {
            ss.skipAllPlayingEffects();
            ss.update();
          }
        }
        w.__vNow = (w.__vNow || 1000.0) + 60.0;
        ss.displaySlide(slideIndex, false);
        ss.update();
      } else {
        ss.displaySlide(slideIndex, true);
        ss.update();
      }

      const trPlaying = Boolean(ss.isTransitionPlaying());
      const active = Boolean(
        trPlaying ||
        ss.isAnyEffectPlaying() ||
        (ss.aActivityQueue && !ss.aActivityQueue.isEmpty()) ||
        (ss.aTimerEventQueue && !ss.aTimerEventQueue.isEmpty())
      );
      return {
        ok: true,
        nativeTransitionActive: trPlaying,
        active,
        effectCount: ss.aNextEffectEventArray ? ss.aNextEffectEventArray.size() : 0,
      };
    },

    stepTo({ deltaMs = 0, targetEffects = 0 }) {
      const w = this._getWin();
      if (!w || !w.aSlideShow) {
        return { active: false, curEffect: 0, trPlaying: false };
      }
      const ss = w.aSlideShow;
      w.__vNow = (w.__vNow || 1000.0) + Math.max(0, Number(deltaMs) || 0);

      // Fire due click effects once slide transition finishes
      if (!ss.isTransitionPlaying() && ss.aNextEffectEventArray) {
        const maxEff = Math.min(Number(targetEffects) || 0, ss.aNextEffectEventArray.size());
        let guard = 0;
        while (ss.nCurrentEffect < maxEff && guard++ < 12) {
          if (ss.isAnyEffectPlaying()) {
            ss.skipAllPlayingEffects();
            ss.update();
          }
          ss.nextEffect();
        }
      }

      ss.update();
      const trPlaying = Boolean(ss.isTransitionPlaying());
      const active = Boolean(
        trPlaying ||
        ss.isAnyEffectPlaying() ||
        (ss.aActivityQueue && !ss.aActivityQueue.isEmpty()) ||
        (ss.aTimerEventQueue && !ss.aTimerEventQueue.isEmpty())
      );
      return { active, curEffect: ss.nCurrentEffect || 0, trPlaying };
    },

    jumpToEffects(targetEffects = 0) {
      const w = this._getWin();
      if (!w || !w.aSlideShow) return;
      const ss = w.aSlideShow;
      if (ss.isTransitionPlaying()) {
        ss.skipTransition();
        ss.update();
      }
      // Fast-forward automatic entrance animations on slide start
      for (let i = 0; i < 60; i++) {
        const busy = ss.isAnyEffectPlaying() || (ss.aActivityQueue && !ss.aActivityQueue.isEmpty()) || (ss.aTimerEventQueue && !ss.aTimerEventQueue.isEmpty());
        if (!busy) break;
        w.__vNow = (w.__vNow || 1000.0) + 50.0;
        ss.update();
      }
      const totalEff = ss.aNextEffectEventArray ? ss.aNextEffectEventArray.size() : 0;
      const goal = Math.min(Math.max(0, Number(targetEffects) || 0), totalEff);
      let guard = 0;
      while (ss.nCurrentEffect < goal && guard++ < 25) {
        ss.nextEffect();
        ss.update();
        if (ss.isAnyEffectPlaying()) {
          ss.skipAllPlayingEffects();
          ss.update();
        }
        w.__vNow = (w.__vNow || 1000.0) + 50.0;
        ss.update();
      }
    },
  };

  window.__setVideoFrame = async function (frameSrc) {
    const img = document.getElementById("deck-video-frame");
    if (!img || !frameSrc) return;
    if (img.getAttribute("data-frame-src") === frameSrc) return;
    img.setAttribute("data-frame-src", frameSrc);
    img.src = frameSrc;
    try {
      await img.decode();
    } catch (_) {
      // Fallback: let browser finish synchronous paint
    }
  };

  window.__seek = function (localMs) {
    const sc = state.scene;
    const tl = state.timeline;
    if (!sc || !tl) return;

    const dur = Math.max(1, tl.duration_ms || 1);
    const canvas = document.getElementById("scene-canvas");

    if (sc.template === "slide_deck") {
      // Zero-black native PPT dual-layer slide transition
      canvas.style.opacity = "1";
      const prevLayer = document.getElementById("deck-prev-layer");
      const currLayer = document.getElementById("deck-curr-layer");
      const trStyle = sc._transition || "fade";
      const allowCssTr = sc._prev_slide_image && sc._use_css_transition !== false;
      const trMs = prevLayer && allowCssTr && trStyle !== "none" ? Math.max(0, Number(sc._transition_ms ?? 420)) : 0;

      if (currLayer) {
        if (prevLayer && trMs > 0 && localMs < trMs) {
          const p = easeInOutCubic(localMs / trMs);
          prevLayer.style.display = "block";
          prevLayer.style.opacity = "1";
          prevLayer.style.transform = "none";
          prevLayer.style.filter = "none";
          currLayer.style.opacity = "1";
          currLayer.style.transform = "none";
          currLayer.style.clipPath = "none";
          currLayer.style.boxShadow = "none";

          if (trStyle === "push") {
            prevLayer.style.transform = `translateX(${(-p * 100).toFixed(3)}%)`;
            currLayer.style.transform = `translateX(${((1 - p) * 100).toFixed(3)}%)`;
          } else if (trStyle === "cover") {
            prevLayer.style.transform = `scale(${(1 - p * 0.025).toFixed(4)})`;
            prevLayer.style.filter = `brightness(${(1 - p * 0.14).toFixed(3)})`;
            currLayer.style.transform = `translateX(${((1 - p) * 100).toFixed(3)}%)`;
            currLayer.style.boxShadow = "-24px 0 48px rgba(0, 0, 0, 0.28)";
          } else if (trStyle === "wipe") {
            currLayer.style.clipPath = `inset(0 ${((1 - p) * 100).toFixed(3)}% 0 0)`;
          } else if (trStyle === "zoom") {
            prevLayer.style.transform = `scale(${(1 + p * 0.045).toFixed(4)})`;
            currLayer.style.opacity = String(clamp(p, 0, 1));
            currLayer.style.transform = `scale(${(0.95 + p * 0.05).toFixed(4)})`;
          } else {
            // Default "fade" (pure crossfade over outgoing slide: zero black dip)
            currLayer.style.opacity = String(clamp(p, 0, 1));
          }
        } else {
          if (prevLayer) {
            prevLayer.style.display = "none";
            prevLayer.style.transform = "none";
            prevLayer.style.filter = "none";
          }
          currLayer.style.opacity = "1";
          currLayer.style.transform = "none";
          currLayer.style.clipPath = "none";
          currLayer.style.boxShadow = "none";
        }
      }

      // Sync optional live HTML5 video element in Web Workbench preview
      const liveVid = document.getElementById("deck-live-video");
      if (liveVid && liveVid.readyState >= 1 && isFinite(liveVid.duration) && liveVid.duration > 0) {
        const targetSec = Math.min(liveVid.duration - 0.02, Math.max(0, localMs / 1000));
        if (Math.abs(liveVid.currentTime - targetSec) > 0.08) {
          try { liveVid.currentTime = targetSec; } catch (_) {}
        }
      }
    } else {
      // Non-PPT dynamic templates: crisp entrance, zero fade-to-black exit dip
      const enterP = easeOutCubic(localMs / 220);
      canvas.style.opacity = String(clamp(enterP, 0, 1));
    }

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

    // Update animated list items (and Vox-style quote_excerpt highlight ink sweeps)
    const items = canvas.querySelectorAll(".anim-item");
    items.forEach((el) => {
      const idx = parseInt(el.getAttribute("data-idx") || "0", 10);
      if (el.classList.contains("excerpt-hl")) {
        // Excerpt text stays 100% readable from frame 0; only the ink highlight sweeps left-to-right.
        el.style.opacity = "1";
        el.style.transform = "none";
        if (idx > maxRevealedIdx) {
          el.style.setProperty("--hl-progress", "0");
          el.style.backgroundSize = "0% 100%";
          el.classList.remove("is-active", "is-hl-done");
        } else {
          const matchingBeat = beats.find((b, bi) => (b.reveal_index ?? bi) >= idx);
          const rawP = matchingBeat
            ? (localMs - matchingBeat.local_start_ms) / Math.max(1, matchingBeat.anim_end_ms - matchingBeat.local_start_ms)
            : 1;
          const p = easeOutCubic(rawP);
          const pct = clamp(p, 0, 1) * 100;
          el.style.setProperty("--hl-progress", clamp(p, 0, 1).toFixed(4));
          el.style.backgroundSize = `${pct.toFixed(2)}% 100%`;
          el.classList.toggle("is-hl-done", p >= 0.999);
          el.classList.toggle("is-active", idx === maxRevealedIdx && p > 0);
        }
        return;
      }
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

    // Subtle deterministic macro camera drift for quote_excerpt clipping card
    if (sc.template === "quote_excerpt") {
      const excerptCard = canvas.querySelector(".excerpt-card");
      if (excerptCard) {
        const drift = clamp(localMs / dur, 0, 1);
        const macroScale = 1.0 + 0.028 * easeInOutCubic(drift);
        const tilt = state.cfg.theme === "editorial-paper" ? -0.45 * (1 - drift * 0.4) : 0;
        excerptCard.style.transform = tilt
          ? `rotate(${tilt.toFixed(3)}deg) scale(${macroScale.toFixed(5)})`
          : `scale(${macroScale.toFixed(5)})`;
      }
    }

    // Within-slide PPT click-step crossfade (zero black flash)
    const stepImgs = canvas.querySelectorAll(".deck-step-img");
    if (sc.template === "slide_deck" && stepImgs.length > 1) {
      const scBeats = sc.beats || [];
      let activeIdx = 0;
      for (let i = 0; i < beats.length; i++) {
        if (localMs >= beats[i].local_start_ms) activeIdx = i;
      }
      const stepSrcFor = (idx) => (scBeats[idx] && scBeats[idx].slide_image) || sc.slide_image || "";
      const currSrc = stepSrcFor(activeIdx);
      const prevSrc = activeIdx > 0 ? stepSrcFor(activeIdx - 1) : "";
      const activeBeatTl = beats[activeIdx];
      const stepFadeMs = 260;
      const inStepFade =
        prevSrc &&
        prevSrc !== currSrc &&
        activeBeatTl &&
        localMs >= activeBeatTl.local_start_ms &&
        localMs < activeBeatTl.local_start_ms + stepFadeMs;
      const stepP = inStepFade ? easeOutCubic((localMs - activeBeatTl.local_start_ms) / stepFadeMs) : 1;

      stepImgs.forEach((imgEl) => {
        const src = imgEl.getAttribute("data-step-src") || "";
        if (src === currSrc) {
          imgEl.style.opacity = String(clamp(stepP, 0, 1));
          imgEl.style.zIndex = "2";
        } else if (inStepFade && src === prevSrc) {
          imgEl.style.opacity = "1";
          imgEl.style.zIndex = "1";
        } else {
          imgEl.style.opacity = "0";
          imgEl.style.zIndex = "0";
        }
      });
    }

    // Update slide_deck spotlight if present
    const spotEl = document.getElementById("deck-spotlight");
    if (spotEl) {
      const sp = activeBeat?.spotlight;
      if (sp) {
        const p = easeOutCubic((localMs - activeBeat.local_start_ms) / Math.max(1, activeBeat.anim_end_ms - activeBeat.local_start_ms));
        const image =
          canvas.querySelector("#deck-curr-layer .deck-step-img[style*='z-index: 2']") ||
          canvas.querySelector("#deck-curr-layer img") ||
          canvas.querySelector("#deck-curr-layer video") ||
          canvas.querySelector(".deck-img-box img");
        const box = image ? image.parentElement : null;
        if (image && box) {
          const natW = image.naturalWidth || image.videoWidth || box.clientWidth;
          const natH = image.naturalHeight || image.videoHeight || box.clientHeight;
          const scale = Math.min(box.clientWidth / natW, box.clientHeight / natH);
          const width = natW * scale;
          const height = natH * scale;
          const previous = beats.slice(0, beats.indexOf(activeBeat)).reverse().find(b => b.spotlight)?.spotlight;
          const rect = previous ? Object.fromEntries(['x', 'y', 'w', 'h'].map(key => [key, previous[key] + (sp[key] - previous[key]) * p])) : sp;
          spotEl.style.display = "block";
          spotEl.style.left = `${(box.clientWidth - width) / 2 + rect.x * width / 100}px`;
          spotEl.style.top = `${(box.clientHeight - height) / 2 + rect.y * height / 100}px`;
          spotEl.style.width = `${rect.w * width / 100}px`;
          spotEl.style.height = `${rect.h * height / 100}px`;
          spotEl.style.opacity = String(previous ? 1 : clamp(p, 0, 1));
        }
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
      const roundedSize = Math.round(size * 10) / 10;
      if (state.minCaptionPx === null || roundedSize < state.minCaptionPx) {
        state.minCaptionPx = roundedSize;
      }
    } else {
      pill.style.display = "none";
      pill.textContent = "";
    }
    if (sc.template === "slide_deck" && sc.framing === "full") {
      checkFullDeckOcclusion(canvas, document.getElementById("subtitle-band"), sc, tl);
    }
  };
})();
