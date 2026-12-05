"""Qt 主题：设计 token + QSS + 文本绘制工具。

色值全部沿用 Tk 版（观感延续），集中在此一处，便于以后做明暗主题。
"""
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen

FONT_FAMILY = "Microsoft YaHei"

# ---- 色板（沿用 ui/app.py / team_panel.py / duel_panel.py 现有值） ----------
DRAG_BG = "#e9edf3"          # 标题栏底色
DRAG_HOVER = "#dbe2ec"       # 标题栏按钮悬停
CLOSE_HOVER = "#e81123"      # 关闭按钮悬停（Windows 惯例红）
MAIN_SASH = "#e6eaf0"        # 主区/日志分隔线
VIDEO_BOX_BG = "#07080a"     # 视频区外框（黑边）
VIDEO_CANVAS_BG = "#0e1013"  # 视频画布底色
HUD_BG = QColor(0x0b, 0x0e, 0x12, 208)
HUD_FG = "#f2f5f9"
HUD_LINE = "#5b6472"

PANEL_BG = "#ffffff"
INK = "#1c1f23"
MUTED = "#8a8f98"
BORDER = "#d7dbe0"
AMBER = "#e0a33a"
AB_COLOR = "#b4690e"         # 特性发动：琥珀
HP_COLOR = "#1c6ea4"         # 血量变化：蓝绿
TURN_COLOR = "#5b7a8c"       # 回合分隔：灰蓝
BAD_COLOR = "#b23b3b"        # 低置信度
HDR_COLOR = "#8a8a8a"        # 新对局分隔行

SIDE_COLORS = {
    "my": {"bar": "#2f6fb3", "title": "#1f4f83", "bg": "#ffffff"},
    "opp": {"bar": "#b83b6a", "title": "#8c2b50", "bg": "#ffffff"},
}

LOG_TAGS = {
    "hdr": HDR_COLOR, "ab": AB_COLOR, "hp": HP_COLOR,
    "turn": TURN_COLOR, "bad": BAD_COLOR, None: INK,
    # 日志分析（调试逐条）：pending = 未分析；an_* = 已分析的结果类型；
    # an_current = 当前正在分析的这一行（蓝色）
    "pending": "#9aa0a6",
    "an": "#4b5563",
    "an_hp": "#1c6ea4",
    "an_move": "#1f4f83",
    "an_ability": "#b4690e",
    "an_item": "#7b4bb3",
    "an_field": "#2f7d4f",
    "an_species": "#0f7b7b",
    "an_warn": "#b23b3b",
    "an_current": "#1a73e8",
}


def font(points, bold=False):
    """磅值字体（与 Tk (FONT, n) 同口径）。"""
    f = QFont(FONT_FAMILY)
    f.setPointSizeF(float(points))
    f.setBold(bold)
    return f


def pfont(pixels, bold=False):
    """像素高字体（与 Tk 负数字号同口径）。"""
    f = QFont(FONT_FAMILY)
    f.setPixelSize(int(pixels))
    f.setBold(bold)
    return f


def text_rect(painter, x, y, text, font, anchor="center"):
    """按 Tk anchor 语义算出文本矩形（w/e/n/s 组合，center 为默认）。"""
    fm = QFontMetricsF(font)
    w = fm.horizontalAdvance(text)
    h = fm.height()
    if anchor == "center":
        tx, ty = x - w / 2.0, y - h / 2.0
    elif anchor == "w":
        tx, ty = x, y - h / 2.0
    elif anchor == "e":
        tx, ty = x - w, y - h / 2.0
    elif anchor == "nw":
        tx, ty = x, y
    elif anchor == "ne":
        tx, ty = x - w, y
    elif anchor == "sw":
        tx, ty = x, y - h
    elif anchor == "n":
        tx, ty = x - w / 2.0, y
    else:
        tx, ty = x - w / 2.0, y - h / 2.0
    return QRectF(tx, ty, w, h)


def draw_text(painter, x, y, text, font, color, anchor="center"):
    """带 Tk anchor 语义的文本绘制（整像素落位，避免字形发灰）。"""
    rect = text_rect(painter, x, y, text, font, anchor)
    painter.setFont(font)
    painter.setPen(QColor(color))
    painter.drawText(rect, Qt.AlignCenter, text)


def draw_round_rect(painter, x0, y0, x1, y1, radius, fill="", outline="",
                    width=1.0):
    """圆角矩形（Tk 版用平滑多边形逼近；Qt 用 QPainterPath 原生圆角）。"""
    from PySide6.QtGui import QPainterPath
    r = max(0.0, min(radius, (x1 - x0) / 2.0, (y1 - y0) / 2.0))
    path = QPainterPath()
    if r < 0.5:
        path.addRect(QRectF(x0, y0, x1 - x0, y1 - y0))
    else:
        path.addRoundedRect(QRectF(x0, y0, x1 - x0, y1 - y0), r, r)
    painter.setPen(QPen(QColor(outline), width) if outline else Qt.NoPen)
    painter.setBrush(QColor(fill) if fill else Qt.NoBrush)
    painter.drawPath(path)


def darken(color, factor=0.78):
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return "#%02x%02x%02x" % (int(r * factor), int(g * factor),
                               int(b * factor))


QSS = """
QMainWindow, QWidget#root { background: #ffffff; }
QToolButton { border: none; background: transparent; }
QToolButton:hover { background: %s; }
QToolButton#btnClose:hover { background: %s; }
QPushButton {
    background: #ffffff; border: 1px solid #c9d1dc; border-radius: 4px;
    padding: 4px 10px; color: #1c1f23; font-family: "%s";
}
QPushButton:hover { background: #eef2f7; }
QPushButton:pressed { background: #dfe6ef; }
QPushButton:disabled { color: #a6adb8; background: #f3f5f8; }
QMenu {
    background: #ffffff; border: 1px solid #d7dbe0; padding: 4px 0;
    font-family: "%s";
}
QMenu::item { padding: 5px 24px 5px 14px; color: #1c1f23; }
QMenu::item:selected { background: #e8eef7; }
QMenu::item:disabled { color: #b3b9c2; }
QMenu::separator { height: 1px; background: #e6eaf0; margin: 4px 6px; }
QPlainTextEdit {
    background: #ffffff; color: #1c1f23; border: none;
    selection-background-color: #cfe6ff; font-family: "%s";
}
QProgressBar {
    background: #eef1f5; border: none; border-radius: 3px; height: 8px;
    text-align: center;
}
QProgressBar::chunk { background: #2f6fb3; border-radius: 3px; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 0; }
QScrollBar::handle:vertical {
    background: #c9d1dc; border-radius: 5px; min-height: 30px; margin: 2px;
}
QScrollBar::handle:vertical:hover { background: #aab6c6; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 0; }
QScrollBar::handle:horizontal {
    background: #c9d1dc; border-radius: 5px; min-width: 30px; margin: 2px;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QSplitter::handle { background: #e6eaf0; }
QSplitter::handle:horizontal { width: 4px; }
QSplitter::handle:vertical { height: 4px; }
QLabel { font-family: "%s"; color: #1c1f23; }
""" % (DRAG_HOVER, CLOSE_HOVER, FONT_FAMILY, FONT_FAMILY, FONT_FAMILY,
       FONT_FAMILY)


def apply_theme(app):
    app.setStyleSheet(QSS)
