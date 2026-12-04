"""ROI 内文本读取, 返回带置信度的行。"""
import numpy as np

from .ocr import text_mask, find_text_lines


def crop_rect(frame, rect):
    """按 (x, y, w, h) 裁剪, 自动夹到帧边界内。越界返回 None。"""
    if frame is None or rect is None:
        return None
    x, y, w, h = [int(round(v)) for v in rect]
    H, W = frame.shape[:2]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(W, x + w), min(H, y + h)
    if x1 <= x0 or y1 <= y0:
        return None
    return frame[y0:y1, x0:x1]


def mask_of(crop, v_min=170, s_max=95, invert=False):
    if crop is None or crop.size == 0:
        return None
    return text_mask(crop, v_min, s_max, invert)


def read_lines(crop, rec, max_lines=3, v_min=170, s_max=95, invert=False):
    """裁好的 ROI -> [(文本, 置信度), ...]"""
    if crop is None or crop.size == 0:
        return []
    mask = text_mask(crop, v_min, s_max, invert)
    out = []
    for (y0, y1, x0, x1) in find_text_lines(mask)[:max_lines]:
        line_img = crop[y0:y1, x0:x1]
        if line_img.size == 0:
            continue
        try:
            txt, conf = rec(line_img)
        except Exception:
            continue
        txt = (txt or "").strip()
        if txt:
            out.append((txt, float(conf)))
    return out


def join_lines(pairs):
    """多行拼成一句。中文不需要空格, 顺手去掉 OCR 偶尔插入的空白。"""
    return "".join(t for t, _ in pairs).replace(" ", "").replace("\u3000", "").strip()


def read_roi_text(frame, rect, rec, cfg=None):
    """一步到位: 帧 + 像素矩形 -> (拼接文本, 最低置信度)"""
    cfg = cfg or {}
    crop = crop_rect(frame, rect)
    if crop is None:
        return "", 0.0
    pairs = read_lines(
        crop, rec,
        max_lines=int(cfg.get("max_lines", 3)),
        v_min=int(cfg.get("v_min", 170)),
        s_max=int(cfg.get("s_max", 95)),
        invert=bool(cfg.get("invert", False)),
    )
    conf = min((c for _, c in pairs), default=0.0)
    return join_lines(pairs), conf
