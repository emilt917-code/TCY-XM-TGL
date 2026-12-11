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
.venv\Scripts\python -m pip install -i https://mirrors.aliyun.com/pypi/simple/ -r requirements-dev.txt
taskkill /f /im TGL.exe >nul 2>nul
REM Media binaries bundled: prepare official x64 assets if missing; abort on failure (no fake complete package).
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
REM TCY 2026-12-04: build via TGL.spec (single source of truth; no CLI overrides).
REM spec includes psutil hiddenimports + CHANGELOG data, no BUNDLE (avoids empty runtime status / missing version info).
REM Clear build dir + --clean: stale Analysis toc would silently skip new deps (2026-12-04 psutil incident, fake 'Build complete' in 437ms).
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
