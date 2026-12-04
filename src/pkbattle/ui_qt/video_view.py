"""视频预览：帧渲染 + ROI 叠框 + 场况 HUD（真半透明圆角药丸）。

- 帧缩放/居中逻辑对齐 Tk 版 app._render（INTER_AREA、max_width 封顶、
  画布居中留黑边），缩放结果交给 paintEvent 一次画完；
- ROI 层只读 cfg.rois() 的矩形数据，坐标经 (scale, ox, oy) 变换；
- HUD 用 QColor alpha 原生半透明，替代 Tk 版的 stipple 网点。
"""
import cv2
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import (QColor, QFontMetricsF, QImage, QPainter, QPen,
                           QPixmap)
from PySide6.QtWidgets import QWidget

from .theme import (HUD_LINE, VIDEO_CANVAS_BG, draw_round_rect,
                    draw_text, font)

_ROI_FONT = font(8)
HUD_BG = QColor(0x0b, 0x0e, 0x12, 208)
HUD_FG = "#f2f5f9"


class VideoView(QWidget):
    """16:9 视频画布（尺寸由外层 CenterColumn 控制）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pixmap = None
        self._view = None            # (scale, ox, oy)
        self._rois = []              # [(x0,y0,x1,y1,color,configured,label)]
        self._hud_items = []
        self.setMinimumSize(20, 20)

    # ---- 数据 ------------------------------------------------------------
    def update_frame(self, frame, cfg):
        """frame: BGR ndarray（已归一化到 reference_size）。"""
        cw, ch = self.width(), self.height()
        if frame is None or cw < 20 or ch < 20:
            return
        fh, fw = frame.shape[:2]
        preview = cfg.app().get("preview") or {}
        max_w = int(preview.get("max_width", 960))
        scale = min(cw / float(fw), ch / float(fh))
        if fw * scale > max_w:
            scale = max_w / float(fw)
        dw = max(1, int(fw * scale))
        dh = max(1, int(fh * scale))
        ox, oy = (cw - dw) // 2, (ch - dh) // 2
        small = cv2.resize(frame, (dw, dh), interpolation=cv2.INTER_AREA)
        rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
        image = QImage(rgb.data, dw, dh, 3 * dw, QImage.Format_RGB888)
        self._pixmap = QPixmap.fromImage(image.copy())
        self._view = (dw / float(fw), ox, oy)

        # ROI 叠框（draw_rois 默认关）
        self._rois = []
        if preview.get("draw_rois", True):
            s, vx, vy = self._view
            for key, item in cfg.rois().items():
                rect = cfg.roi_rect(key)
                if rect is None:
                    continue
                x, y, w, h = rect
                x0, y0 = vx + x * s, vy + y * s
                x1, y1 = x0 + w * s, y0 + h * s
                self._rois.append((x0, y0, x1, y1,
                                   item.get("color", "#ffffff"),
                                   bool(item.get("configured")),
                                   item.get("label", key),
                                   w * s > 46))
        self.update()

    def set_field_effects(self, items):
        self._hud_items = list(items or [])
        self.update()

    # ---- 绘制 ------------------------------------------------------------
    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        p.fillRect(self.rect(), QColor(VIDEO_CANVAS_BG))
        if self._pixmap is not None and self._view is not None:
            p.drawPixmap(self._view[1], self._view[2], self._pixmap)
        self._draw_rois(p)
        self._draw_hud(p)

    def _draw_rois(self, p):
        if not self._rois:
            return
        for x0, y0, x1, y1, color, configured, label, show_label in self._rois:
            pen = QPen(QColor(color), 2)
            if not configured:
                pen.setDashPattern([5, 3])
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawRect(QRectF(x0, y0, x1 - x0, y1 - y0))
            if show_label:
                draw_text(p, x0 + 3, y0 + 8, label, _ROI_FONT, color, "nw")

    # ---- 场况 HUD ----------------------------------------------------------
    @staticmethod
    def _hud_text(item):
        label = item.get("label") or ""
        turns = int(item.get("turns") or 0)
        if not turns:
            return label
        remaining = int(item.get("remaining", turns) or 0)
        return "%s %d/%d" % (label, remaining, turns)

    def _draw_hud(self, p):
        items = self._hud_items
        cw, ch = self.width(), self.height()
        if not items or cw < 60 or ch < 40:
            return
        texts = [self._hud_text(it) for it in items]
        # 字号自适应（对齐 Tk 版：11~20，按宽度收缩）
        size = max(11, min(20, int(round(ch * 0.026))))
        limit = max(80.0, cw * 0.46)
        while size > 9:
            f = font(size, bold=True)
            widest = max(QFontMetricsF(f).horizontalAdvance(t) for t in texts)
            if widest + 24 <= limit:
                break
            size -= 1
        f = font(size, bold=True)
        fm = QFontMetricsF(f)

        margin = 14
        gap = max(4, int(round(size * 0.45)))
        top = max(8, int(round(ch * 0.045)))

        def chip(text, x, y, anchor):
            tw = fm.horizontalAdvance(text)
            th = fm.height()
            bw, bh = tw + 24, th + 12
            if anchor == "ne":
                x1 = x - bw
            elif anchor == "n":
                x1 = x - bw / 2.0
            else:
                x1 = x
            draw_round_rect(p, x1, y, x1 + bw, y + bh, bh / 2.0,
                            fill=HUD_BG, outline=HUD_LINE, width=1)
            draw_text(p, x1 + bw / 2.0, y + bh / 2.0, text, f, HUD_FG,
                      "center")
            return bh

        y = top
        for item, text in zip(items, texts):
            if item["kind"] != "shared":
                continue
            y += chip(text, cw / 2.0, y, "n") + gap
        for kind, x, anchor in (("my", margin, "nw"),
                                ("opp", cw - margin, "ne")):
            col = top
            for item, text in zip(items, texts):
                if item["kind"] != kind:
                    continue
                col += chip(text, x, col, anchor) + gap
