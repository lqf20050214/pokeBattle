"""我方队伍识别区域配置（嵌入 ROI 编辑器的第三个 tab，Qt 版）。

配置结构与 PokePilot `config/card_layout.json` 完全一致��
    layout / regions / text_regions / bg_colors_multi
拖拽画布 = 重设第 1 张卡片（左上角）；其余细节用数值输入框微调。
"""
import copy
import json
import os
import threading

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QButtonGroup, QGridLayout, QHBoxLayout, QLabel,
                               QLineEdit, QMessageBox, QPushButton,
                               QRadioButton, QScrollArea, QTextEdit,
                               QVBoxLayout, QWidget)

from ..team import assets, my_team

KIND_COLORS = {
    "card": "#00d0ff",
    "sprite": "#7CFC9A",
    "sex": "#f78fb3",
    "type1": "#ffd166",
    "type2": "#ff9f43",
    "text": "#c792ea",
    "number": "#8fd6ff",
}


def _set_path(root, key, value):
    parts = key.split(".")
    cur = root
    for part in parts[:-1]:
        if isinstance(cur, list):
            cur = cur[int(part)]
        else:
            cur = cur.setdefault(part, {})
    last = parts[-1]
    if isinstance(cur, list):
        cur[int(last)] = value
    else:
        cur[last] = value


def _get_path(root, key):
    cur = root
    for part in key.split("."):
        if isinstance(cur, list):
            cur = cur[int(part)]
        else:
            cur = cur[part]
    return cur


