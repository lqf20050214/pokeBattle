"""队伍卡片/速度轴/伤害面板共用的纯数据逻辑。

从 Tk 版 ui/team_panel.py / ui/speed_panel.py / ui/duel_panel.py 原样移植，
不含任何 UI 依赖 —— 迁移完成后 Tk 版可整体删除而不影响这里。
"""
import colorsys

TYPE_ZH = {
    "normal": "一般", "fighting": "格斗", "flying": "飞行", "poison": "毒",
    "ground": "地面", "rock": "岩石", "bug": "虫", "ghost": "幽灵",
    "steel": "钢", "fire": "火", "water": "水", "grass": "草",
    "electric": "电", "psychic": "超能力", "ice": "冰", "dragon": "龙",
    "dark": "恶", "fairy": "妖精",
}
TYPE_COLOR = {
    "normal": "#A8A77A", "fighting": "#C22E28", "flying": "#A98FF3",
    "poison": "#A33EA1", "ground": "#E2BF65", "rock": "#B6A136",
    "bug": "#A6B91A", "ghost": "#735797", "steel": "#B7B7CE",
    "fire": "#EE8130", "water": "#6390F0", "grass": "#7AC74C",
    "electric": "#F7D02C", "psychic": "#F95587", "ice": "#96D9D6",
    "dragon": "#6F35FC", "dark": "#705746", "fairy": "#D685AD",
}
STAT_KEYS = [
    ("hp", "HP"), ("attack", "攻击"), ("defense", "防御"),
    ("sp_atk", "特攻"), ("sp_def", "特防"), ("speed", "速度"),
]
STAT_ALIASES = {
    "hp": "hp", "attack": "attack", "defense": "defense",
    "sp_atk": "sp_atk", "spatk": "sp_atk", "sp_def": "sp_def",
    "spdef": "sp_def", "speed": "speed",
    "攻击": "attack", "防御": "defense", "特攻": "sp_atk",
    "特防": "sp_def", "速度": "speed", "体力": "hp",
}
NATURES = {
    "Hardy": ("", ""), "Lonely": ("attack", "defense"),
    "Brave": ("attack", "speed"), "Adamant": ("attack", "sp_atk"),
    "Naughty": ("attack", "sp_def"), "Bold": ("defense", "attack"),
    "Docile": ("", ""), "Relaxed": ("defense", "speed"),
    "Impish": ("defense", "sp_atk"), "Lax": ("defense", "sp_def"),
    "Timid": ("speed", "attack"), "Hasty": ("speed", "defense"),
    "Serious": ("", ""), "Jolly": ("speed", "sp_atk"),
    "Naive": ("speed", "sp_def"), "Modest": ("sp_atk", "attack"),
    "Mild": ("sp_atk", "defense"), "Quiet": ("sp_atk", "speed"),
    "Bashful": ("", ""), "Rash": ("sp_atk", "sp_def"),
    "Calm": ("sp_def", "attack"), "Gentle": ("sp_def", "defense"),
    "Sassy": ("sp_def", "speed"), "Careful": ("sp_def", "sp_atk"),
    "Quirky": ("", ""),
}
NATURE_ZH = {
    "勤奋": ("", ""), "孤独": ("attack", "defense"),
    "勇敢": ("attack", "speed"), "固执": ("attack", "sp_atk"),
    "顽皮": ("attack", "sp_def"), "大胆": ("defense", "attack"),
    "坦率": ("", ""), "悠闲": ("defense", "speed"),
    "淘气": ("defense", "sp_atk"), "乐天": ("defense", "sp_def"),
    "胆小": ("speed", "attack"), "急躁": ("speed", "defense"),
    "认真": ("", ""), "爽朗": ("speed", "sp_atk"),
    "天真": ("speed", "sp_def"), "内敛": ("sp_atk", "attack"),
    "慢吞吞": ("sp_atk", "defense"), "冷静": ("sp_atk", "speed"),
    "害羞": ("", ""), "马虎": ("sp_atk", "sp_def"),
    "温和": ("sp_def", "attack"), "温顺": ("sp_def", "defense"),
    "自大": ("sp_def", "speed"), "慎重": ("sp_def", "sp_atk"),
    "浮躁": ("", ""),
}

# 进化形态按钮文字
_FORM_LABELS = {
    "mega": "M", "mega-x": "M-X", "mega-y": "M-Y", "mega-z": "M-Z",
    "mega z": "M-Z", "mega-nium": "M-N", "blade-forme": "B", "hero": "H",
}

PP_PLACEHOLDER = "--/--"
BOOST_UP = "#1f9d55"
BOOST_DOWN = "#c0392b"


def type_zh(t):
    t = (t or "").lower()
    return TYPE_ZH.get(t, (t or "?").capitalize())


def type_color(t):
    return TYPE_COLOR.get((t or "").lower(), "#8a8a8a")


def clip(text, n):
    text = str(text or "")
    return text if len(text) <= n else text[:max(1, n - 1)] + "…"


