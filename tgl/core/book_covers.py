"""B1 书籍封面：后台按需生成，仅写工具目录，不写原始书籍目录。"""
import hashlib
import io
import os
import threading
import time

from PIL import Image, ImageOps

from .settings import validated_image_thumb_cache_limit


class BookCoverRunner:
    def __init__(self, book_db, data_file_fn, settings=None):
        self.db = book_db
        self.settings = settings
        self.root = os.path.realpath(data_file_fn("book_covers"))
        os.makedirs(self.root, exist_ok=True)
        self._lock = threading.Lock()
        self._queue = []
        self._queued = set()
        self._cancelled = set()
        self._epochs = {}
        self._thread = None

    def cancel(self, book_id):
        with self._lock:
            self._cancelled.add(book_id)
            self._epochs[book_id] = self._epochs.get(book_id, 0) + 1
            self._queue = [item for item in self._queue if item != book_id]
            self._queued.discard(book_id)

    def ensure(self, book_id):
        with self._lock:
            self._cancelled.discard(book_id)
            if book_id in self._queued:
                return
            self._epochs[book_id] = self._epochs.get(book_id, 0) + 1
            self._queued.add(book_id)
            self._queue.append(book_id)
            if not self._thread or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, daemon=True, name="tgl-book-covers")
                self._thread.start()

    def _run(self):
        while True:
            with self._lock:
                if not self._queue:
                    return
                book_id = self._queue.pop(0)
                self._queued.discard(book_id)
                epoch = self._epochs.get(book_id, 0)
                if book_id in self._cancelled:
                    continue
            book = self.db.get(book_id)
            if not book or not book["pages"] or book["status"] != "active":
                continue
            try:
                digest = hashlib.sha256(f"{book['path']}|{book['pages'][0]}|{book['file_mtime']}".encode()).hexdigest()[:20]
                output = os.path.join(self.root, f"book_{book_id}_{digest}.jpg")
                with self._open_first_page(book) as image:
                    frame = ImageOps.exif_transpose(image)
                    frame.thumbnail((600, 850), Image.Resampling.LANCZOS)
                    if frame.mode != "RGB":
                        frame = frame.convert("RGB")
                    temp = output + ".tmp"
                    frame.save(temp, format="JPEG", quality=84, optimize=True)
                if book_id in self._cancelled or self._epochs.get(book_id) != epoch:
                    try:
                        os.remove(temp)
                    except OSError:
                        pass
                    continue
                os.replace(temp, output)
                if book_id in self._cancelled or self._epochs.get(book_id) != epoch:
                    try:
                        os.remove(temp)
                    except OSError:
                        pass
                    continue
                old = book.get("cover_path") or ""
                self.db.set_cover(book_id, "ok", output)
                self.db.touch_cover(book_id)
                if old and old != output:
                    try:
                        if os.path.commonpath([self.root, os.path.realpath(old)]) == os.path.realpath(self.root):
                            os.remove(old)
                    except (OSError, ValueError):
                        pass
            except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
                if book_id in self._cancelled or self._epochs.get(book_id) != epoch:
                    continue
                self.db.set_cover(book_id, "error", error=str(exc))
            self.enforce_capacity(protect_id=book_id)

    def _open_first_page(self, book):
        if book["kind"] == "cbz":
            from .comic_archive import read_cbz_page
            stat = os.stat(book["path"])
            if int(stat.st_size) != int(book["size_bytes"]) or float(stat.st_mtime) != float(book["file_mtime"]):
                raise ValueError("CBZ 已变化，请先重新扫描")
            data, _mime = read_cbz_page(book["path"], book["pages"][0])
            return Image.open(io.BytesIO(data))
        return Image.open(book["pages"][0])

    def enforce_capacity(self, protect_id=None):
        limit_mb = validated_image_thumb_cache_limit(self.settings.get("image_thumb_cache_limit_mb")) if self.settings else 2048
        if not limit_mb:
            return {"deleted": 0, "freed_bytes": 0}
        limit = limit_mb * 1024 * 1024
        rows = sorted(self.db.cover_cache_rows(), key=lambda row: row["cover_used_at"] or 0)
        used = 0
        sizes = {}
        for row in rows:
            try:
                if os.path.commonpath([self.root, os.path.realpath(row["cover_path"])]) != os.path.realpath(self.root):
                    continue
                sizes[row["id"]] = os.path.getsize(row["cover_path"])
                used += sizes[row["id"]]
            except (OSError, ValueError):
                pass
        result = {"deleted": 0, "freed_bytes": 0}
        now = time.time()
        with self._lock:
            for row in rows:
                if used <= limit:
                    break
                if row["id"] == protect_id or now - (row["cover_used_at"] or 0) < 300:
                    continue
                path = row["cover_path"]
                try:
                    os.remove(path)
                except OSError:
                    continue
                used -= sizes.get(row["id"], 0)
                result["deleted"] += 1
                result["freed_bytes"] += sizes.get(row["id"], 0)
                self.db.set_cover(row["id"], "pending")
        if result["deleted"]:
            from . import oplog
            oplog.log("BOOK-COVER-CACHE", f"LRU 清理 {result['deleted']} 张，释放 {result['freed_bytes']} 字节")
        return result
