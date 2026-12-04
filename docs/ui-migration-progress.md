# UI 迁移进度记录（Tkinter → PySide6）

> 配套方案：`docs/ui-migration-pyside6-plan.md`（功能清单/架构设计/分阶段计划）
> 本文档记录实施进度。**最后更新：2026-12-04：P0~P6 完成，旧 Tk 版已删除，
> `src/pkbattle/ui_qt/` 为唯一界面；打包与真机链路仍待手动验证。**

---

## 1. 总体进度

| 阶段 | 状态 | 说明 |
|---|---|---|
| P0 骨架与主题 | ✅ 完成 | ui_qt 包、theme、无边框主窗 |
| P1 主窗+视频+控制+日志 | ✅ 完成 | 布局、视频预览、采集源、按钮/菜单、战斗文本、状态区 |
| P2 队伍面板 | ✅ 完成 | TeamCard 自绘、形态切换、勾选、状态行、快照载入 |
| P3 底部三栏+关键技能 | ✅ 完成 | 速度轴/伤害矩阵/互相伤害/关键技能 + 联动 |
| P4 弹窗族 | ✅ 完成 | ROI 编辑器 / 队伍管理 / 数据管理 / 日志分析 / 特征重建 |
| P5 收口 | ✅ 完成 | 单入口切换、README、PyInstaller 配置、旧 Tk 版删除 |
| P6 验收与回归 | 🟡 部分 | 弹窗/对齐/形态/主窗离屏测试通过；打包与真机链路待手动验证 |

## 2. 已交付内容

### 2.1 ui_qt 包（18 个模块）

| 文件 | 内容 |
|---|---|
| `theme.py` | 设计 token（色值沿用 Tk 版）+ QSS + `draw_text/draw_round_rect`（带 Tk anchor 语义） |
| `cardutil.py` | 纯数据逻辑：从 Tk 版 team_panel/speed_panel/duel_panel 原样移植，**无 UI 依赖** |
| `assets.py` | 精灵图/属性图标/性别图标 → QPixmap 缓存；`card_bg_pixmap`（立绘水印 + Mega 渐变底，按尺寸缓存） |
| `video_view.py` | 视频画布：帧渲染 + ROI 叠框 + 场况 HUD（QColor alpha 真半透明） |
| `log_view.py` | QPlainTextEdit + 5000 行原生裁剪 + 颜色 tag + `set_entries`（调试整块重建） |
| `team_panel.py` | TeamCard（paintEvent 自绘 1:1 移植）+ TeamPanel（勾选/形态/增量刷新/状态行） |
| `speed_panel.py` | 速度轴 1:1 移植（三段柱、4 数字压柱、快慢头像行、抗锯齿连线） |
| `damage_matrix_panel.py` | 6×6 双三角矩阵 1:1 移植 |
| `duel_panel.py` | 四宫格互相伤害 1:1 移植（百分比降级排版、伤害条） |
| `key_skill_panel.py` | 关键技能 5 行 1:1 移植 |
| `app.py` | 主窗口：QTimer(33ms) 事件泵、采集源/识别控制/测试模式、15 种事件、快照载入、弹窗接线 |
| `roi_editor.py` | 区域配置：三页（识别区域 / 对方面板 / 我方卡牌布局）、拖框、试识别、保存三份 JSON |
| `card_layout_tab.py` | 我方卡牌布局表单（字段/自动微调/试识别/保存） |
| `team_manager.py` | 队伍列表 + 截取技能页/状态页 + OCR 进度窗 + DraftEditor 草稿校对（同属性改判/性格箭头/告警） |
| `data_manager.py` | 签证（搜索/缺立绘/闪光 + 新增/编辑/批量/删除）、道具（多选过签/双击切换）、使用率（赛季/模式/搜索 + 爬取/重建/排名，后台线程+队列） |
| `log_analysis_panel.py` | 日志分析控制器：调试逐条（着色 + ↳ 结论）、生产静默分析、卡片回写、选人跟随、结果窗口、导出 |
| `feature_rebuild.py` | 特征重建进度窗（后台线程 + 进度轮询） |

