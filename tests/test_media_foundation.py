"""多媒体 P0：独立视频 schema、扫描、缩略图、Range、个人数据迁移。"""
import io
import json
import os
import subprocess
import zipfile
from types import SimpleNamespace

from tgl.core.db import GameDB
from tgl.core.media_db import VideoDB
from tgl.core.media_tools import ensure_thumbnail_cache_version, generate_thumbnail
from tgl.core.paths import data_file
from tgl.core.settings import Settings
from tgl.core.video_scanner import VideoEntry, VideoScanRunner, probe_video
from tgl.web.app import create_app


def _entry(path, title="测试视频"):
    stat = os.stat(path)
    return VideoEntry(path=str(path), folder_name=path.name, title=title,
                      size_bytes=stat.st_size, file_mtime=stat.st_mtime,
                      duration_seconds=120, width=1920, height=1080,
                      video_codec="h264", audio_codec="aac", probe_status="ok")


def _app(tmp_path, monkeypatch=None):
    if monkeypatch:
        monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path))
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    return app


def test_video_schema_upsert_and_personal_fields(tmp_path):
    db = GameDB(str(tmp_path / "db.sqlite"))
    db.conn.execute("ALTER TABLE videos DROP COLUMN subtitle_count")
    vdb = VideoDB(db.conn)
    vdb.migrate()
    columns = {row["name"] for row in db.conn.execute("PRAGMA table_info(videos)")}
    assert "subtitle_count" in columns
    path = tmp_path / "a.mp4"
    path.write_bytes(b"1234")
    vid = vdb.upsert(_entry(path))
    vdb.set(vid, title_manual="手写", favorite=1, play_seconds=50)
    path.write_bytes(b"123456")
    assert vdb.upsert(_entry(path)) == vid
    saved = vdb.get(vid)
    assert saved["title"] == "手写" and saved["favorite"] == 1
    assert saved["play_seconds"] == 50 and saved["size_bytes"] == 6
    assert vdb.list(favorite=True)[0]["id"] == vid
    assert vdb.stats()["total"] == 1 and vdb.stats()["favorites"] == 1
    db.close()


def test_probe_success_and_missing_binary(tmp_path, monkeypatch):
    payload = {"format": {"duration": "12.5"}, "streams": [
        {"codec_type": "video", "codec_name": "h264", "width": 1280, "height": 720},
        {"codec_type": "audio", "codec_name": "aac"}]}
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
        a, 0, stdout=json.dumps(payload).encode(), stderr=b""))
    result = probe_video("dummy.mp4")
    assert result["duration_seconds"] == 12.5 and result["width"] == 1280
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()))
    assert probe_video("dummy.mp4")["probe_status"] == "unavailable"


def test_video_scan_incremental_and_missing_reconcile(tmp_path, monkeypatch):
    root = tmp_path / "videos"
    root.mkdir()
    video = root / "a.mp4"
    video.write_bytes(b"fake-mp4")
    db = GameDB(str(tmp_path / "db.sqlite"))
    vdb = VideoDB(db.conn)
    st = Settings(str(tmp_path / "st.json"))
    st.update(video_scan_roots=[str(root)])
    monkeypatch.setattr("tgl.core.video_scanner.probe_video", lambda path, bin: {
        "duration_seconds": 120, "width": 1920, "height": 1080,
        "video_codec": "h264", "audio_codec": "aac", "probe_status": "ok", "probe_error": ""})
    runner = VideoScanRunner(vdb, st)
    assert runner.start()
    runner.thread.join(3)
    assert runner.status()["ok"] == 1
    assert vdb.get_by_path(str(video))["subtitle_count"] == 0
    subtitle = root / "a.chs.srt"
    subtitle.write_text("1\n00:00:01,000 --> 00:00:02,000\n字幕\n")
    before = subtitle.read_bytes()
    assert runner.start()
    runner.thread.join(3)
    assert runner.status()["skipped"] == 1
    assert runner.status()["subtitles"] == 1
    assert vdb.get_by_path(str(video))["subtitle_count"] == 1
    assert subtitle.read_bytes() == before
    subtitle.unlink()
    assert runner.start()
    runner.thread.join(3)
    assert runner.status()["skipped"] == 1
    assert vdb.get_by_path(str(video))["subtitle_count"] == 0
    video.unlink()
    assert runner.start()
    runner.thread.join(3)
    assert vdb.get_by_path(str(video))["status"] == "missing"
    db.close()


def test_unreadable_root_does_not_mark_existing_missing(tmp_path, monkeypatch):
    root = tmp_path / "videos"
    root.mkdir()
    video = root / "a.mp4"
    video.write_bytes(b"fake")
    db = GameDB(str(tmp_path / "db.sqlite"))
    vdb = VideoDB(db.conn)
    vdb.upsert(_entry(video))
    st = Settings(str(tmp_path / "st.json"))
    st.update(video_scan_roots=[str(tmp_path / "not-mounted")])
    runner = VideoScanRunner(vdb, st)
    runner.start()
    runner.thread.join(3)
    assert vdb.get_by_path(str(video))["status"] == "active"
    assert any("不可读" in x for x in runner.status()["logs"])
    db.close()


