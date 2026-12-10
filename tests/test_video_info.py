import json

from tgl.core.video_details import similar_videos
from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    return app


def _add(app, path, title, **fields):
    path.write_bytes(title.encode())
    vid = app.config["VIDEO_DB"].upsert(VideoEntry(path=str(path), folder_name=path.name, title=title,
                                                  size_bytes=path.stat().st_size, file_mtime=path.stat().st_mtime))
    app.config["VIDEO_DB"].set(vid, **fields)
    return vid


def _meta(title, **extra):
    return {"id": title, "title": title, "year": "2025", "genres": ["剧情"], "studio": "本地工作室",
            "director": "导演甲", "credits": [{"name": "演员甲", "role": "角色甲"}, {"name": "导演甲", "job": "Director"}],
            "overview": "只读本地简介", **extra}


def test_info_page_separates_metadata_player_and_local_recommendations(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    first = _add(app, tmp_path / "a.mp4", "A 标题", duration_seconds=6000, play_seconds=3000,
                 play_count=2, series_title_manual="同系列")
    second = _add(app, tmp_path / "b.mp4", "B 标题", series_title_manual="同系列")
    third = _add(app, tmp_path / "c.mp4", "C 标题")
    _add(app, tmp_path / "same-title.mp4", "A 标题")
    for vid, title in ((first, "A 标题"), (second, "B 标题"), (third, "C 标题")):
        vdb.save_scrape(vid, "nfo", _meta(title))
    before = (tmp_path / "a.mp4").read_bytes()
    client = app.test_client()
    page = client.get(f"/video/{first}/info?actor=演员甲&page=2")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert 'id="video-info-title"' in html and "继续播放" in html and "剩余 50 分钟" in html
    assert 'aria-valuenow="50.0"' in html and "已观看 50 分钟 · 2 次" in html
    assert "只读本地简介" in html and "演员甲" in html and "角色甲" in html
    assert 'href="/videos?actor=%E6%BC%94%E5%91%98%E7%94%B2"' in html
    assert 'href="/videos?director=%E5%AF%BC%E6%BC%94%E7%94%B2"' in html
    assert f'href="/video/{second}/info"' in html and f'href="/video/{third}/info"' in html
    assert html.index(f'href="/video/{second}/info"') < html.index(f'href="/video/{third}/info"')
    assert "同系列" in html and "不调用外部 AI" in html
    assert 'id="main-video"' not in html and 'id="scrape-query"' not in html
    assert f'href="/video/{first}?library=0&amp;actor=%E6%BC%94%E5%91%98%E7%94%B2&amp;page=2"' in html
    assert 'href="/videos?library=0&amp;actor=%E6%BC%94%E5%91%98%E7%94%B2&amp;page=2"' in html
    assert (tmp_path / "a.mp4").read_bytes() == before
    player = client.get(f"/video/{first}").get_data(as_text=True)
    assert f'href="/video/{first}/info?library=0"' in player and 'id="main-video"' in player
    wall = client.get("/videos").get_data(as_text=True)
    assert f'href="/video/{first}/info?library=0"' in wall
    assert client.post(f"/api/video_favorite/{first}", json={"favorite": True}).get_json()["favorite"] == 1
    assert 'aria-pressed="true"' in client.get(f"/video/{first}/info").get_data(as_text=True)


def test_info_progress_boundaries_and_malformed_metadata(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    watched = _add(app, tmp_path / "watched.mp4", "已看", duration_seconds=100, play_seconds=9999)
    html = app.test_client().get(f"/video/{watched}/info").get_data(as_text=True)
    assert "重新播放" in html and "已看完" in html and 'aria-valuenow="100.0"' in html
    unknown = _add(app, tmp_path / "unknown.mp4", "未知", duration_seconds=0, play_seconds=3)
    vdb.conn.execute("UPDATE videos SET scrape_json=? WHERE id=?", ("not-json", unknown))
    vdb.conn.commit()
    response = app.test_client().get(f"/video/{unknown}/info")
    assert response.status_code == 200 and "时长未知" in response.get_data(as_text=True)
    assert app.test_client().get("/video/99999/info").status_code == 302


def test_similarity_does_not_guess_from_title_or_invalid_shapes():
    source = {"id": 1, "title": "相同标题", "status": "active", "scrape_json": json.dumps(_meta("源"))}
    title_only = {"id": 2, "title": "相同标题", "status": "active", "scrape_json": "{}"}
    invalid = {"id": 3, "title": "坏资料", "status": "active",
               "scrape_json": json.dumps({"credits": "not-a-list", "genres": "not-a-list"})}
    missing = {"id": 4, "title": "缺失", "status": "missing", "scrape_json": source["scrape_json"]}
    assert similar_videos(source, [title_only, invalid, missing]) == []
    assert similar_videos({}, []) == []
