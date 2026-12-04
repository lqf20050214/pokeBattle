"""ui_qt 视频路径冒烟：--source image 走完整渲染链路后抓图。

    .venv/Scripts/python.exe tests/test_ui_qt_video.py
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

from pkbattle.ui_qt.app import App

FIXTURE = os.path.join(ROOT, "tests", "fixtures", "team-select-a.png")


def main():
    app = QApplication(sys.argv)
    win = App(source_spec="image:" + FIXTURE)
    win.show()
    QTimer.singleShot(1200, lambda: _grab(win))
    QTimer.singleShot(1400, app.quit)
    return app.exec()


def _grab(win):
    pix = win.grab()
    out = os.path.join(ROOT, "logs", "qt_smoke_video.png")
    saved = pix.save(out)
    v = win.center.video
    print("video smoke: saved=%s -> %s" % (saved, out))
    print("video smoke: frame rendered=%s view=%s rois=%d hud=%d"
          % (v._pixmap is not None, v._view, len(v._rois),
             len(v._hud_items)))


if __name__ == "__main__":
    sys.exit(main() or 0)
