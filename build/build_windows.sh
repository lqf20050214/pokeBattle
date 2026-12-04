#!/usr/bin/env bash
# Windows 打包 (onedir) —— 在 Git Bash / WSL 里执行
set -e

cd "$(dirname "$0")/.."

PY=".venv/Scripts/python.exe"
[ -x "$PY" ] || PY="python"

"$PY" -m pip install -r requirements-build.txt --disable-pip-version-check -q --timeout 60 --retries 3
"$PY" -m PyInstaller --noconfirm --clean \
    --distpath dist \
    --workpath build/_work \
    build/pkbattle.spec

# config 必须和 exe 同级（config.py 的 ROOT 上溯三级 + 运行时要写回）
rm -rf dist/pkbattle/config
cp -r config dist/pkbattle/config

echo "-> dist/pkbattle/pkbattle.exe"
echo "   分发时整个 dist/pkbattle 目录压缩成 zip"
