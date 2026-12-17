import json
import os
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from tgl.core.db import GameDB
from tgl.core.image_db import ImageDB
from tgl.core.image_scanner import ImageScanRunner, iter_image_files, read_image_metadata
from tgl.core.image_thumbs import ImageThumbRunner
from tgl.core.settings import Settings


@pytest.fixture
def image_setup(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    tool = tmp_path / "tool"
    tool.mkdir()
    db = GameDB(str(tool / "test.sqlite"))
    idb = ImageDB(db.conn)
    settings = Settings(str(tool / "settings.json"))
    settings.update(image_scan_roots=[str(root)])
    return root, tool, db, idb, settings


def _run_scan(idb, settings, tool):
    runner = ImageScanRunner(idb, settings, lambda name: str(tool / name))
    runner.start()
    runner._thread.join(20)
    assert not runner._thread.is_alive()
    return runner


def test_scan_supported_exif_no_source_writes_and_incremental(image_setup):
    root, tool, db, idb, settings = image_setup
    nested = root / "trip"
    nested.mkdir()
    original = nested / "photo.jpg"
    exif = Image.Exif()
    exif[36867] = "2023:04:05 06:07:08"
    exif[271] = "CameraMaker"
    exif[272] = "ModelOne"
    Image.new("RGB", (120, 60), "red").save(original, exif=exif)
    Image.new("RGB", (60, 120), "blue").save(root / "portrait.PNG")
    (root / "ignored.pdf").write_text("not an image")
    (root / "ignored.cbz").write_text("not an image")
    original_mtime = os.stat(nested).st_mtime_ns
    runner = _run_scan(idb, settings, tool)
    assert runner.status()["status"] == "ready"
    assert runner.status()["ok"] == 2
    assert len(idb.active_paths()) == 2
    assert os.stat(nested).st_mtime_ns == original_mtime
    assert not any(root.rglob("*.tmp"))
    image = idb.get_by_path(str(original.resolve()))
    assert image["shot_at"].startswith("2023:04:05")
    assert image["camera"] == "CameraMaker ModelOne"
    assert image["width"] == 120
    runner = _run_scan(idb, settings, tool)
    assert runner.status()["skipped"] == 2
    second = ImageScanRunner(idb, settings, lambda name: str(tool / name))
    second.start()
    second._thread.join(20)
    assert second.status()["skipped"] == 2
    assert second.status()["ok"] == 0


def test_scan_missing_recover_preserves_manual_and_unreadable_root(image_setup):
    root, tool, db, idb, settings = image_setup
    path = root / "a.jpg"
    Image.new("RGB", (10, 20)).save(path)
    _run_scan(idb, settings, tool)
    record = idb.get_by_path(str(path.resolve()))
    idb.set_personal(record["id"], title_manual="手写", rating=5, favorite=True, notes="note")
    path.unlink()
    _run_scan(idb, settings, tool)
    assert idb.get(record["id"])["status"] == "missing"
    Image.new("RGB", (40, 50)).save(path)
    recovery_runner = _run_scan(idb, settings, tool)
    assert recovery_runner.status()["status"] == "ready", recovery_runner.status()
    assert recovery_runner.status()["ok"] == 1, recovery_runner.status()
    recovered = idb.get(record["id"])
    assert recovered["status"] == "active"
    assert recovered["title"] == "手写"
    assert (recovered["rating"], recovered["favorite"], recovered["notes"]) == (5, 1, "note")
    assert (recovered["width"], recovered["height"]) == (40, 50)
    settings.update(image_scan_roots=[str(root / "does-not-exist")])
    missing_runner = _run_scan(idb, settings, tool)
    assert missing_runner.status()["missing"] == 0
    assert idb.get(record["id"])["status"] == "active"


def test_image_filters_and_export_import_only_personal(image_setup):
    root, tool, db, idb, settings = image_setup
    for name, size in (("wide.jpg", (50, 20)), ("tall.jpg", (20, 50)), ("square.jpg", (20, 20))):
        Image.new("RGB", size).save(root / name)
    _run_scan(idb, settings, tool)
    wide = idb.get_by_path(str((root / "wide.jpg").resolve()))
    idb.set_personal(wide["id"], title_manual="Unique Name", rating=4, favorite=True, notes="memo")
    assert idb.list({"q": "Unique Name"})[1] == 1
    assert idb.list({"orientation": "landscape"})[1] == 1
    assert idb.list({"orientation": "portrait"})[1] == 1
    assert idb.list({"orientation": "square"})[1] == 1
    assert idb.list({"rating": 4})[1] == 1
    exported = idb.export_personal()
    idb.set_personal(wide["id"], title_manual="", rating=0, favorite=False, notes="")
    idb.restore_personal(exported)
    restored = idb.get(wide["id"])
    assert restored["title"] == "Unique Name"
    assert restored["width"] == 50
    assert idb.restore_personal([{"path": "unknown.jpg"}])["missing"] == 1


def test_gif_original_and_first_frame_thumbnail(image_setup):
    root, tool, db, idb, settings = image_setup
    path = root / "animation.gif"
    frames = [Image.new("RGB", (32, 24), color) for color in ("red", "blue", "green")]
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=40, loop=0)
    _run_scan(idb, settings, tool)
    image_id = idb.get_by_path(str(path.resolve()))["id"]
    from tgl.web.app import create_app
    app = create_app(db_path=str(tool / "test.sqlite"), settings_path=str(tool / "settings.json"))
    app.config["SETTINGS"].update(image_scan_roots=[str(root)])
    client = app.test_client()
    original = client.get(f"/image/{image_id}/file")
    assert original.status_code == 200
    assert original.data == path.read_bytes()
    assert original.mimetype == "image/gif"
    assert client.get(f"/image_cover/{image_id}").status_code == 202
    deadline = time.monotonic() + 10
    while client.get(f"/image_cover/{image_id}").status_code != 200 and time.monotonic() < deadline:
        time.sleep(.05)
    thumb = client.get(f"/image_cover/{image_id}")
    assert thumb.status_code == 200
    assert thumb.mimetype == "image/jpeg"
    cache = Path(os.environ["TGL_DATA_DIR"]) / "image_thumbs"
    thumb_path = next(cache.glob(f"image_{image_id}_*.jpg"))
    with Image.open(thumb_path) as generated:
        assert generated.getpixel((5, 5))[0] > 200
        assert generated.getpixel((5, 5))[1] < 40


