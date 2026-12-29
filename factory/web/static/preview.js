/**
 * Drives the real /stage/index.html iframe deterministically for instant WYSIWYG
 * preview, interactive PPT spotlight drawing, and real-audio synced playback.
 */
export class StagePreviewController {
  constructor({ outerEl, boxEl, iframeEl, overlayEl, draftBoxEl, dimBadgeEl, onSpotlightChange }) {
    this.outerEl = outerEl;
    this.boxEl = boxEl;
    this.iframeEl = iframeEl;
    this.overlayEl = overlayEl;
    this.draftBoxEl = draftBoxEl;
    this.dimBadgeEl = dimBadgeEl;
    this.onSpotlightChange = onSpotlightChange;

    this.ready = Boolean(
      this.iframeEl.contentDocument?.readyState === "complete" &&
      typeof this.iframeEl.contentWindow?.__setupStage === "function"
    );
    this.spotlightMode = false;
    this.dragStart = null;
    this.lastRenderArgs = null;
    this._audio = null;
    this._rafId = null;

    this.iframeEl.addEventListener("load", () => {
      this.ready = true;
      if (this.lastRenderArgs) {
        this.render(this.lastRenderArgs);
      }
    });

    if (typeof ResizeObserver !== "undefined") {
      this._ro = new ResizeObserver(() => {
        if (this.lastRenderArgs) {
          this._fitViewport(this.lastRenderArgs.meta?.aspect_ratio || "16:9");
        }
      });
      this._ro.observe(this.outerEl);
    }

    this._bindSpotlightDraw();
  }

  setSpotlightMode(enabled) {
    this.spotlightMode = Boolean(enabled);
    this.overlayEl.hidden = !this.spotlightMode;
    this.draftBoxEl.hidden = true;
    this.dragStart = null;
  }

  _fitViewport(aspectRatio) {
    const stageW = aspectRatio === "16:9" ? 1920 : 1080;
    const stageH = aspectRatio === "16:9" ? 1080 : aspectRatio === "3:4" ? 1440 : 1920;
    const availW = Math.max(240, this.outerEl.clientWidth - 32);
    const availH = Math.max(200, this.outerEl.clientHeight - 32);
    const scale = Math.min(availW / stageW, availH / stageH);
    const displayW = Math.max(160, Math.round(stageW * scale));
    const displayH = Math.max(90, Math.round(stageH * scale));

    this.boxEl.style.width = `${displayW}px`;
    this.boxEl.style.height = `${displayH}px`;
    this.iframeEl.style.width = `${stageW}px`;
    this.iframeEl.style.height = `${stageH}px`;
    this.iframeEl.style.transform = `scale(${scale})`;
    this.dimBadgeEl.textContent = `${stageW}×${stageH}`;
    this._stageDims = { stageW, stageH, scale, displayW, displayH };
  }

  _resolveAssetUrl(slug, path, assetVersion = 0) {
    if (!path) return "";
    if (/^(https?:|data:|\/)/.test(path)) return path;
    const clean = String(path).replace(/^\/+/, "");
    const base = `/api/projects/${encodeURIComponent(slug)}/files/${clean.split("/").map(encodeURIComponent).join("/")}`;
    return assetVersion ? `${base}?v=${assetVersion}` : base;
  }

  _preparePreviewScene(slug, scene, assetVersion = 0, prevScene = null, meta = null) {
    const previewScene = structuredClone(scene);
    if (previewScene.slide_image) {
      previewScene.slide_image = this._resolveAssetUrl(slug, previewScene.slide_image, assetVersion);
    }
    if (previewScene.media_path) {
      previewScene.media_path = this._resolveAssetUrl(slug, previewScene.media_path, assetVersion);
    }
    if (previewScene.slide_video) {
      previewScene._live_video_url = this._resolveAssetUrl(slug, previewScene.slide_video, assetVersion);
    }
    if (previewScene.svg_deck && previewScene.svg_slide_index !== null && previewScene.svg_slide_index !== undefined) {
      previewScene._svg_deck_url = this._resolveAssetUrl(slug, previewScene.svg_deck, assetVersion);
    }
    for (const b of previewScene.beats || []) {
      if (b.slide_image) {
        b.slide_image = this._resolveAssetUrl(slug, b.slide_image, assetVersion);
      }
    }
    if (previewScene.template === "slide_deck" && prevScene && prevScene.template === "slide_deck") {
      const prevBeatImgs = (prevScene.beats || []).map((b) => b.slide_image).filter(Boolean);
      const prevRaw = prevBeatImgs.length ? prevBeatImgs[prevBeatImgs.length - 1] : prevScene.slide_image;
      if (prevRaw) {
        const trStyle = previewScene.transition && previewScene.transition !== "auto"
          ? previewScene.transition
          : (meta?.transition || "fade");
        const trMs = previewScene.transition_ms ?? meta?.transition_ms ?? 420;
        previewScene._prev_slide_image = this._resolveAssetUrl(slug, prevRaw, assetVersion);
        previewScene._transition = trStyle;
        previewScene._transition_ms = trStyle === "none" ? 0 : Math.max(0, Number(trMs));
      }
    }
    return previewScene;
  }

