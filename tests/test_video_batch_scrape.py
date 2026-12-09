from unittest.mock import patch

from tgl.core.fetchers import FetchResult
from tgl.core.video_batch_scrape import VideoBatchScrapeRunner, match_confidence
from tgl.core.video_scrapers import VideoScraperRegistry
from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app


def candidate(code="ADN-476", title="示例标题"):
    return {"provider": "javbus", "id": code, "original_title": code, "title": title, "source_url": "https://www.javbus.com/" + code}


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    for index, title in enumerate(("ADN-476", "Unknown title"), 1):
        path = tmp_path / f"{index}.mp4"; path.write_bytes(b"video")
        app.config["VIDEO_DB"].upsert(VideoEntry(path=str(path), folder_name=path.name, title=title, size_bytes=5, file_mtime=1))
    return app


def test_confidence_exact_title_and_review():
    assert match_confidence("ADN-476", candidate())[0] == 100
    assert match_confidence("示例标题", candidate("X-1"))[0] == 95
    assert match_confidence("完全不同的文件", candidate())[0] == 40


def test_batch_preview_select_apply_and_persistence(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    runner = app.config["VIDEO_BATCH_SCRAPER"]
    with patch.object(VideoScraperRegistry, "search", classmethod(lambda cls, provider, query, settings=None: FetchResult(ok=True, platform=provider, code=query, meta={"candidates": [candidate()]}))):
        assert runner.start("javbus", [1, 2])
        runner._thread.join(3)
    assert not runner._thread.is_alive()
    assert runner.status()["counts"]["ready"] == 1 and runner.status()["counts"]["review"] == 1
    assert not vdb.get(1)["scrape_provider"] and not vdb.get(2)["scrape_provider"]
    restored = VideoBatchScrapeRunner(vdb, app.config["SETTINGS"], lambda name: runner.path.rsplit("/", 1)[0] + "/" + name)._read()
    assert len(restored["items"]) == 2
    with patch.object(VideoScraperRegistry, "details", classmethod(lambda cls, provider, ident, settings=None: FetchResult(ok=True, platform=provider, code=ident, meta=candidate(ident)))), \
         patch("tgl.web.app.download_video_poster", return_value=("empty", "无图", "")):
        result = app.test_client().post("/api/video_batch_scrape/apply", json={"video_ids": [2]}).get_json()
    assert result["ok"] and result["count"] == 1
    assert not vdb.get(1)["scrape_provider"] and vdb.get(2)["scrape_provider"] == "javbus"
    assert vdb.get(2)["title"] == "Unknown title"
    # 任一坏元数据都不能拖垮整面视频墙。
    vdb.conn.execute("UPDATE videos SET scrape_json='not-json' WHERE id=1")
    assert vdb.metadata_facets()["actors"] == []
    assert app.test_client().get("/videos").status_code == 200


def test_batch_api_cancel_does_not_recomplete(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    client = app.test_client()
    with patch.object(VideoScraperRegistry, "search", classmethod(lambda cls, provider, query, settings=None: FetchResult(ok=True, platform=provider, code=query, meta={"candidates": [candidate()]}))):
        started = client.post("/api/video_batch_scrape/start", json={"provider": "javbus", "video_ids": [1, 2]}).get_json()
        assert started["ok"]
        assert client.post("/api/video_batch_scrape/stop").get_json()["ok"]
        status = client.get("/api/video_batch_scrape/status").get_json()
        assert status["status"] == "cancelled"
        assert client.post("/api/video_batch_scrape/apply", json={"video_ids": [1]}).status_code == 400
    assert not app.config["VIDEO_DB"].get(1)["scrape_provider"]


def test_batch_download_poster_option_persists_and_skips_download(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    runner = app.config["VIDEO_BATCH_SCRAPER"]
    with patch.object(VideoScraperRegistry, "search", classmethod(lambda cls, provider, query, settings=None: FetchResult(ok=True, platform=provider, code=query, meta={"candidates": [candidate()]}))):
        assert runner.start("javbus", [1], download_poster=False)
        runner._thread.join(3)
    assert runner.status()["download_poster"] is False
    with patch.object(VideoScraperRegistry, "details", classmethod(lambda cls, provider, ident, settings=None: FetchResult(ok=True, platform=provider, code=ident, meta=candidate(ident)))), \
         patch("tgl.web.app.download_video_poster") as poster:
        result = app.test_client().post("/api/video_batch_scrape/apply", json={"video_ids": [1]}).get_json()
    assert result["ok"] and result["count"] == 1
    assert not poster.called and app.config["VIDEO_DB"].get(1)["scrape_provider"] == "javbus"
