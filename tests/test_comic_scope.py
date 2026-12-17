import hashlib
import json
import os
import zipfile

from PIL import Image

from tgl.core.book_db import BookDB
from tgl.core.db import GameDB
from tgl.core.image_scanner import ImageScanRunner
from tgl.core.paths import data_file
from tgl.web.app import create_app


def _images(root, *folders):
    rows = []
    for folder in folders:
        for index in range(2):
            path = root / folder / f"{index + 1}.jpg"
            rows.append({"path": str(path), "file_mtime": 1, "size_bytes": 100})
    return rows


def test_folder_scope_priority_and_single_page_boundary(tmp_path):
    comic = tmp_path / "comics" / "book"
    photos = tmp_path / "photos" / "wallpapers"
    single = tmp_path / "photos" / "single"
    db = GameDB(":memory:")
    bdb = BookDB(db.conn)
    images = _images(tmp_path, comic, photos) + [{"path": str(single / "1.jpg"), "file_mtime": 1, "size_bytes": 1}]
    roots = [str(tmp_path)]
    bdb.rebuild(images, roots)
    assert {b["path"] for b in bdb.list()} == {str(comic), str(photos)}
    bdb.rebuild(images, roots, detection_mode="roots", comic_roots=[str(tmp_path / "comics")])
    assert bdb.get_by_path(str(comic))["status"] == "active"
    assert bdb.get_by_path(str(photos))["status"] == "excluded"
    bdb.rebuild(images, roots, detection_mode="roots", comic_roots=[], include_paths=[str(photos)])
    assert bdb.get_by_path(str(photos))["status"] == "active"
    bdb.rebuild(images, roots, detection_mode="roots", comic_roots=[str(tmp_path / "comics")],
                include_paths=[str(photos), str(single)], exclude_paths=[str(photos)])
    assert bdb.get_by_path(str(photos))["status"] == "excluded"
    assert bdb.get_by_path(str(single)) is None
    bdb.rebuild(images, roots, detection_mode="roots", comic_roots=[str(tmp_path / "comics")],
                include_paths=[str(photos)], exclude_paths=[])
    assert {b["path"] for b in bdb.list()} == {str(comic), str(photos)}
    db.close()


def _make_book(root, name):
    folder = root / name
    folder.mkdir(parents=True)
    for index in range(2):
        Image.new("RGB", (30, 50), (50 + index * 30, 80, 130)).save(folder / f"{index + 1}.jpg")
    return folder


def _scan(tool, app):
    runner = ImageScanRunner(app.config["IMAGE_DB"], app.config["SETTINGS"], lambda n: str(tool / n), book_db=app.config["BOOK_DB"])
    runner.start(); runner._thread.join(20)
    assert not runner._thread.is_alive()
    assert runner.status()["status"] == "ready", runner.status()
    return runner


def test_scan_exclude_restore_pdf_and_source_boundaries(tmp_path):
    root = tmp_path / "media"; root.mkdir()
    tool = tmp_path / "tool"; tool.mkdir()
    comic = _make_book(root, "comics/book")
    photos = _make_book(root, "photos/wallpapers")
    pdf = root / "history.pdf"; pdf.write_bytes(b"%PDF-1.4\nlocal\n%%EOF")
    app = create_app(str(tool / "app.db"), str(tool / "settings.json"))
    app.config["SETTINGS"].update(image_scan_roots=[str(root)], comic_detection_mode="roots",
                                   comic_scan_roots=[str(root / "comics")])
    bdb = app.config["BOOK_DB"]
    before = {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in root.rglob("*") if path.is_file()}
    _scan(tool, app)
    assert {book["path"] for book in bdb.list()} == {str(comic), str(pdf)}
    assert bdb.get_by_path(str(photos)) is None  # 范围外目录从未成书，不伪造排除书籍记录。
    pdf_book = bdb.get_by_path(str(pdf))
    assert pdf_book["kind"] == "pdf" and pdf_book["status"] == "active"
    response = app.test_client().post(f"/api/book_folder_exclude/{bdb.get_by_path(str(comic))['id']}", json={})
    bdb.set_personal(bdb.get_by_path(str(comic))["id"], {"rating": 5})
    assert response.status_code == 200 and response.json["book"]["status"] == "excluded"
    assert bdb.get_by_path(str(comic))["rating"] == 5
    assert not bdb.list({"kind": "folder"})
    assert bdb.get(pdf_book["id"])["status"] == "active"
    assert app.config["SETTINGS"].get("comic_exclude_paths") == [os.path.realpath(comic)]
    assert {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in root.rglob("*") if path.is_file()} == before
    client = app.test_client()
    bad = client.post("/api/settings/update", json={"field": "comic_include_paths", "value": [str(tmp_path / "outside")]})
    assert bad.status_code == 400
    assert client.post("/api/settings/update", json={"field": "comic_exclude_paths", "value": []}).status_code == 200
    assert client.post("/api/settings/update", json={"field": "comic_include_paths", "value": [str(photos)]}).status_code == 200
    _scan(tool, app)
    assert {book["path"] for book in bdb.list()} == {str(comic), str(photos), str(pdf)}


