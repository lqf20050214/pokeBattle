"""战斗状态 → @smogon/calc 的 Field。

当前阶段没有 UI（用户确认先保持空状态），全部默认关闭；需要时可以在
`config/app.json` 的 `calc.field` 里写死，保存后热加载生效：

    "calc": {
      "field": {
        "weather": "rain",          // sun/rain/sand/snow/hail/wind 或 中文
        "terrain": "electric",      // electric/grassy/misty/psychic 或 中文
        "doubles": true,
        "my_reflect": false, "opp_light_screen": false,
        "fairy_aura": false, "sword_of_ruin": false,
        "my_boosts": {"atk": 0}, "opp_boosts": {"spe": 0}
      }
    }
"""
from dataclasses import dataclass, field as dc_field

WEATHER_ALIASES = {
    "sun": "Sun", "sunny": "Sun", "晴天": "Sun", "大晴天": "Sun", "日照": "Sun",
    "rain": "Rain", "雨天": "Rain", "下雨": "Rain", "降雨": "Rain",
    "sand": "Sand", "sandstorm": "Sand", "沙暴": "Sand", "沙尘": "Sand",
    "snow": "Snow", "雪": "Snow", "下雪": "Snow", "降雪": "Snow",
    "hail": "Hail", "冰雹": "Hail",
    "wind": "Strong Winds", "乱流": "Strong Winds",
}
TERRAIN_ALIASES = {
    "electric": "Electric", "电气": "Electric", "电场": "Electric",
    "grassy": "Grassy", "青草": "Grassy", "草地": "Grassy",
    "misty": "Misty", "薄雾": "Misty", "迷雾": "Misty",
    "psychic": "Psychic", "精神": "Psychic", "超能": "Psychic",
}

BOOST_KEYS = ("atk", "def", "spa", "spd", "spe")


def _norm(table, value):
    text = str(value or "").strip()
    if not text:
        return ""
    return table.get(text.lower()) or table.get(text) or ""


@dataclass
class FieldState:
    """一次伤害计算的战场条件（缺省＝单打以外的全部关闭、双打开启）。"""

    weather: str = ""
    terrain: str = ""
    doubles: bool = True
    fairy_aura: bool = False
    dark_aura: bool = False
    aura_break: bool = False
    sword_of_ruin: bool = False
    beads_of_ruin: bool = False
    tablets_of_ruin: bool = False
    vessel_of_ruin: bool = False
    my_reflect: bool = False
    my_light_screen: bool = False
    my_aurora_veil: bool = False
    my_friend_guard: bool = False
    my_helping_hand: bool = False
    opp_reflect: bool = False
    opp_light_screen: bool = False
    opp_aurora_veil: bool = False
    opp_friend_guard: bool = False
    opp_helping_hand: bool = False
    my_boosts: dict = dc_field(default_factory=dict)
    opp_boosts: dict = dc_field(default_factory=dict)

    # ---- 构造 ------------------------------------------------------------
    @classmethod
    def from_config(cls, raw):
        raw = raw or {}
        state = cls()
        state.weather = _norm(WEATHER_ALIASES, raw.get("weather"))
        state.terrain = _norm(TERRAIN_ALIASES, raw.get("terrain"))
        for name in ("doubles", "fairy_aura", "dark_aura", "aura_break",
                     "sword_of_ruin", "beads_of_ruin", "tablets_of_ruin",
                     "vessel_of_ruin", "my_reflect", "my_light_screen",
                     "my_aurora_veil", "my_friend_guard", "my_helping_hand",
                     "opp_reflect", "opp_light_screen", "opp_aurora_veil",
                     "opp_friend_guard", "opp_helping_hand"):
            if name in raw:
                setattr(state, name, bool(raw.get(name)))
        for side in ("my", "opp"):
            boosts = raw.get(side + "_boosts")
            if isinstance(boosts, dict):
                setattr(state, side + "_boosts",
                        {k: int(v) for k, v in boosts.items() if k in BOOST_KEYS})
        return state

    # ---- 输出 ------------------------------------------------------------
    def to_js(self, attacker_side="my"):
        """按攻击方视角翻译：墙/友情防守挂在防守方，帮手挂在攻击方。"""
        defend = "opp" if attacker_side == "my" else "my"
        return {
            "doubles": self.doubles,
            "weather": self.weather,
            "terrain": self.terrain,
            "fairy_aura": self.fairy_aura,
            "dark_aura": self.dark_aura,
            "aura_break": self.aura_break,
            "sword_of_ruin": self.sword_of_ruin,
            "beads_of_ruin": self.beads_of_ruin,
            "tablets_of_ruin": self.tablets_of_ruin,
            "vessel_of_ruin": self.vessel_of_ruin,
            "attacker_side": {
                "helping_hand": getattr(self, attacker_side + "_helping_hand"),
            },
            "defender_side": {
                "reflect": getattr(self, defend + "_reflect"),
                "light_screen": getattr(self, defend + "_light_screen"),
                "aurora_veil": getattr(self, defend + "_aurora_veil"),
                "friend_guard": getattr(self, defend + "_friend_guard"),
            },
        }

    def boosts(self, side):
        return dict(self.my_boosts if side == "my" else self.opp_boosts)

    def summary(self):
        """给 UI/日志的一行摘要。"""
        parts = []
        if self.doubles:
            parts.append("双打")
        if self.weather:
            parts.append(self.weather)
        if self.terrain:
            parts.append(self.terrain + "场地")
        return " / ".join(parts) or "无状态"


_CURRENT = FieldState()


def current():
    return _CURRENT


def set_current(state):
    global _CURRENT
    _CURRENT = state or FieldState()


def load_from_config(cfg_app):
    """从 app.json 整份配置里读 calc.field；读不到就保持默认（全关）。"""
    calc_cfg = (cfg_app or {}).get("calc") or {}
    set_current(FieldState.from_config(calc_cfg.get("field")))
    return current()
