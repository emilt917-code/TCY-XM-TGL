"""图片库 A：静态图/动图数据层。扫描字段与个人数据严格分离。"""
from __future__ import annotations

import json
import os
import time


SCHEMA = """
CREATE TABLE IF NOT EXISTS images (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL UNIQUE,
    folder_name TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    title_manual TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    file_mtime REAL NOT NULL DEFAULT 0,
    format TEXT NOT NULL DEFAULT '',
    width INTEGER NOT NULL DEFAULT 0,
    height INTEGER NOT NULL DEFAULT 0,
    shot_at TEXT NOT NULL DEFAULT '',
    camera TEXT NOT NULL DEFAULT '',
    exif_json TEXT NOT NULL DEFAULT '{}',
    thumb_path TEXT NOT NULL DEFAULT '',
    thumb_status TEXT NOT NULL DEFAULT 'pending',
    thumb_error TEXT NOT NULL DEFAULT '',
    thumb_used_at REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    rating INTEGER NOT NULL DEFAULT 0,
    favorite INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_images_path ON images(path);
CREATE INDEX IF NOT EXISTS idx_images_status ON images(status);
CREATE INDEX IF NOT EXISTS idx_images_format ON images(format);
CREATE INDEX IF NOT EXISTS idx_images_shot_at ON images(shot_at);
"""