  render({ slug, meta, scene, prevScene = null, sceneIndex, totalScenes, beatIndex, lineIndex, burnSubtitles, assetVersion = 0 }) {
    this.lastRenderArgs = { slug, meta, scene, prevScene, sceneIndex, totalScenes, beatIndex, lineIndex, burnSubtitles, assetVersion };
    const aspectRatio = meta?.aspect_ratio || "16:9";
    this._fitViewport(aspectRatio);

    if (!scene) return;
    const win = this.iframeEl.contentWindow;
    if (!win || typeof win.__setupStage !== "function") return;
    this.ready = true;

    const stageW = aspectRatio === "9:16" ? 1080 : 1920;
    const stageH = aspectRatio === "9:16" ? 1920 : 1080;
    const previewScene = this._preparePreviewScene(slug, scene, assetVersion, prevScene, meta);

    const beats = previewScene.beats || [];
    const tlBeats = [];
    const tlSubs = [];
    const trLead = Math.max(300, Number(previewScene._transition_ms || 0) + 120);
    let cursor = trLead;
    let targetSeekMs = trLead + 300;
    let cueIndex = 1;

    beats.forEach((b, bi) => {
      const bStart = cursor;
      const lines = b.lines || [];
      lines.forEach((ln, li) => {
        const lStart = cursor;
        const lEnd = lStart + 1800;
        tlSubs.push({
          index: cueIndex++,
          text: ln.text || "",
          local_start_ms: lStart,
          local_end_ms: lEnd,
          global_start_ms: lStart,
          global_end_ms: lEnd,
        });
        if (bi === beatIndex && li === lineIndex) {
          targetSeekMs = lStart + 900;
        }
        cursor = lEnd + 180;
      });
      const bEnd = Math.max(bStart + 600, cursor - 180);
      tlBeats.push({
        beat_id: b.id || `b${bi + 1}`,
        beat_index: bi,
        reveal_index: b.reveal_index ?? null,
        spotlight: b.spotlight || null,
        highlight_lines: b.highlight_lines || [],
        local_start_ms: bStart,
        local_end_ms: bEnd,
        anim_end_ms: Math.min(bEnd, bStart + 450),
      });
      if (bi === beatIndex && lines.length === 0) {
        targetSeekMs = bStart + 480;
      }
    });

    const timeline = {
      duration_ms: Math.max(2400, cursor + 500),
      beats: tlBeats,
      subtitles: tlSubs,
    };

    win.__setupStage({
      width: stageW,
      height: stageH,
      aspect_ratio: aspectRatio,
      theme: meta?.theme || "tech-dark",
      burn_subtitles: Boolean(burnSubtitles),
      total_scenes: Math.max(1, totalScenes || 1),
    });
    win.__loadScene(previewScene, timeline, sceneIndex || 0);

    const seekNow = () => {
      try {
        win.__seek(targetSeekMs);
      } catch (_err) {
        // Ignore oversized preview subtitle while user is actively typing
      }
    };

    if (previewScene._svg_deck_url && win.__svgDeck) {
      const targetEff = Number(beats[beatIndex]?.svg_effect_index ?? 0);
      win.__svgDeck.ensureReady(8000).then((r) => {
        if (!r?.ok) return;
        win.__svgDeck.prepareSlide({
          slideIndex: Number(previewScene.svg_slide_index),
          useNativeTransition: false,
        });
        win.__svgDeck.jumpToEffects(targetEff);
        seekNow();
      });
    } else {
      const imgs = Array.from(win.document.images || []);
      if (imgs.length > 0) {
        Promise.all(imgs.map((img) => img.decode().catch(() => {}))).then(seekNow);
      }
      seekNow();
    }
  }

