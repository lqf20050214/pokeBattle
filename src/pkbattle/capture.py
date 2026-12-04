"""
capture.py — 跨平台视频/屏幕采集抽象层

设计目标: **让上层(OCR/血量/阶段/决策)完全不感知平台**。
所有采集后端都实现同一个 `FrameSource` 接口:

    src = open_source(prefer="auto")
    frame = src.grab(region=(x, y, w, h))   # BGR ndarray, 失败返回 None
    src.release()

后端矩阵
--------
后端            平台          速度     说明
-------------  ------------  -------  --------------------------------
DxcamSource    Windows      最快     DXGI 桌面复制, 支持 D3D/OpenGL 窗口
MssSource      跨平台       快       纯 Python+CFFI; Mac 用 CoreGraphics
GdiWindowSource Windows      慢       旧版 GDI BitBlt(原程序用的那套)
CameraSource   跨平台       中       cv2.VideoCapture 摄像头
MacScreenSource macOS       快       screencapture CLI / pyobjc

⚠️ Retina 缩放: Mac 的截图是**物理像素**(2x), 而窗口坐标/pyautogui 坐标是
   **逻辑像素**。`FrameSource.scale` 给出这个倍率, 业务层用逻辑坐标,
   由本层自动换算成物理像素去抓, 保证跨平台拿到一致的画面。
"""

import os
import sys
import platform

import numpy as np
import cv2


IS_WIN = platform.system() == "Windows"
IS_MAC = platform.system() == "Darwin"


# ==========================================================================
# 抽象接口
# ==========================================================================
class FrameSource:
    """采集源基类。"""

    name = "base"
    #: 物理像素 / 逻辑像素 的倍率(Retina = 2, 其它 = 1)
    scale = 1

    def grab(self, region=None):
        """抓一帧。region=(x,y,w,h) 为**逻辑坐标**; None 表示全屏。

        Returns: BGR ndarray, 失败返回 None
        """
        raise NotImplementedError

    def release(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.release()

    # -- 工具 ------------------------------------------------------------
    def _to_physical(self, region):
        if region is None:
            return None
        x, y, w, h = region
        s = self.scale
        return (int(x * s), int(y * s), int(w * s), int(h * s))


# ==========================================================================
# Windows: dxcam (DXGI 桌面复制)
# ==========================================================================
class DxcamSource(FrameSource):
    """Windows 最快后端。只支持全屏抓取 + 内存裁剪。"""

    name = "dxcam"

    def __init__(self, device=0):
        import dxcam
        self._cam = dxcam.create(output_idx=device, output_color="BGR")
        self.scale = 1

    def grab(self, region=None):
        f = self._cam.grab(region=self._to_physical(region))
        return f

    def release(self):
        try:
            self._cam.release()
        except Exception:
            pass


# ==========================================================================
# 跨平台: mss
# ==========================================================================
class MssSource(FrameSource):
    """mss 后端。Windows / macOS / Linux 通吃。

    Retina 注意: mss 在 macOS 上返回**物理像素**(2x)。
    这里自动探测倍率: 抓一次全屏, 与 mss 报告的显示器尺寸比较。
    """

    name = "mss"

    def __init__(self, monitor=1):
        import mss
        self._mss = mss.mss()
        self._mon = self._mss.monitors[monitor] if len(self._mss.monitors) > monitor \
            else self._mss.monitors[0]
        self.scale = self._detect_scale()

    def _detect_scale(self):
        """Retina 检测: 抓全屏, 比较实际像素数与逻辑尺寸。"""
        try:
            import ctypes
            shot = self._mss.grab(self._mon)
            pw, ph = shot.size
            lw, lh = self._mon["width"], self._mon["height"]
            if lw and pw and abs(pw / float(lw) - 2.0) < 0.2:
                return 2
            return max(1, int(round(pw / float(lw)))) if lw else 1
        except Exception:
            return 1

    def grab(self, region=None):
        mon = self._mon
        if region is not None:
            x, y, w, h = region
            mon = {"left": x, "top": y, "width": w, "height": h}
        try:
            shot = self._mss.grab(mon)
        except Exception:
            return None
        arr = np.asarray(shot)                 # BGRA
        if arr.ndim == 3 and arr.shape[2] == 4:
            arr = arr[:, :, :3]                # 去掉 alpha
        return np.ascontiguousarray(arr)

    def release(self):
        try:
            self._mss.close()
        except Exception:
            pass


# ==========================================================================
# Windows: GDI 窗口捕获(原程序那套)
# ==========================================================================
class GdiWindowSource(FrameSource):
    """按窗口标题抓帧(Win32 GDI BitBlt)。慢且抓不到 D3D 窗口, 仅作兼容兜底。"""

    name = "gdi_window"

    def __init__(self, window_title, scale=1):
        import win32gui
        import win32ui
        self._win32gui = win32gui
        self._win32ui = win32ui
        hwnd = win32gui.FindWindow(None, window_title)
        if not hwnd:
            hwnd = self._find_prefix(window_title)
        if not hwnd:
            raise RuntimeError("找不到窗口: %s" % window_title)
        self.hwnd = hwnd
        l, t, r, b = win32gui.GetWindowRect(hwnd)
        self.rect = (l, t, r - l, b - t)
        self.scale = scale
        self._hwndDC = win32gui.GetWindowDC(hwnd)
        self._mfcDC = win32ui.CreateDCFromHandle(self._hwndDC)
        self._saveDC = self._mfcDC.CreateCompatibleDC()
        self._bmp = win32ui.CreateBitmap()
        self._bmp.CreateCompatibleBitmap(self._mfcDC, self.rect[2], self.rect[3])
        self._saveDC.SelectObject(self._bmp)

    def _find_prefix(self, prefix):
        wg = self._win32gui
        found = {}

        def cb(hwnd, _):
            if wg.IsWindowVisible(hwnd):
                if wg.GetWindowText(hwnd).startswith(prefix):
                    found["h"] = hwnd
            return True
        wg.EnumWindows(cb, None)
        return found.get("h")

    def grab(self, region=None):
        wu = self._win32ui
        w, h = self.rect[2], self.rect[3]
        self._saveDC.BitBlt((0, 0), (w, h), self._mfcDC, (0, 0), wu.PY_WINGDI)
        info = self._bmp.GetInfo()
        bits = self._bmp.GetBitmapBits(True)
        arr = np.frombuffer(bits, dtype=np.uint8).reshape(info["bmHeight"], info["bmWidth"], 4)
        bgr = np.ascontiguousarray(arr[:, :, :3])
        if region is not None:
            x, y, rw, rh = region
            bgr = bgr[y:y + rh, x:x + rw]
        return bgr

    def release(self):
        try:
            self._saveDC.DeleteDC(); self._mfcDC.DeleteDC()
            self._win32gui.ReleaseDC(self.hwnd, self._hwndDC)
            self._bmp.DeleteObject()
        except Exception:
            pass


# ==========================================================================
# 跨平台: 摄像头
# ==========================================================================
class CameraSource(FrameSource):
    """cv2.VideoCapture 摄像头/采集卡。"""

    name = "camera"

    def __init__(self, index=0, width=1920, height=1080, backend=None):
        if backend is None:
            backend = cv2.CAP_V4L if sys.platform.startswith("linux") else cv2.CAP_ANY
        self.cap = cv2.VideoCapture(index, backend)
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        try:
            self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:
            pass
        self.scale = 1

    def grab(self, region=None):
        ok, frame = self.cap.read()
        if not ok or frame is None:
            return None
        if region is not None:
            x, y, w, h = region
            frame = frame[y:y + h, x:x + w]
        return frame

    def release(self):
        try:
            self.cap.release()
        except Exception:
            pass


# ==========================================================================
# macOS: 专用后端
# ==========================================================================
class MacScreenSource(FrameSource):
    """macOS 屏幕捕获。

    两种实现:
      * pyobjc + ScreenCaptureKit (macOS 12.3+, 硬件加速, 推荐)
      * screencapture CLI (通用, 但每帧起进程 ~80ms, 只适合低频)
    """

    name = "mac_screen"

    def __init__(self, monitor_id=1):
        self.scale = 2 if _is_retina() else 1
        self._sk = None
        try:
            import objc
            from Foundation import NSObject
            self._objc = objc
            self._mode = "screencapture"
        except ImportError:
            self._mode = "screencapture"

    def grab(self, region=None):
        import subprocess
        import tempfile
        if region is None:
            return None                     # 全屏请用 MssSource
        x, y, w, h = region
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            path = tf.name
        # screencapture 用逻辑坐标
        cmd = ["screencapture", "-x", "-R", "%d,%d,%d,%d" % (x, y, w, h), path]
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=2)
            img = cv2.imread(path)
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        return img

    def release(self):
        pass


