"""队伍资源路径。

构建产物统一放在 `src/pkbattle/resources/team/`：
    manifest.json              构建信息（版本/文件数/hash/来源）
    db.db                      PokePilot 的 sqlite 数据库
    card_layout.json           我方两页截图的固定像素布局
    resnet50_feat.onnx         ResNet50（去掉 fc）特征提取
    champions_features.npz     参考精灵特征
    type_icons/1.png ... 18.png
    sprites/champions/*.png
    sprites/champions_shiny/*.png

环境变量 `PKBATTLE_TEAM_DIR` 可覆盖目录（测试/多份资源时用）。
"""
import os

# .../pkbattle/team/assets.py -> .../pkbattle/resources/team
_PKG_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DIR = os.path.join(_PKG_DIR, "resources", "team")

MANIFEST = "manifest.json"
DB_FILE = "db.db"
LAYOUT_FILE = "card_layout.json"
MODEL_FILE = "resnet50_feat.onnx"
FEATURES_FILE = "champions_features.npz"


def team_resource_dir():
    return os.environ.get("PKBATTLE_TEAM_DIR") or DEFAULT_DIR


def resource_path(*parts):
    return os.path.join(team_resource_dir(), *parts)


def resources_available():
    """构建产物是否齐全。缺任何一项 → 队伍识别相关功能置灰。"""
    need = (MANIFEST, DB_FILE, LAYOUT_FILE, MODEL_FILE, FEATURES_FILE)
    return all(os.path.exists(resource_path(name)) for name in need)


def missing_resources():
    names = (MANIFEST, DB_FILE, LAYOUT_FILE, MODEL_FILE, FEATURES_FILE)
    return [n for n in names if not os.path.exists(resource_path(n))]
