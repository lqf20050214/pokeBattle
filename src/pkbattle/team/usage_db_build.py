"""从 `data/usage_raw/pokemon/*.json` 构建 `db.db` 的使用率表。

移植自 PokePilot `data/build_usage_db.py`，路径改为本工程的：
    raw  : data/usage_raw/pokemon/*.json
    db   : resources/team/db.db

表结构：
    champions_usage               每 (slug, season, format) 一行
    champions_usage_move/_item/_ability/_nature/_partner   子条目
    champions_usage_ev            EV 分布

只处理 raw 中存在的 variants；更新某个赛季前会先删掉该赛季的旧行，
避免掉榜的宝可梦残留。
"""
import json
import sqlite3
import time
from pathlib import Path

from .pokedb import default_db_path
from .usage_fetch import DEFAULT_RAW_DIR, _read_json

_CHILD_TABLES = (
    "champions_usage_ev",
    "champions_usage_partner",
    "champions_usage_nature",
    "champions_usage_ability",
    "champions_usage_item",
    "champions_usage_move",
)

_CHILD_SPECS = (
    ("champions_usage_move", "moves", "moves"),
    ("champions_usage_item", "items", "items"),
    ("champions_usage_ability", "abilities", "abilities"),
    ("champions_usage_nature", "natures", "natures"),
    ("champions_usage_partner", "partners", "pokemon"),
)

_DDL = (
    """
    CREATE TABLE IF NOT EXISTS champions_usage (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        slug TEXT NOT NULL,
        season TEXT NOT NULL,
        format TEXT NOT NULL,
        rank INTEGER,
        dex_no INTEGER,
        name_en TEXT,
        name_ja TEXT,
        name_zh TEXT,
        updated_at TEXT,
        UNIQUE(slug, season, format)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS champions_usage_move (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        usage_id INTEGER NOT NULL REFERENCES champions_usage(id),
        rank INTEGER, name_ja TEXT, name_en TEXT, name_zh TEXT, pct REAL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS champions_usage_item (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        usage_id INTEGER NOT NULL REFERENCES champions_usage(id),
        rank INTEGER, name_ja TEXT, name_en TEXT, name_zh TEXT, pct REAL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS champions_usage_ability (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        usage_id INTEGER NOT NULL REFERENCES champions_usage(id),
        rank INTEGER, name_ja TEXT, name_en TEXT, name_zh TEXT, pct REAL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS champions_usage_nature (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        usage_id INTEGER NOT NULL REFERENCES champions_usage(id),
        rank INTEGER, name_ja TEXT, name_en TEXT, name_zh TEXT, pct REAL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS champions_usage_partner (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        usage_id INTEGER NOT NULL REFERENCES champions_usage(id),
        rank INTEGER, name_ja TEXT, name_en TEXT, name_zh TEXT, pct REAL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS champions_usage_ev (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        usage_id INTEGER NOT NULL REFERENCES champions_usage(id),
        rank INTEGER, pct REAL,
        hp INTEGER, atk INTEGER, def INTEGER,
        sp_atk INTEGER, sp_def INTEGER, speed INTEGER
    )
    """,
)

_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_usage_slug_season_format "
    "ON champions_usage(slug, season, format)",
    "CREATE INDEX IF NOT EXISTS idx_usage_move_uid ON champions_usage_move(usage_id)",
    "CREATE INDEX IF NOT EXISTS idx_usage_item_uid ON champions_usage_item(usage_id)",
    "CREATE INDEX IF NOT EXISTS idx_usage_ability_uid ON champions_usage_ability(usage_id)",
    "CREATE INDEX IF NOT EXISTS idx_usage_nature_uid ON champions_usage_nature(usage_id)",
    "CREATE INDEX IF NOT EXISTS idx_usage_partner_uid ON champions_usage_partner(usage_id)",
    "CREATE INDEX IF NOT EXISTS idx_usage_ev_uid ON champions_usage_ev(usage_id)",
)

