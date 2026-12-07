@echo off
REM TGL build script for Windows (ASCII only)
REM Requires Python 3.11+ in PATH

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] python not found in PATH.
    pause
    exit /b 1
)

python --version
if not exist .venv (
    python -m venv .venv
)
.venv\Scripts\python -m pip install -i https://mirrors.aliyun.com/pypi/simple/ -r requirements.txt
taskkill /f /im TGL.exe >nul 2>nul
REM 媒体程序随包：缺失先准备官方 x64 资产，失败则禁止产出假完整包。
if not exist vendor\mpv.exe goto prepare_media
if not exist vendor\ffmpeg.exe goto prepare_media
if not exist vendor\ffprobe.exe goto prepare_media
goto media_ready
:prepare_media
powershell -NoProfile -ExecutionPolicy Bypass -File prepare_media_win.ps1
if errorlevel 1 (
    echo [ERROR] Media preparation failed. No package was produced.
    pause
    exit /b 1
)
:media_ready
REM TCY 2026-12-04：改用 TGL.spec 打包（唯一权威，不再命令行覆盖 spec）
REM spec 内含 psutil hiddenimports + CHANGELOG data + 无 BUNDLE，避免运行状态空/版本信息缺失
REM 清 build 缓存+--clean：依赖变更时旧 Analysis toc 会复用导致新库打不进（2026-12-04 psutil 事故，假 Build complete 437ms）
if exist build rmdir /s /q build
.venv\Scripts\python -m PyInstaller --clean TGL.spec
if errorlevel 1 (
    echo.
    echo [ERROR] PyInstaller failed.
    pause
    exit /b 1
)
echo.
echo Build done: dist\TGL.exe
pause
