"""M01/M08/M09/M12：Steam 截图、文件导入、快捷键与播放列表。"""
import io
import json
import zipfile

import pytest

from tgl.core import covers
from tgl.core.db import GameDB
from tgl.core.paths import data_file
from tgl.core.shortcuts import normalize_shortcut, shortcut_from_event, validated_shortcuts
from tgl.core.steam_screenshots import auto_screenshot_dir, screenshot_dirs
from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(db_path=str(tmp_path / "db.sqlite"), settings_path=str(tmp_path / "st.json"))
    app.config["TESTING"] = True
    return app


def _shot(root, user, appid="1174180"):
    path = root / "userdata" / user / "760" / "remote" / appid / "screenshots"
    path.mkdir(parents=True)
    (path / "shot.jpg").write_bytes(b"jpg")
    return str(path)


def test_steam_official_screenshot_unique_and_multi_account(tmp_path):
    root = tmp_path / "Steam"
    expected = _shot(root, "10001")
    assert screenshot_dirs("1174180", [str(root)]) == [expected]
    assert auto_screenshot_dir("1174180", [str(root)]) == expected
    assert auto_screenshot_dir("not-an-appid", [str(root)]) == ""
    _shot(root, "10002")
    assert len(screenshot_dirs("1174180", [str(root)])) == 2
    assert auto_screenshot_dir("1174180", [str(root)]) == ""
    assert auto_screenshot_dir("1174180", [str(root / "steamapps" / "common")]) == ""


