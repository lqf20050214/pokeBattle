"""图片读写工具。

cv2.imread / cv2.imwrite 在**中文或含空格/特殊字符的路径**下会静默失败
(返回 None / False), 而 Windows 用户的截图目录几乎一定带中文。
必须走 np.fromfile + cv2.imdecode / np.tofile + cv2.imencode。
"""
import numpy as np

import cv2


def imread_unicode(path, flags=cv2.IMREAD_COLOR):
    """读一张图, 失败返回 None(不抛异常)。

    flags 默认 IMREAD_COLOR; 需要保留 alpha(精灵立绘)时传 cv2.IMREAD_UNCHANGED。
    """
    try:
        data = np.fromfile(path, dtype=np.uint8)
        if data.size == 0:
            return None
        return cv2.imdecode(data, flags)
    except Exception:
        return None


def imwrite_unicode(path, img):
    """写一张图, 返回是否成功。"""
    if img is None:
        return False
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else "png"
    if ext not in ("png", "jpg", "jpeg", "bmp", "webp"):
        ext = "png"
    try:
        ok, buf = cv2.imencode("." + ext, img)
        if not ok:
            return False
        buf.tofile(path)
        return True
    except Exception:
        return False