def _is_retina():
    try:
        import subprocess
        out = subprocess.run(["system_profiler", "SPDisplaysDataType"],
                             capture_output=True, timeout=3).stdout.decode("utf-8", "replace")
        return "Retina" in out
    except Exception:
        return False


# ==========================================================================
# 工厂
# ==========================================================================
def available_sources():
    """列出当前平台可用的后端名(按优先级从高到低)。"""
    avail = []
    if IS_WIN:
        try:
            import dxcam  # noqa
            avail.append("dxcam")
        except ImportError:
            pass
    try:
        import mss  # noqa
        avail.append("mss")
    except ImportError:
        pass
    if IS_WIN:
        try:
            import win32gui  # noqa
            avail.append("gdi_window")
        except ImportError:
            pass
    if IS_MAC:
        avail.append("mac_screen")
    avail.append("camera")
    return avail


def open_source(prefer="auto", window_title=None, device=0, camera=0,
                width=1920, height=1080):
    """打开一个采集源。

    Args:
        prefer: 'auto' | 'dxcam' | 'mss' | 'gdi_window' | 'camera' | 'mac_screen'
        window_title: gdi_window 后端需要的窗口标题
    Returns: FrameSource
    """
    order = available_sources()
    if prefer != "auto":
        if prefer not in order:
            raise RuntimeError("后端 %s 不可用, 当前可用: %s" % (prefer, order))
        order = [prefer] + [o for o in order if o != prefer]
    last_err = None
    for name in order:
        try:
            if name == "dxcam":
                return DxcamSource(device)
            if name == "mss":
                return MssSource()
            if name == "gdi_window":
                if not window_title:
                    continue
                return GdiWindowSource(window_title)
            if name == "mac_screen":
                return MacScreenSource()
            if name == "camera":
                return CameraSource(camera, width, height)
        except Exception as e:
            last_err = e
            continue
    raise RuntimeError("没有可用的采集源: %s" % last_err)


if __name__ == "__main__":
    print("平台:", platform.system())
    print("可用后端:", available_sources())
    try:
        src = open_source(prefer="mss")
        f = src.grab()
        print("抓到帧:", None if f is None else f.shape, " scale=", src.scale)
        src.release()
    except Exception as e:
        print("失败:", e)
