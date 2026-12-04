"""队伍面板（Qt 版）：我方/对方各 6 槽卡片。

对 Tk 版 ui/team_panel.py 的 1:1 移植：
- 卡片布局比例、字号、颜色、截断规则全部保持；
- 整卡自绘改为 QWidget.paintEvent + QPainter（原生圆角/抗锯齿）；
- 立绘水印背景按 (路径, 尺寸, 形态) 缓存（assets.card_bg_pixmap），
  Tk 版「每次重绘重做 LANCZOS」的热点不复现；
- 对方技能多于 4 个时滚轮翻看、形态按钮 ⇄、右上角勾选框、低置信度
  琥珀描边等交互行为与 Tk 版一致。
"""
import dataclasses

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPen
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from ..team.store import pokemon_sprite_path, sprite_fs_path
from . import assets
from .cardutil import (ability_text, boost_badge, clip, fit_chars, form_label,
                       item_text, move_data, nature_mods, stat_value,
                       type_color)
from .theme import AMBER, BORDER, INK, MUTED, SIDE_COLORS, draw_round_rect, \
    draw_text, font

# ---- 布局比例（对齐 Tk 版常量） -------------------------------------------
SEP_RATIO = 0.60           # 卡内：左信息区 60% / 右能力区 40%
PAD_V_RATIO = 0.04
STATS_END_RATIO = 0.90
LINE_PAD_RATIO = 0.05
PP_COL = 31
MOVE_ROWS = 4
OPP_MOVE_LIMIT = 10
MAX_PICK = 2

STAT_KEYS = [
    ("hp", "HP"), ("attack", "攻击"), ("defense", "防御"),
    ("sp_atk", "特攻"), ("sp_def", "特防"), ("speed", "速度"),
]
BAR_W = 4                  # 左侧色条宽度

_SUB = "#4b5563"
_MUT2 = "#6b7280"


