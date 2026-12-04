"""ONNX ResNet50 特征提取 + 参考特征库。

与 PokePilot 的 torch 版本等价（同模型、同预处理），实测余弦距离差 <1e-4。

预处理必须与构建期 `tools/build_team_assets.py` 一致：
    BGR → RGB → resize 224×224 (INTER_LINEAR) → /255 → Normalize(ImageNet) → NCHW

参考特征只有**白底一组**（构建期一次算好，运行时只做 1 次推理）：
    white  参考图 resize 96 → 透明合成白底 → ResNet2048
           我方卡片（四角泛洪抠白）、对方选人面板（只填边框底色硬白）都用它。
"""
import threading

import cv2
import numpy as np

from . import assets

_TARGET_SIZE = 224
_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


def preprocess(img):
    """BGR uint8 → (3,224,224) float32。"""
    rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    rgb = cv2.resize(rgb, (_TARGET_SIZE, _TARGET_SIZE),
                     interpolation=cv2.INTER_LINEAR)
    x = rgb.astype(np.float32) / 255.0
    x = (x - _MEAN) / _STD
    return np.transpose(x, (2, 0, 1))


def extract_batch(imgs):
    """给模型喂一批图（build 用，运行时不走这里）。"""
    sess = get_session()
    if not imgs:
        return np.zeros((0, 2048), dtype=np.float32)
    blob = np.stack([preprocess(img) for img in imgs]).astype(np.float32)
    out = sess.run(None, {get_session().get_inputs()[0].name: blob})[0]
    return np.asarray(out, dtype=np.float32).reshape(len(imgs), -1)


class OnnxFeatureModel:
    """ResNet50（去掉 fc）的 ONNX 推理封装。"""

    def __init__(self, model_path=None):
        import onnxruntime as ort

        path = model_path or assets.resource_path(assets.MODEL_FILE)
        opts = ort.SessionOptions()
        # 识别是单张推理，线程开多了只在抢核（与 OCR 模型共存）
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        opts.log_severity_level = 3
        self.session = ort.InferenceSession(path, sess_options=opts,
                                            providers=["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name

    def extract(self, img):
        blob = preprocess(img)[None].astype(np.float32)
        out = self.session.run(None, {self.input_name: blob})[0]
        return np.asarray(out, dtype=np.float32).reshape(-1)


_model = None
_model_lock = threading.Lock()


def get_session():
    """全局单例（90MB 模型只加载一次）。"""
    return get_model().session


def get_model():
    global _model
    if _model is None:
        with _model_lock:
            if _model is None:
                _model = OnnxFeatureModel()
    return _model


def is_ready():
    import os
    return os.path.exists(assets.resource_path(assets.MODEL_FILE))


def cosine_distance(a, b):
    a = a / (np.linalg.norm(a) + 1e-8)
    b = b / (np.linalg.norm(b) + 1e-8)
    return float(1.0 - np.dot(a, b))


class FeatureBank:
    """参考精灵特征库（白底口径，从 npz 一次读入内存并 L2 归一化）。"""

    def __init__(self, path=None):
        path = path or assets.resource_path(assets.FEATURES_FILE)
        data = np.load(path, allow_pickle=False)
        self.slugs = [str(s) for s in data["slugs"]]
        self.index = {slug: i for i, slug in enumerate(self.slugs)}

        normal = data.get("normal_white")
        if normal is None:              # 更早的 npz 没有组后缀
            normal = data.get("normal")
        if normal is None:
            raise RuntimeError("特征库缺少 normal_white: %s" % path)
        shiny = data.get("shiny_white")
        if shiny is None:
            shiny = data.get("shiny")
        has_shiny = data.get("has_shiny")

        self.normal = _l2(np.asarray(normal, dtype=np.float32))
        self.shiny = _l2(np.asarray(shiny, dtype=np.float32)) \
            if shiny is not None else np.zeros_like(self.normal)
        self.has_shiny = np.asarray(has_shiny, dtype=bool) \
            if has_shiny is not None else np.zeros(len(self.normal), dtype=bool)

    def __len__(self):
        return len(self.slugs)

    def best_match(self, feature, allowed=None):
        """返回 (slug, distance, is_shiny)。

        allowed: 允许的 slug 集合/列表（属性预筛）。None = 全库。
        """
        target = feature / (np.linalg.norm(feature) + 1e-8)
        candidates = np.ones(len(self.slugs), dtype=bool)
        if allowed is not None:
            allow = set(allowed)
            if allow:
                candidates = np.array([s in allow for s in self.slugs], dtype=bool)
        if not candidates.any():
            candidates = np.ones(len(self.slugs), dtype=bool)

        d_normal = np.where(candidates, 1.0 - self.normal @ target, np.inf)
        d_shiny = np.where(candidates & self.has_shiny,
                           1.0 - self.shiny @ target, np.inf)

        i_n = int(np.argmin(d_normal))
        i_s = int(np.argmin(d_shiny))
        if d_shiny[i_s] < d_normal[i_n]:
            return self.slugs[i_s], float(d_shiny[i_s]), True
        return self.slugs[i_n], float(d_normal[i_n]), False


def _l2(arr):
    norms = np.linalg.norm(arr, axis=1, keepdims=True) + 1e-8
    return arr / norms


_bank = None
_bank_lock = threading.Lock()


def get_feature_bank():
    global _bank
    if _bank is None:
        with _bank_lock:
            if _bank is None:
                _bank = FeatureBank()
    return _bank
