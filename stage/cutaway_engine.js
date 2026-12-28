/*
 * Offline deterministic 3D studio cutaway renderer (window.CutawayEngine).
 *
 * - 100% pure function of (ctx, width, height, view, scene, localMs): no requestAnimationFrame,
 *   no timers, no Math.random, no network, no eval, no innerHTML.
 * - Painter's-algorithm 3D perspective projection with directional key light, cool/warm rim light,
 *   translucent glass cutaway shells and additive glowing particle streams.
 * - Physical dual-colour semantics are locked: cold = ice cyan (#38BDF8 -> #67E8F9),
 *   hot = amber orange (#FB923C -> #F97316), neutral metal / copper / glass otherwise.
 */
(() => {
  "use strict";

  const TAU = Math.PI * 2;
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const lerp = (a, b, t) => a + (b - a) * t;
  const fract = (x) => x - Math.floor(x);
  const easeOutCubic = (x) => 1 - Math.pow(1 - clamp(x, 0, 1), 3);
  const easeInOutCubic = (x) => {
    const t = clamp(x, 0, 1);
    return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
  };
  const smoothstep = (e0, e1, x) => {
    const t = clamp((x - e0) / Math.max(1e-6, e1 - e0), 0, 1);
    return t * t * (3 - 2 * t);
  };
  const hash1 = (n) => fract(Math.sin(n * 12.9898 + 78.233) * 43758.5453);
  const num = (v, fb, lo, hi) => {
    const n = Number(v);
    return clamp(Number.isFinite(n) ? n : fb, lo, hi);
  };

  const COL = {
    cold: [56, 189, 248],
    coldHi: [103, 232, 249],
    hot: [251, 146, 60],
    hotHi: [249, 115, 22],
    metal: [148, 163, 184],
    metalHi: [226, 232, 240],
    copper: [217, 119, 6],
    copperHi: [245, 158, 11],
    shellWhite: [232, 237, 244],
    glass: [176, 204, 230],
    rimCool: [125, 211, 252],
    rimWarm: [253, 186, 116],
    signal: [226, 232, 240],
    white: [248, 250, 252],
    insulation: [58, 68, 84],
  };
  const ROLE_COLORS = {
    cold: COL.cold,
    hot: COL.hot,
    metal: COL.metal,
    glass: COL.glass,
    signal: COL.signal,
    copper: COL.copper,
  };
  const LIGHT = (() => {
    const v = [-0.45, 0.78, 0.52];
    const l = Math.hypot(v[0], v[1], v[2]);
    return [v[0] / l, v[1] / l, v[2] / l];
  })();

  const rgba = (c, a) => `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${clamp(a, 0, 1).toFixed(3)})`;
  const mixc = (a, b, t) => [lerp(a[0], b[0], t), lerp(a[1], b[1], t), lerp(a[2], b[2], t)];
  const scalec = (c, k) => [clamp(c[0] * k, 0, 255), clamp(c[1] * k, 0, 255), clamp(c[2] * k, 0, 255)];

  const AC_STAGE_NAMES = ["开头钩子", "外壳剖开", "蒸发器吸热", "压缩放热", "双机闭环"];
  const CUSTOM_STAGE_NAMES = ["整体外观", "外壳剖开", "核心机制", "能量输出", "全景闭环"];

  // ------------------------------------------------------------------ glow sprite cache
  const spriteCache = new Map();
  function glowSprite(c) {
    const key = `${c[0] | 0},${c[1] | 0},${c[2] | 0}`;
    let s = spriteCache.get(key);
    if (s) return s;
    s = document.createElement("canvas");
    s.width = 64;
    s.height = 64;
    const g = s.getContext("2d");
    const grad = g.createRadialGradient(32, 32, 0, 32, 32, 32);
    grad.addColorStop(0, "rgba(255,255,255,1)");
    grad.addColorStop(0.14, rgba(mixc(c, COL.white, 0.45), 0.95));
    grad.addColorStop(0.4, rgba(c, 0.42));
    grad.addColorStop(1, rgba(c, 0));
    g.fillStyle = grad;
    g.fillRect(0, 0, 64, 64);
    spriteCache.set(key, s);
    return s;
  }

  // ------------------------------------------------------------------ geometry helpers
  function newell(pts) {
    let nx = 0;
    let ny = 0;
    let nz = 0;
    for (let i = 0; i < pts.length; i++) {
      const a = pts[i];
      const b = pts[(i + 1) % pts.length];
      nx += (a[1] - b[1]) * (a[2] + b[2]);
      ny += (a[2] - b[2]) * (a[0] + b[0]);
      nz += (a[0] - b[0]) * (a[1] + b[1]);
    }
    const l = Math.hypot(nx, ny, nz) || 1;
    return [nx / l, ny / l, nz / l];
  }

  function centroid(pts) {
    let x = 0;
    let y = 0;
    let z = 0;
    for (const p of pts) {
      x += p[0];
      y += p[1];
      z += p[2];
    }
    return [x / pts.length, y / pts.length, z / pts.length];
  }

  function orient(pts, toward) {
    const n = newell(pts);
    const c = centroid(pts);
    const d = (toward[0] - c[0]) * n[0] + (toward[1] - c[1]) * n[1] + (toward[2] - c[2]) * n[2];
    return d < 0 ? pts.slice().reverse() : pts;
  }

  function boxFaces(c, w, h, d) {
    const x0 = c[0] - w / 2;
    const x1 = c[0] + w / 2;
    const y0 = c[1] - h / 2;
    const y1 = c[1] + h / 2;
    const z0 = c[2] - d / 2;
    const z1 = c[2] + d / 2;
    return {
      front: [[x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]],
      back: [[x1, y0, z0], [x0, y0, z0], [x0, y1, z0], [x1, y1, z0]],
      right: [[x1, y0, z1], [x1, y0, z0], [x1, y1, z0], [x1, y1, z1]],
      left: [[x0, y0, z0], [x0, y0, z1], [x0, y1, z1], [x0, y1, z0]],
      top: [[x0, y1, z1], [x1, y1, z1], [x1, y1, z0], [x0, y1, z0]],
      bottom: [[x0, y0, z0], [x1, y0, z0], [x1, y0, z1], [x0, y0, z1]],
    };
  }

  function makePath(pts) {
    const cum = [0];
    for (let i = 1; i < pts.length; i++) {
      const a = pts[i - 1];
      const b = pts[i];
      cum.push(cum[i - 1] + Math.hypot(b[0] - a[0], b[1] - a[1], b[2] - a[2]));
    }
    return { pts, cum, total: Math.max(1e-6, cum[cum.length - 1]) };
  }

  function samplePath(path, s) {
    const target = clamp(s, 0, 1) * path.total;
    const { pts, cum } = path;
    let lo = 0;
    let hi = cum.length - 1;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (cum[mid] <= target) lo = mid;
      else hi = mid;
    }
    const seg = Math.max(1e-6, cum[hi] - cum[lo]);
    const f = clamp((target - cum[lo]) / seg, 0, 1);
    const a = pts[lo];
    const b = pts[hi];
    return [lerp(a[0], b[0], f), lerp(a[1], b[1], f), lerp(a[2], b[2], f)];
  }

  function pathS(path, index) {
    return path.cum[clamp(index, 0, path.cum.length - 1)] / path.total;
  }

  // ------------------------------------------------------------------ camera
  function makeCamera(view, cfg) {
    const yaw = cfg.yaw || 0;
    const pitch = cfg.pitch || 0;
    const cyw = Math.cos(yaw);
    const syw = Math.sin(yaw);
    const cp = Math.cos(pitch);
    const sp = Math.sin(pitch);
    const dist = cfg.dist || 16;
    const scale = Math.min(view.w / cfg.fitW, view.h / cfg.fitH);
    const cx = view.x + view.w / 2 + (cfg.offsetX || 0) * view.w;
    const cy = view.y + view.h / 2 + (cfg.offsetY || 0) * view.h;
    const tg = cfg.target;
    const toCam = (p) => {
      const x = p[0] - tg[0];
      const y = p[1] - tg[1];
      const z = p[2] - tg[2];
      const x1 = x * cyw - z * syw;
      const z1 = x * syw + z * cyw;
      return [x1, y * cp - z1 * sp, y * sp + z1 * cp];
    };
    const projCam = (c) => {
      const k = dist / Math.max(0.5, dist - c[2]);
      return [cx + c[0] * scale * k, cy - c[1] * scale * k, dist - c[2], k];
    };
    return { toCam, projCam, project: (p) => projCam(toCam(p)), scale, dist, target: tg };
  }

  // ------------------------------------------------------------------ scene builder
  class Builder {
    constructor(cam) {
      this.cam = cam;
      this.items = [];
      this.fx = [];
      this.labels = [];
      this.stats = { faces: 0, lines: 0, particles: 0, glows: 0 };
    }

    face(pts, style) {
      const cam = this.cam;
      const c = pts.map(cam.toCam);
      const n = newell(c);
      const m = centroid(c);
      const facing = n[0] * -m[0] + n[1] * -m[1] + n[2] * (cam.dist - m[2]) > 0;
      if (!facing && !style.twoSided) return;
      let depth = cam.dist - m[2] + (style.bias || 0);
      if (style.layer === "shell") depth += facing ? -2.5 : 2.5;
      this.items.push({ kind: "face", p: c.map(cam.projCam), n, facing, depth, style });
      this.stats.faces += 1;
    }

    box(c, w, h, d, style, skip) {
      const faces = boxFaces(c, w, h, d);
      for (const key of Object.keys(faces)) {
        if (!skip || !skip.includes(key)) this.face(faces[key], style);
      }
    }

    cylinder(c, axis, r, len, style, seg = 20) {
      const h = len / 2;
      const map = (a, u, v) =>
        axis === "x" ? [c[0] + a, c[1] + u, c[2] + v] : axis === "y" ? [c[0] + u, c[1] + a, c[2] + v] : [c[0] + u, c[1] + v, c[2] + a];
      const ring = [];
      for (let i = 0; i < seg; i++) {
        const t = (i / seg) * TAU;
        ring.push([r * Math.cos(t), r * Math.sin(t)]);
      }
      for (let i = 0; i < seg; i++) {
        const [u0, v0] = ring[i];
        const [u1, v1] = ring[(i + 1) % seg];
        const q = [map(-h, u0, v0), map(h, u0, v0), map(h, u1, v1), map(-h, u1, v1)];
        this.face(orient(q, map(0, (u0 + u1) * 2, (v0 + v1) * 2)), style);
      }
      if (!style.noCaps) {
        for (const s of [-1, 1]) {
          const cap = ring.map(([u, v]) => map(s * h, u, v));
          this.face(orient(cap, map(s * len * 2, 0, 0)), style.capStyle || style);
        }
      }
    }

    line(pts, style) {
      const cam = this.cam;
      const cps = pts.map(cam.toCam);
      const pps = cps.map(cam.projCam);
      for (let i = 0; i < pts.length - 1; i++) {
        this.items.push({
          kind: "line",
          pa: pps[i],
          pb: pps[i + 1],
          k: (pps[i][3] + pps[i + 1][3]) / 2,
          depth: cam.dist - (cps[i][2] + cps[i + 1][2]) / 2 + (style.bias || 0),
          style,
        });
        this.stats.lines += 1;
      }
    }

    glowLine(pts, color, widthWorld, alpha) {
      if (alpha <= 0.01) return;
      const pp = pts.map(this.cam.project);
      this.fx.push({ kind: "glowline", pp, color, w: widthWorld * this.cam.scale, alpha });
      this.stats.glows += 1;
    }

    glow(p3, color, radiusWorld, alpha) {
      if (alpha <= 0.01) return;
      this.fx.push({ kind: "glow", p: this.cam.project(p3), color, r: radiusWorld * this.cam.scale, alpha });
      this.stats.glows += 1;
    }

    particle(p3, color, size, alpha, trail) {
      if (alpha <= 0.01) return;
      this.fx.push({
        kind: "particle",
        p: this.cam.project(p3),
        color,
        size: size * this.cam.scale,
        alpha,
        trail: trail ? trail.map(this.cam.project) : null,
      });
      this.stats.particles += 1;
    }

    label(anchor, text, opts) {
      const alpha = clamp(opts.alpha ?? 1, 0, 1);
      if (!text || alpha <= 0.01) return;
      this.labels.push({ p: this.cam.project(anchor), text: String(text).slice(0, 24), dx: opts.dx || 120, dy: opts.dy || -60, color: opts.color || COL.metalHi, alpha });
    }
  }

  // ------------------------------------------------------------------ drawing primitives
  function shade(style, n, facing) {
    const amb = style.ambient ?? 0.32;
    let lam = n[0] * LIGHT[0] + n[1] * LIGHT[1] + n[2] * LIGHT[2];
    if (!facing) lam = -lam * 0.35;
    let col = scalec(style.color, amb + (1 - amb) * Math.max(0, lam));
    const graze = Math.pow(1 - Math.min(1, Math.abs(n[2])), 2.4);
    col = mixc(col, n[0] < 0 ? COL.rimCool : COL.rimWarm, graze * (style.rim ?? 0.32));
    if (style.gloss) {
      const hx = LIGHT[0];
      const hy = LIGHT[1];
      const hz = LIGHT[2] + 1;
      const hl = Math.hypot(hx, hy, hz);
      const spec = Math.pow(Math.max(0, (n[0] * hx + n[1] * hy + n[2] * hz) / hl), 28) * style.gloss;
      col = mixc(col, COL.white, clamp(spec, 0, 1));
    }
    if (style.emissive && style.emissive.k > 0) col = mixc(col, style.emissive.color, clamp(style.emissive.k, 0, 1));
    return col;
  }

  function drawItems(ctx, b) {
    const cam = b.cam;
    b.items.sort((a, c) => c.depth - a.depth);
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    for (const it of b.items) {
      const s = it.style;
      if (it.kind === "face") {
        const p = it.p;
        ctx.beginPath();
        ctx.moveTo(p[0][0], p[0][1]);
        for (let i = 1; i < p.length; i++) ctx.lineTo(p[i][0], p[i][1]);
        ctx.closePath();
        const a = (s.alpha ?? 1) * (it.facing ? 1 : s.backAlpha ?? 0.6);
        if (a > 0.003) {
          ctx.fillStyle = rgba(shade(s, it.n, it.facing), a);
          ctx.fill();
        }
        if (s.edge !== false) {
          const ea = (s.edgeAlpha ?? 0.2) * (it.facing ? 1 : 0.45);
          if (ea > 0.003) {
            ctx.strokeStyle = rgba(s.edgeColor || COL.metalHi, ea);
            ctx.lineWidth = s.edgeWidth || 1;
            ctx.stroke();
          }
        }
      } else {
        const w = Math.max(0.6, s.width * cam.scale * it.k);
        const a = s.alpha ?? 1;
        ctx.beginPath();
        ctx.moveTo(it.pa[0], it.pa[1]);
        ctx.lineTo(it.pb[0], it.pb[1]);
        if (s.pipe) {
          ctx.strokeStyle = rgba(scalec(s.color, 0.36), a);
          ctx.lineWidth = w * 1.32 + 1;
          ctx.stroke();
          ctx.strokeStyle = rgba(s.color, a);
          ctx.lineWidth = w;
          ctx.stroke();
          ctx.strokeStyle = rgba(mixc(s.color, COL.white, 0.55), a * 0.7);
          ctx.lineWidth = Math.max(0.6, w * 0.3);
          ctx.stroke();
        } else {
          ctx.strokeStyle = rgba(s.color, a);
          ctx.lineWidth = w;
          ctx.stroke();
        }
      }
    }
  }

  function drawFx(ctx, b) {
    ctx.save();
    ctx.globalCompositeOperation = "lighter";
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    for (const g of b.fx) {
      if (g.kind === "glowline") {
        const passes = [
          [3.4, 0.1, g.color],
          [1.7, 0.26, g.color],
          [0.55, 0.9, mixc(g.color, COL.white, 0.35)],
        ];
        for (const [wk, ak, c] of passes) {
          ctx.beginPath();
          ctx.moveTo(g.pp[0][0], g.pp[0][1]);
          for (let i = 1; i < g.pp.length; i++) ctx.lineTo(g.pp[i][0], g.pp[i][1]);
          ctx.strokeStyle = rgba(c, g.alpha * ak);
          ctx.lineWidth = Math.max(0.8, g.w * wk);
          ctx.stroke();
        }
      } else if (g.kind === "glow") {
        const r = g.r * g.p[3];
        ctx.globalAlpha = clamp(g.alpha, 0, 1);
        ctx.drawImage(glowSprite(g.color), g.p[0] - r, g.p[1] - r, r * 2, r * 2);
        ctx.globalAlpha = 1;
      } else {
        const sprite = glowSprite(g.color);
        const r = Math.max(2.2, g.size * g.p[3] * 3.2);
        if (g.trail) {
          const n = g.trail.length;
          for (let j = 0; j < n; j++) {
            const q = g.trail[j];
            const rr = r * (0.82 - (j / (n + 1)) * 0.4);
            ctx.globalAlpha = clamp(g.alpha * 0.55 * (1 - (j + 1) / (n + 1)), 0, 1);
            ctx.drawImage(sprite, q[0] - rr, q[1] - rr, rr * 2, rr * 2);
          }
        }
        ctx.globalAlpha = clamp(g.alpha, 0, 1);
        ctx.drawImage(sprite, g.p[0] - r, g.p[1] - r, r * 2, r * 2);
        ctx.globalAlpha = 1;
      }
    }
    ctx.restore();
  }

  function roundRectPath(ctx, x, y, w, h, r) {
    const rr = Math.min(r, w / 2, h / 2);
    ctx.beginPath();
    ctx.moveTo(x + rr, y);
    ctx.lineTo(x + w - rr, y);
    ctx.quadraticCurveTo(x + w, y, x + w, y + rr);
    ctx.lineTo(x + w, y + h - rr);
    ctx.quadraticCurveTo(x + w, y + h, x + w - rr, y + h);
    ctx.lineTo(x + rr, y + h);
    ctx.quadraticCurveTo(x, y + h, x, y + h - rr);
    ctx.lineTo(x, y + rr);
    ctx.quadraticCurveTo(x, y, x + rr, y);
    ctx.closePath();
  }

  function drawLabels(ctx, labels, view) {
    const u = clamp(Math.min(view.w, view.h) / 1000, 0.72, 1.25);
    const fontPx = Math.round(22 * u);
    ctx.save();
    ctx.font = `600 ${fontPx}px "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", sans-serif`;
    ctx.textBaseline = "middle";
    for (const L of labels) {
      const [ax, ay] = L.p;
      const tw = ctx.measureText(L.text).width;
      const padX = 14 * u;
      const dot = 12 * u;
      const bw = tw + padX * 2 + dot + 8 * u;
      const bh = fontPx + 18 * u;
      const tx = ax + L.dx * u;
      const ty = ay + L.dy * u;
      let bx = L.dx < 0 ? tx - bw : tx;
      let by = ty - bh / 2;
      bx = clamp(bx, view.x + 12, view.x + view.w - bw - 12);
      by = clamp(by, view.y + 12, view.y + view.h - bh - 12);
      const ex = L.dx < 0 ? bx + bw : bx;
      const ey = by + bh / 2;
      ctx.globalAlpha = L.alpha;
      ctx.strokeStyle = rgba(L.color, 0.8);
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      ctx.moveTo(ax, ay);
      ctx.lineTo(lerp(ax, ex, 0.55), ey);
      ctx.lineTo(ex, ey);
      ctx.stroke();
      ctx.fillStyle = rgba(L.color, 0.95);
      ctx.beginPath();
      ctx.arc(ax, ay, 4.2 * u, 0, TAU);
      ctx.fill();
      ctx.strokeStyle = rgba(L.color, 0.4);
      ctx.beginPath();
      ctx.arc(ax, ay, 9 * u, 0, TAU);
      ctx.stroke();
      roundRectPath(ctx, bx, by, bw, bh, 8 * u);
      ctx.fillStyle = "rgba(6,10,16,0.86)";
      ctx.fill();
      ctx.strokeStyle = rgba(L.color, 0.6);
      ctx.lineWidth = 1.2;
      ctx.stroke();
      ctx.fillStyle = rgba(L.color, 1);
      ctx.beginPath();
      ctx.arc(bx + padX + dot / 2, ey, dot / 2.4, 0, TAU);
      ctx.fill();
      ctx.fillStyle = "rgba(240,246,252,0.97)";
      ctx.fillText(L.text, bx + padX + dot + 8 * u, ey + 1);
    }
    ctx.restore();
    ctx.globalAlpha = 1;
  }

  function drawBackdrop(ctx, W, H, view, time) {
    ctx.fillStyle = "#04060A";
    ctx.fillRect(0, 0, W, H);
    const cx = view.x + view.w / 2;
    const cy = view.y + view.h * 0.44;
    const R = Math.max(W, H) * 0.72;
    let g = ctx.createRadialGradient(cx, cy - view.h * 0.22, 0, cx, cy, R);
    g.addColorStop(0, "rgba(64,92,132,0.32)");
    g.addColorStop(0.34, "rgba(26,40,62,0.2)");
    g.addColorStop(1, "rgba(4,6,10,0)");
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, W, H);
    const coneBottom = cy + view.h * 0.32;
    g = ctx.createLinearGradient(0, 0, 0, coneBottom);
    g.addColorStop(0, "rgba(150,180,220,0.11)");
    g.addColorStop(1, "rgba(150,180,220,0)");
    ctx.fillStyle = g;
    ctx.beginPath();
    ctx.moveTo(cx - view.w * 0.14, 0);
    ctx.lineTo(cx + view.w * 0.14, 0);
    ctx.lineTo(cx + view.w * 0.62, coneBottom);
    ctx.lineTo(cx - view.w * 0.62, coneBottom);
    ctx.closePath();
    ctx.fill();
    for (let i = 0; i < 30; i++) {
      const x = view.x + fract(hash1(i * 3.1) + time * 0.008 * (0.4 + hash1(i * 2.3))) * view.w;
      const y = view.y + fract(hash1(i * 7.7) - time * 0.004 * hash1(i * 4.1)) * view.h;
      ctx.fillStyle = `rgba(180,205,235,${(0.05 + 0.08 * hash1(i * 5.1)).toFixed(3)})`;
      ctx.beginPath();
      ctx.arc(x, y, 0.8 + hash1(i * 1.3) * 1.6, 0, TAU);
      ctx.fill();
    }
  }

  function drawFloor(ctx, cam, floor) {
    const { y, target, step, n } = floor;
    ctx.lineWidth = 1;
    for (let i = -n; i <= n; i++) {
      for (let axis = 0; axis < 2; axis++) {
        for (let j = -n; j < n; j += 2) {
          const a3 = axis === 0 ? [target[0] + i * step, y, target[2] + j * step] : [target[0] + j * step, y, target[2] + i * step];
          const b3 = axis === 0 ? [target[0] + i * step, y, target[2] + (j + 2) * step] : [target[0] + (j + 2) * step, y, target[2] + i * step];
          const d = Math.hypot((a3[0] + b3[0]) / 2 - target[0], (a3[2] + b3[2]) / 2 - target[2]) / (n * step);
          const al = 0.17 * Math.pow(clamp(1 - d, 0, 1), 1.7);
          if (al < 0.006) continue;
          const pa = cam.project(a3);
          const pb = cam.project(b3);
          ctx.strokeStyle = `rgba(120,162,214,${al.toFixed(3)})`;
          ctx.beginPath();
          ctx.moveTo(pa[0], pa[1]);
          ctx.lineTo(pb[0], pb[1]);
          ctx.stroke();
        }
      }
    }
    const shadows = floor.shadows || [];
    for (const sh of shadows) {
      const c = cam.project([sh.x, y, sh.z]);
      const rx = Math.max(10, cam.scale * sh.r * c[3]);
      const ry = rx * 0.3;
      ctx.save();
      ctx.translate(c[0], c[1]);
      ctx.scale(1, ry / rx);
      const g = ctx.createRadialGradient(0, 0, 0, 0, 0, rx);
      g.addColorStop(0, `rgba(110,150,200,${(0.22 * (sh.glow ?? 1)).toFixed(3)})`);
      g.addColorStop(0.35, "rgba(40,60,90,0.12)");
      g.addColorStop(1, "rgba(4,6,10,0)");
      ctx.fillStyle = g;
      ctx.beginPath();
      ctx.arc(0, 0, rx, 0, TAU);
      ctx.fill();
      ctx.restore();
    }
  }

  function drawFeather(ctx, view, f) {
    const bands = [
      [view.x, view.y, view.x, view.y + f, view.x, view.y, view.w, f],
      [view.x, view.y + view.h, view.x, view.y + view.h - f, view.x, view.y + view.h - f, view.w, f],
      [view.x, view.y, view.x + f, view.y, view.x, view.y, f, view.h],
      [view.x + view.w, view.y, view.x + view.w - f, view.y, view.x + view.w - f, view.y, f, view.h],
    ];
    for (const [x0, y0, x1, y1, rx, ry, rw, rh] of bands) {
      const g = ctx.createLinearGradient(x0, y0, x1, y1);
      g.addColorStop(0, "rgba(4,6,10,0.92)");
      g.addColorStop(1, "rgba(4,6,10,0)");
      ctx.fillStyle = g;
      ctx.fillRect(rx, ry, rw, rh);
    }
  }

  function drawVignette(ctx, W, H) {
    const g = ctx.createRadialGradient(W / 2, H / 2, Math.min(W, H) * 0.35, W / 2, H / 2, Math.hypot(W, H) * 0.62);
    g.addColorStop(0, "rgba(0,0,0,0)");
    g.addColorStop(1, "rgba(0,0,0,0.55)");
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, W, H);
  }

  // ------------------------------------------------------------------ AC heat pump components
  function evapTubePath(P) {
    const rows = [-0.04, 0.12, 0.28, 0.44];
    const zAt = (y) => 0.06 + ((y + 0.12) / 0.62) * -0.26;
    const pts = [];
    rows.forEach((y, i) => {
      const z = zAt(y);
      const xa = i % 2 === 0 ? 2.0 : -2.0;
      const xb = -xa;
      for (let k = 0; k <= 10; k++) pts.push(P(lerp(xa, xb, k / 10), y, z));
      if (i < rows.length - 1) {
        const y2 = rows[i + 1];
        const z2 = zAt(y2);
        for (let k = 1; k < 8; k++) {
          const a = (k / 8) * Math.PI;
          const f = (1 - Math.cos(a)) / 2;
          pts.push(P(xb + Math.sign(xb) * 0.09 * Math.sin(a), lerp(y, y2, f), lerp(z, z2, f)));
        }
      }
    });
    return pts;
  }

  function buildShell(b, c, W, H, D, st) {
    const shellColor = st.shellColor || COL.shellWhite;
    b.box(
      c,
      W,
      H,
      D,
      {
        color: shellColor,
        alpha: st.shellAlpha,
        twoSided: true,
        layer: "shell",
        edgeAlpha: 0.4,
        edgeColor: [236, 244, 252],
        ambient: 0.55,
        gloss: 0.35,
        backAlpha: 0.5,
      },
      ["front"]
    );
    const peel = clamp(st.peel || 0, 0, 1);
    const theta = -peel * 1.45;
    const ct = Math.cos(theta);
    const stn = Math.sin(theta);
    const py = c[1] + H / 2;
    const pz = c[2] + D / 2 + 0.004;
    const rot = (x, y, dz = 0) => {
      const dy = y - py;
      return [c[0] + x, py + dy * ct - dz * stn, pz + dy * stn + dz * ct];
    };
    const yb = c[1] - H / 2 + 0.1;
    if (st.frontAlpha > 0.01) {
      b.face([rot(-W / 2, yb), rot(W / 2, yb), rot(W / 2, py), rot(-W / 2, py)], {
        color: shellColor,
        alpha: st.frontAlpha,
        twoSided: true,
        layer: "shell",
        edgeAlpha: 0.55,
        edgeColor: [240, 246, 252],
        ambient: 0.56,
        gloss: 0.55,
        backAlpha: 0.85,
      });
      const dispA = st.frontAlpha * (1 - peel);
      if (st.display && dispA > 0.05) {
        b.face([rot(1.26, c[1] + 0.02, 0.006), rot(1.8, c[1] + 0.02, 0.006), rot(1.8, c[1] + 0.2, 0.006), rot(1.26, c[1] + 0.2, 0.006)], {
          color: [14, 30, 46],
          alpha: dispA,
          layer: "shell",
          bias: -0.6,
          edge: false,
          ambient: 0.9,
          emissive: { color: COL.coldHi, k: 0.55 },
        });
        b.glow(rot(1.53, c[1] + 0.11, 0.02), COL.coldHi, 0.28, 0.28 * dispA);
      }
    }
    if (peel > 0.05) {
      const zf = c[2] + D / 2;
      const x0 = c[0] - W / 2;
      const x1 = c[0] + W / 2;
      const y0 = c[1] - H / 2;
      const y1 = c[1] + H / 2;
      b.glowLine([[x0, y0, zf], [x1, y0, zf], [x1, y1, zf], [x0, y1, zf], [x0, y0, zf]], COL.coldHi, 0.006, 0.42 * peel);
    }
  }

  function buildIndoor(b, o, st) {
    const P = (x, y, z) => [o[0] + x, o[1] + y, o[2] + z];
    const time = st.time;
    b.box(P(0, 0.02, -0.47), 4.1, 1.05, 0.06, { color: [40, 50, 66], edgeAlpha: 0.12, ambient: 0.4 });
    const tube = evapTubePath(P);
    if (st.internals) {
      const finStyle = { color: [168, 182, 200], width: 0.011, alpha: 0.7 };
      for (let i = 0; i <= 48; i++) {
        const x = -1.98 + (i * 3.96) / 48;
        b.line([P(x, -0.12, 0.08), P(x, 0.5, -0.2)], finStyle);
      }
      b.line(tube, { color: COL.copper, width: 0.05, pipe: true, bias: -0.02 });
      const rot = time * 8.5;
      const r = 0.22;
      const cy = -0.33;
      const cz = 0.13;
      for (let j = 0; j < 22; j++) {
        const a = (j / 22) * TAU + rot;
        b.line([P(-1.8, cy + r * Math.sin(a), cz + r * Math.cos(a)), P(1.8, cy + r * Math.sin(a + 0.35), cz + r * Math.cos(a + 0.35))], {
          color: [156, 170, 190],
          width: 0.016,
          alpha: 0.9,
        });
      }
      const capStyle = { color: [96, 110, 130], edgeAlpha: 0.25, ambient: 0.4 };
      b.cylinder(P(-1.86, cy, cz), "x", r + 0.03, 0.05, capStyle, 18);
      b.cylinder(P(1.86, cy, cz), "x", r + 0.03, 0.05, capStyle, 18);
      b.cylinder(P(-2.02, cy, cz), "x", 0.13, 0.22, { color: [62, 74, 92], edgeAlpha: 0.2, gloss: 0.4 }, 16);
      b.cylinder(P(2.08, 0.18, -0.08), "y", 0.045, 0.5, { color: COL.copperHi, edgeAlpha: 0.3, gloss: 0.6 }, 12);
      b.box(P(0, -0.2, -0.02), 4.0, 0.05, 0.42, { color: [70, 84, 104], alpha: 0.85, edgeAlpha: 0.15 });
      if (st.stubs) {
        b.line([tube[0], P(2.3, -0.06, -0.3), P(2.5, -0.62, -0.32), P(2.5, -1.0, -0.32)], { color: COL.insulation, width: 0.07, pipe: true });
        b.line([tube[tube.length - 1], P(2.36, 0.44, -0.36), P(2.68, -0.6, -0.38), P(2.68, -1.0, -0.38)], { color: COL.insulation, width: 0.08, pipe: true });
      }
    }
    const phi = lerp(Math.PI / 2, 0.42, st.louver);
    const y0 = -0.6;
    const z0 = 0.47;
    const y1 = y0 - 0.3 * Math.sin(phi);
    const z1 = z0 + 0.3 * Math.cos(phi);
    b.face([P(-1.9, y0, z0), P(1.9, y0, z0), P(1.9, y1, z1), P(-1.9, y1, z1)], {
      color: COL.shellWhite,
      twoSided: true,
      edgeAlpha: 0.4,
      ambient: 0.5,
      gloss: 0.3,
      bias: -0.05,
    });
    buildShell(b, P(0, 0, 0), 4.4, 1.25, 1.0, st);
    return { tube, vent: { y: y0, z: z0, phi } };
  }

  function condenserPath(P) {
    const pts = [P(0.95, 0.15, 0.02), P(0.95, 0.86, 0.02), P(0.62, 0.98, -0.3), P(0.32, 0.92, -0.45)];
    const rows = 8;
    const xL = -1.32;
    const xR = 0.32;
    const z = -0.45;
    const rowY = (r) => 0.92 - r * (1.8 / (rows - 1));
    for (let r = 0; r < rows; r++) {
      const y = rowY(r);
      const toLeft = r % 2 === 0;
      pts.push(P(toLeft ? xL : xR, y, z));
      if (r < rows - 1) {
        const xe = toLeft ? xL : xR;
        const out = toLeft ? -0.07 : 0.07;
        const y2 = rowY(r + 1);
        for (let k = 1; k < 6; k++) {
          const a = (k / 6) * Math.PI;
          pts.push(P(xe + out * Math.sin(a), lerp(y, y2, (1 - Math.cos(a)) / 2), z));
        }
        pts.push(P(xe, y2, z));
      }
    }
    const iExit = pts.length - 1;
    pts.push(P(0.6, -0.9, -0.3), P(1.22, -0.8, -0.28), P(1.22, -0.48, -0.28));
    const iValve = pts.length - 1;
    pts.push(P(1.48, -0.62, 0.0), P(1.62, -0.62, 0.3));
    return { pts, iExit, iValve };
  }

  function suctionPath(P) {
    return [P(1.62, -0.88, 0.3), P(1.32, -0.94, 0.16), P(0.95, -0.94, 0.02)];
  }

  function buildOutdoor(b, o, st) {
    const P = (x, y, z) => [o[0] + x, o[1] + y, o[2] + z];
    const time = st.time;
    const footStyle = { color: [40, 48, 60], edgeAlpha: 0.12 };
    b.box(P(-0.95, -1.22, 0), 0.5, 0.14, 1.2, footStyle);
    b.box(P(0.95, -1.22, 0), 0.5, 0.14, 1.2, footStyle);
    b.box(P(0, -1.1, 0), 2.94, 0.06, 1.1, { color: [58, 68, 84], edgeAlpha: 0.15 });
    for (let i = 0; i <= 34; i++) {
      const x = -1.36 + i * (1.74 / 34);
      b.line([P(x, -1.0, -0.47), P(x, 1.0, -0.47)], { color: [160, 174, 192], width: 0.01, alpha: 0.55 });
    }
    const cond = condenserPath(P);
    b.line(cond.pts, { color: COL.copper, width: 0.045, pipe: true });
    b.line(suctionPath(P), { color: COL.insulation, width: 0.075, pipe: true });
    b.face([P(0.42, -1.05, -0.5), P(0.42, -1.05, 0.55), P(0.42, 1.05, 0.55), P(0.42, 1.05, -0.5)], {
      color: [70, 84, 102],
      alpha: 0.45,
      twoSided: true,
      edgeAlpha: 0.22,
    });
    const pulse = 0.5 + 0.5 * Math.sin(time * 6.2);
    const heat = st.compressorHeat || 0;
    const compStyle = { color: [52, 60, 74], gloss: 0.6, edgeAlpha: 0.16, emissive: { color: COL.hotHi, k: heat * (0.16 + 0.24 * pulse) } };
    b.cylinder(P(0.95, -0.45, 0.02), "y", 0.34, 1.0, compStyle, 22);
    b.cylinder(P(0.95, 0.1, 0.02), "y", 0.28, 0.1, compStyle, 22);
    if (heat > 0) b.glow(P(0.95, -0.35, 0.05), COL.hot, 0.9 + 0.25 * pulse, heat * (0.22 + 0.2 * pulse));
    b.cylinder(P(1.22, -0.62, -0.28), "y", 0.07, 0.24, { color: [196, 156, 70], gloss: 0.7, edgeAlpha: 0.3 }, 12);
    const fc = P(-0.5, 0.0, 0.42);
    const fr = time * 13;
    for (let k = 0; k < 4; k++) {
      const a = fr + (k * TAU) / 4;
      const blade = [
        [0.13, a - 0.2],
        [0.8, a - 0.34],
        [0.8, a + 0.3],
        [0.13, a + 0.18],
      ].map(([r, th]) => [fc[0] + r * Math.cos(th), fc[1] + r * Math.sin(th), fc[2] + (r - 0.13) * 0.06]);
      b.face(blade, { color: [104, 120, 142], twoSided: true, edgeAlpha: 0.35, ambient: 0.45, gloss: 0.3 });
    }
    b.cylinder(fc, "z", 0.13, 0.16, { color: [60, 72, 90], edgeAlpha: 0.25 }, 16);
    const gz = 0.59;
    const grille = { color: [120, 136, 156], width: 0.012, alpha: 0.55 };
    for (const R of [0.86, 0.6, 0.34]) {
      const ring = [];
      for (let i = 0; i <= 40; i++) {
        const th = (i / 40) * TAU;
        ring.push(P(-0.5 + R * Math.cos(th), R * Math.sin(th), gz));
      }
      b.line(ring, grille);
    }
    for (let k = 0; k < 8; k++) {
      const th = (k / 8) * TAU;
      b.line([P(-0.5 + 0.13 * Math.cos(th), 0.13 * Math.sin(th), gz), P(-0.5 + 0.86 * Math.cos(th), 0.86 * Math.sin(th), gz)], grille);
    }
    b.box(P(0, 0, 0), 3.0, 2.3, 1.15, {
      color: [200, 210, 222],
      alpha: st.shellAlpha,
      twoSided: true,
      layer: "shell",
      edgeAlpha: 0.42,
      edgeColor: [230, 240, 250],
      ambient: 0.5,
      gloss: 0.3,
      backAlpha: 0.45,
    });
    return { cond, suction: suctionPath(P), fan: fc };
  }

  // ------------------------------------------------------------------ flows
  function ventAir(b, o, vent, time, opts) {
    const n = opts.count || 120;
    const k = opts.intensity ?? 1;
    const fwd = Math.cos(vent.phi);
    const down = Math.sin(vent.phi);
    const pos = (x0, s, i) => {
      const curl = Math.sin(time * 1.4 + i * 0.73) * 0.22 * s;
      return [o[0] + x0 + curl, o[1] + vent.y - (0.12 + down * 0.9) * s - 0.55 * s * s, o[2] + vent.z + (0.25 + fwd * 1.9) * s];
    };
    for (let i = 0; i < n; i++) {
      const s = fract(hash1(i * 1.7) + time * (0.2 + 0.12 * hash1(i + 3)));
      const x0 = lerp(-1.75, 1.75, hash1(i + 11));
      const a = k * smoothstep(0, 0.08, s) * Math.pow(1 - s, 1.25);
      const trail = [1, 2, 3].map((j) => pos(x0, Math.max(0, s - j * 0.025), i));
      b.particle(pos(x0, s, i), mixc(COL.cold, COL.coldHi, s), 0.045 + 0.025 * hash1(i + 5), 0.85 * a, trail);
    }
    for (let r = 0; r < 6; r++) {
      const x0 = lerp(-1.5, 1.5, r / 5);
      const pts = [];
      for (let q = 0; q <= 18; q++) pts.push(pos(x0, q / 18, r * 3.1));
      b.glowLine(pts, COL.cold, 0.012, 0.32 * k * (0.6 + 0.4 * Math.sin(time * 1.1 + r)));
    }
  }

  function roomHeat(b, o, time, k) {
    for (let w = 0; w < 3; w++) {
      const pts = [];
      for (let q = 0; q <= 30; q++) {
        const x = lerp(-2.6, 2.6, q / 30);
        pts.push([o[0] + x, o[1] + 1.05 + w * 0.32 + 0.08 * Math.sin(x * 2.2 + time * 2.1 + w * 1.7), o[2] + 0.15 - w * 0.12]);
      }
      b.glowLine(pts, COL.hot, 0.012, (0.34 - w * 0.08) * k);
    }
    for (let i = 0; i < 36; i++) {
      const s = fract(hash1(i * 2.9) + time * 0.12);
      const p = [o[0] + lerp(-2.4, 2.4, hash1(i * 5.3)) + 0.15 * Math.sin(time + i), o[1] + 0.8 + s * 1.5, o[2] + lerp(-0.2, 0.5, hash1(i * 8.1))];
      b.particle(p, COL.hot, 0.04, 0.6 * k * Math.sin(Math.PI * s), null);
    }
  }

  function tubeFlow(b, pts, time, opts) {
    const path = makePath(pts);
    const n = opts.count || 40;
    for (let i = 0; i < n; i++) {
      const s = fract(hash1(i * 3.7 + (opts.seed || 0)) + time * (opts.speed || 0.08));
      const p = samplePath(path, s);
      const col = opts.colorAt ? opts.colorAt(s) : opts.color;
      const trail = [1, 2].map((j) => samplePath(path, Math.max(0, s - j * (opts.trail || 0.008))));
      b.particle(p, col, opts.size || 0.032, (opts.alpha ?? 0.9) * smoothstep(0, 0.02, s) * (1 - smoothstep(0.97, 1, s)), trail);
    }
    return path;
  }

  function heatPlume(b, fc, time, k) {
    for (let i = 0; i < 150; i++) {
      const s = fract(hash1(i * 4.3) + time * (0.24 + 0.1 * hash1(i * 1.9)));
      const a = hash1(i * 7.1) * TAU + time * 0.4;
      const r = 0.15 + 0.6 * Math.sqrt(hash1(i * 9.7));
      const spread = 1 + s * 1.1;
      const p = [fc[0] + r * Math.cos(a) * spread, fc[1] + r * Math.sin(a) * spread + s * s * 0.6, fc[2] + 0.2 + s * 2.8];
      const p2 = [fc[0] + r * Math.cos(a) * (1 + (s - 0.03) * 1.1), fc[1] + r * Math.sin(a) * (1 + (s - 0.03) * 1.1) + (s - 0.03) * (s - 0.03) * 0.6, fc[2] + 0.2 + (s - 0.03) * 2.8];
      b.particle(p, mixc(COL.hotHi, COL.hot, s), 0.05 + 0.03 * hash1(i), 0.8 * k * smoothstep(0, 0.06, s) * Math.pow(1 - s, 1.3), [p2]);
    }
    for (let w = 0; w < 4; w++) {
      const pts = [];
      for (let q = 0; q <= 16; q++) {
        const th = (q / 16) * TAU;
        const rr = 0.55 + 0.12 * Math.sin(th * 3 + time * 3 + w);
        const zz = 0.6 + fract(time * 0.35 + w * 0.25) * 2.4;
        pts.push([fc[0] + rr * Math.cos(th) * (1 + zz * 0.25), fc[1] + rr * Math.sin(th) * (1 + zz * 0.25), fc[2] + zz]);
      }
      const life = fract(time * 0.35 + w * 0.25);
      b.glowLine(pts, COL.hot, 0.01, 0.3 * k * Math.sin(Math.PI * life));
    }
  }

  function condColorAt(cond) {
    const path = makePath(cond.pts);
    const sStart = pathS(path, 3);
    const sExit = pathS(path, cond.iExit);
    const sValve = pathS(path, cond.iValve);
    return {
      path,
      colorAt: (s) => {
        if (s < sStart) return COL.hotHi;
        if (s < sExit) return mixc(COL.hotHi, mixc(COL.hot, COL.metal, 0.35), (s - sStart) / Math.max(1e-6, sExit - sStart));
        if (s < sValve) return mixc(mixc(COL.hot, COL.metal, 0.35), COL.metal, (s - sExit) / Math.max(1e-6, sValve - sExit));
        return mixc(COL.cold, COL.coldHi, clamp((s - sValve) * 6, 0, 1));
      },
    };
  }

  // ------------------------------------------------------------------ AC preset planner
  function planAC(stage, t, time, portrait) {
    const e = easeInOutCubic(t);
    const IN = [0, 0, 0];
    if (stage === 1) {
      return {
        camera: { target: [0, -0.25, 0], yaw: lerp(-0.55, -0.22, e) + 0.04 * Math.sin(time * 0.8), pitch: 0.22, fitW: 6.4, fitH: 4.8 },
        floor: { y: -2.4, target: [0, 0, 0.4], step: 0.8, n: 12, shadows: [{ x: 0, z: 0, r: 2.8 }] },
        build(b) {
          const louver = smoothstep(0.05, 0.4, t);
          const r = buildIndoor(b, IN, { time, internals: false, louver, peel: 0, shellAlpha: 0.97, frontAlpha: 0.97, display: true });
          ventAir(b, IN, r.vent, time, { count: 130, intensity: smoothstep(0.12, 0.45, t) });
          roomHeat(b, IN, time, 1 - 0.45 * smoothstep(0.3, 1, t));
          b.label([1.6, -0.95, 1.05], "冷风送出", { dx: 110, dy: 70, color: COL.coldHi, alpha: smoothstep(0.35, 0.5, t) });
          b.label([-1.8, 1.45, 0.1], "室内热量", { dx: -90, dy: -50, color: COL.hot, alpha: smoothstep(0.25, 0.4, t) });
        },
      };
    }
    if (stage === 2) {
      const peel = easeOutCubic(clamp((t - 0.06) / 0.5, 0, 1));
      return {
        camera: { target: [0.1, -0.05, 0], yaw: lerp(-0.68, -0.32, e), pitch: lerp(0.3, 0.22, e), fitW: lerp(5.9, 5.1, e), fitH: lerp(4.4, 3.9, e) },
        floor: { y: -2.2, target: [0, 0, 0.3], step: 0.8, n: 12, shadows: [{ x: 0, z: 0, r: 2.8 }] },
        build(b) {
          const r = buildIndoor(b, IN, {
            time,
            internals: true,
            stubs: true,
            louver: 0.85,
            peel,
            shellAlpha: lerp(0.9, 0.14, peel),
            frontAlpha: 0.96 * (1 - peel * 0.72),
            display: true,
          });
          tubeFlow(b, r.tube, time, { count: Math.round(46 * peel), color: COL.coldHi, speed: 0.07, size: 0.03, alpha: 0.9 * peel });
          b.glowLine(r.tube, COL.cold, 0.014, 0.45 * peel);
          ventAir(b, IN, r.vent, time, { count: 70, intensity: 0.6 });
          const la = smoothstep(0.55, 0.7, t);
          b.label([-1.2, -0.33, 0.35], "贯流风扇", { dx: -120, dy: 90, color: COL.metalHi, alpha: la });
          b.label([-0.6, 0.3, -0.06], "蒸发器铜管", { dx: -130, dy: -90, color: COL.copperHi, alpha: smoothstep(0.62, 0.76, t) });
          b.label([2.08, -0.06, -0.06], "低温冷媒入口", { dx: 90, dy: 80, color: COL.coldHi, alpha: smoothstep(0.7, 0.84, t) });
        },
      };
    }
    if (stage === 3) {
      return {
        camera: { target: [0.7, 0.05, 0.05], yaw: lerp(-1.02, -0.74, e), pitch: lerp(0.16, 0.1, e), fitW: lerp(2.9, 2.35, e), fitH: lerp(2.7, 2.25, e) },
        floor: { y: -1.6, target: [0.7, 0, 0.3], step: 0.5, n: 12, shadows: [] },
        build(b) {
          const r = buildIndoor(b, IN, { time, internals: true, stubs: true, louver: 0.85, peel: 1, shellAlpha: 0.08, frontAlpha: 0, display: false });
          b.glowLine(r.tube, COL.cold, 0.016, 0.55);
          tubeFlow(b, r.tube, time, {
            count: 70,
            speed: 0.06,
            size: 0.022,
            colorAt: (s) => mixc(COL.cold, COL.white, 0.25 + 0.35 * s),
            alpha: 0.95,
          });
          const airPath = (x0) =>
            makePath([
              [x0, 1.15, 0.12],
              [x0, 0.62, 0.0],
              [x0, 0.2, -0.04],
              [x0, -0.12, 0.08],
              [x0, -0.34, 0.16],
              [x0, -0.66, 0.5],
              [x0, -1.05, 1.15],
            ]);
          for (let i = 0; i < 150; i++) {
            const x0 = lerp(-0.4, 1.9, hash1(i * 2.1));
            const path = airPath(x0);
            const s = fract(hash1(i * 6.3) + time * (0.14 + 0.06 * hash1(i * 3.3)));
            const sCoil = pathS(path, 2);
            const sCool = pathS(path, 4);
            const col = s < sCoil ? COL.hot : s < sCool ? mixc(COL.hot, COL.cold, (s - sCoil) / Math.max(1e-6, sCool - sCoil)) : mixc(COL.cold, COL.coldHi, (s - sCool) * 2);
            const p = samplePath(path, s);
            const trail = [1, 2, 3].map((j) => samplePath(path, Math.max(0, s - j * 0.018)));
            b.particle(p, col, 0.026, 0.85 * smoothstep(0, 0.05, s) * Math.pow(1 - s, 0.9), trail);
          }
          const la = (a) => smoothstep(a, a + 0.14, t);
          b.label([0.4, 1.0, 0.1], "室内热空气", { dx: -120, dy: -40, color: COL.hot, alpha: la(0.2) });
          b.label([1.4, 0.28, -0.08], "铜管内冷媒蒸发吸热", { dx: 110, dy: -80, color: COL.coldHi, alpha: la(0.4) });
          b.label([1.2, -0.78, 0.7], "降温后的冷风", { dx: 110, dy: 60, color: COL.coldHi, alpha: la(0.58) });
        },
      };
    }
    if (stage === 4) {
      const OUT = [0, 0, 0];
      return {
        camera: { target: [0.05, -0.05, 0.1], yaw: lerp(0.42, 0.18, e), pitch: lerp(0.24, 0.18, e), fitW: lerp(5.4, 4.7, e), fitH: lerp(4.4, 3.9, e) },
        floor: { y: -1.29, target: [0, 0, 0.5], step: 0.8, n: 12, shadows: [{ x: 0, z: 0, r: 2.4 }] },
        build(b) {
          const r = buildOutdoor(b, OUT, { time, shellAlpha: 0.13, compressorHeat: 1 });
          const cc = condColorAt(r.cond);
          b.glowLine(r.cond.pts.slice(0, r.cond.iExit + 1), COL.hot, 0.016, 0.5);
          tubeFlow(b, r.cond.pts, time, { count: 90, speed: 0.07, size: 0.03, colorAt: cc.colorAt, alpha: 0.95, seed: 4 });
          tubeFlow(b, r.suction, time, { count: 10, speed: 0.22, size: 0.026, color: mixc(COL.hot, COL.metal, 0.3), alpha: 0.7, seed: 9 });
          heatPlume(b, r.fan, time, smoothstep(0.05, 0.3, t));
          const la = (a) => smoothstep(a, a + 0.14, t);
          b.label([0.95, 0.2, 0.36], "压缩机 · 升温升压", { dx: 100, dy: -110, color: COL.hot, alpha: la(0.18) });
          b.label([-1.2, 0.7, -0.45], "冷凝器 · 向室外放热", { dx: -100, dy: -90, color: COL.hot, alpha: la(0.36) });
          b.label([-0.5, -0.7, 0.6], "轴流风扇排热", { dx: -110, dy: 90, color: COL.metalHi, alpha: la(0.54) });
        },
      };
    }
    // stage 5: dual-unit closed loop panorama
    const IO = portrait ? [-0.5, 2.75, -0.3] : [-3.35, 1.0, 0];
    const OO = portrait ? [0.45, -1.95, 0.3] : [3.25, -0.55, 0];
    const target = portrait ? [0.25, 0.35, 0] : [0.35, 0.15, 0];
    return {
      camera: portrait
        ? { target, yaw: lerp(-0.42, -0.26, e), pitch: 0.18, fitW: 7.0, fitH: 9.4 }
        : { target, yaw: lerp(-0.26, -0.1, e), pitch: 0.2, fitW: 12.8, fitH: 5.9 },
      floor: { y: OO[1] - 1.29, target: [target[0], 0, 0.4], step: 1.0, n: 14, shadows: [{ x: OO[0], z: OO[2], r: 2.4 }, { x: IO[0], z: IO[2], r: 2.6, glow: 0.6 }] },
      build(b) {
        const ri = buildIndoor(b, IO, { time, internals: true, louver: 0.85, peel: 1, shellAlpha: 0.16, frontAlpha: 0, display: false });
        const ro = buildOutdoor(b, OO, { time, shellAlpha: 0.14, compressorHeat: 0.9 });
        const tube = ri.tube;
        const zBack = Math.min(IO[2], OO[2]) - 0.78;
        const xA = IO[0] + 2.38;
        const xR = Math.max(OO[0] + 1.95, xA + 0.4);
        const s0 = tube[0];
        const sN = tube[tube.length - 1];
        const suction = ro.suction;
        const hotRoute = [sN, [xA, sN[1], zBack], [xR, sN[1], zBack], [xR, suction[0][1], zBack], [xR, suction[0][1], suction[0][2]], ...suction];
        const valveOut = ro.cond.pts[ro.cond.pts.length - 1];
        const xC = xR - 0.22;
        const coldRoute = [valveOut, [xC, valveOut[1], valveOut[2]], [xC, valveOut[1], zBack + 0.14], [xC, s0[1] - 0.06, zBack + 0.14], [xA - 0.14, s0[1] - 0.06, zBack + 0.14], [IO[0] + 2.25, s0[1], s0[2]], s0];
        b.line(hotRoute, { color: COL.insulation, width: 0.085, pipe: true });
        b.line(coldRoute, { color: COL.insulation, width: 0.075, pipe: true });
        b.glowLine(hotRoute, COL.hot, 0.014, 0.55);
        b.glowLine(coldRoute, COL.cold, 0.014, 0.6);
        b.glowLine(tube, COL.cold, 0.014, 0.5);
        b.glowLine(ro.cond.pts.slice(0, ro.cond.iExit + 1), COL.hot, 0.014, 0.5);
        tubeFlow(b, tube, time, { count: 40, speed: 0.07, size: 0.03, color: COL.coldHi, seed: 1 });
        tubeFlow(b, hotRoute, time, { count: 46, speed: 0.07, size: 0.036, color: COL.hot, seed: 2 });
        const cc = condColorAt(ro.cond);
        tubeFlow(b, ro.cond.pts, time, { count: 60, speed: 0.07, size: 0.03, colorAt: cc.colorAt, seed: 3 });
        tubeFlow(b, coldRoute, time, { count: 46, speed: 0.07, size: 0.036, color: COL.coldHi, seed: 5 });
        ventAir(b, IO, ri.vent, time, { count: 60, intensity: 0.75 });
        heatPlume(b, ro.fan, time, 0.75);
        const hotMid = samplePath(makePath(hotRoute), 0.42);
        const coldMid = samplePath(makePath(coldRoute), 0.55);
        const la = (a) => smoothstep(a, a + 0.12, t);
        b.label([IO[0] - 1.6, IO[1] + 0.5, IO[2] + 0.5], "室内机 · 蒸发吸热", { dx: -60, dy: -90, color: COL.coldHi, alpha: la(0.12) });
        b.label([OO[0] - 1.1, OO[1] + 1.15, OO[2] + 0.55], "室外机 · 冷凝放热", { dx: -120, dy: -70, color: COL.hot, alpha: la(0.26) });
        b.label(hotMid, "携热冷媒 → 压缩机", { dx: 60, dy: -70, color: COL.hot, alpha: la(0.42) });
        b.label(coldMid, "节流降温 → 回室内", { dx: portrait ? -70 : 70, dy: 80, color: COL.coldHi, alpha: la(0.56) });
      },
    };
  }

  // ------------------------------------------------------------------ declarative custom preset
  const DEFAULT_SPEC = {
    shell_label: "通用剖面",
    nodes: [
      { id: "in", label: "输入端", x: -1.6, y: 0, z: 0, w: 0.9, h: 0.9, d: 0.9, shape: "box", role: "cold" },
      { id: "core", label: "核心转换", x: 0, y: 0, z: 0, w: 0.9, h: 1.3, d: 0.9, shape: "cylinder", role: "metal" },
      { id: "out", label: "输出端", x: 1.6, y: 0, z: 0, w: 1.0, h: 1.0, d: 0.4, shape: "fan", role: "hot" },
    ],
    flows: [
      { from: "in", to: "core", role: "cold", label: "输入" },
      { from: "core", to: "out", role: "hot", label: "输出" },
    ],
  };

  function sanitizeSpec(raw, stage) {
    const src = raw && typeof raw === "object" && !Array.isArray(raw) && Array.isArray(raw.nodes) && raw.nodes.length ? raw : { ...DEFAULT_SPEC, ...(raw && typeof raw === "object" && !Array.isArray(raw) ? raw : {}), nodes: DEFAULT_SPEC.nodes, flows: raw && Array.isArray(raw.flows) && raw.flows.length ? raw.flows : DEFAULT_SPEC.flows };
    const nodes = [];
    const byId = new Map();
    src.nodes.slice(0, 24).forEach((n, i) => {
      if (!n || typeof n !== "object") return;
      const id = String(n.id ?? `n${i}`).slice(0, 40);
      if (byId.has(id)) return;
      const node = {
        id,
        label: String(n.label ?? "").slice(0, 24),
        shape: ["box", "cylinder", "coil", "fan"].includes(n.shape) ? n.shape : "box",
        role: Object.prototype.hasOwnProperty.call(ROLE_COLORS, n.role) ? n.role : "metal",
        x: num(n.x, 0, -8, 8),
        y: num(n.y, 0, -8, 8),
        z: num(n.z, 0, -8, 8),
        w: num(n.w, 1, 0.05, 8),
        h: num(n.h, 1, 0.05, 8),
        d: num(n.d, 1, 0.05, 8),
      };
      nodes.push(node);
      byId.set(id, node);
    });
    const flows = (Array.isArray(src.flows) ? src.flows.slice(0, 16) : [])
      .map((f) =>
        f && typeof f === "object"
          ? {
              from: byId.get(String(f.from)),
              to: byId.get(String(f.to)),
              role: ["cold", "hot", "signal"].includes(f.role) ? f.role : "signal",
              speed: num(f.speed, 0.35, 0.05, 2),
              label: String(f.label ?? "").slice(0, 24),
            }
          : null
      )
      .filter((f) => f && f.from && f.to && f.from !== f.to);
    const cam = src.camera && typeof src.camera === "object" ? src.camera : {};
    const defaultPeel = stage <= 1 ? [0, 0.1] : stage === 2 ? [0, 1] : [1, 1];
    return {
      shell_label: String(src.shell_label ?? "").slice(0, 24),
      peel_from: num(src.peel_from, defaultPeel[0], 0, 1),
      peel_to: num(src.peel_to, defaultPeel[1], 0, 1),
      camera: {
        yaw_from: num(cam.yaw_from, -0.55, -3.2, 3.2),
        yaw_to: num(cam.yaw_to, -0.22, -3.2, 3.2),
        zoom_from: num(cam.zoom_from, 1, 0.3, 4),
        zoom_to: num(cam.zoom_to, 1.12, 0.3, 4),
        pitch: num(cam.pitch, 0.24, -0.6, 1.0),
      },
      nodes,
      flows,
    };
  }

  function buildNode(b, n, time) {
    const c = [n.x, n.y, n.z];
    const base = ROLE_COLORS[n.role] || COL.metal;
    const metallic = n.role === "metal" || n.role === "copper" || n.role === "glass";
    const style = {
      color: metallic ? base : mixc(base, [40, 50, 64], 0.55),
      alpha: n.role === "glass" ? 0.3 : 1,
      twoSided: n.role === "glass",
      edgeAlpha: 0.3,
      gloss: 0.45,
      emissive: metallic ? null : { color: base, k: 0.22 + 0.1 * Math.sin(time * 3 + n.x) },
    };
    if (n.shape === "cylinder") {
      b.cylinder(c, "y", Math.min(n.w, n.d) / 2, n.h, style, 22);
    } else if (n.shape === "coil") {
      const rows = clamp(Math.round(n.h / 0.14), 3, 12);
      const pts = [];
      for (let r = 0; r < rows; r++) {
        const y = n.y + n.h / 2 - (r * n.h) / Math.max(1, rows - 1);
        const xa = r % 2 === 0 ? n.x - n.w / 2 : n.x + n.w / 2;
        pts.push([xa, y, n.z], [r % 2 === 0 ? n.x + n.w / 2 : n.x - n.w / 2, y, n.z]);
      }
      b.line(pts, { color: n.role === "metal" ? COL.copper : base, width: 0.04, pipe: true });
      if (!metallic) b.glowLine(pts, base, 0.012, 0.5);
    } else if (n.shape === "fan") {
      const r = Math.min(n.w, n.h) / 2;
      const rot = time * 11;
      for (let k = 0; k < 4; k++) {
        const a = rot + (k * TAU) / 4;
        const blade = [
          [r * 0.16, a - 0.22],
          [r, a - 0.36],
          [r, a + 0.3],
          [r * 0.16, a + 0.2],
        ].map(([rr, th]) => [n.x + rr * Math.cos(th), n.y + rr * Math.sin(th), n.z]);
        b.face(blade, { ...style, twoSided: true, emissive: null, color: [104, 120, 142] });
      }
      b.cylinder(c, "z", r * 0.16, n.d, { color: [60, 72, 90], edgeAlpha: 0.25 }, 14);
      const ring = [];
      for (let i = 0; i <= 36; i++) ring.push([n.x + r * 1.04 * Math.cos((i / 36) * TAU), n.y + r * 1.04 * Math.sin((i / 36) * TAU), n.z + 0.02]);
      b.line(ring, { color: [120, 136, 156], width: 0.014, alpha: 0.6 });
      if (!metallic) b.glow(c, base, r * 1.4, 0.18);
    } else {
      b.box(c, n.w, n.h, n.d, style);
    }
  }

  function planCustom(rawSpec, stage, t, time) {
    const spec = sanitizeSpec(rawSpec, stage);
    const e = easeInOutCubic(t);
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    let minZ = Infinity;
    let maxZ = -Infinity;
    for (const n of spec.nodes) {
      minX = Math.min(minX, n.x - n.w / 2);
      maxX = Math.max(maxX, n.x + n.w / 2);
      minY = Math.min(minY, n.y - n.h / 2);
      maxY = Math.max(maxY, n.y + n.h / 2);
      minZ = Math.min(minZ, n.z - n.d / 2);
      maxZ = Math.max(maxZ, n.z + n.d / 2);
    }
    const pad = 0.4;
    const center = [(minX + maxX) / 2, (minY + maxY) / 2, (minZ + maxZ) / 2];
    const W = maxX - minX + pad * 2;
    const H = maxY - minY + pad * 2;
    const D = maxZ - minZ + pad * 2;
    const zoom = lerp(spec.camera.zoom_from, spec.camera.zoom_to, e);
    const peel = lerp(spec.peel_from, spec.peel_to, easeOutCubic(clamp((t - 0.05) / 0.55, 0, 1)));
    return {
      spec,
      peel,
      camera: { target: center, yaw: lerp(spec.camera.yaw_from, spec.camera.yaw_to, e), pitch: spec.camera.pitch, fitW: (W + 1.4) / zoom, fitH: (H + 1.6) / zoom },
      floor: { y: center[1] - H / 2 - 0.5, target: [center[0], 0, center[2]], step: Math.max(0.4, W / 10), n: 12, shadows: [{ x: center[0], z: center[2], r: Math.max(W, D) * 0.6 }] },
      build(b) {
        for (const n of spec.nodes) buildNode(b, n, time);
        spec.flows.forEach((f, fi) => {
          const a = [f.from.x, f.from.y, f.from.z];
          const c = [f.to.x, f.to.y, f.to.z];
          const dist = Math.hypot(c[0] - a[0], c[1] - a[1], c[2] - a[2]);
          const mid = [(a[0] + c[0]) / 2, (a[1] + c[1]) / 2 + 0.3 + dist * 0.18, (a[2] + c[2]) / 2 + 0.3];
          const pts = [];
          for (let q = 0; q <= 24; q++) {
            const u = q / 24;
            const iu = 1 - u;
            pts.push([iu * iu * a[0] + 2 * iu * u * mid[0] + u * u * c[0], iu * iu * a[1] + 2 * iu * u * mid[1] + u * u * c[1], iu * iu * a[2] + 2 * iu * u * mid[2] + u * u * c[2]]);
          }
          const col = f.role === "cold" ? COL.coldHi : f.role === "hot" ? COL.hot : COL.signal;
          b.line(pts, { color: COL.insulation, width: 0.05, pipe: true });
          b.glowLine(pts, col, 0.012, 0.55);
          tubeFlow(b, pts, time, { count: clamp(Math.round(dist * 9), 8, 40), speed: f.speed * 0.25, size: 0.032, color: col, seed: fi * 13 });
          if (f.label && fi < 4) b.label(samplePath(makePath(pts), 0.5), f.label, { dx: fi % 2 ? -80 : 80, dy: -60, color: col, alpha: smoothstep(0.35 + fi * 0.08, 0.5 + fi * 0.08, t) });
        });
        if (spec.nodes.length) {
          const shellStyle = { shellAlpha: lerp(0.9, 0.12, peel), frontAlpha: 0.9 * (1 - peel * 0.8), peel, display: false, shellColor: [206, 216, 228] };
          buildShell(b, center, W, H, D, shellStyle);
        }
        spec.nodes.slice(0, 6).forEach((n, i) => {
          if (!n.label) return;
          const right = n.x >= center[0];
          b.label([n.x, n.y + n.h / 2, n.z + n.d / 2], n.label, {
            dx: right ? 110 : -110,
            dy: i % 2 ? 70 : -70,
            color: ROLE_COLORS[n.role] === COL.metal ? COL.metalHi : ROLE_COLORS[n.role] || COL.metalHi,
            alpha: smoothstep(0.3 + i * 0.06, 0.44 + i * 0.06, t) * (0.25 + 0.75 * peel),
          });
        });
      },
    };
  }

  // ------------------------------------------------------------------ shared 3D preset helpers
  function mapAxis(c, axis, a, u, v) {
    return axis === "x"
      ? [c[0] + a, c[1] + u, c[2] + v]
      : axis === "y"
        ? [c[0] + u, c[1] + a, c[2] + v]
        : [c[0] + u, c[1] + v, c[2] + a];
  }

  function loftFrustum(b, c0, r0, c1, r1, axis, style, seg = 24, opts = {}) {
    const aStart = opts.arcStart ?? 0;
    const aEnd = opts.arcEnd ?? TAU;
    const span = aEnd - aStart;
    const isFull = Math.abs(span - TAU) < 1e-4;
    const steps = Math.max(4, seg);
    const ring0 = [];
    const ring1 = [];
    for (let i = 0; i <= steps; i++) {
      const th = aStart + (i / steps) * span;
      const cs = Math.cos(th);
      const sn = Math.sin(th);
      ring0.push(mapAxis(c0, axis, 0, r0 * cs, r0 * sn));
      ring1.push(mapAxis(c1, axis, 0, r1 * cs, r1 * sn));
    }
    const mid = [(c0[0] + c1[0]) / 2, (c0[1] + c1[1]) / 2, (c0[2] + c1[2]) / 2];
    for (let i = 0; i < steps; i++) {
      const th = aStart + ((i + 0.5) / steps) * span;
      const out = mapAxis(mid, axis, 0, Math.cos(th) * 4, Math.sin(th) * 4);
      const q = [ring0[i], ring1[i], ring1[i + 1], ring0[i + 1]];
      b.face(orient(q, out), style);
    }
    if (!isFull && opts.cutEdgeColor) {
      b.glowLine([ring0[0], ring1[0]], opts.cutEdgeColor, opts.cutEdgeWidth || 0.012, opts.cutEdgeAlpha ?? 0.65);
      b.glowLine([ring0[steps], ring1[steps]], opts.cutEdgeColor, opts.cutEdgeWidth || 0.012, opts.cutEdgeAlpha ?? 0.65);
    }
    if (isFull && opts.cap0 && r0 > 1e-3) {
      b.face(orient(ring0.slice(0, steps), mapAxis(c0, axis, -2, 0, 0)), opts.capStyle || style);
    }
    if (isFull && opts.cap1 && r1 > 1e-3) {
      b.face(orient(ring1.slice(0, steps), mapAxis(c1, axis, 2, 0, 0)), opts.capStyle || style);
    }
  }

  function gearWheel(b, c, axis, rOuter, rRoot, thick, teeth, rot, style) {
    const h = thick / 2;
    const n = Math.max(6, Math.round(teeth));
    const discSeg = Math.min(24, Math.max(12, n));
    b.cylinder(c, axis, rRoot, thick, style, discSeg);
    const toothHalfW = (TAU / n) * 0.24;
    for (let i = 0; i < n; i++) {
      const a0 = rot + (i / n) * TAU;
      const aL = a0 - toothHalfW;
      const aR = a0 + toothHalfW;
      const aTL = a0 - toothHalfW * 0.68;
      const aTR = a0 + toothHalfW * 0.68;
      const rIn = rRoot * 0.94;
      const pBL = mapAxis(c, axis, -h, rIn * Math.cos(aL), rIn * Math.sin(aL));
      const pBR = mapAxis(c, axis, -h, rIn * Math.cos(aR), rIn * Math.sin(aR));
      const pFL = mapAxis(c, axis, h, rIn * Math.cos(aL), rIn * Math.sin(aL));
      const pFR = mapAxis(c, axis, h, rIn * Math.cos(aR), rIn * Math.sin(aR));
      const tBL = mapAxis(c, axis, -h, rOuter * Math.cos(aTL), rOuter * Math.sin(aTL));
      const tBR = mapAxis(c, axis, -h, rOuter * Math.cos(aTR), rOuter * Math.sin(aTR));
      const tFL = mapAxis(c, axis, h, rOuter * Math.cos(aTL), rOuter * Math.sin(aTL));
      const tFR = mapAxis(c, axis, h, rOuter * Math.cos(aTR), rOuter * Math.sin(aTR));
      const out = mapAxis(c, axis, 0, Math.cos(a0) * 5, Math.sin(a0) * 5);
      b.face(orient([tBL, tFL, tFR, tBR], out), style);
      b.face(orient([pFL, tFL, tFR, pFR], mapAxis(c, axis, 3, 0, 0)), style);
      b.face(orient([pBL, pBR, tBR, tBL], mapAxis(c, axis, -3, 0, 0)), style);
    }
  }

  function ellipsoid(b, c, rx, ry, rz, style, uSeg = 16, vSeg = 10, opts = {}) {
    const phiStart = opts.phiStart ?? 0;
    const phiEnd = opts.phiEnd ?? TAU;
    const thStart = opts.thStart ?? 0.08;
    const thEnd = opts.thEnd ?? Math.PI - 0.08;
    const pt = (u, v) => {
      const th = lerp(thStart, thEnd, v);
      const ph = lerp(phiStart, phiEnd, u);
      const st = Math.sin(th);
      return [c[0] + rx * st * Math.cos(ph), c[1] + ry * Math.cos(th), c[2] + rz * st * Math.sin(ph)];
    };
    for (let iv = 0; iv < vSeg; iv++) {
      const v0 = iv / vSeg;
      const v1 = (iv + 1) / vSeg;
      for (let iu = 0; iu < uSeg; iu++) {
        const u0 = iu / uSeg;
        const u1 = (iu + 1) / uSeg;
        const p00 = pt(u0, v0);
        const p10 = pt(u1, v0);
        const p11 = pt(u1, v1);
        const p01 = pt(u0, v1);
        const mid = centroid([p00, p10, p11, p01]);
        const out = [c[0] + (mid[0] - c[0]) * 4, c[1] + (mid[1] - c[1]) * 4, c[2] + (mid[2] - c[2]) * 4];
        b.face(orient([p00, p10, p11, p01], out), style);
      }
    }
  }

  // ------------------------------------------------------------------ preset registry & public API
  const DEFAULT_LEGEND = { cold: "低温 / 吸热", hot: "高温 / 放热" };
  const presetRegistry = new Map();

  function registerPreset(id, def) {
    const key = String(id || "").trim().toLowerCase();
    if (!key || !def || typeof def.plan !== "function") return false;
    const stageNames =
      Array.isArray(def.stageNames) && def.stageNames.length === 5
        ? def.stageNames.map((s) => String(s || ""))
        : CUSTOM_STAGE_NAMES.slice();
    const leg = def.legend && typeof def.legend === "object" ? def.legend : {};
    presetRegistry.set(key, {
      id: key,
      label: String(def.label || key),
      stageNames,
      legend: {
        cold: String(leg.cold || DEFAULT_LEGEND.cold),
        hot: String(leg.hot || DEFAULT_LEGEND.hot),
      },
      plan: def.plan,
    });
    return true;
  }

  registerPreset("ac_heat_pump", {
    label: "空调热量搬运",
    stageNames: AC_STAGE_NAMES,
    legend: DEFAULT_LEGEND,
    plan: planAC,
  });

  function resolvePreset(sc) {
    const raw = String((sc && sc.cutaway_preset) || "").trim().toLowerCase();
    if (raw === "custom") return "custom";
    if (raw && presetRegistry.has(raw)) return raw;
    if (!raw && sc && sc.cutaway_spec && typeof sc.cutaway_spec === "object") return "custom";
    return "ac_heat_pump";
  }

  function resolveStage(sc) {
    return clamp(parseInt(sc && sc.cutaway_stage, 10) || 1, 1, 5);
  }

  function stageName(sc) {
    const preset = resolvePreset(sc);
    const stage = resolveStage(sc);
    const reg = presetRegistry.get(preset);
    const names = reg ? reg.stageNames : CUSTOM_STAGE_NAMES;
    return names[stage - 1] || CUSTOM_STAGE_NAMES[stage - 1];
  }

  function getLegend(sc) {
    const preset = resolvePreset(sc);
    const reg = presetRegistry.get(preset);
    if (reg && reg.legend) return { cold: reg.legend.cold, hot: reg.legend.hot };
    return { cold: DEFAULT_LEGEND.cold, hot: DEFAULT_LEGEND.hot };
  }

  function listPresets() {
    return Array.from(presetRegistry.values()).map((p) => ({
      id: p.id,
      label: p.label,
      stageNames: p.stageNames.slice(),
      legend: { cold: p.legend.cold, hot: p.legend.hot },
    }));
  }

  function sanitizeView(v, W, H) {
    const x = num(v && v.x, 0, 0, W);
    const y = num(v && v.y, 0, 0, H);
    const w = num(v && v.w, W, 40, W);
    const h = num(v && v.h, H, 40, H);
    return { x, y, w: Math.min(w, W - x), h: Math.min(h, H - y) };
  }

  const engine = {
    version: "1.1.0",
    lastStats: null,
    stageName,
    resolvePreset,
    resolveStage,
    registerPreset,
    getLegend,
    listPresets,
    AC_STAGE_NAMES: AC_STAGE_NAMES.slice(),
    _kit: {
      TAU,
      clamp,
      lerp,
      fract,
      easeOutCubic,
      easeInOutCubic,
      smoothstep,
      hash1,
      num,
      COL,
      ROLE_COLORS,
      rgba,
      mixc,
      scalec,
      newell,
      centroid,
      orient,
      boxFaces,
      makePath,
      samplePath,
      pathS,
      tubeFlow,
      buildShell,
      glowSprite,
      loftFrustum,
      gearWheel,
      ellipsoid,
    },
    render(ctx, opts) {
      const o = opts || {};
      const W = num(o.width, 1080, 16, 8192);
      const H = num(o.height, 1920, 16, 8192);
      const dpr = num(o.dpr, 1, 1, 3);
      const view = sanitizeView(o.view, W, H);
      const sc = o.scene || {};
      const dur = num(o.durationMs, 4000, 1, 1e8);
      const localMs = num(o.localMs, 0, 0, 1e8);
      const t = clamp(localMs / dur, 0, 1);
      const time = localMs / 1000;
      const preset = resolvePreset(sc);
      const stage = resolveStage(sc);
      const portrait = view.h > view.w * 1.08;

      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.globalCompositeOperation = "source-over";
      ctx.globalAlpha = 1;
      drawBackdrop(ctx, W, H, view, time);

      const reg = presetRegistry.get(preset);
      const plan =
        preset === "custom"
          ? planCustom(sc.cutaway_spec, stage, t, time)
          : reg
            ? reg.plan(stage, t, time, portrait)
            : planAC(stage, t, time, portrait);
      const cam = makeCamera(view, plan.camera);
      const b = new Builder(cam);
      plan.build(b);

      ctx.save();
      ctx.beginPath();
      ctx.rect(view.x, view.y, view.w, view.h);
      ctx.clip();
      drawFloor(ctx, cam, plan.floor);
      drawItems(ctx, b);
      drawFx(ctx, b);
      drawFeather(ctx, view, Math.min(64, view.h * 0.08));
      ctx.restore();
      drawVignette(ctx, W, H);
      drawLabels(ctx, b.labels, view);

      engine.lastStats = {
        preset,
        stage,
        stage_name: stageName(sc),
        legend: getLegend(sc),
        portrait,
        faces: b.stats.faces,
        lines: b.stats.lines,
        particles: b.stats.particles,
        glows: b.stats.glows,
        labels: b.labels.length,
        view,
      };
      return engine.lastStats;
    },
  };

  window.CutawayEngine = engine;
})();
