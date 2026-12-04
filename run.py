"""pokeBattle 入口。

用法:
    python run.py                      使用摄像头(界面里选)
    python run.py --source image:2.PNG 调试: 静态图
    python run.py --source video:a.mp4 调试: 视频
"""
import argparse
import faulthandler
import os
import sys
import traceback

if getattr(sys, "frozen", False):
    # PyInstaller: __file__ 在 _internal 下, 日志要落在 exe 同级(与 config.LOG_DIR 一致)
    HERE = os.path.dirname(os.path.abspath(sys.executable))
else:
    HERE = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(HERE, "logs")
sys.path.insert(0, os.path.join(HERE, "src"))

# pythonw 启动时没有控制台，异常/原生崩溃写到 logs/crash.log。
_crash_file = None
try:
    os.makedirs(LOG_DIR, exist_ok=True)
    _crash_file = open(os.path.join(LOG_DIR, "crash.log"), "a",
                       encoding="utf-8", buffering=1)
    faulthandler.enable(file=_crash_file, all_threads=True)
except Exception:
    pass

# Windows: 视频文件优先 Media Foundation；MSMF 打不开时 camera.py 会自动
# 回退 FFmpeg（Win Server / N 版常缺 MF 的 H.264 解码器）。
# ⚠️ 不要设置 OPENCV_VIDEOIO_PRIORITY_FFMPEG=0 —— 它会把 FFmpeg 后端整个
# 禁用（连显式 CAP_FFMPEG 都打不开），回退逻辑就失效了。
# 这行只影响 CAP_ANY 的默认选择，必须在任何 cv2 import 之前设置。
os.environ.setdefault("OPENCV_VIDEOIO_PRIORITY_MSMF", "1")


def main():
    parser = argparse.ArgumentParser(description="pokeBattle - 战斗文本识别 Demo")
    parser.add_argument("--source", default=None,
                        help="调试用: image:路径 或 video:路径 (不指定则用摄像头)")
    args = parser.parse_args()

    # 唯一入口：PySide6 主窗口（旧 Tk 版已下线）
    from pkbattle.ui_qt.app import main as qt_main
    return qt_main(source_spec=args.source)


def _write_crash():
    try:
        with open(os.path.join(LOG_DIR, "crash.log"), "a",
                  encoding="utf-8") as fh:
            fh.write("\n===== %s =====\n" % __import__("datetime").datetime.now())
            traceback.print_exc(file=fh)
    except Exception:
        pass


if __name__ == "__main__":
    try:
        main()
    except Exception:
        _write_crash()
        raise
