"""构建队伍识别资源（P0）。

做的事（一次性，之后运行时不再需要 torch）：

    1. 从 PokePilot 复制：db.db / 精灵立绘 / 18 张属性图标 / card_layout.json /
       type_effectiveness.json / manual.json（有就复制）
    2. 导出 ResNet50（去掉 fc）→ resources/team/resnet50_feat.onnx
    3. 用**同一个 ONNX**对非 mega 参考精灵算特征 → champions_features.npz
       （保证与运行时预处理一致，否则排序会漂）
    4. 写 manifest.json

用法（在 pokeBattle 目录下）：
    .venv\\Scripts\\python.exe tools\\build_team_assets.py
    .venv\\Scripts\\python.exe tools\\build_team_assets.py --pokepilot D:\\workproject\\pokepilot
    .venv\\Scripts\\python.exe tools\\build_team_assets.py --skip-copy --skip-export
    可选：--torch-python <装了 torch 的 python.exe>
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, "src")
sys.path.insert(0, SRC)

try:
    import cv2  # noqa: F401  (依赖自检，缺了给友好提示)
    import numpy as np  # noqa: F401
except ImportError:
    sys.exit("需要先安装依赖（opencv-python / numpy）：run start.bat 或 pip install -r requirements.txt")

from pkbattle.team import assets, feature_build  # noqa: E402

TYPE_DIR = os.path.join("sprites", "sprites", "types", "generation-ix",
                        "scarlet-violet", "small")


def _sha256(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def _copy(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(src, dst)
    print("  copy %s -> %s" % (os.path.basename(src), os.path.relpath(dst, ROOT)))


def detect_pokepilot_dir(cli):
    if cli:
        return cli
    if os.environ.get("POKEPILOT_DIR"):
        return os.environ["POKEPILOT_DIR"]
    try:
        import json as _json
        with open(os.path.join(ROOT, "config", "teams.json"), "r", encoding="utf-8") as fh:
            d = _json.load(fh).get("pokepilot_dir")
        if d and os.path.isdir(d):
            return d
    except Exception:
        pass
    for cand in (r"D:\workproject\pokepilot", os.path.expanduser("~/pokepilot")):
        if os.path.isdir(cand):
            return cand
    return ""


def detect_torch_python(cli, pokepilot):
    if cli:
        return cli
    if os.environ.get("PKBATTLE_TORCH_PYTHON"):
        return os.environ["PKBATTLE_TORCH_PYTHON"]
    cand = os.path.join(pokepilot, "pokepilot-release", "python", "python.exe")
    if os.path.exists(cand):
        return cand
    return sys.executable


def copy_assets(pokepilot):
    print("[1/4] 复制数据/立绘/属性图标 …")
    res = assets.team_resource_dir()
    os.makedirs(res, exist_ok=True)

    db_src = os.path.join(pokepilot, "db", "db.db")
    if not os.path.exists(db_src):
        sys.exit("找不到 db.db: %s" % db_src)
    _copy(db_src, assets.resource_path(assets.DB_FILE))

    layout_src = os.path.join(pokepilot, "pokepilot", "config", "card_layout.json")
    if os.path.exists(layout_src):
        _copy(layout_src, assets.resource_path(assets.LAYOUT_FILE))

    eff_src = os.path.join(pokepilot, "data", "type_effectiveness.json")
    if os.path.exists(eff_src):
        _copy(eff_src, assets.resource_path("type_effectiveness.json"))

    manual_src = os.path.join(pokepilot, "data", "manual.json")
    if os.path.exists(manual_src):
        _copy(manual_src, assets.resource_path("manual.json"))

    # 18 张属性图标
    type_src = os.path.join(pokepilot, TYPE_DIR)
    if not os.path.isdir(type_src):
        type_src = os.path.join(pokepilot, "sprites", "sprites", "types",
                                "generation-ix", "scarlet-violet")
    for tid in range(1, 19):
        src = os.path.join(type_src, "%d.png" % tid)
        if os.path.exists(src):
            _copy(src, assets.resource_path("type_icons", "%d.png" % tid))
    icon_dir = assets.resource_path("type_icons")
    print("  属性图标: %d/18" % (len(os.listdir(icon_dir)) if os.path.isdir(icon_dir) else 0))

    for folder in ("champions", "champions_shiny",
                   "champions_features", "champions_features_shiny"):
        src_dir = os.path.join(pokepilot, "sprites", folder)
        if not os.path.isdir(src_dir):
            continue
        dst_dir = assets.resource_path("sprites", folder)
        os.makedirs(dst_dir, exist_ok=True)
        n = 0
        for name in os.listdir(src_dir):
            if not name.lower().endswith(".png"):
                continue
            _copy(os.path.join(src_dir, name), os.path.join(dst_dir, name))
            n += 1
        print("  %s: %d 张" % (folder, n))


def export_onnx(torch_python, pokepilot):
    out = assets.resource_path(assets.MODEL_FILE)
    if os.path.exists(out):
        print("[2/4] ONNX 已存在，跳过导出：%s" % out)
        return
    print("[2/4] 导出 ResNet50 ONNX（torch=%s）…" % torch_python)
    helper = os.path.join(HERE, "_export_resnet50.py")
    torch_home = os.path.join(pokepilot, "models", "torch")
    cmd = [torch_python, helper, out, "--torch-home", torch_home]
    proc = subprocess.run(cmd, cwd=ROOT)
    if proc.returncode != 0 or not os.path.exists(out):
        sys.exit("ONNX 导出失败（返回码 %s）。请检查 --torch-python 是否装了 torch/torchvision/onnx。"
                 % proc.returncode)


def build_features(pokepilot=None, batch=8):
    """生成参考特征（实现见 pkbattle.team.feature_build，UI 按钮复用同一份）。"""
    print("[3/4] 生成参考精灵特征（白底口径）…")
    entries = feature_build.collect_entries()
    print("  参考精灵: %d 只（普通+闪光）" % len(entries))
    if not entries:
        sys.exit("没有可用的参考精灵：请先执行复制资源（去掉 --skip-copy）")

    def on_progress(done, total, group):
        if done >= total or done % (batch * 4) == 0:
            print("  特征 %d/%d" % (done, total))

    res = feature_build.rebuild_features(batch=batch, progress=on_progress)
    print("  已写 %s（%d 只，%.1fs）"
          % (assets.FEATURES_FILE, res["count"], res["elapsed"]))


def write_manifest(pokepilot):
    print("[4/4] 写 manifest …")
    res = assets.team_resource_dir()
    files = {}
    for name in (assets.DB_FILE, assets.MODEL_FILE, assets.FEATURES_FILE,
                 assets.LAYOUT_FILE, "type_effectiveness.json"):
        path = assets.resource_path(name)
        if os.path.exists(path):
            files[name] = {"size": os.path.getsize(path), "sha256": _sha256(path)}
    sprite_counts = {}
    for folder in ("champions", "champions_shiny"):
        d = assets.resource_path("sprites", folder)
        sprite_counts[folder] = len(os.listdir(d)) if os.path.isdir(d) else 0
    manifest = {
        "version": 1,
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "pokepilot_source": os.path.abspath(pokepilot),
        "files": files,
        "sprites": sprite_counts,
        "notes": "resnet50_feat.onnx + champions_features.npz 必须同一次构建生成",
    }
    path = assets.resource_path(assets.MANIFEST)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2)
    print("  完成：%s" % path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pokepilot", default="")
    ap.add_argument("--torch-python", default="")
    ap.add_argument("--skip-copy", action="store_true")
    ap.add_argument("--skip-export", action="store_true")
    ap.add_argument("--skip-features", action="store_true")
    args = ap.parse_args()

    pokepilot = detect_pokepilot_dir(args.pokepilot)
    if not pokepilot or not os.path.isdir(pokepilot):
        sys.exit("找不到 PokePilot 目录，请用 --pokepilot 指定")

    if not args.skip_copy:
        copy_assets(pokepilot)
    if not args.skip_export:
        export_onnx(detect_torch_python(args.torch_python, pokepilot), pokepilot)
    if not args.skip_features:
        build_features(pokepilot)
    write_manifest(pokepilot)
    print("\n全部完成。运行 pokeBattle 即可使用队伍面板。")


if __name__ == "__main__":
    main()
