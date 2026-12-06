"""识别区域配置窗口（Qt 版）：战斗面板 + 对方队伍 + 我方卡牌布局。

对 Tk 版 ui/roi_editor.py 的功能 1:1 移植：
- 画面来源：实时画面 / 手选图片；统一缩放到 rois.json 的 reference_size；
- tab1 逐区域拖框 + 试识别（OCR / 模板匹配相似度）；
- tab2 对方面板拖框 + 行数/行距/底色 + 槽内比例 + 试识别 + 截取预览条；
- tab3 我方卡牌布局（CardLayoutTab）；
- 保存写回 rois.json / team_layout.json / card_layout.json。
"""
import json
import math
import os
import queue
import threading
import time

import cv2
from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QCheckBox, QDialog, QFileDialog, QGridLayout,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QMessageBox, QPushButton, QScrollArea,
                               QTabWidget, QTextEdit, QVBoxLayout, QWidget)

from ..config import CONFIG_DIR
from ..imutil import imread_unicode
from ..perception.ocr import OnnxRec
from ..perception.reader import read_roi_text
from ..pipeline.detectors import CommandDetector, TurnDetector
from ..team import layout as layout_mod
from .card_layout_tab import CardLayoutTab

IMG_FILTER = "图片文件 (*.png *.jpg *.jpeg *.bmp *.webp);;所有文件 (*.*)"
ASPECT_TOL = 0.02
REGION_KEYS = ("sprite", "type1", "type2", "sex")
REGION_LABELS = {"sprite": "精灵", "type1": "属性1", "type2": "属性2",
                 "sex": "性别"}
REGION_COLORS = {"sprite": "#7CFC9A", "type1": "#ffd166", "type2": "#ff9f43",
                 "sex": "#9be15d"}
GENDER_MARKS = {"male": "♂", "female": "♀"}


def _fmt(v):
    return ("%.4f" % float(v)).rstrip("0").rstrip(".") or "0"


