"""对局队伍快照（战斗日志的 sidecar）。

一局对战落两个同目录同名的文件：

    logs/battle_20261112_101010_double.txt    战斗文本（现有，分析脚本在用）
    logs/battle_20261112_101010_double.json   本模块：这一局双方到底是谁

为什么要单独落一份：

1. **测试不用再跑一遍视频**。`load()` 直接返回 `Team` 对象，识别/分析代码可以
   离线喂队伍数据，不必为了拿 6 只对方宝可梦再解码一遍 mp4（一次约 1~2 秒，
   还要占 ResNet50）。
2. **复盘需要队伍上下文**。txt 里只有「XX 使出了 YY」，没有双方 6 只就没法算
   属性克制、速度线、道具推测。

写入时机（都在 UI 主线程，约 1~2 KB，开销可忽略）：
新对局建立、我方队伍变化、对方队伍识别完成。
文件是「读旧 → 改 → 原子替换」，这三件事先后顺序任意，后到的不覆盖先到的。
"""
import datetime
import json
import os

from .models import Pokemon, Team

#: 结构版本。字段只增不减；改语义时升版本号。
SCHEMA = "pkbattle.battle_teams/1"


# ---------------------------------------------------------------------------
# 路径
# ---------------------------------------------------------------------------
def snapshot_path(path):
    """日志 .txt / 快照 .json → 快照 .json 路径（同目录同名）。"""
    if not path:
        return ""
    path = str(path)
    root, ext = os.path.splitext(path)
    if ext.lower() == ".json":
        return path
    return root + ".json"


# ---------------------------------------------------------------------------
# 读写
# ---------------------------------------------------------------------------
def _fallback(obj):
    """json.dump 兜底：numpy 标量/数组等非 JSON 类型。"""
    if hasattr(obj, "item"):
        try:
            return obj.item()
        except Exception:
            pass
    if isinstance(obj, (set, tuple)):
        return list(obj)
    return str(obj)


def _read(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write(path, data):
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2,
                  default=_fallback)
        fh.write("\n")
    os.replace(tmp, path)
    return path


def _team_dict(team):
    if team is None:
        return None
    if hasattr(team, "to_dict"):
        return team.to_dict()
    return dict(team)


def _now():
    return datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


# ---------------------------------------------------------------------------
# 写
# ---------------------------------------------------------------------------
def save(path, my_team=None, opp_team=None, mode="", source="",
         opponent=None, extra=None):
    """写入/更新一局的队伍快照，返回快照 json 路径。

    Args:
        path:     本局日志路径（.txt）或快照路径（.json）。
        my_team:  我方 Team（None 表示本次不改动已有内容）。
        opp_team: 对方 Team（None 表示不改动）。
        mode:     'double' / 'single' / 'unknown'。
        source:   采集源描述，如 'camera:0'、'video:test.mp4'。
        opponent: 对方识别的附加信息（slots/present/scores/low_confidence/
                  group/valid/elapsed_ms …），与 opp_team 分开存。
        extra:    其它需要随局保存的元数据。
    """
    target = snapshot_path(path)
    if not target:
        return ""
    data = _read(target)
    now = _now()
    data["schema"] = data.get("schema") or SCHEMA
    data.setdefault("captured_at", now)
    data["updated_at"] = now

    if path and os.path.splitext(path)[1].lower() == ".txt":
        data["log"] = os.path.basename(path)
    if mode:
        data["mode"] = mode
    if source:
        data["source"] = source

    if my_team is not None:
        data["my_team"] = _team_dict(my_team)

    block = dict(data.get("opponent") or {})
    if opp_team is not None:
        block["team"] = _team_dict(opp_team)
    if opponent:
        block.update(opponent)
    if block:
        data["opponent"] = block

    if extra:
        merged = dict(data.get("extra") or {})
        merged.update(extra)
        data["extra"] = merged

    return _write(target, data)


# ---------------------------------------------------------------------------
# 读
# ---------------------------------------------------------------------------
def load(path):
    """读快照；传 .txt 自动找同名 sidecar。

    Returns:
        dict（无文件返回 None）：
            path / log / schema / mode / source / captured_at / updated_at
            my_team   Team | None
            opp_team  Team | None
            opponent  对方识别附加信息（不含 team）
            raw       原始 json
    """
    target = snapshot_path(path)
    data = _read(target) if target else {}
    if not data:
        return None

    opp = data.get("opponent") or {}
    my_raw = data.get("my_team")
    opp_raw = opp.get("team")
    return {
        "path": target,
        "log": data.get("log") or "",
        "schema": data.get("schema") or "",
        "mode": data.get("mode") or "",
        "source": data.get("source") or "",
        "captured_at": data.get("captured_at") or "",
        "updated_at": data.get("updated_at") or "",
        "my_team": Team.from_dict(my_raw) if my_raw else None,
        "opp_team": Team.from_dict(opp_raw) if opp_raw else None,
        "opponent": {k: v for k, v in opp.items() if k != "team"},
        "extra": data.get("extra") or {},
        "raw": data,
    }


def slots_of(snap):
    """快照里对方 6 个槽位（已按槽位对齐，缺的为 None），没有就退回 roster。"""
    opp = (snap or {}).get("opponent") or {}
    slots = opp.get("slots")
    if isinstance(slots, list):
        out = [Pokemon.from_dict(s) if s else None for s in slots]
        if any(out):
            return out
    team = (snap or {}).get("opp_team")
    return team.filled() if team is not None else [None] * 6
