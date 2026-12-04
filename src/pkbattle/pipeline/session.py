"""一局对战 = 一个 txt。

命名: <prefix>_<YYYYMMDD_HHMMSS>_<mode>.txt
内容: 可选首行 "# 时间 模式", 之后一行一条战斗文本。

★ 文件是**惰性创建**的: 只有真正写进第一条有效文本时才落盘。
   准备阶段的「双打对战」文字在对局结束后还会再出现一次, 会误触发一次「新对局」;
   这种整局没记录到任何内容的对局不该在 logs/ 里留下只有表头的空 txt。
"""
import datetime
import os
import time

_MODE_CN = {"double": "双打对战", "single": "单打对战", "unknown": "未知模式"}

# 进程内已分配过的日志路径: 同一秒内连开两局时避免互相覆盖
# (空对局的文件根本没建出来, 光靠 os.path.exists 挡不住重名)
_RESERVED = set()


class BattleSession:
    def __init__(self, log_dir, mode="unknown", prefix="battle",
                 include_header=True, with_timestamp=False, flush_each=True):
        self.mode = mode
        self.count = 0
        self.started = time.time()
        self.include_header = include_header
        self.with_timestamp = with_timestamp
        self.flush_each = flush_each
        self._fh = None                  # 惰性打开: 第一条文本来了才建文件
        self.path = self._pick_path(log_dir, prefix, mode)

    # ---- 路径 ------------------------------------------------------------
    @staticmethod
    def _pick_path(log_dir, prefix, mode):
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        base = "%s_%s_%s" % (prefix, stamp, mode)
        path = os.path.join(log_dir, base + ".txt")
        seq = 2
        key = os.path.normcase(os.path.abspath(path))
        while os.path.exists(path) or key in _RESERVED:
            path = os.path.join(log_dir, "%s_%d.txt" % (base, seq))
            seq += 1
            key = os.path.normcase(os.path.abspath(path))
        _RESERVED.add(key)
        return path

    @property
    def filename(self):
        return os.path.basename(self.path)

    @property
    def empty(self):
        """整局一行都没记录到（识别失败 / 误触发）。"""
        return self.count == 0

    # ---- 写 --------------------------------------------------------------
    def _open(self):
        folder = os.path.dirname(self.path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        self._fh = open(self.path, "w", encoding="utf-8", newline="\n")
        if self.include_header:
            self._fh.write("# %s  %s\n" % (
                datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                _MODE_CN.get(self.mode, self.mode)))
            self._fh.flush()

    def add(self, text):
        text = (text or "").strip()
        if not text:
            return False
        if self._fh is None:
            self._open()                 # 建文件失败由调用方的 _guard 兜底报错
        line = text
        if self.with_timestamp:
            elapsed = int(time.time() - self.started)
            line = "[%02d:%02d] %s" % (elapsed // 60, elapsed % 60, text)
        self._fh.write(line + "\n")
        if self.flush_each:
            self._fh.flush()
        self.count += 1
        return True

    # ---- 收尾 ------------------------------------------------------------
    def close(self):
        try:
            if self._fh is not None:
                self._fh.flush()
                self._fh.close()
        except Exception:
            pass
        self._fh = None

    def discard(self):
        """放弃这一局: 不留 txt, 也不留同名的 sidecar json（队伍快照）。"""
        self.close()
        for path in (self.path, os.path.splitext(self.path)[0] + ".json"):
            try:
                if os.path.exists(path):
                    os.remove(path)
            except OSError:
                pass
