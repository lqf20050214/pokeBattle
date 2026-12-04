"""队伍数据 / 识别。

从 PokePilot 移植（`pokepilot/common` + `pokepilot/data` + `detect_team`），
做了两处替换：
    - 特征提取：torch ResNet50 → ONNX（onnxruntime）
    - 文字识别：EasyOCR → pkbattle 自带的 OnnxRec

运行时只用 onnxruntime / opencv / numpy / sqlite3，不依赖 torch。
"""
from .assets import resource_path, team_resource_dir, resources_available

__all__ = ["resource_path", "team_resource_dir", "resources_available"]
