"""日志分析结果：写回队伍卡片 + 结果窗口文本。

写回原则：
    - 只改「展示副本」里的 Pokemon，原始识别数据不动；
    - 特性 / 道具确认后变成**单值**（pct=None，卡片不显示使用率百分比）；
    - 技能按确认顺序排到前面，剩余使用率技能顺延，最多保留 max_moves；
    - 超级进化：返回形态序号，由调用方切卡面（速度轴/伤害矩阵自动跟着走）。
"""
import os

from ..team.models import Ability, HeldItem, Move

TERRAIN_ZH = {"psychic": "精神场地", "electric": "电气场地",
              "grassy": "青草场地", "misty": "薄雾场地"}
WEATHER_ZH = {"sun": "晴天", "rain": "下雨", "sand": "沙尘暴",
              "snow": "下雪", "hail": "冰雹"}
AURA_ZH = {"fairy": "妖精气场", "dark": "暗黑气场"}
ROOM_ZH = {"trick_room": "戏法空间", "wonder_room": "奇妙空间",
           "magic_room": "魔法空间"}
SIDE_ZH = {"my": "我方", "opp": "对方"}


#: 场况基础持续回合数：顺风 4；空间/场地/墙/天气 5。
#: 结束只有两种信号：① 日志提示结束（analyzer 直接清掉该场况）；② 剩余回合减到 0 就消失。
#: 减到 0 还没收到结束提示 → 说明这一局用的是更长的版本，按 8 回合重新计。
EFFECT_TURNS = {"tailwind": 4, "room": 5, "terrain": 5, "weather": 5}


def _effect_window(info, base, turn):
    """场况的回合窗口 → (总回合, 剩余回合)；已经过期返回 None。

    回合只认日志里的 `第N回合` 行（写进 analyzer.turn）。没有回合行的日志 turn
    恒为 1 → elapsed=0，只显示满值（5/5），不做任何估算；这类局靠结束句清除场况。
    超过基础回合数还没结束（没有结束提示）→ 按 8 回合算；8 回合走完才消失。
    """
    info = info if isinstance(info, dict) else {}
    try:
        start = int(info.get("turn") or 0)
        current = int(turn or 0)
    except (TypeError, ValueError):
        return base, base
    if not start or current <= 0:       # 没有回合信息（老日志）：只显示基础值
        return base, base
    elapsed = max(0, current - start)
    total = 8 if elapsed >= base else base
    remaining = total - elapsed
    if remaining <= 0:
        return None
    return total, remaining


def field_effects(field, turn=0):
    """日志识别到的场况 → 视频上方的悬浮窗数据。

    kind: shared 放中间（向下排列）/ my 放左侧 / opp 放右侧；
    turns: 总回合数；remaining: 剩余回合数；0 表示不显示（气场没有回合限制）。
    已经结束的场况不会被返回。
    """
    field = field or {}
    out = []

    def add(kind, label, info, base):
        window = _effect_window(info, base, turn)
        if window is None:
            return
        total, remaining = window
        out.append({"kind": kind, "label": label,
                    "turns": total, "remaining": remaining})

    weather = field.get("weather") or {}
    if weather.get("value"):
        add("shared", WEATHER_ZH.get(weather["value"], weather["value"]),
            weather, EFFECT_TURNS["weather"])
    terrain = field.get("terrain") or {}
    if terrain.get("value"):
        add("shared", TERRAIN_ZH.get(terrain["value"], terrain["value"]),
            terrain, EFFECT_TURNS["terrain"])
    for key in (field.get("aura") or {}):
        out.append({"kind": "shared", "label": AURA_ZH.get(key, key),
                    "turns": 0, "remaining": 0})
    for key, info in (field.get("rooms") or {}).items():
        add("shared", ROOM_ZH.get(key, key), info, EFFECT_TURNS["room"])
    for side in ("my", "opp"):
        info = (field.get("tailwind") or {}).get(side)
        if info:
            add(side, "顺风", info, EFFECT_TURNS["tailwind"])
    return out


