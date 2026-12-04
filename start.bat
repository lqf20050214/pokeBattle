@echo off
REM ============================================================
REM  pokeBattle launcher (self-healing)
REM  - uses .venv when healthy; no system Python needed
REM  - rebuilds .venv if its base Python was moved/removed
REM  - installs deps only when requirements.txt changed
REM  - verifies imports before launching
REM ============================================================
setlocal EnableExtensions
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"
title pokeBattle

echo ============================================================
echo   pokeBattle  -  Pokemon battle realtime recognizer (demo)
echo ============================================================
echo.

set "VENV_PY=.venv\Scripts\python.exe"
set "PY_CMD="
set "VENV_OK="

if not exist "requirements.txt" (
    echo [X] requirements.txt is missing next to start.bat.
    pause
    exit /b 1
)

REM ---------- 0. force rebuild / custom python ----------
if /I "%PKBATTLE_RECREATE%"=="1" (
    echo [..] PKBATTLE_RECREATE=1 - will rebuild .venv
    goto :rebuild
)

REM ---------- 1. is the existing venv usable? ----------
if exist "%VENV_PY%" (
    "%VENV_PY%" -c "import sys" >nul 2>nul
    if not errorlevel 1 set "VENV_OK=1"
)

if defined VENV_OK goto :deps
if exist ".venv" (
    echo [!!] .venv exists but cannot start - it will be rebuilt.
    echo      This usually means the base Python was moved or removed.
)

:rebuild
REM ---------- 2. locate a python that can create a venv ----------
if defined PKBATTLE_PYTHON call :probe_path "%PKBATTLE_PYTHON%"
if defined PY_CMD goto :make_venv

call :probe_cmd "py -3"
if defined PY_CMD goto :make_venv

REM known per-user / system installs
for %%V in (314 313 312 311 310 39) do (
    if not defined PY_CMD call :probe_path "%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe"
    if not defined PY_CMD call :probe_path "C:\Python%%V\python.exe"
    if not defined PY_CMD call :probe_path "D:\Python%%V\python.exe"
)
if not defined PY_CMD call :probe_path "D:\tools\python3.14\python.exe"
if not defined PY_CMD call :probe_path "%~dp0runtime\python\python.exe"

REM DSH bundled runtime (works when only DeepSeek Harness is installed)
for /d %%D in ("%USERPROFILE%\.dsh\dsh-runtimes\*") do (
    if not defined PY_CMD call :probe_path "%%~fD\dependencies\python\python.exe"
)

REM PATH python / python3, but skip the Windows Store alias
for /f "delims=" %%P in ('where python 2^>nul') do (
    if not defined PY_CMD call :probe_where "%%P"
)
for /f "delims=" %%P in ('where python3 2^>nul') do (
    if not defined PY_CMD call :probe_where "%%P"
)

if not defined PY_CMD (
    echo [X] No usable Python 3.9+ found.
    echo.
    echo     Install Python 3.12/3.13/3.14 from:
    echo       https://www.python.org/downloads/windows/
    echo     During setup check "Add python.exe to PATH".
    echo.
    echo     If Python is in a custom folder, set:
    echo       set PKBATTLE_PYTHON=C:\path\to\python.exe
    echo     then run start.bat again.
    echo.
    pause
    exit /b 1
)

:make_venv
echo [ok] python: %PY_CMD%
echo [..] creating virtual env .venv ...
if not exist ".venv" goto :create_venv
set "BAK=.venv.broken"
if exist "%BAK%" set "BAK=.venv.broken_%RANDOM%"
echo [..] moving broken .venv to %BAK%
move ".venv" "%BAK%" >nul
if exist ".venv" (
    echo [X] cannot move .venv - close other pokeBattle windows and retry.
    pause
    exit /b 1
)
:create_venv
%PY_CMD% -m venv .venv
if not exist "%VENV_PY%" (
    echo [X] failed to create .venv
    pause
    exit /b 1
)
"%VENV_PY%" -m pip --version >nul 2>nul
if errorlevel 1 (
    echo [X] .venv was created without pip. Reinstall Python with ensurepip.
    pause
    exit /b 1
)
echo [ok] .venv created

