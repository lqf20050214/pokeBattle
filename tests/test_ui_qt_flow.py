"""ui_qt 功能链路测试：事件流 + 快照载入 + 日志逐条分析。

    .venv/Scripts/python.exe tests/test_ui_qt_flow.py

覆盖：
- session_new / text / turn / phase / opponent_team 事件 → 日志区与卡片更新
- 载入队伍快照 → 双方面板 + 日志分析工具条出现
- 日志逐条分析（step）→ 原始行着色 + ↳ 结论插入
"""
import glob
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))
os.chdir(ROOT)

os.environ.setdefault("OPENCV_VIDEOIO_PRIORITY_MSMF", "1")
os.environ.setdefault("OPENCV_VIDEOIO_PRIORITY_FFMPEG", "0")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from pkbattle.ui_qt.app import App

FAILS = []


def check(cond, label):
    print("flow: [%s] %s" % ("OK" if cond else "FAIL", label))
    if not cond:
        FAILS.append(label)


def main():
    app = QApplication(sys.argv)
    win = App()
    win.show()

    def run():
        # ---- 1) 事件流 ----
        win._handle_event("session_new", {"path": "logs/_test_battle.txt",
                                          "mode": "double"})
        win._handle_event("battle_start", {"mode": "double"})
        win._handle_event("text", {"text": "喷火龙使出了热风！", "count": 1})
        win._handle_event("ability", {"text": "[特性/道具·对方] 威吓",
                                      "count": 2})
        win._handle_event("turn", {"text": "第1回合", "count": 3, "turn": 1})
        win._handle_event("phase", {"phase": "BATTLE"})
        QApplication.processEvents()
        check(win.lbl_mode.text().endswith("双打对战"), "battle_start 更新对局")
        check(win.lbl_turn.text() == "回合: 1", "turn 更新回合数")
        check(win.lbl_count.text() == "已记录 3 行", "text 计数")
        check("第1回合" in win.txt.toPlainText(), "日志区写入战斗文本")
        check(win.lbl_phase.text() == "阶段: 对战", "phase 更新阶段")

        # ---- 2) 快照载入 ----
        snaps = sorted(glob.glob(os.path.join(ROOT, "logs",
                                              "battle_*_double.json")))
        if not snaps:
            check(False, "找到可测试的快照")
            finish(app)
            return
        snap_path = snaps[-1]
        from pkbattle.team import snapshot as team_snapshot
        snap = team_snapshot.load(snap_path)
        n = win._apply_snapshot_opponent(snap)
        ok = win.log_analysis.load_snapshot(snap_path, snap)
        QApplication.processEvents()
        check(n > 0, "对方快照铺到面板（%d/6）" % n)
        check(ok, "日志分析进入调试模式")
        check(win.log_analysis.bar.isVisible(), "分析工具条出现")
        check(len(win.log_analysis.lines) > 0, "日志行已载入")

        # ---- 3) 逐条分析 ----
        before = len(win.log_analysis._entries)
        for _ in range(3):
            win.log_analysis.step()
        QApplication.processEvents()
        check(win.log_analysis.index == min(3, len(win.log_analysis.lines)),
              "step 推进游标")
        check(len(win.log_analysis._entries) >= before, "结论行插入不丢行")
        check(any(t != "pending" for _x, t in win.log_analysis._entries),
              "原始行已被着色")
        print("flow: 总行数=%d 已分析=%d entries=%d"
              % (len(win.log_analysis.lines), win.log_analysis.index,
                 len(win.log_analysis._entries)))

        # 截图留档
        pix = win.grab()
        out = os.path.join(ROOT, "logs", "qt_flow.png")
        check(pix.save(out), "流程截图保存 -> %s" % out)
        finish(app)

    def finish(app):
        win.close()
        QTimer.singleShot(50, app.quit)

    QTimer.singleShot(300, run)
    app.exec()
    print("flow: %d failed" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
