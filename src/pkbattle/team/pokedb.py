"""宝可梦数据访问层（移植自 PokePilot，只读 sqlite）。

数据源: `resources/team/db.db`
    pokemon / moves / items / abilities / pokemon_abilities / language_map /
    champions_roster / champions_usage(+子表)

与原版的差别：
    - DB 路径默认指向本工程的资源目录（不再依赖 PokePilot 安装位置）；
    - 去掉了 PokePilot 的 logger 依赖；
    - 最新赛季改为从库里探测（原版读 data/raw/latest_season.json）。
"""
import json
import os
import sqlite3
import threading
import time
import unicodedata
from pathlib import Path

from . import assets

_CACHE_TTL = 300.0

# 中文属性名 → 英文（首字母大写）
_TYPE_ZH_TO_EN = {
    "一般": "Normal", "格斗": "Fighting", "飞行": "Flying", "毒": "Poison",
    "地面": "Ground", "岩石": "Rock", "虫": "Bug", "幽灵": "Ghost",
    "钢": "Steel", "火": "Fire", "水": "Water", "草": "Grass",
    "电": "Electric", "超能力": "Psychic", "冰": "Ice", "龙": "Dragon",
    "恶": "Dark", "妖精": "Fairy",
}
_CAT_ZH_TO_EN = {"物理": "physical", "特殊": "special", "变化": "status"}
_FILTERED_CATS = {"极巨", "超极巨"}

STAT_KEYS = ("hp", "attack", "defense", "sp_atk", "sp_def", "speed")


def default_db_path():
    return Path(assets.resource_path(assets.DB_FILE))


def _slugify(s):
    if not s:
        return ""
    text = unicodedata.normalize("NFKD", s)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return text.lower().replace(" ", "-").replace("'", "").replace(".", "")


def _to_int_or_none(value):
    if value is None:
        return None
    text = str(value).strip()
    if not text or text in ("—", "变化"):
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _strip_form_suffix(name_sch):
    if not name_sch:
        return ""
    return name_sch.split("-")[0] if "-" in name_sch else name_sch


def _levenshtein_distance(s1, s2):
    if len(s1) < len(s2):
        return _levenshtein_distance(s2, s1)
    if len(s2) == 0:
        return len(s1)
    previous_row = range(len(s2) + 1)
    for i, c1 in enumerate(s1):
        current_row = [i + 1]
        for j, c2 in enumerate(s2):
            insertions = previous_row[j + 1] + 1
            deletions = current_row[j] + 1
            substitutions = previous_row[j] + (c1 != c2)
            current_row.append(min(insertions, deletions, substitutions))
        previous_row = current_row
    return previous_row[-1]


def _fuzzy_match(query, candidates, max_distance=2):
    """在候选名里找最接近的 key；找不到返回原字符串。

    注意：只用于「OCR 草稿里明确是错字」的保守纠错，**不要**拿它改战斗日志里的
    宝可梦名（烈箭鹰/烈箭雀 会被判等价）。
    """
    query_lower = query.lower()
    best_match = None
    best_distance = max_distance + 1
    for key in candidates.keys():
        distance = _levenshtein_distance(query_lower, key.lower())
        if distance < best_distance:
            best_distance = distance
            best_match = key
    return best_match if best_match else query


def _season_key(season):
    """'M-10' → (0, 10)，用于挑最新赛季。"""
    try:
        return int(str(season).split("-")[-1])
    except (TypeError, ValueError):
        return -1


class _BaseDB:
    def __init__(self, db_path=None, ttl=_CACHE_TTL):
        self._db_path = Path(db_path) if db_path else None
        self._ttl = ttl
        self._lock = threading.Lock()

    @property
    def db_path(self):
        return self._db_path or default_db_path()

    def _open(self):
        path = self.db_path
        if not path.exists():
            raise RuntimeError("数据库不存在: %s（先运行 tools/build_team_assets.py）" % path)
        conn = sqlite3.connect(str(path))
        conn.row_factory = sqlite3.Row
        return conn


