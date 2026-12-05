"""日志分析 UI 控制器（Qt 版）。

两种模式与 Tk 版一致：
    调试：载入快照后把同名 .txt 铺进日志区，逐条分析（原始行着色 + ↳ 结论），
          同时把对方卡片写回（特性/道具/技能/形态）。
    生产：跟着 text/ability/hp 事件静默分析，发现新事实时刷新卡片，
          结果节流写 logs/analysis/<同名>_analysis.json。

线程约定：只由主线程调用（App._handle_event / 按钮回调）。
"""
import os
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QDialog, QGridLayout, QHBoxLayout, QLabel,
                               QPlainTextEdit, QPushButton, QSizePolicy,
                               QVBoxLayout, QWidget)

from ..understanding.analyzer import BattleLogAnalyzer
from ..understanding.report import (apply_battle_state_to_slots,
                                    apply_to_slots, clear_battle_state,
                                    field_effects, format_report)

#: 颜色在 theme.LOG_TAGS（LogView 统一查表）；这里只保留 kind → tag 名
KIND_TAGS = {
    "hp": "an_hp", "move": "an_move", "ability": "an_ability",
    "item": "an_item", "item_chip": "an_item", "aura": "an_ability",
    "mega": "an_species", "send_out": "an_species",
    "switch_out": "an_species", "faint": "an_warn",
    "tailwind": "an_field", "terrain": "an_field", "weather": "an_field",
    "room": "an_field", "field": "an_field", "turn": "an_field",
    "boost": "an_ability",
    "effectiveness": "an_hp", "recoil": "an_hp",
}
SELECTION_KINDS = ("send_out", "switch_out", "faint")


