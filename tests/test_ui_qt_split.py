"""主区:日志 比例校验（离屏）：测试模式条 / 日志分析条出现后仍保持 85:15。

    .venv/Scripts/python.exe tests/test_ui_qt_split.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))
os.chdir(ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("OPENCV_VIDEOIO_PRIORITY_MSMF", "1")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from pkbattle.ui_qt.app import App

FAILS = []


def ratio_of(win):
    sizes = win.split.sizes()
    total = max(1, sum(sizes))
    return sizes[0] / float(total), sizes[1] / float(total)


def check(label, target=0.85, tol=0.02):
    win = App()
    win.show()
    app = QApplication.instance()

    def step1():
        QApplication.processEvents()
        r0 = ratio_of(win)
        print("split: 初始          %s -> %.3f / %.3f" % (win.split.sizes(), *r0))
        # 模拟测试模式条出现
        win.test_bar.show()
        win.split.apply()
        QApplication.processEvents()
        r1 = ratio_of(win)
        print("split: 测试条出现    %s -> %.3f / %.3f" % (win.split.sizes(), *r1))
        # 模拟日志分析工具条出现（4 个按钮）
        win.log_analysis._show_bar()
        QApplication.processEvents()
        r2 = ratio_of(win)
        print("split: 分析条出现    %s -> %.3f / %.3f" % (win.split.sizes(), *r2))
        # 隐藏后恢复
        win.log_analysis._hide_bar()
        win.test_bar.hide()
        QApplication.processEvents()
        r3 = ratio_of(win)
        print("split: 全部隐藏      %s -> %.3f / %.3f" % (win.split.sizes(), *r3))

        for name, r in (("初始", r0), ("测试条", r1), ("分析条", r2),
                        ("隐藏后", r3)):
            if abs(r[0] - target) > tol:
                FAILS.append("%s: %.3f" % (name, r[0]))
                print("split: [FAIL] %s 主区=%.3f（期望 %.2f±%.2f）"
                      % (name, r[0], target, tol))
            else:
                print("split: [OK]   %s 主区=%.3f" % (name, r[0]))

        # ---- 底部三栏：默认 20:40:40 ----
        sizes = win.center.bottom.sizes()
        total = max(1, sum(sizes))
        ratios = [s / float(total) for s in sizes]
        print("split: 底部三栏 %s -> %.3f / %.3f / %.3f"
              % (sizes, *ratios))
        for label, got, want in zip(("速度轴", "伤害矩阵", "互相伤害"),
                                    ratios, (0.20, 0.40, 0.40)):
            if abs(got - want) > 0.02:
                FAILS.append("底部%s: %.3f" % (label, got))
                print("split: [FAIL] 底部%s=%.3f（期望 %.2f）"
                      % (label, got, want))
            else:
                print("split: [OK]   底部%s=%.3f" % (label, got))
        win.close()
        app.quit()

    QTimer.singleShot(400, step1)


def main():
    app = QApplication(sys.argv)
    check("default")
    app.exec()
    print("split: %d failed" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
