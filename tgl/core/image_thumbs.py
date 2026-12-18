"""图片库 A：后台缩略图与容量 LRU；只写工具缓存目录。"""
from __future__ import annotations

import hashlib
import os
import threading
import time

from PIL import Image, ImageOps

from .settings import validated_image_thumb_cache_limit


class ImageThumbRunner:
    def __init__(self, idb, settings, data_file_fn):
        self.idb = idb
        self.settings = settings
        self.root = data_file_fn("image_thumbs")
        os.makedirs(self.root, exist_ok=True)
        self._lock = threading.RLock()
        self._queue = []
        self._queued = set()
        self._cancelled = set()
        self._thread = None
        self._last_prune = {"deleted": 0, "freed_bytes": 0}

    def cancel(self, image_id):
        with self._lock:
            self._cancelled.add(image_id)
            self._queue = [item for item in self._queue if item != image_id]
            self._queued.discard(image_id)

    def ensure(self, image_id):
        with self._lock:
            self._cancelled.discard(image_id)
            if image_id in self._queued:
                return
            self._queued.add(image_id)
            self._queue.append(image_id)
            if not self._thread or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, daemon=True, name="tgl-image-thumbs")
                self._thread.start()

    def _run(self):
        while True:
            with self._lock:
                if not self._queue:
                    return
                image_id = self._queue.pop(0)
                self._queued.discard(image_id)
            with self._lock:
                if image_id in self._cancelled:
                    continue
            image = self.idb.get(image_id)
            if not image or image.get("status") == "deleted":
                continue
            if not os.path.isfile(image["path"]):
                self.idb.set_scan_result(image_id, status="error", error="原图不存在")
                continue
            try:
                digest = hashlib.sha256(f"{image['path']}|{image['file_mtime']}".encode()).hexdigest()[:20]
                output = os.path.join(self.root, f"image_{image_id}_{digest}.jpg")
                with Image.open(image["path"]) as source:
                    frame = ImageOps.exif_transpose(source)
                    frame.thumbnail((640, 640), Image.Resampling.LANCZOS)
                    if frame.mode != "RGB":
                        frame = frame.convert("RGB")
                    temp = output + ".tmp"
                    frame.save(temp, format="JPEG", quality=82, optimize=True)
                with self._lock:
                    cancelled = image_id in self._cancelled
                current = self.idb.get(image_id)
                if cancelled or not current or current.get("status") == "deleted":
                    try:
                        os.remove(temp)
                    except OSError:
                        pass
                    continue
                os.replace(temp, output)
                old_path = os.path.realpath(image.get("thumb_path") or "")
                self.idb.set_scan_result(image_id, status="ok", path=output)
                try:
                    if old_path != os.path.realpath(output) and os.path.commonpath(
                            [os.path.realpath(self.root), old_path]) == os.path.realpath(self.root):
                        os.remove(old_path)
                except FileNotFoundError:
                    pass
                except (OSError, ValueError):
                    pass
                self.enforce_capacity(protect_id=image_id)
            except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
                self.idb.set_scan_result(image_id, status="error", error=str(exc)[:400])

    def cache_stats(self):
        usage = self.idb.cache_usage(self.root)
        limit = validated_image_thumb_cache_limit(self.settings.get("image_thumb_cache_limit_mb")) * 1024 * 1024
        return {**usage, "limit_bytes": limit, **self._last_prune}

    def enforce_capacity(self, protect_id=None):
        with self._lock:
            stats = self.cache_stats()
            limit = stats["limit_bytes"]
            result = {"deleted": 0, "freed_bytes": 0}
            if not limit or stats["used_bytes"] <= limit:
                self._last_prune = result
                return self.cache_stats()
            now = time.time()
            candidates = sorted(self.idb.ready_thumbnails(), key=lambda row: row["thumb_used_at"] or 0)
            used = stats["used_bytes"]
            for row in candidates:
                if used <= limit:
                    break
                if row["id"] == protect_id or now - (row["thumb_used_at"] or 0) < 300:
                    continue
                path = os.path.realpath(row["thumb_path"])
                root = os.path.realpath(self.root)
                try:
                    if os.path.commonpath([root, path]) != root:
                        continue
                except ValueError:
                    continue
                try:
                    size = os.path.getsize(path)
                    os.remove(path)
                    used -= size
                    result["deleted"] += 1
                    result["freed_bytes"] += size
                    self.idb.set_scan_result(row["id"], status="pending", path="")
                except OSError:
                    continue
            self._last_prune = result
            if result["deleted"]:
                from . import oplog
                oplog.log("IMAGE-THUMB-CACHE", f"LRU 清理 {result['deleted']} 张，释放 {result['freed_bytes']} 字节")
            return self.cache_stats()
