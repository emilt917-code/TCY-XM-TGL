"""删除回收站（TCY 2026-12-05：连带删除磁盘文件可撤销，防万一）。

连带删除改为「移动游戏目录到工具目录 _trash/」（跨卷 shutil.move 自动 copy+delete），
index.json 记录原路径+全字段记录备份；撤销时目录移回原路径、库内记录按原 id 插回。
原路径已被占用时拒绝恢复（防覆盖新数据）；彻底删除/清空才真正不可恢复。
"""
from __future__ import annotations

import json
import os
import shutil
import time

from .paths import data_file


def _dir() -> str:
    return data_file("_trash")


def _index_path() -> str:
    return os.path.join(_dir(), "index.json")


def _load() -> list:
    try:
        with open(_index_path(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def _save(items: list):
    os.makedirs(_dir(), exist_ok=True)
    tmp = _index_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _index_path())


def _entry_path(tid: str) -> str:
    """回收站条目路径：只接受单层目录名，禁止绝对路径和 ``..`` 穿越。

    ``purge`` 的 tid 来自 HTTP 表单，不能像普通内部 ID 一样直接拼进
    ``rmtree``。视频回收站已有同类校验；这里同时拒绝两种路径分隔符，
    保证 Windows 与 POSIX 行为一致。
    """
    value = str(tid or "")
    if (not value or value in {".", ".."} or os.path.isabs(value)
            or "/" in value or "\\" in value or value != os.path.basename(value)
            or value in {"index.json", "video.json", "image.json"}
            or value.endswith(("_video", "_image"))):
        raise ValueError("游戏回收站项无效")
    root = os.path.realpath(_dir())
    path = os.path.realpath(os.path.join(root, value))
    if os.path.dirname(path) != root:
        raise ValueError("游戏回收站项越界")
    return path


def _source_intact(trash_tid: str) -> bool:
    """orphan 半成品的源目录是否还完整（TCY 2026-12-05 实机：跨盘 copy 半途，
    源目录游戏仍在，可回收站只有碎片）。从 running_deletes.json 反查 target 判断。
    用于前端提示「源目录游戏仍在，可重扫绑回或重新删除」而非笼统「不可恢复」。"""
    try:
        from .delete_runner import _tasks_file, DeleteRunner
        with open(_tasks_file(), encoding="utf-8") as f:
            tasks = json.load(f)
        for t in tasks.values():
            # 任务 started_at(ms) 与 trash tid 时间戳同源头，按 game_id 后缀匹配
            gid = t.get("game_id")
            if gid and trash_tid.endswith(f"_{gid}"):
                return DeleteRunner._source_has_game(t.get("target") or "")
    except (OSError, ValueError):
        pass
    return False


def list_items() -> list:
    """回收站列表（新的在前）。
    TCY 2026-12-05 中断实测补充：跨盘 copy 半途 kill 会留下无 index 记录的
    半成品孤儿目录——一并列出（orphan=True），可 purge 清理但不可 restore（记录不全）。"""
    items = _load()
    known = {x["id"] for x in items}
    orphans = []
    try:
        for name in os.listdir(_dir()):
            if name == "index.json" or name.endswith(("_video", "_image")):
                continue
            if name not in known and os.path.isdir(os.path.join(_dir(), name)):
                orphans.append({"id": name, "orig_path": "（中断半成品，原路径未知）",
                                "folder_name": f"中断残留 {name}", "orphan": True,
                                "deleted_at": 0, "record": {},
                                "source_intact": _source_intact(name)})
    except OSError:
        pass
    return sorted(items + orphans, key=lambda x: -x.get("deleted_at", 0))


def move_to_trash(g: dict, target: str) -> str:
    """游戏目录移入回收站，返回 trash_id；全字段记录随 index 备份。"""
    os.makedirs(_dir(), exist_ok=True)
    tid = f"{int(time.time() * 1000)}_{g['id']}"
    shutil.move(target, os.path.join(_dir(), tid))
    items = _load()
    items.append({"id": tid, "orig_path": target,
                  "folder_name": g.get("folder_name") or "",
                  "deleted_at": time.time(), "record": g})
    _save(items)
    return tid


def restore(tid: str, db) -> str:
    """撤销：目录移回原路径 + 库内记录按原 id 插回。原路径被占用则拒绝。"""
    items = list_items()  # 含 orphan 半成品（_load 只有 index 记录，orphan 会误判不存在）
    it = next((x for x in items if x["id"] == tid), None)
    if not it:
        raise ValueError("回收站项不存在（可能已恢复/已清空）")
    if it.get("orphan"):
        raise ValueError("这是删除中断的半成品目录，记录不全无法恢复，只能彻底删除清理")
    orig = it["orig_path"]
    if os.path.exists(orig):
        raise ValueError("原路径已存在同名目录，先移走再恢复（防覆盖新数据）")
    os.makedirs(os.path.dirname(orig), exist_ok=True)
    shutil.move(os.path.join(_dir(), tid), orig)
    db.restore_record(it["record"])
    _save([x for x in items if x["id"] != tid])
    return orig


def purge(tid: str):
    """彻底删除单项（真正不可恢复）。"""
    items = _load()
    path = _entry_path(tid)
    if os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)
    _save([x for x in items if x["id"] != tid])


def purge_all() -> int:
    """清空游戏回收站（含中断产生的 orphan 目录），返回清理项数。

    视频条目有独立 manifest 和数据库级联，必须由 video_trash.purge_all
    处理，这里明确跳过，不能按普通目录 rmtree。
    """
    items = list_items()
    for it in items:
        path = _entry_path(it["id"])
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
    _save([])
    return len(items)
