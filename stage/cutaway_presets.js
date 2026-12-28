/*
 * Museum-grade built-in 5-stage 3D studio cutaway presets registered on window.CutawayEngine:
 *   1. jet_engine        — Turbofan jet engine (bypass cold air + hot core combustion)
 *   2. heart_circulation — Human 4-chamber heart & pulmonary/systemic dual loop
 *   3. mechanical_watch  — Swiss lever escapement, mainspring gear train & hairspring balance
 *   4. chip_transistor   — Planar MOSFET gate electric field, inversion channel & 0/1 array
 *
 * 100% offline, deterministic pure functions of (stage, t, time, portrait); zero Math.random / rAF.
 */
(() => {
  "use strict";

  const Engine = window.CutawayEngine;
  if (!Engine || !Engine._kit) return;

  const {
    TAU,
    clamp,
    lerp,
    fract,
    easeOutCubic,
    easeInOutCubic,
    smoothstep,
    hash1,
    COL,
    mixc,
    scalec,
    makePath,
    samplePath,
    tubeFlow,
    loftFrustum,
    gearWheel,
    ellipsoid,
  } = Engine._kit;

  // =========================================================================
  // 1. JET ENGINE (喷气式涡扇发动机)
  // =========================================================================
  function buildTurbofan(b, st) {
    const time = st.time;
    const peel = clamp(st.peel ?? 1, 0, 1);
    const fanAngle = time * 7.4;
    const coreAngle = time * 13.5;

    // Coaxial central drive shaft linking rear turbine -> front fan
    b.cylinder([-0.15, 0, 0], "x", 0.14, 4.75, {
      color: [165, 180, 200],
      gloss: 0.72,
      edgeAlpha: 0.28,
      emissive: st.shaftGlow ? { color: COL.hot, k: 0.22 * st.shaftGlow } : null,
    }, 18);

    // Spinner nose cone
    loftFrustum(b, [-3.12, 0, 0], 0.04, [-2.42, 0, 0], 0.34, "x", {
      color: [56, 68, 86],
      gloss: 0.85,
      edgeAlpha: 0.25,
    }, 20, { cap1: true });
    // Spiral spinner stripe
    const spPts = [];
    for (let i = 0; i <= 14; i++) {
      const f = i / 14;
      const th = fanAngle + f * 3.8;
      const r = lerp(0.05, 0.31, f);
      spPts.push([lerp(-3.08, -2.46, f), r * Math.cos(th), r * Math.sin(th)]);
    }
    b.line(spPts, { color: COL.coldHi, width: 0.022, alpha: 0.9 });

    // Front large titanium fan blades (16 wide-chord swept blades)
    const fx = -2.36;
    for (let k = 0; k < 16; k++) {
      const a = fanAngle + (k / 16) * TAU;
      const blade = [
        [0.32, a - 0.12, -0.10],
        [1.42, a - 0.22, -0.02],
        [1.42, a + 0.16, 0.14],
        [0.32, a + 0.12, 0.08],
      ].map(([r, th, dx]) => [fx + dx, r * Math.cos(th), r * Math.sin(th)]);
      b.face(blade, {
        color: [142, 160, 184],
        twoSided: true,
        gloss: 0.65,
        edgeAlpha: 0.38,
        edgeColor: COL.coldHi,
        ambient: 0.44,
      });
    }

    // Core inner casing & tapered multi-stage axial compressor (5 stages)
    if (st.internals) {
      const compStages = [
        { x: -1.45, r: 0.80, blades: 14, dir: 1 },
        { x: -1.10, r: 0.72, blades: 16, dir: -1 },
        { x: -0.76, r: 0.65, blades: 16, dir: 1 },
        { x: -0.44, r: 0.59, blades: 18, dir: -1 },
        { x: -0.14, r: 0.54, blades: 18, dir: 1 },
      ];
      compStages.forEach((cs, idx) => {
        const rot = coreAngle * cs.dir + idx * 0.4;
        b.cylinder([cs.x, 0, 0], "x", 0.26, 0.14, { color: [108, 124, 146], gloss: 0.6, edgeAlpha: 0.22 }, 16);
        const tint = mixc([145, 168, 195], COL.coldHi, 0.18 + idx * 0.08);
        for (let k = 0; k < cs.blades; k++) {
          const a = rot + (k / cs.blades) * TAU;
          const bPts = [
            [0.25, a - 0.09, -0.05],
            [cs.r, a - 0.14, -0.01],
            [cs.r, a + 0.10, 0.06],
            [0.25, a + 0.09, 0.04],
          ].map(([r, th, dx]) => [cs.x + dx, r * Math.cos(th), r * Math.sin(th)]);
          b.face(bPts, { color: tint, twoSided: true, gloss: 0.55, edgeAlpha: 0.3, ambient: 0.45 });
        }
      });

      // Annular combustor chamber with glowing amber plasma ring
      const burnPulse = 0.72 + 0.28 * Math.sin(time * 9.0);
      const combHeat = st.combHeat ?? 1.0;
      loftFrustum(b, [0.16, 0, 0], 0.56, [1.20, 0, 0], 0.62, "x", {
        color: [98, 72, 62],
        alpha: 0.45,
        twoSided: true,
        edgeAlpha: 0.32,
        edgeColor: COL.hot,
        emissive: { color: COL.hotHi, k: 0.48 * combHeat * burnPulse },
      }, 20, { arcStart: Math.PI * 0.35, arcEnd: Math.PI * 1.95 });

      // Fuel injector nozzles + plasma fire rings inside combustor
      for (let k = 0; k < 8; k++) {
        const th = (k / 8) * TAU;
        const pInj = [0.34, 0.44 * Math.cos(th), 0.44 * Math.sin(th)];
        b.cylinder(pInj, "x", 0.04, 0.18, { color: COL.copperHi, gloss: 0.7, edgeAlpha: 0.3 }, 8);
        if (combHeat > 0.1) {
          b.glow([0.72, 0.42 * Math.cos(th + time * 1.6), 0.42 * Math.sin(th + time * 1.6)], COL.hotHi, 0.36 + 0.08 * burnPulse, 0.45 * combHeat);
        }
      }
      if (combHeat > 0.1) {
        b.glow([0.74, 0, 0], COL.hot, 1.05, 0.32 * combHeat * burnPulse);
      }

      // 2-stage High & Low-Pressure Turbines driven by hot gas
      [
        { x: 1.50, r: 0.66, blades: 16, glow: 0.42 },
        { x: 1.92, r: 0.78, blades: 18, glow: 0.28 },
      ].forEach((tb, idx) => {
        const rot = coreAngle * 0.9 + idx * 0.35;
        b.cylinder([tb.x, 0, 0], "x", 0.26, 0.16, {
          color: [120, 96, 86],
          gloss: 0.55,
          edgeAlpha: 0.25,
          emissive: { color: COL.hot, k: tb.glow * combHeat },
        }, 16);
        for (let k = 0; k < tb.blades; k++) {
          const a = rot + (k / tb.blades) * TAU;
          const bPts = [
            [0.25, a - 0.08, -0.05],
            [tb.r, a - 0.12, 0.02],
            [tb.r, a + 0.11, 0.08],
            [0.25, a + 0.08, 0.04],
          ].map(([r, th, dx]) => [tb.x + dx, r * Math.cos(th), r * Math.sin(th)]);
          b.face(bPts, {
            color: [176, 134, 108],
            twoSided: true,
            gloss: 0.5,
            edgeAlpha: 0.32,
            emissive: { color: COL.hotHi, k: tb.glow * 0.65 * combHeat },
          });
        }
      });

      // Inner core exhaust cone & nozzle
      loftFrustum(b, [2.15, 0, 0], 0.34, [3.22, 0, 0], 0.06, "x", {
        color: [84, 92, 108],
        gloss: 0.6,
        edgeAlpha: 0.25,
        emissive: { color: COL.hot, k: 0.22 * combHeat },
      }, 18);
      loftFrustum(b, [2.12, 0, 0], 0.84, [3.05, 0, 0], 0.62, "x", {
        color: [74, 84, 100],
        alpha: lerp(0.94, 0.32, peel),
        twoSided: true,
        edgeAlpha: 0.38,
        edgeColor: COL.hot,
      }, 22, { arcStart: peel > 0.2 ? Math.PI * 0.42 : 0, arcEnd: peel > 0.2 ? Math.PI * 2.02 : TAU });
    }

    // Outer sculpted titanium nacelle cowling with smooth cutaway peel
    const arcOpen = peel * Math.PI * 0.86;
    const arcStart = 0.28 + arcOpen * 0.65;
    const arcEnd = TAU + 0.28 - arcOpen * 0.35;
    const nacStyle = {
      color: [192, 206, 224],
      alpha: lerp(0.95, 0.34, peel),
      twoSided: true,
      layer: "shell",
      gloss: 0.62,
      ambient: 0.46,
      edgeAlpha: 0.38,
      edgeColor: [232, 242, 255],
      backAlpha: 0.42,
    };
    const cutOpts = peel > 0.08
      ? { arcStart, arcEnd, cutEdgeColor: COL.coldHi, cutEdgeWidth: 0.015, cutEdgeAlpha: 0.65 * peel }
      : {};
    loftFrustum(b, [-3.02, 0, 0], 1.50, [-2.42, 0, 0], 1.66, "x", nacStyle, 28, cutOpts);
    loftFrustum(b, [-2.42, 0, 0], 1.66, [0.35, 0, 0], 1.64, "x", nacStyle, 28, cutOpts);
    loftFrustum(b, [0.35, 0, 0], 1.64, [2.25, 0, 0], 1.28, "x", nacStyle, 28, cutOpts);

    // Metallic intake leading-edge highlight ring
    const lip = [];
    for (let i = 0; i <= 36; i++) {
      const th = (i / 36) * TAU;
      lip.push([-3.02, 1.50 * Math.cos(th), 1.50 * Math.sin(th)]);
    }
    b.line(lip, { color: [226, 236, 248], width: 0.036, pipe: true });
  }

  function addJetStreams(b, time, opts) {
    const bypass = opts.bypass ?? 1;
    const core = opts.core ?? 1;
    // Cold outer bypass streams (~80% thrust)
    if (bypass > 0.05) {
      const lanes = [
        { ang: 0.25, r: 1.24 },
        { ang: 1.05, r: 1.24 },
        { ang: 2.35, r: 1.24 },
        { ang: 3.65, r: 1.24 },
        { ang: 4.95, r: 1.24 },
        { ang: -0.55, r: 1.20 },
      ];
      lanes.forEach((ln, li) => {
        const pts = [];
        for (let q = 0; q <= 22; q++) {
          const u = q / 22;
          const x = lerp(-4.5, 4.8, u);
          const r = u < 0.2 ? lerp(1.52, ln.r, u / 0.2) : u > 0.72 ? lerp(ln.r, 1.04, (u - 0.72) / 0.28) : ln.r;
          const swirl = ln.ang + 0.14 * Math.sin(u * 4 + time * 1.4 + li);
          pts.push([x, r * Math.cos(swirl), r * Math.sin(swirl)]);
        }
        b.glowLine(pts, COL.cold, 0.014, 0.34 * bypass);
        tubeFlow(b, pts, time, {
          count: 14,
          speed: 0.32,
          size: 0.038,
          color: COL.coldHi,
          alpha: 0.88 * bypass,
          seed: 17 + li * 7,
        });
      });
    }
    // Hot core combustion + jet exhaust stream
    if (core > 0.05) {
      const coreLanes = [0.0, 1.57, 3.14, 4.71];
      coreLanes.forEach((ang, li) => {
        const pts = [];
        for (let q = 0; q <= 26; q++) {
          const u = q / 26;
          const x = lerp(-3.6, 5.2, u);
          const r = u < 0.38 ? lerp(0.72, 0.42, u / 0.38) : u < 0.65 ? 0.46 : lerp(0.46, 0.24, (u - 0.65) / 0.35);
          const sw = ang + u * 2.2 + time * 0.4;
          pts.push([x, r * Math.cos(sw), r * Math.sin(sw)]);
        }
        tubeFlow(b, pts, time, {
          count: 22,
          speed: 0.38,
          size: 0.036,
          colorAt: (s) => {
            if (s < 0.30) return COL.coldHi;
            if (s < 0.44) return mixc(COL.coldHi, COL.hot, (s - 0.30) / 0.14);
            return mixc(COL.hotHi, COL.hot, clamp((s - 0.44) * 1.6, 0, 1));
          },
          alpha: 0.94 * core,
          seed: 80 + li * 11,
        });
      });
      // Exhaust shock diamonds
      for (let d = 0; d < 3; d++) {
        const dx = 3.35 + d * 0.56 + 0.06 * Math.sin(time * 12 + d);
        b.glow([dx, 0, 0], d === 0 ? mixc(COL.hotHi, COL.white, 0.35) : COL.hot, 0.58 - d * 0.12, (0.48 - d * 0.1) * core);
      }
    }
  }

  function planJetEngine(stage, t, time, portrait) {
    const e = easeInOutCubic(t);
    if (stage === 1) {
      return {
        camera: { target: [-0.2, 0, 0], yaw: lerp(-0.62, -0.28, e), pitch: 0.22, fitW: portrait ? 7.6 : 9.4, fitH: portrait ? 6.2 : 5.4 },
        floor: { y: -2.3, target: [0, 0, 0], step: 1.0, n: 12, shadows: [{ x: 0, z: 0, r: 3.4 }] },
        build(b) {
          buildTurbofan(b, { time, peel: 0, internals: false, combHeat: 0.8 });
          addJetStreams(b, time, { bypass: 0.85, core: 0.75 });
          b.label([-2.8, 1.45, 0.3], "巨大钛合金前风扇", { dx: -110, dy: -80, color: COL.coldHi, alpha: smoothstep(0.2, 0.38, t) });
          b.label([3.6, 0.2, 0], "高速喷流推力", { dx: 90, dy: -60, color: COL.hot, alpha: smoothstep(0.38, 0.55, t) });
        },
      };
    }
    if (stage === 2) {
      const peel = easeOutCubic(clamp((t - 0.05) / 0.52, 0, 1));
      return {
        camera: { target: [0.0, 0, 0], yaw: lerp(-0.56, -0.24, e), pitch: lerp(0.28, 0.20, e), fitW: portrait ? 7.4 : 9.0, fitH: portrait ? 5.8 : 5.2 },
        floor: { y: -2.3, target: [0, 0, 0], step: 1.0, n: 12, shadows: [{ x: 0, z: 0, r: 3.5 }] },
        build(b) {
          buildTurbofan(b, { time, peel, internals: true, combHeat: 0.75 * peel, shaftGlow: peel });
          addJetStreams(b, time, { bypass: 0.55, core: 0.6 * peel });
          b.label([-2.3, 1.35, 0.3], "前风扇", { dx: -95, dy: -80, color: COL.coldHi, alpha: smoothstep(0.45, 0.62, t) });
          b.label([-0.75, 0.75, 0.2], "多级压气机", { dx: -40, dy: -110, color: COL.metalHi, alpha: smoothstep(0.55, 0.72, t) });
          b.label([0.72, 0.65, 0.2], "环形燃烧室", { dx: 85, dy: -90, color: COL.hot, alpha: smoothstep(0.65, 0.82, t) });
        },
      };
    }
    if (stage === 3) {
      return {
        camera: { target: [-0.85, 0.05, 0], yaw: lerp(-0.72, -0.44, e), pitch: 0.18, fitW: portrait ? 4.4 : 5.2, fitH: portrait ? 4.0 : 3.4 },
        floor: { y: -2.1, target: [-0.8, 0, 0], step: 0.8, n: 10, shadows: [] },
        build(b) {
          buildTurbofan(b, { time, peel: 1, internals: true, combHeat: 0.6 });
          addJetStreams(b, time, { bypass: 0.35, core: 1.0 });
          b.label([-1.4, 0.82, 0.2], "低压→高压逐级压缩", { dx: -90, dy: -85, color: COL.coldHi, alpha: smoothstep(0.2, 0.38, t) });
          b.label([-0.15, -0.58, 0.2], "空气密度骤增升温", { dx: 95, dy: 75, color: COL.hot, alpha: smoothstep(0.45, 0.62, t) });
        },
      };
    }
    if (stage === 4) {
      return {
        camera: { target: [1.15, 0.05, 0], yaw: lerp(-0.55, -0.26, e), pitch: 0.20, fitW: portrait ? 4.6 : 5.4, fitH: portrait ? 4.2 : 3.5 },
        floor: { y: -2.1, target: [1.1, 0, 0], step: 0.8, n: 10, shadows: [] },
        build(b) {
          buildTurbofan(b, { time, peel: 1, internals: true, combHeat: 1.15, shaftGlow: 1 });
          addJetStreams(b, time, { bypass: 0.25, core: 1.15 });
          b.label([0.72, 0.68, 0.25], "喷油点火 · 高温燃气", { dx: -85, dy: -95, color: COL.hot, alpha: smoothstep(0.18, 0.35, t) });
          b.label([1.85, 0.78, 0.2], "涡轮做功反驱前风扇", { dx: 90, dy: -85, color: COL.hotHi, alpha: smoothstep(0.42, 0.6, t) });
        },
      };
    }
    // Stage 5: Full dual-stream thrust panorama
    return {
      camera: {
        target: [0.15, 0, 0],
        yaw: lerp(-0.42, -0.18, e),
        pitch: 0.19,
        fitW: portrait ? 8.6 : 10.6,
        fitH: portrait ? 7.2 : 5.6,
      },
      floor: { y: -2.4, target: [0.2, 0, 0], step: 1.0, n: 14, shadows: [{ x: 0, z: 0, r: 3.8 }] },
      build(b) {
        buildTurbofan(b, { time, peel: 1, internals: true, combHeat: 1.0, shaftGlow: 0.9 });
        addJetStreams(b, time, { bypass: 1.1, core: 1.1 });
        const la = (a) => smoothstep(a, a + 0.12, t);
        b.label([-2.4, 1.55, 0.25], "外涵道冷气流（~80% 推力）", { dx: -40, dy: -110, color: COL.coldHi, alpha: la(0.12) });
        b.label([0.75, 0.65, 0.25], "核心燃烧室", { dx: 65, dy: -105, color: COL.hot, alpha: la(0.26) });
        b.label([1.9, -0.78, 0.2], "涡轮→传动轴", { dx: 55, dy: 95, color: COL.metalHi, alpha: la(0.4) });
        b.label([3.6, 0.1, 0], "核心高温高速喷流", { dx: 55, dy: -75, color: COL.hotHi, alpha: la(0.52) });
      },
    };
  }

  Engine.registerPreset("jet_engine", {
    label: "喷气式涡扇发动机",
    stageNames: ["涡扇悬停", "机匣剖开", "压气机增压", "燃烧与涡轮", "双涵道推力"],
    legend: { cold: "低温进气 / 涵道", hot: "高温燃气 / 推力" },
    plan: planJetEngine,
  });

  // =========================================================================
  // 2. HEART CIRCULATION (人体心脏双循环)
  // =========================================================================
  const OXY_COL = mixc(COL.hot, [244, 63, 94], 0.55);
  const OXY_HI = mixc(COL.hotHi, [251, 113, 133], 0.55);

  function heartbeatPulse(time) {
    const ph = fract(time * 1.18);
    // Double-bump lub-dub cardiac pulse (atrial kick + ventricular systole)
    const atrial = Math.exp(-Math.pow((ph - 0.14) / 0.06, 2));
    const vent = Math.exp(-Math.pow((ph - 0.30) / 0.085, 2));
    return { atrial, vent, beat: Math.max(atrial * 0.55, vent) };
  }

  function buildHeartCore(b, o, st) {
    const P = (x, y, z) => [o[0] + x, o[1] + y, o[2] + z];
    const hb = heartbeatPulse(st.time);
    const s = 1 + 0.048 * hb.vent;
    const peel = clamp(st.peel ?? 1, 0, 1);

    // Great vessels: Superior/Inferior Vena Cava (viewer's LEFT = anatomical RIGHT)
    const svcPts = [P(-1.05, 2.15, -0.15), P(-0.95, 1.35, -0.1), P(-0.85, 0.68, -0.05)];
    const ivcPts = [P(-0.98, -1.95, -0.15), P(-0.92, -0.85, -0.12), P(-0.82, 0.15, -0.08)];
    const paPts = [P(-0.32, -0.25, 0.18), P(-0.22, 0.72, 0.25), P(-0.08, 1.48, 0.14), P(-1.02, 1.72, 0.05)];
    const paR = [P(-0.08, 1.48, 0.14), P(0.95, 1.62, -0.12)];

    // Aortic Arch (red-amber) & Pulmonary Veins returning to Left Atrium
    const aortaPts = [
      P(0.32, -0.15, 0.08),
      P(0.25, 0.85, 0.02),
      P(0.18, 1.72, -0.06),
      P(-0.28, 2.02, -0.18),
      P(-0.62, 1.78, -0.35),
      P(-0.55, 0.45, -0.52),
      P(-0.42, -1.85, -0.50),
    ];
    const pvPts = [P(1.82, 0.88, -0.18), P(1.22, 0.72, -0.10), P(0.75, 0.58, -0.02)];

    b.line(svcPts, { color: mixc(COL.cold, [42, 74, 112], 0.52), width: 0.24, pipe: true });
    b.line(ivcPts, { color: mixc(COL.cold, [42, 74, 112], 0.52), width: 0.24, pipe: true });
    b.line(paPts, { color: mixc(COL.cold, [46, 86, 126], 0.48), width: 0.22, pipe: true });
    b.line(paR, { color: mixc(COL.cold, [46, 86, 126], 0.48), width: 0.19, pipe: true });
    b.line(aortaPts, { color: mixc(OXY_COL, [132, 42, 46], 0.42), width: 0.27, pipe: true });
    b.line(pvPts, { color: mixc(OXY_COL, [132, 42, 46], 0.44), width: 0.19, pipe: true });
    // Carotid/subclavian top branches on Aortic Arch
    [[-0.02, 2.02, -0.10], [-0.26, 2.06, -0.16], [-0.46, 1.98, -0.24]].forEach(([bx, by, bz]) => {
      b.line([P(bx, by, bz), P(bx - 0.05, by + 0.52, bz)], { color: mixc(OXY_COL, [120, 42, 46], 0.45), width: 0.10, pipe: true });
    });

    // Four sculpted internal chambers + muscular interventricular septum
    if (st.internals) {
      const raScale = 1 + 0.06 * hb.atrial;
      const rvScale = 1 + 0.06 * hb.vent;
      // Right Atrium (viewer's left-top, cool cyan-blue)
      ellipsoid(b, P(-0.76, 0.54, 0.02), 0.48 * raScale, 0.44 * raScale, 0.44, {
        color: mixc(COL.cold, [30, 64, 102], 0.5),
        alpha: 0.72,
        twoSided: true,
        edgeAlpha: 0.25,
        edgeColor: COL.coldHi,
        emissive: { color: COL.cold, k: 0.28 + 0.15 * hb.atrial },
      }, 12, 8);
      // Right Ventricle (viewer's left-bottom)
      ellipsoid(b, P(-0.52, -0.58, 0.06), 0.54 * rvScale, 0.72 * rvScale, 0.48, {
        color: mixc(COL.cold, [26, 56, 94], 0.52),
        alpha: 0.75,
        twoSided: true,
        edgeAlpha: 0.25,
        edgeColor: COL.coldHi,
        emissive: { color: COL.cold, k: 0.30 + 0.18 * hb.vent },
      }, 12, 8);
      // Left Atrium (viewer's right-top, crimson-amber)
      ellipsoid(b, P(0.70, 0.56, -0.02), 0.46 * raScale, 0.42 * raScale, 0.42, {
        color: mixc(OXY_COL, [110, 32, 42], 0.45),
        alpha: 0.74,
        twoSided: true,
        edgeAlpha: 0.25,
        edgeColor: OXY_HI,
        emissive: { color: OXY_COL, k: 0.30 + 0.16 * hb.atrial },
      }, 12, 8);
      // Thick Muscular Left Ventricle (viewer's right-bottom)
      ellipsoid(b, P(0.46, -0.62, 0.04), 0.56 * rvScale, 0.80 * rvScale, 0.52, {
        color: mixc(OXY_COL, [104, 28, 38], 0.42),
        alpha: 0.8,
        twoSided: true,
        edgeAlpha: 0.28,
        edgeColor: OXY_HI,
        emissive: { color: OXY_HI, k: 0.34 + 0.22 * hb.vent },
      }, 14, 9);

      // Muscular interventricular septum wall dividing blue/red sides cleanly
      b.box(P(-0.02, -0.35, 0.04), 0.18, 1.55, 0.72, {
        color: [142, 68, 76],
        alpha: 0.88,
        edgeAlpha: 0.25,
        gloss: 0.3,
      });

      // Animated Tricuspid (left) & Mitral (right) valve leaflets opening in diastole / snapping shut in systole
      const vOpen = 1 - hb.vent;
      const flapY = -0.02 - 0.16 * vOpen;
      [
        { x: -0.64, col: COL.coldHi },
        { x: 0.58, col: OXY_HI },
      ].forEach((vl) => {
        b.face([P(vl.x - 0.22, 0.08, -0.14), P(vl.x - 0.04, flapY, 0.12), P(vl.x - 0.04, flapY, -0.14), P(vl.x - 0.22, 0.08, 0.12)], {
          color: [232, 224, 218],
          twoSided: true,
          edgeAlpha: 0.5,
          edgeColor: vl.col,
          ambient: 0.6,
        });
        b.face([P(vl.x + 0.22, 0.08, -0.14), P(vl.x + 0.04, flapY, 0.12), P(vl.x + 0.04, flapY, -0.14), P(vl.x + 0.22, 0.08, 0.12)], {
          color: [232, 224, 218],
          twoSided: true,
          edgeAlpha: 0.5,
          edgeColor: vl.col,
          ambient: 0.6,
        });
      });
    }

    // Translucent sculpted outer myocardium shell peeling open on front face
    const shellAlpha = lerp(0.82, 0.18, peel);
    const phiStart = peel > 0.08 ? Math.PI * (0.28 + 0.55 * peel) : 0;
    const phiEnd = peel > 0.08 ? TAU + Math.PI * (0.28 - 0.42 * peel) : TAU;
    ellipsoid(b, P(0.0, -0.12, 0), 1.48 * s, 1.66 * s, 1.18 * s, {
      color: [176, 68, 76],
      alpha: shellAlpha,
      twoSided: true,
      layer: "shell",
      gloss: 0.52,
      ambient: 0.42,
      edgeAlpha: 0.28,
      edgeColor: [248, 180, 180],
      backAlpha: 0.45,
      emissive: { color: OXY_COL, k: 0.14 + 0.12 * hb.beat },
    }, 18, 12, { phiStart, phiEnd });

    // Internal blood flow paths for stages 2-5
    const rightFlow = [
      P(-1.02, 2.05, -0.14),
      P(-0.84, 0.62, -0.02),
      P(-0.62, -0.06, 0.06),
      P(-0.52, -0.78, 0.10),
      P(-0.26, 0.22, 0.22),
      P(-0.10, 1.46, 0.14),
      P(-0.98, 1.70, 0.05),
    ];
    const leftFlow = [
      P(1.72, 0.85, -0.16),
      P(0.72, 0.58, 0.0),
      P(0.56, -0.08, 0.06),
      P(0.46, -0.82, 0.10),
      P(0.28, 0.65, 0.04),
      P(0.16, 1.72, -0.06),
      P(-0.34, 1.98, -0.20),
      P(-0.56, 0.50, -0.50),
      P(-0.42, -1.78, -0.48),
    ];

    if (st.showRightFlow) {
      b.glowLine(rightFlow, COL.cold, 0.018, 0.52);
      tubeFlow(b, rightFlow, st.time, { count: 44, speed: 0.26, size: 0.044, color: COL.coldHi, alpha: 0.95, seed: 3 });
    }
    if (st.showLeftFlow) {
      b.glowLine(leftFlow, OXY_COL, 0.018, 0.56);
      tubeFlow(b, leftFlow, st.time, { count: 48, speed: 0.28, size: 0.046, color: OXY_HI, alpha: 0.96, seed: 19 });
    }
    return { hb, rightFlow, leftFlow };
  }

  function planHeart(stage, t, time, portrait) {
    const e = easeInOutCubic(t);
    const C = [0, 0, 0];
    if (stage === 1) {
      return {
        camera: { target: [0, 0.1, 0], yaw: lerp(-0.48, -0.14, e), pitch: 0.16, fitW: 5.4, fitH: 5.6 },
        floor: { y: -2.5, target: [0, 0, 0], step: 0.8, n: 12, shadows: [{ x: 0, z: 0, r: 2.2 }] },
        build(b) {
          buildHeartCore(b, C, { time, peel: 0, internals: false, showRightFlow: true, showLeftFlow: true });
          b.label([-0.25, 2.02, -0.15], "主动脉弓 · 全身供血", { dx: 95, dy: -65, color: OXY_HI, alpha: smoothstep(0.2, 0.38, t) });
          b.label([-1.0, 1.4, -0.1], "上下腔静脉回血", { dx: -105, dy: -55, color: COL.coldHi, alpha: smoothstep(0.36, 0.54, t) });
        },
      };
    }
    if (stage === 2) {
      const peel = easeOutCubic(clamp((t - 0.05) / 0.52, 0, 1));
      return {
        camera: { target: [0, -0.05, 0], yaw: lerp(-0.44, -0.12, e), pitch: 0.14, fitW: 5.0, fitH: 5.2 },
        floor: { y: -2.4, target: [0, 0, 0], step: 0.8, n: 12, shadows: [{ x: 0, z: 0, r: 2.1 }] },
        build(b) {
          buildHeartCore(b, C, { time, peel, internals: true, showRightFlow: peel > 0.2, showLeftFlow: peel > 0.2 });
          b.label([-0.82, 0.56, 0.2], "右心房 / 右心室", { dx: -110, dy: -75, color: COL.coldHi, alpha: smoothstep(0.45, 0.62, t) });
          b.label([0.72, 0.58, 0.2], "左心房 / 左心室", { dx: 105, dy: -75, color: OXY_HI, alpha: smoothstep(0.55, 0.72, t) });
          b.label([0.0, -0.65, 0.3], "室间隔与瓣膜", { dx: 10, dy: 105, color: COL.metalHi, alpha: smoothstep(0.68, 0.84, t) });
        },
      };
    }
    if (stage === 3) {
      return {
        camera: { target: [-0.55, 0.15, 0.05], yaw: lerp(-0.52, -0.24, e), pitch: 0.14, fitW: 3.6, fitH: 3.8 },
        floor: { y: -2.2, target: [-0.5, 0, 0], step: 0.7, n: 10, shadows: [] },
        build(b) {
          buildHeartCore(b, C, { time, peel: 1, internals: true, showRightFlow: true, showLeftFlow: false });
          b.label([-0.85, 0.62, 0.2], "右心房接纳静脉血", { dx: -95, dy: -75, color: COL.coldHi, alpha: smoothstep(0.18, 0.36, t) });
          b.label([-0.52, -0.65, 0.25], "右心室泵入肺动脉", { dx: -95, dy: 75, color: COL.coldHi, alpha: smoothstep(0.42, 0.6, t) });
        },
      };
    }
    if (stage === 4) {
      return {
        camera: { target: [0.45, 0.15, 0.05], yaw: lerp(0.36, 0.12, e), pitch: 0.14, fitW: 3.6, fitH: 3.8 },
        floor: { y: -2.2, target: [0.4, 0, 0], step: 0.7, n: 10, shadows: [] },
        build(b) {
          buildHeartCore(b, C, { time, peel: 1, internals: true, showRightFlow: false, showLeftFlow: true });
          b.label([0.74, 0.62, 0.2], "左心房承接富氧血", { dx: 95, dy: -75, color: OXY_HI, alpha: smoothstep(0.18, 0.36, t) });
          b.label([0.48, -0.68, 0.25], "厚壁左心室高压泵出", { dx: 95, dy: 75, color: OXY_HI, alpha: smoothstep(0.42, 0.6, t) });
        },
      };
    }
    // Stage 5: Figure-8 full systemic + pulmonary dual circulation overview
    const HO = [0, 0, 0];
    const LUNG_Y = portrait ? 3.55 : 2.35;
    const BODY_Y = portrait ? -3.45 : -2.35;
    const SPAN_X = portrait ? 2.15 : 3.25;
    return {
      camera: {
        target: [0, 0.05, 0],
        yaw: lerp(-0.32, -0.12, e),
        pitch: 0.15,
        fitW: portrait ? 6.4 : 9.4,
        fitH: portrait ? 9.4 : 6.6,
      },
      floor: { y: BODY_Y - 1.1, target: [0, 0, 0], step: 1.0, n: 12, shadows: [{ x: 0, z: 0, r: 2.6 }] },
      build(b) {
        buildHeartCore(b, HO, { time, peel: 1, internals: true, showRightFlow: true, showLeftFlow: true });

        // Top Lungs capillary chamber (pulmonary gas exchange: blue -> red)
        ellipsoid(b, [-0.88, LUNG_Y, -0.1], 0.92, 0.56, 0.52, {
          color: [86, 138, 178],
          alpha: 0.34,
          twoSided: true,
          edgeAlpha: 0.32,
          edgeColor: COL.coldHi,
          emissive: { color: mixc(COL.coldHi, OXY_HI, 0.35), k: 0.2 },
        }, 12, 8);
        ellipsoid(b, [0.88, LUNG_Y, -0.1], 0.92, 0.56, 0.52, {
          color: [168, 86, 98],
          alpha: 0.34,
          twoSided: true,
          edgeAlpha: 0.32,
          edgeColor: OXY_HI,
          emissive: { color: OXY_HI, k: 0.25 },
        }, 12, 8);

        // Bottom Body Tissues capillary bed (systemic O2 delivery: red -> blue)
        b.box([0, BODY_Y, -0.1], 2.55, 0.72, 0.85, {
          color: [66, 78, 98],
          alpha: 0.36,
          twoSided: true,
          edgeAlpha: 0.35,
          edgeColor: COL.metalHi,
        });

        // Pulmonary loop (Heart RV -> Lungs -> Heart LA): blue shifts smoothly to red inside lungs!
        const pulmLoop = [
          [-0.25, 1.38, 0.15],
          [-1.55, 1.95, 0.08],
          [-1.72, LUNG_Y, -0.05],
          [-0.55, LUNG_Y + 0.18, -0.08],
          [0.55, LUNG_Y + 0.18, -0.08],
          [1.72, LUNG_Y, -0.05],
          [1.82, 1.45, -0.08],
          [0.82, 0.62, -0.02],
        ];
        b.line(pulmLoop, { color: COL.insulation, width: 0.12, pipe: true });
        b.glowLine(pulmLoop.slice(0, 4), COL.cold, 0.018, 0.55);
        b.glowLine(pulmLoop.slice(3), OXY_COL, 0.018, 0.58);
        tubeFlow(b, pulmLoop, time, {
          count: 54,
          speed: 0.20,
          size: 0.044,
          colorAt: (s) => (s < 0.38 ? COL.coldHi : s < 0.62 ? mixc(COL.coldHi, OXY_HI, (s - 0.38) / 0.24) : OXY_HI),
          seed: 41,
        });

        // Systemic loop (Heart LV Aorta -> Body Tissues -> Heart RA Vena Cava): red shifts smoothly to blue in tissues!
        const sysLoop = [
          [0.18, 1.72, -0.06],
          [SPAN_X * 0.78, 1.78, -0.18],
          [SPAN_X, -0.45, -0.12],
          [SPAN_X * 0.72, BODY_Y, -0.08],
          [0.45, BODY_Y - 0.12, -0.05],
          [-0.45, BODY_Y - 0.12, -0.05],
          [-SPAN_X * 0.72, BODY_Y, -0.08],
          [-SPAN_X, -0.45, -0.12],
          [-SPAN_X * 0.72, 1.18, -0.12],
          [-0.90, 0.62, -0.04],
        ];
        b.line(sysLoop, { color: COL.insulation, width: 0.13, pipe: true });
        b.glowLine(sysLoop.slice(0, 5), OXY_COL, 0.018, 0.58);
        b.glowLine(sysLoop.slice(4), COL.cold, 0.018, 0.55);
        tubeFlow(b, sysLoop, time, {
          count: 68,
          speed: 0.18,
          size: 0.046,
          colorAt: (s) => (s < 0.42 ? OXY_HI : s < 0.60 ? mixc(OXY_HI, COL.coldHi, (s - 0.42) / 0.18) : COL.coldHi),
          seed: 73,
        });

        const la = (a) => smoothstep(a, a + 0.12, t);
        b.label([0, LUNG_Y + 0.55, 0], "肺部换氧（静脉→动脉）", { dx: 70, dy: -60, color: OXY_HI, alpha: la(0.10) });
        b.label([-1.4, 0.2, 0.2], "右心 · 泵血入肺", { dx: -80, dy: -50, color: COL.coldHi, alpha: la(0.24) });
        b.label([1.4, 0.2, 0.2], "左心 · 泵血全身", { dx: 80, dy: -50, color: OXY_HI, alpha: la(0.38) });
        b.label([0, BODY_Y - 0.42, 0.1], "全身组织供氧回流", { dx: -75, dy: 55, color: COL.coldHi, alpha: la(0.52) });
      },
    };
  }

  Engine.registerPreset("heart_circulation", {
    label: "人体心脏双循环",
    stageNames: ["跳动心脏", "四腔室剖开", "右心肺循环", "左心体循环", "全身双循环"],
    legend: { cold: "缺氧静脉血", hot: "富氧动脉血" },
    plan: planHeart,
  });

  // =========================================================================
  // 3. MECHANICAL WATCH (机械表擒纵机构)
  // =========================================================================
  const BRASS = [216, 172, 78];
  const BRASS_HI = [244, 206, 114];
  const RUBY = [225, 29, 72];
  const STEEL = [174, 188, 208];

  function buildWatchCaliber(b, st) {
    const time = st.time;
    const peel = clamp(st.peel ?? 1, 0, 1);

    // Watch mainplate & brushed steel case ring (Z is dial-up axis)
    b.cylinder([0, 0, -0.34], "z", 2.52, 0.16, { color: [48, 56, 70], gloss: 0.5, edgeAlpha: 0.28 }, 32);
    loftFrustum(b, [0, 0, -0.42], 2.66, [0, 0, 0.44], 2.60, "z", {
      color: [162, 176, 196],
      alpha: lerp(0.92, 0.24, peel),
      twoSided: true,
      layer: "shell",
      gloss: 0.78,
      edgeAlpha: 0.35,
      backAlpha: 0.35,
    }, 32);
    // Winding crown on right edge
    b.cylinder([2.78, 0, 0.0], "x", 0.24, 0.32, { color: STEEL, gloss: 0.85, edgeAlpha: 0.4 }, 14);

    if (st.internals) {
      // Discrete Swiss escapement timing driven by harmonic balance oscillation (4 Hz = 8 beats/sec slowed for clarity)
      const omega = 5.4;
      const phase = time * omega;
      const balAngle = 1.65 * Math.sin(phase);
      const tickIndex = Math.floor((phase + Math.PI / 2) / Math.PI);
      const tickFrac = fract((phase + Math.PI / 2) / Math.PI);
      const stepSmooth = easeOutCubic(clamp(tickFrac / 0.24, 0, 1));
      const escAngle = -(tickIndex + stepSmooth) * (TAU / 15) * 0.5;
      const forkRock = (tickIndex % 2 === 0 ? 1 : -1) * lerp(-0.24, 0.24, stepSmooth);
      const tickPulse = Math.exp(-Math.pow((tickFrac - 0.12) / 0.08, 2));

      // 1. Mainspring Barrel (left-bottom) with glowing golden coiled spring inside
      const bPos = [-1.18, -0.62, -0.06];
      gearWheel(b, bPos, "z", 0.96, 0.84, 0.26, 20, time * 0.28, {
        color: BRASS,
        gloss: 0.65,
        edgeAlpha: 0.35,
        emissive: { color: COL.hot, k: 0.14 * (st.torqueGlow ?? 1) },
      });
      const springPts = [];
      for (let i = 0; i <= 54; i++) {
        const f = i / 54;
        const th = f * TAU * 3.2 + time * 0.28;
        const r = lerp(0.16, 0.72, f);
        springPts.push([bPos[0] + r * Math.cos(th), bPos[1] + r * Math.sin(th), bPos[2] + 0.16]);
      }
      b.glowLine(springPts, COL.hot, 0.018, 0.68 * (st.torqueGlow ?? 1));

      // 2. Center Wheel (center) — meshes with barrel (opposite rotation)
      const cPos = [0.02, -0.05, 0.02];
      gearWheel(b, cPos, "z", 0.74, 0.63, 0.14, 16, -time * 0.52 + 0.2, { color: BRASS_HI, gloss: 0.72, edgeAlpha: 0.34 });
      b.cylinder(cPos, "z", 0.14, 0.26, { color: RUBY, gloss: 0.9, emissive: { color: RUBY, k: 0.45 } }, 12);

      // 3. Third Wheel (top-left) — meshes with center wheel
      const tPos = [-0.62, 0.92, 0.08];
      gearWheel(b, tPos, "z", 0.56, 0.46, 0.12, 14, time * 0.95, { color: BRASS, gloss: 0.68, edgeAlpha: 0.32 });
      b.cylinder(tPos, "z", 0.11, 0.22, { color: RUBY, gloss: 0.9, emissive: { color: RUBY, k: 0.45 } }, 12);

      // 4. Fourth Wheel (top-center)
      const fPos = [0.28, 1.05, 0.10];
      gearWheel(b, fPos, "z", 0.48, 0.39, 0.11, 12, -time * 1.45 + 0.1, { color: BRASS_HI, gloss: 0.72, edgeAlpha: 0.32 });

      // 5. Escape Wheel (right-top) — 15 sharp stepped teeth
      const ePos = [1.06, 0.64, 0.12];
      gearWheel(b, ePos, "z", 0.54, 0.38, 0.10, 15, escAngle, {
        color: COL.copperHi,
        gloss: 0.8,
        edgeAlpha: 0.42,
        emissive: { color: COL.hot, k: 0.22 + 0.25 * tickPulse },
      });
      b.cylinder(ePos, "z", 0.10, 0.22, { color: RUBY, gloss: 0.9, emissive: { color: RUBY, k: 0.5 } }, 12);

      // 6. Swiss Lever Pallet Fork rocking between escape wheel & balance impulse jewel
      const pPivot = [0.98, -0.10, 0.16];
      const pRot = (lx, ly) => [
        pPivot[0] + lx * Math.cos(forkRock) - ly * Math.sin(forkRock),
        pPivot[1] + lx * Math.sin(forkRock) + ly * Math.cos(forkRock),
        pPivot[2],
      ];
      b.line([pRot(-0.28, 0.38), pRot(0, 0.24), pRot(0.28, 0.38)], { color: STEEL, width: 0.085, pipe: true });
      b.line([pRot(0, 0.24), pRot(0, -0.44)], { color: STEEL, width: 0.075, pipe: true });
      // Ruby pallet stones locking/unlocking escape teeth
      b.box(pRot(-0.26, 0.42), 0.10, 0.14, 0.10, { color: RUBY, emissive: { color: RUBY, k: 0.6 } });
      b.box(pRot(0.26, 0.42), 0.10, 0.14, 0.10, { color: RUBY, emissive: { color: RUBY, k: 0.6 } });
      b.cylinder(pPivot, "z", 0.08, 0.18, { color: RUBY, emissive: { color: RUBY, k: 0.5 } }, 10);

      // 7. Balance Wheel + Breathing Ice-Cyan Isochronous Hairspring (right-bottom)
      const balPos = [0.95, -0.96, 0.22];
      const balR = 0.78;
      // Outer gold balance rim + timing screws
      const rim = [];
      for (let i = 0; i <= 36; i++) {
        const th = (i / 36) * TAU;
        rim.push([balPos[0] + balR * Math.cos(th), balPos[1] + balR * Math.sin(th), balPos[2]]);
      }
      b.line(rim, { color: BRASS_HI, width: 0.085, pipe: true, bias: -0.6 });
      for (let s = 0; s < 3; s++) {
        const th = balAngle + (s * TAU) / 3;
        b.line([balPos, [balPos[0] + balR * Math.cos(th), balPos[1] + balR * Math.sin(th), balPos[2]]], {
          color: BRASS,
          width: 0.055,
          pipe: true,
          bias: -0.6,
        });
      }
      // Breathing cyan spiral hairspring expanding & contracting with balAngle!
      const breath = 1 + 0.14 * Math.sin(phase);
      const hairPts = [];
      for (let i = 0; i <= 60; i++) {
        const f = i / 60;
        const th = f * TAU * 3.8 + balAngle * (1 - f * 0.7);
        const r = lerp(0.08, 0.54 * breath, f);
        hairPts.push([balPos[0] + r * Math.cos(th), balPos[1] + r * Math.sin(th), balPos[2] + 0.08]);
      }
      b.glowLine(hairPts, COL.coldHi, 0.015, 0.88);
      b.cylinder(balPos, "z", 0.11, 0.24, { color: RUBY, gloss: 0.9, emissive: { color: RUBY, k: 0.55 } }, 12);

      // Isochronous cyan tick shockwave radiating on every escapement beat!
      if (st.showTick && tickPulse > 0.05) {
        const tr = lerp(0.18, 0.82, tickFrac / 0.35);
        const tickRing = [];
        for (let i = 0; i <= 28; i++) {
          const th = (i / 28) * TAU;
          tickRing.push([pPivot[0] + tr * Math.cos(th), pPivot[1] + tr * Math.sin(th), pPivot[2] + 0.14]);
        }
        b.glowLine(tickRing, COL.coldHi, 0.016, 0.75 * tickPulse);
        b.glow(pPivot, COL.coldHi, 0.65, 0.45 * tickPulse);
      }

      // Luminous amber torque stream tracing Mainspring -> Center -> Third -> Fourth -> Escape Wheel
      if (st.showTorque) {
        const torquePts = [bPos, [-0.55, -0.35, 0.12], cPos, tPos, fPos, ePos].map((p) => [p[0], p[1], p[2] + 0.14]);
        b.glowLine(torquePts, COL.hot, 0.016, 0.52);
        tubeFlow(b, torquePts, time, { count: 40, speed: 0.24, size: 0.036, color: COL.hot, alpha: 0.92, seed: 29 });
      }
    }

    // Dial + sweeping hands + sapphire crystal peeling cleanly upward when peel > 0
    const dialZ = 0.42 + peel * 1.95;
    const dialAlpha = peel >= 0.98 ? 0 : 1 - peel * 0.85;
    if (dialAlpha > 0.04) {
      b.cylinder([0, 0, dialZ], "z", 2.38, 0.05, {
        color: [16, 22, 34],
        alpha: dialAlpha * 0.92,
        twoSided: true,
        layer: "shell",
        gloss: 0.55,
        edgeAlpha: 0.45,
        edgeColor: COL.coldHi,
      }, 32);
      // 12 luminous hour markers
      for (let h = 0; h < 12; h++) {
        const th = (h / 12) * TAU;
        const r0 = h % 3 === 0 ? 1.82 : 1.98;
        b.line(
          [[r0 * Math.cos(th), r0 * Math.sin(th), dialZ + 0.05], [2.18 * Math.cos(th), 2.18 * Math.sin(th), dialZ + 0.05]],
          { color: h % 3 === 0 ? COL.coldHi : COL.metalHi, width: h % 3 === 0 ? 0.06 : 0.035, alpha: dialAlpha }
        );
      }
      // Hour, minute, and smoothly sweeping cyan second hand
      const secA = Math.PI / 2 - time * 0.85;
      const minA = Math.PI / 2 - 1.1 - time * 0.03;
      const hrA = Math.PI / 2 + 0.65;
      b.line([[0, 0, dialZ + 0.08], [1.18 * Math.cos(hrA), 1.18 * Math.sin(hrA), dialZ + 0.08]], { color: COL.white, width: 0.09, alpha: dialAlpha });
      b.line([[0, 0, dialZ + 0.10], [1.72 * Math.cos(minA), 1.72 * Math.sin(minA), dialZ + 0.10]], { color: COL.white, width: 0.06, alpha: dialAlpha });
      b.glowLine([[-0.35 * Math.cos(secA), -0.35 * Math.sin(secA), dialZ + 0.12], [1.96 * Math.cos(secA), 1.96 * Math.sin(secA), dialZ + 0.12]], COL.coldHi, 0.022, dialAlpha * 0.95);
    }
  }

  function planWatch(stage, t, time, portrait) {
    const e = easeInOutCubic(t);
    if (stage === 1) {
      return {
        camera: { target: [0, 0, 0.2], yaw: lerp(-0.52, -0.18, e), pitch: lerp(0.58, 0.42, e), fitW: 6.2, fitH: 6.2 },
        floor: { y: -2.8, target: [0, 0, 0], step: 0.9, n: 12, shadows: [{ x: 0, z: 0, r: 2.8 }] },
        build(b) {
          buildWatchCaliber(b, { time, peel: 0, internals: false });
          b.label([1.8, 1.4, 0.5], "蓝宝石表镜与表盘", { dx: 85, dy: -75, color: COL.coldHi, alpha: smoothstep(0.22, 0.4, t) });
          b.label([2.75, 0, 0], "上链把头", { dx: 70, dy: 65, color: COL.metalHi, alpha: smoothstep(0.4, 0.58, t) });
        },
      };
    }
    if (stage === 2) {
      const peel = easeOutCubic(clamp((t - 0.05) / 0.52, 0, 1));
      return {
        camera: { target: [0, 0.1, 0.15], yaw: lerp(-0.55, -0.22, e), pitch: lerp(0.62, 0.46, e), fitW: 6.0, fitH: 6.0 },
        floor: { y: -2.8, target: [0, 0, 0], step: 0.9, n: 12, shadows: [{ x: 0, z: 0, r: 2.7 }] },
        build(b) {
          buildWatchCaliber(b, { time, peel, internals: true, showTorque: peel > 0.3, showTick: peel > 0.4 });
          b.label([-1.18, -0.62, 0.2], "主发条盒", { dx: -95, dy: 80, color: COL.hot, alpha: smoothstep(0.48, 0.65, t) });
          b.label([0.95, -0.96, 0.3], "摆轮与游丝", { dx: 85, dy: 85, color: COL.coldHi, alpha: smoothstep(0.62, 0.78, t) });
        },
      };
    }
    if (stage === 3) {
      return {
        camera: { target: [-0.45, 0.1, 0.05], yaw: lerp(-0.42, -0.16, e), pitch: 0.48, fitW: 4.0, fitH: 4.0 },
        floor: { y: -2.6, target: [-0.4, 0, 0], step: 0.8, n: 10, shadows: [] },
        build(b) {
          buildWatchCaliber(b, { time, peel: 1, internals: true, showTorque: true, showTick: false, torqueGlow: 1.25 });
          b.label([-1.18, -0.62, 0.2], "发条释放弹性势能", { dx: -80, dy: 85, color: COL.hot, alpha: smoothstep(0.18, 0.36, t) });
          b.label([0.02, -0.05, 0.2], "咬合轮系逐级增速", { dx: 95, dy: -75, color: BRASS_HI, alpha: smoothstep(0.42, 0.6, t) });
        },
      };
    }
    if (stage === 4) {
      // Showcase macro: Swiss lever escapement + breathing cyan hairspring & balance wheel
      return {
        camera: {
          target: [0.96, -0.18, 0.16],
          yaw: lerp(-0.36, -0.14, e),
          pitch: lerp(0.42, 0.32, e),
          fitW: portrait ? 3.55 : 4.2,
          fitH: portrait ? 3.9 : 3.2,
        },
        floor: { y: -2.6, target: [0.9, 0, 0], step: 0.7, n: 10, shadows: [] },
        build(b) {
          buildWatchCaliber(b, { time, peel: 1, internals: true, showTorque: true, showTick: true, torqueGlow: 1.0 });
          const la = (a) => smoothstep(a, a + 0.12, t);
          b.label([1.06, 0.64, 0.24], "擒纵轮 · 逐齿受控释放", { dx: 70, dy: -90, color: COL.hot, alpha: la(0.14) });
          b.label([0.98, -0.10, 0.28], "瑞士杠杆擒纵叉（红宝石瓦）", { dx: -110, dy: -65, color: COL.metalHi, alpha: la(0.30) });
          b.label([0.95, -0.96, 0.34], "摆轮游丝 · 等时节拍基准", { dx: -75, dy: 95, color: COL.coldHi, alpha: la(0.46) });
        },
      };
    }
    // Stage 5: Full isometric caliber overview
    return {
      camera: { target: [0, 0.05, 0.05], yaw: lerp(-0.48, -0.18, e), pitch: 0.56, fitW: portrait ? 5.9 : 7.0, fitH: portrait ? 6.2 : 5.4 },
      floor: { y: -2.8, target: [0, 0, 0], step: 0.9, n: 12, shadows: [{ x: 0, z: 0, r: 2.8 }] },
      build(b) {
        buildWatchCaliber(b, { time, peel: 1, internals: true, showTorque: true, showTick: true, torqueGlow: 1.1 });
        const la = (a) => smoothstep(a, a + 0.12, t);
        b.label([-1.18, -0.62, 0.2], "发条力矩源", { dx: -85, dy: 85, color: COL.hot, alpha: la(0.12) });
        b.label([-0.55, 0.95, 0.2], "齿轮传动链", { dx: -85, dy: -85, color: BRASS_HI, alpha: la(0.28) });
        b.label([1.06, 0.64, 0.22], "擒纵逐齿切分", { dx: 85, dy: -75, color: COL.hot, alpha: la(0.42) });
        b.label([0.95, -0.96, 0.3], "等时游丝定拍", { dx: 85, dy: 85, color: COL.coldHi, alpha: la(0.56) });
      },
    };
  }

  Engine.registerPreset("mechanical_watch", {
    label: "机械表擒纵机构",
    stageNames: ["蓝宝石表壳", "表盘剖开", "发条与轮系", "擒纵与摆轮", "机芯全链路"],
    legend: { cold: "等时节拍", hot: "发条力矩" },
    plan: planWatch,
  });

  // =========================================================================
  // 4. CHIP TRANSISTOR (芯片 MOSFET 晶体管)
  // =========================================================================
  function buildMosfetUnit(b, o, st) {
    const P = (x, y, z) => [o[0] + x, o[1] + y, o[2] + z];
    const time = st.time;
    const peel = clamp(st.peel ?? 1, 0, 1);
    const gateOn = clamp(st.gateOn ?? 1, 0, 1);
    const currentOn = clamp(st.currentOn ?? 1, 0, 1);

    // P-Type Silicon Substrate slab
    b.box(P(0, -0.58, 0), 4.2, 0.96, 2.3, {
      color: [34, 46, 66],
      gloss: 0.35,
      edgeAlpha: 0.32,
      edgeColor: [110, 140, 176],
    });

    // N+ Doped Source (left) & N+ Doped Drain (right) recessed wells
    const wellStyle = {
      color: [42, 102, 148],
      gloss: 0.55,
      edgeAlpha: 0.45,
      edgeColor: COL.coldHi,
      emissive: { color: COL.hot, k: 0.26 * currentOn },
    };
    b.box(P(-1.32, -0.22, 0), 1.18, 0.42, 2.02, wellStyle);
    b.box(P(1.32, -0.22, 0), 1.18, 0.42, 2.02, wellStyle);

    // Conductive Inversion Channel forming right under the Oxide when Gate E-field is active!
    if (gateOn > 0.04) {
      const chH = lerp(0.03, 0.16, gateOn);
      b.box(P(0, -0.06 - chH / 2, 0), 1.48, chH, 1.88, {
        color: mixc(COL.coldHi, COL.hot, currentOn * 0.65),
        alpha: 0.35 + 0.55 * gateOn,
        twoSided: true,
        edgeAlpha: 0.65,
        edgeColor: currentOn > 0.3 ? COL.hot : COL.coldHi,
        emissive: { color: currentOn > 0.3 ? COL.hotHi : COL.coldHi, k: 0.55 * gateOn },
      });
    }

    // Translucent SiO2 Gate Oxide dielectric layer
    b.box(P(0, 0.08, 0), 1.56, 0.16, 1.98, {
      color: [168, 212, 240],
      alpha: 0.42,
      twoSided: true,
      gloss: 0.7,
      edgeAlpha: 0.5,
      edgeColor: COL.coldHi,
    });

    // Metallic Gate electrode bridge (glows ice-cyan under positive bias)
    b.box(P(0, 0.36, 0), 1.46, 0.38, 1.92, {
      color: [198, 152, 74],
      gloss: 0.8,
      edgeAlpha: 0.45,
      edgeColor: gateOn > 0.2 ? COL.coldHi : COL.metalHi,
      emissive: { color: COL.coldHi, k: 0.32 * gateOn },
    });

    // Vertical Tungsten Via Contacts (Source, Gate, Drain) + Top Copper Rails
    b.cylinder(P(-1.38, 0.52, 0), "y", 0.16, 1.06, { color: COL.metal, gloss: 0.72, edgeAlpha: 0.3 }, 14);
    b.cylinder(P(0, 0.82, 0), "y", 0.15, 0.58, {
      color: COL.coldHi,
      gloss: 0.78,
      edgeAlpha: 0.4,
      emissive: { color: COL.coldHi, k: 0.35 * gateOn },
    }, 14);
    b.cylinder(P(1.38, 0.52, 0), "y", 0.16, 1.06, { color: COL.metal, gloss: 0.72, edgeAlpha: 0.3 }, 14);
    // Top copper M1 contacts
    b.box(P(-1.38, 1.08, 0), 0.72, 0.14, 1.65, { color: COL.copperHi, gloss: 0.75, edgeAlpha: 0.35 });
    b.box(P(0, 1.15, 0), 0.64, 0.14, 1.65, {
      color: gateOn > 0.2 ? COL.cold : COL.metal,
      gloss: 0.75,
      edgeAlpha: 0.45,
      emissive: { color: COL.coldHi, k: 0.32 * gateOn },
    });
    b.box(P(1.38, 1.08, 0), 0.72, 0.14, 1.65, { color: COL.copperHi, gloss: 0.75, edgeAlpha: 0.35 });

    // Downward Cyan Gate Electric Field lines penetrating oxide -> substrate
    if (gateOn > 0.08) {
      for (let ix = -2; ix <= 2; ix++) {
        for (let iz = -1; iz <= 1; iz++) {
          const x = ix * 0.28;
          const z = iz * 0.58;
          const fPts = [P(x, 0.20, z), P(x, -0.02, z), P(x, -0.26, z)];
          b.glowLine(fPts, COL.coldHi, 0.011, 0.62 * gateOn);
          const s = fract(time * 0.9 + (ix + 3) * 0.17 + (iz + 2) * 0.23);
          b.particle(samplePath(makePath(fPts), s), COL.coldHi, 0.026, 0.85 * gateOn * Math.sin(Math.PI * s), null);
        }
      }
      b.glow(P(0, 0.05, 0), COL.coldHi, 1.1, 0.24 * gateOn);
    }

    // Luminous Amber Conduction Current flowing Source -> Inversion Channel -> Drain!
    if (currentOn > 0.08) {
      [-0.58, 0.0, 0.58].forEach((zOff, zi) => {
        const curPts = [
          P(-1.38, 1.08, zOff),
          P(-1.38, -0.14, zOff),
          P(-0.75, -0.12, zOff),
          P(0.0, -0.12, zOff),
          P(0.75, -0.12, zOff),
          P(1.38, -0.14, zOff),
          P(1.38, 1.08, zOff),
        ];
        b.glowLine(curPts, COL.hot, 0.016, 0.58 * currentOn);
        tubeFlow(b, curPts, time, {
          count: 28,
          speed: 0.34,
          size: 0.036,
          color: COL.hotHi,
          alpha: 0.96 * currentOn,
          seed: 51 + zi * 13,
        });
      });
      b.glow(P(0, -0.12, 0.2), COL.hotHi, 0.95, 0.26 * currentOn);
    }

    // Protective IC Ceramic Package cap peeling upward cleanly
    const capAlpha = peel >= 0.98 ? 0 : 1 - peel * 0.88;
    if (capAlpha > 0.04) {
      const capY = 0.22 + peel * 2.1;
      b.box(P(0, capY, 0), 4.65, 1.85, 2.75, {
        color: [24, 30, 42],
        alpha: capAlpha * 0.96,
        twoSided: true,
        layer: "shell",
        gloss: 0.45,
        edgeAlpha: 0.48,
        edgeColor: COL.coldHi,
      });
      // Lead pins along package edges
      for (let i = -3; i <= 3; i++) {
        const px = i * 0.58;
        b.box(P(px, capY - 0.65, 1.52), 0.16, 0.10, 0.42, { color: STEEL, alpha: capAlpha, gloss: 0.85 });
        b.box(P(px, capY - 0.65, -1.52), 0.16, 0.10, 0.42, { color: STEEL, alpha: capAlpha, gloss: 0.85 });
      }
      // Luminous etched circuit traces on package top
      for (let tIdx = -2; tIdx <= 2; tIdx++) {
        const z = tIdx * 0.46;
        b.glowLine([P(-2.0, capY + 0.94, z), P(-0.6, capY + 0.94, z), P(0.6, capY + 0.94, z * 0.6), P(2.0, capY + 0.94, z * 0.6)], tIdx % 2 === 0 ? COL.coldHi : COL.hot, 0.012, 0.55 * capAlpha);
      }
    }
  }

  function planChip(stage, t, time, portrait) {
    const e = easeInOutCubic(t);
    const C = [0, 0, 0];
    if (stage === 1) {
      return {
        camera: { target: [0, 0.15, 0], yaw: lerp(-0.62, -0.26, e), pitch: 0.38, fitW: 6.4, fitH: 5.2 },
        floor: { y: -1.45, target: [0, 0, 0], step: 0.8, n: 12, shadows: [{ x: 0, z: 0, r: 3.0 }] },
        build(b) {
          buildMosfetUnit(b, C, { time, peel: 0, gateOn: 0, currentOn: 0 });
          b.label([0, 1.25, 0], "指甲盖大小 · 百亿晶体管", { dx: 95, dy: -85, color: COL.coldHi, alpha: smoothstep(0.22, 0.4, t) });
          b.label([1.8, -0.45, 1.5], "金属引脚阵列", { dx: 80, dy: 65, color: COL.metalHi, alpha: smoothstep(0.4, 0.58, t) });
        },
      };
    }
    if (stage === 2) {
      const peel = easeOutCubic(clamp((t - 0.05) / 0.52, 0, 1));
      return {
        camera: { target: [0, 0.1, 0], yaw: lerp(-0.56, -0.24, e), pitch: lerp(0.36, 0.26, e), fitW: 5.8, fitH: 4.8 },
        floor: { y: -1.45, target: [0, 0, 0], step: 0.8, n: 12, shadows: [{ x: 0, z: 0, r: 2.8 }] },
        build(b) {
          buildMosfetUnit(b, C, { time, peel, gateOn: 0.25 * peel, currentOn: 0 });
          b.label([-1.35, 1.15, 0], "源极 (Source)", { dx: -95, dy: -70, color: COL.metalHi, alpha: smoothstep(0.45, 0.62, t) });
          b.label([0, 1.2, 0], "栅极 (Gate) + 氧化层", { dx: 0, dy: -105, color: COL.coldHi, alpha: smoothstep(0.56, 0.72, t) });
          b.label([1.35, 1.15, 0], "漏极 (Drain)", { dx: 95, dy: -70, color: COL.hot, alpha: smoothstep(0.68, 0.84, t) });
        },
      };
    }
    if (stage === 3) {
      const gateRamp = easeOutCubic(clamp((t - 0.08) / 0.45, 0, 1));
      return {
        camera: { target: [0, 0.02, 0.1], yaw: lerp(-0.46, -0.18, e), pitch: 0.24, fitW: portrait ? 4.8 : 5.2, fitH: portrait ? 4.4 : 3.6 },
        floor: { y: -1.35, target: [0, 0, 0], step: 0.7, n: 10, shadows: [] },
        build(b) {
          buildMosfetUnit(b, C, { time, peel: 1, gateOn: gateRamp, currentOn: 0.12 * gateRamp });
          b.label([0, 0.52, 0.6], "栅极加正电压 · 冰青电场", { dx: 85, dy: -90, color: COL.coldHi, alpha: smoothstep(0.2, 0.38, t) });
          b.label([0, -0.14, 0.85], "电子聚集形成导电沟道", { dx: -85, dy: 85, color: COL.coldHi, alpha: smoothstep(0.45, 0.62, t) });
        },
      };
    }
    if (stage === 4) {
      // Showcase macro: Gate E-field ON + dense glowing amber Source->Drain conduction (0 -> 1 switching!)
      const swOn = smoothstep(0.14, 0.42, t);
      return {
        camera: {
          target: [0, 0.06, 0.05],
          yaw: lerp(-0.44, -0.16, e),
          pitch: lerp(0.28, 0.22, e),
          fitW: portrait ? 5.1 : 5.6,
          fitH: portrait ? 4.8 : 3.8,
        },
        floor: { y: -1.35, target: [0, 0, 0], step: 0.7, n: 12, shadows: [{ x: 0, z: 0, r: 2.5 }] },
        build(b) {
          buildMosfetUnit(b, C, { time, peel: 1, gateOn: 0.35 + 0.65 * swOn, currentOn: swOn });
          const la = (a) => smoothstep(a, a + 0.12, t);
          b.label([0, 1.18, 0.2], "栅极电场打开沟道", { dx: 0, dy: -95, color: COL.coldHi, alpha: la(0.14) });
          b.label([-1.38, 0.62, 0.4], "源极电子涌入", { dx: -85, dy: -65, color: COL.hot, alpha: la(0.28) });
          b.label([1.38, 0.62, 0.4], "源→漏导通 = 逻辑 1", { dx: 85, dy: -65, color: COL.hotHi, alpha: la(0.44) });
          b.label([0, -0.62, 0.95], "P 型硅基底", { dx: -70, dy: 80, color: COL.metalHi, alpha: la(0.56) });
        },
      };
    }
    // Stage 5: 3x3 Isometric Silicon MOSFET Array + Multi-layer Copper Interconnects
    return {
      camera: { target: [0, 0.25, 0], yaw: lerp(-0.62, -0.32, e), pitch: 0.44, fitW: portrait ? 8.2 : 10.2, fitH: portrait ? 8.2 : 6.4 },
      floor: { y: -1.2, target: [0, 0, 0], step: 1.0, n: 14, shadows: [{ x: 0, z: 0, r: 4.5 }] },
      build(b) {
        // Common silicon die substrate
        b.box([0, -0.62, 0], 7.4, 0.56, 6.2, { color: [24, 34, 52], gloss: 0.4, edgeAlpha: 0.34, edgeColor: COL.cold });
        for (let gx = -1; gx <= 1; gx++) {
          for (let gz = -1; gz <= 1; gz++) {
            const cx = gx * 2.15;
            const cz = gz * 1.85;
            const active = Math.sin(time * 3.8 + gx * 1.7 + gz * 2.3) > -0.15 ? 1 : 0.12;
            b.box([cx - 0.55, -0.26, cz], 0.52, 0.26, 0.92, { color: [44, 102, 148], edgeAlpha: 0.35 });
            b.box([cx + 0.55, -0.26, cz], 0.52, 0.26, 0.92, { color: [44, 102, 148], edgeAlpha: 0.35 });
            b.box([cx, -0.02, cz], 0.62, 0.24, 0.96, {
              color: active > 0.5 ? COL.copperHi : [96, 108, 126],
              gloss: 0.72,
              edgeAlpha: 0.4,
              emissive: { color: active > 0.5 ? COL.hotHi : COL.cold, k: active > 0.5 ? 0.5 : 0.15 },
            });
            if (active > 0.5) b.glow([cx, 0.08, cz], COL.hot, 0.55, 0.28);
            // Vertical vias up to M1/M2 copper buses
            b.cylinder([cx, 0.52, cz], "y", 0.07, 0.92, { color: COL.copperHi, gloss: 0.75 }, 8);
          }
        }
        // M1 Copper Interconnect Bus (X direction, amber data streams)
        [-1.85, 0, 1.85].forEach((z, zi) => {
          const bus = [[-3.5, 0.98, z], [3.5, 0.98, z]];
          b.line(bus, { color: COL.copper, width: 0.11, pipe: true });
          b.glowLine(bus, COL.hot, 0.015, 0.52);
          tubeFlow(b, bus, time, { count: 16, speed: 0.36, size: 0.036, color: COL.hotHi, seed: 100 + zi * 9 });
        });
        // M2 Gate Control Bus (Z direction, cyan clock/gate signals)
        [-2.15, 0, 2.15].forEach((x, xi) => {
          const bus = [[x, 1.46, -3.0], [x, 1.46, 3.0]];
          b.line(bus, { color: [84, 152, 188], width: 0.09, pipe: true });
          b.glowLine(bus, COL.coldHi, 0.014, 0.55);
          tubeFlow(b, bus, time, { count: 14, speed: 0.32, size: 0.034, color: COL.coldHi, seed: 140 + xi * 7 });
        });
        const la = (a) => smoothstep(a, a + 0.12, t);
        b.label([0, 1.52, -2.4], "M2 栅极控制总线", { dx: 95, dy: -75, color: COL.coldHi, alpha: la(0.14) });
        b.label([2.8, 1.0, 0], "M1 铜互连 0/1 数据流", { dx: 75, dy: -65, color: COL.hot, alpha: la(0.32) });
        b.label([-2.2, -0.45, 2.2], "十亿级 MOSFET 逻辑阵列", { dx: -85, dy: 80, color: COL.metalHi, alpha: la(0.48) });
      },
    };
  }

  Engine.registerPreset("chip_transistor", {
    label: "芯片 MOSFET 晶体管",
    stageNames: ["纳米芯片封装", "剖开封装", "栅极建沟道", "0/1 开关导通", "亿级晶体管阵列"],
    legend: { cold: "栅极电场", hot: "导通电流 (1)" },
    plan: planChip,
  });
})();
