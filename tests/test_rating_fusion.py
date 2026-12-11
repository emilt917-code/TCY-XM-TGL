"""V04 评分融合与源合并测试（TCY 2026-12-11 拍板方案）。

覆盖：JavDB 评分解析 / auto 聚合搜索与详情分发 / 评分补全静默失败 /
schema 迁移与 save_scrape 清写 / IMDb 数据集查询 / TMDB imdb_id 透传 /
存量 JAV 库默认源迁移 auto_jav / 站点评分排序（归一化）。
"""
import gzip
from unittest.mock import patch

from tgl.core.fetchers import FetchResult
from tgl.core.imdb_ratings import lookup_many
from tgl.core.video_batch_scrape import VideoBatchScrapeRunner
from tgl.core.video_scanner import VideoEntry
from tgl.core.video_scrapers import AutoJavScraper, JavDbScraper, VideoScraperRegistry
from tgl.web.app import create_app


def candidate(code="ADN-476", title="示例标题", provider="javbus"):
    return {"provider": provider, "id": code if provider == "javbus" else "/v/RdxgNg",
            "original_title": code, "title": title, "source_url": "", "rating": None}


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    for index, title in enumerate(("ADN-476", "Unknown title"), 1):
        path = tmp_path / f"{index}.mp4"; path.write_bytes(b"v")
        app.config["VIDEO_DB"].upsert(VideoEntry(path=str(path), folder_name=path.name, title=title, size_bytes=5, file_mtime=1))
    return app


def test_javdb_rating_parse_traditional_and_missing():
    html = '<span class="score-stars"><i class="icon-star"></i></span>&nbsp;4.18分, 由507人評價</span>'
    assert JavDbScraper._parse_rating(html) == {"rating_value": 4.18, "rating_scale": 5.0, "rating_votes": 507, "rating_source": "javdb"}
    # 简体兼容 + 逗号千分位
    simplified = '8.32分, 由1,024人评价'
    parsed = JavDbScraper._parse_rating(simplified)
    assert parsed["rating_votes"] == 1024 and parsed["rating_value"] == 8.32
    assert JavDbScraper._parse_rating("<p>没有评分的面板</p>") == {}


def test_javdb_import_detail_html_carries_rating():
    scraper = JavDbScraper()
    raw = ('<meta property="og:title" content="示例标题 ADN-476">'
           '<meta property="og:image" content="https://img/x.jpg">'
           '<span class="score-stars"></span>&nbsp;4.18分, 由507人評價</span>'
           '<div class="panel-block"><strong>日期:</strong> 2026-01-02</div>')
    meta = scraper.import_detail_html("/v/RdxgNg", raw)
    assert meta["rating_value"] == 4.18 and meta["rating_source"] == "javdb" and meta["rating_votes"] == 507


def test_auto_search_merges_and_dedupes(tmp_path):
    auto = AutoJavScraper(None)

    class Stub:
        def __init__(self, result): self.result = result
        def fetch_with_retry(self, code, **kw): return self.result

    auto._javbus = Stub(FetchResult(ok=True, platform="javbus", code="ADN-476",
                                    meta={"candidates": [candidate("ADN-476", "主源标题", "javbus"),
                                                         candidate("ADN-999", "主源独有", "javbus")]}))
    auto._javdb = Stub(FetchResult(ok=True, platform="javdb", code="ADN-476",
                                   meta={"candidates": [candidate("ADN-476", "同番号不重复", "javdb"),
                                                        candidate("ADN-555", "DB独有", "javdb")]}))
    r = auto.search("ADN-476")
    codes = [c["original_title"] for c in r.meta["candidates"]]
    assert codes[0] == "ADN-476" and "ADN-999" in codes and "ADN-555" in codes
    assert codes.count("ADN-476") == 1, "同番号去重，JavBus 优先保留"


def test_auto_details_routes_by_ident_shape(tmp_path):
    auto = AutoJavScraper(None)
    seen = []

    class Stub:
        def __init__(self, tag): self.tag = tag
        def fetch_with_retry(self, ident, **kw):
            seen.append((self.tag, ident))
            return FetchResult(ok=True, platform=self.tag, code=ident, meta=candidate(ident, provider=self.tag))

    auto._javbus = Stub("javbus"); auto._javdb = Stub("javdb")
    auto.details("ADN-476"); auto.details("/v/RdxgNg")
    assert seen == [("javbus", "ADN-476"), ("javdb", "/v/RdxgNg")]


def test_rating_completion_silent_on_failure(tmp_path):
    auto = AutoJavScraper(None)

    class Boom:
        def fetch_with_retry(self, code, **kw): raise ValueError("JavDB 已熔断")

    auto._javdb = Boom()
    meta = auto.rating_completion("ADN-476", candidate())
    assert meta.get("rating_value") is None, "熔断/失败时静默留空，不阻塞绑定"

    class Ok:
        def fetch_with_retry(self, code, **kw):
            if kw.get("detail"):
                return FetchResult(ok=True, platform="javdb", code=code, meta={
                    "provider": "javdb", "id": "/v/abc", "title": "示例标题", "original_title": "ADN-476",
                    "rating_value": 4.18, "rating_scale": 5.0, "rating_votes": 507, "rating_source": "javdb"})
            return FetchResult(ok=True, platform="javdb", code=code, meta={"candidates": [candidate("ADN-476", "示例标题", "javdb")]})

    auto._javdb = Ok()
    meta = auto.rating_completion("ADN-476", candidate())
    assert meta["rating_value"] == 4.18 and meta["rating_source"] == "javdb" and meta["rating_scale"] == 5.0


