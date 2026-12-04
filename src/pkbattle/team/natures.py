"""性格表与「攻击↑/特攻↓」这类写法的解析（不依赖 Tk，伤害与能力值共用）。

- `NATURE_EFFECTS`：英文性格 → (提升项, 下降项)，空串＝不加不减
- `NATURE_ZH`：中文性格 → 同上
- `parse_nature(text)`：英文名 / 中文名 / 箭头写法 都能解析
- `english_name(up, down)`：反查英文名（给 @smogon/calc 用）
"""

STAT_KEYS = ("hp", "attack", "defense", "sp_atk", "sp_def", "speed")

#: 性格 → (提升项, 下降项)；空字符串＝不加不减
NATURE_EFFECTS = {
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

STAT_ALIASES = {
    "hp": "hp", "体力": "hp",
    "attack": "attack", "atk": "attack", "攻击": "attack",
    "defense": "defense", "def": "defense", "防御": "defense",
    "sp_atk": "sp_atk", "spa": "sp_atk", "spatk": "sp_atk", "特攻": "sp_atk",
    "sp_def": "sp_def", "spd": "sp_def", "spdef": "sp_def", "特防": "sp_def",
    "speed": "speed", "spe": "speed", "速度": "speed",
}

_REVERSE = {}
for _name, _pair in NATURE_EFFECTS.items():
    _REVERSE.setdefault(_pair, _name)


def stat_key(text):
    return STAT_ALIASES.get(str(text or "").strip().lower())


def parse_nature(text):
    """→ (提升项, 下降项, 是否识别到)；识别不到时 found=False。"""
    raw = str(text or "").strip()
    if not raw:
        return None, None, False
    if "↑" in raw or "↓" in raw:
        up = down = None
        if "↑" in raw:
            up = stat_key(raw.split("↑")[0].split("/")[-1])
        if "↓" in raw:
            down = stat_key(raw.split("↓")[0].split("/")[-1])
        return up, down, True
    pair = (NATURE_EFFECTS.get(raw) or NATURE_EFFECTS.get(raw.title())
            or NATURE_ZH.get(raw))
    if pair is None:
        return None, None, False
    return stat_key(pair[0]), stat_key(pair[1]), True


def english_name(up, down):
    """(提升项, 下降项) → 英文性格名；未知组合退回 Hardy。"""
    pair = (up or "", down or "")
    return _REVERSE.get(pair, "Hardy")
