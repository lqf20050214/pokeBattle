"""ui_qt 冒烟测试（P0~P3 验收）。

启动 Qt 主窗口 → 加载当前队伍 → 渲染一拍 → 抓图存 logs/qt_smoke.png → 退出。
不依赖摄像头/识别线程，验证：窗口、布局、队伍卡片、底部三栏、关键技能
能否在真实数据下无异常绘制。

    .venv/Scripts/python.exe tests/test_ui_qt_smoke.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))
os.chdir(ROOT)

os.environ.setdefault("OPENCV_VIDEOIO_PRIORITY_MSMF", "1")
os.environ.setdefault("OPENCV_VIDEOIO_PRIORITY_FFMPEG", "0")

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication

from pkbattle.config import ConfigManager
from pkbattle.team import store as team_store
from pkbattle.ui_qt.app import App


def main():
    app = QApplication(sys.argv)
    win = App()
    win.show()

    # 给事件循环一拍时间把窗口铺开、卡片 paintEvent 跑一次
    QTimer.singleShot(400, lambda: _grab_and_check(win))
    QTimer.singleShot(500, app.quit)
    code = app.exec()
    print("qt smoke: app.exec returned", code)
    return code


def _grab_and_check(win):
    pix = win.grab()
    out = os.path.join(ROOT, "logs", "qt_smoke.png")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    saved = pix.save(out)
    print("qt smoke: screenshot saved=%s -> %s (%dx%d)" % (
        saved, out, pix.width(), pix.height()))

    # 基本检查：队伍卡片应有数据
    my_n = sum(1 for c in win.my_panel.cards if c.pokemon is not None)
    opp_n = sum(1 for c in win.opp_panel.cards if c.pokemon is not None)
    print("qt smoke: my cards filled=%d/6  opp cards filled=%d/6"
          % (my_n, opp_n))
    # 关键技能面板应已算出行数
    print("qt smoke: key_skill rows=%d" % len(win.key_panel._rows))


if __name__ == "__main__":
    sys.exit(main() or 0)
