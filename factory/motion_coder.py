from __future__ import annotations

import concurrent.futures
import io
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from PIL import Image

from factory.ai_polish import _call_llm_text, _extract_json_object
from factory.config import FactoryConfig
from factory.preview import render_script_preview
from factory.renderer import CHROME_MAC_PATH
from factory.schema import Scene, VideoScript, load_script, save_script

FORBIDDEN_MOTION_CODE_RE = re.compile(
    r"\b(window|document|globalThis|fetch|XMLHttpRequest|WebSocket|"
    r"EventSource|Worker|SharedWorker|importScripts|eval|Function|localStorage|sessionStorage|"
    r"indexedDB|navigator|alert|confirm|prompt|setTimeout|setInterval|"
    r"requestAnimationFrame|Reflect|Proxy|constructor|__proto__|prototype|process|require|"
    r"module|exports)\b|import\s*\("
)
MAX_MOTION_CODE_CHARS = 14000

ARCHETYPE_LAYOUT_BLUEPRINTS: Dict[str, str] = {
    "hero_statement": (
        "【强制构图原型：hero_statement（反常识钩子 / 强冲突大字报）】\n"
        "- 严禁使用 M.flowBand / M.grid 等多卡片排排坐横排列表！\n"
        "- 画面中央只保留 1 个极具张力的超大单一视觉隐喻（大尺寸 M.icon / M.ring / M.path 或定制 Canvas 2D 几何主体）+ 醒目超大反差主词/断言（字号 >= 48px，粗体强对比色），严格收束在 Zone B [M.safeTop .. M.stageBottom]。\n"
        "- 底部在最后一拍用 M.callout(M.zoneCallout.centerY, ...) 砸下反转结论，保留干净高级的杂志呼吸留白，绝不堆砌多张普通卡片！"
    ),
    "stat_impact": (
        "【强制构图原型：stat_impact（核心数据 / 金额 / 指标冲击）】\n"
        "- 必须调用 M.heroStat(...) 呈现 110–140px 巨型核心数字与单位胶囊（16:9 放左侧 48% 区域，3:4 放上半区）！\n"
        "- 另一侧（16:9 右侧 / 3:4 下半区）必须配 M.docCard(...) 或权威依据时间轴/支撑卡片，形成「左数右据 / 上数下据」杂志级双区张力。\n"
        "- 严禁退化为均分横排的普通多卡片列表！"
    ),
    "flow_mechanism": (
        "【强制构图原型：flow_mechanism（业务链路 / 技术机制动态演进）】\n"
        "- 必须调用 M.flowBand(...) 或 M.pipe(...) 构建动态流程/数据管道演进，并清晰展现关键节点间的脉冲流动！\n"
        "- 必须包含动画化的异常缺口、阻断墙（M.wall）或绕过/回流闭环弧线（returnLabel 或 M.path 带 dot:true 脉冲），严格随 M.beat(i).start 逐步演进！"
    ),
    "split_contrast": (
        "【强制构图原型：split_contrast（强烈对比 / 双轨对照）】\n"
        "- 必须调用 M.splitStage(leftCfg, rightCfg, { centerLabel, centerIcon, ... }) 构建鲜明的左右（16:9）或上下（3:4）双轨大对比面板！\n"
        "- 两侧必须采用强烈冷暖对比色（例如冷石板蓝 M.C.slate 表示表象/黑箱/旧方案，暖陶土红 M.C.accent 或 M.C.green 表示真相/源码/新方案），中央配张力徽标或图标（如 centerLabel: 'VS' 或 centerIcon: 'bolt'/'warning'）。"
    ),
    "evidence_quote": (
        "【强制构图原型：evidence_quote（政策 / 报告 / 案例原文剖析）】\n"
        "- 必须调用 M.docCard(...) 绘制浮空权威文档卡（完整填入 header、meta、quote、stampWord、stampMs、summary、summaryMs），还原真实报告/政策剖析质感！\n"
        "- 必须配合 M.strikethrough(...) 划除误区或关键词高亮色条 + 精炼 M.pill 条款批注，用红底盖章砸实权威定论。"
    ),
    "radial_summary": (
        "【强制构图原型：radial_summary（全景闭环 / 体系收束）】\n"
        "- 严禁使用 M.flowBand 或扁平横排卡片列表！\n"
        "- 必须以画面中心为枢纽（M.ring + M.icon + 核心词），通过 M.path 放射连线或环形轨道连接 3~4 个环绕式 M.boxNode / M.pill 节点（或四象限验收刻度），严格停在 M.stageBottom 以上，构成完整闭环体系。\n"
        "- 最后一拍在底部用 M.callout(M.zoneCallout.centerY, ...) 收束全片核心法则或落地验收标准。"
    ),
}

TOOLKIT_API_SPEC = """仅写 `function render(ctx, M)` 函数体纯 JS（禁 window/document/fetch/eval/setTimeout），画布已自动填底色与细腻纸纹/暗影，60fps 确定性运行。
工具箱 M：
- 四大硬隔离槽位（4-Zone Slot System，绝对红线，越区即判阻断失败）：
  - `Zone A 标题`（0%–16%，`M.zoneHeadline`）：统一调用 `M.headline(p1, p2)`；
  - `Zone B 主舞台`（18.5%–72.5%，`y ∈ [M.safeTop, M.stageBottom]`，`M.zoneStage`，`x ∈ [M.safeLeft, M.safeRight]`）：所有主图/卡片/雷达/印章/流程节点必须严格停在 `M.stageBottom` 以上！且主视觉应撑满 Zone B 65%–85% 面积，拒绝挤成细横条或留大片空白！
  - `Zone C 底部结论条`（74.5%–82.5%，`M.zoneCallout`）：统一调用 `M.callout(M.zoneCallout.centerY, "简短结论")`（引擎自动锁定在 74.5%–82.5%，绝不与主图或字幕打架；若有 callout，主舞台文字严禁越过 74.2% 侵入 Zone C！）
  - `Zone D 字幕`（`y >= 84%`，`M.zoneSubtitle`）：严禁任何图形或文字侵入！
  - 坐标便捷属性：M.W, M.H, M.cx, M.cy, M.isWide, M.safeTop(18.5%), M.stageBottom(72.5%), M.safeBottom(83%), M.safeLeft, M.safeRight, M.zoneHeadline, M.zoneStage, M.zoneCallout, M.zoneSubtitle。
- 字号红线（杂志级清晰可读）：卡片标题 >= 28px，正文/副标 >= 22px，核心超大数字 96–136px，严禁出现 < 20px 的蚂蚁字！
- 时间：M.t(ms), M.dur, M.p(0..1), M.beat(i)={start,end,dur}, M.activeBeat。
- 物理：M.spring(ms,"snappy"|"liquid"|"bouncy"|"gentle"), M.norm(t,t0,t1), M.clamp, M.lerp, M.ease, M.expo, M.shake(hitMs), M.wave(periodMs), M.counter(a,b,p,dec)。
- 4色 M.C：bg, surface, ink, muted, accent(陶土红), accentTint, slate(石板蓝), green(绿), white, dark。
- 顶级防翻车高阶原语（优先用这些，100% 零重叠、自带阴影与 16:9 / 3:4 自适应，默认严格停在 Zone B `M.stageBottom` 以上）：
  - M.headline(p1, p2?) -> **每幕必须调用一次**画顶部两段式大标题；传干净简短两段即可（引擎自动处理间距/分隔点，无需手动拼 `/`；不要再手写主标题或紧贴标题写副标题！）
  - M.heroStat(cx, cy, valueStr, unitStr, captionStr, {badge, sub, accent, w, h, size, alpha}) -> 杂志级超大核心数字视觉焦点卡（108~118px 粗体数字 + 单位胶囊 + 居中结论与副注）
  - M.flowBand(steps, {y, h, startMs, staggerMs, activeIdx, returnLabel, returnStartMs, alpha}) -> 全宽横向(16:9)/双排(3:4)流程卡片链（steps=[{icon, title, sub, badge, accent, active}]），默认严格收束在 Zone B 内、自带编号胶囊与脉冲箭头及可选底部回流弧！
  - M.splitStage(leftCfg, rightCfg, {y, h, centerLabel, centerIcon, leftStartMs, rightStartMs, centerStartMs, alpha}) -> 双栏并排(16:9)/上下分屏(3:4)大对比面板（cfg={title, badge, icon, accent, metric, metricSub, items:[{title, sub, metric}], footer}），默认严格收束在 Zone B 内！
  - M.boxNode(cx, cy, w, h, {icon, title, sub, accent, active, alpha}) -> 带图标+大标题+副字的精致设备/节点卡片
  - M.pipe(x, y, w, h, {label, pulseCount, pulseSpeedMs, pulseColor, capTicks, alpha}) -> 物理带宽/数据流管道
  - M.grid(items, {x, y, w, h, cols, startMs, staggerMs, checkStartMs}) -> 自动零重叠网格（items=[{title,sub,badge}]，默认严格收束在 Zone B 内）
  - M.docCard(x, y, w, h, {header, meta, quote, stampWord, stampMs, summary, summaryMs, alpha}) -> 浮空白卡+红底盖章
  - M.callout(M.zoneCallout.centerY, label, {color, bg, stroke, alpha}) -> Zone C 专属底部居中全宽结论/警示条（自动锁定在 74.5%–82.5%，传 null 或 M.zoneCallout.centerY 即可）
- 基础原语：M.card(x,y,w,h,{fill,stroke,radius,alpha}), M.roundRect(x,y,w,h,r,fill,stroke,lw), M.pill(cx,cy,txt,{bg,color,stroke,size,alpha}), M.text(s,x,y,{size,weight,color,align,maxWidth,alpha,num}), M.strikethrough(x,y,w,p), M.path(ptsOrFn,p,{color,width,halo,dashed,dot,alpha}), M.wall(x,y,w,h,lbl,a), M.cursor(x,y,sc), M.arrow(x,y,ang,sc,col), M.icon(name,cx,cy,sz,col)[bank/server/shield/lock/book/coin/chip/globe/user/bolt/code/warning/check/gear/flame/lens/chart/rocket], M.ring(cx,cy,r,{fill,stroke,width})，也可调 ctx 2D 原语画专属图形。

构图规范（16:9 vs 3:4）：
- 16:9 横屏（M.isWide=true）：充分利用全宽！优先用 M.flowBand（3~5 步横排大卡片链）、M.splitStage（左右双大面板对比）、或左 M.heroStat + 右 M.docCard/M.grid 的黄金双区构图，达到 Vox / stormzhang 级别饱满质感！
- 3:4 竖屏（M.isWide=false）：纵向节奏分明，M.flowBand 自动双排、M.splitStage 自动上下对比、或上 M.heroStat/M.pipe + 下 M.grid/M.callout。

满分示范（结构干净、四槽隔离、饱满、零压字、自适应 3:4 与 16:9）：
```js
const b0 = M.beat(0).start, b1 = M.beat(1).start, b2 = M.beat(2).start;
M.headline("签名有效", "授权未必真实");
const p0 = M.clamp(M.spring(M.t - b0, "liquid"), 0, 1);
const p2 = M.clamp(M.spring(M.t - b2, "snappy"), 0, 1);
M.flowBand([
  { icon: "user", title: "发起审批", sub: "原始收款指令", badge: "01" },
  { icon: "warning", title: "前置篡改", sub: "签名前替换账户", badge: "02", accent: M.C.accent },
  { icon: "lock", title: "合法签名", sub: "加密校验通过", badge: "03", accent: M.C.green }
], { startMs: b0, staggerMs: Math.max(260, (b1 - b0) / 2), returnLabel: "绕过外围防线 · 资金直出", returnStartMs: b1, alpha: p0 });
if (p2 > 0.02) M.callout(M.zoneCallout.centerY, "核心风险不在传输层，而在签名发生前的业务边界", { alpha: p2 });
```"""


