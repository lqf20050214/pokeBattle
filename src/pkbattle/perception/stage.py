"""
stage.py — 游戏阶段识别(状态机的地基)

核心思想
--------
不要试图"整帧像不像某张模板" —— 实测两帧差异极大的画面(变身动画 vs 战斗界面)
pHash 互距高达 28/64, 完全分不开。

真正有区分度的是**界面元素签名**:
    HP条数量(0 vs 4) / 白字块数(8 vs 33) / 白字率(0.005 vs 0.027) / 布局网格

所以阶段识别 = 元素签名 + 原型匹配 + 文字语义 + 时序平滑

四层结构
--------
L1 元素签名   StageSignature   5~6 ms/帧, 规则可解释
L2 原型匹配   StageClassifier  需要样本, 余弦相似度
L3 文字语义   读界面文字, 匹配关键词("招式"/"道具"/"战斗结束")
L4 时序平滑   StageTracker     连续 N 帧一致才切换, 防单帧抖动

⚠️ 过渡态很重要: 游戏转场动画期间什么都不匹配, 必须允许 "unknown",
   绝不能硬猜一个阶段, 否则状态机会被带偏。
"""

import os
import re
import json
import time
import hashlib

import numpy as np
import cv2

from pkbattle.perception.hp import detect_hp_bars


# ==========================================================================
# 特征
# ==========================================================================
def white_mask(img, v_min=170, spread=90):
    """快速白字掩码。

    用 cv2.min/max 而不是 numpy 的 axis 归约 —— 后者慢 7 倍(363ms vs 54ms 全帧)。
    与 HSV 判据 (V>175 & S<90) 一致率 0.998。
    """
    if img.ndim == 2:
        return (img > v_min).astype(np.uint8)
    b = img[:, :, 0]; g = img[:, :, 1]; r = img[:, :, 2]
    mn = cv2.min(cv2.min(b, g), r)
    mx = cv2.max(cv2.max(b, g), r)
    d = cv2.subtract(mx, mn)
    return ((mn > v_min) & (d < spread)).astype(np.uint8)


class StageSignature:
    """一帧的阶段特征向量。"""

    __slots__ = ("bars", "bar_boxes", "white_ratio", "blocks", "grid",
                 "roi_feats", "ts")

    def __init__(self, frame, ds_bar=4, ds_feat=8, roi_defs=None):
        self.ts = time.perf_counter()
        self.bar_boxes = detect_hp_bars(frame, ds=ds_bar)
        self.bars = len(self.bar_boxes)
        small = frame[::ds_feat, ::ds_feat]
        w = white_mask(small)
        self.white_ratio = float(w.mean())
        n, lab, st, _ = cv2.connectedComponentsWithStats((w * 255).astype(np.uint8), 8)
        self.blocks = sum(1 for i in range(1, n)
                          if st[i][4] > 6 and st[i][3] > 2 and st[i][2] > 3)
        g = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY) if small.ndim == 3 else small
        self.grid = cv2.resize(g, (12, 6), interpolation=cv2.INTER_AREA).astype(np.float32).ravel()
        self.roi_feats = {}
        for k, (x, y, w_, h_) in (roi_defs or {}).items():
            reg = frame[y:y + h_, x:x + w_]
            if reg.size == 0:
                continue
            rw = white_mask(reg[::2, ::2])
            rg = cv2.cvtColor(reg[::2, ::2], cv2.COLOR_BGR2GRAY) if reg.ndim == 3 else reg
            rgrid = cv2.resize(rg, (6, 3), interpolation=cv2.INTER_AREA).astype(np.float32).ravel()
            self.roi_feats[k] = (float(rw.mean()), rgrid)

    # ---- 相似度 --------------------------------------------------------
    def similarity(self, other):
        """与另一个签名的相似度 0~1(加权组合)。"""
        s_grid = _cos(self.grid, other.grid)
        s_bars = float(np.exp(-abs(self.bars - other.bars) / 1.5))
        s_white = float(np.exp(-abs(self.white_ratio - other.white_ratio) / 0.012))
        s_block = float(np.exp(-abs(self.blocks - other.blocks) / 12.0))
        score = 0.42 * s_grid + 0.24 * s_bars + 0.20 * s_white + 0.14 * s_block
        # 区域特征(可选, 有就加权)
        common = set(self.roi_feats) & set(other.roi_feats)
        if common:
            rs = []
            for k in common:
                a, ga = self.roi_feats[k]
                b, gb = other.roi_feats[k]
                rs.append(0.5 * _cos(ga, gb) + 0.5 * float(np.exp(-abs(a - b) / 0.02)))
            score = 0.75 * score + 0.25 * float(np.mean(rs))
        return float(score)

    def to_dict(self):
        return {"bars": self.bars, "white_ratio": round(self.white_ratio, 5),
                "blocks": self.blocks, "bar_boxes": self.bar_boxes}


