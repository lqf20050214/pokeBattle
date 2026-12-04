"""重建 ResNet50 参考特征的进度窗（Qt 版）。

线程铁律不变：工作线程只往队列写进度，主线程 QTimer 轮询刷新。
重建不支持中途取消；窗口不可关闭，跑完/出错后自动关闭。
"""
import queue
import threading

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QDialog, QLabel, QMessageBox, QProgressBar,
                               QVBoxLayout)

_GROUP_CN = {"white": "白底口径", "bg": "卡片底色口径"}


class FeatureRebuildProgress(QDialog):
    """后台跑 feature_build.rebuild_features()，完成后回调 on_done(result)。"""

    def __init__(self, parent=None, on_done=None, on_finish=None):
        super().__init__(parent)
        self.setWindowTitle("重新生成 ResNet50 特征")
        self.setModal(True)
        self.setFixedWidth(420)
        self.on_done = on_done
        self.on_finish = on_finish
        self._result = None
        self._error = None
        self._q = queue.Queue()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        self.lbl = QLabel("准备中…（加载 ONNX 模型）")
        layout.addWidget(self.lbl)
        self.pb = QProgressBar()
        self.pb.setRange(0, 100)
        layout.addWidget(self.pb)

        self._thread = threading.Thread(target=self._work, daemon=True)
        self._thread.start()
        self._timer = QTimer(self)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self._poll)
        self._timer.start()

    def closeEvent(self, event):
        # 重建期间不允许关闭（对齐 Tk 版 protocol("WM_DELETE_WINDOW", no-op)）
        if self._thread.is_alive():
            event.ignore()
            return
        event.accept()

    def _work(self):
        from ..team import feature_build

        def progress(done, total, group):
            self._q.put((done, total, group))

        try:
            self._result = feature_build.rebuild_features(progress=progress)
            self._result["manifest"] = feature_build.update_manifest()
        except Exception as exc:
            self._error = exc

    def _poll(self):
        while True:
            try:
                done, total, group = self._q.get_nowait()
            except queue.Empty:
                break
            if total > 0:
                pct = int(done * 100.0 / total)
                self.pb.setValue(pct)
                self.lbl.setText("正在计算特征… %d%%（%d/%d，%s）"
                                 % (pct, done, total,
                                    _GROUP_CN.get(group, "准备中")))

        if self._thread.is_alive():
            return

        self._timer.stop()
        self.accept()
        if self._error is not None:
            QMessageBox.critical(self.parentWidget() or self, "重建失败",
                                 str(self._error))
        elif self.on_done and self._result:
            self.on_done(self._result)
        if self.on_finish:
            self.on_finish()
