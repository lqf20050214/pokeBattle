"""日志名字解析（本局闭集优先，绝不乱猜）。

物种解析顺序（置信度是给 UI / 后续校验用的）：
    1) 本局闭集精确          0.99
    2) 本局闭集包含（最长）   0.97   处理「派出了级别对战大师沙奈朵」
    3) 全库精确              0.95   处理「烈箭鹰」不在识别队伍里
    4) 人工别名              0.90
    5) 本局闭集严格模糊       0.85   处理「大狙拉」
    6) 原文保留              0.30   标记待确认，不自动写回

**禁止全库模糊**：烈箭鹰 / 烈箭雀 这类同长近名会被判成等价。

严格模糊（`_strict_match`）：3 字名只允许 1 字差、4 字以上允许 2 字差，
且必须「首字相同 + 共享字 ≥ 长度-1 + 唯一最优」；2 字名不纠（错一个字就是另一只）。

特性 / 道具则反过来：标签本身可能是错的（[特性] 里写道具），
所以一律用全量中文字典判定词性；闭集只用来给「这只宝可梦能不能有它」做优先候选。
"""
import unicodedata
from dataclasses import dataclass

_BAD_CHARS = "!。. 　，,、；;"


@dataclass
class Resolved:
    name: str = ""
    conf: float = 0.0
    method: str = "unknown"


def _levenshtein(a, b):
    if len(a) < len(b):
        return _levenshtein(b, a)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1,
                           prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _strict_limit(cand, wide=2):
    """严格策略下允许的编辑距离：2 字 0；3 字 1；4 字以上 wide（默认 2）。"""
    n = len(cand)
    if n <= 2:
        return 0
    if n == 3:
        return 1
    return min(max(1, wide), n - 1)


def _fuzzy_pick(text, cands, wide=2):
    """闭集严格模糊：命中唯一最优才返回，否则返回空。

    两种场景要更小心：
        * 技能名普遍 2 字（守住 / 替身 / 热风）——2 字只在闭集很小（≤12）时允许 1 字差；
        * 「烈箭鹰 / 烈箭雀」这类同长近名必须靠「全库精确优先」挡掉，这里的严格规则
          仍然满足（首字相同、共享 2 字），所以调用方必须先做全库精确。
    """
    pool = [c for c in (cands or []) if c]
    if not pool or not text:
        return ""
    small = len(pool) <= 12
    best, best_dist, tie = "", 99, False
    for cand in pool:
        limit = _strict_limit(cand, wide)
        if limit <= 0 and small and len(cand) == 2:
            limit = 1                      # 小闭集里的 2 字技能：允许 1 字差
        if limit <= 0:
            continue
        if abs(len(text) - len(cand)) > limit or text[0] != cand[0]:
            continue
        if len(set(text) & set(cand)) < len(cand) - 1:
            continue
        dist = _levenshtein(text, cand)
        if dist > limit:
            continue
        if dist < best_dist:
            best, best_dist, tie = cand, dist, False
        elif dist == best_dist:
            tie = True
    return best if best and not tie else ""


def _attr_names(value):
    """Pokemon.ability / held_item 可能是 str / AttributeOption / list。"""
    out = []
    if isinstance(value, str):
        if value:
            out.append(value)
        return out
    items = value if isinstance(value, (list, tuple)) else [value]
    for item in items:
        if item is None:
            continue
        if isinstance(item, str):
            if item:
                out.append(item)
            continue
        name = getattr(item, "name_zh", "") or getattr(item, "name", "")
        if name:
            out.append(name)
    return out


