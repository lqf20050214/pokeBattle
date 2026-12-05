"""战斗日志 → 对战事实状态机。

输入两条路径：
    生产：pipeline 合成的 `[血量·对方1] …` / `[特性·对方] …` + 纯文本战斗句
    调试：直接喂 txt 的每一行（标签都在文本里，重新解析）

输出：
    - `facts`：逐行结论（UI 内联展示）
    - `mon[side][species]`：出场宝可梦的技能/特性/道具/形态
    - `field`：天气/场地/气场/空间/顺风
    - `damage_events`：伤害流水（2.3 EV/速度分析的预留入口）

设计要点：
    1. `对手的` 前缀是本作日志的阵营标记；没标记的普通句默认我方（可配）。
    2. 物种先在本局闭集里找，找不到才落全库精确；错字只在闭集内模糊。
    3. `[特性]` 标签可能写着道具，词性一律用全量中文字典判定。
    4. 生产环境的 HP 可能比「使出了X」先到：用时间窗挂起配对，不丢事件。
"""
import json
import os
import re
from dataclasses import dataclass, field
from typing import Optional

from ..config import ROOT
from .lexicon import Lexicon, _attr_names
from .templates import LineTemplates, ParsedLine
from .vocab import BattleVocab, canonical_name

SCHEMA = "pkbattle.analysis/1"

SIDE_ZH = {"my": "我方", "opp": "对方"}
SIDE_SHORT = {"my": "我方", "opp": "对方"}
_ANY_SIDE = {"我方": "my", "对方": "opp", "my": "my", "opp": "opp"}

TERRAIN_ZH = {"psychic": "精神场地", "electric": "电气场地",
              "grassy": "青草场地", "misty": "薄雾场地"}
WEATHER_ZH = {"sun": "晴天", "rain": "下雨", "sand": "沙尘暴",
              "snow": "下雪", "hail": "冰雹"}
AURA_ZH = {"fairy": "妖精气场", "dark": "暗黑气场"}
EFF_MULT = {"无比绝佳": 4.0, "绝佳": 2.0, "不理想": 0.5,
            "一般": 1.0, "没有效果": 0.0}
STAT_ALIASES = {"攻击": "attack", "防御": "defense", "特攻": "sp_atk",
                "特防": "sp_def", "速度": "speed",
                "命中率": "accuracy", "闪避率": "evasion"}
STAT_ZH = {"attack": "攻击", "defense": "防御", "sp_atk": "特攻",
           "sp_def": "特防", "speed": "速度",
           "accuracy": "命中", "evasion": "闪避"}


def _pct_from_key(key):
    """'100%' / '46/207' / '100' → 百分比整数。"""
    if key is None:
        return None
    text = str(key).strip()
    if not text:
        return None
    if text.endswith("%"):
        try:
            return int(round(float(text[:-1])))
        except ValueError:
            return None
    if "/" in text:
        try:
            cur, mx = text.split("/", 1)
            cur, mx = float(cur), float(mx)
            return int(round(cur * 100.0 / mx)) if mx else None
        except ValueError:
            return None
    try:
        return int(round(float(text)))
    except ValueError:
        return None


def _mmss_to_s(ts):
    try:
        mm, ss = str(ts).split(":")
        return int(mm) * 60 + int(ss)
    except Exception:
        return None


@dataclass
class Fact:
    line: int
    ts: str
    kind: str
    side: str = ""
    subject: str = ""
    value: str = ""
    template: str = ""
    conf: float = 1.0
    note: str = ""

    def to_dict(self):
        return {"line": self.line, "ts": self.ts, "kind": self.kind,
                "side": self.side, "subject": self.subject,
                "value": self.value, "template": self.template,
                "conf": round(float(self.conf or 0.0), 2),
                "note": self.note}


@dataclass
class MonState:
    species: str = ""
    side: str = "opp"
    slot: Optional[int] = None
    first_ts: str = ""
    conf: float = 0.0
    in_roster: bool = False
    moves: list = field(default_factory=list)
    move_uses: dict = field(default_factory=dict)   # 技能名 → 本局使用次数
    abilities: list = field(default_factory=list)
    items: list = field(default_factory=list)
    mega: str = ""
    faint_ts: str = ""
    protected_ts: str = ""
    redirect_ts: str = ""
    boosts: dict = field(default_factory=dict)
    hp_log: list = field(default_factory=list)

    def to_dict(self):
        return {
            "species": self.species,
            "first_ts": self.first_ts,
            "moves": list(self.moves),
            "move_uses": dict(self.move_uses),
            "abilities": list(self.abilities),
            "items": list(self.items),
            "mega": self.mega,
            "conf": round(float(self.conf or 0.0), 2),
            "in_roster": self.in_roster,
            "slot": (self.slot + 1) if self.slot is not None else None,
            "faint_ts": self.faint_ts,
            "boosts": dict(self.boosts),
            "hp_log": list(self.hp_log),
            "last_hp": (self.hp_log[-1]["after"] if self.hp_log else None),
        }


@dataclass
class Step:
    line: int = 0
    raw: str = ""
    ts: str = ""
    kind: str = "text"
    template: str = ""
    matched: bool = True
    done: bool = False
    facts: list = field(default_factory=list)
    display: list = field(default_factory=list)


def _unique_append(seq, value):
    if value and value not in seq:
        seq.append(value)
        return True
    return False