_INSERT_USAGE = """
    INSERT INTO champions_usage
        (slug, season, format, rank, dex_no, name_en, name_ja, name_zh, updated_at)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(slug, season, format) DO UPDATE SET
        rank=excluded.rank, dex_no=excluded.dex_no,
        name_en=excluded.name_en, name_ja=excluded.name_ja,
        name_zh=excluded.name_zh, updated_at=excluded.updated_at
"""

_CHILD_INSERT = {
    table: ("INSERT INTO %s (usage_id, rank, name_ja, name_en, name_zh, pct) "
            "VALUES (?,?,?,?,?,?)" % table)
    for table, _field, _kind in _CHILD_SPECS
}

_EV_INSERT = ("INSERT INTO champions_usage_ev "
              "(usage_id, rank, pct, hp, atk, def, sp_atk, sp_def, speed) "
              "VALUES (?,?,?,?,?,?,?,?,?)")

# ---------------------------------------------------------------------------
# 日文名 → 英文/中文（与 PokePilot 同口径，直接查 db.db）
# ---------------------------------------------------------------------------
_NATURE_MAP = {
    "がんばりや": ("Hardy", "勤奋"), "さみしがり": ("Lonely", "怕寂寞"),
    "ゆうかん": ("Brave", "勇敢"), "いじっぱり": ("Adamant", "固执"),
    "やんちゃ": ("Naughty", "顽皮"), "ずぶとい": ("Bold", "大胆"),
    "すなお": ("Docile", "坦率"), "のんき": ("Relaxed", "悠闲"),
    "わんぱく": ("Impish", "淘气"), "のうてんき": ("Lax", "乐天"),
    "おくびょう": ("Timid", "胆小"), "せっかち": ("Hasty", "急躁"),
    "まじめ": ("Serious", "认真"), "ようき": ("Jolly", "爽朗"),
    "むじゃき": ("Naive", "天真"), "ひかえめ": ("Modest", "内敛"),
    "おっとり": ("Mild", "慢吞吞"), "れいせい": ("Quiet", "冷静"),
    "てれや": ("Bashful", "害羞"), "うっかりや": ("Rash", "马虎"),
    "おだやか": ("Calm", "温和"), "おとなしい": ("Gentle", "温顺"),
    "なまいき": ("Sassy", "自大"), "しんちょう": ("Careful", "慎重"),
    "きまぐれ": ("Quirky", "浮躁"),
}
_REGION_PREFIX = {
    "アローラ": ("Alola", "阿罗拉"), "ガラル": ("Galar", "伽勒尔"),
    "ヒスイ": ("Hisui", "洗翠"), "パルデア": ("Paldea", "帕底亚"),
}
_ROTOM_PREFIX = {
    "ウォッシュ": ("Wash", "清洗"), "カット": ("Mow", "切割"),
    "ヒート": ("Heat", "加热"), "スピン": ("Fan", "旋转"),
    "フロスト": ("Frost", "结冰"),
}
_FORM_SUFFIX = {
    "メス": ("Female", "雌性"), "ロー": ("Low-Key", "低调的样子"),
    "えいえん": ("Eternal", "永恒之花"), "ヒスイ": ("Hisui", "洗翠"),
}
_TAUROS_SUFFIX = {
    "格闘": ("Combat", "斗战种"), "水": ("Aqua", "水澜种"),
    "炎": ("Blaze", "火炽种"),
}
_PUMPKABOO_SUFFIX = {
    "おおだま": ("Large", "大尺寸"), "こだま": ("Small", "小尺寸"),
    "ギガだま": ("Super", "特大尺寸"),
}
_LYCANROC_SUFFIX = {
    "たそがれ": ("Dusk", "黄昏的样子"), "まよなか": ("Midnight", "黑夜的样子"),
}


def _resolve_lang(conn, kind, ja_name):
    row = conn.execute(
        "SELECT USA, SCH FROM language_map WHERE TYPE=? AND JPN=?",
        (kind, ja_name)).fetchone()
    return (row["USA"], row["SCH"]) if row else None


