"""本局词表：双方队伍 → 标准名 / 技能 / 特性 / 道具 / HP 反查。

用途（两处共用同一份词表，保证「txt 落盘」和「日志分析」口径一致）：
    1. `analyzer.bind_teams`：日志分析的闭集候选；
    2. `corrector.TextCorrector`：落盘前把 OCR 出来的名字改回标准名。

约定：
    * 物种只认 `name_zh`（数据库标准中文名）；`nickname` 只作**弱别名**指向标准名，
      不参与候选竞争 —— 队伍数据本身就可能带错字（实测：大狃拉的昵称是「大狂拉」，
      如果昵称进候选，「大狂拉」会变成 roster_exact，把真正的名字挤成没出场）。
    * 英文名 / slug 只用于全库精确匹配，不参与中文模糊。
    * HP：我方 `stats["hp"]` 是精确值，可直接反查物种；对方是 [min, max] 区间，
      只在区间唯一包含时采用。
"""
from dataclasses import dataclass, field as dc_field


def _text(value):
    return str(value or "").strip()


def canonical_name(pokemon):
    """队伍里的标准中文名：只认 name_zh（数据库名），缺了才退到 name。"""
    if pokemon is None:
        return ""
    for key in ("name_zh", "name"):
        value = _text(getattr(pokemon, key, ""))
        if value:
            return value
    return ""


def _attr_list(value):
    """Pokemon.ability / held_item 可能是 str / AttributeOption / list。"""
    out = []
    if isinstance(value, str):
        return [value] if value else []
    items = value if isinstance(value, (list, tuple)) else [value]
    for item in items:
        if item is None:
            continue
        if isinstance(item, str):
            if item and item not in out:
                out.append(item)
            continue
        name = _text(getattr(item, "name_zh", "")) or _text(getattr(item, "name", ""))
        if name and name not in out:
            out.append(name)
    return out


def _move_list(pokemon):
    out = []
    for move in (getattr(pokemon, "moves", None) or []):
        if isinstance(move, str):
            name = _text(move)
        else:
            name = _text(getattr(move, "name_zh", "")) or _text(getattr(move, "name", ""))
        if name and name not in out:
            out.append(name)
    return out


def _hp_stats(pokemon):
    """→ ("exact", int) / ("range", (lo, hi)) / ("", None)。"""
    stats = getattr(pokemon, "stats", None) or {}
    hp = stats.get("hp") if isinstance(stats, dict) else None
    if isinstance(hp, bool) or hp is None:
        return "", None
    if isinstance(hp, (int, float)):
        return "exact", int(round(hp))
    if isinstance(hp, dict):
        lo, hi = hp.get("min"), hp.get("max")
    elif isinstance(hp, (list, tuple)) and len(hp) >= 2:
        lo, hi = hp[0], hp[1]
    else:
        return "", None
    try:
        return "range", (int(round(float(lo))), int(round(float(hi))))
    except (TypeError, ValueError):
        return "", None


@dataclass
class SideVocab:
    """一侧队伍的词表。"""

    species: list = dc_field(default_factory=list)      # 标准名，按队伍槽位顺序
    alias: dict = dc_field(default_factory=dict)        # 昵称 → 标准名（弱别名）
    moves: dict = dc_field(default_factory=dict)        # 标准名 → [技能名]
    all_moves: list = dc_field(default_factory=list)    # 该侧全部候选技能
    abilities: list = dc_field(default_factory=list)
    items: list = dc_field(default_factory=list)
    ability_owners: dict = dc_field(default_factory=dict)   # 特性 → [标准名]
    item_owners: dict = dc_field(default_factory=dict)      # 道具 → [标准名]
    hp_exact: dict = dc_field(default_factory=dict)     # 最大HP → 标准名（唯一时才生效）
    hp_ranges: list = dc_field(default_factory=list)    # [(lo, hi, 标准名)]

    # ---- 构建 ------------------------------------------------------------
    def add(self, pokemon):
        name = canonical_name(pokemon)
        if not name:
            return
        if name not in self.species:
            self.species.append(name)
        nick = _text(getattr(pokemon, "nickname", ""))
        if nick and nick != name:
            self.alias.setdefault(nick, name)
        # 英文名也作弱别名：日志偶尔直接写英文（实测「Gardevoir」），按小写归一
        for key in ("name", "slug"):
            en = _text(getattr(pokemon, key, ""))
            if en and en.lower() != name.lower():
                self.alias.setdefault(en.lower(), name)
        for move in _move_list(pokemon):
            bucket = self.moves.setdefault(name, [])
            if move not in bucket:
                bucket.append(move)
            if move not in self.all_moves:
                self.all_moves.append(move)
        for value in _attr_list(getattr(pokemon, "ability", "")):
            if value not in self.abilities:
                self.abilities.append(value)
            self.ability_owners.setdefault(value, []).append(name)
        for value in _attr_list(getattr(pokemon, "held_item", "")):
            if value not in self.items:
                self.items.append(value)
            self.item_owners.setdefault(value, []).append(name)
        kind, value = _hp_stats(pokemon)
        if kind == "exact":
            if value in self.hp_exact and self.hp_exact[value] != name:
                self.hp_exact[value] = ""       # 两只同 HP：反查会歧义，作废
            else:
                self.hp_exact[value] = name
        elif kind == "range":
            self.hp_ranges.append((value[0], value[1], name))

    # ---- 查询 ------------------------------------------------------------
    def moves_for(self, species):
        return list(self.moves.get(species) or [])

    def species_by_hp(self, hp):
        """按血量反查物种；不唯一就返回空（宁可不动）。"""
        try:
            hp = int(round(float(hp)))
        except (TypeError, ValueError):
            return ""
        if hp in self.hp_exact:
            return self.hp_exact[hp]        # 空字符串 = 撞车，直接放弃（不再看区间）
        cands = [name for lo, hi, name in self.hp_ranges if lo <= hp <= hi]
        return cands[0] if len(cands) == 1 else ""

    def owner_of(self, kind, value):
        """「谁有这条特性/道具」→ 标准名；不唯一就返回空。"""
        table = (self.ability_owners if kind == "ability"
                 else self.item_owners if kind == "item" else {})
        hits = table.get(_text(value)) or []
        return hits[0] if len(hits) == 1 else ""

    def canonical(self, name):
        """标准名 / 昵称 → 标准名；都不是就返回空。"""
        name = _text(name)
        if not name:
            return ""
        if name in self.species:
            return name
        return self.alias.get(name, "")

    def empty(self):
        return not self.species


class BattleVocab:
    """双方词表。"""

    def __init__(self, my_team=None, opp_team=None,
                 my_slots=None, opp_slots=None):
        self.sides = {"my": SideVocab(), "opp": SideVocab()}
        for side, team, slots in (("my", my_team, my_slots),
                                  ("opp", opp_team, opp_slots)):
            objs = [p for p in (slots or []) if p is not None]
            if not objs:
                objs = [p for p in (getattr(team, "roster", None) or [])
                        if p is not None]
            for pokemon in objs:
                self.sides[side].add(pokemon)

    def side(self, side):
        return self.sides.get(side) or SideVocab()

    def species(self, side):
        return self.side(side).species

    def alias(self, side):
        return self.side(side).alias

    def moves_for(self, side, species):
        return self.side(side).moves_for(species)

    def species_by_hp(self, side, hp):
        return self.side(side).species_by_hp(hp)

    def empty(self):
        return all(v.empty() for v in self.sides.values())
