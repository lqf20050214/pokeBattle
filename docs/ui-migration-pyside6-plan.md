# 界面框架迁移方案：Tkinter → PySide6

> **已完成（2026-12-04）**：P0~P6 全部落地，`src/pkbattle/ui_qt/` 为唯一界面，
> 旧 Tk 版已删除。进度与验证记录见《[ui-migration-progress.md](ui-migration-progress.md)》。
> 本文保留作为设计与迁移过程的依据，不再随代码更新。
>
> 状态：~~方案与计划稿，未改动任何代码~~（历史原文，保留不改）。
> 前置分析见《[ui-architecture-and-framework-options.md](ui-architecture-and-framework-options.md)》。
> 决策日期：2026-12-03。

---

## 0. 目标与结论

- **目标**：把 `src/pkbattle/ui/`（Tkinter，13 文件约 6800 行）迁移到 **PySide6 (Qt6)**，一次性解决性能根因（PIL 超采样/stipple hack 全删）与美观上限（原生抗锯齿、真 alpha、QSS、动画、高 DPI）。
- **不变更范围**：识别链路、线程模型、数据层全部保持原样（见 §2），**只换 UI 层**。
- **实施方式**：并行双 UI（`run.py --ui qt` 新入口），迁移期 Tk 版可继续日常使用，逐阶段切换，最后收口。

### 为什么是 PySide6 而不是 Web

- 性能：`QPainter` 原生抗锯齿/圆角/alpha，PIL 离屏超采样代码全部删除；视频帧 `ndarray → QImage` 零中间拷贝。
- 迁移代价：现有 `queue + after(33)` 线程模型与 Qt 的 `QTimer` 主线程模型一一对应，识别线程代码零改动。
- 无边框窗口：`FramelessWindowHint` 原生支持，现有 Win32 hack（任务栏入口/SW_MINIMIZE/topmost 全屏）全部删除。
- Web 方案（pywebview）被否：视频帧序列化开销、双工程链路、打包复杂度，收益只在 CSS 上限，见选型文档 §5C。

---

## 1. 现有功能界面与功能清单（迁移对照基线）

> 以下为**完整功能清单**，迁移时逐项对照验收，防止行为细节丢失（这些细节多是踩坑踩出来的）。

### 1.1 主窗口（`app.py`）

| 功能 | 现状细节 |
|---|---|
| 无边框窗口 | `overrideredirect`，顶部 18px 拖动条（`#e9edf3`，光标 fleur），点住拖动移动 |
| 窗口按钮 | 拖动条右侧：最小化 / 全屏 / 关闭；PIL 运行时绘制图标；悬停变底色（关闭悬停红色 `#e81123`）；全屏图标随状态切换（进入/还原） |
| 全屏 | F11 或按钮；铺满屏幕 + 临时 topmost；退出还原记忆的 geometry |
| 任务栏 | Win32 `WS_EX_APPWINDOW` 补入口；最小化走 `SW_MINIMIZE` |
| 初始尺寸 | `min(1720, max(1280, 屏宽-20)) × min(960, max(720, 屏高-60))`，居中 |
| 布局比例 | 主区:日志 = 85:15；我方:视频:对方 = 16:68:16；视频下方 速度:矩阵:互相 = 20:40:40（`app.json → ui.bottom_splits` 可覆盖）；关键技能条固定 185px（标题 15 + 5 行 × 34） |
| 视频区 | 固定 16:9、按列宽反推高度、超宽居中留黑边；速度轴区最小高 120px |
| 配置热加载 | 主循环每 0.5s 重载 `config/*.json`，改完保存即生效 |
| 主循环节拍 | `after(33)`：取帧渲染（`preview.max_fps=30` 限流 + 帧号去重）→ 消费事件队列 → 测试进度 |
| 异常兜底 | Tk 回调异常写 `logs/crash.log`；`pythonw` 无控制台也可见 |

### 1.2 事件协议（识别线程 → UI，迁移后原样保留）

`cameras` / `status` / `probe` / `error` / `battle_start` / `session_new` / `text` / `ability` / `hp` / `phase` / `turn` / `reset` / `opponent_team` / `opponent_status` / `capture_eof`

### 1.3 视频预览区

| 功能 | 细节 |
|---|---|
| 帧渲染 | OpenCV resize(`INTER_AREA`) → RGB → 位图，居中，`preview.max_width`(默认1600) 封顶 |
| ROI 叠框 | `preview.draw_rois`（默认关）；实线=已标定 / 虚线=未标定；每框独立颜色 + 左上标签 |
| 场况 HUD | 天气/场地/空间居中一列；我方顺风左列、对方顺风右列；半透明圆角药丸 + `标签 剩余/总回合`；字号 11~20 自适应画布并按宽度缩；内容签名去重防闪 |
| 宽高比警告 | 非 16:9 源在状态区黄字提示 |