def _resolve_table(conn, table, ja_name):
    row = conn.execute(
        "SELECT name_e, name FROM %s WHERE name_j=?" % table,
        (ja_name,)).fetchone()
    return (row["name_e"], row["name"]) if row else None


def _resolve_pokemon(conn, ja_name):
    if not ja_name:
        return None
    base = _resolve_lang(conn, "name", ja_name)
    if base:
        return base

    text = ja_name.strip().replace("（", "(").replace("）", ")")
    region = None
    for prefix, value in _REGION_PREFIX.items():
        if text.startswith(prefix):
            region = value
            text = text[len(prefix):]
            break

    rotom = None
    if not region:
        for prefix, value in _ROTOM_PREFIX.items():
            if text.startswith(prefix):
                rotom = value
                text = text[len(prefix):]
                break

    suffix = None
    if text.endswith(")") and "(" in text:
        text, token = text.rstrip(")").rsplit("(", 1)
        suffix = (_TAUROS_SUFFIX.get(token) or _PUMPKABOO_SUFFIX.get(token)
                  or _LYCANROC_SUFFIX.get(token) or _FORM_SUFFIX.get(token))
        if not suffix and region:
            suffix = (token, token)

    base = _resolve_lang(conn, "name", text)
    if not base:
        return None

    en, zh = base
    if rotom:
        return en + " " + rotom[0], rotom[1] + zh
    if suffix:
        en += " " + (region[0] + " " if region else "") + suffix[0]
        zh += "（" + suffix[1] + "）"
    elif region:
        en += " " + region[0]
        zh += "（" + region[1] + "）"
    return en, zh


def _resolve_name(conn, kind, ja_name, cache=None):
    """返回 (英文, 日文, 中文)；未命中时保留日文、中文置空。"""
    ja_name = ja_name or ""
    key = (kind, ja_name)
    if cache is not None and key in cache:
        return cache[key]

    if kind == "natures":
        entry = _NATURE_MAP.get(ja_name)
    elif kind == "pokemon":
        entry = _resolve_pokemon(conn, ja_name)
    else:
        lang_kind = {"moves": "move", "abilities": "ability"}.get(kind)
        entry = (_resolve_lang(conn, lang_kind, ja_name) if lang_kind else None) \
            or (_resolve_table(conn, kind, ja_name)
                if kind in ("moves", "abilities", "items") else None)
    result = ((entry[0], ja_name, entry[1]) if entry
              else (ja_name, ja_name, ""))
    if cache is not None:
        cache[key] = result
    return result


# ---------------------------------------------------------------------------
# 构建
# ---------------------------------------------------------------------------
def _ensure_schema(conn):
    for ddl in _DDL:
        conn.execute(ddl)
    for idx in _INDEXES:
        conn.execute(idx)


def _wipe(conn):
    for table in _CHILD_TABLES:
        conn.execute("DELETE FROM %s" % table)
    conn.execute("DELETE FROM champions_usage")


def _delete_scope(conn, seasons, formats):
    """删除指定赛季/格式的旧行；seasons/formats 为 None 表示不限。"""
    where, args = [], []
    if seasons:
        where.append("season IN (%s)" % ",".join("?" * len(seasons)))
        args.extend(sorted(seasons))
    if formats:
        where.append("format IN (%s)" % ",".join("?" * len(formats)))
        args.extend(sorted(formats))
    if not where:
        return
    where_sql = " AND ".join(where)
    # 用子查询删除，避免 IN (...) 的变量数超过 SQLite 上限。
    for table in _CHILD_TABLES:
        conn.execute(
            "DELETE FROM %s WHERE usage_id IN "
            "(SELECT id FROM champions_usage WHERE %s)" % (table, where_sql),
            args)
    conn.execute("DELETE FROM champions_usage WHERE " + where_sql, args)


def _map_entries(conn, kind, entries, cache=None):
    out = []
    for entry in entries or []:
        en, ja, zh = _resolve_name(conn, kind, entry.get("name", ""),
                                   cache=cache)
        out.append((entry.get("rank"), ja, en, zh,
                    entry.get("percentage", 0)))
    return out


