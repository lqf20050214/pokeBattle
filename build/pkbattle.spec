# -*- mode: python ; coding: utf-8 -*-
"""pokeBattle — Windows onedir 打包配置。

产物结构:
    dist/pkbattle/
        pkbattle.exe
        config/                     <- 构建后由 build_windows.ps1/sh 从仓库复制
        _internal/
            pkbattle/resources/{models,calc,templates,team}
            py_mini_racer/{mini_racer.dll,icudtl.dat}

路径约定（不改业务代码）:
  * 资源: 源码用 __file__ 相对定位, 所以必须落到 _internal/pkbattle/resources;
  * 配置: config.py 的 ROOT 从 config.py 上溯三级 = exe 同级目录,
    因此 config/ 必须放在 exe 旁边 —— 而且 ROI 标定/数据管理要写回它,
    塞进 _internal 反而会让只读安装/覆盖升级出问题。
"""
import os

from PyInstaller.utils.hooks import collect_dynamic_libs

ROOT = os.path.abspath(os.path.join(SPECPATH, os.pardir))
SRC = os.path.join(ROOT, "src")
RES = os.path.join(SRC, "pkbattle", "resources")

datas = [
    (os.path.join(RES, "models"), "pkbattle/resources/models"),
    (os.path.join(RES, "calc"), "pkbattle/resources/calc"),
    (os.path.join(RES, "templates"), "pkbattle/resources/templates"),
    (os.path.join(RES, "team"), "pkbattle/resources/team"),
]

# py_mini_racer 在 PyInstaller 环境下只从 sys._MEIPASS/py_mini_racer 找
# mini_racer.dll + icudtl.dat（见 _dll.py::_open_dll），不做 hook 就必定丢。
import py_mini_racer  # noqa: E402

_MR_DIR = os.path.dirname(os.path.abspath(py_mini_racer.__file__))
datas += [
    (os.path.join(_MR_DIR, "mini_racer.dll"), "py_mini_racer"),
    (os.path.join(_MR_DIR, "icudtl.dat"), "py_mini_racer"),
]

# onnxruntime 的 providers 动态库不一定被自动带上。
binaries = collect_dynamic_libs("onnxruntime")

hiddenimports = [
    # capture.py 里是函数内 import, 显式列出更稳
    "win32gui", "win32ui", "win32con", "win32api",
    "py_mini_racer",
]

excludes = [
    # 只用于「找不到内置模型时去 rapidocr 包里碰运气」, 而 v4 模型已内置;
    # 打进来会平白多几十 MB, 且 3.x 的模型本来也对不上。
    "rapidocr",
    "torch", "matplotlib", "pandas", "scipy", "IPython", "pytest",
    # 旧 Tk 界面已删除；显式排除，避免 tcl/tk 运行库被误收进包（约 10MB）
    "tkinter", "_tkinter",
    # PySide6 只用到 QtCore/QtGui/QtWidgets；其余子模块（若环境里存在）排除,
    # 减小体积。QtWebEngine 在 pyside6-essentials 里本来就没有。
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
    "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets",
    "PySide6.QtPdf", "PySide6.QtDesigner", "PySide6.QtSql",
    "PySide6.QtTest", "PySide6.QtMultimedia",
]

a = Analysis(
    [os.path.join(ROOT, "run.py")],
    pathex=[SRC],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="pkbattle",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="pkbattle",
)
