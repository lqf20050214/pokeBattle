@echo off
REM ============================================================
REM  pokeBattle one-click packaging (builds dist\pkbattle)
REM  Double-click this file or run from a terminal.
REM ============================================================
setlocal
chcp 65001 >nul
cd /d "%~dp0"

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0build\build_windows.ps1" %*
set "RC=%ERRORLEVEL%"

echo ------------------------------------------------------------
if not "%RC%"=="0" (
    echo [X] build failed, exit code %RC%
) else (
    echo [ok] distribution folder: %~dp0dist\pkbattle
    echo      zip the whole folder yourself to distribute
)
echo.
pause
endlocal
