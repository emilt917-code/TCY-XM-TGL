"""批量刮削预览/审核历史：独立存储候选，应用前绝不改视频资料。"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid

from .video_scrapers import VideoScraperRegistry
from .video_query import normalize_media_title, reusable_metadata, series_key, SERIES_PROVIDERS

STATES = {"pending", "running", "ready", "review", "error", "cancelled"}
HISTORY_LIMIT = 10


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


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _idle() -> dict:
    return {"schema_version": 2, "id": "", "provider": "", "status": "idle", "apply_title": False,
            "items": [], "logs": [], "history": [], "created_at": "", "updated_at": "", "run_token": ""}


class VideoBatchScrapeRunner:
    def __init__(self, vdb, settings, data_file_fn):
        self.vdb = vdb
        self.settings = settings
        self.path = data_file_fn("video_scrape_preview.json")
        self._lock = threading.RLock()
        self._thread = None
        self._cancel = False
        # 进程中断不擅自联网恢复：标为可续跑，等用户明确点击。
        data = self._read()
        if data.get("status") == "running":
            for item in data["items"]:
                if item["state"] == "running":
                    item["state"] = "pending"
            data["status"] = "interrupted"
            data["run_token"] = ""
            self._log(data, "检测到进程中断；已保留候选，等待人工续跑")
            self._write(data)
        elif data.get("status") == "applying":
            # 应用阶段中断：绑定结果不确定，不自动重放，标为结果未知等人工核对。
            unknown = 0
            for item in data["items"]:
                if item.get("apply_status") == "applying":
                    item["apply_status"] = ""
                    item["apply_error"] = "进程中断，绑定结果未知，请人工核对后重试"
                    unknown += 1
            data["status"] = "interrupted"
            data["run_token"] = ""
            self._log(data, f"检测到进程中断；{unknown} 部应用结果未知，等待人工核对")
            self._write(data)

    def _read(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data.get("items"), list):
                raise ValueError
            # v1 只有当前批次，原地兼容；history 仅工具运行审核记录，不随备份。
            data.setdefault("schema_version", 2)
            data.setdefault("history", [])
            data.setdefault("logs", [])
            data.setdefault("created_at", "")
            data.setdefault("updated_at", "")
            data.setdefault("run_token", "")
            for item in data["items"]:
                item.setdefault("applied_at", "")
                item.setdefault("apply_status", "")
                item.setdefault("apply_error", "")
                video = self.vdb.get(int(item.get("video_id") or 0))
                if video:
                    item.setdefault("series_key", series_key(video, data.get("provider") or ""))
            return data
        except (OSError, ValueError):
            return _idle()

    def _write(self, data):
        data["schema_version"] = 2
        data["updated_at"] = _now()
        temp = self.path + ".tmp"
        with open(temp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(temp, self.path)

    @staticmethod
    def _log(data, message):
        data["logs"].append({"at": _now(), "message": message})
        data["logs"] = data["logs"][-100:]

    @staticmethod
    def _history_summary(item):
        counts = {state: sum(x["state"] == state for x in item["items"]) for state in STATES}
        return {"id": item["id"], "provider": item["provider"], "status": item["status"],
                "created_at": item.get("created_at", ""), "updated_at": item.get("updated_at", ""),
                "counts": counts, "total": len(item["items"]),
                "applied": sum(bool(x.get("applied_at")) for x in item["items"])}

    def _archive_current(self, data):
        history = list(data.get("history") or [])
        if data.get("id"):
            previous = {k: v for k, v in data.items() if k != "history"}
            history.insert(0, previous)
        return history[:HISTORY_LIMIT]

    def history(self, batch_id=""):
        with self._lock:
            data = self._read()
            if not batch_id or batch_id == data.get("id"):
                return data
            return next((item for item in data["history"] if item["id"] == batch_id), None)

    def _reuse_bound(self, items, provider):
        """只复用同系列已绑定资料，不跨作品。"""
        if provider not in SERIES_PROVIDERS:
            return
        bound = {}
        for video in self.vdb.all():
            key = series_key(video, provider)
            meta = reusable_metadata(video, provider)
            if key and meta and key not in bound:
                bound[key] = meta
        for item in items:
            meta = bound.get(item.get("series_key") or "")
            if meta:
                item.update(candidates=[meta], state="ready", confidence=98, reason="同系列已绑定资料复用")

    @staticmethod
    def _propagate_high_confidence(data, source):
        key = source.get("series_key")
        if not key or source.get("confidence", 0) < 95:
            return
        for item in data["items"]:
            if item is source or item["state"] != "pending" or item.get("series_key") != key:
                continue
            item.update(candidates=source["candidates"], selected=0, state="ready",
                        confidence=97, reason="同系列高置信候选复用")

    def start(self, provider: str, ids: list[int], apply_title: bool = False, download_poster: bool = True):
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            if provider not in {"javbus", "javdb", "tmdb_movie", "tmdb_tv", "tv_maze", "anilist", "auto_jav"}:
                raise ValueError("不支持的数据源")
            videos = [v for i in ids if (v := self.vdb.get(int(i)))]
            if not videos:
                raise ValueError("没有可预览的视频")
            previous = self._read()
            token = uuid.uuid4().hex
            items = []
            for video in videos:
                query = normalize_media_title(video["title"], provider, os.path.dirname(video["path"])) or video["title"]
                items.append({"video_id": video["id"], "title": video["title"], "path": video["path"], "query": query,
                              "series_key": series_key(video, provider), "state": "pending", "candidates": [],
                              "selected": 0, "confidence": 0, "reason": "", "error": "",
                              "applied_at": "", "apply_status": "", "apply_error": ""})
            self._reuse_bound(items, provider)
            data = {"schema_version": 2, "id": uuid.uuid4().hex, "provider": provider, "status": "running",
                    "apply_title": bool(apply_title), "download_poster": bool(download_poster),
                    "items": items,
                    "logs": [], "history": self._archive_current(previous),
                    "created_at": _now(), "updated_at": _now(), "run_token": token}
            self._log(data, f"创建 {len(videos)} 部预览")
            self._write(data)
            self._cancel = False
            self._thread = threading.Thread(target=self._run, args=(data["id"], token), daemon=True,
                                            name="tgl-video-scrape-preview")
            self._thread.start()
            return True

    def resume(self, retry_errors=True):
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            data = self._read()
            resumed = 0
            for item in data["items"]:
                if item.get("applied_at"):
                    continue
                if item["state"] in {"pending", "running", "cancelled"} or (retry_errors and item["state"] == "error"):
                    item.update(state="pending", error="", apply_error="")
                    resumed += 1
            if not resumed:
                raise ValueError("没有可续跑的未完成项目")
            token = uuid.uuid4().hex
            data["status"] = "running"
            data["run_token"] = token
            self._log(data, f"人工续跑 {resumed} 部；已完成与已应用项目不重复请求")
            self._write(data)
            self._cancel = False
            self._thread = threading.Thread(target=self._run, args=(data["id"], token), daemon=True,
                                            name="tgl-video-scrape-resume")
            self._thread.start()
            return True

    def _run(self, batch_id, run_token):
        for index in range(10000):
            with self._lock:
                data = self._read()
                if data.get("id") != batch_id or data.get("run_token") != run_token or self._cancel:
                    return
                pending = next((i for i, item in enumerate(data["items"]) if item["state"] == "pending"), None)
                if pending is None:
                    data["status"] = "ready"
                    self._log(data, "本批预览结束，等待人工审核应用")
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
                    if data.get("id") != batch_id or data.get("run_token") != run_token or self._cancel:
                        return
                    item = data["items"][pending]
                    item["candidates"] = candidates
                    item["source_errors"] = result.meta.get("source_errors") or []
                    if candidates:
                        item["confidence"], item["reason"] = match_confidence(query, candidates[0])
                        item["state"] = "ready" if item["confidence"] >= 95 else "review"
                        self._propagate_high_confidence(data, item)
                    else:
                        item["state"] = "error"
                        item["error"] = "没有候选"
                    self._write(data)
            except (ValueError, TypeError) as e:
                with self._lock:
                    data = self._read()
                    if data.get("id") == batch_id and data.get("run_token") == run_token and not self._cancel:
                        data["items"][pending].update(state="error", error=str(e)[:300])
                        self._write(data)
        raise RuntimeError("预览数量异常")

    def status(self):
        with self._lock:
            data = self._read()
            counts = {state: sum(item["state"] == state for item in data["items"]) for state in STATES}
            history = [self._history_summary(item) for item in data.get("history", [])]
            return {**data, "history": history, "running": bool(self._thread and self._thread.is_alive()),
                    "applying": data.get("status") == "applying",
                    "counts": counts, "applied": sum(bool(item.get("applied_at")) for item in data["items"])}

    def stop(self):
        with self._lock:
            self._cancel = True
            data = self._read()
            if data.get("status") == "applying":
                self._log(data, "人工停止应用；当前项完成后剩余项跳过，可重新勾选重试")
                self._write(data)
                return
            changed = 0
            for item in data["items"]:
                if item["state"] in {"pending", "running"}:
                    item["state"] = "cancelled"
                    changed += 1
            data["status"] = "cancelled"
            data["run_token"] = ""
            self._log(data, f"人工停止；{changed} 部可续跑，已确认资料不变")
            self._write(data)

    def select(self, video_id: int, index: int):
        with self._lock:
            data = self._read()
            item = next((x for x in data["items"] if x["video_id"] == video_id), None)
            if not item or item.get("applied_at") or not 0 <= index < len(item["candidates"]):
                raise ValueError("候选不存在或已应用")
            item["selected"] = index
            item["confidence"], item["reason"] = match_confidence(item["query"], item["candidates"][index])
            self._write(data)

    def apply(self, ids: list[int], binder):
        """兼容入口：启动后台应用并等待结束，返回当前批次已应用总数。"""
        self.apply_start(ids, binder)
        if self._thread:
            self._thread.join(timeout=600)
        data = self._read()
        return sum(bool(item.get("applied_at")) for item in data["items"])

    def apply_start(self, ids: list[int], binder) -> int:
        """后台逐项应用：进度写入 items.apply_status（applying/applied/error），前端轮询闭环。
        单项失败不再中断整批，失败项保留 apply_error 供人工核对重试。"""
        with self._lock:
            if self._thread and self._thread.is_alive():
                raise ValueError("预览/应用仍在进行，请等待结束")
            data = self._read()
            # interrupted 时后台线程已不在；只要没有待跑项就允许审核应用，避免中断后死角。
            if data["status"] not in {"ready", "interrupted"}:
                raise ValueError("请先等待全部预览结束")
            if any(item["state"] in {"pending", "running"} for item in data["items"]):
                raise ValueError("仍有未完成项，请先续跑或停止预览")
            targets = [item for item in data["items"] if item["video_id"] in ids
                       and item["state"] in {"ready", "review"} and not item.get("applied_at")]
            if not targets:
                raise ValueError("没有可应用的候选")
            token = uuid.uuid4().hex
            data["status"] = "applying"
            data["run_token"] = token
            for item in targets:
                item["apply_status"] = "applying"
                item["apply_error"] = ""
            self._log(data, f"开始后台应用 {len(targets)} 部候选")
            self._write(data)
            self._binder = binder
            self._cancel = False
            self._thread = threading.Thread(target=self._apply_run,
                                            args=(data["id"], token, [item["video_id"] for item in targets]),
                                            daemon=True, name="tgl-video-scrape-apply")
            self._thread.start()
            return len(targets)

    def _apply_run(self, batch_id, run_token, ordered_ids):
        applied = 0
        failed = 0

        def finish(cancelled=False):
            with self._lock:
                data = self._read()
                if data.get("id") != batch_id or data.get("run_token") != run_token:
                    return
                remaining = 0
                if cancelled:
                    for target in data["items"]:
                        if target["video_id"] in ordered_ids and target.get("apply_status") == "applying":
                            target["apply_status"] = ""
                            target["apply_error"] = "人工停止，未应用；可重新勾选重试"
                            remaining += 1
                data["status"] = "interrupted" if remaining else "ready"
                data["run_token"] = ""
                self._log(data, f"应用结束：成功 {applied} 部，失败 {failed} 部"
                          + (f"；人工停止，{remaining} 部未应用" if remaining else "；失败项可勾选重试"))
                self._write(data)

        for video_id in ordered_ids:
            with self._lock:
                data = self._read()
                if data.get("id") != batch_id or data.get("run_token") != run_token or self._cancel:
                    finish(self._cancel)
                    return
                item = next((x for x in data["items"] if x["video_id"] == video_id), None)
            if item is None:
                continue
            try:
                self._binder(item["video_id"], data["provider"], item["candidates"][item["selected"]],
                             data["apply_title"], data.get("download_poster", True))
            except Exception as e:
                failed += 1
                with self._lock:
                    data = self._read()
                    if data.get("id") == batch_id and data.get("run_token") == run_token:
                        target = next((x for x in data["items"] if x["video_id"] == video_id), None)
                        if target:
                            target["apply_status"] = "error"
                            target["apply_error"] = str(e)[:300]
                            self._log(data, f"#{video_id} 应用失败：{target['apply_error']}（其余项继续）")
                            self._write(data)
                if self._cancel:
                    finish(True)
                    return
                continue
            applied += 1
            with self._lock:
                data = self._read()
                if data.get("id") == batch_id and data.get("run_token") == run_token:
                    target = next((x for x in data["items"] if x["video_id"] == video_id), None)
                    if target:
                        target["applied_at"] = _now()
                        target["apply_status"] = "applied"
                        target["apply_error"] = ""
                        self._log(data, f"#{video_id} 已明确应用候选 {target['selected'] + 1}")
                        self._write(data)
            if self._cancel:
                finish(True)
                return
        finish()