### 1.4 队伍面板（`team_panel.py`，我方/对方各 6 卡）

| 功能 | 细节 |
|---|---|
| 卡片布局 | 左色条 + 整卡 Canvas：左列 = 道具/特性/4 招式（颜色块内先制度+名称、威力靠右、PP 占位；先制度 0 不显示；名称 5 字截断）；右列 = 属性图标 + 名字 + 6 能力行（名称 2 字+↑↓ 性格修正、数值右对齐）；立绘等比缩放靠右作背景水印 |
| 形态切换 | 仅我方：名字后 `⇄` 循环切换，立绘/属性/能力值/特性联动；底部三栏随之刷新 |
| 对方卡片差异 | 名字前带 `?`（使用率候选）；低置信度（特征距离 > `score_max`）琥珀描边；无 `⇄` |
| 勾选 | 卡片勾选框决定该只是否参与速度轴/矩阵/互相伤害计算 |
| 状态行 | `idle/busy/ok/warn/fail` 五态文案（自动识别中 n/6、部分识别 n/6 · k 项低置信度（点此重试）、识别失败点此重试等）；对方状态行可点击重试（用当前帧重跑） |
| 刷新粒度 | `set_team` 全量重建（清勾选）；`update_slot` 单卡增量（保勾选/滚动/形态）；日志分析回写走增量 |
| 滚动 | 外层 Canvas 滚动容器承 6 卡 |
| 详情弹窗 | 代码保留（`show_detail`），当前版本未挂点击——迁移时不做 |

### 1.5 底部三栏分析区

| 面板 | 内容 |
|---|---|
| `SpeedPanel` 速度轴 | 竖轴；我方 6 头像+速度点+连线；对方 6 条 3 段速度条（排名 HSL 配色）；每条 4 个数值标签（白底块）；消费**勾选**的双方 |
| `DamageMatrixPanel` 伤害矩阵 | 6×6 网格：横=我方 纵=对方；单元格背景色 + 对角线 + 双向伤害标签；表头头像行/列 |
| `DuelPanel` 互相伤害 | 2×2 象限：我方勾选 ≤2 只 × 对方勾选 ≤2 只；圆角招式块（先制度/KO/伤害%）、伤害条、头像+名字 |

数据来源均为 `my_panel/opp_panel` 的 `displayed_team()`（含形态切换）与 `selected_pokemon()`（勾选子集）；伤害计算走内嵌 V8（`calc/engine`，主线程限定）。

### 1.6 右侧控制/日志区

| 功能 | 细节 |
|---|---|
| 按钮 | `开始识别/暂停识别`、`采集源`（下拉列设备：`index — WxH @fps`，后台线程探测 0~9）、`设置`（下拉菜单） |
| 设置菜单 | 刷新设备 / 区域配置… / 测试视频… / 新对局 / 清空显示 / 选择队伍… / 载入队伍快照… / 数据管理… / 重新生成 ResNet50 特征… / 分析结果… / 导出分析 JSON |
| 测试模式条 | 平时隐藏；`★ 测试模式` + 文件名 + 进度条（只显示不可拖）+ `mm:ss / mm:ss`；测试中禁用开始识别与采集源，防止切走源 |
| `KeySkillPanel` | 5 行关键技能分类（天气/场地/顺风/空间等），左右头像行 + 分隔线 |
| 战斗文本 | 白底黑字；tag 色：hdr 灰 / ab 特性琥珀 / hp 血量蓝绿 / turn 回合灰蓝 / bad 低置信红；新对局插入 `════ 新对局 HH:MM:SS ════` 分隔；上限 5000 行滚动裁剪；自动滚动可配；字号 `ui.log_font_size` 可配；每行立即落盘 txt |
| 状态区 | `● 状态` / 对局模式（双打/单打）/ 阶段（准备·头像、准备·菜单、对战）/ 回合 / 已记录 N 行 / 日志文件名 / 黄色警告行（宽度自适应折行） |

### 1.7 弹窗族

