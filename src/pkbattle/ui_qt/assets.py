"""精灵图 / 属性图标 → QPixmap 缓存（对应 Tk 版 team_panel 的共享缓存）。

- 与 Tk 版同口径：BGR/BGRA 读入、白底合成、cv2.INTER_AREA 缩放；
- 缓存键含尺寸，窗口缩放不会反复解码（Tk 版热点 #1 不复现）；
- 整卡背景（立绘水印 + Mega 渐变底）按 (路径, 尺寸) 缓存，绘制一次复用。
"""
import cv2
import numpy as np
from PIL import Image
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPixmap

from ..imutil import imread_unicode
from ..team import assets as team_assets

_font_cache = {}
_TYPE_INDEX = {
    "normal": 1, "fighting": 2, "flying": 3, "poison": 4, "ground": 5,
    "rock": 6, "bug": 7, "ghost": 8, "steel": 9, "fire": 10, "water": 11,
    "grass": 12, "electric": 13, "psychic": 14, "ice": 15, "dragon": 16,
    "dark": 17, "fairy": 18,
}

_sprite_cache = {}       # (path, size) -> QPixmap（白底方形头像）
_type_cache = {}         # (idx, size) -> QPixmap
_card_bg_cache = {}      # (path, w, h, has_forms) -> QPixmap 整卡背景
_CARD_BG_CAP = 60


def _ndarray_rgb_to_pixmap(rgb):
    h, w = rgb.shape[:2]
    image = QImage(rgb.data, w, h, 3 * w, QImage.Format_RGB888)
    return QPixmap.fromImage(image.copy())


def _pil_to_pixmap(img):
    rgb = np.asarray(img.convert("RGB"))
    return _ndarray_rgb_to_pixmap(rgb)


def load_sprite_pixmap(path, size=62):
    """BGR/BGRA 精灵图 -> 白底方形 QPixmap（带缓存）。"""
    if not path:
        return None
    key = (path, size)
    hit = _sprite_cache.get(key)
    if hit is not None:
        return hit
    img = imread_unicode(path, cv2.IMREAD_UNCHANGED)
    if img is None:
        return None
    if img.ndim == 3 and img.shape[2] == 4:
        alpha = img[:, :, 3:] / 255.0
        bgr = img[:, :, :3].astype("float32")
        img = (bgr * alpha + 255.0 * (1 - alpha)).astype("uint8")
    img = cv2.resize(img, (size, size), interpolation=cv2.INTER_AREA)
    rgb = cv2.cvtColor(img.astype("uint8"), cv2.COLOR_BGR2RGB)
    pm = _ndarray_rgb_to_pixmap(rgb)
    _sprite_cache[key] = pm
    return pm


def load_sex_pixmap(gender, size=18):
    """性别图标（sex_icons/male.png、female.png）-> QPixmap；无性别返回 None。"""
    key_name = (gender or "").lower()
    if key_name not in ("male", "female"):
        return None
    key = ("sex", key_name, size)
    hit = _type_cache.get(key)
    if hit is not None:
        return hit
    path = team_assets.resource_path("sex_icons", "%s.png" % key_name)
    try:
        img = Image.open(path).convert("RGBA").resize((size, size),
                                                      Image.LANCZOS)
        bg = Image.new("RGB", (size, size), "#ffffff")
        bg.paste(img, (0, 0), img)
        pm = _pil_to_pixmap(bg)
    except Exception:
        return None
    _type_cache[key] = pm
    return pm


def load_type_pixmap(type_name, size=18):
    """属性图标（18 张内置 PNG，白底）-> QPixmap。"""
    idx = _TYPE_INDEX.get((type_name or "").lower())
    if not idx:
        return None
    key = (idx, size)
    hit = _type_cache.get(key)
    if hit is not None:
        return hit
    path = team_assets.resource_path("type_icons", "%d.png" % idx)
    try:
        img = Image.open(path).convert("RGBA").resize((size, size),
                                                      Image.LANCZOS)
        bg = Image.new("RGB", (size, size), "#ffffff")
        bg.paste(img, (0, 0), img)
        pm = _pil_to_pixmap(bg)
    except Exception:
        return None
    _type_cache[key] = pm
    return pm


# 有 Mega/进化形态的卡片底色：左上淡绿 → 右上淡蓝 → 下方白（对齐 Tk 版）
_FORM_TL = (184, 217, 198)
_FORM_TR = (158, 206, 226)


def _form_gradient(w, h):
    pm = QPixmap(w, h)
    p = QPainter(pm)
    # 上 30% 保留颜色，下方平滑过渡到白
    grad = QLinearGradient(0, 0, w, 0)
    grad.setColorAt(0.0, QColor(*_FORM_TL))
    grad.setColorAt(1.0, QColor(*_FORM_TR))
    p.fillRect(0, 0, w, h, grad)
    fade = QLinearGradient(0, h * 0.30, 0, h)
    fade.setColorAt(0.0, QColor(255, 255, 255, 0))
    fade.setColorAt(1.0, QColor(255, 255, 255, 255))
    p.fillRect(0, 0, w, h, fade)
    p.end()
    return pm


def card_bg_pixmap(path, w, h, has_forms=False):
    """整卡背景：立绘 20% 透明度靠右铺 + （有形态时）渐变底；按尺寸缓存。"""
    key = (path, w, h, bool(has_forms))
    hit = _card_bg_cache.get(key)
    if hit is not None:
        return hit
    if len(_card_bg_cache) > _CARD_BG_CAP:
        _card_bg_cache.clear()
    pm = QPixmap(w, h)
    if has_forms:
        base = _form_gradient(w, h)
    else:
        base = QPixmap(w, h)
        base.fill(QColor("#ffffff"))
    if path:
        try:
            im = Image.open(path).convert("RGBA")
            scale = h / float(max(1, im.height))
            nw = max(1, int(round(im.width * scale)))
            nh = h
            if nw > w:
                scale = w / float(max(1, im.width))
                nw = w
                nh = max(1, int(round(im.height * scale)))
            small = im.resize((nw, nh), Image.LANCZOS)
            sprite = _pil_alpha_pixmap(small)
            p = QPainter(base)
            p.setOpacity(0.2)
            p.drawPixmap(max(0, w - nw), max(0, (h - nh) // 2), sprite)
            p.end()
        except Exception:
            pass
    _card_bg_cache[key] = base
    return base


def _pil_alpha_pixmap(img):
    rgba = np.asarray(img.convert("RGBA"))
    h, w = rgba.shape[:2]
    image = QImage(rgba.data, w, h, 4 * w, QImage.Format_RGBA8888)
    return QPixmap.fromImage(image.copy())
