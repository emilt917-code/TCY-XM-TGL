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
