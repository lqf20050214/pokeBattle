# 界面显示逻辑分析与样式优化选型

> **已归档（2026-12-04）**：Tk 方案已下线，旧 `src/pkbattle/ui/` 已删除；
> 现行实现为 `src/pkbattle/ui_qt/`（PySide6）。本文仅作为选型过程的记录保留。
>
> 状态：**方案整理稿，未改动任何代码**。请确认方向后再进入实施。
> 分析范围：`src/pkbattle/ui/`（13 个文件，约 6800 行）+ `run.py` + `app.py`。

---

## 1. 现状总览

### 1.1 技术栈

| 层 | 技术 |
|---|---|
| GUI 框架 | Tkinter / ttk（标准库，无第三方 UI 依赖） |
| 图像处理 | OpenCV（resize/cvtColor）+ PIL（超采样圆角、渐变、ImageTk） |
| 字体/文本 | `Microsoft YaHei`，`tkfont.Font.measure()` 逐字测量做自适应排版 |
| 打包 | PyInstaller（`dist/` 下已有产物） |
| 识别链路 | OpenCV → ONNX (PP-OCRv4) → ResNet50 特征 → mini-racer (V8 伤害计算) |

### 1.2 线程模型（铁律）

```
采集线程 ──写帧──> FrameHub ──> 识别线程(AnalysisWorker) ──事件──> events 队列
                                                                    │
主线程(Tk) <── root.after(33) _tick() 消费 <────────────────────────┘
```

- **只有主线程碰 Tk**；所有后台任务（OCR、设备探测、特征重建、爬虫）统一走 `thread + queue + after 轮询`，实现正确且一致。
- 主循环 `_tick()`（`app.py:1552`）每 33ms 一次：热加载配置 → 取帧渲染（受 `preview.max_fps=30` 限流）→ 消费事件队列 → 测试进度。

### 1.3 窗口体系

- `overrideredirect(True)` 无边框窗口，自绘顶部 18px 拖动条 + 最小化/全屏/关闭图标按钮（PIL 运行时绘制）。
- 通过 Win32 `WS_EX_APPWINDOW` 补回任务栏入口；最小化/全屏也走 Win32（Tk 的 iconify/fullscreen 对 override 窗口无效）。
- 布局全部用 **grid 权重百分比**，刻意不用 `ttk.PanedWindow`（注释里写明其 weight 会被子控件请求宽度干扰）：
  - 主区 : 日志 = 85 : 15（固定）
  - 左区三栏 我方 : 视频 : 对方 = 16 : 68 : 16
  - 视频下方三栏 速度轴 : 伤害矩阵 : 互相伤害 = 20 : 40 : 40（`app.json` 可覆盖）
  - 各容器 `grid_propagate(False) / pack_propagate(False)` 压住请求宽度，保证比例严格成立。

---

## 2. 各界面模块的绘制方式

界面是「**ttk 骨架 + 大量 Canvas 自绘**」的混合形态：

