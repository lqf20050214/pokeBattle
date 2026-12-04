"""数据管理立绘 + 新增对话框 + 草稿校对窗口（离屏验收）。

    .venv/Scripts/python.exe tests/test_ui_qt_data_dialogs.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))
os.chdir(ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("OPENCV_VIDEOIO_PRIORITY_MSMF", "1")

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication

from pkbattle.config import ConfigManager
from pkbattle.team import store as team_store
from pkbattle.ui_qt.data_manager import DataManager, RosterDialog
from pkbattle.ui_qt.team_manager import DraftEditor, _team_to_drafts

OUT = os.path.join(ROOT, "logs", "qt_data_dialogs")
FAILS = []


def check(cond, label):
    print("data: [%s] %s" % ("OK" if cond else "FAIL", label))
    if not cond:
        FAILS.append(label)


def main():
    app = QApplication(sys.argv)
    os.makedirs(OUT, exist_ok=True)
    cfg = ConfigManager()

    def run():
        dm = DataManager(None)
        dm.show()
        QApplication.processEvents()

        # 1) 签证卡片（立绘路径预计算）
        view = dm.roster_tab.view
        rows = view.count()
        icons = 0
        for r in range(min(rows, 10)):
            row = view.item(r).data(Qt.UserRole) or {}
            if row.get("_cache_sprite_path"):
                icons += 1
        print("data: roster cards=%d 前10张有立绘=%d" % (rows, icons))
        check(rows > 0, "签证卡片有数据")
        check(icons > 0, "签证卡片有立绘路径")
        grid = view.gridSize()
        check(grid.width() == 154 and grid.height() == 192,
              "签证卡片网格 154×192（146×184 + 8 间距）")
        dm.grab().save(os.path.join(OUT, "roster.png"))

        # 2) 使用率卡片（#rank + 名称 / 立绘 / 属性）
        dm.nb.setCurrentIndex(2)
        QApplication.processEvents()
        uv = dm.usage_tab.view
        urows = uv.count()
        with_sprite = 0
        with_types = 0
        for r in range(min(urows, 10)):
            data = uv.item(r).data(Qt.UserRole) or {}
            if data.get("sprite_path"):
                with_sprite += 1
            if data.get("types"):
                with_types += 1
        print("data: usage cards=%d 前10张有立绘=%d 有属性=%d"
              % (urows, with_sprite, with_types))
        check(urows > 0, "使用率卡片有数据")
        check(with_sprite > 0, "使用率卡片有立绘路径")
        check(with_types > 0, "使用率卡片有属性图标数据")
        ugrid = uv.gridSize()
        check(ugrid.width() == 154 and ugrid.height() == 158,
              "使用率卡片网格 154×158（146×150 + 8 间距）")
        dm.grab().save(os.path.join(OUT, "usage.png"))
        dm._close()

        # 3) 新增过签记录对话框（不 exec，只验证能构建/显示）
        rd = RosterDialog(None, row=None, on_saved=lambda m: None)
        rd.show()
        QApplication.processEvents()
        check(rd.isVisible(), "新增对话框可显示")
        check(rd._btn_batch is not None, "新增对话框有批量添加按钮")
        check(len(rd.vars) == 8, "新增对话框字段完整（8 项）")
        rd.grab().save(os.path.join(OUT, "roster_dialog.png"))
        rd.reject()

        # 4) 草稿校对窗口（用当前队伍）
        team = team_store.current_team(cfg)
        if team is None:
            check(False, "找到当前队伍用于草稿窗")
        else:
            detects, move_cards, stat_cards = _team_to_drafts(team)
            de = DraftEditor(None, cfg, detects, move_cards, stat_cards)
            de.show()
            QApplication.processEvents()
            check(de.isVisible(), "草稿校对窗口可显示")
            check(len(de._rows) == 6, "草稿窗 6 张卡片")
            # 对齐校验：三行能力值的数值框必须在同一列（x 相同、宽固定）
            row0 = de._rows[0]
            vals = list(row0["stats"].values())
            xs = [w.geometry().x() for w in vals]
            widths = set(w.width() for w in vals)
            print("data: 能力值列 x=%s width=%s" % (xs, widths))
            check(len(set(xs[:3])) == 1 and len(set(xs[3:])) == 1,
                  "能力值两组各自严格同列")
            check(widths == {40}, "能力值输入框统一 40px")
            check([w.width() for w in row0["moves"]] == [80] * 4,
                  "招式输入框统一 80px")
            de.grab().save(os.path.join(OUT, "draft_editor.png"))
            de.reject()
        app.quit()

    QTimer.singleShot(400, run)
    app.exec()
    print("data: %d failed" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
