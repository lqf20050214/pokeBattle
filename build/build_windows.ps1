# Windows packaging (PowerShell, onedir)
# Usage: powershell -ExecutionPolicy Bypass -File build\build_windows.ps1
#
# NOTE: keep this file ASCII-only. Windows PowerShell 5.1 reads BOM-less
# scripts as ANSI (GBK on zh-CN), which mangles non-ASCII comments and can
# break parsing of the following lines.
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
if (-not (Test-Path (Join-Path $root "run.py"))) { throw "cannot locate repo root: $root" }
Set-Location $root

$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }

Write-Host "[..] installing build deps"
& $py -m pip install -r requirements-build.txt --disable-pip-version-check -q --timeout 60 --retries 3
if ($LASTEXITCODE -ne 0) { throw "pip install failed: $LASTEXITCODE" }

# interrupted pip runs can leave temp dirs (pip-metadata-*, pip-unpack-*, ...) in cwd
Get-ChildItem -Path $root -Directory -Filter "pip-*" -ErrorAction SilentlyContinue | ForEach-Object {
    Remove-Item -Path $_.FullName -Recurse -Force -ErrorAction SilentlyContinue
}

Write-Host "[..] building (onedir)"
& $py -m PyInstaller --noconfirm --clean --distpath (Join-Path $root "dist") --workpath (Join-Path $root "build\_work") (Join-Path $root "build\pkbattle.spec")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed: $LASTEXITCODE" }

# config/ must sit next to pkbattle.exe: config.py resolves ROOT three levels up
# from _internal/pkbattle/config.py, and the app writes rois.json/db back at runtime.
$appDir = Join-Path (Join-Path $root "dist") "pkbattle"
$dstCfg = Join-Path $appDir "config"
if (Test-Path $dstCfg) { Remove-Item $dstCfg -Recurse -Force }
Copy-Item (Join-Path $root "config") $dstCfg -Recurse

Write-Host "-> dist/pkbattle/pkbattle.exe"
Write-Host "   ship the whole dist/pkbattle folder as a zip"
