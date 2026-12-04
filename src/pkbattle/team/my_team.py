"""我方队伍识别（移植自 PokePilot `detect_team/my_team/parse_team.py`）。

输入两张 1920×1080 截图：
    moves.png   「招式与更多」页（昵称 / 特性 / 道具 / 4 招式）
    stats.png   「状态」页（最终能力值 / 加点）

与原版的差别：EasyOCR → `pkbattle.perception.ocr.OnnxRec`。
实测同样 6 只 36 个文字区：EasyOCR 189 s，OnnxRec 1.3 s。
"""
import os
import re
import threading
import time

import cv2
import numpy as np

from ..imutil import imread_unicode, imwrite_unicode
from ..perception.ocr import OnnxRec
from . import assets
from .builder import PokemonBuilder
from .detector import get_detector
from .models import Team
from .pokedb import PokeDB, RosterDB, _levenshtein_distance, _slugify

STAT_NAMES = ["hp", "attack", "defense", "sp_atk", "sp_def", "speed"]

_rec = None
_rec_lock = threading.Lock()


def get_rec():
    global _rec
    if _rec is None:
        with _rec_lock:
            if _rec is None:
                _rec = OnnxRec()
    return _rec


# ---------------------------------------------------------------------------
# 布局
# ---------------------------------------------------------------------------
def load_card_config(path=None):
    import json
    path = path or assets.resource_path(assets.LAYOUT_FILE)
    with open(path, "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    return _normalize_config(cfg)


def _normalize_config(config):
    """旧版比例坐标 → 固定像素（PokePilot 兼容；本工程默认已是固定像素）。"""
    regions = config.get("regions") or {}
    sprite = regions.get("sprite") or {}
    if "rx" in sprite and "x" not in sprite:
        config = _convert_legacy(config)
    return config


def _convert_legacy(config):
    layout = dict(config.get("layout") or {})
    sc = layout.get("scale") or {}
    try:
        sxv, syv = float(sc.get("x")), float(sc.get("y"))
    except Exception:
        sxv = syv = 1.0
    if not (sxv > 0 and syv > 0):
        sxv = syv = 1.0
    rect_w = float(layout.get("rect_w", 0)) * sxv
    rect_h = float(layout.get("rect_h", 0)) * syv

    def r(v):
        return int(round(v))

    new_layout = {
        "top_x": r(float(layout.get("top_x", 0)) * sxv),
        "top_y": r(float(layout.get("top_y", 0)) * syv),
        "rect_w": r(rect_w), "rect_h": r(rect_h),
        "horizontal_gap": r(float(layout.get("horizontal_gap", 0)) * sxv),
        "vertical_gap": r(float(layout.get("vertical_gap", 0)) * syv),
        "scale": {"x": 1.0, "y": 1.0},
    }

    def legacy_region(rc):
        out = {"x": r(rc["rx"] * rect_w), "y": r(rc["ry"] * rect_h),
               "w": r(rc["size"] * sxv), "h": r(rc["size"] * syv)}
        return out

    def legacy_text(rc):
        return {"x": r(rc["rx0"] * rect_w), "y": r(rc["ry0"] * rect_h),
                "w": r((rc["rx1"] - rc["rx0"]) * rect_w),
                "h": r((rc["ry1"] - rc["ry0"]) * rect_h)}

    def legacy_boxes(rc):
        return {"w": r(rc["box_w"] * rect_w), "h": r(rc["box_h"] * rect_h),
                "left_x": r(rc["left_x"] * rect_w),
                "right_x": r(rc["right_x"] * rect_w),
                "top_ys": [r(y * rect_h) for y in rc["y_tops"]]}

    new = dict(config)
    new["layout"] = new_layout
    new["regions"] = {k: legacy_region(v)
                      for k, v in (config.get("regions") or {}).items()
                      if k in ("sprite", "type1", "type2")}
    old_text = config.get("text_regions") or {}
    text = {}
    for key in ("nickname", "ability", "held_item"):
        if key in old_text:
            text[key] = legacy_text(old_text[key])
    if "moves" in old_text:
        text["moves"] = [legacy_text(m) for m in old_text["moves"]]
    for key in ("stat_numbers", "ev_numbers"):
        if key in old_text:
            text[key] = legacy_boxes(old_text[key])
    new["text_regions"] = text
    return new


def _get_scale(cfg):
    sc = (cfg.get("layout") or {}).get("scale") or {}
    try:
        sx, sy = float(sc.get("x")), float(sc.get("y"))
    except Exception:
        sx = sy = 1.0
    if not (sx > 0 and sy > 0):
        sx = sy = 1.0
    return sx, sy


def card_coords(cfg, frame_size=None):
    """6 张卡的 (x,y,w,h)，按帧尺寸缩放。"""
    layout = cfg["layout"]
    sx, sy = _get_scale(cfg)
    ref = cfg.get("base_resolution") or {"width": 1920, "height": 1080}
    fx = fy = 1.0
    if frame_size:
        fx = frame_size[0] / float(ref.get("width") or 1920)
        fy = frame_size[1] / float(ref.get("height") or 1080)

    top_x = layout["top_x"] * sx * fx
    top_y = layout["top_y"] * sy * fy
    rect_w = layout["rect_w"] * sx * fx
    rect_h = layout["rect_h"] * sy * fy
    v_gap = layout["vertical_gap"] * sy * fy
    h_gap = layout["horizontal_gap"] * sx * fx

    cards = []
    for i in range(3):
        cards.append((int(round(top_x)),
                      int(round(top_y + i * (rect_h + v_gap))),
                      int(round(rect_w)), int(round(rect_h))))
    right_x = top_x + rect_w + h_gap
    for i in range(3):
        cards.append((int(round(right_x)),
                      int(round(top_y + i * (rect_h + v_gap))),
                      int(round(rect_w)), int(round(rect_h))))
    return cards


def _region_px(region, sx, sy, scale_frame=(1.0, 1.0)):
    fx, fy = scale_frame
    x0 = int(round(region["x"] * sx * fx))
    y0 = int(round(region["y"] * sy * fy))
    x1 = x0 + int(round(region["w"] * sx * fx))
    y1 = y0 + int(round(region["h"] * sy * fy))
    return x0, y0, x1, y1


def _crop_card(card, region, sx, sy, scale_frame):
    x0, y0, x1, y1 = _region_px(region, sx, sy, scale_frame)
    return card[max(0, y0):max(0, y1), max(0, x0):max(0, x1)]


def iter_boxes(cfg, frame_size=None):
    """标定叠加用：按帧坐标产出 (kind, label, (x, y, w, h))。

    kind: card / sprite / type1 / type2 / text / number
    与 parse_* 的取图口径一致（卡片内偏移再乘 layout.scale 与帧缩放），
    只用于在标定画面上画框，不参与识别。
    """
    ref = cfg.get("base_resolution") or {"width": 1920, "height": 1080}
    ref_w = float(ref.get("width") or 1920)
    ref_h = float(ref.get("height") or 1080)
    if frame_size:
        fx = frame_size[0] / ref_w
        fy = frame_size[1] / ref_h
    else:
        fx = fy = 1.0
    sx, sy = _get_scale(cfg)

    def box(card, region):
        return (int(round(card[0] + region["x"] * sx * fx)),
                int(round(card[1] + region["y"] * sy * fy)),
                int(round(region["w"] * sx * fx)),
                int(round(region["h"] * sy * fy)))

    text = cfg.get("text_regions") or {}
    for idx, card in enumerate(card_coords(cfg, frame_size), 1):
        yield "card", "卡片%d" % idx, card
        for key in ("sprite", "sex", "type1", "type2"):
            region = (cfg.get("regions") or {}).get(key)
            if region:
                yield key, "", box(card, region)
        for key, label in (("nickname", "昵称"), ("ability", "特性"),
                           ("held_item", "道具")):
            region = text.get(key)
            if region:
                yield "text", label, box(card, region)
        for i, region in enumerate(text.get("moves") or [], 1):
            yield "text", "招式%d" % i, box(card, region)
        for key, label in (("stat_numbers", "数值"), ("ev_numbers", "加点")):
            item = text.get(key) or {}
            tops = list(item.get("top_ys") or [])
            for col, base in (("左", item.get("left_x")), ("右", item.get("right_x"))):
                if base is None:
                    continue
                for row, top in enumerate(tops, 1):
                    yield "number", "%s%s%d" % (label, col, row), box(card, {
                        "x": base, "y": top,
                        "w": item.get("w") or 1, "h": item.get("h") or 1,
                    })


# ---------------------------------------------------------------------------
# 调试落盘
# ---------------------------------------------------------------------------
class DebugDump:
    """识别中间产物落盘（只在 config/app.json → debug.mode = debug 时创建）。

    每次识别一个目录：
        <root>/20261125_101530_test/
            card01_sprite.png          卡片内截出的头像
            card01_sprite_white.png     头像去背景后（模型真实输入）
            card01_type1.png / card01_type2.png
            card01_hp_179.png          能力值数字框（名字带 OCR 结果，x＝没读到）
            card01_hp_ev_29.png        加点数字框
    """

    def __init__(self, root, tag="", save_icons=True, save_numbers=True):
        stamp = time.strftime("%Y%m%d_%H%M%S")
        self.dir = os.path.join(root, "%s_%s" % (stamp, tag) if tag else stamp)
        self.save_icons = save_icons
        self.save_numbers = save_numbers
        self.saved = 0
        try:
            os.makedirs(self.dir, exist_ok=True)
        except OSError:
            self.dir = ""

    def _write(self, name, img):
        if not self.dir or img is None or getattr(img, "size", 0) == 0:
            return
        if imwrite_unicode(os.path.join(self.dir, name), img):
            self.saved += 1

    def icon(self, slot, kind, img):
        """头像 / 属性图标（kind: sprite / sprite_white / type1 / type2）。"""
        if self.save_icons:
            self._write("card%02d_%s.png" % (slot, kind), img)

    def number(self, slot, label, value, img):
        """能力值 / 加点的数字框（label 带 _ev 后缀表示加点）。"""
        if self.save_numbers:
            self._write("card%02d_%s_%s.png"
                        % (slot, label, "x" if value is None else value), img)


# ---------------------------------------------------------------------------
# OCR
# ---------------------------------------------------------------------------
_NUM_FIX = str.maketrans({
    "O": "0", "o": "0", "Q": "0", "D": "0",
    "I": "1", "l": "1", "|": "1", "!": "1",
    "S": "5", "s": "5", "B": "8", "Z": "2", "z": "2",
    "G": "6", "b": "6", "g": "9", "T": "7",
})


def read_text(patch, min_conf=0.1, rec=None):
    if patch is None or patch.size == 0:
        return ""
    text, conf = (rec or get_rec())(patch)
    if conf < min_conf:
        return ""
    return text.strip()


def read_number(patch, rec=None, max_value=9999):
    text = read_text(patch, min_conf=0.05, rec=rec)
    if not text:
        return None
    fixed = text.translate(_NUM_FIX)
    m = re.search(r"\d+", fixed)
    if not m:
        return None
    value = int(m.group())
    if value > max_value:
        return None
    return value


def _read_stat_number(card, x, y_top, box, sx, sy, scale_frame, rec=None,
                      max_value=9999, dump=None, slot=1, label=""):
    region = {"x": x, "y": y_top, "w": box["w"], "h": box["h"]}
    patch = _crop_card(card, region, sx, sy, scale_frame)
    value = read_number(patch, rec=rec, max_value=max_value)
    if dump is not None and label:
        dump.number(slot, label, value, patch)
    return value


# ---------------------------------------------------------------------------
# 识别
# ---------------------------------------------------------------------------
def _identify(card_img, card_box, cfg, detector, dump=None, slot=1):
    sx, sy = _get_scale(cfg)
    regions = cfg["regions"]
    x, y, w, h = card_box
    out = {}
    for key in ("sprite", "sex", "type1", "type2"):
        r = regions.get(key)
        if not r:
            continue
        rx0 = x + int(r["x"] * sx)
        ry0 = y + int(r["y"] * sy)
        rx1 = rx0 + int(round(r["w"] * sx))
        ry1 = ry0 + int(round(r["h"] * sy))
        out[key] = card_img[max(0, ry0):max(0, ry1), max(0, rx0):max(0, rx1)]
        if dump is not None:
            dump.icon(slot, key, out[key])
    # 抠图策略：corners（四角泛洪，默认）/ color（旧的全图颜色键控）
    strategy = (cfg.get("bg_removal") or "corners")
    card = detector.detect(out.get("sprite"), out.get("type1"), out.get("type2"),
                           bg_removal=strategy,
                           bg_colors=cfg.get("bg_colors_multi") or [],
                           dump=dump, slot=slot)
    card["gender"] = detector.match_gender(out.get("sex"))
    return apply_gender_form(card)


def parse_moves(img, cfg=None, rec=None, detector=None):
    cfg = cfg or load_card_config()
    rec = rec or get_rec()
    detector = detector or get_detector()
    sx, sy = _get_scale(cfg)
    text = cfg["text_regions"]
    scale_frame = (img.shape[1] / float(
        (cfg.get("base_resolution") or {}).get("width") or 1920),
        img.shape[0] / float(
        (cfg.get("base_resolution") or {}).get("height") or 1080))

    cards = []
    for idx, box in enumerate(card_coords(cfg, img.shape[1::-1])):
        x, y, w, h = box
        card = img[max(0, y):y + h, max(0, x):x + w]
        nickname = read_text(_crop_card(card, text["nickname"], sx, sy, scale_frame), rec=rec)
        ability = read_text(_crop_card(card, text["ability"], sx, sy, scale_frame), rec=rec)
        item = read_text(_crop_card(card, text["held_item"], sx, sy, scale_frame), rec=rec)
        moves = []
        for region in text["moves"]:
            mv = read_text(_crop_card(card, region, sx, sy, scale_frame), rec=rec)
            if mv:
                moves.append(mv)
        cards.append({"slot": idx + 1, "nickname": nickname, "ability": ability,
                      "held_item": item, "moves": moves})
    return cards


def parse_stats(img, cfg=None, rec=None, detector=None, dump=None):
    cfg = cfg or load_card_config()
    rec = rec or get_rec()
    detector = detector or get_detector()
    sx, sy = _get_scale(cfg)
    text = cfg["text_regions"]
    stat_num = text["stat_numbers"]
    ev_num = text.get("ev_numbers")
    scale_frame = (img.shape[1] / float(
        (cfg.get("base_resolution") or {}).get("width") or 1920),
        img.shape[0] / float(
        (cfg.get("base_resolution") or {}).get("height") or 1080))

    cards = []
    for idx, box in enumerate(card_coords(cfg, img.shape[1::-1])):
        x, y, w, h = box
        card = img[max(0, y):y + h, max(0, x):x + w]
        nickname = read_text(_crop_card(card, text["nickname"], sx, sy, scale_frame), rec=rec)
        stats, evs = {}, {}
        slot = idx + 1
        for i, y_top in enumerate(stat_num["top_ys"]):
            key = STAT_NAMES[i]
            val = _read_stat_number(card, stat_num["left_x"], y_top, stat_num,
                                    sx, sy, scale_frame, rec=rec, max_value=999,
                                    dump=dump, slot=slot, label=key)
            if val is not None:
                stats[key] = val
            if ev_num:
                ev = _read_stat_number(card, ev_num["left_x"], y_top, ev_num,
                                       sx, sy, scale_frame, rec=rec, max_value=32,
                                       dump=dump, slot=slot, label=key + "_ev")
                if ev is not None:
                    evs[key] = ev
        for i, y_top in enumerate(stat_num["top_ys"]):
            key = STAT_NAMES[3 + i]
            val = _read_stat_number(card, stat_num["right_x"], y_top, stat_num,
                                    sx, sy, scale_frame, rec=rec, max_value=999,
                                    dump=dump, slot=slot, label=key)
            if val is not None:
                stats[key] = val
            if ev_num:
                ev = _read_stat_number(card, ev_num["right_x"], y_top, ev_num,
                                       sx, sy, scale_frame, rec=rec, max_value=32,
                                       dump=dump, slot=slot, label=key + "_ev")
                if ev is not None:
                    evs[key] = ev
        cards.append({"slot": slot, "nickname": nickname, "stats": stats,
                      "evs": evs, "nature": ""})
    return cards


def _load_image(path_or_img):
    if isinstance(path_or_img, np.ndarray):
        return path_or_img
    img = imread_unicode(path_or_img)
    if img is None:
        raise FileNotFoundError("读不到图片: %s" % path_or_img)
    return img


def parse_team(moves_screenshot, stats_screenshot, cfg=None, rec=None,
               detector=None, builder=None, progress=None):
    """两张截图 → Team（完整字段；性格/EV 由数值反推）。"""
    cfg = cfg or load_card_config()
    rec = rec or get_rec()
    detector = detector or get_detector()
    builder = builder or PokemonBuilder()

    moves_img = _load_image(moves_screenshot)
    stats_img = _load_image(stats_screenshot)

    if progress:
        progress("识别卡片立绘/属性…")
    detects = []
    for idx, box in enumerate(card_coords(cfg, moves_img.shape[1::-1])):
        detects.append(_identify(moves_img, box, cfg, detector))
        if progress:
            progress("识别卡片 %d/6 …" % (idx + 1))

    if progress:
        progress("识别文字（昵称/特性/道具/招式）…")
    move_cards = parse_moves(moves_img, cfg, rec, detector)
    if progress:
        progress("识别能力值/加点…")
    stat_cards = parse_stats(stats_img, cfg, rec, detector)
    # 保守纠错（昵称不动）
    move_cards = builder.correct_move_cards(move_cards)

    roster = []
    for detect_card, move_card, stat_card in zip(detects, move_cards, stat_cards):
        roster.append(builder.build_pokemon(
            detect_data=detect_card, moves_data=move_card,
            stats_data=stat_card, language="zh"))
    return Team(id="", slot_name="", source="ocr", roster=roster)


def parse_team_draft(moves_screenshot, stats_screenshot, cfg=None, rec=None,
                     detector=None, builder=None, progress=None, dump=None):
    """草稿模式：返回 (detect_cards, move_cards, stat_cards)，供人工校对。

    dump: DebugDump 实例（正式模式传 None）；把头像/图标/数字框落盘。
    """
    cfg = cfg or load_card_config()
    rec = rec or get_rec()
    detector = detector or get_detector()
    builder = builder or PokemonBuilder()

    moves_img = _load_image(moves_screenshot)
    stats_img = _load_image(stats_screenshot)

    detects = []
    for idx, box in enumerate(card_coords(cfg, moves_img.shape[1::-1])):
        detects.append(_identify(moves_img, box, cfg, detector,
                                 dump=dump, slot=idx + 1))
        if progress:
            progress("识别卡片 %d/6 …" % (idx + 1))

    move_cards = builder.correct_move_cards(parse_moves(moves_img, cfg, rec, detector))
    if progress:
        progress("识别能力值/加点…")
    stat_cards = parse_stats(stats_img, cfg, rec, detector, dump=dump)

    # 昵称优先：同属性范围内昵称能对上就用它，对不上（改过名）仍按图像结果
    if progress:
        progress("按昵称核对卡片…")
    detects = apply_nickname_hint(detects, move_cards)

    for detect_card, stat_card in zip(detects, stat_cards):
        info = builder.db.get_pokemon(detect_card.get("slug", "")) or {}
        base_stats = info.get("base_stats") or {}
        stats = stat_card.get("stats") or {}
        if not base_stats or not stats:
            continue
        nature, evs, warnings = builder.infer_nature_and_evs(
            base_stats, stats, stat_card.get("evs") or {})
        stat_card["nature"] = nature
        stat_card["evs"] = evs
        if warnings:
            stat_card["warnings"] = warnings
    return detects, move_cards, stat_cards


# ---------------------------------------------------------------------------
# 改判索引（草稿校对窗用）
# ---------------------------------------------------------------------------
#: 形态英文 → 中文显示（长名字优先匹配）
FORM_ZH = {
    "mega-x": "Mega-X", "mega-y": "Mega-Y", "mega-z": "Mega-Z",
    "mega-nium": "Mega", "mega": "Mega",
    "female": "雌性", "male": "雄性",
    "alola": "阿罗拉", "galar": "伽勒尔", "hisui": "洗翠", "paldea": "帕底亚",
    "small-variety": "小型", "large-variety": "大型", "jumbo-variety": "特大",
    "midnight": "黑夜", "dusk": "黄昏", "heat": "加热", "wash": "清洗",
    "frost": "结冰", "fan": "旋转", "mow": "切割",
}

#: 性别（roster 的 form 字段取值）→ 中文
GENDER_ZH = {"male": "雄性", "female": "雌性"}


class SpeciesIndex:
    """按属性检索宝可梦，供校对窗人工改判。

    - same_types(types)：属性组合相同的名单（同族的不同形态/性别属性相同，
      会一起列出来，例如「火炎狮」「火炎狮 · 雌性」「火炎狮 · Mega」）
    - label(row)：显示名，形态已在中文名里时不重复
    - detect_card(slug)：转成 `_identify` 同构的 detect dict，直接替换即可
    """

    def __init__(self, roster=None, db=None):
        self.rows = list(roster) if roster is not None else RosterDB().get_all()
        self.db = db or PokeDB()
        self.by_slug = {r["slug"]: r for r in self.rows}

    @staticmethod
    def _rank(row):
        """排序：基础形态 → 雄性 → 雌性 → 其它形态。"""
        form = str(row.get("form") or "").lower()
        if not form:
            return 0
        if form == "male":
            return 1
        if form == "female":
            return 2
        return 3

    def same_types(self, types):
        wanted = {str(t).lower() for t in (types or []) if t}
        if not wanted:
            return []
        out = [r for r in self.rows
               if {str(t).lower() for t in (r.get("types") or [])} == wanted]
        out.sort(key=lambda r: (self._rank(r), r["name"],
                                str(r.get("form") or "")))
        return out

    # ---- 昵称 ------------------------------------------------------------
    def _unique(self, rows, prefer_slug=None):
        """多条命中时：优先保持当前这只，否则只认唯一的基础形态。"""
        if not rows:
            return None
        if len(rows) == 1:
            return rows[0]
        if prefer_slug:
            for r in rows:
                if r["slug"] == prefer_slug:
                    return r
        bases = [r for r in rows if self._rank(r) == 0]
        return bases[0] if len(bases) == 1 else None

    def match_name(self, text, rows=None, prefer_slug=None):
        """在给定范围（通常是同属性候选）里按名字找一只。

        ① 中文名 / 英文名 / slug 精确命中；② 找不到再按编辑距离模糊匹配
        （范围内只有几只，模糊才安全）。歧义且无法用 prefer_slug 消解时返回
        None —— 宁可不动，也不猜。
        """
        raw = (text or "").strip()
        if not raw:
            return None
        pool = self.rows if rows is None else list(rows)
        key_zh = self.db._normalize_text(raw)
        key_en = _slugify(raw)
        exact, zh_pairs = [], []
        for r in pool:
            info = self.db.get_pokemon(r["slug"]) or {}
            zh = self.db._normalize_text(info.get("name_zh") or "")
            if zh:
                zh_pairs.append((zh, r))
            if key_zh and (key_zh == zh or key_en == r["slug"]
                           or key_en == _slugify(r["name"])):
                exact.append(r)
        if exact:
            return self._unique(exact, prefer_slug)
        if len(key_zh) < 2:
            return None
        limit = 1 if len(key_zh) <= 3 else 2
        hits = [r for zh, r in zh_pairs
                if _levenshtein_distance(key_zh, zh) <= limit]
        return self._unique(hits, prefer_slug)

    # ---- 显示 / 转换 -----------------------------------------------------
    def label(self, row):
        """中文名 + 形态（形态已在中文名里则不重复）。"""
        info = self.db.get_pokemon(row["slug"]) or {}
        zh = (info.get("name_zh") or row["name"] or row["slug"]).strip()
        form = (row.get("form") or "").strip().lower()
        if not form or form in zh.lower():
            return zh
        return "%s · %s" % (zh, FORM_ZH.get(form, form))

    def detect_card(self, slug, score=None, is_shiny=False):
        row = self.by_slug.get(slug)
        if row is None:
            return None
        sprite = row.get("sprite_shiny") if is_shiny else row.get("sprite")
        info = self.db.get_pokemon(slug) or {}
        return {
            "id": row.get("id"),
            "name": row.get("name") or slug,
            "slug": slug,
            "sprite_key": ("sprites/champions_shiny/%s" % sprite) if is_shiny and sprite
                          else (("sprites/champions/%s" % sprite) if sprite else None),
            "types": [str(t).lower() for t in (row.get("types") or info.get("types") or [])],
            "score": score,
            "candidates_searched": None,
            "is_shiny": bool(is_shiny),
        }


_index = None
_index_lock = threading.Lock()


def get_species_index():
    global _index
    if _index is None:
        with _index_lock:
            if _index is None:
                _index = SpeciesIndex()
    return _index


def reset_species_index():
    """丢掉名单索引缓存（数据管理改过 champions_roster 之后调用）。"""
    global _index
    with _index_lock:
        _index = None


def apply_gender_form(card, index=None):
    """按识别到的性别切换形态：basculegion → basculegion-female 这种。

    名单里没有该性别形态的（大多数宝可梦）原样返回。
    """
    if not card:
        return card
    gender = str(card.get("gender") or "").lower()
    if gender not in GENDER_ZH:
        return card
    index = index or get_species_index()
    row = index.by_slug.get(card.get("slug") or "")
    if row is None:
        return card
    target = None
    for r in index.rows:
        if str(r.get("id")) != str(row.get("id")):
            continue
        if str(r.get("form") or "").lower() == gender:
            target = r
            break
    if target is None or target["slug"] == card.get("slug"):
        return card
    new = index.detect_card(target["slug"], score=card.get("score"),
                            is_shiny=card.get("is_shiny", False))
    if not new:
        return card
    new["gender"] = gender
    sprite = (new.get("sprite_key") or "").rsplit("/", 1)[-1]
    if sprite and not os.path.exists(
            assets.resource_path("sprites/champions", sprite)):
        new["sprite_key"] = card.get("sprite_key")   # 缺图就沿用原形态的头像
    return new


def apply_nickname_hint(detects, move_cards, index=None):
    """昵称优先改判：属性范围内昵称能对上，就用昵称那只；对不上（玩家改过名）
    则保留图像识别的结果。原地替换 detects 里的元素并返回。"""
    index = index or get_species_index()
    for i, detect in enumerate(detects):
        if i >= len(move_cards) or not detect:
            break
        slug = detect.get("slug") or ""
        nick = ((move_cards[i] or {}).get("nickname") or "").strip()
        if not nick or slug in ("", "unknown"):
            continue
        cands = index.same_types(detect.get("types"))
        hit = index.match_name(nick, cands, prefer_slug=slug)
        if hit is None or hit["slug"] == slug:
            continue
        card = index.detect_card(hit["slug"], score=detect.get("score"),
                                 is_shiny=detect.get("is_shiny", False))
        if card:
            card["gender"] = detect.get("gender")
            detects[i] = apply_gender_form(card, index)
    return detects
