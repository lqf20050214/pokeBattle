"""标题栏按钮验证（离屏）：无背景框、纯图标、最大化/还原图标可切换。

    .venv/Scripts/python.exe tests/test_ui_qt_titlebar.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))
os.chdir(ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("OPENCV_VIDEOIO_PRIORITY_MSMF", "1")

from PySide6.QtCore import QPoint, QTimer
from PySide6.QtWidgets import QApplication

from pkbattle.ui_qt.app import App, TitleButton
from pkbattle.ui_qt.theme import DRAG_BG

FAILS = []


def check(cond, label, detail=""):
    print("titlebar: [%s] %s %s" % ("OK" if cond else "FAIL", label, detail))
    if not cond:
        FAILS.append(label)


def color_close(c1, c2, tol=6):
    return (abs(c1.red() - c2.red()) <= tol
            and abs(c1.green() - c2.green()) <= tol
            and abs(c1.blue() - c2.blue()) <= tol)


def main():
    app = QApplication(sys.argv)
    win = App()
    win.show()
    QApplication.processEvents()

    bar = win.title_bar
    for name, btn in (("min", bar.btn_min), ("max", bar.btn_full),
                      ("close", bar.btn_close)):
        check(isinstance(btn, TitleButton), "%s 是自绘按钮" % name)
        check(btn.size().width() == 46 and btn.size().height() == 30,
              "%s 尺寸 46×30" % name, "%dx%d" % (btn.width(), btn.height()))

    img = bar.grab().toImage()
    bg = img.pixelColor(0, 0)
    for name, btn in (("min", bar.btn_min), ("max", bar.btn_full),
                      ("close", bar.btn_close)):
        pos = btn.mapTo(bar, QPoint(2, 2))
        corner = img.pixelColor(pos.x(), pos.y())
        check(color_close(corner, bg),
              "%s 按钮无白色背景框" % name,
              "corner=%s bg=%s" % (corner.name(), bg.name()))
        # 中心附近应存在图标像素（与底色不同）
        center = btn.mapTo(bar, QPoint(btn.width() // 2, btn.height() // 2))
        found = False
        for dx in range(-6, 7):
            for dy in range(-6, 7):
                px = center.x() + dx
                py = center.y() + dy
                if 0 <= px < img.width() and 0 <= py < img.height():
                    c = img.pixelColor(px, py)
                    if not color_close(c, bg, 40):
                        found = True
                        break
            if found:
                break
        check(found, "%s 按钮绘制了图标" % name)

    # 最大化 / 还原图标切换
    bar.set_fullscreen_icon(True)
    check(bar.btn_full._kind == "restore", "全屏时显示还原图标")
    bar.set_fullscreen_icon(False)
    check(bar.btn_full._kind == "max", "退出全屏时显示最大化图标")

    # 悬停效果：普通按钮浅灰、关闭按钮红色（且与标题栏底色可区分）
    from PySide6.QtCore import QEvent
    QApplication.sendEvent(bar.btn_min, QEvent(QEvent.Enter))
    QApplication.processEvents()
    img2 = bar.grab().toImage()
    p_min = bar.btn_min.mapTo(bar, QPoint(2, 2))
    hover_color = img2.pixelColor(p_min.x(), p_min.y())
    check(not color_close(hover_color, bg),
          "最小化悬停底色可分辨", hover_color.name())

    QApplication.sendEvent(bar.btn_min, QEvent(QEvent.Leave))
    QApplication.sendEvent(bar.btn_close, QEvent(QEvent.Enter))
    QApplication.processEvents()
    img3 = bar.grab().toImage()
    p_close = bar.btn_close.mapTo(bar, QPoint(2, 2))
    close_color = img3.pixelColor(p_close.x(), p_close.y())
    check(close_color.red() > 150 and close_color.green() < 90,
          "关闭悬停变红", close_color.name())
    QApplication.sendEvent(bar.btn_close, QEvent(QEvent.Leave))

    shot = os.path.join(ROOT, "logs", "qt_titlebar.png")
    bar.grab().save(shot)
    print("titlebar: 截图 -> %s" % shot)

    win.close()
    QTimer.singleShot(50, app.quit)
    app.exec()
    print("titlebar: %d failed" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
