import hashlib
import subprocess

from tgl.core.video_proxy import VideoProxyRunner, browser_may_need_proxy
from tgl.core.video_scanner import VideoEntry, probe_video
from tgl.web.app import create_app


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    return app


def _add(app, path, codec="hevc"):
    vid = app.config["VIDEO_DB"].upsert(VideoEntry(path=str(path), folder_name=path.name,
                                                  title=path.stem, size_bytes=path.stat().st_size,
                                                  file_mtime=path.stat().st_mtime))
    app.config["VIDEO_DB"].set(vid, video_codec=codec, duration_seconds=2)
    return vid


def test_browser_proxy_heuristic():
    assert browser_may_need_proxy({"video_codec": "hevc", "path": "a.mp4"})
    assert browser_may_need_proxy({"video_codec": "h264", "path": "a.avi"})
    assert browser_may_need_proxy({"video_codec": "", "path": "a.mp4"})
    assert not browser_may_need_proxy({"video_codec": "h264", "path": "a.mp4"})
    assert not browser_may_need_proxy({"video_codec": "av1", "path": "a.mkv"})


def test_real_hevc_proxy_transcode_range_and_invalidation(tmp_path, monkeypatch):
    source = tmp_path / "hevc.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "testsrc=size=320x180:rate=25", "-t", "2", "-c:v", "libx265",
                    "-pix_fmt", "yuv420p", "-y", str(source)], check=True)
    original_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    app = _app(tmp_path, monkeypatch)
    vid = _add(app, source)
    runner = app.config["VIDEO_PROXY_RUNNER"]
    assert runner.status(vid)["status"] == "idle"
    assert app.test_client().get(f"/media/video_proxy/{vid}").status_code == 409
    assert runner.start(vid)
    runner._thread.join(90)
    status = runner.status(vid)
    assert status["ready"], status
    output = runner.media_path(vid)
    assert output.startswith(str(tmp_path / "tool" / "video_proxy"))
    probe = probe_video(output)
    assert probe["video_codec"] == "h264" and probe["duration_seconds"] >= 1.9
    assert hashlib.sha256(source.read_bytes()).hexdigest() == original_hash
    response = app.test_client().get(f"/media/video_proxy/{vid}", headers={"Range": "bytes=0-99"})
    assert response.status_code == 206 and response.mimetype == "video/mp4"
    assert len(response.data) == 100
    # 源身份变化后只让新缓存生效，不删除旧文件或原视频。
    previous = output
    source.write_bytes(source.read_bytes() + b"changed")
    assert runner.status(vid)["status"] == "idle"
    assert runner.media_path(vid) == "" and previous != runner._paths(app.config["VIDEO_DB"].get(vid))[0]
    assert hashlib.sha256(source.read_bytes()).hexdigest() != original_hash


def test_proxy_cancel_and_error_do_not_serve(tmp_path, monkeypatch):
    source = tmp_path / "bad.mp4"
    source.write_bytes(b"not-video")
    app = _app(tmp_path, monkeypatch)
    vid = _add(app, source)
    runner = app.config["VIDEO_PROXY_RUNNER"]

    class FakeProcess:
        def __init__(self):
            self.returncode = None
        def poll(self):
            return self.returncode
        def terminate(self):
            self.returncode = -15
        def communicate(self, timeout=None):
            return (None, b"cancelled")
        def kill(self):
            self.returncode = -9

    monkeypatch.setattr("tgl.core.video_proxy.subprocess.Popen", lambda *args, **kwargs: FakeProcess())
    assert runner.start(vid)
    runner.cancel(vid)
    runner._thread.join(3)
    assert runner.status(vid)["status"] == "cancelled"
    assert runner.media_path(vid) == ""
    assert app.test_client().get(f"/media/video_proxy/{vid}").status_code == 409


def test_proxy_ffmpeg_error_is_visible(tmp_path, monkeypatch):
    source = tmp_path / "invalid.mp4"
    source.write_bytes(b"invalid")
    app = _app(tmp_path, monkeypatch)
    vid = _add(app, source)
    runner = app.config["VIDEO_PROXY_RUNNER"]
    assert runner.start(vid)
    runner._thread.join(30)
    status = runner.status(vid)
    assert status["status"] == "error" and status["error"]
    assert runner.media_path(vid) == ""