def state_for(analyzer, pokemon, side="opp"):
    """按名字找该宝可梦的分析状态（兼容 name_zh/name/nickname）。"""
    if analyzer is None or pokemon is None:
        return None
    states = analyzer.mon.get(side) or {}
    for name in analyzer.lexicon.species_names(pokemon):
        state = states.get(name)
        if state is not None:
            return state
    return None


def _make_move(name_zh, info):
    info = info or {}
    return Move(
        name=info.get("name", "") or name_zh,
        name_zh=info.get("name_zh", "") or name_zh,
        power=info.get("power"),
        accuracy=info.get("accuracy"),
        category=info.get("category", "") or "",
        type=info.get("type", "") or "",
        priority=info.get("priority", 0) or 0,
        short_effect=info.get("short_effect", "") or "",
        short_effect_zh=info.get("short_effect_zh", "") or "",
        ailment=info.get("ailment", "none") or "none",
        ailment_chance=info.get("ailment_chance", 0) or 0,
        flinch_chance=info.get("flinch_chance", 0) or 0,
        stat_changes=info.get("stat_changes", []) or [],
        pp=info.get("pp"),
    )


def _apply_pp(pokemon, state, lexicon):
    """按本局使用次数写回 PP：用过 → 剩余/最大，没用过 → 保持占位符。"""
    uses = getattr(state, "move_uses", None) or {}
    changed = False
    for move in (getattr(pokemon, "moves", None) or []):
        if isinstance(move, str):
            continue
        name = getattr(move, "name_zh", "") or getattr(move, "name", "")
        count = 0
        for key in (name, getattr(move, "name", "") or ""):
            if key:
                count = max(count, int(uses.get(key, 0) or 0))
        pp_max = getattr(move, "pp", None)
        if pp_max is None and lexicon is not None:
            info = lexicon.move_info(name) if name else None
            pp_max = (info or {}).get("pp")
        if pp_max is None:
            continue
        pp_max = int(pp_max)
        pp_cur = max(0, pp_max - count) if count > 0 else None
        if getattr(move, "pp", None) != pp_max:
            move.pp = pp_max
            changed = True
        if getattr(move, "pp_cur", None) != pp_cur:
            move.pp_cur = pp_cur
            changed = True
    return changed


def _apply_boosts(pokemon, state):
    """把本局能力等级写回 Pokemon（卡片画 △/▼，伤害计算也读它）。"""
    raw = getattr(state, "boosts", None) or {}
    clean = {}
    for key, value in raw.items():
        try:
            stage = int(value)
        except (TypeError, ValueError):
            continue
        if stage:
            clean[key] = max(-6, min(6, stage))
    if getattr(pokemon, "boosts", None) == clean:
        return False
    pokemon.boosts = clean
    return True


def clear_battle_state(pokemon):
    """清掉剩余 PP 与能力等级（新对局 / 重置时回到初始状态）。"""
    changed = False
    for move in (getattr(pokemon, "moves", None) or []):
        if isinstance(move, str):
            continue
        if getattr(move, "pp_cur", None) is not None:
            move.pp_cur = None
            changed = True
    if getattr(pokemon, "boosts", None):
        pokemon.boosts = {}
        changed = True
    return changed


def apply_battle_state_to_slots(analyzer, slots, side="my"):
    """只写回「本局动态状态」（PP / 能力等级）。

    我方技能表由配置决定，不因日志增删/排序，所以不能走 apply_to_pokemon。
    """
    changed = []
    if analyzer is None:
        return changed
    for index, pokemon in enumerate(slots or []):
        if pokemon is None:
            continue
        state = state_for(analyzer, pokemon, side)
        if state is None:
            continue
        hits = {}
        if _apply_pp(pokemon, state, analyzer.lexicon):
            hits["pp"] = True
        if _apply_boosts(pokemon, state):
            hits["boosts"] = dict(pokemon.boosts)
        if hits:
            changed.append((index, hits))
    return changed


def _make_ability(name_zh, info):
    info = info or {}
    return Ability(
        name=info.get("name", "") or name_zh,
        name_zh=info.get("name_zh", "") or name_zh,
        description=info.get("effect", "") or "",
        description_zh=info.get("effect_zh", "")
        or info.get("short_effect_zh", "") or "",
        pct=None,
    )


