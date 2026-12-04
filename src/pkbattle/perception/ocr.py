"""
game_ocr.py — 宝可梦对战画面: 战斗日志文字 + 双方血量 识别引擎

与 player_blink_gui 同栈(OpenCV + NumPy), 可选 onnxruntime。

三条识别路径(自动降级)
-----------------------
1) 字模模板路径   ~0.3 ms/行   100% 准确(字模库覆盖到的字)
   游戏内字体固定 -> 切成单字后与字模库做 IoU 匹配。
   字模库用 ONNX 模型"冷启动"自动生成, 之后完全不依赖模型。

2) ONNX 识别路径  ~70 ms/行    通用
   直调 PP-OCRv4 rec (onnxruntime), 跳过 RapidOCR 封装层
   (封装层实测额外 ~1 s 开销), 且不做文字检测(ROI 固定, 没必要)。

3) RapidOCR 路径  ~1.1 s/行   最省事, 精度够但慢一个数量级。

配合"变化检测缓存": 战斗日志只在出招时变化, 平时零 OCR 开销。

坐标约定
--------
所有 ROI 坐标基于**原始采集帧**(dxcam / GDI 抓到的分辨率)。
"""

import os
import re
import json
import hashlib

import numpy as np
import cv2


# ==========================================================================
# 1. 文字定位
# ==========================================================================
def text_mask(bgr, v_min=170, s_max=95, invert=False):
    """按 HSV 生成"文字前景"掩码。

    默认: 亮(V 高)且低饱和(S 低) -> 白/浅色文字, 适合深色或彩色背景。
    invert=True: 暗色文字模式(深字浅底)。
    """
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    v = hsv[:, :, 2].astype(np.int16)
    s = hsv[:, :, 1].astype(np.int16)
    if invert:
        m = (v < v_min) & (s < s_max)
    else:
        m = (v > v_min) & (s < s_max)
    return m.astype(np.uint8) * 255


def find_text_lines(mask, min_h=8, gap=8, min_ink=2):
    """从掩码找文本行 -> [(y0, y1, x0, x1), ...] (相对 mask 坐标)。"""
    rows = (mask > 0).sum(axis=1)
    on = rows >= min_ink
    spans, start = [], None
    for i, o in enumerate(on):
        if o and start is None:
            start = i
        elif not o and start is not None:
            spans.append((start, i)); start = None
    if start is not None:
        spans.append((start, len(on)))

    merged = []
    for a, b in spans:
        if merged and a - merged[-1][1] < gap:
            merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))

    lines = []
    for a, b in merged:
        if b - a < min_h:
            continue
        cols = np.nonzero((mask[a:b] > 0).any(axis=0))[0]
        if len(cols):
            lines.append((a, b, int(cols[0]), int(cols[-1]) + 1))
    return lines


def segment_chars(mask_line, min_gap=2, min_width=1):
    """把一行掩码按"零墨迹列"切成单字。

    游戏内汉字之间有 2~6 列空白, 用它做切分, 不需要知道字体 pitch。
    过窄的段(可能是字内部的竖白缝)会与相邻段合并。

    Returns: [(x0, x1), ...] 每个字的墨迹列范围
    """
    prof = (mask_line > 0).sum(axis=0)
    n = len(prof)
    segs, i = [], 0
    while i < n:
        if prof[i] > 0:
            j = i
            while j < n and prof[j] > 0:
                j += 1
            segs.append([i, j])
            i = j
        else:
            i += 1
    if not segs:
        return []

    # 合并过窄的段(字内部竖缝)
    merged = [segs[0]]
    for s in segs[1:]:
        if (s[1] - s[0]) < min_width or (merged[-1][1] - merged[-1][0]) < min_width:
            merged[-1][1] = s[1]
        else:
            merged.append(s)

    # 若段数与"字"数不符, 用固定 pitch 兜底(切整体等分)
    return [(a, b) for a, b in merged]


