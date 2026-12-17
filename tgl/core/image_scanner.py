"""图片库 A：只读增量扫描与 EXIF 元数据提取。"""
from __future__ import annotations

import json
import os
import threading
import time

from PIL import Image, IptcImagePlugin

SUPPORTED = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
ARCHIVE_SUPPORTED = {".cbz", ".cbr", ".pdf"}
SKIP_DIRS = {"$RECYCLE.BIN", "System Volume Information", "__MACOSX", ".git", ".svn", "node_modules"}


def _image_keywords(image, exif):
    """只读已有的 XPKeywords / IPTC Keywords / XMP dc:subject，不猜目录或文件名。"""
    values = []
    xp = exif.get(40094)
    if isinstance(xp, bytes):
        xp = xp.decode("utf-16-le", errors="ignore").rstrip("\x00")
    if xp:
        values.extend(str(xp).split(";"))
    try:
        iptc = IptcImagePlugin.getiptcinfo(image) or {}
        for value in iptc.get((2, 25), []) or []:
            values.append(value.decode("utf-8", errors="replace") if isinstance(value, bytes) else str(value))
    except (OSError, ValueError, SyntaxError):
        pass
    xmp = image.info.get("XML:com.adobe.xmp") or image.info.get("xmp")
    if isinstance(xmp, bytes):
        xmp = xmp.decode("utf-8", errors="replace")
    if xmp and len(xmp) <= 1_000_000 and "<!DOCTYPE" not in xmp.upper() and "<!ENTITY" not in xmp.upper():
        try:
            import xml.etree.ElementTree as ET
            root = ET.fromstring(xmp)
            ns = {"dc": "http://purl.org/dc/elements/1.1/", "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#"}
            values.extend(node.text or "" for node in root.findall(".//dc:subject//rdf:li", ns))
        except (ET.ParseError, ValueError):
            pass
    tags = []
    seen = set()
    for value in values:
        tag = " ".join(str(value).split())[:100]
        key = tag.casefold()
        if tag and key not in seen:
            tags.append(tag)
            seen.add(key)
    return tags[:100]


def read_image_metadata(path):
    stat = os.stat(path)
    ext = os.path.splitext(path)[1].lower()
    meta = {"path": os.path.realpath(path), "folder_name": os.path.basename(os.path.dirname(path)),
            "title": os.path.splitext(os.path.basename(path))[0], "size_bytes": stat.st_size,
            "file_mtime": stat.st_mtime, "format": ext.lstrip("."), "width": 0, "height": 0,
            "shot_at": "", "camera": "", "exif_json": "{}", "tags": []}
    with Image.open(path) as image:
        meta["width"], meta["height"] = image.size
        exif = image.getexif()
        values = {}
        for tag, name in ((271, "make"), (272, "model"), (42036, "lens"),
                          (33434, "exposure_time"), (37377, "shutter"), (37378, "f_number"), (34855, "iso"),
                          (37386, "focal_length")):
            if tag in exif:
                values[name] = str(exif[tag])[:200]
        import re
        shot = str(exif.get(36867) or exif.get(306) or "")[:32]
        if re.match(r"^\d{4}[:-]\d{2}[:-]\d{2}(?: |$)", shot):
            meta["shot_at"] = shot
        make = str(exif.get(271) or "").strip()
        model = str(exif.get(272) or "").strip()
        meta["camera"] = " ".join(part for part in (make, model) if part)[:240]
        meta["exif_json"] = json.dumps(values, ensure_ascii=False)
        meta["tags"] = _image_keywords(image, exif)
    return meta


def iter_image_files(root):
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for name in sorted(files):
            if os.path.splitext(name)[1].lower() not in SUPPORTED or name.startswith("."):
                continue
            path = os.path.join(current, name)
            if os.path.isfile(path) and not os.path.islink(path):
                yield path


def iter_archive_files(root):
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for name in sorted(files):
            path = os.path.join(current, name)
            if os.path.splitext(name)[1].lower() in ARCHIVE_SUPPORTED and not name.startswith(".") \
                    and os.path.isfile(path) and not os.path.islink(path):
                yield path


