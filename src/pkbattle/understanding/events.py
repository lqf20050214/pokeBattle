"""日志行 -> BattleEvent"""
import json
import re
import time
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class BattleEvent:
    kind: str
    actor: Optional[str] = None
    target: Optional[str] = None
    move: Optional[str] = None
    item: Optional[str] = None
    ability: Optional[str] = None
    value: Optional[int] = None
    level: Optional[int] = None
    raw: str = ""
    ts: float = field(default_factory=time.time)


class LogInterpreter:
    """句式模板注册表驱动的解析器。模板见 data/events.json

    TODO: 用实际游戏的日志逐条校对正则。
    """

    def __init__(self, template_path):
        with open(template_path, "r", encoding="utf-8") as f:
            self.tpls = json.load(f)["templates"]
        self._compiled = [(t["id"], re.compile(t["re"]), t["emit"])
                          for t in self.tpls]

    def parse_line(self, line):
        for tid, rx, emit in self._compiled:
            m = rx.match((line or "").strip())
            if m:
                ev = BattleEvent(kind=emit["kind"], raw=line)
                for k, v in m.groupdict().items():
                    if v is None:
                        continue
                    if k in ("value", "level") and str(v).isdigit():
                        setattr(ev, k, int(v))
                    else:
                        setattr(ev, k, v)
                return ev
        return BattleEvent(kind="text", raw=line)
