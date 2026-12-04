"""队伍布局（对方 6 槽 / 我方两页卡片）。

对方面板配置 `config/team_layout.json`：
    panel = [x, y, w, h]       整体面板（基准分辨率下的绝对像素）
    rows  = 6
    gap   = 8                  行间距
    regions = {sprite/type1/type2/sex: [rx, ry, rw, rh]}   槽内相对比例

每槽高度 = (panel_h - (rows-1)*gap) / rows。

`sex`（性别图标 ♂/♀）在旧配置里没有时，默认取「属性1 正下方、同尺寸」，
可在『队伍区域标定 → 对方宝可梦区域』里手动调整比例。
"""
import os

#: 槽内子区域（键名与标定界面/识别链路共用；sex 为后加，旧配置缺省时自动补）
SLOT_REGION_KEYS = ("sprite", "type1", "type2", "sex")

DEFAULT_LAYOUT = {
    "_meta": {
        "reference_size": [1920, 1080],
        "configured": True,
        "note": "1920x1080 下的默认值（test.mp4 标定）；换分辨率/UI 缩放后请重新标定",
    },
    "opponent": {
        "panel": [1550, 160, 305, 750],
        "panel_alternates": [[1325, 173, 305, 750]],
        "rows": 6,
        "gap": 8,
        "regions": {
            "sprite": [0.20, 0.02, 0.40, 0.97],
            "type1": [0.639, 0.13, 0.159, 0.42],
            "type2": [0.815, 0.12, 0.159, 0.42],
            # 性别图标：默认贴在属性1 正下方、同尺寸（标定界面可再调）
            "sex": [0.639, 0.55, 0.159, 0.42],
        },
    },
    "my_team": {
        "card_layout": "resources/team_res/card_layout.json",
    },
}


def load_layout(cfg=None):
    """从 ConfigManager 取配置；没有则返回默认值。"""
    if cfg is not None:
        layout = cfg.team_layout()
        if layout:
            merged = dict(DEFAULT_LAYOUT)
            merged.update(layout)
            return merged
    return DEFAULT_LAYOUT


def opponent_cfg(layout):
    return (layout or DEFAULT_LAYOUT).get("opponent") or DEFAULT_LAYOUT["opponent"]


def opponent_configured(layout):
    meta = (layout or {}).get("_meta") or {}
    return bool(meta.get("configured", True))


def panel_rect(layout):
    return tuple(int(round(v)) for v in opponent_cfg(layout)["panel"])


def panel_candidates(layout):
    """所有可用的面板坐标（主 + `panel_alternates`）。

    同一局不同阶段面板会横移（实测：选人 1550 → 锁定后 1325），
    识别时逐个试，用第一个 6 槽齐全的。
    """
    op = opponent_cfg(layout)
    out = []
    panel = op.get("panel")
    if panel and len(panel) == 4:
        out.append([int(round(v)) for v in panel])
    for alt in op.get("panel_alternates") or []:
        if alt and len(alt) == 4:
            p = [int(round(v)) for v in alt]
            if p not in out:
                out.append(p)
    return out or [[int(round(v)) for v in
                    DEFAULT_LAYOUT["opponent"]["panel"]]]


def with_panel(layout, panel):
    """复制一份布局并把面板换成给定坐标（其余配置不变）。"""
    out = {"opponent": dict(opponent_cfg(layout)),
           "_meta": (layout or {}).get("_meta") or {}}
    out["opponent"]["panel"] = [int(v) for v in panel]
    return out


def slot_rects(layout, frame_size=None, reference_size=None):
    """返回 6 个槽位 (x, y, w, h)，已按帧尺寸换算。"""
    op = opponent_cfg(layout)
    x, y, w, h = [float(v) for v in op["panel"]]
    rows = max(1, int(op.get("rows", 6)))
    gap = float(op.get("gap", 8))

    ref = reference_size or ((layout or {}).get("_meta") or {}).get(
        "reference_size") or [1920, 1080]
    if frame_size:
        sx = frame_size[0] / float(ref[0] or 1)
        sy = frame_size[1] / float(ref[1] or 1)
    else:
        sx = sy = 1.0

    x, y, w, h = x * sx, y * sy, w * sx, h * sy
    gap = gap * sy
    slot_h = (h - (rows - 1) * gap) / rows
    return [(int(round(x)), int(round(y + i * (slot_h + gap))),
             int(round(w)), int(round(slot_h))) for i in range(rows)]


def _apply_region(box, region):
    x, y, w, h = box
    rx, ry, rw, rh = [float(v) for v in region]
    return (int(round(x + rx * w)), int(round(y + ry * h)),
            int(round(rw * w)), int(round(rh * h)))


def _default_sex_region(regions):
    """旧配置没有 sex 区域时：取属性1 正下方、同尺寸。"""
    t1 = regions.get("type1") or DEFAULT_LAYOUT["opponent"]["regions"]["type1"]
    x, y, w, h = [float(v) for v in t1]
    return [x, min(1.0, y + h), w, h]


def slot_regions(layout, frame_size=None, reference_size=None):
    """每个槽的 sprite/type1/type2/sex 像素框：list[dict]。"""
    op = opponent_cfg(layout)
    regions = dict(DEFAULT_LAYOUT["opponent"]["regions"])
    regions.update(op.get("regions") or {})
    if not regions.get("sex"):
        regions["sex"] = _default_sex_region(regions)
    out = []
    for box in slot_rects(layout, frame_size, reference_size):
        out.append({key: _apply_region(box, regions[key])
                    for key in SLOT_REGION_KEYS})
    return out


def crop(img, box, clamp=True):
    """按 (x,y,w,h) 裁剪；clamp=True 时把框夹到图像内。"""
    x, y, w, h = box
    H, W = img.shape[:2]
    if clamp:
        x0 = max(0, min(W, x))
        y0 = max(0, min(H, y))
        x1 = max(0, min(W, x + w))
        y1 = max(0, min(H, y + h))
    else:
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = x + w, y + h
    if x1 <= x0 or y1 <= y0:
        return img[0:0, 0:0]
    return img[y0:y1, x0:x1]


def default_layout_path():
    from ..config import CONFIG_DIR
    return os.path.join(CONFIG_DIR, "team_layout.json")
