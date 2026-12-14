"""设置/统计/本地缺失对账的日常边界。"""
import json

from tgl.core.video_scanner import VideoEntry, VideoScanRunner
from tgl.core.video_statistics import build_video_statistics
from tgl.web.app import create_app


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    return app


def _add(app, path, title, **fields):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"video")
    vid = app.config["VIDEO_DB"].upsert(VideoEntry(
        path=str(path), folder_name=path.name, title=title,
        size_bytes=5, file_mtime=path.stat().st_mtime))
    if fields:
        app.config["VIDEO_DB"].set(vid, **fields)
    return vid


def test_missing_sync_preserves_metadata_cover_and_reactivates(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    root = tmp_path / "media"
    first = _add(app, root / "a.mp4", "A", rating=5, favorite=1, thumb_path=str(tmp_path / "a.jpg"), thumb_status="ok")
    second = _add(app, root / "b.mp4", "B", rating=3, poster_path=str(tmp_path / "b.jpg"), poster_status="ok")
    vdb = app.config["VIDEO_DB"]
    vdb.save_scrape(first, "tv_maze", {"id": "526", "title": "The Office", "credits": [{"name": "演员甲"}]})
    vdb.add_bookmark(first, 12.5, "保留书签")
    app.config["SETTINGS"].update(video_scan_roots=[str(root)])
    (root / "a.mp4").unlink(); (root / "b.mp4").unlink()
    runner = VideoScanRunner(vdb, app.config["SETTINGS"])
    assert runner.start(roots=[str(root)])
    runner.thread.join(4)
    assert runner.status()["missing"] == 2 and vdb.missing_count() == 2
    for vid in (first, second):
        assert vdb.get(vid)["status"] == "missing"
    assert vdb.get(first)["rating"] == 5 and vdb.get(first)["thumb_path"].endswith("a.jpg")
    assert json.loads(vdb.get(first)["scrape_json"])["id"] == "526"
    assert len(vdb.bookmarks(first)) == 1
    payload = app.test_client().get("/api/video_missing").get_json()
    assert payload["total"] == 2 and {item["title"] for item in payload["items"]} == {"A", "B"}
    page = app.test_client().get("/videos").get_data(as_text=True)
    assert 'id="video-missing-panel"' in page and "同步本地状态" in page and "保留个人数据与封面" in page

    # 文件恢复后再次增量扫描重新激活，旧数据不重建、不丢。
    (root / "a.mp4").write_bytes(b"video"); (root / "b.mp4").write_bytes(b"video")
    assert runner.start(roots=[str(root)])
    runner.thread.join(4)
    assert vdb.missing_count() == 0
    assert vdb.get(first)["status"] == vdb.get(second)["status"] == "active"
    assert json.loads(vdb.get(first)["scrape_json"])["id"] == "526"


def test_unreachable_root_does_not_mark_whole_library_deleted(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vid = _add(app, tmp_path / "offline" / "a.mp4", "A")
    vdb = app.config["VIDEO_DB"]
    runner = VideoScanRunner(vdb, app.config["SETTINGS"])
    assert runner.start(roots=[str(tmp_path / "offline")])
    runner.thread.join(4)
    assert runner.status()["missing"] == 0 and vdb.get(vid)["status"] == "active"


def test_video_statistics_and_three_library_page(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    first = _add(app, tmp_path / "a.mp4", "A", duration_seconds=3600, width=3840, height=2160,
                 size_bytes=200, rating=5, favorite=1, play_count=3, play_seconds=3600, last_played=100,
                 video_codec="hevc", library_id=1, scrape_provider="tv_maze")
    second = _add(app, tmp_path / "b.mp4", "B", duration_seconds=600, width=1280, height=720,
                  size_bytes=100, rating=0, play_count=0, play_seconds=100, last_played=0,
                  video_codec="h264", library_id=2)
    missing = _add(app, tmp_path / "c.mp4", "C", status="missing", duration_seconds=99999, size_bytes=999)
    vdb = app.config["VIDEO_DB"]
    vdb.add_bookmark(first, 10, "A1")
    vdb.add_bookmark(missing, 20, "不计入")
    stats = build_video_statistics(vdb.all(), vdb.all_bookmarks())
    assert stats["total"] == 2 and stats["total_duration"] == 4200 and stats["total_plays"] == 3
    assert stats["watch"] == {"已看完": 1, "在看": 1}
    assert stats["resolutions"] == {"4K": 1, "720p": 1}
    assert stats["bookmarks"] == 1 and stats["rated"] == 1 and stats["scraped"] == 1
    assert stats["libraries"] == {"JAV": 1, "电影": 1}
    assert stats["top_played"][0]["id"] == first and stats["recent"][0]["id"] == first
    html = app.test_client().get("/stats").get_data(as_text=True)
    assert html.index('id="stats-overview"') < html.index('id="stats-game"') < html.index('id="stats-video"') < html.index('id="stats-image"')
    assert "内容总时长" in html and "分辨率与编码分布" in html and "最常观看 / 最近观看" in html
    assert "图片总数" in html and "图片库主体尚未实施" not in html


def test_settings_ownership_order_is_libraries_before_global(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    html = app.test_client().get("/settings").get_data(as_text=True)
    assert html.index('id="settings-game"') < html.index('id="settings-game-operations"') < html.index('id="settings-video"') < html.index('id="settings-image"') < html.index('id="settings-global"') < html.index("全局数据迁移与回收站")
    assert "游戏库抓取与缓存" in html and "这里只放游戏平台元数据抓取和封面补抓" in html


def test_video_scan_has_one_poll_and_one_click_handler(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    html = app.test_client().get("/videos").get_data(as_text=True)
    assert html.count("async function pollVideoScan(force = false)") == 1
    assert html.count("document.getElementById('video-scan-start').onclick = () => startVideoScan(false);") == 1
    assert "document.getElementById('video-scan-start').onclick = async" not in html
    assert "await refreshMissingVideos();" in html
