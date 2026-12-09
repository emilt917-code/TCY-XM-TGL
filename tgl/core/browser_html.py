"""用真实 Chrome/Edge 获取公开页面；只写工具目录，不自动处理任何验证。"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import threading

from .media_tools import NO_WINDOW

MAX_BROWSER_HTML_BYTES = 8 * 1024 * 1024
_BROWSER_LOCK = threading.Lock()


def find_browser(explicit_path: str = "") -> str:
    candidates = [explicit_path, os.environ.get("TGL_BROWSER_PATH", "")]
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA", "")
        candidates += [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            os.path.join(local, r"Google\Chrome\Application\chrome.exe"),
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ]
    else:
        candidates += [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            shutil.which("google-chrome") or "",
            shutil.which("chromium") or "",
            shutil.which("microsoft-edge") or "",
        ]
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return str(candidate)
    raise ValueError("未找到本机 Chrome/Edge，请先安装；普通 HTTP 可用时不受影响，也可用浏览器 HTML 离线导入")


def fetch_browser_html(url: str, profile_dir: str, browser_path: str = "", timeout: int = 40) -> str:
    if not str(url).lower().startswith(("https://", "http://")):
        raise ValueError("浏览器抓取仅允许 HTTP(S) 页面")
    browser = find_browser(browser_path)
    Path(profile_dir).mkdir(parents=True, exist_ok=True)
    args = [
        browser, "--headless=new", "--disable-gpu", "--disable-extensions",
        "--disable-background-networking", "--disable-component-update", "--disable-sync",
        "--no-first-run", "--no-default-browser-check", "--disable-dev-shm-usage",
        "--virtual-time-budget=4000", f"--user-data-dir={os.path.abspath(profile_dir)}",
        "--dump-dom", str(url),
    ]
    with _BROWSER_LOCK:
        try:
            result = subprocess.run(args, capture_output=True, timeout=timeout, check=False,
                                    creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired as e:
            raise ValueError(f"浏览器获取页面超过 {timeout} 秒") from e
        except OSError as e:
            raise ValueError(f"浏览器启动失败：{e}") from e
    if result.returncode != 0:
        error = (result.stderr or b"").decode("utf-8", "replace").strip()
        raise ValueError(f"浏览器获取失败：{error[:300] or result.returncode}")
    if len(result.stdout) > MAX_BROWSER_HTML_BYTES:
        raise ValueError("浏览器页面超过 8MB 上限")
    raw = result.stdout.decode("utf-8", "replace")
    if not raw.strip():
        raise ValueError("浏览器未返回页面内容")
    return raw