def _make_item(name_zh, info):
    info = info or {}
    return HeldItem(
        name=info.get("name", "") or name_zh,
        name_zh=info.get("name_zh", "") or name_zh,
        description=info.get("short_effect", "") or "",
        description_zh=info.get("short_effect_zh", "") or "",
        pct=None,
    )


def _form_index(pokemon, mega):
    forms = list(getattr(pokemon, "evoforms", None) or [])
    if not forms or not mega:
        return 0
    base = str(mega).replace("超级", "").strip()
    for index, form in enumerate(forms, start=1):
        form_zh = getattr(form, "form_name_zh", "") or ""
        if form_zh and (form_zh == base or base in form_zh
                        or form_zh in str(mega)):
            return index
    if len(forms) == 1:
        return 1
    return 0


def apply_to_pokemon(pokemon, state, lexicon, max_moves=10):
    """把分析结论写进 Pokemon，返回 {字段: 新值}（无变化返回空 dict）。"""
    if pokemon is None or state is None:
        return {}
    changes = {}

    if state.abilities:
        name = state.abilities[-1]
        current = pokemon.ability_names()
        if current != [name]:
            pokemon.ability = [_make_ability(name,
                                             lexicon.ability_info(name) if lexicon else None)]
            changes["ability"] = name

    if state.items:
        name = state.items[-1]
        current = pokemon.item_names()
        if current != [name]:
            pokemon.held_item = [_make_item(name,
                                            lexicon.item_info(name) if lexicon else None)]
            changes["item"] = name

    if state.moves:
        confirmed = []
        for name in state.moves:
            info = lexicon.move_info(name) if lexicon else None
            confirmed.append(_make_move(name, info))
        names = [m.name_zh or m.name for m in confirmed]
        rest = [m for m in (pokemon.moves or [])
                if (getattr(m, "name_zh", "") or getattr(m, "name", "")) not in names]
        merged = (confirmed + rest)[:max(1, int(max_moves or 10))]
        current_names = [(getattr(m, "name_zh", "") or getattr(m, "name", ""))
                         for m in (pokemon.moves or [])]
        merged_names = [(m.name_zh or m.name) for m in merged]
        if current_names != merged_names:
            pokemon.moves = merged
            changes["moves"] = names

    if state.mega:
        index = _form_index(pokemon, state.mega)
        if index and getattr(pokemon, "_analysis_form", 0) != index:
            changes["form_index"] = index
            setattr(pokemon, "_analysis_form", index)

    # 使用次数 → 剩余 PP（技能名没变时也要刷新）
    if _apply_pp(pokemon, state, lexicon):
        changes.setdefault("pp", True)

    # 能力等级（提高/降低 → 卡片 △/▼ + 伤害计算）
    if _apply_boosts(pokemon, state):
        changes.setdefault("boosts", dict(pokemon.boosts))

    return changes


def apply_to_slots(analyzer, slots, max_moves=10):
    """对 6 个展示槽位写回，返回 [(槽位序号, changes)]。"""
    changed = []
    for index, pokemon in enumerate(slots or []):
        state = state_for(analyzer, pokemon, "opp")
        if state is None:
            continue
        changes = apply_to_pokemon(pokemon, state, analyzer.lexicon, max_moves)
        if changes:
            changed.append((index, changes))
    return changed


# ---------------------------------------------------------------------------
# 结果窗口
# ---------------------------------------------------------------------------
def _pad(text, width):
    """按显示宽度粗略补空格（中文按 2 格算）。"""
    text = str(text or "")
    shown = sum(2 if ord(ch) > 127 else 1 for ch in text)
    return text + " " * max(0, width - shown)


