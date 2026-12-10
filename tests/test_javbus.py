from unittest.mock import patch

from tgl.core.fetchers import FetchResult
from tgl.core.video_scrapers import JavBusScraper, VideoScraperRegistry, extract_unique_jav_code
from tgl.web.app import create_app


DETAIL = '''<div class="container"><h3>ADN-476 示例标题</h3>
<span class="header">識別碼:</span> ADN-476<br><span class="header">發行日期:</span> 2023-06-30
<span class="header">導演:</span> 示例导演<br><span class="header">製作商:</span> 示例工作室
<a class="bigImage" href="/pics/cover/example.jpg"><img src="/pics/cover/example.jpg"></a>
<span class="genre">剧情</span><div class="star-name">示例演员</div></div>'''
SEARCH = '''<a class="movie-box" href="https://www.javbus.com/ADN-476"><div class="photo-frame">
<img src="/pics/thumb/example.jpg" title="ADN-476 示例标题"></div><date>ADN-476</date><date>2023-06-30</date></a>'''


def test_javbus_title_extracts_only_unique_code():
    assert extract_unique_jav_code("[字幕组] HUNTB-202 原始标题.mp4") == "HUNTB-202"
    assert extract_unique_jav_code("ADN-476 / ABC-123") == ""
    assert extract_unique_jav_code("只有日文原标题") == ""
    scraper = JavBusScraper()
    urls = []
    with patch.object(scraper, "_request", side_effect=lambda url: urls.append(url) or SEARCH):
        assert scraper.search("HUNTB-202 附加文本").ok
    assert urls == ["https://www.javbus.com/search/HUNTB-202&type=1"]


def test_javbus_current_structure_and_age_gate():
    scraper = JavBusScraper()
    candidates = scraper.parse_search_html("ADN-476", SEARCH).meta["candidates"]
    assert candidates[0]["original_title"] == "ADN-476"
    assert candidates[0]["poster_url"] == "https://www.javbus.com/pics/thumb/example.jpg"
    meta = scraper.import_detail_html("ADN-476", DETAIL)
    assert meta["title"] == "示例标题" and meta["year"] == "2023"
    assert meta["studio"] == "示例工作室" and meta["director"] == "示例导演"
    assert meta["genres"] == ["剧情"]
    assert meta["credits"] == [{"name": "示例演员", "role": "", "job": "", "thumb_url": ""}]
    assert meta["poster_url"] == "https://www.javbus.com/pics/cover/example.jpg"
    for html in ('<title>Age Verification JavBus</title>', '<a href="/doc/driver-verify">verify</a>'):
        try:
            scraper.import_detail_html("ADN-476", html)
            assert False, "年龄确认页不得当作详情"
        except ValueError as e:
            assert "年龄确认" in str(e)


def test_javbus_auto_binds_first_and_html_import(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    from tgl.core.video_scanner import VideoEntry
    path = tmp_path / "clip.mp4"; path.write_bytes(b"video")
    vid = app.config["VIDEO_DB"].upsert(VideoEntry(path=str(path), folder_name=path.name, title="原始标题", size_bytes=5, file_mtime=1))
    meta = JavBusScraper().import_detail_html("ADN-476", DETAIL)
    candidate = JavBusScraper().parse_search_html("ADN-476", SEARCH).meta["candidates"][0]
    with patch.object(VideoScraperRegistry, "search", classmethod(lambda cls, provider, query, settings=None: FetchResult(ok=True, platform=provider, code=query, meta={"candidates": [candidate]}))), \
         patch.object(VideoScraperRegistry, "details", classmethod(lambda cls, provider, ident, settings=None: FetchResult(ok=True, platform=provider, code=ident, meta=meta))), \
         patch("tgl.web.app.download_video_poster", return_value=("empty", "无图", "")):
        result = app.test_client().post(f"/api/video_scrape/{vid}", json={"action": "search", "provider": "javbus", "query": "ADN-476"}).get_json()
        assert result["auto_applied"] and result["ok"]
        assert app.config["VIDEO_DB"].get(vid)["scrape_provider"] == "javbus"
        result = app.test_client().post(f"/api/video_scrape/{vid}", json={"action": "import_html", "provider": "javbus", "kind": "detail", "id": "ADN-476", "html": DETAIL}).get_json()
        assert result["ok"] and result["scrape"]["title"] == "示例标题"
