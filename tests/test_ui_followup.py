"""R11–R14：实机反馈后的页面生命周期、快捷键与展示回归锁。"""
from pathlib import Path

from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app


def test_home_restores_cached_page_and_cancels_exit_timer(tmp_path):
    app = create_app(db_path=str(tmp_path / "db.sqlite"), settings_path=str(tmp_path / "settings.json"))
    html = app.test_client().get("/").get_data(as_text=True)
    assert "window.addEventListener('pageshow', restoreHome)" in html
    assert "window.addEventListener('pagehide', restoreHome)" in html
    assert "clearTimeout(leaveTimer)" in html
    assert "document.body.classList.remove('home-leaving')" in html


def test_saved_preview_progress_is_rendered_below_video(tmp_path):
    video = tmp_path / "sample.mp4"
    video.write_bytes(b"test")
    app = create_app(db_path=str(tmp_path / "db.sqlite"), settings_path=str(tmp_path / "settings.json"))
    vdb = app.config["VIDEO_DB"]
    vid = vdb.upsert(VideoEntry(path=str(video), folder_name=video.name, title="预览进度", size_bytes=4, file_mtime=1))
    vdb.set(vid, duration_seconds=120, preview_seconds=30)
    html = app.test_client().get("/videos").get_data(as_text=True)
    assert 'type="range" class="video-preview-progress" min="0" max="1000"' in html
    assert 'value="250" data-position="30.000"' in html
    assert "previewSeek = {video, wasPlaying:" in html
    assert "savePreviewPosition(video)" in html
    css = (Path(__file__).parents[1] / "tgl/web/static/style.css").read_text(encoding="utf-8")
    assert ".video-preview-progress::-webkit-slider-runnable-track { height:5px" in css


def test_platform_badges_clear_play_status(tmp_path):
    css = (Path(__file__).parents[1] / "tgl/web/static/style.css").read_text(encoding="utf-8")
    assert ".card-platforms { display:flex;gap:3px;position:absolute;right:8px;bottom:8px;z-index:2; }" in css
    assert ".ps-badge ~ .card-platforms" not in css


def test_shortcut_listener_has_key_fallback_and_repeat_guard(tmp_path):
    video = tmp_path / "sample.mp4"
    video.write_bytes(b"test")
    app = create_app(db_path=str(tmp_path / "db.sqlite"), settings_path=str(tmp_path / "settings.json"))
    vid = app.config["VIDEO_DB"].upsert(VideoEntry(path=str(video), folder_name=video.name, title="快捷键", size_bytes=4, file_mtime=1))
    html = app.test_client().get(f"/video/{vid}").get_data(as_text=True)
    assert "let code = event.code || aliases[event.key] || ''" in html
    assert "PageUp:'PageUp',PageDown:'PageDown'" in html
    assert "if (event.repeat) return false" in html
    assert html.count("window.addEventListener('keydown', handleMediaKey, true)") == 1
    assert html.count("window.addEventListener('mousedown', handleMediaKey, true)") == 1
    assert "event.stopImmediatePropagation()" in html
    assert "const rows = [...new Set(" in html
    assert "const current = bookmarkReferenceTime()" in html


def test_external_organization_never_narrows_video_wall(tmp_path):
    app = create_app(db_path=str(tmp_path / "db.sqlite"), settings_path=str(tmp_path / "settings.json"))
    html = app.test_client().get("/videos").get_data(as_text=True)
    for element in ('id="organization-toggle"', 'id="video-organization"', 'id="video-scope-path"',
                    'id="wall-playlist"', 'id="create-playlist"', 'id="create-smart-folder"',
                    'class="video-grid"', 'id="folder-recursive"'):
        assert element in html
    css = (Path(__file__).parents[1] / "tgl/web/static/style.css").read_text(encoding="utf-8")
    assert "main.container { max-width: 1100px;" in css
    assert "@media (min-width:1740px)" in css and "position:fixed;left:max(16px" in css
    assert "@media (max-width:1739px)" in css and ".video-organization.is-open" in css
