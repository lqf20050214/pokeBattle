"""配置加载 + 热加载。

三个配置文件:
    config/rois.json       识别区域(像素坐标, 基于 reference_size)
    config/app.json        摄像头/预览/界面/日志
    config/processes.json  识别节奏与阈值

reload() 比对 mtime, 变了就重读; 读失败保留旧值并记录 last_error。
"""
import json
import os

# pokeBattle/src/pkbattle/config.py -> pokeBattle
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CONFIG_DIR = os.path.join(ROOT, "config")
LOG_DIR = os.path.join(ROOT, "logs")


class ConfigManager:
    FILES = ("rois.json", "app.json", "processes.json",
             "teams.json", "team_layout.json", "log_analysis.json")

    def __init__(self, config_dir=None):
        self.dir = config_dir or CONFIG_DIR
        self._mtimes = {}
        self._data = {}
        self.last_error = None
        self.reload(force=True)

    # ---- 加载 ------------------------------------------------------------
    def reload(self, force=False):
        changed = False
        for name in self.FILES:
            path = os.path.join(self.dir, name)
            if not os.path.exists(path):
                continue
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                continue
            if not force and self._mtimes.get(name) == mtime:
                continue
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    obj = json.load(fh)
            except Exception as exc:
                self.last_error = "%s 读取失败: %s" % (name, exc)
                continue
            self._data[name] = obj
            self._mtimes[name] = mtime
            self.last_error = None
            changed = True
        return changed

    # ---- 访问 ------------------------------------------------------------
    def app(self):
        return self._data.get("app.json", {}) or {}

    def processes(self):
        return self._data.get("processes.json", {}) or {}

    def teams(self):
        return self._data.get("teams.json", {}) or {}

    def team_layout(self):
        return self._data.get("team_layout.json", {}) or {}

    def log_analysis(self):
        """战斗日志分析模板/规则（config/log_analysis.json）。"""
        return self._data.get("log_analysis.json", {}) or {}

    # ---- 调试模式 --------------------------------------------------------
    def debug_cfg(self):
        """config/app.json → debug 段。"""
        return self.app().get("debug", {}) or {}

    def is_debug(self):
        """调试模式? 只有 mode 明确写成 debug 才算（默认正式模式）。"""
        mode = str(self.debug_cfg().get("mode") or "release").strip().lower()
        return mode in ("debug", "true", "1", "on", "yes")

    def debug_dir(self, sub=None):
        """调试产物根目录（绝对路径）；sub 为非空时拼子目录。"""
        base = self.debug_cfg().get("dir") or os.path.join("debug_output", "myteam")
        if not os.path.isabs(base):
            base = os.path.join(ROOT, base)
        base = os.path.normpath(base)
        return os.path.join(base, sub) if sub else base

    def rois(self):
        return (self._data.get("rois.json", {}) or {}).get("rois", {}) or {}

    def roi_rect(self, key):
        """返回 (x, y, w, h) 像素坐标, 无配置返回 None。"""
        item = self.rois().get(key)
        if not item:
            return None
        rect = item.get("rect")
        if not rect or len(rect) != 4:
            return None
        return tuple(int(round(v)) for v in rect)

    def unconfigured(self):
        """本期需要读取但还没标定的 ROI。"""
        need = ("battle_start", "battle_text")
        out = []
        for key in need:
            item = self.rois().get(key)
            if not item or not item.get("configured"):
                out.append(key)
        return out

    def roi_configured(self, key):
        """该 ROI 是否被用户真正标定过。

        可选区域(特性/状态框)没标定时 rect 只是默认猜测值, 不能被当成有效区域:
        读出来全是垃圾, 还白烧 CPU。
        """
        item = self.rois().get(key)
        return bool(item and item.get("configured"))

    def reference_size(self):
        """标定基准分辨率 (w, h); 没配返回 None。"""
        meta = (self._data.get("rois.json", {}) or {}).get("_meta", {}) or {}
        ref = meta.get("reference_size")
        if not ref or len(ref) != 2:
            return None
        try:
            return (int(ref[0]), int(ref[1]))
        except (TypeError, ValueError):
            return None

    # ---- 宽高比校验 ------------------------------------------------------
    def ratio_warning(self, frame_w, frame_h):
        meta = (self._data.get("rois.json", {}) or {}).get("_meta", {}) or {}
        ref = meta.get("reference_size")
        if not ref or len(ref) != 2 or not frame_h or not ref[1]:
            return None
        tol = (self.app().get("safety", {}) or {}).get("aspect_tolerance", 0.02)
        try:
            ref_ar = float(ref[0]) / float(ref[1])
            act_ar = float(frame_w) / float(frame_h)
        except (TypeError, ZeroDivisionError):
            return None
        if ref_ar <= 0:
            return None
        dev = abs(ref_ar - act_ar) / ref_ar
        if dev > tol:
            return ("画面宽高比与标定基准不一致 (%.3f → %.3f, 偏差 %.1f%%), "
                    "ROI 可能偏移, 请点『区域配置』重新标定" % (ref_ar, act_ar, dev * 100))
        return None
