import hashlib
import json
from pathlib import Path
import subprocess
import time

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


def _cache_bundle(runner, video_id, size, *, status="ready", last_used):
    base = Path(runner.root) / f"video_{video_id}_{'x' * 20}"
    output = base.with_suffix(".mp4")
    output.write_bytes(b"x" * size)
    manifest = base.with_suffix(".json")
    runner._write(str(manifest), {"status": status, "created_at": last_used,
                                  "updated_at": last_used, "last_used_at": last_used})
    return output, manifest


def test_proxy_cache_lru_protects_recent_running_and_unknown_files(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    runner = app.config["VIDEO_PROXY_RUNNER"]
    now = time.time()
    first, first_manifest = _cache_bundle(runner, 101, 600_000, last_used=now - 3000)
    second, second_manifest = _cache_bundle(runner, 102, 600_000, last_used=now - 2000)
    recent, recent_manifest = _cache_bundle(runner, 103, 600_000, last_used=now - 30)
    running, running_manifest = _cache_bundle(runner, 104, 600_000, status="running", last_used=now - 4000)
    unrelated = Path(runner.root) / "user-note.txt"
    unrelated.write_text("keep", encoding="utf-8")
    invalid = Path(runner.root) / "video_999_bad.json"
    invalid.write_text("not-json", encoding="utf-8")

    app.config["SETTINGS"].update(video_proxy_cache_limit_mb=0)
    assert runner.enforce_capacity()["used_bytes"] >= 2_400_000
    assert first.exists() and second.exists() and recent.exists() and running.exists()

    stats = runner.enforce_capacity(protect_video_id=103)
    assert stats["limit_bytes"] == 0
    app.config["SETTINGS"].update(video_proxy_cache_limit_mb=1)
    stats = runner.enforce_capacity(protect_video_id=103)
    assert not first.exists() and not first_manifest.exists()
    assert not second.exists() and not second_manifest.exists()
    assert recent.exists() and recent_manifest.exists()
    assert running.exists() and running_manifest.exists()
    assert unrelated.exists() and invalid.exists()
    assert stats["deleted"] == 2 and stats["freed_bytes"] >= 1_200_000
    assert stats["used_bytes"] > 1024 * 1024  # 当前保护与运行中缓存可暂时超限


def test_proxy_ready_read_updates_last_used(tmp_path, monkeypatch):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"source")
    app = _app(tmp_path, monkeypatch)
    vid = _add(app, source)
    runner = app.config["VIDEO_PROXY_RUNNER"]
    video = app.config["VIDEO_DB"].get(vid)
    output, manifest, _ = runner._paths(video)
    Path(output).write_bytes(b"cache")
    runner._write(manifest, {"status": "ready", **runner._identity(video), "created_at": 1})
    before = time.time()
    status = runner.status(vid)
    assert status["ready"] and status["last_used_at"] >= before
    persisted = json.loads(Path(manifest).read_text(encoding="utf-8"))
    assert persisted["last_used_at"] >= before


def test_proxy_cache_api_and_immediate_limit_update(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    runner = app.config["VIDEO_PROXY_RUNNER"]
    client = app.test_client()
    initial = client.get("/api/video_proxy/cache").get_json()
    assert initial["ok"] and initial["limit_bytes"] == 10240 * 1024 * 1024
    old, old_manifest = _cache_bundle(runner, 201, 2_000_000, last_used=time.time() - 1000)
    response = client.post("/api/settings/update", json={"field": "video_proxy_cache_limit_mb", "value": 0})
    assert response.status_code == 200 and response.get_json()["cache"]["limit_bytes"] == 0
    assert old.exists()
    response = client.post("/api/settings/update", json={"field": "video_proxy_cache_limit_mb", "value": 1})
    assert response.status_code == 200 and response.get_json()["cache"]["deleted"] == 1
    assert not old.exists() and not old_manifest.exists()
