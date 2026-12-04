"""使用率原始数据抓取（pokechamdb.com），供 CLI 与数据管理界面共用。

缓存布局（`data/usage_raw/`，不入库）：
    list_<season>_<FORMAT>.json   赛季排名列表
    pokemon/<slug>.json           每只宝可梦的全赛季×全格式快照
    latest_season.json            最近一次抓取的赛季/格式

默认策略（最快）：
    - 排名列表 / 宝可梦详情只要本地有缓存就直接复用，不发请求；
    - 只有显式 force 才重新请求：重抓排名列表 + 本次目标 slug；
    - 缓存命中不等待，只有真正发出请求之间才间隔 delay 秒。

抓取只负责原始数据；写入 `resources/team/db.db` 由后续构建步骤完成。
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_RAW_DIR = ROOT / "data" / "usage_raw"
RANKING_API = "https://pokechamdb.com/snapshots/rankings/{season}/{format}.json"
DETAIL_API = "https://pokechamdb.com/snapshots/pokemon/{slug}.json"
DEFAULT_SEASON = "M-8"
DEFAULT_FORMAT = "double"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/125.0.0.0 Safari/537.36"
    ),
}


def _emit(progress, event, **data):
    if progress is not None:
        progress(event, data)


def ranking_path(raw_dir, season, fmt):
    return Path(raw_dir) / ("list_%s_%s.json" % (season, fmt.upper()))


def detail_path(raw_dir, slug):
    return Path(raw_dir) / "pokemon" / ("%s.json" % slug)


def _read_json(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _write_json(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(path) + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _get_json(url):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def cached_ranking(raw_dir, season, fmt):
    """只读缓存：返回 [(slug, rank), ...]；None=没有/损坏，[]=空列表。"""
    path = ranking_path(raw_dir, season, fmt)
    if not path.exists():
        return None
    try:
        data = _read_json(path)
    except Exception:
        return None
    entries = data.get("entries") or []
    return [((e.get("slug") or e.get("pokemonSlug")), e.get("rank"))
            for e in entries
            if e.get("slug") or e.get("pokemonSlug")]


def fetch_ranking_list(raw_dir, fmt, season, force=False, progress=None):
    """返回 [(slug, rank), ...]；None 表示请求失败。"""
    path = ranking_path(raw_dir, season, fmt)
    if path.exists() and not force:
        ranking = cached_ranking(raw_dir, season, fmt)
        if ranking is None:
            _emit(progress, "log",
                  text="排名列表 %s/%s: 缓存损坏，重新请求" % (season, fmt))
        else:
            _emit(progress, "log",
                  text="排名列表 %s/%s: 缓存 %d 只（%s）"
                       % (season, fmt, len(ranking), path.name))
            return ranking

    url = RANKING_API.format(season=season, format=fmt)
    _emit(progress, "log", text="排名列表 %s/%s: 请求 %s" % (season, fmt, url))
    try:
        data = _get_json(url)
    except Exception as exc:
        _emit(progress, "log", text="  请求失败: %s" % exc)
        return None

    actual = data.get("format", "")
    if actual and actual != fmt:
        _emit(progress, "log",
              text="  警告: 服务器返回格式 %r，请求的是 %r" % (actual, fmt))
    # 排名接口的字段是 pokemonSlug；兼容旧的 slug 写法。
    entries = []
    for entry in data.get("entries") or []:
        slug = entry.get("pokemonSlug") or entry.get("slug")
        if slug:
            entries.append((slug, entry.get("rank")))

    if not entries:
        _emit(progress, "log", text="  排名列表为空，未写入缓存")
        return []

    _write_json(path, {
        "season": season,
        "format": fmt,
        "entries": [{"slug": slug, "rank": rank}
                    for slug, rank in entries],
    })
    _emit(progress, "log",
          text="  %d 只 → %s" % (len(entries), path.name))
    return entries


def fetch_detail(raw_dir, slug, force=False, progress=None):
    """抓一只宝可梦；返回 cached / fetched / missing / failed。"""
    path = detail_path(raw_dir, slug)
    if path.exists() and not force:
        try:
            _read_json(path)
        except Exception:
            pass  # 缓存损坏 → 重新下载
        else:
            return "cached"

    try:
        data = _get_json(DETAIL_API.format(slug=slug))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            _emit(progress, "log", text="  详情 %s: 404（无数据）" % slug)
            return "missing"
        _emit(progress, "log",
              text="  详情 %s: HTTP %s" % (slug, exc.code))
        return "failed"
    except Exception as exc:
        _emit(progress, "log",
              text="  详情 %s: 请求失败（%s）" % (slug, exc))
        return "failed"

    _write_json(path, data)
    return "fetched"


def run(season, fmt, raw_dir=None, slug_filter="", force=False, delay=0.5,
        progress=None, should_stop=None, force_done=None):
    """抓一个赛季/格式；返回 0=成功，1=失败，2=已停止。

    force_done: 可选的 set，记录本次已经强制重抓过的 slug。连续抓单打/双打
                时共用它，同一个 slug 只请求一次。
    """
    raw_dir = Path(raw_dir) if raw_dir else DEFAULT_RAW_DIR

    ranking = fetch_ranking_list(raw_dir, fmt, season, force=force,
                                 progress=progress)
    if ranking is None:
        _emit(progress, "error", message="无法获取排名列表")
        return 1
    if not ranking:
        _emit(progress, "error",
              message="%s/%s 没有排名数据（赛季不存在或接口为空）"
                      % (season, fmt))
        return 1

    if slug_filter:
        ranking = [(s, r) for s, r in ranking if slug_filter in s]
        if not ranking:
            _emit(progress, "log",
                  text="排名列表中未匹配到 %r" % slug_filter)
            _emit(progress, "done",
                  stats={"cached": 0, "fetched": 0, "missing": 0, "failed": 0})
            return 0

    total = len(ranking)
    _emit(progress, "total", total=total, season=season, fmt=fmt, force=force)
    stats = {"cached": 0, "fetched": 0, "missing": 0, "failed": 0}
    for i, (slug, rank) in enumerate(ranking, 1):
        if should_stop is not None and should_stop():
            _emit(progress, "log", text="已停止")
            return 2

        if force and force_done is not None and slug in force_done:
            status = "cached"
        else:
            started = time.time()
            status = fetch_detail(raw_dir, slug, force=force,
                                  progress=progress)
            if (force and force_done is not None
                    and status in ("fetched", "missing")):
                force_done.add(slug)
        stats[status] += 1
        _emit(progress, "item", index=i, total=total, slug=slug,
              rank=rank, status=status)

        # 只有真正发过请求才等待；缓存命中不留任何延迟
        if status != "cached":
            elapsed = time.time() - started
            if delay > elapsed:
                time.sleep(delay - elapsed)

    _write_json(raw_dir / "latest_season.json",
                {"season": season, "format": fmt})
    _emit(progress, "done", stats=stats)
    return 0


def cache_summary(raw_dir=None):
    """扫描本地缓存，供界面显示。"""
    raw_dir = Path(raw_dir) if raw_dir else DEFAULT_RAW_DIR
    pokemon_files = list((raw_dir / "pokemon").glob("*.json")) \
        if (raw_dir / "pokemon").is_dir() else []
    list_files = list(raw_dir.glob("list_*.json")) \
        if raw_dir.is_dir() else []
    size = 0
    for path in pokemon_files + list_files:
        try:
            size += path.stat().st_size
        except OSError:
            pass

    latest = None
    latest_path = raw_dir / "latest_season.json"
    if latest_path.exists():
        try:
            latest = _read_json(latest_path)
        except Exception:
            latest = None

    return {
        "raw_dir": str(raw_dir),
        "pokemon_count": len(pokemon_files),
        "list_count": len(list_files),
        "size": size,
        "latest": latest,
    }


def cached_seasons(raw_dir=None):
    """从 `list_<season>_<FORMAT>.json` 提取已缓存的赛季。"""
    raw_dir = Path(raw_dir) if raw_dir else DEFAULT_RAW_DIR
    seasons = set()
    if not raw_dir.is_dir():
        return []
    for path in raw_dir.glob("list_*.json"):
        stem = path.stem
        if not stem.startswith("list_"):
            continue
        rest = stem[len("list_"):]
        season, _, _fmt = rest.rpartition("_")
        if season:
            seasons.add(season)
    return sorted(seasons, reverse=True)


def _console_progress(event, data):
    if event == "log":
        print(data.get("text", ""))
    elif event == "total":
        print("目标: %d 只（season=%s, format=%s, force=%s）"
              % (data["total"], data["season"], data["fmt"], data["force"]))
    elif event == "item":
        tag = ("#%s" % data["rank"]) if data.get("rank") is not None else "-"
        print("[%d/%d] %s (%s) ... %s"
              % (data["index"], data["total"], data["slug"], tag,
                 data["status"]))
    elif event == "done":
        stats = data.get("stats") or {}
        print("完成: 缓存=%d 下载=%d 404=%d 失败=%d"
              % (stats.get("cached", 0), stats.get("fetched", 0),
                 stats.get("missing", 0), stats.get("failed", 0)))
    elif event == "error":
        print("错误: %s" % data.get("message", ""))


def main(argv=None):
    try:  # 控制台可能是 GBK，避免打印特殊字符时 UnicodeEncodeError
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

    parser = argparse.ArgumentParser(
        description="从 pokechamdb.com 抓取使用率原始数据（默认永久缓存）")
    parser.add_argument("--season", default=DEFAULT_SEASON,
                        help="赛季 ID（默认 %s）" % DEFAULT_SEASON)
    parser.add_argument("--seasons",
                        help="逗号分隔的多赛季列表（如 M-4,M-5），依次抓取")
    parser.add_argument("--format", default=DEFAULT_FORMAT,
                        choices=("single", "double"),
                        help="对战格式（默认 %s）" % DEFAULT_FORMAT)
    parser.add_argument("--slug", default="",
                        help="只抓匹配的宝可梦（子串匹配）")
    parser.add_argument("--force", action="store_true",
                        help="强制重爬：忽略缓存，重抓排名列表和目标 slug")
    parser.add_argument("--delay", type=float, default=0.5,
                        help="两次实际请求之间的间隔秒数（默认 0.5；缓存命中不等待）")
    parser.add_argument("--raw-dir", default=str(DEFAULT_RAW_DIR),
                        help="缓存目录（默认 data/usage_raw）")
    args = parser.parse_args(argv)

    raw_dir = Path(args.raw_dir)
    if not raw_dir.is_absolute():
        raw_dir = ROOT / raw_dir

    seasons = ([s.strip() for s in args.seasons.split(",") if s.strip()]
               if args.seasons else [args.season])
    rc = 0
    for season in seasons:
        rc |= run(season, args.format, raw_dir,
                  slug_filter=args.slug, force=args.force, delay=args.delay,
                  progress=_console_progress)
    return rc