class PokeDB(_BaseDB):
    """分域惰性加载 + TTL 缓存。"""

    def __init__(self, db_path=None, ttl=_CACHE_TTL):
        super().__init__(db_path, ttl)
        self._cache = {}

    def _cached(self, domain, loader):
        with self._lock:
            hit = self._cache.get(domain)
            if hit is not None and time.monotonic() - hit[0] < self._ttl:
                return hit[1]
        value = loader()
        with self._lock:
            self._cache[domain] = (time.monotonic(), value)
        return value

    def clear_cache(self):
        with self._lock:
            self._cache.clear()

    refresh = clear_cache

    # ---- 装载 ------------------------------------------------------------
    def _load_pokemon(self):
        conn = self._open()
        try:
            rows = conn.execute(
                "SELECT id, form_num, name, name_sch, type1, type2, "
                "hp, attack, defense, special_attack, special_defense, speed "
                "FROM pokemon").fetchall()
            lang_zh = dict(conn.execute(
                "SELECT NUM, SCH FROM language_map "
                "WHERE TYPE='name' AND SCH IS NOT NULL AND SCH != ''").fetchall())
            roster = conn.execute(
                "SELECT slug, form_num FROM champions_roster").fetchall()
            ab_rows = conn.execute(
                "SELECT form_num, ability FROM pokemon_abilities ORDER BY id").fetchall()
        finally:
            conn.close()

        abilities_by_form = {}
        for form_num, ability in ab_rows:
            abilities_by_form.setdefault(form_num, []).append(_slugify(ability))

        form_to_id = {r["form_num"]: r["id"] for r in rows}
        by_form_num = {}
        result = {}
        for r in rows:
            types = [r["type1"].capitalize()] if r["type1"] else []
            if r["type2"]:
                types.append(r["type2"].capitalize())
            item = {
                "types": types,
                "base_stats": {
                    "hp": r["hp"], "attack": r["attack"], "defense": r["defense"],
                    "sp_atk": r["special_attack"], "sp_def": r["special_defense"],
                    "speed": r["speed"],
                },
                "abilities": abilities_by_form.get(r["form_num"], []),
                "name_zh": lang_zh.get(form_to_id.get((r["form_num"] or "")[:4] + "-000"))
                           or _strip_form_suffix(r["name_sch"]),
            }
            result[_slugify(r["name"])] = item
            by_form_num[r["form_num"]] = item

        for slug, form_num in roster:
            item = by_form_num.get(form_num)
            if item is not None:
                result[_slugify(slug)] = item
        return result

    def _load_moves(self):
        conn = self._open()
        try:
            try:
                rows = conn.execute(
                    "SELECT name, name_e, type, cat, power, acc, pp, priority, "
                    "desc AS description FROM moves ORDER BY num").fetchall()
                has_pp = True
            except sqlite3.OperationalError:
                # 老库没有 pp 列时退回原查询，PP 显示保持占位符
                rows = conn.execute(
                    "SELECT name, name_e, type, cat, power, acc, priority, "
                    "desc AS description FROM moves ORDER BY num").fetchall()
                has_pp = False
        finally:
            conn.close()
        result = {}
        for r in rows:
            if r["cat"] in _FILTERED_CATS:
                continue
            key = _slugify(r["name_e"])
            if key in result:
                continue
            result[key] = {
                "name": r["name_e"],
                "type": _TYPE_ZH_TO_EN.get(r["type"], r["type"]),
                "power": _to_int_or_none(r["power"]),
                "category": _CAT_ZH_TO_EN.get(r["cat"], r["cat"]),
                "accuracy": _to_int_or_none(r["acc"]),
                "priority": int(r["priority"] or 0),
                "ailment": "none",
                "ailment_chance": 0,
                "flinch_chance": 0,
                "stat_changes": [],
                "short_effect": "",
                "name_zh": r["name"],
                "short_effect_zh": r["description"] or "",
                "pp": _to_int_or_none(r["pp"]) if has_pp else None,
            }
        return result

    def _load_items(self):
        conn = self._open()
        try:
            rows = conn.execute(
                "SELECT name, name_e, desc AS description FROM items "
                "WHERE in_champions='Y'").fetchall()
        finally:
            conn.close()
        result = {}
        for r in rows:
            key = _slugify(r["name_e"])
            if key in result:
                continue
            result[key] = {
                "name": r["name_e"], "category": "", "fling_power": None,
                "attributes": [], "short_effect": "",
                "name_zh": r["name"], "short_effect_zh": r["description"] or "",
            }
        return result

    def _load_all_item_zh_names(self):
        conn = self._open()
        try:
            rows = conn.execute("SELECT name FROM items").fetchall()
        finally:
            conn.close()
        return {self._normalize_text(r["name"]) for r in rows if r["name"]}

    def _load_abilities(self):
        conn = self._open()
        try:
            rows = conn.execute(
                "SELECT num, name, name_e, desc AS description "
                "FROM abilities ORDER BY num").fetchall()
        finally:
            conn.close()
        result = {}
        for r in rows:
            key = _slugify(r["name_e"])
            if key in result:
                continue
            result[key] = {
                "name": r["name_e"], "effect": "",
                "name_zh": r["name"], "effect_zh": r["description"] or "",
            }
        return result

    # ---- 对外 ------------------------------------------------------------
    def get_all_pokemon(self):
        return self._cached("pokemon", self._load_pokemon)

    def get_all_moves(self):
        return self._cached("moves", self._load_moves)

    def get_all_items(self):
        return self._cached("items", self._load_items)

    def get_all_abilities(self):
        return self._cached("abilities", self._load_abilities)

    def get_pokemon(self, slug):
        return self.get_all_pokemon().get(_slugify(slug))

    def get_move(self, key):
        return self.get_all_moves().get(_slugify(key))

    def get_item(self, key):
        return self.get_all_items().get(_slugify(key))

    def get_ability(self, key):
        return self.get_all_abilities().get(_slugify(key))

    def get_all_item_zh_names(self):
        return self._cached("items_zh_all", self._load_all_item_zh_names)

    # ---- 中文 → 英文 -----------------------------------------------------
    def _load_pokemon_mappings(self):
        conn = self._open()
        try:
            rows = conn.execute(
                "SELECT id, name, form_num FROM champions_roster").fetchall()
            lang_zh = dict(conn.execute(
                "SELECT NUM, SCH FROM language_map "
                "WHERE TYPE='name' AND SCH IS NOT NULL AND SCH != ''").fetchall())
            pokemon_names = dict(conn.execute(
                "SELECT form_num, name_sch FROM pokemon").fetchall())
        finally:
            conn.close()

        mapping = {}
        for r in rows:
            try:
                base_id = int(str(r["id"]))
            except (TypeError, ValueError):
                base_id = None
            name_zh = lang_zh.get(base_id) or _strip_form_suffix(
                pokemon_names.get(r["form_num"], ""))
            if not name_zh:
                continue
            is_base = str(r["form_num"] or "").endswith("-000")
            if mapping.get(name_zh) is None or is_base:
                mapping[name_zh] = r["name"]
        return mapping

    def _load_move_mappings(self):
        mapping = {v["name_zh"]: k for k, v in self.get_all_moves().items() if v.get("name_zh")}
        mapping.update(self._load_manual_mappings("moves"))
        return mapping

    def _load_item_mappings(self):
        mapping = {v["name_zh"]: k for k, v in self.get_all_items().items() if v.get("name_zh")}
        mapping.update(self._load_manual_mappings("items"))
        return mapping

    def _load_ability_mappings(self):
        mapping = {v["name_zh"]: k for k, v in self.get_all_abilities().items() if v.get("name_zh")}
        mapping.update(self._load_manual_mappings("abilities"))
        return mapping

    def get_pokemon_mappings(self):
        return self._cached("map_pokemon", self._load_pokemon_mappings)

    def get_move_mappings(self):
        return self._cached("map_moves", self._load_move_mappings)

    def get_item_mappings(self):
        return self._cached("map_items", self._load_item_mappings)

    def get_ability_mappings(self):
        return self._cached("map_abilities", self._load_ability_mappings)

    @staticmethod
    def _normalize_text(text):
        return unicodedata.normalize("NFKC", text).strip()

    def _load_manual_mappings(self, data_key):
        path = Path(assets.resource_path("manual.json"))
        if not path.exists():
            return {}
        try:
            manual = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        return manual.get(data_key, {})

    def _translate(self, zh_text, mapping, fallback, known_exact=None):
        if not mapping:
            return fallback
        zh_norm = self._normalize_text(zh_text)
        if zh_norm in mapping:
            return mapping[zh_norm]
        if known_exact and zh_norm in known_exact:
            return fallback
        matched = _fuzzy_match(zh_norm, mapping)
        if matched != zh_norm:
            return mapping[matched]
        return fallback

    def name_zh_to_en(self, name_zh):
        return self._translate(name_zh, self.get_pokemon_mappings(), name_zh)

    def move_zh_to_en(self, move_zh):
        return self._translate(move_zh, self.get_move_mappings(), move_zh)

    def item_zh_to_en(self, item_zh):
        return self._translate(item_zh, self.get_item_mappings(), item_zh,
                               known_exact=self.get_all_item_zh_names())

    def ability_zh_to_en(self, ability_zh):
        return self._translate(ability_zh, self.get_ability_mappings(), ability_zh)


