# Editorial Motion `M` 60fps 弹簧画笔库参考手册

用于 `template: "code_motion"` 的 `motion_code` 字段。代码运行在受限严格模式沙箱 `function render(ctx, M)` 内，画布已由 `M.bg()` 预填充当前明暗底色（暖石 `#EAE6DE` 或炭黑 `#1D1C1A`）。

## 1. 画布坐标与绝对安全区

| 属性 | 默认 `3:4` (`1080×1440`) 含义 | 使用纪律 |
|---|---|---|
| `M.W`, `M.H`, `M.cx`, `M.cy` | 画布宽高与中心点 | 优先用相对坐标或居中偏移，兼顾 `3:4` / `9:16` / `16:9` |
| `M.safeTop` / `M.safeBottom` | `0.19*H` (~274px) ~ `0.84*H` (~1210px) | **所有主视觉与标签严格画在 `y ∈ [M.safeTop+16, M.safeBottom-20]`**；底部留给无黑底裸字字幕 |
| `M.safeLeft` / `M.safeRight` | `0.08*W` (~86px) ~ `0.92*W` (~994px) | 左右留白至少 80px，拒绝贴边拥挤 |

## 2. 精确时间轴与 60fps 解析阻尼弹簧

- `M.t`：当前本地毫秒；`M.dur`：本幕总毫秒；`M.p`：`0..1` 进度。
- `M.beat(i)`：返回第 `i` 拍对象 `{ id, start, end, dur }`（始终用 `M.beat(i).start` 踩点，不要写死秒数！）。
- `M.spring(elapsedMs, preset)`：真实解析阻尼弹簧（O(1) 确定性，带克制自然过冲）：
  - `"snappy"`：干脆利落登场（标题、计数、提示条）
  - `"liquid"`：丝滑位移、曲线伸展、卡片进出
  - `"bouncy"`：弹性印章、徽章弹出、图标点亮
  - `"gentle"`：缓慢推拉、指针滑行
- `M.shake(hitMs, amp=7, decayMs=140)`：撞击瞬间物理微震颤（px）。
- `M.wave(periodMs=1400, phase=0)`：`0..1` 柔和呼吸脉动（LED、焦点光环）。
- `M.norm(t, t0, t1)` / `M.clamp(v, a, b)` / `M.lerp(a, b, t)` / `M.ease(x)` / `M.expo(x)` / `M.counter(a, b, p, dec)`。

## 3. 统一 4 色极简配色 `M.C`（自动适配 `motion_tone: "light" | "dark"`）

- `M.C.bg`：暖石纸底 `#EAE6DE` / 炭黑 `#1D1C1A`
- `M.C.surface`：卡片面 `#FBF9F5` / `#282623`
- `M.C.ink` / `M.C.muted`：主墨色 / 次级说明灰
- `M.C.accent` / `M.C.accentTint`：陶土红主强调色 / 柔红高亮底条
- `M.C.slate`：石板蓝对比色；`M.C.green`：合规/通过/接管绿

## 4. 高阶绘图原语

- **`M.headline(part1, part2?, { part2StartMs })`**：标准顶部两段式大标题（前墨后红），每幕顶部固定调用一次，不手写过小标题。
- **`M.card(x, y, w, h, { fill, stroke, radius, alpha })`**：浮空质感卡片（`x,y` 为左上角）。
- **`M.roundRect(x, y, w, h, r, fill, stroke, lw)`**：圆角矩形底框/色块盖章。
- **`M.pill(cx, cy, label, { bg, color, stroke, size, h, padX, alpha })`**：居中自适应宽度胶囊徽章。
- **`M.text(str, x, y, { size, weight, color, align, baseline, maxWidth, num, alpha })`**：清晰排版文字（正文标签建议 `size ≥ 21`）。
- **`M.strikethrough(x, y, w, progress, color, lw)`**：红线从左到右划除动画。
- **`M.path(ptsOrFn, progress, { color, width, halo, dashed, dot, alpha })`**：亚像素无阶梯连续曲线（传 `[[x0,y0],...]` 自动 Catmull-Rom 平滑，支持 `halo: true` 穿墙白边切割效果）。
- **`M.wall(x, y, w, h, label, alpha)`**：带锁孔的隔离拦截红墙。
- **`M.cursor(x, y, scale)` / `M.arrow(x, y, angle, scale, color)` / `M.ring(cx, cy, r, { fill, stroke, width })`**。
- **`M.icon(name, cx, cy, size, color)`**：内置 18 种极简矢量图标：`bank`, `server`, `shield`, `lock`, `book`, `coin`, `chip`, `globe`, `user`, `bolt`, `code`, `warning`, `check`, `gear`, `flame`, `lens`, `chart`, `rocket`。

## 5. 视觉质量自查四准则

1. **先画连线、再画卡片、最后画浮动胶囊**（Z-order 从底层到顶层，杜绝卡片遮住胶囊文字）；
2. **同一幕内旧元素退场再让新元素接管**（避免新旧图形叠成一团）；
3. **亮暗交替**：连续 2~3 幕暖纸后，在关键数据冲击、危机转折或收尾闭环切入 1 幕 `motion_tone: "dark"`；
4. **每幕必经真眼审图**：始终先跑 `audit_code_motion.py` 查看拼图再渲染 60fps 成品。