class CardLayoutTab(QWidget):
    def __init__(self, editor, parent=None, path=None):
        super().__init__(parent)
        self.editor = editor
        self.path = path or assets.resource_path(assets.LAYOUT_FILE)
        self.raw = self._load_raw()
        self.cfg = my_team._normalize_config(copy.deepcopy(self.raw))
        self.vars = {}
        self._busy = False
        self._result = None
        self._build()

    # ---- 数据 ------------------------------------------------------------
    def _load_raw(self):
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            return {}

    def _mk_var(self, key, value):
        edit = QLineEdit(str(value))
        edit.setFixedWidth(62)
        edit.editingFinished.connect(self.editor._redraw)
        self.vars[key] = edit
        return edit

    def _field(self, grid, row, col, label, key, value, width=6):
        if label:
            lbl = QLabel(label)
            lbl.setStyleSheet("color:#6b7280; font-size:8pt;")
            grid.addWidget(lbl, row, col * 2, Qt.AlignRight)
        edit = self._mk_var(key, value)
        edit.setFixedWidth(max(46, 14 + width * 7))
        grid.addWidget(edit, row, col * 2 + 1)
        return edit

    def _section(self, title):
        wrap = QWidget()
        box = QVBoxLayout(wrap)
        box.setContentsMargins(0, 0, 0, 8)
        lbl = QLabel(title)
        lbl.setStyleSheet("font-weight:bold; font-size:9pt;")
        box.addWidget(lbl)
        grid = QGridLayout()
        grid.setHorizontalSpacing(4)
        grid.setVerticalSpacing(2)
        box.addLayout(grid)
        return wrap, grid

    # ---- 界面 ------------------------------------------------------------
    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(4)

        hint = QLabel("拖拽画布 = 重设第 1 张卡片；其余细节用下面的数值微调")
        hint.setStyleSheet("color:#777; font-size:8pt;")
        hint.setWordWrap(True)
        outer.addWidget(hint)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QWidget()
        vbox = QVBoxLayout(inner)
        vbox.setContentsMargins(2, 2, 2, 2)
        vbox.setSpacing(2)

        layout = self.cfg.get("layout") or {}
        sec, grid = self._section("卡片网格（相对 1920×1080 的固定像素）")
        self._field(grid, 0, 0, "top_x", "layout.top_x", layout.get("top_x", 0))
        self._field(grid, 0, 2, "top_y", "layout.top_y", layout.get("top_y", 0))
        self._field(grid, 0, 4, "w", "layout.rect_w", layout.get("rect_w", 0))
        self._field(grid, 0, 6, "h", "layout.rect_h", layout.get("rect_h", 0))
        self._field(grid, 1, 0, "横间距", "layout.horizontal_gap",
                    layout.get("horizontal_gap", 0))
        self._field(grid, 1, 2, "竖间距", "layout.vertical_gap",
                    layout.get("vertical_gap", 0))
        self._field(grid, 1, 4, "缩放x", "layout.scale.x",
                    (layout.get("scale") or {}).get("x", 1.0))
        self._field(grid, 1, 6, "缩放y", "layout.scale.y",
                    (layout.get("scale") or {}).get("y", 1.0))
        vbox.addWidget(sec)

        regions = self.cfg.get("regions") or {}
        sec, grid = self._section("卡片内：头像 / 性别 / 属性图标（x / y / w / h）")
        for r, (key, label) in enumerate((("sprite", "头像"), ("sex", "性别"),
                                          ("type1", "属性1"),
                                          ("type2", "属性2"))):
            item = regions.get(key) or {}
            self._field(grid, r, 0, label, "regions.%s.x" % key,
                        item.get("x", 0))
            self._field(grid, r, 1, "y", "regions.%s.y" % key, item.get("y", 0))
            self._field(grid, r, 2, "w", "regions.%s.w" % key, item.get("w", 1))
            self._field(grid, r, 3, "h", "regions.%s.h" % key, item.get("h", 1))
        vbox.addWidget(sec)

        text = self.cfg.get("text_regions") or {}
        sec, grid = self._section("文字区域：昵称 / 特性 / 道具 / 4 招式")
        rows = [("nickname", "昵称"), ("ability", "特性"), ("held_item", "道具")]
        for i, (key, label) in enumerate(rows):
            item = text.get(key) or {}
            self._field(grid, i, 0, label, "text_regions.%s.x" % key,
                        item.get("x", 0))
            self._field(grid, i, 1, "y", "text_regions.%s.y" % key,
                        item.get("y", 0))
            self._field(grid, i, 2, "w", "text_regions.%s.w" % key,
                        item.get("w", 1))
            self._field(grid, i, 3, "h", "text_regions.%s.h" % key,
                        item.get("h", 1))
        for j, item in enumerate(text.get("moves") or []):
            base = "text_regions.moves.%d." % j
            self._field(grid, 3 + j, 0, "招式%d" % (j + 1), base + "x",
                        item.get("x", 0))
            self._field(grid, 3 + j, 1, "y", base + "y", item.get("y", 0))
            self._field(grid, 3 + j, 2, "w", base + "w", item.get("w", 1))
            self._field(grid, 3 + j, 3, "h", base + "h", item.get("h", 1))
        vbox.addWidget(sec)

        sec, grid = self._section("数值框：能力值 / 加点（两列 × 三行）")
        for i, (key, label) in enumerate((("stat_numbers", "能力值"),
                                          ("ev_numbers", "加点"))):
            item = text.get(key) or {}
            self._field(grid, i * 2, 0, label, "text_regions.%s.w" % key,
                        item.get("w", 1))
            self._field(grid, i * 2, 1, "h", "text_regions.%s.h" % key,
                        item.get("h", 1))
            self._field(grid, i * 2, 2, "左列x",
                        "text_regions.%s.left_x" % key, item.get("left_x", 0))
            self._field(grid, i * 2, 3, "右列x",
                        "text_regions.%s.right_x" % key,
                        item.get("right_x", 0))
            tops = list(item.get("top_ys") or [0, 0, 0]) + [0, 0, 0]
            for r in range(3):
                self._field(grid, i * 2 + 1, r, "行%d" % (r + 1),
                            "text_regions.%s.top_ys.%d" % (key, r), tops[r])
        vbox.addWidget(sec)

        sec, grid = self._section("卡片底色（多色底，用于去背景）")
        colors = self.cfg.get("bg_colors_multi") or [[0, 0, 0], [0, 0, 0]]
        for i in range(2):
            row = colors[i] if i < len(colors) else [0, 0, 0]
            for c in range(3):
                self._field(grid, i, c, ("底1", "底2")[i] if c == 0 else "",
                            "bg_colors_multi.%d.%d" % (i, c),
                            row[c] if c < len(row) else 0, width=5)
        vbox.addWidget(sec)
        vbox.addStretch(1)
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)

        bottom = QHBoxLayout()
        self.rb_moves = QRadioButton("技能页")
        self.rb_stats = QRadioButton("状态页")
        self.rb_moves.setChecked(True)
        self.group = QButtonGroup(self)
        self.group.addButton(self.rb_moves)
        self.group.addButton(self.rb_stats)
        bottom.addWidget(self.rb_moves)
        bottom.addWidget(self.rb_stats)
        self.btn_test = QPushButton("试识别")
        self.btn_test.clicked.connect(self.test)
        bottom.addWidget(self.btn_test)
        btn_undo = QPushButton("撤销修改")
        btn_undo.clicked.connect(self.reload)
        bottom.addWidget(btn_undo)
        bottom.addStretch(1)
        outer.addLayout(bottom)

        self.txt_result = QTextEdit()
        self.txt_result.setReadOnly(True)
        self.txt_result.setFixedHeight(90)
        self.txt_result.setStyleSheet(
            "background:#15181c; color:#cfd3d8; font-size:9pt;")
        outer.addWidget(self.txt_result)
        self._set_result("点『试识别』按当前框读一遍当前页")

    # ---- 读取输入框 ------------------------------------------------------
    def _parse(self, key, edit):
        raw = (edit.text() or "").strip()
        is_float = key.endswith(("scale.x", "scale.y"))
        try:
            value = float(raw) if is_float else int(round(float(raw)))
        except (TypeError, ValueError):
            value = 1.0 if is_float else 0
        tail = key.split(".")[-1]
        if tail in ("w", "h", "rect_w", "rect_h"):
            value = max(1.0 if is_float else 1, value)
        elif key.startswith("layout.scale"):
            value = max(0.05, value)
        elif tail in ("horizontal_gap", "vertical_gap"):
            value = max(0, value)
        elif key.startswith("bg_colors_multi"):
            value = max(0, min(255, int(value)))
        return value

    def read_cfg(self):
        cfg = copy.deepcopy(self.cfg)
        for key, edit in self.vars.items():
            _set_path(cfg, key, self._parse(key, edit))
        return cfg

    def reload(self):
        self.raw = self._load_raw()
        self.cfg = my_team._normalize_config(copy.deepcopy(self.raw))
        for key, edit in self.vars.items():
            try:
                edit.setText(str(_get_path(self.cfg, key)))
            except (KeyError, IndexError, TypeError):
                continue
        self.editor._redraw()

    # ---- 画布叠加 --------------------------------------------------------
    def draw(self):
        ed = self.editor
        if ed.frame is None:
            return
        cfg = self.read_cfg()
        fw, fh = ed.frame.shape[1], ed.frame.shape[0]
        for kind, label, box in my_team.iter_boxes(cfg, (fw, fh)):
            ed.draw_rect(box, KIND_COLORS.get(kind, "#ffffff"),
                         width=2 if kind == "card" else 1,
                         dash=(3, 2) if kind == "number" else ())
            if kind == "card":
                ed.draw_text(box[0], box[1], label, KIND_COLORS[kind],
                             anchor="nw", bold=True)

    def on_drag(self, box):
        """把拖出来的框写成第 1 张卡片（top_x/top_y/rect_w/rect_h）。"""
        ed = self.editor
        if ed.frame is None:
            return
        x, y, w, h = box
        if w < 40 or h < 20:
            return
        cfg = self.read_cfg()
        ref = cfg.get("base_resolution") or {"width": 1920, "height": 1080}
        fw, fh = ed.frame.shape[1], ed.frame.shape[0]
        fx = (ref.get("width") or 1920) / float(fw)
        fy = (ref.get("height") or 1080) / float(fh)
        sx, sy = my_team._get_scale(cfg)
        self.vars["layout.top_x"].setText(str(int(round(x * fx / sx))))
        self.vars["layout.top_y"].setText(str(int(round(y * fy / sy))))
        self.vars["layout.rect_w"].setText(str(int(round(w * fx / sx))))
        self.vars["layout.rect_h"].setText(str(int(round(h * fy / sy))))
        ed._redraw()

    # ---- 试识别 ----------------------------------------------------------
    def _set_result(self, text):
        self.txt_result.setPlainText(text)

    def test(self):
        ed = self.editor
        if ed.frame is None:
            self._set_result("请先载入一张画面")
            return
        if self._busy:
            return
        cfg = self.read_cfg()
        page = "moves" if self.rb_moves.isChecked() else "stats"
        img = ed.frame.copy()
        self._busy = True
        self._result = None
        self.btn_test.setEnabled(False)
        self.btn_test.setText("识别中…")
        self._set_result("正在载入 OCR 模型…")

        def work():
            try:
                if page == "moves":
                    cards = my_team.parse_moves(img, cfg=cfg)
                else:
                    cards = my_team.parse_stats(img, cfg=cfg)
                self._result = {"ok": cards}
            except Exception as exc:
                self._result = {"err": exc}

        threading.Thread(target=work, daemon=True).start()
        self._poll()

    def _poll(self):
        if self._result is None:
            QTimer.singleShot(150, self._poll)
            return
        self._busy = False
        self.btn_test.setEnabled(True)
        self.btn_test.setText("试识别")
        res = self._result
        self._result = None
        if "err" in res:
            self._set_result("识别失败: %s" % res["err"])
            return
        cards = res["ok"] or []
        page = "moves" if self.rb_moves.isChecked() else "stats"
        lines = []
        for i, card in enumerate(cards, 1):
            if page == "moves":
                lines.append("%d %s | %s | %s | %s" % (
                    i, card.get("nickname") or "-",
                    card.get("ability") or "-",
                    card.get("held_item") or "-",
                    " / ".join(card.get("moves") or []) or "-"))
            else:
                stats = card.get("stats") or {}
                evs = card.get("evs") or {}
                pairs = []
                for key, label in (("hp", "HP"), ("attack", "攻"),
                                   ("defense", "防"), ("sp_atk", "特攻"),
                                   ("sp_def", "特防"), ("speed", "速")):
                    if key in stats:
                        pairs.append("%s=%s" % (label, stats[key]))
                        if key in evs:
                            pairs[-1] += "(%s)" % evs[key]
                lines.append("%d %s | %s" % (i, card.get("nickname") or "-",
                                             " ".join(pairs) or "-"))
        self._set_result("\n".join(lines))
        self._show_cards(cards)

    def _show_cards(self, cards):
        ed = self.editor
        cfg = self.read_cfg()
        img = ed.frame
        items = []
        for i, box in enumerate(my_team.card_coords(cfg, img.shape[1::-1]), 1):
            x, y, w, h = box
            patch = img[max(0, y):max(0, y + h), max(0, x):max(0, x + w)]
            if patch is None or patch.size == 0:
                continue
            name = ""
            if i - 1 < len(cards):
                name = (cards[i - 1].get("nickname") or "").strip()
            items.append((i, patch, patch, "#%d %s" % (i, name)))
        ed._set_strip(items)

    # ---- 保存 ------------------------------------------------------------
    def save(self):
        cfg = self.read_cfg()
        raw = copy.deepcopy(self.raw)
        lay = raw.setdefault("layout", {})
        for key in ("top_x", "top_y", "rect_w", "rect_h",
                    "horizontal_gap", "vertical_gap"):
            lay[key] = cfg["layout"][key]
        lay.setdefault("scale", {}).update(cfg["layout"].get("scale") or {})

        for key in ("sprite", "sex", "type1", "type2"):
            item = raw.setdefault("regions", {}).setdefault(key, {})
            item.update({k: cfg["regions"][key][k]
                         for k in ("x", "y", "w", "h")})

        tr_raw = raw.setdefault("text_regions", {})
        for key in ("nickname", "ability", "held_item"):
            item = tr_raw.setdefault(key, {})
            item.update({k: cfg["text_regions"][key][k]
                         for k in ("x", "y", "w", "h")})
        moves_raw = tr_raw.setdefault("moves", [])
        for i, item in enumerate(cfg["text_regions"].get("moves") or []):
            while len(moves_raw) <= i:
                moves_raw.append({})
            moves_raw[i].update({k: item[k] for k in ("x", "y", "w", "h")})
        for key in ("stat_numbers", "ev_numbers"):
            src = cfg["text_regions"].get(key)
            if not src:
                continue
            dst = tr_raw.setdefault(key, {})
            dst.update({"w": src["w"], "h": src["h"],
                        "left_x": src["left_x"], "right_x": src["right_x"],
                        "top_ys": list(src["top_ys"])})

        raw["bg_colors_multi"] = cfg.get("bg_colors_multi")
        raw["base_resolution"] = cfg.get("base_resolution")

        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(raw, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except Exception as exc:
            QMessageBox.critical(self.editor, "保存失败",
                                 "我方队伍布局：%s" % exc)
            return False
        return True