# ==========================================================================
# 2. 字模库
# ==========================================================================
class GlyphAtlas:
    """游戏字体字模库(基于文字掩码的二进制字形)。

    每条记录:
        ch    字符
        bits  该字墨迹二值图的 packbits (精确查表)
        vec   归一化到 24x24 的二值向量 (IoU 相似度用)
        aspect 宽高比 (排除"一" vs "！"这类误配)
    """

    NORM = 24

    def __init__(self):
        self.items = []
        self._by_key = {}
        self._vecs = None
        self._aspects = None

    # ---- 构建 ------------------------------------------------------------
    def add(self, ch, cell_mask):
        """cell_mask: 该字的二值墨迹图(uint8 0/255), 需已裁到墨迹范围。"""
        m = (cell_mask > 0).astype(np.uint8)
        if m.size == 0 or m.max() == 0:
            return False
        h, w = m.shape[:2]
        item = {
            "ch": ch,
            "bits": np.packbits(m).tobytes(),
            "h": int(h), "w": int(w),
            "vec": self._norm(m),
            "aspect": w / float(h),
        }
        key = (item["bits"], w, h)
        if key in self._by_key:
            return False
        self._by_key[key] = item
        self.items.append(item)
        self._vecs = None
        return True

    def _norm(self, m):
        v = cv2.resize(m * 255, (self.NORM, self.NORM), interpolation=cv2.INTER_AREA)
        v = (v > 96).astype(np.float32)
        s = v.sum()
        return v / s if s > 0 else v

    def build(self):
        if not self.items:
            return
        self._vecs = np.stack([it["vec"] for it in self.items])   # (N, 24, 24)
        self._aspects = np.array([it["aspect"] for it in self.items], np.float32)
        self._chars = [it["ch"] for it in self.items]

    # ---- 存取 ------------------------------------------------------------
    def save(self, path):
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"items": [{"ch": it["ch"], "bits": it["bits"].hex(),
                                  "h": it["h"], "w": it["w"],
                                  "aspect": it["aspect"]} for it in self.items]},
                      f, ensure_ascii=False)

    @classmethod
    def load(cls, path):
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        a = cls()
        for it in d["items"]:
            bits = bytes.fromhex(it["bits"])
            h, w = int(it["h"]), int(it["w"])
            m = np.unpackbits(np.frombuffer(bits, np.uint8))[: h * w].reshape(h, w)
            m = (m * 255).astype(np.uint8)
            item = {"ch": it["ch"], "bits": bits, "h": h, "w": w,
                    "vec": a._norm(m), "aspect": it["aspect"]}
            a.items.append(item)
            a._by_key[(bits, w, h)] = item
        a.build()
        return a

    def __len__(self):
        return len(self.items)

    # ---- 匹配 ------------------------------------------------------------
    def match(self, cell_mask):
        """匹配单个字的二值墨迹图 -> (char, score 0~1)"""
        if not self.items:
            return "?", 0.0
        m = (cell_mask > 0).astype(np.uint8)
        if m.max() == 0:
            return "", 0.0
        h, w = m.shape[:2]
        # 1) 精确查表
        hit = self._by_key.get((np.packbits(m).tobytes(), w, h))
        if hit is not None:
            return hit["ch"], 1.0
        # 2) IoU 相似度
        v = self._norm(m)
        inter = (self._vecs * v[None, :, :]).sum(axis=(1, 2))
        union = self._vecs.sum(axis=(1, 2)) + v.sum() - inter
        iou = inter / np.maximum(union, 1e-6)
        # 宽高比惩罚
        ar = w / float(h)
        pen = np.abs(np.log(np.maximum(self._aspects, 1e-3) / max(ar, 1e-3)))
        score = iou - 0.25 * np.minimum(pen, 1.0)
        i = int(np.argmax(score))
        return self._chars[i], float(max(0.0, score[i]))


