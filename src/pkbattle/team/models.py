"""队伍数据模型（移植自 PokePilot `common/pokemon.py`）。

JSON 结构与 PokePilot `data/my_team/*.json` 完全兼容：
    {"trainer_name": "", "roster": [Pokemon.to_dict(), ...]}

本工程额外加 `id / slot_name / source / created_at / updated_at`，PokePilot
读我们的文件时会忽略这些字段。
"""
import copy
import datetime
from dataclasses import dataclass, field
from typing import Optional, Union


@dataclass
class AttributeOption:
    name: str = ""
    name_zh: str = ""
    description: str = ""
    description_zh: str = ""
    pct: Optional[float] = None

    def to_dict(self):
        result = {
            "name": self.name,
            "name_zh": self.name_zh,
            "description": self.description,
            "description_zh": self.description_zh,
        }
        if self.pct is not None:
            result["pct"] = self.pct
        return result

    @classmethod
    def from_dict(cls, data):
        data = data or {}
        return cls(
            name=data.get("name", "") or "",
            name_zh=data.get("name_zh", "") or "",
            description=data.get("description", "") or "",
            description_zh=data.get("description_zh", "") or "",
            pct=data.get("pct"),
        )


@dataclass
class Ability(AttributeOption):
    pass


@dataclass
class HeldItem(AttributeOption):
    pass


@dataclass
class Move:
    name: str = ""
    name_zh: str = ""
    power: Optional[int] = None
    accuracy: Optional[int] = None
    category: str = ""
    type: str = ""
    priority: int = 0
    short_effect: str = ""
    short_effect_zh: str = ""
    ailment: str = "none"
    ailment_chance: int = 0
    flinch_chance: int = 0
    stat_changes: list = field(default_factory=list)
    pct: Optional[float] = None
    pp: Optional[int] = None        # 最大 PP（moves 表）
    pp_cur: Optional[int] = None    # 本局剩余 PP；None = 本局还没用过

    @classmethod
    def from_dict(cls, data):
        data = data or {}
        return cls(
            name=data.get("name", "") or "",
            name_zh=data.get("name_zh", "") or "",
            power=data.get("power"),
            accuracy=data.get("accuracy"),
            category=data.get("category", "") or "",
            type=data.get("type", "") or "",
            priority=data.get("priority", 0) or 0,
            short_effect=data.get("short_effect", "") or "",
            short_effect_zh=data.get("short_effect_zh", "") or "",
            ailment=data.get("ailment", "none") or "none",
            ailment_chance=data.get("ailment_chance", 0) or 0,
            flinch_chance=data.get("flinch_chance", 0) or 0,
            stat_changes=data.get("stat_changes", []) or [],
            pct=data.get("pct"),
            pp=data.get("pp"),
            pp_cur=data.get("pp_cur"),
        )

    def to_dict(self):
        result = {
            "name": self.name, "name_zh": self.name_zh,
            "power": self.power, "accuracy": self.accuracy,
            "category": self.category, "type": self.type,
            "priority": self.priority,
            "short_effect": self.short_effect,
            "short_effect_zh": self.short_effect_zh,
            "ailment": self.ailment,
            "ailment_chance": self.ailment_chance,
            "flinch_chance": self.flinch_chance,
            "stat_changes": self.stat_changes,
        }
        if self.pct is not None:
            result["pct"] = self.pct
        if self.pp is not None:
            # 最大 PP 是静态数据，可随队伍存档；剩余 PP 属于本局状态，不落盘
            result["pp"] = self.pp
        return result


