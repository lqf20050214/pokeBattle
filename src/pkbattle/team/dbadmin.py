"""数据管理写库层（宝可梦签证 / 道具过签）。

与 `pokedb.py`（只读访问层）分开：这里只服务于界面「设置 → 数据管理…」，
是工程里**唯一**会写 `resources/team/db.db` 的模块。

    champions_roster   过签宝可梦清单：增 / 删 / 改（新增从 pokemon 表搜）
    items.in_champions 道具是否过签：批量改 Y / N

写完库要做两件事（UI 侧调用）：
    sync_manifest()   把 db.db 的新 size/hash 写回 manifest.json
    invalidate()      丢掉 PokeDB 缓存与 detector（否则识别还拿旧名单）
"""
import hashlib
import json
import os
import sqlite3
import time

from . import assets

ROSTER_COLUMNS = ("form_id", "id", "name", "form", "slug", "type1", "type2",
                  "sprite", "sprite_shiny", "form_num")
ITEM_STATUS = ("Y", "N")

#: 基础形态名里带性别的：pokemon.name = `<root>-male`，名单里 slug 仍用 root
_GENDER_BASE = {"male"}
#: 立绘文件名里不带的后缀词（vivillon 的 -pattern、gourgeist 的 -variety …）
_DROP_SUFFIX = ("-pattern", "-variety", "-breed", "-flower", "-style")


# ---------------------------------------------------------------------------
# 基础
# ---------------------------------------------------------------------------
def db_path():
    return assets.resource_path(assets.DB_FILE)


