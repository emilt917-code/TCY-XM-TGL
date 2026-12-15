"""把库内图片设为系统桌面背景；原图只读，派生物只写工具目录。"""
from __future__ import annotations

import os
import subprocess
import sys

from PIL import Image


def prepare_wallpaper(source: str, image_id: int, cache_dir: str,
                      platform: str | None = None) -> str:
    """Windows 使用首帧 BMP，macOS 使用首帧 PNG，避免 GIF/透明格式兼容差异。"""
    platform = platform or sys.platform
    if platform not in ("win32", "darwin"):
        raise ValueError("当前系统暂未支持设为桌面背景；Windows 与 macOS 可用")
    os.makedirs(cache_dir, exist_ok=True)
    extension = ".bmp" if platform == "win32" else ".png"
    target = os.path.join(cache_dir, f"image_{int(image_id)}{extension}")
    temporary = target + f".{os.getpid()}.tmp"
    try:
        with Image.open(source) as opened:
            opened.seek(0)
            frame = opened.convert("RGB") if platform == "win32" else opened.convert("RGBA")
            # Pillow 按扩展名识别临时文件，显式格式保证 .tmp 也能原子生成。
            frame.save(temporary, format="BMP" if platform == "win32" else "PNG")
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
    return target


def apply_wallpaper(path: str, platform: str | None = None, runner=None) -> None:
    platform = platform or sys.platform
    if platform == "win32":
        import ctypes
        # SPI_SETDESKWALLPAPER=20；UPDATEINIFILE|SENDCHANGE=3，刷新并保留设置。
        if not ctypes.windll.user32.SystemParametersInfoW(20, 0, path, 3):
            raise OSError("Windows 拒绝设置桌面背景")
        return
    if platform == "darwin":
        script = (
            "on run argv\n"
            "tell application \"System Events\" to set picture of every desktop "
            "to (POSIX file (item 1 of argv))\n"
            "end run"
        )
        run = runner or subprocess.run
        completed = run(["osascript", "-e", script, "--", path],
                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                        text=True, timeout=20, check=False)
        if completed.returncode:
            raise OSError((completed.stderr or "macOS 设置桌面背景失败").strip())
        return
    raise ValueError("当前系统暂未支持设为桌面背景；Windows 与 macOS 可用")
