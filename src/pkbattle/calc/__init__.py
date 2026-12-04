"""伤害计算：@smogon/calc（内嵌 V8）封装。

对外只有几件事：
    damage(attacker, defender, move, field=None, side="my") -> dict | None
    damage_batch(triples, field=None, side="my")            -> [dict | None]
    available() / status()                                  -> 引擎状态
    load_field_from_config(cfg_app)                         -> 读 app.json 的状态

返回的 dict：{"low", "high", "damage"(16 档), "hp"(防守方 HP), "desc"}
失败返回 None —— 上层（team/matchup.py）负责回退到纯 Python 公式。
"""
from . import field_state
from .engine import CalcEngine, engine

__all__ = [
    "CalcEngine", "engine", "damage", "damage_batch", "available", "status",
    "field_state", "load_field_from_config",
]


def damage(attacker, defender, move, field=None, side="my"):
    return engine.damage(attacker, defender, move, field=field, side=side)


def damage_batch(triples, field=None, side="my"):
    return engine.damage_batch(triples, field=field, side=side)


def available():
    return engine.available()


def status():
    return engine.status()


def load_field_from_config(cfg_app):
    return field_state.load_from_config(cfg_app)