def _connect():
    path = db_path()
    if not os.path.exists(path):
        raise RuntimeError("数据库不存在: %s" % path)
    conn = sqlite3.connect(path, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def _clean(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _raise_write_error(exc, action):
    text = str(exc)
    if "readonly" in text.lower() or "read-only" in text.lower():
        raise RuntimeError(
            "数据库是只读的，改不了数据：\n%s\n\n"
            "（打包版的资源目录不可写，请在源码目录下运行）" % db_path())
    raise RuntimeError("%s失败：%s" % (action, exc))


# ---------------------------------------------------------------------------
# 宝可梦签证（champions_roster）
# ---------------------------------------------------------------------------
def sprite_exists(name):
    """立绘文件名在 champions 目录里是否真的存在。"""
    if not name:
        return False
    return os.path.exists(assets.resource_path("sprites", "champions", name))


def shiny_exists(name):
    """闪光立绘是否真的存在（闪光图在 champions_shiny，个别仍在 champions）。"""
    if not name:
        return False
    return any(os.path.exists(assets.resource_path("sprites", folder, name))
               for folder in ("champions_shiny", "champions"))


def roster_rows(keyword="", missing=None):
    """过签名单；keyword 可匹配英文名 / 中文名 / slug / form_id / 图鉴编号。

    missing:
        None      不过滤
        "normal"  只要缺普通立绘的（sprite 为空或文件不存在）
        "shiny"   只要缺闪光立绘的（sprite_shiny 为空或文件不存在）
    """
    sql = """
        SELECT r.form_id, r.id, r.name, r.form, r.slug, r.type1, r.type2,
               r.sprite, r.sprite_shiny, r.form_num,
               (SELECT m.SCH FROM language_map m
                 WHERE m.TYPE='name' AND m.NUM = CAST(r.id AS INTEGER)) AS name_zh
          FROM champions_roster r
    """
    params = []
    kw = (keyword or "").strip()
    if kw:
        like = "%" + kw + "%"
        sql += (" WHERE r.name LIKE ? OR r.slug LIKE ? OR r.form_id LIKE ?"
                " OR r.form LIKE ?"
                " OR CAST(r.id AS INTEGER) IN (SELECT m.NUM FROM language_map m"
                "     WHERE m.TYPE='name' AND m.SCH LIKE ?)")
        params += [like, like, like, like, like]
        if kw.isdigit():
            sql += " OR CAST(r.id AS INTEGER) = ?"
            params.append(int(kw))
    sql += " ORDER BY CAST(r.id AS INTEGER), r.form_num, r.form_id"
    conn = _connect()
    try:
        rows = [dict(r) for r in conn.execute(sql, params)]
    finally:
        conn.close()
    if missing == "normal":
        rows = [r for r in rows if not sprite_exists(r.get("sprite"))]
    elif missing == "shiny":
        rows = [r for r in rows if not shiny_exists(r.get("sprite_shiny"))]
    return rows


def search_pokemon(keyword, limit=300):
    """在 pokemon 全表里搜（名称 / 中文名 / form_num / 图鉴 id）。"""
    kw = (keyword or "").strip()
    if not kw:
        return []
    like = "%" + kw + "%"
    sql = """
        SELECT p.id, p.form_num, p.name, p.name_sch, p.type1, p.type2,
               (SELECT m.SCH FROM language_map m
                 WHERE m.TYPE='name'
                   AND m.NUM = CAST(substr(p.form_num, 1, 4) AS INTEGER)) AS base_zh
          FROM pokemon p
         WHERE p.name LIKE ? OR p.name_sch LIKE ? OR p.form_num LIKE ?
    """
    params = [like, like, like]
    if kw.isdigit():
        sql += " OR p.id = ?"
        params.append(int(kw))
    sql += " ORDER BY p.name, p.form_num LIMIT ?"
    params.append(int(limit))
    conn = _connect()
    try:
        return [dict(r) for r in conn.execute(sql, params)]
    finally:
        conn.close()


def _sprite_index():
    """立绘目录：归一化文件名 → 真实文件名（不含 shiny）。"""
    folder = assets.resource_path("sprites", "champions")
    try:
        names = os.listdir(folder)
    except OSError:
        return {}
    out = {}
    for name in names:
        if not name.lower().endswith(".png") or "shiny" in name.lower():
            continue
        out[_norm(os.path.splitext(name)[0])] = name
    return out


def _norm(text):
    return "".join(ch for ch in (text or "").lower() if ch.isalnum())


def guess_sprites(dex, root, form):
    """按 `Menu CP <图鉴号>[-形态].png` 的命名猜立绘；猜不到返回空串。"""
    index = _sprite_index()
    words = _form_words(root, form)
    stem = "Menu CP %s%s" % (dex, ("-" + words.replace("-", " ").title())
                             if words else "")
    pick = index.get(_norm(stem))
    if pick is None:
        prefix = _norm("Menu CP " + str(dex))
        cands = [(len(k), k, v) for k, v in index.items() if k.startswith(prefix)]
        if words:
            want = _norm(words)
            hit = sorted([c for c in cands if want in c[1]])
            if not hit:
                head = _norm(words.split("-")[0])
                hit = sorted([c for c in cands if head and head in c[1]])
            if hit:
                pick = hit[0][2]
        if pick is None and cands:
            pick = sorted(cands)[0][2]
    if not pick:
        return "", ""
    # 闪光立绘在 champions_shiny / 偶尔在 champions 里，文件名是「原名 + ' shiny'」
    shiny = os.path.splitext(pick)[0] + " shiny.png"
    for folder in ("champions_shiny", "champions"):
        if os.path.exists(assets.resource_path("sprites", folder, shiny)):
            return pick, shiny
    return pick, ""


def _form_words(root, form):
    """名单里的 form → 立绘文件名里的形态词。"""
    words = form or ""
    if words in _GENDER_BASE:
        return ""                      # 雄性就是基础形态，用 Menu CP <dex>.png
    if root and words.startswith(root + "-"):
        words = words[len(root) + 1:]
    for suffix in _DROP_SUFFIX:
        if words.endswith(suffix):
            words = words[:-len(suffix)]
    return words


def roster_defaults(row):
    """pokemon 一行 → champions_roster 的默认字段（界面可再手改）。"""
    form_num = _clean(row.get("form_num")) or ""
    dex, _, index = form_num.partition("-")
    try:
        form_index = int(index) if index else 0
    except ValueError:
        form_index = 0
    if not dex:
        dex = "%04d" % int(row.get("id") or 0)
    name_e = (row.get("name") or "").strip().lower()
    parts = name_e.split("-")
    root = parts[0]
    rest = "-".join(parts[1:])
    if rest in _GENDER_BASE:
        slug, form = root, rest
    else:
        slug, form = name_e, (rest or None)
    sprite, shiny = guess_sprites(dex, root, form)
    return {
        "form_id": "%s-%d" % (dex, form_index),
        "id": dex,
        "name": root,
        "form": form,
        "slug": slug,
        "type1": (row.get("type1") or "").lower() or None,
        "type2": (row.get("type2") or "").lower() or None,
        "sprite": sprite,
        "sprite_shiny": shiny,
        "form_num": form_num or None,
    }


def save_roster(entry, original_form_id=None):
    """新增（original_form_id 为空）或修改一行；返回 True=新增。"""
    data = {key: _clean(entry.get(key)) for key in ROSTER_COLUMNS}
    if not data["form_id"]:
        raise ValueError("form_id 不能为空")
    conn = _connect()
    try:
        with conn:
            if original_form_id:
                sets = ", ".join("%s=?" % k for k in ROSTER_COLUMNS
                                 if k != "form_id")
                params = [data[k] for k in ROSTER_COLUMNS
                          if k != "form_id"] + [original_form_id]
                cur = conn.execute(
                    "UPDATE champions_roster SET %s WHERE form_id=?" % sets,
                    params)
                if cur.rowcount == 0:
                    raise ValueError("找不到 form_id=%s" % original_form_id)
                return False
            cols = ", ".join(ROSTER_COLUMNS)
            marks = ", ".join("?" * len(ROSTER_COLUMNS))
            conn.execute("INSERT INTO champions_roster (%s) VALUES (%s)"
                         % (cols, marks), [data[k] for k in ROSTER_COLUMNS])
            return True
    except sqlite3.IntegrityError:
        raise ValueError("form_id 已存在：%s" % data["form_id"])
    except sqlite3.OperationalError as exc:
        _raise_write_error(exc, "写入名单")
    finally:
        conn.close()


def delete_roster(form_id):
    conn = _connect()
    try:
        with conn:
            cur = conn.execute("DELETE FROM champions_roster WHERE form_id=?",
                               (form_id,))
        return cur.rowcount
    except sqlite3.OperationalError as exc:
        _raise_write_error(exc, "删除名单")
    finally:
        conn.close()


def roster_count():
    conn = _connect()
    try:
        return conn.execute("SELECT COUNT(*) FROM champions_roster").fetchone()[0]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 道具过签（items.in_champions）
# ---------------------------------------------------------------------------
def items_rows(keyword="", status=""):
    """status: ""=全部 / "Y"=已过签 / "N"=未过签。"""
    where, params = [], []
    kw = (keyword or "").strip()
    if kw:
        like = "%" + kw + "%"
        cond = "(name LIKE ? OR name_e LIKE ? OR name_j LIKE ?"
        params += [like, like, like]
        if kw.isdigit():
            cond += " OR id = ?"
            params.append(int(kw))
        where.append(cond + ")")
    if status in ITEM_STATUS:
        where.append("COALESCE(in_champions,'N') = ?")
        params.append(status)
    sql = ("SELECT id, name, name_j, name_e, desc, "
           "COALESCE(in_champions,'N') AS in_champions FROM items")
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY COALESCE(in_champions,'N') DESC, id"
    conn = _connect()
    try:
        return [dict(r) for r in conn.execute(sql, params)]
    finally:
        conn.close()


def item_counts():
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT COALESCE(in_champions,'N') AS flag, COUNT(*) AS n "
            "FROM items GROUP BY flag").fetchall()
    finally:
        conn.close()
    out = {"Y": 0, "N": 0}
    for r in rows:
        out[r["flag"] if r["flag"] in out else "N"] = r["n"]
    out["total"] = out["Y"] + out["N"]
    return out


def set_items_champions(item_ids, status):
    status = str(status).upper()
    if status not in ITEM_STATUS:
        raise ValueError("状态只能是 Y / N")
    ids = [int(v) for v in (item_ids or [])]
    if not ids:
        return 0
    conn = _connect()
    try:
        with conn:
            conn.executemany("UPDATE items SET in_champions=? WHERE id=?",
                             [(status, i) for i in ids])
        return len(ids)
    except sqlite3.OperationalError as exc:
        _raise_write_error(exc, "修改道具签证")
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 写后同步
# ---------------------------------------------------------------------------
def _sha256(path, chunk=1 << 20):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def sync_manifest():
    """把 db.db 的新 size/hash 写回 manifest.json（没有 manifest 就跳过）。"""
    man_path = assets.resource_path(assets.MANIFEST)
    if not os.path.exists(man_path):
        return None
    try:
        with open(man_path, "r", encoding="utf-8") as fh:
            man = json.load(fh)
    except Exception:
        return None
    path = db_path()
    man.setdefault("files", {})[assets.DB_FILE] = {
        "size": os.path.getsize(path), "sha256": _sha256(path)}
    man["db_updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    tmp = man_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(man, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, man_path)
    return man_path


def invalidate():
    """丢掉读库缓存、名单索引与 detector（识别线程重新取数时用新名单）。"""
    from . import detector, my_team
    from .pokedb import reset_caches

    reset_caches()
    try:
        my_team.reset_species_index()
    except AttributeError:
        pass
    detector.reset_detector()