@dataclass
class EvoForm:
    slug_name: str = ""
    form_name: str = ""
    form_name_zh: str = ""
    base_stats: dict = field(default_factory=dict)
    stats: dict = field(default_factory=dict)
    ability: Union[Ability, str, None] = None
    types: Optional[list] = None
    type_effectiveness: dict = field(default_factory=dict)
    sprite: Optional[str] = None

    @classmethod
    def from_dict(cls, data):
        data = data or {}
        ability = data.get("ability")
        if isinstance(ability, dict):
            ability = Ability.from_dict(ability)
        elif isinstance(ability, list):
            ability = [Ability.from_dict(a) if isinstance(a, dict) else a
                       for a in ability]
        return cls(
            slug_name=data.get("slug_name", "") or "",
            form_name=data.get("form_name", "") or "",
            form_name_zh=data.get("form_name_zh", "") or "",
            base_stats=data.get("base_stats", {}) or {},
            stats=data.get("stats", {}) or {},
            ability=ability,
            types=data.get("types", None),
            type_effectiveness=data.get("type_effectiveness", {}) or {},
            sprite=data.get("sprite"),
        )

    def to_dict(self):
        ability = self.ability
        if isinstance(ability, AttributeOption):
            ability = ability.to_dict()
        elif isinstance(ability, list):
            ability = [a.to_dict() if isinstance(a, AttributeOption) else a
                       for a in ability]
        return {
            "slug_name": self.slug_name,
            "form_name": self.form_name,
            "form_name_zh": self.form_name_zh,
            "base_stats": self.base_stats,
            "stats": self.stats,
            "ability": ability,
            "types": self.types,
            "type_effectiveness": self.type_effectiveness,
            "sprite": self.sprite,
        }


@dataclass
class Pokemon:
    name: str = ""
    name_zh: str = ""
    index: int = 0
    nickname: Optional[str] = ""
    slug: str = ""
    ability: Union[Ability, list, str] = ""
    held_item: Union[HeldItem, list, str] = ""
    stats: dict = field(default_factory=dict)
    base_stats: dict = field(default_factory=dict)
    evs: dict = field(default_factory=dict)
    nature: str = ""
    nature_en: list = field(default_factory=list)
    evList: list = field(default_factory=list)
    types: list = field(default_factory=list)
    moves: list = field(default_factory=list)
    type_effectiveness: dict = field(default_factory=dict)
    sprite: Optional[str] = None
    evoforms: list = field(default_factory=list)
    #: 本局能力等级（attack/defense/sp_atk/sp_def/speed/accuracy/evasion → ±1~6）
    #: 只在内存里用：卡片显示与伤害计算共用，不写进队伍存档
    boosts: dict = field(default_factory=dict)

    # ---- 便捷属性（UI/词表用） -------------------------------------------
    @property
    def display_name(self):
        return self.nickname or self.name_zh or self.name or self.slug

    @property
    def primary_ability(self):
        if isinstance(self.ability, list):
            return self.ability[0] if self.ability else None
        if isinstance(self.ability, AttributeOption):
            return self.ability
        return None

    @property
    def primary_item(self):
        if isinstance(self.held_item, list):
            return self.held_item[0] if self.held_item else None
        if isinstance(self.held_item, AttributeOption):
            return self.held_item
        return None

    def ability_names(self):
        if isinstance(self.ability, list):
            return [a.name_zh or a.name for a in self.ability if isinstance(a, AttributeOption)]
        if isinstance(self.ability, AttributeOption):
            return [self.ability.name_zh or self.ability.name]
        return []

    def item_names(self):
        if isinstance(self.held_item, list):
            return [i.name_zh or i.name for i in self.held_item if isinstance(i, AttributeOption)]
        if isinstance(self.held_item, AttributeOption):
            return [self.held_item.name_zh or self.held_item.name]
        return []

    def move_names(self):
        out = []
        for m in self.moves:
            if isinstance(m, Move):
                out.append(m.name_zh or m.name)
            elif isinstance(m, str):
                out.append(m)
        return out

    # ---- 序列化 ----------------------------------------------------------
    @classmethod
    def from_dict(cls, data):
        data = data or {}

        def deserialize(attr_data, attr_class):
            if isinstance(attr_data, str):
                return attr_data
            if isinstance(attr_data, dict):
                return attr_class.from_dict(attr_data)
            if isinstance(attr_data, list):
                return [attr_class.from_dict(a) if isinstance(a, dict) else a
                        for a in attr_data]
            return ""

        return cls(
            name=data.get("name", "") or "",
            name_zh=data.get("name_zh", "") or "",
            index=data.get("index", 0) or 0,
            nickname=data.get("nickname", "") or "",
            slug=data.get("slug", "") or "",
            ability=deserialize(data.get("ability", ""), Ability),
            held_item=deserialize(data.get("held_item", ""), HeldItem),
            stats=data.get("stats", {}) or {},
            base_stats=data.get("base_stats", {}) or {},
            evs=data.get("evs", {}) or {},
            nature=data.get("nature", "") or "",
            nature_en=data.get("nature_en", []) or [],
            evList=data.get("evList", []) or [],
            types=data.get("types", []) or [],
            moves=[Move.from_dict(m) if isinstance(m, dict) else m
                   for m in (data.get("moves", []) or [])],
            type_effectiveness=data.get("type_effectiveness", {}) or {},
            sprite=data.get("sprite"),
            evoforms=[EvoForm.from_dict(e) if isinstance(e, dict) else e
                      for e in (data.get("evoforms", []) or [])],
        )

    def to_dict(self):
        def serialize(attr):
            if isinstance(attr, AttributeOption):
                return attr.to_dict()
            if isinstance(attr, list):
                return [a.to_dict() if isinstance(a, AttributeOption) else a
                        for a in attr]
            return attr

        result = {
            "nickname": self.nickname,
            "name": self.name,
            "name_zh": self.name_zh,
            "slug": self.slug,
            "index": self.index,
            "ability": serialize(self.ability),
            "held_item": serialize(self.held_item),
            "stats": self.stats,
            "base_stats": self.base_stats,
            "evs": self.evs,
            "nature": self.nature,
            "nature_en": self.nature_en,
            "evList": self.evList,
            "types": self.types,
            "type_effectiveness": self.type_effectiveness,
            "moves": [m.to_dict() if isinstance(m, Move) else m
                      for m in self.moves],
        }
        if self.sprite:
            result["sprite"] = self.sprite
        if self.evoforms:
            result["evoforms"] = [
                e.to_dict() if isinstance(e, EvoForm) else e
                for e in self.evoforms
            ]
        return result


