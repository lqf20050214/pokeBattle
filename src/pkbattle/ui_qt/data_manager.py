"""数据管理（Qt 版）：宝可梦签证 / 道具过签 / 使用率信息。

对 Tk 版 ui/data_manager.py 的功能移植：
- 签证：搜索/缺立绘/闪光筛选 + 表格（立绘图标）+ 新增/编辑/删除；
  新增对话框支持在 pokemon 表里搜索、批量添加、编号+形态自动生成
  立绘文件名；
- 道具：关键字 + 状态筛选 + 多选设为已/未过签、双击切换；
- 使用率：赛季/模式/名称筛选 + 表格；重新爬取 / 从本地缓存重建 /
  只更新排名（后台线程 + 队列，不碰 UI 线程）。
"""
import queue
import threading
import time

from PySide6.QtCore import QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFontMetrics, QIcon, QPainter, QPen
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QGridLayout,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMessageBox, QPushButton,
                               QStyledItemDelegate, QStyle, QTableWidget,
                               QTableWidgetItem, QTabWidget, QTextEdit,
                               QVBoxLayout, QWidget, QHeaderView)

from ..team import dbadmin, pokedb, store, usage_db_build, usage_fetch
from . import assets
from .theme import font

MUTED = "#8a8f98"
GREEN = "#2f7d4f"
WARN = "#b4690e"
REBUILD_HINT = "改名单后需重新生成 ResNet50 特征才会在识别里生效"


def _form_text(form):
    if not form:
        return ""
    text = str(form).replace("_", " ").replace("-", " ")
    return text.title()


class DataManager(QDialog):
    def __init__(self, parent, on_changed=None):
        super().__init__(parent)
        self.on_changed = on_changed
        self.setWindowTitle("数据管理")
        self.resize(1120, 720)
        self.setMinimumSize(900, 560)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        self.nb = QTabWidget()
        lay.addWidget(self.nb, 1)
        self.roster_tab = RosterTab(self, self)
        self.item_tab = ItemsTab(self, self)
        self.usage_tab = UsageTab(self, self)
        self.nb.addTab(self.roster_tab, "宝可梦签证")
        self.nb.addTab(self.item_tab, "道具过签")
        self.nb.addTab(self.usage_tab, "使用率信息")

        bar = QHBoxLayout()
        hint = QLabel("签证 / 道具 / 使用率都会写入 db.db；使用率『重新爬取数据』"
                      "先抓取到 data/usage_raw，『更新赛季数据』只从本地缓存重建"
                      "（正在识别的对局需要重新开始识别才用新词表）。")
        hint.setStyleSheet("color:%s; font-size:8pt;" % MUTED)
        hint.setWordWrap(True)
        bar.addWidget(hint, 1)
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self._close)
        bar.addWidget(btn_close)
        lay.addLayout(bar)

    def notify(self, message=""):
        if self.on_changed:
            try:
                self.on_changed(message)
            except Exception:
                pass

    def _close(self):
        try:
            self.usage_tab.shutdown()
        except Exception:
            pass
        self.accept()


# ---------------------------------------------------------------------------
# 宝可梦签证（卡片网格，对齐 Tk 版 RosterTab）
# ---------------------------------------------------------------------------
class _RosterCardDelegate(QStyledItemDelegate):
    """146×184 卡片：No./形态 / 名称 / 立绘 80 / 属性图标（只画可视项）。"""

    CARD_W = 146
    CARD_H = 184
    GAP = 8
    SPRITE = 80

    def sizeHint(self, _option, _index):
        return QSize(self.CARD_W + self.GAP, self.CARD_H + self.GAP)

    def paint(self, painter, option, index):
        row = index.data(Qt.UserRole) or {}
        rect = QRectF(option.rect).adjusted(0, 0, -self.GAP, -self.GAP)

        selected = bool(option.state & QStyle.State_Selected)
        hover = bool(option.state & QStyle.State_MouseOver)
        bg = "#eff6ff" if selected else ("#f7fafd" if hover else "#ffffff")
        border = "#3b82f6" if selected else (
            "#b9cfe8" if hover else "#e3e8ee")

        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor(border), 1))
        painter.setBrush(QColor(bg))
        painter.drawRect(rect)

        # 顶部：No.xxxx（左） / 形态（右）
        painter.setFont(font(8))
        painter.setPen(QColor("#8a8f98"))
        painter.drawText(QRectF(rect.x() + 8, rect.y() + 4,
                                rect.width() - 16, 16),
                         Qt.AlignLeft | Qt.AlignVCenter,
                         "No.%s" % (row.get("id") or "----"))
        form = _form_text(row.get("form"))
        if form:
            painter.setFont(font(7))
            painter.setPen(QColor("#8a9099"))
            painter.drawText(QRectF(rect.x() + rect.width() - 72,
                                    rect.y() + 4, 64, 16),
                             Qt.AlignRight | Qt.AlignVCenter, form)

        # 名称（11pt 粗，超宽省略）
        f11 = font(11, bold=True)
        name = str(row.get("name_zh") or row.get("name") or "?")
        name = QFontMetrics(f11).elidedText(name, Qt.ElideRight,
                                            int(rect.width()) - 16)
        painter.setFont(f11)
        painter.setPen(QColor("#1c1f23"))
        painter.drawText(QRectF(rect.x() + 8, rect.y() + 21,
                                rect.width() - 16, 22),
                         Qt.AlignLeft | Qt.AlignVCenter, name)

        # 立绘 80（居中）
        cx = rect.x() + rect.width() / 2.0
        path = row.get("_cache_sprite_path") or ""
        pm = assets.load_sprite_pixmap(path, self.SPRITE) if path else None
        sprite_y = rect.y() + 46
        if pm is not None:
            painter.drawPixmap(int(cx - pm.width() / 2.0), int(sprite_y), pm)
        else:
            painter.setFont(font(18, bold=True))
            painter.setPen(QColor("#c6ccd4"))
            painter.drawText(QRectF(rect.x(), sprite_y, rect.width(),
                                    self.SPRITE), Qt.AlignCenter, "?")

        # 属性图标（底部居中，最多 2 个）
        types = [t for t in (row.get("type1"), row.get("type2")) if t]
        if types:
            size = 18
            total = len(types) * size + (len(types) - 1) * 4
            x = cx - total / 2.0
            y = rect.y() + rect.height() - 26
            for type_name in types:
                icon = assets.load_type_pixmap(type_name, size)
                if icon is not None:
                    painter.drawPixmap(int(x), int(y), icon)
                x += size + 4
        painter.restore()


