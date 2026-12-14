"""按需浏览器预览代理：FFmpeg 生成 H.264/AAC，产物只写工具目录。"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
import time

from .media_tools import resolve_media_binary
from .settings import DEFAULT_VIDEO_PROXY_CACHE_LIMIT_MB, validated_video_proxy_cache_limit
from .video_scanner import probe_video

PROFILE = "h264-aac-720p-v1"
NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
LIKELY_UNSUPPORTED_CODECS = {"hevc", "h265", "mpeg2video", "mpeg4", "msmpeg4v3", "vc1", "wmv1", "wmv2", "wmv3"}


def browser_may_need_proxy(video: dict) -> bool:
    codec = str(video.get("video_codec") or "").casefold()
    suffix = os.path.splitext(video.get("path") or "")[1].casefold()
    if suffix in {".avi", ".wmv", ".flv", ".mpg", ".mpeg", ".m2ts", ".ts", ".vob"}:
        return True
    return not codec or codec in LIKELY_UNSUPPORTED_CODECS


class VideoProxyRunner:
    def __init__(self, vdb, data_file_fn, settings=None):
        self.vdb = vdb
        self.settings = settings
        self.root = data_file_fn("video_proxy")
        os.makedirs(self.root, exist_ok=True)
        self._lock = threading.RLock()
        self._thread = None
        self._process = None
        self._current_video_id = None
        self._cancel = set()
        self._last_prune = {"deleted": 0, "freed_bytes": 0, "errors": []}
        self.enforce_capacity()

    def _cache_limit_bytes(self):
        try:
            value = self.settings.get("video_proxy_cache_limit_mb") if self.settings else DEFAULT_VIDEO_PROXY_CACHE_LIMIT_MB
            return validated_video_proxy_cache_limit(value) * 1024 * 1024
        except ValueError:
            return DEFAULT_VIDEO_PROXY_CACHE_LIMIT_MB * 1024 * 1024

    def _cache_entries(self):
        """只识别本模块生成的缓存包；陌生文件不参与统计或删除。"""
        entries = []
        try:
            names = os.listdir(self.root)
        except OSError:
            return entries
        for name in names:
            if not name.startswith("video_") or not name.endswith(".json"):
                continue
            manifest = os.path.join(self.root, name)
            base = manifest[:-5]
            output, temp = base + ".mp4", base + ".tmp.mp4"
            data = self._read(manifest)
            status = data.get("status") or ""
            if status not in {"ready", "error", "cancelled", "interrupted", "running"}:
                continue
            paths = [output, manifest, temp]
            try:
                size = sum(os.path.getsize(path) for path in paths if os.path.isfile(path))
                manifest_mtime = os.path.getmtime(manifest)
            except OSError:
                continue
            try:
                video_id = int(name.split("_", 2)[1])
            except (ValueError, IndexError):
                continue
            last_used = float(data.get("last_used_at") or data.get("updated_at")
                              or data.get("created_at") or manifest_mtime)
            entries.append({"video_id": video_id, "status": status, "paths": paths,
                            "bytes": size, "last_used": last_used})
        return entries

    def cache_stats(self):
        entries = self._cache_entries()
        return {"limit_bytes": self._cache_limit_bytes(),
                "used_bytes": sum(item["bytes"] for item in entries),
                "bundles": len(entries), **self._last_prune}

    def enforce_capacity(self, protect_video_id=None):
        """LRU 清理可重建缓存；转码中、近期使用和本次产物优先保留。"""
        with self._lock:
            limit = self._cache_limit_bytes()
            result = {"deleted": 0, "freed_bytes": 0, "errors": []}
            if limit:
                entries = self._cache_entries()
                used = sum(item["bytes"] for item in entries)
                now = time.time()
                for item in sorted(entries, key=lambda value: value["last_used"]):
                    if used <= limit:
                        break
                    if (item["video_id"] == protect_video_id
                            or item["video_id"] == self._current_video_id
                            or item["status"] == "running"
                            or now - item["last_used"] < 300):
                        continue
                    for path in item["paths"]:
                        try:
                            if os.path.isfile(path):
                                size = os.path.getsize(path)
                                os.remove(path)
                                result["freed_bytes"] += size
                        except OSError as exc:
                            result["errors"].append(str(exc)[:200])
                    result["deleted"] += 1
                    used -= item["bytes"]
            self._last_prune = result
            if result["deleted"]:
                from . import oplog
                oplog.log("VIDEO-PROXY-CACHE", f"LRU 清理 {result['deleted']} 包，"
                                               f"释放 {result['freed_bytes']} 字节，上限 {limit} 字节")
            return self.cache_stats()

    @staticmethod
    def _identity(video):
        stat = os.stat(video["path"])
        return {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "profile": PROFILE}

    def _paths(self, video):
        identity = self._identity(video)
        digest = hashlib.sha256(f"{os.path.realpath(video['path'])}|{identity['size']}|{identity['mtime_ns']}|{PROFILE}".encode()).hexdigest()[:20]
        base = os.path.join(self.root, f"video_{video['id']}_{digest}")
        return base + ".mp4", base + ".json", base + ".tmp.mp4"

    def _read(self, manifest):
        try:
            with open(manifest, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {"status": "idle", "error": ""}

    def _write(self, manifest, data):
        data["updated_at"] = time.time()
        temp = manifest + ".tmp"
        with open(temp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(temp, manifest)

    def _restore_identity(self, video, data):
        identity = self._identity(video)
        return all(data.get(key) == value for key, value in identity.items())

    def status(self, video_id):
        video = self.vdb.get(video_id)
        if not video or not os.path.isfile(video["path"]):
            return {"status": "missing", "error": "视频文件不存在", "running": False}
        output, manifest, _ = self._paths(video)
        data = self._read(manifest)
        if not self._restore_identity(video, data):
            data = {"status": "idle", "error": ""}
        elif data.get("status") == "ready" and not os.path.isfile(output):
            data = {"status": "idle", "error": ""}
        elif data.get("status") == "ready":
            now = time.time()
            if now - float(data.get("last_used_at") or 0) >= 60:
                data["last_used_at"] = now
                try:
                    self._write(manifest, data)
                except OSError:
                    pass  # 只读缓存仍可播放；更新时间写盘失败不阻塞原请求
        running = bool(self._thread and self._thread.is_alive() and data.get("status") == "running")
        if data.get("status") == "running" and not running:
            data = {**data, "status": "interrupted", "error": "进程中断，可重新生成"}
        return {**data, "running": running, "ready": data.get("status") == "ready",
                "download_url": f"/media/video_proxy/{video_id}" if data.get("status") == "ready" else ""}

    def start(self, video_id):
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            video = self.vdb.get(video_id)
            if not video or not os.path.isfile(video["path"]):
                raise ValueError("视频文件不存在")
            current = self.status(video_id)
            if current["status"] == "ready":
                return True
            output, manifest, temp = self._paths(video)
            data = {"status": "running", "error": "", **self._identity(video), "created_at": time.time()}
            self._write(manifest, data)
            self._cancel.discard(video_id)
            self._current_video_id = video_id
            self._thread = threading.Thread(target=self._run, args=(video_id, video["path"], output, manifest, temp),
                                            daemon=True, name=f"tgl-video-proxy-{video_id}")
            self._thread.start()
            return True

    def _run(self, video_id, source, output, manifest, temp):
        error = ""
        try:
            os.makedirs(os.path.dirname(output), exist_ok=True)
            command = [resolve_media_binary("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error",
                       "-i", source, "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn",
                       "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
                       "-vf", "scale='min(1280,iw)':-2", "-c:a", "aac", "-b:a", "160k", "-ac", "2",
                       "-movflags", "+faststart", "-y", temp]
            with self._lock:
                self._process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                 stderr=subprocess.PIPE, creationflags=NO_WINDOW)
                process = self._process
            try:
                stderr = process.communicate(timeout=30 * 60)[1]
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                raise RuntimeError("代理转码超过 30 分钟")
            if process.returncode != 0:
                raise RuntimeError((stderr or b"").decode("utf-8", "replace").strip()[:500] or "FFmpeg 转码失败")
            probe = probe_video(temp)
            if probe.get("probe_status") != "ok" or probe.get("video_codec") != "h264":
                raise RuntimeError("输出未通过 H.264/FFprobe 校验")
            os.replace(temp, output)
        except (OSError, RuntimeError, subprocess.SubprocessError) as e:
            error = str(e)[:500]
        with self._lock:
            cancelled = video_id in self._cancel
            data = self._read(manifest)
            data["status"] = "cancelled" if cancelled else ("error" if error else "ready")
            data["error"] = "已取消，原始视频未修改" if cancelled else error
            self._write(manifest, data)
            self._process = None
            self._current_video_id = None
            self._cancel.discard(video_id)
            if not cancelled and not error:
                self.enforce_capacity(protect_video_id=video_id)

    def cancel(self, video_id):
        with self._lock:
            self._cancel.add(video_id)
            if self._process and self._process.poll() is None:
                self._process.terminate()

    def cancel_all(self):
        """退出前停止当前转码；原始视频不变，临时产物按既有状态机收尾。"""
        with self._lock:
            if self._thread and self._thread.is_alive() and self._current_video_id is not None:
                self.cancel(self._current_video_id)

    def media_path(self, video_id):
        video = self.vdb.get(video_id)
        if not video:
            return ""
        output, _manifest, _ = self._paths(video)
        status = self.status(video_id)
        return output if status["status"] == "ready" and os.path.isfile(output) else ""
