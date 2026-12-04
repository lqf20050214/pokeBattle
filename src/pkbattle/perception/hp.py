"""
battle_state.py — 战斗画面状态读取(血量 + 站场宝可梦)

适配宝可梦冠军(Pokémon Champions)2v2 双打界面:
    右上  -> 对方两个状态框(名字 / 性别 / HP条 / 百分比)
    左下  -> 我方两个状态框(名字 / 性别 / HP条 / 当前/最大)

核心特性
--------
1. HP 条**颜色自动检测**, 不需要手工标定(绿条在画面里极显著)
2. 名字 / 数字 OCR: 名字直接给出物种; 数字按格式约束解析, 修正 "194/194" 被读成 "1947194"
3. 血量双通道交叉校验: 颜色条比例  vs  数字文本, 不一致立刻报警
4. 站场宝可梦: 名字 OCR 为主 + 状态框立绘模板匹配为辅(可自动建库)
"""

import os
import re
import json
import hashlib

import numpy as np
import cv2

from pkbattle.perception.ocr import OnnxRec, text_mask, find_text_lines, GlyphAtlas


# --------------------------------------------------------------------------
# HP 条自动检测
# --------------------------------------------------------------------------
# HP 条的**填充色随血量变化**(实测):
#   100% 绿   BGR(55,225,75)   HSV(57,193,225)   V中位=228
#   28%  橙   BGR(12,177,255)  HSV(20,240,255)   V中位=253
#   空槽 深灰 BGR(70,58,63)    HSV(133, 50, 70)   S=50  -> 排除
#   紫框/白字  HSV(125,43,250) / (127,29,255)     S<120 -> 排除
#
# 判据: S>=120 且 V>=205 且 H<=70
#   V>=205 是关键 —— 场景里的橙色装饰 V 只有 174, 会被排除
#   高度 36 是 HP 条的固定 UI 尺寸, 紫框高光边只有 15~20 高
HP_FILL = dict(s_min=120, v_min=205, h_max=70)
# 空槽: 低饱和 + 中低亮度
HP_EMPTY = dict(s_max=110, v_min=28, v_max=115)


def hp_fill_mask(bgr, **kw):
    """HP 填充色掩码(绿/黄/橙/红都算)。"""
    p = dict(HP_FILL)
    p.update(kw)
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    h = hsv[:, :, 0]; s = hsv[:, :, 1]; v = hsv[:, :, 2]
    return ((s >= p["s_min"]) & (v >= p["v_min"]) & (h <= p["h_max"])).astype(np.uint8) * 255


def hp_empty_mask(bgr, **kw):
    """空槽掩码(低饱和的暗色轨道)。"""
    p = dict(HP_EMPTY)
    p.update(kw)
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    s = hsv[:, :, 1]; v = hsv[:, :, 2]
    return ((s <= p["s_max"]) & (v >= p["v_min"]) & (v <= p["v_max"])).astype(np.uint8) * 255


