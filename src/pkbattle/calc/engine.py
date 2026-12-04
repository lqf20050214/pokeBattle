"""@smogon/calc 内嵌引擎（V8 / mini-racer）。

一次性把 pokePilot 用的两个浏览器包 + `bridge.js` 灌进 V8，然后按批调用
`calculate()`。首次加载约 0.2s，之后单次计算 <1ms；结果做 LRU 缓存。

任何一步失败（没装 mini-racer、包缺失、物种查不到、引擎内部报错）都返回
None，由上层回退到纯 Python 公式 —— 不允许因为引擎问题让界面炸掉。
"""
import json
import os
import threading
from collections import OrderedDict

from . import field_state, mapping

_PKG_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DIR = os.path.join(_PKG_DIR, "resources", "calc")
BUNDLES = ("data.min.js", "production.min.js", "bridge.js")
CACHE_SIZE = 8192

_BOOTSTRAP = (
    "var window = globalThis; window.window = window;"
    "if (typeof require !== 'function') { var require = function () { return {}; }; }"
)


def calc_dir():
    return os.environ.get("PKBATTLE_CALC_DIR") or DEFAULT_DIR


class CalcEngine:
    """线程安全的轻量封装：一个 V8 context + 一把锁 + 一张缓存。"""

    def __init__(self):
        self._ctx = None
        self._lock = threading.RLock()
        self._cache = OrderedDict()
        self._status = "new"          # new / ok / down
        self._error = ""
        self._failures = 0

    # ---- 生命周期 --------------------------------------------------------
    def _ensure(self):
        with self._lock:
            if self._status == "ok":
                return self._ctx
            if self._status == "down":
                return None
            try:
                from py_mini_racer import MiniRacer

                ctx = MiniRacer()
                ctx.eval(_BOOTSTRAP)
                for name in BUNDLES:
                    path = os.path.join(calc_dir(), name)
                    with open(path, "r", encoding="utf-8") as fh:
                        ctx.eval(fh.read())
                info = json.loads(ctx.call("pkbSelfTest"))
                if not info.get("ok"):
                    raise RuntimeError("self test failed: %s" % (info,))
                self._ctx = ctx
                self._status = "ok"
            except Exception as exc:            # noqa: BLE001 - 全靠回退兜底
                self._ctx = None
                self._status = "down"
                self._error = "%s: %s" % (type(exc).__name__, exc)
            return self._ctx

    def available(self):
        """引擎是否可用（首次调用会顺带加载，约 0.2s）。"""
        return self._ensure() is not None

    def warmup(self):
        return self.available()

    def status(self):
        return self._status

    @property
    def last_error(self):
        return self._error

    def reset(self):
        with self._lock:
            self._ctx = None
            self._status = "new"
            self._error = ""
            self._cache.clear()

    # ---- 计算 ------------------------------------------------------------
    def damage(self, attacker, defender, move, field=None, side="my"):
        results = self.damage_batch([(attacker, defender, move)], field, side)
        return results[0]

    def damage_batch(self, triples, field=None, side="my"):
        """[(attacker, defender, move), ...] → [result|None, ...]。"""
        triples = list(triples or [])
        if not triples:
            return []
        if self._ensure() is None:
            return [None] * len(triples)

        field = field if field is not None else field_state.current()
        other = "opp" if side == "my" else "my"
        requests, keys, out = [], [], [None] * len(triples)
        index = []

        for pos, (attacker, defender, move) in enumerate(triples):
            name = mapping.move_name(move)
            if not name or attacker is None or defender is None:
                continue
            req = {
                "a": mapping.pokemon_payload(attacker, field, side),
                "d": mapping.pokemon_payload(defender, field, other),
                "move": name,
                "power": mapping.move_power(move),
                "field": field.to_js(side),
            }
            key = json.dumps(req, sort_keys=True, ensure_ascii=False)
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                out[pos] = cached
                continue
            requests.append(req)
            keys.append(key)
            index.append(pos)

        if not requests:
            return out

        with self._lock:
            ctx = self._ctx
            try:
                raw = ctx.call("pkbCalc", json.dumps(requests, ensure_ascii=False))
                payload = json.loads(raw) if isinstance(raw, str) else []
            except Exception as exc:            # noqa: BLE001
                self._error = "calc call failed: %s" % (exc,)
                self._failures += 1
                if self._failures >= 3:
                    self._status = "down"
                return out

        if not isinstance(payload, list) or len(payload) != len(requests):
            self._error = "bad payload from engine"
            return out

        for pos, key, item in zip(index, keys, payload):
            if not isinstance(item, dict) or item.get("error"):
                message = str(item.get("error")) if isinstance(item, dict) else ""
                # 「物种/招式不认」属于正常回退，不算引擎故障
                if message and not message.startswith(("unknown move",
                                                       "species-")):
                    self._error = message
                continue
            result = {
                "low": int(item.get("low") or 0),
                "high": int(item.get("high") or 0),
                "damage": item.get("damage") or [],
                "hp": float(item.get("hp") or 0),
                "desc": item.get("desc") or "",
                "species_a": item.get("speciesA") or "",
                "species_d": item.get("speciesD") or "",
            }
            if result["high"] < 0:
                continue
            out[pos] = result
            with self._lock:
                self._cache[key] = result
                while len(self._cache) > CACHE_SIZE:
                    self._cache.popitem(last=False)
        return out


engine = CalcEngine()
