"""双方对阵分析：伤害矩阵（确/乱）与关键技能提取。

纯逻辑，不碰 Tk / numpy，主界面底部两个新面板共用：
    build_matrix(my, opp)   6×6 单元格（我方最高技能 & 对方最高技能的击杀下数）
    key_skills(my, opp)     天气 / 场地 / 空间 / 顺风 / 击掌 —— 双方谁有

伤害来源：**@smogon/calc**（内嵌 V8，见 `pkbattle/calc/`），与 pokePilot 同一套引擎，
天然覆盖天气 / 场地 / 特性（皮肤、气场、灾祸）/ 道具 / 墙 / 能力等级。
口径：能力值只用 `evs`（0~32 → ev*8-4）+ 性格，等级 50、个体值 31，`stats` 不参与。

兜底：引擎不可用（没装 mini-racer / 物种查不到 / 单招报错）时回退到本文件的
简化公式 `fallback_damage_range()`，仍然能给出确/乱，只是少了上述修正项。

确/乱（用引擎返回的 16 档随机数）：
    最差随机数打 N 下也能打死 → 确N；最好随机数 N 下能打死但最差不死 → 乱N。
    没有能造成伤害的招式 / 免疫（克制 0×）→ 「无」。

对手配置口径：`evs` + `nature_en[0]`（使用率最高），所以确一/乱一是「打最常见的对面」。
"""
import dataclasses
import json
import math
import re
import unicodedata

from ..calc import engine as calc_engine
from . import assets, natures

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
STAT_KEYS = ("hp", "attack", "defense", "sp_atk", "sp_def", "speed")

NUMERALS = {1: "一", 2: "二", 3: "三", 4: "四", 5: "五",
            6: "六", 7: "七", 8: "八", 9: "九"}

#: 对方候选招式的使用率下限（伤害矩阵用 10%，关键技能区用 15%）
OPP_MOVE_PCT_MIN = 0.10
KEY_MOVE_PCT_MIN = 0.15
#: 对方候选特性的使用率下限
KEY_ABILITY_PCT_MIN = 0.10

#: 双打里打两边的招式（伤害 ×0.75）
SPREAD_MOVES = {
    "hyper-voice", "boomburst", "dazzling-gleam", "heat-wave", "earthquake",
    "magnitude", "rock-slide", "bulldoze", "muddy-water", "surf", "discharge",
    "snarl", "icy-wind", "blizzard", "eruption", "water-spout",
    "origin-pulse", "precipice-blades", "diamond-storm", "sludge-wave",
    "struggle-bug", "electroweb", "burning-jealousy", "expanding-force",
    "bleakwind-storm", "wildbolt-storm", "sandsear-storm",
    "springtide-storm", "matcha-gotcha", "sparkling-aria", "lava-plume",
    "petal-blizzard", "explosion", "self-destruct", "misty-explosion",
    "astral-barrage", "glaciate", "venom-drench", "teeter-dance",
}

#: 关键技能行：(标题, 招式集合, 特性集合)
KEY_SKILL_ROWS = (
    ("天气",
     {"rain-dance", "sunny-day", "sandstorm", "snowscape", "chilly-reception",
      "hail"},
     {"drizzle", "drought", "sand-stream", "snow-warning",
      "orichalcum-pulse", "hadron-engine", "primordial-sea", "desolate-land",
      "delta-stream"}),
    ("场地",
     {"electric-terrain", "grassy-terrain", "misty-terrain", "psychic-terrain"},
     {"electric-surge", "grassy-surge", "misty-surge", "psychic-surge"}),
    ("空间", {"trick-room"}, set()),
    ("顺风", {"tailwind"}, set()),
    ("击掌", {"fake-out"}, set()),
)

_TYPE_CHART = None


def _key(text):
    """招式/特性/道具/属性的匹配键（全角转半角、小写、空格转连字符）。"""
    text = unicodedata.normalize("NFKC", str(text or "")).strip().lower()
    return text.replace(" ", "-").replace("'", "")