class RosterDB(_BaseDB):
    """参赛名单（champions_roster 表）。"""

    TABLE = "champions_roster"

    def __init__(self, db_path=None):
        super().__init__(db_path)
        self._pokemon = None

    def _load(self):
        if not self.db_path.exists():
            raise RuntimeError("数据库不存在: %s" % self.db_path)
        conn = self._open()
        try:
            rows = conn.execute(
                "SELECT id, name, form, slug, type1, type2, sprite, sprite_shiny "
                "FROM champions_roster").fetchall()
        finally:
            conn.close()
        if not rows:
            raise RuntimeError("champions_roster 为空: %s" % self.db_path)
        out = []
        for r in rows:
            types = [r["type1"]] if r["type1"] else []
            if r["type2"]:
                types.append(r["type2"])
            out.append({
                "id": int(r["id"]) if str(r["id"]).isdigit() else r["id"],
                "name": r["name"], "form": r["form"], "slug": r["slug"],
                "types": types, "sprite": r["sprite"],
                "sprite_shiny": r["sprite_shiny"],
            })
        return out

    def get_all(self):
        with self._lock:
            if self._pokemon is None:
                self._pokemon = self._load()
            return list(self._pokemon)

    def clear_cache(self):
        """写库后丢掉已缓存的名单（下一次 get_all 重新读表）。"""
        with self._lock:
            self._pokemon = None

    refresh = clear_cache

    def get_by_slug(self, slug):
        for poke in self.get_all():
            if poke["slug"] == slug:
                return poke
        return None

    def get_by_name(self, name):
        return [p for p in self.get_all() if p["name"] == name]


