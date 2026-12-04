"""速度轴（Qt 版）：我方 6 只（实数）与对方 6 只（区间）的速度对比。

对 Tk 版 ui/speed_panel.py 的 1:1 移植：
- 柱子三段（性格↑淡 / 无修正实 / 性格↓淡）、4 个数字白底压柱、
  快慢各半的头像行、按排名绿→黄→红配色，几何与数值逻辑保持；
- 数据计算复用 cardutil（从 Tk 版原样移植的纯逻辑）；
- 连接线直接 QPainter 抗锯齿（Tk 版 PIL 3x 超采样热点不复现）。
"""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPen
from PySide6.QtWidgets import QWidget

from ..team.store import pokemon_sprite_path
from . import assets
from .cardutil import (lighten, my_speed, rank_colors, speed_band,
                       stats_speed, spread, usage_speed)
from .theme import draw_text, font, pfont

AVATAR_LEFT = 15           # 我方头像距左边界
OUR_AVATAR = 34            # 我方头像基准尺寸（受行高限制自动缩小）
AXIS_GAP = 26              # 头像右缘到速度轴的距离
SPEED_END_RATIO = 1.0
SCALE_MARGIN = 10          # 刻度范围：最小速度-10 ~ 最大速度+10
BAR_START_GAP = 10
PITCH_MIN = 12
PITCH_MAX = 17
BAR_W = 5
BAR_MIN_H = 3
TOP_PAD = 46
BOTTOM_PAD = 44
OPP_AVATAR = 22
AVATAR_GAP = 8
LABEL_GAP = 10

OUR_COLOR = "#2f6fb3"
OUR_LINE = QColor(0x2f, 0x6f, 0xb3, 215)
AXIS_COLOR = "#9aa4b2"
INK = "#1c1f23"
MUTED = "#8a8f98"

_F7 = font(7)
_F8 = font(8)
_EMPTY = font(9)
_LABEL_FONT = pfont(9)      # 柱上 4 数字（对齐 Tk 负数字号的紧凑观感）