| 模块 | 结构 | 绘制方式 | 刷新策略 | 体量 |
|---|---|---|---|---|
| `app.py` 主窗口 | Frame/Canvas | 视频帧 ImageTk + ROI 虚线框 + 场况 HUD（stipple 模拟半透明圆角药丸） | 每帧渲染；HUD 带签名去重 | 1820 行 |
| `team_panel.py` 队伍卡片 | 6×TeamCard，每卡一个 Canvas | 重度自绘：精灵图水印背景、属性图标、圆角勾选框、4 招式行、6 能力行 | `set_team` 全量重建 / `update_slot` 单卡增量 | 1246 行 |
| `speed_panel.py` 速度轴 | 单 Canvas | 自绘图表：竖轴、连线（PIL 3× 超采样）、3 段速度条、排名配色 | delete-all 全量重绘 | 472 行 |
| `damage_matrix_panel.py` 伤害矩阵 | 单 Canvas | 6×6 网格 + 对角线 + 双向标签 | 全量重绘（最轻的 Canvas 面板） | 147 行 |
| `duel_panel.py` 互相伤害 | 单 Canvas | 2×2 象限卡、圆角块、伤害条（PIL 超采样）、逐字符截断排版 | 全量重绘 | 335 行 |
| `key_skill_panel.py` 关键技能 | 单 Canvas | 5 行分类 + 头像行 | 全量重绘 | 136 行 |
| `roi_editor.py` 区域配置 | Toplevel + Notebook | 帧图 + ROI 矩形 + 拖拽橡皮筋 | **拖拽 mousemove 全量重绘（含整帧 cv2→ImageTk 重解码）** | 1032 行 |
| `team_manager.py` 队伍管理 | Treeview + ~200 控件弹窗 | 圆角卡片/圆角输入框（smooth polygon） | 全量重建 | 858 行 |
| `data_manager.py` 数据管理 | Notebook + Treeview + Canvas | 无自绘（卡片为普通 Frame） | **已做虚拟化滚动**（只渲染可见行）、搜索防抖 200ms | 1666 行 |
| `log_analysis_panel.py` 日志分析 | 控制器（复用主 Text） | 无自绘 | 逐条增量 + 节流落盘 | 491 行 |
| `feature_rebuild.py` 进度 | Label + Progressbar | 无 | 队列轮询 150ms | 85 行 |

**共性模式**：所有 Canvas 图表面板都是 `<Configure>` → `delete("all")` → 全量重绘；共享 `load_sprite_photo` / `load_type_photo` 图片缓存。

---

## 3. 性能现状：热点清单

按严重程度排序（均在主线程/UI 线程上）：

| # | 热点 | 位置 | 触发频率 | 影响 |
|---|---|---|---|---|
| 1 | **`TeamCard._make_bg` 每次 `_draw()` 都重开精灵图 + LANCZOS 缩放 + alpha 合成** | `team_panel.py:615` | 每次窗口缩放/交互/槽位更新 × 12 张卡 | 12 张卡时拖动窗口会明显卡顿，是最热路径 |
| 2 | **`RoiEditor._redraw` 拖拽时每次 mousemove 整帧 cv2.resize + cvtColor + ImageTk** | `roi_editor.py:538` | 拖框全程（60Hz 鼠标事件） | 拖 ROI 时掉帧、发热 |
| 3 | `SpeedPanel._draw_conn_lines` / `DuelPanel._draw_bars`：全画布 RGBA PIL 图 → LANCZOS 降采样 → PhotoImage | `speed_panel.py:335`、`duel_panel.py:235` | 每次 Configure/数据变化 | 中等；PIL 单次 10~30ms 级 |
| 4 | `_form_bg` 纯 Python 逐像素渐变（64×64 循环） | `team_panel.py:186` | 缓存上限 24，冷启动时 | 一次性成本 |
| 5 | 大量 `tkfont.Font.measure()` 逐字符试探（duel `_fit` 截断、`_pct_layout`、HUD 测量） | 各面板 | 每次重绘 | 单次小、总量可观 |
| 6 | Canvas `stipple` 模拟半透明 HUD、`smooth polygon` 模拟圆角 | `app.py`、各面板 | 每帧/每次重绘 | 不算慢，但视觉精度受限（见下） |

> 视频预览本身（`_render`）没问题：有 `max_fps=30` 限流 + `max_width` 封顶 + 帧号去重。

**结构性根因**：Tk Canvas 没有 alpha/抗锯齿/圆角原生支持，所以代码用「PIL 离屏超采样 + stipple + 多边形逼近」补视觉质量，而 PIL 合成又只能跑在主线程 —— 视觉需求直接转化为主线程 CPU 成本。**换框架的本质收益在这里，而不只是"好看"。**

---

## 4. 美观现状：受 Tk 能力限制的点

- 圆角靠 polygon 逼近 + 超采样位图，边缘质量与一致性一般；
- 半透明只有 stipple 网点（HUD 药丸实际是抖动网点，不是真 alpha）；
- 无阴影/发光/渐变动画；ttk 原生控件样式陈旧（按钮、滚动条、Treeview 是 Win98~7 风格）；
- 无 DPI 感知的自适应（依赖系统缩放设置）；
- 悬停/按压等微交互全部手写 `<Enter>/<Leave>`。