def detect_hp_bars(frame, min_w=60, min_h=28, max_h=46, min_fill=0.4,
                   min_aspect=1.8, ds=2, **kw):
    """在整帧里自动找出所有 HP 条, 返回 [(x, y, w, h), ...] (按 y 再 x 排序)。

    高度约束 28~46 是关键: HP 条的 UI 高度固定为 36px,
    而紫框高光边只有 15~20px, 场景橙色装饰虽然颜色像但 V 偏低(174 < 205)。

    流程:
        1) **步进采样**(frame[::ds,::ds], 免去 resize 开销)做粗检 -> 快
        2) 全分辨率精修每条带的左右/上下边界 -> 准

    返回包围盒是**填充区**(不是整条轨道), 轨道几何见 `hp_bar_geometry`。
    """
    H, W = frame.shape[:2]
    small = frame[::ds, ::ds]
    m = hp_fill_mask(small, **kw)
    rowcnt = (m > 0).sum(axis=1)
    cand = rowcnt > (min_w // ds * 0.4)
    bands, st = [], None
    for i, c in enumerate(cand):
        if c and st is None:
            st = i
        elif not c and st is not None:
            bands.append((st, i)); st = None
    if st is not None:
        bands.append((st, len(cand)))

    out = []
    for a, b in bands:
        if (b - a) * ds > max_h:
            continue
        strip = m[a:b]
        n, lab, stt, _ = cv2.connectedComponentsWithStats(strip, 8)
        for i in range(1, n):
            x, y, w, h, area = stt[i]
            if w * ds < min_w or not (min_h <= h * ds <= max_h):
                continue
            if area / float(w * h) < min_fill:
                continue
            if w / float(max(h, 1)) < min_aspect:
                continue
            # ---- 全分辨率精修 ----
            x0 = max(0, (x * ds) - 6); x1 = min(W, (x + w) * ds + 6)
            y0 = max(0, (a + y) * ds - 6); y1 = min(H, (a + y + h) * ds + 6)
            fm = hp_fill_mask(frame[y0:y1, x0:x1], **kw)
            colcnt = (fm > 0).sum(axis=0)
            cols = np.nonzero(colcnt > 0)[0]
            rowcnt2 = (fm > 0).sum(axis=1)
            rows = np.nonzero(rowcnt2 > 0)[0]
            if len(cols) == 0 or len(rows) == 0:
                continue
            fx0, fx1 = x0 + int(cols[0]), x0 + int(cols[-1]) + 1
            fy0, fy1 = y0 + int(rows[0]), y0 + int(rows[-1]) + 1
            out.append((fx0, fy0, fx1 - fx0, fy1 - fy0))
    out.sort(key=lambda b: (b[1], b[0]))
    return out


def hp_bar_ratio(bar_img, ref_area=None, **kw):
    """从 HP 条像素算血量比例。

    ⚠️ 条是**平行四边形**(两端斜切), 所以不能用"最右填充列"——
       必须用**面积法**: 填充面积 / (条高 × 等效总宽)。

    Args:
        bar_img:    HP 条所在区域的图像(应包含填充 + 空槽)
        ref_area:   满血时的填充面积参考值(px)。给 None 则返回填充面积本身。
    Returns:
        比例 0~1 (ref_area 给了) 或 填充面积 px
    """
    if bar_img is None or bar_img.size == 0:
        return 0.0
    fill = hp_fill_mask(bar_img, **kw)
    area = int((fill > 0).sum())
    if ref_area:
        return max(0.0, min(1.0, area / float(ref_area)))
    return float(area)


def hp_bar_geometry(frame, bar, max_track=400, **kw):
    """求 HP 条的完整几何: 填充区 + 右侧空槽 -> 整条轨道。

    ⚠️ 两个必须注意的点:
       1) 水平方向必须**从条的左边缘 x 开始裁剪**。否则场景里其它橙色元素
          (特效/装饰)会被算进填充列, 实测导致坐标算出 3323 > 图宽 2796。
       2) 扫描空槽时**必须限定在条自身的行范围内**, 否则会扫到背景把轨道算长
          (实测会算成 408, 正确值是 282)。

    Returns: dict(fill_area, fill_w, fill_left, fill_right,
                  track_right, track_w, level)
    """
    x, y, w, h = bar
    H, W = frame.shape[:2]
    y0, y1 = max(0, y), min(H, y + h)
    x1 = min(W, x + w + max_track)
    band = frame[y0:y1, x:x1]
    if band.size == 0:
        return {"fill_area": 0, "fill_w": 0, "fill_left": x, "fill_right": x,
                "track_right": x, "track_w": 0, "level": "unknown"}
    fill = hp_fill_mask(band, **kw)
    empty = hp_empty_mask(band, **kw)
    fcols = (fill > 0).sum(axis=0)
    ecols = (empty > 0).sum(axis=0)
    bh = band.shape[0]

    # --- 填充区: 只认 [0, w) (detect_hp_bars 已经精修过这个包围盒) ---
    fc = fcols[:w]
    cols = np.nonzero(fc > 0)[0]
    if len(cols) == 0:
        return {"fill_area": 0, "fill_w": 0, "fill_left": x, "fill_right": x,
                "track_right": x, "track_w": 0, "level": "unknown"}
    fill_left = x + int(cols[0])
    fill_right = x + int(cols[-1])
    area = int(fc.sum())

    # --- 空槽: 从填充右缘+1 向右找连续的低饱和暗色列 ---
    need = max(2, int(bh * 0.4))
    track_right = fill_right
    i = int(cols[-1]) + 1
    lim = min(len(ecols), i + max_track)
    while i < lim and ecols[i] >= need:
        track_right = x + i
        i += 1
    track_w = max(w, track_right - fill_left + 1)

    # --- 比例估算 ---
    # 条是平行四边形(两端斜切), 各估算器实测误差:
    #              满血条(绿->黄白渐变, 上下有暗边)   未满条(纯橙, 无暗边)
    #   面积法        -23% ~ -33%                      -1.2% ~ -1.4%
    #   最右列法      0%                               +3.0% ~ +3.5%
    #   中行跨度      -4.3% ~ -6.7%                    -1.2% ~ -1.4%
    # => 混合: 填充已到轨道右端 -> 判 1.0(精确); 否则用中行跨度(几何正确)
    mid = bh // 2
    midrow = np.nonzero(fill[mid, :w] > 0)[0]
    mid_span = int(midrow[-1] - midrow[0] + 1) if len(midrow) else 0
    full = (fill_right >= track_right - 3)
    if full:
        ratio = 1.0
    else:
        ratio = max(0.0, min(1.0, mid_span / float(max(track_w, 1))))

    return {"fill_area": area, "fill_w": int(cols[-1] - cols[0] + 1),
            "fill_left": fill_left, "fill_right": fill_right,
            "track_right": track_right, "track_w": track_w,
            "mid_span": mid_span, "full": full, "ratio": ratio,
            "level": hp_level_from_color(band[:, :w])}


def hp_level_from_color(bar_img):
    """判断血量档位: green / yellow / orange / red / unknown。"""
    if bar_img is None or bar_img.size == 0:
        return "unknown"
    hsv = cv2.cvtColor(bar_img, cv2.COLOR_BGR2HSV)
    h = hsv[:, :, 0]; s = hsv[:, :, 1]; v = hsv[:, :, 2]
    m = (s >= 120) & (v >= 150) & (h <= 70)
    if m.sum() < 20:
        return "unknown"
    hh = float(np.median(h[m]))
    if hh >= 40:
        return "green"
    if hh >= 15:
        return "orange"
    if hh >= 5:
        return "red"
    return "red"


# --------------------------------------------------------------------------
# 数字解析(带格式约束)
# --------------------------------------------------------------------------
def parse_hp_value(text, kind="auto"):
    """解析 HP 文本。

    kind:
        'pct'     -> "100%"       -> 100
        'cur_max' -> "194/194"    -> (194, 194)
        'auto'    -> 自行判断
    """
    t = (text or "").strip()
    if kind == "pct":
        m = re.search(r"(\d+)", t)
        return int(m.group(1)) if m else None
    if kind == "cur_max":
        return _split_cur_max(t)
    if "/" in t:
        return _split_cur_max(t)
    m = re.search(r"(\d+)\s*%", t)
    if m:
        return int(m.group(1))
    return _split_cur_max(t)


def _split_cur_max(t):
    """把 "1947194" / "194/194" 解析成 (194, 194)。

    OCR 常把 "/" 认成 "7"。利用**格式约束**: cur/max 里分隔符必在正中间,
    两侧必须都是数字。逐位置尝试, 取唯一合法解。
    """
    t = (t or "").strip()
    if "/" in t:
        a, b = t.split("/", 1)
        ma, mb = re.search(r"\d+", a), re.search(r"\d+", b)
        if ma and mb:
            return int(ma.group()), int(mb.group())
        return None
    digits = re.sub(r"\D", "", t)
    if len(digits) < 3:
        return None
    # 尝试每个位置作为分隔符
    cands = []
    for p in range(1, len(t)):
        if not t[p - 1].isdigit() or not t[p + 1:].isdigit():
            continue
        left, right = t[:p], t[p + 1:]
        if not left.isdigit() or not right.isdigit():
            continue
        cands.append((int(left), int(right)))
    if len(cands) == 1:
        return cands[0]
    if len(cands) > 1:
        # 优先"两段长度相近且左右对称"的
        best = max(cands, key=lambda c: -abs(len(str(c[0])) - len(str(c[1]))))
        return best
    # 兜底: 按位数对半
    k = len(digits) // 2
    if len(digits) % 2 == 0 and k >= 1:
        return int(digits[:k]), int(digits[k:])
    return None


# --------------------------------------------------------------------------
# 状态框读取
# --------------------------------------------------------------------------
class StatusBox:
    """单个宝可梦状态框的读数结果。"""

    def __init__(self, side, index, bar):
        self.side = side            # 'foe' | 'self'
        self.index = index
        self.bar = bar              # (x, y, w, h) HP 条
        self.name = None
        self.hp_text = None
        self.hp_value = None        # 数字(%) 或 (cur, max)
        self.hp_ratio = 0.0         # 颜色条算出的比例
        self.hp_fill_px = 0.0       # 填充面积 px
        self.bar_ref_width = None   # 满血参考(填充面积)
        self.hp_level = "unknown"   # green/orange/red
        self.hp_geometry = None

    def as_dict(self):
        return {
            "side": self.side, "index": self.index,
            "name": self.name, "hp_text": self.hp_text,
            "hp_value": self.hp_value, "hp_ratio": round(self.hp_ratio, 4),
            "hp_fill_px": self.hp_fill_px, "bar_ref_width": self.bar_ref_width,
            "hp_level": self.hp_level, "conflict": self.conflict,
        }

    def __repr__(self):
        return f"<{self.side}{self.index} {self.name} hp={self.hp_value} ratio={self.hp_ratio:.2f}>"


class BattleStateReader:
    """读取整个战斗画面的双方状态。

    Args:
        rec:        OnnxRec 实例(用于 OCR); 传 True 自动加载
        atlas:      GlyphAtlas(可选, 加速)
        foe_side:   'top' | 'bottom' —— 对方状态框在哪一侧
        self_side:  'bottom' | 'top'
        name_dy:    名字相对 HP 条的纵向偏移(默认 -80)
        num_dy:     数字相对 HP 条的纵向偏移(默认 -15)
    """

    def __init__(self, rec=True, atlas=None, foe_side="top", self_side="bottom",
                 name_dy=-80, name_dx=-30, name_dw=0.72, num_dy=-15, num_dx=0.22,
                 num_dw=1.0, num_dh=88, hp_color=None, ref_width=None):
        self.rec = OnnxRec() if rec is True else rec
        self.atlas = GlyphAtlas.load(atlas) if isinstance(atlas, str) else atlas
        self.foe_side = foe_side
        self.self_side = self_side
        self.name_dy, self.name_dx, self.name_dw = name_dy, name_dx, name_dw
        self.num_dy, self.num_dx, self.num_dw, self.num_dh = num_dy, num_dx, num_dw, num_dh
        self.hp_color = hp_color or {}
        # 满血参考宽度: None = 自动学习(取历史最大值); 也可手动指定
        self.ref_width = ref_width or {}
        self._auto_ref = {}
        self._cache = {}

    # ---- 区域推导 -------------------------------------------------------
    # ⚠️ 所有 ROI 都必须基于**轨道宽度 track_w**, 不能用填充宽度 ——
    #    掉血时填充区可能只有 88px, 而轨道恒为 282px, 数字/名字都在轨道范围内。
    def _name_roi(self, track):
        x, y, w = track["left"], track["y"], track["w"]
        return (x + self.name_dx, y + self.name_dy, int(w * self.name_dw), 50)

    def _num_roi(self, track):
        x, y, w = track["left"], track["y"], track["w"]
        return (x + int(w * self.num_dx), y + self.num_dy,
                int(w * self.num_dw), self.num_dh)

    def _portrait_roi(self, track):
        """立绘在名字左侧。"""
        nx, ny, nw, nh = self._name_roi(track)
        return (nx - 135, ny - 5, 80, max(40, track["y"] + track["h"] - ny + 10))

    # ---- OCR 小工具 -----------------------------------------------------
    def _ocr_region(self, frame, roi, cache_key=None):
        """在 ROI 里找一行白字并识别。

        带缓存: 掩码没变就直接复用上次结果(HP 数字/名字都是低频变化)。
        """
        x, y, w, h = roi
        H, W = frame.shape[:2]
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(W, x + w), min(H, y + h)
        if x1 - x0 < 4 or y1 - y0 < 4:
            return None, 0.0
        reg = frame[y0:y1, x0:x1]
        m = text_mask(reg, v_min=175, s_max=90)
        lines = find_text_lines(m)
        if not lines:
            return None, 0.0
        a, b, c, d = lines[0]
        li = reg[a:b, c:d]
        lm = m[a:b, c:d]

        if cache_key is not None:
            key = (cache_key, hashlib.md5(np.ascontiguousarray(lm)).hexdigest())
            if key in self._cache:
                return self._cache[key]
            val = self._recognize_text(li)
            self._cache[key] = val
            if len(self._cache) > 256:
                self._cache.clear()
            return val
        return self._recognize_text(li)

    def _recognize_text(self, li):
        if self.atlas is not None and len(self.atlas):
            txt, score = self.atlas.match(li)
            if score >= 0.75:
                return txt, score
        if self.rec is None:
            return None, 0.0
        txt, conf = self.rec(li)
        return txt, conf

    # ---- 主入口 ---------------------------------------------------------
    def read(self, frame, force=False):
        """返回 {'foe': [StatusBox...], 'self': [StatusBox...] }"""
        bars = detect_hp_bars(frame, **self.hp_color)
        H = frame.shape[0]
        groups = {"top": [], "bottom": []}
        for b in bars:
            groups["top" if b[1] < H * 0.45 else "bottom"].append(b)

        out = {"foe": [], "self": []}
        for side, key in ((self.foe_side, "foe"), (self.self_side, "self")):
            for i, bar in enumerate(groups[side]):
                sb = StatusBox(key, i, bar)
                # 先算轨道几何, 后面所有 ROI 都基于轨道
                geo = hp_bar_geometry(frame, bar, **self.hp_color)
                track = {"left": geo["fill_left"], "y": bar[1],
                         "w": geo["track_w"], "h": bar[3]}
                sb.hp_geometry = geo

                nroi = self._name_roi(track)
                name, nconf = self._ocr_region(frame, nroi, cache_key=(key, i, "name"))
                sb.name = name
                sb._name_conf = nconf
                sb._name_roi = nroi

                nroi2 = self._num_roi(track)
                hptext, hconf = self._ocr_region(frame, nroi2, cache_key=(key, i, "num"))
                sb.hp_text = hptext

                # 血量比例: 自归一化(基于轨道几何), 不用历史参考值
                # -> 跨对战/换宝可梦都不会串味
                sb.hp_fill_px = geo["fill_area"]
                sb.hp_ratio = geo["ratio"]
                sb.bar_ref_width = geo["track_w"]
                sb.hp_level = geo["level"]

                # 格式: 对方显示百分比, 我方显示 当前/最大
                if key == "foe":
                    sb.hp_value = parse_hp_value(hptext, "pct")
                else:
                    sb.hp_value = parse_hp_value(hptext, "cur_max")

                # 交叉校验
                sb.conflict = self._conflict(sb)
                out[key].append(sb)
        return out

    def _conflict(self, sb):
        """颜色条比例 vs 数字文本, 不一致说明 OCR 或标定有问题。"""
        if sb.hp_value is None or sb.hp_ratio <= 0:
            return False
        if isinstance(sb.hp_value, tuple):
            cur, mx = sb.hp_value
            if mx <= 0:
                return False
            num_ratio = cur / float(mx)
        else:
            num_ratio = sb.hp_value / 100.0
        return abs(num_ratio - sb.hp_ratio) > 0.12

    # ---- 立绘(站场宝可梦) -----------------------------------------------
    def read_portrait(self, frame, box):
        """裁出状态框立绘(静态像素画, 可用于模板匹配/建库)。"""
        roi = self._portrait_roi(box.hp_geometry and
                                  {"left": box.hp_geometry["fill_left"], "y": box.bar[1],
                                   "w": box.hp_geometry["track_w"], "h": box.bar[3]})
        x, y, w, h = roi
        H, W = frame.shape[:2]
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(W, x + w), min(H, y + h)
        if x1 - x0 < 4 or y1 - y0 < 4:
            return None
        return frame[y0:y1, x0:x1]


class IconLibrary:
    """状态框立绘模板库: 用名字 OCR 的结果自动标注, 累积成 species -> 立绘模板。

    用法:
        lib = IconLibrary("icons")
        for box in state['self']:
            img = reader.read_portrait(frame, box)
            lib.add(box.name, img)          # 冷启动, 自动建库
        lib.save()
        # 之后
        lib.match(img)  -> species 名
    """

    def __init__(self, path=None):
        self.path = path
        self.templates = {}          # species -> [(gray_small, ...)]

    def add(self, species, portrait, size=(32, 32)):
        if portrait is None or not species:
            return False
        g = cv2.cvtColor(portrait, cv2.COLOR_BGR2GRAY) if portrait.ndim == 3 else portrait
        g = cv2.resize(g, size, interpolation=cv2.INTER_AREA).astype(np.float32)
        g = (g - g.mean()) / (g.std() + 1e-6)          # 归一化, 抗亮度
        self.templates.setdefault(species, []).append(g)
        return True

    def save(self, path=None):
        path = path or self.path
        if not path:
            return
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        data = {}
        for sp, arrs in self.templates.items():
            data[sp] = [a.astype(np.float16).tolist() for a in arrs]
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)

    @classmethod
    def load(cls, path):
        lib = cls(path)
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        for sp, arrs in data.items():
            lib.templates[sp] = [np.array(a, np.float32) for a in arrs]
        return lib

    def match(self, portrait, size=(32, 32), topk=1):
        if portrait is None or not self.templates:
            return None
        g = cv2.cvtColor(portrait, cv2.COLOR_BGR2GRAY) if portrait.ndim == 3 else portrait
        g = cv2.resize(g, size, interpolation=cv2.INTER_AREA).astype(np.float32)
        g = (g - g.mean()) / (g.std() + 1e-6)
        g = g.ravel()
        best = []
        for sp, arrs in self.templates.items():
            s = max(float(np.dot(g, a.ravel()) / (np.linalg.norm(g) * np.linalg.norm(a) + 1e-6))
                    for a in arrs)
            best.append((s, sp))
        best.sort(reverse=True)
        return best[:topk]