def _cos(a, b):
    na, nb = np.linalg.norm(a), np.linalg.norm(b)
    return float(a @ b / (na * nb)) if na > 1e-9 and nb > 1e-9 else 0.0


# ==========================================================================
# 阶段定义
# ==========================================================================
# 预置的规则先验: 即使一张样本都没有, 也能靠"元素签名"分出大类。
# bars:    期望的 HP 条数量 (min, max)
# blocks:  期望的白字块数量 (min, max)
STAGE_RULES = {
    "battle":       {"bars": (4, 4), "blocks": (15, 400), "desc": "战斗主界面"},
    "battle_attack": {"bars": (2, 2), "blocks": (0, 60),  "desc": "攻击动画(对方UI隐藏)"},
    "battle_menu":  {"bars": (4, 4), "blocks": (25, 400), "desc": "战斗指令菜单"},
    "move_select":  {"bars": (4, 4), "blocks": (35, 400), "desc": "招式选择"},
    "switch":       {"bars": (0, 4), "blocks": (10, 400), "desc": "换人界面"},
    "item":         {"bars": (0, 4), "blocks": (10, 400), "desc": "道具/背包"},
    "dialog":       {"bars": (0, 1), "blocks": (3, 60),   "desc": "对话/剧情"},
    "cinematic":    {"bars": (0, 0), "blocks": (0, 25),   "desc": "过场动画(变身等)"},
    "loading":      {"bars": (0, 0), "blocks": (0, 8),    "desc": "加载中"},
    "menu":         {"bars": (0, 0), "blocks": (0, 40),   "desc": "主菜单"},
    "result":       {"bars": (0, 2), "blocks": (0, 60),   "desc": "战斗结算"},
    "unknown":      {"bars": (0, 99), "blocks": (0, 999),  "desc": "未知/过渡"},
}

# 阶段关键词(配合 OCR 做精判, L3)
# 注意: 词要**有区分度**。像"战斗"这种通用词会造成歧义(battle_menu 命中它,
#      result 却命中不了), 所以 result 用更具体的说法。
STAGE_KEYWORDS = {
    "battle_menu": {"战斗", "宝可梦", "背包", "逃", "道具", "选项"},
    "move_select": {"招式", "PP", "威力", "命中", "选择招式", "类型"},
    "item":        {"道具", "持有", "使用", "取消", "丢弃", "数量"},
    "switch":      {"交换", "发送", "选择宝可梦", "换下", "能力"},
    "result":      {"战斗结束", "你赢得了战斗", "胜利", "失败", "经验值", "获得", "升级"},
    "cinematic":   {"超进化", "mega进化", "MEGA进化", "进化"},
    "dialog":      {"……", "？", "！"},
}


def stage_by_keywords(texts, min_hit=1):
    """从界面文字猜阶段(辅助, 不能单独定案)。

    打分 = 命中数 / 期望命中数, 期望值取该阶段关键词表的 1/3(下限1)。
    这样"战斗结束"这种强信号会比"战斗"这种弱信号得分高。
    """
    blob = " ".join(t for t in (texts or []) if t)
    if not blob:
        return None, 0.0
    best, bs = None, 0.0
    for stage, kws in STAGE_KEYWORDS.items():
        hits = sum(1 for k in kws if k in blob)
        if hits < min_hit:
            continue
        expect = max(1.0, len(kws) / 3.0)
        s = hits / expect
        if s > bs:
            bs, best = s, stage
    return best, min(1.0, bs)
