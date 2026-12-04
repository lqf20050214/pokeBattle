"""采集到识别 之间的最新帧交换点。

只保留最新一帧: 采集线程覆盖写, 识别/预览线程按需读。
比 Queue 更适合"只关心最新帧"的场景(不排队、不滞后)。
"""
import threading


class FrameHub:
    def __init__(self):
        self._lock = threading.Lock()
        self._frame = None
        self._fid = 0

    def put(self, frame):
        with self._lock:
            self._frame = frame
            self._fid += 1

    def get(self):
        """返回 (frame, frame_id)。frame 可能为 None。"""
        with self._lock:
            return self._frame, self._fid

    @property
    def frame_id(self):
        with self._lock:
            return self._fid
