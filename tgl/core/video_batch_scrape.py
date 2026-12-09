"""批量刮削预览：独立存储候选，应用前绝不改视频资料。"""
from __future__ import annotations

import json
import os
import re
import threading
import uuid

from .video_scrapers import VideoScraperRegistry

STATES = {"pending", "running", "ready", "review", "error", "cancelled"}


def match_confidence(query: str, candidate: dict) -> tuple[int, str]:
    q = re.sub(r"[^a-z0-9]", "", str(query or "").casefold())
    code = re.sub(r"[^a-z0-9]", "", str(candidate.get("original_title") or "").casefold())
    title = re.sub(r"\s+", "", str(candidate.get("title") or "").casefold())
    raw = re.sub(r"\s+", "", str(query or "").casefold())
    if q and code and q == code:
        return 100, "番号完全一致"
    if raw and title and raw == title:
        return 95, "标题完全一致"
    if raw and title and (raw in title or title in raw):
        return 75, "标题部分一致"
    return 40, "需人工核对"


class VideoBatchScrapeRunner:
    def __init__(self, vdb, settings, data_file_fn):
        self.vdb = vdb
        self.settings = settings
        self.path = data_file_fn("video_scrape_preview.json")
        self._lock = threading.RLock()
        self._thread = None
        self._cancel = False

    def _read(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data.get("items"), list):
                raise ValueError
            return data
        except (OSError, ValueError):
            return {"id": "", "provider": "", "status": "idle", "apply_title": False, "items": [], "logs": []}

    def _write(self, data):
        temp = self.path + ".tmp"
        with open(temp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(temp, self.path)

    def start(self, provider: str, ids: list[int], apply_title: bool = False, download_poster: bool = True):
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            if provider not in {"javbus", "javdb", "tmdb_movie", "tmdb_tv", "tv_maze", "anilist"}:
                raise ValueError("不支持的数据源")
            videos = [v for i in ids if (v := self.vdb.get(int(i)))]
            if not videos:
                raise ValueError("没有可预览的视频")
            data = {"id": uuid.uuid4().hex, "provider": provider, "status": "running", "apply_title": bool(apply_title),
                    "download_poster": bool(download_poster), "items": [{"video_id": v["id"], "title": v["title"], "path": v["path"], "query": v["title"], "state": "pending", "candidates": [], "selected": 0, "confidence": 0, "reason": "", "error": ""} for v in videos],
                    "logs": []}
            self._write(data)
            self._cancel = False
            self._thread = threading.Thread(target=self._run, args=(data["id"],), daemon=True, name="tgl-video-scrape-preview")
            self._thread.start()
            return True

    def _run(self, batch_id):
        for index in range(10000):
            with self._lock:
                data = self._read()
                if data.get("id") != batch_id or self._cancel:
                    return
                pending = next((i for i, item in enumerate(data["items"]) if item["state"] == "pending"), None)
                if pending is None:
                    data["status"] = "ready"
                    self._write(data)
                    return
                item = data["items"][pending]
                item["state"] = "running"
                self._write(data)
                query, provider = item["query"], data["provider"]
            try:
                result = VideoScraperRegistry.search(provider, query, self.settings)
                if not result.ok:
                    raise ValueError(result.error or "搜索失败")
                candidates = result.meta.get("candidates", [])
                with self._lock:
                    data = self._read()
                    if data.get("id") != batch_id or self._cancel:
                        return
                    item = data["items"][pending]
                    item["candidates"] = candidates
                    if candidates:
                        item["confidence"], item["reason"] = match_confidence(query, candidates[0])
                        item["state"] = "ready" if item["confidence"] >= 95 else "review"
                    else:
                        item["state"] = "error"
                        item["error"] = "没有候选"
                    self._write(data)
            except (ValueError, TypeError) as e:
                with self._lock:
                    data = self._read()
                    if data.get("id") == batch_id:
                        data["items"][pending].update(state="error", error=str(e)[:300])
                        self._write(data)
        raise RuntimeError("预览数量异常")

    def status(self):
        with self._lock:
            data = self._read()
            counts = {state: sum(item["state"] == state for item in data["items"]) for state in STATES}
            return {**data, "running": bool(self._thread and self._thread.is_alive()), "counts": counts}

    def stop(self):
        with self._lock:
            self._cancel = True
            data = self._read()
            for item in data["items"]:
                if item["state"] in {"pending", "running"}:
                    item["state"] = "cancelled"
            data["status"] = "cancelled"
            self._write(data)

    def select(self, video_id: int, index: int):
        with self._lock:
            data = self._read()
            item = next((x for x in data["items"] if x["video_id"] == video_id), None)
            if not item or not 0 <= index < len(item["candidates"]):
                raise ValueError("候选不存在")
            item["selected"] = index
            item["confidence"], item["reason"] = match_confidence(item["query"], item["candidates"][index])
            self._write(data)

    def apply(self, ids: list[int], binder):
        with self._lock:
            data = self._read()
            if data["status"] != "ready":
                raise ValueError("请先等待全部预览结束")
            targets = [item for item in data["items"] if item["video_id"] in ids and item["state"] in {"ready", "review"}]
            if not targets:
                raise ValueError("没有可应用的候选")
            # 暂不预览的数据一律不变；调用方复用单部绑定/海报下载。
            for item in targets:
                binder(item["video_id"], data["provider"], item["candidates"][item["selected"]],
                       data["apply_title"], data.get("download_poster", True))
            return len(targets)
