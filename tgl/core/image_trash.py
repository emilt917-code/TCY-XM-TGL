"""图片/书籍回收站：精确移动源文件，软删记录，显式恢复或彻底删除。

普通重扫不会复活 deleted 记录；文件夹书的页图状态随书级联，但保留各页原有状态。
所有清单位于工具目录 _trash/*_image，与游戏/视频条目隔离。
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import threading
import time
import uuid

from . import trash as trash_mod
from .pathguard import path_within
from .paths import data_file


_LOCK = threading.RLock()
_SUFFIX = "_image"


def _entry_dir(tid: str) -> str:
    value = str(tid or "")
    if (not value.endswith(_SUFFIX) or value != os.path.basename(value)
            or os.path.isabs(value) or "/" in value or "\\" in value or value in {".", ".."}):
        raise ValueError("图片回收站项无效")
    root = os.path.realpath(trash_mod._dir())
    path = os.path.realpath(os.path.join(root, value))
    if os.path.dirname(path) != root:
        raise ValueError("图片回收站项越界")
    return path


def _manifest_path(root: str) -> str:
    return os.path.join(root, "image.json")


def _read_manifest(tid: str) -> dict:
    try:
        with open(_manifest_path(_entry_dir(tid)), encoding="utf-8") as handle:
            data = json.load(handle)
        if data.get("id") != tid or data.get("target") not in {"image", "book"}:
            raise ValueError("清单身份不符")
        return data
    except (OSError, ValueError) as exc:
        raise ValueError("图片回收站记录不存在或已损坏") from exc


def _write_manifest(root: str, data: dict):
    os.makedirs(root, exist_ok=True)
    temporary = _manifest_path(root) + f".{os.getpid()}.tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=1)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, _manifest_path(root))


def _inside_roots(path: str, roots: list[str]) -> bool:
    return any(path_within(path, root) and os.path.normcase(os.path.realpath(path)) !=
               os.path.normcase(os.path.realpath(root)) for root in roots if root)


def _file_candidate(path: str, roots: list[str], label: str) -> dict:
    original = str(path or "")
    source = os.path.realpath(original)
    if not original or os.path.islink(original) or not os.path.isfile(source):
        raise ValueError(f"{label}不存在、已缺失或是链接；可只移除库内记录")
    if not _inside_roots(source, roots):
        raise ValueError(f"安全拦截：{label}不在已配置图片扫描根内，拒绝移动文件")
    stat = os.stat(source)
    return {"source": source, "name": os.path.basename(source), "kind": label,
            "size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "is_dir": False}


def _folder_candidate(book: dict, roots: list[str], bdb) -> tuple[dict, list[dict]]:
    original = str(book.get("path") or "")
    source = os.path.realpath(original)
    if not original or os.path.islink(original) or not os.path.isdir(source):
        raise ValueError("书籍目录不存在、已缺失或是链接；可只移除库内记录")
    if not _inside_roots(source, roots):
        raise ValueError("安全拦截：书籍目录不在已配置图片扫描根内，拒绝移动文件")
    # 文件夹书必须是叶子对象，不能把另一本书或另一批未登记页图一起带走。
    for other in bdb.conn.fetchall("SELECT id,path,status FROM books WHERE id!=?", (int(book["id"]),)):
        if other["status"] != "deleted" and path_within(other["path"], source):
            raise ValueError(f"安全拦截：目录内还有另一本书 #{other['id']}，请先分别处理")
    page_keys = {os.path.normcase(os.path.realpath(path)) for path in book.get("pages") or []}
    extras = []
    for current, dirs, files in os.walk(source, followlinks=False):
        if any(os.path.islink(os.path.join(current, name)) for name in dirs + files):
            raise ValueError("安全拦截：书籍目录含符号链接，拒绝整目录移动")
        for name in files:
            path = os.path.realpath(os.path.join(current, name))
            if os.path.normcase(path) not in page_keys:
                extras.append({"path": path, "relative": os.path.relpath(path, source),
                               "size": os.path.getsize(path)})
    stat = os.stat(source)
    return {"source": source, "name": os.path.basename(source) or source,
            "kind": "整本文件夹（含非页图文件）", "size": sum(item["size"] for item in extras),
            "mtime_ns": stat.st_mtime_ns, "is_dir": True}, extras


def delete_preview(target: str, record: dict, roots: list[str], bdb=None) -> dict:
    """只读预览；任何文件边界失败都仍允许 record-only。"""
    kind = str(record.get("kind") or "image") if target == "book" else "image"
    try:
        if target == "image":
            candidate = _file_candidate(record.get("path"), roots, "当前图片")
            extras = []
        elif kind == "folder":
            if bdb is None:
                raise ValueError("缺少书籍数据库")
            candidate, extras = _folder_candidate(record, roots, bdb)
        else:
            candidate = _file_candidate(record.get("path"), roots, f"当前 {kind.upper()} 文件")
            extras = []
        files = [{**candidate, "path": candidate["source"]}]
        warning = ""
    except ValueError as exc:
        files, extras, warning = [], [], str(exc)
    members = _book_members(record, bdb) if target == "book" and kind == "folder" and bdb is not None else []
    return {"target": target, "kind": kind,
            "record": {"id": int(record["id"]), "title": record.get("title") or "", "path": record.get("path") or ""},
            "files": files, "extra_files": extras[:200], "extra_files_total": len(extras),
            "member_count": len([item for item in members if item["previous_status"] != "deleted"]),
            "can_delete_files": not warning, "warning": warning}


def _book_members(book: dict, bdb) -> list[dict]:
    members = []
    for path in book.get("pages") or []:
        image = bdb and getattr(bdb, "image_db", None) and bdb.image_db.get_by_path(path)
        if image is None and bdb is not None:
            # BookDB 与 ImageDB 共用连接；避免为了成员查询修改既有 BookDB 构造接口。
            row = bdb.conn.fetchone("SELECT id,path,status FROM images WHERE path=?", (path,))
            image = dict(row) if row else None
        if image:
            members.append({"id": int(image["id"]), "path": image["path"],
                            "previous_status": image["status"]})
    return members


def _hash_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fingerprint(path: str) -> list[tuple]:
    if os.path.isfile(path):
        return [("", os.path.getsize(path), _hash_file(path))]
    result = []
    for current, dirs, files in os.walk(path):
        dirs.sort()
        for name in sorted(files):
            full = os.path.join(current, name)
            result.append((os.path.relpath(full, path), os.path.getsize(full), _hash_file(full)))
    return sorted(result)


def _remove_source(path: str):
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    else:
        os.unlink(path)


def _move_verified(source: str, target: str, expected: dict | None = None):
    """同卷 rename；跨卷复制到临时路径、逐文件 SHA256 校验后才删源。"""
    if expected and expected.get("mtime_ns") is not None:
        stat = os.stat(source)
        size_changed = not expected.get("is_dir") and stat.st_size != int(expected.get("size") or 0)
        if stat.st_mtime_ns != int(expected["mtime_ns"]) or size_changed:
            raise OSError("源文件在预览后已变化，未移动；请重新核对")
    if os.path.exists(target):
        raise OSError("回收站目标已存在，未覆盖")
    try:
        os.rename(source, target)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
    partial = target + ".partial"
    if os.path.exists(partial):
        raise OSError("回收站临时目标已存在，未覆盖")
    try:
        if os.path.isdir(source):
            shutil.copytree(source, partial, copy_function=shutil.copy2)
        else:
            shutil.copy2(source, partial)
        if _fingerprint(source) != _fingerprint(partial):
            raise OSError("跨卷复制校验失败，源文件未删除")
        os.replace(partial, target)
        _remove_source(source)
    finally:
        # partial 是本条目新建的半成品；源仍在时清理不会碰源文件。
        if os.path.exists(partial) and os.path.exists(source):
            _remove_source(partial)


def _soft_delete(data: dict, idb, bdb):
    conn = idb.conn
    with conn._lock:
        conn._conn.execute("BEGIN IMMEDIATE")
        try:
            table = "images" if data["target"] == "image" else "books"
            cursor = conn._conn.execute(
                f"UPDATE {table} SET status='deleted',updated_at=? WHERE id=? AND status!='deleted'",
                (time.time(), int(data["item_id"])))
            if not cursor.rowcount:
                raise ValueError("记录已移除或状态已变化，请刷新核对")
            for member in data.get("members") or []:
                if member["previous_status"] != "deleted":
                    conn._conn.execute("UPDATE images SET status='deleted',updated_at=? WHERE id=? AND status!='deleted'",
                                       (time.time(), int(member["id"])))
            conn._conn.commit()
        except Exception:
            conn._conn.rollback()
            raise


def _restore_records(data: dict, idb, bdb):
    conn = idb.conn
    previous = data.get("previous_status") or "active"
    with conn._lock:
        conn._conn.execute("BEGIN IMMEDIATE")
        try:
            table = "images" if data["target"] == "image" else "books"
            conn._conn.execute(f"UPDATE {table} SET status=?,updated_at=? WHERE id=?",
                               (previous, time.time(), int(data["item_id"])))
            for member in data.get("members") or []:
                if member["previous_status"] != "deleted":
                    conn._conn.execute("UPDATE images SET status=?,updated_at=? WHERE id=? AND status='deleted'",
                                       (member["previous_status"] or "active", time.time(), int(member["id"])))
            conn._conn.commit()
        except Exception:
            conn._conn.rollback()
            raise


def _cache_entries(data: dict, idb, bdb) -> list[dict]:
    entries = []
    if data["target"] == "image":
        image = idb.get(int(data["item_id"]))
        if image and image.get("status") == "deleted" and image.get("thumb_path"):
            entries.append({"path": image["thumb_path"], "kind": "thumb"})
        if not image or image.get("status") == "deleted":
            for extension in (".bmp", ".png"):
                entries.append({"path": os.path.join(data_file("wallpaper"), f"image_{int(data['item_id'])}{extension}"),
                                "kind": "wallpaper"})
    else:
        book = bdb.get(int(data["item_id"]))
        if book and book.get("status") == "deleted" and book.get("cover_path"):
            entries.append({"path": book["cover_path"], "kind": "book_cover"})
        for member in data.get("members") or []:
            if member["previous_status"] == "deleted":
                continue
            image = idb.get(int(member["id"]))
            if image and image.get("status") == "deleted" and image.get("thumb_path"):
                entries.append({"path": image["thumb_path"], "kind": "thumb"})
    return entries


def _hard_delete_records(data: dict, idb, bdb):
    conn = idb.conn
    with conn._lock:
        conn._conn.execute("BEGIN IMMEDIATE")
        try:
            if data["target"] == "image":
                current = conn._conn.execute("SELECT status FROM images WHERE id=?", (int(data["item_id"]),)).fetchone()
                if current and current["status"] == "deleted":
                    conn._conn.execute("DELETE FROM image_collection_items WHERE item_type='image' AND item_id=?", (int(data["item_id"]),))
                    conn._conn.execute("DELETE FROM image_batch_before WHERE image_id=?", (int(data["item_id"]),))
                    conn._conn.execute("DELETE FROM images WHERE id=?", (int(data["item_id"]),))
            else:
                current = conn._conn.execute("SELECT status FROM books WHERE id=?", (int(data["item_id"]),)).fetchone()
                if current and current["status"] == "deleted":
                    for member in data.get("members") or []:
                        if member["previous_status"] == "deleted":
                            continue
                        image = conn._conn.execute("SELECT status FROM images WHERE id=?", (int(member["id"]),)).fetchone()
                        if image and image["status"] == "deleted":
                            conn._conn.execute("DELETE FROM image_collection_items WHERE item_type='image' AND item_id=?", (int(member["id"]),))
                            conn._conn.execute("DELETE FROM image_batch_before WHERE image_id=?", (int(member["id"]),))
                            conn._conn.execute("DELETE FROM images WHERE id=?", (int(member["id"]),))
                    conn._conn.execute("DELETE FROM image_collection_items WHERE item_type='book' AND item_id=?", (int(data["item_id"]),))
                    conn._conn.execute("DELETE FROM books WHERE id=?", (int(data["item_id"]),))
            conn._conn.commit()
        except Exception:
            conn._conn.rollback()
            raise


def _clean_caches(entries: list[dict]):
    roots = {"thumb": os.path.realpath(data_file("image_thumbs")),
             "book_cover": os.path.realpath(data_file("book_covers")),
             "wallpaper": os.path.realpath(data_file("wallpaper"))}
    errors = []
    for entry in entries:
        path = os.path.realpath(entry.get("path") or "")
        if not path_within(path, roots[entry["kind"]]) or not os.path.isfile(path):
            continue
        try:
            os.unlink(path)
        except OSError as exc:
            errors.append(f"{path}：{exc}")
    return errors


def move_to_trash(target: str, record: dict, candidates: list[dict], idb, bdb,
                  request_id: str = "", extras: list[dict] | None = None) -> str:
    with _LOCK:
        request_id = str(request_id or "")[:100]
        if request_id:
            existing = next((item for item in list_items() if item.get("request_id") == request_id), None)
            if existing:
                if existing.get("target") != target or int(existing.get("item_id")) != int(record["id"]):
                    raise ValueError("请求 ID 已用于其他图片项目，请刷新后使用新请求 ID")
                if existing.get("state") != "deleted":
                    raise ValueError("同一请求已有中断/异常清单，请先在设置页图片回收站核对")
                return existing["id"]
        current = (idb if target == "image" else bdb).get(int(record["id"]))
        if not current or current.get("status") == "deleted":
            raise ValueError("记录不存在或已移除，请刷新核对")
        tid = f"{int(time.time() * 1000)}_{target}{int(record['id'])}_{uuid.uuid4().hex[:8]}{_SUFFIX}"
        root = _entry_dir(tid)
        os.makedirs(root, exist_ok=False)
        data = {"id": tid, "request_id": request_id, "target": target,
                "kind": record.get("kind") or "image", "item_id": int(record["id"]),
                "title": record.get("title") or "", "orig_path": record.get("path") or "",
                "previous_status": current.get("status") or "active", "deleted_at": time.time(),
                "state": "moving", "members": _book_members(record, bdb) if target == "book" and record.get("kind") == "folder" else [],
                "extra_files": extras or [],
                "files": [{"source": item["source"], "name": item["name"], "kind": item["kind"],
                           "size": item.get("size") or 0, "mtime_ns": item.get("mtime_ns"),
                           "is_dir": bool(item.get("is_dir")),
                           "stored": os.path.join(root, f"{index:02d}_{item['name']}"), "moved": False}
                          for index, item in enumerate(candidates)]}
        _write_manifest(root, data)
        database_changed = False
        try:
            for item in data["files"]:
                _move_verified(item["source"], item["stored"], item)
                item["moved"] = True
                _write_manifest(root, data)
            _soft_delete(data, idb, bdb)
            database_changed = True
            data["state"] = "deleted"
            _write_manifest(root, data)
            return tid
        except Exception as exc:
            errors = []
            if database_changed:
                try:
                    _restore_records(data, idb, bdb)
                except Exception as restore_error:
                    errors.append(f"数据库回滚失败，文件保留在回收站：{restore_error}")
            for item in reversed(data["files"]) if not errors else []:
                # 目标已生成但 moved 标志尚未落盘时，也纳入回滚/保留清单。
                if not os.path.exists(item["stored"]):
                    continue
                item["moved"] = True
                try:
                    if os.path.exists(item["source"]):
                        raise OSError("原路径已存在，未覆盖；两边文件均保留供人工核对")
                    os.makedirs(os.path.dirname(item["source"]), exist_ok=True)
                    _move_verified(item["stored"], item["source"])
                    item["moved"] = False
                except OSError as rollback_error:
                    errors.append(f"{item['source']}：{rollback_error}")
            data["state"] = "error" if errors else "rolled_back"
            _write_manifest(root, data)
            if not errors:
                shutil.rmtree(root)
            raise ValueError(f"移动回收站失败，已回滚：{exc}" if not errors else
                             f"操作未完成，源文件与回收站副本均已保留，请人工核对：{exc}；{'；'.join(errors)}") from exc


def list_items() -> list[dict]:
    items = []
    try:
        names = os.listdir(trash_mod._dir())
    except OSError:
        return []
    for name in names:
        if not name.endswith(_SUFFIX):
            continue
        try:
            data = _read_manifest(name)
        except ValueError:
            continue
        items.append({**data, "folder_name": data.get("title") or f"图片 #{data.get('item_id')}",
                      "file_count": sum(bool(item.get("moved")) for item in data.get("files", [])),
                      "target_label": "单图" if data["target"] == "image" else f"{str(data.get('kind') or '').upper()} 书籍"})
    return sorted(items, key=lambda item: -float(item.get("deleted_at") or 0))


def find_request(request_id: str):
    value = str(request_id or "")[:100]
    return next((item for item in list_items() if value and item.get("request_id") == value), None)


def recover_interrupted():
    """只按实际文件对账，不自动删除源路径或回收站副本。"""
    for data in list_items():
        if data.get("state") not in {"moving", "restoring"}:
            continue
        changed = False
        for item in data.get("files", []):
            stored_exists = os.path.exists(item["stored"])
            source_exists = os.path.exists(item["source"])
            # 两边都存在说明跨卷复制后源未删、或源路径被重新占用；保留两者，恢复时拒绝覆盖。
            moved = bool(stored_exists)
            if item.get("moved") != moved:
                item["moved"] = moved
                changed = True
            if not stored_exists and not source_exists:
                item["diagnostic"] = "源路径与回收站文件均不存在，请人工核对"
                changed = True
        if changed or data.get("state") != "error":
            data["state"] = "error"
            _write_manifest(_entry_dir(data["id"]), data)


def restore(tid: str, idb, bdb) -> str:
    with _LOCK:
        root = _entry_dir(tid)
        data = _read_manifest(tid)
        if data.get("state") not in {"deleted", "error"}:
            raise ValueError("该图片回收站项目前不可恢复")
        for item in data["files"]:
            if item.get("moved") and os.path.exists(item["source"]):
                raise ValueError(f"原路径已存在，先移走再恢复；回收站副本未动：{item['source']}")
        restored = []
        data["state"] = "restoring"
        _write_manifest(root, data)
        try:
            for item in data["files"]:
                if not item.get("moved"):
                    continue
                if not os.path.exists(item["stored"]):
                    raise OSError(f"回收站文件缺失：{item['stored']}")
                os.makedirs(os.path.dirname(item["source"]), exist_ok=True)
                _move_verified(item["stored"], item["source"])
                item["moved"] = False
                restored.append(item)
                _write_manifest(root, data)
            _restore_records(data, idb, bdb)
        except Exception as exc:
            errors = []
            for item in reversed(restored):
                try:
                    if os.path.exists(item["stored"]):
                        raise OSError("回收站目标已存在，未覆盖")
                    _move_verified(item["source"], item["stored"])
                    item["moved"] = True
                except OSError as rollback_error:
                    errors.append(str(rollback_error))
            data["state"] = "error"
            _write_manifest(root, data)
            raise ValueError(f"恢复失败，已回滚已移动文件：{exc}；{'；'.join(errors)}") from exc
        shutil.rmtree(root)
        return str(data.get("orig_path") or "")


def purge(tid: str, idb, bdb):
    with _LOCK:
        root = _entry_dir(tid)
        data = _read_manifest(tid)
        if data.get("state") not in {"deleted", "error"}:
            raise ValueError("该图片回收站项目前不可彻底删除")
        current = (idb if data["target"] == "image" else bdb).get(int(data["item_id"]))
        if current and current.get("status") != "deleted":
            for item in data.get("files", []):
                if item.get("moved") and os.path.exists(item["stored"]) and not os.path.exists(item["source"]):
                    raise ValueError("记录已恢复且回收站持有唯一文件副本；请先恢复或重新删除，禁止直接清空")
        caches = _cache_entries(data, idb, bdb)
        _hard_delete_records(data, idb, bdb)
        errors = []
        try:
            shutil.rmtree(root)
        except OSError as exc:
            errors.append(f"回收站残留待重试清理：{exc}")
        errors.extend(_clean_caches(caches))
        if errors:
            raise ValueError("记录已彻底清除；部分残留需人工核对：" + "；".join(errors))


def purge_all(idb, bdb) -> int:
    count = 0
    errors = []
    for item in list_items():
        try:
            purge(item["id"], idb, bdb)
            count += 1
        except ValueError as exc:
            errors.append(f"{item.get('folder_name') or item['id']}：{exc}")
    if errors:
        raise ValueError(f"已清理 {count} 项；{len(errors)} 项未清理：" + "；".join(errors))
    return count
