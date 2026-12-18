"""mpv JSON IPC：真实 Unix socket 协议验证，不冒充 Windows 实机播放。"""
import json
import os
import socket
import threading

import pytest

from tgl.core.mpv_ipc import MpvController, MpvError
from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app


class _Process:
    pid = 4321
    returncode = None
    def poll(self):
        return self.returncode


class _FakeMpvServer:
    def __init__(self, path):
        self.path = path
        self.commands = []
        self.state = {"time-pos": 12.5, "duration": 300.0, "pause": False,
                      "volume": 37, "mute": False, "eof-reached": True}
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._listen, daemon=True)
        self.thread.start()
        assert self.ready.wait(2)

    def _listen(self):
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(self.path)
        self.server.listen(2)
        self.ready.set()
        conn, _ = self.server.accept()
        with conn:
            reader = conn.makefile("rb")
            for raw in reader:
                req = json.loads(raw)
                cmd = req["command"]
                self.commands.append(cmd)
                # 穿插无 request_id 的 mpv 事件，客户端必须继续等目标回复。
                conn.sendall(b'{"event":"property-change","name":"time-pos"}\n')
                response = {"request_id": req["request_id"], "error": "success"}
                if cmd[0] == "get_property":
                    response["data"] = self.state.get(cmd[1])
                elif cmd[0] == "set_property":
                    self.state[cmd[1]] = cmd[2]
                elif cmd[0] == "cycle":
                    self.state[cmd[1]] = not self.state[cmd[1]]
                elif cmd[0] == "seek":
                    self.state["time-pos"] += cmd[1]
                elif cmd[0] == "frame-step":
                    self.state["time-pos"] += 1 / 60
                elif cmd[0] == "frame-back-step":
                    self.state["time-pos"] -= 1 / 60
                elif cmd[0] == "loadfile":
                    self.state["time-pos"] = 0
                conn.sendall(json.dumps(response).encode() + b"\n")

    def close(self):
        self.server.close()
        self.thread.join(2)


@pytest.mark.skipif(os.name == "nt", reason="Windows 命名管道由实机验证")
def test_real_unix_socket_commands_events_and_status(tmp_path):
    media = tmp_path / "a.mp4"
    media.write_bytes(b"fake")
    video = {"id": 1, "path": str(media), "play_seconds": 12.5}
    servers = []
    args_seen = []
    def popen(args, **kwargs):
        args_seen.append(args)
        endpoint = next(x.split("=", 1)[1] for x in args if x.startswith("--input-ipc-server="))
        servers.append(_FakeMpvServer(endpoint))
        return _Process()
    controller = MpvController(str(tmp_path / "tool"), "fake-mpv", popen_factory=popen)
    try:
        status = controller.launch(video, volume=37)
        assert status["connected"] and status["pid"] == 4321 and status["volume"] == 37
        assert status["eof"] is True
        servers[0].state["eof-reached"] = False
        assert controller.status()["eof"] is False
        assert "--start=12.500" in args_seen[0]
        assert "--fs" in args_seen[0]
        assert controller.action("seek", 5)["seconds"] == 17.5
        assert controller.action("seek_absolute", 90)["seconds"] == 90
        assert controller.action("pause")["paused"]
        assert controller.action("volume", 55)["volume"] == 55
        assert controller.action("mute")["muted"]
        assert controller.action("frame_step")["seconds"] == pytest.approx(90 + 1 / 60)
        assert controller.action("frame_back")["seconds"] == pytest.approx(90)
        assert any(x == ["frame-step"] for x in servers[0].commands)
        assert any(x == ["frame-back-step"] for x in servers[0].commands)
        # 同进程切另一个视频用 loadfile，不重复启动进程。
        other = tmp_path / "b.mp4"
        other.write_bytes(b"fake")
        assert controller.launch({"id": 2, "path": str(other)}, volume=37)["video_id"] == 2
        assert len(args_seen) == 1
        assert any(x[:2] == ["loadfile", str(other)] for x in servers[0].commands)
        with pytest.raises(ValueError):
            controller.action("seek", float("nan"))
        with pytest.raises(ValueError):
            controller.action("unknown")
    finally:
        controller.close()
        for server in servers:
            server.close()


