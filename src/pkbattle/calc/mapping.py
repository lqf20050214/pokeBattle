"""队伍数据 → @smogon/calc 请求体。

口径（与 pokePilot 一致）：
- **能力值只用 evs**：Champions 的 0~32 点 → `ev*8-4`（32→252），等级 50、个体值 31；
  队伍文件里的 `stats` 不参与伤害计算（两者实测经常不自洽）。
- 性格取 `nature_en[0]`，没有再解析 `nature`（支持「攻击↑/特攻↓」写法）。
- 特性/道具用英文名；**Mega 石不传**（引擎不认，且本来也不提供增伤）。
- 物种名按 `slug`（或当前形态的 `slug_name`）传，找不到时按后缀规则兜底。
"""
import re
import unicodedata

from ..team import natures

#: 我们的属性键 → 引擎键
EV_KEYS = (("hp", "hp"), ("attack", "atk"), ("defense", "def"),
           ("sp_atk", "spa"), ("sp_def", "spd"), ("speed", "spe"))

_MEGA_STONE_RE = re.compile(r"ite[\s-]*([xyz])?$")
_FORM_SUFFIXES = (("-female", "-f"), ("-male", "-m"))


def _key(text):
    text = unicodedata.normalize("NFKC", str(text or "")).strip().lower()
    return text.replace(" ", "-").replace("'", "")


def _objects(value):
    if isinstance(value, dict):
        return [value]
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value] if value else []


def _attr_name(item):
    """AttributeOption / dict / str → 名字。"""
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        return item.get("name") or ""
    return getattr(item, "name", "") or ""


def _attr_name_zh(item):
    if isinstance(item, str):
        return ""
    if isinstance(item, dict):
        return item.get("name_zh") or ""
    return getattr(item, "name_zh", "") or ""


# ---------------------------------------------------------------------------
# 单只宝可梦
# ---------------------------------------------------------------------------
def ability_name(pokemon):
    for item in _objects(getattr(pokemon, "ability", None)):
        name = _attr_name(item)
        if name:
            return str(name)
    return ""


def _ability_keys(obj):
    return [_key(_attr_name(item)) for item in _objects(getattr(obj, "ability", None))
            if _attr_name(item)]


def _is_mega_stone(name_en, name_zh, pokemon):
    if "进化石" in str(name_zh or ""):
        return True
    low = _key(name_en)
    if "ite" not in low:
        return False
    base = _key(getattr(pokemon, "slug", "") or "")[:5]
    return bool(base) and low.startswith(base)


def item_name(pokemon):
    """取最常用的非 Mega 石道具（没有就返回空串）。"""
    for item in _objects(getattr(pokemon, "held_item", None)):
        name_en = _attr_name(item)
        if _is_mega_stone(name_en, _attr_name_zh(item), pokemon):
            continue
        if name_en:
            return str(name_en)
    return ""


def nature_name(pokemon):
    for item in (getattr(pokemon, "nature_en", None) or [])[:1]:
        name = item.get("name") if isinstance(item, dict) else str(item)
        if name and name.title() in natures.NATURE_EFFECTS:
            return name.title()
    up, down, found = natures.parse_nature(getattr(pokemon, "nature", ""))
    if found:
        return natures.english_name(up, down)
    return "Hardy"


def evs_payload(pokemon):
    evs = getattr(pokemon, "evs", None) or {}
    out = {}
    for src, dst in EV_KEYS:
        try:
            value = int(float(evs.get(src, 0) or 0))
        except (TypeError, ValueError):
            value = 0
        value = max(0, min(32, value))
        out[dst] = value * 8 - 4 if value > 0 else 0
    return out


def _form_tag(form):
    key = _key(getattr(form, "slug_name", "") or getattr(form, "form_name", ""))
    tail = key.split("-")[-1] if key else ""
    return tail if tail in ("x", "y", "z") else None