### 2.2 其他改动

| 文件 | 改动 |
|---|---|
| `run.py` | 单一入口：直接启动 PySide6（旧 `--ui` 参数已移除） |
| `requirements.txt` | `pyside6-essentials>=6.6` |
| `build/pkbattle.spec` | 排除未使用的 PySide6 子模块（Qml/Quick/WebEngine/Pdf/Sql/Test/Multimedia） |
| `README.md` | 启动说明、界面章节与按钮入口按 Qt 单栈更新 |
| `tests/test_ui_qt_smoke.py` | 主窗冒烟（队伍卡片/三栏/关键技能） |
| `tests/test_ui_qt_video.py` | 视频链路冒烟（fixture 图片） |
| `tests/test_ui_qt_dialogs.py` | 5 个弹窗离屏冒烟（7 张截图） |
| `tests/test_ui_qt_flow.py` | 事件流 + 快照 + 日志逐条分析链路测试（**未执行**） |

### 2.3 环境

- `.venv` 已安装 **PySide6 6.12.1**（pyside6-essentials，清华镜像）。

---

## 3. 验证结果

| 检查项 | 结果 |
|---|---|
| ui_qt 全模块静态导入（含 P4 新模块） | ✅ |
| Linter | ✅ 0 错误 |
| 主窗冒烟（真实队伍 6/6 + 三栏 + 关键技能） | ✅（P0~P3 阶段已跑） |
| 视频链路（`--source image`，16:9 + 状态栏） | ✅（P0~P3 阶段已跑） |
| 5 个弹窗构建 + 截图（离屏 `QT_QPA_PLATFORM=offscreen`） | ✅ 7 张截图，0 失败（`logs/qt_dialogs/`） |
| 事件流 / 快照载入 / 日志逐条分析（`tests/test_ui_qt_flow.py`） | ⬜ **未执行**（按要求跳过，待手动验证） |
| PyInstaller 实际打包 | ⬜ **未执行**（spec 已更新，需手动 `build.bat` 验证） |
| 真机/测试视频完整对局（对方识别链路） | ⬜ 未执行 |

手动验证命令：

```bat
:: 主界面
python run.py                          :: PySide6 唯一入口
python run.py --source image:截图.png
python run.py --source video:测试.mp4

:: 不弹窗的自动检查
set QT_QPA_PLATFORM=offscreen
.venv\Scripts\python.exe tests\test_ui_qt_smoke.py
.venv\Scripts\python.exe tests\test_ui_qt_dialogs.py
.venv\Scripts\python.exe tests\test_ui_qt_flow.py

:: 打包
build.bat
```

---

## 3.1 修复记录

### 2026-12-04 启动总提示安装依赖 + pip 镜像配置

- **现象**：每次启动 `start.bat` 都进入“安装依赖”流程。
- **原因**：`requirements.txt` 改动后与 `.venv/.reqs.snapshot` 字节不一致，
  `start.bat` 的 `fc /b` 判定为需要重装；机器上也没有配置 pip 镜像，
  走官方源慢/易失败，安装不成功时快照不会更新，表现为“每次都装”。
- **处理**：
  1. 写入 `.venv/pip.ini`（清华源 + trusted-host + timeout 60）；
  2. 设置用户级 `PIP_INDEX_URL` / `PIP_TRUSTED_HOST`（对所有新终端生效）；
  3. `start.bat` 增加兜底：未设置时默认用清华镜像，可用环境变量覆盖；
  4. 用镜像执行 `pip install -r requirements.txt`（全部 already satisfied），
     并同步 `.venv/.reqs.snapshot`。
- **验证**：`deps import OK`（cv2/numpy/onnxruntime/PIL/mss/PySide6）；
  `fc /b requirements.txt .venv/.reqs.snapshot` 退出码 0 → 下次启动不再安装；
  `pip config list` 显示清华源。