def validate_motion_code(code: str) -> List[str]:
    """Static safety + Node.js syntax check for sandboxed code_motion render bodies."""
    errors: List[str] = []
    cleaned = str(code or "").strip()
    if not cleaned:
        return ["motion_code 不能为空"]
    if len(cleaned) > MAX_MOTION_CODE_CHARS:
        errors.append(f"motion_code 过长（{len(cleaned)} > {MAX_MOTION_CODE_CHARS} 字符）")
    bad = FORBIDDEN_MOTION_CODE_RE.search(cleaned)
    if bad:
        errors.append(f"包含沙箱禁用标识符: {bad.group(0)}")
    if errors:
        return errors

    wrapped = f'"use strict";\nfunction __motion_render(ctx, M) {{\n{cleaned}\n}}\n'
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
            tf.write(wrapped)
            tmp_path = tf.name
        try:
            res = subprocess.run(
                ["node", "--check", tmp_path],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if res.returncode != 0:
                msg = (res.stderr or res.stdout or "JavaScript 语法错误").strip().splitlines()
                errors.append("JS 语法错误: " + " | ".join(msg[:4]))
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    except FileNotFoundError:
        pass
    except subprocess.SubprocessError as exc:
        errors.append(f"语法校验异常: {exc}")
    return errors


def build_estimated_scene_timeline(scene: Scene, *, fps: int = 60) -> Dict[str, Any]:
    """Build deterministic millisecond beat timings from spoken text when timeline.json isn't built yet."""
    cursor = 250
    beats_tl: List[Dict[str, Any]] = []
    subs_tl: List[Dict[str, Any]] = []
    sub_idx = 1
    for bi, beat in enumerate(scene.beats):
        b_start = cursor
        for li, ln in enumerate(beat.lines):
            chars = max(4, len(ln.text.strip()))
            dur = max(1200, min(6500, int(chars * 235)))
            subs_tl.append(
                {
                    "index": sub_idx,
                    "beat_id": beat.id,
                    "local_start_ms": cursor,
                    "local_end_ms": cursor + dur,
                    "text": ln.text.strip(),
                }
            )
            sub_idx += 1
            cursor += dur + (180 if li + 1 < len(beat.lines) else 0)
        b_end = cursor
        beats_tl.append(
            {
                "beat_id": beat.id,
                "beat_index": bi,
                "reveal_index": beat.reveal_index,
                "local_start_ms": b_start,
                "local_end_ms": b_end,
                "anim_end_ms": min(b_end, b_start + 500),
            }
        )
        cursor += 220
    total_ms = max(2500, cursor + 200)
    return {
        "scene_id": scene.id,
        "scene_index": 0,
        "duration_ms": total_ms,
        "frame_count": max(1, int(round((total_ms / 1000.0) * fps))),
        "beats": beats_tl,
        "subtitles": subs_tl,
    }


def _load_real_scene_timeline(project_dir: Path, scene: Scene, *, fps: int = 60) -> Dict[str, Any]:
    tl_path = project_dir / "work" / "timeline.json"
    if tl_path.is_file():
        try:
            raw = json.loads(tl_path.read_text(encoding="utf-8"))
            for entry in raw.get("scenes") or []:
                if entry.get("scene_id") == scene.id and len(entry.get("beats") or []) == len(scene.beats):
                    return entry
        except Exception:
            pass
    return build_estimated_scene_timeline(scene, fps=fps)


def _image_stats_and_diff(png_a: bytes, png_b: bytes) -> Dict[str, float]:
    with Image.open(io.BytesIO(png_a)) as ia, Image.open(io.BytesIO(png_b)) as ib:
        crop_a = ia.convert("RGB").crop((0, 0, ia.width, int(ia.height * 0.84)))
        crop_b = ib.convert("RGB").crop((0, 0, ib.width, int(ib.height * 0.84)))
        sa = crop_a.resize((180, 200))
        sb = crop_b.resize((180, 200))
        pa = list(sa.get_flattened_data() if hasattr(sa, "get_flattened_data") else sa.getdata())
        pb = list(sb.get_flattened_data() if hasattr(sb, "get_flattened_data") else sb.getdata())
    bg = pa[0]
    non_bg_a = sum(1 for r, g, b in pa if abs(r - bg[0]) + abs(g - bg[1]) + abs(b - bg[2]) > 24) / max(1, len(pa))
    non_bg_b = sum(1 for r, g, b in pb if abs(r - bg[0]) + abs(g - bg[1]) + abs(b - bg[2]) > 24) / max(1, len(pb))
    diff_mean = sum(
        (abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2])) / 3.0
        for a, b in zip(pa, pb)
    ) / max(1, len(pa))
    return {
        "non_bg_early": round(non_bg_a, 4),
        "non_bg_late": round(non_bg_b, 4),
        "mean_diff": round(diff_mean, 4),
    }


def _norm_bbox_xywh(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    width: int,
    height: int,
) -> List[float]:
    w = max(1.0, float(width))
    h = max(1.0, float(height))
    cx1 = max(0.0, min(w, float(x1)))
    cy1 = max(0.0, min(h, float(y1)))
    cx2 = max(0.0, min(w, float(x2)))
    cy2 = max(0.0, min(h, float(y2)))
    if cx2 < cx1:
        cx1, cx2 = cx2, cx1
    if cy2 < cy1:
        cy1, cy2 = cy2, cy1
    return [
        round(cx1 / w, 4),
        round(cy1 / h, 4),
        round(max(0.0, (cx2 - cx1) / w), 4),
        round(max(0.0, (cy2 - cy1) / h), 4),
    ]