def test_original_boundary_and_missing_file(image_setup):
    root, tool, db, idb, settings = image_setup
    outside = tool / "outside.jpg"
    Image.new("RGB", (5, 5)).save(outside)
    from tgl.web.app import create_app
    app = create_app(db_path=str(tool / "test.sqlite"), settings_path=str(tool / "settings.json"))
    app.config["SETTINGS"].update(image_scan_roots=[str(root)])
    record = idb.upsert(read_image_metadata(str(outside)))
    client = app.test_client()
    assert client.get(f"/image/{record}/file").status_code == 404
    assert client.get("/image/999999/file").status_code == 404
    inside = root / "deleted.jpg"
    Image.new("RGB", (5, 5)).save(inside)
    record = idb.upsert(read_image_metadata(str(inside)))
    inside.unlink()
    assert client.get(f"/image/{record}/file").status_code == 404


def test_routes_settings_personal_detail_and_full_backup(image_setup):
    root, tool, db, idb, settings = image_setup
    exif = Image.Exif()
    exif[36867] = "2024:03:05 10:20:30"
    Image.new("RGB", (100, 50)).save(root / "photo.jpg", exif=exif)
    from tgl.web.app import create_app
    app = create_app(db_path=str(tool / "test.sqlite"), settings_path=str(tool / "settings.json"))
    app.config["SETTINGS"].update(image_scan_roots=[str(root)])
    client = app.test_client()
    assert client.post("/image_scan/start").status_code == 200
    deadline = time.monotonic() + 10
    while client.get("/image_scan/status").json["running"] and time.monotonic() < deadline:
        time.sleep(.05)
    assert client.get("/images?format=jpg&orientation=landscape&page=1").status_code == 200
    assert client.get("/").status_code == 200
    assert client.get("/settings").status_code == 200
    image_id = idb.get_by_path(str((root / "photo.jpg").resolve()))["id"]
    detail = client.get(f"/image/{image_id}?format=jpg&orientation=landscape&page=1")
    assert detail.status_code == 200
    assert 'id="image-open-lightbox"' in detail.text
    assert 'id="image-back"' in detail.text
    # 静态图与 GIF 均默认适应窗口；信息默认折叠，全部原有表单仍保留。
    assert 'class="image-original-button image-mode-fit"' in detail.text
    assert 'id="image-mode-fit" aria-pressed="true"' in detail.text
    assert 'id="image-mode-actual" aria-pressed="false"' in detail.text
    assert 'id="image-properties" hidden' in detail.text
    assert 'id="image-info-toggle"' in detail.text and 'id="image-info-close"' in detail.text
    assert 'id="image-chrome-toggle"' in detail.text and 'id="image-chrome-restore"' in detail.text
    assert 'let preferFit = true;' in detail.text
    assert 'id="image-personal-form"' in detail.text and 'class="exif-details"' in detail.text
    assert client.get("/images?rating=not-a-number&format=pdf&orientation=wrong&year=bad").status_code == 200
    response = client.post(f"/image/{image_id}/meta", json={"title": "Personal", "rating": 5, "favorite": True, "notes": "backup me"})
    assert response.json["ok"] is True
    assert response.json["image"]["title"] == "Personal"
    assert response.json["rating"] == 5 and response.json["favorite"] == 1
    # 标题/备注表单不再携带评分收藏时，必须保留这两项，不得隐式清零。
    partial = client.post(f"/image/{image_id}/meta", json={"title": "Personal", "notes": "backup me"})
    assert partial.json["ok"] is True
    assert idb.get(image_id)["rating"] == 5 and idb.get(image_id)["favorite"] == 1
    from unittest.mock import patch
    with patch("subprocess.Popen") as popen:
        opened = client.post(f"/api/image_open_folder/{image_id}")
        assert opened.status_code == 200 and opened.json["ok"] is True
        import sys
        if sys.platform == "darwin":
            assert popen.call_args.args[0][0] == "open"
        else:
            assert popen.called
    assert client.post("/api/image_open_folder/999999").status_code == 400
    combined = client.get("/images?favorite=1&format=jpg&rating=4&year=2024")
    assert combined.status_code == 200
    assert "image-card" in combined.text
    assert client.post(f"/image/{image_id}/meta", json={"rating": 99}).status_code == 400
    for field, value in (("image_scan_roots", str(root)), ("image_page_size", 24), ("image_thumb_cache_limit_mb", 1024)):
        assert client.post("/api/settings/update", json={"field": field, "value": value}).json["ok"] is True
    assert idb.get(image_id)["title_manual"] == "Personal", idb.get(image_id)
    assert client.post("/api/export_full").json["ok"] is True
    import zipfile
    with zipfile.ZipFile(os.path.join(os.environ["TGL_DATA_DIR"], "TGL全量导出.zip")) as bundle:
        exported = json.loads(bundle.read("TGL全量导出.json"))
    assert exported["images"][0]["title_manual"] == "Personal", exported["images"]
    assert exported["settings"]["image_page_size"] == 24
    client.post(f"/image/{image_id}/meta", json={"title": "", "rating": 0, "favorite": False, "notes": ""})
    response = client.post("/api/import_full")
    assert response.status_code == 200
    restored = ImageDB(app.config["DB"].conn).get(image_id)
    assert restored["title"] == "Personal"
    assert restored["notes"] == "backup me"