:deps
echo [ok] .venv found
"%VENV_PY%" -c "import sys; print('[ok] python', sys.version.split()[0])" 2>nul
"%VENV_PY%" -m pip --version >nul 2>nul
if errorlevel 1 (
    echo [X] pip is not available in .venv. Delete .venv and run start.bat again.
    pause
    exit /b 1
)

REM ---------- 3. install deps only if requirements changed ----------
set "NEED_INSTALL="
if not exist ".venv\.reqs.snapshot" (
    set "NEED_INSTALL=1"
) else (
    fc /b "requirements.txt" ".venv\.reqs.snapshot" >nul 2>nul
    if errorlevel 1 set "NEED_INSTALL=1"
)

if defined NEED_INSTALL (
    echo [..] installing dependencies ^(first run: 2-5 min^) ...
    REM 默认走清华镜像；想换源/走官方源，先 set PIP_INDEX_URL=... 再运行
    if not defined PIP_INDEX_URL set "PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple"
    if not defined PIP_TRUSTED_HOST set "PIP_TRUSTED_HOST=pypi.tuna.tsinghua.edu.cn"
    "%VENV_PY%" -m pip install --upgrade pip --disable-pip-version-check -q --timeout 60 --retries 3
    "%VENV_PY%" -m pip install -r requirements.txt --disable-pip-version-check --timeout 60 --retries 3
    if errorlevel 1 (
        echo.
        echo [X] dependency install failed. See errors above.
        echo     If the network is unavailable, connect once and rerun.
        echo     If PyPI is slow, set a mirror first, for example:
        echo       set PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
        pause
        exit /b 1
    )
    copy /y "requirements.txt" ".venv\.reqs.snapshot" >nul
    echo [ok] dependencies installed
) else (
    echo [ok] dependencies up to date
)

REM ---------- 3b. verify imports ----------
"%VENV_PY%" -c "import cv2, numpy, onnxruntime, PIL, mss, PySide6" >nul 2>nul
if errorlevel 1 (
    echo.
    echo [X] dependency check failed. Run this to see the exact error:
    echo     .venv\Scripts\python.exe -c "import cv2, numpy, onnxruntime, PIL, mss, PySide6"
    echo.
    echo     If it mentions cv2 or numpy, delete .venv and run start.bat again.
    pause
    exit /b 1
)
"%VENV_PY%" -m pip check >nul 2>nul
if errorlevel 1 (
    echo [!!] pip check reports broken dependencies:
    echo      .venv\Scripts\python.exe -m pip check
)

REM ---------- 4. launch (no console window) ----------
echo [..] starting app ...
REM 默认用 pythonw 启动，主界面直接出现，不保留命令行窗口/图标。
REM 调试时可先 set PKBATTLE_CONSOLE=1 再运行 start.bat。
if /I "%PKBATTLE_CONSOLE%"=="1" goto :console_launch
if exist ".venv\Scripts\pythonw.exe" (
    start "" /b "%~dp0.venv\Scripts\pythonw.exe" "%~dp0run.py" %*
    exit /b 0
)

:console_launch
"%VENV_PY%" run.py %*
set "RC=%errorlevel%"
echo ------------------------------------------------------------
if not "%RC%"=="0" (
    echo.
    echo [X] app exited with code %RC%
    pause
    exit /b %RC%
)
exit /b 0

REM ============================================================
REM helpers
REM ============================================================
:probe_cmd
set "CAND=%~1"
%CAND% -m venv --help >nul 2>nul
if errorlevel 1 exit /b 1
set "PY_CMD=%CAND%"
exit /b 0

:probe_path
if not exist "%~1" exit /b 1
"%~1" -m venv --help >nul 2>nul
if errorlevel 1 exit /b 1
set "PY_CMD="%~1""
exit /b 0

:probe_where
echo(%~1 | find /i "WindowsApps" >nul
if not errorlevel 1 exit /b 1
call :probe_path "%~1"
exit /b 0
