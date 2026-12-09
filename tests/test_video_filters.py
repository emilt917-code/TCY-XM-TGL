"""P2 视频深度筛选、排序、智能文件夹与播放列表队列。"""
import pytest

from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(db_path=str(tmp_path / "db.sqlite"), settings_path=str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    return app


def _library(app, tmp_path):
    vdb = app.config["VIDEO_DB"]
    rows = [
        ("A", 3840, 2160, 300, 4, "2024", "剧情", "光线", "演员甲", "导演甲"),
        ("B", 1920, 1080, 4000, 5, "2023", "动作", "梦想", "演员乙", "导演乙"),
        ("C", 640, 360, 0, 0, "", "", "", "", ""),
        ("D", 0, 0, 0, 0, "", "", "", "", ""),
    ]
    ids = {}
    for title, width, height, duration, rating, year, genre, studio, actor, director in rows:
        path = tmp_path / f"{title}.mp4"
        path.write_bytes(b"fake")
        vid = vdb.upsert(VideoEntry(path=str(path), folder_name=path.name, title=title,
                                    size_bytes=4, file_mtime=1, duration_seconds=duration,
                                    width=width, height=height, video_codec="h264", probe_status="ok"))
        ids[title] = vid
        vdb.set(vid, rating=rating)
        if year:
            meta = {"id": title, "title": title, "year": year, "genres": [genre], "studio": studio,
                    "director": director if title == "A" else "",
                    "credits": [{"name": actor, "role": "角色"},
                                {"name": director, "job": "Director"}]}
            vdb.save_scrape(vid, "nfo", meta)
    vdb.add_bookmark(ids["B"], 3, "书签")
    return ids


def test_metadata_filters_sort_and_facets(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    ids = _library(app, tmp_path)
    vdb = app.config["VIDEO_DB"]
    titles = lambda rows: [row["title"] for row in rows]
    assert titles(vdb.list(filters={"genre": "剧情"})) == ["A"]
    assert titles(vdb.list(filters={"studio": "光线"})) == ["A"]
    assert titles(vdb.list(filters={"actor": "演员甲"})) == ["A"]
    assert titles(vdb.list(filters={"director": "导演乙"})) == ["B"]
    assert titles(vdb.list(filters={"director": "导演甲"})) == ["A"]
    assert titles(vdb.list(filters={"year_from": "2024"})) == ["A"]
    assert titles(vdb.list(filters={"year_to": "2022"})) == []
    assert titles(vdb.list(filters={"resolution": "4k"})) == ["A"]
    assert titles(vdb.list(filters={"resolution": "1080p"})) == ["B"]
    assert titles(vdb.list(filters={"resolution": "unknown"})) == ["D"]
    assert titles(vdb.list(filters={"duration": "lt10"})) == ["A"]
    assert titles(vdb.list(filters={"duration": "gt60"})) == ["B"]
    assert titles(vdb.list(filters={"duration": "unknown"})) == ["C", "D"]
    assert titles(vdb.list(filters={"bookmarked": "1"})) == ["B"]
    assert titles(vdb.list(filters={"rating_min": "4", "sort": "rating"})) == ["B", "A"]
    assert titles(vdb.list(sort="year")) == ["A", "B", "C", "D"]
    assert titles(vdb.list(filters={"provider": "nfo"})) == ["A", "B"]
    with pytest.raises(ValueError):
        vdb.list(filters={"year_from": "bad"})
    with pytest.raises(ValueError):
        vdb.list(filters={"resolution": "8k"})
    facets = vdb.metadata_facets()
    assert facets["genres"] == ["剧情", "动作"] or set(facets["genres"]) == {"剧情", "动作"}
    assert "演员甲" in facets["actors"] and "导演乙" in facets["directors"]
    assert set(facets["years"]) == {"2023", "2024"}


def test_smart_folder_and_playlist_keep_filters_and_order(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    ids = _library(app, tmp_path)
    vdb = app.config["VIDEO_DB"]
    c = app.test_client()
    smart_id = vdb.create_smart_folder("剧情高分", {"genre": "剧情", "year_from": "2024", "rating_min": "4", "sort": "year"})
    page = c.get(f"/videos?smart={smart_id}").get_data(as_text=True)
    assert ">A</a>" in page and ">B</a>" not in page and ">C</a>" not in page
    assert 'name="genre" list="video-genre-options" value="剧情"' in page
    playlist_id = vdb.create_playlist("人工顺序", [ids["A"], ids["B"], ids["C"]])
    filtered = vdb.playlist_items(playlist_id, {"rating_min": "4", "sort": "rating"})
    assert [row["title"] for row in filtered] == ["A", "B"]
    page = c.get(f"/videos?playlist={playlist_id}&rating_min=4&sort=rating").get_data(as_text=True)
    assert page.index(">A</a>") < page.index(">B</a>") and ">C</a>" not in page
    assert "rating_min=4" in page and "sort=rating" in page
    with pytest.raises(ValueError):
        vdb.list(filters={"rating_min": "9"})


def test_subtitle_presence_filter_smart_playlist_and_queue(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    ids = _library(app, tmp_path)
    vdb = app.config["VIDEO_DB"]
    subtitle = tmp_path / "A.chs.srt"
    subtitle.write_text("1\n00:00:01,000 --> 00:00:02,000\n字幕\n")
    before = subtitle.read_bytes()
    for vid in ids.values():
        vdb.refresh_subtitles(vid)
    assert [row["title"] for row in vdb.list(filters={"subtitles": "1"})] == ["A"]
    assert [row["title"] for row in vdb.list(filters={"subtitles": "0"})] == ["B", "C", "D"]
    with pytest.raises(ValueError, match="字幕筛选无效"):
        vdb.list(filters={"subtitles": "unknown"})
    smart_id = vdb.create_smart_folder("有字幕", {"subtitles": "1"})
    playlist_id = vdb.create_playlist("字幕顺序", [ids["B"], ids["A"], ids["C"]])
    assert [row["title"] for row in vdb.playlist_items(playlist_id, {"subtitles": "0"})] == ["B", "C"]
    c = app.test_client()
    page = c.get(f"/videos?smart={smart_id}").get_data(as_text=True)
    assert ">A</a>" in page and ">B</a>" not in page
    assert 'name="subtitles" title=' in page
    assert '<option value="1" selected>有外挂字幕</option>' in page
    assert "播放当前结果（1）" in page and "subtitles=1" in page
    assert subtitle.read_bytes() == before


def test_advanced_filter_full_queue_survives_pagination(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    _library(app, tmp_path)
    app.config["SETTINGS"].update(page_size=1)
    c = app.test_client()
    page = c.get("/videos?rating_min=4&sort=rating&page=1").get_data(as_text=True)
    assert "播放当前结果（2）" in page and "第 1 / 2 页" in page
    assert "rating_min=4" in page and "sort=rating" in page
