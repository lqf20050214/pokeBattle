"""ui_qt 弹窗冒烟（P4 验收）：逐个打开 5 个弹窗 + 抓图后退出。

    .venv/Scripts/python.exe tests/test_ui_qt_dialogs.py
"""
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

from pkbattle.config import ConfigManager, CONFIG_DIR
from pkbattle.ui_qt.app import App
from pkbattle.ui_qt.data_manager import DataManager
from pkbattle.ui_qt.roi_editor import RoiEditor
from pkbattle.ui_qt.team_manager import TeamManager

OUT = os.path.join(ROOT, "logs", "qt_dialogs")


def main():
    app = QApplication(sys.argv)
    os.makedirs(OUT, exist_ok=True)
    win = App()
    win.show()
    cfg = ConfigManager()

    results = []

    def grab(widget, name):
        pix = widget.grab()
        path = os.path.join(OUT, name + ".png")
        ok = pix.save(path)
        results.append((name, ok, pix.width(), pix.height()))
        print("dialog smoke: %-16s saved=%s %dx%d"
              % (name, ok, pix.width(), pix.height()))

    # 1) 区域配置（无帧，验证空态 + 三个 tab）
    dlg = RoiEditor(win, win._last_frame, os.path.join(CONFIG_DIR,
                                                       "rois.json"),
                    procs=cfg.processes(), cfg=cfg)
    dlg.show()
    QApplication.processEvents()
    grab(dlg, "roi_editor")
    # 切到对方面板 tab 再抓一张
    dlg.nb.setCurrentIndex(1)
    QApplication.processEvents()
    grab(dlg, "roi_editor_opp")
    dlg.nb.setCurrentIndex(2)
    QApplication.processEvents()
    grab(dlg, "roi_editor_my")
    dlg.reject()

    # 2) 队伍管理
    tm = TeamManager(win, cfg, on_changed=None,
                     frame_provider=lambda: None)
    tm.show()
    QApplication.processEvents()
    grab(tm, "team_manager")
    tm.reject()

    # 3) 数据管理（三页）
    dm = DataManager(win)
    dm.show()
    QApplication.processEvents()
    grab(dm, "data_manager_roster")
    dm.nb.setCurrentIndex(1)
    QApplication.processEvents()
    grab(dm, "data_manager_items")
    dm.nb.setCurrentIndex(2)
    QApplication.processEvents()
    grab(dm, "data_manager_usage")
    dm._close()

    win.close()
    QTimer.singleShot(100, app.quit)
    app.exec()
    failed = [r for r in results if not r[1]]
    print("dialog smoke: %d screenshots, failed=%d" % (len(results),
                                                       len(failed)))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