class ImageScanRunner:
    def __init__(self, idb, settings, data_file_fn, book_db=None):
        self.idb = idb
        self.book_db = book_db
        self.settings = settings
        self.state_path = data_file_fn("image_scan_state.json")
        self._lock = threading.RLock()
        self._thread = None
        self._cancel = False
        self._state = self._read_state()

    def _read_state(self):
        try:
            with open(self.state_path, encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_state(self):
        temp = self.state_path + ".tmp"
        with self._lock:
            with open(temp, "w", encoding="utf-8") as f:
                json.dump(self._state, f, ensure_ascii=False, indent=2)
            os.replace(temp, self.state_path)

    def status(self):
        with self._lock:
            running = bool(self._thread and self._thread.is_alive())
            state = dict(self._state)
            if state.get("running") and not running:
                state.update({"running": False, "status": "interrupted",
                              "error": "进程中断；请人工重新扫描，不自动重放"})
            state["running"] = running
            state["active"] = running
            return state

    def _roots(self):
        return list(dict.fromkeys(os.path.realpath(root) for root in self.settings.get("image_scan_roots") or [] if root))

    def start(self, force=False):
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            roots = self._roots()
            if not roots:
                raise ValueError("请先在图片库设置中填写图片扫描根目录")
            self._cancel = False
            self._state = {"running": True, "status": "running", "done": 0, "total": 0,
                           "ok": 0, "failed": 0, "skipped": 0, "missing": 0,
                           "cancelled": False, "error": "", "logs": [], "force": bool(force)}
            self._write_state()
            self._thread = threading.Thread(target=self._run, args=(roots, force), daemon=True,
                                            name="tgl-image-scan")
            self._thread.start()
            return True

    def stop(self):
        with self._lock:
            self._cancel = True

    def _log(self, text):
        logs = self._state.get("logs") or []
        logs.append(f"{time.strftime('%H:%M:%S')} {text}")
        self._state["logs"] = logs[-80:]

    def _run(self, roots, force):
        seen = set()
        try:
            files = []
            archives = []
            unreadable_roots = []
            readable_roots = []
            for root in roots:
                if not os.path.isdir(root) or not os.access(root, os.R_OK):
                    unreadable_roots.append(root)
                    self._log(f"跳过不可读根目录：{root}")
                    continue
                try:
                    found = list(iter_image_files(root))
                    readable_roots.append(root)
                    files.extend((root, path) for path in found)
                    archives.extend(iter_archive_files(root))
                    self._log(f"发现 {len(found)} 个支持文件：{root}")
                except OSError as exc:
                    unreadable_roots.append(root)
                    self._log(f"根目录枚举失败：{root}：{exc}")
            self._state["total"] = len(files)
            self._write_state()
            for index, (root, path) in enumerate(files, 1):
                if self._cancel:
                    break
                real = os.path.realpath(path)
                if real in seen:
                    self._state["skipped"] += 1
                else:
                    seen.add(real)
                    try:
                        meta = read_image_metadata(path)
                        existing = self.idb.get_by_path(real)
                        if existing and not force and int(existing["size_bytes"]) == meta["size_bytes"] \
                                and float(existing["file_mtime"]) == float(meta["file_mtime"]):
                            self.idb.refresh_scan_tags(real, meta.get("tags") or [])
                            self._state["skipped"] += 1
                        else:
                            self.idb.upsert(meta)
                            self._state["ok"] += 1
                    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
                        self._state["failed"] += 1
                        self._log(f"读取失败：{path}：{str(exc)[:180]}")
                self._state["done"] = index
                if index % 20 == 0 or index == len(files):
                    self._write_state()
            if not self._cancel:
                keep = set()
                for path in seen:
                    try:
                        existing = self.idb.get_by_path(path)
                        if existing:
                            keep.add(existing["path"])
                    except OSError:
                        continue
                # 某根不可读/枚举失败时绝不能把其旧记录误判为已删除。
                for path in self.idb.active_paths():
                    if not readable_roots or any(os.path.commonpath([root, os.path.realpath(path)]) == root for root in unreadable_roots):
                        keep.add(path)
                self._state["missing"] = self.idb.mark_missing(keep)
                self._state["image_missing"] = self._state["missing"]
                if self.book_db and readable_roots:
                    images = [dict(row) for row in self.idb.conn.fetchall(
                        "SELECT path,file_mtime,size_bytes FROM images WHERE status='active'")]
                    book_result = self.book_db.rebuild(
                        images, readable_roots, protected_roots=unreadable_roots,
                        detection_mode=self.settings.get("comic_detection_mode") or "auto",
                        comic_roots=self.settings.get("comic_scan_roots") or [],
                        include_paths=self.settings.get("comic_include_paths") or [],
                        exclude_paths=self.settings.get("comic_exclude_paths") or [])
                    self._state.update(book_result)
                    self._log(f"文件夹书籍已更新：{book_result['books']} 本，缺失 {book_result['missing']} 本")
                    archive_result = self.book_db.rebuild_cbz(
                        [path for path in archives if os.path.splitext(path)[1].lower() == ".cbz"],
                        readable_roots, protected_roots=unreadable_roots, force=force)
                    self._state.update(archive_result)
                    self._state["books"] = book_result["books"] + archive_result["cbz_books"]
                    self._state["book_missing"] = book_result["missing"] + archive_result["book_missing"]
                    self._state["missing"] = self._state["image_missing"] + self._state["book_missing"]
                    self._log(f"CBZ 已更新：{archive_result['cbz_books']} 本可读，{archive_result['cbz_failed']} 本失败，{archive_result['cbz_skipped']} 本未变化")
                    pdf_result = self.book_db.rebuild_pdf(
                        [path for path in archives if os.path.splitext(path)[1].lower() == ".pdf"],
                        readable_roots, protected_roots=unreadable_roots)
                    self._state.update(pdf_result)
                    self._state["books"] += pdf_result["pdf_books"]
                    self._state["book_missing"] += pdf_result["pdf_missing"]
                    self._state["missing"] = self._state["image_missing"] + self._state["book_missing"]
                    self._log(f"PDF 已登记：{pdf_result['pdf_books']} 本（页数按需读取），缺失 {pdf_result['pdf_missing']} 本")
                    external_result = self.book_db.rebuild_cbr(
                        [path for path in archives if os.path.splitext(path)[1].lower() == ".cbr"],
                        readable_roots, protected_roots=unreadable_roots)
                    self._state.update(external_result)
                    self._state["book_missing"] += external_result["cbr_missing"]
                    self._state["missing"] = self._state["image_missing"] + self._state["book_missing"]
                if not readable_roots:
                    self._state["error"] = "没有可读图片根；已保留旧记录，未判定缺失"
                    self._log(self._state["error"])
            self._state.update({"running": False, "status": "cancelled" if self._cancel else "ready",
                                "cancelled": self._cancel})
        except Exception as exc:
            self._state.update({"running": False, "status": "error", "error": str(exc)[:500]})
        finally:
            self._write_state()
