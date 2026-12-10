"""视频回收站：复用游戏 _trash 目录；软删除保留书签/列表关联，文件按清单移动。"""
from __future__ import annotations

import json
import os
import shutil
import time

from . import trash as trash_mod
from .nfo import discover_nfo
from .pathguard import path_within
from .subtitles import discover_subtitles


def _entry_dir(tid: str) -> str:
    if not tid.endswith("_video") or tid != os.path.basename(tid):
        raise ValueError("视频回收站项无效")
    return os.path.join(trash_mod._dir(), tid)


def _manifest_path(root: str) -> str:
    return os.path.join(root, "video.json")


def _read_manifest(tid: str) -> dict:
    try:
        with open(_manifest_path(_entry_dir(tid)), encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError) as exc:
        raise ValueError("视频回收站记录不存在或已损坏") from exc


def _write_manifest(root: str, data: dict):
    temporary = _manifest_path(root) + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=1)
    os.replace(temporary, _manifest_path(root))


def delete_candidates(video: dict, roots: list[str]) -> list[dict]:
    """仅当前视频与严格同目录同名 PBF/NFO/已匹配字幕；不扩大为整个目录。"""
    source = os.path.realpath(video.get("path") or "")
    if not os.path.isfile(source):
        raise ValueError("视频文件不存在或已缺失，无法连带删除文件；可只移除库内记录")
    if not any(path_within(source, root) and os.path.normcase(source) != os.path.normcase(os.path.realpath(root))
               for root in roots if root):
        raise ValueError("安全拦截：视频不在已配置扫描根内，拒绝连带删除")
    parent = os.path.dirname(source)
    candidates = [(source, "视频")]
    stem = os.path.splitext(os.path.basename(source))[0]
    video_name = os.path.basename(source)
    for name in (stem + ".pbf", video_name + ".pbf"):
        path = os.path.join(parent, name)
        if os.path.isfile(path):
            candidates.append((path, "PBF 书签"))
    found_nfo = discover_nfo(source)
    if found_nfo:
        candidates.append((found_nfo["path"], "NFO"))
    candidates.extend((item["path"], "外挂字幕") for item in discover_subtitles(source))
    result, seen = [], set()
    for path, kind in candidates:
        real = os.path.realpath(path)
        # 目录项或链接都不得越出当前视频目录和扫描根。
        if os.path.dirname(real) != parent or not os.path.isfile(real) \
                or not any(path_within(real, root) for root in roots if root):
            raise ValueError(f"安全拦截：附属文件路径越界：{path}")
        key = os.path.normcase(real)
        if key in seen:
            continue
        seen.add(key)
        result.append({"path": real, "kind": kind, "name": os.path.basename(real),
                       "size": os.path.getsize(real)})
    return result


def _rollback(root: str, data: dict) -> list[str]:
    errors = []
    for item in reversed(data["files"]):
        if not item.get("moved"):
            continue
        try:
            if os.path.exists(item["source"]):
                raise OSError("原路径已存在，未覆盖")
            os.makedirs(os.path.dirname(item["source"]), exist_ok=True)
            shutil.move(item["stored"], item["source"])
            item["moved"] = False
        except OSError as exc:
            errors.append(f"{item['source']}：{exc}")
    data["state"] = "error" if errors else "rolled_back"
    _write_manifest(root, data)
    return errors


def move_to_trash(video: dict, candidates: list[dict], vdb) -> str:
    """先逐项移动，再软删除；任一步失败均尝试把已移动文件放回原路径。"""
    tid = f"{int(time.time() * 1000)}_{int(video['id'])}_video"
    root = _entry_dir(tid)
    os.makedirs(root, exist_ok=False)
    data = {"id": tid, "video_id": int(video["id"]), "title": video.get("title") or "",
            "orig_path": video.get("path") or "", "deleted_at": time.time(), "state": "moving",
            "files": [{"source": item["path"], "kind": item["kind"],
                       "stored": os.path.join(root, f"{index:02d}_{item['name']}"),
                       "size": item["size"], "moved": False}
                      for index, item in enumerate(candidates)]}
    _write_manifest(root, data)
    try:
        for item in data["files"]:
            shutil.move(item["source"], item["stored"])
            item["moved"] = True
            _write_manifest(root, data)
        vdb.set(int(video["id"]), status="deleted")
        data["state"] = "deleted"
        _write_manifest(root, data)
        return tid
    except Exception as exc:
        errors = _rollback(root, data)
        if not errors:
            shutil.rmtree(root)
        raise ValueError(f"移动回收站失败，已回滚已移动文件：{exc}" if not errors else
                         f"移动回收站失败，部分文件需人工核对：{exc}；{'；'.join(errors)}") from exc


