import hashlib
import io
import os
import zipfile
import threading

import pytest
from PIL import Image

from tgl.core import comic_archive
from tgl.core.book_db import BookDB
from tgl.core.book_covers import BookCoverRunner
from tgl.core.comic_archive import inspect_cbz, read_cbz_page
from tgl.core.db import GameDB
from tgl.core.image_db import ImageDB
from tgl.core.image_scanner import ImageScanRunner
from tgl.core.settings import Settings
from tgl.web.app import create_app


def _image_bytes(color="navy", size=(80, 120)):
    output = io.BytesIO()
    Image.new("RGB", size, color).save(output, format="JPEG")
    return output.getvalue()


def _cbz(path, names=("1.jpg", "2.jpg", "10.jpg"), color="navy"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in names:
            archive.writestr(name, _image_bytes(color))
        archive.writestr("notes.txt", "not a page")
    return path


def _setup(tmp_path):
    root = tmp_path / "source"; root.mkdir()
    tool = tmp_path / "tool"; tool.mkdir()
    conn = GameDB(str(tool / "db.sqlite")).conn
    idb = ImageDB(conn); bdb = BookDB(conn)
    settings = Settings(str(tool / "settings.json")); settings.update(image_scan_roots=[str(root)])
    return root, tool, idb, bdb, settings


def _scan(tool, idb, bdb, settings):
    runner = ImageScanRunner(idb, settings, lambda name: str(tool / name), book_db=bdb)
    runner.start(); runner._thread.join(20)
    assert not runner._thread.is_alive()
    assert runner.status()["status"] == "ready", runner.status()
    return runner


def test_cbz_natural_pages_single_member_read_and_no_extraction(tmp_path):
    path = _cbz(tmp_path / "book.cbz")
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    info = inspect_cbz(path)
    assert info["pages"] == ["1.jpg", "2.jpg", "10.jpg"] and not info["error"]
    data, mime = read_cbz_page(path, "2.jpg")
    assert mime == "image/jpeg" and data == _image_bytes()
    with pytest.raises(ValueError): read_cbz_page(path, "../2.jpg")
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert [item.name for item in tmp_path.iterdir()] == ["book.cbz"]


@pytest.mark.parametrize("members", [
    ["../evil.jpg", "1.jpg"], ["/absolute.jpg", "1.jpg"], ["C:\\evil.jpg", "1.jpg"],
    ["1.jpg", "1.jpg"], ["A.jpg", "a.jpg"],
])
def test_cbz_rejects_traversal_absolute_and_duplicate_pages(tmp_path, members):
    path = tmp_path / "bad.cbz"
    with zipfile.ZipFile(path, "w") as archive:
        for name in members:
            archive.writestr(name, _image_bytes())
    assert inspect_cbz(path)["pages"] == []
    assert inspect_cbz(path)["error"]


def test_cbz_raw_member_path_guard_rejects_dot_segments():
    for name in ("./1.jpg", "../1.jpg", "/1.jpg", "C:\\1.jpg"):
        with pytest.raises(ValueError):
            comic_archive._safe_name(name)


def test_cbz_rejects_symlink_encryption_ratio_size_and_pixel_limits(tmp_path, monkeypatch):
    path = tmp_path / "bad.cbz"
    with zipfile.ZipFile(path, "w") as archive:
        info = zipfile.ZipInfo("link.jpg"); info.external_attr = 0o120777 << 16
        archive.writestr(info, b"target")
    assert "符号链接" in inspect_cbz(path)["error"]
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("1.jpg", _image_bytes())
    raw = bytearray(path.read_bytes())
    central = raw.index(b"PK\x01\x02")
    raw[central + 8:central + 10] = (int.from_bytes(raw[central + 8:central + 10], "little") | 1).to_bytes(2, "little")
    path.write_bytes(raw)
    assert "加密" in inspect_cbz(path)["error"]
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("huge.jpg", b"0" * (2 * 1024 * 1024))
    assert "压缩比" in inspect_cbz(path)["error"]
    path = _cbz(tmp_path / "small.cbz")
    monkeypatch.setattr(comic_archive, "MAX_PAGE_BYTES", 4)
    assert "超限" in inspect_cbz(path)["error"]
    monkeypatch.setattr(comic_archive, "MAX_PAGE_BYTES", 50 * 1024 * 1024)
    monkeypatch.setattr(comic_archive, "MAX_PIXELS", 10)
    with pytest.raises(ValueError, match="像素"):
        read_cbz_page(path, "1.jpg")


def test_cbz_corrupt_and_non_image_page_fail_clearly(tmp_path):
    path = tmp_path / "broken.cbz"; path.write_bytes(b"not a zip")
    assert inspect_cbz(path)["pages"] == []
    path = _cbz(tmp_path / "invalid-image.cbz", names=("1.jpg",))
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr("2.jpg", b"not an image")
    with pytest.raises(OSError): read_cbz_page(path, "2.jpg")


def test_scan_cbz_good_bad_and_cbr_do_not_block_each_other(tmp_path):
    root, tool, idb, bdb, settings = _setup(tmp_path)
    good = _cbz(root / "good.cbz")
    bad = tmp_path / "bad-source.cbz"
    with zipfile.ZipFile(bad, "w") as archive: archive.writestr("../bad.jpg", _image_bytes())
    bad.replace(root / "bad.cbz")
    (root / "external.cbr").write_bytes(b"Rar! not decoded")
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in root.iterdir()}
    runner = _scan(tool, idb, bdb, settings)
    assert bdb.get_by_path(str(good))["status"] == "active"
    assert bdb.get_by_path(str(root / "bad.cbz"))["status"] == "error"
    assert bdb.get_by_path(str(root / "external.cbr"))["status"] == "unsupported"
    assert len(bdb.list({"reading": "error"})) == 1
    assert len(bdb.list({"kind": "cbz", "reading": "error"})) == 1
    assert bdb.list({"kind": "folder", "reading": "error"}) == []
    assert bdb.list({"kind": "cbr", "reading": "error"}) == []
    assert len(bdb.list({"kind": "cbr"})) == 1
    assert runner.status()["cbz_failed"] == 1 and runner.status()["cbr_books"] == 1
    assert {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in root.iterdir()} == before
    assert bdb.rebuild_cbz([str(good)], [str(root)])["cbz_skipped"] == 1


