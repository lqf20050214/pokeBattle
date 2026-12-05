"""摄像头 / 采集卡 / OBS 虚拟摄像头 的枚举与读取。

三者都是 UVC 设备, 统一走 cv2.VideoCapture(index)。
Windows 下用 DirectShow: 打开快, 且能正确设置 MJPG / 分辨率 / 帧率。

⚠️ 1080p30 必须开 MJPG。很多 USB 摄像头/采集卡在 YUY2 下会被降到 5~10fps。
"""
import os
import sys
import threading
import time

import cv2

from .imutil import imread_unicode

def _pick_camera_backend():
    """按平台选摄像头后端。

    ⚠️ 不能写 getattr(cv2, 'CAP_DSHOW', cv2.CAP_ANY)：CAP_DSHOW 这个常量在
    macOS/Linux 上同样存在（值 700），只是对应后端无效，getattr 会拿到 700
    而不是回退到默认，导致探测/打开全部失败。必须显式按平台判断。
    """
    if os.name == "nt":
        return getattr(cv2, "CAP_DSHOW", cv2.CAP_ANY)
    if sys.platform == "darwin":
        return getattr(cv2, "CAP_AVFOUNDATION", cv2.CAP_ANY)
    # Linux: V4L2（若可用），否则默认
    return getattr(cv2, "CAP_V4L2", cv2.CAP_ANY)


_BACKEND = _pick_camera_backend()
_VIDEO_EXT = (".mp4", ".avi", ".mkv", ".mov", ".flv", ".webm", ".ts", ".m4v")


def _try_video_backend(path, backend):
    """用指定后端打开视频，并实际读一帧确认能解码（isOpened 不代表能出帧）。"""
    try:
        cap = cv2.VideoCapture(path, backend)
    except Exception:
        return None
    try:
        if not cap.isOpened():
            cap.release()
            return None
        ok, frame = cap.read()
        if not ok or frame is None:
            cap.release()
            return None
        # 读掉的那一帧还回去；个别容器不支持 seek，失败也不影响使用
        try:
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
        except Exception:
            pass
        return cap
    except Exception:
        try:
            cap.release()
        except Exception:
            pass
        return None


def _open_video(path):
    """Windows 上优先 Media Foundation，失败再回退 FFmpeg。

    为什么要回退：Windows Server / N 版等系统可能没有安装 Media Foundation
    的 H.264 解码器，MSMF 会直接 isOpened=False，导致所有 MP4 都被判成
    "无法解码"。FFmpeg 自带解码器，能兜住这种情况。

    为什么以前不回退：OpenCV 4.14 的 FFmpeg 在视频结束/释放时会触发原生
    0xc0000005。当前环境（opencv 5.0）实测 读到结尾 + release 均正常，
    所以恢复回退，并且先读一帧校验，避免"能打开但出不了帧"的假成功。
    """
    if os.name != "nt":
        return cv2.VideoCapture(path)

    for name in ("CAP_MSMF", "CAP_FFMPEG"):
        backend = getattr(cv2, name, None)
        if backend is None:
            continue
        cap = _try_video_backend(path, backend)
        if cap is not None:
            return cap
    # 两边都不行：交回默认后端（通常仍会失败，调用方按 ok=False 报错）
    return cv2.VideoCapture(path)

# OpenCV 探测不存在设备时会刷一堆 WARN, 关掉
try:
    cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)
except Exception:
    pass


def list_cameras(max_index=9, backend=None, width=0, height=0):
    """探测 0..max_index 上能出帧的设备。

    width/height 传了就先把分辨率设上去再读, 这样列出来的分辨率才是真实可用值
    (不设的话多数设备只报 640x480)。

    Returns:
        [{"index": 0, "width": 1920, "height": 1080, "fps": 30.0}, ...]
    """
    backend = _BACKEND if backend is None else backend
    found = []
    for idx in range(int(max_index) + 1):
        cap = cv2.VideoCapture(idx, backend)
        try:
            if not cap.isOpened():
                continue
            if width and height:
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, int(width))
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, int(height))
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            found.append({
                "index": idx,
                "width": int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)) or int(frame.shape[1]),
                "height": int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) or int(frame.shape[0]),
                "fps": round(float(cap.get(cv2.CAP_PROP_FPS) or 0.0), 1),
            })
        except Exception:
            continue
        finally:
            try:
                cap.release()
            except Exception:
                pass
    return found


class Camera:
    """单个摄像头设备。"""

    name = "camera"

    def __init__(self, index=0, width=1920, height=1080, fps=30, fourcc="MJPG"):
        self.index = int(index)
        self.cap = cv2.VideoCapture(self.index, _BACKEND)
        # 顺序很重要: 先 FOURCC, 再分辨率, 最后帧率
        if fourcc:
            try:
                self.cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*fourcc[:4]))
            except Exception:
                pass
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, int(width))
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, int(height))
        try:
            self.cap.set(cv2.CAP_PROP_FPS, int(fps))
        except Exception:
            pass
        try:
            self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:
            pass

    @property
    def ok(self):
        return bool(self.cap is not None and self.cap.isOpened())

    def actual_size(self):
        if not self.ok:
            return (0, 0)
        return (int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
                int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))

    def read(self):
        if not self.ok:
            return None
        ok, frame = self.cap.read()
        if not ok or frame is None:
            return None
        return frame

    def release(self):
        try:
            if self.cap is not None:
                self.cap.release()
        except Exception:
            pass
        self.cap = None