def list_items() -> list[dict]:
    items = []
    try:
        names = os.listdir(trash_mod._dir())
    except OSError:
        return []
    for name in names:
        if not name.endswith("_video"):
            continue
        try:
            data = _read_manifest(name)
        except ValueError:
            continue
        items.append({**data, "folder_name": data.get("title") or f"视频 #{data.get('video_id')}",
                      "file_count": sum(bool(item.get("moved")) for item in data.get("files", []))})
    return sorted(items, key=lambda item: -float(item.get("deleted_at") or 0))


def recover_interrupted():
    """启动时对账 moving 残留：源文件优先；只更新状态，不自动删库或永久删除。"""
    for data in list_items():
        if data.get("state") != "moving":
            continue
        root = _entry_dir(data["id"])
        for item in data["files"]:
            source_exists = os.path.isfile(item["source"])
            stored_exists = os.path.isfile(item["stored"])
            if source_exists:
                # shutil.move 跨卷时先复制后删源；源仍在就以源为准，清掉目标副本/碎片。
                if stored_exists and item["source"] != item["stored"]:
                    try:
                        os.unlink(item["stored"])
                    except OSError:
                        pass
                item["moved"] = False
            elif stored_exists:
                # 同盘 rename 已完成、或跨盘复制后源已删；回收站副本可用于恢复。
                item["moved"] = True
            else:
                item["moved"] = False
        data["state"] = "error"
        _write_manifest(root, data)


def restore(tid: str, vdb) -> str:
    root = _entry_dir(tid)
    data = _read_manifest(tid)
    if data.get("state") not in {"deleted", "error"}:
        raise ValueError("该视频回收站项目前不可恢复")
    for item in data["files"]:
        if item.get("moved") and os.path.exists(item["source"]):
            raise ValueError(f"原路径已存在文件，先移走再恢复（防覆盖）：{item['source']}")
    restored = []
    try:
        for item in data["files"]:
            if not item.get("moved"):
                continue
            if not os.path.isfile(item["stored"]):
                raise OSError(f"回收站文件缺失：{item['stored']}")
            os.makedirs(os.path.dirname(item["source"]), exist_ok=True)
            shutil.move(item["stored"], item["source"])
            item["moved"] = False
            restored.append(item)
        vdb.set(int(data["video_id"]), status="active")
        data["state"] = "restored"
        _write_manifest(root, data)
    except Exception as exc:
        errors = []
        for item in reversed(restored):
            try:
                if os.path.exists(item["stored"]):
                    raise OSError("回收站目标已存在，未覆盖")
                shutil.move(item["source"], item["stored"])
                item["moved"] = True
            except OSError as rollback_error:
                errors.append(str(rollback_error))
        data["state"] = "error"
        _write_manifest(root, data)
        raise ValueError(f"恢复失败，已回滚已移动文件：{exc}；{'；'.join(errors)}") from exc
    shutil.rmtree(root)
    return str(data.get("orig_path") or "")


def purge(tid: str, vdb):
    root = _entry_dir(tid)
    data = _read_manifest(tid)
    if data.get("state") not in {"deleted", "error"}:
        raise ValueError("该视频回收站项目前不可彻底删除")
    current = vdb.get(int(data["video_id"]))
    if not current or current.get("status") == "deleted":
        vdb.hard_delete(int(data["video_id"]))
    # 只删记录后重扫可能已重新入库；旧清单只清残留，不误删已恢复记录。
    shutil.rmtree(root)


def purge_all(vdb) -> int:
    items = list_items()
    for item in items:
        purge(item["id"], vdb)
    return len(items)