def fit_chars(px, char_w):
    """按可用像素估算可显示字符数。"""
    return max(2, int(px // max(1.0, char_w)))


def form_label(form):
    key = (getattr(form, "form_name", "") or "").strip().lower()
    if key in _FORM_LABELS:
        return _FORM_LABELS[key]
    if key.startswith("mega"):
        tail = key[4:].strip("- ").strip()
        return ("M-" + tail.upper()[:2]) if tail else "M"
    return (key[:2].upper() or "F")


def first_option(value):
    if isinstance(value, list):
        return value[0] if value else None
    if value is None or isinstance(value, str):
        return None
    return value


def _pct_text(pct):
    try:
        p = float(pct)
    except (TypeError, ValueError):
        return ""
    if p <= 1:
        p *= 100
    return " %.0f%%" % p


def item_text(pokemon, opponent=False):
    opt = first_option(getattr(pokemon, "held_item", None))
    if opt is None:
        return "—"
    name = getattr(opt, "name_zh", "") or getattr(opt, "name", "") or "—"
    if opponent:
        pct = getattr(opt, "pct", None)
        if pct:
            return name + _pct_text(pct)
    return name


def ability_text(pokemon, opponent=False, ability=None):
    value = ability if ability is not None else getattr(pokemon, "ability",
                                                        None)
    opt = first_option(value)
    if opt is None:
        return "—"
    name = getattr(opt, "name_zh", "") or getattr(opt, "name", "") or "—"
    if opponent:
        pct = getattr(opt, "pct", None)
        if pct:
            return name + _pct_text(pct)
    return name


def norm_stat(token):
    s = (token or "").strip().lower().replace("-", "_").replace(" ", "_")
    return STAT_ALIASES.get(s, s)


def nature_mods(pokemon):
    raw = (getattr(pokemon, "nature", "") or "").strip()
    if not raw:
        return "", ""
    if raw in NATURES:
        return NATURES[raw]
    if raw.title() in NATURES:
        return NATURES[raw.title()]
    if raw in NATURE_ZH:
        return NATURE_ZH[raw]
    if "↑" in raw or "↓" in raw:
        up = raw.split("↑")[0].split("/")[-1].strip() if "↑" in raw else ""
        down = raw.split("↓")[0].split("/")[-1].strip() if "↓" in raw else ""
        return norm_stat(up), norm_stat(down)
    return "", ""


def stat_value(value):
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return "%s~%s" % (value[0], value[1])
    if value is None or value == "":
        return "—"
    return str(value)


def boost_badge(stage):
    """本局能力等级 → (文字, 颜色)；实心箭头 ▲/▼，0/无效返回 ("", "")。"""
    try:
        stage = int(stage or 0)
    except (TypeError, ValueError):
        return "", ""
    if stage > 0:
        return "▲%d" % min(6, stage), BOOST_UP
    if stage < 0:
        return "▼%d" % min(6, -stage), BOOST_DOWN
    return "", ""


def _get(move, key, default=None):
    if isinstance(move, dict):
        return move.get(key, default)
    return getattr(move, key, default)


def move_data(move):
    if move is None:
        return None
    if isinstance(move, str):
        return {"prio_text": "0", "name": move, "type": "",
                "power": "—", "pp": PP_PLACEHOLDER}
    priority = _get(move, "priority", 0) or 0
    try:
        priority = int(priority)
    except (TypeError, ValueError):
        priority = 0
    prio_text = ("+%d" % priority) if priority > 0 else str(priority)
    name = _get(move, "name_zh", "") or _get(move, "name", "") or "—"
    power = _get(move, "power", None)
    pp_cur = _get(move, "pp_cur", None)
    pp_max = _get(move, "pp_max", None)
    if pp_max is None:
        pp_max = _get(move, "pp", None)
    if pp_cur is None:
        pp = PP_PLACEHOLDER
    elif pp_max is not None:
        pp = "%s/%s" % (pp_cur, pp_max)
    else:
        pp = str(pp_cur)
    return {
        "prio_text": prio_text,
        "priority": priority,
        "name": name,
        "type": _get(move, "type", "") or "",
        "power": "—" if power is None else str(power),
        "pp": pp,
    }


# ---------------------------------------------------------------------------
# 速度轴数据逻辑（ui/speed_panel.py 移植）
# ---------------------------------------------------------------------------
def speed_value(value):
    """stats["speed"] -> (最小, 最大)。我方单值，对方 [min, max]。"""
    if isinstance(value, (list, tuple)):
        try:
            lo, hi = float(value[0]), float(value[-1])
        except (TypeError, ValueError, IndexError):
            return 0.0, 0.0
        return min(lo, hi), max(lo, hi)
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0.0, 0.0
    return v, v


def stats_speed(pokemon):
    stats = getattr(pokemon, "stats", None)
    if isinstance(stats, dict):
        return speed_value(stats.get("speed"))
    return 0.0, 0.0


def base_stat(pokemon):
    base_stats = getattr(pokemon, "base_stats", None)
    if not isinstance(base_stats, dict):
        return None
    try:
        base = float(base_stats.get("speed"))
    except (TypeError, ValueError):
        return None
    return base if base > 0 else None


def base_speed(pokemon):
    """种族速度 → (EV0, EV32) 的「无性格修正」区间。"""
    base = base_stat(pokemon)
    if base is None:
        return None
    return base + 20, base + 20 + 32


def _speed_nature(pokemon):
    names = []
    raw = (getattr(pokemon, "nature", "") or "").strip()
    if raw:
        names.append(raw)
    for item in (getattr(pokemon, "nature_en", None) or [])[:1]:
        if isinstance(item, dict):
            names.extend([item.get("name"), item.get("name_zh")])
        else:
            names.append(str(item))
    for name in names:
        if not name:
            continue
        pair = (NATURES.get(name) or NATURES.get(name.title())
                or NATURE_ZH.get(name))
        if pair:
            up, down = pair
            return 1.1 if up == "speed" else (0.9 if down == "speed" else 1.0)
        if "↑" in name or "↓" in name:
            up = name.split("↑")[0].split("/")[-1] if "↑" in name else ""
            down = name.split("↓")[0].split("/")[-1] if "↓" in name else ""
            up, down = norm_stat(up), norm_stat(down)
            return 1.1 if up == "speed" else (0.9 if down == "speed" else 1.0)
    return 1.0


def usage_speed(pokemon):
    """使用率第一的性格/EV 配置下的速度实数；算不出返回 None。"""
    base = base_stat(pokemon)
    if base is None:
        return None
    ev = 0
    evs = getattr(pokemon, "evs", None)
    if isinstance(evs, dict):
        try:
            ev = int(evs.get("speed") or 0)
        except (TypeError, ValueError):
            ev = 0
    return int(round((base + 20 + ev) * _speed_nature(pokemon)))


def holds_scarf(pokemon):
    item = getattr(pokemon, "held_item", None)
    options = item if isinstance(item, list) else [item]
    for opt in options:
        if opt is None:
            continue
        if isinstance(opt, dict):
            names = [opt.get("name"), opt.get("name_zh")]
        elif isinstance(opt, str):
            names = [opt]
        else:
            names = [getattr(opt, "name", None), getattr(opt, "name_zh", None)]
        for name in names:
            if not name:
                continue
            text = str(name)
            key = text.strip().lower().replace("-", " ").replace("_", " ")
            if key in ("choice scarf", "choicescarf") or "围巾" in text:
                return True
    return False


def my_speed(pokemon):
    """我方速度实数 → (值, 是否围巾)；讲究围巾按 1.5 倍。"""
    _, hi = stats_speed(pokemon)
    if hi > 0 and holds_scarf(pokemon):
        return hi * 1.5, True
    return hi, False


def speed_band(pokemon):
    """(nat_lo, raw_lo, raw_hi, nat_hi)；单值速度四元相同。"""
    lo, hi = stats_speed(pokemon)
    raw = base_speed(pokemon)
    if raw is None or hi <= lo:
        return lo, lo, hi, hi
    raw_lo = min(max(raw[0], lo), hi)
    raw_hi = min(max(raw[1], lo), hi)
    return lo, raw_lo, raw_hi, hi


def rank_colors(count):
    """快 → 慢：绿(120°) → 黄(60°) → 红(0°) 的 count 档颜色。"""
    out = []
    for i in range(count):
        t = 0.0 if count <= 1 else i / float(count - 1)
        r, g, b = colorsys.hsv_to_rgb((120.0 * (1.0 - t)) / 360.0, 0.78, 0.80)
        out.append("#%02x%02x%02x" % (int(r * 255), int(g * 255),
                                       int(b * 255)))
    return out


def lighten(color, ratio=0.55):
    r = int(color[1:3], 16)
    g = int(color[3:5], 16)
    b = int(color[5:7], 16)
    return "#%02x%02x%02x" % tuple(int(c + (255 - c) * ratio)
                                   for c in (r, g, b))


def spread(ys, gap, lo, hi):
    """把一列 y 推开避免文字重叠（保持顺序），夹在 [lo, hi] 内。"""
    if not ys:
        return []
    order = sorted(range(len(ys)), key=lambda i: ys[i])
    out = [0.0] * len(ys)
    prev = None
    for idx in order:
        y = ys[idx]
        if prev is not None and y - prev < gap:
            y = prev + gap
        out[idx] = y
        prev = y
    first = min(out)
    last = max(out)
    if last > hi:
        d = last - hi
        out = [y - d for y in out]
        first -= d
    if first < lo:
        d = lo - first
        out = [y + d for y in out]
    return out


def tier_color(pct, low=25.0, high=75.0):
    """伤害百分比 → 颜色：低绿 / 中黄 / 高红。"""
    if pct < low:
        return "#54b07a"
    if pct > high:
        return "#dd5b5b"
    return "#e0a92e"