  /**
   * Plays a real synthesized scene WAV while driving window.__seek(currentMs) in lockstep.
   */
  async playSyncedAudio({ audioUrl, realTimeline, onProgress, onEnded }) {
    this.stopAudio();
    const args = this.lastRenderArgs;
    const win = this.iframeEl.contentWindow;
    if (!args || !win || typeof win.__loadScene !== "function") return;

    const aspectRatio = args.meta?.aspect_ratio || "16:9";
    const stageW = aspectRatio === "9:16" ? 1080 : 1920;
    const stageH = aspectRatio === "9:16" ? 1920 : 1080;
    const previewScene = this._preparePreviewScene(args.slug, args.scene, args.assetVersion || 0, args.prevScene || null, args.meta || null);

    win.__setupStage({
      width: stageW,
      height: stageH,
      aspect_ratio: aspectRatio,
      theme: args.meta?.theme || "tech-dark",
      burn_subtitles: Boolean(args.burnSubtitles),
      total_scenes: Math.max(1, args.totalScenes || 1),
    });
    win.__loadScene(previewScene, realTimeline, args.sceneIndex || 0);

    let svgLive = false;
    const beatEffSchedule = [];
    if (previewScene._svg_deck_url && win.__svgDeck) {
      const r = await win.__svgDeck.ensureReady(8000);
      if (r?.ok) {
        const prevSvgIdx =
          args.prevScene && args.prevScene.svg_deck === args.scene.svg_deck && args.prevScene.svg_slide_index != null
            ? Number(args.prevScene.svg_slide_index)
            : null;
        const prep = win.__svgDeck.prepareSlide({
          slideIndex: Number(previewScene.svg_slide_index),
          prevSlideIndex: prevSvgIdx,
          useNativeTransition: prevSvgIdx !== null && previewScene._transition !== "none",
        });
        if (prep?.ok) {
          svgLive = true;
          if (prep.nativeTransitionActive) {
            previewScene._use_css_transition = false;
            win.__loadScene(previewScene, realTimeline, args.sceneIndex || 0);
          }
          const scBeats = previewScene.beats || [];
          (realTimeline.beats || []).forEach((btl, bi) => {
            const effIdx = scBeats[bi]?.svg_effect_index;
            if (effIdx != null && Number(effIdx) > 0) {
              beatEffSchedule.push([Number(btl.local_start_ms), Number(effIdx)]);
            }
          });
        }
      }
    }

    const durationMs = Math.max(1, realTimeline.duration_ms || 1);
    const audio = new Audio(audioUrl);
    this._audio = audio;
    let lastAudioMs = 0;

    const tick = () => {
      if (this._audio !== audio) return;
      const ms = Math.min(durationMs, audio.currentTime * 1000);
      if (svgLive && win.__svgDeck) {
        const deltaMs = Math.max(0, ms - lastAudioMs);
        lastAudioMs = ms;
        let targetEff = 0;
        for (const [startMs, effIdx] of beatEffSchedule) {
          if (ms >= startMs) targetEff = Math.max(targetEff, effIdx);
        }
        win.__svgDeck.stepTo({ deltaMs, targetEffects: targetEff });
      }
      try {
        win.__seek(ms);
      } catch (_err) {
        // Skip frame if subtitle temporarily overflows
      }
      onProgress?.(ms, durationMs);
      if (!audio.paused && !audio.ended) {
        this._rafId = requestAnimationFrame(tick);
      }
    };

    audio.addEventListener("play", () => {
      this._rafId = requestAnimationFrame(tick);
    });
    audio.addEventListener("ended", () => {
      onProgress?.(durationMs, durationMs);
      this.stopAudio(false);
      onEnded?.();
    });
    audio.addEventListener("error", () => {
      this.stopAudio(false);
      onEnded?.();
    });

    audio.play().catch(() => {
      this.stopAudio(false);
      onEnded?.();
    });
  }

  async playTransitionPreview() {
    const args = this.lastRenderArgs;
    const win = this.iframeEl.contentWindow;
    if (!args || !args.prevScene || !win || typeof win.__seek !== "function") return;
    if (this._trRafId) {
      cancelAnimationFrame(this._trRafId);
      this._trRafId = null;
    }
    const sc = args.scene;
    const trStyle = sc.transition && sc.transition !== "auto" ? sc.transition : (args.meta?.transition || "fade");
    const trMs = trStyle === "none" ? 0 : Math.max(0, Number(sc.transition_ms ?? args.meta?.transition_ms ?? 420));

    // If native SVG+SMIL transition exists, play it directly via virtual clock
    if (sc.svg_deck && sc.svg_slide_index != null && args.prevScene.svg_deck === sc.svg_deck && win.__svgDeck) {
      const r = await win.__svgDeck.ensureReady(6000);
      if (r?.ok) {
        const prep = win.__svgDeck.prepareSlide({
          slideIndex: Number(sc.svg_slide_index),
          prevSlideIndex: Number(args.prevScene.svg_slide_index),
          useNativeTransition: trStyle !== "none",
        });
        if (prep?.ok && prep.nativeTransitionActive) {
          let prevNow = performance.now();
          const stepNative = (now) => {
            const delta = Math.min(60, Math.max(0, now - prevNow));
            prevNow = now;
            const st = win.__svgDeck.stepTo({ deltaMs: delta, targetEffects: 0 });
            if (st.trPlaying) {
              this._trRafId = requestAnimationFrame(stepNative);
            } else {
              this._trRafId = null;
              this.render(args);
            }
          };
          this._trRafId = requestAnimationFrame(stepNative);
          return;
        }
      }
    }

    const totalAnim = Math.max(300, trMs + 160);
    const start = performance.now();
    const step = (now) => {
      const elapsed = now - start;
      try {
        win.__seek(Math.min(elapsed, totalAnim));
      } catch (_) {}
      if (elapsed < totalAnim) {
        this._trRafId = requestAnimationFrame(step);
      } else {
        this._trRafId = null;
        this.render(args);
      }
    };
    this._trRafId = requestAnimationFrame(step);
  }

