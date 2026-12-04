"""对手队伍模型"""
from dataclasses import dataclass, field
from typing import Optional, Set


@dataclass
class OpponentMon:
    species: str
    level: Optional[int] = None
    hp_ratio: Optional[float] = None
    hp_max_guess: Optional[int] = None
    moves_seen: Set[str] = field(default_factory=set)
    items_seen: Set[str] = field(default_factory=set)
    abilities_seen: Set[str] = field(default_factory=set)
    types_inferred: Set[str] = field(default_factory=set)
    confidence: float = 0.0


class OpponentModel:
    """从 BattleEvent 累积推断。

    TODO: 接知识库(species/moves/items/type_chart), 做属性推断与威胁评估。
    """

    def __init__(self, kb=None):
        self.kb = kb or {}
        self.team = []
        self.active = None

    def _find_or_add(self, species):
        for m in self.team:
            if m.species == species:
                return m
        m = OpponentMon(species=species)
        self.team.append(m)
        return m

    def ingest(self, ev, hp_changes=None):
        if ev.kind == "move" and ev.actor:
            self._find_or_add(ev.actor).moves_seen.add(ev.move)
        elif ev.kind == "item" and ev.actor:
            self._find_or_add(ev.actor).items_seen.add(ev.item)
        elif ev.kind == "ability" and ev.actor:
            self._find_or_add(ev.actor).abilities_seen.add(ev.ability)
        elif ev.kind == "switch" and ev.actor:
            self.active = self._find_or_add(ev.actor)
        elif ev.kind == "faint" and ev.target:
            self._find_or_add(ev.target).confidence = 1.0
        for c in (hp_changes or []):
            if c.who == "foe" and self.active:
                self.active.hp_ratio = c.ratio