def _num(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _field(obj, name, default=None):
    """同时支持 Move/Ability 对象和 dict。"""
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def type_chart():
    global _TYPE_CHART
    if _TYPE_CHART is None:
        try:
            path = assets.resource_path("type_effectiveness.json")
            with open(path, "r", encoding="utf-8") as fh:
                _TYPE_CHART = json.load(fh) or {}
        except Exception:
            _TYPE_CHART = {}
    return _TYPE_CHART


# ---------------------------------------------------------------------------
# 能力值
# ---------------------------------------------------------------------------
def _stat_key(text):
    return natures.stat_key(text)


def _parse_nature(name):
    return natures.parse_nature(name)


def nature_mods(pokemon):
    """使用率第一的性格对 6 项能力值的修正（1.1 / 1.0 / 0.9）。"""
    mods = {key: 1.0 for key in STAT_KEYS}
    candidates = []
    raw = (getattr(pokemon, "nature", "") or "").strip()
    if raw:
        candidates.append(raw)
    for item in (getattr(pokemon, "nature_en", None) or [])[:1]:
        if isinstance(item, dict):
            candidates.extend([item.get("name"), item.get("name_zh")])
        else:
            candidates.append(str(item))
    for cand in candidates:
        up, down, found = _parse_nature(cand)
        if not found:
            continue
        if up:
            mods[up] = 1.1
        if down:
            mods[down] = 0.9
        break
    return mods


def _usage_stat(pokemon, key):
    """用「种族值 + 使用率最高 EV + 性格」反算；取不到返回 None。"""
    base_stats = getattr(pokemon, "base_stats", None)
    if not isinstance(base_stats, dict):
        return None
    base = base_stats.get(key)
    if base is None or isinstance(base, (list, tuple)):
        return None
    base = _num(base)
    if base <= 0:
        return None
    evs = getattr(pokemon, "evs", None)
    if not isinstance(evs, dict) or not evs:
        return None
    ev = _num(evs.get(key))
    if key == "hp":
        return base + 75.0 + ev
    return float(int((base + 20.0 + ev) * nature_mods(pokemon).get(key, 1.0)))


def stat_value(pokemon, key):
    """该项能力值：我方取实数，对方取「常见配置」反算。"""
    stats = getattr(pokemon, "stats", None)
    raw = stats.get(key) if isinstance(stats, dict) else None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    computed = _usage_stat(pokemon, key)
    if computed is not None:
        return computed
    if isinstance(raw, (list, tuple)) and raw:
        values = sorted(_num(v) for v in raw)
        return (values[0] + values[-1]) / 2.0
    return 0.0


def stat_max(pokemon, key):
    """区间上界（我方实数时等于本身）；速度抢线时用，偏保守。"""
    stats = getattr(pokemon, "stats", None)
    raw = stats.get(key) if isinstance(stats, dict) else None
    if isinstance(raw, (list, tuple)) and raw:
        return max(_num(v) for v in raw)
    return stat_value(pokemon, key)


# ---------------------------------------------------------------------------
# 伤害
# ---------------------------------------------------------------------------
def _types_of(pokemon):
    return [str(t).strip().lower() for t in (getattr(pokemon, "types", None) or [])
            if t]


def effectiveness(move_type, defender):
    """属性克制倍率（只用官方表，避免卡的 type_effectiveness 与形态切换不同步）。"""
    move_type = str(move_type or "").strip().lower()
    if not move_type:
        return 1.0
    chart = type_chart()
    row = chart.get(move_type) or {}
    value = 1.0
    for defend_type in _types_of(defender):
        value *= _num(row.get(defend_type, 1.0), 1.0)
    return value


def stage_multiplier(stage):
    """能力等级 → 倍率：+n = (2+n)/2，-n = 2/(2-n)，限制在 ±6。"""
    try:
        stage = int(stage or 0)
    except (TypeError, ValueError):
        return 1.0
    stage = max(-6, min(6, stage))
    if stage >= 0:
        return (2.0 + stage) / 2.0
    return 2.0 / (2.0 - stage)


def fallback_damage_range(attacker, defender, move):
    """纯 Python 的简化公式（引擎不可用时的兜底）：16 档随机数只取两端。"""
    power = _num(_field(move, "power"), 0.0)
    category = str(_field(move, "category", "") or "").strip().lower()
    if power <= 0 or category not in ("physical", "special"):
        return None
    attack_key = "attack" if category == "physical" else "sp_atk"
    defend_key = "defense" if category == "physical" else "sp_def"
    atk = stat_value(attacker, attack_key)
    dfn = stat_value(defender, defend_key)
    # 兜底也要吃能力等级（引擎可用时由引擎自己处理）
    atk *= stage_multiplier((getattr(attacker, "boosts", None) or {}).get(attack_key))
    dfn *= stage_multiplier((getattr(defender, "boosts", None) or {}).get(defend_key))
    if atk <= 0 or dfn <= 0:
        return None

    move_type = str(_field(move, "type", "") or "").strip().lower()
    eff = effectiveness(move_type, defender)
    if eff <= 0:
        return 0, 0                       # 免疫
    stab = 1.5 if move_type in _types_of(attacker) else 1.0
    spread = 0.75 if _key(_field(move, "name", "")) in SPREAD_MOVES else 1.0

    base = int(22.0 * power * atk / dfn / 50.0) + 2
    mod = stab * eff * spread
    low = max(1, int(base * mod * 0.85))
    high = max(1, int(base * mod * 1.00))
    return low, high


def damage_detail(attacker, defender, move, side="my"):
    """一次攻击的完整结果：{low, high, hp, rolls, engine}；算不了返回 None。

    优先走 @smogon/calc（天气/场地/皮肤/道具/墙 全在引擎里），失败回退简化公式。
    """
    power = _num(_field(move, "power"), 0.0)
    category = str(_field(move, "category", "") or "").strip().lower()
    if power <= 0 or category not in ("physical", "special"):
        return None                       # 变化招式/固定伤害不参与「最高技能」
    result = calc_engine.damage(attacker, defender, move, side=side)
    if result:
        return {
            "low": result["low"],
            "high": result["high"],
            "hp": result["hp"] or stat_value(defender, "hp"),
            "rolls": result.get("damage") or None,
            "engine": True,
        }
    rolls = fallback_damage_range(attacker, defender, move)
    if rolls is None:
        return None
    low, high = rolls
    return {"low": low, "high": high, "hp": stat_value(defender, "hp"),
            "rolls": None, "engine": False}


def damage_range(attacker, defender, move, side="my"):
    """一次攻击的最小/最大伤害；非伤害招式返回 None。"""
    detail = damage_detail(attacker, defender, move, side=side)
    if detail is None:
        return None
    return detail["low"], detail["high"]


def ko_result(hp, low, high, rolls=None):
    """(HP, 单次最小伤害, 单次最大伤害[, 16 档]) → 确/乱 结论。"""
    if hp <= 0 or high <= 0:
        return None
    values = [v for v in (rolls or []) if v > 0]
    if values:
        low, high = min(values), max(values)
    best = int(math.ceil(hp / float(high)))      # 最好情况下几下
    worst = int(math.ceil(hp / float(low)))      # 最差情况下几下
    return {
        "best": best,
        "worst": worst,
        "label": ("确" if best == worst else "乱") + _numeral(best),
        "sure": best == worst,
    }


def _numeral(n):
    n = max(1, int(n))
    return NUMERALS.get(n, str(n))


def best_offense(attacker, defender, moves, pct_min=None, side="my"):
    """对某只防守方伤害最高的一招 → {move, low, high, label, best, worst}。"""
    best = None
    for move in (moves or []):
        pct = _field(move, "pct")
        if pct_min is not None and pct is not None and _num(pct) < pct_min:
            continue
        detail = damage_detail(attacker, defender, move, side=side)
        if detail is None or detail["high"] <= 0:
            continue
        if best is None or detail["high"] > best["high"]:
            best = dict(detail)
            best["move"] = move
    if best is None:
        return None
    ko = ko_result(best["hp"], best["low"], best["high"], best.get("rolls"))
    if ko is None:
        return None
    best.update(ko)
    best["move_name"] = (_field(best["move"], "name_zh")
                         or _field(best["move"], "name") or "")
    best["pct_low"] = round(100.0 * best["low"] / best["hp"], 1) if best["hp"] else 0.0
    best["pct_high"] = round(100.0 * best["high"] / best["hp"], 1) if best["hp"] else 0.0
    return best


def offense_moves(attacker, defender, moves, pct_min=None, side="my", limit=4,
                  keep_status=False):
    """攻击方对防守方的招式（顺序 = 招式列表顺序，最多 limit 个）。

    条目字段与 best_offense 一致：move_name / pct_low / pct_high / label(确一…)。
    keep_status=True 时变化招式也占一行（只有名字，伤害字段为 0），
    用来把每只宝可梦的四个技能都摆出来。
    """
    out = []
    limit = max(1, int(limit))
    for move in (moves or []):
        if len(out) >= limit:
            break
        pct = _field(move, "pct")
        if pct_min is not None and pct is not None and _num(pct) < pct_min:
            continue
        name = (_field(move, "name_zh") or _field(move, "name") or "")
        detail = damage_detail(attacker, defender, move, side=side)
        if detail is None or detail["high"] <= 0:
            if keep_status:
                out.append({"move": move, "move_name": name, "damage": False,
                            "low": 0, "high": 0, "hp": 0, "label": "",
                            "pct_low": 0.0, "pct_high": 0.0})
            continue
        ko = ko_result(detail["hp"], detail["low"], detail["high"],
                       detail.get("rolls"))
        if ko is None:
            continue
        entry = dict(detail)
        entry.update(ko)
        entry["move"] = move
        entry["move_name"] = name
        entry["damage"] = True
        hp = detail["hp"]
        entry["pct_low"] = round(100.0 * detail["low"] / hp, 1) if hp else 0.0
        entry["pct_high"] = round(100.0 * detail["high"] / hp, 1) if hp else 0.0
        out.append(entry)
    return out


def duel(my_pokemon, opp_pokemon, limit=4):
    """一对宝可梦的互相伤害。

    我方：四个技能全摆（变化招式只显示名字）；
    对方：只摆输出招式，取前 limit 个。
    """
    entry = {"my_pokemon": my_pokemon, "opp_pokemon": opp_pokemon,
             "my": [], "opp": []}
    if my_pokemon is None or opp_pokemon is None:
        return entry
    entry["my"] = offense_moves(my_pokemon, opp_pokemon,
                                getattr(my_pokemon, "moves", None),
                                side="my", limit=limit, keep_status=True)
    entry["opp"] = offense_moves(opp_pokemon, my_pokemon,
                                 getattr(opp_pokemon, "moves", None),
                                 side="opp", limit=limit)
    return entry


# ---------------------------------------------------------------------------
# 矩阵
# ---------------------------------------------------------------------------
def _offense_rank(result):
    """击杀下数越小越好；同一下数再看最差情况。"""
    if result is None:
        return (99, 99)
    return (result["best"], result["worst"])


def advantage(ours, theirs, my_speed, opp_speed_max):
    """我方优势：击杀下数更少；完全同档则比速度（要快过对方区间上界）。"""
    if ours is None or theirs is None:
        return False
    mine, theirs_rank = _offense_rank(ours), _offense_rank(theirs)
    if mine != theirs_rank:
        return mine < theirs_rank
    return my_speed > opp_speed_max


def build_matrix(my_pokemon, opp_pokemon):
    """行＝我方 6 只，列＝对方 6 只；每格含双方结论 + 是否我方优势。

    伤害来自 @smogon/calc（引擎不可用时自动回退简化公式）。
    """
    mine = [p for p in (my_pokemon or []) if p is not None][:6]
    theirs = [p for p in (opp_pokemon or []) if p is not None][:6]
    rows = []
    for me in mine:
        my_speed = stat_value(me, "speed")
        row = []
        for op in theirs:
            ours = best_offense(me, op, getattr(me, "moves", None), side="my")
            other = best_offense(op, me, getattr(op, "moves", None),
                                 pct_min=OPP_MOVE_PCT_MIN, side="opp")
            row.append({
                "my": ours,
                "opp": other,
                "my_label": ours["label"] if ours else "无",
                "opp_label": other["label"] if other else "无",
                "advantage": advantage(ours, other, my_speed,
                                       stat_max(op, "speed")),
            })
        rows.append(row)
    return rows


# ---------------------------------------------------------------------------
# 关键技能
# ---------------------------------------------------------------------------
def _ability_items(pokemon):
    """特性字段可能是一个对象 / 列表 / 字符串 / dict。"""
    ability = getattr(pokemon, "ability", None)
    if isinstance(ability, dict):
        return [ability]
    if isinstance(ability, (list, tuple)):
        return list(ability)
    return [ability] if ability else []


def _ability_en_names(pokemon):
    names = []
    for item in _ability_items(pokemon):
        if isinstance(item, dict):
            name = item.get("name")
        elif isinstance(item, str):
            name = item
        else:
            name = getattr(item, "name", None)
        if name:
            names.append(_key(name))
    return names


def _item_items(pokemon):
    item = getattr(pokemon, "held_item", None)
    if isinstance(item, dict):
        return [item]
    if isinstance(item, (list, tuple)):
        return list(item)
    return [item] if item else []


def _item_texts(item):
    if isinstance(item, str):
        return [item]
    if isinstance(item, dict):
        return [item.get("name"), item.get("name_zh")]
    return [getattr(item, "name", None), getattr(item, "name_zh", None)]


_MEGA_STONE_EN = re.compile(r"ite[\s-]*([xyz])$")
#: 对方道具是使用率候选：低于这个占比的 Mega 石不当作「真的会带」
STONE_PCT_MIN = 0.10


def mega_stone_tags(pokemon):
    """携带物里的 Mega 石 → (是否已知携带物, 是否带石, {x/y/z 后缀})。

    X/Y 两种形态的宝可梦（喷火龙、超梦…）必须靠石头区分：
    带的是 X 石就不能因为 Y 形态有「日照」把它算成天气手。
    对方道具候选里占比很小的石头（<10%）视为噪音，不参与判断。
    """
    items = _item_items(pokemon)
    known = bool(items)
    base_en = _key(getattr(pokemon, "slug", "") or getattr(pokemon, "name", ""))
    base_en = base_en.split("-")[0][:5]
    has_stone = False
    tags = set()
    for item in items:
        pct = _field(item, "pct") if not isinstance(item, str) else None
        if pct is not None and _num(pct) < STONE_PCT_MIN:
            continue
        for text in _item_texts(item):
            if not text:
                continue
            raw = str(text)
            low = _key(raw)
            is_stone = False
            if "进化石" in raw:                       # 中文名最可靠（进化奇石不含这仨字）
                is_stone = True
            elif base_en and "ite" in low and low.startswith(base_en):
                is_stone = True
            if not is_stone:
                continue
            has_stone = True
            if "进化石" in raw:
                tail = low[-1:]
                if tail in ("x", "y", "z"):
                    tags.add(tail)
            else:
                match = _MEGA_STONE_EN.search(low)
                if match:
                    tags.add(match.group(1))
    return known, has_stone, tags


def _form_tag(form):
    """进化形态的 X/Y/Z 后缀（mega-y → 'y'；单一 mega 形态 → None）。"""
    key = _key(getattr(form, "slug_name", "") or getattr(form, "form_name", ""))
    tail = key.split("-")[-1] if key else ""
    return tail if tail in ("x", "y", "z") else None


def _form_allowed(form, known, has_stone, tags):
    tag = _form_tag(form)
    if not known:            # 携带物未知 → 不排除
        return True
    if not has_stone:        # 明确没带 Mega 石
        return False
    if tag is None:          # 单一 Mega 形态，不会有歧义
        return True
    return tag in tags


def _form_view(pokemon, form):
    """形态视图：立绘/属性/特性换成该形态的（只给 UI 画头像/读特性用）。"""
    try:
        return dataclasses.replace(
            pokemon,
            nickname="",
            name_zh=getattr(form, "form_name_zh", "") or pokemon.name_zh,
            types=list(getattr(form, "types", None) or pokemon.types or []),
            sprite=getattr(form, "sprite", None) or pokemon.sprite,
            ability=getattr(form, "ability", None) or pokemon.ability,
        )
    except Exception:
        return pokemon


def _match_skill(pokemon, move_keys, ability_keys, move_pct_min=None,
                 ability_pct_min=None):
    """命中该项关键技能 → (True, 需要的形态或 None)。"""
    for move in (getattr(pokemon, "moves", None) or []):
        pct = _field(move, "pct")
        if (move_pct_min is not None and pct is not None
                and _num(pct) < move_pct_min):
            continue
        name = _field(move, "name") or _field(move, "name_zh")
        if _key(name) in move_keys:
            return True, None

    for item, key in zip(_ability_items(pokemon), _ability_en_names(pokemon)):
        pct = _field(item, "pct") if not isinstance(item, str) else None
        if (ability_pct_min is not None and pct is not None
                and _num(pct) < ability_pct_min):
            continue
        if key in ability_keys:
            return True, None

    # 多形态（Mega 等）：特性挂在形态上，必须是「带对应石头」的那一个
    known, has_stone, tags = mega_stone_tags(pokemon)
    for form in (getattr(pokemon, "evoforms", None) or []):
        if not _form_allowed(form, known, has_stone, tags):
            continue
        if any(key in ability_keys for key in _ability_en_names(form)):
            return True, form
    return False, None


def _skill_pokemon(pokemon_list, move_keys, ability_keys,
                   move_pct_min=None, ability_pct_min=None):
    out = []
    for pokemon in pokemon_list:
        if pokemon is None:
            continue
        hit, form = _match_skill(pokemon, move_keys, ability_keys,
                                 move_pct_min, ability_pct_min)
        if not hit:
            continue
        entry = _form_view(pokemon, form) if form is not None else pokemon
        name = getattr(entry, "display_name", "")
        if any(getattr(p, "display_name", "") == name for p in out):
            continue
        out.append(entry)
    return out


def key_skills(my_pokemon, opp_pokemon):
    """5 行关键技能：每行给双方持有者（我方精确配置，对方按使用率过滤）。

    返回的 my/opp 是 Pokemon 列表（UI 要画头像）。
    """
    mine = [p for p in (my_pokemon or []) if p is not None][:6]
    theirs = [p for p in (opp_pokemon or []) if p is not None][:6]
    rows = []
    for label, move_keys, ability_keys in KEY_SKILL_ROWS:
        rows.append({
            "label": label,
            "my": _skill_pokemon(mine, move_keys, ability_keys),
            "opp": _skill_pokemon(theirs, move_keys, ability_keys,
                                  move_pct_min=KEY_MOVE_PCT_MIN,
                                  ability_pct_min=KEY_ABILITY_PCT_MIN),
        })
    return rows