def test_partial_scan_error_skips_missing_reconcile(tmp_path, monkeypatch):
    root = tmp_path / "videos"
    root.mkdir()
    video = root / "a.mp4"
    video.write_bytes(b"fake")
    db = GameDB(str(tmp_path / "db.sqlite"))
    vdb = VideoDB(db.conn)
    vdb.upsert(_entry(video))
    st = Settings(str(tmp_path / "st.json"))
    st.update(video_scan_roots=[str(root)])
    def denied(root, onerror, followlinks):
        onerror(PermissionError("子目录拒绝访问"))
        return iter(())
    monkeypatch.setattr("tgl.core.video_scanner.os.walk", denied)
    runner = VideoScanRunner(vdb, st)
    runner.start()
    runner.thread.join(3)
    assert vdb.get_by_path(str(video))["status"] == "active"
    assert any("跳过缺失对账" in line for line in runner.status()["logs"])
    db.close()


def test_thumbnail_only_writes_tool_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool")
                       )
    source_dir = tmp_path / "videos"
    source_dir.mkdir()
    source = source_dir / "a.mp4"
    source.write_bytes(b"fake")
    seen_args = []
    def fake_run(args, **kwargs):
        seen_args.append(args)
        with open(args[-1], "wb") as f:
            f.write(b"jpg")
        return subprocess.CompletedProcess(args, 0, stdout=b"", stderr=b"")
    monkeypatch.setattr(subprocess, "run", fake_run)
    status, out = generate_thumbnail({"id": 1, "path": str(source), "duration_seconds": 100}, data_file)
    assert status == "ok" and out.startswith(str(tmp_path / "tool"))
    assert not out.startswith(str(source_dir))
    assert seen_args[0][seen_args[0].index("-ss") + 1] == "49.900"


def test_thumbnail_cache_migration_is_lazy_and_only_once(tmp_path):
    db = GameDB(str(tmp_path / "db.sqlite"))
    vdb = VideoDB(db.conn)
    source = tmp_path / "a.mp4"
    source.write_bytes(b"fake")
    vid = vdb.upsert(_entry(source))
    vdb.set(vid, thumb_path=str(tmp_path / "old.jpg"), thumb_status="ok")
    settings = Settings(str(tmp_path / "settings.json"))
    assert ensure_thumbnail_cache_version(settings, vdb) is True
    migrated = vdb.get(vid)
    assert migrated["thumb_status"] == "pending" and migrated["thumb_error"] == ""
    assert migrated["thumb_path"] == str(tmp_path / "old.jpg")
    assert settings.get("thumbnail_cache_version") == 2
    vdb.set(vid, thumb_status="ok")
    assert ensure_thumbnail_cache_version(settings, vdb) is False
    assert vdb.get(vid)["thumb_status"] == "ok"
    db.close()


def test_pending_thumbnail_regenerates_even_when_legacy_file_exists(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    source = tmp_path / "a.mp4"
    source.write_bytes(b"fake")
    legacy = tmp_path / "legacy.jpg"
    legacy.write_bytes(b"old")
    seen = []

    def fake_run(args, **kwargs):
        seen.append(args)
        with open(args[-1], "wb") as f:
            f.write(b"new midpoint")
        return subprocess.CompletedProcess(args, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    status, out = generate_thumbnail(
        {"id": 1, "path": str(source), "duration_seconds": 4,
         "thumb_status": "pending", "thumb_path": str(legacy)}, data_file)
    assert status == "ok"
    assert out != str(legacy)
    assert open(out, "rb").read() == b"new midpoint"
    assert legacy.read_bytes() == b"old"
    assert seen and seen[0][seen[0].index("-ss") + 1] == "1.900"


def test_video_routes_range_and_personal_actions(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    path = tmp_path / "a.mp4"
    path.write_bytes(b"0123456789")
    vid = vdb.upsert(_entry(path))
    c = app.test_client()
    assert c.get("/videos").status_code == 200
    assert c.get(f"/video/{vid}").status_code == 200
    r = c.get(f"/media/video/{vid}", headers={"Range": "bytes=2-5"})
    assert r.status_code == 206 and r.data == b"2345"
    assert r.headers["Content-Range"] == "bytes 2-5/10"
    assert c.get(f"/media/video/{vid}", headers={"Range": "bytes=99-100"}).status_code == 416
    assert c.post(f"/api/video_favorite/{vid}").get_json()["favorite"] == 1
    assert c.post(f"/api/video_title/{vid}", json={"title": "手写标题"}).get_json()["ok"]
    assert c.post(f"/api/video_progress/{vid}", json={"seconds": 100, "duration": 120, "count_play": True}).get_json()["watch_status"] == "watching"
    saved = vdb.get(vid)
    assert saved["title"] == "手写标题" and saved["play_count"] == 1


def test_full_export_import_includes_video_personal_data(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    path = tmp_path / "a.mp4"
    path.write_bytes(b"fake")
    vid = vdb.upsert(_entry(path))
    vdb.set(vid, title_manual="原始手写", favorite=1, play_seconds=55, play_count=2)
    app.config["SETTINGS"].update(video_preview_volume=37, active_library="video")
    c = app.test_client()
    assert c.post("/api/export_full").get_json()["ok"]
    with zipfile.ZipFile(data_file("TGL全量导出.zip")) as z:
        payload = json.loads(z.read("TGL全量导出.json"))
    assert payload["videos"][0]["title_manual"] == "原始手写"
    assert payload["settings"]["video_preview_volume"] == 37
    vdb.set(vid, title_manual="被改动", favorite=0, play_seconds=1, play_count=0)
    assert c.post("/api/import_full").get_json()["ok"]
    saved = vdb.get(vid)
    assert saved["title"] == "原始手写" and saved["favorite"] == 1
    assert saved["play_seconds"] == 55 and saved["play_count"] == 2