def test_lru_capacity_only_cache_and_touch(image_setup, monkeypatch):
    root, tool, db, idb, settings = image_setup
    settings.update(image_thumb_cache_limit_mb=256)
    runner = ImageThumbRunner(idb, settings, lambda name: str(tool / name))
    monkeypatch.setattr("tgl.core.image_thumbs.validated_image_thumb_cache_limit", lambda value: 1)
    source = Image.effect_noise((1000, 1000), 80).convert("RGB")
    draw = ImageDraw.Draw(source)
    for n in range(700):
        draw.point((n, n * 2 % 1000), fill=(n % 255, n * 3 % 255, n * 7 % 255))
    for n in range(10):
        path = root / f"{n}.jpg"
        source.save(path, quality=99)
        record = idb.upsert(read_image_metadata(str(path)))
        cache = Path(runner.root) / f"image_{record}.jpg"
        source.save(cache, quality=98)
        idb.set_scan_result(record, status="ok", path=str(cache))
        idb.touch_thumbnail(record, when=time.time() - 1000 - n)
    outside = tool / "never-delete.jpg"
    outside.write_bytes(b"keep")
    last = idb.get_by_path(str((root / "9.jpg").resolve()))
    idb.set_scan_result(last["id"], status="ok", path=str(outside))
    stats = runner.enforce_capacity()
    assert stats["deleted"] > 0
    assert stats["used_bytes"] <= 1024 * 1024
    assert outside.read_bytes() == b"keep"
    for record in idb.ready_thumbnails():
        if record["thumb_path"] != str(outside):
            assert Path(record["thumb_path"]).is_relative_to(runner.root)
    assert Path(outside).exists()  # 越界路径既不是有效缓存，也不得被 LRU 删除
    assert idb.cache_usage(runner.root)["used_bytes"] == stats["used_bytes"]


