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
.venv\Scripts\python -m PyInstaller --onefile --windowed --name TGL --add-data "tgl\web\templates;tgl\web\templates" --add-data "tgl\web\static;tgl\web\static" --add-data "CHANGELOG.md;." run.py
if errorlevel 1 (
    echo.
    echo [ERROR] PyInstaller failed.
    pause
    exit /b 1
)
echo.
echo Build done: dist\TGL.exe
pause
