"""关键技能区（Qt 版）：天气 / 场地 / 空间 / 顺风 —— 双方谁有（只显示头像）。

对 Tk 版 ui/key_skill_panel.py 的 1:1 移植：
右侧战斗文本上方，5 个分类各占一行：左标签 | 我方头像（左） | 对方头像（右）。
头像按数量自动缩小，不折叠成「+N」。
"""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPen, QPainter
from PySide6.QtWidgets import QWidget

from ..team import matchup
from ..team.store import pokemon_sprite_path
from . import assets
from .theme import draw_text, font

TITLE_H = 15
LABEL_W = 26
ENTRY_GAP = 3
AVATAR_MIN = 4
AVATAR_MAX = 26

MY_FG = "#1f4f83"
OPP_FG = "#8c2b50"
MUTED = "#8a8f98"
FAINT = "#cfd4da"
SEPARATOR = "#eef1f5"
ROW_LINE = "#f4f6f9"

_F7 = font(7)
_F8 = font(8)


class KeySkillPanel(QWidget):
    """双方关键技能对照（数据来自 matchup.key_skills，含 Pokemon 对象）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows = []
        self.setMinimumHeight(40)
        self.setStyleSheet("background:#ffffff;")

    def set_teams(self, my_pokemon, opp_pokemon):
        self._rows = matchup.key_skills(my_pokemon, opp_pokemon)
        self.update()

    # ---- 绘制 ------------------------------------------------------------
    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        w, h = self.width(), self.height()
        if w < 30 or h < 26:
            return
        draw_text(p, 5, 2, "关键技能", _F8, MUTED, "nw")
        p.setPen(QPen(QColor(SEPARATOR), 1))
        p.drawLine(QPointF(0, h - 0.5), QPointF(w, h - 0.5))
        if not self._rows:
            draw_text(p, w / 2.0, h / 2.0, "暂无数据", font(8), FAINT)
            return

        top = TITLE_H
        row_h = (h - top) / float(len(self._rows))
        p.setPen(QPen(QColor(ROW_LINE), 1))
        for i in range(1, len(self._rows)):
            y = top + row_h * i
            p.drawLine(QPointF(4, y), QPointF(w - 4, y))
        for i, row in enumerate(self._rows):
            self._draw_row(p, row, w, top + row_h * i, row_h)

    def _draw_row(self, p, row, w, y0, row_h):
        mine = row.get("my") or []
        theirs = row.get("opp") or []
        mid = y0 + row_h / 2.0
        draw_text(p, 4, mid, row.get("label") or "", _F7, MUTED, "w")
        if not mine and not theirs:
            draw_text(p, LABEL_W, mid, "—", _F7, FAINT, "w")
            return

        split = LABEL_W + (w - LABEL_W - 4) / 2.0
        side_w = max(1.0, (w - LABEL_W - 4) / 2.0 - ENTRY_GAP)
        # 两侧同一尺寸：按数量多的一边缩，保证左右对齐
        avatar = self._avatar_size(max(len(mine), len(theirs)), side_w, row_h)
        if mine:
            self._draw_side(p, mine, LABEL_W, split - ENTRY_GAP, mid, avatar,
                            "left", MY_FG)
        else:
            draw_text(p, LABEL_W, mid, "—", _F7, FAINT, "w")
        if theirs:
            self._draw_side(p, theirs, split + ENTRY_GAP, w - 4, mid, avatar,
                            "right", OPP_FG)
        else:
            draw_text(p, w - 4, mid, "—", _F7, FAINT, "e")

    @staticmethod
    def _avatar_size(count, zone, row_h):
        """按个数反推头像尺寸：宁可缩小，也不折叠成「+N」。"""
        n = max(1, int(count))
        by_w = (zone - ENTRY_GAP * (n - 1)) / float(n)
        return int(max(AVATAR_MIN, min(AVATAR_MAX, row_h - 8, by_w)))

    def _draw_side(self, p, pokemon_list, x0, x1, mid, avatar, align, fg):
        if align == "left":
            x = x0
            for pk in pokemon_list:
                self._draw_avatar(p, pk, x + avatar / 2.0, mid, avatar, fg)
                x += avatar + ENTRY_GAP
        else:
            x = x1
            for pk in reversed(pokemon_list):
                x -= avatar
                self._draw_avatar(p, pk, x + avatar / 2.0, mid, avatar, fg)
                x -= ENTRY_GAP

    def _draw_avatar(self, p, pk, cx, cy, size, fg):
        photo = assets.load_sprite_pixmap(pokemon_sprite_path(pk), size)
        if photo is not None:
            p.drawPixmap(int(round(cx - photo.width() / 2.0)),
                         int(round(cy - photo.height() / 2.0)), photo)
            return
        half = size / 2.0
        p.setPen(QPen(QColor("#d7dbe0"), 1))
        p.setBrush(QColor("#eef2f7"))
        p.drawEllipse(QPointF(cx, cy), half, half)
        name = str(getattr(pk, "display_name", "") or "?")
        draw_text(p, cx, cy, name[:1], font(max(6, int(size / 2))), fg)