---

## 5. 框架选型（供确认）

### 方案 A：留在 Tkinter，先做性能 + 轻度美化（低风险）

**内容**：修复热点 1/2（`_make_bg` 按尺寸缓存、ROI 拖拽只重画矩形层不重解码帧图）+ 引入 `sv-ttk`（Sun Valley 主题，Win11 风格 ttk 皮肤，单依赖纯 Tcl）或 `ttkbootstrap`。

| 性能 | 美观 | 工作量 | 风险 |
|---|---|---|---|
| ★★★★（热点修复收益立竿见影，卡顿问题 80% 解决） | ★★（ttk 控件变现代，Canvas 自绘部分不变） | 小（1~3 天） | 极低，零迁移 |

- 优点：不动架构、不加重依赖、PyInstaller 体积几乎不变。
- 缺点：Canvas 图表的圆角/半透明/抗锯齿天花板不变，长期美观上限低。

### 方案 B：迁移 PySide6（Qt）（中风险，推荐认真考虑）

**内容**：保留线程模型（Qt 同样要求主线程碰 UI，信号槽与现有 queue+after 模式一一对应），Canvas 面板改 `QGraphicsScene` 或 QSS+QPainter。

| 性能 | 美观 | 工作量 | 风险 |
|---|---|---|---|
| ★★★★★（QPainter 原生抗锯齿/alpha/圆角，无需 PIL 超采样；`QImage` 直接包 OpenCV buffer，视频路径零拷贝级别） | ★★★★（QSS 完整样式表、真半透明、动画框架、无边框窗口原生支持） | 大（UI 层约 6800 行重写，业务/识别层完全不动） | 中：视频预览用 `QVideoWidget` 需验证采集卡源；打包体积 +60~80MB |

- 优点：**性能和美观同时解决根因**；无边框/任务栏那些 Win32 hack 可以全删；高 DPI 原生。
- 缺点：一次性迁移成本高；团队需熟悉 Qt；PyInstaller 需要重调打包。

### 方案 C：pywebview / Electron 式 Web 前端（高风险）

**内容**：Python 侧只保留识别引擎做本地服务（WebSocket 推事件），界面用 HTML/CSS（Vue/React）。

| 性能 | 美观 | 工作量 | 风险 |
|---|---|---|---|
| ★★★（DOM 渲染 30fps 视频流有额外开销，需 MJPEG/WebCodecs 方案） | ★★★★★（CSS 上限最高） | 很大（前后端两套工程 + 通信层） | 高：视频帧序列化开销、打包复杂（WebView2 运行时依赖）、调试链路变长 |

- 适合的情景：未来想把界面拆成独立工具/远程面板时再考虑，现阶段不推荐。

### 方案 D：分阶段混合（推荐的折中路线）

1. **第一阶段（等同方案 A）**：修热点 1/2 + `sv-ttk` 主题，立刻解决卡顿与"一眼旧"的问题；同时把 Canvas 面板的绘制收敛到统一的「绘制基类」，为迁移做铺垫。
2. **第二阶段（可选，视第一阶段效果）**：若美观仍不满足，按面板逐个迁移 PySide6（先 `roi_editor`/`speed_panel` 这类重绘大户，主窗口最后换）。

| 性能 | 美观 | 工作量 | 风险 |
|---|---|---|---|
| ★★★★ → ★★★★★ | ★★ → ★★★★ | 分期投入 | 低（每期都可停） |

---

## 6. 选型对比速查

| 维度 | A: Tk 优化 | B: PySide6 | C: Web 前端 |
|---|---|---|---|
| 主线程卡顿根除 | 大部分（PIL hack 全删才能根治） | 根治 | 根治（换通信开销） |
| 视频预览路径 | 现状（已够用） | 最优（QImage 零转换） | 需额外设计 |
| 圆角/半透明/动画 | 不行 | 好 | 最好 |
| 迁移工作量 | 1~3 天 | 3~6 周 | 6 周+ |
| 新增依赖体积 | ~1MB | ~80MB | ~2MB（依赖系统 WebView2） |
| 无边框窗口 hack 可删除 | 否 | 是（原生支持） | 是 |
| 打包（PyInstaller）兼容 | 不变 | 需重调 | 需重调 |

