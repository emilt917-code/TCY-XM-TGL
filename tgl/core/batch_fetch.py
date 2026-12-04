"""批量 DLsite 元数据抓取线程（TCY 2026-11-29 指示）：限速 + 缓存断点续传 + 可停。

设计对齐 ScanRunner：events 队列 + status() 快照供前端轮询；每款游戏只抓 codes[:2]；
抓到即写 dlsite_meta + 合并标签；缓存命中/已抓过的直接跳过，中断重跑零浪费。
限速：min_interval 3s（DLsite 元数据页安全线）+ 每请求 0~1.5s 随机抖动。

⚠️ 安全提示（TCY 2026-11-29 定）：
- 批量抓取属自动化访问，反爬风险自担；已做限速与抖动但未经 DLsite 官方许可，
  如遇验证码/封禁请立即停止并拉长间隔。
- 本功能未经大规模完整测试（首跑 766 款），先小批量试跑确认无误再全量。
"""
from __future__ import annotations

import queue
import random
import threading
import time


class BatchFetchRunner:
    def __init__(self, db, settings, fetcher_factory, data_file_fn, oplog=None):
        self.db = db
        self.settings = settings
        self.fetcher_factory = fetcher_factory      # 闭包：() -> DLsiteFetcher
        self.data_file_fn = data_file_fn            # data_file，取缓存路径
        self.oplog = oplog                          # 全局日志（可选）
        self.thread: threading.Thread | None = None
        self.events: queue.Queue = queue.Queue()
        self.running = False
        self.cancel = False
        self._done = 0
        self._total = 0
        self._ok = 0
        self._failed = 0
        self._logs: list[str] = []

    def _log(self, msg: str):
        """写独立批量日志 tgl-batch.log（不混全局 ops 日志，TCY 2026-11-29 定）。"""
        from datetime import datetime as _dt
        line = f"[{_dt.now().strftime('%m-%d %H:%M:%S')}] {msg}"
        self._logs.append(line)
        if len(self._logs) > 200:
            self._logs = self._logs[-200:]
        try:
            path = self.data_file_fn("tgl-batch.log")
            import os as _os
            if _os.path.exists(path) and _os.path.getsize(path) > 5 * 1024 * 1024:
                old = path + ".old"
                if _os.path.exists(old):
                    _os.remove(old)
                _os.replace(path, old)
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

    def start(self, include_fetched: bool = False,
              force: bool = False, with_cover: bool = False) -> bool:
        """include_fetched=False 只抓没有元数据的游戏（断点续传语义）；
        force=True 忽略缓存并覆盖旧元数据（新版格式全量刷新，含评分）；
        with_cover=True 顺带下载官方封面（TCY 2026-12-04 可选项，默认关防风控）。"""
        if self.running:
            return False
        self.cancel = False
        self.running = True
        self.thread = threading.Thread(target=self._run,
                                       args=(include_fetched, force, with_cover), daemon=True)
        self.thread.start()
        return True

    def stop(self):
        self.cancel = True

    def _run(self, include_fetched: bool, force: bool = False, with_cover: bool = False):
        from .dlsite import fetch_with_cache, merge_meta
        import os as _os

        self.running = True
        try:
            fetcher = self.fetcher_factory()
            cache_path = self.data_file_fn("dlsite_cache.json")
            games = [g for g in self.db.list_games() if g["codes"].get("dlsite")]
            if not include_fetched:
                games = [g for g in games if not g.get("dlsite_meta")]
            total = len(games)
            self._total = total
            self._log(f"开始批量抓取：共 {total} 款待抓")
            self.events.put({"type": "start", "total": total})
            ok = failed = 0
            for idx, g in enumerate(games, 1):
                if self.cancel:
                    self._log(f"已停止（进行到 {idx - 1}/{total}），已抓取的保留")
                    self.events.put({"type": "cancelled", "done": idx - 1,
                                     "total": total})
                    return
                codes = g["codes"]["dlsite"]
                meta = None
                for code in codes[:2]:
                    meta = fetch_with_cache(fetcher, code, cache_path, force=force)
                    if meta:
                        break
                    time.sleep(0.2)
                if meta:
                    result = merge_meta(g.get("tags") or [], meta)
                    self.db.set_tags(g["id"], result["tags_new"])
                    self.db.set_dlsite_meta(g["id"], meta)
                    ok += 1
                    title = (g.get("title_manual") or g.get("title")
                             or g["folder_name"])[:24]
                    cur = (f"✓ {codes[0]} {meta.get('circle') or '社团未知'}"
                           f" 「{title}」")
                    self._log(cur)
                    # TCY 2026-12-04 可选项：顺带下载官方封面（默认关，勾选才下）。
                    # 仅当当前封面不在 covers/ 内（用户上传/已有官方图不覆盖）才下载。
                    if with_cover and meta.get("cover_url"):
                        cur_cover = g.get("cover_path") or ""
                        cur_in_covers = cur_cover and _os.path.realpath(cur_cover).startswith(
                            _os.path.realpath(self.data_file_fn("covers")) + _os.sep)
                        if not cur_in_covers:
                            try:
                                from . import covers as _covers
                                from .dlsite import DLsiteFetcher
                                cdir = self.data_file_fn("covers")
                                _os.makedirs(cdir, exist_ok=True)
                                save_path = _os.path.join(cdir, f"{codes[0]}.jpg")
                                if DLsiteFetcher.download_cover(fetcher, meta["cover_url"], save_path):
                                    _covers.compress_image_file(save_path)
                                    self.db.set_cover(g["id"], save_path)
                                    self._log(f"  +封面 [{codes[0]}]")
                            except Exception as ce:
                                self._log(f"  封面失败(不影响抓取): {ce}")
                else:
                    failed += 1
                    cur = f"✗ {codes[0]} 抓取失败"
                    self._log(cur)
                self._done = idx
                self._ok = ok
                self._failed = failed
                self.events.put({"type": "progress", "done": idx, "total": total,
                                 "current": cur, "ok": ok, "failed": failed})
                # 抖动：批量用更长间隔降低风控风险（TCY 实测触发 404 风控）
                time.sleep(random.uniform(1.5, 3.5))   # 基础 3s 限速在 fetcher 内 + 1.5~3.5s 抖动
            self._log(f"批量抓取完成：成功 {ok} / 失败 {failed} / 共 {total}")
            self.events.put({"type": "done", "done": total, "ok": ok,
                             "failed": failed})
        except Exception as e:  # 线程级兜底
            self.events.put({"type": "error", "message": str(e)})
        finally:
            self.running = False

    def drain(self) -> list[dict]:
        out = []
        while not self.events.empty():
            try:
                out.append(self.events.get_nowait())
            except queue.Empty:
                break
        return out

    def status(self) -> dict:
        """前端轮询快照：进度 + 最近日志行。"""
        return {"running": self.running, "cancelled": self.cancel,
                "done": self._done, "total": self._total,
                "ok": self._ok, "failed": self._failed,
                "logs": self._logs[-30:]}


def batch_log_tail(data_file_fn, n: int = 300) -> list[str]:
    """读 tgl-batch.log 最近 n 行（日志页批量视图用）。"""
    import os as _os
    path = data_file_fn("tgl-batch.log")
    if not _os.path.isfile(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            return f.readlines()[-n:]
    except OSError:
        return []