class Lexicon:
    """名字 / 属性解析。PokeDB 懒加载，缺库时退化为闭集匹配。"""

    def __init__(self, config=None):
        self.config = {}
        self.modifiers = []
        self.aliases = {}
        self.max_distance = 1
        self.fuzzy_wide = 2
        self.configure(config)
        self._db = None
        self._db_failed = False
        self._loaded = False
        self._species = set()
        self._move_map = {}
        self._item_map = {}
        self._ability_map = {}
        self._item_all = set()

    def configure(self, config):
        self.config = config or {}
        names = self.config.get("names") or {}
        self.modifiers = [m for m in (names.get("modifiers") or []) if m]
        self.aliases = dict(names.get("aliases") or {})
        try:
            self.max_distance = int(names.get("fuzzy_in_roster", 1) or 0)
        except (TypeError, ValueError):
            self.max_distance = 1
        try:
            self.fuzzy_wide = int(names.get("fuzzy_wide", 2) or 2)
        except (TypeError, ValueError):
            self.fuzzy_wide = 2

    # ---- 词典 ------------------------------------------------------------
    def _load(self):
        if self._loaded or self._db_failed:
            return
        try:
            from ..team.pokedb import get_pokedb
            db = get_pokedb()
            self._db = db
            self._species = set(db.get_pokemon_mappings().keys())
            self._move_map = dict(db.get_move_mappings())
            self._item_map = dict(db.get_item_mappings())
            self._ability_map = dict(db.get_ability_mappings())
            self._item_all = set(db.get_all_item_zh_names())
            self._loaded = True
        except Exception:
            # 数据库缺失不能让分析整体挂掉：退化为只认本局闭集
            self._db_failed = True

    def available(self):
        self._load()
        return self._loaded

    # ---- 清洗 ------------------------------------------------------------
    def clean(self, raw):
        text = unicodedata.normalize("NFKC", raw or "").strip()
        text = text.strip(_BAD_CHARS)
        while text.startswith("对手的"):
            text = text[3:]
        for mod in self.modifiers:
            if text.startswith(mod):
                text = text[len(mod):]
        return text.strip(_BAD_CHARS)

    @staticmethod
    def _weak(aliases, text):
        """弱别名查表：中文昵称原样查，英文名忽略大小写。"""
        if not aliases or not text:
            return ""
        return aliases.get(text) or aliases.get(text.lower()) or ""

    # ---- 物种 ------------------------------------------------------------
    def resolve_species(self, raw, candidates=None, allow_global=True,
                        aliases=None):
        text = self.clean(raw)
        if not text:
            return Resolved("", 0.0, "empty")
        cands = [c for c in (candidates or []) if c]
        self._load()

        # 队伍里的昵称/英文名等弱别名：只做「指向标准名」，不参与竞争
        weak = self._weak(aliases, text)
        if weak and (not cands or weak in cands):
            return Resolved(weak, 0.99, "roster_alias")

        if text in cands:
            return Resolved(text, 0.99, "roster_exact")

        hits = [c for c in cands if c in text]
        if hits:
            return Resolved(max(hits, key=len), 0.97, "roster_contains")

        if allow_global and text in self._species:
            return Resolved(text, 0.95, "global_exact")

        alias = self.aliases.get(text)
        if alias:
            return Resolved(alias, 0.90, "alias")

        best = _fuzzy_pick(text, cands, self.fuzzy_wide)
        if best:
            return Resolved(best, 0.85, "roster_fuzzy")

        return Resolved(text, 0.30, "unknown")

    def best_in(self, raw, candidates, aliases=None):
        """只看闭集（用于判断某句话属于哪一边），不落到全库。"""
        text = self.clean(raw)
        if not text:
            return Resolved("", 0.0, "empty")
        cands = [c for c in (candidates or []) if c]
        weak = self._weak(aliases, text)
        if weak and (not cands or weak in cands):
            return Resolved(weak, 0.99, "roster_alias")
        if text in cands:
            return Resolved(text, 0.99, "roster_exact")
        hits = [c for c in cands if c in text]
        if hits:
            return Resolved(max(hits, key=len), 0.97, "roster_contains")
        best = _fuzzy_pick(text, cands, self.fuzzy_wide)
        if best:
            return Resolved(best, 0.85, "roster_fuzzy")
        return Resolved("", 0.0, "unknown")

    # ---- 技能 ------------------------------------------------------------
    def resolve_move(self, raw, candidates=None):
        """技能名解析：优先本局闭集（这只宝可梦可能带的招式），再全库。

        candidates 为空时才走全库模糊；全库有 900+ 条，靠「同长度 + 首字相同 +
        距离 1 + 唯一」过滤，不会把「守住」纠正成别的技能。
        """
        text = self.clean(raw)
        if not text:
            return Resolved("", 0.0, "empty")
        self._load()
        cands = [c for c in (candidates or []) if c]
        if text in cands:
            return Resolved(text, 0.99, "roster_exact")
        best = _fuzzy_pick(text, cands, self.fuzzy_wide) if cands else ""
        if best:
            return Resolved(best, 0.85, "roster_fuzzy")
        if text in self._move_map:
            return Resolved(text, 0.95, "db_exact")
        alias = self.aliases.get(text)
        if alias:
            return Resolved(alias, 0.90, "alias")
        if not cands:
            same_len = [m for m in self._move_map
                        if m and len(m) == len(text) and m[0] == text[0]]
            best = _fuzzy_pick(text, same_len, self.fuzzy_wide)
            if best:
                return Resolved(best, 0.80, "db_fuzzy")
        return Resolved(text, 0.50, "unknown")

    # ---- 属性（特性 / 道具） ---------------------------------------------
    def classify_attribute(self, raw, ability_candidates=None,
                           item_candidates=None):
        """标签只代表归属，词性靠全量中文字典判定。

        ability_candidates / item_candidates 是「这只宝可梦可能有的」闭集：
        先在这里做严格模糊（OCR 错字纠回标准名），再落到全量字典定词性。
        """
        text = self.clean(raw)
        if not text:
            return "unknown", "", 0.0
        self._load()
        best = _fuzzy_pick(text, [c for c in (ability_candidates or []) if c],
                           self.fuzzy_wide)
        if best:
            return "ability", best, 0.85
        best = _fuzzy_pick(text, [c for c in (item_candidates or []) if c],
                           self.fuzzy_wide)
        if best:
            return "item", best, 0.85
        if text in self._ability_map:
            return "ability", text, 0.99
        if text in self._item_map or text in self._item_all:
            return "item", text, 0.99
        return "unknown", text, 0.40

    # ---- 词典信息（写回卡片用） -----------------------------------------
    def move_info(self, name_zh):
        slug = self._move_map.get(name_zh)
        if not slug or self._db is None:
            return None
        try:
            return self._db.get_move(slug)
        except Exception:
            return None

    def ability_info(self, name_zh):
        slug = self._ability_map.get(name_zh)
        if not slug or self._db is None:
            return None
        try:
            return self._db.get_ability(slug)
        except Exception:
            return None

    def item_info(self, name_zh):
        slug = self._item_map.get(name_zh)
        if not slug or self._db is None:
            return None
        try:
            return self._db.get_item(slug)
        except Exception:
            return None

    # ---- 从队伍反查归属 --------------------------------------------------
    @staticmethod
    def species_names(pokemon):
        out = []
        for key in ("name_zh", "name", "nickname", "slug"):
            value = getattr(pokemon, key, "") or ""
            if value and value not in out:
                out.append(value)
        return out

    @staticmethod
    def ability_names(pokemon):
        out = list(_attr_names(getattr(pokemon, "ability", "")))
        for form in (getattr(pokemon, "evoforms", None) or []):
            for name in _attr_names(getattr(form, "ability", "")):
                if name not in out:
                    out.append(name)
        return out

    @staticmethod
    def item_names(pokemon):
        return _attr_names(getattr(pokemon, "held_item", ""))

    def find_owner(self, roster, kind, name):
        """在该侧队伍里找“合法拥有这个特性/道具”的宝可梦。

        用于名字被 OCR 读烂时反查（如 `[特性·我方] 化个带的妖精气场`）。
        只在唯一命中时采用。
        """
        hits = []
        for pokemon in (roster or []):
            if pokemon is None:
                continue
            if kind == "ability":
                names = self.ability_names(pokemon)
            elif kind == "item":
                names = self.item_names(pokemon)
            else:
                names = []
            if name in names and pokemon not in hits:
                hits.append(pokemon)
        return hits


def pokemon_names(pokemon):
    """兼容旧调用：返回该宝可梦所有可能出现在日志里的名字。"""
    return Lexicon.species_names(pokemon)


__all__ = ["Lexicon", "Resolved", "pokemon_names", "_levenshtein",
           "_attr_names"]
