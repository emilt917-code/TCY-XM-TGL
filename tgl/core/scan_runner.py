"""后台扫描线程：进度经队列供 SSE 推送。"""
from __future__ import annotations

import queue
import threading

from .scanner import iter_scan


class ScanRunner:
    def __init__(self, db, settings):
        self.db = db
        self.settings = settings
        self.thread: threading.Thread | None = None
        self.events: queue.Queue = queue.Queue()
        self.running = False
        self.cancel = False

    def start(self):
        if self.running:
            return False
        self.cancel = False
        self.running = True        # B6: 先置位再起线程，杜绝并发双扫
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        return True

    def stop(self):
        self.cancel = True

    def _run(self):
        self.running = True
        try:
            root = self.settings.get("scan_root")
            if not root:
                self.events.put({"type": "error", "message": "未设置扫描目录"})
                return
            whitelist = ["MTool_146F3A3F_不要分享", "MTool_20D8FB4A", "MTool", "ntlea",
                         "RPG三件套[转码]", "RPG存档修改器", "SpoilerAL", "游戏转区Locale.Emulator.2.4.1.0", "RPGVXAce", "GTA按键宏", "MC RTX", "头瞄", ".accelerate",
                         "crass-0.4.14.0-final"]
            whitelist += self.settings.get("whitelist_extra") or []
            self.events.put({"type": "start", "root": root})
            extra = whitelist + (self.settings.get("whitelist_extra") or [])
            seen: set[str] = set()
            done = 0
            def on_progress(done, total, name):
                self.events.put({"type": "progress", "done": done,
                                 "total": total, "current": name})
            def cancel_check():
                return self.cancel
            for entry in iter_scan(root, extra, cancel_check, on_progress):
                self.db.upsert_from_scan(entry)
                seen.add(entry.path)
                done += 1
            # B4: 本次未扫到的 active 记录标记缺失
            for path in self.db.all_active_paths() - seen:
                self.db.mark_missing_by_path(path)
            self.events.put({"type": "done", "done": done})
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


