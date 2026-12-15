"""GIF 展示、首页图片预览与设为桌面背景的边界测试。"""
import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from tgl.core.db import GameDB
from tgl.core.image_db import ImageDB
from tgl.core.image_scanner import ImageScanRunner
from tgl.core.settings import Settings
from tgl.core.wallpaper import apply_wallpaper, prepare_wallpaper
from tgl.web.app import create_app


def _images(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    tool = tmp_path / "tool"
    tool.mkdir()
    frames = [Image.new("RGB", (120, 60), color) for color in ("red", "blue")]
    frames[0].save(root / "motion.gif", save_all=True, append_images=frames[1:], duration=80, loop=0)
    Image.new("RGB", (80, 100), "green").save(root / "static.png")
    db = GameDB(str(tool / "test.sqlite"))
    idb = ImageDB(db.conn)
    settings = Settings(str(tool / "settings.json"))
    settings.update(image_scan_roots=[str(root)])
    runner = ImageScanRunner(idb, settings, lambda name: str(tool / name))
    runner.start(); runner._thread.join(20)
    assert not runner._thread.is_alive()
    return root, tool, idb, settings


def test_gif_wall_original_home_preview_and_detail_defaults(tmp_path):
    root, tool, idb, settings = _images(tmp_path)
    gif = idb.get_by_path(str((root / "motion.gif").resolve()))
    static = idb.get_by_path(str((root / "static.png").resolve()))
    thumb = tool / "thumb.jpg"
    Image.new("RGB", (80, 100), "green").save(thumb)
    idb.set_scan_result(static["id"], status="ok", path=str(thumb))
    app = create_app(db_path=str(tool / "test.sqlite"), settings_path=str(tool / "settings.json"))
    client = app.test_client()
    wall = client.get("/images").get_data(as_text=True)
    assert f'src="/image/{gif["id"]}/file"' in wall
    assert f'src="/image_cover/{static["id"]}"' in wall
    assert "let preferFit = true" in client.get(f"/image/{gif['id']}").get_data(as_text=True)
    assert "let preferFit = false" in client.get(f"/image/{static['id']}").get_data(as_text=True)
    home = client.get("/").get_data(as_text=True)
    assert f'/image_cover/{static["id"]}' in home
    assert 'data-target="2">0</span> 张图片' in home


def test_wallpaper_derivatives_and_api(tmp_path, monkeypatch):
    root, tool, idb, settings = _images(tmp_path)
    source = root / "motion.gif"
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    windows = prepare_wallpaper(str(source), 1, str(tool / "wallpaper"), platform="win32")
    mac = prepare_wallpaper(str(source), 1, str(tool / "wallpaper"), platform="darwin")
    assert windows.endswith(".bmp") and mac.endswith(".png")
    assert os.path.isfile(windows) and os.path.isfile(mac)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    calls = []

    def runner(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=0, stderr="")

    apply_wallpaper(mac, platform="darwin", runner=runner)
    assert calls[0][0][0] == "osascript" and calls[0][0][-1] == mac

    record = idb.get_by_path(str(source.resolve()))
    app = create_app(db_path=str(tool / "test.sqlite"), settings_path=str(tool / "settings.json"))
    monkeypatch.setattr("tgl.core.wallpaper.prepare_wallpaper", lambda *args: mac)
    applied = []
    monkeypatch.setattr("tgl.core.wallpaper.apply_wallpaper", lambda path: applied.append(path))
    response = app.test_client().post(f"/api/image_wallpaper/{record['id']}")
    assert response.status_code == 200 and response.get_json()["ok"] is True
    assert applied == [mac]
    assert response.get_json()["message"].endswith("GIF 使用首帧")
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
