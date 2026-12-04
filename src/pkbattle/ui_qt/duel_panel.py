"""互相伤害面板（Qt 版）：勾选的 ≤2 只 × ≤2 只四宫格。

对 Tk 版 ui/duel_panel.py 的 1:1 移植：
- 每格 = 一对宝可梦：顶部圆角头像条，左半我方技能 / 右半对方技能
  （各最多 4 个，圆角块两行：招式名 + 百分比、伤害条 + 确一/乱一）；
- 伤害条颜色按最大伤害定档（绿 <25% / 黄 / 红 >75%）；
- 圆角与伤害条由 QPainter 原生绘制（Tk 版 PIL 3x 超采样热点不复现）。
"""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPen
from PySide6.QtWidgets import QWidget

from ..team import matchup
from ..team.store import pokemon_sprite_path
from . import assets
from .cardutil import tier_color
from .theme import (SIDE_COLORS, darken, draw_round_rect, draw_text, font)

ROWS = 5                    # 卡片内 5 段等高：头像行 + 4 个技能行
NAME_SIZE = 7
PCT_SIZE = 7
LABEL_SIZE = 6
BAR_H = 4
CARD_GAP = 5

GREEN = "#54b07a"
YELLOW = "#e0a92e"
RED = "#dd5b5b"
TRACK = "#eceff2"
PANEL_BG = "#f1f4f7"
CARD_BG = "#ffffff"
FRAME_SOFT = "#e7ebf0"
HEAD_BG = "#f5f7fa"
MUTED = "#8a8f98"
FAINT = "#cfd4da"

MY_TEXT = darken(SIDE_COLORS["my"]["bar"])
OPP_TEXT = darken(SIDE_COLORS["opp"]["bar"])
INK_FALLBACK = "#1c1f23"

_FONTS = {size: font(size) for size in (5, 6, 7, 8)}


