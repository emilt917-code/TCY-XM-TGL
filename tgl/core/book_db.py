"""图片库 B1：以真实目录 path 为主键的书籍、个人数据与阅读进度。"""
from __future__ import annotations

import json
import os
import re
import time


def natural_key(value):
    return tuple((0, int(part)) if part.isdigit() else (1, part.casefold())
                 for part in re.split(r"(\d+)", value or ""))


def _path_within(path, root):
    try:
        return os.path.commonpath([os.path.realpath(root), os.path.realpath(path)]) == os.path.realpath(root)
    except (OSError, ValueError):  # Windows 不同盘符没有 commonpath。
        return False


def _rule_key(path):
    return os.path.normcase(os.path.realpath(path))


SCHEMA = """
CREATE TABLE IF NOT EXISTS books (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 kind TEXT NOT NULL DEFAULT 'folder', path TEXT NOT NULL UNIQUE, parent_path TEXT NOT NULL DEFAULT '',
 title TEXT NOT NULL DEFAULT '', title_manual TEXT NOT NULL DEFAULT '',
 page_paths TEXT NOT NULL DEFAULT '[]', page_count INTEGER NOT NULL DEFAULT 0,
 size_bytes INTEGER NOT NULL DEFAULT 0, file_mtime REAL NOT NULL DEFAULT 0,
 cover_path TEXT NOT NULL DEFAULT '', cover_status TEXT NOT NULL DEFAULT 'pending', cover_error TEXT NOT NULL DEFAULT '', cover_used_at REAL NOT NULL DEFAULT 0,
 status TEXT NOT NULL DEFAULT 'active', scan_error TEXT NOT NULL DEFAULT '',
 rating INTEGER NOT NULL DEFAULT 0, favorite INTEGER NOT NULL DEFAULT 0, notes TEXT NOT NULL DEFAULT '',
 tags_manual TEXT NOT NULL DEFAULT '', current_page INTEGER NOT NULL DEFAULT 0, completed INTEGER NOT NULL DEFAULT 0,
 last_read_at REAL NOT NULL DEFAULT 0, reader_mode TEXT NOT NULL DEFAULT 'single', fit_mode TEXT NOT NULL DEFAULT 'page',
 direction TEXT NOT NULL DEFAULT 'ltr', double_page INTEGER NOT NULL DEFAULT 0,
 created_at REAL NOT NULL DEFAULT 0, updated_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_books_status ON books(status);
CREATE INDEX IF NOT EXISTS idx_books_parent ON books(parent_path);
"""