def _now():
    return datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


@dataclass
class Team:
    """一支队伍（6 只）。字段与 PokePilot 的 my_team JSON 兼容。"""
    id: str = ""
    slot_name: str = ""
    source: str = "manual"          # pokepilot | ocr | manual | opponent
    trainer_name: str = ""
    created_at: str = ""
    updated_at: str = ""
    roster: list = field(default_factory=list)      # list[Pokemon]
    scores: list = field(default_factory=list)      # 对手识别得分（可选）
    extra: dict = field(default_factory=dict)       # 原样保留未知字段

    @classmethod
    def from_dict(cls, data, default_id=""):
        data = data or {}
        roster = [p if isinstance(p, Pokemon) else Pokemon.from_dict(p)
                  for p in (data.get("roster") or [])]
        known = {"id", "slot_name", "source", "trainer_name", "created_at",
                 "updated_at", "roster", "scores"}
        extra = {k: v for k, v in data.items() if k not in known}
        return cls(
            id=data.get("id") or default_id,
            slot_name=data.get("slot_name") or data.get("name") or "",
            source=data.get("source") or "manual",
            trainer_name=data.get("trainer_name", "") or "",
            created_at=data.get("created_at", "") or "",
            updated_at=data.get("updated_at", "") or "",
            roster=roster,
            scores=data.get("scores") or [],
            extra=extra,
        )

    def to_dict(self):
        out = {
            "id": self.id,
            "slot_name": self.slot_name,
            "source": self.source,
            "trainer_name": self.trainer_name,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "roster": [p.to_dict() if isinstance(p, Pokemon) else p
                       for p in self.roster],
        }
        if self.scores:
            out["scores"] = self.scores
        for k, v in (self.extra or {}).items():
            out.setdefault(k, v)
        return out

    def copy(self):
        return Team.from_dict(copy.deepcopy(self.to_dict()), self.id)

    def is_empty(self):
        return not self.roster

    def filled(self, slots=6):
        """补齐到固定槽位数（空位用 None），UI 直接按索引画卡。"""
        out = list(self.roster[:slots])
        out.extend([None] * (slots - len(out)))
        return out
