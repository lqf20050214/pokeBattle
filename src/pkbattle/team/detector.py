"""宝可梦识别引擎（移植自 PokePilot `common/pokemon_detect.py`，改 ONNX）。

流程不变：
    1. 精灵图预处理（对方=直接缩放到 96；我方=去掉多色背景）
    2. 属性图标匹配（18 张参考图标，像素差；原图 + 紧裁两种口径取较优）
    3. 按属性预筛候选，再用 ResNet50 特征余弦距离排序
    4. 性别图标（♂/♀）匹配：两种卡片底色不同，额外比一路「白色字形」蒙版

参考特征只有白底一组：目标图（我方四角泛洪 / 对方只填边框底色）都先转白底，
再和「透明参考图合白底」的 2048 维特征比余弦距离。
"""
import os
import threading

import cv2
import numpy as np

from ..imutil import imread_unicode
from . import assets, feature
from .pokedb import PokeDB, RosterDB
from .pokedb import STAT_KEYS  # noqa: F401  (re-export 给上层)

TYPE_NAMES = {
    1: "normal", 2: "fighting", 3: "flying", 4: "poison",
    5: "ground", 6: "rock", 7: "bug", 8: "ghost",
    9: "steel", 10: "fire", 11: "water", 12: "grass",
    13: "electric", 14: "psychic", 15: "ice", 16: "dragon",
    17: "dark", 18: "fairy",
}

SPRITE_SIZE = 96          # 特征输入边长（与构建期参考特征一致）
_TYPE_SIZE = 32
_TYPE_THRESHOLD = 60.0
_TYPE_MIN_STD = 20.0
_TYPE_MIN_EDGES = 4.0

# 性别图标（♂/♀）：两个模板，得分太接近时不猜（返回 None = 无性别/认不准）
SEX_NAMES = ("male", "female")
_SEX_THRESHOLD = 60.0
_SEX_MARGIN = 10.0


def alpha_to_white(img):
    """RGBA → 白底 BGR。"""
    if img is None:
        return None
    if img.ndim == 3 and img.shape[2] == 4:
        alpha = img[:, :, 3:] / 255.0
        bgr = img[:, :, :3].astype(np.float32)
        white = np.ones_like(bgr) * 255
        return (bgr * alpha + white * (1 - alpha)).astype(np.uint8)
    return img


def composite_bg(img, bg_color):
    """RGBA → 合成到指定底色（BGR）。"""
    if img is None:
        return None
    bg_color = np.asarray(bg_color, dtype=np.float32)
    if img.ndim == 3 and img.shape[2] == 4:
        alpha = img[:, :, 3:] / 255.0
        bgr = img[:, :, :3].astype(np.float32)
        return (bgr * alpha + bg_color * (1 - alpha)).astype(np.uint8)
    return img