def analyze_xray_telemetry_detailed(
    telemetry: Optional[Dict[str, Any]],
    *,
    width: int = 1080,
    height: int = 1440,
    t_ms: float = 0.0,
    strict_richness: bool = True,
    motion_error: Optional[str] = None,
) -> Dict[str, Any]:
    """Inspect screen-space bounding boxes and separate critical blockers from minor warnings."""
    tel = telemetry if isinstance(telemetry, dict) else {}
    eff_w = max(1, int(tel.get("width") or width or 1080))
    eff_h = max(1, int(tel.get("height") or height or 1440))
    t_val = round(float(t_ms), 2)
    t_tag = f"t={int(round(t_val))}ms"

    critical_findings: List[Dict[str, Any]] = []
    minor_findings: List[Dict[str, Any]] = []
    score = 100

    if motion_error:
        critical_findings.append(
            {
                "kind": "runtime_error",
                "severity": "critical",
                "t_ms": t_val,
                "bbox_xywh": None,
                "message": f"{t_tag} 运行错误: {motion_error}",
            }
        )
        score -= 50

    if not isinstance(telemetry, dict):
        return {
            "critical_findings": critical_findings,
            "minor_findings": minor_findings,
            "critical_issues": [f["message"] for f in critical_findings],
            "minor_issues": [f["message"] for f in minor_findings],
            "all_issues": [f["message"] for f in critical_findings],
            "quality_score": max(0, min(80, score)),
            "width": eff_w,
            "height": eff_h,
            "t_ms": t_val,
        }

    # 1. Safe-zone / subtitle intrusion (CRITICAL)
    oob = tel.get("outOfBounds") or []
    if oob:
        for entry in oob[:3]:
            raw_box = entry.get("box")
            bbox = (
                _norm_bbox_xywh(raw_box[0], raw_box[1], raw_box[2], raw_box[3], eff_w, eff_h)
                if isinstance(raw_box, (list, tuple)) and len(raw_box) == 4
                else None
            )
            critical_findings.append(
                {
                    "kind": "out_of_bounds",
                    "severity": "critical",
                    "t_ms": t_val,
                    "bbox_xywh": bbox,
                    "message": (
                        f"元素越界或侵入底部字幕区（{t_tag}）：{entry.get('kind')}「{entry.get('label')}」"
                        f"{raw_box}，请严格收进 [M.safeLeft..M.safeRight, M.safeTop..M.safeBottom]"
                    ),
                }
            )
        score -= 25

    # 2. Pairwise text/pill collision detection (CRITICAL >= 16%, MINOR 8%..15%)
    boxes = tel.get("textBoxes") or []
    crit_text_count = 0
    minor_text_count = 0
    for i in range(len(boxes)):
        a = boxes[i]
        aw = max(1, float(a["x2"]) - float(a["x1"]))
        ah = max(1, float(a["y2"]) - float(a["y1"]))
        area_a = aw * ah
        for j in range(i + 1, len(boxes)):
            b = boxes[j]
            ix1 = max(float(a["x1"]), float(b["x1"]))
            iy1 = max(float(a["y1"]), float(b["y1"]))
            ix2 = min(float(a["x2"]), float(b["x2"]))
            iy2 = min(float(a["y2"]), float(b["y2"]))
            if ix2 <= ix1 + 4 or iy2 <= iy1 + 4:
                continue
            inter = (ix2 - ix1) * (iy2 - iy1)
            bw = max(1, float(b["x2"]) - float(b["x1"]))
            bh = max(1, float(b["y2"]) - float(b["y1"]))
            min_area = max(1.0, min(area_a, bw * bh))
            ratio = inter / min_area
            if ratio >= 0.16:
                if crit_text_count < 3:
                    critical_findings.append(
                        {
                            "kind": "text_overlap",
                            "severity": "critical",
                            "t_ms": t_val,
                            "bbox_xywh": _norm_bbox_xywh(ix1, iy1, ix2, iy2, eff_w, eff_h),
                            "overlap_ratio": round(ratio, 4),
                            "message": (
                                f"文字/标签发生遮挡碰撞（{t_tag}）：「{a.get('label')}」与「{b.get('label')}」"
                                f"重叠 {ratio * 100:.0f}%，请拉开间距或改用 M.grid / M.boxNode / M.callout 规整排布"
                            ),
                        }
                    )
                    crit_text_count += 1
            elif ratio >= 0.08:
                if minor_text_count < 2:
                    minor_findings.append(
                        {
                            "kind": "minor_overlap",
                            "severity": "minor",
                            "t_ms": t_val,
                            "bbox_xywh": _norm_bbox_xywh(ix1, iy1, ix2, iy2, eff_w, eff_h),
                            "overlap_ratio": round(ratio, 4),
                            "message": f"文字/标签轻微贴边重叠（{t_tag}）：「{a.get('label')}」与「{b.get('label')}」重叠 {ratio * 100:.0f}%",
                        }
                    )
                    minor_text_count += 1
    if crit_text_count:
        score -= 30
    elif minor_text_count:
        score -= 6

    # 3. Foreground shape (wall / moving obstacle / callout_box) vs text/pill occlusion (CRITICAL >= 15%, MINOR 8%..15%)
    shape_boxes = tel.get("shapeBoxes") or []
    crit_shape_count = 0
    minor_shape_count = 0
    for s in shape_boxes:
        s_owner = s.get("ownerId")
        s_kind = str(s.get("kind") or "wall")
        sw = max(1, float(s["x2"]) - float(s["x1"]))
        sh = max(1, float(s["y2"]) - float(s["y1"]))
        area_s = sw * sh
        for t in boxes:
            if s_owner and s_owner == t.get("ownerId"):
                continue
            ix1 = max(float(s["x1"]), float(t["x1"]))
            iy1 = max(float(s["y1"]), float(t["y1"]))
            ix2 = min(float(s["x2"]), float(t["x2"]))
            iy2 = min(float(s["y2"]), float(t["y2"]))
            if ix2 <= ix1 + 2 or iy2 <= iy1 + 2:
                continue
            inter = (ix2 - ix1) * (iy2 - iy1)
            tw = max(1, float(t["x2"]) - float(t["x1"]))
            th = max(1, float(t["y2"]) - float(t["y1"]))
            area_t = tw * th
            ratio = max(inter / max(1.0, area_t), inter / max(1.0, min(area_s, area_t)))
            is_callout = s_kind == "callout_box"
            if ratio >= 0.15:
                if crit_shape_count < 3:
                    critical_findings.append(
                        {
                            "kind": "callout_text_occlusion" if is_callout else "shape_text_occlusion",
                            "severity": "critical",
                            "t_ms": t_val,
                            "bbox_xywh": _norm_bbox_xywh(ix1, iy1, ix2, iy2, eff_w, eff_h),
                            "overlap_ratio": round(ratio, 4),
                            "message": (
                                (
                                    f"底部结论条遮挡文字/标签（{t_tag}）：callout_box「{s.get('label')}」"
                                    f"与「{t.get('label')}」重叠 {ratio * 100:.0f}%，请将主视觉严格收束在 y <= M.stageBottom (72.5%)"
                                )
                                if is_callout
                                else (
                                    f"图形遮挡文字/标签（{t_tag}）：{s_kind}「{s.get('label')}」"
                                    f"与「{t.get('label')}」重叠 {ratio * 100:.0f}%，请将数字/文字置于独立安全层并避免几何体侵入"
                                )
                            ),
                        }
                    )
                    crit_shape_count += 1
            elif ratio >= 0.08:
                if minor_shape_count < 2:
                    minor_findings.append(
                        {
                            "kind": "minor_overlap",
                            "severity": "minor",
                            "t_ms": t_val,
                            "bbox_xywh": _norm_bbox_xywh(ix1, iy1, ix2, iy2, eff_w, eff_h),
                            "overlap_ratio": round(ratio, 4),
                            "message": (
                                f"图形边缘轻微触碰文字（{t_tag}）：{s_kind}「{s.get('label')}」"
                                f"与「{t.get('label')}」重叠 {ratio * 100:.0f}%"
                            ),
                        }
                    )
                    minor_shape_count += 1
    if crit_shape_count:
        score -= 30
    elif minor_shape_count:
        score -= 6

    # 3b. Zone C intrusion: if callout_box is present, any non-owned text/pill with y2 > H * 0.742 is CRITICAL!
    callout_boxes = [s for s in shape_boxes if isinstance(s, dict) and s.get("kind") == "callout_box"]
    if callout_boxes:
        callout_owner_ids = {s.get("ownerId") for s in callout_boxes if s.get("ownerId")}
        zone_c_limit = eff_h * 0.742
        zone_intrusion_count = 0
        for t in boxes:
            t_owner = t.get("ownerId")
            if t_owner and t_owner in callout_owner_ids:
                continue
            ty2 = float(t["y2"])
            if ty2 > zone_c_limit:
                if zone_intrusion_count < 3:
                    critical_findings.append(
                        {
                            "kind": "zone_intrusion",
                            "severity": "critical",
                            "t_ms": t_val,
                            "bbox_xywh": _norm_bbox_xywh(
                                float(t["x1"]), float(t["y1"]), float(t["x2"]), ty2, eff_w, eff_h
                            ),
                            "message": (
                                f"主视觉文字侵入底部结论条专属区 Zone C，请将主视觉严格收束在 y <= M.stageBottom (72.5%)"
                                f"（{t_tag}：「{t.get('label')}」y2={ty2:.0f} > {zone_c_limit:.0f}）"
                            ),
                        }
                    )
                    zone_intrusion_count += 1
        if zone_intrusion_count:
            score -= 25

    # 4. Decorative card partial edge-clip check (never flag containers fully enclosing their own text!)
    decor_boxes = tel.get("decorBoxes") or []
    minor_decor_count = 0
    for d in decor_boxes:
        dx1, dy1, dx2, dy2 = float(d["x1"]), float(d["y1"]), float(d["x2"]), float(d["y2"])
        for t in boxes:
            tx1, ty1, tx2, ty2 = float(t["x1"]), float(t["y1"]), float(t["x2"]), float(t["y2"])
            ix1 = max(dx1, tx1)
            iy1 = max(dy1, ty1)
            ix2 = min(dx2, tx2)
            iy2 = min(dy2, ty2)
            if ix2 <= ix1 + 2 or iy2 <= iy1 + 2:
                continue
            inter = (ix2 - ix1) * (iy2 - iy1)
            area_t = max(1.0, (tx2 - tx1) * (ty2 - ty1))
            ratio = inter / area_t
            protrusion = max(dx1 - tx1, tx2 - dx2, dy1 - ty1, ty2 - dy2)
            if 0.08 <= ratio <= 0.45 and protrusion >= 14.0 and minor_decor_count < 2:
                minor_findings.append(
                    {
                        "kind": "minor_overlap",
                        "severity": "minor",
                        "t_ms": t_val,
                        "bbox_xywh": _norm_bbox_xywh(ix1, iy1, ix2, iy2, eff_w, eff_h),
                        "overlap_ratio": round(ratio, 4),
                        "message": f"装饰卡片边缘轻微裁切文字（{t_tag}）：「{t.get('label')}」边缘交叠 {ratio * 100:.0f}%",
                    }
                )
                minor_decor_count += 1

    # 5. Non-critical richness & aesthetic legibility hints
    if not tel.get("usedHeadline"):
        minor_findings.append(
            {
                "kind": "missing_headline",
                "severity": "minor",
                "t_ms": t_val,
                "bbox_xywh": None,
                "message": "未调用 M.headline(...) 绘制标准顶部两段式主标题，请务必用 M.headline() 画主标题",
            }
        )
        score -= 20

    if strict_richness and int(tel.get("drawCount") or 0) < 3:
        minor_findings.append(
            {
                "kind": "low_draw_count",
                "severity": "minor",
                "t_ms": t_val,
                "bbox_xywh": None,
                "message": "画面元素过少，请补充核心图形节点、动态连线或数据标注以增强视觉表现力",
            }
        )
        score -= 15

    # 6. Minimum legible font size check
    min_font = tel.get("minFontSize")
    if isinstance(min_font, (int, float)) and 0 < float(min_font) < 20:
        minor_findings.append(
            {
                "kind": "tiny_font",
                "severity": "minor",
                "t_ms": t_val,
                "bbox_xywh": None,
                "min_font_size": round(float(min_font), 1),
                "message": f"存在过小字号 (< 20px，实测 {float(min_font):.0f}px)，移动端/预览难以辨认，请放大字号至 >= 22px",
            }
        )
        score -= 12

    # 7. Safe-zone bounding-box coverage check (catches cramped thin strips / empty canvases)
    bounds = tel.get("contentBounds")
    if strict_richness and isinstance(bounds, dict):
        try:
            bx1 = float(bounds.get("minX", 0))
            by1 = float(bounds.get("minY", 0))
            bx2 = float(bounds.get("maxX", 0))
            by2 = float(bounds.get("maxY", 0))
            if bx2 > bx1 and by2 > by1:
                safe_w = max(1.0, eff_w * 0.84)
                safe_h = max(1.0, eff_h * 0.65)
                span_w_ratio = (bx2 - bx1) / safe_w
                span_h_ratio = (by2 - by1) / safe_h
                if span_w_ratio < 0.48 or span_h_ratio < 0.34:
                    minor_findings.append(
                        {
                            "kind": "sparse_layout",
                            "severity": "minor",
                            "t_ms": t_val,
                            "bbox_xywh": _norm_bbox_xywh(bx1, by1, bx2, by2, eff_w, eff_h),
                            "span_w_ratio": round(span_w_ratio, 4),
                            "span_h_ratio": round(span_h_ratio, 4),
                            "message": (
                                f"主体画面占比过小、留白过多（宽占比 {span_w_ratio * 100:.0f}%，高占比 {span_h_ratio * 100:.0f}%），"
                                f"请使用 M.flowBand / M.splitStage / M.heroStat 或放大组件撑满安全区"
                            ),
                        }
                    )
                    score -= 18
        except (TypeError, ValueError):
            pass

    critical_issues = [f["message"] for f in critical_findings]
    minor_issues = [f["message"] for f in minor_findings]
    return {
        "critical_findings": critical_findings,
        "minor_findings": minor_findings,
        "critical_issues": critical_issues,
        "minor_issues": minor_issues,
        "all_issues": critical_issues + minor_issues,
        "quality_score": max(0, score),
        "width": eff_w,
        "height": eff_h,
        "t_ms": t_val,
    }