def _map_evs(entries):
    return [
        (entry.get("rank"), entry.get("percentage", 0),
         entry.get("hp", 0), entry.get("atk", 0), entry.get("def", 0),
         entry.get("spAtk", 0), entry.get("spDef", 0), entry.get("speed", 0))
        for entry in entries or []
    ]


def _load_ranking_ranks(raw_dir):
    """读取 `list_<season>_<FORMAT>.json`，返回 {(season, format): {slug: rank}}。

    有榜单的赛季/格式只保留榜内 slug，避免已下榜宝可梦的旧 variant 残留。
    """
    allowed = {}
    for path in Path(raw_dir).glob("list_*.json"):
        try:
            data = _read_json(path)
        except Exception:
            continue
        season = data.get("season")
        fmt = data.get("format")
        if not season or not fmt:
            continue
        allowed[(season, fmt)] = {
            (entry.get("slug") or entry.get("pokemonSlug")): entry.get("rank")
            for entry in (data.get("entries") or [])
            if entry.get("slug") or entry.get("pokemonSlug")
        }
    return allowed


def _report(progress, text, done=None, total=None):
    if progress is None:
        return
    if done is None:
        progress(text)
        return
    try:
        progress(text, done, total)
    except TypeError:
        progress(text)


def build_usage_db(raw_dir=None, db_path=None, seasons=None, formats=None,
                   wipe=False, progress=None):
    """从 raw 文件重建使用率表。

    Args:
        seasons: 只处理这些赛季（None=raw 中全部）
        formats: 只处理这些格式（None=raw 中全部）
        wipe:    先清空全部 usage 表
        progress: progress(text[, done, total]) 回调，可为 None
    """
    raw_dir = Path(raw_dir) if raw_dir else DEFAULT_RAW_DIR
    db_path = Path(db_path) if db_path else default_db_path()
    files = sorted((raw_dir / "pokemon").glob("*.json"))
    seasons = set(seasons) if seasons else None
    formats = set(formats) if formats else None

    result = {"files": 0, "variants": 0, "db_path": str(db_path)}
    if not files:
        _report(progress, "没有找到原始数据: %s" % (raw_dir / "pokemon"))
        return result
    if not db_path.exists():
        raise RuntimeError("数据库不存在: %s" % db_path)

    allowed = _load_ranking_ranks(raw_dir)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        _ensure_schema(conn)
        with conn:
            if wipe:
                _wipe(conn)
            else:
                _delete_scope(conn, seasons, formats)

        total_files = len(files)
        name_cache = {}
        for i, path in enumerate(files, 1):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            slug = data.get("slug") or path.stem
            variants = data.get("variants") or {}
            with conn:  # 每文件一个事务
                for variant in variants.values():
                    season = variant.get("seasonId")
                    fmt = variant.get("format")
                    if not season or not fmt:
                        continue
                    if seasons and season not in seasons:
                        continue
                    if formats and fmt not in formats:
                        continue
                    listed = allowed.get((season, fmt))
                    if listed is not None and slug not in listed:
                        continue

                    pokemon_ja = variant.get("pokemonJa") or slug
                    name_en, name_ja, name_zh = _resolve_name(
                        conn, "pokemon", pokemon_ja, cache=name_cache)
                    rank = (listed.get(slug)
                            if listed is not None else None)
                    if rank is None:
                        rank = variant.get("rank")
                    conn.execute(_INSERT_USAGE, (
                        slug, season, fmt, rank,
                        variant.get("dexNo"), name_en, name_ja, name_zh,
                        variant.get("updatedAt")))
                    usage_id = conn.execute(
                        "SELECT id FROM champions_usage "
                        "WHERE slug=? AND season=? AND format=?",
                        (slug, season, fmt)).fetchone()["id"]

                    for table, field, name_kind in _CHILD_SPECS:
                        conn.execute(
                            "DELETE FROM %s WHERE usage_id=?" % table,
                            (usage_id,))
                        rows = _map_entries(conn, name_kind,
                                            variant.get(field, []),
                                            cache=name_cache)
                        if rows:
                            conn.executemany(
                                _CHILD_INSERT[table],
                                [(usage_id, *row) for row in rows])

                    conn.execute(
                        "DELETE FROM champions_usage_ev WHERE usage_id=?",
                        (usage_id,))
                    ev_rows = _map_evs(variant.get("evs", []))
                    if ev_rows:
                        conn.executemany(
                            _EV_INSERT,
                            [(usage_id, *row) for row in ev_rows])
                    result["variants"] += 1
            result["files"] += 1
            if i % 10 == 0 or i == total_files:
                _report(progress,
                        "重建使用率：%d/%d 个文件" % (i, total_files),
                        i, total_files)
    finally:
        conn.close()

    _report(progress,
            "完成：%d 个文件，%d 条 variant → %s"
            % (result["files"], result["variants"], db_path),
            result["files"], result["files"])
    return result


