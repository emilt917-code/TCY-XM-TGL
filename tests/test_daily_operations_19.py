"""2026-12-11 日常操作反馈：分区、评分、人物、导航与设置分区回归。"""
import json
import sys
from unittest.mock import patch

from tgl.core.settings import Settings
from tgl.core.video_scrapers import JavBusScraper
from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    return app


def _video(app, path, title, library=0):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(title.encode())
    return app.config["VIDEO_DB"].upsert(VideoEntry(
        path=str(path), folder_name=path.name, title=title,
        size_bytes=path.stat().st_size, file_mtime=1), library_id=library)


def test_cross_partition_folder_links_keep_scope_and_return_real_videos(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    jav_root, movie_root = tmp_path / "jav", tmp_path / "movies"
    jav = _video(app, jav_root / "code" / "a.mp4", "JAV 甲", 1)
    movie = _video(app, movie_root / "drama" / "b.mp4", "电影乙", 2)
    vdb.save_library({"name": "JAV", "roots": [str(jav_root)], "default_provider": "javbus"}, 1)
    vdb.save_library({"name": "电影", "roots": [str(movie_root)], "default_provider": "tmdb_movie"}, 2)
    client = app.test_client()
    html = client.get("/videos?library=all").get_data(as_text=True)
    assert "library=all&amp;folder=" in html
    assert "当前分区全部视频" in html
    # 从跨分区目录进入不能丢 library=all 后被默认拉回 JAV。
    movie_page = client.get("/videos?library=all&folder=1%3Adrama&recursive=1").get_data(as_text=True)
    assert "电影乙" in movie_page and "JAV 甲" not in movie_page
    jav_page = client.get("/videos?library=all&folder=0%3Acode&recursive=1").get_data(as_text=True)
    assert "JAV 甲" in jav_page and "电影乙" not in jav_page
    assert jav != movie


def test_video_rating_api_and_reusable_widget(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vid = _video(app, tmp_path / "a.mp4", "A")
    client = app.test_client()
    assert client.post(f"/api/video_rating/{vid}", json={"rating": 4}).get_json()["rating"] == 4
    assert client.post(f"/api/video_rating/{vid}", json={"rating": 0}).get_json()["rating"] == 0
    for value in (-1, 6, "bad", None):
        assert client.post(f"/api/video_rating/{vid}", json={"rating": value}).status_code == 400
    assert client.post("/api/video_rating/9999", json={"rating": 3}).status_code == 404
    html = client.get(f"/video/{vid}/info").get_data(as_text=True)
    assert "data-rating-root" in html and 'data-icon="ph:star' in html
    assert "再次点击清除评分" in html


def test_people_shapes_photos_and_director_filter_do_not_500(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    first = _video(app, tmp_path / "a.mp4", "A")
    second = _video(app, tmp_path / "b.mp4", "B")
    vdb = app.config["VIDEO_DB"]
    vdb.save_scrape(first, "tmdb_movie", {
        "id": "1", "title": "A", "director": "导演甲",
        "credits": [{"name": "演员甲", "thumb_url": "https://image.tmdb.org/t/p/w185/a.jpg"},
                    {"name": "导演甲", "job": "Director", "thumb_url": "file:///etc/passwd"},
                    {"name": "坏协议", "thumb_url": "javascript:alert(1)"}, "字符串演员", 42]})
    vdb.save_scrape(second, "nfo", {"id": "2", "title": "B", "credits": [{"name": "演员甲"}]})
    client = app.test_client()
    response = client.get(f"/video/{first}/info")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "https://image.tmdb.org/t/p/w185/a.jpg" in html
    assert "file:///etc/passwd" not in html and "javascript:alert" not in html
    assert "字符串演员" in html and "导演甲" in html
    filtered = client.get("/videos?actor=演员甲")
    assert filtered.status_code == 200 and "A" in filtered.get_data(as_text=True)


def test_javbus_actor_photo_parsing_preserves_structured_people():
    raw = '''<h3>ABC-123 标题</h3><span class="header">識別碼:</span> ABC-123
    <a class="bigImage" href="/cover.jpg"></a>
    <div class="avatar-box"><div class="photo-frame"><img src="/actors/a.jpg"></div><div class="star-name"><a>演员甲</a></div></div>
    <div class="avatar-box"><div class="photo-frame"><img src="/actors/b.jpg"></div><div class="star-name"><a>演员乙</a></div></div>'''
    meta = JavBusScraper().import_detail_html("ABC-123", raw)
    assert meta["credits"] == [{"name": "演员甲", "role": "", "job": "", "thumb_url": "https://www.javbus.com/actors/a.jpg"},
                              {"name": "演员乙", "role": "", "job": "", "thumb_url": "https://www.javbus.com/actors/b.jpg"}]


def test_open_video_folder_and_player_navigation(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vid = _video(app, tmp_path / "folder" / "a.mp4", "A")
    client = app.test_client()
    with patch("subprocess.Popen") as popen:
        response = client.post(f"/api/video_open_folder/{vid}")
        assert response.status_code == 200
        popen.assert_called_once()
        command = popen.call_args.args[0]
        if sys.platform == "win32":
            assert command.startswith('explorer.exe /select,')
        else:
            assert command[:2] == ["open", "-R"]  # macOS Finder 直接选中文件
    (tmp_path / "folder" / "a.mp4").unlink()
    assert client.post(f"/api/video_open_folder/{vid}").status_code == 400
    player = client.get(f"/video/{vid}").get_data(as_text=True)
    assert "返回视频信息" in player and "返回视频库</a>" not in player
    assert 'id="main-video"' in player and "allowAutoPlayback" in player
    assert "location.hash !== '#video-scraper'" in player
    assert 'id="main-video" src="/media/video/%s"' % vid in player
    # 资料设置模式由 JS 控制不自动播放；普通入口仍调用既有自动播放链。
    assert "if (autoPlayAttempted || mpvActive || !allowAutoPlayback) return;" in player
    assert "?? ascending[0]" in player and "?? ascending[ascending.length - 1]" in player


def test_settings_sections_volume_and_legacy_roots_are_preserved(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    app.config["SETTINGS"].update(video_scan_roots=[str(tmp_path / "old-videos")])
    client = app.test_client()
    html = client.get("/settings").get_data(as_text=True)
    assert html.index('id="settings-game"') < html.index('id="settings-game-operations"') < html.index('id="settings-video"') < html.index('id="settings-image"') < html.index('id="settings-global"')
    assert 'id="settings-preview-volume" name="video_preview_volume"' in html
    assert 'id="preview-volume-number"' not in html
    assert 'name="video_scan_roots"' not in html and "旧版兼容根目录" in html
    response = client.post("/settings", data={"scan_roots": "", "steam_client_roots": "", "page_size": "2",
                                               "video_preview_volume": "37", "video_seek_short": "2",
                                               "video_seek_medium": "5", "video_seek_long": "10"})
    assert response.status_code == 302
    saved = Settings(str(tmp_path / "settings.json"))
    assert saved.get("video_preview_volume") == 37 and saved.get("page_size") == 2
    assert saved.get("video_scan_roots") == [str(tmp_path / "old-videos")]


def test_actor_filter_survives_malformed_and_null_legacy_metadata(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    valid = _video(app, tmp_path / "valid.mp4", "正常演员作品")
    broken = _video(app, tmp_path / "broken.mp4", "损坏旧资料")
    nulls = _video(app, tmp_path / "nulls.mp4", "空字段旧资料")
    vdb = app.config["VIDEO_DB"]
    vdb.save_scrape(valid, "nfo", {"id": "ok", "title": "正常演员作品", "credits": [{"name": "演员甲"}]})
    for vid, raw in ((broken, "not-json"), (nulls, '{"genres":null,"credits":null}')):
        vdb.conn.execute("UPDATE videos SET scrape_json=? WHERE id=?", (raw, vid))
    vdb.conn.commit()
    response = app.test_client().get("/videos?actor=演员甲")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "正常演员作品" in html and "损坏旧资料" not in html and "空字段旧资料" not in html
    assert app.test_client().get("/videos?genre=剧情&sort=year").status_code == 200


def test_video_pagers_have_two_jump_inputs_and_shared_select_all(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    for index in range(3):
        _video(app, tmp_path / f"{index}.mp4", f"标题{index}")
    app.config["SETTINGS"].update(page_size=2)
    html = app.test_client().get("/videos").get_data(as_text=True)
    assert html.count('class="jump-input"') == 2
    assert html.index('id="video-batch-select-all"') < html.index('class="video-grid"')
    assert 'id="video-batch-select-all"' in html
    assert ">选</label>" not in html
    assert "video-card-meta" in html and "video-thumb-wrap" in html