### 2026-12-04 Tk 版下线（删除 + 入口/打包/文档切换）

- **删除**：
  - `src/pkbattle/ui/`（13 个文件、7527 行）；
  - `tests/_tmp_scarf.py`、`tests/_tmp_pct.py`、`tools/_tmp_cond.py`
    （引用旧 UI 的临时调试脚本）；
  - `build/_work/`、`dist/`、`tests/test.png`（生成物 / 无引用旧图）。
  - `debug.log` 因被进程占用未能删除，关闭程序后可手动删。
- **修改**：
  - `run.py`：移除 `--ui` 参数与 tkinter 分支，PySide6 为唯一入口；
  - `start.bat`：依赖检查改为 `PySide6`，去掉 `--ui` / `PKBATTLE_UI`；
  - `requirements.txt`：PySide6 去掉 `sys_platform == "win32"`，
    注明官方仅提供 64 位 wheel；
  - `pyproject.toml`：依赖补 `pyside6-essentials>=6.6`；
  - `build/pkbattle.spec`：`excludes` 增加 `tkinter` / `_tkinter`；
  - `README.md`：启动说明、界面章节、按钮入口（设置菜单）、测试视频暂停全部改 Qt；
  - `docs/`：4 份历史文档加归档/历史说明，本文档同步状态。
- **验证**：
  - `pkbattle.ui` / `tkinter` 全仓库 0 命中；
  - `run.py` 编译、`ui_qt.app` 导入通过；
  - 离屏回归 6 个测试全部 `0 failed`：主窗冒烟、数据弹窗、形态切换、
    ROI 像素对齐、主区/底部比例、标题栏。

### 2026-12-04 使用率信息改为卡片网格

- 数据管理「使用率信息」由表格改为与签证一致的卡片网格：
  `QListWidget(IconMode)` + `_UsageCardDelegate`，原生虚拟滚动、自动换列。
- 卡片 146×150、网格 154×158（8px 间距），内容三行：
  1. `#rank` + 名称（前三名琥珀色，名称超宽省略）；
  2. 立绘 72（缺失显示 `?`）；
  3. 属性图标 18 ×最多 2（居中）。
- 数据在刷新时预计算（rank / name / types / sprite_path），滚动时不重复取路径。
- **验证**（`tests/test_ui_qt_data_dialogs.py`）：215 张卡片，前 10 张立绘与属性
  齐全，网格 154×158；截图 `logs/qt_data_dialogs/usage.png`。

### 2026-12-04 双方队伍形态（Mega）切换按钮不生效

- **原因 1（点不中）**：形态按钮/勾选框的热区是在 `_draw_content()` 里记录的，
  而该函数运行在 `translate(BAR_W + 2)` 后的内容坐标系；`mousePressEvent`
  却拿控件坐标去比对 → 热区整体左偏约 6px，按钮右半部分点不中。
- **原因 2（点中也看不出变化）**：`_select_form()` 只调 `_rebuild_texts()`，
  没有重建 `_view`；而名称/属性/种族值/立绘全部从 `_view` 取，所以即使命中
  也继续显示基础形态。
- **修复**（`ui_qt/team_panel.py`）：
  1. 热区记录时统一加 `ox`（左侧色条宽度），`_form_rects` / `_check_rect`
     全部改为控件坐标；
  2. `_select_form()` 切换后 `self._view = self._make_view()` 再刷新；
  3. 鼠标悬停形态按钮也显示手型；清理重复定义的 `refresh` / `set_form`。
- **验证**（`tests/test_ui_qt_form_toggle.py`，离屏）：
  - 热区 `(98, 4.8, 113, 18.8)`，点中心与最右边缘都能切换；
  - 切到形态 1 后 `_view` 名称变「超级形态」、speed `99 → 149`，`on_change` 触发；
  - 再点回到基础形态；勾选框热区命中；主窗冒烟 6/6 卡正常。

