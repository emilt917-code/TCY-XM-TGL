"""IMG-D：图片/书籍的虚拟合集、智能筛选、阅读列表与可校验批量撤销。

只保存数据库引用；原媒体路径仅用于展示和备份重映射，不移动或修改文件。
"""
from __future__ import annotations

import json
import re
import time
import uuid


SCHEMA = """
CREATE TABLE IF NOT EXISTS image_collections (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 name TEXT NOT NULL,
 kind TEXT NOT NULL DEFAULT 'collection',
 target TEXT NOT NULL DEFAULT 'images',
 created_at REAL NOT NULL DEFAULT 0,
 updated_at REAL NOT NULL DEFAULT 0,
 UNIQUE(name,kind,target)
);
CREATE TABLE IF NOT EXISTS image_collection_items (
 collection_id INTEGER NOT NULL REFERENCES image_collections(id) ON DELETE CASCADE,
 item_type TEXT NOT NULL,
 item_id INTEGER NOT NULL,
 position INTEGER NOT NULL DEFAULT 0,
 created_at REAL NOT NULL DEFAULT 0,
 PRIMARY KEY(collection_id,item_type,item_id)
);
CREATE INDEX IF NOT EXISTS idx_image_collection_member ON image_collection_items(item_type,item_id);
CREATE TABLE IF NOT EXISTS image_smart_folders (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 name TEXT NOT NULL,
 target TEXT NOT NULL DEFAULT 'images',
 filters_json TEXT NOT NULL DEFAULT '{}',
 created_at REAL NOT NULL DEFAULT 0,
 updated_at REAL NOT NULL DEFAULT 0,
 UNIQUE(name,target)
);
CREATE TABLE IF NOT EXISTS image_batch_operations (
 id TEXT PRIMARY KEY,
 operation TEXT NOT NULL,
 created_at REAL NOT NULL DEFAULT 0,
 undone_at REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS image_batch_before (
 operation_id TEXT NOT NULL REFERENCES image_batch_operations(id) ON DELETE CASCADE,
 image_id INTEGER NOT NULL,
 field TEXT NOT NULL,
 before_value TEXT NOT NULL,
 after_value TEXT NOT NULL,
 PRIMARY KEY(operation_id,image_id,field)
);
"""
IMAGE_FILTER_KEYS = {"q", "format", "orientation", "aspect", "resolution", "year", "rating", "favorite", "tag", "tags", "tag_mode", "tags_not", "tag_namespace", "sort", "folder", "recursive", "collection"}
BOOK_FILTER_KEYS = {"q", "reading", "rating", "favorite", "sort", "kind", "collection", "tags", "tag_mode", "tags_not"}
TARGETS = {"images", "books"}


def clean_name(value):
    value = " ".join(str(value or "").split())[:100]
    if not value:
        raise ValueError("名称不能为空")
    return value


def clean_tags(values, *, limit=100):
    if not isinstance(values, list):
        raise ValueError("标签必须是列表")
    clean, seen = [], set()
    for value in values:
        tag = " ".join(str(value).split())[:100]
        # 命名空间允许中文等 Unicode 字母；统一全角冒号，拒绝空段和控制字符。
        if not tag or any(ord(c) < 32 for c in tag):
            continue
        tag = tag.replace("：", ":")
        if ":" in tag:
            namespace, value_part = tag.split(":", 1)
            if not re.fullmatch(r"[^\s:：]{1,40}", namespace.strip()) or not value_part.strip():
                raise ValueError(f"命名空间标签格式无效：{tag[:50]}；应为 作者:名字")
            tag = namespace.strip() + ":" + value_part.strip()
        key = tag.casefold()
        if key not in seen:
            clean.append(tag)
            seen.add(key)
    if len(clean) > limit:
        raise ValueError(f"标签最多 {limit} 项")
    return clean


