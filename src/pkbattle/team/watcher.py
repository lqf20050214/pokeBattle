"""对方队伍自动识别调度。

触发点：`battle_start` 命中「双打对战」（选人阶段，右侧 6 槽才在屏幕上）。
做法：后台单线程按 `watch_interval_ms` 取最新帧 → 属性图标判在场 →
连续 `presence_confirm` 拍全在 → 等 `settle_ms` 淡入结束 → 截一帧做识别。

识别一次约 1.1~1.8 秒（6 次 ResNet50 推理），只在选人阶段跑一次，不进战斗循环。
"""
import os
import shutil
import threading
import time

from ..config import ROOT
from . import layout as layout_mod
from . import opponent


def _op_cfg(cfg):
    return ((cfg.teams() or {}).get("opponent") or {}) if cfg is not None else {}


# ---- 调试落盘 --------------------------------------------------------------
def _debug_root(op):
    """调试目录（相对路径按工程根解析）。"""
    root = op.get("debug_dir") or os.path.join("debug_output", "opponent")
    return root if os.path.isabs(root) else os.path.join(ROOT, root)


def _new_debug_dir(root):
    """每次识别一个时间戳目录；同秒内重复则加后缀。"""
    base = os.path.join(root, time.strftime("%Y%m%d_%H%M%S"))
    path, n = base, 1
    while os.path.isdir(path):
        n += 1
        path = "%s_%d" % (base, n)
    os.makedirs(path, exist_ok=True)
    return path


def _prune_debug(root, keep):
    """只保留最近 keep 个调试目录（keep<=0 不清理）。"""
    if keep <= 0:
        return
    try:
        # 下划线开头的目录视为手动留下的样本，不参与清理
        subs = sorted(d for d in os.listdir(root)
                      if os.path.isdir(os.path.join(root, d))
                      and not d.startswith("_"))
    except OSError:
        return
    for name in subs[:-keep]:
        shutil.rmtree(os.path.join(root, name), ignore_errors=True)


def _drop_debug_dir(path):
    """这次识别没结论（失败/作废）→ 删掉本次调试目录，不留半份截图。"""
    if not path:
        return
    shutil.rmtree(path, ignore_errors=True)


def _recognize_args(op):
    """识别参数 + 本次调试目录（未开调试时为 None）。"""
    debug_dir = None
    if op.get("debug_capture", False):
        root = _debug_root(op)
        try:
            debug_dir = _new_debug_dir(root)
            _prune_debug(root, int(op.get("debug_keep", 20)))
        except OSError:
            debug_dir = None
    return {"debug_dir": debug_dir}