class BookDB:
    def __init__(self, conn):
        self.conn = conn
        self.conn.executescript(SCHEMA)
        cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(books)")}
        migrations = {
            "tags_manual": "TEXT NOT NULL DEFAULT ''", "current_page": "INTEGER NOT NULL DEFAULT 0",
            "completed": "INTEGER NOT NULL DEFAULT 0", "last_read_at": "REAL NOT NULL DEFAULT 0",
            "reader_mode": "TEXT NOT NULL DEFAULT 'single'", "fit_mode": "TEXT NOT NULL DEFAULT 'page'",
            "direction": "TEXT NOT NULL DEFAULT 'ltr'", "double_page": "INTEGER NOT NULL DEFAULT 0",
            "reader_rotation": "INTEGER NOT NULL DEFAULT 0",
            "scan_error": "TEXT NOT NULL DEFAULT ''", "cover_used_at": "REAL NOT NULL DEFAULT 0",
        }
        for name, ddl in migrations.items():
            if name not in cols:
                self.conn.execute(f"ALTER TABLE books ADD COLUMN {name} {ddl}")

    @staticmethod
    def _dict(row):
        if not row:
            return None
        data = dict(row)
        data["title_scan"] = data["title"]
        if data["title_manual"]:
            data["title"] = data["title_manual"]
        try:
            pages = json.loads(data["page_paths"] or "[]")
        except ValueError:
            pages = []
        data["pages"] = pages if isinstance(pages, list) else []
        try:
            data["tags"] = json.loads(data["tags_manual"] or "[]")
        except ValueError:
            data["tags"] = []
        data["reading_status"] = "completed" if data["completed"] else ("reading" if data["current_page"] or data["last_read_at"] else "unread")
        data["progress_percent"] = min(100, round((data["current_page"] + 1) * 100 / data["page_count"])) if data["page_count"] and data["last_read_at"] else 0
        return data

    def get(self, book_id):
        return self._dict(self.conn.fetchone("SELECT * FROM books WHERE id=?", (book_id,)))

    def get_by_path(self, path):
        return self._dict(self.conn.fetchone("SELECT * FROM books WHERE path=?", (path,)))

    def rebuild(self, images, readable_roots, protected_roots=(), *, detection_mode="auto",
                comic_roots=(), include_paths=(), exclude_paths=()):
        """只重建文件夹书；人工排除 > 人工指定 > 漫画根，CBZ/CBR/PDF 不经过此规则。"""
        if detection_mode not in {"auto", "roots"}:
            raise ValueError("无效的漫画识别方式")
        comic_root_keys = {_rule_key(root) for root in comic_roots}
        include_keys = {_rule_key(path) for path in include_paths}
        exclude_keys = {_rule_key(path) for path in exclude_paths}

        def scoped_out(folder):
            key = _rule_key(folder)
            if key in exclude_keys:
                return True
            if key in include_keys or detection_mode == "auto":
                return False
            return not any(_path_within(folder, root) for root in comic_root_keys)

        groups = {}
        for image in images:
            folder = os.path.dirname(os.path.realpath(image["path"]))
            if any(_path_within(folder, root) for root in readable_roots):
                groups.setdefault(folder, []).append(image)
        seen = set()
        now = time.time()
        for folder, pages in groups.items():
            if len(pages) < 2:  # 单图仍是单图，不伪装成一本两页漫画。
                continue
            if scoped_out(folder):
                continue
            ordered = sorted(pages, key=lambda p: natural_key(os.path.basename(p["path"])))
            paths = [p["path"] for p in ordered]
            collisions = {}
            for path in paths:
                digits = re.findall(r"\d+", os.path.splitext(os.path.basename(path))[0])
                key = tuple(int(value) for value in digits)
                if key:
                    collisions.setdefault(key, []).append(os.path.basename(path))
            ambiguous = [names for names in collisions.values() if len(names) > 1]
            error = "数字页序有歧义：" + "；".join(" / ".join(v) for v in ambiguous[:4]) if ambiguous else ""
            existing = self.get_by_path(folder)
            if existing and existing.get("status") == "deleted":
                continue  # 软删只能由回收站显式恢复，普通重扫不复活。
            page_count = len(paths)
            max_mtime = max((p.get("file_mtime") or 0 for p in pages), default=0)
            size = sum(p.get("size_bytes") or 0 for p in pages)
            current = min(existing["current_page"], page_count - 1) if existing else 0
            cover_status = existing["cover_status"] if existing else "pending"
            cover_path = existing["cover_path"] if existing else ""
            if not existing or existing["page_paths"] != json.dumps(paths, ensure_ascii=False) \
                    or float(existing["file_mtime"]) != float(max_mtime):
                cover_status, cover_path = "pending", ""
            values = (folder, os.path.basename(folder) or folder, json.dumps(paths, ensure_ascii=False),
                      page_count, size, max_mtime, current, cover_status, cover_path, error, now)
            if existing:
                self.conn.execute("UPDATE books SET parent_path=?,title=?,page_paths=?,page_count=?,size_bytes=?,file_mtime=?,current_page=?,cover_status=?,cover_path=?,scan_error=?,status='active',updated_at=? WHERE id=?", (*values, existing["id"]))
            else:
                self.conn.execute("INSERT INTO books(parent_path,title,page_paths,page_count,size_bytes,file_mtime,current_page,cover_status,cover_path,scan_error,updated_at,path,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (*values, folder, now))
            seen.add(folder)
        changed = 0
        excluded = 0
        for row in self.conn.fetchall("SELECT id,path,status FROM books WHERE kind='folder' AND status IN ('active','excluded')"):
            if row["path"] in seen:
                continue
            try:
                protected = any(os.path.commonpath([os.path.realpath(root), os.path.realpath(row["path"])]) == os.path.realpath(root)
                                for root in protected_roots)
            except ValueError:
                protected = True
            if scoped_out(row["path"]):
                if row["status"] != "excluded":
                    self.conn.execute("UPDATE books SET status='excluded',updated_at=? WHERE id=?", (now, row["id"]))
                    excluded += 1
                continue
            if protected:
                continue
            self.conn.execute("UPDATE books SET status='missing',updated_at=? WHERE id=?", (now, row["id"]))
            changed += 1
        self.conn.commit()
        return {"books": len(seen), "missing": changed, "excluded": excluded}

    def rebuild_cbz(self, paths, readable_roots, protected_roots=(), force=False):
        from .comic_archive import inspect_cbz
        seen = set()
        result = {"cbz_books": 0, "cbz_failed": 0, "cbz_skipped": 0, "book_missing": 0}
        now = time.time()
        for candidate in paths:
            path = os.path.realpath(candidate)
            if not any(_path_within(path, root) for root in readable_roots):
                continue
            if path in seen:
                result["cbz_skipped"] += 1
                continue
            seen.add(path)
            existing = self.get_by_path(path)
            if existing and existing.get("status") == "deleted":
                result["cbz_skipped"] += 1
                continue
            try:
                stat = os.stat(path)
                if existing and existing["kind"] == "cbz" and not force and int(existing["size_bytes"]) == stat.st_size and float(existing["file_mtime"]) == stat.st_mtime:
                    if existing["status"] in {"active", "error"}:
                        result["cbz_skipped"] += 1
                        result["cbz_books"] += int(existing["status"] == "active")
                        result["cbz_failed"] += int(existing["status"] == "error")
                        continue
                meta = inspect_cbz(path)
                pages_json = json.dumps(meta["pages"], ensure_ascii=False)
                valid = bool(meta["pages"])
                status = "active" if valid else "error"
                current = existing["current_page"] if existing else 0
                if valid:
                    current = min(current, max(0, len(meta["pages"]) - 1))
                # 错误包没有可信新页序：保留旧页码，修复/重扫后再按新页数收敛。
                cover_status = existing["cover_status"] if existing else "pending"
                cover_path = existing["cover_path"] if existing else ""
                if not existing or existing["kind"] != "cbz" or existing["page_paths"] != pages_json or float(existing["file_mtime"]) != float(meta["file_mtime"]):
                    cover_status, cover_path = "pending", ""
                values = ("cbz", meta["parent_path"], meta["title"], pages_json, len(meta["pages"]), meta["size_bytes"], meta["file_mtime"], current, cover_status, cover_path, meta["error"], status, now)
                if existing:
                    self.conn.execute("UPDATE books SET kind=?,parent_path=?,title=?,page_paths=?,page_count=?,size_bytes=?,file_mtime=?,current_page=?,cover_status=?,cover_path=?,scan_error=?,status=?,updated_at=? WHERE id=?", (*values, existing["id"]))
                else:
                    self.conn.execute("INSERT INTO books(kind,parent_path,title,page_paths,page_count,size_bytes,file_mtime,current_page,cover_status,cover_path,scan_error,status,updated_at,path,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (*values, path, now))
                result["cbz_books"] += int(valid)
                result["cbz_failed"] += int(not valid)
            except OSError as exc:
                result["cbz_failed"] += 1
                self.conn.execute("INSERT INTO books(kind,path,parent_path,title,status,scan_error,created_at,updated_at) VALUES('cbz',?,?,?,'error',?,?,?) ON CONFLICT(path) DO UPDATE SET status='error',scan_error=excluded.scan_error,updated_at=excluded.updated_at", (path, os.path.dirname(path), os.path.basename(path), str(exc)[:400], now, now))
        for row in self.conn.fetchall("SELECT id,path FROM books WHERE kind='cbz' AND status IN ('active','error')"):
            if row["path"] not in seen and not any(_path_within(row["path"], root) for root in protected_roots):
                self.conn.execute("UPDATE books SET status='missing',updated_at=? WHERE id=?", (now, row["id"]))
                result["book_missing"] += 1
        self.conn.commit()
        return result

    def rebuild_cbr(self, paths, readable_roots, protected_roots=()):
        """CBR 仅登记外部打开，不把 CBZ 的成功冒称 RAR 解码能力。"""
        seen = set()
        missing = 0
        now = time.time()
        for candidate in paths:
            path = os.path.realpath(candidate)
            if not any(_path_within(path, root) for root in readable_roots):
                continue
            if path in seen:
                continue
            seen.add(path)
            stat = os.stat(path)
            existing = self.get_by_path(path)
            if existing and existing.get("status") == "deleted":
                continue
            values = ("cbr", os.path.dirname(path), os.path.splitext(os.path.basename(path))[0], stat.st_size, stat.st_mtime, now)
            if existing:
                self.conn.execute("UPDATE books SET kind=?,parent_path=?,title=?,size_bytes=?,file_mtime=?,status='unsupported',scan_error='CBR 尚未验证内置解码；请使用系统外部打开',updated_at=? WHERE id=?", (*values, existing["id"]))
            else:
                self.conn.execute("INSERT INTO books(kind,parent_path,title,size_bytes,file_mtime,status,scan_error,updated_at,path,created_at) VALUES(?,?,?,?,?,'unsupported','CBR 尚未验证内置解码；请使用系统外部打开',?,?,?)", (*values, path, now))
        for row in self.conn.fetchall("SELECT id,path FROM books WHERE kind='cbr' AND status='unsupported'"):
            if row["path"] not in seen and not any(_path_within(row["path"], root) for root in protected_roots):
                self.conn.execute("UPDATE books SET status='missing',updated_at=? WHERE id=?", (now, row["id"]))
                missing += 1
        self.conn.commit()
        return {"cbr_books": len(seen), "cbr_missing": missing}

    def rebuild_pdf(self, paths, readable_roots, protected_roots=()):
        """只登记 PDF 来源；页数和封面由当前阅读任务按需获取，不做全库预渲染。"""
        seen = set()
        missing = 0
        now = time.time()
        for candidate in paths:
            path = os.path.realpath(candidate)
            if not any(_path_within(path, root) for root in readable_roots) or path in seen:
                continue
            seen.add(path)
            try:
                stat = os.stat(path)
            except OSError:
                continue
            existing = self.get_by_path(path)
            if existing and existing.get("status") == "deleted":
                continue
            if existing:
                changed = int(existing["size_bytes"]) != stat.st_size or float(existing["file_mtime"]) != float(stat.st_mtime)
                cover_status = "pending" if changed else existing["cover_status"]
                cover_path = "" if changed else existing["cover_path"]
                self.conn.execute("UPDATE books SET kind='pdf',parent_path=?,title=?,size_bytes=?,file_mtime=?,cover_status=?,cover_path=?,status='active',scan_error=?,updated_at=? WHERE id=?",
                                  (os.path.dirname(path), os.path.splitext(os.path.basename(path))[0], stat.st_size, stat.st_mtime,
                                   cover_status, cover_path, "" if changed else existing["scan_error"], now, existing["id"]))
            else:
                self.conn.execute("INSERT INTO books(kind,path,parent_path,title,page_paths,page_count,size_bytes,file_mtime,status,scan_error,created_at,updated_at) VALUES('pdf',?,?,?, '[]',0,?,?,'active','页数待打开读取',?,?)",
                                  (path, os.path.dirname(path), os.path.splitext(os.path.basename(path))[0], stat.st_size, stat.st_mtime, now, now))
        for row in self.conn.fetchall("SELECT id,path FROM books WHERE kind='pdf' AND status IN ('active','error')"):
            if row["path"] not in seen and not any(_path_within(row["path"], root) for root in protected_roots):
                self.conn.execute("UPDATE books SET status='missing',updated_at=? WHERE id=?", (now, row["id"]))
                missing += 1
        self.conn.commit()
        return {"pdf_books": len(seen), "pdf_missing": missing}

    @staticmethod
    def assert_pdf_source(book, source):
        if not isinstance(source, dict) or int(source.get("size_bytes", -1)) != int(book["size_bytes"]) \
                or float(source.get("file_mtime", -1)) != float(book["file_mtime"]):
            raise ValueError("PDF 来源签名已过期；旧阅读页不能回写，请刷新后重试")

    def update_pdf_metadata(self, book_id, page_count, source):
        page_count = int(page_count)
        if not 1 <= page_count <= 200000:
            raise ValueError("PDF 页数必须在 1–200000 之间")
        book = self.get(book_id)
        if not book or book["kind"] != "pdf" or book.get("status") == "deleted":
            raise ValueError("PDF 书籍不存在或已移除")
        self.assert_pdf_source(book, source)
        current = min(book["current_page"], page_count - 1)
        self.conn.execute("UPDATE books SET page_count=?,current_page=?,status='active',scan_error='',updated_at=? WHERE id=?",
                          (page_count, current, time.time(), book_id))
        self.conn.commit()
        return self.get(book_id)

    def set_pdf_error(self, book_id, message, source):
        book = self.get(book_id)
        if not book or book["kind"] != "pdf" or book.get("status") == "deleted":
            raise ValueError("PDF 书籍不存在或已移除")
        self.assert_pdf_source(book, source)
        self.conn.execute("UPDATE books SET status='error',scan_error=?,updated_at=? WHERE id=?",
                          (str(message)[:400], time.time(), book_id))
        self.conn.commit()
        return self.get(book_id)

    def list(self, filters=None, page=None, per_page=60):
        filters = filters or {}
        where, params = ["status='active'", "kind IN ('folder','cbz','pdf')"], []
        if filters.get("kind") == "comic":
            where.append("kind IN ('folder','cbz')")  # 漫画分组：文件夹与 CBZ 一起排除 PDF
        elif filters.get("kind") == "folder":
            where.append("kind='folder'")
        elif filters.get("kind") == "cbz":
            where.append("kind='cbz'")
        elif filters.get("kind") == "cbr":
            where = ["kind='cbr'", "status='unsupported'"]
        elif filters.get("kind") == "pdf":
            where.append("kind='pdf'")
        if filters.get("reading") == "error":
            if filters.get("kind") == "comic":
                where = ["kind='cbz'", "status='error'"]  # 漫画分组不含 PDF 错误
            elif filters.get("kind") in {"folder", "cbr"}:
                where.append("0")  # 不兼容的格式与错误筛选应无结果，不能改返回 CBZ。
            elif filters.get("kind") == "pdf":
                where = ["kind='pdf'", "status='error'"]
            else:
                where = ["kind IN ('cbz','pdf')", "status='error'"]
        if filters.get("q"):
            where.append("(title LIKE ? OR title_manual LIKE ? OR path LIKE ?)")
            q = "%" + filters["q"] + "%"
            params.extend([q, q, q])
        if filters.get("favorite"):
            where.append("favorite=1")
        if filters.get("rating"):
            where.append("rating>=?")
            params.append(max(0, min(5, int(filters["rating"]))))
        if filters.get("reading") == "unread":
            where.append("completed=0 AND current_page=0 AND last_read_at=0")
        elif filters.get("reading") == "reading":
            where.append("completed=0 AND (current_page>0 OR last_read_at>0)")
        elif filters.get("reading") == "completed":
            where.append("completed=1")
        from tgl.core.image_organization import tag_filters
        for key in ("tags", "tags_not"):
            if filters.get(key):
                clause, values = tag_filters(filters[key], "tags_not" if key == "tags_not" else filters.get("tag_mode", "and"), expression="tags_manual")
                where.append(clause)
                params.extend(values)
        if filters.get("collection"):
            where.append("EXISTS (SELECT 1 FROM image_collections oc JOIN image_collection_items oi ON oi.collection_id=oc.id WHERE oc.id=? AND oc.target='books' AND oc.kind='collection' AND oi.item_type='book' AND oi.item_id=books.id)")
            params.append(int(filters["collection"]))
        if filters.get("reading_list"):
            where.append("EXISTS (SELECT 1 FROM image_collections oc JOIN image_collection_items oi ON oi.collection_id=oc.id WHERE oc.id=? AND oc.target='books' AND oc.kind='reading' AND oi.item_type='book' AND oi.item_id=books.id)")
            params.append(int(filters["reading_list"]))
        orders = {"recent": "last_read_at DESC,title COLLATE NOCASE ASC", "name": "COALESCE(NULLIF(title_manual,''),title) COLLATE NOCASE ASC",
                  "rating": "rating DESC,title COLLATE NOCASE ASC", "pages": "page_count DESC,title COLLATE NOCASE ASC"}
        order = orders.get(filters.get("sort"), orders["recent"])
        where_params = list(params)
        if filters.get("reading_list"):
            order = "(SELECT oi.position FROM image_collection_items oi WHERE oi.collection_id=? AND oi.item_type='book' AND oi.item_id=books.id) ASC"
            params_for_order = [int(filters["reading_list"])]
        else:
            params_for_order = []
        sql = f"SELECT * FROM books WHERE {' AND '.join(where)} ORDER BY {order}"
        params = [*params, *params_for_order]
        if page is not None:
            page = max(1, int(page))
            per_page = max(12, min(500, int(per_page)))
            total = int(self.conn.fetchone(f"SELECT COUNT(*) n FROM books WHERE {' AND '.join(where)}", where_params)["n"])
            rows = self.conn.fetchall(sql + " LIMIT ? OFFSET ?", (*params, per_page, (page - 1) * per_page))
            return [self._dict(row) for row in rows], total
        return [self._dict(r) for r in self.conn.fetchall(sql, params)]

    def set_progress(self, book_id, page=None, completed=None, settings=None):
        book = self.get(book_id)
        if not book or book["status"] != "active":
            raise ValueError("书籍不存在或目录已缺失")
        values = {"updated_at": time.time()}
        if page is not None:
            if isinstance(page, bool) or not isinstance(page, int) or not 1 <= page <= book["page_count"]:
                raise ValueError(f"页码必须是 1–{book['page_count']} 的整数")
            values.update(current_page=page - 1, last_read_at=time.time())
        if completed is not None:
            if not isinstance(completed, bool):
                raise ValueError("完成状态必须是布尔值")
            values["completed"] = int(completed)
        if settings:
            allowed = {"reader_mode": {"single", "continuous"}, "fit_mode": {"page", "width"}, "direction": {"ltr", "rtl"}}
            for key, options in allowed.items():
                if key in settings:
                    if settings[key] not in options:
                        raise ValueError("无效的阅读设置")
                    values[key] = settings[key]
            if "double_page" in settings:
                if not isinstance(settings["double_page"], bool):
                    raise ValueError("双页设置必须是布尔值")
                values["double_page"] = int(settings["double_page"])
            if "reader_rotation" in settings:
                rotation = settings["reader_rotation"]
                if isinstance(rotation, bool) or not isinstance(rotation, int) or rotation not in {0, 90, 180, 270}:
                    raise ValueError("PDF 旋转角度无效")
                values["reader_rotation"] = rotation
        self.conn.execute(f"UPDATE books SET {','.join(k + '=?' for k in values)} WHERE id=?", (*values.values(), book_id))
        self.conn.commit()
        return self.get(book_id)

    def set_personal(self, book_id, data):
        book = self.get(book_id)
        if not book:
            raise ValueError("书籍不存在")
        values = {}
        for key, limit in (("title_manual", 300), ("notes", 20000)):
            if key in data:
                values[key] = str(data[key])[:limit]
        if "rating" in data:
            values["rating"] = int(data["rating"])
            if not 0 <= values["rating"] <= 5:
                raise ValueError("评分必须在 0–5 之间")
        if "favorite" in data:
            values["favorite"] = int(bool(data["favorite"]))
        if "tags_manual" in data:
            tags = data["tags_manual"]
            if not isinstance(tags, list) or len(tags) > 100:
                raise ValueError("书籍标签必须是最多 100 项的列表")
            values["tags_manual"] = json.dumps(list(dict.fromkeys(" ".join(str(v).split())[:100] for v in tags if str(v).strip())), ensure_ascii=False)
        if values:
            values["updated_at"] = time.time()
            self.conn.execute(f"UPDATE books SET {','.join(k + '=?' for k in values)} WHERE id=?", (*values.values(), book_id))
            self.conn.commit()
        return self.get(book_id)

    def set_pdf_cover(self, book_id, path, source):
        book = self.get(book_id)
        if not book or book["kind"] != "pdf":
            raise ValueError("PDF 书籍不存在")
        self.assert_pdf_source(book, source)
        self.set_cover(book_id, "ok", path)

    def set_cover(self, book_id, status, path="", error=""):
        self.conn.execute("UPDATE books SET cover_status=?,cover_path=?,cover_error=? WHERE id=?", (status, path, error[:400], book_id))
        self.conn.commit()

    def touch_cover(self, book_id, when=None):
        self.conn.execute("UPDATE books SET cover_used_at=? WHERE id=?", (when or time.time(), book_id))
        self.conn.commit()

    def cover_cache_rows(self):
        return [dict(row) for row in self.conn.fetchall("SELECT id,cover_path,cover_used_at FROM books WHERE cover_status='ok' AND cover_path!=''")]

    def export_personal(self):
        return [dict(r) for r in self.conn.execute("SELECT path,title_manual,rating,favorite,notes,tags_manual,current_page,completed,last_read_at,reader_mode,fit_mode,direction,double_page,reader_rotation FROM books WHERE status!='deleted' ORDER BY id")]

    def restore_personal(self, records):
        updated = missing = 0
        for record in records or []:
            book = self.get_by_path(record.get("path") or "")
            if not book:
                missing += 1
                continue
            fields = {key: record[key] for key in ("title_manual", "rating", "favorite", "notes", "tags_manual", "completed", "last_read_at", "reader_mode", "fit_mode", "direction", "double_page", "reader_rotation") if key in record}
            if "current_page" in record:
                fields["current_page"] = max(0, min(max(0, book["page_count"] - 1), int(record["current_page"] or 0)))
            if "tags_manual" in fields:
                tags = json.loads(fields["tags_manual"] or "[]")
                if not isinstance(tags, list):
                    raise ValueError("备份中的书籍标签必须是列表")
                fields["tags_manual"] = tags
            if "double_page" in fields:
                fields["double_page"] = bool(fields["double_page"])
            self.set_personal(book["id"], fields)
            if book["status"] == "active":
                self.set_progress(book["id"], completed=bool(fields.pop("completed", book["completed"])), settings=fields)
                if "current_page" in fields:
                    self.conn.execute("UPDATE books SET current_page=? WHERE id=?", (fields["current_page"], book["id"]))
                self.conn.execute("UPDATE books SET last_read_at=? WHERE id=?", (float(record.get("last_read_at") or 0), book["id"]))
                self.conn.commit()
            # CBR/错误包只恢复个人资料，不伪造页码、已读或最后阅读时间。
            updated += 1
        return {"updated": updated, "missing": missing}