class TeamCard(QWidget):
    """单张队伍卡：整卡 paintEvent 自绘。"""

    def __init__(self, side="my", on_change=None, on_toggle=None,
                 parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setMinimumHeight(24)
        self.side = side
        self.on_change = on_change     # 切换形态后通知外部（三栏联动）
        self.on_toggle = on_toggle     # 右上角勾选（伤害表格选人）
        self.pokemon = None
        self._view = None
        self._low = False
        self._selected = False
        self._check_rect = None        # (x0, y0, x1, y1) 内容坐标系
        self._form_index = 0
        self._form_rects = []
        self._move_scroll = 0
        self._empty_hint = "未选择" if side == "my" else "等待识别"
        self.item_text = "—"
        self.ability_text = "—"
        self.move_rows = []
        self.stat_rows = []
        self._stat_labels = []         # [(key, label, value, badge, color)]
        self._nup, self._ndown = "", ""

    # ---- 点击 / 形态 ------------------------------------------------------
    def mousePressEvent(self, event):
        if self.pokemon is None:
            return
        pos = event.position()
        if self._hit_check(pos.x(), pos.y()) and self.on_toggle is not None:
            self.on_toggle(self)
            return
        for (x0, y0, x1, y1), index in self._form_rects:
            if x0 <= pos.x() <= x1 and y0 <= pos.y() <= y1:
                self._select_form(index)
                return

    def _hit_form(self, x, y):
        for (x0, y0, x1, y1), _index in self._form_rects:
            if x0 <= x <= x1 and y0 <= y <= y1:
                return True
        return False

    def mouseMoveEvent(self, event):
        pos = event.position()
        clickable = (self._hit_check(pos.x(), pos.y())
                     or self._hit_form(pos.x(), pos.y()))
        want = Qt.PointingHandCursor if clickable else Qt.ArrowCursor
        if self.cursor().shape() != want:
            self.setCursor(want)

    def wheelEvent(self, event):
        """对方技能多于 4 个时，滚轮上下翻看。"""
        if self.side != "opp" or self.pokemon is None:
            return
        total = len(self.move_rows)
        if total <= MOVE_ROWS:
            return
        step = -1 if event.angleDelta().y() > 0 else 1
        new = max(0, min(total - MOVE_ROWS, self._move_scroll + step))
        if new != self._move_scroll:
            self._move_scroll = new
            self.update()

    def _hit_check(self, x, y):
        if self.pokemon is None or self._check_rect is None:
            return False
        x0, y0, x1, y1 = self._check_rect
        return x0 <= x <= x1 and y0 <= y <= y1

    def set_selected(self, selected):
        selected = bool(selected)
        if selected == self._selected:
            return
        self._selected = selected
        self.update()

    # ---- 形态 -------------------------------------------------------------
    def _make_view(self):
        p = self.pokemon
        if p is None:
            return None
        forms = list(getattr(p, "evoforms", None) or [])
        base = {
            "name": p.display_name or "?",
            "types": list(getattr(p, "types", None) or [])[:2],
            "stats": getattr(p, "stats", None) or {},
            "base_stats": getattr(p, "base_stats", None) or {},
            "sprite": getattr(p, "sprite", None),
            "ability": getattr(p, "ability", None),
        }
        if self._form_index <= 0 or self._form_index > len(forms):
            return base
        f = forms[self._form_index - 1]
        return {
            "name": getattr(f, "form_name_zh", "") or base["name"],
            "types": list(getattr(f, "types", None) or base["types"])[:2],
            "stats": getattr(f, "stats", None) or base["stats"],
            "base_stats": getattr(f, "base_stats", None) or base["base_stats"],
            "sprite": getattr(f, "sprite", None) or base["sprite"],
            "ability": getattr(f, "ability", None) or base["ability"],
        }

    def _select_form(self, index):
        if self.pokemon is None:
            return
        forms = list(getattr(self.pokemon, "evoforms", None) or [])
        if not forms:
            return
        self._form_index = 0 if self._form_index == index else index
        # 关键：形态变了必须重建展示视图（名称/属性/种族值/立绘都来自 view），
        # 只调 _rebuild_texts 会继续用旧 view，看起来就是"点了没反应"。
        self._view = self._make_view()
        self._rebuild_texts()
        self.update()
        if self.on_change is not None:
            self.on_change()

    def displayed_pokemon(self):
        """当前展示形态的 Pokemon（速度轴等外部联动用）。"""
        if self.pokemon is None:
            return None
        view = self._view
        if self._form_index <= 0 or not view:
            return self.pokemon
        return dataclasses.replace(
            self.pokemon,
            name_zh=view.get("name") or self.pokemon.name_zh,
            types=list(view.get("types") or []),
            stats=dict(view.get("stats") or {}),
            base_stats=dict(view.get("base_stats") or {}),
            sprite=view.get("sprite") or self.pokemon.sprite,
            ability=view.get("ability") or self.pokemon.ability,
        )

    # ---- 数据 -------------------------------------------------------------
    def _rebuild_texts(self):
        p = self.pokemon
        if p is None:
            self.item_text = "—"
            self.ability_text = "—"
            self.move_rows = []
            self._stat_labels = []
            return
        self.item_text = item_text(p, self.side == "opp")
        self.ability_text = ability_text(
            p, self.side == "opp", ability=(self._view or {}).get("ability"))
        moves = list(getattr(p, "moves", None) or [])
        limit = OPP_MOVE_LIMIT if self.side == "opp" else MOVE_ROWS
        self.move_rows = [move_data(m) for m in moves[:limit]]
        self._nup, self._ndown = (nature_mods(p) if self.side == "my"
                                  else ("", ""))
        boosts = getattr(p, "boosts", None) or {}
        stats = (self._view or {}).get("stats") or {}
        rows = []
        for key, label in STAT_KEYS:
            suffix = "↑" if self._nup == key else (
                "↓" if self._ndown == key else "")
            color = ("#c0392b" if suffix == "↑"
                     else "#2f6fb3" if suffix == "↓" else _MUT2)
            badge, badge_color = boost_badge(boosts.get(key))
            rows.append((key, label + suffix, stat_value(stats.get(key)),
                         badge, badge_color, color))
        self._stat_labels = rows

    def set_pokemon(self, pokemon, low_confidence=False, empty_hint=None):
        self.pokemon = pokemon
        self._low = bool(low_confidence)
        self._form_index = 0
        self._move_scroll = 0
        self._empty_hint = empty_hint or ("等待识别" if self.side == "opp"
                                          else "未选择")
        if pokemon is None:
            self._view = None
        else:
            self._view = self._make_view()
        self._rebuild_texts()
        self.update()

    def refresh(self):
        """原地刷新（日志分析写回）。保留当前形态与技能滚动位置。"""
        if self.pokemon is None:
            return
        self._view = self._make_view()
        self._rebuild_texts()
        self.update()

    def set_form(self, index, notify=True):
        """外部切形态（日志确认超级进化）。index 从 1 开始，0 = 基础形态。"""
        forms = list(getattr(self.pokemon, "evoforms", None) or [])
        if not forms:
            return False
        index = max(0, min(len(forms), int(index or 0)))
        if index == self._form_index:
            return False
        self._form_index = index
        self.refresh()
        if notify and self.on_change is not None:
            self.on_change()
        return True

    # ---- 绘制 -------------------------------------------------------------
    def _sprite_path(self, view):
        if view and view.get("sprite"):
            path = sprite_fs_path(view["sprite"])
            if path:
                return path
        if self.pokemon is not None:
            return pokemon_sprite_path(self.pokemon)
        return None

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        w, h = self.width(), self.height()
        self._form_rects = []
        self._check_rect = None

        view = self._view
        if self.pokemon is None or view is None:
            p.fillRect(self.rect(), QColor("#ffffff"))
            draw_text(p, w / 2.0, h / 2.0, self._empty_hint, font(8),
                      "#b9bdc4")
            self._draw_frame(p, w, h, BORDER)
            return

        # 整卡背景：立绘 20% 透明度靠右 / Mega 渐变底（缓存）
        has_forms = bool(getattr(self.pokemon, "evoforms", None))
        bg = assets.card_bg_pixmap(self._sprite_path(view), w, h, has_forms)
        p.drawPixmap(0, 0, bg)

        # 内容坐标系：左边留出色条（对齐 Tk 版 bar + canvas 结构）
        ox = BAR_W + 2
        p.save()
        p.translate(ox, 0)
        p.setClipRect(QRectF(0, 0, w - ox, h))
        # 传 ox：内容坐标里的点击热区要换算回控件坐标才能命中
        self._draw_content(p, w - ox, h, ox)
        p.restore()

        self._draw_frame(p, w, h, AMBER if self._low else BORDER)
        # 左色条盖在边框内侧
        accent = SIDE_COLORS.get(self.side, SIDE_COLORS["my"])["bar"]
        p.fillRect(QRectF(1, 1, BAR_W, h - 2), QColor(accent))

    def _draw_frame(self, p, w, h, color):
        p.setPen(QPen(QColor(color), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRect(QRectF(0.5, 0.5, w - 1, h - 1))

    def _draw_content(self, p, w, h, ox=0):
        view = self._view
        pad = 5
        sep_x = w * SEP_RATIO
        pp_right = sep_x - 4
        move_x1 = max(pad + 30, pp_right - PP_COL)
        pad_v = h * PAD_V_RATIO

        # ---- 第一行：属性图标 + 名称 + 形态按钮 ----
        row1_cy = pad_v + 7
        icon_x = pad
        for t in (view.get("types") or [])[:2]:
            pm = assets.load_type_pixmap(t, 14)
            if pm is not None:
                p.drawPixmap(QPointF(icon_x, row1_cy - 7), pm)
                icon_x += 16
        col_x = pad + 16 * 2 + 2
        name = view.get("name") or "?"
        if self._low and self.side == "my":
            name = "? " + name
        name = clip(name, 6)
        fill = "#a8681a" if self._low else INK
        name_font = font(9, bold=True)
        draw_text(p, col_x, row1_cy, name, name_font, fill, "w")
        name_w = QFontMetricsF(name_font).horizontalAdvance(name)

        forms = list(getattr(self.pokemon, "evoforms", None) or [])
        if forms:
            labels = [form_label(f) for f in forms]
            widths = [max(15, 8 + 6 * len(t)) for t in labels]
            bx = col_x + name_w + 5
            by = row1_cy - 7
            for index, (label, bw) in enumerate(zip(labels, widths), start=1):
                if bx + bw > w - 20:
                    break
                active = self._form_index == index
                draw_round_rect(p, bx, by, bx + bw, by + 14, 2,
                                fill="#f3d19c" if active else "#eef2f7",
                                outline="#d7dbe0")
                draw_text(p, bx + bw / 2.0, by + 7, label, font(7), INK)
                # 热区存控件坐标（内容坐标 + 左侧色条偏移）
                self._form_rects.append(
                    ((bx + ox, by, bx + bw + ox, by + 14), index))
                bx += bw + 4

        # ---- 右上角勾选框 ----
        self._draw_check(p, w, ox)

        # ---- 第二行：道具 / 特性 ----
        row2_cy = row1_cy + 16
        half_w = max(40.0, (w - pad * 2 - 10) / 2.0)
        f8 = font(8)
        item_w = QFontMetricsF(f8).horizontalAdvance(
            clip(self.item_text, fit_chars(half_w, 8)))
        draw_text(p, pad, row2_cy,
                  clip(self.item_text, fit_chars(half_w, 8)), f8, _SUB, "w")
        ax = pad + item_w + 10
        draw_text(p, ax, row2_cy,
                  clip(self.ability_text, fit_chars(max(8.0, w - 4 - ax), 8)),
                  f8, _SUB, "w")
        body_top = row2_cy + 10

        # ---- 下半区左：4 行技能 ----
        moves_top = body_top
        row_h = max(12.0, (h - pad_v - moves_top) / float(MOVE_ROWS))
        name_chars = min(5, fit_chars(move_x1 - 6 - (pad + 3) - 24, 9))
        total = len(self.move_rows)
        start = self._move_scroll if self.side == "opp" else 0
        for i in range(MOVE_ROWS):
            index = start + i
            ry = moves_top + i * row_h
            box_h = max(11.0, row_h - 2)
            cy = ry + box_h * 0.5
            data = self.move_rows[index] if index < total else None
            if not data:
                p.fillRect(QRectF(pad, ry + 1, move_x1 - pad, box_h),
                           QColor("#f6f7f9"))
                draw_text(p, pad + 4, cy, "—", f8, "#c3c8cf", "w")
                continue
            color = type_color(data["type"])
            p.fillRect(QRectF(pad, ry + 1, move_x1 - pad, box_h),
                       QColor(color))
            prefix = data["prio_text"] if data["priority"] != 0 else ""
            draw_text(p, pad + 3, cy, prefix + clip(data["name"], name_chars),
                      f8, "#ffffff", "w")
            draw_text(p, move_x1 - 6, cy, data["power"], f8, "#ffffff", "e")
            draw_text(p, pp_right, cy, data["pp"], font(7), _MUT2, "e")

        # ---- 下半区右：分隔线 + 6 项能力 ----
        p.setPen(QPen(QColor("#eef1f4"), 1))
        p.drawLine(QPointF(sep_x, body_top - 4),
                   QPointF(sep_x, h * (1 - LINE_PAD_RATIO)))

        stats_x = sep_x + 6
        stats_top = body_top
        step = max(9.0, (h * STATS_END_RATIO - stats_top) / 5.0)
        f7 = font(7)
        f_arrow = font(9)
        f_num = font(8)
        rows = []
        y = stats_top
        for key, label, value, badge, badge_color, label_color \
                in self._stat_labels:
            draw_text(p, stats_x, y, label, f7, label_color, "nw")
            rows.append((key, label, value, badge, badge_color, y))
            y += step

        # 能力值右对齐；取最靠左的数值边界，给等级列留位置
        value_left = None
        for _, _, value, _, _, ry in rows:
            is_range = isinstance(value, str) and "~" in value
            vtext = clip(value, 7)
            vfont = f7 if is_range else f8
            adv = QFontMetricsF(vfont).horizontalAdvance(vtext)
            left = w - 4 - adv
            draw_text(p, w - 4, ry, vtext, vfont, INK, "ne")
            if value_left is None or left < value_left:
                value_left = left

        # 等级徽章列：紧跟最长能力名右侧，纵向对齐
        fm7 = QFontMetricsF(f7)
        fm_arrow = QFontMetricsF(f_arrow)
        fm_num = QFontMetricsF(f_num)
        column_x = stats_x
        for _, label, _, _, _, _ in rows:
            adv = fm7.horizontalAdvance(label)
            if stats_x + adv > column_x:
                column_x = stats_x + adv
        arrow_w = fm_arrow.horizontalAdvance("▲")
        num_w = fm_num.horizontalAdvance("0")
        badge_x = column_x + 6
        if value_left is not None:
            badge_x = min(badge_x, value_left - 2 - arrow_w - 1 - num_w)
            badge_x = max(badge_x, column_x + 2)
        num_x = badge_x + arrow_w + 1
        for _, _, _, badge, badge_color, ry in rows:
            if badge:
                draw_text(p, badge_x, ry, badge[0], f_arrow, badge_color,
                          "nw")
                draw_text(p, num_x, ry, badge[1:], f_num, badge_color, "nw")

    def _draw_check(self, p, w, ox=0):
        size = 14
        x1 = w - 4
        x0 = x1 - size
        y0 = 4
        y1 = y0 + size
        # 同样存控件坐标，否则点击会向左偏一个色条宽度
        self._check_rect = (x0 + ox, y0, x1 + ox, y1)
        accent = SIDE_COLORS.get(self.side, SIDE_COLORS["my"])["bar"]
        if self._selected:
            draw_round_rect(p, x0, y0, x1, y1, 4, fill=accent,
                            outline=accent)
            pen = QPen(QColor("#ffffff"), 2)
            pen.setCapStyle(Qt.RoundCap)
            pen.setJoinStyle(Qt.RoundJoin)
            p.setPen(pen)
            path_points = [(x0 + 3.5, y0 + 7.5), (x0 + 6.0, y1 - 3.5),
                           (x1 - 3.5, y0 + 4.5)]
            for a, b in zip(path_points, path_points[1:]):
                p.drawLine(QPointF(*a), QPointF(*b))
        else:
            draw_round_rect(p, x0, y0, x1, y1, 4, fill="#ffffff",
                            outline="#c6ccd6")


class _StatusLabel(QLabel):
    """状态行：warn/fail 可点击（重试）。"""

    def __init__(self, on_click, parent=None):
        super().__init__(parent)
        self._on_click = on_click
        self.setWordWrap(True)

    def mousePressEvent(self, event):
        if self._on_click is not None and \
                self.property("clickable") in (True, "true"):
            self._on_click()


class TeamPanel(QWidget):
    """一列 6 槽 + 可选状态行（高度 6 等分，一屏 6 张）。"""

    def __init__(self, parent=None, side="my", on_retry=None, on_change=None,
                 on_select=None):
        super().__init__(parent)
        self.side = side
        self.on_retry = on_retry
        self.on_change = on_change
        self.on_select = on_select
        self.team = None
        self._selected = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        self.status_lbl = _StatusLabel(self._retry)
        self.status_lbl.setStyleSheet(
            "background:#ffffff; font-family:'Microsoft YaHei'; font-size:8pt;")
        self.status_lbl.hide()
        layout.addWidget(self.status_lbl)

        self.cards = []
        for _ in range(6):
            card = TeamCard(side=side, on_change=self._card_changed,
                            on_toggle=self._toggle_card)
            layout.addWidget(card, stretch=1)
            self.cards.append(card)

    # ---- 回调 -------------------------------------------------------------
    def _retry(self):
        if self.on_retry is not None and \
                self.status_lbl.property("clickable") in (True, "true"):
            self.on_retry()

    def _card_changed(self):
        if self.on_change is not None:
            self.on_change()

    def displayed_team(self):
        return [card.displayed_pokemon() for card in self.cards]

    # ---- 勾选（伤害表格选人） ---------------------------------------------
    def selected_pokemon(self):
        out = []
        for index in self._selected:
            if 0 <= index < len(self.cards):
                pokemon = self.cards[index].displayed_pokemon()
                if pokemon is not None:
                    out.append(pokemon)
        return out

    def _toggle_card(self, card):
        try:
            index = self.cards.index(card)
        except ValueError:
            return
        if index in self._selected:
            self._selected.remove(index)
        else:
            if len(self._selected) >= MAX_PICK:
                self._selected.pop(0)
            self._selected.append(index)
        self._sync_checks()
        if self.on_select is not None:
            self.on_select()

    def select_slots(self, indices, notify=False):
        picked = []
        for value in indices or []:
            try:
                index = int(value)
            except (TypeError, ValueError):
                continue
            if not (0 <= index < len(self.cards)):
                continue
            if self.cards[index].pokemon is None or index in picked:
                continue
            picked.append(index)
            if len(picked) >= MAX_PICK:
                break
        if picked == self._selected:
            return False
        self._selected = picked
        self._sync_checks()
        if notify and self.on_select is not None:
            self.on_select()
        return True

    def clear_selection(self, notify=False):
        if not self._selected:
            return False
        self._selected = []
        self._sync_checks()
        if notify and self.on_select is not None:
            self.on_select()
        return True

    def index_of(self, name):
        if not name:
            return None
        for index, card in enumerate(self.cards):
            pokemon = card.pokemon
            if pokemon is None:
                continue
            for key in ("name_zh", "name", "nickname", "slug"):
                value = getattr(pokemon, key, "") or ""
                if value and value == name:
                    return index
        return None

    def _sync_checks(self):
        for index, card in enumerate(self.cards):
            card.set_selected(index in self._selected)

    # ---- 更新 -------------------------------------------------------------
    def set_team(self, team, low_confidence_flags=None, empty_hint=None,
                 slots=None):
        self.team = team
        roster = team.roster if team is not None else []
        flags = low_confidence_flags or []
        if slots is None:
            slots = list(roster[:6]) + [None] * max(0, 6 - len(roster))
        filled = 0
        for i, card in enumerate(self.cards):
            pokemon = slots[i] if i < len(slots) else None
            low = bool(flags[i]) if i < len(flags) else False
            card.set_pokemon(pokemon, low_confidence=low,
                             empty_hint=empty_hint)
            if pokemon is not None:
                filled += 1
        self._selected = []
        self._sync_checks()
        return filled

    def update_slot(self, index, form_index=None):
        try:
            index = int(index)
        except (TypeError, ValueError):
            return False
        if not (0 <= index < len(self.cards)):
            return False
        card = self.cards[index]
        if card.pokemon is None:
            return False
        if form_index:
            card.set_form(form_index, notify=False)
        card.refresh()
        return True

    def set_status(self, text, kind="idle"):
        colors = {"idle": MUTED, "busy": "#2f6fb3", "ok": "#2f7d4f",
                  "warn": "#b4690e", "fail": "#b23b3b"}
        clickable = kind in ("warn", "fail")
        self.status_lbl.setText(text or "")
        self.status_lbl.setStyleSheet(
            "background:#ffffff; color:%s; font-family:'Microsoft YaHei'; "
            "font-size:8pt;" % colors.get(kind, MUTED))
        self.status_lbl.setProperty("clickable", clickable)
        self.status_lbl.setCursor(Qt.PointingHandCursor if clickable
                                  else Qt.ArrowCursor)
        if text:
            self.status_lbl.show()
        else:
            self.status_lbl.hide()