def test_scan_stop_and_interrupted_state(image_setup):
    root, tool, db, idb, settings = image_setup
    for n in range(20):
        Image.new("RGB", (10, 10)).save(root / f"{n}.jpg")
    runner = ImageScanRunner(idb, settings, lambda name: str(tool / name))
    runner.start()
    runner.stop()
    runner._thread.join(10)
    assert runner.status()["cancelled"] is True
    Path(runner.state_path).write_text(json.dumps({"running": True, "status": "running"}))
    restored = ImageScanRunner(idb, settings, lambda name: str(tool / name))
    assert restored.status()["status"] == "interrupted"


def test_keywords_manual_tags_and_incremental_refresh(image_setup):
    root, tool, db, idb, settings = image_setup
    from PIL.PngImagePlugin import PngInfo
    xmp = '''<x:xmpmeta xmlns:x="adobe:ns:meta/" xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns:dc="http://purl.org/dc/elements/1.1/"><rdf:RDF><rdf:Description><dc:subject><rdf:Bag><rdf:li>壁纸</rdf:li><rdf:li>Landscape</rdf:li></rdf:Bag></dc:subject></rdf:Description></rdf:RDF></x:xmpmeta>'''
    info = PngInfo(); info.add_text("XML:com.adobe.xmp", xmp)
    path = root / "tagged.png"
    Image.new("RGB", (160, 90), "navy").save(path, pnginfo=info)
    _run_scan(idb, settings, tool)
    image = idb.get_by_path(str(path.resolve()))
    assert image["tags"] == ["壁纸", "Landscape"]
    assert image["aspect_ratio"] == pytest.approx(16 / 9)
    assert idb.list({"tag": "landscape"})[1] == 1
    assert idb.list({"aspect": "16-9"})[1] == 1
    assert "壁纸" in idb.facets()["tags"]
    idb.set_personal(image["id"], tags_manual=["人工", "人工", "精选"])
    assert idb.get(image["id"])["tags"] == ["人工", "精选"]
    assert idb.get(image["id"])["tags_scan"] == ["壁纸", "Landscape"]
    assert idb.list({"tag": "壁纸"})[1] == 0
    assert idb.list({"tag": "精选"})[1] == 1
    _run_scan(idb, settings, tool)
    assert idb.get(image["id"])["tags"] == ["人工", "精选"]
    idb.set_personal(image["id"], tags_manual=[])
    assert idb.get(image["id"])["tags"] == []
    assert idb.get(image["id"])["tags_scan"] == ["壁纸", "Landscape"]


