#!/usr/bin/env bash
# macOS 打包 (必须在 Mac 上执行)
set -e
pip install -r requirements.txt
pip install pyinstaller
# 推荐 --onedir: .app bundle 启动快(onefile 要解压 50MB, 慢 3~5s)
pyinstaller --noconfirm --onedir --windowed --name pkbattle run.py
echo "-> dist/pkbattle.app"
echo
echo "⚠️ 首次运行需授权:"
echo "   系统设置 → 隐私与安全性 → 屏幕录制     (给 pkbattle)"
echo "   系统设置 → 隐私与安全性 → 辅助功能     (给 pkbattle, pyautogui 需要)"
echo "   未签名分发还需 codesign + 公证, 否则 Gatekeeper 拦截"
