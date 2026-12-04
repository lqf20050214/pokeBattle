"""伤害矩阵（Qt 版）：6×6 一格双三角。

对 Tk 版 ui/damage_matrix_panel.py 的 1:1 移植：
- 行 = 我方（左侧头像），列 = 对方（上方头像）；
- 左下三角：我方最高技能打对方（横排「确一」等）；右上三角：对方打我方
  （竖排，每字一行）；我方优势 = 淡绿底色；
- 只消费 matchup.build_matrix 的结论，不自己算伤害。
"""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPen
from PySide6.QtWidgets import QWidget

from ..team import matchup
from ..team.store import pokemon_sprite_path
from . import assets
from .theme import draw_text, font

HEADER_MIN = 16
HEADER_MAX = 30
CELL_MAX_H = 82
CELL_MAX_W = 112
WIDE_RATIO = 1.35
RIGHT_GAP = 12

ADVANTAGE_BG = "#e8f5e9"
NEUTRAL_BG = "#ffffff"
GRID_LINE = "#e4e8ee"
CUT_LINE = "#cfd6df"
MY_TEXT = "#1f4f83"
OPP_TEXT = "#8c2b50"
MUTED = "#b9bdc4"
SEPARATOR = "#eef1f5"

_FONTS = tuple(font(size) for size in (9, 8, 7, 6))
_EMPTY = font(9)
_SMALL = font(8)


class DamageMatrixPanel(QWidget):
    """双方 6×6 伤害矩阵（仅依赖 matchup 的结论，不自己算伤害）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._my = []
        self._opp = []
        self._cells = []
        self.setMinimumSize(40, 40)
        self.setStyleSheet("background:#ffffff;")

    def set_teams(self, my_pokemon, opp_pokemon):
        self._my = [p for p in (my_pokemon or []) if p is not None][:6]
        self._opp = [p for p in (opp_pokemon or []) if p is not None][:6]
        self._cells = matchup.build_matrix(self._my, self._opp)
        self.update()

    # ---- 绘制 ------------------------------------------------------------
    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        w, h = self.width(), self.height()
        if w < 40 or h < 40:
            return
        # 与右侧面板之间的分隔线（浅到几乎看不见）
        p.setPen(QPen(QColor(SEPARATOR), 1))
        p.drawLine(QPointF(0.5, 4), QPointF(0.5, h - 4))

        if not self._cells or not self._cells[0]:
            draw_text(p, w / 2.0, h / 2.0, "暂无对阵数据", _EMPTY, MUTED)
            return

        rows, cols = len(self._cells), len(self._cells[0])
        header = int(max(HEADER_MIN, min(HEADER_MAX, h / 9.0)))
        avail_w = max(1.0, w - header - RIGHT_GAP - 4.0)
        avail_h = max(1.0, h - header - 4.0)
        cell_h = int(min(avail_h / float(rows), CELL_MAX_H))
        cell_w = int(min(avail_w / float(cols), CELL_MAX_W,
                         max(cell_h, cell_h * WIDE_RATIO)))
        if cell_h < 8 or cell_w < 8:
            draw_text(p, w / 2.0, h / 2.0, "区域太小", _SMALL, MUTED)
            return

        grid_h = cell_h * rows
        x0 = header + 2
        y0 = header + 2 + max(0.0, (avail_h - grid_h) / 2.0)

        # 头像行/列（缺槽不画）
        for i, pk in enumerate(self._my[:rows]):
            self._draw_avatar(p, pk, x0 - header / 2.0 - 1,
                              y0 + cell_h * (i + 0.5), header)
        for j, pk in enumerate(self._opp[:cols]):
            self._draw_avatar(p, pk, x0 + cell_w * (j + 0.5),
                              y0 - header / 2.0 - 1, header)

        label_font = self._pick_font(min(cell_w, cell_h))
        for i, row in enumerate(self._cells):
            for j, cell in enumerate(row):
                self._draw_cell(p, x0 + cell_w * j, y0 + cell_h * i,
                                cell_w, cell_h, cell, label_font)

    def _pick_font(self, size):
        """能塞进一格的字体（竖排两行 + 横排两字）；塞不下就不画字。"""
        for f in _FONTS:
            fm = QFontMetricsF(f)
            if 2 * fm.height() + 2 <= size and \
                    fm.horizontalAdvance("确三") + 4 <= size:
                return f
        return None

    def _draw_cell(self, p, x, y, cw, ch, cell, label_font):
        fill = ADVANTAGE_BG if cell.get("advantage") else NEUTRAL_BG
        p.setPen(QPen(QColor(GRID_LINE), 1))
        p.setBrush(QColor(fill))
        p.drawRect(QRectF(x, y, cw, ch))
        p.setPen(QPen(QColor(CUT_LINE), 1))
        p.drawLine(QPointF(x + 1, y + 1), QPointF(x + cw - 1, y + ch - 1))
        if label_font is None:
            return
        # 左下三角：横排（我方打对方）
        draw_text(p, x + 2, y + ch - 1, cell.get("my_label") or "无",
                  label_font, MY_TEXT, "sw")
        # 右上三角：竖排（对方打我方），每字一行
        text = cell.get("opp_label") or "无"
        fm = QFontMetricsF(label_font)
        step = fm.height()
        for k, char in enumerate(text):
            draw_text(p, x + cw - 2,
                      y + 1 + k * step + fm.height() / 2.0,
                      char, label_font, OPP_TEXT, "e")

    def _draw_avatar(self, p, pk, cx, cy, size):
        if pk is None:
            return
        photo = assets.load_sprite_pixmap(pokemon_sprite_path(pk), size)
        if photo is not None:
            p.drawPixmap(int(round(cx - photo.width() / 2.0)),
                         int(round(cy - photo.height() / 2.0)), photo)
            return
        half = size / 2.0
        p.setPen(QPen(QColor("#d7dbe0"), 1))
        p.setBrush(QColor("#eef2f7"))
        p.drawEllipse(QPointF(cx, cy), half, half)
        name = str(getattr(pk, "display_name", "") or "?").strip()[:1]
        draw_text(p, cx, cy, name, font(max(6, int(size / 2))), MY_TEXT)
