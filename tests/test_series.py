"""明确的系列/分集识别、筛选、手写覆盖与备份边界。"""
import json
import zipfile

import pytest

from tgl.core.paths import data_file
from tgl.core.series import parse_episode_title
from tgl.core.settings import Settings
from tgl.core.video_scanner import VideoEntry, VideoScanRunner
from tgl.web.app import create_app


def test_episode_title_accepts_only_unique_explicit_marker():
    assert parse_episode_title("示例剧集.S01E02.1080p.mp4") == {
        "series_title": "示例剧集", "season": "1", "episode": "2"}
    assert parse_episode_title("Show S2E10")["episode"] == "10"
    assert parse_episode_title("普通电影 2024 1080p")["episode"] == ""
    assert parse_episode_title("Show S01E02 S01E03")["episode"] == ""
    assert parse_episode_title("S00E01 特别篇") == {
        "series_title": "", "season": "0", "episode": "1"}


def test_series_columns_migrate_from_legacy_videos_table(tmp_path):
    from tgl.core.db import GameDB
    from tgl.core.media_db import VideoDB
    db = GameDB(str(tmp_path / "legacy.sqlite"))
    for name in ("series_title", "season", "episode", "series_title_manual", "season_manual", "episode_manual"):
        db.conn.execute(f"ALTER TABLE videos DROP COLUMN {name}")
    vdb = VideoDB(db.conn)
    vdb.migrate()
    columns = {row["name"] for row in db.conn.execute("PRAGMA table_info(videos)")}
    assert {"series_title", "season", "episode", "series_title_manual", "season_manual", "episode_manual"} <= columns
    db.close()


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(db_path=str(tmp_path / "db.sqlite"), settings_path=str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    return app


def test_series_scan_filter_sort_facets_and_manual_override(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    root = tmp_path / "videos"
    root.mkdir()
    ids = {}
    for name in ("Show.S01E02", "Show.S01E10", "Another.S02E01", "普通电影 2024"):
        path = root / f"{name}.mp4"
        path.write_bytes(b"video")
        ids[name] = vdb.upsert(VideoEntry(path=str(path), folder_name=path.name, title=name,
                                         size_bytes=5, file_mtime=1))
    monkeypatch.setattr("tgl.core.video_scanner.probe_video", lambda path, binary: {
        "duration_seconds": 100, "width": 1920, "height": 1080,
        "video_codec": "h264", "audio_codec": "aac", "probe_status": "ok", "probe_error": ""})
    settings = Settings(str(tmp_path / "scan-settings.json"))
    settings.update(video_scan_roots=[str(root)])
    runner = VideoScanRunner(vdb, settings)
    runner.start()
    runner.thread.join(3)
    assert runner.status()["ok"] == 4
    assert vdb.get(ids["Show.S01E02"])["episode_label"] == "S01E02"
    assert vdb.get(ids["普通电影 2024"])["series_title_effective"] == ""
    assert [row["title"] for row in vdb.list(filters={"series": "Show", "sort": "episode"})] == [
        "Show.S01E02", "Show.S01E10"]
    assert [row["title"] for row in vdb.list(filters={"season": "2"})] == ["Another.S02E01"]
    assert [row["title"] for row in vdb.list(filters={"episode": "10"})] == ["Show.S01E10"]
    assert set(vdb.metadata_facets()["series"]) == {"Show", "Another"}
    page = app.test_client().get("/videos?series=Show&sort=episode").get_data(as_text=True)
    assert 'name="series" list="video-series-options" value="Show"' in page
    assert "S01E10" in page and "播放当前结果（2）" in page

    vdb.set_series(ids["Show.S01E02"], "手写剧集", "1", "3")
    changed = vdb.get(ids["Show.S01E02"])
    assert changed["series_title_effective"] == "手写剧集" and changed["episode_label"] == "S01E03"
    assert changed["episode"] == "2"
    assert [row["id"] for row in vdb.list(filters={"series": "手写", "episode": "3"})] == [ids["Show.S01E02"]]
    with pytest.raises(ValueError):
        vdb.set_series(ids["Show.S01E02"], "bad", "x", "1")


def test_nfo_series_import_export_and_backup_manual_only(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    path = tmp_path / "episode.mp4"
    path.write_bytes(b"video")
    nfo = tmp_path / "episode.nfo"
    raw = "<episodedetails><title>第二集</title><showtitle>剧集A</showtitle><season>01</season><episode>02</episode></episodedetails>"
    nfo.write_text(raw, encoding="utf-8")
    vid = vdb.upsert(VideoEntry(path=str(path), folder_name=path.name, title="第二集", size_bytes=5, file_mtime=1))
    c = app.test_client()
    assert c.post(f"/api/video_nfo/{vid}", json={"action": "import"}).get_json()["ok"]
    assert vdb.get(vid)["episode_label"] == "S01E02"
    saved = c.post(f"/api/video_series/{vid}", json={"series_title": "手写剧集", "season": "1", "episode": "9"}).get_json()
    assert saved["ok"] and saved["episode"] == "9"
    exported = c.post(f"/api/video_nfo/{vid}", json={"action": "export"}).get_json()
    xml = open(exported["path"], encoding="utf-8").read()
    assert "<showtitle>手写剧集</showtitle>" in xml and "<season>1</season>" in xml and "<episode>9</episode>" in xml

    assert c.post("/api/export_full").get_json()["ok"]
    with zipfile.ZipFile(data_file("TGL全量导出.zip")) as archive:
        payload = json.loads(archive.read("TGL全量导出.json"))
    record = next(item for item in payload["videos"] if item["id"] == vid)
    assert record["series_title_manual"] == "手写剧集"
    assert record["season_manual"] == "1" and record["episode_manual"] == "9"
    assert "series_title" not in record and "season" not in record and "episode" not in record
    assert "series_title_effective" not in record and "season_effective" not in record
    assert "episode_effective" not in record and "episode_label" not in record
    vdb.set_series(vid, "", "", "")
    assert c.post("/api/import_full").get_json()["ok"]
    restored = vdb.get(vid)
    assert restored["series_title_effective"] == "手写剧集" and restored["episode_label"] == "S01E09"
    assert nfo.read_text(encoding="utf-8") == raw