class LogAnalysisController:
    def __init__(self, app, host_layout):
        self.app = app
        self.analyzer = BattleLogAnalyzer(app.cfg)
        self.lines = []
        self.index = 0
        self.log_path = ""
        self.mode = ""
        self.debug = False
        self.live = False
        self._batch = False
        self._last_save = 0.0
        self._entries = []        # [(text, tag)] 调试视图内容
        self._current = None      # (entries 下标, 该行原结果 tag)：当前分析行标蓝
        self._build_bar(host_layout)

    # ---- 工具条 ----------------------------------------------------------
    def _build_bar(self, host_layout):
        self._host = host_layout.parentWidget()
        self.bar = QWidget()
        lay = QVBoxLayout(self.bar)
        lay.setContentsMargins(0, 0, 0, 4)
        lay.setSpacing(2)
        self.lbl = QLabel("")
        self.lbl.setStyleSheet("color:#2f7d4f; font-size:8pt;")
        self.lbl.setWordWrap(True)
        lay.addWidget(self.lbl)
        # 2×2 网格：右栏只有 ~190px，一行塞四个按钮每个只剩 ~46px（之前实测
        # 宽度被布局压成 0，按钮"存在但看不见"）。网格两列各 ~90px，文字完整。
        grid = QGridLayout()
        grid.setSpacing(3)
        self.btn_next = QPushButton("下一条")
        self.btn_all = QPushButton("全部")
        self.btn_reset = QPushButton("重置")
        self.btn_export = QPushButton("导出")
        self.btn_next.clicked.connect(self.step)
        self.btn_all.clicked.connect(self.run_all)
        self.btn_reset.clicked.connect(self.reset)
        self.btn_export.clicked.connect(self.export)
        for i, b in enumerate((self.btn_next, self.btn_all,
                               self.btn_reset, self.btn_export)):
            # 工具条不能撑宽右侧栏（固定 85:15 比例）
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            b.setMinimumWidth(0)
            grid.addWidget(b, i // 2, i % 2)
        lay.addLayout(grid)
        host_layout.addWidget(self.bar)
        self.bar.hide()
        self._update_buttons()

    def _show_bar(self):
        if self._host is not None:
            self._host.show()
        self.bar.show()
        self._reapply_split()

    def _hide_bar(self):
        self.bar.hide()
        if self._host is not None:
            self._host.hide()
        self._reapply_split()

    def _reapply_split(self):
        """工具条出现/消失会改变右栏 sizeHint：重新锁定 85:15。"""
        split = getattr(self.app, "split", None)
        if split is not None:
            QTimer.singleShot(0, split.apply)

    # ---- 调试：载入 / 逐条 -------------------------------------------------
    @staticmethod
    def _resolve_txt(path, snap):
        path = str(path or "")
        if path.lower().endswith(".txt"):
            return path
        snap = snap or {}
        name = snap.get("log") or ""
        base = snap.get("path") or path
        if name:
            return os.path.join(os.path.dirname(base or path), name)
        return os.path.splitext(path)[0] + ".txt" if path else ""

    def load_snapshot(self, path, snap):
        txt_path = self._resolve_txt(path, snap)
        if not txt_path or not os.path.exists(txt_path):
            self.debug = False
            self._hide_bar()
            self._update_label()
            return False
        try:
            with open(txt_path, "r", encoding="utf-8", errors="replace") as fh:
                lines = [line.rstrip("\n") for line in fh]
        except OSError as exc:
            self.app._warn("读取战斗日志失败: %s" % exc)
            return False
        while lines and not lines[-1].strip():
            lines.pop()
        if not lines:
            return False

        self.lines = lines
        self.index = 0
        self.log_path = txt_path
        self.mode = (snap or {}).get("mode") or ""
        self.debug = True
        self.live = False
        self.analyzer = BattleLogAnalyzer(self.app.cfg)
        self.analyzer.reset(log_path=txt_path, mode=self.mode)
        self.analyzer.lines_total = len(lines)
        # 纠错词表优先用同名快照：手动选历史日志时，面板里的队伍可能来自别的局
        my_team = (snap or {}).get("my_team")
        opp_team = (snap or {}).get("opp_team")
        if my_team is not None or opp_team is not None:
            self.analyzer.bind_teams(my_team=my_team, opp_team=opp_team)
        else:
            self.bind_teams()
        self._clear_battle_state()
        self._clear_battle_selection()
        self._paint_pending()
        self._show_bar()
        self._update_label()
        self._update_buttons()
        return True

    def _paint_pending(self):
        self._entries = [(line, "pending") for line in self.lines]
        self._line_pos = list(range(len(self.lines)))
        self._current = None
        self.app.txt.set_entries(self._entries)

    def step(self):
        if not self.debug or self.index >= len(self.lines):
            return False
        index = self.index
        raw = self.lines[index]
        result = self.analyzer.feed(raw)
        self._paint_step(index, result)
        self.index += 1
        if not self._batch:
            self._apply_writeback()
            self._sync_active_selection(result)
            self._update_label()
        self._update_buttons()
        return True

    def run_all(self):
        if not self.debug or self.index >= len(self.lines):
            return
        self._batch = True
        try:
            while self.step():
                pass
        finally:
            self._batch = False
        self._apply_writeback()
        self._sync_active_selection(None)
        self._update_label()
        self._update_buttons()

    def _paint_step(self, index, result):
        tag = "an_warn" if not result.matched else KIND_TAGS.get(
            result.kind, "an")
        target = self._line_pos[index]
        # 上一行的蓝色恢复成它自己的分析结果色
        self._restore_current()
        self._entries[target] = (self._entries[target][0], tag)
        inline = (self.analyzer.ui_cfg or {}).get("inline_in_debug", True)
        if result.display and inline:
            at = target + 1
            for item in result.display:
                self._entries.insert(at, ("    ↳ " + item, "an"))
                at += 1
            extra = at - target - 1
            for j in range(index + 1, len(self._line_pos)):
                self._line_pos[j] += extra
        # 当前正在分析的这一行标蓝（下次点「下一条」时恢复成结果色）
        self._entries[target] = (self._entries[target][0], "an_current")
        self._current = (target, tag)
        # 跟着「下一条」滚到当前行（滚到文档末尾的话当前行反而看不见）
        self.app.txt.set_entries(self._entries, focus_index=target)

    def _restore_current(self):
        if self._current is None:
            return
        pos, tag = self._current
        if 0 <= pos < len(self._entries):
            self._entries[pos] = (self._entries[pos][0], tag)
        self._current = None

    def reset(self):
        if not self.lines:
            return
        self.index = 0
        self.analyzer = BattleLogAnalyzer(self.app.cfg)
        self.analyzer.reset(log_path=self.log_path, mode=self.mode)
        self.analyzer.lines_total = len(self.lines)
        try:
            self.app._reset_analysis_view()
        except Exception:
            pass
        self.bind_teams()
        self._clear_battle_state()
        self._clear_battle_selection()
        self._paint_pending()
        self._update_label()
        self._update_buttons()
        self.app._warn("日志分析已重置")

    # ---- 生产：实时 ------------------------------------------------------
    def start_live(self, path, mode=""):
        self.debug = False
        self.live = bool(path)
        self.log_path = path or ""
        self.mode = mode or ""
        self.lines = []
        self.index = 0
        self.analyzer = BattleLogAnalyzer(self.app.cfg)
        self.analyzer.reset(log_path=self.log_path, mode=self.mode)
        self.bind_teams()
        self._clear_battle_state()
        self._clear_battle_selection()
        self._hide_bar()
        self._update_label()

    def stop_live(self, finish=False):
        if finish and self.live and self._log_written():
            try:
                self.analyzer.save()
            except Exception:
                pass
        self.live = False
        self._update_label()

    def _log_written(self):
        return bool(self.log_path and os.path.exists(self.log_path))

    def stop_debug(self):
        self.debug = False
        self.lines = []
        self.index = 0
        self._hide_bar()
        self._update_label()

    def feed(self, kind, payload):
        if self.debug or not self.live or not self.analyzer.enabled:
            return
        step = self.analyzer.feed(None, kind_hint=kind, payload=payload)
        if not step.facts:
            return
        self._apply_writeback()
        self._sync_active_selection(step)
        self._update_label()
        self._maybe_save()

    # ---- 写回 ------------------------------------------------------------
    def _sync_field_hud(self):
        items = (field_effects(self.analyzer.field, self.analyzer.turn)
                 if self.analyzer else [])
        setter = getattr(self.app, "set_field_effects", None)
        if setter is not None:
            setter(items)

    def _clear_battle_state(self):
        self._sync_field_hud()
        my = list(getattr(getattr(self.app, "my_team", None),
                          "roster", None) or [])[:6]
        opp = list(getattr(self.app, "_opp_view_slots", None) or [])[:6]
        changed = False
        for pokemon in my + opp:
            if pokemon is not None and clear_battle_state(pokemon):
                changed = True
        if not changed:
            return
        for index, pokemon in enumerate(my):
            if pokemon is not None:
                self.app.my_panel.update_slot(index)
        for index, pokemon in enumerate(opp):
            if pokemon is not None:
                self.app.opp_panel.update_slot(index)

    def bind_teams(self):
        self.analyzer.bind_teams(
            my_team=getattr(self.app, "my_team", None),
            opp_team=getattr(self.app, "_opp_view", None),
            opp_slots=getattr(self.app, "_opp_view_slots", None))

    def _apply_writeback(self):
        self._sync_field_hud()
        refreshed = False
        slots = getattr(self.app, "_opp_view_slots", None)
        if slots:
            max_moves = 10
            try:
                max_moves = int(
                    self.analyzer.write_cfg.get("max_moves", 10) or 10)
            except (TypeError, ValueError):
                pass
            changed = apply_to_slots(self.analyzer, slots, max_moves=max_moves)
            for index, changes in changed:
                self.app.opp_panel.update_slot(index,
                                               changes.get("form_index"))
                refreshed = True
        my_roster = list(getattr(getattr(self.app, "my_team", None),
                                 "roster", None) or [])
        for index, _ in apply_battle_state_to_slots(self.analyzer, my_roster,
                                                    "my"):
            self.app.my_panel.update_slot(index)
            refreshed = True
        if refreshed and not self._batch:
            self.app._refresh_battle_panels()

    # ---- 伤害区选人跟随 ---------------------------------------------------
    def _active_indices(self, side):
        panel = getattr(self.app,
                        "my_panel" if side == "my" else "opp_panel", None)
        if panel is None:
            return []
        out = []
        for slot in (1, 2):
            name = (self.analyzer.active.get(side) or {}).get(slot)
            if not name:
                continue
            index = panel.index_of(name)
            if index is not None and index not in out:
                out.append(index)
        return out

    def _sync_active_selection(self, step=None):
        if step is not None:
            kinds = set(f.kind for f in (step.facts or []))
            if not kinds.intersection(SELECTION_KINDS):
                return False
        changed = False
        for side in ("my", "opp"):
            panel = getattr(self.app,
                            "my_panel" if side == "my" else "opp_panel", None)
            if panel is None:
                continue
            if panel.select_slots(self._active_indices(side), notify=False):
                changed = True
        if changed:
            self.app._refresh_duel_panel()
        return changed

    def _clear_battle_selection(self):
        changed = False
        for name in ("my_panel", "opp_panel"):
            panel = getattr(self.app, name, None)
            if panel is not None and panel.clear_selection(notify=False):
                changed = True
        if changed:
            self.app._refresh_duel_panel()

    # ---- 状态 / 导出 -----------------------------------------------------
    def _update_label(self):
        summary = self.analyzer.summary() or ""
        label = getattr(self.app, "lbl_analysis", None)
        if label is not None:
            label.setText(summary)
        if self.debug:
            text = "%d/%d 行" % (self.index, len(self.lines))
            if summary:
                text += " · " + summary.replace("日志: ", "")
        else:
            text = summary
        self.lbl.setText(text)

    def _update_buttons(self):
        done = (not self.lines) or self.index >= len(self.lines)
        for b in (self.btn_next, self.btn_all):
            b.setEnabled(not done)
        # 进度放上方状态行（「0/66 行」），按钮文字保持两个字，窄栏才不会裁切
        self.btn_next.setText("下一条")
        self.btn_next.setToolTip("%d/%d 行" % (self.index, len(self.lines)))

    def _maybe_save(self):
        persist = self.analyzer.persist_cfg or {}
        if not persist.get("enabled", True):
            return
        try:
            interval = float(persist.get("min_interval_s", 2) or 2)
        except (TypeError, ValueError):
            interval = 2.0
        now = time.time()
        if now - self._last_save < interval:
            return
        self._last_save = now
        try:
            self.analyzer.save()
        except Exception:
            pass

    def export(self):
        if self.analyzer.line_no <= 0:
            self.app._warn("还没有分析结果可导出")
            return
        try:
            path = self.analyzer.save()
        except Exception as exc:
            self.app._warn("导出分析结果失败: %s" % exc)
            return
        self.app._warn("分析结果已导出：%s" % path)

    def open_result(self):
        if self.analyzer.line_no <= 0:
            self.app._warn("还没有分析结果")
            return
        # 非模态窗口保留引用，避免 Python 包装对象被回收后窗口消失
        self._result_window = LogAnalysisWindow(self.app, self)


class LogAnalysisWindow(QDialog):
    """分析结果查看窗口（对应 Tk 版 LogAnalysisWindow）。"""

    def __init__(self, app, controller):
        super().__init__(app)
        self.controller = controller
        self.setWindowTitle("日志分析结果")
        self.resize(820, 600)

        layout = QVBoxLayout(self)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        layout.addWidget(self.text, 1)
        row = QHBoxLayout()
        btn_refresh = QPushButton("刷新")
        btn_export = QPushButton("导出 JSON")
        btn_close = QPushButton("关闭")
        btn_refresh.clicked.connect(self.refresh)
        btn_export.clicked.connect(controller.export)
        btn_close.clicked.connect(self.accept)
        row.addWidget(btn_refresh)
        row.addWidget(btn_export)
        row.addStretch(1)
        row.addWidget(btn_close)
        layout.addLayout(row)
        self.refresh()
        self.show()

    def refresh(self):
        self.text.setPlainText("\n".join(format_report(self.controller.analyzer)))
