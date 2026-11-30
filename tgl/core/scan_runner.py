"""后台扫描线程：进度经队列供 SSE 推送。"""
from __future__ import annotations

import os
import queue
import threading

from .scanner import iter_scan
from .oplog import log as _oplog


class ScanRunner:
    def __init__(self, db, settings):
        self.db = db
        self.settings = settings
        self.thread: threading.Thread | None = None
        self.events: queue.Queue = queue.Queue()
        self.running = False
        self.cancel = False
        self.force = False   # True=全量重扫（忽略增量检测）

    def start(self, force: bool = False):
        if self.running:
            return False
        self.cancel = False
        self.force = force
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
            whitelist = ["MTool", "SpoilerAL", "ntlea", "游戏转区",
                         "RPGVXAce", "crass", ".accelerate", "存档修改器"]
            whitelist += self.settings.get("whitelist_extra") or []
            # A1（外部审查）：移动硬盘/网盘未挂载时 listdir 失败，旧逻辑静默
            # 零条目 → 对账把全库标 missing。先探测，读不到就不扫不对账。
            try:
                os.listdir(root)
            except OSError as e:
                self.events.put({"type": "error",
                                 "message": f"扫描目录不可读：{root}（{e}）。"
                                            f"移动硬盘/网盘挂载了吗？本次不扫描不对账，库保持原状"})
                _oplog("SCAN", f"❌ 扫描目录不可读：{root}——已跳过扫描与对账")
                return
            self.events.put({"type": "start", "root": root})
            extra = whitelist + (self.settings.get("whitelist_extra") or [])
            seen: set[str] = set()
            done = 0
            skipped = 0
            skipped_system = [0]
            # 增量扫描：dir_mtime 未变化的目录跳过深度统计（仅对账 seen）。
            # force=True 时忽略检测全量重算。老库无 dir_mtime（0.0）自然不命中。
            mtimes = {} if getattr(self, "force", False) else self.db.dir_mtimes()
            def unchanged_check(p, mt):
                stored = mtimes.get(p)
                return stored is not None and stored == mt
            def _on_system_skip(name):
                skipped_system[0] += 1
            def on_progress(done, total, name):
                self.events.put({"type": "progress", "done": done,
                                 "total": total, "current": name})
            def cancel_check():
                return self.cancel
            for entry in iter_scan(root, extra, cancel_check, on_progress,
                                   unchanged_check, _on_system_skip):
                seen.add(entry.path)
                if entry.unchanged:
                    skipped += 1
                else:
                    self.db.upsert_from_scan(entry)
                    done += 1
            # 议题#2（2026-11-30）：取消≠目录消失。iter_scan 的取消是优雅 return，
            # 循环正常结束后对账会把没扫到的 active 记录全部误标 missing（全库变灰）。
            # 取消时跳过对账，前端已支持 cancelled 事件类型。
            if self.cancel:
                self.events.put({"type": "cancelled", "done": done})
                return
            # B4: 完整扫完后，本次未扫到的 active 记录标记缺失
            for path in self.db.all_active_paths() - seen:
                self.db.mark_missing_by_path(path)
            self.events.put({"type": "done", "done": done, "skipped": skipped})
            _oplog("SCAN", f"✅ 扫描完成：深度处理 {done}，跳过未变化 {skipped}"
                   + (f"，系统目录拦截 {skipped_system[0]}" if skipped_system[0] else "")
                   + ("（全量模式）" if getattr(self, "force", False) else "（增量）"))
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