def test_comic_rule_settings_roundtrip_full_backup(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "runtime"))
    root = tmp_path / "media"; root.mkdir()
    comic = _make_book(root, "comics/book")
    photos = _make_book(root, "photos/wallpapers")
    app = create_app(str(tmp_path / "tool" / "app.db"), str(tmp_path / "tool" / "settings.json"))
    app.config["SETTINGS"].update(image_scan_roots=[str(root)])
    client = app.test_client()
    values = {"comic_detection_mode": "roots", "comic_scan_roots": [str(root / "comics")],
              "comic_include_paths": [str(photos)], "comic_exclude_paths": [str(comic)]}
    for field, value in values.items():
        response = client.post("/api/settings/update", json={"field": field, "value": value})
        assert response.status_code == 200, response.get_data(as_text=True)
    assert client.post("/api/export_full").status_code == 200
    with zipfile.ZipFile(data_file("TGL全量导出.zip")) as archive:
        settings = json.loads(archive.read("TGL全量导出.json"))["settings"]
    for field, value in values.items():
        assert settings[field] == value
    app.config["SETTINGS"].update(comic_detection_mode="auto", comic_scan_roots=[], comic_include_paths=[], comic_exclude_paths=[])
    assert client.post("/api/import_full").status_code == 200
    for field, value in values.items():
        assert app.config["SETTINGS"].get(field) == value


def test_book_kind_tabs_group_comic_and_keep_filter(tmp_path):
    from tgl.core.db import GameDB as DB
    db = DB(":memory:")
    bdb = BookDB(db.conn)
    rows = [("folder", "/lib/a", "active"), ("cbz", "/lib/b.cbz", "active"),
            ("pdf", "/lib/c.pdf", "active"), ("cbr", "/lib/d.cbr", "unsupported"),
            ("cbz", "/lib/bad.cbz", "error"), ("pdf", "/lib/bad.pdf", "error")]
    for kind, path, status in rows:
        db.conn.execute("INSERT INTO books(kind,path,parent_path,title,status,created_at,updated_at) VALUES(?,?,?,?,?,0,0)",
                        (kind, path, "/lib", os.path.basename(path), status))

    def paths(**filters):
        items, total = bdb.list(filters, page=1, per_page=50)
        return {b["path"] for b in items}, total

    assert paths(kind="comic") == ({"/lib/a", "/lib/b.cbz"}, 2)
    assert paths(kind="pdf") == ({"/lib/c.pdf"}, 1)
    assert paths(kind="comic", reading="error") == ({"/lib/bad.cbz"}, 1)
    assert paths(kind="pdf", reading="error") == ({"/lib/bad.pdf"}, 1)
    assert paths(kind="cbr") == ({"/lib/d.cbr"}, 1)
    assert paths(kind="") == ({"/lib/a", "/lib/b.cbz", "/lib/c.pdf"}, 3)
    db.close()