def test_cbz_routes_progress_and_changed_archive_requires_rescan(tmp_path):
    root, tool, idb, bdb, settings = _setup(tmp_path)
    path = _cbz(root / "阅读.cbz")
    app = create_app(str(tool / "app.sqlite"), str(tool / "app-settings.json"))
    app.config["SETTINGS"].update(image_scan_roots=[str(root)])
    books = app.config["BOOK_DB"]
    _scan(tool, app.config["IMAGE_DB"], books, app.config["SETTINGS"])
    client = app.test_client()
    book = books.get_by_path(str(path))
    assert client.get("/books?kind=cbz").status_code == 200
    assert client.get(f"/book/{book['id']}").status_code == 200
    assert client.get(f"/book/{book['id']}/page/1").status_code == 200
    assert client.get(f"/book/{book['id']}/page/0").status_code == 404
    assert client.get(f"/book/{book['id']}/page/4").status_code == 404
    progress = client.post(f"/api/book_progress/{book['id']}", json={"page": 2, "settings": {"direction": "rtl"}})
    assert progress.json["book"]["current_page"] == 1
    books.set_personal(book["id"], {"rating": 5})
    path.write_bytes(b"temporarily broken")
    os.utime(path, (path.stat().st_mtime + 5, path.stat().st_mtime + 5))
    _scan(tool, app.config["IMAGE_DB"], books, app.config["SETTINGS"])
    broken = books.get(book["id"])
    assert broken["status"] == "error" and broken["current_page"] == 1
    assert broken["rating"] == 5 and broken["direction"] == "rtl"
    assert client.get(f"/book/{book['id']}/page/1").status_code == 404
    _cbz(path, names=("1.jpg", "2.jpg"), color="green")
    os.utime(path, (path.stat().st_mtime + 5, path.stat().st_mtime + 5))
    assert client.get(f"/book/{book['id']}/page/1").status_code == 404
    _scan(tool, app.config["IMAGE_DB"], books, app.config["SETTINGS"])
    refreshed = books.get(book["id"])
    assert refreshed["page_count"] == 2 and refreshed["rating"] == 5
    assert refreshed["current_page"] == 1 and refreshed["direction"] == "rtl"
    assert client.get(f"/book/{book['id']}/page/2").status_code == 200


