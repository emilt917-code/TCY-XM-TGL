import hashlib
import json
import zipfile

from tgl.core.paths import data_file
from tgl.core.video_libraries import library_for_path, normalize_roots
from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    return app


def _add(app, path, title="视频"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(title.encode())
    return app.config["VIDEO_DB"].upsert(VideoEntry(path=str(path), folder_name=path.name, title=title,
                                                  size_bytes=path.stat().st_size, file_mtime=path.stat().st_mtime))


def test_library_migration_filter_assignment_and_delete_preserve_files(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    vid = _add(app, tmp_path / "movie.mp4")
    assert vdb.get(vid)["library_id"] == 0
    assert [lib["name"] for lib in vdb.libraries()] == ["JAV", "电影", "剧集", "动画", "其他"]
    before = hashlib.sha256((tmp_path / "movie.mp4").read_bytes()).hexdigest()
    client = app.test_client()
    saved = client.post("/api/video_libraries", json={"name": "自定义电影", "roots": [str(tmp_path), str(tmp_path)],
                                                       "default_provider": "tmdb_movie", "default_sort": "year"})
    assert saved.status_code == 200, saved.get_json()
    library_id = saved.get_json()["id"]
    assert saved.get_json()["library"]["roots"] == [str(tmp_path)]
    assert client.post("/api/video_library_assignment", json={"library_id": library_id, "video_ids": [vid]}).get_json()["count"] == 1
    assert vdb.get(vid)["library_id"] == library_id
    assert [v["id"] for v in vdb.list(filters={"library": str(library_id)})] == [vid]
    assert vdb.list(filters={"library": "0"}) == []
    assert len(vdb.list(filters={"library": "all"})) == 1
    page = client.get(f"/videos?library={library_id}").get_data(as_text=True)
    assert 'name="library" value="' + str(library_id) + '"' in page
    assert 'selected>年份（无年份沉底）' in page
    assert '<option value="tmdb_movie" selected>TMDB 电影' in page
    assert f"/video/{vid}/info?library={library_id}" in page
    assert client.post("/api/video_library_assignment", json={"library_id": 0, "video_ids": []}).status_code == 400
    assert client.post("/api/video_libraries", json={"name": "坏目录", "roots": ["relative/path"]}).status_code == 400
    assert client.post("/api/video_libraries", json={"name": "坏来源", "default_provider": "invalid"}).status_code == 400
    assert client.delete(f"/api/video_libraries/{library_id}").get_json()["ok"]
    assert vdb.get(vid)["library_id"] == 0
    assert (tmp_path / "movie.mp4").exists()
    assert hashlib.sha256((tmp_path / "movie.mp4").read_bytes()).hexdigest() == before


def test_scan_longest_root_and_manual_assignment_survives_rescan(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    first = vdb.save_library({"name": "父目录", "roots": [str(tmp_path)]})
    second = vdb.save_library({"name": "嵌套目录", "roots": [str(tmp_path / "nested")]})
    mapping = {str(tmp_path): first, str(tmp_path / "nested"): second}
    nested_path = tmp_path / "nested" / "episode.mp4"
    nested_path.parent.mkdir()
    nested_path.write_bytes(b"nested")
    root_path = tmp_path / "movie.mp4"
    root_path.write_bytes(b"root")
    assert library_for_path(str(nested_path), mapping) == second
    assert library_for_path(str(root_path), mapping) == first
    monkeypatch.setattr("tgl.core.video_scanner.probe_video", lambda *args, **kwargs: {
        "duration_seconds": 1, "width": 1, "height": 1, "video_codec": "h264", "audio_codec": "", "probe_status": "ok", "probe_error": ""})
    client = app.test_client()
    result = client.post("/video_scan/start", data={"library": str(second)})
    assert result.status_code == 200, result.get_json()
    runner = app.config["VIDEO_SCAN_RUNNER"]
    runner.thread.join(10)
    nested = vdb.get_by_path(str(nested_path))
    assert nested["library_id"] == second
    assert vdb.get_by_path(str(root_path)) is None
    assert runner.status()["done"] == 1
    vdb.assign_library([nested["id"]], first)
    client.post("/video_scan/start", data={"library": "all", "force": "1"})
    runner.thread.join(10)
    assert vdb.get(nested["id"])["library_id"] == first
    assert vdb.get_by_path(str(root_path))["library_id"] == first
    assert vdb.active_paths(first) == {str(nested_path), str(root_path)}
    assert vdb.active_paths(second) == set()
    assert nested_path.read_bytes() == b"nested" and root_path.read_bytes() == b"root"
    # 未变化旧文件也补初始归属；用户主动移回未分区则不能被重扫夺回。
    vdb.conn.execute("UPDATE videos SET library_id=0,library_manual=0 WHERE id=?", (nested["id"],))
    vdb.conn.commit()
    client.post("/video_scan/start", data={"library": str(second)})
    runner.thread.join(10)
    assert vdb.get(nested["id"])["library_id"] == second
    vdb.assign_library([nested["id"]], 0)
    client.post("/video_scan/start", data={"library": str(second)})
    runner.thread.join(10)
    assert vdb.get(nested["id"])["library_id"] == 0
    assert vdb.get(nested["id"])["library_manual"] == 1


def test_backup_restores_library_by_name_not_raw_id(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    vid = _add(app, tmp_path / "movie.mp4")
    custom = vdb.save_library({"name": "跨机分区", "roots": [str(tmp_path)], "default_provider": "tmdb_movie", "default_sort": "year"})
    vdb.assign_library([vid], custom)
    client = app.test_client()
    assert client.post("/api/export_full").get_json()["ok"]
    with zipfile.ZipFile(data_file("TGL全量导出.zip")) as z:
        payload = json.loads(z.read("TGL全量导出.json"))
    assert payload["video_libraries"][-1]["name"] == "跨机分区"
    assert payload["videos"][0]["library_name"] == "跨机分区"
    vdb.delete_library(custom)
    assert vdb.get(vid)["library_id"] == 0
    assert client.post("/api/import_full").get_json()["ok"]
    restored = vdb.get(vid)
    assert restored["library_name"] == "跨机分区"
    assert vdb.library(restored["library_id"])["default_sort"] == "year"


def test_default_scraper_and_similar_recommendations_stay_in_partition(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    movie = vdb.library(2)
    first = _add(app, tmp_path / "a.mp4", "A")
    second = _add(app, tmp_path / "b.mp4", "B")
    vdb.assign_library([first], 2)
    vdb.assign_library([second], 1)
    meta = {"id": "x", "title": "元数据", "genres": ["剧情"], "studio": "同工作室"}
    player = app.test_client().get(f"/video/{first}").get_data(as_text=True)
    assert '<option value="tmdb_movie" selected>' in player
    vdb.save_scrape(first, "nfo", meta)
    vdb.save_scrape(second, "nfo", meta)
    info = app.test_client().get(f"/video/{first}/info").get_data(as_text=True)
    assert f'href="/video/{second}/info"' not in info
    auxiliary = app.test_client().get(f"/video/{first}/info?library=all").get_data(as_text=True)
    assert f'href="/video/{second}/info"' in auxiliary
    assert normalize_roots("") == []
    assert normalize_roots([str(tmp_path / "A  B")]) == [str(tmp_path / "A  B")]