# ==========================================================================
# 分类器
# ==========================================================================
class StageClassifier:
    """阶段分类器: 原型匹配 + 规则先验。

    Args:
        sample_dir: 样本目录, 约定 sample_dir/<stage>/*.png
        roi_defs:   语义 ROI 字典, 相对整帧
        min_score:   判定阈值, 低于此判 unknown
    """

    def __init__(self, sample_dir=None, roi_defs=None, min_score=0.72,
                 ds_bar=4, ds_feat=8):
        self.sample_dir = sample_dir
        self.roi_defs = roi_defs or {}
        self.min_score = min_score
        self.ds_bar, self.ds_feat = ds_bar, ds_feat
        self.protos = {}          # stage -> [StageSignature]
        self.rules = dict(STAGE_RULES)
        if sample_dir:
            self.load_samples()
    # ---- 样本 -----------------------------------------------------------
    def load_samples(self):
        if not self.sample_dir or not os.path.isdir(self.sample_dir):
            return
        for stage in sorted(os.listdir(self.sample_dir)):
            d = os.path.join(self.sample_dir, stage)
            if not os.path.isdir(d):
                continue
            sigs = []
            for fn in sorted(os.listdir(d)):
                if not fn.lower().endswith((".png", ".jpg", ".jpeg", ".bmp")):
                    continue
                img = cv2.imread(os.path.join(d, fn))
                if img is None:
                    continue
                sigs.append(self.signature(img))
            if sigs:
                self.protos[stage] = sigs
        return self.protos

    def signature(self, frame):
        return StageSignature(frame, self.ds_bar, self.ds_feat, self.roi_defs)

    def add_sample(self, stage, frame, name=None):
        os.makedirs(os.path.join(self.sample_dir, stage), exist_ok=True)
        fn = name or ("%s.png" % hashlib.md5(np.ascontiguousarray(frame)).hexdigest()[:10])
        cv2.imwrite(os.path.join(self.sample_dir, stage, fn), frame)
        self.protos.setdefault(stage, []).append(self.signature(frame))
        return fn

    # ---- 预测 -----------------------------------------------------------
    def predict(self, frame_or_sig):
        """返回 (stage, confidence, scores)。

        策略:
          1) **原型匹配是主力** —— 有样本时只用样本打分。
             实测: 同阶段 ~0.99, 跨阶段 ~0.43, 区分度充足。
          2) **硬规则只做校正**, 不参与排序(否则宽松规则会给所有阶段都打 1.0,
             把真正的原型分数淹掉)。
          3) 没有任何样本时, 只输出硬规则能确定的那少数几个阶段, 其余 unknown。
             这是诚实的做法 —— 界面细节必须靠样本才能区分。
        """
        sig = frame_or_sig if isinstance(frame_or_sig, StageSignature) \
            else self.signature(frame_or_sig)

        scores = {}
        for stage, protos in self.protos.items():
            if protos:
                scores[stage] = max(sig.similarity(p) for p in protos)

        # 硬规则校正
        hard = self._hard_rules(sig)
        if hard:
            scores[hard] = max(scores.get(hard, 0.0), 0.93)

        if not scores:
            return "unknown", 0.0, {}
        srt = sorted(scores.items(), key=lambda kv: -kv[1])
        top = srt[0]
        second = srt[1][1] if len(srt) > 1 else 0.0
        if top[1] < self.min_score:
            return "unknown", top[1], dict(scores)
        # 置信度 = 绝对分 × 领先幅度(两个阶段都半信半疑时判 unknown)
        margin = top[1] - second
        conf = top[1] * min(1.0, margin / 0.12)
        if conf < self.min_score * 0.8:
            return "unknown", conf, dict(scores)
        return top[0], conf, dict(scores)

    def _hard_rules(self, sig):
        """硬规则: 只能给出**确定**的结论, 不能给分数。

        元素签名能确定的只有"有没有 HP 条"这种粗粒度信息,
        细分(战斗/指令菜单/招式选择)必须靠样本。
        """
        if sig.bars >= 4:
            return "battle"          # 4 条 HP 条 -> 战斗主界面
        if sig.bars == 2:
            # 只有我方两条 -> 对方在出招动画, UI 被隐藏(实测 3.PNG)
            return "battle_attack"
        if sig.bars == 0 and sig.blocks <= 25 and sig.white_ratio < 0.012:
            return "cinematic"       # 无 UI 元素 + 极少文字 -> 过场动画
        return None


