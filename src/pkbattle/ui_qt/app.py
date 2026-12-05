"""Qt 版主窗口（P0~P6 完成）。

线程铁律与 Tk 版一致：只有主线程碰 UI；采集线程只往 FrameHub 写帧，
识别线程只往 events 队列投事件，主线程 QTimer(33ms) 消费。
"""
import datetime
import os
import queue
import sys
import threading
import time
import traceback

import cv2
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (QAbstractButton, QApplication, QFileDialog,
                               QHBoxLayout, QLabel, QMainWindow, QMenu,
                               QMessageBox, QProgressBar, QPushButton,
                               QSizePolicy, QSplitter, QVBoxLayout, QWidget)

from ..calc import field_state as calc_field
from ..calc import engine as calc_engine
from ..config import ConfigManager, CONFIG_DIR, LOG_DIR, ROOT
from ..framehub import FrameHub
from ..camera import list_cameras, open_source
from ..pipeline.worker import AnalysisWorker
from ..team import assets as team_assets
from ..team import detector as team_detector
from ..team import feature_build as team_features
from ..team import snapshot as team_snapshot
from ..team import store as team_store
from ..team.context import TeamContext
from ..team.models import Team
from ..team.watcher import OpponentWatcher
from .damage_matrix_panel import DamageMatrixPanel
from .data_manager import DataManager
from .duel_panel import DuelPanel
from .feature_rebuild import FeatureRebuildProgress
from .key_skill_panel import KeySkillPanel
from .log_analysis_panel import LogAnalysisController
from .log_view import LogView
from .roi_editor import RoiEditor
from .speed_panel import SpeedPanel
from .team_manager import TeamManager
from .team_panel import TeamPanel
from .theme import (DRAG_BG, VIDEO_BOX_BG, apply_theme, font)
from .video_view import VideoView

TITLE = "宝可记   bilibili@_三山半落青天外_"

# ---- 布局比例（对齐 Tk 版 app.py 常量） ------------------------------------
MAIN_SPLIT = 0.85          # 主区 : 日志区
LEFT_SPLITS = (16, 68, 16)  # 我方 : 视频 : 对方
SPEED_MIN_H = 120          # 视频下方三栏的最小高度
DEFAULT_BOTTOM_SPLITS = (20, 40, 40)
KEY_BOX_H = 185            # 关键技能条高度
TITLE_BAR_H = 30           # 标题栏高度（Qt 版自绘）

def _fmt_mmss(sec):
    sec = max(0, int(sec or 0))
    return "%02d:%02d" % (sec // 60, sec % 60)


class TitleButton(QAbstractButton):
    """标题栏按钮：无边框、纯图标自绘（最小化 / 最大化 / 还原 / 关闭）。

    不走 QSS 的 QPushButton 样式，所以不会出现白色背景框；悬停只做轻底色，
    关闭按钮悬停变红（对齐 Windows 习惯）。
    """

    _TOOLTIPS = {"min": "最小化", "max": "最大化", "restore": "还原",
                 "close": "关闭"}

    def __init__(self, kind, on_click=None, parent=None):
        super().__init__(parent)
        self._kind = kind
        self.setFixedSize(46, TITLE_BAR_H)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAttribute(Qt.WA_Hover, True)
        self.setToolTip(self._TOOLTIPS.get(kind, ""))
        if on_click is not None:
            self.clicked.connect(on_click)

    def set_kind(self, kind):
        if kind != self._kind:
            self._kind = kind
            self.setToolTip(self._TOOLTIPS.get(kind, ""))
            self.update()

    # ---- 悬停/按下重绘 ----------------------------------------------------
    def enterEvent(self, event):
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = self.width(), self.height()
        hover = self.underMouse()
        down = self.isDown()

        bg = QColor(DRAG_BG)
        fg = QColor("#4a5568")
        if hover or down:
            if self._kind == "close":
                bg = QColor("#c50f1f" if down else "#e81123")
                fg = QColor("#ffffff")
            else:
                # 标题栏底色本身是 #e9edf3，悬停必须更深一档才看得出来
                bg = QColor("#ccd6e2" if down else "#dde4ec")
            p.fillRect(0, 0, w, h, bg)

        cx = w / 2.0
        cy = h / 2.0
        pen = QPen(fg, 1.2)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)

        if self._kind == "min":
            p.drawLine(QPointF(cx - 5, cy + 4), QPointF(cx + 5, cy + 4))
        elif self._kind == "close":
            p.drawLine(QPointF(cx - 4.5, cy - 4.5),
                       QPointF(cx + 4.5, cy + 4.5))
            p.drawLine(QPointF(cx + 4.5, cy - 4.5),
                       QPointF(cx - 4.5, cy + 4.5))
        elif self._kind == "restore":
            # 后层（右上）+ 前层（左下，先用底色盖住重叠处）
            p.drawRect(QRectF(cx - 2.5, cy - 6.5, 8, 8))
            p.fillRect(QRectF(cx - 5.5, cy - 4.5, 8, 8), bg)
            p.drawRect(QRectF(cx - 5.5, cy - 4.5, 8, 8))
        else:      # max：单个方形
            p.drawRect(QRectF(cx - 5, cy - 5, 10, 10))


class TitleBar(QWidget):
    """无边框窗口的标题栏：整条可拖动，右侧最小化 / 全屏 / 关闭。"""

    def __init__(self, parent, on_min, on_full, on_close):
        super().__init__(parent)
        self.setFixedHeight(TITLE_BAR_H)
        self._on_full = on_full
        self.setStyleSheet("background:%s;" % DRAG_BG)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 0, 0, 0)
        layout.setSpacing(0)
        self.lbl_title = QLabel(TITLE, self)
        self.lbl_title.setStyleSheet(
            "background:transparent; color:#3b4453; font-size:9pt;")
        layout.addWidget(self.lbl_title)
        layout.addStretch(1)

        self.btn_min = TitleButton("min", on_min, self)
        self.btn_full = TitleButton("max", on_full, self)
        self.btn_close = TitleButton("close", on_close, self)
        layout.addWidget(self.btn_min)
        layout.addWidget(self.btn_full)
        layout.addWidget(self.btn_close)

        self._drag_pos = None

    def set_fullscreen_icon(self, fullscreen):
        self.btn_full.set_kind("restore" if fullscreen else "max")

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - \
                self.window().frameGeometry().topLeft()

    def mouseMoveEvent(self, event):
        if self._drag_pos is not None and \
                event.buttons() & Qt.LeftButton:
            self.window().move(event.globalPosition().toPoint() -
                               self._drag_pos)

    def mouseReleaseEvent(self, _event):
        self._drag_pos = None

    def mouseDoubleClickEvent(self, _event):
        self._on_full()