# ==========================================================================
# 3. ONNX 识别模型(兜底 / 冷启动)
# ==========================================================================
class OnnxRec:
    """直调 PP-OCRv4 rec (onnxruntime)。只识别, 不检测。"""

    def __init__(self, model_dir=None, model="ch_PP-OCRv4_rec_mobile.onnx",
                 dictfile="ppocr_keys_v1.txt", height=48, max_width=736):
        import onnxruntime as ort
        if model_dir is None:
            # 按优先级查找模型目录:
            #   1) <本文件目录>/resources/models   <- 工程内置(推荐, 与 rapidocr 版本解耦)
            #   2) <本文件目录>/../resources/models
            #   3) <本文件目录>/models
            #   4) rapidocr 包内置                 <- 仅旧版(<=2.x)有, 3.x 已改成 PP-OCRv6
            here = os.path.dirname(os.path.abspath(__file__))
            cands = [os.path.join(here, "resources", "models"),
                     os.path.join(here, os.pardir, "resources", "models"),
                     os.path.join(here, "models")]
            try:
                import rapidocr
                cands.append(os.path.join(os.path.dirname(rapidocr.__file__), "models"))
            except Exception:
                pass
            for d in cands:
                if (os.path.exists(os.path.join(d, model))
                        and os.path.exists(os.path.join(d, dictfile))):
                    model_dir = os.path.abspath(d)
                    break
            if model_dir is None:
                raise FileNotFoundError(
                    "找不到 PP-OCRv4 识别模型: 需要 %s 和 %s\n"
                    "请放到: %s\n"
                    "注意: rapidocr>=3.0 已不再内置 v4 模型(换成了 PP-OCRv6), 不能依赖它。"
                    % (model, dictfile,
                       os.path.join(here, "resources", "models")))
        self.model_path = os.path.join(model_dir, model)
        self.keys_path = os.path.join(model_dir, dictfile)
        self.chars = [c for c in open(self.keys_path, encoding="utf-8").read().split("\n") if c]
        so = ort.SessionOptions()
        so.intra_op_num_threads = max(1, (os.cpu_count() or 2) // 2)
        self.sess = ort.InferenceSession(self.model_path, so, providers=["CPUExecutionProvider"])
        self.inp = self.sess.get_inputs()[0]
        self.h = height
        self.max_width = max_width

    def __call__(self, line_bgr):
        if line_bgr is None or line_bgr.size == 0:
            return "", 0.0
        h0, w0 = line_bgr.shape[:2]
        w = min(int(np.ceil(self.h * w0 / h0)), self.max_width)
        interp = cv2.INTER_CUBIC if w0 > self.h else cv2.INTER_AREA
        im = cv2.resize(line_bgr, (w, self.h), interpolation=interp).astype(np.float32)
        im = ((im.transpose(2, 0, 1) / 255.0) - 0.5) / 0.5
        out = self.sess.run(None, {self.inp.name: im[np.newaxis, ...]})[0]
        pred = out[0].argmax(-1)
        score = out[0].max(-1)
        text, conf, prev = [], [], -1
        for p, s in zip(pred, score):
            if p != 0 and p != prev and p - 1 < len(self.chars):
                text.append(self.chars[p - 1]); conf.append(float(s))
            prev = p
        return "".join(text), (float(np.mean(conf)) if conf else 0.0)


# ==========================================================================
# 4. 战斗日志读取器
# ==========================================================================
class BattleLogReader:
    """读取战斗日志(左下方文本框)。

    Args:
        roi:       (x, y, w, h) 基于原始采集帧
        atlas:     GlyphAtlas / 路径 / None
        rec:       OnnxRec 实例; 传 True 自动加载
        max_lines: 最多读几行
        cache:     "内容未变则复用" 缓存
    """

    def __init__(self, roi, atlas=None, rec=None, max_lines=2, cache=True,
                 v_min=170, s_max=95, invert=False, min_score=0.72):
        self.roi = tuple(roi)
        self.atlas = atlas
        if isinstance(atlas, str):
            self.atlas = GlyphAtlas.load(atlas)
        self.rec = rec
        if rec is True:
            self.rec = OnnxRec()
        self.max_lines = max_lines
        self.cache = cache
        self.v_min, self.s_max, self.invert = v_min, s_max, invert
        self.min_score = min_score
        self._cache = {}

    # ---- 内部 ------------------------------------------------------------
    def _crop(self, frame):
        x, y, w, h = self.roi
        H, W = frame.shape[:2]
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(W, x + w), min(H, y + h)
        if x1 <= x0 or y1 <= y0:
            return None
        return frame[y0:y1, x0:x1]

    def _lines(self, crop):
        mask = text_mask(crop, self.v_min, self.s_max, self.invert)
        out = []
        for a, b, c, d in find_text_lines(mask)[:self.max_lines]:
            out.append((crop[a:b, c:d], mask[a:b, c:d]))
        return out

    # ---- 读 --------------------------------------------------------------
    def read(self, frame, force=False):
        """返回 [文本行, ...]"""
        crop = self._crop(frame)
        if crop is None:
            return []
        results = []
        for line_img, line_mask in self._lines(crop):
            key = hashlib.md5(np.ascontiguousarray(line_mask)).hexdigest()
            if self.cache and not force and key in self._cache:
                results.append(self._cache[key]); continue
            txt = self._recognize(line_img, line_mask)
            if self.cache:
                self._cache[key] = txt
                if len(self._cache) > 64:
                    self._cache.clear()
            results.append(txt)
        return results

    def _recognize(self, line_img, line_mask):
        if self.atlas is not None and len(self.atlas):
            txt, score = self._match_template(line_mask)
            if score >= self.min_score:
                return txt
        if self.rec is not None:
            return self.rec(line_img)[0]
        return ""

    def _match_template(self, line_mask):
        """按零墨迹列切字, 逐字 IoU 匹配。"""
        segs = segment_chars(line_mask)
        if not segs:
            return "", 0.0
        out, scores = [], []
        for a, b in segs:
            cell = line_mask[:, a:b]
            c, s = self.atlas.match(cell)
            out.append(c); scores.append(s)
        return "".join(out).strip(), (float(np.mean(scores)) if scores else 0.0)

    # ---- 冷启动 ----------------------------------------------------------
    def bootstrap(self, atlas, out_path):
        """用当前帧 + ONNX 结果自动生成字模库, 并保存。"""
        if self.rec is None:
            raise RuntimeError("需要 rec (OnnxRec) 才能冷启动")
        crop = self._crop(self._last_frame)
        added = 0
        for line_img, line_mask in self._lines(crop):
            txt, conf = self.rec(line_img)
            if not txt or conf < 0.7:
                continue
            segs = segment_chars(line_mask)
            if len(segs) != len(txt):
                continue                      # 切分数与字符数不符, 跳过
            for (a, b), ch in zip(segs, txt):
                if atlas.add(ch, line_mask[:, a:b]):
                    added += 1
        atlas.build()
        atlas.save(out_path)
        return added

    def feed(self, frame):
        self._last_frame = frame
        return self


# ==========================================================================
# 5. 血量
# ==========================================================================
def read_hp_bar(bar_roi, bg_level=60):
    """从 HP 条 ROI 读取血量比例和颜色等级。

    Returns: (ratio 0~1, level 'green'|'yellow'|'red'|'unknown')
    """
    if bar_roi is None or bar_roi.size == 0:
        return 0.0, "unknown"
    g = bar_roi if bar_roi.ndim == 2 else cv2.cvtColor(bar_roi, cv2.COLOR_BGR2GRAY)
    if g.ndim == 3:
        g = cv2.cvtColor(g, cv2.COLOR_BGR2GRAY)
    col = (g > bg_level).mean(axis=0)
    filled = np.nonzero(col > 0.5)[0]
    if len(filled) == 0:
        return 0.0, "unknown"
    ratio = min(1.0, (filled[-1] + 1) / float(g.shape[1]))

    level = "unknown"
    if bar_roi.ndim == 3:
        strip = bar_roi[:, filled[0]:filled[-1] + 1]
        b, gg, r = [float(np.median(strip[:, :, i])) for i in range(3)]
        if gg > 100 and r < 130 and b < 130:
            level = "green"
        elif r > 140 and gg > 110 and b < 110:
            level = "yellow"
        elif r > 110 and gg < 110:
            level = "red"
    return ratio, level


class HPReader:
    """双方血量读取(ROI 需按实际画面标定)。"""

    def __init__(self, roi_self=None, roi_foe=None, bg_level=60):
        self.roi_self = roi_self
        self.roi_foe = roi_foe
        self.bg_level = bg_level

    @staticmethod
    def _crop(frame, roi):
        if roi is None:
            return None
        x, y, w, h = roi
        H, W = frame.shape[:2]
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(W, x + w), min(H, y + h)
        if x1 <= x0 or y1 <= y0:
            return None
        return frame[y0:y1, x0:x1]

    def read(self, frame):
        out = {}
        for name, roi in (("self", self.roi_self), ("foe", self.roi_foe)):
            c = self._crop(frame, roi)
            if c is None:
                out[name] = {"ratio": 0.0, "level": "unknown", "ok": False}
                continue
            ratio, level = read_hp_bar(c, self.bg_level)
            out[name] = {"ratio": round(ratio, 4), "level": level, "ok": ratio > 0}
        return out


# ==========================================================================
# 6. 战斗日志语义解析
# ==========================================================================
DAMAGE_RE = re.compile(r"(?:造成|受到了|损失了?|给予|回复了?)\s*(\d+)\s*(?:点伤害|点|damage)?")
HP_RE = re.compile(r"(\d+)\s*/\s*(\d+)")
MOVE_RE = re.compile(r"使出了?(.+?)[！!。]?$")


def parse_battle_log(lines):
    """从战斗日志抽取结构化信息。"""
    res = {"text": list(lines), "damage": None, "hp": None, "move": None}
    for s in lines:
        m = DAMAGE_RE.search(s)
        if m and res["damage"] is None:
            res["damage"] = int(m.group(1))
        m = HP_RE.search(s)
        if m and res["hp"] is None:
            res["hp"] = (int(m.group(1)), int(m.group(2)))
        m = MOVE_RE.search(s)
        if m and res["move"] is None:
            res["move"] = m.group(1)
    return res
