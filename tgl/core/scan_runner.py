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

    @staticmethod
    def _roots_of(settings) -> list[str]:
        """生效扫描根列表：scan_roots 优先，回退旧版单值 scan_root。"""
        roots = settings.get("scan_roots") or []
        if not roots:
            legacy = settings.get("scan_root") or ""
            roots = [legacy] if legacy else []
        return [r.strip() for r in roots if r and r.strip()]

    def _roots(self) -> list[str]:
        return self._roots_of(self.settings)

    @staticmethod
    def _under(path: str, root: str) -> bool:
        """path 是否位于 root 内（sep 边界判断，非字符串前缀）。"""
        p = os.path.normcase(os.path.abspath(path))
        r = os.path.normcase(os.path.abspath(root))
        return p == r or p.startswith(r + os.sep)

    def _run(self):
        self.running = True
        try:
            roots = self._roots()
            if not roots:
                self.events.put({"type": "error", "message": "未设置扫描目录"})
                return
            whitelist = ["MTool", "SpoilerAL", "ntlea", "游戏转区",
                         "RPGVXAce", "crass", ".accelerate", "存档修改器"]
            whitelist += self.settings.get("whitelist_extra") or []
            extra = whitelist + (self.settings.get("whitelist_extra") or [])
            seen: set[str] = set()
            done = 0
            skipped = 0
            skipped_system = [0]
            scanned_roots: list[str] = []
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
            # 多根逐个扫描（TCY 2026-11-30：正版库等独立目录）；A1 逐根推广——
            # 某根不可读（盘没挂）只跳过该根并提示，不误伤其他根的游戏。
            nested_skip = [0]
            steam_enriched = 0
            from .steam_screenshots import default_steam_client_roots
            steam_client_roots = (self.settings.get("steam_client_roots") or []) or default_steam_client_roots()
            new_entries = []   # 本轮新建记录的目录（改名找回候选，TCY 2026-12-05）
            for root in roots:
                try:
                    os.listdir(root)
                except OSError as e:
                    self.events.put({"type": "warn",
                                     "message": f"跳过不可读目录：{root}（{e}）。"
                                                f"该目录下的游戏保持原状，其余目录正常扫描"})
                    _oplog("SCAN", f"⚠️ 跳过不可读根目录：{root}")
                    continue
                scanned_roots.append(root)
                from .steam_manifest import load_steam_manifest_map
                steam_map = load_steam_manifest_map(root)
                if steam_map:
                    _oplog("STEAM-MANIFEST", f"{root}：官方清单唯一映射 {len(steam_map)} 个目录")
                self.events.put({"type": "start", "root": root})
                # 嵌套根防护：扫某根时，跳过与其他根重叠的一层子目录
                # （yigou 场景：父根扫描自动让位给子根，不产生垃圾记录/重复体积）
                def _on_nested_skip(name):
                    nested_skip[0] += 1
                skip_under = [os.path.abspath(r) for r in roots if r != root]
                for entry in iter_scan(root, extra, cancel_check, on_progress,
                                       unchanged_check, _on_system_skip,
                                       skip_under, _on_nested_skip,
                                       manifest_map=steam_map):
                    seen.add(entry.path)
                    self.db.bind_steam_screenshot(entry.path, (entry.codes or {}).get("steam") or [], steam_client_roots)
                    if entry.unchanged:
                        if entry.codes.get("steam") and self.db.merge_steam_identity(
                                entry.path, entry.codes, entry.title):
                            steam_enriched += 1
                        skipped += 1
                    else:
                        is_new = self.db.get_game_by_path(entry.path) is None
                        self.db.upsert_from_scan(entry)
                        if is_new:
                            # ScanEntry 是 dataclass：转 dict 供 recovery.decide（.get 访问）
                            new_entries.append({"path": entry.path,
                                                "folder_name": entry.folder_name,
                                                "codes": entry.codes})
                        done += 1
            if self.cancel:
                self.events.put({"type": "cancelled", "done": done})
                return
            # B4+多根：只对「本次成功扫过的根」下的 active 记录对账标缺失；
            # 未扫到的根（没挂载）下的游戏不动，手工收录/异根游戏不受影响。
            missing = 0
            for path in self.db.all_active_paths() - seen:
                if any(self._under(path, r) for r in scanned_roots):
                    self.db.mark_missing_by_path(path)
                    missing += 1
            # 改名找回（TCY 2026-12-05 拍板，spike VALIDATED 误匹配全程 0）：
            # 新目录 vs missing 记录三轮匹配，一对一 auto 合并迁移（旧记录人工数据保留），
            # 冲突进待确认队列（设置页人工选）；decide 只调一次（标题键缓存）。
            recovered = queued = 0
            if new_entries:
                from . import recovery
                missing_recs = self.db.list_missing()
                if missing_recs:
                    by_id = {m["id"]: m for m in missing_recs}
                    verdicts = recovery.decide(missing_recs, new_entries)
                    for entry in new_entries:
                        v, payload = verdicts.get(entry["path"], ("none", None))
                        if v not in ("auto", "queue"):
                            continue
                        new_g = self.db.get_game_by_path(entry["path"])
                        if not new_g:
                            continue
                        if v == "auto":
                            old_folder = by_id[payload]["folder_name"] if payload in by_id else ""
                            self.db.merge_recovery(payload, new_g["id"])
                            recovered += 1
                            _oplog("RECOVER", f"自动找回 #{payload}→#{new_g['id']}："
                                   f"{old_folder} ⇒ {entry['folder_name']}")
                        else:
                            recovery.queue_add(new_g, [by_id[i] for i in payload if i in by_id])
                            queued += 1
                            _oplog("RECOVER", f"待确认找回（{len(payload)} 候选）：{entry['folder_name']}")
            self.events.put({"type": "done", "done": done, "skipped": skipped,
                             "recovered": recovered, "queued": queued,
                             "steam_enriched": steam_enriched})
            _oplog("SCAN", f"✅ 扫描完成（{len(scanned_roots)}/{len(roots)} 根）：深度处理 {done}，"
                   f"跳过未变化 {skipped}，标缺失 {missing}"
                   + (f"，自动找回 {recovered}，待确认 {queued}" if (recovered or queued) else "")
                   + (f"，系统目录拦截 {skipped_system[0]}" if skipped_system[0] else "")
                   + (f"，Steam 清单补录 {steam_enriched}" if steam_enriched else "")
                   + (f"，嵌套根跳过 {nested_skip[0]}" if nested_skip[0] else "")
                   + (f"；不可读跳过 {len(roots) - len(scanned_roots)} 根" if len(scanned_roots) < len(roots) else "")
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