class OpponentWatcher:
    """一次识别任务 = 一个线程；完成后事件推给 UI 队列。"""

    def __init__(self, hub, cfg, emit):
        self.hub = hub
        self.cfg = cfg
        self.emit = emit
        self._stop = threading.Event()
        self._thread = None

    # ---- 控制 ------------------------------------------------------------
    def arm(self):
        """开始监听选人画面（重复调用会先停掉上一个）。"""
        self.stop()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.4)
        self._thread = None

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    # ---- 主循环 ----------------------------------------------------------
    def _run(self):
        op = _op_cfg(self.cfg)
        interval = max(0.05, float(op.get("watch_interval_ms", 500)) / 1000.0)
        timeout = max(1.0, float(op.get("watch_timeout_s", 60)))
        confirm = max(1, int(op.get("presence_confirm", 2)))
        settle = max(0.0, float(op.get("settle_ms", 300)) / 1000.0)
        min_valid = max(1, int(op.get("min_valid_slots", 5)))
        max_attempts = max(1, int(op.get("max_attempts", 3)))
        retry_delay = max(0.0, float(op.get("retry_delay_ms", 350)) / 1000.0)
        score_max = float(op.get("score_max", 0.25))
        rows = max(1, int(layout_mod.opponent_cfg(
            layout_mod.load_layout(self.cfg)).get("rows", 6)))

        layout = layout_mod.load_layout(self.cfg)
        candidates = [layout_mod.with_panel(layout, p)
                      for p in layout_mod.panel_candidates(layout)]
        started = time.time()
        last_fid = -1
        hits = 0
        attempts = 0
        last_present = None

        self._status("watching", 0, rows)

        while not self._stop.is_set() and time.time() - started < timeout:
            frame, fid = self.hub.get()
            if frame is None or fid == last_fid:
                time.sleep(interval)
                continue
            last_fid = fid

            try:
                present = opponent.slot_presence(frame, layout)
            except Exception:
                present = [False] * rows
            best_layout = layout
            n_present = sum(1 for v in present if v)
            if n_present < rows:
                for cand in candidates[1:]:
                    try:
                        pres = opponent.slot_presence(frame, cand)
                    except Exception:
                        continue
                    n = sum(1 for v in pres if v)
                    if n > n_present:
                        best_layout, present, n_present = cand, pres, n
                    if n >= rows:
                        break
            if present != last_present:
                last_present = present
                self._status("watching", n_present, rows)

            if n_present < rows:
                hits = 0
                time.sleep(interval)
                continue

            hits += 1
            if hits < confirm:
                time.sleep(interval)
                continue

            # 六槽都在，等淡入结束再截一帧
            if settle:
                time.sleep(settle)
            frame, _ = self.hub.get()
            if frame is None:
                break

            self._status("recognizing", n_present, rows)
            args = _recognize_args(op)
            debug_dir = args.get("debug_dir")
            try:
                result = opponent.recognize_frame(
                    frame, best_layout, score_max=score_max, **args)
            except Exception as exc:
                _drop_debug_dir(debug_dir)
                self.emit("opponent_status", {
                    "state": "error",
                    "error": "%s（队伍资源是否已构建？）" % exc,
                })
                return
            attempts += 1

            if self._stop.is_set():
                _drop_debug_dir(debug_dir)
                return                  # 期间被停掉：结果作废，别往事件队列里丢

            if result.get("valid", 0) >= min_valid:
                cards = result.get("cards") or []
                flags = [bool(c and c.get("score") is not None
                              and c["score"] > score_max) for c in cards]
                result["low_confidence"] = flags
                self.emit("opponent_team", result)
                self.emit("opponent_status", {
                    "state": "ok", "valid": result.get("valid", 0),
                    "present": result.get("present"), "attempt": attempts,
                })
                return

            # 没识别出队伍（例如对战结束「双打对战」字样还在）→ 清掉本次目录
            _drop_debug_dir(debug_dir)
            if attempts >= max_attempts:
                break
            hits = 0
            time.sleep(retry_delay)

        if not self._stop.is_set():
            self._status("failed", 0, rows, attempt=attempts)

    # ---- 事件 ------------------------------------------------------------
    def _status(self, state, present, total, attempt=0):
        self.emit("opponent_status", {
            "state": state, "present": present, "total": total,
            "attempt": attempt,
        })

    def retry(self, frame):
        """「识别失败，点此重试」用：拿当前帧再识别一次。"""
        if frame is None or self.running:
            return
        layout = layout_mod.load_layout(self.cfg)
        op = _op_cfg(self.cfg)
        score_max = float(op.get("score_max", 0.25))
        min_valid = max(1, int(op.get("min_valid_slots", 5)))

        def work():
            self._status("recognizing", 0, 6)
            args = _recognize_args(op)
            debug_dir = args.get("debug_dir")
            best = layout
            try:
                best_n = 0
                for panel in layout_mod.panel_candidates(layout):
                    cand = layout_mod.with_panel(layout, panel)
                    n = sum(1 for v in opponent.slot_presence(frame, cand) if v)
                    if n > best_n:
                        best, best_n = cand, n
                        if n >= 6:
                            break
                result = opponent.recognize_frame(
                    frame, best, score_max=score_max, **args)
            except Exception as exc:
                _drop_debug_dir(debug_dir)
                self.emit("opponent_status", {"state": "error", "error": str(exc)})
                return
            cards = result.get("cards") or []
            result["low_confidence"] = [
                bool(c and c.get("score") is not None and c["score"] > score_max)
                for c in cards]
            if result.get("valid", 0) < min_valid:
                # 手动重试也没认全 → 同样不留调试目录
                _drop_debug_dir(debug_dir)
                result["debug_dir"] = None
            self.emit("opponent_team", result)
            self.emit("opponent_status", {
                "state": "ok", "valid": result.get("valid", 0),
                "present": result.get("present"), "attempt": 1,
            })

        threading.Thread(target=work, daemon=True).start()
