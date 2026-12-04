"""对方队伍识别（选人画面右侧 6 槽）。

识别链路（实测 Calibration）：
    槽位在场检测（属性图标，~0.6 ms/槽）
    → 精灵图转白底：只把「与边框相连的卡片底色」填白（硬白，保留原裁框）
    → 与「透明参考图 resize + 合白底」的参考特征（白底口径）比对
    → 按属性图标预筛候选
    → 性别图标（♂/♀）判性别，有性别形态的（如 basculegion）改判到对应形态
      （与我方队伍识别共用 `my_team.apply_gender_form`）

抠底口径对比（tests/fixtures/team-select-a.png 6 槽，余弦距离之和）：
    soft 1.111 | 只填边框底色 1.167 | 四角泛洪+紧裁 1.311 | 紧裁硬填白 1.343
→ 软 alpha 距离略低，但会把主体浅色块洗成半透明（画面发糊）；
  只填边框底色主体像素逐位保留、不改构图，6/6 命中且无改判，故固定用它。

调试落盘（config/teams.json → opponent.debug_capture）：
    每槽保存「改背景前 / 后」两张图 + meta.json，用来核对裁剪与抠底是否正确。
"""
import json
import os
import time

import cv2
import numpy as np

from ..imutil import imwrite_unicode
from . import layout as layout_mod
from . import detector as detector_mod
from .builder import PokemonBuilder
from .detector import get_detector
from .models import Team
from .my_team import apply_gender_form


def _icon_like(img, min_std=20.0, min_edges=4.0):
    """廉价「这里有没有属性图标」判据（用于 6 槽在场检测）。"""
    if img is None or img.size == 0:
        return False
    stds = np.std(img, axis=(0, 1))
    if float(np.mean(stds)) < min_std:
        return False
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return float(cv2.Canny(gray, 60, 160).mean()) >= min_edges


def slot_presence(frame, layout_cfg, detector=None):
    """返回 6 个槽是否「有宝可梦」。

    用属性图标判据：每个宝可梦至少有一个属性，空槽/场景背景没有图标。
    """
    regs = layout_mod.slot_regions(layout_cfg, frame.shape[1::-1])
    out = []
    for region in regs:
        t1 = layout_mod.crop(frame, region["type1"])
        t2 = layout_mod.crop(frame, region["type2"])
        out.append(_icon_like(t1) or _icon_like(t2))
    return out


def _save_debug_frame(debug_dir, frame):
    """整帧原图（改区域/复现识别问题时对着这张图看）。"""
    try:
        os.makedirs(debug_dir, exist_ok=True)
        imwrite_unicode(os.path.join(debug_dir, "frame.png"), frame)
    except Exception:
        pass


def _save_debug_pair(debug_dir, idx, before, after):
    """保存单槽「改背景前 / 后」两张图（调试失败不影响识别）。"""
    try:
        os.makedirs(debug_dir, exist_ok=True)
        imwrite_unicode(os.path.join(debug_dir, "slot%d_before.png" % idx), before)
        imwrite_unicode(os.path.join(debug_dir, "slot%d_after.png" % idx), after)
    except Exception:
        pass


def _write_debug_meta(debug_dir, meta):
    try:
        os.makedirs(debug_dir, exist_ok=True)
        path = os.path.join(debug_dir, "meta.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(meta, fh, ensure_ascii=False, indent=2)
    except Exception:
        pass


def recognize_frame(frame, layout_cfg=None, detector=None, builder=None,
                    score_max=0.30, min_valid=5, debug_dir=None, collect=False):
    """识别当前帧里对方 6 只。

    Args:
        debug_dir:   给定时把整帧 frame.png + 每槽 before/after + meta.json
                     写进该目录（识别失败时由调用方删除）
        collect:     为 True 时在结果里带 `crops`（每槽的抠底前/后图，供标定界面预览）
    """
    t0 = time.perf_counter()
    if debug_dir:
        _save_debug_frame(debug_dir, frame)
    layout_cfg = layout_cfg or layout_mod.DEFAULT_LAYOUT
    detector = detector or get_detector()
    builder = builder or PokemonBuilder()

    op = layout_mod.opponent_cfg(layout_cfg)
    regs = layout_mod.slot_regions(layout_cfg, frame.shape[1::-1])

    cards = []
    scores = []
    present = []
    roster = []
    debug_slots = []
    crops = [] if collect else None
    valid = 0

    for idx, region in enumerate(regs, 1):
        sprite = layout_mod.crop(frame, region["sprite"])
        t1 = layout_mod.crop(frame, region["type1"])
        t2 = layout_mod.crop(frame, region["type2"])
        sex_icon = layout_mod.crop(frame, region["sex"]) if region.get("sex") else None
        is_present = _icon_like(t1) or _icon_like(t2)
        present.append(is_present)
        if not is_present or sprite.size == 0:
            cards.append(None)
            scores.append(None)
            continue

        bg_color = detector_mod.sample_bg_color(sprite)
        # 白底口径：只把「与边框相连的卡片底色」填白（硬白），保留原裁框构图 ——
        # 不紧裁、不做 alpha 混合，主体像素原样保留。
        clean = detector_mod.to_white_sprite(
            sprite, bg_color=bg_color, crop="none")

        if debug_dir:
            _save_debug_pair(debug_dir, idx, sprite, clean)
        if collect:
            crops.append((idx, sprite, clean))

        card = detector.detect(clean, t1, t2, bg_removal="none")
        # 性别图标 → 有性别形态的宝可梦改判到对应形态（同我方队伍识别）
        card["gender"] = detector.match_gender(sex_icon)
        card = apply_gender_form(card)
        cards.append(card)
        scores.append(card.get("score"))
        if card.get("slug") and card.get("slug") != "unknown" \
                and card.get("score") is not None and card["score"] <= score_max:
            valid += 1
        roster.append(builder.build_pokemon(detect_data=card))

        if debug_dir:
            debug_slots.append({
                "slot": idx,
                "sprite_box": [int(v) for v in region["sprite"]],
                "sex_box": [int(v) for v in region.get("sex") or []],
                "before": [int(sprite.shape[1]), int(sprite.shape[0])],
                "after": [int(clean.shape[1]), int(clean.shape[0])],
                "bg_color": [int(v) for v in bg_color],
                "slug": card.get("slug"),
                "score": card.get("score"),
                "types": card.get("types"),
                "gender": card.get("gender"),
                "candidates_searched": card.get("candidates_searched"),
                "is_shiny": card.get("is_shiny"),
            })

    team = Team(
        id="", slot_name="对手队伍", source="opponent",
        trainer_name="", roster=roster,
        scores=[s for s in scores if s is not None],
    )

    if debug_dir:
        _write_debug_meta(debug_dir, {
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "frame": "frame.png",
            "frame_size": [int(frame.shape[1]), int(frame.shape[0])],
            "panel": list(op.get("panel") or []),
            "score_max": score_max,
            "present": present,
            "slots": debug_slots,
        })

    out = {
        "team": team,
        "cards": cards,
        "scores": scores,
        "valid": valid,
        "present": present,
        "debug_dir": debug_dir,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }
    if collect:
        out["crops"] = crops or []
    return out


def team_available(result):
    return bool(result) and result.get("valid", 0) >= 1