class FileSource:
    """调试 / 测试用: 从图片 / 视频文件喂帧, 免摄像头也能验证整条链路。

    用法:
        FileSource("sample.png")                    静态图, 5fps 重复喂
        FileSource("battle.mp4")                    按视频帧率播放, 循环
        FileSource("battle.mp4", loop=False)        播完置 eof, 不循环
        FileSource("battle.mp4", realtime=False)    不按时间轴节拍(最快速度跑)

    ★ 为什么要按「时间轴」而不是「读一帧睡 1/fps」:
      旧写法把解码耗时(exe/ffmpeg 每帧 5~10ms)叠加在 sleep 之上, 30fps 的视频
      实际只跑到 ~21fps, 107 秒的视频要 145 秒才放完。识别侧的状态机是按**墙钟**
      (poll_ms / clear_ms)走的, 播放变慢会让测试结果与真机不一致。
      现在用 perf_counter 对齐到「下一帧应该出现的时刻」, 落后超过 max_lag 才跳帧。
    """

    name = "file"

    def __init__(self, path, loop=True, realtime=True, max_lag=0.2):
        self.path = path
        self.loop = loop
        self.realtime = realtime
        self.max_lag = max(0.0, float(max_lag))
        ext = os.path.splitext(path)[1].lower()
        self.is_video = ext in _VIDEO_EXT
        self.cap = None
        self.img = None
        self.pos = 0            # 已消费的帧数
        self.total_frames = 0
        self.eof = False
        self.dropped = 0        # 为追上时间轴而跳过的帧数
        self._t0 = None
        # 暂停（测试视频逐帧核对时用）：置位后 read() 阻塞、不推进 pos
        self._paused = threading.Event()
        self._released = False
        if self.is_video:
            self.cap = _open_video(path)
            self.fps = float(self.cap.get(cv2.CAP_PROP_FPS) or 25.0)
            if not (1.0 <= self.fps <= 240.0):
                self.fps = 25.0
            self.total_frames = int(self.cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            self._size = (int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
                          int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
        else:
            self.img = imread_unicode(path)
            self.fps = 5.0
            self._size = (0, 0) if self.img is None else (self.img.shape[1], self.img.shape[0])

    @property
    def ok(self):
        if self.is_video:
            return bool(self.cap is not None and self.cap.isOpened())
        return self.img is not None

    def actual_size(self):
        return self._size

    # ---- 进度(给界面用; 只在主线程读, 值本身是 int/float, 竞争无害) --------
    @property
    def duration_s(self):
        if not self.is_video or self.fps <= 0:
            return 0.0
        return self.total_frames / self.fps

    @property
    def elapsed_s(self):
        if not self.is_video or self.fps <= 0:
            return 0.0
        return self.pos / self.fps

    @property
    def progress(self):
        if not self.is_video or self.total_frames <= 0:
            return 0.0
        return min(1.0, self.pos / float(self.total_frames))

    # ---- 暂停 / 继续（测试视频核对画面时用） --------------------------------
    @property
    def paused(self):
        return self._paused.is_set()

    def pause(self):
        if self.is_video:
            self._paused.set()

    def resume(self):
        if not self._paused.is_set():
            return
        self._paused.clear()
        # 重新对齐时间轴：否则恢复后会为「追进度」一次性跳掉几十帧
        if self._t0 is not None and self.fps > 0:
            self._t0 = time.perf_counter() - self.pos / self.fps

    def read(self):
        if not self.is_video:
            time.sleep(0.2)
            return None if self.img is None else self.img.copy()

        # 暂停时阻塞在这里：不读帧、不推进 pos、界面停在当前帧
        while self._paused.is_set() and not self._released:
            time.sleep(0.03)
        if self._released:
            return None
        if self.eof:
            return None
        if self._t0 is None:
            self._t0 = time.perf_counter()

        if self.realtime:
            target = self._t0 + self.pos / self.fps
            lag = time.perf_counter() - target
            if lag > self.max_lag:                 # 落后太多 -> 跳帧追上, 别越拖越远
                skip = min(int(lag * self.fps), 120)
                for _ in range(skip):
                    if not self.cap.grab():
                        break
                    self.pos += 1
                    self.dropped += 1
            target = self._t0 + self.pos / self.fps
            now = time.perf_counter()
            if target > now:
                time.sleep(target - now)

        ok, frame = self.cap.read()
        if not ok:
            if self.loop:
                self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                self.pos = 0
                self._t0 = None
                ok, frame = self.cap.read()
            if not ok:
                self.eof = True
                return None
        self.pos += 1
        return frame

    def release(self):
        self._released = True
        self._paused.clear()          # 唤醒可能阻塞在 read() 里的采集线程
        try:
            if self.cap is not None:
                self.cap.release()
        except Exception:
            pass
        self.cap = None


def open_source(spec, camera_cfg=None, video_loop=True, realtime=True):
    """spec:
        None / "camera"      用 camera_cfg 里的 index
        "image:路径"         调试
        "video:路径"         调试 / 测试(可指定是否循环、是否按时间轴节拍)
    """
    camera_cfg = camera_cfg or {}
    if spec and spec.startswith("image:"):
        return FileSource(spec.split(":", 1)[1])
    if spec and spec.startswith("video:"):
        return FileSource(spec.split(":", 1)[1], loop=video_loop, realtime=realtime)
    return Camera(
        index=camera_cfg.get("index", 0),
        width=camera_cfg.get("width", 1920),
        height=camera_cfg.get("height", 1080),
        fps=camera_cfg.get("fps", 30),
        fourcc=camera_cfg.get("fourcc", "MJPG"),
    )