def _analyze_xray_telemetry(telemetry: Optional[Dict[str, Any]], *, strict_richness: bool = True) -> Tuple[List[str], int]:
    """Inspect exact screen-space text/pill/shape bounding boxes and safe-zone bounds recorded by M toolkit."""
    detail = analyze_xray_telemetry_detailed(telemetry, strict_richness=strict_richness)
    return detail["all_issues"], int(detail["quality_score"])


def _sample_verification_timestamps(timeline_dict: Dict[str, Any]) -> List[Tuple[str, int]]:
    """Build multi-timepoint sample schedule covering early/mid/late plus beat midpoints."""
    dur_ms = max(1200, int(timeline_dict.get("duration_ms") or 4000))
    anchors: List[Tuple[str, int]] = [
        ("early", int(dur_ms * 0.22)),
        ("mid", int(dur_ms * 0.55)),
        ("late", int(dur_ms * 0.88)),
    ]
    beats = timeline_dict.get("beats") or []
    if len(beats) >= 2:
        for bi, b in enumerate(beats):
            try:
                s_ms = int(b.get("local_start_ms", 0))
                e_ms = int(b.get("local_end_ms", dur_ms))
            except (TypeError, ValueError):
                continue
            bm = max(0, min(dur_ms - 1, (s_ms + e_ms) // 2))
            if all(abs(bm - ts) >= 80 for _, ts in anchors):
                anchors.append((f"beat_{bi}", bm))
    anchors.sort(key=lambda pair: pair[1])
    return anchors


def _verify_one_scene_on_page(
    page: Any,
    scene_dict: Dict[str, Any],
    timeline_dict: Dict[str, Any],
    *,
    strict_xray: bool = True,
    width: int = 1080,
    height: int = 1440,
) -> Dict[str, Any]:
    errors: List[str] = []
    warnings: List[str] = []
    samples = _sample_verification_timestamps(timeline_dict)

    page.evaluate(
        "args => window.__loadScene(args.sc, args.tl, 0)",
        {"sc": scene_dict, "tl": timeline_dict},
    )

    snaps: Dict[str, bytes] = {}
    late_telemetry: Optional[Dict[str, Any]] = None
    xray_snapshots: List[Dict[str, Any]] = []
    critical_findings: List[Dict[str, Any]] = []
    minor_findings: List[Dict[str, Any]] = []
    seen_crit_keys: set[Tuple[Any, ...]] = set()
    seen_minor_keys: set[Tuple[Any, ...]] = set()
    any_headline = False
    max_draw_count = 0
    min_font_seen: float = 0.0
    min_score = 100

    for label, ts in samples:
        page.evaluate("ms => window.__seek(ms)", ts)
        m_err = page.evaluate("() => window.__lastMotionError || null")
        tel = page.evaluate("() => window.__motionTelemetry || null")
        xray_snapshots.append(
            {
                "label": label,
                "t_ms": ts,
                "telemetry": tel,
                "motion_error": m_err,
            }
        )
        if isinstance(tel, dict):
            if tel.get("usedHeadline"):
                any_headline = True
            max_draw_count = max(max_draw_count, int(tel.get("drawCount") or 0))
            mf_sz = tel.get("minFontSize")
            if isinstance(mf_sz, (int, float)) and float(mf_sz) > 0:
                min_font_seen = float(mf_sz) if min_font_seen == 0.0 else min(min_font_seen, float(mf_sz))

        detail = analyze_xray_telemetry_detailed(
            tel,
            width=width,
            height=height,
            t_ms=ts,
            strict_richness=False,
            motion_error=m_err,
        )
        # Re-evaluate headline/drawCount/tiny_font across the full scene rather than duplicating per timestamp
        for cf in detail["critical_findings"]:
            key = (cf.get("kind"), cf.get("bbox_xywh") and tuple(cf["bbox_xywh"]), cf.get("message"))
            if key not in seen_crit_keys:
                seen_crit_keys.add(key)
                critical_findings.append(cf)
        for mf in detail["minor_findings"]:
            if mf.get("kind") in ("missing_headline", "low_draw_count", "tiny_font"):
                continue
            key = (mf.get("kind"), mf.get("bbox_xywh") and tuple(mf["bbox_xywh"]), mf.get("message"))
            if key not in seen_minor_keys:
                seen_minor_keys.add(key)
                minor_findings.append(mf)

        # Track worst critical-adjusted score across timestamps
        snap_score = 100
        if any(cf.get("kind") == "runtime_error" for cf in detail["critical_findings"]):
            snap_score -= 50
        if any(cf.get("kind") == "out_of_bounds" for cf in detail["critical_findings"]):
            snap_score -= 25
        if any(cf.get("kind") == "text_overlap" for cf in detail["critical_findings"]):
            snap_score -= 30
        if any(cf.get("kind") in ("shape_text_occlusion", "callout_text_occlusion") for cf in detail["critical_findings"]):
            snap_score -= 30
        if any(cf.get("kind") == "zone_intrusion" for cf in detail["critical_findings"]):
            snap_score -= 25
        min_score = min(min_score, max(0, snap_score))

        if label in ("early", "late"):
            snaps[label] = page.screenshot(type="png")
        if label == "late":
            late_telemetry = tel

    # Scene-wide non-critical richness & aesthetic checks
    late_ts = samples[-1][1] if samples else 0
    if any(snap.get("telemetry") is not None for snap in xray_snapshots):
        if not any_headline:
            minor_findings.append(
                {
                    "kind": "missing_headline",
                    "severity": "minor",
                    "t_ms": late_ts,
                    "bbox_xywh": None,
                    "message": "未调用 M.headline(...) 绘制标准顶部两段式主标题，请务必用 M.headline() 画主标题",
                }
            )
            min_score = max(0, min_score - 20)
        if max_draw_count < 3:
            minor_findings.append(
                {
                    "kind": "low_draw_count",
                    "severity": "minor",
                    "t_ms": late_ts,
                    "bbox_xywh": None,
                    "message": "画面元素过少，请补充核心图形节点、动态连线或数据标注以增强视觉表现力",
                }
            )
            min_score = max(0, min_score - 15)
        if 0 < min_font_seen < 20:
            minor_findings.append(
                {
                    "kind": "tiny_font",
                    "severity": "minor",
                    "t_ms": late_ts,
                    "bbox_xywh": None,
                    "min_font_size": round(min_font_seen, 1),
                    "message": f"存在过小字号 (< 20px，实测 {min_font_seen:.0f}px)，移动端/预览难以辨认，请放大字号至 >= 22px",
                }
            )
            min_score = max(0, min_score - 12)
        if isinstance(late_telemetry, dict):
            late_detail = analyze_xray_telemetry_detailed(
                late_telemetry,
                width=width,
                height=height,
                t_ms=late_ts,
                strict_richness=True,
            )
            for mf in late_detail["minor_findings"]:
                if mf.get("kind") == "sparse_layout":
                    minor_findings.append(mf)
                    min_score = max(0, min_score - 18)

    audit = page.evaluate("() => window.__auditLayout()")
    if isinstance(audit, dict) and not audit.get("ok"):
        errors.append(f"布局审计未通过: {'; '.join(audit.get('issues') or [])}")

    stats = _image_stats_and_diff(snaps["early"], snaps["late"]) if "early" in snaps and "late" in snaps else {}
    if stats:
        if stats["non_bg_late"] < 0.012:
            errors.append(f"画面几乎空白（有效图形像素仅 {stats['non_bg_late'] * 100:.2f}%）")
        elif stats["non_bg_late"] < 0.035:
            minor_findings.append(
                {
                    "kind": "sparse_pixels",
                    "severity": "minor",
                    "t_ms": late_ts,
                    "bbox_xywh": None,
                    "message": (
                        f"画面有效视觉像素占比偏低（仅 {stats['non_bg_late'] * 100:.2f}% < 3.5%），"
                        f"请使用 M.flowBand / M.splitStage / M.heroStat 或实心卡片增强主体视觉分量"
                    ),
                }
            )
            min_score = max(0, min_score - 15)
        if stats["mean_diff"] < 0.25:
            errors.append(f"画面缺少随时间演进的动态变化（早/晚帧像素差异 {stats['mean_diff']:.2f} < 0.25）")

    # P0 HARDENING: Critical X-Ray findings ALWAYS fail verification regardless of strict_xray!
    for cf in critical_findings:
        msg = cf["message"]
        if msg not in errors:
            errors.append(msg)

    # Minor findings: enforce aesthetic & richness gates in Wave 0 / Wave 1 (strict_xray=True);
    # decorative overlaps stay warnings, and final wave relaxes non-critical aesthetics while keeping critical blockers hard.
    strict_enforced_kinds = ("missing_headline", "low_draw_count", "tiny_font", "sparse_layout", "sparse_pixels")
    for mf in minor_findings:
        msg = mf["message"]
        if strict_xray and mf.get("kind") in strict_enforced_kinds:
            if msg not in errors:
                errors.append(msg)
        else:
            if msg not in warnings:
                warnings.append(msg)

    quality_score = min_score

    ok = len(errors) == 0
    return {
        "ok": ok,
        "verification_status": "PASS" if ok else "FAIL",
        "errors": errors,
        "warnings": warnings,
        "critical_findings": critical_findings,
        "minor_findings": minor_findings,
        "sampled_timestamps_ms": [ts for _, ts in samples],
        "xray_snapshots": xray_snapshots,
        "stats": stats,
        "quality_score": quality_score,
        "late_png": snaps.get("late"),
        "telemetry": {
            "used_headline": any_headline,
            "draw_count": max_draw_count,
            "min_font_size": round(min_font_seen, 1) if min_font_seen > 0 else 0,
            "content_bounds": (late_telemetry or {}).get("contentBounds"),
            "text_boxes": len((late_telemetry or {}).get("textBoxes") or []),
            "shape_boxes": len((late_telemetry or {}).get("shapeBoxes") or []),
            "oob_count": len((late_telemetry or {}).get("outOfBounds") or []),
        },
    }


def verify_motion_code_in_browser(
    scene_dict: Dict[str, Any],
    timeline_dict: Dict[str, Any],
    *,
    stage_dir: Path,
    width: int = 1080,
    height: int = 1440,
    aspect_ratio: str = "3:4",
    theme: str = "editorial-motion",
    strict_xray: bool = True,
) -> Dict[str, Any]:
    """Render 3 timestamps of a single code_motion scene and run runtime + motion + X-Ray overlap verification."""
    res_list = verify_motion_batch_in_browser(
        [(scene_dict, timeline_dict)],
        stage_dir=stage_dir,
        width=width,
        height=height,
        aspect_ratio=aspect_ratio,
        theme=theme,
        strict_xray=strict_xray,
    )
    return res_list[0]


def verify_motion_batch_in_browser(
    pairs: Sequence[Tuple[Dict[str, Any], Dict[str, Any]]],
    *,
    stage_dir: Path,
    width: int = 1080,
    height: int = 1440,
    aspect_ratio: str = "3:4",
    theme: str = "editorial-motion",
    strict_xray: bool = True,
) -> List[Dict[str, Any]]:
    """Verify multiple code_motion scenes inside ONE shared headless Chromium instance (5x faster!)."""
    if not pairs:
        return []
    from playwright.sync_api import sync_playwright

    stage_uri = (Path(stage_dir) / "index.html").resolve().as_uri()
    launch_kw: Dict[str, Any] = {"headless": True, "args": ["--allow-file-access-from-files"]}
    if CHROME_MAC_PATH.exists():
        launch_kw["executable_path"] = str(CHROME_MAC_PATH)

    results: List[Dict[str, Any]] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(**launch_kw)
        try:
            page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
            page_errors: List[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.goto(stage_uri, wait_until="load")
            page.evaluate(
                "cfg => window.__setupStage(cfg)",
                {
                    "width": width,
                    "height": height,
                    "aspect_ratio": aspect_ratio,
                    "theme": theme,
                    "burn_subtitles": True,
                    "total_scenes": max(1, len(pairs)),
                },
            )
            for sc_dict, tl_dict in pairs:
                page_errors.clear()
                res = _verify_one_scene_on_page(
                    page,
                    sc_dict,
                    tl_dict,
                    strict_xray=strict_xray,
                    width=width,
                    height=height,
                )
                if page_errors:
                    res["errors"].extend([f"页面异常: {e}" for e in page_errors[:2]])
                    res["ok"] = False
                    res["verification_status"] = "FAIL"
                results.append(res)
        finally:
            browser.close()
    return results


def _extract_code_payload(raw_reply: str) -> Dict[str, Any]:
    """Parse JSON response or fall back to extracting a fenced JS block."""
    try:
        parsed = _extract_json_object(raw_reply)
        if isinstance(parsed, dict) and str(parsed.get("motion_code") or "").strip():
            return parsed
    except Exception:
        pass
    m = re.search(r"```(?:javascript|js)?\s*\n(.*?)```", raw_reply, re.DOTALL | re.IGNORECASE)
    if m:
        return {"motion_code": m.group(1).strip(), "motion_concept": "", "motion_tone": "auto"}
    raise ValueError("AI 动效设计师未返回有效的 motion_code")


def _format_repair_issues_block(
    scene: Scene,
    timeline_dict: Dict[str, Any],
    repair_issues: Sequence[Dict[str, Any]],
    *,
    has_prev_code: bool,
) -> str:
    if not repair_issues:
        return ""
    scene_start_ms = int(timeline_dict.get("start_ms") or 0)
    scene_dur_ms = int(timeline_dict.get("duration_ms") or 4000)
    subs = timeline_dict.get("subtitles") or []
    lines: List[str] = ["\n【独立交付评审精准修复任务（严格按时间段与坐标修复，严禁改动口播台词或破坏正常区域）】"]

    for iss in repair_issues:
        iid = str(iss.get("id") or "issue")
        t_start = iss.get("time_start_s")
        t_end = iss.get("time_end_s")
        bbox = iss.get("bbox_xywh")
        evidence = str(iss.get("evidence") or "").strip()
        action = str(iss.get("action") or "").strip()

        local_window = ""
        matched_cues: List[str] = []
        if t_start is not None:
            try:
                ts_ms = int(round(float(t_start) * 1000.0))
                te_ms = int(round(float(t_end if t_end is not None else t_start) * 1000.0))
                # Convert global timeline timestamps into scene-local ms when applicable
                if scene_start_ms > 0 and ts_ms >= scene_start_ms - 500:
                    ls_ms = max(0, ts_ms - scene_start_ms)
                    le_ms = min(scene_dur_ms, max(ls_ms, te_ms - scene_start_ms))
                else:
                    ls_ms = max(0, min(scene_dur_ms, ts_ms))
                    le_ms = max(ls_ms, min(scene_dur_ms, te_ms))
                local_window = f"{t_start}s..{t_end if t_end is not None else t_start}s（本幕局部 {ls_ms}ms..{le_ms}ms）"
                for cue in subs:
                    cs = int(cue.get("local_start_ms", 0))
                    ce = int(cue.get("local_end_ms", 0))
                    if ce >= ls_ms - 400 and cs <= le_ms + 400:
                        txt = str(cue.get("text") or "").strip()
                        if txt:
                            matched_cues.append(f"[{cs}..{ce}ms]「{txt}」")
            except (TypeError, ValueError):
                local_window = f"{t_start}..{t_end}"

        parts = [f"- Issue {iid}"]
        if local_window:
            parts.append(f"时间窗口: {local_window}")
        if bbox:
            parts.append(f"归一化区域 bbox_xywh={bbox}")
        if evidence:
            parts.append(f"现象: {evidence}")
        if action:
            parts.append(f"修复要求: {action}")
        if matched_cues:
            parts.append(f"对应口播字幕: {' / '.join(matched_cues[:4])}")
        lines.append(" | ".join(parts))

    if not has_prev_code and scene.motion_code.strip():
        lines.append("当前待修复代码（请保留正常部分，仅精准修正上述问题）：")
        lines.append(f"```js\n{scene.motion_code.strip()[:3600]}\n```")
    return "\n".join(lines) + "\n"


def _build_motion_designer_prompt(
    scene: Scene,
    timeline_dict: Dict[str, Any],
    *,
    aspect_ratio: str,
    theme: str,
    concept_hint: str = "",
    prev_error: str = "",
    prev_code: str = "",
    repair_issues: Optional[Sequence[Dict[str, Any]]] = None,
) -> str:
    beat_lines = []
    beats_tl = timeline_dict.get("beats") or []
    for bi, beat in enumerate(scene.beats):
        bt = beats_tl[bi] if bi < len(beats_tl) else {}
        s_ms = bt.get("local_start_ms", 0)
        e_ms = bt.get("local_end_ms", timeline_dict.get("duration_ms", 4000))
        spoken = " ".join(ln.text.strip() for ln in beat.lines)
        beat_lines.append(f"- Beat {bi} [{s_ms}ms .. {e_ms}ms]: 「{spoken}」")

    repair_issues_block = _format_repair_issues_block(
        scene,
        timeline_dict,
        repair_issues or [],
        has_prev_code=bool(prev_code),
    )

    repair_block = ""
    if prev_error:
        repair_block = f"""
【上轮自动验收 / 视觉总监审片发现问题，必须精准修复】
报错与重构指令：{prev_error}
上轮代码（请修复后完整重出）：
```js
{prev_code[:3600]}
```
"""

    archetype = str(getattr(scene, "motion_variant", "") or "").strip().lower()
    archetype_blueprint = ARCHETYPE_LAYOUT_BLUEPRINTS.get(archetype, "")
    archetype_header = f" | 构图原型：{archetype}" if archetype_blueprint else ""
    archetype_block = f"\n{archetype_blueprint}\n" if archetype_blueprint else ""

    budget_block = ""
    raw_spec = getattr(scene, "motion_spec", None)
    if isinstance(raw_spec, dict):
        db = raw_spec.get("density_budget")
        ba = raw_spec.get("beat_actions")
        budget_lines: List[str] = []
        if isinstance(db, dict) and db:
            parts: List[str] = []
            if db.get("max_elements") is not None:
                parts.append(f"同屏核心视觉元素上限 <= {db['max_elements']} 个")
            if db.get("max_label_chars") is not None:
                parts.append(f"单个标签/节点文案 <= {db['max_label_chars']} 字")
            if db.get("max_bullets_per_card") is not None:
                parts.append(f"每张卡片要点 <= {db['max_bullets_per_card']} 条")
            if parts:
                budget_lines.append("- 信息密度预算：" + "；".join(parts) + "（严禁单屏堆砌拥挤标签！）")
        if isinstance(ba, list):
            clean_actions = [str(x or "").strip() for x in ba if str(x or "").strip()]
            if clean_actions:
                budget_lines.append("- 分拍画面动作契约：")
                for bi_act, act in enumerate(clean_actions):
                    budget_lines.append(f"  * Beat {bi_act}: {act}")
        if budget_lines:
            budget_block = "\n【本幕密度预算与节拍契约】\n" + "\n".join(budget_lines) + "\n"

    if archetype_blueprint:
        layout_hint = (
            "当前为 16:9 横屏（1920x1080）：请严格遵守下方【强制构图原型】充分利用横向大画幅，撑满 65%~85% 安全区，绝不要把内容缩成中间细长窄条或退化为通用卡片列表！"
            if aspect_ratio == "16:9"
            else f"当前为 {aspect_ratio} 竖屏：请严格遵守下方【强制构图原型】做好纵向层次与饱满占比，撑满 65%~85% 安全区！"
        )
    else:
        layout_hint = (
            "当前为 16:9 横屏（1920x1080）：请充分利用横向大画幅！优先用 M.flowBand（3~5 步横排大卡片链）、M.splitStage（左右双大面板对比）、或左 M.heroStat + 右 M.docCard/M.grid，绝不要把内容缩成中间一条细长窄条！"
            if aspect_ratio == "16:9"
            else f"当前为 {aspect_ratio} 竖屏：请做好纵向层次与饱满占比，优先用 M.flowBand / M.splitStage / M.heroStat + M.grid / M.callout 撑满 65%~85% 安全区。"
        )
    hint_line = f"本幕专属视觉隐喻构思（务必忠实画出来！）：{concept_hint.strip()}\n" if concept_hint.strip() else ""
    return f"""你是顶级 stormzhang/Vox 风格信息动效导演兼 Canvas 2D 程序员。请为下面一幕写出 40~80 行杂志级质感、饱满、零压字的 60fps 动效代码，直接快速输出 JSON，不要多余解释。

画幅：{aspect_ratio} | 标题：{scene.title}{archetype_header} | 明暗偏好：{scene.motion_tone} | 时长：{timeline_dict.get('duration_ms', 4000)}ms
{layout_hint}
{hint_line}{archetype_block}{budget_block}精确逐拍口播（每拍都在 M.beat(i).start 触发清晰画面演进）：
{chr(10).join(beat_lines)}

硬约束：
1. **必须调用 M.headline(p1, p2)** 绘制顶部 Zone A 两段式大标题（传干净简短两段，无需手写 `/` 分隔符，绝不再在标题下方手写重影副标题）；
2. **构图饱满占满 Zone B 主舞台 65%–85%**：优先使用高冲击力杂志原语 M.flowBand / M.splitStage / M.heroStat / M.boxNode / M.pipe / M.grid / M.docCard / M.callout，严禁画散碎小方块或细线留下大片空白；
3. **字号大气易读**：标题 >= 28px、正文 >= 22px、核心数字 96–136px，严禁出现 < 20px 小字；
4. **四区硬隔离、绝对零重叠、零越界**：主舞台元素严格位于 Zone B `y ∈ [M.safeTop, M.stageBottom]`（18.5%–72.5%）与 `x ∈ [M.safeLeft, M.safeRight]`；底部结论条统一用 `M.callout(M.zoneCallout.centerY, ...)` 锁定在 Zone C（74.5%–82.5%）；Zone D（y >= 84%）严禁侵入！
{TOOLKIT_API_SPEC}
{repair_issues_block}{repair_block}
仅输出严格 JSON：{{"motion_concept":"20~50字构思","motion_tone":"light|dark","motion_code":"JS函数体"}}"""


def generate_motion_code_for_scene(
    scene: Scene,
    *,
    config: FactoryConfig,
    aspect_ratio: str = "3:4",
    theme: str = "editorial-motion",
    timeline_dict: Optional[Dict[str, Any]] = None,
    concept_hint: str = "",
    stage_dir: Optional[Path] = None,
    max_repairs: int = 2,
    verify_in_browser: bool = True,
    repair_issues: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Generate, validate, browser+X-Ray verify, and auto-repair bespoke code_motion JS for one scene."""
    tl = timeline_dict or build_estimated_scene_timeline(scene, fps=60)
    eff_stage_dir = Path(stage_dir) if stage_dir is not None else (config.root_dir / "stage")
    width, height = (1920, 1080) if aspect_ratio == "16:9" else ((1080, 1440) if aspect_ratio == "3:4" else (1080, 1920))

    prev_err = ""
    prev_code = ""
    attempts = 0
    last_errors: List[str] = []
    last_critical_findings: List[Dict[str, Any]] = []
    last_warnings: List[str] = []
    can_browser_verify = bool(verify_in_browser and (eff_stage_dir / "index.html").is_file())

    for attempt in range(max_repairs + 1):
        attempts = attempt + 1
        prompt = _build_motion_designer_prompt(
            scene,
            tl,
            aspect_ratio=aspect_ratio,
            theme=theme,
            concept_hint=concept_hint or scene.motion_concept,
            prev_error=prev_err,
            prev_code=prev_code,
            repair_issues=repair_issues,
        )
        raw_reply = _call_llm_text(prompt, config)
        payload = _extract_code_payload(raw_reply)
        code = str(payload.get("motion_code") or "").strip()
        concept = str(payload.get("motion_concept") or concept_hint or scene.motion_concept or "").strip()[:200]
        tone = str(payload.get("motion_tone") or scene.motion_tone or "auto").strip().lower()
        if tone not in ("auto", "light", "dark"):
            tone = "auto"

        static_errs = validate_motion_code(code)
        if static_errs:
            last_errors = static_errs
            prev_err = "; ".join(static_errs)
            prev_code = code
            continue

        stats: Dict[str, Any] = {}
        q_score = 90
        verification_status = "UNVERIFIED"
        ver_warnings: List[str] = []
        if can_browser_verify:
            sc_dict = scene.model_dump()
            sc_dict["template"] = "code_motion"
            sc_dict["motion_code"] = code
            sc_dict["motion_concept"] = concept
            sc_dict["motion_tone"] = tone
            ver = verify_motion_code_in_browser(
                sc_dict,
                tl,
                stage_dir=eff_stage_dir,
                width=width,
                height=height,
                aspect_ratio=aspect_ratio,
                theme=theme,
                # Final attempt only relaxes non-critical richness warnings;
                # critical X-Ray blockers (text/shape occlusion, OOB, runtime error) NEVER relax!
                strict_xray=(attempt < max_repairs),
            )
            stats = ver.get("stats") or {}
            q_score = int(ver.get("quality_score") or 0)
            ver_warnings = list(ver.get("warnings") or [])
            if not ver["ok"]:
                last_errors = list(ver.get("errors") or [])
                last_critical_findings = list(ver.get("critical_findings") or [])
                last_warnings = ver_warnings
                prev_err = "; ".join(last_errors)
                prev_code = code
                continue
            verification_status = "PASS"

        return {
            "ok": True,
            "verification_status": verification_status,
            "motion_code": code,
            "motion_concept": concept,
            "motion_tone": tone,
            "attempts": attempts,
            "quality_score": q_score,
            "stats": stats,
            "warnings": ver_warnings,
            "critical_findings": [],
            "errors": [],
        }

    return {
        "ok": False,
        "verification_status": "FAIL",
        "motion_code": prev_code,
        "motion_concept": concept_hint or scene.motion_concept,
        "motion_tone": scene.motion_tone,
        "attempts": attempts,
        "quality_score": 0,
        "stats": {},
        "warnings": last_warnings,
        "critical_findings": last_critical_findings,
        "errors": last_errors or ["动效代码校验未通过"],
    }


def _sanitize_vlm_review_meta(raw: Any) -> Dict[str, Any]:
    """Return a JSON-safe copy of VLM Art Director review metadata with zero raw image bytes."""
    if not isinstance(raw, dict):
        return {}
    clean: Dict[str, Any] = {}
    for k, v in raw.items():
        if k == "late_png" or isinstance(v, (bytes, bytearray)):
            continue
        if isinstance(v, dict):
            clean[k] = {sk: sv for sk, sv in v.items() if not isinstance(sv, (bytes, bytearray))}
        else:
            clean[k] = v
    return clean


def design_episode_code_motion(
    project_dir: Path,
    *,
    config: FactoryConfig,
    scene_ids: Optional[Sequence[str]] = None,
    max_scenes: int = 8,
    synthesize_timeline_first: bool = False,
    verify_in_browser: bool = True,
    enable_vlm_review: bool = True,
    max_workers: int = 7,
    max_repairs: int = 2,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    check_cancelled: Optional[Callable[[], None]] = None,
) -> Dict[str, Any]:
    """Upgrade selected core scenes in PARALLEL waves + ONE shared Chromium X-Ray batch verification (5x faster!)."""
    project_dir = Path(project_dir).resolve()
    script_path = project_dir / "script.yaml"
    if not script_path.is_file():
        raise FileNotFoundError(f"未找到分镜脚本: {script_path}")

    script = load_script(script_path)
    if synthesize_timeline_first:
        from factory.timeline import build_timeline_and_srt
        from factory.tts import create_tts_provider

        tts = create_tts_provider(
            config,
            cache_dir=project_dir / "work" / "tts_cache",
            profile=script.meta.tts.profile,
            explicit_provider=script.meta.tts.provider,
            explicit_voice=script.meta.tts.voice,
            explicit_resource_id=script.meta.tts.resource_id,
            speed=script.meta.tts.speed,
        )
        try:
            build_timeline_and_srt(script, project_dir, tts)
        finally:
            tts.close()

    skip_templates = {"slide_deck", "hero", "quote_excerpt", "split_media"}
    if scene_ids:
        wanted = set(scene_ids)
        targets = [sc for sc in script.scenes if sc.id in wanted and sc.template != "slide_deck"]
    else:
        targets = [sc for sc in script.scenes if sc.template not in skip_templates][: max(1, int(max_scenes))]

    total = len(targets)
    if not total:
        return {"total_targeted": 0, "upgraded_count": 0, "failed_count": 0, "upgraded": [], "failed": []}

    eff_stage_dir = config.root_dir / "stage"
    width, height = script.meta.dimensions
    aspect_ratio = script.meta.aspect_ratio
    theme = script.meta.theme
    timelines = {sc.id: _load_real_scene_timeline(project_dir, sc, fps=script.meta.fps) for sc in targets}

    # Per-scene state machine across parallel generation + batch browser verification waves
    states: Dict[str, Dict[str, Any]] = {
        sc.id: {
            "scene": sc,
            "ok": False,
            "attempts": 0,
            "prev_err": "",
            "prev_code": "",
            "code": "",
            "concept": sc.motion_concept or "",
            "tone": sc.motion_tone or "auto",
            "quality_score": 0,
            "errors": [],
            "vlm_review": None,
        }
        for sc in targets
    }

    workers = max(1, min(int(max_workers), total))
    backup_taken = False
    persisted_ids: set[str] = set()

    def _persist_newly_passed_scenes() -> int:
        nonlocal backup_taken
        newly_passed = [sc for sc in targets if states[sc.id]["ok"] and sc.id not in persisted_ids]
        if not newly_passed:
            return 0
        if not backup_taken:
            try:
                old_sc = load_script(script_path)
                save_script(old_sc, project_dir / "work" / "script_backup.yaml")
            except Exception:
                pass
            backup_taken = True
        for sc in newly_passed:
            st = states[sc.id]
            sc.template = "code_motion"
            sc.motion_code = st["code"]
            sc.motion_concept = st["concept"]
            if st["tone"] in ("auto", "light", "dark"):
                sc.motion_tone = st["tone"]
            persisted_ids.add(sc.id)
        save_script(script, script_path)
        render_script_preview(script, project_dir / "script_preview.md")
        return len(newly_passed)

    for wave_idx in range(max_repairs + 1):
        if check_cancelled is not None:
            check_cancelled()
        pending_ids = [sc.id for sc in targets if not states[sc.id]["ok"]]
        if not pending_ids:
            break

        if on_progress is not None:
            done_so_far = total - len(pending_ids)
            wave_lbl = "并发编写 60fps 动效代码" if wave_idx == 0 else f"第 {wave_idx} 轮 X-Ray 自动精修"
            on_progress(done_so_far, total, f"AI 动效工厂：{wave_lbl}（{len(pending_ids)} 幕并发中）...")

        # 1) Parallel LLM code generation wave
        def _gen_one(sid: str) -> Tuple[str, Optional[Dict[str, Any]], Optional[str]]:
            st = states[sid]
            sc_obj = st["scene"]
            prompt = _build_motion_designer_prompt(
                sc_obj,
                timelines[sid],
                aspect_ratio=aspect_ratio,
                theme=theme,
                concept_hint=sc_obj.motion_concept,
                prev_error=st["prev_err"],
                prev_code=st["prev_code"],
            )
            try:
                raw = _call_llm_text(prompt, config)
                return sid, _extract_code_payload(raw), None
            except Exception as exc:
                return sid, None, str(exc)

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, len(pending_ids))) as pool:
            futs = [pool.submit(_gen_one, sid) for sid in pending_ids]
            wave_candidates: List[str] = []
            for fut in concurrent.futures.as_completed(futs):
                if check_cancelled is not None:
                    check_cancelled()
                sid, payload, err = fut.result()
                st = states[sid]
                st["attempts"] += 1
                if err or not payload:
                    st["errors"] = [err or "大模型未返回动效代码"]
                    st["prev_err"] = st["errors"][0]
                    continue
                code = str(payload.get("motion_code") or "").strip()
                concept = str(payload.get("motion_concept") or st["concept"] or "").strip()[:200]
                tone = str(payload.get("motion_tone") or st["tone"] or "auto").strip().lower()
                if tone not in ("auto", "light", "dark"):
                    tone = "auto"
                st["code"] = code
                st["concept"] = concept
                st["tone"] = tone
                static_errs = validate_motion_code(code)
                if static_errs:
                    st["errors"] = static_errs
                    st["prev_err"] = "; ".join(static_errs)
                    st["prev_code"] = code
                else:
                    wave_candidates.append(sid)

        # 2) Shared single-browser X-Ray batch verification for all static-valid scenes in this wave!
        if wave_candidates and verify_in_browser and (eff_stage_dir / "index.html").is_file():
            if on_progress is not None:
                done_so_far = sum(1 for s in states.values() if s["ok"])
                on_progress(done_so_far, total, f"正在用共享浏览器对 {len(wave_candidates)} 幕执行 X-Ray 零重叠与动态验收...")
            pairs = []
            for sid in wave_candidates:
                st = states[sid]
                sc_dict = st["scene"].model_dump()
                sc_dict["template"] = "code_motion"
                sc_dict["motion_code"] = st["code"]
                sc_dict["motion_concept"] = st["concept"]
                sc_dict["motion_tone"] = st["tone"]
                pairs.append((sc_dict, timelines[sid]))

            ver_list = verify_motion_batch_in_browser(
                pairs,
                stage_dir=eff_stage_dir,
                width=width,
                height=height,
                aspect_ratio=aspect_ratio,
                theme=theme,
                strict_xray=(wave_idx < max_repairs),
            )
            xray_passed_with_png: List[Tuple[str, Optional[bytes]]] = []
            for sid, ver in zip(wave_candidates, ver_list):
                st = states[sid]
                if ver["ok"]:
                    st["ok"] = True
                    st["verification_status"] = "PASS"
                    st["errors"] = []
                    st["quality_score"] = int(ver.get("quality_score") or 90)
                    xray_passed_with_png.append((sid, ver.get("late_png")))
                else:
                    st["verification_status"] = "FAIL"
                    st["errors"] = ver["errors"]
                    st["prev_err"] = "; ".join(ver["errors"])
                    st["prev_code"] = st["code"]

            # 2b) Per-scene VLM Art Director vision-in-the-loop critique & auto-refinement
            if xray_passed_with_png and enable_vlm_review:
                try:
                    import factory.eval_multimodal as eval_mm

                    detect_vlm_fn = getattr(eval_mm, "detect_eval_vlm_backend", None)
                    review_vlm_fn = getattr(eval_mm, "review_scene_frame_with_vlm", None)
                except Exception:
                    detect_vlm_fn = None
                    review_vlm_fn = None

                vlm_info = detect_vlm_fn(config) if callable(detect_vlm_fn) else {}
                vlm_targets = [
                    (sid, png)
                    for sid, png in xray_passed_with_png
                    if isinstance(png, (bytes, bytearray)) and len(png) > 0
                ]
                if (
                    callable(review_vlm_fn)
                    and isinstance(vlm_info, dict)
                    and vlm_info.get("configured")
                    and vlm_targets
                ):
                    vlm_model = str(vlm_info.get("model") or vlm_info.get("backend") or "VLM")
                    if on_progress is not None:
                        done_so_far = sum(1 for s in states.values() if s["ok"])
                        on_progress(
                            done_so_far,
                            total,
                            f"独立视觉总监 ({vlm_model}) 正在睁眼审片（{len(vlm_targets)} 幕并发中）...",
                        )

                    def _review_one(sid: str, png_bytes: bytes) -> Tuple[str, Dict[str, Any]]:
                        st_local = states[sid]
                        sc_obj = st_local["scene"]
                        spoken_lines = [
                            ln.text.strip()
                            for beat in sc_obj.beats
                            for ln in beat.lines
                            if ln.text.strip()
                        ]
                        try:
                            res = review_vlm_fn(
                                bytes(png_bytes),
                                config=config,
                                scene_title=sc_obj.title,
                                visual_metaphor=st_local["concept"] or sc_obj.motion_concept,
                                visual_archetype=str(sc_obj.motion_variant or "").strip(),
                                spoken_lines=spoken_lines,
                                aspect_ratio=aspect_ratio,
                            )
                            return sid, _sanitize_vlm_review_meta(res)
                        except Exception as exc:
                            return sid, {
                                "available": False,
                                "passed": True,
                                "status": "UNVERIFIED",
                                "backend": vlm_info.get("backend", "none"),
                                "model": vlm_model,
                                "scores": {},
                                "is_generic_cards": False,
                                "summary": "",
                                "fix_instruction": "",
                                "error": str(exc),
                            }

                    with concurrent.futures.ThreadPoolExecutor(
                        max_workers=min(workers, len(vlm_targets))
                    ) as vlm_pool:
                        vlm_futs = [vlm_pool.submit(_review_one, sid, png) for sid, png in vlm_targets]
                        for vfut in concurrent.futures.as_completed(vlm_futs):
                            if check_cancelled is not None:
                                check_cancelled()
                            sid, vlm_res = vfut.result()
                            st = states[sid]
                            st["vlm_review"] = vlm_res
                            if vlm_res.get("available") is True and vlm_res.get("passed") is False:
                                scores = vlm_res.get("scores") or {}
                                score_summary = (
                                    f"content_fit={scores.get('content_fit', '?')}/5, "
                                    f"aesthetics={scores.get('aesthetics', '?')}/5, "
                                    f"legibility={scores.get('legibility', '?')}/5"
                                )
                                generic_note = (
                                    "（被判定为千篇一律通用卡片模板，必须严格按本幕构图原型彻底重构）"
                                    if vlm_res.get("is_generic_cards")
                                    else ""
                                )
                                fix_inst = str(
                                    vlm_res.get("fix_instruction")
                                    or vlm_res.get("summary")
                                    or "请重构画面布局并提升构图美学与清晰度"
                                ).strip()
                                critique_msg = (
                                    f"独立视觉总监审片未通过（{score_summary}）{generic_note}：{fix_inst}"
                                )
                                if wave_idx < max_repairs:
                                    st["ok"] = False
                                    st["verification_status"] = "VLM_REVIEW"
                                    st["errors"] = [critique_msg]
                                    st["prev_err"] = critique_msg
                                    st["prev_code"] = st["code"]
                                # On final wave (wave_idx == max_repairs), X-Ray passed with zero critical blockers,
                                # so keep st["ok"] = True and attach vlm_review metadata for clean termination.
        else:
            for sid in wave_candidates:
                states[sid]["ok"] = True
                states[sid]["verification_status"] = "UNVERIFIED"
                states[sid]["errors"] = []
                states[sid]["quality_score"] = 90

        # 3) Incremental persistence right after every wave so finished scenes appear immediately!
        newly_saved = _persist_newly_passed_scenes()
        if newly_saved and on_progress is not None:
            passed_now = len(persisted_ids)
            on_progress(passed_now, total, f"第 {wave_idx + 1} 波完成并实时写入：已通过 {passed_now}/{total} 幕")

    upgraded: List[Dict[str, Any]] = []
    failed: List[Dict[str, Any]] = []
    for sc in targets:
        st = states[sc.id]
        if st["ok"]:
            item_out: Dict[str, Any] = {
                "scene_id": sc.id,
                "concept": sc.motion_concept,
                "tone": sc.motion_tone,
                "attempts": st["attempts"],
                "quality_score": st["quality_score"],
                "verification_status": st.get("verification_status", "UNVERIFIED"),
            }
            if st.get("vlm_review") is not None:
                item_out["vlm_review"] = _sanitize_vlm_review_meta(st["vlm_review"])
            upgraded.append(item_out)
        else:
            fail_out: Dict[str, Any] = {
                "scene_id": sc.id,
                "verification_status": st.get("verification_status", "FAIL"),
                "errors": st["errors"],
            }
            if st.get("vlm_review") is not None:
                fail_out["vlm_review"] = _sanitize_vlm_review_meta(st["vlm_review"])
            failed.append(fail_out)

    if on_progress is not None:
        on_progress(total, total, f"AI 专属动效完成：通过 {len(upgraded)}/{total} 幕，保留兜底 {len(failed)} 幕")

    return {
        "total_targeted": total,
        "upgraded_count": len(upgraded),
        "failed_count": len(failed),
        "upgraded": upgraded,
        "failed": failed,
    }