class BattleLogAnalyzer:
    def __init__(self, cfg=None, templates=None, lexicon=None):
        self.cfg = cfg
        self._cfg_data = None
        self._templates = templates
        self._lexicon = lexicon
        self._refresh_config(force=True)
        self.reset()

    # ---- 配置 ------------------------------------------------------------
    def _refresh_config(self, force=False):
        data = {}
        if self.cfg is not None and hasattr(self.cfg, "log_analysis"):
            try:
                data = self.cfg.log_analysis() or {}
            except Exception:
                data = {}
        if not force and data is self._cfg_data:
            return
        self._cfg_data = data
        self.match_cfg = data.get("match") or {}
        self.names_cfg = data.get("names") or {}
        self.sides_cfg = data.get("sides") or {}
        self.effects_cfg = data.get("effects") or {}
        self.infer_cfg = data.get("inferences") or {}
        self.write_cfg = data.get("writeback") or {}
        self.ui_cfg = data.get("ui") or {}
        self.persist_cfg = data.get("persist") or {}
        self.enabled = bool(data.get("enabled", True))
        if self._templates is None or data:
            self._templates = LineTemplates(data)
        if self._lexicon is None or data:
            self._lexicon = Lexicon(data)

    @property
    def templates(self):
        return self._templates

    @property
    def lexicon(self):
        return self._lexicon

    # ---- 生命周期 --------------------------------------------------------
    def reset(self, log_path="", mode=""):
        self.log_path = log_path or ""
        self.mode = mode or ""
        self.lines_total = 0
        self.line_no = 0
        self.done = False
        self.trainers = dict(self.sides_cfg.get("seed_trainers") or {})

        self.mon = {"my": {}, "opp": {}}
        self.order = {"my": [], "opp": []}
        self.active = {"my": {1: None, 2: None}, "opp": {1: None, 2: None}}
        self.vacated = {"my": [], "opp": []}

        self.field = {
            "weather": None,
            "terrain": None,
            "aura": {},
            "aura_break": {},
            "tailwind": {"my": None, "opp": None},
            "rooms": {},
        }
        self.facts = []
        self.damage_events = []
        self.unmatched = []

        self.roster = {"my": [], "opp": []}
        self.slots = {"my": [None] * 6, "opp": [None] * 6}
        self._index = {"my": {}, "opp": {}}
        self.vocab = BattleVocab()
        #: 名字/技能/特性被纠正的记录（原文 → 标准名），随分析结果一起落盘
        self.corrections = []

        self._ts = ""
        self._last_move = {}
        self._pending_hp = []
        self._recoil_pending = {"my": False, "opp": False}
        self._last_ability = None
        self._last_ability_ts = ""

        # 回合只认日志里的「第N回合」行（见 _on_turn）。没有回合行时 turn 保持 1：
        # 以前按「行动次数」猜回合，双打里号令/追加招式/换人都会算一次，误差太大，
        # 已彻底去掉；代价是这类日志里场况回合数只显示满值（5/5），靠结束句清除。
        self.turn = 1

    def bind_teams(self, my_team=None, opp_team=None,
                   opp_slots=None, my_slots=None):
        """把双方队伍绑成「本局闭集」，用于名字纠错与写回定位。

        词表（`self.vocab`）只认标准中文名：昵称/英文名只作弱别名，不参与竞争。
        """
        self.vocab = BattleVocab(my_team=my_team, opp_team=opp_team,
                                 my_slots=my_slots, opp_slots=opp_slots)
        for side, team, slots in (("my", my_team, my_slots),
                                  ("opp", opp_team, opp_slots)):
            objs = []
            if slots:
                self.slots[side] = list(slots) + [None] * max(0, 6 - len(slots))
                objs = [p for p in slots if p is not None]
            elif team is not None:
                objs = [p for p in (getattr(team, "roster", None) or [])]
                self.slots[side] = objs + [None] * max(0, 6 - len(objs))
            else:
                self.slots[side] = [None] * 6
            self.roster[side] = objs
            index = {}
            for i, pokemon in enumerate(self.slots[side]):
                if pokemon is None:
                    continue
                name = canonical_name(pokemon)
                if name:
                    index.setdefault(name, i)
            for alias, name in self.vocab.alias(side).items():
                if name in index:
                    index.setdefault(alias, index[name])
            self._index[side] = index
            # 已经出场过的：补上槽位/是否在编
            for species, state in self.mon[side].items():
                idx = index.get(species)
                if idx is not None:
                    state.slot = idx
                    state.in_roster = True

    # ---- 名字 ------------------------------------------------------------
    @staticmethod
    def _name_of(pokemon):
        for key in ("name_zh", "name", "nickname"):
            value = getattr(pokemon, key, "") or ""
            if value:
                return value
        return getattr(pokemon, "slug", "") or ""

    def _candidates(self, side):
        out = list(self.vocab.species(side))
        for species in self.mon.get(side, {}):
            if species not in out:
                out.append(species)
        return out

    def _resolve_for(self, side, raw, slot=None, hp=None):
        """原文 → 标准中文名。

        顺序：本局闭集（含昵称归一、严格模糊）→ HP 反查 → 槽位记忆 → 原文保留。
        """
        v = self.vocab.side(side)
        res = self._lexicon.resolve_species(
            raw, self._candidates(side), aliases=v.alias)
        name, conf, method = res.name, res.conf, res.method
        if conf < 0.60 and hp is not None:
            hit = v.species_by_hp(hp)
            if hit:
                name, conf, method = hit, 0.90, "hp_hint"
        if conf < 0.60 and slot:
            prev = (self.active.get(side) or {}).get(int(slot))
            if prev:
                name, conf, method = prev, 0.80, "slot_memory"
        if conf >= 0.80:
            self._note_correction("species", raw, name, method, conf)
        return name, conf

    def _note_correction(self, kind, raw, fixed, method, conf):
        """记录一次「原文 → 标准名」，同一条只记一次。"""
        raw = str(raw or "").strip()
        fixed = str(fixed or "").strip()
        if not raw or not fixed or raw == fixed:
            return
        if fixed in raw:
            return                      # 原文里已经是标准名（只是带了修饰语/两只一起）
        if self._lexicon.clean(raw) == fixed:
            return                      # 只是去掉了「对手的」/标点，不算纠正
        for item in self.corrections:
            if (item["kind"], item["raw"], item["fixed"]) == (kind, raw, fixed):
                return
        self.corrections.append({"line": self.line_no, "ts": self._ts,
                                 "kind": kind, "raw": raw, "fixed": fixed,
                                 "method": method, "conf": round(float(conf), 2)})

    def _actor_side(self, actor, explicit=None, text=""):
        if explicit in ("my", "opp"):
            return explicit
        if "对手的" in (text or ""):
            return "opp"
        my_res = self._lexicon.best_in(actor, self._candidates("my"),
                                       self.vocab.alias("my"))
        opp_res = self._lexicon.best_in(actor, self._candidates("opp"),
                                        self.vocab.alias("opp"))
        if my_res.conf >= 0.85 and opp_res.conf < 0.85:
            return "my"
        if opp_res.conf >= 0.85 and my_res.conf < 0.85:
            return "opp"
        return self.match_cfg.get("unmarked_side", "my") or "my"

    def _trainer_side(self, trainer, fallback=""):
        if trainer and trainer in self.trainers:
            return self.trainers[trainer]
        side = fallback or self.match_cfg.get("first_trainer_side", "opp") or "opp"
        if trainer:
            self.trainers[trainer] = side
        return side

    def _mon(self, side, species, conf=0.0):
        if not species:
            return None
        state = self.mon[side].get(species)
        if state is None:
            state = MonState(species=species, side=side, first_ts=self._ts,
                             conf=float(conf or 0.0))
            idx = self._index.get(side, {}).get(species)
            state.slot = idx
            state.in_roster = idx is not None
            self.mon[side][species] = state
            self.order[side].append(species)
        else:
            state.conf = max(state.conf, float(conf or 0.0))
        return state

    def _fact(self, kind, side="", subject="", value="", template="",
              conf=1.0, note=""):
        return Fact(line=self.line_no, ts=self._ts, kind=kind, side=side,
                    subject=subject, value=str(value or ""),
                    template=template, conf=conf, note=note)

    # ---- 入口 ------------------------------------------------------------
    def feed(self, line=None, kind_hint=None, payload=None):
        self._refresh_config()
        payload = payload or {}
        raw = line if line is not None else str(payload.get("text") or "")
        self.line_no += 1
        ts, text = self._templates.normalize(raw)
        self._ts = ts
        parsed = self._templates.parse(text)
        if kind_hint == "hp" and parsed.kind != "hp":
            parsed = self._hp_from_payload(payload, text)

        facts = []
        kind = parsed.kind
        handler = getattr(self, "_on_" + kind, None) if kind else None
        if handler is not None:
            try:
                facts = handler(parsed, text, payload) or []
            except Exception as exc:      # 单行异常不能打断整局分析
                facts = [self._fact("error", parsed.side, "",
                                    "处理异常: %s" % exc, parsed.template_id, 0.0)]
        elif parsed.matched and kind and kind != "text":
            # 句式命中了、但 kind 没有对应的 _on_xxx 处理器（例如配成 grassy_end）：
            # 不能静默丢，否则看起来"配了句子但没生效"
            note = "模板 kind=%s 没有对应处理器" % kind
            facts = [self._fact("unknown", parsed.side, "", text,
                                parsed.template_id, 0.0, note)]
            self.unmatched.append({"line": self.line_no, "ts": ts,
                                   "text": text, "reason": note})
        if not parsed.matched or kind == "text":
            if text:
                self.unmatched.append({"line": self.line_no, "ts": ts, "text": text})
                facts = [self._fact("unknown", "", "", text, "", 0.0)]
            else:
                facts = []

        for fact in facts:
            self.facts.append(fact)
        display = [self._fact_text(f) for f in facts if f.kind != "unknown"]
        if not parsed.matched and text:
            display = ["未识别句式（可点「导出」补模板）"]
        elif not display and facts and facts[0].kind == "unknown":
            display = ["%s（检查 log_analysis.json 里的 kind）" % facts[0].note]
        return Step(line=self.line_no, raw=raw, ts=ts, kind=kind,
                    template=parsed.template_id, matched=parsed.matched,
                    done=self.done, facts=facts, display=display)

    def _hp_from_payload(self, payload, text):
        label = str(payload.get("label") or "")
        slot = str(payload.get("slot") or "")
        side = ""
        if "对方" in label or slot.startswith("foe"):
            side = "opp"
        elif "我方" in label or slot.startswith("self"):
            side = "my"
        number = ""
        if slot.endswith("_1") or label.endswith("1"):
            number = 1
        elif slot.endswith("_2") or label.endswith("2"):
            number = 2
        if not side:
            return ParsedLine(kind="text", matched=False)
        return ParsedLine(kind="hp", template_id="hp_payload", side=side,
                          matched=True,
                          fields={"side": side, "slot": number,
                                  "actor": payload.get("name") or "",
                                  "pct": _pct_from_key(payload.get("prev")),
                                  "pct2": _pct_from_key(payload.get("cur"))})

    # ---- 事实文案 --------------------------------------------------------
    def _fact_text(self, fact):
        where = SIDE_SHORT.get(fact.side, "")
        kind = fact.kind
        if kind == "hp":
            text = "血量 · %s %s %s" % (where, fact.subject, fact.value)
            return text + "（推断）" if fact.note == "推断" else text
        if kind == "move":
            return "技能 · %s %s → %s" % (where, fact.subject, fact.value)
        if kind == "ability":
            return "特性 · %s %s → %s" % (where, fact.subject, fact.value)
        if kind == "item":
            return "道具 · %s %s → %s" % (where, fact.subject, fact.value)
        if kind == "send_out":
            return "出场 · %s %s" % (where, fact.value)
        if kind == "switch_out":
            return "换下 · %s %s" % (where, fact.value)
        if kind == "faint":
            return "倒下 · %s %s" % (where, fact.value)
        if kind == "mega":
            return "进化 · %s %s → %s" % (where, fact.subject, fact.value)
        if kind == "field":
            return "场况 · %s" % fact.value
        if kind == "tailwind":
            return "场况 · 顺风(%s)" % SIDE_ZH.get(fact.side, "")
        if kind == "tailwind_end":
            return "场况 · 顺风结束(%s)" % SIDE_ZH.get(fact.side, "")
        if kind == "terrain":
            return "场况 · %s" % fact.value
        if kind == "terrain_end":
            text = "场况 · %s 结束" % fact.value
            if fact.note and fact.note != "场地结束":
                text += "（%s）" % fact.note
            return text
        if kind == "weather":
            return "场况 · 天气 %s" % fact.value
        if kind == "weather_end":
            return "场况 · 天气 %s 结束" % fact.value
        if kind == "room":
            return "场况 · %s" % fact.value
        if kind == "room_end":
            return "场况 · %s结束" % fact.value
        if kind == "effectiveness":
            return "伤害 · %s 效果%s" % (fact.subject, fact.value)
        if kind == "boost":
            return "能力 · %s %s" % (fact.subject, fact.value)
        if kind == "recoil":
            return "反伤 · %s" % fact.subject
        if kind == "turn":
            return "回合 · %s" % fact.value
        if kind in ("protect", "redirect", "status", "heal", "damage",
                    "item_chip", "end", "header", "turn"):
            return "%s · %s" % (kind, fact.value or fact.subject)
        return "%s · %s %s" % (kind, fact.subject, fact.value)

    # ---- 处理器：出/换/倒 ------------------------------------------------
    def _on_header(self, parsed, text, payload):
        mode_text = parsed.fields.get("mode") or ""
        if "双打" in mode_text:
            self.mode = "double"
        elif "单打" in mode_text:
            self.mode = "single"
        return [self._fact("header", "", "", mode_text or "-", parsed.template_id)]

    def _split_species(self, text, sep):
        if not text:
            return []
        parts = re.split(re.escape(sep), text) if sep else [text]
        out = []
        for part in parts:
            for token in re.split(r"[!！]", part):
                token = (token or "").strip()
                if not token:
                    continue
                for suffix in (self._templates.config.get("match") or {}).get(
                        "noise_suffix") or []:
                    if token == suffix or token.endswith(suffix):
                        token = token[:-len(suffix)].strip()
                # 中文物种名最短 2 字：单字一定是 OCR 尾巴噪声（实测「上吧！A！B！一」）
                if len(token) >= 2:
                    out.append(token)
        return out

    def _assign_slots(self, side, species, conf):
        for name in species:
            state = self._mon(side, name, conf)
            if state is None:
                continue
            active = self.active[side]
            slot = None
            if self.vacated[side]:
                slot = self.vacated[side].pop(0)
                if active.get(slot):
                    slot = None
            if slot is None:
                empty = [k for k in (1, 2) if not active.get(k)]
                slot = empty[0] if empty else 1
            active[slot] = name

    def _on_send_out(self, parsed, text, payload):
        fields = parsed.fields
        species_text = fields.get("species") or ""
        trainer = fields.get("trainer") or ""
        sep = fields.get("split") or "和"
        side = parsed.side
        if side not in ("my", "opp"):
            side = self._trainer_side(trainer, "opp")
        else:
            self._trainer_side(trainer, side)
        names = self._split_species(species_text, sep)
        resolved = []
        for token in names:
            name, conf = self._resolve_for(side, token)
            if not name:
                continue
            resolved.append(name)
            self._mon(side, name, conf)
        self._assign_slots(side, resolved, 0.9)
        fact = self._fact("send_out", side, "", "、".join(resolved) or species_text,
                          parsed.template_id, 0.97)
        return [fact]

    def _on_switch_out(self, parsed, text, payload):
        raw = parsed.fields.get("species") or ""
        trainer = parsed.fields.get("trainer") or ""
        if trainer:
            side = self._trainer_side(trainer, "")
        else:
            side = self._actor_side(raw, None, text)
        name, conf = self._resolve_for(side, raw)
        state = self._mon(side, name, conf)
        if state is not None:
            state.conf = max(state.conf, conf)
        for slot, value in list(self.active[side].items()):
            if value and value == name:
                self.active[side][slot] = None
                if slot not in self.vacated[side]:
                    self.vacated[side].append(slot)
        return [self._fact("switch_out", side, name, name, parsed.template_id, conf)]

    def _on_faint(self, parsed, text, payload):
        raw = parsed.fields.get("actor") or ""
        side = self._actor_side(raw, parsed.side, text)
        name, conf = self._resolve_for(side, raw)
        state = self._mon(side, name, conf)
        facts = []
        if state is not None:
            state.faint_ts = self._ts
            facts.extend(self._infer_zero_hp(state, side, name))
        for slot, value in list(self.active[side].items()):
            if value and value == name:
                self.active[side][slot] = None
                if slot not in self.vacated[side]:
                    self.vacated[side].append(slot)
        facts.append(self._fact("faint", side, name, name,
                                parsed.template_id, conf))
        return facts

    def _infer_zero_hp(self, state, side, name):
        """「X倒下了」→ 把最后一段血量补到 0%。

        掉血动画一滚完状态框就消失，27 → 0 这一级常常读不到（实测
        battle_20261126_150400 第 23~25 行：14% 之后直接「倒下了」）。
        倒下了是权威信号，用它把最后一段补零：
            * hp_log 追加 {before:14, after:0, inferred:true}；
            * 最近一条伤害记录合并成 78% → 0%（delta 补足、标记 inferred_tail）；
            * 产出一条带「推断」标注的血量事实。
        没读到过血量（没有基数）或最后值已经是 0 就不动。
        """
        if not (self.infer_cfg.get("faint_zero_hp") or {}).get("enabled", True):
            return []
        facts = []
        last = state.hp_log[-1]["after"] if state.hp_log else None
        if last is not None and last > 0:
            state.hp_log.append({"ts": self._ts, "before": last, "after": 0,
                                 "inferred": True})
            facts.append(self._fact("hp", side, name,
                                    "%d%% → 0%%" % last, "", 0.80, "推断"))
        # 不管 hp_log 是否已经有那条「→ 0%（推断）」，都把最后一段伤害并到 0
        for dmg in reversed(self.damage_events):
            if dmg.get("defender") != name or dmg.get("defender_side") != side:
                continue
            if (dmg.get("pct_after") or 0) > 0:
                dmg["pct_after"] = 0
                dmg["delta"] = -int(dmg.get("pct_before") or 0)
                dmg["inferred_tail"] = True
            break
        return facts

    # ---- 处理器：招式 ----------------------------------------------------
    def _take_attacker(self, defender_side, ts):
        move = self._last_move
        if not move:
            return None
        if move.get("side") == defender_side:
            return None
        window = float(self.match_cfg.get("pair_window_s", 12) or 12)
        spread = float(self.match_cfg.get("spread_window_s", 3) or 3)
        if move.get("used"):
            # 范围招式命中两只：短时间内允许同一招复用一次
            if not self._within(move.get("ts"), ts, spread):
                return None
        else:
            if not self._within(move.get("ts"), ts, window):
                self._last_move = {}
                return None
            move["used"] = True
        return {"attacker": move.get("actor"), "move": move.get("move"),
                "attacker_side": move.get("side")}

    def _within(self, ts1, ts2, window):
        a, b = _mmss_to_s(ts1), _mmss_to_s(ts2)
        if a is None or b is None:
            return True
        return abs(a - b) <= max(1.0, window)

    def _on_move(self, parsed, text, payload):
        raw = parsed.fields.get("actor") or ""
        side = parsed.side or self._actor_side(raw, None, text)
        name, conf = self._resolve_for(side, raw)
        state = self._mon(side, name, conf)
        move_raw = parsed.fields.get("move") or ""
        # 技能优先在这只宝可梦自己的招式表里纠（我方 4 个 / 对方 10 个候选）
        move_res = self._lexicon.resolve_move(
            move_raw, self.vocab.moves_for(side, name))
        move_name = move_res.name or move_raw
        if move_res.conf >= 0.80:
            self._note_correction("move", move_raw, move_name,
                                  move_res.method, move_res.conf)
        if state is not None:
            _unique_append(state.moves, move_name)
            # 每出现一次「使出了X」记一次使用，供卡片显示 剩余PP/最大PP
            state.move_uses[move_name] = state.move_uses.get(move_name, 0) + 1
        self._last_move = {"side": side, "actor": name, "move": move_name,
                           "ts": self._ts, "used": False}
        # 生产环境：HP 可能比这一句先到，补配对（同样受时间窗约束）
        window = float(self.match_cfg.get("pair_window_s", 12) or 12)
        for dmg in list(self._pending_hp):
            if dmg.get("defender_side") == side or dmg.get("attacker"):
                continue
            if not self._within(dmg.get("ts"), self._ts, window):
                continue
            dmg.update(attacker=name, move=move_name, attacker_side=side)
            self._pending_hp.remove(dmg)
            break
        return [self._fact("move", side, name, move_name, parsed.template_id,
                           move_res.conf)]

    def _on_effectiveness(self, parsed, text, payload):
        target = parsed.fields.get("target") or ""
        level = parsed.fields.get("level") or ""
        side = self._actor_side(target, None, text)
        name, conf = self._resolve_for(side, target)
        mult = EFF_MULT.get(level)
        for dmg in reversed(self.damage_events[-8:]):
            if dmg.get("defender") == name and not dmg.get("effectiveness"):
                dmg["effectiveness"] = {"text": level, "mult": mult}
                break
        return [self._fact("effectiveness", side, name, level,
                           parsed.template_id, conf)]

    # ---- 处理器：血量 ----------------------------------------------------
    def _on_hp(self, parsed, text, payload):
        fields = parsed.fields
        side = _ANY_SIDE.get(str(fields.get("side") or ""), "")
        slot = fields.get("slot")
        actor = fields.get("actor") or payload.get("name") or ""
        if not side:
            side = self._actor_side(actor, None, text)
        if not actor and slot:
            actor = self.active[side].get(int(slot)) or ""
        # 血量行自带最大 HP：我方是精确值，可以直接反查是哪一只
        name, conf = self._resolve_for(side, actor, slot=slot,
                                       hp=fields.get("max") or fields.get("max2"))
        if (not name or conf < 0.5) and slot:
            name = self.active[side].get(int(slot)) or name
        if not name:
            return []
        state = self._mon(side, name, conf)
        if slot:
            self.active[side][int(slot)] = name

        before = fields.get("pct")
        if before is None:
            before = fields.get("pct_bare")      # 对方血量行：直接写「100%」
        after = fields.get("pct2")
        if after is None:
            after = fields.get("pct2_bare")
        if before is not None and after is None:
            before, after = None, before
        prev = _pct_from_key(payload.get("prev"))
        cur = _pct_from_key(payload.get("cur"))
        if prev is not None:
            before = prev
        if cur is not None:
            after = cur

        # 「倒下补零」写回去的那一行带（推断）标记：只记进 hp_log，不单独成一段伤害
        # （真正的合并由 _on_faint 做，避免 78%→14%、14%→0% 被拆成两段）
        inferred = (bool(payload.get("inferred"))
                    or "(推断)" in (text or ""))
        if state is not None and after is not None:
            entry = {"ts": self._ts, "before": before, "after": after}
            if inferred:
                entry["inferred"] = True
            state.hp_log.append(entry)
        if before is None or after is None:
            return [self._fact("hp", side, name,
                               ("%d%%" % after) if after is not None else "-",
                               parsed.template_id, conf)]
        if inferred:
            return [self._fact("hp", side, name,
                               "%d%% → %d%%" % (before, after),
                               parsed.template_id, conf, "推断")]

        damage = {
            "ts": self._ts, "line": self.line_no,
            "defender": name, "defender_side": side,
            "pct_before": before, "pct_after": after, "delta": after - before,
            "attacker": "", "attacker_side": "", "move": "",
            "effectiveness": None,
            "kind": "damage" if after < before else "heal",
        }
        if self._recoil_pending.get(side):
            damage["kind"] = "recoil"
            self._recoil_pending[side] = False
        else:
            attacker = self._take_attacker(side, self._ts)
            if attacker:
                damage.update(attacker)
            elif damage["kind"] == "damage":
                self._pending_hp.append(damage)
                self._pending_hp = self._pending_hp[-4:]
        self.damage_events.append(damage)
        return [self._fact("hp", side, name, "%d%% → %d%%" % (before, after),
                           parsed.template_id, conf)]

    # ---- 处理器：特性 / 道具 ---------------------------------------------
    def _on_attribute(self, parsed, text, payload):
        attr_raw = parsed.fields.get("attr") or ""
        actor_raw = parsed.fields.get("actor") or ""
        side = parsed.side or self._actor_side(actor_raw, None, text)
        species, sconf = self._resolve_for(side, actor_raw)
        # 特性/道具先在这一侧队伍的闭集里做严格模糊（OCR 错字纠回标准名）
        v = self.vocab.side(side)
        kind, name, conf = self._lexicon.classify_attribute(
            attr_raw, v.abilities, v.items)
        if conf >= 0.80:
            self._note_correction(kind, attr_raw, name, "roster_fuzzy", conf)
        note = ""
        if sconf < 0.60 and kind in ("ability", "item"):
            hits = self._lexicon.find_owner(self.roster.get(side) or [],
                                            kind, name)
            if len(hits) == 1:
                species = self._name_of(hits[0])
                sconf = 0.60
                note = "名字被读错，按特性反查"
                self._note_correction("species", actor_raw, species,
                                      "ability_owner", sconf)
        if not species or sconf < 0.5:
            return [self._fact(kind, side, actor_raw, name,
                               parsed.template_id, conf,
                               note or "归属未定")]
        state = self._mon(side, species, sconf)
        facts = [self._fact(kind, side, species, name, parsed.template_id,
                            conf, note)]
        if state is not None:
            if kind == "ability":
                _unique_append(state.abilities, name)
                self._last_ability = (side, species, name)
                self._last_ability_ts = self._ts
                facts.extend(self._apply_ability_effect(side, species, name))
            elif kind == "item":
                _unique_append(state.items, name)
        if kind == "item" and not note:
            facts[0].note = "标签=特性/道具，词典判定=道具"
        return facts

    def _apply_ability_effect(self, side, species, ability):
        """特性引发的场况（场地 / 气场 / 天气）→ 返回场况事实。

        天气特性（日照 → 晴天、降雨 → 下雨 …）靠这条直接开天气，
        不必等「日照变强了！」那句文本；文本没识别到时也能跟上。
        """
        effects = (self.effects_cfg.get("abilities") or {}).get(ability) or {}
        facts = []
        if effects.get("terrain"):
            self.field["terrain"] = {
                "value": effects["terrain"], "source": species, "side": side,
                "ability": ability, "ts": self._ts, "turn": self.turn,
                "conf": 0.9}
            facts.append(self._fact(
                "terrain", side, species,
                TERRAIN_ZH.get(effects["terrain"], effects["terrain"]),
                "", 0.9, "特性引发"))
        if effects.get("weather"):
            self.field["weather"] = {
                "value": effects["weather"], "source": species, "side": side,
                "ability": ability, "ts": self._ts, "turn": self.turn,
                "conf": 0.9}
            facts.append(self._fact(
                "weather", side, species,
                WEATHER_ZH.get(effects["weather"], effects["weather"]),
                "", 0.9, "特性引发"))
        if effects.get("aura"):
            self.field["aura"][effects["aura"]] = {
                "side": side, "source": species, "ability": ability,
                "ts": self._ts}
        if effects.get("aura_break"):
            self.field["aura_break"][side] = self._ts
        return facts

    def _on_aura(self, parsed, text, payload):
        raw = parsed.fields.get("actor") or ""
        aura = parsed.fields.get("aura") or ""
        side = self._actor_side(raw, parsed.side, text)
        species, conf = self._resolve_for(side, raw)
        kind, name, aconf = self._lexicon.classify_attribute(aura)
        state = self._mon(side, species, conf)
        if state is not None:
            _unique_append(state.abilities, name or aura)
        self._last_ability = (side, species, name or aura)
        self._last_ability_ts = self._ts
        facts = [self._fact("ability", side, species, name or aura,
                            parsed.template_id,
                            aconf if kind == "ability" else 0.6)]
        facts.extend(self._apply_ability_effect(side, species, name or aura))
        return facts

    def _on_item_chip(self, parsed, text, payload):
        raw = parsed.fields.get("actor") or ""
        side = self._actor_side(raw, parsed.side, text)
        species, conf = self._resolve_for(side, raw)
        state = self._mon(side, species, conf)
        rule = self.infer_cfg.get("life_orb_chip") or {}
        item = rule.get("item") or "生命宝珠"
        note = "文本推断"
        if rule.get("enabled", True) and state is not None and not state.items:
            _unique_append(state.items, item)
        else:
            note = "提示"
        return [self._fact("item_chip", side, species, item,
                           parsed.template_id, rule.get("conf", 0.7), note)]

    # ---- 处理器：形态 ----------------------------------------------------
    def _on_mega(self, parsed, text, payload):
        sub = parsed.fields.get("sub") or ""
        raw = parsed.fields.get("actor") or ""
        side = self._actor_side(raw, parsed.side, text)
        species, conf = self._resolve_for(side, raw)
        state = self._mon(side, species, conf)
        facts = []
        if sub == "react":
            item = self._lexicon.clean(parsed.fields.get("item") or "")
            trainer = parsed.fields.get("trainer") or ""
            if trainer:
                self.trainers.setdefault(trainer, side)
            if state is not None and item:
                _unique_append(state.items, item)
            facts.append(self._fact("item", side, species, item,
                                    parsed.template_id, 0.99))
            return facts

        mega = parsed.fields.get("mega") or ""
        if state is not None and mega:
            state.mega = mega
        rule = self.infer_cfg.get("mega_form_ability") or {}
        form = self._form_for(side, species, mega)
        if form is not None and rule.get("enabled", True):
            for name in _attr_names(getattr(form, "ability", "")):
                if state is not None:
                    _unique_append(state.abilities, name)
                facts.append(self._fact("ability", side, species, name,
                                        parsed.template_id,
                                        rule.get("conf", 0.9),
                                        "超级进化形态特性"))
        facts.insert(0, self._fact("mega", side, species, mega,
                                   parsed.template_id, 0.99))
        return facts

    def _form_for(self, side, species, mega):
        base = str(mega or "").replace("超级", "").strip()
        for pokemon in (self.roster.get(side) or []):
            if pokemon is None or self._name_of(pokemon) != species:
                continue
            for form in (getattr(pokemon, "evoforms", None) or []):
                form_zh = getattr(form, "form_name_zh", "") or ""
                if form_zh and (form_zh == base or base in form_zh
                                or form_zh in str(mega)):
                    return form
            forms = list(getattr(pokemon, "evoforms", None) or [])
            if len(forms) == 1:
                return forms[0]
        return None

    # ---- 处理器：能力变化 / 状态 -----------------------------------------
    def _on_boost(self, parsed, text, payload):
        raw = parsed.fields.get("actor") or ""
        side = self._actor_side(raw, parsed.side, text)
        species, conf = self._resolve_for(side, raw)
        state = self._mon(side, species, conf)
        stats = parsed.fields.get("stats") or ""
        delta = 1 if "提高" in text else -1
        if "大幅" in text:              # 大幅提高 / 大幅下降 = 2 级
            delta *= 2
        keys = []
        for token in re.split(r"[、,，和及]", stats):
            token = (token or "").strip()
            if not token:
                continue
            key = STAT_ALIASES.get(token, "")
            if key not in STAT_ZH:          # OCR 噪声 / 未覆盖的写法：不猜
                continue
            keys.append(key)
            if state is not None:
                stage = state.boosts.get(key, 0) + delta
                state.boosts[key] = max(-6, min(6, stage))
        value = "、".join(STAT_ZH.get(k, k) for k in keys)
        value += ("↑" if delta > 0 else "↓") * abs(delta)
        return [self._fact("boost", side, species, value,
                           parsed.template_id, conf)]

    def _on_protect(self, parsed, text, payload):
        raw = parsed.fields.get("actor") or ""
        side = self._actor_side(raw, parsed.side, text)
        species, conf = self._resolve_for(side, raw)
        state = self._mon(side, species, conf)
        if state is not None:
            state.protected_ts = self._ts
        return [self._fact("protect", side, species, "守住",
                           parsed.template_id, conf)]

    def _on_redirect(self, parsed, text, payload):
        raw = parsed.fields.get("actor") or ""
        side = self._actor_side(raw, parsed.side, text)
        species, conf = self._resolve_for(side, raw)
        state = self._mon(side, species, conf)
        if state is not None:
            state.redirect_ts = self._ts
        return [self._fact("redirect", side, species, "万众瞩目",
                           parsed.template_id, conf)]

    def _on_recoil(self, parsed, text, payload):
        raw = parsed.fields.get("actor") or ""
        side = self._actor_side(raw, parsed.side, text)
        species, conf = self._resolve_for(side, raw)
        self._recoil_pending[side] = True
        return [self._fact("recoil", side, species, "反作用力",
                           parsed.template_id, conf)]

    def _on_heal(self, parsed, text, payload):
        raw = parsed.fields.get("actor") or ""
        side = self._actor_side(raw, parsed.side, text)
        species, conf = self._resolve_for(side, raw)
        self._mon(side, species, conf)
        return [self._fact("heal", side, species, "回复",
                           parsed.template_id, conf)]

    def _on_status(self, parsed, text, payload):
        raw = parsed.fields.get("actor") or ""
        side = self._actor_side(raw, parsed.side, text)
        species, conf = self._resolve_for(side, raw)
        status = parsed.fields.get("status") or ""
        self._mon(side, species, conf)
        return [self._fact("status", side, species, status,
                           parsed.template_id, conf)]

    def _on_damage(self, parsed, text, payload):
        raw = parsed.fields.get("actor") or ""
        side = self._actor_side(raw, parsed.side, text)
        species, conf = self._resolve_for(side, raw)
        self._mon(side, species, conf)
        return [self._fact("damage", side, species,
                           parsed.fields.get("value") or "",
                           parsed.template_id, conf)]

    # ---- 处理器：场况 ----------------------------------------------------
    def _on_tailwind(self, parsed, text, payload):
        side = parsed.side or ("opp" if "对手" in text else "my")
        self.field["tailwind"][side] = {"ts": self._ts, "turn": self.turn}
        return [self._fact("tailwind", side, "", "顺风", parsed.template_id, 0.95)]

    def _on_tailwind_end(self, parsed, text, payload):
        """「XX的顺风停止了！」→ 结束标识之一，立刻从悬浮窗撤掉。

        另一个结束标识是回合数减到 0（见 report._effect_window）；
        减到 0 还没收到这条提示的话，就按 8 回合继续显示。
        """
        tails = self.field.get("tailwind") or {}
        side = parsed.side
        if not side:
            who = (parsed.fields.get("actor") or "") + text
            if "对手" in who or "对方" in who:
                side = "opp"
            elif "我方" in who:
                side = "my"
        if side in ("my", "opp") and tails.get(side):
            target = side
        else:
            # 阵营标记偶尔读不到/读错：按唯一还在生效的那一边清
            alive = [s for s in ("my", "opp") if tails.get(s)]
            if len(alive) != 1:
                return []
            target = alive[0]
        tails[target] = None
        return [self._fact("tailwind_end", target, "", "顺风",
                           parsed.template_id, 0.95)]

    def _terrain_from_move(self):
        """「脚下传来了奇妙的感觉」紧跟的招式如果开场地，就按招式算。"""
        move = (self._last_move or {}).get("move") or ""
        terrain = (self.effects_cfg.get("terrain_moves") or {}).get(move) or ""
        if not terrain:
            return "", None
        window = float(self.match_cfg.get("pair_window_s", 12) or 12)
        if not self._within(self._last_move.get("ts"), self._ts, window):
            return "", None
        return terrain, self._last_move

    def _on_terrain(self, parsed, text, payload):
        # 场地上限一种：谁后出现就用谁，直接覆盖旧场地
        terrain, move = self._terrain_from_move()
        if terrain:
            side = (move or {}).get("side") or ""
            species = (move or {}).get("actor") or ""
            self.field["terrain"] = {"value": terrain, "source": species,
                                     "side": side,
                                     "move": (move or {}).get("move") or "",
                                     "ts": self._ts, "turn": self.turn,
                                     "conf": 0.95}
            label = TERRAIN_ZH.get(terrain, terrain)
            return [self._fact("terrain", side, species, label,
                               parsed.template_id, 0.95)]
        value = parsed.fields.get("value") or ""
        if value:                   # 句式直判（如「脚下青草如茵！」）
            self.field["terrain"] = {"value": value, "source": "", "side": "",
                                     "ts": self._ts, "turn": self.turn,
                                     "conf": 0.95}
            return [self._fact("terrain", "", "",
                               TERRAIN_ZH.get(value, value),
                               parsed.template_id, 0.95, "句式直判")]
        window = float(self.match_cfg.get("pair_window_s", 12) or 12)
        fresh = bool(self._last_ability) and self._within(
            self._last_ability_ts, self._ts, window)
        if not fresh:
            return [self._fact("terrain", "", "", "场地（来源未确定）",
                               parsed.template_id, 0.4)]
        side, species, ability = self._last_ability
        effects = (self.effects_cfg.get("abilities") or {}).get(ability) or {}
        terrain = effects.get("terrain") or ""
        self.field["terrain"] = {"value": terrain, "source": species,
                                 "side": side, "ability": ability,
                                 "ts": self._ts, "turn": self.turn,
                                 "conf": 0.9 if terrain else 0.5}
        label = TERRAIN_ZH.get(terrain, terrain or "场地")
        return [self._fact("terrain", side, species, label,
                           parsed.template_id, 0.9 if terrain else 0.5)]

    def _on_terrain_end(self, parsed, text, payload):
        """「脚下的青草消失不见了！」→ 场地结束。

        结束的另一条标识是回合数减到 0（见 report.EFFECT_TURNS）；
        文本这条更可靠：收到就立刻清掉，不用等回合数走完。
        """
        info = self.field.get("terrain") or {}
        current = info.get("value") or ""
        if not current:
            return []
        # 结束句自带场地类型：对不上说明记录/OCR 出了偏差。照样清空（HUD 不能残留
        # 错误场地），但把不一致写进 note，方便查配置或识别问题。
        value = parsed.fields.get("value") or ""
        if value and value != current:
            note = "场地类型不一致：记录=%s / 结束句=%s" % (
                TERRAIN_ZH.get(current, current), TERRAIN_ZH.get(value, value))
        else:
            note = "场地结束"
        self.field["terrain"] = None
        label = TERRAIN_ZH.get(current, current)
        return [self._fact("terrain_end", info.get("side") or "",
                           info.get("source") or "", label,
                           parsed.template_id, 0.95, note)]

    def _on_weather(self, parsed, text, payload):
        value = parsed.fields.get("value") or ""
        self.field["weather"] = {"value": value, "ts": self._ts,
                                 "turn": self.turn}
        return [self._fact("weather", "", "", WEATHER_ZH.get(value, value),
                           parsed.template_id, 0.95)]

    def _on_weather_end(self, parsed, text, payload):
        """「日照变弱了！」→ 天气结束（另一个结束标识是回合数减到 0）。"""
        info = self.field.get("weather") or {}
        if not info.get("value"):
            return []
        self.field["weather"] = None
        return [self._fact("weather_end", "", "",
                           WEATHER_ZH.get(info["value"], info["value"]),
                           parsed.template_id, 0.95)]

    def _on_room(self, parsed, text, payload):
        value = parsed.fields.get("value") or "trick_room"
        self.field["rooms"][value] = {"ts": self._ts, "turn": self.turn}
        label = "戏法空间" if value == "trick_room" else value
        return [self._fact("room", "", "", label, parsed.template_id, 0.95)]

    def _on_room_end(self, parsed, text, payload):
        """「扭曲的时空复原了！」→ 空间类的日志结束标识。"""
        value = parsed.fields.get("value") or "trick_room"
        rooms = self.field.get("rooms") or {}
        if value not in rooms:
            return []
        rooms.pop(value, None)
        label = "戏法空间" if value == "trick_room" else value
        return [self._fact("room_end", "", "", label,
                           parsed.template_id, 0.95)]

    def _on_field(self, parsed, text, payload):
        return [self._fact("field", parsed.side, "", text,
                           parsed.template_id, 0.8)]

    def _on_turn(self, parsed, text, payload):
        """日志里的「第N回合」：直接用日志回合，停用行动轮推断。"""
        try:
            value = int(parsed.fields.get("turn") or parsed.fields.get("value") or 0)
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            self.turn = value
        return [self._fact("turn", "", "", "第%d回合" % (self.turn or value),
                           parsed.template_id, 1.0)]

    def _on_end(self, parsed, text, payload):
        self.done = True
        value = parsed.fields.get("result") or parsed.fields.get("trainer") or ""
        return [self._fact("end", "", "", value, parsed.template_id, 1.0)]

    # ---- 输出 ------------------------------------------------------------
    def summary(self):
        opp = self.mon["opp"]
        if not opp and not self.field.get("terrain") and \
                not any(self.field.get("tailwind", {}).values()):
            return ""
        moves = sum(len(m.moves) for m in opp.values())
        abilities = sum(len(m.abilities) for m in opp.values())
        items = sum(len(m.items) for m in opp.values())
        parts = ["对方 %d/6" % len(opp), "技%d" % moves,
                 "特%d" % abilities, "道%d" % items]
        extra = []
        terrain = self.field.get("terrain") or {}
        if terrain.get("value"):
            extra.append(TERRAIN_ZH.get(terrain["value"], terrain["value"]))
        weather = self.field.get("weather") or {}
        if weather.get("value"):
            extra.append(WEATHER_ZH.get(weather["value"], weather["value"]))
        for key in self.field.get("aura", {}):
            extra.append(AURA_ZH.get(key, key))
        for side in ("my", "opp"):
            if self.field.get("tailwind", {}).get(side):
                extra.append("顺风(%s)" % SIDE_ZH.get(side, ""))
        if self.field.get("rooms", {}).get("trick_room"):
            extra.append("戏法空间")
        return "日志: " + " · ".join(parts + extra)

    def snapshot(self):
        sides = {}
        for side in ("my", "opp"):
            appeared = [self.mon[side][name].to_dict()
                        for name in self.order[side] if name in self.mon[side]]
            roster_names = [canonical_name(p) for p in
                            (self.roster.get(side) or []) if p is not None]
            not_seen = [name for name in roster_names
                        if name not in self.mon[side]]
            sides[side] = {"appeared": appeared, "not_seen": not_seen,
                           "roster": roster_names,
                           "active": {str(k): v for k, v in
                                      self.active[side].items() if v}}
        return {
            "schema": SCHEMA,
            "log": os.path.basename(self.log_path or ""),
            "mode": self.mode,
            "done": self.done,
            "progress": {"lines_total": int(self.lines_total or 0),
                         "lines_done": self.line_no, "last_ts": self._ts},
            "trainers": dict(self.trainers),
            "turn": self.turn,
            "sides": sides,
            "field": self.field,
            "facts": [f.to_dict() for f in self.facts],
            "damage_events": list(self.damage_events),
            "unmatched": list(self.unmatched),
            "corrections": list(self.corrections),
            "reserved": {"ev_inference": None,
                         "_note": "2.3 EV/速度分析预留：吃 damage_events；缺回合标记时 turn=null"},
        }

    def default_path(self):
        folder = self.persist_cfg.get("dir") or "logs/analysis"
        if not os.path.isabs(folder):
            folder = os.path.join(ROOT, folder)
        stem = os.path.splitext(os.path.basename(self.log_path or ""))[0]
        if not stem:
            stem = "battle"
        return os.path.join(folder, stem + "_analysis.json")

    def save(self, path=None):
        target = path or self.default_path()
        folder = os.path.dirname(target)
        if folder:
            os.makedirs(folder, exist_ok=True)
        tmp = target + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.snapshot(), fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, target)
        return target
