import json
import os
import sqlite3

import pytest
from PIL import Image

from tgl.core.book_db import BookDB, natural_key
from tgl.core.db import GameDB
from tgl.core.image_db import ImageDB
from tgl.core.image_scanner import ImageScanRunner
from tgl.core.settings import Settings
from tgl.web.app import create_app


@pytest.fixture
def book_setup(tmp_path):
    root = tmp_path / "media"
    tool = tmp_path / "tool"
    root.mkdir(); tool.mkdir()
    db = GameDB(str(tool / "db.sqlite"))
    idb = ImageDB(db.conn); bdb = BookDB(db.conn)
    settings = Settings(str(tool / "settings.json")); settings.update(image_scan_roots=[str(root)])
    return root, tool, db, idb, bdb, settings


def _scan(tool, idb, bdb, settings):
    runner = ImageScanRunner(idb, settings, lambda name: str(tool / name), book_db=bdb)
    runner.start(); runner._thread.join(20)
    assert not runner._thread.is_alive()
    assert runner.status()["status"] == "ready", runner.status()
    return runner


def _book(root, name, files=("1.jpg", "2.jpg", "10.jpg")):
    directory = root / name; directory.mkdir(parents=True, exist_ok=True)
    for i, filename in enumerate(files):
        Image.new("RGB", (80 + i * 10, 120), (20 + i * 30, 80, 130)).save(directory / filename)
    return directory


