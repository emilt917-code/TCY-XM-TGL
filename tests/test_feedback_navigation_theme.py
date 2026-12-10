from pathlib import Path
import json
import re

from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app


ROOT = Path(__file__).parents[1]


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    return app


def _add(app, path, title):
    path.write_bytes(title.encode())
    return app.config["VIDEO_DB"].upsert(VideoEntry(path=str(path), folder_name=path.name, title=title,
                                                  size_bytes=path.stat().st_size, file_mtime=path.stat().st_mtime))


def test_next_video_uses_query_separator_and_esc_returns_info(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    _add(app, tmp_path / "a.mp4", "A")
    _add(app, tmp_path / "b.mp4", "B")
    page = app.test_client().get("/video/1?folder=0%3A2016&recursive=1").get_data(as_text=True)
    assert "`/video/${target}${queueQuery ? '?' + queueQuery.slice(1) : ''}`" in page
    assert "`/video/${target}${queueQuery}`" not in page
    assert "`/video/${vid}/info${queueQuery ? '?' + queueQuery.slice(1) : ''}`" in page
    assert "Esc=返回信息页" in page
    info = app.test_client().get("/video/1/info?folder=0%3A2016&recursive=1").get_data(as_text=True)
    assert "Esc=返回视频墙" in info and "document.addEventListener('keydown'" in info
    match = re.search(r"location\.assign\((\"(?:[^\"\\]|\\.)*\")\);", info)
    assert match and json.loads(match.group(1)) == "/videos?library=0&folder=0%3A2016&recursive=1"


def test_default_wall_is_unassigned_or_first_configured_partition(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    first = _add(app, tmp_path / "a.mp4", "A")
    second = _add(app, tmp_path / "b.mp4", "B")
    client = app.test_client()
    default = client.get("/videos").get_data(as_text=True)
    assert "未分区" in default and "library=0" in default
    library_id = app.config["VIDEO_DB"].save_library({"name": "电影一区", "roots": [str(tmp_path)]})
    app.config["VIDEO_DB"].assign_library([first], library_id)
    default = client.get("/videos").get_data(as_text=True)
    assert f"library={library_id}" in default and "电影一区" in default
    assert f'data-video-id="{first}"' in default and f'data-video-id="{second}"' not in default
    auxiliary = client.get("/videos?library=all").get_data(as_text=True)
    assert f'data-video-id="{first}"' in auxiliary and f'data-video-id="{second}"' in auxiliary
    direct_player = client.get(f"/video/{first}").get_data(as_text=True)
    assert f"const playlistIds = [{first}]" in direct_player


def test_progress_favorite_duration_and_personal_rating_use_library_color():
    css = (ROOT / "tgl/web/static/style.css").read_text(encoding="utf-8")
    assert ".video-progress > span,.timeline-fill,.video-info-progress span { background:var(--library-accent); }" in css
    assert ".video-fav.active { color:var(--library-accent); }" in css
    assert ".video-info-favorite.active { border-color:var(--library-accent);color:var(--library-accent); }" in css
    assert ".card .rating { color: var(--library-accent);" in css
    assert ".stars .star { font-size: 28px; cursor: pointer; color: var(--library-accent); }" in css
    assert ".barfill.gold { background: var(--library-accent); }" in css
    assert ".video-duration { position:absolute;right:7px;bottom:7px;background:rgba(0,0,0,.75);color:var(--library-accent);" in css
    assert ".video-progress > span,.timeline-fill,.video-info-progress span { background:var(--success); }" not in css