### 2026-12-04 标题栏按钮改为无框纯图标

- **问题**：右上角窗口按钮用 `QPushButton("—/▢/✕")`，被全局 QSS 套上白底 + 描边，
  出现"背景按钮框"；`▢` 字形在不同字体下渲染发虚、大小不一。
- **改造**：新增 `TitleButton(QAbstractButton)`，`paintEvent` 矢量绘制：
  - 默认透明，悬停浅灰 `#dde4ec`，按下 `#ccd6e2`，关闭悬停微软红 `#e81123`；
  - 最小化：1.2px 细线；最大化：10×10 方形描边；还原：双层方块；
    关闭：10×10 圆头 X；
  - 全屏切换时在「最大化 ↔ 还原」图标间切换（`set_fullscreen_icon`）。
- **验证**（`tests/test_ui_qt_titlebar.py`，离屏）：
  - 三按钮 46×30，按钮角落像素 = 标题栏底色（无白色背景框）；
  - 每按钮中心区域存在图标像素；悬停色 `#dde4ec`、关闭悬停 `#e81123`；
  - 全屏/还原图标切换正确；截图 `logs/qt_titlebar.png`。

### 2026-12-04 测试视频「暂停/继续」按钮

- **需求**：测试视频播放中需要能暂停，以便照着当前帧做区域标定 / 界面调整。
- **后端**（`camera.py::FileSource`）：
  - 新增 `pause()` / `resume()` / `paused`；
  - `read()` 在暂停时阻塞等待（不读帧、不推进 `pos`），界面自然停在当前帧；
  - `release()` 会唤醒阻塞的采集线程，避免退出/停止测试时卡死；
  - `resume()` 重新锚定 `_t0`，否则实时节拍会为"追进度"一次性跳掉几十帧。
- **界面**（`ui_qt/app.py`）：
  - 测试模式条新增「暂停 / 继续」按钮（仅测试视频可用）；
  - 状态栏显示「● 测试已暂停（画面已冻结）」，停止测试时自动复位；
  - 暂停期间识别线程拿不到新帧号，自动空转，不会产生重复分析事件。
- **验证**（`tests/test_video_pause.py`，真实 MP4）：
  - 暂停期间 `read()` 阻塞、帧号不推进；恢复后立即返回并继续推进；
  - 实时节拍模式恢复后跳帧数保持 `0 -> 0`（无跳帧）；
  - 按钮点击切换暂停/继续、文案与状态栏同步。全部通过。

### 2026-12-04 区域配置框线像素对齐

- **现象**：区域配置里「战斗面板识别」与「我方队伍区域」的框线相对
  图片有偏差（并非按像素绘制）。
- **原因 1（系统性漂移）**：图像按**整数** `dw×dh` 绘制，但框线用理想浮点
  缩放 `s` 换算；非整数缩放时 `s ≠ dw/fw`（x/y 还可能不相等），坐标越大
  偏差越大。
- **原因 2（视觉发虚）**：QPainter 抗锯齿 + 浮点坐标，1px 线会跨两个像素，
  看起来"位置不对"。
- **修复**（`ui_qt/roi_editor.py`）：
  1. `_fit()` 改为按实际绘制尺寸反推 `sx = dw/fw`、`sy = dh/fh`，
     偏移取整；`_to_frame()` / 拖拽 / 叠加层全部统一用 `sx/sy`；
  2. 框线关闭抗锯齿并贴像素：1px 线走半像素对齐、2px 线整数对齐，
     拖拽橡皮筋同样处理。
- **验证**（`tests/test_ui_qt_roi_align.py`，离屏 909×511 非整数缩放画布）：
  - 已知矩形 `[100,100,200,100]` 实测四边 `(46,46,142,94)`，
    期望 `(47.3,47.3,141.9,94.6)`，误差均在 1.5px（线宽 2px）内；
  - 拖拽 `(400,300)→(600,500)` 回读 `[400,300,200,200]`，完全一致；
  - 我方队伍区域（tab3）第一张卡片框线实测 `(87,138)`，
    期望 `(88.0,138.6)`，误差 ≈1px。