def test_screenshot_binding_preserves_manual_image_source(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    db = app.config["DB"]
    gid = db.create_manual_game("Steam 游戏")
    game_dir = tmp_path / "game"
    game_dir.mkdir()
    db._set(gid, path=str(game_dir), codes=json.dumps({"steam": ["1174180"], "dlsite": [], "pro": []}))
    root = tmp_path / "Steam"
    screenshot = _shot(root, "10001")
    app.config["SETTINGS"].update(steam_client_roots=[str(root)])
    assert db.bind_steam_screenshot(str(game_dir), ["1174180"], [str(root)])
    assert db.get_game(gid)["screenshot_dir"] == screenshot
    seen = []
    monkeypatch.setattr(covers, "list_images", lambda path, subdirs=False: seen.append(path) or [])
    assert app.test_client().get(f"/game/{gid}").status_code == 200
    assert seen[-1] == screenshot
    manual = tmp_path / "manual"
    manual.mkdir()
    db.set_image_dir_manual(gid, str(manual))
    assert app.test_client().get(f"/game/{gid}").status_code == 200
    assert seen[-1] == str(manual)


def test_shortcut_validation_conflicts_persist_and_export(tmp_path, monkeypatch):
    assert normalize_shortcut("Shift+Ctrl+PageDown") == "Ctrl+Shift+PageDown"
    assert shortcut_from_event({"code": "PageUp", "shiftKey": True}) == "Shift+PageUp"
    with pytest.raises(ValueError, match="冲突"):
        validated_shortcuts({"play_pause": "KeyM"})
    with pytest.raises(ValueError):
        normalize_shortcut("Ctrl+NotAKey")
    app = _app(tmp_path, monkeypatch)
    c = app.test_client()
    assert c.post("/api/media_shortcuts", json={"play_pause": "Ctrl+Shift+KeyP"}).get_json()["ok"]
    assert c.post("/api/media_shortcuts", json={"play_pause": "KeyM"}).status_code == 400
    settings = app.config["SETTINGS"]
    assert settings.get("media_shortcuts")["play_pause"] == ["Ctrl+Shift+KeyP"]
    assert settings.get("media_shortcuts")["bookmark_next"] == ["Shift+PageDown"]
    settings.update(steam_client_roots=[r"D:\Steam"])
    assert c.post("/api/export_full").get_json()["ok"]
    with zipfile.ZipFile(data_file("TGL全量导出.zip")) as z:
        payload = json.loads(z.read("TGL全量导出.json"))
    assert payload["settings"]["media_shortcuts"]["play_pause"] == ["Ctrl+Shift+KeyP"]
    assert payload["settings"]["steam_client_roots"] == [r"D:\Steam"]
    assert c.get("/settings").get_data(as_text=True).count("shortcut-input") >= 12


def test_seek_seconds_validation_persist_export_and_player(tmp_path, monkeypatch):
    from tgl.core.shortcuts import DEFAULT_SHORTCUTS, validated_seek_seconds
    assert DEFAULT_SHORTCUTS["seek_back"] == "ArrowLeft"
    assert DEFAULT_SHORTCUTS["seek_back_medium"] == "Ctrl+ArrowLeft"
    assert DEFAULT_SHORTCUTS["seek_back_long"] == "Shift+ArrowLeft"
    assert DEFAULT_SHORTCUTS["back_to_library"] == "Escape"
    assert validated_seek_seconds(None) == {"short": 2, "medium": 5, "long": 10}
    assert validated_seek_seconds({"short": 3}) == {"short": 3, "medium": 5, "long": 10}
    for invalid in (0, -1, 3601, 1.5, True, "2.5"):
        with pytest.raises(ValueError):
            validated_seek_seconds({"short": invalid})
    app = _app(tmp_path, monkeypatch)
    c = app.test_client()
    video = tmp_path / "seek.mp4"
    video.write_bytes(b"fake")
    vid = app.config["VIDEO_DB"].upsert(VideoEntry(path=str(video), folder_name=video.name,
                                                  title="跳转", size_bytes=4, file_mtime=1))
    result = c.post("/settings", data={"video_seek_short": "3", "video_seek_medium": "7", "video_seek_long": "12"})
    assert result.status_code == 302
    settings = app.config["SETTINGS"]
    assert settings.get("video_seek_seconds") == {"short": 3, "medium": 7, "long": 12}
    assert c.post("/settings", data={"video_seek_short": "0"}).status_code == 400
    assert settings.get("video_seek_seconds")["short"] == 3
    page = c.get(f"/video/{vid}").get_data(as_text=True)
    assert '"short": 3' in page and '"medium": 7' in page and '"long": 12' in page
    assert '"back_to_library": ["Escape"]' in page
    assert c.post("/api/export_full").get_json()["ok"]
    with zipfile.ZipFile(data_file("TGL全量导出.zip")) as z:
        payload = json.loads(z.read("TGL全量导出.json"))
    assert payload["settings"]["video_seek_seconds"] == {"short": 3, "medium": 7, "long": 12}
    settings.update(video_seek_seconds={})
    assert c.post("/api/import_full").get_json()["ok"]
    assert settings.get("video_seek_seconds") == {"short": 3, "medium": 7, "long": 12}


def test_playlist_prev_next_and_boundary(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    for name in ("A", "B", "C"):
        path = tmp_path / f"{name}.mp4"
        path.write_bytes(b"fake")
        app.config["VIDEO_DB"].upsert(VideoEntry(path=str(path), folder_name=path.name,
                                               title=name, size_bytes=4, file_mtime=1))
    c = app.test_client()
    first = c.get("/api/video_playlist/1").get_json()
    assert first["prev_id"] is None and first["next_id"] == 2
    middle = c.get("/api/video_playlist/2").get_json()
    assert middle["prev_id"] == 1 and middle["next_id"] == 3
    assert c.get("/api/video_playlist/3").get_json()["next_id"] is None
    page = c.get("/video/2").get_data(as_text=True)
    assert 'id="playlist-select"' in page and "videoNeighbor" in page


def test_pbf_file_upload_cleans_temporary_and_preserves_source(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    path = tmp_path / "a.mp4"
    path.write_bytes(b"fake")
    vid = app.config["VIDEO_DB"].upsert(VideoEntry(path=str(path), folder_name=path.name,
                                                  title="A", size_bytes=4, file_mtime=1))
    raw = "[Bookmark]\n0=101*开场*JPEG\n1=61234*第二幕\n".encode("utf-16-le")
    source = tmp_path / "source.pbf"
    source.write_bytes(raw)
    c = app.test_client()
    result = c.post(f"/api/video_bookmarks/{vid}/upload_pbf",
                    data={"file": (io.BytesIO(raw), "source.pbf")},
                    content_type="multipart/form-data").get_json()
    assert result["imported"] == 2 and result["duplicate"] == 0
    assert source.read_bytes() == raw
    from pathlib import Path
    assert list(Path(data_file("imports")).glob("*.pbf")) == []
    page = c.get(f"/video/{vid}").get_data(as_text=True)
    assert 'id="pbf-file"' in page and 'id="pbf-drop"' in page


def test_preview_position_dual_shortcuts_and_legacy_migration(tmp_path, monkeypatch):
    from tgl.core.shortcuts import validated_bindings, DEFAULT_SHORTCUTS
    assert DEFAULT_SHORTCUTS['bookmark_add']=='KeyP'
    assert DEFAULT_SHORTCUTS['video_prev']=='Ctrl+PageUp'
    assert validated_bindings({})['fullscreen']==['Enter','MouseMiddle']
    assert validated_bindings({})['bookmark_add']==['KeyP','KeyB']
    assert validated_bindings({})['video_next']==['Ctrl+PageDown','Alt+PageDown']
    assert validated_bindings({})['video_prev']==['Ctrl+PageUp','Alt+PageUp']
    assert validated_bindings({'bookmark_add':'KeyB'})['bookmark_add']==['KeyB']
    # A-B 循环动作注册：主键 Shift+\\，与既有 P/B、[ ] 不冲突
    from tgl.core.shortcuts import SHORTCUT_ACTIONS
    assert 'ab_loop' in SHORTCUT_ACTIONS and 'ab_loop' in DEFAULT_SHORTCUTS
    assert validated_bindings({})['ab_loop']==['Shift+Backslash']
    assert DEFAULT_SHORTCUTS['ab_loop']=='Shift+Backslash'
    import pytest
    with pytest.raises(ValueError,match='冲突'):
        validated_bindings({'play_pause':['Space','Enter']})
    app=_app(tmp_path,monkeypatch);c=app.test_client()
    saved=c.post('/api/media_shortcuts',json={'fullscreen':['Enter','MouseMiddle'],'bookmark_add':['KeyP','KeyB']}).get_json()
    assert saved['ok'] and saved['shortcuts']['fullscreen']==['Enter','MouseMiddle']
    path=tmp_path/'preview.mp4';path.write_bytes(b'fake')
    vid=app.config['VIDEO_DB'].upsert(VideoEntry(path=str(path),folder_name=path.name,title='预览',size_bytes=4,file_mtime=1))
    vdb=app.config['VIDEO_DB'];vdb.set(vid,duration_seconds=100)
    assert c.post(f'/api/video_preview_progress/{vid}',json={'seconds':23.5,'duration':100}).get_json()['preview_seconds']==23.5
    assert vdb.get(vid)['preview_seconds']==23.5
    assert c.post(f'/api/video_preview_progress/{vid}',json={'seconds':97,'duration':100}).get_json()['preview_seconds']==0
    assert c.post(f'/api/video_preview_progress/{vid}',json={'seconds':'bad'}).status_code==400


def test_javdb_html_import_custom_domain_and_size_limit(tmp_path, monkeypatch):
    from tgl.core.video_scrapers import JavDbScraper
    scraper=JavDbScraper('https://example.test/')
    assert scraper.base_url=='https://example.test'
    search='<a href="/v/RdxgNg"><strong>ADN-476 Test</strong><img src="https://img.test/cover.jpg" alt="ADN-476 Test"></a>'
    found=scraper.parse_search_html('ADN-476',search).meta['candidates']
    assert found[0]['source_url']=='https://example.test/v/RdxgNg'
    with pytest.raises(ValueError):
        JavDbScraper('file:///tmp')
    detail='<meta property="og:title" content="ADN-476 Imported"><meta property="og:image" content="https://img.test/detail.jpg"><time>2023-03-03</time>'
    meta=scraper.import_detail_html('/v/RdxgNg',detail)
    assert meta['title']=='ADN-476 Imported' and meta['year']=='2023'
    app=_app(tmp_path,monkeypatch);c=app.test_client()
    path=tmp_path/'ADN-476.mp4';path.write_bytes(b'fake')
    vdb=app.config['VIDEO_DB']
    vid=vdb.upsert(VideoEntry(path=str(path),folder_name=path.name,title='保留原题',size_bytes=4,file_mtime=1))
    response=c.post(f'/api/video_scrape/{vid}',json={'action':'import_html','provider':'javdb','kind':'search','html':search})
    assert response.get_json()['candidates'][0]['id']=='/v/RdxgNg'
    result=c.post(f'/api/video_scrape/{vid}',json={'action':'import_html','provider':'javdb','kind':'detail','id':'/v/RdxgNg','html':detail}).get_json()
    assert result['ok'] and vdb.get(vid)['title']=='保留原题'
    result=c.post(f'/api/video_scrape/{vid}',json={'action':'import_html','provider':'javdb','kind':'detail','id':'/v/RdxgNg','html':detail,'apply_title':True}).get_json()
    assert result['ok'] and vdb.get(vid)['title']=='ADN-476 Imported'
    assert c.post(f'/api/video_scrape/{vid}',json={'action':'import_html','provider':'javdb','html':''}).status_code==400
    assert c.post(f'/api/video_scrape/{vid}',json={'action':'import_html','provider':'javdb','html':'x'*(2*1024*1024+1)}).status_code==400
    assert c.post(f'/api/video_scrape/{vid}',json={'action':'import_html','provider':'javdb','kind':'detail','id':'/v/RdxgNg','html':'<html>无标题</html>'}).status_code==400
    page=c.get(f'/video/{vid}').get_data(as_text=True)
    assert 'id="scrape-html-panel"' in page and '不自动绕过验证' in page
