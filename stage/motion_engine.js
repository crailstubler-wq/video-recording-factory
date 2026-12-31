/* ============================================================================
 * Editorial Motion Engine (60fps Analytical Spring-Physics Vector Infographics)
 * Pure offline Canvas 2D renderer for minimal-metaphor explainers:
 *   - motion_metaphor : wall_bypass | bridge_flow | ladder_steps
 *   - motion_ui_card  : tamper_diff | announcement | social_quote
 *   - motion_matrix   : pictogram burst + sub-pixel exponential arc + caution bar
 *   - motion_trend    : combo (bars + YoY line + dominoes) | line | big_number
 * Adapts cleanly to 3:4 (1080x1440), 9:16 (1080x1920), and 16:9 (1920x1080).
 * ========================================================================== */
(function (global) {
  "use strict";

  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const lerp = (a, b, t) => a + (b - a) * t;
  const norm = (t, t0, t1) => clamp((t - t0) / Math.max(1, t1 - t0), 0, 1);

  /**
   * Closed-form analytical damped harmonic oscillator (Remotion-style spring).
   * Deterministic for any elapsedMs >= 0, O(1) per call, silky at 60fps.
   */
  function spring(elapsedMs, opts) {
    if (elapsedMs <= 0) return 0;
    const cfg = opts || {};
    const k = cfg.stiffness ?? 220;
    const c = cfg.damping ?? 21;
    const m = cfg.mass ?? 1;
    const t = elapsedMs / 1000;
    const w0 = Math.sqrt(k / m);
    const zeta = c / (2 * Math.sqrt(k * m));
    let val;
    if (zeta < 1) {
      const wd = w0 * Math.sqrt(1 - zeta * zeta);
      const env = Math.exp(-zeta * w0 * t);
      val = 1 - env * (Math.cos(wd * t) + (zeta * w0 / wd) * Math.sin(wd * t));
    } else if (Math.abs(zeta - 1) < 1e-4) {
      const env = Math.exp(-w0 * t);
      val = 1 - env * (1 + w0 * t);
    } else {
      const s = Math.sqrt(zeta * zeta - 1);
      const r1 = -w0 * (zeta - s);
      const r2 = -w0 * (zeta + s);
      const a = r2 / (r2 - r1);
      const b = -r1 / (r2 - r1);
      val = 1 - (a * Math.exp(r1 * t) + b * Math.exp(r2 * t));
    }
    return Math.abs(1 - val) < 0.0005 && t > 0.35 ? 1 : val;
  }

  const SPRING_SNAPPY = { stiffness: 260, damping: 22, mass: 1 };
  const SPRING_LIQUID = { stiffness: 165, damping: 22, mass: 1 };
  const SPRING_BOUNCY = { stiffness: 320, damping: 17, mass: 1 };
  const SPRING_GENTLE = { stiffness: 140, damping: 24, mass: 1 };

  const easeInOutCubic = (x) => {
    const t = clamp(x, 0, 1);
    return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
  };
  const easeOutExpo = (x) => {
    const t = clamp(x, 0, 1);
    return t >= 1 ? 1 : 1 - Math.pow(2, -10 * t);
  };

  /** Impact micro-shake (px) after hitting an obstacle at hitMs. */
  function impactShake(localMs, hitMs, amp = 7, decayMs = 150) {
    const dt = localMs - hitMs;
    if (dt < 0 || dt > decayMs * 4.5) return 0;
    return Math.sin(dt * 0.068) * Math.exp(-dt / decayMs) * amp;
  }

  const PALETTE = {
    paper: "#EAE6DE",
    dark: "#181715",
    darkSurface: "#262421",
    ink: "#22201E",
    inkLight: "#F4F1EB",
    muted: "#7B746A",
    mutedDark: "#C2BBB0",
    terra: "#A84435",
    terraBright: "#E06350",
    terraTint: "#E5CEC6",
    terraTintDark: "rgba(224, 99, 80, 0.20)",
    slate: "#2E5D78",
    slateBright: "#6BB0D6",
    green: "#2E7D5B",
    greenBright: "#62D193",
    white: "#FBF9F5",
  };

  const FONT = '"PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", -apple-system, sans-serif';
  const FONT_NUM = '"SF Pro Display", "Helvetica Neue", "PingFang SC", sans-serif';

  function roundRect(ctx, x, y, w, h, r) {
    const rr = Math.min(Math.max(0, r), Math.abs(w) / 2, Math.abs(h) / 2);
    ctx.beginPath();
    ctx.moveTo(x + rr, y);
    ctx.arcTo(x + w, y, x + w, y + h, rr);
    ctx.arcTo(x + w, y + h, x, y + h, rr);
    ctx.arcTo(x, y + h, x, y, rr);
    ctx.arcTo(x, y, x + w, y, rr);
    ctx.closePath();
  }

  /**
   * Sub-pixel smooth continuous path stroke (zero Math.floor step jitter at 60fps).
   * evalPt(u) returns {x, y} for u in [0, 1].
   */
  function traceContinuousPath(ctx, evalPt, progress, maxSteps = 72) {
    const uEnd = clamp(progress, 0, 1);
    if (uEnd <= 0.0005) return null;
    const n = Math.max(2, Math.ceil(maxSteps * uEnd));
    ctx.beginPath();
    let last = evalPt(0);
    ctx.moveTo(last.x, last.y);
    for (let i = 1; i <= n; i++) {
      const u = i === n ? uEnd : (uEnd * i) / n;
      last = evalPt(u);
      ctx.lineTo(last.x, last.y);
    }
    return last;
  }

  function splitHeadline(title) {
    const raw = String(title || "").trim();
    if (!raw) return ["", ""];
    for (const sep of ["，", "：", ":", "—", "·"]) {
      const idx = raw.indexOf(sep);
      if (idx > 0 && idx < raw.length - 1) {
        return [raw.slice(0, idx + 1), raw.slice(idx + 1).trim()];
      }
    }
    if (raw.length >= 6) {
      const cut = Math.floor(raw.length * 0.52);
      return [raw.slice(0, cut), raw.slice(cut)];
    }
    return [raw, ""];
  }

  function parseNum(v, fallback = 0) {
    if (typeof v === "number" && Number.isFinite(v)) return v;
    const m = String(v || "").replace(/,/g, "").match(/-?\d+(?:\.\d+)?/);
    return m ? parseFloat(m[0]) : fallback;
  }

  function beatTime(beats, idx, fallbackMs) {
    if (Array.isArray(beats) && beats[idx] && Number.isFinite(beats[idx].local_start_ms)) {
      return Number(beats[idx].local_start_ms);
    }
    return fallbackMs;
  }

  function resolveIsDark(scene, theme) {
    const tone = String(scene?.motion_tone || "auto").toLowerCase();
    if (tone === "dark") return true;
    if (tone === "light") return false;
    if (theme === "tech-dark" || theme === "blueprint-tech") return true;
    const variant = String(scene?.motion_variant || "").toLowerCase();
    if (scene?.template === "motion_trend" && variant === "combo") return true;
    return false;
  }

  function drawEditorialBackdrop(ctx, W, H, dark, customColor) {
    const base = customColor || (dark ? PALETTE.dark : PALETTE.paper);
    ctx.save();
    ctx.fillStyle = base;
    ctx.fillRect(0, 0, W, H);

    // Subtle radial studio depth (delta kept <20 RGB vs corner so blank-frame metrics stay exact)
    if (!customColor) {
      const grad = ctx.createRadialGradient(
        W * 0.5,
        H * 0.44,
        Math.min(W, H) * 0.06,
        W * 0.5,
        H * 0.5,
        Math.max(W, H) * 0.72
      );
      if (dark) {
        grad.addColorStop(0, "rgba(255, 248, 236, 0.028)");
        grad.addColorStop(1, "rgba(0, 0, 0, 0)");
      } else {
        grad.addColorStop(0, "rgba(255, 253, 248, 0.028)");
        grad.addColorStop(1, "rgba(34, 32, 30, 0.014)");
      }
      ctx.fillStyle = grad;
      ctx.fillRect(0, 0, W, H);
    }

    // Refined magazine dot-grid texture (~4% alpha, offset from (0,0) corner)
    const step = W > H ? 44 : 40;
    const dotSize = 2.2;
    ctx.fillStyle = dark ? "rgba(255, 255, 255, 0.042)" : "rgba(34, 32, 30, 0.042)";
    ctx.beginPath();
    for (let y = Math.round(step * 0.5); y < H; y += step) {
      for (let x = Math.round(step * 0.5); x < W; x += step) {
        ctx.rect(x - dotSize * 0.5, y - dotSize * 0.5, dotSize, dotSize);
      }
    }
    ctx.fill();
    ctx.restore();
  }

  function drawHeadline(ctx, W, H, part1, part2, opts) {
    const { dark = false, localMs = 0, part2StartMs = 320, yRatio = 0.068 } = opts || {};
    const isWide = W > H;
    const size = Math.round(isWide ? clamp(H * 0.056, 54, 66) : clamp(W * 0.048, 46, 58));
    const x0 = Math.round(W * (isWide ? 0.06 : 0.078));
    const y0 = Math.round(H * yRatio);
    const maxLineW = W - x0 * 2;
    const p1 = spring(localMs, SPRING_SNAPPY);
    const p2 = spring(localMs - part2StartMs, SPRING_SNAPPY);
    const p1Str = String(part1 || "").trimEnd();
    const p2Str = String(part2 || "").trimStart();
    const hasEndPunct = /[，：:。！？!?—·/\s]$/.test(p1Str);
    const hasStartPunct = /^[，：:。！？!?—·/\s]/.test(p2Str);
    const needsSep = Boolean(p1Str && p2Str && !hasEndPunct && !hasStartPunct);
    const sepGap = needsSep ? Math.max(28, Math.round(size * 0.56)) : 0;

    ctx.save();
    ctx.font = `800 ${size}px ${FONT}`;
    ctx.textBaseline = "top";
    ctx.textAlign = "left";

    if (p1Str && p1 > 0.005) {
      ctx.globalAlpha = clamp(p1 * 1.25, 0, 1);
      ctx.fillStyle = dark ? PALETTE.inkLight : PALETTE.ink;
      ctx.fillText(p1Str, x0, y0 + (1 - p1) * 18, maxLineW);
    }
    if (p2Str && p2 > 0.005) {
      const w1 = p1Str ? Math.min(maxLineW, ctx.measureText(p1Str).width) : 0;
      const avail = maxLineW - w1 - sepGap;
      const w2 = ctx.measureText(p2Str).width;
      const p2Alpha = clamp(p2 * 1.25, 0, 1);
      const ySlide = y0 + (1 - p2) * 18;
      if (w2 > avail && w1 > 0) {
        ctx.globalAlpha = p2Alpha;
        ctx.fillStyle = dark ? PALETTE.terraBright : PALETTE.terra;
        ctx.fillText(p2Str, x0, y0 + size * 1.24 + (1 - p2) * 18, maxLineW);
      } else {
        if (needsSep) {
          ctx.save();
          ctx.globalAlpha = p2Alpha * 0.58;
          ctx.fillStyle = dark ? PALETTE.mutedDark : PALETTE.muted;
          ctx.beginPath();
          ctx.arc(x0 + w1 + sepGap * 0.5, ySlide + size * 0.50, Math.max(3.6, size * 0.068), 0, Math.PI * 2);
          ctx.fill();
          ctx.restore();
        }
        ctx.globalAlpha = p2Alpha;
        ctx.fillStyle = dark ? PALETTE.terraBright : PALETTE.terra;
        ctx.fillText(p2Str, x0 + w1 + sepGap, ySlide, Math.max(80, avail + 2));
      }
    }
    ctx.restore();
    return { size, sepGap, needsSep };
  }

  function drawLockedWall(ctx, x, y, w, h, alpha, label, dark) {
    if (alpha <= 0.005) return;
    ctx.save();
    ctx.globalAlpha = clamp(alpha, 0, 1);
    roundRect(ctx, x, y, w, h, Math.min(20, w * 0.16));
    ctx.fillStyle = dark ? PALETTE.terraBright : PALETTE.terra;
    ctx.fill();

    // Keyhole cutout
    const kx = x + w / 2;
    const ky = y + h * 0.48;
    const kr = Math.max(10, Math.min(16, w * 0.12));
    ctx.fillStyle = dark ? PALETTE.dark : PALETTE.paper;
    ctx.beginPath();
    ctx.arc(kx, ky - kr * 0.9, kr, 0, Math.PI * 2);
    ctx.fill();
    ctx.beginPath();
    ctx.moveTo(kx - kr * 0.46, ky - kr * 0.4);
    ctx.lineTo(kx + kr * 0.46, ky - kr * 0.4);
    ctx.lineTo(kx + kr * 0.78, ky + kr * 1.85);
    ctx.lineTo(kx - kr * 0.78, ky + kr * 1.85);
    ctx.closePath();
    ctx.fill();

    if (label) {
      ctx.fillStyle = dark ? PALETTE.terraBright : PALETTE.terra;
      ctx.font = `700 ${Math.round(clamp(w * 0.23, 22, 28))}px ${FONT}`;
      ctx.textAlign = "center";
      ctx.textBaseline = "bottom";
      ctx.fillText(label, kx, y - 16);
    }
    ctx.restore();
  }

  function drawCursorArrow(ctx, x, y, angle, scale, color) {
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(angle);
    ctx.scale(scale, scale);
    ctx.beginPath();
    ctx.moveTo(22, 0);
    ctx.lineTo(-16, -13);
    ctx.lineTo(-8, 0);
    ctx.lineTo(-16, 13);
    ctx.closePath();
    ctx.fillStyle = color;
    ctx.fill();
    ctx.restore();
  }

  function drawMouseCursor(ctx, x, y, scale) {
    ctx.save();
    ctx.translate(x, y);
    ctx.scale(scale, scale);
    ctx.beginPath();
    ctx.moveTo(0, 0);
    ctx.lineTo(0, 44);
    ctx.lineTo(11, 34);
    ctx.lineTo(20, 50);
    ctx.lineTo(27, 46);
    ctx.lineTo(18, 30);
    ctx.lineTo(32, 30);
    ctx.closePath();
    ctx.fillStyle = PALETTE.ink;
    ctx.fill();
    ctx.strokeStyle = "#FFFFFF";
    ctx.lineWidth = 3.5;
    ctx.stroke();
    ctx.restore();
  }

  function drawBankGlyph(ctx, cx, cy, size, fillColor, bgColor, strokeOnly) {
    ctx.save();
    ctx.translate(cx, cy);
    const s = size * 0.5;
    ctx.strokeStyle = fillColor;
    ctx.fillStyle = fillColor;
    ctx.lineWidth = 2.4;
    roundRect(ctx, -s, -s, size, size, size * 0.24);
    if (strokeOnly) {
      ctx.stroke();
    } else {
      ctx.fill();
      ctx.fillStyle = bgColor;
      ctx.beginPath();
      ctx.moveTo(-s * 0.56, -s * 0.14);
      ctx.lineTo(0, -s * 0.56);
      ctx.lineTo(s * 0.56, -s * 0.14);
      ctx.closePath();
      ctx.fill();
      const pw = s * 0.16;
      ctx.fillRect(-s * 0.44, -s * 0.04, pw, s * 0.46);
      ctx.fillRect(-pw / 2, -s * 0.04, pw, s * 0.46);
      ctx.fillRect(s * 0.44 - pw, -s * 0.04, pw, s * 0.46);
      ctx.fillRect(-s * 0.54, s * 0.46, s * 1.08, s * 0.12);
    }
    ctx.restore();
  }

  function drawServerGlyph(ctx, cx, cy, size, color, bgColor) {
    ctx.save();
    ctx.translate(cx, cy);
    const s = size * 0.5;
    ctx.fillStyle = color;
    roundRect(ctx, -s, -s * 0.85, size, s * 0.46, 8); ctx.fill();
    roundRect(ctx, -s, -s * 0.23, size, s * 0.46, 8); ctx.fill();
    roundRect(ctx, -s, s * 0.39, size, s * 0.46, 8); ctx.fill();
    ctx.fillStyle = bgColor;
    ctx.beginPath();
    ctx.arc(-s * 0.62, -s * 0.62, Math.max(3, size * 0.065), 0, Math.PI * 2);
    ctx.arc(-s * 0.62, 0, Math.max(3, size * 0.065), 0, Math.PI * 2);
    ctx.arc(-s * 0.62, s * 0.62, Math.max(3, size * 0.065), 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
  }

  function deriveBridgeNodes(scene) {
    const items = Array.isArray(scene?.items) ? scene.items : [];
    if (items.length) return items.slice(0, 5);

    const out = [];
    const sceneBeats = Array.isArray(scene?.beats) ? scene.beats : [];
    for (let i = 0; i < sceneBeats.length && out.length < 4; i++) {
      const b = sceneBeats[i];
      let raw = "";
      if (Array.isArray(b?.lines) && b.lines.length) {
        raw = b.lines.map((ln) => String(ln?.text || "").trim()).filter(Boolean).join(" ");
      } else if (b?.text) {
        raw = String(b.text).trim();
      }
      const cleaned = raw.replace(/^[，。！？、；：:\s]+/, "").trim();
      if (!cleaned) continue;
      const clauses = cleaned.split(/[，。！？；;]/).map((s) => s.trim()).filter(Boolean);
      const first = clauses[0] || cleaned;
      const title = first.length > 14 ? first.slice(0, 12) : first;
      const second = clauses[1] || (first.length > 14 ? first.slice(12, 26) : "");
      out.push({ title, detail: second ? second.slice(0, 14) : "" });
    }
    if (out.length >= 2) return out;

    const fallbacks = [];
    const titleStr = String(scene?.title || "").trim();
    const conceptStr = String(scene?.motion_concept || "").trim();
    const subStr = String(scene?.subtitle || "").trim();
    if (titleStr) {
      const [t1, t2] = splitHeadline(titleStr);
      if (t1) fallbacks.push({ title: t1.replace(/[，：:。！？—·]$/, "").slice(0, 14), detail: "" });
      if (t2) fallbacks.push({ title: t2.slice(0, 14), detail: "" });
    }
    if (conceptStr) fallbacks.push({ title: conceptStr.slice(0, 14), detail: "" });
    if (subStr && fallbacks.length < 3) fallbacks.push({ title: subStr.slice(0, 14), detail: "" });
    if (fallbacks.length) return fallbacks.slice(0, 4);
    return [{ title: titleStr || "核心机制", detail: "" }];
  }

  // =========================================================================
  // 1. motion_metaphor: wall_bypass | bridge_flow | ladder_steps
  // =========================================================================
  function renderMetaphor(ctx, opts) {
    const { width: W, height: H, scene, beats, durationMs, localMs, dark } = opts;
    const spec = scene.motion_spec || {};
    const variant = String(scene.motion_variant || "wall_bypass").toLowerCase();
    const items = Array.isArray(scene.items) ? scene.items : [];
    const bg = dark ? PALETTE.dark : PALETTE.paper;
    drawEditorialBackdrop(ctx, W, H, dark);

    const [h1, h2] = splitHeadline(scene.title || "机制透视：突破防线");
    const b1 = beatTime(beats, 0, 200);
    const b2 = beatTime(beats, 1, Math.round(durationMs * 0.28));
    const b3 = beatTime(beats, 2, Math.round(durationMs * 0.56));
    const b4 = beatTime(beats, 3, Math.round(durationMs * 0.78));

    drawHeadline(ctx, W, H, h1, h2, { dark, localMs, part2StartMs: b1 + 260 });

    const topY = H * 0.20;
    const botY = H * 0.84;
    const midY = (topY + botY) * 0.5;
    const areaH = botY - topY;

    if (variant === "bridge_flow") {
      // Ultra-minimal borderless spring-physics node chain derived from real scene content
      const nodes = deriveBridgeNodes(scene);
      const count = nodes.length;
      const isWide = W > H;
      const padX = W * (isWide ? 0.11 : 0.14);
      const span = W - padX * 2;
      const pts = nodes.map((it, idx) => {
        if (isWide || count <= 3) {
          return {
            x: count === 1 ? W / 2 : padX + (span * idx) / (count - 1),
            y: midY + (idx % 2 === 1 && !isWide ? -34 : 18),
            it,
            t: beatTime(beats, idx, b1 + idx * Math.round((durationMs - b1) / Math.max(1, count))),
          };
        }
        // 3:4 / 9:16 4-5 nodes: clean gentle S-curve layout
        const row = Math.floor(idx / 2);
        const col = idx % 2;
        const x = col === 0 ? W * 0.30 : W * 0.70;
        const y = topY + areaH * (0.18 + row * 0.32);
        return {
          x: idx === count - 1 && count % 2 === 1 ? W * 0.50 : x,
          y,
          it,
          t: beatTime(beats, idx, b1 + idx * Math.round((durationMs - b1) / Math.max(1, count))),
        };
      });

      // Draw continuous sub-pixel conduits between revealed nodes
      for (let i = 0; i < pts.length - 1; i++) {
        const a = pts[i], b = pts[i + 1];
        const segP = spring(localMs - (b.t - 180), SPRING_LIQUID);
        if (segP <= 0.005) continue;
        const mx = (a.x + b.x) / 2;
        const my = (a.y + b.y) / 2 - (isWide ? 24 : 0);
        const evalPt = (u) => ({
          x: (1 - u) * (1 - u) * a.x + 2 * (1 - u) * u * mx + u * u * b.x,
          y: (1 - u) * (1 - u) * a.y + 2 * (1 - u) * u * my + u * u * b.y,
        });
        ctx.save();
        const tip = traceContinuousPath(ctx, evalPt, clamp(segP, 0, 1), 64);
        ctx.strokeStyle = i === pts.length - 2 ? (dark ? PALETTE.terraBright : PALETTE.terra) : (dark ? PALETTE.slateBright : PALETTE.slate);
        ctx.lineWidth = 8;
        ctx.lineCap = "round";
        ctx.stroke();

        // Continuous gliding data pulse once connected
        if (segP > 0.75 && tip) {
          const u = ((localMs - b.t) / 1400) % 1;
          const pu = u < 0 ? u + 1 : u;
          const pt = evalPt(pu);
          ctx.beginPath();
          ctx.arc(pt.x, pt.y, 12, 0, Math.PI * 2);
          ctx.fillStyle = dark ? "rgba(212,92,74,0.28)" : "rgba(168,68,53,0.22)";
          ctx.fill();
          ctx.beginPath();
          ctx.arc(pt.x, pt.y, 6, 0, Math.PI * 2);
          ctx.fillStyle = dark ? PALETTE.terraBright : PALETTE.terra;
          ctx.fill();
        }
        ctx.restore();
      }

      // Draw spring-popping minimalist node medallions
      let activeIdx = 0;
      pts.forEach((p, i) => { if (localMs >= p.t) activeIdx = i; });
      pts.forEach((p, i) => {
        const sp = spring(localMs - (p.t - 80), SPRING_BOUNCY);
        const ghost = 0.24;
        const scale = sp > 0.01 ? lerp(0.75, 1, sp) : 0.85;
        const alpha = sp > 0.01 ? clamp(sp * 1.2, 0, 1) : ghost;
        const isActive = i === activeIdx;
        const isLast = i === pts.length - 1 && localMs >= p.t;
        const accent = isLast ? (dark ? PALETTE.terraBright : PALETTE.terra) : (dark ? PALETTE.slateBright : PALETTE.slate);

        ctx.save();
        ctx.translate(p.x, p.y);
        ctx.scale(scale, scale);
        ctx.globalAlpha = alpha;

        if (isActive) {
          const pulse = 0.5 + 0.5 * Math.sin(localMs / 240);
          ctx.beginPath();
          ctx.arc(0, 0, 56 + pulse * 14, 0, Math.PI * 2);
          ctx.fillStyle = isLast ? "rgba(168,68,53,0.16)" : "rgba(46,93,120,0.14)";
          ctx.fill();
        }

        ctx.beginPath();
        ctx.arc(0, 0, 48, 0, Math.PI * 2);
        ctx.fillStyle = isActive ? accent : (dark ? PALETTE.darkSurface : PALETTE.white);
        ctx.fill();
        ctx.strokeStyle = accent;
        ctx.lineWidth = 4;
        ctx.stroke();

        ctx.fillStyle = isActive ? "#FFFFFF" : accent;
        ctx.font = `800 28px ${FONT_NUM}`;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(String(i + 1).padStart(2, "0"), 0, 1);

        ctx.fillStyle = dark ? PALETTE.inkLight : PALETTE.ink;
        ctx.font = `800 ${isWide ? 28 : 26}px ${FONT}`;
        ctx.fillText(String(p.it.title || "").slice(0, 12), 0, 78);

        if (p.it.detail) {
          ctx.fillStyle = dark ? PALETTE.mutedDark : PALETTE.muted;
          ctx.font = `500 ${isWide ? 21 : 19}px ${FONT}`;
          ctx.fillText(String(p.it.detail).slice(0, 16), 0, 112);
        }
        ctx.restore();
      });
      return;
    }

    if (variant === "ladder_steps") {
      // Stormzhang-inspired climbing ladder / stepping blocks metaphor
      const steps = items.length ? items.slice(0, 5) : [
        { title: "底层基础" },
        { title: "关键跃迁" },
        { title: "顶层突破" },
      ];
      const railL = W * 0.34, railR = W * 0.66;
      const railP = spring(localMs, SPRING_LIQUID);
      ctx.save();
      ctx.strokeStyle = dark ? PALETTE.inkLight : PALETTE.ink;
      ctx.lineWidth = 10;
      ctx.lineCap = "round";
      const yB = botY - 24;
      const yT = lerp(yB, topY + 70, clamp(railP, 0, 1));
      ctx.beginPath(); ctx.moveTo(railL, yB); ctx.lineTo(railL, yT); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(railR, yB); ctx.lineTo(railR, yT); ctx.stroke();

      steps.forEach((it, i) => {
        const bt = beatTime(beats, i, b1 + i * Math.round((durationMs - b1) / Math.max(1, steps.length)));
        const sp = spring(localMs - bt, SPRING_BOUNCY);
        if (sp <= 0.01) return;
        const frac = (i + 0.6) / (steps.length + 0.3);
        const ry = lerp(yB - 20, topY + 120, frac);
        const isTop = i === steps.length - 1;
        ctx.save();
        ctx.translate(W / 2, ry);
        ctx.scale(lerp(0.7, 1, sp), lerp(0.7, 1, sp));
        ctx.globalAlpha = clamp(sp * 1.3, 0, 1);
        const rw = railR - railL + 40;
        roundRect(ctx, -rw / 2, -32, rw, 64, 14);
        ctx.fillStyle = isTop ? (dark ? PALETTE.terraBright : PALETTE.terra) : (dark ? PALETTE.darkSurface : PALETTE.ink);
        ctx.fill();
        ctx.fillStyle = "#FFFFFF";
        ctx.font = `800 28px ${FONT}`;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(String(it.title || "").slice(0, 14), 0, 1);
        ctx.restore();
      });
      ctx.restore();
      return;
    }

    // DEFAULT: wall_bypass (Stormzhang's signature Locked Wall + Blocked Recoil + Pass-Through!)
    const wallLabel = String(spec.wall_label || "硬防线").slice(0, 8);
    const blockedLabel = String(spec.blocked_label || (items[0]?.title ? `${items[0].title}` : "正面受阻")).slice(0, 12);
    const targetLabel = String(spec.target_label || items[1]?.title || "薄弱入口").slice(0, 12);
    const bypassLabel = String(spec.bypass_label || items[2]?.title || "绕道渗透").slice(0, 12);
    const passLabel = String(spec.pass_label || items[items.length - 1]?.title || "✓ 穿透通过").slice(0, 12);

    const wallW = Math.round(clamp(W * 0.115, 96, 132));
    const wallXBase = Math.round(W * 0.68);
    const wallY = Math.round(topY + areaH * 0.06);
    const wallH = Math.round(areaH * 0.86);

    // Wall impact micro-shake when frontal blue curve hits it!
    const hitMs = b1 + 880;
    const shakeX = impactShake(localMs, hitMs, 8, 130);
    const wallIn = spring(localMs, SPRING_LIQUID);
    drawLockedWall(ctx, wallXBase + shakeX, lerp(H, wallY, clamp(wallIn, 0, 1)), wallW, wallH, clamp(wallIn * 1.3, 0, 1), wallLabel, dark);

    // Curve 1 (Slate blue): rushes toward wall, HITS wall at hitMs, recoils elastically!
    const charge = easeInOutCubic(norm(localMs, b1 + 120, hitMs));
    const recoil = spring(localMs - hitMs, { stiffness: 240, damping: 14, mass: 1 });
    const startX = W * 0.10;
    const baseY1 = topY + areaH * 0.38;
    const endX1 = wallXBase - 22;
    const endY1 = topY + areaH * 0.28;
    const tipX1 = lerp(startX, endX1, charge) - recoil * (W * 0.11);
    const tipY1 = lerp(baseY1, endY1, charge) + recoil * 34;

    if (charge > 0.01) {
      ctx.save();
      ctx.globalAlpha = lerp(1, 0.55, norm(localMs, b3, b3 + 500));
      const eval1 = (u) => ({
        x: lerp(startX, tipX1, u),
        y: lerp(baseY1, tipY1, Math.pow(u, 1.35)),
      });
      traceContinuousPath(ctx, eval1, 1, 64);
      ctx.strokeStyle = dark ? PALETTE.slateBright : PALETTE.slate;
      ctx.lineWidth = 11;
      ctx.lineCap = "round";
      ctx.stroke();

      ctx.beginPath();
      ctx.arc(tipX1, tipY1, 15, 0, Math.PI * 2);
      ctx.fillStyle = dark ? PALETTE.slateBright : PALETTE.slate;
      ctx.fill();

      // Label next to blocked curve
      const lblP = spring(localMs - (b1 + 250), SPRING_SNAPPY);
      ctx.fillStyle = dark ? PALETTE.slateBright : PALETTE.slate;
      ctx.font = `800 ${W > H ? 32 : 30}px ${FONT}`;
      ctx.textAlign = "left";
      ctx.globalAlpha *= clamp(lblP, 0, 1);
      ctx.fillText(blockedLabel, startX, baseY1 - 44);
      ctx.restore();
    }

    // Beat 2: Target backdoor / weak node + swarming arrows on left-bottom
    const targetP = spring(localMs - b2, SPRING_BOUNCY);
    const tx = W * 0.26, ty = topY + areaH * 0.68;
    if (targetP > 0.01) {
      ctx.save();
      const fadeForFinal = 1 - easeInOutCubic(norm(localMs, b3 - 180, b3 + 320));
      if (fadeForFinal > 0.01) {
        ctx.globalAlpha = clamp(targetP * 1.2, 0, 1) * fadeForFinal;
        ctx.translate(tx, ty);
        ctx.scale(targetP, targetP);
        roundRect(ctx, -60, -60, 120, 120, 26);
        ctx.fillStyle = dark ? PALETTE.terraBright : PALETTE.terra;
        ctx.fill();
        drawServerGlyph(ctx, 0, 0, 62, bg, dark ? PALETTE.terraBright : PALETTE.terra);

        ctx.fillStyle = dark ? PALETTE.inkLight : PALETTE.ink;
        ctx.font = `800 28px ${FONT}`;
        ctx.textAlign = "center";
        ctx.fillText(targetLabel, 0, 96);
      }
      ctx.restore();

      // Swarming pointer arrows converging around target
      const arrowAngs = [-2.5, -1.7, -0.7, 0.55, 2.55];
      arrowAngs.forEach((ang, ai) => {
        const ap = spring(localMs - (b2 + 120 + ai * 70), SPRING_SNAPPY);
        if (ap <= 0.01) return;
        const r = lerp(190, 98, ap) + Math.sin(localMs / 210 + ai * 1.7) * 5;
        ctx.save();
        ctx.globalAlpha = clamp(ap, 0, 1) * (1 - easeInOutCubic(norm(localMs, b3 - 180, b3 + 260)));
        drawCursorArrow(ctx, tx + Math.cos(ang) * r, ty + Math.sin(ang) * r, ang + Math.PI, 1.0, dark ? PALETTE.inkLight : PALETTE.ink);
        ctx.restore();
      });
    }

    // Beat 3+: Terracotta breakthrough curve slices STRAIGHT THROUGH the locked wall!
    const cutStart = b3;
    const cutP = spring(localMs - cutStart, { stiffness: 120, damping: 20, mass: 1 });
    if (cutP > 0.005) {
      const xA = startX;
      const yA = topY + areaH * 0.72;
      const xB = Math.min(W - 120, wallXBase + wallW + W * 0.13);
      const yB = topY + areaH * 0.32;
      const evalCut = (u) => ({
        x: lerp(xA, xB, u),
        y: lerp(yA, yB, u) - Math.sin(u * Math.PI) * (areaH * 0.07),
      });

      ctx.save();
      // Paper/dark knockout halo so the breakthrough visually cuts cleanly through the wall!
      const tip = traceContinuousPath(ctx, evalCut, clamp(cutP, 0, 1), 84);
      ctx.strokeStyle = bg;
      ctx.lineWidth = 26;
      ctx.lineCap = "round";
      ctx.stroke();

      ctx.strokeStyle = dark ? PALETTE.terraBright : PALETTE.terra;
      ctx.lineWidth = 12;
      ctx.stroke();

      // Breakthrough badge riding the smooth tip
      if (tip) {
        const badgeText = passLabel;
        ctx.font = `800 26px ${FONT}`;
        const bw = Math.max(118, ctx.measureText(badgeText).width + 36);
        const bh = 62;
        const bx = clamp(tip.x - bw / 2, 48, W - bw - 48);
        const by = tip.y - bh / 2;
        roundRect(ctx, bx, by, bw, bh, 16);
        ctx.fillStyle = dark ? PALETTE.inkLight : PALETTE.dark;
        ctx.fill();
        ctx.strokeStyle = PALETTE.greenBright;
        ctx.lineWidth = 4;
        ctx.stroke();
        ctx.fillStyle = dark ? PALETTE.dark : PALETTE.greenBright;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(badgeText, bx + bw / 2, by + bh / 2 + 1);
      }

      // Bypass label cleanly below curve start with zero overlap
      ctx.fillStyle = dark ? PALETTE.terraBright : PALETTE.terra;
      ctx.font = `800 ${W > H ? 32 : 30}px ${FONT}`;
      ctx.textAlign = "left";
      ctx.fillText(bypassLabel, xA, yA + 56);

      // Final Beat stamp on right side of wall
      if (localMs >= b4) {
        const stP = spring(localMs - b4, SPRING_BOUNCY);
        const rx = Math.min(W - 110, wallXBase + wallW + W * 0.11);
        const ry = topY + areaH * 0.56;
        ctx.save();
        ctx.translate(rx, ry);
        ctx.scale(stP, stP);
        ctx.fillStyle = dark ? PALETTE.inkLight : PALETTE.ink;
        ctx.font = `800 28px ${FONT}`;
        ctx.textAlign = "center";
        ctx.fillText(String(spec.outcome_label || "突破成功").slice(0, 8), 0, 0);
        ctx.restore();
      }
      ctx.restore();
    }
  }

  // =========================================================================
  // 2. motion_ui_card: tamper_diff | announcement | social_quote
  // =========================================================================
  function renderUICard(ctx, opts) {
    const { width: W, height: H, scene, beats, durationMs, localMs, dark } = opts;
    const spec = scene.motion_spec || {};
    const variant = String(scene.motion_variant || "tamper_diff").toLowerCase();
    const items = Array.isArray(scene.items) ? scene.items : [];
    const bg = dark ? PALETTE.dark : PALETTE.paper;
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, W, H);

    const [h1, h2] = splitHeadline(scene.title || "关键现场：真实还原");
    const b1 = beatTime(beats, 0, 200);
    const b2 = beatTime(beats, 1, Math.round(durationMs * 0.36));
    const b3 = beatTime(beats, 2, Math.round(durationMs * 0.70));
    drawHeadline(ctx, W, H, h1, h2, { dark, localMs, part2StartMs: b1 + 220 });

    const cw = Math.round(clamp(W * (W > H ? 0.64 : 0.82), 680, 1180));
    const ch = Math.round(clamp(H * (W > H ? 0.56 : 0.48), 480, 700));
    const cardSp = spring(localMs - 80, SPRING_LIQUID);

    ctx.save();
    ctx.translate(W / 2, H * 0.52 + (1 - cardSp) * 44);
    const sc = lerp(0.92, 1, cardSp);
    ctx.scale(sc, sc);
    ctx.globalAlpha = clamp(cardSp * 1.4, 0, 1);

    // Floating editorial card with soft realistic depth shadow
    ctx.save();
    ctx.shadowColor = dark ? "rgba(0,0,0,0.45)" : "rgba(25, 22, 18, 0.12)";
    ctx.shadowBlur = 44;
    ctx.shadowOffsetY = 18;
    roundRect(ctx, -cw / 2, -ch / 2, cw, ch, 24);
    ctx.fillStyle = dark ? PALETTE.darkSurface : PALETTE.white;
    ctx.fill();
    ctx.restore();

    // Header row inside card
    const padX = 48;
    const headerLabel = String(spec.card_title || scene.tag || scene.excerpt_source || "现场示意").slice(0, 22);
    const headerMeta = String(spec.card_meta || scene.author || "示意").slice(0, 18);
    ctx.fillStyle = dark ? PALETTE.inkLight : PALETTE.ink;
    ctx.font = `800 26px ${FONT}`;
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText(headerLabel, -cw / 2 + padX, -ch / 2 + 52);
    ctx.fillStyle = dark ? PALETTE.mutedDark : PALETTE.muted;
    ctx.font = `500 22px ${FONT}`;
    ctx.textAlign = "right";
    ctx.fillText(headerMeta, cw / 2 - padX, -ch / 2 + 52);

    ctx.strokeStyle = dark ? "rgba(242,239,232,0.12)" : "rgba(34,32,30,0.11)";
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(-cw / 2 + padX, -ch / 2 + 92);
    ctx.lineTo(cw / 2 - padX, -ch / 2 + 92);
    ctx.stroke();

    if (variant === "announcement" || variant === "social_quote") {
      // Word-by-word reveal + solid crimson keyword stamp + Chinese summary bar + avatar dots!
      const quoteText = String(spec.quote || scene.quote || items[0]?.title || scene.subtitle || "核心关键声明").trim();
      const stampWord = String(spec.stamp_word || (scene.excerpt_highlights && scene.excerpt_highlights[0]) || "").trim();
      const summaryLine = String(spec.summary_bar || items[1]?.title || items[0]?.detail || "").trim();

      // Wrap quote cleanly
      const maxLineW = cw - padX * 2;
      const fontSize = quoteText.length > 42 ? 34 : 42;
      ctx.font = `700 ${fontSize}px ${FONT}`;
      ctx.textAlign = "left";
      const chars = Array.from(quoteText);
      const revealCount = Math.floor(chars.length * clamp(norm(localMs, b1, b1 + 1400), 0, 1));
      const shown = chars.slice(0, revealCount).join("");

      const lines = [];
      let cur = "";
      for (const chChar of shown) {
        if (ctx.measureText(cur + chChar).width > maxLineW && cur) {
          lines.push(cur);
          cur = chChar;
        } else {
          cur += chChar;
        }
      }
      if (cur) lines.push(cur);

      const startY = -ch / 2 + 162;
      const lh = fontSize * 1.48;
      const stampP = spring(localMs - b2, SPRING_BOUNCY);

      lines.slice(0, 4).forEach((ln, li) => {
        const y = startY + li * lh;
        if (stampWord && ln.includes(stampWord) && stampP > 0.01) {
          const idx = ln.indexOf(stampWord);
          const pre = ln.slice(0, idx);
          const preW = ctx.measureText(pre).width;
          const sw = ctx.measureText(stampWord).width;
          ctx.fillStyle = dark ? PALETTE.terraBright : PALETTE.terra;
          roundRect(ctx, -cw / 2 + padX + preW - 8, y - fontSize * 0.62, (sw + 16) * clamp(stampP, 0, 1), fontSize * 1.24, 8);
          ctx.fill();
        }
        ctx.fillStyle = dark ? PALETTE.inkLight : PALETTE.ink;
        ctx.fillText(ln, -cw / 2 + padX, y);
        if (stampWord && ln.includes(stampWord) && stampP > 0.35) {
          const idx = ln.indexOf(stampWord);
          const preW = ctx.measureText(ln.slice(0, idx)).width;
          ctx.fillStyle = "#FFFFFF";
          ctx.fillText(stampWord, -cw / 2 + padX + preW, y);
        }
      });

      if (summaryLine) {
        const sumP = spring(localMs - b2 - 280, SPRING_LIQUID);
        if (sumP > 0.01) {
          ctx.save();
          ctx.globalAlpha = clamp(sumP, 0, 1);
          const sy = ch / 2 - 148 + (1 - sumP) * 20;
          roundRect(ctx, -cw / 2 + padX, sy, cw - padX * 2, 78, 12);
          ctx.fillStyle = dark ? PALETTE.terraTintDark : PALETTE.terraTint;
          ctx.fill();
          ctx.fillStyle = dark ? PALETTE.terraBright : PALETTE.terra;
          ctx.font = `800 30px ${FONT}`;
          ctx.fillText(summaryLine.slice(0, 28), -cw / 2 + padX + 24, sy + 40);
          ctx.restore();
        }
      }

      // Social quote: row of circular entity dots below the card lighting up one by one!
      if (variant === "social_quote") {
        const dotCount = clamp(Number(spec.dot_count || items.length || 6), 3, 8);
        const dotGap = 72;
        const startX = -((dotCount - 1) * dotGap) / 2;
        const dotY = ch / 2 + 64;
        for (let di = 0; di < dotCount; di++) {
          const dp = spring(localMs - (b1 + 350 + di * 220), SPRING_BOUNCY);
          const lit = dp > 0.2;
          ctx.save();
          ctx.translate(startX + di * dotGap, dotY);
          const ds = lit ? lerp(0.85, 1, dp) : 0.85;
          ctx.scale(ds, ds);
          ctx.beginPath();
          ctx.arc(0, 0, 24, 0, Math.PI * 2);
          ctx.fillStyle = lit ? (di % 2 === 0 ? PALETTE.slate : PALETTE.terra) : (dark ? "#3B3834" : "#B6C0C8");
          ctx.fill();
          if (lit && items[di]?.title) {
            ctx.fillStyle = "#FFFFFF";
            ctx.font = `800 18px ${FONT}`;
            ctx.textAlign = "center";
            ctx.fillText(String(items[di].title).slice(0, 1), 0, 1);
          }
          ctx.restore();
        }
      }
      ctx.restore();
      return;
    }

    // DEFAULT: tamper_diff (Crimson highlight stamp + strikethrough before -> tampered after + cursor click!)
    const stampPrefix = String(spec.stamp_prefix || "关键环节：").slice(0, 10);
    const stampWord = String(spec.stamp_word || items[0]?.title || "签名前篡改").slice(0, 10);
    const beforeText = String(spec.before_text || items[1]?.title || "原始记录：正常状态").slice(0, 32);
    const afterText = String(spec.after_text || items[1]?.detail || items[2]?.title || "篡改记录：已被替换").slice(0, 32);
    const actionLabel = String(spec.action_label || "自动执行").slice(0, 12);
    const resultLabel = String(spec.result_label || "✓ 校验通过 · 合法放行").slice(0, 24);

    // Stamp row
    const stampP = spring(localMs - (b1 + 260), SPRING_BOUNCY);
    ctx.textAlign = "left";
    ctx.font = `700 36px ${FONT}`;
    ctx.fillStyle = dark ? PALETTE.inkLight : PALETTE.ink;
    ctx.fillText(stampPrefix, -cw / 2 + padX, -ch / 2 + 162);
    const prefW = ctx.measureText(stampPrefix).width;
    const sw = ctx.measureText(stampWord).width + 38;
    const bx = -cw / 2 + padX + prefW + 8;
    roundRect(ctx, bx, -ch / 2 + 132, Math.max(2, sw * clamp(stampP, 0, 1)), 60, 8);
    ctx.fillStyle = dark ? PALETTE.terraBright : PALETTE.terra;
    ctx.fill();
    ctx.fillStyle = stampP > 0.35 ? "#FFFFFF" : PALETTE.terra;
    ctx.fillText(stampWord, bx + 19, -ch / 2 + 162);

    // Before text + continuous brush strikethrough
    const lineY = -ch / 2 + 272;
    ctx.fillStyle = dark ? PALETTE.inkLight : PALETTE.ink;
    ctx.font = `500 32px ${FONT_NUM}`;
    ctx.fillText(beforeText, -cw / 2 + padX, lineY);

    const strikeP = easeInOutCubic(norm(localMs, b2, b2 + 680));
    if (strikeP > 0.005) {
      const tw = ctx.measureText(beforeText).width;
      ctx.strokeStyle = dark ? PALETTE.terraBright : PALETTE.terra;
      ctx.lineWidth = 5;
      ctx.lineCap = "round";
      ctx.beginPath();
      ctx.moveTo(-cw / 2 + padX - 4, lineY);
      ctx.lineTo(-cw / 2 + padX + (tw + 8) * strikeP, lineY);
      ctx.stroke();
    }

    // After text in soft highlight ribbon
    const afterP = spring(localMs - (b2 + 520), SPRING_LIQUID);
    if (afterP > 0.01) {
      ctx.save();
      ctx.globalAlpha = clamp(afterP * 1.25, 0, 1);
      const ay = lineY + 44 + (1 - afterP) * 18;
      roundRect(ctx, -cw / 2 + padX - 4, ay, cw - padX * 2 + 8, 74, 10);
      ctx.fillStyle = dark ? PALETTE.terraTintDark : PALETTE.terraTint;
      ctx.fill();
      ctx.fillStyle = dark ? PALETTE.terraBright : PALETTE.terra;
      ctx.font = `800 32px ${FONT_NUM}`;
      ctx.fillText(afterText, -cw / 2 + padX + 20, ay + 38);
      ctx.restore();
    }

    // Dark bottom action bar with cursor glide + button squash-and-stretch + emerald flip!
    const clickMs = b3 + 750;
    const barH = 136;
    roundRect(ctx, -cw / 2, ch / 2 - barH, cw, barH, 24);
    ctx.fillStyle = dark ? "#121110" : PALETTE.dark;
    ctx.fill();
    ctx.fillRect(-cw / 2, ch / 2 - barH, cw, 28);

    const clicked = localMs >= clickMs;
    if (!clicked) {
      const press = norm(localMs, clickMs - 140, clickMs);
      const btnScale = 1 - Math.sin(press * Math.PI) * 0.07;
      ctx.save();
      ctx.translate(0, ch / 2 - barH / 2);
      ctx.scale(btnScale, btnScale);
      roundRect(ctx, -168, -32, 336, 64, 12);
      ctx.fillStyle = PALETTE.terra;
      ctx.fill();
      ctx.fillStyle = "#FFFFFF";
      ctx.font = `700 28px ${FONT}`;
      ctx.textAlign = "center";
      ctx.fillText(actionLabel, 0, 2);
      ctx.restore();
    } else {
      const resP = spring(localMs - clickMs, SPRING_BOUNCY);
      ctx.save();
      ctx.globalAlpha = clamp(resP * 1.3, 0, 1);
      ctx.fillStyle = PALETTE.greenBright;
      ctx.font = `800 34px ${FONT}`;
      ctx.textAlign = "left";
      ctx.fillText(resultLabel, -cw / 2 + padX, ch / 2 - barH / 2 + 2);
      ctx.restore();
    }

    // Animated mouse cursor gliding in to click
    const moveP = spring(localMs - (b3 - 100), SPRING_GENTLE);
    const fadeOut = 1 - norm(localMs, clickMs + 480, clickMs + 880);
    if (moveP > 0.01 && fadeOut > 0.01) {
      ctx.save();
      ctx.globalAlpha = clamp(fadeOut, 0, 1);
      const cx = lerp(cw * 0.34, 34, clamp(moveP, 0, 1));
      const cy = lerp(ch * 0.44, ch / 2 - barH / 2 + 8, clamp(moveP, 0, 1));
      const cs = Math.abs(localMs - clickMs) < 110 ? 0.86 : 1.05;
      drawMouseCursor(ctx, cx, cy, cs);
      ctx.restore();
    }
    ctx.restore();
  }

  // =========================================================================
  // 3. motion_matrix: Lone Dot -> Spring Wave Pictogram Explosion + Smooth Arc
  // =========================================================================
  function renderMatrix(ctx, opts) {
    const { width: W, height: H, scene, beats, durationMs, localMs, dark } = opts;
    const spec = scene.motion_spec || {};
    const items = Array.isArray(scene.items) ? scene.items : [];
    const bg = dark ? PALETTE.dark : PALETTE.paper;
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, W, H);

    const b1 = beatTime(beats, 0, 200);
    const b2 = beatTime(beats, 1, Math.round(durationMs * 0.36));
    const b3 = beatTime(beats, 2, Math.round(durationMs * 0.72));

    const fromVal = Math.max(1, Math.round(parseNum(spec.from_count ?? items[0]?.value, 1)));
    const toVal = Math.max(fromVal + 1, Math.round(parseNum(spec.to_count ?? items[1]?.value ?? items[0]?.value, 54)));
    const unit = String(spec.unit || scene.chart_unit || "家").slice(0, 6);
    const fromLabel = String(spec.from_label || items[0]?.title || `初始 · ${fromVal}${unit}`).slice(0, 16);
    const toLabel = String(spec.to_label || items[1]?.title || `飙升 · ${toVal}${unit}`).slice(0, 16);
    const footnote = String(spec.footnote || items[2]?.title || items[1]?.detail || "").slice(0, 34);

    // Progressive in-place headline shift from Beat 1 to Beat 2
    const [h1, h2] = splitHeadline(scene.title || `${fromLabel}，暴涨至 ${toVal}${unit}`);
    drawHeadline(ctx, W, H, h1, h2, { dark, localMs, part2StartMs: b2 - 80 });

    // Visual icon grid capped cleanly at 64 glyphs so 1->54 renders exact 54, 1->500 renders 60 clean glyphs
    const visTotal = toVal <= 64 ? toVal : 60;
    const isWide = W > H;
    const cols = isWide ? Math.min(12, Math.ceil(Math.sqrt(visTotal * 1.7))) : Math.min(9, Math.ceil(Math.sqrt(visTotal * 1.25)));
    const rows = Math.ceil(visTotal / cols);
    const gridW = W * (isWide ? 0.74 : 0.80);
    const gridH = H * (isWide ? 0.42 : 0.38);
    const cellW = gridW / Math.max(1, cols);
    const cellH = gridH / Math.max(1, rows);
    const glyphSz = Math.round(clamp(Math.min(cellW, cellH) * 0.68, 32, 64));
    const gx0 = (W - (cols - 1) * cellW) / 2;
    const gy0 = H * (isWide ? 0.25 : 0.245);

    const gridMove = spring(localMs - (b2 - 120), SPRING_LIQUID);
    const dimP = footnote ? easeInOutCubic(norm(localMs, b3, b3 + 680)) : 0;

    for (let idx = 0; idx < visTotal; idx++) {
      const r = Math.floor(idx / cols);
      const c = idx % cols;
      const tx = gx0 + c * cellW;
      const ty = gy0 + r * cellH;

      if (idx === 0) {
        const x = lerp(W / 2, tx, clamp(gridMove, 0, 1));
        const y = lerp(H * 0.47, ty, clamp(gridMove, 0, 1));
        const sz = lerp(Math.min(136, W * 0.125), glyphSz, clamp(gridMove, 0, 1));
        const pop = spring(localMs - (b1 + 120), SPRING_BOUNCY);
        if (pop > 0.01) {
          ctx.save();
          ctx.translate(x, y);
          ctx.scale(pop, pop);
          drawBankGlyph(ctx, 0, 0, sz, dark ? PALETTE.slateBright : PALETTE.slate, bg, false);
          if (gridMove < 0.38) {
            ctx.globalAlpha = 1 - gridMove / 0.38;
            ctx.fillStyle = dark ? PALETTE.slateBright : PALETTE.slate;
            ctx.font = `800 40px ${FONT_NUM}`;
            ctx.textAlign = "center";
            ctx.fillText(`${fromVal} ${unit}`, 0, sz * 0.92);
          }
          ctx.restore();
        }
      } else {
        const delay = idx * (1150 / Math.max(1, visTotal));
        const pop = spring(localMs - (b2 + 220 + delay), SPRING_BOUNCY);
        if (pop <= 0.01) continue;
        ctx.save();
        ctx.translate(tx, ty);
        ctx.scale(pop, pop);
        const outline = dimP > 0.45 && idx > Math.min(8, Math.floor(visTotal * 0.18));
        ctx.globalAlpha = outline ? lerp(1, 0.38, dimP) : 1;
        drawBankGlyph(ctx, 0, 0, glyphSz, dark ? PALETTE.terraBright : PALETTE.terra, bg, outline);
        ctx.restore();
      }
    }

    // Sub-pixel smooth exponential curve right beneath the pictogram matrix
    const curveP = easeOutExpo(norm(localMs, b2 + 280, b2 + 2150));
    if (curveP > 0.005) {
      const xL = W * 0.11, xR = W * 0.88;
      const yBase = H * (isWide ? 0.81 : 0.77);
      const yTop = H * (isWide ? 0.69 : 0.65);

      ctx.save();
      ctx.globalAlpha = lerp(1, 0.30, dimP);
      ctx.strokeStyle = dark ? "rgba(242,239,232,0.16)" : "rgba(34,32,30,0.16)";
      ctx.lineWidth = 2;
      ctx.beginPath(); ctx.moveTo(xL, yBase); ctx.lineTo(xR, yBase); ctx.stroke();

      const evalArc = (u) => ({
        x: lerp(xL, xR, u),
        y: yBase - Math.pow(u, 2.75) * (yBase - yTop),
      });
      const tip = traceContinuousPath(ctx, evalArc, curveP, 80);
      ctx.strokeStyle = dark ? PALETTE.terraBright : PALETTE.terra;
      ctx.lineWidth = 9;
      ctx.lineCap = "round";
      ctx.stroke();

      if (tip) {
        const pulse = 0.5 + 0.5 * Math.sin(localMs / 210);
        ctx.beginPath();
        ctx.arc(tip.x, tip.y, 12 + pulse * 10, 0, Math.PI * 2);
        ctx.fillStyle = "rgba(168,68,53,0.22)";
        ctx.fill();
        ctx.beginPath();
        ctx.arc(tip.x, tip.y, 10, 0, Math.PI * 2);
        ctx.fillStyle = dark ? PALETTE.terraBright : PALETTE.terra;
        ctx.fill();
      }

      const mult = Math.max(1, Math.round(lerp(1, toVal / Math.max(1, fromVal), curveP)));
      ctx.fillStyle = dark ? PALETTE.terraBright : PALETTE.terra;
      ctx.font = `900 ${isWide ? 54 : 52}px ${FONT_NUM}`;
      ctx.textAlign = "right";
      ctx.fillText(`×${mult}`, xR - 36, yTop + 34);

      ctx.fillStyle = dark ? PALETTE.mutedDark : PALETTE.muted;
      ctx.font = `600 22px ${FONT}`;
      ctx.textAlign = "left";
      ctx.fillText(fromLabel, xL, yBase + 34);
      ctx.textAlign = "right";
      ctx.fillText(toLabel, xR, yBase + 34);
      ctx.restore();
    }

    // Editorial caution / insight ribbon on Beat 3
    if (footnote && dimP > 0.01) {
      ctx.save();
      ctx.globalAlpha = dimP;
      const ry = lerp(H * 0.74, H * 0.70, dimP);
      const rw = W * 0.80;
      roundRect(ctx, (W - rw) / 2, ry, rw, 80, 14);
      ctx.fillStyle = dark ? PALETTE.terraTintDark : PALETTE.terraTint;
      ctx.fill();
      ctx.fillStyle = dark ? PALETTE.terraBright : PALETTE.terra;
      ctx.font = `800 ${isWide ? 32 : 30}px ${FONT}`;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(footnote, W / 2, ry + 41);
      ctx.restore();
    }
  }

  // =========================================================================
  // 4. motion_trend: combo (columns + trend line + dominoes) | line | big_number
  // =========================================================================
  function renderTrend(ctx, opts) {
    const { width: W, height: H, scene, beats, durationMs, localMs, dark } = opts;
    const spec = scene.motion_spec || {};
    const items = Array.isArray(scene.items) ? scene.items : [];
    const bg = dark ? PALETTE.dark : PALETTE.paper;
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, W, H);

    const [h1, h2] = splitHeadline(scene.title || "趋势观察：关键拐点");
    const b1 = beatTime(beats, 0, 200);
    drawHeadline(ctx, W, H, h1, h2, { dark, localMs, part2StartMs: b1 + 220 });

    const isWide = W > H;
    const unit = String(spec.unit || scene.chart_unit || "").slice(0, 8);
    const dominoCount = clamp(Number(spec.domino_count || 0), 0, 18);
    const dominoLabel = String(spec.domino_label || "").slice(0, 26);
    const dominoStartMs = Number(spec.domino_start_ms || Math.round(b1 + (durationMs - b1) * 0.22));

    // Optional cascading domino indicator strip (e.g., "连续 13 个季度同比下滑")
    let plotTopY = H * (isWide ? 0.28 : 0.26);
    if (dominoCount > 0) {
      plotTopY = H * (isWide ? 0.40 : 0.37);
      const bw = Math.round(clamp((W * 0.78) / (dominoCount * 1.38), 24, 48));
      const gap = Math.round(bw * 0.36);
      const totalW = dominoCount * bw + (dominoCount - 1) * gap;
      const sx = (W - totalW) / 2;
      const dy = H * (isWide ? 0.20 : 0.185);
      for (let i = 0; i < dominoCount; i++) {
        const qp = spring(localMs - (dominoStartMs + i * 75), SPRING_BOUNCY);
        if (qp <= 0.01) continue;
        ctx.save();
        const x = sx + i * (bw + gap);
        const y = dy + i * 3.0 + (1 - qp) * -32;
        ctx.globalAlpha = clamp(qp * 1.2, 0, 1);
        roundRect(ctx, x, y, bw, Math.round(bw * 1.22), 7);
        const hi = i >= dominoCount - 3;
        ctx.fillStyle = hi ? (dark ? PALETTE.terraBright : PALETTE.terra) : (dark ? "rgba(212,92,74,0.40)" : "rgba(168,68,53,0.34)");
        ctx.fill();
        ctx.restore();
      }
      if (dominoLabel) {
        const lp = spring(localMs - (dominoStartMs + dominoCount * 55), SPRING_SNAPPY);
        if (lp > 0.01) {
          ctx.save();
          ctx.globalAlpha = clamp(lp, 0, 1);
          ctx.fillStyle = dark ? PALETTE.terraBright : PALETTE.terra;
          ctx.font = `800 ${isWide ? 32 : 30}px ${FONT}`;
          ctx.textAlign = "center";
          ctx.fillText(dominoLabel, W / 2, dy + bw * 1.22 + dominoCount * 3.0 + 46);
          ctx.restore();
        }
      }
    }

    const series = items.length ? items.slice(0, 6) : [
      { title: "Q1", value: "40", detail: "-2.0%" },
      { title: "Q2", value: "50", detail: "-8.0%" },
      { title: "Q3", value: "52", detail: "-8.7%" },
    ];
    const vals = series.map((it) => Math.max(0, parseNum(it.value, 0)));
    const maxV = Math.max(1, Number(scene.chart_max || 0) || Math.max(...vals) * 1.18);
    const hasYoy = series.some((it) => /-?\d+(?:\.\d+)?%/.test(String(it.detail || "")));
    const yoys = series.map((it) => {
      const m = String(it.detail || "").match(/-?\d+(?:\.\d+)?(?=%)/);
      return m ? parseFloat(m[0]) : null;
    });

    const baseY = H * (isWide ? 0.80 : 0.77);
    const maxBarH = (baseY - plotTopY) * 0.68;
    const xPad = W * (isWide ? 0.16 : 0.18);
    const count = series.length;
    const xs = series.map((_, i) => (count === 1 ? W / 2 : xPad + ((W - xPad * 2) * i) / (count - 1)));
    const barW = Math.round(clamp((W - xPad * 2) / Math.max(1.8, count * 1.45), 76, 154));

    // Minimal baseline
    ctx.strokeStyle = dark ? "rgba(242,239,232,0.16)" : "rgba(34,32,30,0.18)";
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(W * 0.10, baseY);
    ctx.lineTo(W * 0.90, baseY);
    ctx.stroke();

    const times = series.map((_, i) => beatTime(beats, i, b1 + i * Math.round((durationMs - b1) / Math.max(1, count))));
    let activeIdx = 0;
    times.forEach((t, i) => { if (localMs >= t) activeIdx = i; });

    // Columns with spring physics rise
    series.forEach((it, i) => {
      const p = spring(localMs - times[i], SPRING_LIQUID);
      const cp = clamp(p, 0, 1.06);
      const h = (vals[i] / maxV) * maxBarH * Math.max(0, cp);
      const bx = xs[i] - barW / 2;
      const by = baseY - h;
      const isAct = i === activeIdx;

      ctx.fillStyle = isAct ? (dark ? PALETTE.inkLight : PALETTE.ink) : (dark ? PALETTE.mutedDark : PALETTE.muted);
      ctx.font = `800 ${isWide ? 28 : 28}px ${FONT_NUM}`;
      ctx.textAlign = "center";
      ctx.fillText(String(it.title || "").slice(0, 10), xs[i], baseY + 42);

      if (h > 2) {
        roundRect(ctx, bx, by, barW, h, 14);
        ctx.fillStyle = dark
          ? (isAct ? "#3B3732" : "#2A2824")
          : (isAct ? PALETTE.slate : "#C9C2B6");
        ctx.fill();
        ctx.strokeStyle = dark
          ? (isAct ? "rgba(242,239,232,0.34)" : "rgba(242,239,232,0.12)")
          : "transparent";
        ctx.lineWidth = 2;
        ctx.stroke();

        const rawStr = String(it.value || "");
        const dec = rawStr.includes(".") ? Math.min(2, rawStr.split(".")[1].replace(/\D.*/, "").length) : 0;
        const shownVal = (vals[i] * clamp(p, 0, 1)).toFixed(dec);
        const valText = unit && !shownVal.endsWith(unit) ? `${shownVal}${unit}` : shownVal;
        ctx.fillStyle = dark ? PALETTE.inkLight : (isAct ? "#FFFFFF" : PALETTE.ink);
        ctx.font = `800 ${isWide ? 28 : 28}px ${FONT_NUM}`;
        ctx.fillText(valText, xs[i], baseY - 24);
      }
    });

    // Sub-pixel continuous YoY / Trend Line overlay
    if (hasYoy && count >= 2) {
      const validY = yoys.filter((v) => v !== null);
      const yMax = Math.max(0, ...validY);
      const yMin = Math.min(-1, ...validY);
      const ySpan = Math.max(2, yMax - yMin);
      const lineTop = plotTopY + 24;
      const lineBot = plotTopY + (baseY - plotTopY) * 0.56;
      const lPts = series.map((_, i) => {
        const v = yoys[i] !== null ? yoys[i] : yMax;
        return {
          x: xs[i],
          y: lineTop + ((yMax - v) / ySpan) * (lineBot - lineTop),
          v: yoys[i],
          t: times[i],
        };
      });

      // Draw each segment smoothly when its target beat starts
      ctx.save();
      ctx.strokeStyle = dark ? PALETTE.terraBright : PALETTE.terra;
      ctx.lineWidth = 9;
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      for (let i = 0; i < lPts.length - 1; i++) {
        const segP = clamp(spring(localMs - (lPts[i + 1].t + 100), SPRING_LIQUID), 0, 1);
        if (segP <= 0.005) continue;
        const a = lPts[i], b = lPts[i + 1];
        traceContinuousPath(ctx, (u) => ({ x: lerp(a.x, b.x, u), y: lerp(a.y, b.y, u) }), segP, 36);
        ctx.stroke();
      }
      ctx.restore();

      // Data point nodes + crisp pills
      lPts.forEach((pt, i) => {
        if (pt.v === null) return;
        const np = spring(localMs - (pt.t + 220), SPRING_BOUNCY);
        if (np <= 0.01) return;
        ctx.save();
        ctx.translate(pt.x, pt.y);
        ctx.scale(np, np);
        if (i === activeIdx) {
          const pulse = 0.5 + 0.5 * Math.sin(localMs / 210);
          ctx.beginPath();
          ctx.arc(0, 0, 18 + pulse * 12, 0, Math.PI * 2);
          ctx.fillStyle = "rgba(212,92,74,0.28)";
          ctx.fill();
        }
        ctx.beginPath();
        ctx.arc(0, 0, 11, 0, Math.PI * 2);
        ctx.fillStyle = bg;
        ctx.fill();
        ctx.strokeStyle = dark ? PALETTE.terraBright : PALETTE.terra;
        ctx.lineWidth = 5;
        ctx.stroke();

        const tag = `${pt.v > 0 ? "+" : ""}${pt.v.toFixed(1)}%`;
        ctx.font = `800 24px ${FONT_NUM}`;
        const tw = Math.max(116, ctx.measureText(tag).width + 32);
        roundRect(ctx, -tw / 2, -64, tw, 42, 10);
        ctx.fillStyle = dark ? PALETTE.terraBright : PALETTE.terra;
        ctx.fill();
        ctx.fillStyle = "#FFFFFF";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(tag, 0, -42);
        ctx.restore();
      });
    }

    // Subtle source footnote
    if (scene.subtitle || spec.footnote) {
      ctx.fillStyle = dark ? PALETTE.mutedDark : PALETTE.muted;
      ctx.font = `500 22px ${FONT}`;
      ctx.textAlign = "center";
      ctx.fillText(String(spec.footnote || scene.subtitle).slice(0, 36), W / 2, baseY + 94);
      ctx.textAlign = "left";
    }
  }

  // =========================================================================
  // 5. code_motion: Sandboxed AI Per-Scene Motion Code + High-Level Toolkit M
  // =========================================================================
  const FORBIDDEN_CODE_RE = /\b(window|document|globalThis|fetch|XMLHttpRequest|WebSocket|EventSource|Worker|SharedWorker|importScripts|eval|Function|localStorage|sessionStorage|indexedDB|navigator|alert|confirm|prompt|setTimeout|setInterval|requestAnimationFrame|Reflect|Proxy|constructor|__proto__|prototype|process|require|module|exports)\b|import\s*\(/;
  const _compiledCache = new Map();

  function compileSafeMotionFn(rawCode) {
    const code = String(rawCode || "").trim();
    if (!code) return { fn: null, error: "empty_motion_code" };
    if (code.length > 14000) return { fn: null, error: "motion_code_too_long" };
    const bad = code.match(FORBIDDEN_CODE_RE);
    if (bad) return { fn: null, error: `forbidden_identifier:${bad[0]}` };
    if (_compiledCache.has(code)) return _compiledCache.get(code);
    let entry;
    try {
      // Shadow all browser/global entry points so AI code can ONLY use (ctx, M, Math)
      const fn = new Function(
        "ctx",
        "M",
        "window",
        "document",
        "globalThis",
        "self",
        "fetch",
        "XMLHttpRequest",
        "Function",
        "setTimeout",
        "setInterval",
        "localStorage",
        "navigator",
        "location",
        `"use strict";\n${code}\n;if (typeof render === "function") { render(ctx, M); }`
      );
      entry = { fn, error: null };
    } catch (err) {
      entry = { fn: null, error: `syntax_error:${err && err.message ? err.message : String(err)}` };
    }
    if (_compiledCache.size >= 48) {
      const firstKey = _compiledCache.keys().next().value;
      _compiledCache.delete(firstKey);
    }
    _compiledCache.set(code, entry);
    return entry;
  }

  function drawToolkitIcon(ctx, name, cx, cy, size, color, bgColor) {
    const kind = String(name || "check").toLowerCase();
    if (kind === "bank") {
      drawBankGlyph(ctx, cx, cy, size, color, bgColor, false);
      return;
    }
    if (kind === "server" || kind === "database") {
      drawServerGlyph(ctx, cx, cy, size, color, bgColor);
      return;
    }
    ctx.save();
    ctx.translate(cx, cy);
    const s = size * 0.5;
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.lineWidth = Math.max(2.6, size * 0.08);
    ctx.lineCap = "round";
    ctx.lineJoin = "round";

    if (kind === "shield") {
      ctx.beginPath();
      ctx.moveTo(0, -s * 0.88);
      ctx.lineTo(s * 0.78, -s * 0.54);
      ctx.lineTo(s * 0.78, s * 0.08);
      ctx.quadraticCurveTo(s * 0.74, s * 0.68, 0, s * 0.92);
      ctx.quadraticCurveTo(-s * 0.74, s * 0.68, -s * 0.78, s * 0.08);
      ctx.lineTo(-s * 0.78, -s * 0.54);
      ctx.closePath();
      ctx.stroke();
    } else if (kind === "lock") {
      roundRect(ctx, -s * 0.68, -s * 0.14, s * 1.36, s * 0.96, s * 0.22);
      ctx.fill();
      ctx.beginPath();
      ctx.arc(0, -s * 0.18, s * 0.44, Math.PI, 0);
      ctx.stroke();
      ctx.fillStyle = bgColor;
      ctx.beginPath();
      ctx.arc(0, s * 0.26, s * 0.14, 0, Math.PI * 2);
      ctx.fill();
    } else if (kind === "book") {
      roundRect(ctx, -s * 0.68, -s * 0.82, s * 1.36, s * 1.64, s * 0.16);
      ctx.fill();
      ctx.fillStyle = bgColor;
      ctx.fillRect(-s * 0.42, -s * 0.46, s * 0.84, s * 0.14);
      ctx.fillRect(-s * 0.42, -s * 0.16, s * 0.66, s * 0.14);
      ctx.fillRect(-s * 0.42, s * 0.14, s * 0.76, s * 0.14);
    } else if (kind === "coin") {
      ctx.beginPath();
      ctx.arc(0, 0, s * 0.82, 0, Math.PI * 2);
      ctx.fill();
      ctx.strokeStyle = bgColor;
      ctx.lineWidth = Math.max(2, size * 0.06);
      ctx.beginPath();
      ctx.arc(0, 0, s * 0.58, 0, Math.PI * 2);
      ctx.stroke();
      ctx.fillStyle = bgColor;
      ctx.font = `900 ${Math.round(size * 0.46)}px ${FONT_NUM}`;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText("$", 0, 1);
    } else if (kind === "chip" || kind === "cpu") {
      roundRect(ctx, -s * 0.56, -s * 0.56, s * 1.12, s * 1.12, s * 0.18);
      ctx.fill();
      for (const p of [-0.32, 0, 0.32]) {
        ctx.beginPath();
        ctx.moveTo(p * s, -s * 0.56); ctx.lineTo(p * s, -s * 0.90);
        ctx.moveTo(p * s, s * 0.56); ctx.lineTo(p * s, s * 0.90);
        ctx.moveTo(-s * 0.56, p * s); ctx.lineTo(-s * 0.90, p * s);
        ctx.moveTo(s * 0.56, p * s); ctx.lineTo(s * 0.90, p * s);
        ctx.stroke();
      }
      ctx.fillStyle = bgColor;
      roundRect(ctx, -s * 0.24, -s * 0.24, s * 0.48, s * 0.48, s * 0.08);
      ctx.fill();
    } else if (kind === "globe") {
      ctx.beginPath(); ctx.arc(0, 0, s * 0.80, 0, Math.PI * 2); ctx.stroke();
      ctx.beginPath(); ctx.ellipse(0, 0, s * 0.38, s * 0.80, 0, 0, Math.PI * 2); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(-s * 0.78, 0); ctx.lineTo(s * 0.78, 0); ctx.stroke();
    } else if (kind === "user") {
      ctx.beginPath(); ctx.arc(0, -s * 0.38, s * 0.34, 0, Math.PI * 2); ctx.fill();
      ctx.beginPath();
      ctx.arc(0, s * 0.82, s * 0.68, Math.PI * 1.12, Math.PI * 1.88);
      ctx.fill();
    } else if (kind === "bolt") {
      ctx.beginPath();
      ctx.moveTo(s * 0.14, -s * 0.90);
      ctx.lineTo(-s * 0.58, s * 0.08);
      ctx.lineTo(s * 0.02, s * 0.08);
      ctx.lineTo(-s * 0.16, s * 0.90);
      ctx.lineTo(s * 0.58, -s * 0.08);
      ctx.lineTo(-s * 0.02, -s * 0.08);
      ctx.closePath();
      ctx.fill();
    } else if (kind === "code") {
      ctx.beginPath();
      ctx.moveTo(-s * 0.34, -s * 0.48); ctx.lineTo(-s * 0.80, 0); ctx.lineTo(-s * 0.34, s * 0.48);
      ctx.moveTo(s * 0.34, -s * 0.48); ctx.lineTo(s * 0.80, 0); ctx.lineTo(s * 0.34, s * 0.48);
      ctx.moveTo(s * 0.12, -s * 0.62); ctx.lineTo(-s * 0.12, s * 0.62);
      ctx.stroke();
    } else if (kind === "warning") {
      ctx.beginPath();
      ctx.moveTo(0, -s * 0.82); ctx.lineTo(s * 0.86, s * 0.72); ctx.lineTo(-s * 0.86, s * 0.72);
      ctx.closePath(); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(0, -s * 0.24); ctx.lineTo(0, s * 0.22); ctx.stroke();
      ctx.beginPath(); ctx.arc(0, s * 0.48, Math.max(2.5, size * 0.06), 0, Math.PI * 2); ctx.fill();
    } else if (kind === "lens" || kind === "search") {
      ctx.beginPath(); ctx.arc(-s * 0.16, -s * 0.16, s * 0.54, 0, Math.PI * 2); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(s * 0.24, s * 0.24); ctx.lineTo(s * 0.80, s * 0.80); ctx.stroke();
    } else if (kind === "chart") {
      const bw = s * 0.34;
      roundRect(ctx, -s * 0.72, s * 0.08, bw, s * 0.72, 4); ctx.fill();
      roundRect(ctx, -bw / 2, -s * 0.34, bw, s * 1.14, 4); ctx.fill();
      roundRect(ctx, s * 0.72 - bw, -s * 0.76, bw, s * 1.56, 4); ctx.fill();
    } else if (kind === "gear") {
      ctx.beginPath(); ctx.arc(0, 0, s * 0.52, 0, Math.PI * 2); ctx.stroke();
      for (let i = 0; i < 8; i++) {
        const a = (i * Math.PI) / 4;
        ctx.beginPath();
        ctx.moveTo(Math.cos(a) * s * 0.56, Math.sin(a) * s * 0.56);
        ctx.lineTo(Math.cos(a) * s * 0.84, Math.sin(a) * s * 0.84);
        ctx.stroke();
      }
    } else if (kind === "flame" || kind === "rocket") {
      ctx.beginPath();
      ctx.moveTo(0, -s * 0.88);
      ctx.quadraticCurveTo(s * 0.76, -s * 0.12, s * 0.52, s * 0.56);
      ctx.quadraticCurveTo(0, s * 0.94, -s * 0.52, s * 0.56);
      ctx.quadraticCurveTo(-s * 0.76, -s * 0.12, 0, -s * 0.88);
      ctx.fill();
    } else {
      // check
      ctx.beginPath();
      ctx.moveTo(-s * 0.58, s * 0.04);
      ctx.lineTo(-s * 0.12, s * 0.50);
      ctx.lineTo(s * 0.64, -s * 0.44);
      ctx.stroke();
    }
    ctx.restore();
  }

  function buildMotionToolkit(ctx, opts) {
    const { width: W, height: H, scene, beats, durationMs, localMs, dark } = opts;
    const bgColor = dark ? PALETTE.dark : PALETTE.paper;
    const C = {
      bg: bgColor,
      surface: dark ? PALETTE.darkSurface : PALETTE.white,
      ink: dark ? PALETTE.inkLight : PALETTE.ink,
      muted: dark ? PALETTE.mutedDark : PALETTE.muted,
      accent: dark ? PALETTE.terraBright : PALETTE.terra,
      accentTint: dark ? PALETTE.terraTintDark : PALETTE.terraTint,
      slate: dark ? PALETTE.slateBright : PALETTE.slate,
      green: dark ? PALETTE.greenBright : PALETTE.green,
      white: PALETTE.white,
      dark: PALETTE.dark,
    };

    const normBeats = (Array.isArray(beats) && beats.length ? beats : [{ local_start_ms: 200, local_end_ms: durationMs }]).map((b, i) => ({
      id: b.beat_id || b.id || `b${String(i + 1).padStart(2, "0")}`,
      start: Number.isFinite(b.local_start_ms) ? Number(b.local_start_ms) : 0,
      end: Number.isFinite(b.local_end_ms) ? Number(b.local_end_ms) : durationMs,
      dur: Math.max(1, (Number(b.local_end_ms) || durationMs) - (Number(b.local_start_ms) || 0)),
    }));
    let activeBeat = 0;
    normBeats.forEach((b, i) => { if (localMs >= b.start) activeBeat = i; });

    const SPRING_PRESETS = {
      snappy: SPRING_SNAPPY,
      liquid: SPRING_LIQUID,
      bouncy: SPRING_BOUNCY,
      gentle: SPRING_GENTLE,
    };

    const telemetry = {
      width: W,
      height: H,
      usedHeadline: false,
      headlineGapPx: 0,
      drawCount: 0,
      minFontSize: 0,
      contentBounds: null,
      textBoxes: [],
      shapeBoxes: [],
      decorBoxes: [],
      outOfBounds: [],
    };
    const trackFontSize = (rawSize, alpha = 1) => {
      if (alpha < 0.15) return;
      const sz = Number(rawSize);
      if (Number.isFinite(sz) && sz > 0) {
        telemetry.minFontSize = telemetry.minFontSize === 0 ? sz : Math.min(telemetry.minFontSize, sz);
      }
    };
    const expandBounds = (x1, y1, x2, y2, alpha = 1) => {
      if (alpha < 0.15) return;
      try {
        const tr = ctx.getTransform();
        const pts = [
          new DOMPoint(x1, y1).matrixTransform(tr),
          new DOMPoint(x2, y1).matrixTransform(tr),
          new DOMPoint(x1, y2).matrixTransform(tr),
          new DOMPoint(x2, y2).matrixTransform(tr),
        ];
        const rx1 = Math.round(clamp(Math.min(...pts.map((p) => p.x)), 0, W));
        const ry1 = Math.round(clamp(Math.min(...pts.map((p) => p.y)), 0, H));
        const rx2 = Math.round(clamp(Math.max(...pts.map((p) => p.x)), 0, W));
        const ry2 = Math.round(clamp(Math.max(...pts.map((p) => p.y)), 0, H));
        if (rx2 <= rx1 && ry2 <= ry1) return;
        if (!telemetry.contentBounds) {
          telemetry.contentBounds = { minX: rx1, minY: ry1, maxX: rx2, maxY: ry2 };
        } else {
          telemetry.contentBounds.minX = Math.min(telemetry.contentBounds.minX, rx1);
          telemetry.contentBounds.minY = Math.min(telemetry.contentBounds.minY, ry1);
          telemetry.contentBounds.maxX = Math.max(telemetry.contentBounds.maxX, rx2);
          telemetry.contentBounds.maxY = Math.max(telemetry.contentBounds.maxY, ry2);
        }
      } catch (_) {}
    };
    let calloutSeq = 0;
    const recordBox = (kind, label, x1, y1, x2, y2, alpha = 1, ownerId = null) => {
      if (alpha < 0.15) return;
      telemetry.drawCount += 1;
      try {
        const tr = ctx.getTransform();
        const pts = [
          new DOMPoint(x1, y1).matrixTransform(tr),
          new DOMPoint(x2, y1).matrixTransform(tr),
          new DOMPoint(x1, y2).matrixTransform(tr),
          new DOMPoint(x2, y2).matrixTransform(tr),
        ];
        const rx1 = Math.round(Math.min(...pts.map((p) => p.x)));
        const ry1 = Math.round(Math.min(...pts.map((p) => p.y)));
        const rx2 = Math.round(Math.max(...pts.map((p) => p.x)));
        const ry2 = Math.round(Math.max(...pts.map((p) => p.y)));
        const entry = { kind, label: String(label || "").slice(0, 26), x1: rx1, y1: ry1, x2: rx2, y2: ry2 };
        if (ownerId) entry.ownerId = ownerId;
        if (kind === "text" || kind === "pill") {
          telemetry.textBoxes.push(entry);
        } else if (kind === "wall" || kind === "obstacle" || kind === "blocker" || kind === "callout_box") {
          telemetry.shapeBoxes.push(entry);
        } else if (kind === "card") {
          telemetry.decorBoxes.push(entry);
        }
        if (kind !== "headline") {
          const cx1 = clamp(rx1, 0, W), cy1 = clamp(ry1, 0, H);
          const cx2 = clamp(rx2, 0, W), cy2 = clamp(ry2, 0, H);
          if (!telemetry.contentBounds) {
            telemetry.contentBounds = { minX: cx1, minY: cy1, maxX: cx2, maxY: cy2 };
          } else {
            telemetry.contentBounds.minX = Math.min(telemetry.contentBounds.minX, cx1);
            telemetry.contentBounds.minY = Math.min(telemetry.contentBounds.minY, cy1);
            telemetry.contentBounds.maxX = Math.max(telemetry.contentBounds.maxX, cx2);
            telemetry.contentBounds.maxY = Math.max(telemetry.contentBounds.maxY, cy2);
          }
        }
        const safeBottomLim = Math.round(H * 0.875);
        if (kind !== "headline" && (rx1 < 12 || rx2 > W - 12 || ry2 > safeBottomLim || ry1 < 12)) {
          telemetry.outOfBounds.push({
            kind,
            label: String(label || "").slice(0, 22),
            box: [rx1, ry1, rx2, ry2],
          });
        }
      } catch (_) {}
    };

    const isWide = W > H;
    const zoneHeadline = { top: 0, bottom: Math.round(H * 0.16) };
    const zoneStage = { top: Math.round(H * 0.185), bottom: Math.round(H * 0.725), height: Math.round(H * 0.54) };
    const zoneCallout = { top: Math.round(H * 0.745), bottom: Math.round(H * 0.825), centerY: Math.round(H * 0.785) };
    const zoneSubtitle = { top: Math.round(H * 0.84), bottom: H };
    const M = {
      W,
      H,
      cx: W / 2,
      cy: H / 2,
      isWide,
      zoneHeadline,
      zoneStage,
      zoneCallout,
      zoneSubtitle,
      safeTop: Math.round(H * 0.185),
      stageBottom: Math.round(H * 0.725),
      safeBottom: Math.round(H * 0.83),
      safeLeft: Math.round(W * 0.08),
      safeRight: Math.round(W * 0.92),
      t: localMs,
      dur: Math.max(1, durationMs),
      p: clamp(localMs / Math.max(1, durationMs), 0, 1),
      beats: normBeats,
      activeBeat,
      beat(idx) {
        if (idx >= 0 && idx < normBeats.length) return normBeats[idx];
        const frac = clamp(idx / Math.max(1, normBeats.length), 0, 0.92);
        return { id: `b${idx + 1}`, start: Math.round(durationMs * frac), end: durationMs, dur: Math.max(1, durationMs * (1 - frac)) };
      },
      dark,
      C,
      FONT,
      FONT_NUM,
      _telemetry: telemetry,
      scene: {
        id: scene.id || "",
        title: scene.title || "",
        subtitle: scene.subtitle || "",
        items: Array.isArray(scene.items) ? scene.items : [],
        spec: scene.motion_spec || {},
      },
      clamp,
      lerp,
      norm,
      ease: easeInOutCubic,
      expo: easeOutExpo,
      spring(elapsedMs, presetOrCfg) {
        const cfg = typeof presetOrCfg === "string" ? (SPRING_PRESETS[presetOrCfg] || SPRING_SNAPPY) : presetOrCfg;
        return spring(elapsedMs, cfg);
      },
      shake(hitMs, amp = 7, decayMs = 140) {
        return impactShake(localMs, hitMs, amp, decayMs);
      },
      wave(periodMs = 1400, phase = 0) {
        return 0.5 + 0.5 * Math.sin((localMs / Math.max(50, periodMs)) * Math.PI * 2 + phase);
      },
      counter(from, to, progress, decimals = 0) {
        const val = lerp(Number(from) || 0, Number(to) || 0, clamp(progress, 0, 1));
        return decimals > 0 ? val.toFixed(decimals) : String(Math.round(val));
      },
      bg(color) {
        drawEditorialBackdrop(ctx, W, H, dark, color);
      },
      headline(part1, part2, hOpts) {
        telemetry.usedHeadline = true;
        const [d1, d2] = part2 === undefined ? splitHeadline(part1 || scene.title) : [part1, part2];
        const info = drawHeadline(ctx, W, H, d1, d2, Object.assign({ dark, localMs, part2StartMs: normBeats[0].start + 220 }, hOpts || {}));
        telemetry.headlineGapPx = info ? info.sepGap : 0;
        recordBox("headline", `${d1}${d2}`, W * 0.06, H * 0.06, W * 0.92, H * 0.16, 1);
      },
      roundRect(x, y, w, h, r, fill, stroke, lw = 2) {
        ctx.save();
        roundRect(ctx, x, y, w, h, r);
        if (fill) { ctx.fillStyle = fill; ctx.fill(); }
        if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = lw; ctx.stroke(); }
        ctx.restore();
        telemetry.drawCount += 1;
        expandBounds(x, y, x + w, y + h, ctx.globalAlpha);
      },
      card(x, y, w, h, cOpts) {
        const co = cOpts || {};
        const a = co.alpha !== undefined ? clamp(co.alpha, 0, 1) : 1;
        const radius = co.radius ?? 22;
        ctx.save();
        ctx.globalAlpha = a;
        ctx.shadowColor = dark ? "rgba(0,0,0,0.48)" : "rgba(25, 22, 18, 0.11)";
        ctx.shadowBlur = co.shadowBlur ?? 36;
        ctx.shadowOffsetY = co.shadowY ?? 14;
        roundRect(ctx, x, y, w, h, radius);
        ctx.fillStyle = co.fill || C.surface;
        ctx.fill();
        ctx.shadowColor = "transparent";
        const effectiveStroke = co.stroke === false ? null : (co.stroke || (dark ? "rgba(255,255,255,0.14)" : null));
        if (effectiveStroke) {
          ctx.strokeStyle = effectiveStroke;
          ctx.lineWidth = co.lineWidth ?? 2;
          ctx.stroke();
        }
        if (dark && co.topHighlight !== false && w > 40) {
          ctx.strokeStyle = "rgba(255,255,255,0.14)";
          ctx.lineWidth = 1.25;
          ctx.beginPath();
          ctx.moveTo(x + Math.min(radius, w * 0.25), y + 1);
          ctx.lineTo(x + w - Math.min(radius, w * 0.25), y + 1);
          ctx.stroke();
        }
        ctx.restore();
        recordBox("card", "", x, y, x + w, y + h, a);
      },
      pill(cx, cy, label, pOpts) {
        const po = pOpts || {};
        const txt = String(label || "");
        const reqSize = Number(po.size ?? 24);
        const size = Math.max(20, Number.isFinite(reqSize) ? reqSize : 24);
        const a = po.alpha !== undefined ? clamp(po.alpha, 0, 1) : 1;
        trackFontSize(reqSize, a);
        ctx.save();
        ctx.globalAlpha = a;
        ctx.font = `${po.weight ?? 800} ${size}px ${po.num ? FONT_NUM : FONT}`;
        const padX = po.padX ?? 22;
        const bw = Math.max(po.minW ?? 0, ctx.measureText(txt).width + padX * 2);
        const bh = po.h ?? Math.round(size * 1.75);
        roundRect(ctx, cx - bw / 2, cy - bh / 2, bw, bh, po.radius ?? bh / 2);
        ctx.fillStyle = po.bg || C.accent;
        ctx.fill();
        if (po.stroke) {
          ctx.strokeStyle = po.stroke;
          ctx.lineWidth = po.lineWidth ?? 2.5;
          ctx.stroke();
        }
        ctx.fillStyle = po.color || "#FFFFFF";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(txt, cx, cy + 1);
        ctx.restore();
        recordBox("pill", txt, cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2, a, po.ownerId || null);
        return { w: bw, h: bh };
      },
      text(str, x, y, tOpts) {
        const to = tOpts || {};
        const txt = String(str ?? "");
        const reqSize = Number(to.size ?? 28);
        const size = Math.max(20, Number.isFinite(reqSize) ? reqSize : 28);
        const a = to.alpha !== undefined ? clamp(to.alpha, 0, 1) : 1;
        trackFontSize(reqSize, a);
        const align = to.align || "left";
        const baseline = to.baseline || "middle";
        ctx.save();
        ctx.globalAlpha = a;
        ctx.fillStyle = to.color || C.ink;
        ctx.font = `${to.weight ?? 700} ${size}px ${to.num ? FONT_NUM : FONT}`;
        ctx.textAlign = align;
        ctx.textBaseline = baseline;
        const measuredW = Math.min(to.maxWidth || 9999, ctx.measureText(txt).width);
        if (to.maxWidth) {
          ctx.fillText(txt, x, y, to.maxWidth);
        } else {
          ctx.fillText(txt, x, y);
        }
        ctx.restore();
        const x1 = align === "center" ? x - measuredW / 2 : (align === "right" ? x - measuredW : x);
        const y1 = baseline === "top" ? y : (baseline === "bottom" ? y - size : y - size * 0.52);
        recordBox("text", txt, x1, y1, x1 + measuredW, y1 + size * 1.04, a, to.ownerId || null);
      },
      strikethrough(x, y, width, progress, color, lw = 5) {
        const p = clamp(progress, 0, 1);
        if (p <= 0.005) return;
        ctx.save();
        ctx.strokeStyle = color || C.accent;
        ctx.lineWidth = Math.max(4, lw);
        ctx.lineCap = "round";
        ctx.beginPath();
        ctx.moveTo(x, y);
        ctx.lineTo(x + width * p, y);
        ctx.stroke();
        ctx.restore();
        telemetry.drawCount += 1;
      },
      path(ptsOrFn, progress, pOpts) {
        const po = pOpts || {};
        const p = clamp(progress, 0, 1);
        if (p <= 0.002) return null;
        let evalPt;
        if (typeof ptsOrFn === "function") {
          evalPt = ptsOrFn;
        } else if (Array.isArray(ptsOrFn) && ptsOrFn.length >= 2) {
          const pts = ptsOrFn.map((pt) => (Array.isArray(pt) ? { x: Number(pt[0]) || 0, y: Number(pt[1]) || 0 } : pt));
          evalPt = (u) => {
            const scaled = clamp(u, 0, 1) * (pts.length - 1);
            const i = Math.min(pts.length - 2, Math.floor(scaled));
            const f = scaled - i;
            const p0 = pts[Math.max(0, i - 1)];
            const p1 = pts[i];
            const p2 = pts[i + 1];
            const p3 = pts[Math.min(pts.length - 1, i + 2)];
            const f2 = f * f, f3 = f2 * f;
            return {
              x: 0.5 * ((2 * p1.x) + (-p0.x + p2.x) * f + (2 * p0.x - 5 * p1.x + 4 * p2.x - p3.x) * f2 + (-p0.x + 3 * p1.x - 3 * p2.x + p3.x) * f3),
              y: 0.5 * ((2 * p1.y) + (-p0.y + p2.y) * f + (2 * p0.y - 5 * p1.y + 4 * p2.y - p3.y) * f2 + (-p0.y + 3 * p1.y - 3 * p2.y + p3.y) * f3),
            };
          };
        } else {
          return null;
        }
        const a = po.alpha !== undefined ? clamp(po.alpha, 0, 1) : 1;
        ctx.save();
        if (po.alpha !== undefined) ctx.globalAlpha = a;
        const lineW = Math.max(4, po.width ?? 10);
        const tip = traceContinuousPath(ctx, evalPt, p, po.steps || 80);
        if (po.halo) {
          ctx.strokeStyle = po.haloColor || C.bg;
          ctx.lineWidth = lineW + 14;
          ctx.lineCap = "round";
          ctx.lineJoin = "round";
          ctx.stroke();
        }
        ctx.strokeStyle = po.color || C.accent;
        ctx.lineWidth = lineW;
        ctx.lineCap = "round";
        ctx.lineJoin = "round";
        if (po.dashed) {
          ctx.setLineDash(Array.isArray(po.dashed) ? po.dashed : [14, 10]);
          ctx.lineDashOffset = -(localMs * 0.045);
        }
        ctx.stroke();
        ctx.setLineDash([]);
        if (tip && po.dot) {
          ctx.beginPath();
          ctx.arc(tip.x, tip.y, po.dotRadius ?? 11, 0, Math.PI * 2);
          ctx.fillStyle = po.color || C.accent;
          ctx.fill();
        }
        ctx.restore();
        if (a >= 0.15) {
          let pMinX = Infinity, pMinY = Infinity, pMaxX = -Infinity, pMaxY = -Infinity;
          for (let si = 0; si <= 12; si++) {
            const pt = evalPt((p * si) / 12);
            if (!pt) continue;
            if (pt.x < pMinX) pMinX = pt.x;
            if (pt.y < pMinY) pMinY = pt.y;
            if (pt.x > pMaxX) pMaxX = pt.x;
            if (pt.y > pMaxY) pMaxY = pt.y;
          }
          if (Number.isFinite(pMinX)) {
            const pad = lineW * 0.5;
            expandBounds(pMinX - pad, pMinY - pad, pMaxX + pad, pMaxY + pad, a);
          }
        }
        telemetry.drawCount += 1;
        return tip;
      },
      wall(x, y, w, h, label, alpha = 1) {
        drawLockedWall(ctx, x, y, w, h, alpha, label, dark);
        recordBox("wall", label || "wall", x, y, x + w, y + h, alpha);
      },
      cursor(x, y, scale = 1) {
        drawMouseCursor(ctx, x, y, scale);
        telemetry.drawCount += 1;
      },
      arrow(x, y, angle, scale = 1, color) {
        drawCursorArrow(ctx, x, y, angle, scale, color || C.ink);
        telemetry.drawCount += 1;
      },
      icon(name, cx, cy, size = 56, color) {
        drawToolkitIcon(ctx, name, cx, cy, size, color || C.accent, C.bg);
        telemetry.drawCount += 1;
        expandBounds(cx - size / 2, cy - size / 2, cx + size / 2, cy + size / 2, ctx.globalAlpha);
      },
      ring(cx, cy, r, rOpts) {
        const ro = rOpts || {};
        ctx.save();
        ctx.beginPath();
        ctx.arc(cx, cy, Math.max(1, r), 0, Math.PI * 2);
        if (ro.fill) { ctx.fillStyle = ro.fill; ctx.fill(); }
        if (ro.stroke) { ctx.strokeStyle = ro.stroke; ctx.lineWidth = ro.width ?? 3; ctx.stroke(); }
        ctx.restore();
        telemetry.drawCount += 1;
        expandBounds(cx - r, cy - r, cx + r, cy + r, ctx.globalAlpha);
      },
      // --- High-Level Zero-Overlap Editorial Lego Primitives ---
      boxNode(cx, cy, w, h, bOpts) {
        const bo = bOpts || {};
        const a = bo.alpha !== undefined ? clamp(bo.alpha, 0, 1) : 1;
        if (a <= 0.01) return;
        const accent = bo.accent || C.slate;
        const active = bo.active !== false;
        M.card(cx - w / 2, cy - h / 2, w, h, {
          radius: bo.radius ?? 22,
          fill: bo.fill || C.surface,
          stroke: active ? accent : (dark ? "rgba(255,255,255,0.16)" : "rgba(34,32,30,0.14)"),
          lineWidth: active ? 2.5 : 2,
          alpha: a,
        });
        const iconY = bo.sub ? cy - h * 0.22 : cy - h * 0.16;
        const iconSz = isWide ? Math.min(68, h * 0.34) : Math.min(58, h * 0.30);
        if (bo.icon) M.icon(bo.icon, cx, iconY, iconSz, active ? accent : C.muted);
        if (bo.title) {
          const titleSz = isWide
            ? Math.round(clamp(h * 0.18, 28, 36))
            : Math.round(clamp(h * 0.17, 23, 32));
          M.text(bo.title, cx, bo.sub ? cy + h * 0.08 : cy + h * 0.22, {
            size: titleSz,
            weight: 800,
            color: C.ink,
            align: "center",
            maxWidth: w - 32,
            alpha: a,
          });
        }
        if (bo.sub) {
          const subSz = isWide
            ? Math.round(clamp(h * 0.13, 22, 26))
            : Math.round(clamp(h * 0.125, 20, 24));
          M.text(bo.sub, cx, cy + h * 0.34, {
            size: subSz,
            weight: 600,
            color: bo.subColor || C.muted,
            align: "center",
            maxWidth: w - 32,
            alpha: a,
          });
        }
      },
      pipe(x, y, w, h, pOpts) {
        const po = pOpts || {};
        const a = po.alpha !== undefined ? clamp(po.alpha, 0, 1) : 1;
        if (a <= 0.01) return;
        ctx.save();
        ctx.globalAlpha = a;
        M.roundRect(
          x,
          y,
          w,
          h,
          Math.min(26, h / 2),
          dark ? PALETTE.darkSurface : "rgba(46,93,120,0.09)",
          dark ? "rgba(255,255,255,0.22)" : "rgba(46,93,120,0.28)",
          2
        );
        if (po.capTicks) {
          ctx.strokeStyle = dark ? "rgba(255,255,255,0.10)" : "rgba(34,32,30,0.08)";
          ctx.lineWidth = 2;
          for (let i = 1; i < 10; i++) {
            const tx = x + (w * i) / 10;
            ctx.beginPath(); ctx.moveTo(tx, y + 10); ctx.lineTo(tx, y + h - 10); ctx.stroke();
          }
        }
        const count = clamp(Number(po.pulseCount ?? 1), 1, 8);
        const speed = Math.max(400, Number(po.pulseSpeedMs ?? 1500));
        const pCol = po.pulseColor || C.slate;
        for (let k = 0; k < count; k++) {
          const u = ((localMs / speed) + k / count) % 1;
          const dx = lerp(x + 26, x + w - 26, u);
          const dy = y + h / 2;
          M.ring(dx, dy, Math.min(20, h * 0.25), { fill: pCol === C.accent ? "rgba(224,99,80,0.24)" : "rgba(107,176,214,0.24)" });
          M.ring(dx, dy, Math.max(7, Math.min(10, h * 0.13)), { fill: pCol });
        }
        ctx.restore();
        recordBox("card", po.label || "pipe", x, y, x + w, y + h, a);
        if (po.label) {
          M.text(po.label, x + 16, y - 26, { size: isWide ? 24 : 22, weight: 700, color: C.muted, alpha: a });
        }
      },
      grid(items, gOpts) {
        const go = gOpts || {};
        const arr = Array.isArray(items) ? items : [];
        if (!arr.length) return;
        const cols = clamp(Number(go.cols || Math.min(arr.length, 3)), 1, 4);
        const rows = Math.ceil(arr.length / cols);
        const gx = go.x ?? M.safeLeft;
        const gy = go.y ?? (M.safeTop + 20);
        const gw = go.w ?? (M.safeRight - M.safeLeft);
        const maxAvailH = Math.max(160, M.stageBottom - gy - 10);
        const gh = Math.min(maxAvailH, go.h ?? Math.min(maxAvailH, rows * (isWide ? 220 : 190)));
        const gap = go.gap ?? (isWide ? 26 : 22);
        const cw = (gw - gap * (cols - 1)) / cols;
        const ch = (gh - gap * (rows - 1)) / rows;
        const baseStart = go.startMs ?? normBeats[0].start;
        const stagger = go.staggerMs ?? 220;
        const checkStart = go.checkStartMs ?? null;
        arr.forEach((it, i) => {
          const r = Math.floor(i / cols), c = i % cols;
          const x = gx + c * (cw + gap), y = gy + r * (ch + gap);
          const pop = clamp(spring(localMs - (baseStart + i * stagger), SPRING_BOUNCY), 0, 1);
          if (pop <= 0.01) return;
          const ck = checkStart !== null ? clamp(spring(localMs - (checkStart + i * 160), SPRING_BOUNCY), 0, 1) : 0;
          const title = typeof it === "string" ? it : String(it.title || it.name || "");
          const sub = typeof it === "object" ? String(it.sub || it.detail || "") : "";
          const badge = typeof it === "object" ? String(it.badge || "") : "";
          const cardY = y + (1 - pop) * 18;
          M.card(x, cardY, cw, ch, {
            radius: 20,
            fill: C.surface,
            stroke: ck > 0.35 ? C.green : (go.stroke || (dark ? "rgba(255,255,255,0.14)" : "rgba(34,32,30,0.12)")),
            alpha: pop,
          });
          const titleSz = isWide ? Math.round(clamp(ch * 0.20, 28, 34)) : Math.round(clamp(ch * 0.20, 24, 30));
          const subSz = isWide ? Math.round(clamp(ch * 0.14, 22, 26)) : Math.round(clamp(ch * 0.14, 20, 23));
          M.text(title, x + 24, cardY + ch * (badge ? 0.28 : 0.34), { size: titleSz, weight: 800, color: C.ink, maxWidth: cw - 48, alpha: pop });
          if (sub) {
            M.text(sub, x + 24, cardY + ch * (badge ? 0.54 : 0.65), { size: subSz, weight: 600, color: C.muted, maxWidth: cw - 48, alpha: pop });
          }
          if (badge && ck > 0.2) {
            M.pill(x + cw / 2, cardY + ch - 28, badge, { bg: "rgba(46,125,91,0.16)", color: C.green, size: 20, h: 34, padX: 16, alpha: ck });
          }
        });
      },
      docCard(x, y, w, h, dOpts) {
        const d = dOpts || {};
        const a = d.alpha !== undefined ? clamp(d.alpha, 0, 1) : 1;
        if (a <= 0.01) return;
        M.card(x, y, w, h, { radius: 24, fill: C.surface, alpha: a });
        const pad = 42;
        if (d.header) M.text(d.header, x + pad, y + 48, { size: isWide ? 28 : 24, weight: 800, color: C.ink, alpha: a });
        if (d.meta) M.text(d.meta, x + w - pad, y + 48, { size: 22, weight: 600, color: C.muted, align: "right", alpha: a });
        ctx.save();
        ctx.globalAlpha = a * 0.16;
        ctx.strokeStyle = C.ink;
        ctx.lineWidth = 2;
        ctx.beginPath(); ctx.moveTo(x + pad, y + 86); ctx.lineTo(x + w - pad, y + 86); ctx.stroke();
        ctx.restore();
        if (d.quote) {
          M.text(d.quote, x + pad, y + 150, { size: isWide ? 34 : 30, weight: 700, color: C.ink, maxWidth: w - pad * 2, alpha: a });
        }
        if (d.stampWord) {
          const sp = clamp(spring(localMs - (d.stampMs ?? normBeats[0].start + 500), SPRING_BOUNCY), 0, 1);
          if (sp > 0.02) {
            M.pill(x + pad + 150, y + 226, d.stampWord, { bg: C.accent, color: "#FFFFFF", size: 26, h: 52, alpha: a * sp });
          }
        }
        if (d.summary) {
          const sm = clamp(spring(localMs - (d.summaryMs ?? normBeats[1]?.start ?? normBeats[0].start + 1200), SPRING_LIQUID), 0, 1);
          if (sm > 0.02) {
            M.roundRect(x + pad, y + h - 108, w - pad * 2, 74, 12, C.accentTint);
            M.text(d.summary, x + w / 2, y + h - 71, { size: isWide ? 28 : 25, weight: 800, color: C.accent, align: "center", maxWidth: w - pad * 2 - 24, alpha: a * sm });
          }
        }
      },
      callout(y, label, cOpts) {
        const co = cOpts || {};
        const a = co.alpha !== undefined ? clamp(co.alpha, 0, 1) : 1;
        if (a <= 0.01) return;
        const padX = Math.round(W * 0.08);
        const bw = W - padX * 2;
        const zoneCH = Math.max(48, zoneCallout.bottom - zoneCallout.top);
        const reqH = co.h ?? (isWide ? 78 : 82);
        const bh = Math.min(reqH, zoneCH);
        const minCy = zoneCallout.top + bh / 2;
        const maxCy = zoneCallout.bottom - bh / 2;
        const rawY = (y === null || y === undefined || !Number.isFinite(Number(y))) ? zoneCallout.centerY : Number(y);
        const cy = clamp(rawY, minCy, maxCy);
        const ownerId = `callout_${++calloutSeq}`;
        M.roundRect(padX, cy - bh / 2, bw, bh, 18, co.bg || C.accentTint, co.stroke || C.accent, 2.5);
        recordBox("callout_box", label || "callout", padX, cy - bh / 2, padX + bw, cy + bh / 2, a, ownerId);
        M.text(label, W / 2, cy + 1, {
          size: co.size ?? (isWide ? 28 : 25),
          weight: 800,
          color: co.color || C.accent,
          align: "center",
          maxWidth: bw - 48,
          alpha: a,
          ownerId,
        });
      },
      // --- 3 High-Impact Stormzhang/Vox Editorial Primitives ---
      heroStat(cx, cy, valueStr, unitStr, captionStr, hOpts) {
        const ho = hOpts || {};
        const a = ho.alpha !== undefined ? clamp(ho.alpha, 0, 1) : 1;
        if (a <= 0.01) return;
        const accent = ho.accent || C.accent;
        const cardW = Math.round(ho.w ?? (isWide ? clamp(W * 0.40, 560, 780) : clamp(W * 0.82, 640, 880)));
        const cardH = Math.round(ho.h ?? (isWide ? clamp(H * 0.46, 380, 490) : clamp(H * 0.30, 360, 440)));
        const left = cx - cardW / 2;
        const top = cy - cardH / 2;

        if (ho.card !== false) {
          M.card(left, top, cardW, cardH, {
            radius: ho.radius ?? 26,
            fill: ho.bg || C.surface,
            stroke: ho.stroke || (dark ? "rgba(255,255,255,0.16)" : "rgba(34,32,30,0.10)"),
            alpha: a,
          });
          // Top editorial accent bar + soft radial metric glow
          ctx.save();
          ctx.globalAlpha = a;
          roundRect(ctx, left + 28, top + 12, cardW - 56, 7, 4);
          ctx.fillStyle = accent;
          ctx.fill();
          const glow = ctx.createRadialGradient(cx, cy - cardH * 0.10, 10, cx, cy - cardH * 0.10, cardW * 0.36);
          glow.addColorStop(0, dark ? "rgba(224,99,80,0.14)" : "rgba(168,68,53,0.09)");
          glow.addColorStop(1, "rgba(0,0,0,0)");
          ctx.fillStyle = glow;
          ctx.fillRect(left + 8, top + 20, cardW - 16, cardH - 28);
          ctx.restore();
        }

        if (ho.badge) {
          M.pill(cx, top + 58, String(ho.badge), {
            bg: C.accentTint,
            color: accent,
            size: 22,
            h: 38,
            padX: 18,
            alpha: a,
          });
        }

        const valTxt = String(valueStr ?? "");
        const unitTxt = String(unitStr ?? "").trim();
        let numSize = Math.round(ho.size ?? (isWide ? 118 : 108));
        const unitSize = isWide ? 28 : 26;
        const unitPadX = 18;
        const unitGap = 20;

        ctx.save();
        ctx.font = `900 ${numSize}px ${FONT_NUM}`;
        let valW = ctx.measureText(valTxt).width;
        ctx.font = `800 ${unitSize}px ${FONT}`;
        const unitW = unitTxt ? ctx.measureText(unitTxt).width + unitPadX * 2 : 0;
        const maxNumSpan = cardW - 76 - (unitTxt ? unitW + unitGap : 0);
        if (valW > maxNumSpan && valW > 1) {
          numSize = Math.max(64, Math.floor((numSize * maxNumSpan) / valW));
          ctx.font = `900 ${numSize}px ${FONT_NUM}`;
          valW = Math.min(maxNumSpan, ctx.measureText(valTxt).width);
        }
        ctx.restore();

        const numY = ho.badge ? (cy - cardH * 0.04) : (cy - cardH * 0.12);
        const totalW = valW + (unitTxt ? unitGap + unitW : 0);
        const valX = cx - totalW / 2 + valW / 2;
        M.text(valTxt, valX, numY, {
          size: numSize,
          weight: 900,
          color: ho.color || accent,
          align: "center",
          num: true,
          maxWidth: maxNumSpan + 8,
          alpha: a,
        });
        if (unitTxt) {
          const unitX = cx - totalW / 2 + valW + unitGap + unitW / 2;
          M.pill(unitX, numY + numSize * 0.08, unitTxt, {
            bg: C.accentTint,
            color: accent,
            size: unitSize,
            h: isWide ? 48 : 44,
            padX: unitPadX,
            alpha: a,
          });
        }

        // Accent divider bar
        const divY = numY + numSize * 0.52 + 10;
        const divW = Math.min(130, cardW * 0.26);
        ctx.save();
        ctx.globalAlpha = a * 0.85;
        roundRect(ctx, cx - divW / 2, divY, divW, 5, 3);
        ctx.fillStyle = accent;
        ctx.fill();
        ctx.restore();

        if (captionStr) {
          const capY = Math.min(top + cardH - (ho.sub ? 78 : 42), divY + 38);
          M.text(String(captionStr), cx, capY, {
            size: isWide ? 30 : 28,
            weight: 800,
            color: C.ink,
            align: "center",
            maxWidth: cardW - 64,
            alpha: a,
          });
          if (ho.sub) {
            M.text(String(ho.sub), cx, capY + 42, {
              size: isWide ? 23 : 22,
              weight: 600,
              color: C.muted,
              align: "center",
              maxWidth: cardW - 64,
              alpha: a,
            });
          }
        }
      },
      flowBand(steps, fOpts) {
        const fo = fOpts || {};
        const arr = (Array.isArray(steps) ? steps : []).slice(0, 5);
        if (!arr.length) return;
        const baseA = fo.alpha !== undefined ? clamp(fo.alpha, 0, 1) : 1;
        if (baseA <= 0.01) return;

        const n = arr.length;
        const bx = fo.x ?? M.safeLeft;
        const bw = fo.w ?? (M.safeRight - M.safeLeft);
        const stageH = Math.max(200, M.stageBottom - M.safeTop);
        const hasReturn = Boolean(fo.returnLabel);
        const returnReserve = hasReturn ? 88 : 12;
        const availCardH = Math.max(180, stageH - returnReserve);
        const defaultBh = Math.round(stageH * (hasReturn ? (isWide ? 0.68 : 0.72) : 0.74));
        const by = Math.round(fo.y ?? (M.safeTop + Math.max(8, (availCardH - Math.min(fo.h ?? defaultBh, availCardH)) * (hasReturn ? 0.40 : 0.46))));
        const maxCardH = Math.max(160, M.stageBottom - by - returnReserve);
        const bh = Math.min(maxCardH, Math.round(fo.h ?? defaultBh));

        const startMs = fo.startMs ?? normBeats[0].start;
        const staggerMs = fo.staggerMs ?? 260;
        let autoActive = 0;
        for (let i = 0; i < n; i++) {
          if (localMs >= startMs + i * staggerMs) autoActive = i;
        }

        const singleRow = isWide || n <= 3;
        const rects = [];
        if (singleRow) {
          const arrowGap = fo.gap ?? Math.round(clamp(bw * 0.044, 44, 72));
          const cardW = (bw - arrowGap * (n - 1)) / n;
          const cardH = bh;
          for (let i = 0; i < n; i++) {
            rects.push({
              x: bx + i * (cardW + arrowGap),
              y: by,
              w: cardW,
              h: cardH,
              row: 0,
            });
          }
        } else {
          const topCols = Math.ceil(n / 2);
          const botCols = n - topCols;
          const colGap = fo.gap ?? 44;
          const rowGap = 54;
          const cardW = (bw - colGap * (topCols - 1)) / topCols;
          const cardH = (bh - rowGap) / 2;
          for (let i = 0; i < n; i++) {
            const row = i < topCols ? 0 : 1;
            const col = row === 0 ? i : (i - topCols);
            const rowCount = row === 0 ? topCols : botCols;
            const rowW = rowCount * cardW + (rowCount - 1) * colGap;
            const rowX0 = bx + (bw - rowW) / 2;
            rects.push({
              x: rowX0 + col * (cardW + colGap),
              y: by + row * (cardH + rowGap),
              w: cardW,
              h: cardH,
              row,
            });
          }
        }

        // Draw animated thick directional arrows between consecutive cards first (clean z-order)
        for (let i = 0; i < n - 1; i++) {
          const rA = rects[i], rB = rects[i + 1];
          const arrowStart = startMs + (i + 1) * staggerMs - 140;
          const ap = clamp(spring(localMs - arrowStart, SPRING_LIQUID), 0, 1) * baseA;
          if (ap <= 0.02) continue;
          const col = i === n - 2 ? C.accent : C.slate;
          if (rA.row === rB.row) {
            const x1 = rA.x + rA.w + 8;
            const x2 = rB.x - 10;
            const ay = rA.y + rA.h * 0.5;
            const curX = lerp(x1, x2, ap);
            ctx.save();
            ctx.globalAlpha = ap;
            ctx.strokeStyle = col;
            ctx.lineWidth = 7;
            ctx.lineCap = "round";
            ctx.beginPath();
            ctx.moveTo(x1, ay);
            ctx.lineTo(curX, ay);
            ctx.stroke();
            if (ap > 0.65) {
              ctx.fillStyle = col;
              ctx.beginPath();
              ctx.moveTo(curX + 4, ay);
              ctx.lineTo(curX - 12, ay - 10);
              ctx.lineTo(curX - 12, ay + 10);
              ctx.closePath();
              ctx.fill();
              // Flowing data pulse dot
              const u = ((localMs / 1100) + i * 0.25) % 1;
              const px = lerp(x1 + 4, x2 - 8, u);
              ctx.beginPath();
              ctx.arc(px, ay, 9, 0, Math.PI * 2);
              ctx.fillStyle = col === C.accent ? "rgba(224,99,80,0.32)" : "rgba(107,176,214,0.32)";
              ctx.fill();
              ctx.beginPath();
              ctx.arc(px, ay, 4.8, 0, Math.PI * 2);
              ctx.fillStyle = col;
              ctx.fill();
            }
            ctx.restore();
          } else {
            // Row transition connector (vertical S-bend between row 0 and row 1)
            const x1 = rA.x + rA.w * 0.5, y1 = rA.y + rA.h + 6;
            const x2 = rB.x + rB.w * 0.5, y2 = rB.y - 8;
            const midY = (y1 + y2) * 0.5;
            M.path([[x1, y1], [x1, midY], [x2, midY], [x2, y2]], ap, { color: col, width: 6, dot: true, alpha: ap });
          }
        }

        // Draw cards
        arr.forEach((step, i) => {
          const r = rects[i];
          const pop = clamp(spring(localMs - (startMs + i * staggerMs), SPRING_BOUNCY), 0, 1);
          const a = pop * baseA;
          if (a <= 0.01) return;
          const isActive = step.active !== undefined ? Boolean(step.active) : (fo.activeIdx !== undefined ? i === fo.activeIdx : i === autoActive);
          const acc = step.accent || (i === n - 1 ? C.accent : C.slate);
          const yOff = (1 - pop) * 18;
          const cyCard = r.y + yOff;
          const cxCard = r.x + r.w * 0.5;

          M.card(r.x, cyCard, r.w, r.h, {
            radius: 22,
            fill: C.surface,
            stroke: isActive ? acc : (dark ? "rgba(255,255,255,0.14)" : "rgba(34,32,30,0.12)"),
            lineWidth: isActive ? 3 : 2,
            alpha: a,
          });
          // Top accent bar
          ctx.save();
          ctx.globalAlpha = a;
          roundRect(ctx, r.x + 20, cyCard + 10, r.w - 40, 6, 3);
          ctx.fillStyle = acc;
          ctx.fill();
          ctx.restore();

          // Step badge pill
          const badgeTxt = String(step.badge || String(i + 1).padStart(2, "0"));
          M.pill(r.x + 52, cyCard + 48, badgeTxt, {
            bg: isActive ? acc : C.accentTint,
            color: isActive ? "#FFFFFF" : acc,
            size: 20,
            h: 34,
            padX: 14,
            num: true,
            alpha: a,
          });

          // Icon medallion
          const hasSub = Boolean(step.sub);
          const iconY = cyCard + r.h * (hasSub ? 0.40 : 0.44);
          const iconSz = Math.round(clamp(Math.min(r.w, r.h) * 0.23, 44, 66));
          ctx.save();
          ctx.globalAlpha = a * (isActive ? 0.16 : 0.08);
          ctx.fillStyle = acc;
          ctx.beginPath();
          ctx.arc(cxCard, iconY, iconSz * 0.72, 0, Math.PI * 2);
          ctx.fill();
          ctx.restore();
          M.icon(step.icon || "chip", cxCard, iconY, iconSz, isActive ? acc : C.ink);

          // Title & subtext
          const titleSz = Math.round(clamp(r.h * (singleRow && isWide ? 0.088 : 0.11), 24, 34));
          const subSz = Math.round(clamp(r.h * (singleRow && isWide ? 0.064 : 0.084), 21, 25));
          M.text(String(step.title || ""), cxCard, cyCard + r.h * (hasSub ? 0.68 : 0.75), {
            size: titleSz,
            weight: 800,
            color: C.ink,
            align: "center",
            maxWidth: r.w - 36,
            alpha: a,
          });
          if (hasSub) {
            M.text(String(step.sub), cxCard, cyCard + r.h * 0.84, {
              size: subSz,
              weight: 600,
              color: C.muted,
              align: "center",
              maxWidth: r.w - 36,
              alpha: a,
            });
          }
        });

        // Optional bottom return arc (always clamped inside M.stageBottom so it never intrudes into Zone C!)
        if (hasReturn && n >= 2) {
          const retStart = fo.returnStartMs ?? (startMs + n * staggerMs + 120);
          const retP = clamp(spring(localMs - retStart, SPRING_LIQUID), 0, 1) * baseA;
          if (retP > 0.02) {
            const rFirst = rects[0];
            const rLast = rects[n - 1];
            const sx = rLast.x + rLast.w * 0.5;
            const sy = rLast.y + rLast.h + 10;
            const ex = rFirst.x + rFirst.w * 0.5;
            const ey = rFirst.y + rFirst.h + 10;
            const arcY = Math.min(M.stageBottom - 24, Math.max(sy, ey) + 58);
            const evalArc = (u) => {
              const x = lerp(sx, ex, u);
              const arch = Math.sin(u * Math.PI);
              return { x, y: lerp(sy, ey, u) + arch * (arcY - Math.max(sy, ey)) };
            };
            M.path(evalArc, retP, { color: C.accent, width: 6, dashed: [14, 10], dot: true, alpha: retP });
            if (retP > 0.35) {
              M.pill((sx + ex) * 0.5, arcY, String(fo.returnLabel), {
                bg: C.accent,
                color: "#FFFFFF",
                size: 22,
                h: 42,
                padX: 22,
                alpha: retP,
              });
            }
          }
        }
      },
      splitStage(leftCfg, rightCfg, sOpts) {
        const so = sOpts || {};
        const baseA = so.alpha !== undefined ? clamp(so.alpha, 0, 1) : 1;
        if (baseA <= 0.01) return;

        const sx = so.x ?? M.safeLeft;
        const sw = so.w ?? (M.safeRight - M.safeLeft);
        const stageH = Math.max(240, M.stageBottom - M.safeTop);
        const sy = so.y ?? (M.safeTop + 12);
        const maxH = Math.max(240, M.stageBottom - sy - 8);
        const sh = Math.min(maxH, Math.round(so.h ?? stageH * (isWide ? 0.94 : 0.96)));
        const hasCenter = Boolean(so.centerLabel || so.centerIcon);

        let leftRect, rightRect;
        if (isWide) {
          const gap = so.gap ?? (hasCenter ? 104 : 44);
          const pw = (sw - gap) / 2;
          leftRect = { x: sx, y: sy, w: pw, h: sh };
          rightRect = { x: sx + pw + gap, y: sy, w: pw, h: sh };
        } else {
          const gap = so.gap ?? (hasCenter ? 56 : 28);
          const ph = (sh - gap) / 2;
          leftRect = { x: sx, y: sy, w: sw, h: ph };
          rightRect = { x: sx, y: sy + ph + gap, w: sw, h: ph };
        }

        const lStart = so.leftStartMs ?? normBeats[0].start;
        const rStart = so.rightStartMs ?? (normBeats[1]?.start ?? (lStart + 360));
        const cStart = so.centerStartMs ?? (rStart + 200);

        const drawPanel = (cfg, rect, startMs, defaultAccent) => {
          const c = cfg || {};
          const pop = clamp(spring(localMs - startMs, SPRING_LIQUID), 0, 1);
          const a = pop * baseA;
          if (a <= 0.01) return;
          const acc = c.accent || defaultAccent;
          const py = rect.y + (1 - pop) * 18;
          const px = rect.x, pw = rect.w, ph = rect.h;
          const pad = isWide ? 34 : 28;

          M.card(px, py, pw, ph, {
            radius: 24,
            fill: c.bg || C.surface,
            stroke: c.stroke || (dark ? "rgba(255,255,255,0.16)" : "rgba(34,32,30,0.12)"),
            lineWidth: 2.5,
            alpha: a,
          });
          // Top accent stripe
          ctx.save();
          ctx.globalAlpha = a;
          roundRect(ctx, px + 24, py + 12, pw - 48, 7, 4);
          ctx.fillStyle = acc;
          ctx.fill();
          ctx.restore();

          // Header row
          const headerY = py + 54;
          let badgeW = 0;
          if (c.badge) {
            ctx.save();
            ctx.font = `800 20px ${FONT}`;
            badgeW = ctx.measureText(String(c.badge)).width + 32;
            ctx.restore();
            M.pill(px + pw - pad - badgeW / 2, headerY, String(c.badge), {
              bg: C.accentTint,
              color: acc,
              size: 20,
              h: 36,
              padX: 16,
              alpha: a,
            });
          }
          let titleX = px + pad;
          if (c.icon) {
            M.icon(c.icon, px + pad + 20, headerY, 40, acc);
            titleX = px + pad + 54;
          }
          if (c.title) {
            const titleMaxW = Math.max(120, pw - (titleX - px) - pad - (badgeW ? badgeW + 18 : 0));
            M.text(String(c.title), titleX, headerY, {
              size: isWide ? 32 : 28,
              weight: 800,
              color: C.ink,
              maxWidth: titleMaxW,
              alpha: a,
            });
          }

          // Header divider
          const divY = py + 92;
          ctx.save();
          ctx.globalAlpha = a * 0.14;
          ctx.strokeStyle = C.ink;
          ctx.lineWidth = 2;
          ctx.beginPath();
          ctx.moveTo(px + pad, divY);
          ctx.lineTo(px + pw - pad, divY);
          ctx.stroke();
          ctx.restore();

          let cursorY = divY + 20;
          const footerH = c.footer ? 58 : 16;
          const bodyBot = py + ph - footerH;

          // Optional big metric block
          if (c.metric) {
            const metSz = isWide ? 66 : 52;
            const metY = cursorY + metSz * 0.56;
            M.text(String(c.metric), px + pw / 2, metY, {
              size: metSz,
              weight: 900,
              color: acc,
              align: "center",
              num: true,
              maxWidth: pw - pad * 2,
              alpha: a,
            });
            cursorY = metY + metSz * 0.54;
            if (c.metricSub) {
              M.text(String(c.metricSub), px + pw / 2, cursorY + 14, {
                size: 22,
                weight: 600,
                color: C.muted,
                align: "center",
                maxWidth: pw - pad * 2,
                alpha: a,
              });
              cursorY += 40;
            } else {
              cursorY += 16;
            }
          }

          // Bullet items list (guaranteed zero overlap!)
          const list = Array.isArray(c.items) ? c.items.slice(0, 4) : [];
          if (list.length && bodyBot - cursorY >= 52) {
            const rowGap = isWide ? 14 : 10;
            const availH = bodyBot - cursorY;
            const rowH = Math.min(isWide ? 96 : 74, (availH - rowGap * (list.length - 1)) / list.length);
            const totalListH = rowH * list.length + rowGap * (list.length - 1);
            const startY = cursorY + Math.max(0, (availH - totalListH) * 0.35);
            list.forEach((it, idx) => {
              const ry = startY + idx * (rowH + rowGap);
              const title = typeof it === "string" ? it : String(it.title || it.label || "");
              const sub = typeof it === "object" ? String(it.sub || it.detail || "") : "";
              const metric = typeof it === "object" ? String(it.metric || it.value || "") : "";
              const rowFill = dark ? "rgba(255,255,255,0.05)" : "rgba(34,32,30,0.04)";
              M.roundRect(px + pad, ry, pw - pad * 2, rowH, 14, rowFill);
              // Accent dot
              ctx.save();
              ctx.globalAlpha = a;
              ctx.fillStyle = acc;
              ctx.beginPath();
              ctx.arc(px + pad + 20, ry + rowH * 0.5, 6, 0, Math.PI * 2);
              ctx.fill();
              ctx.restore();

              const showSubBelow = Boolean(sub && rowH >= 74);
              const rightMetricW = metric ? Math.min(180, pw * 0.28) : 0;
              const textMaxW = pw - pad * 2 - 48 - (rightMetricW ? rightMetricW + 14 : 0);
              M.text(title, px + pad + 38, ry + rowH * (showSubBelow ? 0.35 : 0.5), {
                size: isWide ? 25 : 23,
                weight: 700,
                color: C.ink,
                maxWidth: textMaxW,
                alpha: a,
              });
              if (showSubBelow) {
                M.text(sub, px + pad + 38, ry + rowH * 0.72, {
                  size: 21,
                  weight: 500,
                  color: C.muted,
                  maxWidth: textMaxW,
                  alpha: a,
                });
              }
              if (metric) {
                M.text(metric, px + pw - pad - 14, ry + rowH * 0.5, {
                  size: isWide ? 24 : 22,
                  weight: 800,
                  color: acc,
                  align: "right",
                  num: true,
                  maxWidth: rightMetricW,
                  alpha: a,
                });
              }
            });
          }

          if (c.footer) {
            M.text(String(c.footer), px + pw / 2, py + ph - 32, {
              size: 22,
              weight: 700,
              color: acc,
              align: "center",
              maxWidth: pw - pad * 2,
              alpha: a,
            });
          }
        };

        drawPanel(leftCfg, leftRect, lStart, C.slate);
        drawPanel(rightCfg, rightRect, rStart, C.accent);

        if (hasCenter) {
          const cp = clamp(spring(localMs - cStart, SPRING_BOUNCY), 0, 1) * baseA;
          if (cp > 0.02) {
            const ccx = sx + sw / 2;
            const ccy = sy + sh / 2;
            if (so.centerLabel) {
              M.pill(ccx, ccy, String(so.centerLabel), {
                bg: C.accent,
                color: "#FFFFFF",
                size: 24,
                h: 52,
                padX: 22,
                stroke: C.bg,
                lineWidth: 4,
                alpha: cp,
              });
            } else if (so.centerIcon) {
              M.ring(ccx, ccy, 34, { fill: C.accent, stroke: C.bg, width: 4 });
              M.icon(so.centerIcon, ccx, ccy, 34, "#FFFFFF");
            }
          }
        }
      },
    };
    return M;
  }

  function renderCodeMotion(ctx, opts) {
    global.__lastMotionError = null;
    global.__motionTelemetry = null;
    const rawCode = String(opts.scene?.motion_code || "").trim();
    if (!rawCode) {
      global.__lastMotionError = "empty_motion_code";
      renderMetaphor(ctx, opts);
      return;
    }
    const compiled = compileSafeMotionFn(rawCode);
    if (!compiled.fn) {
      global.__lastMotionError = compiled.error || "compile_failed";
      renderMetaphor(ctx, opts);
      return;
    }
    const M = buildMotionToolkit(ctx, opts);
    // Pre-fill canvas cleanly so partial code never leaves transparent artifacts
    M.bg();
    ctx.save();
    try {
      compiled.fn(
        ctx,
        M,
        undefined,
        undefined,
        undefined,
        undefined,
        undefined,
        undefined,
        undefined,
        undefined,
        undefined,
        undefined,
        undefined,
        undefined
      );
    } catch (err) {
      ctx.restore();
      global.__lastMotionError = `runtime_error:${err && err.message ? err.message : String(err)}`;
      renderMetaphor(ctx, opts);
      return;
    }
    ctx.restore();
    global.__motionTelemetry = M._telemetry;
  }

  function render(ctx, params) {
    const scene = params.scene || {};
    const template = scene.template || "motion_metaphor";
    const dark = resolveIsDark(scene, params.theme);
    const opts = {
      width: params.width || 1080,
      height: params.height || 1440,
      scene,
      beats: params.beats || [],
      durationMs: params.durationMs || 4000,
      localMs: params.localMs || 0,
      theme: params.theme || "editorial-motion",
      dark,
    };

    if (template === "code_motion") {
      renderCodeMotion(ctx, opts);
    } else if (template === "motion_ui_card") {
      renderUICard(ctx, opts);
    } else if (template === "motion_matrix") {
      renderMatrix(ctx, opts);
    } else if (template === "motion_trend") {
      renderTrend(ctx, opts);
    } else {
      renderMetaphor(ctx, opts);
    }
    return { dark };
  }

  global.MotionEngine = {
    spring,
    impactShake,
    resolveIsDark,
    compileSafeMotionFn,
    deriveBridgeNodes,
    render,
  };
})(typeof window !== "undefined" ? window : globalThis);