class RatioSplitter(QSplitter):
    """按固定比例分配的 QSplitter（对齐 Tk 版的「固定 sash」行为）。

    QSplitter 在子控件 sizeHint 变大时（例如测试模式条出现）会挤宽一侧，
    而且不会自动回到原比例。这里在 resize / 显式 apply() 时重新 setSizes，
    并禁用拖动，保证主区:日志始终是配置的比例。
    """

    def __init__(self, ratios, parent=None):
        super().__init__(Qt.Horizontal, parent)
        self._ratios = [float(r) for r in ratios]
        self.setHandleWidth(4)
        self.setChildrenCollapsible(False)

    def set_ratios(self, ratios):
        ratios = [float(r) for r in ratios]
        if len(ratios) >= 2 and sum(ratios) > 0:
            self._ratios = ratios
            self.apply()

    def apply(self):
        total = self.width()
        if total < 20:
            return
        # 允许传权重（如 20/40/40）或小数（0.85/0.15）：统一按总和归一化
        weight = sum(self._ratios) or 1.0
        sizes = [int(total * r / weight) for r in self._ratios[:-1]]
        sizes.append(max(1, total - sum(sizes)))
        self.setSizes(sizes)
        # 固定比例：分隔线只作视觉分隔，不响应拖动
        for i in range(1, self.count()):
            handle = self.handle(i)
            if handle is not None:
                handle.setEnabled(False)
                handle.setCursor(Qt.ArrowCursor)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.apply()

    def showEvent(self, event):
        super().showEvent(event)
        self.apply()