class UsageDB(_BaseDB):
    """各赛季/格式使用率（champions_usage + 子表）。"""

    DEFAULT_FORMAT = "double"
    _CHILD_SPECS = [
        ("champions_usage_move", "moves"),
        ("champions_usage_item", "items"),
        ("champions_usage_ability", "abilities"),
        ("champions_usage_nature", "natures"),
        ("champions_usage_partner", "teammates"),
    ]

    def __init__(self, db_path=None, ttl=_CACHE_TTL):
        super().__init__(db_path, ttl)
        self._cache = {}
        self._default_season = None

    # ---- 默认赛季 --------------------------------------------------------
    def default_season(self):
        if self._default_season is None:
            self._default_season = self._detect_latest_season()
        return self._default_season

    def _detect_latest_season(self):
        try:
            conn = self._open()
            try:
                rows = conn.execute(
                    "SELECT DISTINCT season FROM champions_usage").fetchall()
            finally:
                conn.close()
            seasons = [r["season"] for r in rows]
            return max(seasons, key=_season_key) if seasons else "M-4"
        except Exception:
            return "M-4"

    def get_seasons(self):
        conn = self._open()
        try:
            rows = conn.execute(
                "SELECT DISTINCT season FROM champions_usage").fetchall()
        finally:
            conn.close()
        return sorted((r["season"] for r in rows), key=_season_key)

    def get_formats(self):
        conn = self._open()
        try:
            rows = conn.execute(
                "SELECT DISTINCT format FROM champions_usage").fetchall()
        finally:
            conn.close()
        return [r["format"] for r in rows]

    # ---- 读取 ------------------------------------------------------------
    def _cached(self, key, loader):
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None and time.monotonic() - hit[0] < self._ttl:
                return hit[1]
        value = loader()
        with self._lock:
            self._cache[key] = (time.monotonic(), value)
        return value

    def clear_cache(self):
        with self._lock:
            self._cache.clear()

    refresh = clear_cache

    def _load(self, season, fmt):
        conn = self._open()
        try:
            rows = conn.execute(
                "SELECT id, slug, rank, dex_no, name_en, name_ja, name_zh "
                "FROM champions_usage WHERE season=? AND format=? ORDER BY rank",
                (season, fmt)).fetchall()
            if not rows:
                return {}
            ids = [r["id"] for r in rows]
            placeholders = ",".join("?" * len(ids))
            children = {}
            for table, field in self._CHILD_SPECS:
                cr = conn.execute(
                    "SELECT usage_id, rank, name_ja, name_en, name_zh, pct "
                    "FROM %s WHERE usage_id IN (%s) ORDER BY rank" % (table, placeholders),
                    ids).fetchall()
                agg = {}
                for row in cr:
                    agg.setdefault(row["usage_id"], []).append({
                        "name": row["name_en"], "name_j": row["name_ja"],
                        "name_zh": row["name_zh"], "pct": row["pct"],
                    })
                children[field] = agg
            ev_rows = conn.execute(
                "SELECT usage_id, rank, pct, hp, atk, def, sp_atk, sp_def, speed "
                "FROM champions_usage_ev WHERE usage_id IN (%s) ORDER BY rank"
                % placeholders, ids).fetchall()
            ev_agg = {}
            for row in ev_rows:
                ev_agg.setdefault(row["usage_id"], []).append({
                    "hp": row["hp"], "atk": row["atk"], "def": row["def"],
                    "spA": row["sp_atk"], "spD": row["sp_def"], "spe": row["speed"],
                    "pct": row["pct"],
                })
        finally:
            conn.close()

        result = {}
        for r in rows:
            result[r["slug"]] = {
                "slug": r["slug"], "rank": r["rank"],
                "name_en": r["name_en"], "name_ja": r["name_ja"],
                "name_zh": r["name_zh"],
                "moves": children["moves"].get(r["id"], []),
                "items": children["items"].get(r["id"], []),
                "abilities": children["abilities"].get(r["id"], []),
                "natures": children["natures"].get(r["id"], []),
                "teammates": children["teammates"].get(r["id"], []),
                "evs": ev_agg.get(r["id"], []),
            }
        return result

    def get_all(self, season=None, format=None):
        season = season or self.default_season()
        fmt = format or self.DEFAULT_FORMAT
        return self._cached((season, fmt), lambda: self._load(season, fmt))

    def get_pokemon_usage(self, slug, season=None, format=None):
        return self.get_all(season, format).get(slug)


# --------------------------------------------------------------------------
# 单例（同一进程共用一次读库结果）
# --------------------------------------------------------------------------
_instances = {}
_inst_lock = threading.Lock()


def _singleton(cls):
    with _inst_lock:
        inst = _instances.get(cls)
        if inst is None:
            inst = cls()
            _instances[cls] = inst
        return inst


def get_pokedb():
    return _singleton(PokeDB)


def get_roster_db():
    return _singleton(RosterDB)


def get_usage_db():
    return _singleton(UsageDB)


def reset_caches():
    """清掉所有单例及其缓存（数据管理写完 db.db 后调用）。

    已经拿到实例的调用方（如 Lexicon 持有 PokeDB）也会一起失效 —— 只清 `_instances`
    而不清旧实例的缓存，旧对象会继续拿老数据。
    """
    with _inst_lock:
        instances = list(_instances.values())
        _instances.clear()
    for inst in instances:
        try:
            inst.clear_cache()
        except AttributeError:
            pass