class DuelPanel(QWidget):
    """四宫格互相伤害（只消费 matchup 的结论，不自己算伤害）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._duels = []
        self.setMinimumSize(40, 40)
        self.setStyleSheet("background:%s;" % PANEL_BG)

    def set_teams(self, my_pokemon, opp_pokemon):
        mine = [p for p in (my_pokemon or []) if p is not None][:2]
        theirs = [p for p in (opp_pokemon or []) if p is not None][:2]
        self._duels = [[matchup.duel(me, op) for op in theirs] for me in mine]
        self.update()

    # ---- 绘制 ------------------------------------------------------------
    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        w, h = self.width(), self.height()
        if w < 40 or h < 40:
            return
        if not self._duels or not self._duels[0]:
            self._text(p, w / 2.0, h / 2.0,
                       "在上方卡片勾选\n1~2 只宝可梦",
                       fill=MUTED, f=self._font(8), anchor="center")
            return

        rows, cols = len(self._duels), len(self._duels[0])
        aw, ah = w / float(cols), h / float(rows)
        for r, row in enumerate(self._duels):
            for c, duel in enumerate(row):
                cx0 = aw * c + CARD_GAP
                cy0 = ah * r + CARD_GAP
                cw = max(20.0, aw - 2 * CARD_GAP)
                ch = max(20.0, ah - 2 * CARD_GAP)
                draw_round_rect(p, cx0, cy0, cx0 + cw, cy0 + ch, 7,
                                fill=CARD_BG, outline=FRAME_SOFT)
                self._draw_area(p, duel, cx0 + 3, cy0 + 2, cw - 6, ch - 4)

    def _draw_area(self, p, duel, x0, y0, aw, ah):
        sec = max(1.0, ah) / float(ROWS)
        self._draw_head(p, duel, x0, y0, aw, sec)
        top = y0 + sec
        bottom = y0 + ah - 1
        pad = 2.0
        lane = (aw - 2 * pad - 4) / 2.0
        p.setPen(QPen(QColor(FRAME_SOFT), 1))
        p.drawLine(QPointF(x0 + pad + lane + 2, top + 1),
                   QPointF(x0 + pad + lane + 2, bottom))
        self._draw_lane(p, duel.get("my") or [], x0 + pad, top, lane, sec,
                        MY_TEXT)
        self._draw_lane(p, duel.get("opp") or [], x0 + pad + lane + 4, top,
                        lane, sec, OPP_TEXT)

    def _draw_head(self, p, duel, x0, y0, aw, head_h):
        """头像行（占 1/5）：头像+名字装进圆角矩形（我方左、对方右）。"""
        draw_round_rect(p, x0 + 2, y0 + 2, x0 + aw - 2, y0 + head_h - 2, 8,
                        fill=HEAD_BG, outline=FRAME_SOFT)
        mid = y0 + head_h / 2.0
        avatar = max(10, min(14, int(head_h) - 8))
        text_w = max(8.0, aw / 2.0 - avatar - 10)
        me, op = duel.get("my_pokemon"), duel.get("opp_pokemon")
        if me is not None:
            self._draw_avatar(p, me, x0 + 4 + avatar / 2.0, mid, avatar,
                              MY_TEXT)
            name, size = self._fit_size(p, self._pkm_name(me), text_w)
            self._text(p, x0 + avatar + 8, mid, anchor="w", text=name,
                       fill=MY_TEXT, f=self._font(size))
        if op is not None:
            self._draw_avatar(p, op, x0 + aw - 4 - avatar / 2.0, mid, avatar,
                              OPP_TEXT)
            name, size = self._fit_size(p, self._pkm_name(op), text_w)
            self._text(p, x0 + aw - avatar - 7, mid, anchor="e", text=name,
                       fill=OPP_TEXT, f=self._font(size))

    def _draw_lane(self, p, entries, x0, y0, w, row_h, color):
        """一侧的技能行（每行占 1/5）。"""
        if w < 16 or row_h < 8:
            return
        if not entries:
            self._text(p, x0 + w / 2.0, y0 + row_h / 2.0, text="—",
                       fill=FAINT, f=self._font(LABEL_SIZE))
            return
        rows = entries[:ROWS - 1]
        # 「确一 / 乱一」列宽按本栏最长的算，几行条子的右端才对得齐
        ko_w = 0.0
        for entry in rows:
            label = entry.get("label") or ""
            if label:
                ko_w = max(ko_w, QFontMetricsF(self._font(LABEL_SIZE)
                                               ).horizontalAdvance(label))
        for i, entry in enumerate(rows):
            self._draw_move(p, entry, x0, y0 + row_h * i, w, row_h, color,
                            ko_w)

    def _draw_move(self, p, entry, x0, y0, w, row_h, color, ko_w=0.0):
        box_top = y0 + 2
        box_bot = y0 + row_h - 2
        box_h = max(10.0, box_bot - box_top)
        draw_round_rect(p, x0, box_top, x0 + w, box_top + box_h, 5,
                        fill=CARD_BG, outline=FRAME_SOFT)
        inner_x0 = x0 + 3
        inner_x1 = x0 + w - 3
        inner_w = max(1.0, inner_x1 - inner_x0)

        has_damage = bool(entry.get("damage", True))
        low = float(entry.get("pct_low") or 0.0) if has_damage else 0.0
        high = float(entry.get("pct_high") or 0.0) if has_damage else 0.0
        name_h = QFontMetricsF(self._font(NAME_SIZE)).height()
        gap = 2.0
        content_h = name_h + gap + BAR_H
        ty = box_top + max(1.0, (box_h - content_h) / 2.0)

        # 第一行：招式名（左） + 伤害百分比范围（右）
        if has_damage:
            name_w = QFontMetricsF(self._font(NAME_SIZE - 1)
                                   ).horizontalAdvance(
                str(entry.get("move_name") or ""))
            pct_text, pct_size, pct_w = self._pct_layout(p, low, high,
                                                         inner_w, name_w)
        else:
            pct_text, pct_size = "/", LABEL_SIZE
            pct_w = QFontMetricsF(self._font(LABEL_SIZE)
                                  ).horizontalAdvance("/") + 2
        self._text(p, inner_x1, ty, anchor="ne", text=pct_text,
                   fill=color, f=self._font(pct_size))
        name, size = self._fit_size(p, entry.get("move_name") or "",
                                    inner_w - pct_w - 3,
                                    (NAME_SIZE, NAME_SIZE - 1))
        self._text(p, inner_x0, ty, anchor="nw", text=name,
                   fill=color, f=self._font(size))

        # 第二行：伤害条（左） + 「确一 / 乱一」（右）
        by = ty + name_h + gap
        bar_w = inner_w - (ko_w + 3 if ko_w else 0)
        self._draw_bar(p, inner_x0, by, max(6.0, bar_w), low, high)
        label = entry.get("label") or ""
        if label:
            self._text(p, inner_x1, by + BAR_H / 2.0, anchor="e", text=label,
                       fill=color, f=self._font(LABEL_SIZE))

    def _draw_bar(self, p, x0, y0, width, low, high):
        """伤害条：底色淡灰圆角 + 本次伤害按档位上色（原生抗锯齿）。"""
        if width < 6:
            return
        end = min(100.0, max(0.0, high))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(TRACK))
        draw_round_rect(p, x0, y0, x0 + width, y0 + BAR_H, BAR_H / 2.0,
                        fill=TRACK)
        color = tier_color(high) if end > 0 else None
        if not color or end <= 0:
            return
        x1 = x0 + max(width * end / 100.0, BAR_H * 0.6)
        draw_round_rect(p, x0, y0, x1, y0 + BAR_H, BAR_H / 2.0, fill=color)

    # ---- 小工具 ----------------------------------------------------------
    @staticmethod
    def _font(size):
        return _FONTS.get(size) or _FONTS[6]

    def _text(self, p, x, y, text="", fill=INK_FALLBACK, f=None,
              anchor="center"):
        draw_text(p, int(round(x)), int(round(y)), text, f, fill, anchor)

    def _pct_layout(self, p, low, high, inner_w, name_w=0.0):
        """百分比右侧文本：区间 → 降字号 → 整数区间 → 只留最大值。"""
        limit = max(14.0, inner_w * 0.58 - 3)
        if name_w:
            limit = max(14.0, min(limit, inner_w - name_w - 5))
        for text in ("%.1f~%.1f" % (low, high),
                     "%d~%d" % (round(low), round(high))):
            for size in (PCT_SIZE, PCT_SIZE - 1):
                need = QFontMetricsF(self._font(size)).horizontalAdvance(text)
                if need <= limit:
                    return text, size, need + 2
        text = "%d" % round(high)
        return (text, PCT_SIZE,
                QFontMetricsF(self._font(PCT_SIZE)).horizontalAdvance(text) + 2)

    def _fit_size(self, p, text, width, sizes=(7, 6)):
        text = str(text)
        for size in sizes:
            if QFontMetricsF(self._font(size)).horizontalAdvance(text) <= width:
                return text, size
        return self._fit(text, sizes[-1], width), sizes[-1]

    def _fit(self, text, size, width):
        f = self._font(size)
        fm = QFontMetricsF(f)
        if fm.horizontalAdvance(text) <= width:
            return text
        while text and fm.horizontalAdvance(text + "…") > width:
            text = text[:-1]
        return (text + "…") if text else ""

    @staticmethod
    def _pkm_name(pk):
        return str(getattr(pk, "display_name", "") or "").strip()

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
        name = self._pkm_name(pk) or "?"
        self._text(p, cx, cy, text=name[:1], fill=fg,
                   f=font(max(6, int(size / 2))))
