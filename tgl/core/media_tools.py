"""视频缩略图与媒体可执行程序探测；产物只写工具目录。"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
from html import escape

_THUMBNAIL_SLOTS = threading.BoundedSemaphore(2)


def capabilities() -> dict:
    return {name: {"available": bool(shutil.which(name)), "path": shutil.which(name) or ""}
            for name in ("ffmpeg", "ffprobe", "mpv")}


def placeholder_svg(text: str = "视频") -> str:
    return ("<svg xmlns='http://www.w3.org/2000/svg' width='640' height='360' viewBox='0 0 640 360'>"
            "<rect width='640' height='360' fill='#242432'/><path d='M280 130l100 50-100 50z' fill='#b39ddb'/>"
            f"<text x='320' y='300' text-anchor='middle' fill='#aaa' font-size='20'>{escape(text)}</text></svg>")


def generate_thumbnail(video: dict, data_file_fn, ffmpeg_bin: str = "ffmpeg",
                       force: bool = False) -> tuple[str, str]:
    """返回 (状态, 路径或错误)。失败写状态，避免墙每次刷新都重复解码。"""
    if video.get("thumb_path") and os.path.isfile(video["thumb_path"]) and not force:
        return "ok", video["thumb_path"]
    if video.get("thumb_status") == "error" and not force:
        return "error", video.get("thumb_error") or "缩略图失败"
    try:
        out_dir = data_file_fn("video_thumbs")
        os.makedirs(out_dir, exist_ok=True)
        final = os.path.join(out_dir, f"video_{video['id']}.jpg")
        temp = os.path.join(out_dir, f"video_{video['id']}.tmp.jpg")
        seconds = max(0.0, min(10.0, (video.get("duration_seconds") or 0) * 0.1))
        with _THUMBNAIL_SLOTS:
            result = subprocess.run([
                ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-ss", f"{seconds:.3f}",
                "-i", video["path"], "-frames:v", "1", "-vf", "scale=480:-2",
                "-q:v", "3", "-y", temp], capture_output=True, timeout=25, check=False)
        if result.returncode != 0 or not os.path.isfile(temp) or os.path.getsize(temp) == 0:
            err = (result.stderr or b"").decode("utf-8", "replace").strip()
            raise RuntimeError(err[:200] or "FFmpeg 未生成有效图片")
        os.replace(temp, final)
        return "ok", final
    except FileNotFoundError:
        return "error", f"未找到 FFmpeg：{ffmpeg_bin}"
    except subprocess.TimeoutExpired:
        return "error", "FFmpeg 缩略图超过 25 秒"
    except (OSError, RuntimeError) as e:
        return "error", str(e)[:200]