def tag_filters(values, key, expression="CASE WHEN tags_manual!='' THEN tags_manual ELSE tags END"):
    """JSON 数组标签的 AND/OR/NOT；书籍由调用方明确传 tags_manual。"""
    tags = clean_tags(values, limit=20)
    if not tags:
        return "", []
    if key == "tags_not":
        return " AND ".join(f"NOT EXISTS (SELECT 1 FROM json_each({expression}) jt WHERE lower(jt.value)=lower(?))" for _ in tags), tags
    if key != "or" or len(tags) == 1:
        return " AND ".join(f"EXISTS (SELECT 1 FROM json_each({expression}) jt WHERE lower(jt.value)=lower(?))" for _ in tags), tags
    alternatives = " OR ".join("lower(jt.value)=lower(?)" for _ in tags)
    return f"EXISTS (SELECT 1 FROM json_each({expression}) jt WHERE {alternatives})", tags


class ImageOrganization:
    def __init__(self, conn, image_db, book_db):
        self.conn, self.idb, self.bdb = conn, image_db, book_db
        self.conn.executescript(SCHEMA)
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.commit()

    def list_collections(self, target, kind="collection"):
        if target not in TARGETS or kind not in {"collection", "reading"}:
            raise ValueError("无效的虚拟组织类型")
        rows = self.conn.fetchall(
            "SELECT c.*,COUNT(i.item_id) item_count FROM image_collections c "
            "LEFT JOIN image_collection_items i ON i.collection_id=c.id "
            "WHERE c.target=? AND c.kind=? GROUP BY c.id ORDER BY lower(c.name),c.id", (target, kind))
        return [dict(row) for row in rows]

    def create_collection(self, name, target="images", kind="collection"):
        name = clean_name(name)
        if target not in TARGETS or kind not in {"collection", "reading"}:
            raise ValueError("无效的虚拟组织类型")
        now = time.time()
        try:
            cursor = self.conn.execute("INSERT INTO image_collections(name,kind,target,created_at,updated_at) VALUES(?,?,?,?,?)", (name, kind, target, now, now))
            self.conn.commit()
        except Exception as exc:
            if "UNIQUE" in str(exc):
                self.conn.rollback()
                raise ValueError("同名合集或阅读列表已存在") from exc
            raise
        return int(cursor.lastrowid)

    def rename_collection(self, collection_id, name):
        current = self.collection(collection_id)
        name = clean_name(name)
        self.conn.execute("UPDATE image_collections SET name=?,updated_at=? WHERE id=?", (name, time.time(), current["id"]))
        self.conn.commit()
        return self.collection(collection_id)

    def delete_collection(self, collection_id):
        current = self.collection(collection_id)
        self.conn.execute("DELETE FROM image_collection_items WHERE collection_id=?", (current["id"],))
        self.conn.execute("DELETE FROM image_collections WHERE id=?", (current["id"],))
        self.conn.commit()
        return current

    def collection(self, collection_id):
        row = self.conn.fetchone("SELECT * FROM image_collections WHERE id=?", (collection_id,))
        if not row:
            raise ValueError("合集或阅读列表不存在")
        return dict(row)

    def item_type(self, target):
        return "image" if target == "images" else "book"

    def get_item(self, target, item_id):
        if target == "images":
            item = self.idb.get(item_id)
            return item if item and item["status"] == "active" else None
        item = self.bdb.get(item_id)
        return item if item and item["status"] in {"active", "error", "unsupported"} else None

    def add_items(self, collection_id, target, item_ids):
        current = self.collection(collection_id)
        if current["target"] != target or target not in TARGETS:
            raise ValueError("合集与媒体类型不匹配")
        if not isinstance(item_ids, list) or not item_ids or len(item_ids) > 5000:
            raise ValueError("请选择 1–5000 项媒体")
        item_type = self.item_type(target)
        added, existing, invalid = 0, 0, []
        candidates = []
        for item_id in dict.fromkeys(int(v) for v in item_ids if not isinstance(v, bool)):
            item = self.get_item(target, item_id)
            if not item:
                invalid.append(item_id)
                continue
            if current["kind"] == "reading" and target == "books" and item["status"] == "unsupported":
                invalid.append(item_id)  # CBR 只能外部打开，不能进入内置连续阅读器。
                continue
            candidates.append(item_id)
        with self.conn._lock:
            self.conn._conn.execute("BEGIN IMMEDIATE")
            try:
                # 位置读取、插入与提交/回滚在同一锁和写事务内；快速并发加入不重号，
                # 也不允许另一线程在事务进行中再次 BEGIN。锁内只用底层连接，避免嵌套拿锁。
                for item_id in candidates:
                    if self.conn._conn.execute("SELECT 1 FROM image_collection_items WHERE collection_id=? AND item_type=? AND item_id=?", (collection_id, item_type, item_id)).fetchone():
                        existing += 1
                        continue
                    position = int(self.conn._conn.execute("SELECT COALESCE(MAX(position),-1)+1 n FROM image_collection_items WHERE collection_id=?", (collection_id,)).fetchone()["n"])
                    self.conn._conn.execute("INSERT INTO image_collection_items(collection_id,item_type,item_id,position,created_at) VALUES(?,?,?,?,?)", (collection_id, item_type, item_id, position, time.time()))
                    added += 1
                self.conn._conn.execute("UPDATE image_collections SET updated_at=? WHERE id=?", (time.time(), collection_id))
                self.conn._conn.commit()
            except Exception:
                self.conn._conn.rollback()
                raise
        return {"added": added, "existing": existing, "invalid": invalid}

    def remove_item(self, collection_id, target, item_id):
        current = self.collection(collection_id)
        if current["target"] != target:
            raise ValueError("合集与媒体类型不匹配")
        cursor = self.conn.execute("DELETE FROM image_collection_items WHERE collection_id=? AND item_type=? AND item_id=?", (collection_id, self.item_type(target), int(item_id)))
        self.conn.commit()
        return cursor.rowcount > 0

    def memberships(self, target, item_id):
        return [dict(row) for row in self.conn.fetchall(
            "SELECT c.id,c.name,c.kind,c.target FROM image_collections c JOIN image_collection_items i ON i.collection_id=c.id WHERE c.target=? AND i.item_type=? AND i.item_id=? ORDER BY c.kind,lower(c.name)", (target, self.item_type(target), int(item_id)))]

    def reorder(self, collection_id, target, item_id, direction):
        current = self.collection(collection_id)
        if current["target"] != target or current["kind"] != "reading" or direction not in {"up", "down"}:
            raise ValueError("仅阅读列表支持上移或下移")
        item_type = self.item_type(target)
        rows = self.conn.fetchall("SELECT item_id FROM image_collection_items WHERE collection_id=? AND item_type=? ORDER BY position,item_id", (collection_id, item_type))
        ids = [int(row["item_id"]) for row in rows]
        if item_id not in ids:
            raise ValueError("该项不在阅读列表中")
        index = ids.index(item_id)
        other = index - 1 if direction == "up" else index + 1
        if not 0 <= other < len(ids):
            return False
        ids[index], ids[other] = ids[other], ids[index]
        with self.conn._lock:
            self.conn._conn.execute("BEGIN IMMEDIATE")
            try:
                for position, current_id in enumerate(ids):
                    self.conn._conn.execute("UPDATE image_collection_items SET position=? WHERE collection_id=? AND item_type=? AND item_id=?", (position, collection_id, item_type, current_id))
                self.conn._conn.commit()
            except Exception:
                self.conn._conn.rollback()
                raise
        return True

    def smart_folders(self, target):
        if target not in TARGETS:
            raise ValueError("无效的媒体类型")
        return [{**dict(row), "filters": json.loads(row["filters_json"] or "{}")} for row in self.conn.fetchall("SELECT * FROM image_smart_folders WHERE target=? ORDER BY lower(name),id", (target,))]

    def create_smart_folder(self, name, target, filters):
        if target not in TARGETS or not isinstance(filters, dict):
            raise ValueError("无效的智能筛选")
        allowed = IMAGE_FILTER_KEYS if target == "images" else BOOK_FILTER_KEYS
        clean = {key: (value if key in {"tags", "tags_not"} and isinstance(value, list) else str(value)[:500])
                 for key, value in filters.items() if key in allowed and str(value).strip()}
        for key in ("tags", "tags_not"):
            if isinstance(clean.get(key), list):
                clean[key] = clean_tags(clean[key], limit=20)
        if not clean:
            raise ValueError("请先设置至少一个筛选条件，再保存智能筛选")
        now = time.time()
        try:
            cursor = self.conn.execute("INSERT INTO image_smart_folders(name,target,filters_json,created_at,updated_at) VALUES(?,?,?,?,?)", (clean_name(name), target, json.dumps(clean, ensure_ascii=False), now, now))
            self.conn.commit()
        except Exception as exc:
            if "UNIQUE" in str(exc):
                self.conn.rollback()
                raise ValueError("同名智能筛选已存在") from exc
            raise
        return int(cursor.lastrowid)

    def delete_smart_folder(self, folder_id):
        cursor = self.conn.execute("DELETE FROM image_smart_folders WHERE id=?", (int(folder_id),))
        self.conn.commit()
        return cursor.rowcount > 0

    def export_data(self):
        collections = []
        for row in self.conn.fetchall("SELECT * FROM image_collections ORDER BY id"):
            items = []
            for item in self.conn.fetchall("SELECT item_type,item_id,position FROM image_collection_items WHERE collection_id=? ORDER BY position,item_id", (row["id"],)):
                target = "images" if item["item_type"] == "image" else "books"
                media = self.idb.get(item["item_id"]) if target == "images" else self.bdb.get(item["item_id"])
                if media and media.get("status") != "deleted":
                    items.append({"path": media["path"], "position": item["position"]})
            collections.append({**dict(row), "items": items})
        return {"image_collections": collections, "image_smart_folders": [dict(row) for row in self.conn.fetchall("SELECT name,target,filters_json FROM image_smart_folders ORDER BY id")]}

    def restore_data(self, collections, smart_folders):
        result = {"collections": 0, "items": 0, "missing": 0, "smart_folders": 0}
        for rec in collections or []:
            if not isinstance(rec, dict) or rec.get("target") not in TARGETS or rec.get("kind") not in {"collection", "reading"}:
                continue
            target, kind = rec["target"], rec["kind"]
            existing = self.conn.fetchone("SELECT id FROM image_collections WHERE name=? AND target=? AND kind=?", (str(rec.get("name") or ""), target, kind))
            collection_id = existing["id"] if existing else self.create_collection(rec.get("name"), target, kind)
            for entry in rec.get("items") or []:
                media = self.idb.get_by_path(entry.get("path") or "") if target == "images" else self.bdb.get_by_path(entry.get("path") or "")
                if not media:
                    result["missing"] += 1
                    continue
                result["items"] += self.add_items(collection_id, target, [media["id"]])["added"]
            result["collections"] += 1
        for rec in smart_folders or []:
            if not isinstance(rec, dict) or rec.get("target") not in TARGETS:
                continue
            try:
                filters = json.loads(rec.get("filters_json") or "{}")
                if not self.conn.fetchone("SELECT id FROM image_smart_folders WHERE name=? AND target=?", (str(rec.get("name") or ""), rec["target"])):
                    self.create_smart_folder(rec.get("name"), rec["target"], filters)
                result["smart_folders"] += 1
            except (TypeError, ValueError) as exc:
                raise ValueError("备份中的图片智能筛选无效") from exc
        return result

    def batch(self, image_ids, operation, value=None, request_id=None):
        if operation not in {"favorite", "rating", "tags_add", "tags_remove"}:
            raise ValueError("不支持的批量操作")
        if not isinstance(image_ids, list) or not image_ids or len(image_ids) > 5000:
            raise ValueError("批量范围必须为 1–5000 张图片")
        ids = list(dict.fromkeys(int(v) for v in image_ids if not isinstance(v, bool)))
        if operation == "favorite":
            value = int(bool(value))
        elif operation == "rating":
            value = int(value)
            if not 0 <= value <= 5:
                raise ValueError("评分必须在 0–5 之间")
        else:
            value = clean_tags(value, limit=20)
            if not value:
                raise ValueError("请至少填写一个要添加或移除的标签")
        operation_id = str(request_id or uuid.uuid4())[:100]
        if self.conn.fetchone("SELECT id FROM image_batch_operations WHERE id=?", (operation_id,)):
            raise ValueError("该批次已经提交，请刷新核对，不重复执行")
        results, audit = [], []
        # 每项独立提交并返回结果；部分失败不回滚其他成功项，可按失败 ID 重试。
        for image_id in ids:
            image = self.idb.get(image_id)
            if not image or image["status"] != "active":
                results.append({"id": image_id, "ok": False, "message": "图片不存在或已缺失"})
                continue
            before = {"favorite": image["favorite"], "rating": image["rating"],
                      "tags_manual": self.conn.fetchone("SELECT tags_manual FROM images WHERE id=?", (image_id,))["tags_manual"]}
            try:
                if operation in {"favorite", "rating"}:
                    self.idb.set_personal(image_id, **{operation: value})
                else:
                    # 首次批量编辑以有效标签为基线，不因新增个人层而意外隐藏自动标签。
                    tags = list(image["tags"])
                    lower = {tag.casefold(): tag for tag in tags}
                    if operation == "tags_add":
                        for tag in value:
                            if tag.casefold() not in lower:
                                tags.append(tag)
                    else:
                        remove = {tag.casefold() for tag in value}
                        tags = [tag for tag in tags if tag.casefold() not in remove]
                    if len(tags) > 100:
                        raise ValueError("添加后会超过每张 100 个标签，未修改此项")
                    self.idb.set_personal(image_id, tags_manual=tags)
                results.append({"id": image_id, "ok": True})
                changed = self.idb.get(image_id)
                raw_tags_after = self.conn.fetchone("SELECT tags_manual FROM images WHERE id=?", (image_id,))["tags_manual"]
                for field, previous in before.items():
                    current_value = raw_tags_after if field == "tags_manual" else changed[field]
                    if current_value != previous:
                        audit.append((operation_id, image_id, field, json.dumps(previous, ensure_ascii=False), json.dumps(current_value, ensure_ascii=False)))
            except (ValueError, TypeError) as exc:
                results.append({"id": image_id, "ok": False, "message": str(exc)})
        self.conn.execute("INSERT INTO image_batch_operations(id,operation,created_at) VALUES(?,?,?)", (operation_id, operation, time.time()))
        self.conn.executemany("INSERT INTO image_batch_before(operation_id,image_id,field,before_value,after_value) VALUES(?,?,?,?,?)", audit)
        self.conn.commit()
        failed = [item["id"] for item in results if not item["ok"]]
        return {"batch_id": operation_id, "results": results, "failed_ids": failed, "succeeded": len(results) - len(failed), "failed": len(failed), "can_undo": bool(audit)}

    def undo(self, operation_id):
        record = self.conn.fetchone("SELECT * FROM image_batch_operations WHERE id=?", (str(operation_id),))
        if not record:
            raise ValueError("批次不存在")
        if record["undone_at"]:
            raise ValueError("该批次已经撤销，不重复执行")
        results = []
        # before/after 快照同时存在，逐项乐观锁；绝不拿批量前的旧列表覆盖后来的人工标签。
        for item in self.conn.fetchall("SELECT * FROM image_batch_before WHERE operation_id=? ORDER BY image_id,field", (record["id"],)):
            image_id, field = item["image_id"], item["field"]
            if field not in {"favorite", "rating", "tags_manual"}:
                continue
            image = self.idb.get(image_id)
            if not image:
                results.append({"id": image_id, "ok": False, "message": "图片不存在，未撤销"})
                continue
            before, after = json.loads(item["before_value"]), json.loads(item["after_value"])
            current_value = self.conn.fetchone(f"SELECT {field} FROM images WHERE id=?", (image_id,))[field]
            if current_value != after:
                results.append({"id": image_id, "ok": False, "message": "后续人工值已变化，跳过未覆盖"})
                continue
            stored, expected = before, after
            cursor = self.conn.execute(f"UPDATE images SET {field}=?,updated_at=? WHERE id=? AND {field}=?", (stored, time.time(), image_id, expected))
            self.conn.commit()
            results.append({"id": image_id, "ok": bool(cursor.rowcount), "message": "已还原" if cursor.rowcount else "并发值已变化，跳过"})
        self.conn.execute("UPDATE image_batch_operations SET undone_at=? WHERE id=?", (time.time(), record["id"]))
        self.conn.commit()
        return {"results": results, "undone": sum(bool(item["ok"]) for item in results), "skipped": sum(not bool(item["ok"]) for item in results)}