def _stone_tags(pokemon):
    """(是否知道携带物, 是否带 Mega 石, {x/y/z})——只用于挑形态。"""
    items = _objects(getattr(pokemon, "held_item", None))
    known = bool(items)
    has_stone = False
    tags = set()
    for item in items:
        pct = getattr(item, "pct", None) if not isinstance(item, str) else None
        if pct is not None and float(pct) < 0.10:
            continue
        name_en = _attr_name(item)
        name_zh = _attr_name_zh(item)
        if not _is_mega_stone(name_en, name_zh, pokemon):
            continue
        has_stone = True
        raw = str(name_zh or "").strip()
        low = _key(name_en or name_zh)
        if "进化石" in raw:
            tail = low[-1:]
            if tail in ("x", "y", "z"):
                tags.add(tail)
        else:
            match = _MEGA_STONE_RE.search(low)
            if match and match.group(1):
                tags.add(match.group(1))
    return known, has_stone, tags


def active_form(pokemon):
    """卡片切到 Mega 时，`ability` 是形态的特性 → 返回那个形态。"""
    forms = [f for f in (getattr(pokemon, "evoforms", None) or [])
             if getattr(f, "slug_name", "")]
    if not forms:
        return None
    current = set(_ability_keys(pokemon))
    if not current:
        return None
    known, has_stone, tags = _stone_tags(pokemon)
    matched = []
    for form in forms:
        if not (set(_ability_keys(form)) & current):
            continue
        tag = _form_tag(form)
        if known and not has_stone:
            continue
        if tag and tags and tag not in tags:
            continue
        matched.append(form)
    return matched[0] if len(matched) == 1 else None


def _expand(name):
    cands = [name]
    for suffix, short in _FORM_SUFFIXES:
        if name.endswith(suffix):
            cands.append(name[:-len(suffix)] + short)
    if "-" in name:
        cands.append(name.rsplit("-", 1)[0])
    return cands


def species_candidates(pokemon):
    """按优先级给出一串候选物种名，引擎侧取第一个存在的。"""
    names = []
    form = active_form(pokemon)
    if form is not None:
        names.append(_key(form.slug_name))
    names.append(_key(getattr(pokemon, "slug", "")))
    out = []
    for name in names:
        if not name:
            continue
        for cand in _expand(name):
            if cand and cand not in out:
                out.append(cand)
    return out


#: 我们的能力键 → 引擎（@smogon/calc）的 boosts 键
BOOST_KEYS = {
    "attack": "atk", "defense": "def", "sp_atk": "spa", "sp_def": "spd",
    "speed": "spe",
    "atk": "atk", "def": "def", "spa": "spa", "spd": "spd", "spe": "spe",
}


def boosts_payload(pokemon, field=None, side="my"):
    """本局能力等级（日志识别）优先；没有就用配置里写死的 field.boosts。"""
    raw = getattr(pokemon, "boosts", None)
    if isinstance(raw, dict) and raw:
        out = {}
        for key, value in raw.items():
            dst = BOOST_KEYS.get(str(key).lower())
            if not dst:
                continue
            try:
                stage = int(value)
            except (TypeError, ValueError):
                continue
            stage = max(-6, min(6, stage))
            if stage:
                out[dst] = stage
        if out:
            return out
    return field.boosts(side) if field is not None else {}


def pokemon_payload(pokemon, field=None, side="my"):
    """一只宝可梦 → 引擎请求体。"""
    if pokemon is None:
        return None
    return {
        "species": species_candidates(pokemon),
        "evs": evs_payload(pokemon),
        "nature": nature_name(pokemon),
        "ability": ability_name(pokemon),
        "item": item_name(pokemon),
        "boosts": boosts_payload(pokemon, field, side),
    }


def move_name(move):
    return str(getattr(move, "name", "") or "").strip()


def move_power(move):
    """我们数据里的威力（给引擎做「招式是否认识」的校验）。"""
    try:
        return int(float(getattr(move, "power", 0) or 0))
    except (TypeError, ValueError):
        return 0
