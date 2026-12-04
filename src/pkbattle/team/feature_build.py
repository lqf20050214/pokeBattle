"""重建参考精灵特征库（champions_features.npz）。

只算**白底口径**（与运行时一致）：
    参考图 PNG 透明底 → resize 96 → alpha 合成白底 → ResNet50(去 fc) → 2048 维

运行时目标图也统一转白底后比对：
    我方  四角泛洪抠白（detector.remove_bg_corners）
    对方  只把与边框相连的卡片底色填白（detector.fill_bg_white）

产出（npz）：
    slugs / has_shiny / normal_white / shiny_white

入口：
    CLI  tools/build_team_assets.py --skip-copy --skip-export
    UI   设置 → 重新生成 ResNet50 特征…（热替换后立即生效）
"""
import hashlib
import json
import os
import time

import cv2
import numpy as np

from ..imutil import imread_unicode
from . import assets, detector as detector_mod, feature
from .pokedb import RosterDB

BATCH = 8                          # 与旧构建脚本一致（内存/速度折中）
_SIZE = detector_mod.SPRITE_SIZE   # 96：运行时也是先缩到这个边长再喂模型


def _sha256(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def collect_entries():
    """参赛名单里可算特征的精灵：[(slug, 普通图路径, 闪光图路径或 None)]。

    跳过 mega（名单里有形态但游戏里不会出现在卡片上）；
    图片优先用 `champions_features{,_shiny}` 下的同名覆盖图，否则用立绘。
    """
    sprites_dir = assets.resource_path("sprites")

    def find(folder, filename):
        if not filename:
            return None
        path = os.path.join(sprites_dir, folder, filename)
        return path if os.path.exists(path) else None

    def override(folder, filename):
        if not filename:
            return None
        stem = os.path.splitext(filename)[0]
        path = os.path.join(sprites_dir, folder, stem + ".png")
        return path if os.path.exists(path) else None

    entries = []
    for data in RosterDB().get_all():
        form = data.get("form") or ""
        if "mega" in form.lower():
            continue
        normal_path = override("champions_features", data.get("sprite")) \
            or find("champions", data.get("sprite"))
        shiny_path = override("champions_features_shiny", data.get("sprite_shiny")) \
            or find("champions_shiny", data.get("sprite_shiny"))
        if not normal_path:
            continue
        entries.append((data.get("slug"), normal_path, shiny_path))
    return entries


def _read_sprite(path):
    return imread_unicode(path, cv2.IMREAD_UNCHANGED)


def _prepare_white(path):
    """参考图 → 白底 BGR（PNG 透明底合白，再缩到 96）。"""
    img = _read_sprite(path)
    if img is None:
        return None
    return detector_mod.alpha_to_white(cv2.resize(img, (_SIZE, _SIZE)))


def _extract(imgs):
    """按批推理，空位补 0 向量（与旧构建脚本一致）。"""
    feats = feature.extract_batch([f for f in imgs if f is not None])
    rows, pos = [], 0
    for f in imgs:
        if f is None:
            rows.append(np.zeros(2048, dtype=np.float32))
        else:
            rows.append(feats[pos])
            pos += 1
    return rows


def rebuild_features(batch=BATCH, progress=None):
    """重算全部参考特征（白底口径）并原子替换 npz。

    progress(done, total, group)：done/total 以参考精灵计，每算完一批回调一次；
        group 固定为 "white"（保留第三参以兼容既有 UI/CLI 回调签名）。
    返回 {"count", "elapsed", "path", "total"}。
    """
    t0 = time.time()
    entries = collect_entries()
    if not entries:
        raise RuntimeError(
            "没有可用的参考精灵：请检查 resources/team/db.db 与 sprites 目录")

    total = len(entries)
    done = 0
    if progress:
        progress(0, total, "white")

    slugs, has_shiny, normals, shinies = [], [], [], []

    pending = []
    for idx, entry in enumerate(entries, 1):
        pending.append(entry)
        if len(pending) < batch and idx != len(entries):
            continue

        normal_imgs = [_prepare_white(e[1]) for e in pending]
        shiny_imgs = [_prepare_white(e[2]) if e[2] else None for e in pending]
        normals.extend(_extract(normal_imgs))
        shinies.extend(_extract(shiny_imgs))
        for entry in pending:
            slugs.append(entry[0])
            has_shiny.append(entry[2] is not None)
        done += len(pending)
        if progress:
            progress(done, total, "white")
        pending = []

    path = assets.resource_path(assets.FEATURES_FILE)
    tmp = os.path.join(os.path.dirname(path),
                       "." + os.path.basename(path) + ".tmp.npz")
    try:
        np.savez_compressed(
            tmp,
            slugs=np.array(slugs),
            has_shiny=np.array(has_shiny, dtype=bool),
            normal_white=np.stack(normals).astype(np.float32),
            shiny_white=np.stack(shinies).astype(np.float32),
        )
        os.replace(tmp, path)       # 原子替换：中途失败不动旧特征
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass

    return {"count": len(slugs), "elapsed": time.time() - t0,
            "path": path, "total": total}


def update_manifest(features_path=None):
    """同步 manifest.json 里特征文件的大小/hash + 重建时间；无 manifest 则跳过。"""
    man_path = assets.resource_path(assets.MANIFEST)
    if not os.path.exists(man_path):
        return None
    path = features_path or assets.resource_path(assets.FEATURES_FILE)
    try:
        with open(man_path, "r", encoding="utf-8") as fh:
            man = json.load(fh)
    except Exception:
        return None
    files = man.setdefault("files", {})
    files[assets.FEATURES_FILE] = {"size": os.path.getsize(path),
                                   "sha256": _sha256(path)}
    man["features_rebuilt_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    with open(man_path, "w", encoding="utf-8") as fh:
        json.dump(man, fh, ensure_ascii=False, indent=2)
    return man_path