def apply_ranking_to_db(raw_dir=None, db_path=None, seasons=None, formats=None,
                        progress=None):
    """只把排名列表的名次应用到 db.db，不请求/不改写宝可梦详情。

    - 榜上已有的宝可梦：只更新 `champions_usage.rank`；
    - 榜上新增但没有详情的宝可梦：插入最小行（名称取 roster）；
    - 已下榜的宝可梦：删除该行及其子表。
    """
    raw_dir = Path(raw_dir) if raw_dir else DEFAULT_RAW_DIR
    db_path = Path(db_path) if db_path else default_db_path()
    seasons = set(seasons) if seasons else None
    formats = set(formats) if formats else None

    lists = _load_ranking_ranks(raw_dir)
    targets = [
        (key, ranks) for key, ranks in lists.items()
        if ranks
        and (not seasons or key[0] in seasons)
        and (not formats or key[1] in formats)
    ]
    targets.sort(key=lambda item: item[0])
    result = {"updated": 0, "inserted": 0, "removed": 0,
              "lists": len(targets)}
    if not targets:
        _report(progress, "没有可用的排名列表")
        return result
    if not db_path.exists():
        raise RuntimeError("数据库不存在: %s" % db_path)

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        _ensure_schema(conn)
        total = len(targets)
        for i, ((season, fmt), ranks) in enumerate(targets, 1):
            with conn:
                existing = conn.execute(
                    "SELECT id, slug FROM champions_usage "
                    "WHERE season=? AND format=?",
                    (season, fmt)).fetchall()
                for row in existing:
                    if row["slug"] in ranks:
                        continue
                    for table in _CHILD_TABLES:
                        conn.execute(
                            "DELETE FROM %s WHERE usage_id=?" % table,
                            (row["id"],))
                    conn.execute(
                        "DELETE FROM champions_usage WHERE id=?", (row["id"],))
                    result["removed"] += 1

                for slug, rank in ranks.items():
                    row = conn.execute(
                        "SELECT id FROM champions_usage "
                        "WHERE slug=? AND season=? AND format=?",
                        (slug, season, fmt)).fetchone()
                    if row is not None:
                        conn.execute(
                            "UPDATE champions_usage SET rank=? WHERE id=?",
                            (rank, row["id"]))
                        result["updated"] += 1
                        continue

                    roster = conn.execute(
                        "SELECT id, name FROM champions_roster WHERE slug=?",
                        (slug,)).fetchone()
                    name_en = roster["name"] if roster is not None else slug
                    dex_no = roster["id"] if roster is not None else None
                    conn.execute(_INSERT_USAGE, (
                        slug, season, fmt, rank, dex_no, name_en, slug, "",
                        time.strftime("%Y-%m-%dT%H:%M:%S")))
                    result["inserted"] += 1

            _report(progress,
                    "更新排名：%s/%s %d 只" % (season, fmt, len(ranks)),
                    i, total)
    finally:
        conn.close()

    _report(progress,
            "排名更新完成：更新 %d，新增 %d，移除 %d"
            % (result["updated"], result["inserted"], result["removed"]),
            result["lists"], result["lists"])
    return result