| 弹窗 | 功能要点 |
|---|---|
| **ROI 编辑器**（Notebook 3 页） | ① 识别区域标定：载入当前帧或选图片、左栏 ROI 列表（battle_start/battle_text/特性×2/头像×4/血量×4/menu_status/COMMAND）、画面拖框、`试识别`（右下列 OCR 结果）、保存即热生效；底部裁剪预览条。② 对方面板标定：拖框罩住右侧 6 槽整体面板，`config/team_layout.json`（支持 `panel_alternates` 备用坐标）。③ 卡片布局：我方卡牌 OCR 布局 ~50 个数字字段 + 试识别。OCR/试识别后台线程 + 轮询 |
| **队伍管理** | Treeview 列表 + `导入 PokePilot…`（多选 json）/ `从截图新建队伍…`（moves.png + stats.png → 后台 OCR ~6s）/ `截取当前画面…`（两页各截一次）/ 设为当前 / 编辑（双击）/ 删除；`DraftEditor` 草稿校对：滚动 6 张圆角卡 × ~30 控件（昵称/特性/道具/4招式/性格/能力值/加点）；OCR 不确定进度条 |
| **数据管理**（Notebook 3 页） | ① 精灵图鉴：虚拟化卡片网格（373 只秒开）、搜索、编辑弹窗（搜索结果+字段+预览）。② 道具：6 列表格。③ 使用率：虚拟化网格 + 日志 Text + 重建按钮（后台爬虫）。搜索防抖 200ms、精灵图自动查找防抖 260ms |
| **日志分析** | 调试工具条注入战斗文本区上方：载入快照 → 同名 txt 逐条分析、单步/连续、回写确认的特性/道具/技能到对方卡片（走 `update_slot` 增量）；结果窗口 + 导出 JSON；节流落盘（≥2s） |
| **特征重建进度** | 确认弹窗（展示将重算的口径）→ 进度条（done/total/group，150ms 轮询）→ 完成后热替换 npz + 结果弹窗 |
| **通用** | `messagebox` 提示/确认（识别区域未标定确认、视频打不开等）、`filedialog` 选文件 |

### 1.8 采集源行为（UI 相关部分）

- 启动不自动开摄像头，自动后台探测一次设备列表；
- 探测结果回来时若已在测试/已有源，只更新菜单不动状态（防止顶掉测试源）；
- 视频走 Media Foundation（`OPENCV_VIDEOIO_PRIORITY_MSMF=1`，任何 cv2 import 前设置）；
- 帧统一归一化到 `reference_size`(1920×1080) 再进 UI/ROI；
- 视频播完停最后一帧，`capture_eof` 收尾出汇总（条数/时长/跳帧/文件路径）。

---

## 2. 保持不变的层（迁移边界）

```
不改：run.py 启动参数、camera.py/capture.py、framehub.py、pipeline/、perception/、
      understanding/、team/（detector/store/watcher/snapshot/context 全部）、calc/、
      config.py、data/、resources/、imutil.py
改写：src/pkbattle/ui/  →  src/pkbattle/ui_qt/（新包，逐阶段建）
入口：run.py 增加 --ui qt（默认仍 tk），Phase 5 收口后默认 qt
```

- 识别线程只认 `emit(kind, payload) -> events.put(...)` 回调，与 UI 框架无关，**零改动**。
- `calc_engine`（V8）只在主线程用的约束在 Qt 下同样成立。

---

## 3. PySide6 架构设计

### 3.1 包结构与模块映射

```
src/pkbattle/ui_qt/
├─ __init__.py
├─ app.py            # QMainWindow 主窗口 + QTimer(33) 事件泵（对应 ui/app.py）
├─ theme.py          # 设计 token：颜色/圆角/间距/字号 常量 + QSS 组装 + 明暗主题
├─ bridge.py         # events 队列 → QTimer 轮询分发（_drain_events 的 Qt 版）
├─ video_view.py     # 视频预览 QWidget（QImage + ROI 层 + HUD 药丸）
├─ team_panel.py     # 队伍面板（TeamCard=QWidget.paintEvent ×6，两侧）
├─ speed_panel.py / damage_matrix_panel.py / duel_panel.py / key_skill_panel.py
├─ log_view.py       # 战斗文本（QPlainTextEdit + 颜色段）
├─ roi_editor.py     # 区域配置（QGraphicsView/Scene）
├─ card_layout_tab.py / team_manager.py / data_manager.py / log_analysis_panel.py
├─ feature_rebuild.py
└─ assets.py         # 精灵图/属性图标 → QPixmap 缓存（对应 team_panel 的两个共享缓存）
```

### 3.2 关键技术对应