class _Stage(QWidget):
    """画布容器：保持 16:9 的 canvas 居中（对齐 Tk 版 stage 行为）。"""

    def __init__(self, editor, parent=None):
        super().__init__(parent)
        self.editor = editor
        self.canvas = _Canvas(editor, self)
        self.setMinimumSize(320, 180)
        self.setStyleSheet("background:#0a0c0e;")

    def resizeEvent(self, event):
        w, h = event.size().width(), event.size().height()
        if w < 2 or h < 2:
            return
        if w / float(h) > 16.0 / 9.0:
            ch = h
            cw = int(round(h * 16.0 / 9.0))
        else:
            cw = w
            ch = int(round(w * 9.0 / 16.0))
        self.canvas.setGeometry((w - cw) // 2, (h - ch) // 2, cw, ch)


class _Canvas(QWidget):
    def __init__(self, editor, parent=None):
        super().__init__(parent)
        self.editor = editor
        self.setMouseTracking(True)
        self.setStyleSheet("background:#101215;")

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        self.editor._paint_canvas(p, self.width(), self.height())

    def mousePressEvent(self, event):
        self.editor._on_press(event.position().x(), event.position().y())

    def mouseMoveEvent(self, event):
        self.editor._on_motion(event.position().x(), event.position().y())

    def mouseReleaseEvent(self, event):
        self.editor._on_release(event.position().x(), event.position().y())


class RoiEditor(QDialog):
    READ_KEYS = ("battle_start", "battle_text", "ability_left",
                 "ability_right",
                 "menu_command", "menu_command_2", "menu_command_3",
                 "menu_status",
                 "foe_1", "foe_2", "self_1", "self_2",
                 "hp_foe_1", "hp_foe_2", "hp_self_1", "hp_self_2")

    def __init__(self, parent, frame, rois_path, on_saved=None, procs=None,
                 cfg=None, team_path=None):
        super().__init__(parent)
        self.setWindowTitle("识别区域配置")
        self.resize(1360, 880)
        self.setMinimumSize(1060, 640)

        self.rois_path = rois_path
        self.team_path = team_path or os.path.join(CONFIG_DIR,
                                                   "team_layout.json")
        self.on_saved = on_saved
        self.procs = procs or {}
        self.cfg = cfg

        with open(rois_path, "r", encoding="utf-8") as fh:
            self.raw = json.load(fh)
        self.rois = self.raw.setdefault("rois", {})
        self.order = list(self.rois.keys())
        self._meta = self.raw.setdefault("_meta", {})
        ref = self._meta.get("reference_size") or [1920, 1080]
        self.ref_size = (int(ref[0]), int(ref[1]))

        try:
            with open(self.team_path, "r", encoding="utf-8") as fh:
                self.team_raw = json.load(fh)
        except Exception:
            self.team_raw = {}
        merged = dict(layout_mod.DEFAULT_LAYOUT)
        merged.update(self.team_raw or {})
        self.team = merged
        self.team_op = dict(layout_mod.opponent_cfg(self.team))
        tref = (self.team.get("_meta") or {}).get("reference_size") or \
            [1920, 1080]
        self.team_ref = (int(tref[0]), int(tref[1]))
        self.panel = [int(round(v)) for v in
                      (self.team_op.get("panel")
                       or layout_mod.DEFAULT_LAYOUT["opponent"]["panel"])]
        self.rows_text = str(self.team_op.get("rows", 6))
        self.gap_text = str(self.team_op.get("gap", 8))
        defaults = layout_mod.DEFAULT_LAYOUT["opponent"]["regions"]
        regions = self.team_op.get("regions") or defaults
        self.region_texts = {}
        for key in REGION_KEYS:
            vals = regions.get(key)
            if key == "sex" and not vals:
                t1 = list(regions.get("type1") or defaults["type1"])
                vals = [t1[0], min(1.0, t1[1] + t1[3]), t1[2], t1[3]]
            vals = list(vals or defaults[key])
            self.region_texts[key] = [_fmt(v) for v in vals]
        self.clear_alt = False
        self.show_before = False

        self.live_frame = None if frame is None else self._fit_to_ref(frame)
        self.frame = self.live_frame
        self._src_kind = "live" if self.live_frame is not None else "none"
        self._src_label = ("实时画面" if self.live_frame is not None
                           else "未载入（请点『选择图片…』）")
        self._warn_text = ""
        self._last_image = self._meta.get("last_image") or ""
        self.current = self.order[0] if self.order else None

        self._pixmap = None
        self._pixmap_key = None
        self._sx = 1.0
        self._sy = 1.0
        self._ox = 0
        self._oy = 0
        self._drag_start = None
        self._drag_now = None
        self._overlay = []

        self._rec = None
        self._ocr_q = queue.Queue()
        self._ocr_running = False
        self._opp_result = None
        self._opp_busy = False
        self._strip_items = []

        self._build()
        self._update_source_ui()
        self._render_strip()

    # ==================================================================
    # 界面
    # ==================================================================
    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(6)

        top = QHBoxLayout()
        btn_img = QPushButton("选择图片…")
        btn_img.clicked.connect(self._choose_image)
        top.addWidget(btn_img)
        self.btn_live = QPushButton("用实时画面")
        self.btn_live.clicked.connect(self._use_live)
        top.addWidget(self.btn_live)
        self.lbl_src = QLabel("")
        self.lbl_src.setStyleSheet("color:#8a8a8a;")
        top.addWidget(self.lbl_src)
        top.addStretch(1)
        outer.addLayout(top)

        self.lbl_warn = QLabel("")
        self.lbl_warn.setStyleSheet("color:#d19a1e;")
        self.lbl_warn.setWordWrap(True)
        outer.addWidget(self.lbl_warn)

        body = QHBoxLayout()
        body.setSpacing(8)
        outer.addLayout(body, 1)

        left = QVBoxLayout()
        left.setSpacing(6)
        body.addLayout(left, 1)
        self.stage = _Stage(self)
        left.addWidget(self.stage, 1)
        self._build_strip(left)

        right = QVBoxLayout()
        right.setSpacing(4)
        body.addLayout(right, 0)
        right_box = QWidget()
        right_box.setFixedWidth(400)
        right.addWidget(right_box)
        rb = QVBoxLayout(right_box)
        rb.setContentsMargins(0, 0, 0, 0)
        self.nb = QTabWidget()
        rb.addWidget(self.nb, 1)

        self.tab_roi = QWidget()
        self.tab_opp = QWidget()
        self.tab_my = QWidget()
        self.nb.addTab(self.tab_roi, "战斗面板识别")
        self.nb.addTab(self.tab_opp, "对方宝可梦区域")
        self.nb.addTab(self.tab_my, "我方队伍区域")
        self.nb.currentChanged.connect(lambda _i: self._redraw())

        self._build_roi_tab()
        self._build_opp_tab()
        self.card_tab = CardLayoutTab(self, self.tab_my)

        btns = QHBoxLayout()
        btn_save = QPushButton("保存并关闭")
        btn_save.clicked.connect(self._save)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        btns.addWidget(btn_save, 1)
        btns.addWidget(btn_cancel, 1)
        rb.addLayout(btns)

        self._refresh_list()

    # ---- tab1 -------------------------------------------------------------
    def _build_roi_tab(self):
        lay = QVBoxLayout(self.tab_roi)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.addWidget(QLabel("识别区域"))
        self.listbox = QListWidget()
        self.listbox.setMinimumHeight(140)
        self.listbox.currentRowChanged.connect(self._on_select)
        lay.addWidget(self.listbox, 2)
        self.lbl_rect = QLabel("")
        self.lbl_rect.setStyleSheet("color:#8a8a8a;")
        lay.addWidget(self.lbl_rect)
        hint = QLabel("拖拽 = 画框（拖错再拖一次覆盖）\n虚线 = 尚未标定")
        hint.setStyleSheet("color:#777; font-size:8pt;")
        lay.addWidget(hint)
        self.btn_ocr = QPushButton("试识别")
        self.btn_ocr.clicked.connect(self._try_ocr)
        lay.addWidget(self.btn_ocr)
        btn_clear = QPushButton("清除当前区域")
        btn_clear.clicked.connect(self._clear_current)
        lay.addWidget(btn_clear)
        self.txt_result = QTextEdit()
        self.txt_result.setReadOnly(True)
        self.txt_result.setStyleSheet(
            "background:#15181c; color:#cfd3d8; font-size:9pt;")
        lay.addWidget(self.txt_result, 3)
        self._set_result("点『试识别』按当前框读一次文字")

    # ---- tab2 -------------------------------------------------------------
    def _build_opp_tab(self):
        lay = QVBoxLayout(self.tab_opp)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.addWidget(QLabel("整体面板（在画面上拖拽可重设）"))
        self.lbl_panel = QLabel("")
        self.lbl_panel.setStyleSheet("color:#8a8a8a;")
        lay.addWidget(self.lbl_panel)

        params = QHBoxLayout()
        params.addWidget(QLabel("行数"))
        self.e_rows = QLineEdit(self.rows_text)
        self.e_rows.setFixedWidth(48)
        self.e_rows.editingFinished.connect(self._apply_opp_params)
        params.addWidget(self.e_rows)
        params.addWidget(QLabel("行距"))
        self.e_gap = QLineEdit(self.gap_text)
        self.e_gap.setFixedWidth(48)
        self.e_gap.editingFinished.connect(self._apply_opp_params)
        params.addWidget(self.e_gap)
        params.addStretch(1)
        lay.addLayout(params)

        lay.addWidget(QLabel("槽内子区域（相对单个槽的比例 x / y / w / h）"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(4)
        grid.setVerticalSpacing(2)
        for c, text in enumerate(("区域", "x", "y", "w", "h")):
            lbl = QLabel(text)
            lbl.setStyleSheet("color:#777;")
            grid.addWidget(lbl, 0, c)
        self._region_entries = {}
        for r, key in enumerate(REGION_KEYS, 1):
            lbl = QLabel(REGION_LABELS[key])
            lbl.setStyleSheet("color:%s;" % REGION_COLORS[key])
            grid.addWidget(lbl, r, 0)
            row = []
            for c, text in enumerate(self.region_texts[key], 1):
                edit = QLineEdit(text)
                edit.setFixedWidth(62)
                edit.editingFinished.connect(self._apply_region_entries)
                grid.addWidget(edit, r, c)
                row.append(edit)
            self._region_entries[key] = row
        lay.addLayout(grid)

        hint = QLabel("拖拽画布 = 重设整体面板；改比例后立即在画布上生效")
        hint.setStyleSheet("color:#777; font-size:8pt;")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        row_btns = QHBoxLayout()
        self.btn_opp = QPushButton("试识别")
        self.btn_opp.clicked.connect(self._test_opp)
        row_btns.addWidget(self.btn_opp)
        btn_reset_regions = QPushButton("重置子区域")
        btn_reset_regions.clicked.connect(self._reset_regions)
        row_btns.addWidget(btn_reset_regions)
        row_btns.addStretch(1)
        lay.addLayout(row_btns)

        self.chk_clear_alt = QCheckBox("保存时清空备用坐标")
        self.chk_clear_alt.stateChanged.connect(
            lambda _s: setattr(self, "clear_alt", self.chk_clear_alt.isChecked()))
        lay.addWidget(self.chk_clear_alt)

        self.lbl_opp_result = QLabel("")
        self.lbl_opp_result.setStyleSheet("color:#2f7d4f;")
        self.lbl_opp_result.setWordWrap(True)
        lay.addWidget(self.lbl_opp_result)
        self.txt_opp_result = QTextEdit()
        self.txt_opp_result.setReadOnly(True)
        self.txt_opp_result.setStyleSheet(
            "background:#15181c; color:#cfd3d8; font-size:9pt;")
        lay.addWidget(self.txt_opp_result, 1)
        self._set_opp_result("点『试识别』按当前配置裁 6 槽并识别")
        self._update_panel_label()

    # ---- 截取预览条 ---------------------------------------------------------
    def _build_strip(self, parent):
        head = QHBoxLayout()
        lbl = QLabel("截取预览")
        lbl.setStyleSheet("color:#777;")
        head.addWidget(lbl)
        self.chk_before = QCheckBox("显示抠底前")
        self.chk_before.stateChanged.connect(
            lambda _s: setattr(self, "show_before",
                               self.chk_before.isChecked()) or
            self._render_strip())
        head.addWidget(self.chk_before)
        head.addStretch(1)
        parent.addLayout(head)

        self.strip_scroll = QScrollArea()
        self.strip_scroll.setFixedHeight(118)
        self.strip_scroll.setWidgetResizable(True)
        self.strip_body = QWidget()
        self.strip_lay = QHBoxLayout(self.strip_body)
        self.strip_lay.setContentsMargins(2, 2, 2, 2)
        self.strip_lay.setSpacing(6)
        self.strip_scroll.setWidget(self.strip_body)
        parent.addWidget(self.strip_scroll)

    # ==================================================================
    # 列表 / 来源
    # ==================================================================
    def _refresh_list(self):
        self.listbox.clear()
        for key in self.order:
            item = self.rois.get(key, {})
            mark = "✓" if item.get("configured") else "·"
            phase = "" if key in self.READ_KEYS else " (下期)"
            self.listbox.addItem("%s %-14s %s%s"
                                 % (mark, key, item.get("label", ""), phase))
        if self.current in self.order:
            self.listbox.setCurrentRow(self.order.index(self.current))

    def _on_select(self, row):
        if row < 0 or row >= len(self.order):
            return
        self.current = self.order[row]
        self._redraw()

    def _clear_current(self):
        if not self.current:
            return
        self.rois[self.current]["configured"] = False
        self._refresh_list()
        self._redraw()

    def _update_source_ui(self):
        self.lbl_src.setText("画面: " + self._src_label)
        self.lbl_warn.setText(("⚠ " + self._warn_text)
                              if self._warn_text else "")
        self.btn_live.setEnabled(self.live_frame is not None)

    def _fit_to_ref(self, img):
        if img is None:
            return None
        ref_w, ref_h = self.ref_size
        h, w = img.shape[:2]
        if (w, h) == (ref_w, ref_h):
            return img
        interp = cv2.INTER_AREA if ref_w < w else cv2.INTER_LINEAR
        return cv2.resize(img, (ref_w, ref_h), interpolation=interp)

    def _choose_image(self):
        init_dir = ""
        if self._last_image and os.path.exists(self._last_image):
            init_dir = os.path.dirname(self._last_image)
        path, _ = QFileDialog.getOpenFileName(self, "选择一张对战画面",
                                              init_dir, IMG_FILTER)
        if not path:
            return
        self.load_image(path)

    def load_image(self, path):
        img = imread_unicode(path)
        if img is None:
            QMessageBox.critical(
                self, "载入失败",
                "读不出这张图片, 可能不是图片文件或已损坏:\n%s" % path)
            return False
        h, w = img.shape[:2]
        ref_w, ref_h = self.ref_size
        img_ar = w / float(h) if h else 0.0
        ref_ar = ref_w / float(ref_h) if ref_h else 0.0
        if ref_ar > 0 and abs(img_ar - ref_ar) / ref_ar > ASPECT_TOL:
            self._warn_text = (
                "图片 %dx%d（比例 %.2f:1）与标定基准 %dx%d（%.2f:1）不一致，"
                "显示时会被拉伸，框的位置与真实画面会有偏差。建议使用 "
                "%dx%d 的截图。" % (w, h, img_ar, ref_w, ref_h, ref_ar,
                                   ref_w, ref_h))
        else:
            self._warn_text = ""
        self.frame = self._fit_to_ref(img)
        self._src_kind = "image"
        self._src_label = "%s  (%dx%d)" % (os.path.basename(path), w, h)
        self._last_image = path
        self._update_source_ui()
        self._redraw()
        return True

    def _use_live(self):
        if self.live_frame is None:
            QMessageBox.information(
                self, "没有实时画面",
                "打开这个窗口时主窗口还没有采集到画面。\n"
                "请先在主窗口选好采集源，或改用『选择图片…』。")
            return
        self.frame = self.live_frame
        self._src_kind = "live"
        h, w = self.frame.shape[:2]
        self._src_label = "实时画面  (%dx%d)" % (w, h)
        self._warn_text = ""
        self._update_source_ui()
        self._redraw()

    # ==================================================================
    # 坐标换算
    # ==================================================================
    def _fit(self, cw, ch):
        """返回整数画布尺寸，并记录与「实际绘制像素」一一对应的换算参数。

        关键：图像是按整数宽高 dw×dh 绘制的，框线坐标必须用 dw/fw、dh/fh
        （而不是理想浮点缩放 s）换算；否则坐标越大偏差越大（1~2px 漂移）。
        """
        fh, fw = self.frame.shape[:2]
        s = min(cw / float(fw), ch / float(fh))
        dw = max(1, int(round(fw * s)))
        dh = max(1, int(round(fh * s)))
        self._sx = dw / float(fw)
        self._sy = dh / float(fh)
        self._ox = int((cw - dw) // 2)
        self._oy = int((ch - dh) // 2)
        return dw, dh

    def _to_frame(self, cx, cy):
        """画布坐标 -> 图片像素坐标（与图像绘制严格同源）。"""
        fh, fw = self.frame.shape[:2]
        x = (cx - self._ox) / max(1e-6, self._sx)
        y = (cy - self._oy) / max(1e-6, self._sy)
        return (max(0.0, min(fw, x)), max(0.0, min(fh, y)))

    def _to_team(self, x, y, w, h):
        fh, fw = self.frame.shape[:2]
        tw, th = self.team_ref
        sx, sy = tw / float(fw), th / float(fh)
        return [int(round(x * sx)), int(round(y * sy)),
                int(round(w * sx)), int(round(h * sy))]

    def _to_canvas(self, box):
        fh, fw = self.frame.shape[:2]
        tw, th = self.team_ref
        sx, sy = fw / float(tw), fh / float(th)
        return [box[0] * sx, box[1] * sy, box[2] * sx, box[3] * sy]

    # ---- 叠加绘制（供 CardLayoutTab 共用） --------------------------------
    def draw_rect(self, box, color, width=1, dash=()):
        self._overlay.append(("rect", box, color, width, dash))

    def draw_text(self, x, y, text, color, anchor="nw", bold=False):
        self._overlay.append(("text", x, y, text, color, anchor, bold))

    # ==================================================================
    # 绘制
    # ==================================================================
    def _redraw(self):
        self._pixmap_key = None
        self.stage.canvas.update()

    def _paint_canvas(self, p, cw, ch):
        p.fillRect(0, 0, cw, ch, QColor("#101215"))
        if self.frame is None:
            p.setPen(QColor("#5c6168"))
            p.drawText(QRectF(0, 0, cw, ch), Qt.AlignCenter,
                       "还没有画面\n\n点左上角『选择图片…』载入一张对战截图\n"
                       "（主窗口有实时画面时也可以点『用实时画面』）")
            return
        dw, dh = self._fit(cw, ch)
        if dw < 2 or dh < 2:
            return
        key = (id(self.frame), int(dw), int(dh))
        if self._pixmap is None or self._pixmap_key != key:
            small = cv2.resize(self.frame, (dw, dh),
                               interpolation=cv2.INTER_AREA)
            rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
            image = QImage(rgb.data, dw, dh, 3 * dw,
                           QImage.Format_RGB888)
            self._pixmap = QPixmap.fromImage(image.copy())
            self._pixmap_key = key
        p.drawPixmap(self._ox, self._oy, self._pixmap)

        self._overlay = []
        tab = self.nb.currentIndex()
        if tab == 1:
            self._draw_opponent()
        elif tab == 2:
            self.card_tab.draw()
        else:
            self._draw_rois()
        self._paint_overlay(p)

        if self._drag_start and self._drag_now:
            ax = self._ox + self._drag_start[0] * self._sx
            ay = self._oy + self._drag_start[1] * self._sy
            bx = self._ox + self._drag_now[0] * self._sx
            by = self._oy + self._drag_now[1] * self._sy
            p.setRenderHint(QPainter.Antialiasing, False)
            p.setPen(QPen(QColor("#00ff9d"), 2))
            p.drawRect(QRectF(round(min(ax, bx)), round(min(ay, by)),
                              max(1.0, round(abs(bx - ax))),
                              max(1.0, round(abs(by - ay)))))
            p.setRenderHint(QPainter.Antialiasing, True)

    def _paint_overlay(self, p):
        for item in self._overlay:
            if item[0] == "rect":
                _, box, color, width, dash = item
                x, y, w, h = box
                x0 = self._ox + x * self._sx
                y0 = self._oy + y * self._sy
                rw = max(1.0, w * self._sx)
                rh = max(1.0, h * self._sy)
                pen = QPen(QColor(color), width)
                if dash:
                    pen.setDashPattern(list(dash))
                # 框线贴像素：关抗锯齿 + 1px 线走半像素（Tk 同款清晰度）
                p.setRenderHint(QPainter.Antialiasing, False)
                if width <= 1:
                    x0 = math.floor(x0) + 0.5
                    y0 = math.floor(y0) + 0.5
                else:
                    x0 = round(x0)
                    y0 = round(y0)
                p.setPen(pen)
                p.setBrush(Qt.NoBrush)
                p.drawRect(QRectF(x0, y0, max(1.0, round(rw)),
                                  max(1.0, round(rh))))
                p.setRenderHint(QPainter.Antialiasing, True)
            else:
                _, x, y, text, color, anchor, bold = item
                px = self._ox + x * self._sx
                py = self._oy + y * self._sy
                if anchor == "nw":
                    rect = QRectF(px + 3, py + 1, 220, 16)
                    align = Qt.AlignLeft | Qt.AlignTop
                else:      # sw：文字底边在框上方
                    rect = QRectF(px + 3, py - 18, 220, 16)
                    align = Qt.AlignLeft | Qt.AlignTop
                f = p.font()
                f.setPointSizeF(9.0)
                f.setBold(bold)
                p.setFont(f)
                p.setPen(QColor(color))
                p.drawText(rect, align, text)

    def _draw_rois(self):
        for key in self.order:
            item = self.rois.get(key, {})
            rect = item.get("rect")
            if not rect or len(rect) != 4:
                continue
            color = item.get("color", "#ffffff")
            is_cur = (key == self.current)
            self.draw_rect(rect, color, width=2 if is_cur else 1,
                           dash=() if item.get("configured") else (5, 3))
            x, y = rect[0], rect[1]
            sy = self._oy + y * self._sy
            label = item.get("label", key)
            self.draw_text(x, y - 4, label, color,
                           anchor="sw" if sy > 16 else "nw")
        if self.current:
            rect = self.rois.get(self.current, {}).get("rect") or [0, 0, 0, 0]
            self.lbl_rect.setText("%s: x=%d y=%d w=%d h=%d"
                                  % (self.current, rect[0], rect[1],
                                     rect[2], rect[3]))

    def _draw_opponent(self):
        cfg = self._opp_layout()
        fw, fh = self.frame.shape[1], self.frame.shape[0]
        panel = self._to_canvas(self.panel)
        self.draw_rect(panel, "#ff4d6d", width=2)
        self.draw_text(panel[0], panel[1], "面板", "#ff4d6d", "nw")

        for i, box in enumerate(layout_mod.slot_rects(cfg, (fw, fh)), 1):
            self.draw_rect(box, "#00d0ff", width=1)
            self.draw_text(box[0], box[1], str(i), "#00d0ff", "nw", bold=True)

        for region in layout_mod.slot_regions(cfg, (fw, fh)):
            for key in REGION_KEYS:
                self.draw_rect(region[key], REGION_COLORS[key])
        self._update_panel_label()

    def _update_panel_label(self):
        p = self.panel
        text = "x=%d y=%d w=%d h=%d" % (p[0], p[1], p[2], p[3])
        if self.frame is not None and self.team_ref != self.ref_size:
            cv = self._to_canvas(p)
            text += "（画布 %d,%d,%d,%d）" % tuple(int(round(v)) for v in cv)
        self.lbl_panel.setText(text)

    # ==================================================================
    # 拖拽
    # ==================================================================
    def _on_press(self, cx, cy):
        if self.frame is None:
            return
        self._drag_start = self._to_frame(cx, cy)
        self._drag_now = self._drag_start

    def _on_motion(self, cx, cy):
        if self._drag_start is None or self.frame is None:
            return
        self._drag_now = self._to_frame(cx, cy)
        self.stage.canvas.update()

    def _on_release(self, cx, cy):
        if self._drag_start is None or self.frame is None:
            return
        x0, y0 = self._drag_start
        x1, y1 = self._to_frame(cx, cy)
        self._drag_start = None
        self._drag_now = None

        tab = self.nb.currentIndex()
        if tab == 1:
            if abs(x1 - x0) < 40 or abs(y1 - y0) < 80:
                self._update_panel_label()
                self._redraw()
                return
            x, y = int(min(x0, x1)), int(min(y0, y1))
            w, h = int(abs(x1 - x0)), int(abs(y1 - y0))
            self.panel = self._to_team(x, y, w, h)
            self._update_panel_label()
            self._redraw()
            return

        if tab == 2:
            x, y = int(min(x0, x1)), int(min(y0, y1))
            w, h = int(abs(x1 - x0)), int(abs(y1 - y0))
            self.card_tab.on_drag((x, y, w, h))
            return

        if not self.current:
            return
        if abs(x1 - x0) < 6 or abs(y1 - y0) < 6:
            self._redraw()
            return
        x, y = int(min(x0, x1)), int(min(y0, y1))
        w, h = int(abs(x1 - x0)), int(abs(y1 - y0))
        self.rois[self.current]["rect"] = [x, y, w, h]
        self.rois[self.current]["configured"] = True
        self._refresh_list()
        self._redraw()

    # ==================================================================
    # tab1: 试识别
    # ==================================================================
    def _set_result(self, text):
        self.txt_result.setPlainText(text)

    def _try_ocr(self):
        if self.frame is None:
            self._set_result("请先载入一张画面")
            return
        if self._ocr_running:
            return
        targets = []
        for key in self.order:
            rect = self.rois.get(key, {}).get("rect")
            if rect and len(rect) == 4:
                targets.append((key, tuple(int(v) for v in rect)))
        if not targets:
            self._set_result("还没有任何识别区域")
            return

        self._ocr_running = True
        self.btn_ocr.setEnabled(False)
        self.btn_ocr.setText("识别中…")
        self._set_result("正在载入 OCR 模型…")

        frame = self.frame.copy()
        procs = self.procs
        cmd_det = CommandDetector()
        cmd_thr = float((procs.get("phase") or {}).get(
            "command_min_score", 0.6))
        tpl_dets = {
            "menu_command": (cmd_det, "COMMAND 1", cmd_thr),
            "menu_command_2": (cmd_det, "COMMAND 2", cmd_thr),
            "menu_command_3": (cmd_det, "COMMAND 3", cmd_thr),
            "menu_status": (
                CommandDetector(rel_path=TurnDetector.REL_PATH), "招式说明",
                float((procs.get("turn") or {}).get("min_score", 0.6))),
        }

        def work():
            try:
                rec = self._rec
                if rec is None:
                    rec = OnnxRec()
                    self._rec = rec
                rows = []
                for key, rect in targets:
                    spec = tpl_dets.get(key)
                    if spec is not None:
                        det, label, thr = spec
                        sc = det.score(frame, rect)
                        rows.append((key, label if sc >= thr
                                     else "(没匹配到)", sc))
                        continue
                    cfg = procs.get(key)
                    cfg = cfg if isinstance(cfg, dict) else {}
                    text, conf = read_roi_text(frame, rect, rec, cfg)
                    rows.append((key, text, conf))
                self._ocr_q.put(("ok", rows))
            except Exception as exc:
                self._ocr_q.put(("err", str(exc)))

        threading.Thread(target=work, daemon=True).start()
        self._poll_ocr()

    def _poll_ocr(self):
        try:
            kind, payload = self._ocr_q.get_nowait()
        except queue.Empty:
            QTimer.singleShot(120, self._poll_ocr)
            return
        self._ocr_running = False
        self.btn_ocr.setEnabled(True)
        self.btn_ocr.setText("试识别")
        if kind == "err":
            self._set_result("识别失败: %s" % payload)
            return
        lines = []
        for key, text, conf in payload:
            flag = "" if self.rois.get(key, {}).get("configured") else \
                "  (未标定)"
            lines.append("%-13s %s   %.2f%s"
                         % (key, text if text else "(空)", conf, flag))
        self._set_result("\n".join(lines))

    # ==================================================================
    # tab2: 参数 / 试识别 / 预览
    # ==================================================================
    @staticmethod
    def _num(text, default, lo=None, hi=None, cast=float):
        try:
            v = cast(str(text).strip())
        except (TypeError, ValueError):
            v = cast(default)
        if lo is not None:
            v = max(lo, v)
        if hi is not None:
            v = min(hi, v)
        return v

    def _region_values(self, key):
        defaults = layout_mod.DEFAULT_LAYOUT["opponent"]["regions"][key]
        vals = []
        for i, edit in enumerate(self._region_entries[key]):
            lo = 0.02 if i >= 2 else 0.0
            vals.append(self._num(edit.text(), defaults[i], lo=lo, hi=1.0))
        return vals

    def _apply_region_entries(self):
        for key in REGION_KEYS:
            vals = self._region_values(key)
            for edit, v in zip(self._region_entries[key], vals):
                edit.setText(_fmt(v))
        self._redraw()

    def _apply_opp_params(self):
        self.e_rows.setText(str(self._num(self.e_rows.text(), 6, lo=1, hi=12,
                                          cast=int)))
        self.e_gap.setText(str(self._num(self.e_gap.text(), 8, lo=0, hi=80)))
        self._redraw()

    def _reset_regions(self):
        for key in REGION_KEYS:
            vals = layout_mod.DEFAULT_LAYOUT["opponent"]["regions"][key]
            for edit, v in zip(self._region_entries[key], vals):
                edit.setText(_fmt(v))
        self._redraw()

    def _opp_layout(self):
        return {
            "opponent": {
                "panel": [int(v) for v in self.panel],
                "rows": self._num(self.e_rows.text(), 6, lo=1, hi=12,
                                  cast=int),
                "gap": self._num(self.e_gap.text(), 8, lo=0, hi=80),
                "regions": {key: self._region_values(key)
                            for key in REGION_KEYS},
            },
            "_meta": {"reference_size": [int(self.team_ref[0]),
                                         int(self.team_ref[1])]},
        }

    def _set_opp_result(self, text):
        self.txt_opp_result.setPlainText(text)

    def _test_opp(self):
        if self.frame is None:
            self._set_opp_result("请先载入一张画面")
            return
        if self._opp_busy:
            return
        self._apply_region_entries()
        self._apply_opp_params()

        cfg = self._opp_layout()
        frame = self.frame.copy()
        self._opp_busy = True
        self._opp_result = None
        self.btn_opp.setEnabled(False)
        self.btn_opp.setText("识别中…")
        self.lbl_opp_result.setText("正在识别…")
        self.lbl_opp_result.setStyleSheet("color:#2f6fb3;")
        self._set_opp_result("")

        def work():
            try:
                from ..team import opponent
                self._opp_result = {"ok": opponent.recognize_frame(
                    frame, cfg, collect=True)}
            except Exception as exc:
                self._opp_result = {"err": exc}

        threading.Thread(target=work, daemon=True).start()
        self._poll_opp(0)

    def _poll_opp(self, wait):
        if self._opp_result is None:
            if wait > 240:      # ~36s
                self._opp_busy = False
                self.btn_opp.setEnabled(True)
                self.btn_opp.setText("试识别")
                self.lbl_opp_result.setText("识别超时")
                self.lbl_opp_result.setStyleSheet("color:#b23b3b;")
                return
            QTimer.singleShot(150, lambda: self._poll_opp(wait + 1))
            return

        self._opp_busy = False
        self.btn_opp.setEnabled(True)
        self.btn_opp.setText("试识别")
        res = self._opp_result
        self._opp_result = None
        if "err" in res:
            self.lbl_opp_result.setText("识别失败: %s" % res["err"])
            self.lbl_opp_result.setStyleSheet("color:#b23b3b;")
            return

        data = res["ok"]
        crops = data.get("crops") or []
        cards = data.get("cards") or []
        ok = data.get("valid", 0)
        self.lbl_opp_result.setText(
            "有效 %d/%d   %.0f ms"
            % (ok, len(cards), data.get("elapsed_ms", 0)))
        self.lbl_opp_result.setStyleSheet(
            "color:%s;" % ("#2f7d4f" if ok >= 5 else "#b4690e"))

        lines = []
        for i, card in enumerate(cards, 1):
            if not card:
                lines.append("%d  空槽" % i)
                continue
            score = card.get("score")
            lines.append("%d  %-16s %s  %s  %s" % (
                i, card.get("slug"),
                "%.3f" % score if score is not None else "  -  ",
                "/".join(card.get("types") or []),
                GENDER_MARKS.get(card.get("gender"), "-")))
        self._set_opp_result("\n".join(lines))

        items = []
        for idx, before, after in crops:
            card = cards[idx - 1] if idx - 1 < len(cards) else None
            caption = "#%d" % idx
            if card:
                caption += " %s" % (card.get("slug") or "")
                if card.get("score") is not None:
                    caption += " %.2f" % card["score"]
            items.append((idx, before, after, caption))
        self._set_strip(items)

    def _set_strip(self, items):
        self._strip_items = list(items or [])
        self._render_strip()

    def _render_strip(self):
        while self.strip_lay.count():
            item = self.strip_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        if not self._strip_items:
            lbl = QLabel("点『试识别』后在这里显示截取到的图")
            lbl.setStyleSheet("color:#8a8f98;")
            self.strip_lay.addWidget(lbl)
            return
        for idx, before, after, caption in self._strip_items:
            img = before if self.show_before else after
            if img is None or getattr(img, "size", 0) == 0:
                continue
            h, w = img.shape[:2]
            k = 84.0 / max(1, max(h, w))
            nw, nh = max(1, int(w * k)), max(1, int(h * k))
            small = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA)
            rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
            image = QImage(rgb.data, nw, nh, 3 * nw, QImage.Format_RGB888)
            pm = QPixmap.fromImage(image.copy())
            cell = QWidget()
            box = QVBoxLayout(cell)
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(1)
            pic = QLabel()
            pic.setPixmap(pm)
            pic.setStyleSheet("background:#e9edf3; border:1px solid #d7dbe0;")
            box.addWidget(pic, 0, Qt.AlignHCenter)
            cap = QLabel(caption)
            cap.setStyleSheet("color:#5b6270; font-size:8pt;")
            box.addWidget(cap, 0, Qt.AlignHCenter)
            self.strip_lay.addWidget(cell)
        self.strip_lay.addStretch(1)

    # ==================================================================
    # 保存
    # ==================================================================
    def _write_rois(self):
        if self.frame is not None:
            fh, fw = self.frame.shape[:2]
            self._meta["reference_size"] = [int(fw), int(fh)]
        self._meta["coordinate"] = "pixel"
        if self._last_image:
            self._meta["last_image"] = self._last_image
        try:
            with open(self.rois_path, "w", encoding="utf-8") as fh_out:
                json.dump(self.raw, fh_out, ensure_ascii=False, indent=2)
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", str(exc))
            return False
        return True

    def _write_team(self):
        lay = self._opp_layout()["opponent"]
        try:
            with open(self.team_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            data = {}
        op = dict(data.get("opponent") or {})
        for key in ("panel", "rows", "gap", "regions"):
            op[key] = lay[key]
        if self.clear_alt:
            op["panel_alternates"] = []
        data["opponent"] = op
        meta = dict(data.get("_meta") or {})
        meta["configured"] = True
        meta["reference_size"] = [int(self.team_ref[0]),
                                  int(self.team_ref[1])]
        meta["calibrated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        data["_meta"] = meta
        tmp = self.team_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, self.team_path)
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", str(exc))
            return False
        return True

    def _save(self):
        self._apply_region_entries()
        self._apply_opp_params()
        if not self._write_rois():
            return
        if not self._write_team():
            return
        card_tab = getattr(self, "card_tab", None)
        if card_tab is not None and not card_tab.save():
            return
        if self.on_saved:
            try:
                self.on_saved()
            except Exception:
                pass
        self.accept()