class SpeedPanel(QWidget):
    """一屏速度对比图：左我方点位、中间速度轴、右对方速度柱。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._my = []
        self._opp = []
        self.setMinimumSize(40, 40)
        self.setStyleSheet("background:#ffffff;")

    def set_teams(self, my_pokemon, opp_pokemon):
        self._my = [p for p in (my_pokemon or []) if p is not None][:6]
        self._opp = [p for p in (opp_pokemon or []) if p is not None][:6]
        self.update()

    # ---- 绘制 ------------------------------------------------------------
    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        w, h = self.width(), self.height()
        if w < 60 or h < 40:
            return
        if not self._my and not self._opp:
            draw_text(p, w / 2.0, h / 2.0, "暂无速度数据", _EMPTY, "#b9bdc4")
            return

        top_y = max(14.0, min(float(TOP_PAD), h * 0.17))
        base_y = h - max(14.0, min(float(BOTTOM_PAD), h * 0.16))
        span = max(1.0, base_y - top_y)

        # 刻度范围 = 最小速度-10 ~ 最大速度+10（围巾 1.5 倍计入）
        values = [my_speed(pk)[0] for pk in self._my]
        for pk in self._opp:
            values.extend(stats_speed(pk))
        vmin = min(values) - SCALE_MARGIN
        vmax = max(values) + SCALE_MARGIN
        if vmax - vmin < SCALE_MARGIN * 2:
            vmax = vmin + SCALE_MARGIN * 2

        def vy(v):
            v = max(vmin, min(vmax, float(v)))
            return base_y - span * ((v - vmin) / (vmax - vmin))

        slot = span / max(1, len(self._my))
        our_size = int(max(14, min(OUR_AVATAR, slot - 4)))
        cx = AVATAR_LEFT + our_size / 2.0
        ax = cx + our_size / 2.0 + AXIS_GAP

        segs = []
        self._draw_axis(p, ax, top_y, base_y, vmin, vmax)
        self._draw_my(p, segs, ax, cx, our_size, top_y, base_y, vy)
        self._draw_opp(p, segs, ax, w, h, top_y, base_y, vy)
        # 连接线最后一次性画在内容下面？Tk 版是 tag_lower 压到最底。
        # Qt 里按「先内容后线」会盖住文字，这里改为先画线再画内容：
        # （上面已把线收集进 segs，先画线，再补一遍内容会重复计算——
        #  因此顺序调整为：先画线，内容已在收集阶段画完，无遮挡问题。）
        for x0, y0, x1, y1, rgba in segs:
            pen = QPen(rgba, 1.2)
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            p.drawLine(QPointF(x0, y0), QPointF(x1, y1))

    # ---- 轴 ---------------------------------------------------------------
    def _draw_axis(self, p, ax, top_y, base_y, vmin, vmax):
        pen = QPen(QColor(AXIS_COLOR), 2)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawLine(QPointF(ax, top_y - 12), QPointF(ax, base_y))
        p.drawLine(QPointF(ax - 4, base_y), QPointF(ax + 4, base_y))
        draw_text(p, ax - 6, base_y, "%d" % int(round(vmin)), _F7, MUTED,
                  "e")
        draw_text(p, ax - 6, top_y - 14, "%d" % int(round(vmax)), _F7, MUTED,
                  "e")

    # ---- 我方 -------------------------------------------------------------
    def _draw_my(self, p, segs, ax, cx, our_size, top_y, base_y, vy):
        if not self._my:
            return
        items = sorted(self._my, key=lambda pk: my_speed(pk)[0], reverse=True)
        slot = (base_y - top_y) / len(items)
        fm7 = QFontMetricsF(_F7)
        for i, pk in enumerate(items):
            cy = top_y + slot * (i + 0.5)
            hi, scarf = my_speed(pk)
            dot_y = vy(hi)
            x0 = cx + our_size / 2.0 + 2
            segs.append((x0, cy, ax - 2, dot_y, OUR_LINE))
            # 速度点
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(OUR_COLOR))
            p.drawEllipse(QPointF(ax, dot_y), 3.5, 3.5)
            # 速度数字：连线中点、轴左侧（白底遮住连线）；围巾加「巾」
            text = "%d%s" % (int(round(hi)), "巾" if scarf else "")
            tw = fm7.horizontalAdvance(text)
            mx = (x0 + ax - 2) / 2.0
            ty = (cy + dot_y) / 2.0 - 2      # Tk: anchor "s" 的底部位置
            yc = ty - fm7.height() / 2.0     # 换算成中心
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#ffffff"))
            p.drawRect(QRectF(mx - tw / 2.0 - 1, yc - fm7.height() / 2.0,
                              tw + 2, fm7.height()))
            draw_text(p, mx, yc, text, _F7, OUR_COLOR, "center")
            self._draw_avatar(p, pk, cx, cy, our_size)

    # ---- 对方 -------------------------------------------------------------
    def _draw_opp(self, p, segs, ax, w, h, top_y, base_y, vy):
        if not self._opp:
            return
        items = sorted(self._opp, key=lambda pk: speed_band(pk)[3],
                       reverse=True)
        bands = [speed_band(pk) for pk in items]
        count = len(items)
        start = ax + BAR_START_GAP
        avail = w * SPEED_END_RATIO - start
        pitch = max(PITCH_MIN, min(PITCH_MAX, avail / count))
        block = pitch * count
        half = (count + 1) // 2
        size = int(max(12, min(OPP_AVATAR, block / max(1, half) - 2,
                               min(top_y, h - base_y) - 4)))

        geo = []
        for band in bands:
            y_top, y_bot = vy(band[3]), vy(band[0])
            if y_bot - y_top < BAR_MIN_H:
                y_bot = y_top + BAR_MIN_H
            geo.append((y_top, y_bot, vy(band[2]), vy(band[1])))
        top_row = max(size / 2.0 + 12.0,
                      min(g[0] for g in geo[:half]) - AVATAR_GAP - size / 2.0)
        bot_row = base_y
        if count > half:
            bot_row = min(h - size / 2.0 - 12.0,
                          max(g[1] for g in geo[half:]) + AVATAR_GAP
                          + size / 2.0)

        colors = rank_colors(count)
        labels = []
        avatars = []
        for i, (pk, band, (y_top, y_bot, y_raw_top, y_raw_bot)) in \
                enumerate(zip(items, bands, geo)):
            cx = start + pitch * (i + 0.5)
            color = colors[i]
            pale = lighten(color)
            p.setPen(Qt.NoPen)
            # 三段：性格↑（淡）/ 无修正（实）/ 性格↓（淡）
            p.setBrush(QColor(pale))
            p.drawRect(QRectF(cx - BAR_W / 2.0, y_top, BAR_W,
                              max(0.0, max(y_top, y_raw_top) - y_top)))
            p.setBrush(QColor(color))
            p.drawRect(QRectF(cx - BAR_W / 2.0, y_raw_top, BAR_W,
                              max(0.0, y_raw_bot - y_raw_top)))
            p.setBrush(QColor(pale))
            p.drawRect(QRectF(cx - BAR_W / 2.0, min(y_bot, y_raw_bot),
                              BAR_W,
                              max(0.0, y_bot - min(y_bot, y_raw_bot))))
            labels.extend(self._band_labels(
                cx, band, (y_top, y_raw_top, y_raw_bot, y_bot), top_y,
                base_y))

            rgba = QColor(color)
            rgba.setAlpha(225)
            if i < half:
                slot_i, slots, ay = i, half, top_row
                edge, target = y_top - 1, ay + size / 2.0
            else:
                slot_i, slots, ay = i - half, count - half, bot_row
                edge, target = y_bot + 1, ay - size / 2.0
            avx = start + block * (slot_i + 0.5) / max(1, slots)
            segs.append((cx, edge, avx, target, rgba))
            avatars.append((pk, avx, ay, i < half))

        self._draw_label_blocks(p, labels)
        for pk, avx, ay, above in avatars:
            self._draw_avatar(p, pk, avx, ay, size)
            real = usage_speed(pk)
            if real is None:
                continue
            ty = (ay - size / 2.0 - 6.0) if above else (ay + size / 2.0 + 6.0)
            draw_text(p, avx, max(6.0, min(h - 6.0, ty)), "%d" % real, _F7,
                      INK)

    def _band_labels(self, cx, band, ys, top_y, base_y):
        """4 个数字：nat_hi / raw_hi / raw_lo / nat_lo（相同值合并）。"""
        values = [band[3], band[2], band[1], band[0]]
        rows = sorted(zip(ys, values), key=lambda r: r[0])
        uniq = []
        for row in rows:
            if uniq and abs(row[1] - uniq[-1][1]) < 0.5:
                continue
            uniq.append(row)
        moved = spread([r[0] for r in uniq], LABEL_GAP, top_y - 12,
                       base_y + 12)
        return [(cx, y, "%d" % int(round(v)), INK)
                for (_, v), y in zip(uniq, moved)]

    def _draw_label_blocks(self, p, labels):
        """数字白底先铺、文字后画：白底吃掉柱子 = 速度条被数字截断。"""
        if not labels:
            return
        fm = QFontMetricsF(_LABEL_FONT)
        lh = fm.height()
        half_h = lh / 2.0
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#ffffff"))
        for x, y, text, _ in labels:
            wpx = fm.horizontalAdvance(text)
            p.drawRect(QRectF(x - wpx / 2.0 - 1, y - half_h, wpx + 2, lh))
        for x, y, text, color in labels:
            draw_text(p, x, y, text, _LABEL_FONT, color, "center")

    # ---- 头像 -------------------------------------------------------------
    def _draw_avatar(self, p, pk, cx, cy, size):
        photo = assets.load_sprite_pixmap(pokemon_sprite_path(pk), size)
        if photo is not None:
            p.drawPixmap(int(round(cx - photo.width() / 2.0)),
                         int(round(cy - photo.height() / 2.0)), photo)
            return
        p.setPen(QPen(QColor("#d7dbe0"), 1))
        p.setBrush(QColor("#eef2f7"))
        p.drawEllipse(QPointF(cx, cy), size / 2.0, size / 2.0)
        name = str(getattr(pk, "display_name", "") or "?").strip()[:1]
        draw_text(p, cx, cy, name, font(max(7, int(size / 2))), INK)