| 现状（Tk） | Qt 方案 | 收益 |
|---|---|---|
| `root.after(33, _tick)` | `QTimer(33ms)` → `_tick()` | 节拍不变，主线程模型一致 |
| `events` 队列 + `_drain_events` | `bridge.py`：同一队列，QTimer 里 drain 后按 kind 分发信号 | 识别线程 emit 回调原样复用 |
| `ImageTk.PhotoImage` 视频帧 | `cv2.cvtColor(BGR→RGB)` → `QImage(data, w, h, 3w, Format_RGB888)` | 少一次 PIL 封装；仍保留 30fps 限流与帧号去重 |
| Canvas `create_*` + `delete("all")` 全量重绘 | `QWidget.paintEvent` + `QPainter`（`Antialiasing`） | 圆角（`QPainterPath.addRoundedRect`）、alpha 直接画，PIL 超采样/stipple 全删 |
| 字体测量 create/delete 试探 | `QFontMetrics.horizontalAdvance()` | O(1) 调用，可再按 (text,font) 记忆化 |
| `overrideredirect` + Win32 hack | `Qt.FramelessWindowHint | Window` + 自绘标题栏 | 任务栏/最小化/全屏原生，删 `_add_taskbar_entry`/`_minimize`/`_hwnd` |
| `tk.Text` 战斗文本 | `QPlainTextEdit`（`maximumBlockCount=5000` 原生滚动裁剪）+ `QTextCharFormat` 色 | 大文本性能更好 |
| `ttk.Treeview` | `QTreeView` / `QTableView` | QSS 可完全定制 |
| data_manager 手写虚拟化滚动 | `QListView` + `QAbstractItemModel` | 框架原生虚拟化，删掉整套手写代码 |
| ROI 编辑器整帧重解码拖框 | `QGraphicsScene`：帧图一个 `QGraphicsPixmapItem`，框是独立 `QGraphicsRectItem`，拖动只改 item 坐标 | 热点 #2 从根上消失 |
| `messagebox` / `filedialog` | `QMessageBox` / `QFileDialog` | — |
| 固定 85:15 / 16:68:16 比例 | `QSplitter`（可拖）或 `QBoxLayout` stretch 因子 | 建议顺手把主区:日志改为**可拖 Splitter**，初始 85:15 |

### 3.3 样式体系设计

- **token 集中**：`theme.py` 定义色板（背景 `#ffffff`/`#e9edf3`、视频黑 `#07080a`、文字 `#1c1f23`、琥珀 `#b4690e`、红 `#b23b3b`、蓝绿 `#1c6ea4`、灰蓝 `#5b7a8c`——**直接沿用现有色值**，保证观感延续）、圆角半径、间距、字号梯度。
- **QSS**：控件级样式表（按钮/滚动条/下拉/表格/输入框）统一扁平风格；Canvas 类面板（卡片/图表）不走 QSS，由 `paintEvent` + token 画。
- **明暗主题**：`app.json → ui.theme: light|dark`，默认 light（现状）；dark 仅换 token 值。
- **HUD 真半透明**：`QColor(r,g,b,~200)` 直接画在视频上，删 stipple。
- **高 DPI**：Qt6 默认按显示器缩放，无需处理。

### 3.4 线程规则（不变，但换了个说法）

- 只有主线程碰 QWidget；采集/识别/OCR/爬虫线程只投队列；
- `calc_engine`（V8）只在主线程调用（与现状约束相同）；
- `QTimer` 单线程特性与现有 `after` 等价，无需引入 QThread 重构。

---

## 4. 分阶段实施计划

> 原则：每阶段结束 Tk 版与 Qt 版**都可运行**；用 `--source video:test.mp4` 跑同一视频做双端对比验收。

### Phase 0 — 骨架与主题（0.5~1 天）

- [ ] `pip install pyside6-essentials`（~60MB，不含 WebEngine 等无关模块），更新 `requirements.txt`
- [ ] `run.py` 增加 `--ui qt|tk`；`ui_qt/` 空包 + `theme.py`（token + QSS）
- [ ] 无边框主窗口：自绘标题栏（拖动/最小化/全屏/关闭/F11），任务栏正常
- [ ] `bridge.py`：QTimer 事件泵 + `_drain_events` 等价物（先只接 `status/error` 打到状态栏）
- **验收**：`--ui qt` 出空窗，拖动/全屏/任务栏行为与 Tk 版一致。

### Phase 1 — 主窗口布局 + 视频预览 + 控制区（1~2 天）

