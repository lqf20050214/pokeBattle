"""测试视频暂停功能验证（离屏）。

1. FileSource.pause() 后 read() 阻塞、pos 不推进；resume() 后继续。
2. Qt 测试条上的「暂停/继续」按钮能切换状态并更新文案。

    .venv/Scripts/python.exe tests/test_video_pause.py [视频路径]
"""
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))
os.chdir(ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("OPENCV_VIDEOIO_PRIORITY_MSMF", "1")

VIDEO = (sys.argv[1] if len(sys.argv) > 1
         else r"C:\Users\Administrator\Documents\test.MP4")

FAILS = []


def check(cond, label, detail=""):
    print("pause: [%s] %s %s" % ("OK" if cond else "FAIL", label, detail))
    if not cond:
        FAILS.append(label)


def main():
    if not os.path.isfile(VIDEO):
        print("pause: 找不到测试视频：%s" % VIDEO)
        return 2

    from pkbattle.camera import open_source

    src = open_source("video:" + VIDEO, {}, video_loop=False, realtime=False)
    check(src.ok, "视频可打开")
    for _ in range(5):
        check_frame = src.read()
    check(check_frame is not None, "读取正常")

    src.pause()
    time.sleep(0.2)
    pos_before = src.pos
    result = {}

    def worker():
        started = time.perf_counter()
        frame = src.read()
        result["elapsed"] = time.perf_counter() - started
        result["frame"] = frame

    th = threading.Thread(target=worker, daemon=True)
    th.start()
    time.sleep(0.4)
    check(th.is_alive(), "暂停期间 read() 阻塞")
    check(src.pos == pos_before, "暂停期间不推进帧号", str(src.pos))

    src.resume()
    th.join(timeout=2.0)
    check(not th.is_alive(), "恢复后 read() 立即返回")
    check(result.get("frame") is not None, "恢复后读到帧")
    check(result.get("elapsed", 9) < 1.0, "恢复无长时间阻塞",
          "%.3fs" % result.get("elapsed", -1))
    check(src.pos > pos_before, "恢复后帧号继续推进", str(src.pos))
    src.release()

    # ---- 实时节拍模式：恢复后不能为追进度跳帧 -----------------------------
    src3 = open_source("video:" + VIDEO, {}, video_loop=False, realtime=True)
    for _ in range(3):
        src3.read()
    src3.pause()
    time.sleep(0.35)
    src3.resume()
    dropped_before = src3.dropped
    frame3 = src3.read()
    check(frame3 is not None, "realtime 恢复后读到帧")
    check(src3.dropped == dropped_before, "恢复后不跳帧",
          "%d -> %d" % (dropped_before, src3.dropped))
    src3.release()

    # ---- UI 按钮 ---------------------------------------------------------
    from PySide6.QtWidgets import QApplication
    from pkbattle.ui_qt.app import App

    app = QApplication(sys.argv)
    win = App()
    win.show()
    QApplication.processEvents()

    src2 = open_source("video:" + VIDEO, {}, video_loop=False, realtime=False)
    win.src = src2
    win._testing = True
    win.btn_test_pause.setEnabled(True)

    win.btn_test_pause.click()          # 暂停
    QApplication.processEvents()
    check(src2.paused, "按钮点击后进入暂停")
    check(win.btn_test_pause.text() == "继续", "按钮文案变「继续」",
          win.btn_test_pause.text())
    check("暂停" in win.lbl_state.text(), "状态栏提示已暂停",
          win.lbl_state.text())

    win.btn_test_pause.click()          # 继续
    QApplication.processEvents()
    check(not src2.paused, "再次点击后继续播放")
    check(win.btn_test_pause.text() == "暂停", "按钮文案变回「暂停」")
    src2.release()
    win.close()
    app.quit()

    print("pause: %d failed" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
