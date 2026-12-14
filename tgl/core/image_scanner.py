"""图片库 A：只读增量扫描与 EXIF 元数据提取。"""
from __future__ import annotations

import json
import os
import threading
import time

from PIL import Image

SUPPORTED = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
SKIP_DIRS = {"$RECYCLE.BIN", "System Volume Information", "__MACOSX", ".git", ".svn", "node_modules"}


def read_image_metadata(path):
    stat = os.stat(path)
    ext = os.path.splitext(path)[1].lower()
    meta = {"path": os.path.realpath(path), "folder_name": os.path.basename(os.path.dirname(path)),
            "title": os.path.splitext(os.path.basename(path))[0], "size_bytes": stat.st_size,
            "file_mtime": stat.st_mtime, "format": ext.lstrip("."), "width": 0, "height": 0,
            "shot_at": "", "camera": "", "exif_json": "{}"}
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


class ImageScanRunner:
    def __init__(self, idb, settings, data_file_fn):
        self.idb = idb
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
                            self.idb.conn.execute("UPDATE images SET status='active',updated_at=? WHERE id=?",
                                                  (time.time(), existing["id"]))
                            self.idb.conn.commit()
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
                if not readable_roots:
                    self._state["error"] = "没有可读图片根；已保留旧记录，未判定缺失"
                    self._log(self._state["error"])
            self._state.update({"running": False, "status": "cancelled" if self._cancel else "ready",
                                "cancelled": self._cancel})
        except Exception as exc:
            self._state.update({"running": False, "status": "error", "error": str(exc)[:500]})
        finally:
            self._write_state()
