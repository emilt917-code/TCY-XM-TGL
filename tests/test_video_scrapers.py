"""视频刮削数据源、候选绑定、备份与设置边界。"""
import json
import zipfile

from tgl.core.fetchers import FetchResult
from tgl.core.paths import data_file
from tgl.core.settings import Settings
from tgl.core.video_scrapers import VideoScraperRegistry
from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app


class _Response:
    status_code = 200
    def __init__(self, data): self.data = data
    def raise_for_status(self): pass
    def json(self): return self.data


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(db_path=str(tmp_path / "db.sqlite"), settings_path=str(tmp_path / "settings.json"))
    path = tmp_path / "sample.mp4"
    path.write_bytes(b"video")
    vid = app.config["VIDEO_DB"].upsert(VideoEntry(path=str(path), folder_name=path.name, title="原始标题", size_bytes=5, file_mtime=1))
    app.config["VIDEO_DB"].set(vid, title_manual="手写标题", duration_seconds=12)
    app.config["TESTING"] = True
    return app, vid


def test_tvmaze_and_anilist_mapping(monkeypatch, tmp_path):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    monkeypatch.setattr("requests.get", lambda *a, **k: _Response({"id": 82, "name": "Example Show", "premiered": "2020-01-02", "genres": ["Drama"], "rating": {"average": 8.1}}))
    result = VideoScraperRegistry.details("tv_maze", 82)
    assert result.ok and result.meta["title"] == "Example Show" and result.meta["year"] == "2020"
    payload = {"data": {"Media": {
        "id": 1, "title": {"romaji": "Anime", "english": "Anime EN", "native": "アニメ"},
        "startDate": {"year": 2024, "month": 1, "day": 2}, "coverImage": {"large": "https://img"},
        "genres": ["Action"], "averageScore": 80, "description": "简介", "siteUrl": "https://anilist",
        "studios": {"nodes": [{"name": "Studio"}]}}}}
    monkeypatch.setattr("requests.post", lambda *a, **k: _Response(payload))
    result = VideoScraperRegistry.details("anilist", 1)
    assert result.ok and result.meta["title"] == "Anime EN" and result.meta["studio"] == "Studio"


def test_javdb_details_and_tmdb_missing_key(monkeypatch, tmp_path):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    class Html:
        status_code = 200
        encoding = ""
        text = '<meta property="og:title" content="ADN-476 示例标题"><meta property="og:image" content="https://img">'
        def raise_for_status(self): pass
    monkeypatch.setattr("requests.get", lambda *a, **k: Html())
    result = VideoScraperRegistry.details("javdb", "/v/abc123")
    assert result.ok and result.meta["original_title"] == "ADN-476" and result.meta["poster_url"] == "https://img"
    result = VideoScraperRegistry.search("tmdb_movie", "测试", Settings(str(tmp_path / "settings.json")))
    assert not result.ok and "API key" in result.error


def test_search_apply_preserves_title_until_confirmed(tmp_path, monkeypatch):
    app, vid = _app(tmp_path, monkeypatch)
    meta = {"provider": "tv_maze", "id": "82", "title": "候选标题", "year": "2020", "genres": ["Drama"]}
    monkeypatch.setattr(VideoScraperRegistry, "search", classmethod(lambda cls, provider, query, settings=None: FetchResult(ok=True, platform=provider, code=query, meta={"candidates": [meta]})))
    monkeypatch.setattr(VideoScraperRegistry, "details", classmethod(lambda cls, provider, ident, settings=None: FetchResult(ok=True, platform=provider, code=ident, meta=meta)))
    client = app.test_client()
    found = client.post(f"/api/video_scrape/{vid}", json={"action": "search", "provider": "tv_maze", "query": "Example"})
    assert found.get_json()["candidates"][0]["id"] == "82"
    applied = client.post(f"/api/video_scrape/{vid}", json={"action": "apply", "provider": "tv_maze", "id": "82", "apply_title": False})
    assert applied.get_json()["ok"] and applied.get_json()["title"] == "手写标题"
    row = app.config["VIDEO_DB"].get(vid)
    assert row["scrape_provider"] == "tv_maze" and row["scrape_id"] == "82"
    assert json.loads(row["scrape_json"])["title"] == "候选标题"
    assert client.post(f"/api/video_scrape/{vid}", json={"action": "apply", "provider": "tv_maze", "id": "82", "apply_title": True}).get_json()["title"] == "候选标题"
    assert client.get(f"/api/video_scrape/{vid}").get_json()["scrape"]["year"] == "2020"
    assert "视频资料与刮削" in client.get(f"/video/{vid}").get_data(as_text=True)


def test_scrape_backup_and_credentials_boundary(tmp_path, monkeypatch):
    app, vid = _app(tmp_path, monkeypatch)
    app.config["VIDEO_DB"].save_scrape(vid, "tv_maze", {"id": "82", "title": "候选标题", "year": "2020"})
    client = app.test_client()
    assert client.post("/settings", data={"tmdb_api_key": "fake-key"}).status_code == 302
    assert client.post("/api/export_full").get_json()["ok"]
    with zipfile.ZipFile(data_file("TGL全量导出.zip")) as z:
        payload = json.loads(z.read("TGL全量导出.json"))
    assert payload["videos"][0]["scrape_id"] == "82"
    assert "tmdb_api_key" not in payload["settings"]
    assert client.post("/api/export_full", data={"include_credentials": "1"}).get_json()["ok"]
    with zipfile.ZipFile(data_file("TGL全量导出.zip")) as z:
        payload = json.loads(z.read("TGL全量导出.json"))
    assert payload["settings"]["tmdb_api_key"] == "fake-key"
