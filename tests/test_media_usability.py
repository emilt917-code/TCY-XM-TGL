"""M02–M13 实机反馈的首页、加载、日志与 Windows 调用边界。"""
import os
import subprocess
import threading
import time

from tgl.core import oplog
from tgl.core.media_tools import resolve_media_binary
from tgl.core.video_scanner import VideoEntry, probe_video
from tgl.web.app import create_app


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(db_path=str(tmp_path / "db.sqlite"), settings_path=str(tmp_path / "st.json"))
    app.config["TESTING"] = True
    return app


def _video(app, path, title="测试视频"):
    path.write_bytes(b"fake")
    return app.config["VIDEO_DB"].upsert(VideoEntry(
        path=str(path), folder_name=path.name, title=title,
        size_bytes=4, file_mtime=1, duration_seconds=120))


def test_home_wall_legacy_query_and_library_highlight(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    gid = app.config["DB"].create_manual_game("游戏甲")
    vid = _video(app, tmp_path / "v.mp4", "视频乙")
    c = app.test_client()
    home = c.get("/").get_data(as_text=True)
    assert 'id="home-title"' in home and 'href="/wall"' in home and f'/video/{vid}' not in home
    assert 'href="/images"' in home and "图片库尚未实施" not in home
    wall = c.get("/wall").get_data(as_text=True)
    assert "游戏甲" in wall and "library-game active" in wall
    assert c.get("/?q=游戏甲", follow_redirects=True).get_data(as_text=True) == c.get("/wall?q=游戏甲").get_data(as_text=True)
    videos = c.get("/videos").get_data(as_text=True)
    assert "library-video active" in videos and "library-game active" not in videos
    settings = c.get("/settings").get_data(as_text=True)
    assert "library-game active" not in settings and "library-video active" not in settings
    assert "TCY's Game Library" not in home
    version = c.get("/version").get_data(as_text=True)
    assert "TCY’s General Library" in version and "TCY's Game Library" not in version


def test_volume_controls_and_keyboard_capture_are_wired(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vid = _video(app, tmp_path / "v.mp4")
    c = app.test_client()
    settings = c.get("/settings").get_data(as_text=True)
    assert 'id="settings-preview-volume" name="video_preview_volume"' in settings
    assert 'id="preview-volume-number"' not in settings  # 只保留滑块，不再维护数字输入双轨
    player = c.get(f"/video/{vid}").get_data(as_text=True)
    assert "window.addEventListener('keydown', handleMediaKey, true)" in player
    assert "event.type === 'mousedown' && event.button !== 1" in player
    assert "if (!key) return false" in player  # 左键/空键名不得命中 includes('') 破坏滑块
    assert "player.addEventListener('keydown'" not in player
    assert "event.stopImmediatePropagation()" in player
    assert "action === 'fullscreen'" in player and "action === 'mute'" in player
    assert '"fullscreen": ["Enter", "MouseMiddle"]' in player and '"mute": ["KeyM"]' in player
    # 直接读仓库静态资源，避免测试环境变量改变资源路径。
    from pathlib import Path
    text = (Path(__file__).parents[1] / "tgl" / "web" / "static" / "style.css").read_text(encoding="utf-8")
    assert ".fenable input[type=range]" in text and "width:190px" in text
    assert "thumbShimmer" in text


def test_video_progress_logging_only_meaningful_events(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vid = _video(app, tmp_path / "v.mp4", "具体视频名")
    events = []
    monkeypatch.setattr(oplog, "log", lambda tag, text: events.append((tag, text)))
    c = app.test_client()
    for seconds in (1, 2, 3):
        assert c.post(f"/api/video_progress/{vid}", json={"seconds": seconds, "duration": 120}).status_code == 200
    assert events == []
    c.post(f"/api/video_progress/{vid}", json={"seconds": 3, "duration": 120, "count_play": True})
    assert len(events) == 1 and "具体视频名" in events[0][1]
    c.post(f"/api/video_progress/{vid}", json={"seconds": 115, "duration": 120})
    assert len(events) == 2 and "看完" in events[-1][1]


def test_cover_request_is_nonblocking_and_queue_deduplicates(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vid = _video(app, tmp_path / "v.mp4")
    c = app.test_client()
    called = []
    gate = threading.Event()
    request_thread = threading.get_ident()
    def slow_thumbnail(*args):
        called.append(threading.get_ident())
        assert gate.wait(2)
        return "ok", str(tmp_path / "thumb.jpg")
    monkeypatch.setattr("tgl.core.thumb_runner.generate_thumbnail", slow_thumbnail)
    response = c.get(f"/video_cover/{vid}")
    assert response.status_code == 202
    assert all(worker != request_thread for worker in called)  # 请求线程不执行 FFmpeg
    gate.set()
    for _ in range(100):
        status = app.config["THUMB_RUNNER"].status([vid])
        if status["ready"] == [vid]:
            break
        time.sleep(.01)
    assert status["ready"] == [vid] and len(called) == 1
    assert c.get(f"/api/video_thumb_status?ids={vid}").get_json()["ready"] == [vid]


def test_media_binary_vendor_and_windows_no_window(tmp_path, monkeypatch):
    import tgl.core.media_tools as tools
    exe = tmp_path / "vendor" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    exe.parent.mkdir()
    exe.write_bytes(b"binary")
    monkeypatch.setattr(tools.sys, "executable", str(tmp_path / "TGL"))
    # 不受开发/构建机真实 vendor 或 PATH 影响，只认临时夹具。
    monkeypatch.setattr(tools.os.path, "isfile", lambda path: path == str(exe))
    monkeypatch.setattr(tools.shutil, "which", lambda name: None)
    assert resolve_media_binary("ffmpeg") == str(exe)
    custom = str(tmp_path / "custom-mpv")
    assert resolve_media_binary("mpv", custom) == custom
    seen = {}
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: seen.update(kwargs) or subprocess.CompletedProcess(args, 0, stdout=b'{"streams":[],"format":{}}', stderr=b""))
    probe_video("dummy.mp4")
    assert seen["creationflags"] == tools.NO_WINDOW