  stopAudio(restoreStatic = true) {
    if (this._rafId !== null) {
      cancelAnimationFrame(this._rafId);
      this._rafId = null;
    }
    if (this._audio) {
      this._audio.pause();
      this._audio.src = "";
      this._audio = null;
    }
    if (restoreStatic && this.lastRenderArgs) {
      this.render(this.lastRenderArgs);
    }
  }

  isPlaying() {
    return Boolean(this._audio && !this._audio.paused);
  }

  _bindSpotlightDraw() {
    const getLocalPoint = (e) => {
      const rect = this.overlayEl.getBoundingClientRect();
      return {
        x: Math.max(0, Math.min(rect.width, e.clientX - rect.left)),
        y: Math.max(0, Math.min(rect.height, e.clientY - rect.top)),
      };
    };

    this.overlayEl.addEventListener("pointerdown", (e) => {
      if (!this.spotlightMode) return;
      e.preventDefault();
      this.overlayEl.setPointerCapture(e.pointerId);
      this.dragStart = getLocalPoint(e);
      this.draftBoxEl.hidden = false;
      this._updateDraftBox(this.dragStart, this.dragStart);
    });

    this.overlayEl.addEventListener("pointermove", (e) => {
      if (!this.dragStart) return;
      this._updateDraftBox(this.dragStart, getLocalPoint(e));
    });

    this.overlayEl.addEventListener("pointerup", (e) => {
      if (!this.dragStart) return;
      const end = getLocalPoint(e);
      const start = this.dragStart;
      this.dragStart = null;
      this.draftBoxEl.hidden = true;

      const x1 = Math.min(start.x, end.x);
      const y1 = Math.min(start.y, end.y);
      const w = Math.abs(end.x - start.x);
      const h = Math.abs(end.y - start.y);
      if (w < 8 || h < 8) return;

      const pctRect = this._overlayPxToSlidePercent(x1, y1, w, h);
      if (pctRect && typeof this.onSpotlightChange === "function") {
        this.onSpotlightChange(pctRect);
      }
    });
  }

  _updateDraftBox(a, b) {
    const left = Math.min(a.x, b.x);
    const top = Math.min(a.y, b.y);
    const width = Math.abs(b.x - a.x);
    const height = Math.abs(b.y - a.y);
    this.draftBoxEl.style.left = `${left}px`;
    this.draftBoxEl.style.top = `${top}px`;
    this.draftBoxEl.style.width = `${width}px`;
    this.draftBoxEl.style.height = `${height}px`;
  }

  _overlayPxToSlidePercent(leftPx, topPx, widthPx, heightPx) {
    const win = this.iframeEl.contentWindow;
    const dims = this._stageDims;
    if (!win || !dims) return null;
    const img = win.document.querySelector(".deck-img-box img");
    if (!img) return null;

    const box = img.getBoundingClientRect();
    const natW = img.naturalWidth || box.width;
    const natH = img.naturalHeight || box.height;
    const fitScale = Math.min(box.width / natW, box.height / natH);
    const renderedW = natW * fitScale;
    const renderedH = natH * fitScale;
    const imgX = box.left + (box.width - renderedW) / 2;
    const imgY = box.top + (box.height - renderedH) / 2;

    const sx = leftPx / dims.scale;
    const sy = topPx / dims.scale;
    const sw = widthPx / dims.scale;
    const sh = heightPx / dims.scale;

    const rx = Math.max(0, Math.min(100, ((sx - imgX) / renderedW) * 100));
    const ry = Math.max(0, Math.min(100, ((sy - imgY) / renderedH) * 100));
    const rx2 = Math.max(rx + 1, Math.min(100, ((sx + sw - imgX) / renderedW) * 100));
    const ry2 = Math.max(ry + 1, Math.min(100, ((sy + sh - imgY) / renderedH) * 100));

    return {
      x: Number(rx.toFixed(1)),
      y: Number(ry.toFixed(1)),
      w: Number(Math.max(1, rx2 - rx).toFixed(1)),
      h: Number(Math.max(1, ry2 - ry).toFixed(1)),
    };
  }
}
