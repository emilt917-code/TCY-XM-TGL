"""2026-12-17：共享目录导航与详情上下链必须保留真实筛选排序。"""
from html import unescape
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlparse

from PIL import Image

from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app


def _link(html, element_id):
    match = re.search(rf'id="{re.escape(element_id)}" href="([^"]+)"', html)
    assert match, f"缺少链接 {element_id}"
    return urlparse(unescape(match.group(1)))


def _lightbox_queue(html):
    match = re.search(r'<script type="application/json" id="image-lightbox-queue">(.*?)</script>', html, re.S)
    assert match, "缺少灯箱完整筛选队列"
    return json.loads(match.group(1))


def _add_image(idb, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (24, 36), "navy").save(path)
    stat = path.stat()
    return idb.upsert({"path": str(path.resolve()), "folder_name": path.parent.name,
                       "title": path.stem, "size_bytes": stat.st_size,
                       "file_mtime": stat.st_mtime, "format": path.suffix.lower().lstrip("."),
                       "width": 24, "height": 36})


def test_image_neighbors_keep_folder_sort_and_cross_page(tmp_path):
    root = tmp_path / "images"
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    app.config["SETTINGS"].update(image_scan_roots=[str(root)], image_page_size=12)
    idb = app.config["IMAGE_DB"]
    alpha = [_add_image(idb, root / "alpha" / f"{index:02}.jpg") for index in range(13)]
    first, second = alpha[11], alpha[12]
    other = _add_image(idb, root / "other" / "m.jpg")
    client = app.test_client()
    query = "folder=0:alpha&recursive=0&sort=name_asc"

    first_html = client.get(f"/image/{first}?{query}").get_data(as_text=True)
    next_link = _link(first_html, "image-next")
    assert next_link.path == f"/image/{second}"
    assert parse_qs(next_link.query) == {"folder": ["0:alpha"], "recursive": ["0"],
                                         "sort": ["name_asc"], "page": ["2"]}
    queue = _lightbox_queue(first_html)
    assert queue["total"] == 13 and queue["current_in_queue"] is True
    assert [item["id"] for item in queue["items"]] == alpha, "灯箱必须跨页复用同一筛选排序"
    assert queue["items"][-1]["id"] == second

    second_html = client.get(f"/image/{second}?{query}&page=2").get_data(as_text=True)
    previous_link = _link(second_html, "image-previous")
    assert previous_link.path == f"/image/{first}"
    assert parse_qs(previous_link.query)["page"] == ["1"]
    assert 'id="image-next"' not in second_html

    direct = client.get(f"/image/{other}?{query}").get_data(as_text=True)
    fallback = _lightbox_queue(direct)
    assert fallback["current_in_queue"] is False
    assert fallback["total"] == 1 and [item["id"] for item in fallback["items"]] == [other]


def test_image_lightbox_queue_limit_is_explicit(tmp_path, monkeypatch):
    root = tmp_path / "images"
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    app.config["SETTINGS"].update(image_scan_roots=[str(root)])
    idb = app.config["IMAGE_DB"]
    image_id = _add_image(idb, root / "one.jpg")
    original_list = idb.list

    def capped_list(*args, **kwargs):
        items, _total = original_list(*args, **kwargs)
        return items, 5001

    monkeypatch.setattr(idb, "list", capped_list)
    html = app.test_client().get(f"/image/{image_id}").get_data(as_text=True)
    queue = _lightbox_queue(html)
    assert queue["total"] == 5001 and queue["truncated"] is True
    assert queue["current_in_queue"] is True and len(queue["items"]) == 1


def _add_video(app, path, title, rating):
    path.write_bytes(title.encode())
    vid = app.config["VIDEO_DB"].upsert(VideoEntry(
        path=str(path), folder_name=path.name, title=title,
        size_bytes=path.stat().st_size, file_mtime=path.stat().st_mtime))
    app.config["VIDEO_DB"].set(vid, rating=rating)
    return vid


def test_video_info_and_player_share_filtered_sorted_queue(tmp_path):
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    ids = {
        "A": _add_video(app, tmp_path / "a.mp4", "A", 4),
        "B": _add_video(app, tmp_path / "b.mp4", "B", 5),
        "C": _add_video(app, tmp_path / "c.mp4", "C", 0),
    }
    client = app.test_client()
    query = "library=all&rating_min=4&sort=rating&page=2"

    info = client.get(f"/video/{ids['B']}/info?{query}").get_data(as_text=True)
    assert 'id="info-organization"' in info
    assert 'id="organization-toggle"' in info
    assert 'id="video-info-previous"' not in info
    next_link = _link(info, "video-info-next")
    assert next_link.path == f"/video/{ids['A']}/info"
    assert parse_qs(next_link.query) == {"library": ["all"], "rating_min": ["4"],
                                         "sort": ["rating"], "page": ["2"]}
    assert f"const videoIds = [{ids['B']}, {ids['A']}];" in info

    player = client.get(f"/video/{ids['B']}?{query}").get_data(as_text=True)
    assert f"const playlistIds = [{ids['B']}, {ids['A']}];" in player
    assert re.search(rf'<option value="{ids["A"]}"\s*>A</option>', player)
    assert f'<option value="{ids["C"]}">C</option>' not in player
    assert 'id="player-organization"' in player


def test_navigation_css_anchors():
    css = (Path(__file__).parents[1] / "tgl/web/static/style.css").read_text(encoding="utf-8")
    assert "transform:translate(-50%,-50%);top:50%" in css
    assert "max-height:calc(100dvh - 32px)" in css
    assert ".image-organization.is-dragged { transform:none; }" in css
