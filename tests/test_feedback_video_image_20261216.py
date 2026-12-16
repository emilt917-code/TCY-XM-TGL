import io
import json
import os
import zipfile
from pathlib import Path

from PIL import Image

from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app


def _add_image(idb, path, size_bytes=0):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (24, 36), "navy").save(path)
    stat = path.stat()
    return idb.upsert({"path": str(path.resolve()), "folder_name": path.parent.name,
                       "title": path.stem, "size_bytes": size_bytes or stat.st_size,
                       "file_mtime": stat.st_mtime, "format": path.suffix.lower().lstrip("."),
                       "width": 24, "height": 36})


def _image_app(tmp_path):
    root = tmp_path / "images"
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    app.config["SETTINGS"].update(image_scan_roots=[str(root)], image_page_size=12)
    return app, root, app.config["IMAGE_DB"]


def test_image_directory_tree_recursive_filter_and_shared_pager(tmp_path):
    app, root, idb = _image_app(tmp_path)
    for index in range(13):
        _add_image(idb, root / "alpha" / f"{index}.jpg")
    nested = _add_image(idb, root / "alpha" / "nested" / "nested.jpg")
    other = _add_image(idb, root / "other" / "other.jpg")
    client = app.test_client()
    html = client.get("/images").get_data(as_text=True)
    assert html.count('class="jump-input"') == 2
    assert 'id="image-organization-toggle"' in html
    assert 'id="image-organization-panel"' in html
    direct = client.get("/images?folder=0:alpha&recursive=0")
    assert direct.status_code == 200
    assert len([row for row in idb.list({}, page=1, per_page=60,
                                       folder_prefix=str(root / "alpha").replace("\\", "/") + "/", recursive=False)[0]]) == 13
    recursive = idb.list({}, folder_prefix=str(root / "alpha").replace("\\", "/") + "/", recursive=True)
    assert len(recursive[0]) == 14 and recursive[1] == 14
    assert {item["id"] for item in recursive[0]} >= {nested}
    assert other not in {item["id"] for item in recursive[0]}
    invalid = client.get("/images?folder=99:not-a-folder")
    assert invalid.status_code == 200 and "当前筛选没有图片" in invalid.get_data(as_text=True)


def test_image_gif_viewport_source_fit_size_and_favorite_style(tmp_path):
    app, root, idb = _image_app(tmp_path)
    path = root / "small.gif"
    path.parent.mkdir(parents=True)
    frames = [Image.new("RGB", (24, 36), color) for color in ("red", "blue")]
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=80, loop=0)
    stat = path.stat()
    image_id = idb.upsert({"path": str(path.resolve()), "folder_name": path.parent.name,
                           "title": "小 GIF", "size_bytes": stat.st_size, "file_mtime": stat.st_mtime,
                           "format": "gif", "width": 24, "height": 36})
    client = app.test_client()
    wall = client.get("/images").get_data(as_text=True)
    assert f'data-gif-src="/image/{image_id}/file"' in wall
    assert f'class="image-thumb image-gif-thumb" src="/image_cover/{image_id}"' in wall
    assert "rootMargin:'80px 0px'" in wall
    assert "image-favorite-filter" in wall and "filesizeformat" not in wall
    assert "MP ·" in wall
    detail = client.get(f"/image/{image_id}").get_data(as_text=True)
    assert 'id="image-original"' in detail
    css = (Path(__file__).parents[1] / "tgl/web/static/style.css").read_text(encoding="utf-8")
    assert ".image-original-button.image-mode-fit { height:75vh; }" in css
    assert ".image-original-button.image-mode-fit img { width:100%;height:100%;" in css
    assert ".image-favorite-filter input { flex:none;width:14px;height:14px;" in css


def test_video_auto_pip_setting_backup_and_thumb_has_no_native_tooltip(tmp_path):
    video = tmp_path / "sample.mp4"
    video.write_bytes(b"video")
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    vid = app.config["VIDEO_DB"].upsert(VideoEntry(path=str(video), folder_name=video.name,
                                                  title="测试视频", size_bytes=5, file_mtime=1))
    client = app.test_client()
    wall = client.get("/videos").get_data(as_text=True)
    opening = next(line for line in wall.splitlines() if 'class="video-thumb-link ' in line)
    assert "title=" not in opening and "aria-label=" in opening
    assert "const autoPipEnabled = true" in client.get(f"/video/{vid}").get_data(as_text=True)
    response = client.post("/api/settings/update", json={"field": "video_auto_pip", "value": False})
    assert response.status_code == 200 and response.get_json()["ok"]
    assert app.config["SETTINGS"].get("video_auto_pip") is False
    assert "const autoPipEnabled = false" in client.get(f"/video/{vid}").get_data(as_text=True)
    assert client.post("/api/settings/update", json={"field": "video_auto_pip", "value": "false"}).status_code == 400
    assert client.post("/api/export_full").status_code == 200
    export = Path(os.environ["TGL_DATA_DIR"]) / "TGL全量导出.zip"
    with zipfile.ZipFile(export) as bundle:
        names = [name for name in bundle.namelist() if name.endswith(".json")]
        payload = json.loads(bundle.read(names[0]))
    assert payload["settings"]["video_auto_pip"] is False


def test_wall_back_to_top_ignores_batch_details_and_shared_jump_is_single(tmp_path):
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    html = app.test_client().get("/videos").get_data(as_text=True)
    assert "const wallPage = /^\\/(wall|videos|images|books)" in html
    assert "const current = wallPage ? null" in html
    assert html.count("document.querySelectorAll('.jump-input').forEach") == 1
    assert "返回整个页面顶部，不以任何筛选或批量面板的顶部为终点" in html
