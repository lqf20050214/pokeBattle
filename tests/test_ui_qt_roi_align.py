"""ROI 编辑器像素对齐校验（离屏）。

用 1920×1080 合成白底图 + 已知矩形，检测：
1. 画布上画出的框线位置是否等于 ox + x*sx（误差 ≤1px）；
2. 拖拽换算回的坐标是否与画布位置严格对应（误差 ≤1px）。

    .venv/Scripts/python.exe tests/test_ui_qt_roi_align.py
"""
import json
import os
import sys
import tempfile

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))
os.chdir(ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("OPENCV_VIDEOIO_PRIORITY_MSMF", "1")

from PySide6.QtCore import QTimer
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from pkbattle.ui_qt.roi_editor import RoiEditor

FAILS = []


def check(cond, label, detail=""):
    print("roi-align: [%s] %s %s" % ("OK" if cond else "FAIL", label, detail))
    if not cond:
        FAILS.append(label)


def _bounds(qimage, matcher):
    w, h = qimage.width(), qimage.height()
    min_x = min_y = 10 ** 9
    max_x = max_y = -1
    for y in range(h):
        for x in range(w):
            if matcher(qimage.pixelColor(x, y)):
                min_x = min(min_x, x)
                max_x = max(max_x, x)
                min_y = min(min_y, y)
                max_y = max(max_y, y)
    if max_x < 0:
        return None
    return min_x, min_y, max_x, max_y


def red_bounds(qimage):
    """红色框线（#ff0000）的包围盒。"""
    return _bounds(qimage, lambda c: c.red() > 180 and c.green() < 90
                   and c.blue() < 90)


def cyan_bounds(qimage):
    """我方卡片框线（#00d0ff）的包围盒。"""
    return _bounds(qimage, lambda c: c.red() < 90 and c.green() > 150
                   and c.blue() > 200)


def main():
    app = QApplication(sys.argv)
    tmpdir = tempfile.mkdtemp(prefix="roialign_")
    rois_path = os.path.join(tmpdir, "rois.json")
    team_path = os.path.join(tmpdir, "team_layout.json")
    with open(rois_path, "w", encoding="utf-8") as fh:
        json.dump({
            "rois": {
                "battle_text": {
                    "rect": [100, 100, 200, 100],
                    "color": "#ff0000",
                    # 标签留空：避免红色文字干扰框线像素检测
                    "label": "",
                    "configured": True,
                }
            },
            "_meta": {"reference_size": [1920, 1080]},
        }, fh)
    with open(team_path, "w", encoding="utf-8") as fh:
        json.dump({}, fh)

    frame = np.full((1080, 1920, 3), 255, np.uint8)

    results = {}

    def run():
        dlg = RoiEditor(None, frame, rois_path, team_path=team_path)
        # 故意用非整数缩放的窗口尺寸
        dlg.resize(1333, 877)
        dlg.show()
        QApplication.processEvents()
        canvas = dlg.stage.canvas
        pm = canvas.grab()
        img = pm.toImage()
        cw, ch = canvas.width(), canvas.height()
        s_x, s_y = dlg._sx, dlg._sy
        ox, oy = dlg._ox, dlg._oy
        print("roi-align: canvas=%dx%d ox=%d oy=%d sx=%.5f sy=%.5f"
              % (cw, ch, ox, oy, s_x, s_y))

        bounds = red_bounds(img)
        check(bounds is not None, "检测到框线")
        if bounds:
            left, top, right, bottom = bounds
            exp_left = ox + 100 * s_x
            exp_top = oy + 100 * s_y
            exp_right = ox + 300 * s_x
            exp_bottom = oy + 200 * s_y
            print("roi-align: 实测=(%d,%d,%d,%d) 期望=(%.1f,%.1f,%.1f,%.1f)"
                  % (left, top, right, bottom, exp_left, exp_top,
                     exp_right, exp_bottom))
            # 线宽 2px，中心允许 ±1.5px
            check(abs(left - exp_left) <= 1.5, "左边线对齐")
            check(abs(top - exp_top) <= 1.5, "上边线对齐")
            check(abs(right - exp_right) <= 1.5, "右边线对齐")
            check(abs(bottom - exp_bottom) <= 1.5, "下边线对齐")

        # ---- 拖拽换算：选 (400,300) -> (600,500)，期望 rect=[400,300,200,200]
        dlg._on_press(ox + 400 * s_x, oy + 300 * s_y)
        dlg._on_release(ox + 600 * s_x, oy + 500 * s_y)
        rect = dlg.rois["battle_text"]["rect"]
        print("roi-align: 拖拽回读 rect=%s" % (rect,))
        expect = [400, 300, 200, 200]
        check(all(abs(a - b) <= 1 for a, b in zip(rect, expect)),
              "拖拽坐标换算对齐", str(rect))

        # ---- 我方队伍区域（tab3）：第一张卡片的框线 ----
        from pkbattle.team import my_team
        dlg.nb.setCurrentIndex(2)
        QApplication.processEvents()
        cfg = dlg.card_tab.read_cfg()
        card_box = None
        for kind, _label, box in my_team.iter_boxes(cfg, (1920, 1080)):
            if kind == "card":
                card_box = box
                break
        check(card_box is not None, "我方布局存在卡片框")
        if card_box is not None:
            s_x2, s_y2 = dlg._sx, dlg._sy
            ox2, oy2 = dlg._ox, dlg._oy
            img2 = dlg.stage.canvas.grab().toImage()
            cb = cyan_bounds(img2)
            check(cb is not None, "检测到我方卡片框线")
            if cb:
                exp = (ox2 + card_box[0] * s_x2,
                       oy2 + card_box[1] * s_y2)
                print("roi-align: 卡框实测=(%d,%d) 期望=(%.1f,%.1f)"
                      % (cb[0], cb[1], exp[0], exp[1]))
                check(abs(cb[0] - exp[0]) <= 2.5 and
                      abs(cb[1] - exp[1]) <= 2.5, "我方卡片框线对齐")

        dlg.reject()

        # 清理临时文件
        for p in (rois_path, team_path):
            try:
                os.remove(p)
            except OSError:
                pass
        try:
            os.rmdir(tmpdir)
        except OSError:
            pass
        app.quit()

    QTimer.singleShot(300, run)
    app.exec()
    print("roi-align: %d failed" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
