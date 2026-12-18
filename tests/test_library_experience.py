"""R20+：库分页/位置记忆、预览循环和自定义书签时间轴。"""
from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app


def _video_app(tmp_path, count=3):
    app = create_app(db_path=str(tmp_path / "db.sqlite"), settings_path=str(tmp_path / "settings.json"))
    root = tmp_path / "media"
    root.mkdir()
    app.config["SETTINGS"].update(video_scan_roots=[str(root), str(root) + "/"])
    for i in range(count):
        path = root / ("nested" if i == 2 else "") / f"video-{i}.mp4"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"test")
        vid = app.config["VIDEO_DB"].upsert(VideoEntry(path=str(path), folder_name=path.parent.name,
                                                       title=f"视频{i}", size_bytes=4, file_mtime=i))
        app.config["VIDEO_DB"].set(vid, duration_seconds=120)
    app.config["TESTING"] = True
    return app


def test_shared_page_size_preserves_full_result_queue(tmp_path):
    app = _video_app(tmp_path)
    app.config["SETTINGS"].update(page_size=2)
    client = app.test_client()
    first = client.get("/videos").get_data(as_text=True)
    second = client.get("/videos?page=2").get_data(as_text=True)
    assert first.count('class="video-card"') == 2 and second.count('class="video-card"') == 1
    assert "第 1 / 2 页 · 共 3 部" in first and "播放当前结果（3）" in first
    assert "const videoIds = [1, 2, 3];" in first
    assert 'id="video-grid" data-layout="grid"' in first
    assert all(f'id="video-layout-{mode}"' in first for mode in ('grid','compact','list'))
    assert "function setVideoLayout(layout)" in first and "wallUi.layout = value" in first
    player = client.get("/video/1").get_data(as_text=True)
    assert "playlistIds = [1, 2, 3]" in player
    assert 'id="playlist-shuffle"' in player and 'id="playlist-loop"' in player
    assert "player.addEventListener('ended', queuePlaybackEnded)" in player
    assert "queueLoop && playbackOrder.length > 1" in player
    # 重复物理根只显示一份，一级 nested 目录不能再次作为顶层。
    assert first.count('class="folder-tree"') == 2
    assert first.count('nested<span class="folder-count">1</span>') == 1
    player_nav = client.get("/video/1").get_data(as_text=True)
    assert 'id="player-organization"' in player_nav
    assert 'class="folder-toggle"' in player_nav and 'aria-expanded="true"' in player_nav
    assert "const videoIds = [1, 2, 3];" in player_nav


def test_library_scroll_memory_and_cover_badge_container(tmp_path):
    app = _video_app(tmp_path, count=1)
    client = app.test_client()
    for route in ("/wall", "/videos"):
        html = client.get(route).get_data(as_text=True)
        assert "tgl:scroll:${location.pathname}${location.search}" in html
        assert "localStorage.setItem(key" in html and "window.addEventListener('pagehide'" in html
    app.config["DB"].create_manual_game("角标测试", code="RJ000001")
    wall = client.get("/wall").get_data(as_text=True)
    assert '<div class="card-cover">' in wall and '<span class="card-platforms"' in wall


def test_wall_preview_has_no_native_tooltip_and_loops(tmp_path):
    app = _video_app(tmp_path, count=1)
    html = app.test_client().get("/videos").get_data(as_text=True)
    assert 'class="video-thumb-link loading" href="/video/1/info?library=0" data-thumb-id="1"' in html
    assert "video.loop = true" in html
    assert "video.closest('.video-card').addEventListener('mouseleave', stopPreview)" in html
    assert "const resume = previewSeek.wasPlaying;" in html


def test_custom_timeline_has_bookmark_markers_and_lazy_preview(tmp_path):
    app = _video_app(tmp_path, count=1)
    html = app.test_client().get("/video/1").get_data(as_text=True)
    assert 'id="video-seek"' in html and 'id="timeline-markers"' in html
    assert 'id="timeline-preview-video"' in html and 'preload="none"' in html
    assert "renderTimelineMarkers(items)" in html and "timelinePreviewTarget = seconds" in html
    assert "document.getElementById('video-stage').requestFullscreen()" in html
    assert 'id="main-video"' in html and 'tabindex="0"' in html
    assert 'id="main-video" src="/media/video/1" type="video/mp4" controls' not in html