### 2026-12-04 签证改卡片网格 + 草稿窗固定列宽对齐（按确认方案）

- **签证**：表格改为 `QListWidget(IconMode)` + 自定义 delegate，
  完整还原 Tk 版 `RosterTab`：
  - 卡片 146×184、网格 154×192（8px 间距）、自动换列；
  - 卡片内容：`No.xxxx` + 形态、名称、立绘 80、属性图标（最多 2）；
  - 悬停浅蓝 / 选中蓝边、双击编辑；`QListView` 原生虚拟滚动；
  - 立绘路径在刷新时预计算（paint 不做路径探测）。
- **草稿校对窗**：卡片内部改为**单一 QGridLayout 固定列宽**
  （标签 46 / 输入 100 / 招式图标 18 / 招式 80 / 能力标签 40 /
  箭头 12 / 数值 40 / EV 30 / ev 14），头部去掉「识别错误？手动选择修改：」
  长文字，改为下拉框 tooltip + `⚠`（详情入 tooltip，无告警时隐藏）；
  卡片宽 592，2×3 布局在 1240 窗口内不横向滚动。
- **验证**（`tests/test_ui_qt_data_dialogs.py`）：
  - 404 张卡片、网格 154×192；
  - 能力值两组 x 坐标 `[334,334,334] / [490,490,490]` 严格同列，
    宽度统一 40；4 个招式输入统一 80；
  - 6 张卡片正常渲染（截图 `logs/qt_data_dialogs/`）。

### 2026-12-04 数据管理立绘 / 新增按钮 / 测试识别弹窗 / 草稿窗重绘

- **立绘**：
  - 宝可梦签证表格：新增「立绘」列，56px 图标、行高 64（此前图标存在但过小、
    且挂在名称列里）；
  - 使用率信息表格：新增「立绘」列（40px），补全 slug 别名与立绘覆盖表
    （对齐 Tk 版 `_SLUG_ALIASES` / `_SPRITE_OVERRIDES`）。
- **新增按钮无效果**：`RosterDialog` 构造后没有 `exec()`（Qt 的 QDialog
  默认不显示）→ 新增/编辑改为 `exec()`；顺带修复「编辑队伍」`TeamEditor`。
- **测试识别后无弹窗**：`OcrProgress` 同样没有显示。改为 `open()`
  （模态非阻塞）+ 管理器保留引用；完成后 `QTimer.singleShot(0, ...)` 再打开
  `DraftEditor.exec()`，避免两个模态窗嵌套。
- **草稿校对窗按旧 UI 重绘**：浅灰页面底 `#f4f5f7` + 白色 12px 圆角卡片、
  卡片头（立绘 48 / 名称固定 8 汉字宽 / 形态 / 性别 / 属性图标 / 改判下拉 /
  告警），三栏布局（信息 / 招式+属性图标 / 能力值+性格箭头+EV），保存按钮
  绿色强调。
- **验证**（`tests/test_ui_qt_data_dialogs.py`，离屏）：
  签证 404 只、使用率 215 只，前 10 行立绘全部非空；新增对话框可显示、
  8 个字段齐全；草稿窗 6 张卡片正常渲染。

### 2026-12-04 底部三栏（20:40:40）不生效

- **现象**：视频下方「速度轴 / 伤害矩阵 / 互相伤害」始终三等分，
  `DEFAULT_BOTTOM_SPLITS`（或 `ui.bottom_splits`）没有效果。
- **原因**：`QSplitter.setStretchFactor()` 只在已有尺寸基础上分配空间；
  构造时三栏尺寸都是 0，且 `setSizes` 用的是当时的 0 宽度，之后
  `_splits_applied` 去重又阻止了再次重设 → 表现就是永远 1:1:1。