---

## 8. 决策记录

- ~~2026-12-03 初次确认：方案 D（Tk 内优化 + 预留迁移口，不换框架）~~
- **2026-12-03 最终决策（推翻上一条）：更换框架，迁移 PySide6。** 功能界面清单、架构设计与分阶段实施计划见《[ui-migration-pyside6-plan.md](ui-migration-pyside6-plan.md)》，本文档保留作为选型分析依据。

---

## 9. 第一阶段实施计划（Tk 内优化，1~3 天）

### 9.1 性能热点修复

| # | 修改 | 位置 | 方案 |
|---|---|---|---|
| H1 | `TeamCard._make_bg` 按尺寸缓存 | `team_panel.py:615` | 缓存键 = (精灵资源 id, 目标宽高)；命中则直接返回 PhotoImage，未命中才走 LANCZOS + alpha 合成。LRU 上限与 `_form_bg` 一致量级（~24×2 侧） |
| H2 | ROI 拖拽不重解码帧图 | `roi_editor.py:523` | 把「帧位图」与「矩形/标签」拆成两层 Canvas item：帧图只在换图/缩放时生成一次；`_on_motion` 拖拽只 `coords/itemconfig` 矩形层，不再 cv2.resize + cvtColor + ImageTk |
| H3 | PIL 超采样结果缓存 | `speed_panel.py:335`、`duel_panel.py:235` | 连线图/伤害条按 (尺寸, 数据签名) 缓存；数据不变 + 尺寸不变时复用 |
| H4 | 字体测量消重 | `duel_panel._fit/_pct_layout` 等 | 每次重绘前先测"当前尺寸+字号"组合，结果按 (text, font) 记忆化；HUD 已有签名去重，不动 |

### 9.2 主题与观感

- 引入 `sv-ttk`（依赖 ~1MB，纯 Tcl 主题）：`sv_ttk.set_theme("light")`，应用后统一 ttk 控件（按钮/滚动条/Treeview/Combobox）为 Win11 风格。
- 自绘 Canvas 面板配色微调对齐主题（背景/分隔线色值集中到一处常量，见 9.3）。
- 保留现有浅色基调；`app.json` 增加可选 `ui.theme: light|dark`，默认 light。

### 9.3 统一绘制层（迁移预留口）

新增 `src/pkbattle/ui/draw.py`，把散落各面板的绘制原语收敛为单一入口：

```
round_rect(canvas, ...)          # 圆角矩形（当前 _round_rect_points/_round_box 多处重复实现）
alpha_pill(canvas, ...)          # 半透明药丸（替代 stipple hack，留 Qt 实现位）
measure_text(text, font)         # 字体测量记忆化
sprite_photo(...) / type_photo(...)  # 收编 team_panel 的两个共享缓存
supersample(size_key, painter)   # PIL 超采样缓存框架（H3 的通用化）
```

- 各面板改调 `draw.py`，行为不变；后续若迁 Qt，只需为同一接口提供 QPainter 后端。
- 明确**不抽**的部分：布局、事件绑定、线程模型——这些本来就是 Tk 强耦合，迁移时重写更干净。

### 9.4 验证方式

- 缩放主窗口（含 12 张满卡）拖动 10 秒，任务管理器观察主线程 CPU 与视觉流畅度；
- ROI 编辑器连续拖框，确认矩形跟随无掉帧、帧图不闪；
- 识别链路回归：`--source video:` 跑一段测试视频，日志条数与修复前一致；
- sv-ttk 生效后逐面板目检（弹窗、Treeview、下拉菜单）。

### 9.5 第二阶段（暂不启动，仅备忘）

按面板逐个迁 PySide6，顺序建议：`roi_editor` → `speed_panel`/`duel_panel` → 主窗口。启动条件见第 8 节。
