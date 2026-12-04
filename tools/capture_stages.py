"""
capture_stage.py — 采集各阶段的参考样本 + 实时阶段识别演示

用法:
    # 采集样本(窗口模式)
    python capture_stage.py --window "SysDVR-Client" --out stage_samples
    # 采集样本(摄像头)
    python capture_stage.py --camera 0 --out stage_samples
    # 离线测试(用已有截图)
    python capture_stage.py --test 2.PNG

操作:
    数字键 1~9  -> 把当前帧存到对应阶段的样本目录
    空格        -> 实时显示当前识别出的阶段
    q / ESC     -> 退出
"""

import io
import os
import sys
import time
import argparse

import numpy as np
import cv2

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from pkbattle.perception.stage import StageClassifier, StageTracker, STAGE_RULES

# 数字键 -> 阶段名(按实际游戏界面自行增删)
KEY_STAGES = {
    "1": "battle",          # 战斗主界面
    "2": "battle_menu",     # 战斗指令菜单
    "3": "move_select",     # 招式选择
    "4": "switch",          # 换人
    "5": "item",            # 道具
    "6": "cinematic",       # 过场动画
    "7": "dialog",          # 对话
    "8": "menu",            # 主菜单
    "9": "loading",         # 加载
    "0": "result",          # 结算
}


def open_source(args):
    """返回 (读取函数, 释放函数)。读取函数返回 (ok, frame)。"""
    if args.camera is not None:
        cap = cv2.VideoCapture(args.camera)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)

        def read():
            return cap.read()
        return read, cap.release

    if args.window:
        import win32gui
        import win32ui
        from ctypes import windll

        hwnd = win32gui.FindWindow(None, args.window)
        if not hwnd:
            hwnd = _find_prefix(args.window)
        if not hwnd:
            print("找不到窗口:", args.window); sys.exit(1)
        l, t, r, b = win32gui.GetWindowRect(hwnd)
        w, h = r - l, b - t
        hwndDC = win32gui.GetWindowDC(hwnd)
        mfcDC = win32ui.CreateDCFromHandle(hwndDC)
        saveDC = mfcDC.CreateCompatibleDC()
        bmp = win32ui.CreateBitmap()
        bmp.CreateCompatibleBitmap(mfcDC, w, h)
        saveDC.SelectObject(bmp)

        def read():
            saveDC.BitBlt((0, 0), (w, h), mfcDC, (0, 0), win32ui.PY_WINGDI)
            info = bmp.GetInfo()
            bits = bmp.GetBitmapBits(True)
            arr = np.frombuffer(bits, dtype=np.uint8).reshape(info["bmHeight"], info["bmWidth"], 4)
            return True, arr[:, :, :3].copy()
        return read, (lambda: (saveDC.DeleteDC(), mfcDC.DeleteDC(),
                                win32gui.ReleaseDC(hwnd, hwndDC), bmp.DeleteObject()))

    # 回退: dxcam
    try:
        import dxcam
        cam = dxcam.create(output_idx=args.device, output_color="BGR")

        def read():
            f = cam.grab()
            return (f is not None), f
        return read, cam.release
    except Exception as e:
        print("没有可用的采集源:", e); sys.exit(1)


def _find_prefix(prefix):
    import win32gui
    found = {}

    def cb(hwnd, _):
        if win32gui.IsWindowVisible(hwnd):
            if win32gui.GetWindowText(hwnd).startswith(prefix):
                found["h"] = hwnd
        return True
    win32gui.EnumWindows(cb, None)
    return found.get("h")


def draw_hud(frame, stage, conf, scores, hint=""):
    vis = frame.copy()
    cv2.putText(vis, "stage=%s  conf=%.2f" % (stage, conf), (12, 34),
                cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 255, 0), 2)
    y = 70
    for k, v in list(scores.items())[:4]:
        cv2.putText(vis, "  %-12s %.3f" % (k, v), (12, y),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 1)
        y += 28
    if hint:
        cv2.putText(vis, hint, (12, vis.shape[0] - 16),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 200, 255), 2)
    return vis


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--window", help="窗口标题(支持前缀匹配)")
    ap.add_argument("--camera", type=int, help="摄像头序号")
    ap.add_argument("--device", type=int, default=0, help="dxcam 设备号")
    ap.add_argument("--out", default="stage_samples", help="样本输出目录")
    ap.add_argument("--width", type=int, default=1920)
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--test", help="离线测试用的图片")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    clf = StageClassifier(args.out)
    trk = StageTracker(need=3, min_score=0.6)

    if args.test:
        img = cv2.imread(args.test)
        stage, conf, scores = clf.predict(img)
        print("阶段=%s 置信=%.3f" % (stage, conf))
        for k, v in sorted(scores.items(), key=lambda kv: -kv[1]):
            print("   %-12s %.3f" % (k, v))
        return

    read, release = open_source(args)
    print("=== 采集阶段样本 ===")
    for k, s in KEY_STAGES.items():
        print("   [%s] -> %s" % (k, s))
    print("按数字键存样本, q 退出")

    n = 0
    try:
        while True:
            ok, frame = read()
            if not ok or frame is None:
                time.sleep(0.01); continue
            sig = clf.signature(frame)
            stage, conf, scores = clf.predict(sig)
            stable = trk.update(stage, conf)
            hint = "stable=%s | " % stable + " ".join("[%s]%s" % (k, v) for k, v in KEY_STAGES.items())
            cv2.imshow("stage capture", draw_hud(frame, stage, conf, scores, hint))
            k = cv2.waitKey(1) & 0xFF
            if k in (ord("q"), 27):
                break
            ch = chr(k) if 32 <= k < 127 else ""
            if ch in KEY_STAGES:
                fn = clf.add_sample(KEY_STAGES[ch], frame, name="s%04d.png" % n)
                n += 1
                print("  saved %s -> %s" % (KEY_STAGES[ch], fn))
    finally:
        release()
        cv2.destroyAllWindows()
    print("共保存 %d 个样本到 %s" % (n, args.out))


if __name__ == "__main__":
    main()