# ==========================================================================
# 时序平滑
# ==========================================================================
class StageTracker:
    """时序平滑: 连续 N 帧一致才真正切换阶段。

    没有这一层, 转场动画的单帧误判就会把状态机带偏(比如在"招式选择"
    和"战斗"之间反复横跳, 导致按键发错)。

    Args:
        need:      连续命中多少帧才确认
        min_score: 单帧最低置信度
        hold:      阶段最短保持帧数(防抖)
    """

    def __init__(self, need=3, min_score=0.65, hold=2):
        self.need = need
        self.min_score = min_score
        self.hold = hold
        self.current = "unknown"
        self._cand = None
        self._count = 0
        self._hold = 0
        self.history = []
        self.pending_event = None      # 待消费的切换事件

    def update(self, stage, score):
        """喂入单帧判定, 返回**稳定后**的阶段。

        发生切换时 pending_event = (旧阶段, 新阶段, 时间戳), 由消费方取走。
        """
        if score < self.min_score:
            stage = "unknown"
        if stage == self._cand:
            self._count += 1
        else:
            self._cand = stage
            self._count = 1
        if self._count >= self.need and self._hold <= 0:
            if stage != self.current:
                old = self.current
                self.current = stage
                self._hold = self.hold
                self.history.append((time.time(), stage))
                self.pending_event = (old, stage, time.time())
            else:
                self._hold = 0
        elif self._hold > 0:
            self._hold -= 1
        return self.current

    def take_event(self):
        """取走一次阶段切换事件(没有则返回 None)。"""
        e = self.pending_event
        self.pending_event = None
        return e

    def reset(self):
        self.current = "unknown"
        self._cand = None
        self._count = 0
        self._hold = 0
        self.pending_event = None


# ==========================================================================
# 文字语义辅助 (L3)
# ==========================================================================
def stage_by_keywords(texts, min_hit=1):
    """从界面文字猜阶段(辅助, 不能单独定案)。"""
    blob = " ".join(t for t in (texts or []) if t)
    if not blob:
        return None, 0.0
    best, bs = None, 0.0
    for stage, kws in STAGE_KEYWORDS.items():
        hits = sum(1 for k in kws if k in blob)
        if hits >= min_hit:
            s = hits / float(len(kws))
            if s > bs:
                bs, best = s, stage
    return best, bs


# ==========================================================================
# 阶段 -> 可用动作 映射(供决策层查询)
# ==========================================================================
ACTIONS_BY_STAGE = {
    "battle":       ["wait_battle_log", "read_state"],
    "battle_attack": ["wait"],          # 攻击动画中, 只能等
    "battle_menu":  ["open_move", "open_switch", "open_item", "open_flee"],
    "move_select":  ["pick_move", "back"],
    "switch":       ["pick_switch", "back"],
    "item":         ["pick_item", "back"],
    "cinematic":    ["wait"],
    "dialog":       ["press_advance"],
    "result":       ["press_advance", "read_result"],
    "menu":         ["navigate", "press_advance"],
    "loading":      ["wait"],
    "unknown":      [],
}


def actions_for(stage):
    """该阶段允许执行的动作列表(决策层只能从这里选)。"""
    return ACTIONS_BY_STAGE.get(stage, [])


# ==========================================================================
# 采集辅助
# ==========================================================================
def capture_sample(video, stage, sample_dir, roi=None, count=1):
    """从视频源抓一张当前帧存到样本目录。返回保存路径列表。"""
    saved = []
    for _ in range(count):
        ok, frame = video.read()
        if not ok or frame is None:
            break
        if roi:
            x, y, w, h = roi
            frame = frame[y:y + h, x:x + w]
        d = os.path.join(sample_dir, stage)
        os.makedirs(d, exist_ok=True)
        fn = os.path.join(d, "%s.png" % hashlib.md5(np.ascontiguousarray(frame)).hexdigest()[:10])
        cv2.imwrite(fn, frame)
        saved.append(fn)
    return saved


if __name__ == "__main__":
    import sys
    img = cv2.imread(sys.argv[1]) if len(sys.argv) > 1 else None
    if img is None:
        print("usage: python stage.py <image> [sample_dir]")
        sys.exit(1)
    sd = sys.argv[2] if len(sys.argv) > 2 else None
    clf = StageClassifier(sd)
    t0 = time.perf_counter()
    stage, conf, scores = clf.predict(img)
    dt = (time.perf_counter() - t0) * 1000
    print("阶段=%s 置信=%.3f  耗时=%.1fms" % (stage, conf, dt))
    for k, v in sorted(scores.items(), key=lambda kv: -kv[1]):
        print("   %-12s %.3f" % (k, v))
