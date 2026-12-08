"""书签缩略图：按需后台生成，缓存只写工具目录，GET 不同步解码。"""
from __future__ import annotations

import os
import queue
import subprocess
import threading
import uuid

from .media_tools import _THUMBNAIL_SLOTS, NO_WINDOW, resolve_media_binary


def cached_bookmark_thumb(video: dict, bookmark: dict) -> bool:
    try:
        return bookmark.get("thumb_status") == "ok" and bool(bookmark.get("thumb_path")) \
            and float(bookmark.get("thumb_source_mtime") or 0) == float(video.get("file_mtime") or 0) \
            and os.path.isfile(bookmark["thumb_path"])
    except (OSError, TypeError, ValueError):
        return False


def generate_bookmark_thumbnail(video: dict, bookmark: dict, data_file_fn,
                                ffmpeg_bin: str = "ffmpeg", force: bool = False) -> tuple[str, str]:
    if not force and cached_bookmark_thumb(video, bookmark):
        return "ok", bookmark["thumb_path"]
    if not force and bookmark.get("thumb_status") == "error":
        return "error", bookmark.get("thumb_error") or "书签缩略图失败"
    out_dir = data_file_fn("bookmark_thumbs")
    os.makedirs(out_dir, exist_ok=True)
    final = os.path.join(out_dir, f"bookmark_{bookmark['id']}.jpg")
    temp = os.path.join(out_dir, f"bookmark_{bookmark['id']}_{uuid.uuid4().hex}.tmp.jpg")
    try:
        with _THUMBNAIL_SLOTS:
            result = subprocess.run([
                resolve_media_binary("ffmpeg", ffmpeg_bin), "-hide_banner", "-loglevel", "error",
                "-ss", f"{max(0.0, float(bookmark['seconds'])):.3f}", "-i", video["path"],
                "-frames:v", "1", "-vf", "scale=240:-2", "-q:v", "3", "-y", temp],
                capture_output=True, timeout=25, check=False, creationflags=NO_WINDOW)
        if result.returncode != 0 or not os.path.isfile(temp) or os.path.getsize(temp) == 0:
            message = (result.stderr or b"").decode("utf-8", "replace").strip()
            raise RuntimeError(message[:200] or "FFmpeg 未生成书签图片")
        os.replace(temp, final)
        return "ok", final
    except FileNotFoundError:
        return "error", f"未找到 FFmpeg：{ffmpeg_bin}"
    except subprocess.TimeoutExpired:
        return "error", "书签缩略图超过 25 秒"
    except (OSError, RuntimeError, ValueError) as e:
        return "error", str(e)[:200]
    finally:
        try:
            if os.path.exists(temp):
                os.unlink(temp)
        except OSError:
            pass


class BookmarkThumbRunner:
    def __init__(self, vdb, data_file_fn, workers: int = 2):
        self.vdb = vdb
        self.data_file_fn = data_file_fn
        self.workers = workers
        self._queue = queue.Queue()
        self._pending = set()
        self._lock = threading.Lock()
        self._db_lock = threading.RLock()
        self._started = False

    def ensure(self, video_id: int, bookmark_id: int, force: bool = False):
        key = (int(video_id), int(bookmark_id))
        with self._db_lock:
            video = self.vdb.get(video_id)
            bookmark = self.vdb.bookmark(video_id, bookmark_id)
        if not video or not bookmark:
            return
        same_source = float(bookmark.get("thumb_source_mtime") or 0) == float(video.get("file_mtime") or 0)
        if not force and (cached_bookmark_thumb(video, bookmark) or (bookmark.get("thumb_status") == "error" and same_source)):
            return
        with self._lock:
            if key in self._pending:
                return
            self._pending.add(key)
            self._queue.put((key, force))
            if not self._started:
                self._started = True
                for index in range(self.workers):
                    threading.Thread(target=self._run, daemon=True,
                                     name=f"tgl-bookmark-thumb-{index}").start()

    def _run(self):
        while True:
            (video_id, bookmark_id), force = self._queue.get()
            try:
                with self._db_lock:
                    video = self.vdb.get(video_id)
                    bookmark = self.vdb.bookmark(video_id, bookmark_id)
                if video and bookmark:
                    status, value = generate_bookmark_thumbnail(video, bookmark, self.data_file_fn, force=force)
                    with self._db_lock:
                        self.vdb.set_bookmark_thumb(video_id, bookmark_id, status, value,
                                                    float(video.get("file_mtime") or 0))
            finally:
                with self._lock:
                    self._pending.discard((video_id, bookmark_id))
                self._queue.task_done()

    def status(self, video_id: int, bookmark_id: int) -> dict:
        with self._db_lock:
            bookmark = self.vdb.bookmark(video_id, bookmark_id)
            video = self.vdb.get(video_id)
        if not bookmark or not video:
            return {"status": "missing", "pending": False, "url": "", "error": ""}
        key = (int(video_id), int(bookmark_id))
        with self._lock:
            queued = key in self._pending
        cached = cached_bookmark_thumb(video, bookmark)
        return {"status": "pending" if queued else ("ok" if cached else bookmark.get("thumb_status", "pending")),
                "pending": queued, "url": f"/bookmark_thumb/{video_id}/{bookmark_id}" if cached else "",
                "error": bookmark.get("thumb_error") or ""}
