"""同系列批量刮削：查询规范化、高置信复用与混合目录隔离。"""
from unittest.mock import patch

from tgl.core.fetchers import FetchResult
from tgl.core.video_query import normalize_media_title
from tgl.core.video_scrapers import VideoScraperRegistry
from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app


def test_media_title_normalization_keeps_movie_year_and_uses_parent_for_episode_only():
    assert normalize_media_title("The.Office.S01E02.1080p.WEB-DL.x264.mp4", "tv_maze") == "The Office"
    assert normalize_media_title("The.Matrix.1999.1080p.mp4", "tmdb_movie") == "The Matrix 1999"
    assert normalize_media_title("S01E03.mkv", "tv_maze", "/library/The Office") == "The Office"
    assert normalize_media_title("地球脉动.S01E01.4K.mp4", "tv_maze") == "地球脉动"


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    return app


def _add(app, path, title):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"video")
    return app.config["VIDEO_DB"].upsert(VideoEntry(
        path=str(path), folder_name=path.name, title=title,
        size_bytes=5, file_mtime=1))


def test_batch_reuses_only_same_series_and_normalizes_each_mixed_title(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    root = tmp_path / "mixed"
    first = _add(app, root / "The.Office.S01E01.1080p.mp4", "The.Office.S01E01.1080p")
    second = _add(app, root / "The.Office.S01E02.1080p.mp4", "The.Office.S01E02.1080p")
    matrix = _add(app, root / "The.Matrix.1999.1080p.mp4", "The.Matrix.1999.1080p")
    documentary = _add(app, root / "Planet.Earth.S01E01.4K.mp4", "Planet.Earth.S01E01.4K")
    calls = []

    def search(cls, provider, query, settings=None):
        calls.append(query)
        titles = {"The Office": (526, "The Office"), "The Matrix 1999": (603, "The Matrix"),
                  "Planet Earth": (2492, "Planet Earth")}
        ident, title = titles[query]
        return FetchResult(ok=True, platform=provider, code=query,
                           meta={"candidates": [{"provider": provider, "id": str(ident), "title": title}]})

    runner = app.config["VIDEO_BATCH_SCRAPER"]
    with patch.object(VideoScraperRegistry, "search", classmethod(search)):
        assert runner.start("tv_maze", [first, second, matrix, documentary])
        runner._thread.join(3)
    assert calls == ["The Office", "The Matrix 1999", "Planet Earth"]
    items = runner.status()["items"]
    assert items[0]["state"] == items[1]["state"] == "ready"
    assert items[1]["reason"] == "同系列高置信候选复用"
    assert items[0]["candidates"][0]["id"] == items[1]["candidates"][0]["id"] == "526"
    assert items[2]["candidates"][0]["id"] == "603"
    assert items[3]["candidates"][0]["id"] == "2492"
    assert items[0]["confidence"] >= 95 and items[1]["confidence"] >= 95
    assert items[2]["state"] == "review"  # 年份保留，标题部分匹配仍需人工确认，不能硬报成功
    assert items[3]["confidence"] >= 95


def test_existing_bound_series_skips_duplicate_search_without_cross_title_reuse(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    root = tmp_path / "mixed"
    first = _add(app, root / "The.Office.S01E01.mp4", "The.Office.S01E01")
    second = _add(app, root / "The.Office.S01E02.mp4", "The.Office.S01E02")
    matrix = _add(app, root / "The.Matrix.1999.mp4", "The.Matrix.1999")
    app.config["VIDEO_DB"].save_scrape(first, "tv_maze", {"provider": "tv_maze", "id": "526", "title": "The Office"})
    runner = app.config["VIDEO_BATCH_SCRAPER"]
    with patch.object(VideoScraperRegistry, "search", classmethod(lambda cls, *args, **kwargs: (_ for _ in ()).throw(AssertionError("已绑定系列不应重复搜索")))):
        assert runner.start("tv_maze", [second])
        runner._thread.join(3)
    item = runner.status()["items"][0]
    assert item["state"] == "ready" and item["reason"] == "同系列已绑定资料复用"
    assert item["candidates"][0]["id"] == "526"

    # 同目录不同作品不能因为已绑定 The Office 而误用同一候选。
    calls = []
    def matrix_search(cls, provider, query, settings=None):
        calls.append(query)
        return FetchResult(ok=True, platform=provider, code=query,
                           meta={"candidates": [{"provider": provider, "id": "603", "title": "The Matrix"}]})
    with patch.object(VideoScraperRegistry, "search", classmethod(matrix_search)):
        assert runner.start("tv_maze", [matrix])
        runner._thread.join(3)
    assert calls == ["The Matrix 1999"]
    assert runner.status()["items"][0]["candidates"][0]["id"] == "603"