- **修复**：底部三栏改用 `RatioSplitter`（与主区分隔共用），权重按总和
  归一化（支持 `[20,40,40]` 或 `[0.2,0.4,0.4]`），启动 / 窗口缩放 /
  配置热加载都按比例分配；同时禁用拖动（对齐 Tk 版固定比例）。
- **验证**：实测三栏占比 `0.199 / 0.400 / 0.401`。

### 2026-12-04 主区:日志比例被撑宽

- **现象**：主区:日志 未保持 85:15；点「测试视频」后右侧日志区明显变宽。
- **原因**：Qt `QSplitter` 会按子控件 `sizeHint` 调整分配，且不会自动回到原比例。
  1. 测试模式条（文件名/时间/进度）出现后右栏最小宽度变大；
  2. 右栏三个按钮 + 4 个分析按钮的 `sizeHint` 把右栏最小宽度顶到 ~260px，
     在 1276px 宽度下 85% 被卡成 79.6%；
  3. 日志正文/状态文案（长文件名、长状态）也在参与最小宽度计算。
- **修复**：
  1. 新增 `RatioSplitter`：`resize`/显式 `apply()` 时按比例 `setSizes`，
     并禁用拖动（对齐 Tk 版固定 sash）；测试条/分析条出现/消失后立即 `apply()`；
  2. 易变长的控件改为可压缩：`QSizePolicy.Ignored`（按钮、测试文件名、
     分析摘要、状态文案、日志文件名、日志正文），并设 `minimumWidth(0)`；
  3. 新增配置项 `config/app.json → ui.main_split`（默认 0.85，范围 0.5~0.95），
     支持热加载。
- **验证**（离屏 `tests/test_ui_qt_split.py`）：初始 / 测试条出现 / 分析条出现 /
  全部隐藏 四种状态主区占比 0.845 / 0.843 / 0.843 / 0.845，全部通过（±0.02）。

### 2026-12-04 测试视频「无法解码」修复

- **现象**：`测试视频…` 选择 `C:\Users\Administrator\Documents\test.MP4`
  提示「无法解码该文件」。
- **诊断**：视频为 H.264 / 1920×1080 / 30fps / 9553 帧（318 秒，234MB）。
  - `cv2.CAP_MSMF`：`isOpened=False`（本机 Windows 缺少 Media Foundation 的
    H.264 解码器，Server / N 版常见）；
  - `cv2.CAP_FFMPEG`：可正常打开并解码；实测读一帧、跳到结尾读完、
    `release()` 均无崩溃（历史 0xc0000005 问题在 opencv 5.0 下不复现）。
- **根因 2（关键）**：`run.py` 里 `OPENCV_VIDEOIO_PRIORITY_FFMPEG=0` 会把
  FFmpeg 后端**整个禁用** —— 即使代码显式 `cv2.VideoCapture(path,
  CAP_FFMPEG)` 也打不开。只加回退逻辑仍然失败，正是这个环境变量造成的。
- **修复**：
  1. `src/pkbattle/camera.py::_open_video`：Windows 下先试 MSMF、失败再试
     FFmpeg；每个后端都**实际读一帧**校验（`isOpened=True` 但出不了帧也算
     失败）；读完 seek 回 0；两个都失败才返回默认后端；
  2. `run.py`：删除 `OPENCV_VIDEOIO_PRIORITY_FFMPEG=0`，并注明它会把
     FFmpeg 后端禁用；Qt 版错误提示补充「已尝试 MF 与 FFmpeg / 建议 H.264
     MP4」。
- **验证**（按应用启动环境：仅设 `OPENCV_VIDEOIO_PRIORITY_MSMF=1`）：
  探测 `ok=True`、`fps=30`、`frames=9553`；重开 `ok=True`、
  `size=(1920,1080)`、读帧 `(1080,1920,3)`。

## 4. 与旧 Tk 版的行为差异（历史对照，Tk 版已删除）