class ImageDB:
    def __init__(self, conn):
        self.conn = conn
        self.conn.executescript(SCHEMA)
        cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(images)")}
        migrations = {
            "thumb_used_at": "REAL NOT NULL DEFAULT 0",
            "title_manual": "TEXT NOT NULL DEFAULT ''",
        }
        for name, ddl in migrations.items():
            if name not in cols:
                self.conn.execute(f"ALTER TABLE images ADD COLUMN {name} {ddl}")

    @staticmethod
    def _dict(row):
        if not row:
            return None
        data = dict(row)
        data["title_scan"] = data.get("title") or ""
        data["filename"] = os.path.basename(data.get("path") or "")
        data["folder_path"] = os.path.dirname(data.get("path") or "")
        shot_or_mtime = data.get("shot_at") or time.strftime("%Y-%m-%d", time.localtime(data.get("file_mtime") or 0))
        data["year"] = shot_or_mtime[:4]
        if data.get("title_manual"):
            data["title"] = data["title_manual"]
        try:
            data["exif"] = json.loads(data.get("exif_json") or "{}")
        except ValueError:
            data["exif"] = {}
        return data

    def get(self, image_id):
        row = self.conn.fetchone("SELECT * FROM images WHERE id=?", (image_id,))
        return self._dict(row)

    def get_by_path(self, path):
        row = self.conn.fetchone("SELECT * FROM images WHERE path=?", (path,))
        return self._dict(row)

    def upsert(self, meta):
        path = meta["path"]
        existing = self.get_by_path(path)
        now = time.time()
        fields = {
            "folder_name": meta["folder_name"], "title": meta["title"],
            "size_bytes": meta["size_bytes"], "file_mtime": meta["file_mtime"],
            "format": meta["format"], "width": meta["width"], "height": meta["height"],
            "shot_at": meta.get("shot_at") or "", "camera": meta.get("camera") or "",
            "exif_json": meta.get("exif_json") or "{}", "status": "active", "updated_at": now,
        }
        if existing:
            self.conn.execute(
                "UPDATE images SET folder_name=?,title=?,size_bytes=?,file_mtime=?,format=?,width=?,height=?,"
                "shot_at=?,camera=?,exif_json=?,status='active',thumb_status='pending',thumb_error='',updated_at=? WHERE id=?",
                (fields["folder_name"], fields["title"], fields["size_bytes"], fields["file_mtime"],
                 fields["format"], fields["width"], fields["height"], fields["shot_at"],
                 fields["camera"], fields["exif_json"], now, existing["id"]))
            self.conn.commit()
            return existing["id"]
        fields.pop("status")
        fields.pop("updated_at")
        columns = ["path", *fields, "status", "created_at", "updated_at"]
        values = [path, *fields.values(), "active", now, now]
        placeholders = ",".join("?" for _ in values)
        self.conn.execute(
            f"INSERT INTO images({','.join(columns)}) VALUES({placeholders})", values)
        self.conn.commit()
        return int(self.conn.execute("SELECT id FROM images WHERE path=?", (path,)).fetchone()["id"])

    def set_scan_result(self, image_id, *, status, path="", error=""):
        self.conn.execute("UPDATE images SET thumb_status=?,thumb_path=?,thumb_error=? WHERE id=?",
                          (status, path, error, image_id))
        self.conn.commit()

    def set_personal(self, image_id, *, title_manual=None, rating=None, favorite=None, notes=None):
        current = self.get(image_id)
        if not current:
            raise ValueError("图片不存在")
        updates = {}
        # 先校验、再单语句写入：无效评分不能清掉同请求里的标题/备注。
        if title_manual is not None:
            updates["title_manual"] = " ".join(str(title_manual).split())[:300]
        if rating is not None:
            value = int(rating)
            if not 0 <= value <= 5:
                raise ValueError("评分必须在 0–5 之间")
            updates["rating"] = value
        if favorite is not None:
            updates["favorite"] = int(bool(favorite))
        if notes is not None:
            updates["notes"] = str(notes)[:20000]
        if updates:
            updates["updated_at"] = time.time()
            assignments = ",".join(f"{key}=?" for key in updates)
            self.conn.execute(f"UPDATE images SET {assignments} WHERE id=?", (*updates.values(), image_id))
            self.conn.commit()
        return self.get(image_id)

    def touch_thumbnail(self, image_id, when=None):
        self.conn.execute("UPDATE images SET thumb_used_at=? WHERE id=?", (when or time.time(), image_id))
        self.conn.commit()

    def _where(self, filters):
        where, params = ["status='active'"], []
        if filters.get("q"):
            where.append("(title LIKE ? OR title_manual LIKE ? OR folder_name LIKE ? OR path LIKE ?)")
            q = f"%{filters['q']}%"
            params.extend([q, q, q, q])
        if filters.get("format"):
            where.append("format=?")
            params.append(filters["format"])
        if filters.get("orientation") == "landscape":
            where.append("width>height AND height>0")
        elif filters.get("orientation") == "portrait":
            where.append("width<height AND height>0")
        elif filters.get("orientation") == "square":
            where.append("width=height AND height>0")
        elif filters.get("orientation") == "unknown":
            where.append("(width=0 OR height=0)")
        if filters.get("year"):
            where.append("substr(COALESCE(NULLIF(shot_at,''),datetime(file_mtime,'unixepoch','localtime')),1,4)=?")
            params.append(str(filters["year"]))
        if filters.get("rating"):
            where.append("rating>=?")
            params.append(max(0, min(5, int(filters["rating"]))))
        if filters.get("favorite"):
            where.append("favorite=1")
        return " AND ".join(where), params

    def list(self, filters=None, page=1, per_page=60):
        filters = filters or {}
        where, params = self._where(filters)
        page = max(1, int(page))
        per_page = max(12, min(500, int(per_page)))
        order = "COALESCE(NULLIF(shot_at,''),datetime(file_mtime,'unixepoch','localtime')) DESC,id DESC"
        rows = self.conn.fetchall(
            f"SELECT * FROM images WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?",
            (*params, per_page, (page - 1) * per_page))
        total = self.conn.fetchone(f"SELECT COUNT(*) n FROM images WHERE {where}", params)["n"]
        return [self._dict(row) for row in rows], int(total)

    def stats(self):
        row = self.conn.fetchone(
            "SELECT COUNT(*) total,COALESCE(SUM(size_bytes),0) size_bytes,"
            "COALESCE(SUM(favorite),0) favorite,"
            "COALESCE(SUM(CASE WHEN rating>0 THEN 1 ELSE 0 END),0) rated "
            "FROM images WHERE status='active'")
        formats = {r["format"]: r["n"] for r in self.conn.fetchall(
            "SELECT format,COUNT(*) n FROM images WHERE status='active' GROUP BY format ORDER BY format")}
        return {"total": int(row["total"]), "size_bytes": int(row["size_bytes"]),
                "favorite": int(row["favorite"]), "rated": int(row["rated"]), "formats": formats}

    def facets(self):
        formats = [row["format"] for row in self.conn.fetchall(
            "SELECT DISTINCT format FROM images WHERE status='active' AND format!='' ORDER BY format")]
        years = [str(row["y"]) for row in self.conn.fetchall(
            "SELECT DISTINCT substr(COALESCE(NULLIF(shot_at,''),datetime(file_mtime,'unixepoch','localtime')),1,4) y "
            "FROM images WHERE status='active' AND y!='' ORDER BY y DESC")]
        return {"formats": formats, "years": years}

    def active_paths(self):
        return [row["path"] for row in self.conn.fetchall("SELECT path FROM images WHERE status='active'")]

    def mark_missing(self, keep_paths):
        keep = set(keep_paths)
        changed = 0
        for path in self.active_paths():
            if path not in keep:
                self.conn.execute("UPDATE images SET status='missing',updated_at=? WHERE path=?",
                                  (time.time(), path))
                changed += 1
        self.conn.commit()
        return changed

    def ready_thumbnails(self):
        return [dict(row) for row in self.conn.execute(
            "SELECT id,thumb_path,thumb_used_at FROM images WHERE thumb_status='ok' AND thumb_path!=''").fetchall()]

    def export_personal(self):
        rows = self.conn.execute(
            "SELECT path,title_manual,rating,favorite,notes FROM images WHERE status!='deleted' ORDER BY id").fetchall()
        return [dict(row) for row in rows]

    def restore_personal(self, records):
        updated = missing = 0
        for rec in records or []:
            image = self.get_by_path(rec.get("path") or "")
            if not image:
                missing += 1
                continue
            self.conn.execute(
                "UPDATE images SET title_manual=?,rating=?,favorite=?,notes=?,updated_at=? WHERE id=?",
                (str(rec.get("title_manual") or "")[:300],
                 max(0, min(5, int(rec.get("rating") or 0))),
                 int(bool(rec.get("favorite"))), str(rec.get("notes") or "")[:20000],
                 time.time(), image["id"]))
            updated += 1
        self.conn.commit()
        return {"updated": updated, "missing": missing}

    def cache_usage(self, root):
        usage = {"used_bytes": 0, "bundles": 0}
        for row in self.ready_thumbnails():
            path = row["thumb_path"]
            try:
                if os.path.commonpath([os.path.realpath(root), os.path.realpath(path)]) != os.path.realpath(root):
                    continue
                usage["used_bytes"] += os.path.getsize(path)
                usage["bundles"] += 1
            except (OSError, ValueError):
                pass
        return usage