@pytest.mark.skipif(os.name == "nt", reason="Unix socket 超时清理由 POSIX 测试覆盖")
def test_ipc_timeout_terminates_only_new_failed_process(tmp_path, monkeypatch):
    media = tmp_path / "a.mp4"
    media.write_bytes(b"fake")
    process = _Process()
    terminated = []
    process.terminate = lambda: terminated.append(True)
    ticks = iter([0, 0, 6])
    monkeypatch.setattr("tgl.core.mpv_ipc.time.monotonic", lambda: next(ticks))
    controller = MpvController(str(tmp_path / "tool"), "missing", popen_factory=lambda *a, **k: process)
    with pytest.raises(MpvError, match="超时"):
        controller.launch({"id": 1, "path": str(media)})
    assert terminated == [True]


def test_launch_failure_is_explicit(tmp_path):
    media = tmp_path / "a.mp4"
    media.write_bytes(b"fake")
    def fail(*args, **kwargs):
        raise FileNotFoundError("mpv missing")
    controller = MpvController(str(tmp_path / "tool"), "missing", popen_factory=fail)
    with pytest.raises(MpvError, match="启动失败"):
        controller.launch({"id": 1, "path": str(media)})


class _FakeController:
    def __init__(self):
        self.video_id = None
        self.actions = []
        self.status_value = {"connected": False}
    def launch(self, video, volume):
        self.video_id = video["id"]
        self.status_value = {"connected": True, "video_id": video["id"], "pid": 1,
                             "seconds": 12.5, "duration": 300, "paused": False,
                             "volume": volume, "muted": False}
        return self.status_value
    def status(self):
        return self.status_value
    def apply_profile(self, profile):
        self.profile = profile
        return self.status_value
    def action(self, name, value):
        self.actions.append((name, value))
        if name == "seek":
            self.status_value["seconds"] += value
        if name == "pause":
            self.status_value["paused"] = not self.status_value["paused"]
        return self.status_value


def test_mpv_routes_launch_controls_and_progress(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(db_path=str(tmp_path / "db.sqlite"), settings_path=str(tmp_path / "st.json"))
    app.config["TESTING"] = True
    media = tmp_path / "a.mp4"
    media.write_bytes(b"fake")
    vid = app.config["VIDEO_DB"].upsert(VideoEntry(
        path=str(media), folder_name=media.name, title="a", size_bytes=4, file_mtime=1))
    c = app.test_client()
    media.unlink()
    missing = c.post(f"/api/video_play_mpv/{vid}", json={})
    assert missing.status_code == 400 and "视频文件不存在" in missing.get_json()["message"]
    media.write_bytes(b"fake")
    fake = _FakeController()
    app.config["MPV_CONTROLLER"] = fake
    launched = c.post(f"/api/video_play_mpv/{vid}", json={"volume": 37}).get_json()
    assert launched["ok"] and launched["state"]["connected"]
    assert app.config["VIDEO_DB"].get(vid)["play_count"] == 1
    assert c.post(f"/api/video_mpv_action/{vid}", json={"action": "seek", "value": 5}).get_json()["state"]["seconds"] == 17.5
    assert c.post(f"/api/video_mpv_action/{vid}", json={"action": "frame_step"}).get_json()["ok"]
    assert app.config["VIDEO_DB"].get(vid)["play_seconds"] == 17.5
    assert c.get(f"/api/video_mpv_status/{vid}").get_json()["state"]["connected"]
    assert c.post("/api/video_mpv_action/999", json={"action": "pause"}).status_code == 404
    fake.video_id = 999
    assert c.post(f"/api/video_mpv_action/{vid}", json={"action": "pause"}).status_code == 409
