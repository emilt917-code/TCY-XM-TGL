"""mpv 进程与 JSON IPC 控制；视频只读，运行产物仅写工具目录。

POSIX 使用 Unix domain socket；Windows 使用 mpv 官方命名管道。
Windows 实机验证前不得声称逐帧/管道链路已实机通过。
"""
from __future__ import annotations

import json
import math
import os
import socket
import subprocess
import tempfile
import threading
import time
import uuid


class MpvError(RuntimeError):
    pass


class MpvController:
    def __init__(self, runtime_dir: str, mpv_bin: str = "mpv", popen_factory=None):
        self.runtime_dir = runtime_dir
        self.mpv_bin = mpv_bin
        self.popen_factory = popen_factory or subprocess.Popen
        self.process = None
        self.endpoint = ""
        self.video_id = None
        self._io = None
        self._request_id = 0
        self._lock = threading.RLock()
        self._last_error = ""
        self._socket_dir = None

    def _endpoint(self) -> str:
        if os.name == "nt":
            return rf"\\.\pipe\tgl-mpv-{uuid.uuid4().hex}"
        # AF_UNIX 通常限制约 104 字符；长工具目录不能让 mpv 无法启动。
        if len(os.path.join(self.runtime_dir, "mpv-xxxxxxxxxx.sock")) > 90:
            self._socket_dir = tempfile.mkdtemp(prefix="tgl-mpv-")
            return os.path.join(self._socket_dir, "mpv.sock")
        os.makedirs(self.runtime_dir, exist_ok=True)
        return os.path.join(self.runtime_dir, f"mpv-{uuid.uuid4().hex[:10]}.sock")

    @property
    def connected(self) -> bool:
        return self._io is not None and (self.process is None or self.process.poll() is None)

    def _disconnect(self):
        if self._io:
            try:
                self._io.close()
            except OSError:
                pass
        self._io = None

    def _connect(self):
        self._disconnect()
        try:
            if os.name == "nt":
                # Windows named pipe 是文件式双向字节流，不使用 shell。
                self._io = open(self.endpoint, "r+b", buffering=0)
            else:
                # create_connection 面向 TCP 地址；Unix socket 必须显式 AF_UNIX。
                conn = socket.socket(socket.AF_UNIX)
                conn.settimeout(2)
                conn.connect(self.endpoint)
                self._io = conn.makefile("rwb", buffering=0)
        except OSError as e:
            raise MpvError(f"无法连接 mpv IPC：{e}") from e

    def request(self, command: list) -> object:
        with self._lock:
            if not self._io:
                raise MpvError("mpv 尚未连接")
            self._request_id += 1
            request_id = self._request_id
            try:
                payload = json.dumps({"command": command, "request_id": request_id},
                                     ensure_ascii=False).encode("utf-8") + b"\n"
                self._io.write(payload)
                self._io.flush()
                # mpv 可能先推事件；只消费与 request_id 匹配的回复。
                for _ in range(200):
                    line = self._io.readline()
                    if not line:
                        raise MpvError("mpv IPC 连接已断开")
                    response = json.loads(line.decode("utf-8"))
                    if response.get("request_id") != request_id:
                        continue
                    if response.get("error") != "success":
                        raise MpvError(response.get("error") or "mpv 命令失败")
                    return response.get("data")
                raise MpvError("mpv IPC 事件过多，未收到对应回复")
            except (OSError, ValueError, TimeoutError) as e:
                self._disconnect()
                raise MpvError(f"mpv IPC 通信失败：{e}") from e

    def launch(self, video: dict, volume: int = 0) -> dict:
        if not os.path.isfile(video["path"]):
            raise MpvError("视频文件不存在或磁盘未挂载")
        with self._lock:
            try:
                if self.connected:
                    if self.video_id != video["id"]:
                        self.request(["loadfile", video["path"], "replace"])
                        self.video_id = video["id"]
                    self.request(["set_property", "pause", False])
                    return self.status()
                self._disconnect()
                self.endpoint = self._endpoint()
                args = [self.mpv_bin, "--fs", "--idle=yes", "--keep-open=yes",
                        f"--volume={max(0, min(100, int(volume)))}",
                        f"--input-ipc-server={self.endpoint}"]
                if video.get("play_seconds") and float(video["play_seconds"]) > 0:
                    args.append(f"--start={float(video['play_seconds']):.3f}")
                args.append(video["path"])
                os.makedirs(self.runtime_dir, exist_ok=True)
                with open(os.path.join(self.runtime_dir, "mpv.log"), "ab") as log:
                    self.process = self.popen_factory(args, stdout=log, stderr=log)
                self.video_id = video["id"]
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if self.process.poll() is not None:
                        raise MpvError(f"mpv 启动后退出（代码 {self.process.returncode}），详见工具目录 mpv.log")
                    try:
                        self._connect()
                        self.status()
                        return self.status()
                    except MpvError:
                        if self._io:
                            raise
                        time.sleep(0.05)
                raise MpvError("mpv IPC 启动超时（5 秒）")
            except MpvError:
                # 只清理由本次 launch 创建且未能接管的进程，绝不动用户已有 mpv。
                self._disconnect()
                if self.process is not None and self.process.poll() is None:
                    try:
                        self.process.terminate()
                    except (OSError, AttributeError):
                        pass
                raise
            except (OSError, ValueError) as e:
                self._disconnect()
                raise MpvError(f"mpv 启动失败：{e}") from e

    def apply_profile(self, profile: dict) -> dict:
        """应用命名 profile；空 profile 显式恢复中性 mpv 参数。"""
        profile = profile or {}
        values = {
            "sub-font": str(profile.get("subtitle_font") or ""),
            "sub-codepage": str(profile.get("subtitle_encoding") or "auto"),
            "sub-font-size": float(profile.get("subtitle_font_size", 55)),
            "sub-pos": float(profile.get("subtitle_position", 100)),
            "sub-delay": float(profile.get("subtitle_delay", 0)),
            "audio-delay": float(profile.get("audio_delay", 0)),
            "audio-channels": str(profile.get("audio_channels") or "auto"),
        }
        for name, value in values.items():
            self.request(["set_property", name, value])
        return self.status()

    def action(self, name: str, value=None) -> dict:
        if name == "pause":
            self.request(["cycle", "pause"])
        elif name == "seek":
            seconds = float(value)
            if not math.isfinite(seconds):
                raise ValueError("跳转秒数无效")
            self.request(["seek", seconds, "relative"])
        elif name == "seek_absolute":
            seconds = float(value)
            if not math.isfinite(seconds) or seconds < 0:
                raise ValueError("目标时间无效")
            self.request(["set_property", "time-pos", seconds])
        elif name == "frame_step":
            self.request(["frame-step"])
        elif name == "frame_back":
            self.request(["frame-back-step"])
        elif name == "volume":
            self.request(["set_property", "volume", max(0, min(100, int(value)))])
        elif name == "mute":
            self.request(["cycle", "mute"])
        elif name == "fullscreen":
            self.request(["cycle", "fullscreen"])
        elif name == "subtitle_file":
            if not value:
                self.request(["set_property", "sid", "no"])
            else:
                self.request(["sub-add", str(value), "select"])
        elif name == "subtitle_track":
            track = str(value or "auto")
            if track != "auto" and track != "no" and not track.isdigit():
                raise ValueError("字幕轨 ID 无效")
            self.request(["set_property", "sid", int(track) if track.isdigit() else track])
        elif name == "audio_track":
            track = str(value or "auto")
            if track != "auto" and track != "no" and not track.isdigit():
                raise ValueError("音轨 ID 无效")
            self.request(["set_property", "aid", int(track) if track.isdigit() else track])
        elif name == "quit":
            self.request(["quit"])
        else:
            raise ValueError("不支持的 mpv 操作")
        return self.status() if name != "quit" else {"connected": False}

    def _get(self, name, default=None):
        try:
            return self.request(["get_property", name])
        except MpvError:
            return default

    def status(self) -> dict:
        if not self.connected:
            return {"connected": False, "video_id": self.video_id, "error": self._last_error}
        return {"connected": True, "video_id": self.video_id, "pid": self.process.pid if self.process else None,
                "seconds": self._get("time-pos", 0) or 0,
                "duration": self._get("duration", 0) or 0,
                "paused": bool(self._get("pause", False)),
                "eof": bool(self._get("eof-reached", False)),
                "volume": self._get("volume", 0) or 0,
                "muted": bool(self._get("mute", False)),
                "sid": self._get("sid", "auto"),
                "aid": self._get("aid", "auto"),
                "tracks": self._get("track-list", []) or []}

    def close(self):
        with self._lock:
            self._disconnect()
            self.process = None
            self.video_id = None
            if os.name != "nt" and self.endpoint:
                try:
                    os.unlink(self.endpoint)
                except OSError:
                    pass
            if self._socket_dir:
                try:
                    os.rmdir(self._socket_dir)
                except OSError:
                    pass
                self._socket_dir = None
