"""视频文件扫描、FFprobe 与可取消的后台任务。"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
from dataclasses import dataclass

from .scanner import DEFAULT_WHITELIST, SYSTEM_DIRS
from .media_tools import NO_WINDOW, resolve_media_binary

VIDEO_EXTS = {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".ts", ".m2ts"}


@dataclass
class VideoEntry:
    path: str
    folder_name: str
    title: str
    size_bytes: int
    file_mtime: float
    duration_seconds: float = 0.0
    width: int = 0
    height: int = 0
    video_codec: str = ""
    audio_codec: str = ""
    probe_status: str = "pending"
    probe_error: str = ""
    metadata_json: str = "{}"


def probe_video(path: str, ffprobe_bin: str = "ffprobe") -> dict:
    """只读探测；无 FFprobe/损坏/超时都返回可入库的错误状态，不阻塞整库。"""
    try:
        result = subprocess.run([
            resolve_media_binary("ffprobe", ffprobe_bin), "-v", "error", "-show_entries",
            "format=duration,size,bit_rate,format_name,format_long_name,tags:"
            "stream=index,codec_type,codec_name,codec_long_name,width,height,display_aspect_ratio,"
            "sample_aspect_ratio,avg_frame_rate,r_frame_rate,bit_rate,pix_fmt,color_range,color_space,"
            "color_transfer,color_primaries,bits_per_raw_sample,channels,channel_layout,sample_rate,profile,level,tags",
            "-of", "json", path], capture_output=True, timeout=15, check=False,
            creationflags=NO_WINDOW)
    except FileNotFoundError:
        return {"probe_status": "unavailable", "probe_error": f"未找到 FFprobe：{ffprobe_bin}"}
    except subprocess.TimeoutExpired:
        return {"probe_status": "timeout", "probe_error": "FFprobe 超过 15 秒"}
    except OSError as e:
        return {"probe_status": "error", "probe_error": str(e)[:200]}
    if result.returncode != 0:
        err = (result.stderr or b"").decode("utf-8", "replace").strip()
        return {"probe_status": "error", "probe_error": err[:200] or "FFprobe 无法读取"}
    try:
        data = json.loads(result.stdout.decode("utf-8", "replace"))
        streams = data.get("streams") or []
        video = next((s for s in streams if s.get("codec_type") == "video"), {})
        audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
        duration = float(data.get("format", {}).get("duration") or 0)
        return {"duration_seconds": max(duration, 0), "width": int(video.get("width") or 0),
                "height": int(video.get("height") or 0),
                "video_codec": video.get("codec_name") or "",
                "audio_codec": audio.get("codec_name") or "", "probe_status": "ok",
                "probe_error": "", "metadata_json": json.dumps(data, ensure_ascii=False)}
    except (ValueError, TypeError, json.JSONDecodeError) as e:
        return {"probe_status": "error", "probe_error": f"FFprobe 返回格式异常：{e}"}


def iter_video_files(root: str, on_error=None):
    """递归读取，白名单/系统/隐藏目录跳过；任何单目录失败不拖垮其他分支。"""
    skip = {x.casefold() for x in DEFAULT_WHITELIST} | set(SYSTEM_DIRS)
    for dirpath, dirnames, filenames in os.walk(root, onerror=on_error, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames
                             if not d.startswith('.') and d.casefold() not in skip)
        for name in sorted(filenames):
            if name.startswith('.') or os.path.splitext(name)[1].casefold() not in VIDEO_EXTS:
                continue
            yield os.path.join(dirpath, name)


class VideoScanRunner:
    def __init__(self, db, settings, ffprobe_bin: str = "ffprobe"):
        self.db = db
        self.settings = settings
        self.ffprobe_bin = resolve_media_binary("ffprobe", ffprobe_bin)
        self.running = False
        self.cancel = False
        self.thread = None
        self.events = queue.Queue()
        self._done = self._total = self._ok = self._failed = self._skipped = 0
        self._pbf_files = self._bookmarks = self._pbf_duplicates = 0
        self._subtitles = 0
        self._missing = 0
        self._logs = []

    def _log(self, text):
        self._logs.append(text)
        self._logs = self._logs[-100:]

    def start(self, force: bool = False, roots: list[str] | None = None,
              library_map: dict[str, int] | None = None) -> bool:
        if self.running:
            return False
        self.cancel = False
        self._done = self._total = self._ok = self._failed = self._skipped = 0
        self._pbf_files = self._bookmarks = self._pbf_duplicates = 0
        self._subtitles = 0
        self._missing = 0
        self._logs = []
        self.running = True
        self.thread = threading.Thread(target=self._run, args=(force, roots, library_map), daemon=True)
        self.thread.start()
        return True

    def stop(self):
        self.cancel = True

    def _import_sidecar(self, video_path: str, video_id: int):
        from .pbf import parse_pbf, sidecar_pbf_path
        sidecar = sidecar_pbf_path(video_path)
        if not sidecar:
            return
        try:
            parsed = parse_pbf(sidecar)
            result = self.db.import_pbf_bookmarks(video_id, parsed["bookmarks"])
        except (OSError, ValueError, UnicodeError) as e:
            self._log(f"PBF 解析失败（不影响视频）：{sidecar}（{e}）")
            return
        self._pbf_files += 1
        self._bookmarks += result["imported"]
        self._pbf_duplicates += result["duplicate"]
        if result["imported"]:
            self._log(f"PBF 导入：{sidecar}（新增 {result['imported']}，重复 {result['duplicate']}）")

    def _run(self, force: bool, roots: list[str] | None = None, library_map: dict[str, int] | None = None):
        from .oplog import log
        from .video_libraries import library_for_path
        roots = list(self.settings.get("video_scan_roots") or []) if roots is None else list(roots)
        library_map = library_map or {}
        seen_global = set()
        try:
            for root in roots:
                if self.cancel:
                    break
                if not os.path.isdir(root):
                    self._log(f"跳过不可读目录：{root}")
                    self.events.put({"type": "warn", "message": f"跳过不可读目录：{root}"})
                    continue
                scan_errors = []
                files = list(iter_video_files(root, on_error=lambda e: scan_errors.append(str(e))))
                seen_root = set()
                self.events.put({"type": "start", "root": root, "total": len(files)})
                for path in files:
                    if self.cancel:
                        break
                    real = os.path.normcase(os.path.realpath(path))
                    if real in seen_global:
                        continue
                    seen_global.add(real)
                    seen_root.add(real)
                    self._total += 1
                    try:
                        stat = os.stat(path)
                        old = self.db.get_by_path(path)
                        if old and not force and old["size_bytes"] == stat.st_size \
                                and old["file_mtime"] == stat.st_mtime:
                            self._skipped += 1
                            video_id = old["id"]
                            self.db.assign_initial_library(video_id, library_for_path(path, library_map))
                        else:
                            entry = VideoEntry(path=path, folder_name=os.path.basename(path),
                                               title=os.path.splitext(os.path.basename(path))[0],
                                               size_bytes=stat.st_size, file_mtime=stat.st_mtime,
                                               **probe_video(path, self.ffprobe_bin))
                            video_id = self.db.upsert(entry, library_for_path(path, library_map))
                            if entry.probe_status == "ok":
                                self._ok += 1
                            else:
                                self._failed += 1
                                self._log(f"探测失败：{path}（{entry.probe_error}）")
                        # 显式 SxxEyy 扫描字段独立刷新，手写系列覆盖层优先。
                        self.db.refresh_series(video_id)
                        # 未变化的视频也刷新字幕存在性缓存，支持后放/移除字幕。
                        self._subtitles += len(self.db.refresh_subtitles(video_id, path))
                        # 视频未变化也检查同名 PBF，支持后放的书签文件；重复毫秒幂等跳过。
                        self._import_sidecar(path, video_id)
                    except OSError as e:
                        self._failed += 1
                        self._log(f"读取失败：{path}（{e}）")
                    self._done += 1
                    self.events.put({"type": "progress", "done": self._done,
                                     "total": self._total, "current": path})
                if scan_errors:
                    self._log(f"{root} 部分目录不可读，跳过缺失对账（不将未扫到视频标为缺失）")
                if not self.cancel and not scan_errors:
                    root_key = os.path.normcase(os.path.realpath(root)) + os.sep
                    active = {os.path.normcase(os.path.realpath(p)): p
                              for p in self.db.active_paths(library_map.get(root))
                              if os.path.normcase(os.path.realpath(p)).startswith(root_key)}
                    for real in active.keys() - seen_root:
                        self.db.mark_missing_by_path(active[real])
                        self._missing += 1
            status = "cancelled" if self.cancel else "done"
            self.events.put({"type": status, "done": self._done, "total": self._total,
                             "ok": self._ok, "failed": self._failed, "skipped": self._skipped,
                             "pbf_files": self._pbf_files, "bookmarks": self._bookmarks,
                             "pbf_duplicates": self._pbf_duplicates, "subtitles": self._subtitles})
            log("VIDEO-SCAN", f"{status}：{self._done} 项，成功 {self._ok}，"
                              f"失败 {self._failed}，跳过 {self._skipped}；字幕 {self._subtitles} 个；"
                              f"PBF {self._pbf_files} 个，新增书签 {self._bookmarks}，重复 {self._pbf_duplicates}")
        except Exception as e:
            self.events.put({"type": "error", "message": str(e)[:300]})
        finally:
            self.running = False

    def status(self):
        return {"running": self.running, "cancelled": self.cancel,
                "done": self._done, "total": self._total, "ok": self._ok,
                "failed": self._failed, "skipped": self._skipped,
                "pbf_files": self._pbf_files, "bookmarks": self._bookmarks,
                "pbf_duplicates": self._pbf_duplicates, "subtitles": self._subtitles,
                "missing": self._missing, "logs": self._logs[-30:]}