def test_resolution_aspect_sort_and_tag_backup(image_setup):
    root, tool, db, idb, settings = image_setup
    sizes = (("small.jpg", (800, 600)), ("hd.jpg", (1920, 1080)), ("4k.jpg", (3840, 2160)))
    for index, (name, size) in enumerate(sizes):
        Image.new("RGB", size).save(root / name)
        record = idb.upsert(read_image_metadata(str(root / name)))
        idb.set_personal(record, rating=index + 1, tags_manual=["common", name])
    assert idb.list({"resolution": "lt1"})[1] == 1
    assert idb.list({"resolution": "1-2"})[1] == 0
    assert idb.list({"resolution": "2-4"})[1] == 1
    assert idb.list({"resolution": "4-9"})[1] == 1
    assert idb.list({"aspect": "4-3"})[1] == 1
    assert idb.list({"aspect": "16-9"})[1] == 2
    assert idb.list({"tag": "COMMON"})[1] == 3
    assert [x["rating"] for x in idb.list({"sort": "rating_desc"})[0]] == [3, 2, 1]
    assert [x["width"] for x in idb.list({"sort": "resolution_desc"})[0]] == [3840, 1920, 800]
    assert [x["width"] for x in idb.list({"sort": "aspect_asc"})[0]][-1] == 3840
    exported = idb.export_personal()
    assert exported[0]["tags_manual"] == '["common", "small.jpg"]'
    idb.set_personal(exported and idb.get_by_path(str((root / "small.jpg").resolve()))["id"], tags_manual=[])
    idb.restore_personal(exported)
    assert idb.get_by_path(str((root / "small.jpg").resolve()))["tags"] == ["common", "small.jpg"]
    # 老备份没有 tags_manual 时保留现值，不把新字段意外清掉。
    idb.restore_personal([{"path": str((root / "small.jpg").resolve())}])
    assert idb.get_by_path(str((root / "small.jpg").resolve()))["tags"] == ["common", "small.jpg"]


def test_image_a2_routes_markup_and_invalid_filters(image_setup):
    root, tool, db, idb, settings = image_setup
    Image.new("RGB", (300, 120)).save(root / "wide.jpg")
    _run_scan(idb, settings, tool)
    image = idb.get_by_path(str((root / "wide.jpg").resolve()))
    idb.set_personal(image["id"], tags_manual=["壁纸"])
    from tgl.web.app import create_app
    app = create_app(db_path=str(tool / "test.sqlite"), settings_path=str(tool / "settings.json"))
    app.config["SETTINGS"].update(image_scan_roots=[str(root)])
    client = app.test_client()
    page = client.get("/images?sort=resolution_desc&aspect=panorama&resolution=lt1&tag=壁纸")
    assert page.status_code == 200
    assert 'id="image-wall"' in page.text and 'class="image-card-overlay"' in page.text
    assert 'name="aspect"' in page.text and 'name="resolution"' in page.text
    assert 'name="sort"' in page.text and 'data-width="300"' in page.text
    assert client.get("/images?sort=sql&aspect=sql&resolution=sql").status_code == 200
    detail = client.get(f"/image/{image['id']}?sort=resolution_desc&tag=壁纸")
    assert 'id="image-tags"' in detail.text and "图片自带标签" in detail.text
    saved = client.post(f"/image/{image['id']}/meta", json={"title": "", "tags": ["新标签"], "notes": ""})
    assert saved.status_code == 200 and saved.json["image"]["tags"] == ["新标签"]
    assert client.post(f"/api/image_personal/{image['id']}", json={"field": "tags_manual", "value": "bad"}).status_code == 400
    partial = client.post(f"/image/{image['id']}/meta", json={"title": "Partial", "notes": "no tags submitted"})
    assert partial.status_code == 200 and partial.json["image"]["tags"] == ["新标签"]
    with pytest.raises(ValueError, match="标签"):
        idb.restore_personal([{"path": image["path"], "tags_manual": "not-json"}])