class _UsageCardDelegate(QStyledItemDelegate):
    """使用率卡片（对齐签证风格）：#rank + 名称 / 立绘 / 属性图标。"""

    CARD_W = 146
    CARD_H = 150
    GAP = 8
    SPRITE = 72

    def sizeHint(self, _option, _index):
        return QSize(self.CARD_W + self.GAP, self.CARD_H + self.GAP)

    def paint(self, painter, option, index):
        data = index.data(Qt.UserRole) or {}
        rect = QRectF(option.rect).adjusted(0, 0, -self.GAP, -self.GAP)

        hover = bool(option.state & QStyle.State_MouseOver)
        bg = "#f7fafd" if hover else "#ffffff"
        border = "#b9cfe8" if hover else "#e3e8ee"

        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor(border), 1))
        painter.setBrush(QColor(bg))
        painter.drawRect(rect)

        # 第一行：#rank + 名称
        rank = data.get("rank")
        rank_text = ("#%s" % rank) if rank is not None else "—"
        painter.setFont(font(9, bold=True))
        painter.setPen(QColor("#b4690e" if rank is not None and rank <= 3
                              else "#8a8f98"))
        painter.drawText(QRectF(rect.x() + 8, rect.y() + 4, 34, 16),
                         Qt.AlignLeft | Qt.AlignVCenter, rank_text)

        f10 = font(10, bold=True)
        name = QFontMetrics(f10).elidedText(
            str(data.get("name") or "?"), Qt.ElideRight,
            int(rect.width()) - 50)
        painter.setFont(f10)
        painter.setPen(QColor("#1c1f23"))
        painter.drawText(QRectF(rect.x() + 40, rect.y() + 4,
                                rect.width() - 48, 16),
                         Qt.AlignLeft | Qt.AlignVCenter, name)

        # 第二行：立绘 72（居中）
        cx = rect.x() + rect.width() / 2.0
        sprite_y = rect.y() + 24
        path = data.get("sprite_path") or ""
        pm = assets.load_sprite_pixmap(path, self.SPRITE) if path else None
        if pm is not None:
            painter.drawPixmap(int(cx - pm.width() / 2.0), int(sprite_y), pm)
        else:
            painter.setFont(font(16, bold=True))
            painter.setPen(QColor("#c6ccd4"))
            painter.drawText(QRectF(rect.x(), sprite_y, rect.width(),
                                    self.SPRITE), Qt.AlignCenter, "?")

        # 第三行：属性图标（底部居中）
        types = data.get("types") or []
        if types:
            size = 18
            total = len(types) * size + (len(types) - 1) * 4
            x = cx - total / 2.0
            y = rect.y() + rect.height() - 26
            for type_name in types[:2]:
                icon = assets.load_type_pixmap(type_name, size)
                if icon is not None:
                    painter.drawPixmap(int(x), int(y), icon)
                x += size + 4
        painter.restore()


