"""2026-12-11 23:20 用户反馈：返回位置、图集与播放器轻量修复回归锁。"""
import os
from unittest.mock import patch

from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app


def _app(tmp_path):
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    return app


def test_wall_has_single_scroll_owner_and_waits_for_lazy_height(tmp_path):
    app = _app(tmp_path)
    app.config["DB"].create_manual_game("位置测试", "")
    wall = app.test_client().get("/wall?sort=folder_name:asc").get_data(as_text=True)
    assert "tgl_wall_scroll" not in wall
    assert "performance.now() + 6000" in wall
    assert "window.addEventListener('pagehide', save)" in wall
    assert "window.addEventListener('pointerdown', cancelRestore" in wall
    assert "window.addEventListener('wheel', cancelRestore" in wall
    assert "if (event.persisted) { saved = readSaved(); restore(); }" in wall


def test_game_gallery_defaults_open_and_passes_all_sources(tmp_path):
    app = _app(tmp_path)
    app.config["DB"].create_manual_game("图集测试", "")
    html = app.test_client().get("/game/1").get_data(as_text=True)
    assert '<details class="imgbasket" open>' in html
    assert "tglLightbox(img.src, [...document.querySelectorAll('.pick')].map(item => item.src))" in html
    base = app.test_client().get("/wall").get_data(as_text=True)
    assert "event.key === 'ArrowLeft'" in base and "event.key === 'ArrowRight'" in base


def test_player_hash_autoplay_mute_and_focused_range_wiring(tmp_path):
    app = _app(tmp_path)
    media = tmp_path / "a.mp4"
    media.write_bytes(b"video")
    vid = app.config["VIDEO_DB"].upsert(VideoEntry(
        path=str(media), folder_name=media.parent.name, title="A", size_bytes=5, file_mtime=1))
    html = app.test_client().get(f"/video/{vid}#video-scraper").get_data(as_text=True)
    assert "location.hash !== '#video-scraper'" in html
    assert 'id="main-video"' in html and " autoplay>" not in html
    assert "else toggleHtmlMute();" in html
    assert "const timelineFocused = active === timelineSeek;" in html
    assert "'Home','End','PageUp','PageDown'" in html


def test_open_folder_windows_selects_exact_file(tmp_path):
    app = _app(tmp_path)
    media = tmp_path / "a.mp4"
    media.write_bytes(b"video")
    vid = app.config["VIDEO_DB"].upsert(VideoEntry(
        path=str(media), folder_name=media.parent.name, title="A", size_bytes=5, file_mtime=1))
    with patch("tgl.web.app.sys.platform", "win32"), patch("subprocess.Popen") as popen:
        response = app.test_client().post(f"/api/video_open_folder/{vid}")
        assert response.status_code == 200
        command = popen.call_args.args[0]
        assert command == f'explorer.exe /select,"{os.path.realpath(media)}"'
        assert response.get_json()["path"] == os.path.realpath(media)


def test_open_folder_windows_falls_back_to_folder_on_launch_error(tmp_path):
    app = _app(tmp_path)
    media = tmp_path / "a.mp4"
    media.write_bytes(b"video")
    vid = app.config["VIDEO_DB"].upsert(VideoEntry(
        path=str(media), folder_name=media.parent.name, title="A", size_bytes=5, file_mtime=1))
    with patch("tgl.web.app.sys.platform", "win32"), \
            patch("subprocess.Popen", side_effect=OSError("Unavailable")), \
            patch("tgl.web.app.os.startfile", create=True) as startfile:
        response = app.test_client().post(f"/api/video_open_folder/{vid}")
        assert response.status_code == 200
        startfile.assert_called_once_with(os.path.realpath(media.parent))
        assert response.get_json()["path"] == os.path.realpath(media.parent)