| 项 | Tk 版 | Qt 版 | 说明 |
|---|---|---|---|
| 主区:日志 85:15 | 固定不可拖 | **固定比例不可拖**，可按 `app.json → ui.main_split` 配置（默认 0.85，热加载生效） | 修复子控件 sizeHint 撑宽右栏的问题 |
| HUD 半透明 | stipple 网点 | QColor alpha 真半透明 | 视觉升级 |
| 连接线/圆角/伤害条 | PIL 3x 超采样 | QPainter 原生抗锯齿 | 性能热点根治 |
| 卡片立绘背景 | 每次重绘重做 LANCZOS | 按 (路径,尺寸) 缓存 | 性能热点根治 |
| 标题栏 | 18px 条 + Win32 hack | 30px 自绘标题栏，任务栏/最小化/全屏原生 | Win32 hack 全删 |
| ROI 拖框 | 每次 mousemove 重解码整帧 | 帧位图缓存 + 叠加层重绘 | 性能热点根治 |
| 数据管理卡片网格 | 手写虚拟化滚动 | QTableWidget 原生虚拟化 | 代码量下降 |
| 草稿校对卡 | 自绘圆角卡 + 圆角输入框 | 白卡 + 普通输入框 | 视觉简化，功能一致 |

## 5. 已知限制 / 待办

1. **P6 未跑完**：事件流/日志分析链路测试与打包均未执行（用户手动验证）。
2. **对方队伍自动识别**已接线但未经真机/测试视频实测；建议 `设置 → 测试视频…` 跑一局双打。
3. **ROI 编辑器**的对方面板/卡牌布局试识别依赖 OCR 模型，未在无模型环境下验证。
4. **使用率爬取**（`重新爬取数据`）依赖外网，未测试。
5. 打包体积预计 +60~80MB（pyside6-essentials）；exe 启动速度待实测。
6. 布局细节可能有像素级偏差（Qt 与 Tk 字体度量不同），待人工目检微调。
7. `messagebox`/`filedialog` 为 Qt 默认样式（未做 QSS 定制）。
8. ~~旧 Tk 版残留~~ 已删除（2026-12-04），入口/打包/README/文档均已切换为 Qt 单栈。

## 6. 下一步（收尾）

1. 手动跑 `tests/test_ui_qt_flow.py`（或直接开 Qt 版载入一份快照）验证日志分析链路。
2. `build.bat` 打包一次，确认 PySide6 收集完整、exe 可启动、
   包内不含 `_tkinter.pyd` / `tcl` 目录。
3. 测试视频跑一局完整双打，验证对方识别 → 卡片 → 三栏 → 关键技能全链路。
4. 双端数值比对（同一快照下速度轴/矩阵/互相伤害）。
5. ~~删除 Tk 版~~ 已完成（2026-12-04）。

## 7. 关键实现备忘

- **事件协议不变**：识别线程 `emit(kind, payload) -> events.put()`，`_drain_events` 在 QTimer(33ms) 里消费；15 种 kind 与 Tk 版逐一对应（`app.py::_handle_event`）。
- **线程铁律不变**：只有主线程碰 QWidget；识别/采集/OCR/爬取线程只投队列；`calc_engine`（V8）只在主线程。
- **日志分析状态**：`app._opp_view / _opp_view_slots / _opp_present` 是回写与重置的基准；`_reset_analysis_view` 用原始识别结果重建展示副本。
- **Tk anchor 语义**：`theme.draw_text(..., anchor)` 支持 w/e/nw/ne/sw/n/center，坐标含义与 Tk `create_text` 一致。
- **图片缓存键**：精灵 `(path,size)`、属性/性别 `(idx,size)`、卡片背景 `(path,w,h,has_forms)`，满 60 张清空。
- **坑**：`QShortcut` 在 Qt6 位于 `PySide6.QtGui`；类体内方法默认参数不能引用类体后定义的常量；离屏模式下中文字体显示为方块属正常（真实显示正常）。