- [ ] 布局骨架：左三栏 / 视频区（16:9 自适应）/ 右侧控制+文本+状态（比例对齐 §1.1）
- [ ] `video_view.py`：帧渲染（30fps 限流）+ ROI 叠框（实/虚线+标签）+ 场况 HUD（真半透明药丸，字号自适应）
- [ ] 采集源：设备探测下拉 + 摄像头预览 + `--source` 调试源 + 归一化 + 宽高比警告
- [ ] 按钮：开始/暂停识别、设置菜单（先挂空动作）、测试模式条
- [ ] `log_view.py`：战斗文本滚动 + 5 类颜色 tag + 新对局分隔 + 5000 行裁剪
- [ ] 状态区：状态/对局/阶段/回合/行数/文件名/警告
- **验收**：跑一段测试视频，日志条数、颜色、状态流转与 Tk 版逐项一致；HUD/ROI 叠框正常。

### Phase 2 — 队伍面板（2~3 天）

- [ ] `assets.py`：精灵图/属性图标 → QPixmap 缓存（尺寸键控，热点 #1 不复现）
- [ ] `TeamCard`（QWidget.paintEvent）：招式行/能力行/属性图标/立绘水印/色条/勾选/`⇄` 形态
- [ ] 对方面板：`?` 前缀、低置信度描边、状态行五态 + 点击重试
- [ ] `set_team` 全量 / `update_slot` 增量两条刷新路径
- [ ] 快照载入（`载入队伍快照…`）与队伍上下文联动
- **验收**：双端同队伍截图肉眼对比；形态切换、勾选联动、快照载入、重试流程可走通。

### Phase 3 — 底部三栏 + 关键技能（2 天）

- [ ] `speed_panel` / `damage_matrix_panel` / `duel_panel` / `key_skill_panel`
- [ ] 勾选联动 + 形态联动；V8 伤害计算在主线程调用（约束保持）
- **验收**：同一快照下三栏数值/配色与 Tk 版一致（伤害% 允许渲染级差异，数值必须相同）。

### Phase 4 — 弹窗族（2~3 天）

- [ ] `roi_editor`（QGraphicsView 三页：ROI 标定 / 对方面板 / 卡片布局；试识别后台线程）
- [ ] `team_manager`（列表 + 导入/截图新建/截取当前画面 + DraftEditor 草稿校对）
- [ ] `data_manager`（QListView 模型虚拟化 + 道具表 + 使用率）
- [ ] `log_analysis_panel`（调试工具条 + 回写）+ `feature_rebuild`
- **验收**：ROI 标定→保存→识别生效全流程；建队 OCR 流程；数据管理 373 只秒开。

### Phase 5 — 收口（1 天）

- [ ] 默认入口切 qt，Tk 版标记 deprecated（保留一个版本周期后删除 `ui/`）
- [ ] `tests/test_ui_smoke.py` 出 Qt 版（QTest：建窗口/我方 6 卡/session_new 自动识别）
- [ ] PyInstaller 重调：`--windowed`、排除无用 Qt 插件、验证 exe 体积与启动速度
- [ ] README 界面章节更新
- **验收**：双击 `start.bat` 走 Qt 版全流程真机一局。

### 工期汇总

| 阶段 | 工期 | 累计 |
|---|---|---|
| P0 骨架 | 0.5~1 天 | ~1 天 |
| P1 主窗+视频 | 1~2 天 | ~3 天 |
| P2 队伍面板 | 2~3 天 | ~6 天 |
| P3 三栏分析 | 2 天 | ~8 天 |
| P4 弹窗族 | 2~3 天 | ~11 天 |
| P5 收口 | 1 天 | **~12 天**（穿插做约 2~3 周） |

---

## 5. 风险与对策

| 风险 | 对策 |
|---|---|
| 打包体积 +60~80MB、PyInstaller 兼容 | 用 `pyside6-essentials`；P5 提前打一次空壳 exe 验证，不等最后 |
| 迁移期双 UI 维护成本 | 边界已切干净（§2）：改识别逻辑不涉及双份；UI 行为改动只改当时在用的版本 |
| 行为细节丢失（阶段门控、防误触等） | §1 清单即验收基线，逐项打勾；每阶段用同一测试视频双端对比 |
| Qt 学习曲线 | 架构刻意贴现状（QTimer≈after、paintEvent≈Canvas 重绘），不需要学信号槽重构也能先跑通 |
| `mini-racer` V8 与 Qt 同进程 | 无已知冲突；P1 就把伤害引擎预热接进来验证 |

---

## 6. 待确认的遗留决策（不阻塞开工）

1. 主区:日志 85:15 是否顺手改成**可拖 QSplitter**（初始 85:15）？
2. 深色主题是否本期就要（只差 token 值，默认先只做 light）？
3. Tk 版保留期：切默认后保留 1 个版本周期，还是立即删除？
4. 视频区 ROI 叠框、场况 HUD 的视觉样式是否借迁移机会重设计（现按原样复刻处理）？
