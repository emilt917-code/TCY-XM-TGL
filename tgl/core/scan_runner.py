"""后台扫描线程：进度经队列供 SSE 推送。"""
from __future__ import annotations

import queue
import threading

from .scanner import scan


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
            whitelist = ["MTool_146F3A3F_不要分享", "MTool_20D8FB4A",
                         "RPG三件套[转码]", "RPG存档修改器", "SpoilerAL",
                         "crass-0.4.14.0-final"]
            whitelist += self.settings.get("whitelist_extra") or []
            self.events.put({"type": "start", "root": root})
            dirs = [d for d in _list_dirs(root)]
            total = len(dirs)
            self.events.put({"type": "total", "total": total})
            done = 0
            for entry in _scan_iter(root, whitelist, dirs, self):
                self.db.upsert_from_scan(entry)
                done += 1
                if done % 10 == 0 or done == total:
                    self.events.put({"type": "progress", "done": done,
                                     "total": total, "current": entry.folder_name})
                if self.cancel:
                    self.events.put({"type": "cancelled"})
                    return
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


def _list_dirs(root: str) -> list[str]:
    import os
    try:
        return [os.path.join(root, n) for n in os.listdir(root)
                if os.path.isdir(os.path.join(root, n))]
    except OSError:
        return []


def _scan_iter(root: str, whitelist, dirs, runner: "ScanRunner"):
    from .scanner import ScanEntry, _exe_candidates, dir_size_bytes
    from .codes import extract_codes, primary_code
    from .engine_detect import detect_engine
    from .parser import parse_name
    wl_lower = {w.lower() for w in whitelist}
    import os
    for full in dirs:
        name = os.path.basename(full)
        if name.lower() in wl_lower or runner.cancel:
            continue
        parsed = parse_name(name)
        codes = extract_codes(name)
        yield ScanEntry(
            path=full, folder_name=name, codes=codes,
            primary_code=primary_code(codes), date=parsed.date,
            genre_tags=parsed.genre_tags, size_mb=parsed.size_mb,
            size_bytes=dir_size_bytes(full), circle=parsed.circle,
            title=parsed.title, engine=detect_engine(full),
            exe_candidates=_exe_candidates(full))