class CenterColumn(QWidget):
    """中间列：上 16:9 视频区（按列宽定高）+ 下三栏（速度/矩阵/互相）。"""

    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.video_box = QWidget(self)
        self.video_box.setStyleSheet("background:%s;" % VIDEO_BOX_BG)
        self.video = VideoView(self.video_box)

        # 底部三栏用固定比例容器：QSplitter 的 stretchFactor 在初始尺寸为 0
        # 时不会按比例分配（表现就是三栏永远三等分），所以统一用 RatioSplitter。
        self.bottom = RatioSplitter(DEFAULT_BOTTOM_SPLITS, self)
        self.speed_panel = SpeedPanel()
        self.matrix_panel = DamageMatrixPanel()
        self.duel_panel = DuelPanel()
        for w in (self.speed_panel, self.matrix_panel, self.duel_panel):
            self.bottom.addWidget(w)

        self._splits_applied = None
        self.apply_bottom_splits()

    def apply_bottom_splits(self):
        raw = (self.app.cfg.app().get("ui") or {}).get("bottom_splits")
        try:
            values = [float(v) for v in raw if float(v) > 0]
        except (TypeError, ValueError):
            values = []
        if len(values) < 3:
            values = [float(v) for v in DEFAULT_BOTTOM_SPLITS]
        values = values[:3]
        if values == self._splits_applied:
            return
        self._splits_applied = values
        self.bottom.set_ratios(values)

    def resizeEvent(self, event):
        w, h = event.size().width(), event.size().height()
        if w < 2 or h < 2:
            return
        # 视频高度 = 列宽 × 9/16；至少给三栏留 SPEED_MIN_H
        vh = int(round(w * 9.0 / 16.0))
        vh = min(vh, max(60, h - SPEED_MIN_H))
        self.video_box.setGeometry(0, 0, w, vh)
        self.bottom.setGeometry(0, vh, w, max(0, h - vh))
        # 画布按视频区高度反推 16:9；max_width 只卡画布宽度
        ch = vh
        cw = int(round(vh * 16.0 / 9.0))
        cap = int((self.app.cfg.app().get("preview") or {}).get(
            "max_width", 1600) or 0)
        if cap > 0 and cw > cap:
            cw = cap
            ch = int(round(cw * 9.0 / 16.0))
        self.video.setGeometry((w - cw) // 2, (vh - ch) // 2, cw, ch)


class App(QMainWindow):
    def __init__(self, source_spec=None):
        super().__init__()
        self.cfg = ConfigManager()
        self.hub = FrameHub()
        self.events = queue.Queue()

        self.src = None
        self.worker = None
        self._capture_on = False
        self._capture_gen = 0
        self._last_frame = None
        self._raw_size = None
        self._fid = -1
        self._render_at = 0.0
        self._cfg_at = 0.0
        self._need_redraw = True
        self._aspect_checked = False
        self._count = 0

        # 测试视频模式
        self._testing = False
        self._analysis_mode = False     # 正在看日志分析（别让设备探测抢状态栏）
        self._test_path = ""
        self._test_lines = 0
        self._session_path = ""
        self._session_mode = ""
        self._snap_warned = False
        self._snap_suspended = False

        self._source_spec = source_spec
        self._field_items = []

        self._build_ui()
        self._set_state("● 未启动")

        # ---- 队伍面板 ----
        self.team_ctx = TeamContext()
        self.opp_watcher = OpponentWatcher(
            self.hub, self.cfg,
            emit=lambda kind, payload: self.events.put((kind, payload)))
        self.my_team = None
        self.opp_team = None
        self._opp_low = []
        self._opp_session_done = False
        self._load_current_team()

        if self._source_spec:
            self._apply_source(self._source_spec)
        else:
            self._set_state("● 未启动 — 请选择采集源")
            self._warn("请选择采集源：点「采集源」按钮选设备。")

        QTimer.singleShot(200, self._probe_cameras)
        self._apply_calc_config()
        # 伤害引擎（V8）冷启动约 0.2s；等窗口出来再预热（主线程限定）
        QTimer.singleShot(300, calc_engine.warmup)

        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    # ==================================================================
    # 界面
    # ==================================================================
    def _build_ui(self):
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Window)
        self.setWindowTitle(TITLE)
        screen = QApplication.primaryScreen().availableGeometry()
        w = min(1720, max(1280, screen.width() - 20))
        h = min(960, max(720, screen.height() - 60))
        self.setGeometry(max(0, (screen.width() - w) // 2),
                         max(0, (screen.height() - h) // 2), w, h)

        root = QWidget(self)
        root.setObjectName("root")
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.title_bar = TitleBar(self, self.showMinimized,
                                  self._toggle_fullscreen, self.close)
        layout.addWidget(self.title_bar)

        # ---- 主体：主区 : 日志 = 85 : 15（可在 config/app.json 的
        #      ui.main_split 覆盖；固定比例，不可拖动） ----
        ratio = self._main_split()
        self.split = RatioSplitter((ratio, 1 - ratio), root)
        layout.addWidget(self.split, 1)

        left = QWidget(self.split)
        left_layout = QHBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(4)

        # 左区三栏：我方 | 视频 | 对方（16 : 68 : 16 固定比例）
        self.my_panel = TeamPanel(side="my",
                                  on_change=self._refresh_battle_panels,
                                  on_select=self._refresh_duel_panel)
        self.center = CenterColumn(self, self)
        self.opp_panel = TeamPanel(side="opp",
                                   on_retry=self._retry_opponent,
                                   on_change=self._refresh_battle_panels,
                                   on_select=self._refresh_duel_panel)
        left_layout.addWidget(self.my_panel, stretch=LEFT_SPLITS[0])
        left_layout.addWidget(self.center, stretch=LEFT_SPLITS[1])
        left_layout.addWidget(self.opp_panel, stretch=LEFT_SPLITS[2])

        right = QWidget(self.split)
        self._build_right(right)
        QTimer.singleShot(0, self.split.apply)

        QShortcut(Qt.Key_F11, self, self._toggle_fullscreen)

    def _build_right(self, right):
        layout = QVBoxLayout(right)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)

        # ---- 控制按钮：开始识别 / 采集源 / 设置 ----
        bar = QHBoxLayout()
        bar.setSpacing(4)
        self.btn_run = QPushButton("开始识别")
        self.btn_run.clicked.connect(self._toggle_run)
        self.btn_source = QPushButton("采集源")
        self.cam_menu = QMenu(self.btn_source)
        self.cam_menu.addAction("（正在探测设备…）").setEnabled(False)
        self.btn_source.setMenu(self.cam_menu)
        self.btn_settings = QPushButton("设置")
        self.menu = QMenu(self.btn_settings)
        self._build_settings_menu()
        self.btn_settings.setMenu(self.menu)
        # 按钮允许被压缩：否则它们的 sizeHint 会把右栏最小宽度顶到
        # ~260px，85:15 比例在小窗口/大字号下会被卡成 ~80:20。
        for btn in (self.btn_run, self.btn_source, self.btn_settings):
            btn.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            btn.setMinimumWidth(0)
            bar.addWidget(btn, 1)
        layout.addLayout(bar)

        # ---- 测试模式条（平时隐藏） ----
        self.test_bar = QWidget(right)
        tb = QVBoxLayout(self.test_bar)
        tb.setContentsMargins(0, 2, 0, 2)
        tb.setSpacing(2)
        tr1 = QHBoxLayout()
        lbl_tag = QLabel("★ 测试模式", self.test_bar)
        lbl_tag.setStyleSheet("color:#b4690e; font-weight:bold; font-size:9pt;")
        tr1.addWidget(lbl_tag)
        self.lbl_test_file = QLabel("", self.test_bar)
        self.lbl_test_file.setStyleSheet("font-size:9pt;")
        # 文件名可能很长：允许被压缩，不能把右侧栏撑宽（否则 85:15 比例失真）
        self.lbl_test_file.setSizePolicy(QSizePolicy.Ignored,
                                         QSizePolicy.Preferred)
        self.lbl_test_file.setMinimumWidth(0)
        tr1.addWidget(self.lbl_test_file, 1)
        # 暂停：冻结当前帧（不推进进度），便于照着这一帧做区域标定
        self.btn_test_pause = QPushButton("暂停", self.test_bar)
        self.btn_test_pause.setFixedWidth(52)
        self.btn_test_pause.setToolTip(
            "暂停/继续测试视频（暂停后可用当前帧做区域标定）")
        self.btn_test_pause.clicked.connect(self._toggle_test_pause)
        self.btn_test_pause.setEnabled(False)
        tr1.addWidget(self.btn_test_pause)
        tb.addLayout(tr1)
        tr2 = QHBoxLayout()
        self.test_prog = QProgressBar(self.test_bar)
        self.test_prog.setRange(0, 100)
        self.test_prog.setMinimumWidth(30)
        tr2.addWidget(self.test_prog, 1)
        self.lbl_test_time = QLabel("00:00 / 00:00", self.test_bar)
        self.lbl_test_time.setStyleSheet("font-size:9pt;")
        self.lbl_test_time.setMinimumWidth(0)
        tr2.addWidget(self.lbl_test_time)
        tb.addLayout(tr2)
        self.test_bar.hide()
        layout.addWidget(self.test_bar)

        # ---- 关键技能（战斗文本上方） ----
        self.key_panel = KeySkillPanel()
        self.key_panel.setFixedHeight(KEY_BOX_H)
        layout.addWidget(self.key_panel)

        # ---- 战斗日志 ----
        hdr = QHBoxLayout()
        lbl = QLabel("战斗文本")
        lbl.setStyleSheet("font-weight:bold; font-size:11pt;")
        hdr.addWidget(lbl)
        self.lbl_analysis = QLabel("")
        self.lbl_analysis.setStyleSheet("color:#2f7d4f; font-size:8pt;")
        self.lbl_analysis.setSizePolicy(QSizePolicy.Ignored,
                                        QSizePolicy.Preferred)
        self.lbl_analysis.setMinimumWidth(0)
        hdr.addStretch(1)
        hdr.addWidget(self.lbl_analysis)
        layout.addLayout(hdr)
        # 日志分析工具条宿主（调试模式下显示「下一条/全部/重置/导出」）
        self.analysis_host = QWidget(right)
        self.analysis_layout = QVBoxLayout(self.analysis_host)
        self.analysis_layout.setContentsMargins(0, 0, 0, 0)
        self.analysis_layout.setSpacing(0)
        self.analysis_host.hide()
        layout.addWidget(self.analysis_host)
        self.txt = LogView()
        self.txt.set_font_size(self._log_font_size())
        # 日志正文宽度不参与右栏最小宽度（否则内容会撑宽日志区）
        self.txt.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self.txt.setMinimumWidth(0)
        layout.addWidget(self.txt, 1)

        # ---- 状态区（底部） ----
        stat = QWidget(right)
        sl = QVBoxLayout(stat)
        sl.setContentsMargins(0, 2, 0, 0)
        sl.setSpacing(2)
        srow1 = QHBoxLayout()
        self.lbl_state = QLabel("")
        self.lbl_state.setStyleSheet("font-size:9pt;")
        # 状态文案会随文件/分辨率变长：允许压缩，避免把右栏撑宽
        self.lbl_state.setSizePolicy(QSizePolicy.Ignored,
                                     QSizePolicy.Preferred)
        self.lbl_state.setMinimumWidth(0)
        srow1.addWidget(self.lbl_state, 1)
        self.lbl_mode = QLabel("对局: -")
        self.lbl_mode.setStyleSheet("font-size:9pt;")
        self.lbl_mode.setMinimumWidth(0)
        srow1.addWidget(self.lbl_mode)
        self.lbl_phase = QLabel("阶段: -")
        self.lbl_phase.setStyleSheet("font-size:9pt;")
        self.lbl_phase.setMinimumWidth(0)
        srow1.addWidget(self.lbl_phase)
        self.lbl_turn = QLabel("回合: -")
        self.lbl_turn.setStyleSheet("font-size:9pt;")
        self.lbl_turn.setMinimumWidth(0)
        srow1.addWidget(self.lbl_turn)
        sl.addLayout(srow1)
        srow2 = QHBoxLayout()
        self.lbl_count = QLabel("已记录 0 行")
        self.lbl_count.setStyleSheet("font-size:9pt;")
        srow2.addWidget(self.lbl_count)
        srow2.addStretch(1)
        self.lbl_file = QLabel("未开始")
        self.lbl_file.setStyleSheet("color:#7a7a7a; font-size:9pt;")
        self.lbl_file.setSizePolicy(QSizePolicy.Ignored,
                                    QSizePolicy.Preferred)
        self.lbl_file.setMinimumWidth(0)
        srow2.addWidget(self.lbl_file)
        sl.addLayout(srow2)
        self.lbl_warn = QLabel("")
        self.lbl_warn.setStyleSheet("color:#d19a1e; font-size:9pt;")
        self.lbl_warn.setWordWrap(True)
        sl.addWidget(self.lbl_warn)
        layout.addWidget(stat)

        # 日志分析控制器（复用主日志区 + 工具条宿主）
        self.log_analysis = LogAnalysisController(self, self.analysis_layout)
        self.log_analysis.bar.parentWidget().hide() if \
            self.log_analysis.bar.parentWidget() else None

    def _build_settings_menu(self):
        m = self.menu
        m.addAction("刷新设备", self._probe_cameras)
        m.addSeparator()
        m.addAction("区域配置…", self._open_roi_editor)
        self._act_test = m.addAction("测试视频…", self._start_test)
        m.addAction("日志分析…", self._open_log_analysis)
        m.addSeparator()
        m.addAction("新对局", self._manual_new_session)
        m.addAction("清空显示", self._clear_display)
        m.addSeparator()
        m.addAction("选择队伍…", self._open_team_manager)
        m.addAction("载入队伍快照…", self._load_snapshot)
        m.addAction("数据管理…", self._open_data_manager)
        self._act_rebuild = m.addAction("重新生成 ResNet50 特征…",
                                        self._rebuild_features)

    # ---- 全屏 ------------------------------------------------------------
    def _toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()
        self.title_bar.set_fullscreen_icon(self.isFullScreen())

    # ---- 配置 ------------------------------------------------------------
    def _main_split(self):
        """主区占比（config/app.json → ui.main_split，默认 0.85）。"""
        raw = (self.cfg.app().get("ui") or {}).get("main_split", MAIN_SPLIT)
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = MAIN_SPLIT
        return min(0.95, max(0.5, value))

    def _log_font_size(self):
        return int((self.cfg.app().get("ui") or {}).get("log_font_size", 11))

    def _log_dir(self):
        logcfg = self.cfg.app().get("log") or {}
        if self._testing:
            d = logcfg.get("test_dir") or os.path.join(
                logcfg.get("dir") or "logs", "test")
        else:
            d = logcfg.get("dir") or "logs"
        return d if os.path.isabs(d) else os.path.join(ROOT, d)

    def _apply_calc_config(self):
        try:
            calc_field.load_from_config(self.cfg.app())
        except Exception:
            pass

    # ==================================================================
    # 采集源
    # ==================================================================
    def _probe_cameras(self):
        if self.src is None and not self._testing and not self._analysis_mode:
            self._set_state("● 正在探测摄像头…")
        camcfg = self.cfg.app().get("camera") or {}
        rng = camcfg.get("probe_range") or [0, 9]
        try:
            lo, hi = int(rng[0]), int(rng[1])
        except Exception:
            lo, hi = 0, 9
        pw = int(camcfg.get("width", 1920))
        ph = int(camcfg.get("height", 1080))

        def work():
            try:
                cams = [c for c in list_cameras(hi, width=pw, height=ph)
                        if c["index"] >= lo]
            except Exception as exc:
                self.events.put(("error", "探测摄像头失败: %s" % exc))
                return
            self.events.put(("cameras", cams))

        threading.Thread(target=work, daemon=True).start()

    def _fill_cameras(self, cams):
        self.cam_menu.clear()
        for c in cams:
            fps = ("%g" % c["fps"]) if c.get("fps") else "?"
            self.cam_menu.addAction(
                "%d — %dx%d @%s" % (c["index"], c["width"], c["height"], fps),
                lambda i=c["index"]: self._select_camera(i))
        if not cams:
            self.cam_menu.addAction("（未探测到设备）").setEnabled(False)

        # ★ 探测是异步的：测试中/已有源/正在看日志分析时绝不抢状态栏
        if self._testing or self.src is not None or self._analysis_mode:
            return
        if not cams:
            self._set_state("● 未找到摄像头")
            self._warn("没有探测到可用摄像头。请检查 USB 摄像头 / 采集卡 / "
                       "OBS 虚拟摄像头是否已连接。")
            return
        self._set_state("● 请选择采集源")
        self._warn("检测到 %d 个采集源，点「采集源」选择（不会自动打开）。"
                   % len(cams))

    def _select_camera(self, idx):
        if self._testing:
            return
        self._apply_source("camera:%d" % idx)

    def _apply_source(self, spec, video_loop=True, start=True):
        self._stop_capture()
        self._source_spec = spec
        camcfg = dict(self.cfg.app().get("camera") or {})
        if spec.startswith("camera:"):
            camcfg["index"] = int(spec.split(":", 1)[1])
        testcfg = self.cfg.app().get("test") or {}
        try:
            self.src = open_source(
                spec, camcfg, video_loop=video_loop,
                realtime=bool(testcfg.get("realtime", True)))
        except Exception as exc:
            self._warn("打开采集源失败: %s" % exc)
            return
        if not self.src.ok:
            self._warn("采集源打开失败: %s" % spec)
            self.src = None
            return
        if start:
            self._start_capture()
        else:
            self._set_state("● 正在加载 OCR 模型…")

    def _start_capture(self):
        self._aspect_checked = False
        self._capture_on = True
        self._capture_gen += 1
        gen = self._capture_gen
        threading.Thread(target=self._capture_loop, args=(gen,),
                         daemon=True).start()
        self._set_state("● 预览中")

    def _capture_loop(self, gen):
        src = self.src
        while self._capture_on and gen == self._capture_gen and src is not None:
            try:
                frame = src.read()
            except Exception:
                break
            if frame is None:
                if getattr(src, "eof", False):
                    self.events.put(("capture_eof", {}))
                    break
                time.sleep(0.005)
                continue
            self.hub.put(self._normalize(frame))

    def _normalize(self, frame):
        """把采集帧统一到 rois.json 的 reference_size（对齐 Tk 版）。"""
        fh, fw = frame.shape[:2]
        self._raw_size = (fw, fh)
        ref = self.cfg.reference_size()
        if not ref or (fw, fh) == ref:
            return frame
        interp = cv2.INTER_AREA if ref[0] < fw else cv2.INTER_LINEAR
        return cv2.resize(frame, ref, interpolation=interp)

    def _stop_capture(self):
        self._capture_on = False
        self._capture_gen += 1
        if self.src is not None:
            try:
                self.src.release()
            except Exception:
                pass
            self.src = None

    # ==================================================================
    # 识别控制
    # ==================================================================
    def _toggle_run(self):
        if self.worker is not None and self.worker.running:
            self._stop_worker()
            return
        self._analysis_mode = False
        self._ensure_worker()

    def _ensure_worker(self, confirm=True):
        if self.src is None:
            QMessageBox.warning(self, "提示", "请先选择采集源")
            return False
        if confirm:
            missing = self.cfg.unconfigured()
            if missing:
                ret = QMessageBox.question(
                    self, "识别区域未标定",
                    "以下区域尚未标定:\n  %s\n\n现在开始识别它们不会生效。\n"
                    "仍要继续吗?" % "\n  ".join(missing),
                    QMessageBox.Yes | QMessageBox.No)
                if ret != QMessageBox.Yes:
                    return False

        self.worker = AnalysisWorker(
            self.hub, self.cfg,
            emit=lambda kind, payload: self.events.put((kind, payload)),
            log_dir=self._log_dir(),
            team_ctx=self.team_ctx,
        )
        self.worker.start()
        self._set_run_item(label="暂停识别")
        self._set_state("● 识别中")
        return True

    def _set_run_item(self, label=None, state=None):
        if label is not None:
            self.btn_run.setText(label)
        if state is not None:
            self.btn_run.setEnabled(state == "normal")

    # ==================================================================
    # 测试视频
    # ==================================================================
    def _start_test(self):
        if self._testing:
            self._stop_test()
            return
        testcfg = self.cfg.app().get("test") or {}
        exts = testcfg.get("video_exts") or [
            "mp4", "mkv", "avi", "mov", "flv", "ts", "wmv", "m4v", "webm"]
        path, _ = QFileDialog.getOpenFileName(
            self, "选择要测试的视频", "",
            "视频文件 (%s);;所有文件 (*.*)" %
            " ".join("*." + e for e in exts))
        if not path:
            return

        try:
            probe = open_source("video:" + path, {}, video_loop=False,
                                realtime=False)
            ok = probe.ok
            probe.release()
        except Exception as exc:
            QMessageBox.critical(self, "打不开视频", "%s\n\n%s" % (path, exc))
            return
        if not ok:
            QMessageBox.critical(
                self, "打不开视频",
                "无法解码该文件：\n%s\n\n"
                "已依次尝试 Media Foundation 与 FFmpeg 两个解码后端。\n"
                "常见原因：H.265/HEVC、AV1 等当前 OpenCV 不支持的编码，\n"
                "或文件损坏。建议转成 H.264 编码的 MP4 再试。" % path)
            return

        self._stop_worker()
        self._stop_capture()

        self._testing = True
        self._analysis_mode = False
        self._test_path = path
        self._test_lines = 0
        self._session_path = ""
        self._set_run_item(state="disabled")
        self._act_test.setText("结束测试")
        self.lbl_test_file.setText(os.path.basename(path))
        self.test_prog.setValue(0)
        self.lbl_test_time.setText("00:00 / 00:00")
        self.btn_test_pause.setText("暂停")
        self.btn_test_pause.setEnabled(True)
        self.test_bar.show()
        # 测试条出现会改变右栏 sizeHint：立刻把 85:15 比例拉回来
        QTimer.singleShot(0, self.split.apply)
        self._clear_display()

        self._apply_source("video:" + path, video_loop=False, start=False)
        if self.src is None:
            self._stop_test()
            return
        if not self._ensure_worker():
            self._stop_test()

    def _toggle_test_pause(self):
        src = self.src
        if src is None or not getattr(src, "is_video", False):
            return
        if getattr(src, "paused", False):
            src.resume()
            self.btn_test_pause.setText("暂停")
            self._set_state("● 测试中")
        else:
            src.pause()
            self.btn_test_pause.setText("继续")
            self._set_state("● 测试已暂停（画面已冻结）")

    def _stop_test(self):
        was_testing = self._testing
        self._testing = False
        self._stop_worker()
        self._stop_capture()
        self._act_test.setText("测试视频…")
        self._set_run_item(state="normal")
        self.btn_test_pause.setText("暂停")
        self.btn_test_pause.setEnabled(False)
        self.test_bar.hide()
        QTimer.singleShot(0, self.split.apply)
        if was_testing:
            self._set_state("● 已停止测试")

    def _test_finished(self):
        dropped = getattr(self.src, "dropped", 0) if self.src else 0
        total_s = getattr(self.src, "duration_s", 0.0) if self.src else 0.0
        n_lines = self._test_lines
        self._stop_test()
        lines = ["测试完成 · 共 %d 条 · 视频 %.0f 秒" % (n_lines, total_s)]
        if dropped:
            lines.append("跳帧 %d 帧(机器跟不上, 可能影响结果)" % dropped)
        if self._session_path:
            lines.append(self._session_path)
        self._set_state("● 测试完成，共 %d 条" % n_lines)
        self._warn(" · ".join(lines))

    def _stop_worker(self):
        watcher = getattr(self, "opp_watcher", None)
        if watcher is not None:
            try:
                watcher.stop()
            except Exception:
                pass
        if self.worker is not None:
            self.worker.stop()
            self.worker.join(timeout=3.0)
            self.worker = None
        self._set_run_item(label="开始识别", state="normal")
        self._set_state("● 已暂停")

    def _manual_new_session(self):
        if self.worker is None or not self.worker.running:
            QMessageBox.information(self, "提示", "请先按『开始识别』")
            return
        self.worker.new_session("unknown")

    # ==================================================================
    # 弹窗族（P4）
    # ==================================================================
    def _open_roi_editor(self):
        frame = self._last_frame
        if frame is None:
            frame, _ = self.hub.get()
        RoiEditor(self, frame, os.path.join(CONFIG_DIR, "rois.json"),
                  on_saved=self._on_regions_saved,
                  procs=self.cfg.processes(), cfg=self.cfg).exec()
        self._need_redraw = True

    def _on_regions_saved(self):
        self.cfg.reload(force=True)
        self._need_redraw = True
        self._set_state("● 识别区域已保存")
        self._warn("")
        self.opp_panel.set_status("对方区域已更新，可点这里重新识别", "warn")

    def _on_data_changed(self, message=""):
        self._set_state("● %s" % (message or "数据已更新"))

    def _open_data_manager(self):
        DataManager(self, on_changed=self._on_data_changed).exec()

    def _frame_for_dialog(self):
        frame = self._last_frame
        if frame is None:
            frame, _ = self.hub.get()
        return frame

    def _open_team_manager(self):
        TeamManager(self, self.cfg, on_changed=self._apply_my_team,
                    frame_provider=self._frame_for_dialog).exec()

    # ---- 重新生成 ResNet50 特征 ------------------------------------------
    def _rebuild_features(self):
        model_path = team_assets.resource_path(team_assets.MODEL_FILE)
        if not os.path.exists(model_path):
            QMessageBox.critical(
                self, "缺少 ONNX 模型",
                "找不到特征模型：\n%s\n\n"
                "模型需要 torch 才能导出，请先在命令行重建资源：\n"
                "  python tools\\build_team_assets.py --skip-copy" % model_path)
            return
        try:
            entries = team_features.collect_entries()
        except Exception as exc:
            QMessageBox.critical(self, "读取名单失败", str(exc))
            return
        if not entries:
            QMessageBox.critical(
                self, "没有参考精灵",
                "resources\\team 下没有可用的参考精灵图，\n"
                "请先运行 tools\\build_team_assets.py 复制资源。")
            return
        ret = QMessageBox.question(
            self, "重新生成 ResNet50 特征",
            "将对 %d 只参考精灵重算白底口径特征（普通 + 闪光）：\n"
            "  · 参考图 PNG → 合白底 → resize 96 → ResNet2048\n\n"
            "预计 1~2 分钟（CPU）；不影响正在进行的识别。\n"
            "完成后自动替换 champions_features.npz 并立即生效。\n\n"
            "开始重建吗？" % len(entries))
        if ret != QMessageBox.Yes:
            return

        self._set_rebuild_item(False)
        self._set_state("● 正在重建 ResNet50 特征…")
        FeatureRebuildProgress(
            self, on_done=self._after_rebuild,
            on_finish=lambda: self._set_rebuild_item(True)).exec()

    def _after_rebuild(self, result):
        team_detector.reset_detector()
        n = int(result.get("count", 0))
        sec = float(result.get("elapsed", 0.0))
        self._set_state("● 特征已重建（%d 只）" % n)
        QMessageBox.information(
            self, "重建完成",
            "参考特征已重建：%d 只（白底口径），耗时 %.1f 秒。\n\n%s%s\n\n"
            "新特征已生效（无需重启）。"
            % (n, sec, result.get("path", ""),
               "\n已同步 manifest.json" if result.get("manifest") else ""))

    def _set_rebuild_item(self, enabled):
        try:
            self._act_rebuild.setEnabled(bool(enabled))
        except Exception:
            pass

    # ==================================================================
    # 队伍面板
    # ==================================================================
    def _source_label(self):
        if self._testing and self._test_path:
            return "video:%s" % os.path.basename(self._test_path)
        spec = self._source_spec or ""
        kind = spec.split(":", 1)[0]
        if kind in ("video", "image") and ":" in spec:
            return "%s:%s" % (kind, os.path.basename(spec.split(":", 1)[1]))
        return spec

    def _write_team_snapshot(self, opp_team=None, opponent=None):
        if not self._session_path or self._snap_suspended:
            return None
        try:
            return team_snapshot.save(
                self._session_path,
                my_team=getattr(self, "my_team", None),
                opp_team=opp_team,
                mode=self._session_mode,
                source=self._source_label(),
                opponent=opponent,
            )
        except Exception as exc:
            if not self._snap_warned:
                self._snap_warned = True
                self._warn("队伍快照写入失败: %s" % exc)
            return None

    def _apply_snapshot_teams(self, snap):
        """把快照里的双方队伍铺到界面（不写回快照文件）。→ 对方识别到几只。

        日志分析 / 载入队伍快照共用：左右卡片、速度轴、伤害矩阵、对决面板都跟着换。
        """
        if not snap or (snap.get("my_team") is None
                        and snap.get("opp_team") is None):
            return 0
        self.opp_watcher.stop()
        self._snap_suspended = True      # 防止回写覆盖历史 sidecar
        try:
            if snap.get("my_team") is not None:
                self._apply_my_team(snap["my_team"])
            return self._apply_snapshot_opponent(snap)
        finally:
            self._snap_suspended = False

    def _load_snapshot(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "载入队伍快照", self._log_dir(),
            "队伍快照 / 战斗日志 (*.json *.txt);;所有文件 (*.*)")
        if not path:
            return
        try:
            snap = team_snapshot.load(path)
        except Exception as exc:
            QMessageBox.critical(self, "载入失败", str(exc))
            return
        if not snap or (snap.get("my_team") is None
                        and snap.get("opp_team") is None):
            QMessageBox.warning(
                self, "没有队伍数据",
                "这个文件里没有可用的队伍快照:\n%s" % path)
            return

        n = self._apply_snapshot_teams(snap)

        self._set_state("● 已载入队伍快照")
        self._warn("已载入 %s\n%s · 对方 %d/6"
                   % (os.path.basename(path), snap.get("source") or "-", n))
        # 同名 .txt 一起铺到日志区，进入逐条分析（没有日志就静默跳过）
        self.log_analysis.load_snapshot(path, snap)

    def _open_log_analysis(self):
        """选择一份战斗日志整体分析（测试 / 验证用）。

        选 .txt：同名的 .json 队伍快照若存在会一起载入（纠错词表、模式）；
        选 .json：自动找同名 .txt。载入后直接跑完整份，逐条调试可点工具条「重置」。
        """
        path, _ = QFileDialog.getOpenFileName(
            self, "选择战斗日志", self._log_dir(),
            "战斗日志 (*.txt);;队伍快照 (*.json);;所有文件 (*.*)")
        if not path:
            return
        snap = None
        if path.lower().endswith(".json"):
            try:
                snap = team_snapshot.load(path)
            except Exception as exc:
                self._warn("读取队伍快照失败: %s" % exc)
                return
            name = (snap or {}).get("log") or ""
            txt = os.path.join(os.path.dirname(path), name) if name else ""
            if not txt or not os.path.exists(txt):
                txt = os.path.splitext(path)[0] + ".txt"
        else:
            txt = path
            sidecar = os.path.splitext(path)[0] + ".json"
            if os.path.exists(sidecar):
                try:
                    snap = team_snapshot.load(sidecar)
                except Exception:
                    snap = None
        has_teams = bool(snap and (snap.get("my_team") is not None
                                   or snap.get("opp_team") is not None))
        n = self._apply_snapshot_teams(snap)      # 先铺双方队伍，再铺日志
        if not self.log_analysis.load_snapshot(txt, snap):
            self._warn("没有可分析的战斗日志：\n%s" % txt)
            return
        # 载入后停在第 0 条：由「下一条」逐行推进（不自动跑完）
        self._analysis_mode = True
        name = os.path.basename(txt)
        if has_teams:
            my_n = len(getattr(getattr(self, "my_team", None), "roster", []) or [])
            self._set_state("● 日志分析：%s（%d 行）· 我方 %d / 对方 %d"
                            % (name, len(self.log_analysis.lines), my_n, n))
            self._warn("已载入双方队伍；点「下一条」逐行分析，「全部」跑完整份")
        else:
            self._set_state("● 日志分析：%s（%d 行）· 仅日志"
                            % (name, len(self.log_analysis.lines)))
            self._warn("未找到同名队伍快照，仅分析日志；点「下一条」逐行分析")

    def _apply_snapshot_opponent(self, snap):
        team = snap.get("opp_team")
        slots = team_snapshot.slots_of(snap)
        flags = list((snap.get("opponent") or {}).get("low_confidence") or [])
        flags = (flags + [False] * 6)[:6]
        view = Team.from_dict(team.to_dict()) if team is not None else None
        if view is not None:
            view.roster = [p for p in slots if p is not None]
        self.opp_team = team
        self._opp_view = view
        self._opp_view_slots = slots
        self._opp_present = [p is not None for p in slots]
        self._opp_session_done = True
        n = self.opp_panel.set_team(view, flags, empty_hint="未识别",
                                    slots=slots)
        try:
            self.team_ctx.set_opp_team(team)
        except Exception:
            pass
        self._refresh_battle_panels()
        self.opp_panel.set_status("已载入快照 · %d/6" % n, "ok")
        return n

    def _reset_analysis_view(self):
        """清掉日志分析写回的内容，用原始识别队伍重建展示副本。"""
        if getattr(self, "opp_team", None) is None:
            return
        view = Team.from_dict(self.opp_team.to_dict())
        present = list(getattr(self, "_opp_present", []) or [])
        iterator = iter(view.roster)
        slots = []
        for i in range(6):
            keep = present[i] if i < len(present) else False
            slots.append(next(iterator, None) if keep else None)
        self._opp_view = view
        self._opp_view_slots = slots
        self.opp_panel.set_team(view, getattr(self, "_opp_low", []),
                                empty_hint="未识别", slots=slots)
        self._refresh_battle_panels()

    def _load_current_team(self):
        try:
            self._apply_my_team(team_store.current_team(self.cfg))
        except Exception as exc:
            self.my_panel.set_status("读取队伍失败: %s" % exc, "fail")

    def _apply_my_team(self, team):
        self.my_team = team
        n = self.my_panel.set_team(team)
        try:
            self.team_ctx.set_my_team(team)
        except Exception:
            pass
        if team is None or n == 0:
            self.my_panel.set_status("未选择队伍", "idle")
        else:
            self.my_panel.set_status("", "idle")
        self._refresh_battle_panels()
        if getattr(self, "log_analysis", None) is not None:
            self.log_analysis.bind_teams()     # 我方闭集跟着换
        self._write_team_snapshot(opp_team=getattr(self, "opp_team", None))

    def _refresh_battle_panels(self):
        my_team = self.my_panel.displayed_team()
        opp_team = self.opp_panel.displayed_team()
        for panel in (self.center.speed_panel, self.center.matrix_panel,
                      self.key_panel):
            panel.set_teams(my_team[:6], opp_team[:6])
        self._refresh_duel_panel()

    def _refresh_duel_panel(self):
        self.center.duel_panel.set_teams(self.my_panel.selected_pokemon(),
                                         self.opp_panel.selected_pokemon())

    def _reset_opponent(self):
        self.opp_watcher.stop()
        self.opp_team = None
        self._opp_view = None
        self._opp_view_slots = []
        self._opp_present = [False] * 6
        self._opp_low = []
        self._opp_session_done = False
        self.opp_panel.set_team(None)
        self.opp_panel.set_status("", "idle")
        try:
            self.team_ctx.clear_opp()
        except Exception:
            pass
        self._refresh_battle_panels()

    def _start_opponent_watch(self):
        cfg = (self.cfg.teams() or {}).get("opponent") or {}
        if not cfg.get("auto", True):
            return
        if self._opp_session_done:
            return
        self.opp_panel.set_team(None)
        self.opp_panel.set_status("自动识别中 · 等待选人画面出现…", "busy")
        self.opp_watcher.arm()

    def _retry_opponent(self):
        frame = self._last_frame
        if frame is None:
            frame, _ = self.hub.get()
        if frame is None:
            self.opp_panel.set_status("当前没有画面可识别", "fail")
            return
        self.opp_panel.set_status("重新识别中…", "busy")
        self.opp_watcher.retry(frame)

    def _apply_opp_team(self, payload):
        team = payload.get("team")
        flags = payload.get("low_confidence") or []
        cards = payload.get("cards") or []
        self.opp_team = team
        self._opp_low = flags
        self._opp_session_done = True
        view = Team.from_dict(team.to_dict()) if team is not None else None
        slots = []
        it = iter(view.roster if view is not None else [])
        for i in range(6):
            card = cards[i] if i < len(cards) else None
            slots.append(next(it, None) if card else None)
        self._opp_view = view
        self._opp_view_slots = slots
        self._opp_present = [p is not None for p in slots]
        n = self.opp_panel.set_team(view, flags, empty_hint="未识别",
                                    slots=slots)
        try:
            self.team_ctx.set_opp_team(team)
        except Exception:
            pass
        self._refresh_battle_panels()
        if getattr(self, "log_analysis", None) is not None:
            self.log_analysis.bind_teams()
        low = sum(1 for f in flags if f)
        missing = sum(1 for c in cards if not c) if cards else max(0, 6 - n)
        elapsed = payload.get("elapsed_ms")
        cost = (" · %.0f ms" % elapsed) if elapsed else ""
        if missing:
            bits = ["%d 槽未识别" % missing]
            if low:
                bits.append("%d 项低置信度" % low)
            self.opp_panel.set_status(
                "部分识别 %d/6 · %s（点此重试）%s"
                % (n, "、".join(bits), cost), "warn")
        elif low:
            self.opp_panel.set_status(
                "识别完成 %d/6 · %d 项低置信度（点此重试）%s" % (n, low, cost),
                "warn")
        else:
            self.opp_panel.set_status("已自动识别 %d/6%s" % (n, cost), "ok")

        self._write_team_snapshot(opp_team=team, opponent={
            "slots": [p.to_dict() if p is not None else None for p in slots],
            "present": payload.get("present"),
            "scores": payload.get("scores"),
            "low_confidence": flags,
            "group": payload.get("group"),
            "valid": payload.get("valid"),
            "elapsed_ms": payload.get("elapsed_ms"),
        })

    # ==================================================================
    # 场况 HUD（数据清洗对齐 Tk 版 set_field_effects）
    # ==================================================================
    def set_field_effects(self, items):
        clean = []
        for item in (items or []):
            if not isinstance(item, dict):
                continue
            label = str(item.get("label") or "").strip()
            if not label:
                continue
            kind = str(item.get("kind") or "shared")
            if kind not in ("shared", "my", "opp"):
                kind = "shared"
            try:
                turns = int(item.get("turns") or 0)
            except (TypeError, ValueError):
                turns = 0
            try:
                remaining = int(item.get("remaining", turns) or 0)
            except (TypeError, ValueError):
                remaining = turns
            clean.append({"kind": kind, "label": label,
                          "turns": max(0, turns),
                          "remaining": max(0, remaining)})
        if clean == self._field_items:
            return
        self._field_items = clean
        self.center.video.set_field_effects(clean)

    # ==================================================================
    # 主循环
    # ==================================================================
    def _tick(self):
        try:
            self._tick_inner()
        except Exception:
            self._log_crash()

    def _tick_inner(self):
        now = time.time()

        if now - self._cfg_at > 0.5:
            self._cfg_at = now
            try:
                if self.cfg.reload():
                    self._need_redraw = True
                    self.center.apply_bottom_splits()
                    ratio = self._main_split()
                    self.split.set_ratios((ratio, 1 - ratio))
                    self._apply_calc_config()
                    if self.cfg.last_error:
                        self._warn(self.cfg.last_error)
            except Exception as exc:
                self._warn("配置热加载失败: %s" % exc)

        frame, fid = self.hub.get()
        if frame is not None:
            if not self._aspect_checked:
                self._aspect_checked = True
                rw, rh = self._raw_size or (frame.shape[1], frame.shape[0])
                warn = self.cfg.ratio_warning(rw, rh)
                self._warn(warn if warn else "")
                if self.worker is None:
                    self._set_state("● 预览中  %dx%d" % (rw, rh))

            preview = self.cfg.app().get("preview") or {}
            fps_limit = max(1, int(preview.get("max_fps", 30)))
            if fid != self._fid:
                self._fid = fid
                self._last_frame = frame
                if now - self._render_at >= 1.0 / fps_limit:
                    self._render_at = now
                    self.center.video.update_frame(frame, self.cfg)
                    self._need_redraw = False
            elif self._need_redraw:
                self.center.video.update_frame(frame, self.cfg)
                self._need_redraw = False

        self._drain_events()

        if self._testing and self.src is not None:
            self._update_test_progress()

    def _update_test_progress(self):
        try:
            prog = float(getattr(self.src, "progress", 0.0) or 0.0)
            el = float(getattr(self.src, "elapsed_s", 0.0) or 0.0)
            du = float(getattr(self.src, "duration_s", 0.0) or 0.0)
        except Exception:
            return
        self.test_prog.setValue(int(prog * 100.0))
        if du > 0:
            self.lbl_test_time.setText("%s / %s" % (_fmt_mmss(el),
                                                    _fmt_mmss(du)))
        else:
            self.lbl_test_time.setText("%s / --:--" % _fmt_mmss(el))

    def _drain_events(self):
        while True:
            try:
                kind, payload = self.events.get_nowait()
            except queue.Empty:
                return
            try:
                self._handle_event(kind, payload)
            except Exception as exc:
                self._warn("事件处理异常(%s): %s" % (kind, exc))

    def _handle_event(self, kind, payload):
        if kind == "cameras":
            self._fill_cameras(payload)
        elif kind == "status":
            self._set_state("● %s" % payload)
            # 测试模式：OCR 模型就绪后才开始播视频
            if self._testing and not self._capture_on and \
                    "就绪" in str(payload):
                self._start_capture()
                self._set_state("● 测试中")
        elif kind == "probe":
            self._set_state("● %s" % payload)
        elif kind == "error":
            self._warn(str(payload))
            self._set_state("● 出错")
        elif kind == "battle_start":
            mode_cn = {"double": "双打对战", "single": "单打对战"}.get(
                payload.get("mode"), "未知模式")
            self.lbl_mode.setText("对局: %s" % mode_cn)
        elif kind == "session_new":
            self._on_session_new(payload)
        elif kind in ("text", "ability", "hp", "turn"):
            tag = {"text": None, "ability": "ab", "hp": "hp",
                   "turn": "turn"}[kind]
            self._append(payload.get("text", ""), tag)
            self._count = int(payload.get("count", self._count + 1))
            self.lbl_count.setText("已记录 %d 行" % self._count)
            if self._testing:
                self._test_lines += 1
            # 推断出来的归零行只显示/落盘，不进分析（对齐 Tk 版）
            if not (kind == "hp" and payload.get("inferred")):
                self.log_analysis.feed(kind, payload)
            if kind == "turn":
                self.lbl_turn.setText("回合: %d" % int(payload.get("turn", 0)))
        elif kind == "phase":
            ph = payload.get("phase")
            reason = payload.get("reason")
            if ph == "BATTLE":
                label = "对战"
            elif reason == "command":
                label = "准备·菜单"
            else:
                label = "准备·头像"
            self.lbl_phase.setText("阶段: %s" % label)
        elif kind == "reset":
            self.lbl_mode.setText("对局: -")
            self.lbl_phase.setText("阶段: -")
            self.lbl_turn.setText("回合: -")
            self._count = 0
            self.lbl_count.setText("已记录 0 行")
            self.log_analysis.stop_live(finish=True)
            self._reset_opponent()
        elif kind == "opponent_team":
            self._apply_opp_team(payload)
        elif kind == "opponent_status":
            state = payload.get("state")
            if state == "watching":
                present = payload.get("present")
                total = payload.get("total") or 6
                if present is not None:
                    self.opp_panel.set_status(
                        "自动识别中 · %d/%d 槽已出现" % (present, total),
                        "busy")
                else:
                    self.opp_panel.set_status(
                        "自动识别中 · 等待选人画面…", "busy")
            elif state == "recognizing":
                self.opp_panel.set_status("识别中…（约 1~2 秒）", "busy")
            elif state == "failed":
                self.opp_panel.set_status("识别失败，点此重试", "fail")
            elif state == "error":
                self.opp_panel.set_status(
                    "识别出错: %s" % payload.get("error"), "fail")
        elif kind == "capture_eof":
            self.log_analysis.stop_live(finish=True)
            if self._testing:
                self._test_finished()

    def _on_session_new(self, payload):
        path = payload.get("path", "")
        self._session_path = path
        self._session_mode = payload.get("mode") or ""
        name = os.path.basename(path) if path else "-"
        self.lbl_file.setText(name)
        self.txt.clear_log()
        self.txt.append_line("══════ 新对局 %s ══════"
                             % datetime.datetime.now().strftime("%H:%M:%S"),
                             "hdr")
        self._count = 0
        self.lbl_count.setText("已记录 0 行")
        self.lbl_turn.setText("回合: 0")
        self._set_state("● 识别中  文件: %s" % name)
        self._reset_opponent()
        self._snap_warned = False
        self._write_team_snapshot()
        self.log_analysis.start_live(path, payload.get("mode") or "")
        if payload.get("mode") == "double":
            self._start_opponent_watch()

    def _append(self, text, tag=None):
        if not text:
            return
        ui = self.cfg.app().get("ui") or {}
        # QPlainTextEdit maximumBlockCount=5000 原生裁剪头部
        self.txt.append_line(text, tag)
        if ui.get("log_auto_scroll", True):
            sb = self.txt.verticalScrollBar()
            sb.setValue(sb.maximum())

    def _clear_display(self):
        self.log_analysis.stop_debug()
        self.set_field_effects([])
        self.txt.clear_log()
        self._count = 0
        self.lbl_count.setText("已记录 0 行")

    def _set_state(self, text):
        self.lbl_state.setText(text)

    def _warn(self, text):
        self.lbl_warn.setText(text or "")

    def _log_crash(self):
        try:
            with open(os.path.join(LOG_DIR, "crash.log"), "a",
                      encoding="utf-8") as fh:
                fh.write("\n===== %s =====\n" % datetime.datetime.now())
                fh.write(traceback.format_exc())
        except Exception:
            pass

    # ==================================================================
    def closeEvent(self, event):
        for closer in (lambda: self.opp_watcher.stop(),
                       lambda: self.log_analysis.stop_live(finish=True),
                       self._stop_worker,
                       self._stop_capture):
            try:
                closer()
            except Exception:
                pass
        event.accept()


def main(source_spec=None):
    app = QApplication(sys.argv)
    apply_theme(app)
    win = App(source_spec=source_spec)
    win.show()
    return app.exec()
