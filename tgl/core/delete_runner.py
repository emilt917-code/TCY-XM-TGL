"""删除任务后台线程（TCY 2026-12-05）：大文件移入回收站不再卡死前端。

机制：
- 同盘 move = 秒级 rename；跨盘 = copy+delete（大文件耗时），放后台线程。
- 状态机 pending → running → done/error，前端轮询 /api/delete_status。
- 任务状态落盘 running_deletes.json：刷新页面可恢复轮询；
  进程重启时发现 running 残留 → 标记 interrupted（目录可能处于半移动状态，
  回收站 index 有记录则可恢复，原目录残留则可重删）。
"""
from __future__ import annotations

import json
import os
import threading
import time

from . import trash as trash_mod
from .oplog import log as _oplog
from .paths import data_file


def _tasks_file() -> str:
    return data_file("running_deletes.json")


class DeleteRunner:
    def __init__(self, db):
        self.db = db
        self._lock = threading.Lock()
        self._tasks: dict[str, dict] = {}
        self._load()

    # ---------------- 持久化（刷新/重启可恢复） ----------------
    def _load(self):
        try:
            with open(_tasks_file(), encoding="utf-8") as f:
                self._tasks = json.load(f)
        except (OSError, ValueError):
            self._tasks = {}
        # 进程重启：running 残留 = 上次中断；interrupted 残留也要重试补登
        # （TCY 2026-12-05 实机：旧版首次标 interrupted 写旧文案后，新版启动跳过补登）
        for t in self._tasks.values():
            if t.get("state") in ("pending", "running"):
                t["state"] = "interrupted"
            if t.get("state") != "interrupted":
                continue
            # 补登幂等：已有 index 记录时 _repair_trash_index 返回 False，走诊断文案
            repaired = self._repair_trash_index(t)
            if repaired:
                t["message"] = "已自动补登回收站记录，可到设置页回收站直接恢复（目录完整）"
            elif "已自动补登" not in (t.get("message") or ""):
                t["message"] = self._diagnose_interrupt(t)
        self._save()

    @staticmethod
    def _source_has_game(target: str) -> bool:
        """源目录是否还有游戏本体（TCY 2026-12-05 实机）：
        同盘 rename 后可能残留目录壳（封面 png/空子目录），isdir=True 但游戏已移走；
        跨盘 copy 半途源目录有 exe/游戏数据。以「是否有 exe 或游戏数据子目录」为准，
        只有图片/空壳 = move 已完成。"""
        if not os.path.isdir(target):
            return False
        try:
            for root, _dirs, files in os.walk(target):
                for f in files:
                    if f.lower().endswith((".exe", ".bin", ".dll", ".unity3d",
                                           ".pak", ".dat", ".iso", ".msi")):
                        return True
        except OSError:
            return True  # 遍历失败保守视为有游戏，不补登
        return False

    def _repair_trash_index(self, t: dict):
        """T3 场景修复（TCY 2026-12-05 全场景实测）：同盘 rename 完成、index 未写时，
        回收站目录完整但列表不可见。任务文件里有 target+game 记录，补写 index → 可正常恢复。
        跨盘 copy 半途（目录不完整）不补——保持 orphan 仅可清理。"""
        try:
            target = t.get("target") or ""
            if self._source_has_game(target):
                return False  # 源目录还有游戏本体 = 没 move 成功（跨盘半途），无需修
            tid_guess = None
            trash_dir = trash_mod._dir()
            gid = t.get("game_id")
            for name in os.listdir(trash_dir):
                if name.endswith(f"_{gid}") and os.path.isdir(os.path.join(trash_dir, name)):
                    tid_guess = name
                    break
            if not tid_guess:
                return False
            full_dir = os.path.join(trash_dir, tid_guess)
            items = trash_mod._load()
            if any(x["id"] == tid_guess for x in items):
                return False  # 已有记录（T4 场景）
            if not any(os.scandir(full_dir)):
                return False  # 空目录不补
            items.append({"id": tid_guess, "orig_path": target,
                          "folder_name": t.get("folder_name") or "",
                          "deleted_at": t.get("started_at") or time.time(),
                          "record": t.get("game") or {"id": gid,
                                                       "folder_name": t.get("folder_name") or ""}})
            trash_mod._save(items)
            _oplog("DELETE", f"中断修复：回收站记录已补登，可正常恢复 — {t.get('folder_name')}")
            return True
        except OSError:
            return False

    @staticmethod
    def _diagnose_interrupt(t: dict) -> str:
        """中断现场诊断（TCY 2026-12-05 实测）：跨盘 copy 半途 kill 时，
        回收站有半成品目录但 index.json 未写入（列表不可见）；源目录 copytree 最后才删，
        所以源完整 = 数据未丢。按现场给出可操作的指引。"""
        src_exists = os.path.isdir(t.get("target") or "")
        if src_exists:
            return ("上次删除被中断：原目录完整未丢数据，可直接重新删除；"
                    "回收站可能有半成品目录，可在设置页回收站清理")
        return ("上次删除被中断：原目录已不存在，回收站若有该记录可恢复；"
                "若无记录（半成品）请联系 TCY 人工检查回收站目录")

    def _save(self):
        try:
            os.makedirs(os.path.dirname(_tasks_file()), exist_ok=True)
            tmp = _tasks_file() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._tasks, f, ensure_ascii=False)
            os.replace(tmp, _tasks_file())
        except OSError:
            pass

    # ---------------- 任务接口 ----------------
    def start(self, game: dict, target: str) -> str:
        """起后台移入回收站任务，返回 task_id。"""
        tid = f"del_{int(time.time() * 1000)}_{game['id']}"
        task = {"id": tid, "game_id": game["id"], "target": target,
                "folder_name": game.get("folder_name") or "",
                "state": "pending", "message": "等待删除…",
                "started_at": time.time(), "finished_at": 0,
                "trash_id": "", "size_bytes": game.get("size_bytes") or 0,
                "game": game}  # 全字段记录：中断修复补登 index 后 restore_record 要用
        with self._lock:
            self._tasks[tid] = task
            self._save()
        threading.Thread(target=self._run, args=(tid, game, target),
                         daemon=True).start()
        return tid

    def status(self, tid: str) -> dict | None:
        with self._lock:
            t = self._tasks.get(tid)
            return dict(t) if t else None

    def latest(self) -> dict | None:
        """最近一条任务（前端刷新后恢复轮询用）。"""
        with self._lock:
            if not self._tasks:
                return None
            t = max(self._tasks.values(), key=lambda x: x.get("started_at", 0))
            return dict(t)

    def _set(self, tid: str, **kw):
        with self._lock:
            if tid in self._tasks:
                self._tasks[tid].update(kw)
                self._save()

    # ---------------- 后台执行 ----------------
    def _run(self, tid: str, game: dict, target: str):
        self._set(tid, state="running", message="正在移入回收站…")
        _oplog("DELETE", f"开始移入回收站：{target}")
        try:
            trash_id = trash_mod.move_to_trash(game, target)
        except OSError as e:
            self._set(tid, state="error", finished_at=time.time(),
                      message=f"移入回收站失败（记录已保留）：{e}")
            _oplog("DELETE", f"❌ 移入回收站失败：{target} — {e}")
            return
        # 文件已入回收站，删库内记录
        ok = self.db.delete_game(game["id"])
        if ok:
            self._set(tid, state="done", finished_at=time.time(), trash_id=trash_id,
                      message=f"已删除「{game.get('folder_name')}」（磁盘目录已移入回收站，可恢复）")
            _oplog("DELETE", f"✅ 移入回收站完成：{target}")
        else:
            self._set(tid, state="error", finished_at=time.time(), trash_id=trash_id,
                      message="目录已入回收站但记录删除失败，请到回收站恢复")
            _oplog("DELETE", f"❌ 记录删除失败（目录已入回收站）：{target}")