def tight_square_rgba(img):
    """按 alpha 紧裁主体，再补成正方形（保留 alpha）。

    PokePilot 的参考图四周留白，而卡片里的精灵是按主体紧裁的；
    不统一构图时 ResNet 特征会明显漂移（实测喷火龙被认成烈箭鹰）。
    """
    if img is None:
        return None
    if img.ndim != 3 or img.shape[2] != 4:
        return img
    ys, xs = np.where(img[:, :, 3] > 8)
    if len(xs) == 0:
        return img
    sub = img[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    side = max(sub.shape[0], sub.shape[1])
    out = np.zeros((side, side, 4), dtype=np.uint8)
    oy = (side - sub.shape[0]) // 2
    ox = (side - sub.shape[1]) // 2
    out[oy:oy + sub.shape[0], ox:ox + sub.shape[1]] = sub
    return out


def matte_white(img, t0=60.0, t1=140.0):
    """把单色底（对方卡片/浅色卡片）用色差抠成白底，并紧裁成方形。"""
    if img is None or img.size == 0:
        return img
    corners = [img[:5, :5], img[:5, -5:], img[-5:, :5], img[-5:, -5:]]
    bg_color = np.median(
        np.concatenate([c.reshape(-1, 3) for c in corners], axis=0), axis=0)
    dist = np.linalg.norm(img.astype(np.float32) - bg_color, axis=2)
    alpha = np.clip((dist - t0) / (t1 - t0), 0, 1)[:, :, None]
    out = img.astype(np.float32) * alpha + 255.0 * (1 - alpha)
    ys, xs = np.where(alpha[:, :, 0] > 0.4)
    if len(xs) == 0:
        return out.astype(np.uint8)
    sub = out[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    side = max(sub.shape[0], sub.shape[1])
    canvas = np.full((side, side, 3), 255.0, dtype=np.float32)
    oy = (side - sub.shape[0]) // 2
    ox = (side - sub.shape[1]) // 2
    canvas[oy:oy + sub.shape[0], ox:ox + sub.shape[1]] = sub
    return canvas.astype(np.uint8)


def has_icon(img, min_std=_TYPE_MIN_STD):
    if img is None or img.size == 0:
        return False
    channel_stds = np.std(img, axis=(0, 1))
    return float(np.mean(channel_stds)) >= min_std


def icon_bbox(img, tol=40):
    """图标在裁框里可能偏小/带卡片底色，取「非底色」主体框。"""
    if img is None or img.size == 0:
        return None
    border = np.concatenate([
        img[:3, :].reshape(-1, 3), img[-3:, :].reshape(-1, 3),
        img[:, :3].reshape(-1, 3), img[:, -3:].reshape(-1, 3),
    ]).astype(np.float32)
    bg_color = np.median(border, axis=0)
    dist = np.abs(img.astype(np.int16) - bg_color.astype(np.int16)).sum(axis=2)
    ys, xs = np.where(dist > tol * 3)
    if len(xs) == 0:
        return None
    return img[ys.min():ys.max() + 1, xs.min():xs.max() + 1]


def glyph_mask(img, threshold=190):
    """取亮白色字形并紧裁成方形蒙版（_TYPE_SIZE²，单通道）。

    性别图标是「白色 ♂/♀ + 彩色圆底」，圆底颜色随版式变（我方浅底、对方
    深底），直接比原图色差会偏大；只比字形能抹掉底色差异。
    """
    if img is None or img.size == 0:
        return None
    gray = img.astype(np.float32).min(axis=2) if img.ndim == 3 \
        else img.astype(np.float32)
    mask = ((gray > threshold) * 255).astype(np.uint8)
    ys, xs = np.where(mask > 0)
    if len(xs) == 0:
        return None
    sub = mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    side = max(sub.shape[0], sub.shape[1])
    out = np.zeros((side, side), dtype=np.uint8)
    oy = (side - sub.shape[0]) // 2
    ox = (side - sub.shape[1]) // 2
    out[oy:oy + sub.shape[0], ox:ox + sub.shape[1]] = sub
    return cv2.resize(out, (_TYPE_SIZE, _TYPE_SIZE))


def remove_bg_multi(img, bg_colors, tolerance=40):
    """去掉多种背景色（我方卡片是浅蓝/洋红双色背景）。

    注意：这是**全图颜色键控**（不看连通性）——主体身上与底色接近的浅色块
    会被一起刷白，边缘还会被 3×3 开运算削一圈。现在只作为
    `bg_removal="color"` 的兼容/兜底策略，默认走 `remove_bg_corners`。
    """
    mask_bg_total = np.zeros(img.shape[:2], dtype=np.uint8)
    for bg_color in bg_colors:
        bg = np.array(bg_color, dtype=np.uint8)
        lo = np.clip(bg.astype(int) - tolerance, 0, 255).astype(np.uint8)
        hi = np.clip(bg.astype(int) + tolerance, 0, 255).astype(np.uint8)
        mask_bg_total = cv2.bitwise_or(mask_bg_total, cv2.inRange(img, lo, hi))
    mask_fg = cv2.bitwise_not(mask_bg_total)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    mask_fg = cv2.morphologyEx(mask_fg, cv2.MORPH_OPEN, kernel)
    result = np.full_like(img, 255)
    result[mask_fg > 0] = img[mask_fg > 0]
    return result


# ---- 四角泛洪抠图（默认策略，口径固定：改动需核对调试样本与识别结果）--------
_CORNER_K = 5              # 角部取中位色的窗口边长
_CORNER_SEED_TOL = 40      # 边框像素与角落色的最大通道差：决定哪些边算背景种子
_CORNER_TOL_LOCAL = 18     # 与「邻接像素」的最大通道差：能跟底色渐变，跨不过主体描边
_CORNER_TOL_GLOBAL = 120   # 与角落色的最大通道差：防止顺着渐变滑进主体
_POCKET_AREA = 0.03        # 封闭口袋面积占比上限
_POCKET_TOL = 60           # 口袋平均色与边框采样色的最大通道差


def _corner_refs(img, k=_CORNER_K):
    """四角 k×k 中位色（每角一个），作为泛洪种子色与口袋配色的参考。"""
    h, w = img.shape[:2]
    k = max(1, min(k, (h // 2) or 1, (w // 2) or 1))
    refs = []
    for y0, x0 in ((0, 0), (0, w - k), (h - k, 0), (h - k, w - k)):
        patch = img[y0:y0 + k, x0:x0 + k].reshape(-1, 3)
        refs.append(np.median(patch, axis=0).astype(np.int16))
    return refs


def remove_bg_corners(img, bg_colors=None):
    """四角/沿边泛洪抠白底：只把「从四角、沿边连通到」的背景填白，其余原样保留。

    与 `remove_bg_multi`（全图颜色键控）的区别：
        * 判背景靠**连通性**：主体内部与底色相近的浅色块不与边框相连，不会被挖掉；
        * 种子 = 四条边上颜色接近四角落采样色的像素（精灵压在边上的像素不会成为种
          子）；再从种子出发按**邻接像素**色差（tol_local=18）生长 —— 能跟着卡片
          底色渐变走，但跨不过主体描边；最后用与角落色的全局上限（tol_global=120）
          兜底；
        * 不做形态学、不 resize、不做 alpha 混合 —— 前景像素逐位不变，不会糊。

    精灵贴边会把背景切成几块、并在主体内部留下封闭口袋；这些面积小（<3%）
    且平均色贴近边框色的口袋也一并购当背景，大面积主体受面积保护。

    Args:
        img: BGR uint8 精灵图（我方卡片 sprite 裁框）。
        bg_colors: card_layout 的多色底（可选），只用于口袋配色参考。

    Returns:
        新图（背景为白），形状与输入一致。
    """
    if img is None or img.size == 0 or img.ndim != 3:
        return img
    h, w = img.shape[:2]
    src = img.astype(np.int16)
    refs = _corner_refs(img)
    # 每个像素与「最接近的那个角落色」的最大通道差
    d_ref = np.min(np.stack([np.abs(src - r).max(axis=2) for r in refs]), axis=0)

    border = np.zeros((h, w), bool)
    border[0, :] = True
    border[-1, :] = True
    border[:, 0] = True
    border[:, -1] = True
    region = border & (d_ref <= _CORNER_SEED_TOL)
    if not region.any():                 # 角落全落在主体上：退回四个角点当种子
        region[0, 0] = region[0, -1] = True
        region[-1, 0] = region[-1, -1] = True

    # 4 邻接生长：局部色差小才并入（浮动范围，跟渐变；描边处断开）
    ok_v = np.abs(np.diff(src, axis=0)).max(axis=2) <= _CORNER_TOL_LOCAL
    ok_h = np.abs(np.diff(src, axis=1)).max(axis=2) <= _CORNER_TOL_LOCAL
    global_ok = d_ref <= _CORNER_TOL_GLOBAL
    while True:
        grown = region.copy()
        grown[1:, :] |= region[:-1, :] & ok_v
        grown[:-1, :] |= region[1:, :] & ok_v
        grown[:, 1:] |= region[:, :-1] & ok_h
        grown[:, :-1] |= region[:, 1:] & ok_h
        grown &= global_ok
        if np.array_equal(grown, region):
            break
        region = grown

    # 封闭口袋：与边框不连通、面积小且**平均色**贴近边框色的小块 —— 一并购当背景。
    # 只按面积+平均色判（逐像素判会把主体上的小高光/浅色块也吞掉，实测会更糊）。
    rest = (~region).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(rest, 4)
    total = float(h * w)
    pocket_refs = list(refs) + [np.asarray(c, dtype=np.int16)
                                for c in (bg_colors or [])]
    for i in range(1, n):
        area = int(stats[i, cv2.CC_STAT_AREA])
        if area <= 0 or area / total > _POCKET_AREA:
            continue
        comp = labels == i
        mean = src[comp].mean(axis=0)
        if min(float(np.abs(mean - r).max()) for r in pocket_refs) <= _POCKET_TOL:
            region |= comp

    out = img.copy()
    out[region] = 255
    return out


def crop_main_subject(img, bg_color, scale=1.0, tolerance=40):
    """单色背景里找主体并做方形裁剪（PokePilot 原逻辑，保留兜底）。"""
    lo = np.clip(bg_color.astype(int) - tolerance, 0, 255).astype(np.uint8)
    hi = np.clip(bg_color.astype(int) + tolerance, 0, 255).astype(np.uint8)
    nonbg = cv2.bitwise_not(cv2.inRange(img, lo, hi))
    n, _, stats, _ = cv2.connectedComponentsWithStats(nonbg, 8)
    if n <= 1:
        return img
    areas = sorted(((stats[i, cv2.CC_STAT_AREA], i) for i in range(1, n)),
                   reverse=True)
    x, y, w, h = (int(v) for v in stats[areas[0][1], :4])
    if w < 10 or h < 10:
        return img
    side = min(int(max(w, h) * scale), img.shape[0], img.shape[1])
    cx, cy = x + w // 2, y + h // 2
    x0 = max(0, cx - side // 2)
    y0 = max(0, cy - side // 2)
    x0 = min(x0, img.shape[1] - side)
    y0 = min(y0, img.shape[0] - side)
    return img[y0:y0 + side, x0:x0 + side]


def sample_bg_color(img, k=5):
    """取四角 k×k 的中位色，作为卡片单色底估计（PokePilot 口径）。"""
    if img is None or img.size == 0:
        return np.zeros(3, dtype=np.float32)
    h, w = img.shape[:2]
    k = max(1, min(int(k), (h // 2) or 1, (w // 2) or 1))
    corners = [img[:k, :k], img[:k, -k:], img[-k:, :k], img[-k:, -k:]]
    return np.median(
        np.concatenate([c.reshape(-1, 3) for c in corners], axis=0), axis=0)


def to_white_sprite(sprite, bg_color=None, crop="tight", scale=1.0,
                    crop_tolerance=40, fill_tolerance=50):
    """对方卡片精灵 → 白底（PokePilot `bg_removal="auto"` 口径）。

    1) 四角取卡片底色（洋红）
    2) crop="tight": crop_main_subject 以主体为基准紧裁成方形（边长 max(w,h)），
       后续 resize(96) 不会拉伸变形；"none": 保留原裁框构图
    3) fill_bg_white 只把**与边框相连**的背景色填白 —— 身体上同色部位被主体
       包围、不与边框相连，不会被误填（这是 PokePilot 相对软 alpha 抠图的关键）

    与 `matte_white` 的区别：不做 alpha 渐变、不补白画布，边缘可能残留一圈
    抗锯齿过渡色，但构图与参考库更接近。
    """
    if sprite is None or sprite.size == 0:
        return sprite
    if bg_color is None:
        bg_color = sample_bg_color(sprite)
    out = sprite
    if crop == "tight":
        out = crop_main_subject(out, bg_color, scale=scale,
                                tolerance=crop_tolerance)
    return fill_bg_white(out, bg_color, tolerance=fill_tolerance)


def fill_bg_white(img, bg_color, tolerance=50):
    """只把与边框相连的背景色填白（保留给旧代码/调试）。"""
    lo = np.clip(bg_color.astype(int) - tolerance, 0, 255).astype(np.uint8)
    hi = np.clip(bg_color.astype(int) + tolerance, 0, 255).astype(np.uint8)
    mask_bg = cv2.inRange(img, lo, hi)
    n, labels, _, _ = cv2.connectedComponentsWithStats(mask_bg, 8)
    if n <= 1:
        return img
    border_labels = set(np.unique(np.concatenate([
        labels[0, :], labels[-1, :], labels[:, 0], labels[:, -1],
    ])).tolist())
    border_labels.discard(0)
    if not border_labels:
        return img
    out = img.copy()
    for lbl in border_labels:
        out[labels == lbl] = 255
    return out


class Variant:
    __slots__ = ("slug", "id", "name", "types", "form", "sprite_filename",
                 "sprite_shiny_filename")

    def __init__(self, data):
        self.slug = data.get("slug", "")
        self.id = data.get("id", 0)
        self.name = data.get("name", "")
        self.types = data.get("types") or []
        self.form = data.get("form") or ""
        self.sprite_filename = data.get("sprite")
        self.sprite_shiny_filename = data.get("sprite_shiny")

    @property
    def is_mega(self):
        return "mega" in self.form.lower()


class PokemonDetector:
    def __init__(self, bank=None, db=None):
        self.db = db or PokeDB()
        self.bank = bank or feature.get_feature_bank()
        self._type_refs = None
        self._sex_refs = None
        self._sex_glyph_refs = None
        self._variants = None

    # ---- 资源 ------------------------------------------------------------
    @property
    def type_refs(self):
        if self._type_refs is None:
            self._type_refs = self._load_type_refs()
        return self._type_refs

    @property
    def sex_refs(self):
        if self._sex_refs is None:
            self._sex_refs = self._load_sex_refs()
        return self._sex_refs

    @property
    def sex_glyph_refs(self):
        """性别图标的「白色字形」参考（底色无关的比对口径）。"""
        if self._sex_glyph_refs is None:
            refs = {}
            for key, ref in self.sex_refs.items():
                mask = glyph_mask(ref)
                if mask is not None:
                    refs[key] = mask
            self._sex_glyph_refs = refs
        return self._sex_glyph_refs

    def _load_type_refs(self):
        refs = {}
        for tid in TYPE_NAMES:
            path = assets.resource_path("type_icons", "%d.png" % tid)
            if not os.path.exists(path):
                continue
            img = imread_unicode(path)
            if img is not None:
                refs[tid] = cv2.resize(img, (_TYPE_SIZE, _TYPE_SIZE))
        return refs

    def _load_sex_refs(self):
        refs = {}
        for key in SEX_NAMES:
            path = assets.resource_path("sex_icons", "%s.png" % key)
            if not os.path.exists(path):
                continue
            img = imread_unicode(path)
            if img is not None:
                refs[key] = cv2.resize(img, (_TYPE_SIZE, _TYPE_SIZE))
        return refs

    @property
    def variants(self):
        """非 mega 的识别变体（与参考特征库取交集）。"""
        if self._variants is None:
            out = {}
            known = set(self.bank.slugs)
            for data in RosterDB().get_all():
                v = Variant(data)
                if v.is_mega or v.slug not in known:
                    continue
                out[v.slug] = v
            self._variants = out
        return self._variants

    # ---- 匹配 ------------------------------------------------------------
    def match_type(self, icon):
        if icon is None or icon.size == 0 or not self.type_refs:
            return None
        if not has_icon(icon):
            return None
        gray = cv2.cvtColor(icon, cv2.COLOR_BGR2GRAY)
        if cv2.Canny(gray, 60, 160).mean() < _TYPE_MIN_EDGES:
            return None

        variants = [cv2.resize(icon, (_TYPE_SIZE, _TYPE_SIZE))]
        tight = icon_bbox(icon)
        if tight is not None and tight.size:
            resized = cv2.resize(tight, (_TYPE_SIZE, _TYPE_SIZE))
            if resized.shape == variants[0].shape:
                variants.append(resized)

        best_id, best_score = None, float("inf")
        for tid, ref in self.type_refs.items():
            diff = min(float(cv2.absdiff(v, ref).mean()) for v in variants)
            if diff < best_score:
                best_score, best_id = diff, tid
        return best_id if best_score < _TYPE_THRESHOLD else None

    def match_gender(self, icon):
        """性别图标 → 'male' / 'female' / None（空框＝无性别、两个模板太像＝不猜）。"""
        if icon is None or icon.size == 0 or not self.sex_refs:
            return None
        if not has_icon(icon):
            return None
        gray = cv2.cvtColor(icon, cv2.COLOR_BGR2GRAY)
        if cv2.Canny(gray, 60, 160).mean() < _TYPE_MIN_EDGES:
            return None

        variants = [cv2.resize(icon, (_TYPE_SIZE, _TYPE_SIZE))]
        tight = icon_bbox(icon)
        if tight is not None and tight.size:
            resized = cv2.resize(tight, (_TYPE_SIZE, _TYPE_SIZE))
            if resized.shape == variants[0].shape:
                variants.append(resized)

        # 第三口径：只比白色字形（对方卡片底色与我方不同，纯色差会判不出）
        glyph = glyph_mask(icon)
        scores = []
        for key, ref in self.sex_refs.items():
            best = min(float(cv2.absdiff(v, ref).mean()) for v in variants)
            gref = self.sex_glyph_refs.get(key)
            if glyph is not None and gref is not None:
                best = min(best, float(cv2.absdiff(glyph, gref).mean()))
            scores.append((best, key))
        scores.sort()
        best_score, best_key = scores[0]
        if best_score >= _SEX_THRESHOLD:
            return None
        if len(scores) > 1 and scores[1][0] - best_score < _SEX_MARGIN:
            return None
        return best_key

    def _candidates(self, types_found):
        """属性筛选：先精确匹配（顺序无关），再退化成「包含」。"""
        if not types_found:
            return None
        wanted = {t.lower() for t in types_found}
        variant_types = {s: {t.lower() for t in v.types}
                         for s, v in self.variants.items()}
        exact = [s for s, ts in variant_types.items() if ts == wanted]
        if exact:
            return exact
        superset = [s for s, ts in variant_types.items() if wanted <= ts]
        return superset or None

    def detect(self, sprite, type1_img=None, type2_img=None,
               bg_removal="none", bg_colors=None, dump=None, slot=1):
        """识别一只宝可梦，返回 PokePilot 同构 dict。

        bg_removal:
            "none"   不做处理（对方卡片：抠底已在 opponent 里做完）
            "corners" 四角泛洪：只把与边框连通的背景填白（我方卡片，默认）
            "color"/"multi" 全图颜色键控去多色底（旧口径，兼容/兜底）
            "white"   色差抠白底（兜底）

        dump: DebugDump 实例（可为 None）。去背景后的图会存为
              cardNN_sprite_white.png —— 那才是送进 ResNet 的真实输入。
        """
        sprite_clean = sprite

        if bg_removal == "corners":
            sprite_clean = remove_bg_corners(sprite, bg_colors)
        elif bg_removal in ("multi", "color") and bg_colors:
            sprite_clean = remove_bg_multi(sprite, bg_colors, tolerance=40)
        elif bg_removal == "white":
            sprite_clean = matte_white(sprite)

        if dump is not None:
            dump.icon(slot, "sprite_white", sprite_clean)

        tid1 = self.match_type(type1_img)
        tid2 = self.match_type(type2_img)
        types_found = [TYPE_NAMES[t] for t in (tid1, tid2) if t]

        if len(types_found) == 2 and types_found[0] == types_found[1]:
            types_found = types_found[:1]
        allowed = self._candidates(types_found)

        if sprite_clean is None or sprite_clean.size == 0:
            return self._unknown(0)

        small = cv2.resize(sprite_clean, (SPRITE_SIZE, SPRITE_SIZE))
        feat = feature.get_model().extract(small)
        slug, score, is_shiny = self.bank.best_match(feat, allowed)

        variant = self.variants.get(slug)
        if variant is None:
            info = self.db.get_pokemon(slug) or {}
            return {
                "id": None, "name": slug, "slug": slug,
                "sprite_key": None,
                "types": [t.lower() for t in (info.get("types") or [])],
                "score": float(round(score, 4)),
                "candidates_searched": len(allowed) if allowed else len(self.bank),
                "is_shiny": is_shiny,
            }

        sprite_filename = variant.sprite_shiny_filename if is_shiny \
            else variant.sprite_filename
        sprite_key = None
        if sprite_filename:
            folder = "champions_shiny" if is_shiny else "champions"
            sprite_key = "sprites/%s/%s" % (folder, sprite_filename)

        return {
            "id": variant.id,
            "name": variant.name,
            "slug": variant.slug,
            "sprite_key": sprite_key,
            "types": [t.lower() for t in variant.types],
            "score": float(round(score, 4)),
            "candidates_searched": len(allowed) if allowed else len(self.bank),
            "is_shiny": is_shiny,
        }

    @staticmethod
    def _unknown(score=0.0):
        return {"id": None, "name": "unknown", "slug": "unknown",
                "sprite_key": None, "types": [], "score": float(score),
                "candidates_searched": 0, "is_shiny": False}

    # ---- 查询（UI/调试用） ----------------------------------------------
    def get_detect_card_by_slug(self, slug):
        v = self.variants.get(slug)
        if v is None:
            return None
        sprite = v.sprite_filename
        return {
            "id": v.id, "name": v.name, "slug": v.slug,
            "sprite_key": ("sprites/champions/%s" % sprite) if sprite else None,
            "types": [t.lower() for t in v.types],
            "score": 0.0, "candidates_searched": 0, "is_shiny": False,
        }

    def get_variants_by_name(self, name):
        target = (name or "").strip().lower()
        if not target:
            return []
        ids = {v.id for v in self.variants.values()
               if v.name.lower() == target or str(v.slug).lower() == target}
        return [v for v in self.variants.values() if v.id in ids]


_detector = None
_det_lock = threading.Lock()


def get_detector():
    global _detector
    if _detector is None:
        with _det_lock:
            if _detector is None:
                _detector = PokemonDetector()
    return _detector


def reset_detector():
    """切换资源目录 / 重建构建产物后调用。"""
    global _detector
    with _det_lock:
        _detector = None
    feature._bank = None
