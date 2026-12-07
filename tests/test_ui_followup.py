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
    assert 'class="video-preview-progress" data-position="30.0"' in html
    assert '<span style="width:25%"></span>' in html
    assert "bar.dataset.position = String(seconds)" in html
    css = (Path(__file__).parents[1] / "tgl/web/static/style.css").read_text(encoding="utf-8")
    assert ".video-preview-progress { height:5px;min-height:5px" in css


def test_platform_badges_clear_play_status(tmp_path):
    css = (Path(__file__).parents[1] / "tgl/web/static/style.css").read_text(encoding="utf-8")
    assert ".ps-badge ~ .card-platforms { top:34px; }" in css


def test_shortcut_listener_has_key_fallback_and_repeat_guard(tmp_path):
    video = tmp_path / "sample.mp4"
    video.write_bytes(b"test")
    app = create_app(db_path=str(tmp_path / "db.sqlite"), settings_path=str(tmp_path / "settings.json"))
    vid = app.config["VIDEO_DB"].upsert(VideoEntry(path=str(video), folder_name=video.name, title="快捷键", size_bytes=4, file_mtime=1))
    html = app.test_client().get(f"/video/{vid}").get_data(as_text=True)
    assert "let code = event.code || aliases[event.key] || ''" in html
    assert "PageUp:'PageUp',PageDown:'PageDown'" in html
    assert "if (event.repeat) return false" in html
    assert html.count("document.addEventListener('keydown', handleMediaKey)") == 1
    assert "player.addEventListener('keydown'" in html
