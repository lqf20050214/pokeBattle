"""战斗文本滚动区：QPlainTextEdit + 按事件类型着色。

- maximumBlockCount(5000) 原生实现滚动裁剪（Tk 版手删头部的等价物）；
- 颜色 tag 与 Tk 版完全一致：hdr 灰 / ab 琥珀 / hp 蓝绿 / turn 灰蓝 / bad 红。
"""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QPlainTextEdit

from .theme import FONT_FAMILY, LOG_TAGS


class LogView(QPlainTextEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setMaximumBlockCount(5000)
        self.setFrameShape(QPlainTextEdit.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._base_font_size = 11
        self._apply_font()

    def _apply_font(self):
        f = QFont()
        f.setFamily(FONT_FAMILY)
        f.setPointSizeF(float(self._base_font_size))
        self.setFont(f)

    def set_font_size(self, size):
        try:
            self._base_font_size = int(size)
        except (TypeError, ValueError):
            pass
        self._apply_font()

    def append_line(self, text, tag=None):
        """追加一行（tag 决定颜色；None = 正文黑）。"""
        if not text:
            return
        color = LOG_TAGS.get(tag) or LOG_TAGS.get(None)
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(color))
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.End)
        if not cursor.atBlockStart():
            cursor.insertBlock()
        cursor.insertText(text, fmt)
        self.setTextCursor(cursor)
        sb = self.verticalScrollBar()
        sb.setValue(sb.maximum())

    def set_entries(self, entries, follow=False, focus_index=None):
        """整块重建（调试逐条分析用）：entries = [(text, tag)]。

        focus_index: 把视口滚到这一行（当前正在分析的那行）；
        不给时 follow=False 回到顶部、follow=True 去末尾。

        注意不能像以前那样把光标留在文末：QPlainTextEdit 会在布局完成后
        把光标所在位置滚进视口，于是「刚载入的日志」直接显示到最后一行。
        """
        self.clear()
        cursor = QTextCursor(self.document())
        for i, (text, tag) in enumerate(entries):
            if i:
                cursor.insertBlock()
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(LOG_TAGS.get(tag) or LOG_TAGS.get(None)))
            cursor.insertText(text, fmt)

        if focus_index is not None:
            block = self.document().findBlockByNumber(int(focus_index))
            if block.isValid():
                self.setTextCursor(QTextCursor(block))
                self.centerCursor()
                return
        start = QTextCursor(self.document())
        start.movePosition(QTextCursor.Start)
        self.setTextCursor(start)
        # clear()+insertText 时滚动条 maximum 还是 0，等布局跑完再定一次位置
        QTimer.singleShot(0, self._scroll_to_end if follow else self._scroll_to_top)

    def _scroll_to_top(self):
        self.verticalScrollBar().setValue(0)

    def _scroll_to_end(self):
        sb = self.verticalScrollBar()
        sb.setValue(sb.maximum())

    def clear_log(self):
        self.clear()