def test_cbr_external_open_is_explicit_and_mocked(tmp_path, monkeypatch):
    root, tool, idb, bdb, settings = _setup(tmp_path)
    path = root / "external.cbr"; path.write_bytes(b"Rar!")
    app = create_app(str(tool / "app.sqlite"), str(tool / "app-settings.json"))
    app.config["SETTINGS"].update(image_scan_roots=[str(root)])
    books = app.config["BOOK_DB"]
    _scan(tool, app.config["IMAGE_DB"], books, app.config["SETTINGS"])
    book = books.get_by_path(str(path))
    calls = []
    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.setattr("subprocess.Popen", lambda command, **kwargs: calls.append(command))
    response = app.test_client().post(f"/api/book_open_external/{book['id']}")
    assert response.status_code == 200 and calls == [["open", str(path)]]
    assert app.test_client().get(f"/book/{book['id']}").status_code == 302
    books.set_personal(book["id"], {"rating": 5, "notes": "外部阅读器"})
    backup = books.export_personal()
    books.set_personal(book["id"], {"rating": 0, "notes": ""})
    assert books.restore_personal(backup)["updated"] == 1
    restored = books.get(book["id"])
    assert restored["rating"] == 5 and restored["notes"] == "外部阅读器"
    assert restored["status"] == "unsupported" and restored["current_page"] == 0
    assert not restored["completed"] and not restored["last_read_at"]


def test_cover_cancel_during_decode_does_not_write_completion_or_temp(tmp_path):
    root, tool, idb, bdb, settings = _setup(tmp_path)
    path = _cbz(root / "cancel.cbz")
    _scan(tool, idb, bdb, settings)
    book = bdb.get_by_path(str(path))
    started = threading.Event(); release = threading.Event()
    class BlockingRunner(BookCoverRunner):
        def _open_first_page(self, current):
            started.set(); release.wait(3)
            return super()._open_first_page(current)
    runner = BlockingRunner(bdb, lambda name: str(tool / name))
    runner.ensure(book["id"])
    assert started.wait(2)
    runner.cancel(book["id"])
    release.set(); runner._thread.join(5)
    assert not runner._thread.is_alive()
    assert bdb.get(book["id"])["cover_status"] == "pending"
    assert not list((tool / "book_covers").glob("*.tmp"))
    assert not list((tool / "book_covers").glob("*.jpg"))


def test_nested_roots_do_not_duplicate_cbz_counts(tmp_path):
    root, tool, idb, bdb, settings = _setup(tmp_path)
    path = _cbz(root / "book.cbz")
    first = bdb.rebuild_cbz([str(path)], [str(root)])
    assert first["cbz_books"] == 1 and first["cbz_skipped"] == 0
    second = bdb.rebuild_cbz([str(path), str(path)], [str(root)])
    # cbz_books 是可读总数，不是新增数；重复路径只计一本、两次跳过。
    assert second["cbz_books"] == 1 and second["cbz_skipped"] == 2


def test_bookshelf_pagination_and_kind_filter(tmp_path):
    root, tool, idb, bdb, settings = _setup(tmp_path)
    images = []
    for index in range(25):
        for page in (1, 2):
            path = root / f"book-{index:02d}" / f"{page}.jpg"
            images.append({"path": str(path), "file_mtime": 1, "size_bytes": 2})
    bdb.rebuild(images, [str(root)])
    items, total = bdb.list(page=2, per_page=12)
    assert total == 25 and len(items) == 12
    assert len(bdb.list(page=3, per_page=12)[0]) == 1
    _cbz(root / "archive.cbz")
    bdb.rebuild_cbz([str(root / "archive.cbz")], [str(root)])
    assert len(bdb.list({"kind": "cbz"})) == 1
    assert len(bdb.list({"kind": "folder"})) == 25