def test_schema_and_save_scrape_rating_lifecycle(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    cols = {r["name"] for r in vdb.conn.execute("PRAGMA table_info(videos)")}
    assert {"scrape_rating", "scrape_rating_scale", "scrape_rating_votes", "scrape_rating_source"} <= cols
    meta = {**candidate(), "rating_value": 4.18, "rating_scale": 5.0, "rating_votes": 507, "rating_source": "javdb"}
    vdb.save_scrape(1, "javdb", meta)
    row = vdb.get(1)
    assert row["scrape_rating"] == 4.18 and row["scrape_rating_source"] == "javdb" and row["scrape_rating_votes"] == 507
    # 换候选重绑：无评分键 → 清空（新候选评分未知，不残留旧值）
    vdb.save_scrape(1, "javbus", candidate())
    row = vdb.get(1)
    assert row["scrape_rating"] is None and row["scrape_rating_source"] == ""


def test_scrape_rating_sort_normalizes_javdb_to_ten(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    vdb.save_scrape(1, "javdb", {**candidate(), "rating_value": 4.5, "rating_scale": 5.0, "rating_votes": 100, "rating_source": "javdb"})
    vdb.save_scrape(2, "tmdb_movie", {**candidate("TT-1", "电影", "tmdb_movie"), "rating_value": 8.8, "rating_scale": 10.0, "rating_votes": 9000, "rating_source": "imdb"})
    ordered = [v["id"] for v in vdb.list(sort="scrape_rating")]
    assert ordered == [1, 2], "JavDB 4.5×2=9.0 应排在 IMDb 8.8 之前（归一化 10 分制）"
    # 未评分视频沉底
    path = tmp_path / "3.mp4"; path.write_bytes(b"v")
    vdb.upsert(VideoEntry(path=str(path), folder_name=path.name, title="No rating", size_bytes=5, file_mtime=1))
    assert [v["id"] for v in vdb.list(sort="scrape_rating")][-1] == 3


def test_existing_jav_library_default_migrates_to_auto(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    lib = app.config["VIDEO_DB"].library(1)
    assert lib["default_provider"] == "auto_jav", "存量 javbus 默认源应迁移为 auto_jav"


def test_imdb_lookup_many_small_dataset(tmp_path):
    dest = tmp_path / "imdb_title.ratings.tsv.gz"
    rows = ["tconst\taverageRating\tnumVotes", "tt0386676\t9.0\t861893", "tt9999999\t5.5\t10"]
    with gzip.open(dest, "wt", encoding="utf-8") as f:
        f.write("\n".join(rows) + "\n")
    found = lookup_many(str(dest), ["tt0386676", "tt0000000"])
    assert found["tt0386676"] == (9.0, 861893) and "tt0000000" not in found
    assert lookup_many(str(dest), []) == {}


def test_batch_runner_accepts_auto_jav(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    runner = VideoBatchScrapeRunner(app.config["VIDEO_DB"], app.config["SETTINGS"], lambda n: str(tmp_path / "tool" / n))
    with patch.object(VideoScraperRegistry, "search", classmethod(lambda cls, provider, query, settings=None: FetchResult(ok=True, platform=provider, code=query, meta={"candidates": [candidate(provider=provider)]}))):
        assert runner.start("auto_jav", [1])


def test_tmdb_bind_writes_imdb_rating_via_dataset(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    client = app.test_client()
    vdb = app.config["VIDEO_DB"]
    runner = app.config["VIDEO_BATCH_SCRAPER"]
    # 预置最新数据集（lookup_many 7 天内不重新下载）
    dest = tmp_path / "tool" / "imdb_title.ratings.tsv.gz"
    with gzip.open(dest, "wt", encoding="utf-8") as f:
        f.write("tconst\taverageRating\tnumVotes\ntt0386676\t9.0\t861893\n")
    tmdb_meta = {**candidate("12345", "示例电影", "tmdb_movie"), "id": "12345", "imdb_id": "tt0386676", "rating": 8.6}
    with patch.object(VideoScraperRegistry, "search", classmethod(lambda cls, provider, query, settings=None: FetchResult(ok=True, platform=provider, code=query, meta={"candidates": [tmdb_meta]}))), \
         patch.object(VideoScraperRegistry, "details", classmethod(lambda cls, provider, ident, settings=None: FetchResult(ok=True, platform=provider, code=ident, meta=tmdb_meta))):
        assert runner.start("tmdb_movie", [1])
        runner._thread.join(3)
        result = client.post("/api/video_batch_scrape/apply", json={"video_ids": [1]}).get_json()
    assert result["ok"]
    row = vdb.get(1)
    assert row["scrape_rating"] == 9.0 and row["scrape_rating_source"] == "imdb" and row["scrape_rating_votes"] == 861893
