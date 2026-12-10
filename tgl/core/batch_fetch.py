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
        self._skipped = 0
        self._platforms = ["dlsite"]
        self._mode = "metadata"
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
              force: bool = False, with_cover: bool = False,
              platforms: list[str] | None = None, cover_only: bool = False) -> bool:
        """include_fetched=False 只抓没有元数据的游戏（断点续传语义）；
        force=True 忽略缓存并覆盖旧元数据；with_cover 仅用于 DLsite；
        platforms 默认 [dlsite]，兼容旧调用。多平台任务按游戏×平台计进度。"""
        if self.running:
            return False
        self.cancel = False
        self._done = self._total = self._ok = self._failed = self._skipped = 0
        self._platforms = list(platforms or ["dlsite"])
        self._mode = "covers" if cover_only else "metadata"
        self.running = True
        self.thread = threading.Thread(target=self._run_cover_fill if cover_only else self._run,
                                       args=((self._platforms,) if cover_only else (include_fetched, force, with_cover,
                                             self._platforms)), daemon=True)
        self.thread.start()
        return True

    def _run_cover_fill(self, platforms: list[str]):
        """复用已保存元数据补图；不重复抓资料、不清缓存、不覆盖有效或手工封面。"""
        import json
        from .platform_covers import download_missing_cover
        try:
            fetcher = self.fetcher_factory() if "dlsite" in platforms else None
            tasks, no_metadata = [], 0
            for game in self.db.list_games():
                current = game.get("cover_path") or ""
                if current and __import__("os").path.isfile(current):
                    continue
                for platform in platforms:
                    try:
                        meta = json.loads(game.get(f"{platform}_meta") or "{}")
                    except ValueError:
                        meta = {}
                    if not isinstance(meta, dict) or not meta.get("cover_url"):
                        no_metadata += 1
                        continue
                    codes = (game.get("codes") or {}).get(platform) or []
                    code = (codes[0] if codes else str(meta.get("id") or meta.get("title") or game["id"]))
                    tasks.append((game, platform, code, meta))
                    break  # 一款游戏只有一张当前封面；多平台按勾选顺序取首个有效资料，不重复覆盖。
            self._total = len(tasks)
            self._log(f"开始补齐封面：{len(tasks)} 项；只读已有元数据，不重新抓资料；无可用封面资料 {no_metadata} 项")
            for index, (game, platform, code, meta) in enumerate(tasks, 1):
                if self.cancel:
                    self._log(f"封面补抓已停止（{index - 1}/{len(tasks)}），已下载的保留")
                    return
                status, value = download_missing_cover(platform, code, meta, game.get("cover_path") or "",
                                                       self.data_file_fn("covers"), dlsite_fetcher=fetcher)
                if status == "ok":
                    self.db.set_cover(game["id"], value)
                    self._ok += 1
                    self._log(f"✓ {platform} {code} 封面已补齐")
                elif status == "empty":
                    self._skipped += 1
                    self._log(f"- {platform} {code} {value}")
                else:
                    self._failed += 1
                    self._log(f"✗ {platform} {code} 封面失败：{value}")
                self._done = index
                import time as _time
                _time.sleep(random.uniform(1.0, 2.0))
            self._log(f"封面补抓完成：成功 {self._ok} / 跳过 {self._skipped} / 失败 {self._failed} / 共 {len(tasks)}")
        except Exception as exc:
            self._failed += 1
            self._log(f"✗ 封面补抓线程失败：{exc}")
        finally:
            self.running = False

    def stop(self):
        self.cancel = True

    def _run(self, include_fetched: bool, force: bool = False, with_cover: bool = False,
             platforms: list[str] | None = None):
        from .dlsite import fetch_with_cache, merge_meta
        import os as _os

        platforms = list(platforms or ["dlsite"])
        if platforms != ["dlsite"]:
            return self._run_multi(include_fetched, force, with_cover, platforms)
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

    def _run_multi(self, include_fetched: bool, force: bool,
                   with_cover: bool, platforms: list[str]):
        """多平台批量：Steam 用既有 AppID；VNDB 仅自动绑定置信度 1.0 精确匹配。

        非精确 VNDB 结果记 skipped，不代替用户在详情页选择候选，避免批量误绑。
        """
        import json
        import os as _os
        from .dlsite import fetch_with_cache, merge_meta
        from .fetchers import FetcherRegistry

        try:
            dlsite_fetcher = self.fetcher_factory() if "dlsite" in platforms else None
            cache_path = self.data_file_fn("dlsite_cache.json")
            tasks = []
            for g in self.db.list_games():
                for platform in platforms:
                    if not include_fetched and g.get(f"{platform}_meta"):
                        continue
                    if platform in ("dlsite", "steam") and not g["codes"].get(platform):
                        continue
                    tasks.append((g, platform))
            total = len(tasks)
            self._total = total
            self._log(f"开始多平台批量抓取：共 {total} 项（{' / '.join(platforms)}）")
            self.events.put({"type": "start", "total": total, "platforms": platforms})
            ok = failed = skipped = 0
            for idx, (g, platform) in enumerate(tasks, 1):
                if self.cancel:
                    self._log(f"已停止（进行到 {idx - 1}/{total}），已抓取的保留")
                    self.events.put({"type": "cancelled", "done": idx - 1, "total": total})
                    return
                meta = None
                skip = False
                error = ""
                code_label = ""
                try:
                    if platform == "dlsite":
                        codes = g["codes"]["dlsite"]
                        code_label = codes[0]
                        for code in codes[:2]:
                            meta = fetch_with_cache(dlsite_fetcher, code, cache_path, force=force)
                            if meta:
                                break
                    elif platform == "steam":
                        codes = g["codes"]["steam"]
                        code_label = codes[0]
                        result = FetcherRegistry.get("steam").fetch_with_retry(
                            code_label, force=force)
                        if result.ok:
                            meta = result.meta
                        else:
                            error = result.error or "抓取失败"
                    elif platform == "vndb":
                        title = (g.get("title_manual") or g.get("title")
                                 or g.get("folder_name") or "").strip()
                        code_label = title[:30]
                        result = FetcherRegistry.get("vndb").fetch_with_retry(
                            "search", search_title=title, force=force)
                        if result.ok:
                            matches = result.meta.get("matches") or []
                            exact = next((m for m in matches
                                          if float(m.get("confidence") or 0) >= 1.0), None)
                            if exact:
                                meta = exact
                            else:
                                skip = True
                        else:
                            error = result.error or "搜索失败"
                except Exception as e:
                    error = str(e)[:200]

                title = (g.get("title_manual") or g.get("title")
                         or g["folder_name"])[:24]
                if skip:
                    skipped += 1
                    cur = f"- VNDB {code_label} 非精确匹配，转详情页人工确认"
                elif meta:
                    if platform == "dlsite":
                        result = merge_meta(g.get("tags") or [], meta)
                        self.db.set_tags(g["id"], result["tags_new"])
                        self.db.set_dlsite_meta(g["id"], meta)
                    else:
                        self.db._set(g["id"], **{
                            f"{platform}_meta": json.dumps(meta, ensure_ascii=False)})
                        if not g.get("platform"):
                            self.db._set(g["id"], platform=platform)
                    ok += 1
                    cur = f"✓ {platform} {code_label} 「{title}」"
                    if platform == "dlsite" and with_cover and meta.get("cover_url"):
                        cur_cover = g.get("cover_path") or ""
                        cur_in_covers = cur_cover and _os.path.realpath(cur_cover).startswith(
                            _os.path.realpath(self.data_file_fn("covers")) + _os.sep)
                        if not cur_in_covers:
                            try:
                                from . import covers as _covers
                                from .dlsite import DLsiteFetcher
                                cdir = self.data_file_fn("covers")
                                _os.makedirs(cdir, exist_ok=True)
                                save_path = _os.path.join(cdir, f"{code_label}.jpg")
                                if DLsiteFetcher.download_cover(
                                        dlsite_fetcher, meta["cover_url"], save_path):
                                    _covers.compress_image_file(save_path)
                                    self.db.set_cover(g["id"], save_path)
                                    self._log(f"  +封面 [{code_label}]")
                            except Exception as ce:
                                self._log(f"  封面失败(不影响抓取): {ce}")
                else:
                    failed += 1
                    cur = f"✗ {platform} {code_label} {error or '未找到元数据'}"
                self._log(cur)
                self._done, self._ok = idx, ok
                self._failed, self._skipped = failed, skipped
                self.events.put({"type": "progress", "done": idx, "total": total,
                                 "platform": platform, "current": cur, "ok": ok,
                                 "failed": failed, "skipped": skipped})
                time.sleep(random.uniform(1.5, 3.5))
            self._log(f"多平台批量完成：成功 {ok} / 跳过 {skipped} / 失败 {failed} / 共 {total}")
            self.events.put({"type": "done", "done": total, "ok": ok,
                             "failed": failed, "skipped": skipped})
        except Exception as e:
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
                "skipped": self._skipped, "platforms": self._platforms,
                "mode": self._mode, "logs": self._logs[-30:]}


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
