"""后台视频缩略图队列：页面请求不执行 FFmpeg，产物仍只写工具目录。"""
from __future__ import annotations

import queue
import threading

from .media_tools import generate_thumbnail


class ThumbnailRunner:
    def __init__(self, vdb, data_file_fn, workers: int = 2):
        self.vdb = vdb
        self.data_file_fn = data_file_fn
        self.workers = workers
        self._queue = queue.Queue()
        self._pending = set()
        self._lock = threading.Lock()
        self._started = False

    def ensure(self, video_id: int):
        with self._lock:
            if video_id in self._pending:
                return
            self._pending.add(video_id)
            self._queue.put(video_id)
            if not self._started:
                self._started = True
                for i in range(self.workers):
                    threading.Thread(target=self._run, daemon=True,
                                     name=f"tgl-video-thumb-{i}").start()

    def _run(self):
        while True:
            video_id = self._queue.get()
            try:
                video = self.vdb.get(video_id)
                if video:
                    status, value = generate_thumbnail(video, self.data_file_fn)
                    self.vdb.set(video_id,
                                 thumb_path=value if status == "ok" else video.get("thumb_path") or "",
                                 thumb_status=status, thumb_error="" if status == "ok" else value)
            except Exception:
                # 单文件失败不能终止队列；具体错误由 generate_thumbnail 写入记录。
                pass
            finally:
                with self._lock:
                    self._pending.discard(video_id)
                self._queue.task_done()

    def status(self, ids: list[int]) -> dict:
        ready, pending = [], []
        with self._lock:
            queued = set(self._pending)
        for video_id in ids:
            video = self.vdb.get(video_id)
            if video and video.get("thumb_status") == "ok":
                ready.append(video_id)
            elif video_id in queued or (video and video.get("thumb_status") == "pending"):
                pending.append(video_id)
        return {"ready": ready, "pending": pending,
                "running": bool(queued)}
