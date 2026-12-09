"""视频缩略图与媒体可执行程序探测；产物只写工具目录。"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from html import escape

_THUMBNAIL_SLOTS = threading.BoundedSemaphore(2)
NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def resolve_media_binary(name: str, configured: str = "") -> str:
    """自定义路径优先，其次随包 vendor，最后 PATH；绝不静默改成另一个播放器。"""
    if configured and configured.casefold() not in {name.casefold(), (name + ".exe").casefold()}:
        return configured
    exe = name + ".exe" if os.name == "nt" else name
    roots = [getattr(sys, "_MEIPASS", ""), os.path.dirname(sys.executable),
             os.path.dirname(os.path.dirname(os.path.dirname(__file__)))]
    for root in roots:
        if not root:
            continue
        for candidate in (os.path.join(root, "vendor", exe), os.path.join(root, exe)):
            if os.path.isfile(candidate):
                return candidate
    return shutil.which(name) or configured or name


def capabilities() -> dict:
    result = {}
    for name in ("ffmpeg", "ffprobe", "mpv"):
        path = resolve_media_binary(name)
        result[name] = {"available": bool(shutil.which(path) or os.path.isfile(path)), "path": path}
    return result


def placeholder_svg(text: str = "视频") -> str:
    return ("<svg xmlns='http://www.w3.org/2000/svg' width='640' height='360' viewBox='0 0 640 360'>"
            "<rect width='640' height='360' fill='#242432'/><path d='M280 130l100 50-100 50z' fill='#b39ddb'/>"
            f"<text x='320' y='300' text-anchor='middle' fill='#aaa' font-size='20'>{escape(text)}</text></svg>")


THUMBNAIL_CACHE_VERSION = 2


def ensure_thumbnail_cache_version(settings, vdb) -> bool:
    """旧片头缓存只做一次懒迁移：看到时重生成，不全库跑任务。"""
    try:
        current = int(settings.get("thumbnail_cache_version") or 0)
    except (TypeError, ValueError):
        current = 0
    if current >= THUMBNAIL_CACHE_VERSION:
        return False
    vdb.conn.execute("UPDATE videos SET thumb_status='pending',thumb_error=''")
    vdb.conn.commit()
    settings.update(thumbnail_cache_version=THUMBNAIL_CACHE_VERSION)
    return True


def generate_thumbnail(video: dict, data_file_fn, ffmpeg_bin: str = "ffmpeg",
                       force: bool = False) -> tuple[str, str]:
    """返回 (状态, 路径或错误)。失败写状态，避免墙每次刷新都重复解码。"""
    if video.get("thumb_status") == "ok" and video.get("thumb_path") \
            and os.path.isfile(video["thumb_path"]) and not force:
        return "ok", video["thumb_path"]
    if video.get("thumb_status") == "error" and not force:
        return "error", video.get("thumb_error") or "缩略图失败"
    try:
        out_dir = data_file_fn("video_thumbs")
        os.makedirs(out_dir, exist_ok=True)
        final = os.path.join(out_dir, f"video_{video['id']}.jpg")
        temp = os.path.join(out_dir, f"video_{video['id']}.tmp.jpg")
        duration = float(video.get("duration_seconds") or 0)
        # 跳过 OP/片头广告；固定中点避免每次随机换封面，未知时长回退到 30 秒。
        seconds = max(0.0, duration * 0.5 - 0.1) if duration > 0 else 30.0
        with _THUMBNAIL_SLOTS:
            result = subprocess.run([
                resolve_media_binary("ffmpeg", ffmpeg_bin), "-hide_banner", "-loglevel", "error", "-ss", f"{seconds:.3f}",
                "-i", video["path"], "-frames:v", "1", "-vf", "scale=480:-2",
                "-q:v", "3", "-y", temp], capture_output=True, timeout=25, check=False,
                creationflags=NO_WINDOW)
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
