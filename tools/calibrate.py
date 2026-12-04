"""
calibrate.py — 交互式标定战斗日志 / 血量条 的 ROI 坐标

用法:
    python calibrate.py <图片路径> [输出json]

操作:
    左键拖动  -> 框选一个区域(按提示依次标: 战斗日志 / 己方血条 / 对方血条)
    r          -> 重画当前区域
    1/2/3      -> 直接切到对应槽位
    s          -> 保存并退出
    q          -> 不保存退出
"""
import io
import sys
import json
import cv2
import numpy as np

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

SLOTS = ["log", "hp_self", "hp_foe"]
LABELS = {"log": "战斗日志(左下)", "hp_self": "己方血条", "hp_foe": "对方血条(右上)"}

state = {"slot": 0, "start": None, "cur": None, "rois": {}}
img = None
scale = 1.0


def on_mouse(event, x, y, flags, param):
    if event == cv2.EVENT_LBUTTONDOWN:
        state["start"] = (x, y)
    elif event == cv2.EVENT_LBUTTONUP and state["start"]:
        state["cur"] = (state["start"], (x, y))
        state["rois"][SLOTS[state["slot"]]] = state["cur"]
        state["start"] = None


def draw():
    vis = img.copy()
    for name, (p1, p2) in state["rois"].items():
        x1, y1 = p1; x2, y2 = p2
        cv2.rectangle(vis, (x1, y1), (x2, y2), (0, 255, 255), 2)
        cv2.putText(vis, "%s [%d,%d,%d,%d]" % (name, x1, y1, x2 - x1, y2 - y1),
                    (x1, max(15, y1 - 6)), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2)
    slot = SLOTS[state["slot"]]
    cv2.putText(vis, "Now selecting: %s   (1/2/3 switch, r redo, s save, q quit)" % LABELS[slot],
                (10, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 255, 0), 2)
    if state["start"]:
        cv2.rectangle(vis, state["start"], state["cur"] or state["start"], (255, 255, 255), 1)
    return vis


def main():
    global img, scale
    path = sys.argv[1]
    out = sys.argv[2] if len(sys.argv) > 2 else "ocr_rois.json"
    img = cv2.imread(path)
    if img is None:
        print("读不到图片:", path); return
    H, W = img.shape[:2]
    maxw = 1400
    if W > maxw:
        scale = maxw / W
        img = cv2.resize(img, (int(W * scale), int(H * scale)))
    print("原图 %dx%d, 显示缩放 %.3f (标注坐标会自动换算回原图)" % (W, H, scale))
    cv2.namedWindow("calibrate", cv2.WINDOW_NORMAL)
    cv2.setMouseCallback("calibrate", on_mouse)
    while True:
        cv2.imshow("calibrate", draw())
        k = cv2.waitKey(30) & 0xFF
        if k in (ord("q"), 27):
            break
        if k == ord("s"):
            cfg = {}
            for name, (p1, p2) in state["rois"].items():
                x1, y1 = int(p1[0] / scale), int(p1[1] / scale)
                x2, y2 = int(p2[0] / scale), int(p2[1] / scale)
                cfg[name] = [x1, y1, x2 - x1, y2 - y1]
            with open(out, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=1)
            print("已保存", out, cfg)
            break
        if k in (ord("1"), ord("2"), ord("3")):
            state["slot"] = int(chr(k)) - 1
        if k == ord("r"):
            state["rois"].pop(SLOTS[state["slot"]], None)
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
