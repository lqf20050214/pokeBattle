"""队伍文件 CRUD、PokePilot 队伍导入、当前队伍。"""
import glob
import json
import os
import re
import time

from ..config import ROOT
from . import assets
from .models import Pokemon, Team


def _teams_cfg(cfg):
    return (cfg.teams() if cfg is not None else {}) or {}


def teams_dir(cfg=None):
    d = _teams_cfg(cfg).get("dir") or "data/teams"
    return d if os.path.isabs(d) else os.path.join(ROOT, d)


def _ensure_dir(cfg=None):
    d = teams_dir(cfg)
    os.makedirs(d, exist_ok=True)
    return d


def new_id(slot_name=""):
    stamp = time.strftime("%Y%m%d_%H%M%S")
    slug = re.sub(r"[^0-9A-Za-z_\u4e00-\u9fff-]+", "_", slot_name or "").strip("_")
    return "%s_%s" % (stamp, slug[:20]) if slug else "%s_team" % stamp


def team_path(team_id, cfg=None):
    return os.path.join(teams_dir(cfg), "%s.json" % team_id)


def load_team(team_id, cfg=None):
    path = team_path(team_id, cfg)
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    return Team.from_dict(data, default_id=team_id)


def save_team(team, cfg=None, make_current=False):
    """写 `<dir>/<id>.json`；id 为空时自动生成。"""
    if not team.id:
        team.id = new_id(team.slot_name)
    team.updated_at = time.strftime("%Y-%m-%dT%H:%M:%S")
    if not team.created_at:
        team.created_at = team.updated_at
    _ensure_dir(cfg)
    path = team_path(team.id, cfg)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(team.to_dict(), fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    if make_current:
        set_current(team.id, cfg)
    return path


def delete_team(team_id, cfg=None):
    path = team_path(team_id, cfg)
    if os.path.exists(path):
        os.remove(path)
        if current_team_id(cfg) == team_id:
            set_current("", cfg)
        return True
    return False


def list_teams(cfg=None):
    """按修改时间倒序列出队伍（不含 opponent）。"""
    out = []
    for path in glob.glob(os.path.join(teams_dir(cfg), "*.json")):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            continue
        team = Team.from_dict(data, default_id=os.path.splitext(os.path.basename(path))[0])
        out.append({
            "id": team.id,
            "slot_name": team.slot_name or team.id,
            "source": team.source,
            "count": len(team.roster),
            "updated_at": team.updated_at,
            "team": team,
        })
    out.sort(key=lambda t: t.get("updated_at") or "", reverse=True)
    return out


def current_team_id(cfg=None):
    return _teams_cfg(cfg).get("current_team_id") or ""


def current_team(cfg=None):
    tid = current_team_id(cfg)
    if not tid:
        return None
    return load_team(tid, cfg)


def set_current(team_id, cfg=None):
    """写回 config/teams.json 的 current_team_id（ConfigManager 会热加载）。"""
    from ..config import CONFIG_DIR
    path = os.path.join(CONFIG_DIR, "teams.json")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        data = {}
    data["current_team_id"] = team_id or ""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# PokePilot 导入
# ---------------------------------------------------------------------------
def find_pokepilot_teams(pokepilot_dir="", cfg=None):
    """返回 [(path, label)]；pokepilot_dir 为空时用 config 里的值。"""
    pokepilot_dir = (pokepilot_dir
                     or _teams_cfg(cfg).get("pokepilot_dir")
                     or "")
    if not pokepilot_dir:
        return []
    candidates = [
        os.path.join(pokepilot_dir, "data", "my_team"),
        os.path.join(pokepilot_dir, "pokepilot", "data", "my_team"),
    ]
    found = []
    for d in candidates:
        for path in sorted(glob.glob(os.path.join(d, "*.json"))):
            found.append((path, os.path.splitext(os.path.basename(path))[0]))
    return found


def import_team_file(path):
    """读一个 PokePilot 队伍 JSON（没有 id/slot_name 也能读）。"""
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    team = Team.from_dict(data, default_id=os.path.splitext(os.path.basename(path))[0])
    if not team.slot_name:
        team.slot_name = team.id
    team.source = team.source if team.source != "manual" else "pokepilot"
    return team


def sprite_fs_path(sprite_key):
    """db 里的 `sprites/champions/xxx.png` → 资源目录下的真实路径。"""
    if not sprite_key:
        return None
    key = sprite_key.replace("\\", "/").lstrip("/")
    for prefix in ("sprites/",):
        if key.startswith(prefix):
            key = key[len(prefix):]
    path = assets.resource_path("sprites", *key.split("/"))
    return path if os.path.exists(path) else None


def pokemon_sprite_path(pokemon):
    """Pokemon 对象 → 立绘文件路径（优先精灵图字段，其次按 slug 猜）。"""
    if isinstance(pokemon, dict):
        pokemon = Pokemon.from_dict(pokemon)
    path = sprite_fs_path(pokemon.sprite)
    if path:
        return path
    slug = (pokemon.slug or "").replace("-", " ").title()
    if not slug:
        return None
    folder = assets.resource_path("sprites", "champions")
    if not os.path.isdir(folder):
        return None
    for name in os.listdir(folder):
        if name.lower().startswith(slug.lower()):
            return os.path.join(folder, name)
    return None