class RosterTab(QWidget):
    def __init__(self, owner, parent=None):
        super().__init__(parent)
        self.owner = owner
        self._rows = {}
        self._selected_id = None
        self._build()
        self.refresh()

    def _build(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(4)

        top = QHBoxLayout()
        top.addWidget(QLabel("搜索（名称 / 中文名 / 编号）"))
        self.kw = QLineEdit()
        self.kw.setFixedWidth(220)
        self.kw.returnPressed.connect(self.refresh)
        top.addWidget(self.kw)
        btn_query = QPushButton("查询")
        btn_query.clicked.connect(self.refresh)
        top.addWidget(btn_query)
        btn_reset = QPushButton("重置")
        btn_reset.clicked.connect(self._reset)
        top.addWidget(btn_reset)
        self.chk_missing = QCheckBox("缺立绘")
        self.chk_missing.stateChanged.connect(lambda _s: self.refresh())
        top.addWidget(self.chk_missing)
        self.chk_shiny = QCheckBox("闪光")
        self.chk_shiny.stateChanged.connect(lambda _s: self.refresh())
        top.addWidget(self.chk_shiny)
        top.addStretch(1)
        self.lbl_count = QLabel("")
        self.lbl_count.setStyleSheet("color:%s; font-size:8pt;" % MUTED)
        top.addWidget(self.lbl_count)
        lay.addLayout(top)

        bar = QHBoxLayout()
        self.btn_add = QPushButton("新增…")
        self.btn_add.clicked.connect(self._add)
        bar.addWidget(self.btn_add)
        self.btn_del = QPushButton("删除")
        self.btn_del.clicked.connect(self._delete)
        bar.addWidget(self.btn_del)
        hint = QLabel("单击选中 · 双击编辑")
        hint.setStyleSheet("color:%s; font-size:8pt;" % MUTED)
        bar.addWidget(hint)
        bar.addStretch(1)
        hint2 = QLabel(REBUILD_HINT)
        hint2.setStyleSheet("color:%s; font-size:8pt;" % WARN)
        bar.addWidget(hint2)
        lay.addLayout(bar)

        # 卡片网格（QListWidget 原生虚拟滚动：只创建/绘制可视项）
        self.view = QListWidget()
        self.view.setViewMode(QListWidget.IconMode)
        self.view.setResizeMode(QListWidget.Adjust)
        self.view.setMovement(QListWidget.Static)
        self.view.setUniformItemSizes(True)
        self.view.setSpacing(0)
        self.view.setGridSize(QSize(_RosterCardDelegate.CARD_W
                                    + _RosterCardDelegate.GAP,
                                    _RosterCardDelegate.CARD_H
                                    + _RosterCardDelegate.GAP))
        self.view.setSelectionMode(QListWidget.SingleSelection)
        self.view.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.view.setStyleSheet(
            "QListWidget { background:#ffffff; border:none; }"
            "QListWidget::item { background:transparent; }")
        self.view.viewport().setAttribute(Qt.WA_Hover, True)
        self.view.setItemDelegate(_RosterCardDelegate(self))
        self.view.itemSelectionChanged.connect(self._on_select)
        self.view.itemDoubleClicked.connect(lambda _i: self._open())
        lay.addWidget(self.view, 1)
        self._update_buttons()

    # ---- 数据 ------------------------------------------------------------
    def refresh(self):
        missing = None
        if self.chk_missing.isChecked():
            missing = "shiny" if self.chk_shiny.isChecked() else "normal"
        try:
            rows = dbadmin.roster_rows(self.kw.text(), missing=missing)
        except Exception as exc:
            QMessageBox.critical(self.parentWidget(), "读取失败", str(exc))
            return
        self.view.clear()
        self._rows = {}
        ordered = []
        for row in rows:
            fid = row.get("form_id")
            if fid:
                self._rows[fid] = row
                ordered.append(row)
        for row in ordered:
            # 立绘路径在刷新时算一次（paint 里不重复做路径探测）
            row["_cache_sprite_path"] = store.sprite_fs_path(
                self._sprite_key(row) or "")
            item = QListWidgetItem()
            item.setData(Qt.UserRole, row)
            item.setToolTip("%s %s" % (row.get("name_zh")
                                       or row.get("name") or "?",
                                       _form_text(row.get("form"))))
            self.view.addItem(item)
        self._selected_id = None
        text = "共 %d 只（含形态）" % len(ordered)
        if self.chk_missing.isChecked():
            text += " · 缺%s立绘" % ("闪光" if self.chk_shiny.isChecked()
                                    else "普通")
        elif self.chk_shiny.isChecked():
            text += " · 闪光立绘"
        self.lbl_count.setText(text)
        self._update_buttons()

    def _sprite_key(self, row):
        if self.chk_shiny.isChecked() and row.get("sprite_shiny"):
            for folder in ("champions_shiny", "champions"):
                key = "sprites/%s/%s" % (folder, row["sprite_shiny"])
                if store.sprite_fs_path(key):
                    return key
        return ("sprites/champions/%s" % row["sprite"]
                if row.get("sprite") else None)

    def _on_select(self):
        items = self.view.selectedItems()
        row = items[0].data(Qt.UserRole) if items else None
        self._selected_id = row.get("form_id") if row else None
        self._update_buttons()

    def _update_buttons(self):
        self.btn_del.setEnabled(self._selected_id is not None)

    def _reset(self):
        self.kw.setText("")
        self.chk_missing.setChecked(False)
        self.chk_shiny.setChecked(False)
        self.refresh()

    def _after_change(self, message):
        try:
            dbadmin.invalidate()
        except Exception:
            pass
        self.refresh()
        self.owner.notify(message)

    # ---- 动作 ------------------------------------------------------------
    def _add(self):
        # 必须 exec/show 才会真正弹出窗口（Qt 的 QDialog 构造后默认隐藏）
        RosterDialog(self, row=None, on_saved=self._after_change).exec()

    def _open(self):
        row = self._rows.get(self._selected_id)
        if row is not None:
            RosterDialog(self, row=row, on_saved=self._after_change).exec()

    def _delete(self):
        row = self._rows.get(self._selected_id)
        if row is None:
            return
        label = " ".join(v for v in (row.get("name_zh") or row.get("name"),
                                     _form_text(row.get("form"))
                                     if row.get("form") else "") if v)
        ret = QMessageBox.question(
            self.parentWidget(), "删除过签记录",
            "确定从名单里删除：\n\n    No.%s  %s\n\n"
            "删除后它不再参与识别（重新生成特征后生效），"
            "已保存的队伍 JSON 不受影响。"
            % (row.get("id") or "----", label))
        if ret != QMessageBox.Yes:
            return
        try:
            dbadmin.delete_roster(row["form_id"])
            dbadmin.sync_manifest()
        except Exception as exc:
            QMessageBox.critical(self.parentWidget(), "删除失败", str(exc))
            return
        self._after_change("已删除 %s" % row["form_id"])


# ---------------------------------------------------------------------------
# 新增 / 编辑单条过签记录
# ---------------------------------------------------------------------------
class RosterDialog(QDialog):
    FIELDS = (
        ("form_id", "form_id（主键）", 16),
        ("id", "编号（图鉴）", 10),
        ("name", "名称（英文根）", 18),
        ("form", "形态 form", 18),
        ("slug", "slug", 20),
        ("type1", "属性1", 10),
        ("type2", "属性2", 10),
        ("form_num", "form_num", 12),
    )

    def __init__(self, parent, row=None, on_saved=None):
        super().__init__(parent)
        self.owner = parent
        self.on_saved = on_saved
        self._original = (row or {}).get("form_id")
        self._search_rows = {}
        self._auto_timer = QTimer(self)
        self._auto_timer.setSingleShot(True)
        self._auto_timer.setInterval(260)
        self._auto_timer.timeout.connect(self._auto_sprite)
        if row is None:
            self._build_search()
        self._build_form(row)
        self._build_buttons()
        self._preview()
        self.setWindowTitle("编辑过签记录" if row else "新增过签记录")
        self.resize(640, 620)

    # ---- 搜索（仅新增） --------------------------------------------------
    def _build_search(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(4)
        hint = QLabel("在 pokemon 表里搜索（名称 / 中文名 / 图鉴编号 / "
                      "form_num）")
        hint.setStyleSheet("color:%s; font-size:8pt;" % MUTED)
        lay.addWidget(hint)

        line = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.returnPressed.connect(self._search)
        line.addWidget(self.search_edit, 1)
        btn_search = QPushButton("搜索")
        btn_search.clicked.connect(self._search)
        line.addWidget(btn_search)
        btn_all = QPushButton("全选")
        btn_all.clicked.connect(self._select_all)
        line.addWidget(btn_all)
        line.addStretch(1)
        lay.addLayout(line)
        tip = QLabel("单击填充表单；Ctrl / Shift 多选后可批量添加。")
        tip.setStyleSheet("color:%s; font-size:8pt;" % MUTED)
        lay.addWidget(tip)

        self.result = QTableWidget(0, 4)
        self.result.setHorizontalHeaderLabels(
            ["英文名", "中文名", "form_num", "属性"])
        self.result.verticalHeader().setVisible(False)
        self.result.setSelectionBehavior(QTableWidget.SelectRows)
        self.result.setSelectionMode(QTableWidget.ExtendedSelection)
        self.result.setEditTriggers(QTableWidget.NoEditTriggers)
        self.result.setMaximumHeight(150)
        self.result.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.Stretch)
        self.result.itemSelectionChanged.connect(self._on_select)
        lay.addWidget(self.result)
        self._search_lay = lay

    def _search(self):
        keyword = self.search_edit.text().strip()
        if not keyword:
            return
        try:
            rows = dbadmin.search_pokemon(keyword)
        except Exception as exc:
            QMessageBox.critical(self, "搜索失败", str(exc))
            return
        self.result.setRowCount(0)
        self._search_rows = {}
        for r, row in enumerate(rows):
            types = " / ".join(str(t) for t in
                               (row.get("type1"), row.get("type2")) if t)
            values = (row.get("name") or "",
                      row.get("base_zh") or row.get("name_sch") or "",
                      str(row.get("form_num") or ""), types)
            self.result.insertRow(r)
            for c, text in enumerate(values):
                cell = QTableWidgetItem(text)
                cell.setData(Qt.UserRole, r)
                self.result.setItem(r, c, cell)
            self._search_rows[r] = row
        self._update_batch_btn()
        if not rows:
            QMessageBox.information(self, "没有结果",
                                    "没有匹配「%s」的宝可梦" % keyword)

    def _on_select(self):
        self._update_batch_btn()
        rows = set()
        for cell in self.result.selectedItems():
            rows.add(cell.row())
        if len(rows) == 1:
            self._pick(rows.pop())

    def _update_batch_btn(self):
        if self._btn_batch is not None:
            self._btn_batch.setText("批量添加选中（%d）"
                                    % len(self.result.selectionModel()
                                           .selectedRows()))

    def _select_all(self):
        self.result.selectAll()
        self._on_select()

    def _pick(self, row_index):
        row = self._search_rows.get(row_index)
        if not row:
            return
        try:
            data = dbadmin.roster_defaults(row)
        except Exception as exc:
            QMessageBox.critical(self, "生成默认数据失败", str(exc))
            return
        for key, edit in self.vars.items():
            edit.setText(str(data.get(key) or ""))
        self.sprite = data.get("sprite") or ""
        self.sprite_shiny = data.get("sprite_shiny") or ""
        self._update_sprite_label()
        self._preview()

    # ---- 表单 ------------------------------------------------------------
    def _build_form(self, row):
        if not hasattr(self, "_search_lay"):
            lay = QVBoxLayout(self)
            lay.setContentsMargins(12, 10, 12, 10)
            lay.setSpacing(4)
            self._search_lay = lay
        lay = self._search_lay

        self.vars = {}
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)
        for i, (key, label, width) in enumerate(self.FIELDS):
            cell = QWidget()
            cl = QHBoxLayout(cell)
            cl.setContentsMargins(0, 0, 0, 0)
            cl.setSpacing(4)
            lbl = QLabel(label)
            lbl.setStyleSheet("color:%s; font-size:8pt;" % MUTED)
            lbl.setFixedWidth(110)
            cl.addWidget(lbl)
            edit = QLineEdit("" if row is None else str(row.get(key) or ""))
            edit.setFixedWidth(max(80, 14 + width * 7))
            cl.addWidget(edit)
            grid.addWidget(cell, i % 4, i // 4)
            self.vars[key] = edit
            if key in ("id", "form", "name"):
                edit.textChanged.connect(
                    lambda *_a: self._auto_timer.start())
        lay.addLayout(grid)

        self.sprite = (row or {}).get("sprite") or ""
        self.sprite_shiny = (row or {}).get("sprite_shiny") or ""
        self.lbl_sprite = QLabel("")
        self.lbl_sprite.setStyleSheet("color:%s; font-size:8pt;" % MUTED)
        lay.addWidget(self.lbl_sprite)
        self._update_sprite_label()

        prev = QHBoxLayout()
        self.lbl_preview = QLabel("无立绘")
        self.lbl_preview.setStyleSheet("color:%s; font-size:8pt;" % MUTED)
        prev.addWidget(self.lbl_preview)
        btn_regen = QPushButton("重新生成立绘")
        btn_regen.clicked.connect(self._auto_sprite)
        prev.addWidget(btn_regen)
        tip = QLabel("立绘 / 闪光立绘按「编号 + 形态」自动生成，无需填写")
        tip.setStyleSheet("color:%s; font-size:8pt;" % MUTED)
        prev.addWidget(tip)
        prev.addStretch(1)
        lay.addLayout(prev)
        lay.addStretch(1)
        self._btn_batch = None
        self.lbl_status = None

    def _build_buttons(self):
        bar = QHBoxLayout()
        if self._original is None:
            self._btn_batch = QPushButton("批量添加选中（0）")
            self._btn_batch.clicked.connect(self._batch_add)
            bar.addWidget(self._btn_batch)
            self.lbl_status = QLabel("")
            self.lbl_status.setStyleSheet("color:%s; font-size:8pt;" % GREEN)
            bar.addWidget(self.lbl_status)
        bar.addStretch(1)
        btn_save = QPushButton("保存")
        btn_save.clicked.connect(self._save)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        bar.addWidget(btn_save)
        bar.addWidget(btn_cancel)
        self._search_lay.addLayout(bar)

    def _preview(self):
        name = (self.sprite or "").strip()
        path = (store.sprite_fs_path("sprites/champions/" + name)
                if name else None)
        pm = assets.load_sprite_pixmap(path, 56) if path else None
        if pm is not None:
            self.lbl_preview.setPixmap(pm)
            self.lbl_preview.setText("")
        else:
            self.lbl_preview.clear()
            self.lbl_preview.setText("无立绘（文件不存在）")

    def _update_sprite_label(self):
        self.lbl_sprite.setText(
            "立绘：%s    闪光：%s"
            % (self.sprite.strip() or "（未找到）",
               self.sprite_shiny.strip() or "（无）"))

    def _auto_sprite(self):
        raw = self.vars["id"].text().strip()
        dex = raw.zfill(4) if raw.isdigit() else ""
        if not dex:
            return
        sprite, shiny = dbadmin.guess_sprites(
            dex, self.vars["name"].text().strip(),
            self.vars["form"].text().strip() or None)
        self.sprite = sprite
        self.sprite_shiny = shiny
        self._update_sprite_label()
        self._preview()

    # ---- 保存 ------------------------------------------------------------
    def _save(self):
        entry = {key: edit.text().strip() for key, edit in self.vars.items()}
        if not entry["form_id"]:
            QMessageBox.information(self, "缺少 form_id",
                                    "form_id 是主键，不能为空")
            return
        if entry["id"].isdigit() and len(entry["id"]) < 4:
            entry["id"] = entry["id"].zfill(4)
        entry["slug"] = (entry["slug"] or "").lower()
        entry["type1"] = (entry["type1"] or "").lower()
        entry["type2"] = (entry["type2"] or "").lower()
        entry["sprite"] = self.sprite.strip()
        entry["sprite_shiny"] = self.sprite_shiny.strip()
        try:
            added = dbadmin.save_roster(entry,
                                        original_form_id=self._original)
            dbadmin.sync_manifest()
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", str(exc))
            return
        self.accept()
        if self.on_saved:
            self.on_saved(("已新增 %s" if added else "已修改 %s")
                          % entry["form_id"])

    def _batch_add(self):
        rows = set(cell.row() for cell in self.result.selectedItems())
        picked = [self._search_rows[i] for i in rows if i in self._search_rows]
        if not picked:
            QMessageBox.information(
                self, "没有选中",
                "先在上方搜索结果里选中要添加的宝可梦（可多选）")
            return
        added = skipped = 0
        errors = []
        for row in picked:
            try:
                dbadmin.save_roster(dbadmin.roster_defaults(row))
                added += 1
            except ValueError:
                skipped += 1
            except Exception as exc:
                errors.append("%s：%s" % (row.get("name") or "?", exc))
        if added:
            try:
                dbadmin.sync_manifest()
            except Exception:
                pass
            self.result.clearSelection()
            if self.on_saved:
                self.on_saved("批量新增 %d 只（跳过已存在 %d 只）"
                              % (added, skipped))
        text = "已新增 %d 只，跳过已存在 %d 只" % (added, skipped)
        if errors:
            text += "，失败 %d 条" % len(errors)
        if self.lbl_status is not None:
            self.lbl_status.setText(text)
            self.lbl_status.setStyleSheet(
                "color:%s; font-size:8pt;"
                % (WARN if (errors or not added) else GREEN))
        if errors:
            QMessageBox.warning(self, "部分失败",
                                "%s\n\n%s" % (text, "\n".join(errors[:5])))


# ---------------------------------------------------------------------------
# 道具过签
# ---------------------------------------------------------------------------
class ItemsTab(QWidget):
    COLUMNS = (("id", "ID"), ("name", "中文名"), ("name_e", "英文名"),
               ("name_j", "日文名"), ("status", "过签"), ("desc", "说明"))
    STATUS_ZH = {"": "全部", "Y": "已过签", "N": "未过签"}

    def __init__(self, owner, parent=None):
        super().__init__(parent)
        self.owner = owner
        self._rows = {}
        self._build()
        self.refresh()

    def _build(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(4)

        top = QHBoxLayout()
        top.addWidget(QLabel("关键字"))
        self.kw = QLineEdit()
        self.kw.setFixedWidth(200)
        self.kw.returnPressed.connect(self.refresh)
        top.addWidget(self.kw)
        top.addWidget(QLabel("状态"))
        self.status = QComboBox()
        self.status.addItems([self.STATUS_ZH[""], self.STATUS_ZH["Y"],
                              self.STATUS_ZH["N"]])
        self.status.currentIndexChanged.connect(lambda _i: self.refresh())
        top.addWidget(self.status)
        btn_q = QPushButton("查询")
        btn_q.clicked.connect(self.refresh)
        top.addWidget(btn_q)
        btn_reset = QPushButton("重置")
        btn_reset.clicked.connect(self._reset)
        top.addWidget(btn_reset)
        top.addStretch(1)
        self.lbl_count = QLabel("")
        self.lbl_count.setStyleSheet("color:%s; font-size:8pt;" % MUTED)
        top.addWidget(self.lbl_count)
        lay.addLayout(top)

        bar = QHBoxLayout()
        btn_y = QPushButton("设为已过签")
        btn_y.clicked.connect(lambda: self._apply("Y"))
        bar.addWidget(btn_y)
        btn_n = QPushButton("设为未过签")
        btn_n.clicked.connect(lambda: self._apply("N"))
        bar.addWidget(btn_n)
        btn_all = QPushButton("全选当前")
        btn_all.clicked.connect(self.table_select_all)
        bar.addWidget(btn_all)
        tip = QLabel("可按住 Ctrl / Shift 多选；双击一行切换过签状态。")
        tip.setStyleSheet("color:%s; font-size:8pt;" % MUTED)
        bar.addWidget(tip)
        bar.addStretch(1)
        lay.addLayout(bar)

        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels([c[1] for c in self.COLUMNS])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.ExtendedSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        header = self.table.horizontalHeader()
        for i, (key, _text) in enumerate(self.COLUMNS):
            header.setSectionResizeMode(
                i, QHeaderView.Stretch if key == "desc"
                else QHeaderView.ResizeToContents)
        self.table.doubleClicked.connect(self._toggle)
        lay.addWidget(self.table, 1)

    def table_select_all(self):
        self.table.selectAll()

    def _status_code(self):
        idx = self.status.currentIndex()
        return {0: "", 1: "Y", 2: "N"}.get(idx, "")

    def refresh(self):
        try:
            rows = dbadmin.items_rows(self.kw.text(), self._status_code())
            counts = dbadmin.item_counts()
        except Exception as exc:
            QMessageBox.critical(self.parentWidget(), "读取失败", str(exc))
            return
        self.table.setRowCount(0)
        self._rows = {}
        for r, row in enumerate(rows):
            flag = "Y" if row.get("in_champions") == "Y" else "N"
            values = (row.get("id"), row.get("name") or "",
                      row.get("name_e") or "", row.get("name_j") or "",
                      "✔" if flag == "Y" else "—", row.get("desc") or "")
            self.table.insertRow(r)
            for c, text in enumerate(values):
                cell = QTableWidgetItem(str(text) if text is not None else "")
                cell.setData(Qt.UserRole, row.get("id"))
                if flag == "Y":
                    cell.setForeground(Qt.darkGreen)
                else:
                    cell.setForeground(Qt.gray)
                self.table.setItem(r, c, cell)
            self._rows[r] = row
        self.lbl_count.setText("共 %d 条（已过签 %d / 未过签 %d）"
                               % (len(rows), counts.get("Y", 0),
                                  counts.get("N", 0)))

    def _reset(self):
        self.kw.setText("")
        self.status.setCurrentIndex(0)
        self.refresh()

    def _after_change(self, message):
        try:
            dbadmin.invalidate()
        except Exception:
            pass
        self.refresh()
        self.owner.notify(message)

    def _apply(self, status):
        ids = set()
        for cell in self.table.selectedItems():
            row = self._rows.get(cell.row())
            if row:
                ids.add(row.get("id"))
        if not ids:
            QMessageBox.information(self.parentWidget(), "没有选中",
                                    "先在列表里选中要修改的道具（可多选）")
            return
        try:
            n = dbadmin.set_items_champions(list(ids), status)
            dbadmin.sync_manifest()
        except Exception as exc:
            QMessageBox.critical(self.parentWidget(), "修改失败", str(exc))
            return
        self._after_change("道具签证：%d 件 → %s"
                           % (n, "已过签" if status == "Y" else "未过签"))

    def _toggle(self, index):
        row = self._rows.get(index.row())
        if not row:
            return
        status = "N" if row.get("in_champions") == "Y" else "Y"
        try:
            dbadmin.set_items_champions([row.get("id")], status)
            dbadmin.sync_manifest()
        except Exception as exc:
            QMessageBox.critical(self.parentWidget(), "修改失败", str(exc))
            return
        self._after_change("「%s」→ %s"
                           % (row.get("name") or row.get("name_e") or "",
                              "已过签" if status == "Y" else "未过签"))


# ---------------------------------------------------------------------------
# 使用率数据
# ---------------------------------------------------------------------------
class UsageTab(QWidget):
    def __init__(self, owner, parent=None):
        super().__init__(parent)
        self.owner = owner
        self.raw_dir = usage_fetch.DEFAULT_RAW_DIR
        self._q = queue.Queue()
        self._cancel = threading.Event()
        self._running = False
        self._closing = False
        self._thread = None
        self._seasons = []
        self._roster_map = {}
        self._items = []
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._poll)
        self._build()
        self.refresh_cards()

    # ---- 界面 ------------------------------------------------------------
    def _build(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(4)

        top = QHBoxLayout()
        top.addWidget(QLabel("赛季"))
        self.cb_season = QComboBox()
        self.cb_season.setEditable(True)
        self.cb_season.setFixedWidth(110)
        self.cb_season.currentIndexChanged.connect(
            lambda _i: self.refresh_cards())
        top.addWidget(self.cb_season)
        top.addWidget(QLabel("模式"))
        self.cb_format = QComboBox()
        self.cb_format.addItems(["双打", "单打"])
        self.cb_format.currentIndexChanged.connect(
            lambda _i: self.refresh_cards())
        top.addWidget(self.cb_format)
        top.addWidget(QLabel("名称/编号"))
        self.search_edit = QLineEdit()
        self.search_edit.setFixedWidth(120)
        self.search_edit.returnPressed.connect(self.refresh_cards)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(200)
        self._search_timer.timeout.connect(self.refresh_cards)
        self.search_edit.textChanged.connect(
            lambda _t: self._search_timer.start())
        top.addWidget(self.search_edit)
        btn_q = QPushButton("查询")
        btn_q.clicked.connect(self.refresh_cards)
        top.addWidget(btn_q)
        top.addStretch(1)
        self.lbl_progress = QLabel("")
        top.addWidget(self.lbl_progress)
        self.btn_rank = QPushButton("只更新排名")
        self.btn_rank.clicked.connect(self._start_update_rank)
        top.addWidget(self.btn_rank)
        self.btn_update = QPushButton("更新赛季数据")
        self.btn_update.clicked.connect(self._start_update_season)
        top.addWidget(self.btn_update)
        self.btn_refresh_all = QPushButton("重新爬取数据")
        self.btn_refresh_all.clicked.connect(self._start_refresh_all)
        top.addWidget(self.btn_refresh_all)
        self.btn_stop = QPushButton("停止")
        self.btn_stop.clicked.connect(self._stop)
        self.btn_stop.setEnabled(False)
        top.addWidget(self.btn_stop)
        lay.addLayout(top)

        row2 = QHBoxLayout()
        self.lbl_cache = QLabel("")
        self.lbl_cache.setStyleSheet("color:%s; font-size:8pt;" % MUTED)
        row2.addWidget(self.lbl_cache, 1)
        self.lbl_count = QLabel("")
        self.lbl_count.setStyleSheet("font-size:8pt;")
        row2.addWidget(self.lbl_count)
        lay.addLayout(row2)
        self.lbl_status = QLabel("就绪")
        self.lbl_status.setStyleSheet("color:%s; font-size:8pt;" % MUTED)
        lay.addWidget(self.lbl_status)

        # 卡片网格（与签证同风格：原生虚拟滚动，只绘制可视项）
        self.view = QListWidget()
        self.view.setViewMode(QListWidget.IconMode)
        self.view.setResizeMode(QListWidget.Adjust)
        self.view.setMovement(QListWidget.Static)
        self.view.setUniformItemSizes(True)
        self.view.setSpacing(0)
        self.view.setGridSize(QSize(_UsageCardDelegate.CARD_W
                                    + _UsageCardDelegate.GAP,
                                    _UsageCardDelegate.CARD_H
                                    + _UsageCardDelegate.GAP))
        self.view.setSelectionMode(QListWidget.NoSelection)
        self.view.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.view.setStyleSheet(
            "QListWidget { background:#ffffff; border:none; }"
            "QListWidget::item { background:transparent; }")
        self.view.viewport().setAttribute(Qt.WA_Hover, True)
        self.view.setItemDelegate(_UsageCardDelegate(self))
        lay.addWidget(self.view, 1)

        self.txt = QTextEdit()
        self.txt.setReadOnly(True)
        self.txt.setFixedHeight(80)
        self.txt.setStyleSheet("background:#ffffff; font-size:8pt;")
        lay.addWidget(self.txt)

    # ---- 卡片数据 --------------------------------------------------------
    @staticmethod
    def _season_sort_key(season):
        prefix, _, number = (season or "").partition("-")
        try:
            return (prefix, int(number))
        except ValueError:
            return (season or "", -1)

    def _matches_query(self, item, query):
        q = (query or "").strip().lower()
        if not q:
            return True
        for key in ("name_zh", "name_en", "name_ja", "slug"):
            if q in (item.get(key) or "").lower():
                return True
        number = q[1:] if q.startswith("#") else q
        if number.isdigit():
            dex = item.get("dex_no")
            if dex is None:
                dex = self._roster_for(item.get("slug")).get("id")
            if dex is not None:
                if number.lstrip("0") == str(dex).strip().lstrip("0"):
                    return True
        return False

    def refresh_cards(self):
        season = self.cb_season.currentText().strip()
        fmt = "single" if self.cb_format.currentText() == "单打" else "double"
        search = self.search_edit.text().strip()
        try:
            usage_db = pokedb.get_usage_db()
            if not self._seasons:
                seasons = list(usage_db.get_seasons())
                if usage_fetch.DEFAULT_SEASON not in seasons:
                    seasons.append(usage_fetch.DEFAULT_SEASON)
                seasons.sort(key=self._season_sort_key, reverse=True)
                self._seasons = seasons
                self.cb_season.blockSignals(True)
                self.cb_season.clear()
                self.cb_season.addItems(self._seasons)
                self.cb_season.blockSignals(False)
            if not season:
                season = (self._seasons[0] if self._seasons
                          else usage_db.default_season())
                self.cb_season.setCurrentText(season)
            data = usage_db.get_all(season, fmt)
            self._roster_map = {row["slug"]: row
                                for row in pokedb.get_roster_db().get_all()}
        except Exception as exc:
            QMessageBox.critical(self.parentWidget(), "读取失败", str(exc))
            return

        items = list(data.values())
        if search:
            items = [it for it in items if self._matches_query(it, search)]
        self._items = sorted(
            items, key=lambda it: (it.get("rank") is None,
                                   it.get("rank") or 99999))
        if search:
            self.lbl_count.setText("筛选 %d / %d 只 · %s · %s"
                                   % (len(self._items), len(data), season,
                                      self.cb_format.currentText()))
        else:
            self.lbl_count.setText("共 %d 只 · %s · %s"
                                   % (len(self._items), season,
                                      self.cb_format.currentText()))

        self.view.clear()
        for item in self._items:
            roster = self._roster_for(item.get("slug"))
            name = (item.get("name_zh") or item.get("name_en")
                    or item.get("name_ja") or item.get("slug") or "")
            data = {
                "rank": item.get("rank"),
                "name": name,
                "types": list(roster.get("types") or []),
                "sprite_path": self._sprite_path(roster),
                "dex": roster.get("id") or item.get("dex_no"),
            }
            cell = QListWidgetItem()
            cell.setData(Qt.UserRole, data)
            cell.setToolTip("%s %s"
                            % (("#%s" % data["rank"])
                               if data["rank"] is not None else "",
                               name))
            self.view.addItem(cell)
        self.refresh_cache_summary()

    # 使用率 slug 与 roster slug 不一致的形态（对齐 Tk 版）
    _SLUG_ALIASES = {
        "toxtricity": "toxtricity-amped",
        "squawkabilly": "squawkabilly-green-plumage",
        "tauros-paldea-blaze": "tauros-paldea-blaze-breed",
        "tauros-paldea-aqua": "tauros-paldea-aqua-breed",
        "gourgeist-small": "gourgeist-small-variety",
        "gourgeist-large": "gourgeist-large-variety",
        "gourgeist-super": "gourgeist-jumbo-variety",
        "mr-rime": "mr. rime",
    }
    _SPRITE_OVERRIDES = {
        "meowstic-female": {
            "sprite": "Menu CP 0678-Female.png",
            "types": ["psychic"],
        },
        "tauros-paldea-combat": {
            "sprite": "Menu CP 0128-Paldea Combat.png",
            "types": ["fighting"],
        },
    }

    def _roster_for(self, slug):
        if not slug:
            return {}
        roster = self._roster_map.get(slug)
        if roster:
            return roster
        override = self._SPRITE_OVERRIDES.get(slug)
        if override:
            return override
        alias = self._SLUG_ALIASES.get(slug)
        return self._roster_map.get(alias) or {}

    @staticmethod
    def _sprite_path(roster):
        name = roster.get("sprite") or ""
        if name.startswith("sprites/"):
            key = name
        elif name:
            key = "sprites/champions/%s" % name
        else:
            return None
        return store.sprite_fs_path(key)

    def refresh_cache_summary(self):
        try:
            summary = usage_fetch.cache_summary(self.raw_dir)
            latest = summary.get("latest") or {}
            latest_text = ("%s/%s" % (latest.get("season"),
                                      latest.get("format"))
                           if latest.get("season") else "—")
            self.lbl_cache.setText(
                "原始缓存：排名列表 %d · 宝可梦 %d · 最新 %s · %.1f MB"
                % (summary["list_count"], summary["pokemon_count"],
                   latest_text, summary["size"] / 1024.0 / 1024.0))
        except Exception as exc:
            self.lbl_cache.setText("原始缓存读取失败：%s" % exc)

    # ---- 抓取 ------------------------------------------------------------
    def _start_update_rank(self):
        season = self.cb_season.currentText().strip()
        if not season:
            QMessageBox.information(self.parentWidget(), "提示", "先选择赛季")
            return
        if self._running:
            return
        self._begin("只更新 %s 的排名（不抓取详情）" % season,
                    "更新排名…")
        self._thread = threading.Thread(target=self._worker_rank,
                                        args=(season,), daemon=True)
        self._thread.start()

    def _worker_rank(self, season):
        formats = ("double", "single")
        ok_formats = []
        failed = []
        for i, fmt in enumerate(formats, 1):
            if self._cancel.is_set():
                self._q.put(("finished", {"rc": 2}))
                return
            label = "双打" if fmt == "double" else "单打"
            self._q.put(("phase",
                         {"text": "抓取 %s/%s 排名…" % (season, label)}))
            self._q.put(("count", {"done": i - 1, "total": len(formats)}))
            ranking = usage_fetch.fetch_ranking_list(
                self.raw_dir, fmt, season, force=True, progress=self._enqueue)
            if ranking:
                ok_formats.append(fmt)
            else:
                failed.append(label)
            self._q.put(("count", {"done": i, "total": len(formats)}))
        if not ok_formats:
            self._q.put(("error", {"message": "排名列表抓取失败"}))
            self._q.put(("finished", {"rc": 1}))
            return
        self._q.put(("phase", {"text": "应用排名到数据库…"}))
        try:
            usage_db_build.apply_ranking_to_db(
                raw_dir=self.raw_dir, seasons={season},
                formats=set(ok_formats), progress=self._build_progress)
            pokedb.reset_caches()
        except Exception as exc:
            self._q.put(("error", {"message": str(exc)}))
            self._q.put(("finished", {"rc": 1}))
            return
        warning = ("以下排名抓取失败：%s" % "、".join(failed)) if failed else ""
        self._q.put(("finished", {"rc": 0, "warning": warning}))

    def _start_update_season(self):
        season = self.cb_season.currentText().strip()
        if not season:
            QMessageBox.information(self.parentWidget(), "提示", "先选择赛季")
            return
        if self._running:
            return
        self._begin("更新赛季 %s：从 data/usage_raw 缓存重建单打/双打" % season,
                    "检查本地缓存…")
        self._thread = threading.Thread(target=self._worker_rebuild,
                                        args=(season,), daemon=True)
        self._thread.start()

    def _worker_rebuild(self, season):
        missing = []
        for fmt in ("single", "double"):
            if not usage_fetch.cached_ranking(self.raw_dir, season, fmt):
                missing.append(fmt)
        if missing:
            labels = "、".join("双打" if f == "double" else "单打"
                              for f in missing)
            self._q.put(("error", {
                "message": "本地缓存缺少 %s 的%s排名列表，"
                           "请先点『重新爬取数据』" % (season, labels)}))
            self._q.put(("finished", {"rc": 1}))
            return
        self._q.put(("phase", {"text": "从缓存重建 %s 单打/双打…" % season}))
        try:
            result = usage_db_build.build_usage_db(
                raw_dir=self.raw_dir, seasons={season},
                formats={"single", "double"}, progress=self._build_progress)
            if not result.get("variants"):
                raise RuntimeError("缓存中没有 %s 的详情数据，"
                                   "请先点『重新爬取数据』" % season)
            pokedb.reset_caches()
        except Exception as exc:
            self._q.put(("error", {"message": str(exc)}))
            self._q.put(("finished", {"rc": 1}))
            return
        self._q.put(("finished", {"rc": 0}))

    def _start_refresh_all(self):
        season = self.cb_season.currentText().strip()
        if not season:
            QMessageBox.information(self.parentWidget(), "提示", "先选择赛季")
            return
        if self._running:
            return
        self._begin("重新爬取 %s" % season, "准备抓取…")
        self._thread = threading.Thread(target=self._worker_crawl,
                                        args=([season],), daemon=True)
        self._thread.start()

    def _worker_crawl(self, seasons):
        force_done = set()
        ok_seasons = set()
        failed = []
        for season in seasons:
            season_ok = True
            for fmt in ("double", "single"):
                if self._cancel.is_set():
                    self._q.put(("finished", {"rc": 2}))
                    return
                label = "双打" if fmt == "double" else "单打"
                self._q.put(("phase", {
                    "text": "抓取 %s/%s 排名与详情…" % (season, label)}))
                rc = usage_fetch.run(
                    season, fmt, raw_dir=self.raw_dir, force=True,
                    progress=self._enqueue, should_stop=self._cancel.is_set,
                    force_done=force_done)
                if rc == 2:
                    self._q.put(("finished", {"rc": 2}))
                    return
                if rc != 0:
                    season_ok = False
                    failed.append("%s/%s" % (season, label))
            if season_ok:
                ok_seasons.add(season)
        if not ok_seasons:
            self._q.put(("error", {"message": "没有成功抓取的赛季"}))
            self._q.put(("finished", {"rc": 1}))
            return
        if self._cancel.is_set():
            self._q.put(("finished", {"rc": 2}))
            return
        self._q.put(("phase", {
            "text": "重建数据库（%d 个赛季）…" % len(ok_seasons)}))
        try:
            result = usage_db_build.build_usage_db(
                raw_dir=self.raw_dir, seasons=ok_seasons,
                formats={"single", "double"}, progress=self._build_progress)
            if not result.get("variants"):
                raise RuntimeError("抓取完成但没有可写入的详情数据")
            pokedb.reset_caches()
        except Exception as exc:
            self._q.put(("error", {"message": str(exc)}))
            self._q.put(("finished", {"rc": 1}))
            return
        warning = ("以下抓取失败：%s" % ", ".join(failed)) if failed else ""
        self._q.put(("finished", {"rc": 0, "warning": warning}))

    def _enqueue(self, event, data):
        self._q.put((event, data))

    def _build_progress(self, text, done=None, total=None):
        self._q.put(("log", {"text": text}))
        self._q.put(("phase", {"text": text}))
        if done is not None and total:
            self._q.put(("count", {"done": done, "total": total}))

    def _begin(self, log_text, status):
        self._cancel.clear()
        self._running = True
        self._set_buttons(False)
        self.txt.clear()
        self._append_log(log_text)
        self.lbl_progress.setText("")
        self.lbl_status.setText(status)
        self._timer.start()

    def _set_buttons(self, enabled):
        for b in (self.btn_rank, self.btn_update, self.btn_refresh_all):
            b.setEnabled(enabled)
        self.btn_stop.setEnabled(not enabled)

    def _stop(self):
        if not self._running:
            return
        self._cancel.set()
        self.btn_stop.setEnabled(False)
        self.lbl_status.setText("正在停止（等当前请求结束）…")
        self._append_log("已请求停止，等当前请求结束…")

    def _poll(self):
        while True:
            try:
                event, data = self._q.get_nowait()
            except queue.Empty:
                break
            self._handle_event(event, data)
        if not self._running:
            self._timer.stop()

    def _handle_event(self, event, data):
        if event == "log":
            self._append_log(data.get("text", ""))
        elif event == "phase":
            self.lbl_status.setText(data.get("text", ""))
        elif event == "count":
            done = int(data.get("done") or 0)
            total = int(data.get("total") or 0)
            self.lbl_progress.setText("%d/%d" % (done, total))
        elif event == "item":
            index = int(data.get("index") or 0)
            total = max(1, int(data.get("total") or 0))
            self.lbl_progress.setText("%d/%d" % (index, total))
            tag = ("#%s" % data["rank"]) if data.get("rank") is not None \
                else "-"
            self._append_log("[%d/%d] %s (%s) ... %s"
                             % (index, total, data.get("slug", ""), tag,
                                data.get("status", "")))
        elif event == "done":
            stats = data.get("stats") or {}
            self._append_log("完成: 缓存=%d 下载=%d 404=%d 失败=%d"
                             % (stats.get("cached", 0),
                                stats.get("fetched", 0),
                                stats.get("missing", 0),
                                stats.get("failed", 0)))
        elif event == "error":
            self._append_log("错误: %s" % data.get("message", ""))
        elif event == "finished":
            self._finish(int(data.get("rc") or 0),
                         data.get("warning") or "")

    def _finish(self, rc, warning=""):
        self._running = False
        self._set_buttons(True)
        if rc == 0:
            self.lbl_status.setText("完成")
        elif rc == 2:
            self.lbl_status.setText("已停止")
        else:
            self.lbl_status.setText("失败（见下方日志）")
        if warning:
            self._append_log(warning)
            if rc == 0:
                self.lbl_status.setText("完成（部分失败）")
        self._seasons = []
        self.cb_season.blockSignals(True)
        self.cb_season.clear()
        self.cb_season.blockSignals(False)
        self.refresh_cards()

    def _append_log(self, text):
        if not text:
            return
        self.txt.append(text)

    def shutdown(self):
        self._closing = True
        self._cancel.set()
        if self._timer.isActive():
            self._timer.stop()