def test_scan_folder_books_natural_order_and_source_unchanged(book_setup):
    root, tool, db, idb, bdb, settings = book_setup
    first = _book(root, "系列/第一册")
    second = _book(root, "系列/第二册", files=("02.png", "01.png"))
    Image.new("RGB", (10, 20)).save(root / "single.jpg")
    (first / "notes.txt").write_text("附件不是页")
    before = {str(p): (p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()}
    runner = _scan(tool, idb, bdb, settings)
    books = bdb.list()
    assert len(books) == 2
    assert bdb.get_by_path(str(root / "系列")) is None
    assert [os.path.basename(p) for p in bdb.get_by_path(str(first))["pages"]] == ["1.jpg", "2.jpg", "10.jpg"]
    assert runner.status()["books"] == 2
    assert {str(p): (p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()} == before
    assert natural_key("第2话") < natural_key("第10话")


def test_book_progress_modes_validation_and_rescan_preserves_personal(book_setup):
    root, tool, db, idb, bdb, settings = book_setup
    directory = _book(root, "书")
    _scan(tool, idb, bdb, settings)
    book = bdb.get_by_path(str(directory))
    bdb.set_personal(book["id"], {"title_manual": "手写书名", "rating": 5, "favorite": True, "notes": "笔记", "tags_manual": ["漫画"]})
    saved = bdb.set_progress(book["id"], page=2, settings={"reader_mode": "continuous", "fit_mode": "width", "direction": "rtl", "double_page": True})
    assert saved["current_page"] == 1 and saved["direction"] == "rtl"
    with pytest.raises(ValueError): bdb.set_progress(book["id"], page=4)
    with pytest.raises(ValueError): bdb.set_progress(book["id"], page=True)
    with pytest.raises(ValueError): bdb.set_progress(book["id"], settings={"reader_mode": "webtoon"})
    _scan(tool, idb, bdb, settings)
    same = bdb.get(book["id"])
    assert same["title"] == "手写书名" and same["rating"] == 5 and same["current_page"] == 1
    assert same["reader_mode"] == "continuous" and same["tags"] == ["漫画"]
    assert bdb.list({"reading": "reading"})[0]["id"] == book["id"]
    bdb.set_progress(book["id"], completed=True)
    assert bdb.list({"reading": "completed"})[0]["id"] == book["id"]


def test_book_backup_restores_only_personal_and_reading_fields(book_setup):
    root, tool, db, idb, bdb, settings = book_setup
    directory = _book(root, "书")
    _scan(tool, idb, bdb, settings)
    book = bdb.get_by_path(str(directory))
    bdb.set_personal(book["id"], {"rating": 4, "tags_manual": ["短篇"]})
    bdb.set_progress(book["id"], page=3, settings={"direction": "rtl", "double_page": True})
    exported = bdb.export_personal()
    assert "page_paths" not in exported[0] and "cover_path" not in exported[0]
    bdb.set_personal(book["id"], {"rating": 0, "tags_manual": []})
    bdb.set_progress(book["id"], page=1, completed=False, settings={"direction": "ltr", "double_page": False})
    assert bdb.restore_personal(exported)["updated"] == 1
    restored = bdb.get(book["id"])
    assert restored["rating"] == 4 and restored["current_page"] == 2
    assert restored["direction"] == "rtl" and restored["double_page"] == 1
    assert restored["page_count"] == 3
    assert bdb.restore_personal([{"path": "/not-found"}])["missing"] == 1


def test_missing_and_unreadable_root_does_not_erase_book(book_setup):
    root, tool, db, idb, bdb, settings = book_setup
    directory = _book(root, "书")
    _scan(tool, idb, bdb, settings)
    book = bdb.get_by_path(str(directory))
    for path in directory.iterdir(): path.unlink()
    _scan(tool, idb, bdb, settings)
    assert bdb.get(book["id"])["status"] == "missing"
    _book(root, "书")
    _scan(tool, idb, bdb, settings)
    assert bdb.get(book["id"])["status"] == "active"
    settings.update(image_scan_roots=[str(root / "offline")])
    _scan(tool, idb, bdb, settings)
    assert bdb.get(book["id"])["status"] == "active"


def test_ambiguous_numbered_pages_kept_with_diagnostic(book_setup):
    root, tool, db, idb, bdb, settings = book_setup
    directory = _book(root, "歧义", files=("01.jpg", "1.png", "2.jpg"))
    _scan(tool, idb, bdb, settings)
    book = bdb.get_by_path(str(directory))
    assert book["page_count"] == 3 and "歧义" in book["scan_error"]


def test_book_routes_reader_source_boundary_and_progress(book_setup):
    root, tool, db, idb, bdb, settings = book_setup
    directory = _book(root, "Unicode 漫画")
    app = create_app(str(tool / "app.sqlite"), str(tool / "app-settings.json"))
    app.config["SETTINGS"].update(image_scan_roots=[str(root)])
    app_books = app.config["BOOK_DB"]
    _scan(tool, app.config["IMAGE_DB"], app_books, app.config["SETTINGS"])
    client = app.test_client()
    assert client.get("/books").status_code == 200
    book = app_books.get_by_path(str(directory))
    response = client.get(f"/book/{book['id']}")
    assert response.status_code == 200 and "连续纵向" in response.get_data(as_text=True)
    assert client.get(f"/book/{book['id']}/page/1").status_code == 200
    assert client.get(f"/book/{book['id']}/page/0").status_code == 404
    assert client.get(f"/book/{book['id']}/page/4").status_code == 404
    response = client.post(f"/api/book_progress/{book['id']}", json={"page": 2, "settings": {"reader_mode": "continuous"}})
    assert response.status_code == 200 and response.json["book"]["current_page"] == 1
    assert client.get(f"/book/{book['id']}").get_data(as_text=True).count("value=\"2\"") >= 1
    assert client.post(f"/api/book_progress/{book['id']}", json={"page": 99}).status_code == 400
    # 真实全量 ZIP：个人字段/阅读模式恢复，扫描页清单与封面不进入备份。
    import zipfile
    from tgl.core.paths import data_file
    client.post(f"/api/book_progress/{book['id']}", json={"page": 2, "settings": {"direction": "rtl"}})
    client.post(f"/api/book_personal/{book['id']}", json={"rating": 4, "tags_manual": ["短篇"]})
    exported = client.post("/api/export_full")
    assert exported.status_code == 200 and "书籍 1 本" in exported.json["message"]
    with zipfile.ZipFile(data_file("TGL全量导出.zip")) as archive:
        payload = json.loads(archive.read("TGL全量导出.json"))
    assert len(payload["books"]) == 1 and "page_paths" not in payload["books"][0]
    app_books.set_personal(book["id"], {"rating": 0, "tags_manual": []})
    app_books.set_progress(book["id"], page=1, settings={"direction": "ltr"})
    assert client.post("/api/import_full").status_code == 200
    restored = app_books.get(book["id"])
    assert restored["rating"] == 4 and restored["current_page"] == 1 and restored["direction"] == "rtl"
    # 即使数据库被污染，也不能从书籍页清单读出原目录之外的文件。
    outside = root.parent / "secret.jpg"; Image.new("RGB", (2, 2)).save(outside)
    app_books.conn.execute("UPDATE books SET page_paths=? WHERE id=?", (json.dumps([str(outside)]), book["id"])); app_books.conn.commit()
    assert client.get(f"/book/{book['id']}/page/1").status_code == 404


def test_image_view_switch_is_not_duplicated_in_page_header(book_setup):
    root, tool, *_ = book_setup
    app = create_app(str(tool / "nav.sqlite"), str(tool / "nav-settings.json"))
    app.config["SETTINGS"].update(image_scan_roots=[str(root)])
    client = app.test_client()
    for path, active in (("/images", "/images"), ("/books", "/books")):
        html = client.get(path).get_data(as_text=True)
        header = html.split('<section class="page-head">', 1)[1].split('</section>', 1)[0]
        assert 'href="/images"' not in header and 'href="/books"' not in header
        nav = html.split('<nav class="image-view-tabs"', 1)[1].split('</nav>', 1)[0]
        assert nav.count('href="/images"') == 1 and nav.count('href="/books"') == 1
        assert f'href="{active}">' in nav and nav.count('class="active"') == 1


def test_old_database_gets_book_schema_without_replacing_existing_images(book_setup):
    root, tool, db, idb, bdb, settings = book_setup
    directory = _book(root, "旧书")
    _scan(tool, idb, bdb, settings)
    before = idb.list()[1]
    migrated = BookDB(db.conn)
    assert migrated.list()[0]["title"] == "旧书"
    assert idb.list()[1] == before


def test_reader_toolbar_states_and_book_favorite_style(book_setup):
    root, tool, db, idb, bdb, settings = book_setup
    directory = _book(root, "标题很长的漫画")
    app = create_app(str(tool / "toolbar.sqlite"), str(tool / "toolbar-settings.json"))
    app.config["SETTINGS"].update(image_scan_roots=[str(root)])
    app_books = app.config["BOOK_DB"]
    _scan(tool, app.config["IMAGE_DB"], app_books, app.config["SETTINGS"])
    book = app_books.get_by_path(str(directory))
    client = app.test_client()
    html = client.get(f"/book/{book['id']}").get_data(as_text=True)
    assert 'title="双页：关（仅单页模式）"' in html
    assert 'title="页缩略图：关"' in html
    assert 'reader-toggle-label' not in html
    assert 'title="跳转到输入页码"' in html
    assert '单页和双页均生效' in html
    assert "连续纵向无需双页" in html
    assert "单页':'连续纵向'" in html
    shelf = client.get("/books?favorite=1").get_data(as_text=True)
    assert 'class="fenable image-favorite-filter"' in shelf
    assert 'data-icon="ph:heart-fill"' in shelf
    from pathlib import Path
    style = (Path(__file__).parents[1] / "tgl/web/static/style.css").read_text(encoding="utf-8")
    assert "white-space:normal;overflow:visible;text-overflow:clip;overflow-wrap:anywhere" in style
    assert ".reader-tools .icon-btn .ic,.reader-tools .icon-btn .ic svg { width:22px;height:22px; }" in style


def test_books_kind_tabs_and_icon_only_toolbar(book_setup):
    root, tool, db, idb, bdb, settings = book_setup
    _book(root, "alpha")
    app = create_app(str(tool / "tabs.sqlite"), str(tool / "tabs-settings.json"))
    app.config["SETTINGS"].update(image_scan_roots=[str(root)])
    _scan(tool, app.config["IMAGE_DB"], app.config["BOOK_DB"], app.config["SETTINGS"])
    client = app.test_client()
    html = client.get("/books?kind=comic").get_data(as_text=True)
    assert 'class="book-kind-tabs"' in html
    assert '<input type="hidden" name="kind" value="comic">' in html
    assert 'name="kind"><option' not in html  # 类型只由分段标签承载，不再与下拉重复
    assert '只看漫画：文件夹与 CBZ，不含 PDF' in html
    assert '只看 PDF，不含漫画' in html
    assert 'aria-label="加入虚拟合集：alpha"' in html
    assert 'aria-label="开始阅读：alpha"' in html
    assert '> 开始阅读</a>' not in html and '> 加入合集</button>' not in html
    active = client.get("/books?kind=comic").get_data(as_text=True)
    assert 'href="/books?kind=pdf"' in active or 'kind=pdf' in active
    wall = client.get("/images").get_data(as_text=True)
    assert 'class="image-view-bar"' in wall
    assert 'aria-label="扫描图片"' in wall and 'aria-label="幻灯片"' in wall
    assert '> 扫描图片</button>' not in wall and '> 幻灯片</a>' not in wall