def format_report(analyzer):
    """返回结果窗口要显示的多行文本列表。"""
    snap = analyzer.snapshot()
    progress = snap.get("progress") or {}
    lines = []
    lines.append("日志: %s" % (snap.get("log") or "-"))
    lines.append("模式: %s   进度: %d/%d 行   未识别: %d 行"
                 % (snap.get("mode") or "-",
                    progress.get("lines_done") or 0,
                    progress.get("lines_total") or 0,
                    len(snap.get("unmatched") or [])))
    trainers = snap.get("trainers") or {}
    if trainers:
        lines.append("训练家: " + "、".join(
            "%s=%s" % (name, SIDE_ZH.get(side, side))
            for name, side in trainers.items()))
    lines.append("")

    opp = (snap.get("sides") or {}).get("opp") or {}
    appeared = opp.get("appeared") or []
    roster = opp.get("roster") or []
    lines.append("对方出场 %d/%d" % (len(appeared), len(roster) or 6))
    for mon in appeared:
        flags = []
        if not mon.get("in_roster"):
            flags.append("不在队伍快照")
        if mon.get("mega"):
            flags.append(mon["mega"])
        if mon.get("faint_ts"):
            flags.append("已倒下")
        lines.append("  %s 首见 %s  技能: %s  特性: %s  道具: %s%s"
                     % (_pad(mon.get("species"), 14),
                        mon.get("first_ts") or "-",
                        "、".join(mon.get("moves") or []) or "-",
                        "、".join(mon.get("abilities") or []) or "-",
                        "、".join(mon.get("items") or []) or "-",
                        ("  [" + " / ".join(flags) + "]") if flags else ""))
    if not appeared:
        lines.append("  （还没有出场记录）")
    not_seen = opp.get("not_seen") or []
    if not_seen:
        lines.append("  未出场: " + "、".join(not_seen))
    lines.append("")

    field = snap.get("field") or {}
    lines.append("场况")
    terrain = field.get("terrain") or {}
    if terrain.get("value"):
        lines.append("  场地: %s（%s %s · %s）"
                     % (TERRAIN_ZH.get(terrain["value"], terrain["value"]),
                        SIDE_ZH.get(terrain.get("side"), ""),
                        terrain.get("source") or "-",
                        terrain.get("ability") or "-"))
    weather = field.get("weather") or {}
    if weather.get("value"):
        lines.append("  天气: %s" % WEATHER_ZH.get(weather["value"],
                                                  weather["value"]))
    for key, info in (field.get("aura") or {}).items():
        lines.append("  气场: %s（%s %s）"
                     % (AURA_ZH.get(key, key),
                        SIDE_ZH.get(info.get("side"), ""),
                        info.get("source") or "-"))
    def _ts_of(info):
        if isinstance(info, str):
            return info
        return (info or {}).get("ts") or "-"

    tailwind = field.get("tailwind") or {}
    for side in ("my", "opp"):
        info = tailwind.get(side)
        if info:
            lines.append("  顺风: %s（%s）"
                         % (SIDE_ZH.get(side, side), _ts_of(info)))
    rooms = field.get("rooms") or {}
    for key, info in rooms.items():
        lines.append("  空间: %s（%s）"
                     % (ROOM_ZH.get(key, key), _ts_of(info)))
    if len(lines) and lines[-1] == "场况":
        lines.append("  （无）")
    lines.append("")

    damage = snap.get("damage_events") or []
    lines.append("伤害记录 %d 条（2.3 EV/速度分析预留）" % len(damage))
    for ev in damage[-12:]:
        attacker = ev.get("attacker") or "?"
        move = ev.get("move") or "-"
        eff = (ev.get("effectiveness") or {}).get("text") or ""
        lines.append("  %s %s → %s  %s  %s%%→%s%%%s"
                     % (ev.get("ts") or "-", attacker, ev.get("defender") or "-",
                        move, ev.get("pct_before"), ev.get("pct_after"),
                        ("  " + eff) if eff else ""))
    if not damage:
        lines.append("  （还没有可配对的伤害）")
    lines.append("")

    unmatched = snap.get("unmatched") or []
    lines.append("未识别行 %d 条" % len(unmatched))
    for item in unmatched[:20]:
        lines.append("  %s %s" % (item.get("ts") or "-", item.get("text")))
    if len(unmatched) > 20:
        lines.append("  …（还有 %d 条，导出 JSON 查看）" % (len(unmatched) - 20))
    return lines


def export_text(analyzer):
    return "\n".join(format_report(analyzer))


def analysis_path_hint(analyzer):
    try:
        return analyzer.default_path()
    except Exception:
        return os.path.join("logs", "analysis")
