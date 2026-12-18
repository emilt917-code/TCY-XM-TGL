import errno
import json
import os

import pytest

from tgl.core import image_trash, trash as game_trash
from tgl.web.app import create_app


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    root = tmp_path / "media"
    root.mkdir()
    app.config["SETTINGS"].update(image_scan_roots=[str(root)])
    return app, root


def _meta(path, title="图片"):
    stat = path.stat()
    return {"path": str(path), "folder_name": path.parent.name, "title": title,
            "size_bytes": stat.st_size, "file_mtime": stat.st_mtime,
            "format": path.suffix.lstrip("."), "width": 10, "height": 20}


def _image(app, root, name="single.jpg", title="单图"):
    path = root / name
    path.write_bytes(name.encode())
    iid = app.config["IMAGE_DB"].upsert(_meta(path, title))
    return iid, path


def _folder_book(app, root, name="Book"):
    folder = root / name
    folder.mkdir()
    images = []
    ids = []
    for index in range(2):
        path = folder / f"{index + 1:02d}.jpg"
        path.write_bytes(f"page-{index}".encode())
        meta = _meta(path, f"页 {index + 1}")
        ids.append(app.config["IMAGE_DB"].upsert(meta))
        images.append(meta)
    (folder / "notes.txt").write_text("保留在整本目录内", encoding="utf-8")
    (folder / "save.dat").write_bytes(b"unrelated-but-inside-book")
    app.config["BOOK_DB"].rebuild(images, [str(root)])
    book = app.config["BOOK_DB"].get_by_path(str(folder))
    return book, ids


def test_single_record_delete_restore_rescan_and_purge(tmp_path, monkeypatch):
    app, root = _app(tmp_path, monkeypatch)
    idb = app.config["IMAGE_DB"]
    iid, path = _image(app, root)
    idb.set_personal(iid, title_manual="手写标题", rating=5, favorite=True, notes="保留")
    collection = app.config["IMAGE_ORGANIZATION"].create_collection("合集", "images")
    app.config["IMAGE_ORGANIZATION"].add_items(collection, "images", [iid])
    client = app.test_client()
    result = client.post(f"/api/image_delete/image/{iid}", json={"delete_files": False, "request_id": "once"}).get_json()
    assert result["ok"] and path.exists() and idb.get(iid)["status"] == "deleted"
    assert idb.list()[1] == 0 and idb.stats()["total"] == 0 and idb.export_personal() == []
    assert app.config["IMAGE_ORGANIZATION"].export_data()["image_collections"][0]["items"] == []
    assert client.get(f"/image/{iid}").status_code == 302
    assert client.get(f"/image/{iid}/file").status_code == 404
    assert client.get(f"/image_cover/{iid}").status_code == 404
    assert "图片回收站（1）" in client.get("/settings").get_data(as_text=True)
    duplicate = client.post(f"/api/image_delete/image/{iid}", json={"delete_files": True, "request_id": "once"}).get_json()
    assert duplicate["ok"] and duplicate["duplicate"] and path.exists()
    idb.refresh_scan_tags(str(path), [])
    assert idb.get(iid)["status"] == "deleted"
    idb.upsert(_meta(path))
    assert idb.get(iid)["status"] == "deleted"
    assert client.post("/api/image_trash_restore", data={"id": result["id"]}).get_json()["ok"]
    restored = idb.get(iid)
    assert restored["status"] == "active" and restored["title"] == "手写标题" and restored["rating"] == 5 and restored["favorite"]
    assert app.config["IMAGE_ORGANIZATION"].memberships("images", iid)[0]["name"] == "合集"
    again = client.post(f"/api/image_delete/image/{iid}", json={"delete_files": False}).get_json()
    assert client.post("/api/image_trash_purge", data={"id": again["id"]}).get_json()["ok"]
    assert idb.get(iid) is None
    assert app.config["IMAGE_ORGANIZATION"].memberships("images", iid) == []


def test_single_file_restore_conflict_and_unrelated_files(tmp_path, monkeypatch):
    app, root = _app(tmp_path, monkeypatch)
    idb = app.config["IMAGE_DB"]
    iid, path = _image(app, root)
    other = root / "other.jpg"
    other.write_bytes(b"other")
    client = app.test_client()
    preview = client.get(f"/api/image_delete/image/{iid}").get_json()
    assert preview["can_delete_files"] and len(preview["files"]) == 1 and preview["files"][0]["path"] == str(path)
    result = client.post(f"/api/image_delete/image/{iid}", json={"delete_files": True}).get_json()
    assert result["ok"] and not path.exists() and other.read_bytes() == b"other"
    path.write_bytes(b"new-file")
    conflict = client.post("/api/image_trash_restore", data={"id": result["id"]})
    assert conflict.status_code == 400 and path.read_bytes() == b"new-file"
    path.unlink()
    assert client.post("/api/image_trash_restore", data={"id": result["id"]}).get_json()["ok"]
    assert path.read_bytes() == b"single.jpg" and idb.get(iid)["status"] == "active"


def test_folder_book_cascade_restore_and_purge(tmp_path, monkeypatch):
    app, root = _app(tmp_path, monkeypatch)
    bdb = app.config["BOOK_DB"]
    idb = app.config["IMAGE_DB"]
    book, image_ids = _folder_book(app, root)
    sibling, _ = _image(app, root, "sibling.jpg")
    collection = app.config["IMAGE_ORGANIZATION"].create_collection("阅读", "books", "reading")
    app.config["IMAGE_ORGANIZATION"].add_items(collection, "books", [book["id"]])
    client = app.test_client()
    preview = client.get(f"/api/image_delete/book/{book['id']}").get_json()
    assert preview["kind"] == "folder" and preview["member_count"] == 2
    assert preview["extra_files_total"] == 2 and {x["relative"] for x in preview["extra_files"]} == {"notes.txt", "save.dat"}
    result = client.post(f"/api/image_delete/book/{book['id']}", json={"delete_files": True}).get_json()
    assert result["ok"] and not (root / "Book").exists()
    assert bdb.get(book["id"])["status"] == "deleted" and all(idb.get(i)["status"] == "deleted" for i in image_ids)
    assert idb.get(sibling)["status"] == "active" and (root / "sibling.jpg").exists()
    assert client.post("/api/image_trash_restore", data={"id": result["id"]}).get_json()["ok"]
    assert (root / "Book" / "notes.txt").exists() and (root / "Book" / "save.dat").exists()
    assert bdb.get(book["id"])["status"] == "active" and all(idb.get(i)["status"] == "active" for i in image_ids)
    again = client.post(f"/api/image_delete/book/{book['id']}", json={"delete_files": False}).get_json()
    assert client.post("/api/image_trash_purge", data={"id": again["id"]}).get_json()["ok"]
    assert bdb.get(book["id"]) is None and all(idb.get(i) is None for i in image_ids)
    assert app.config["IMAGE_ORGANIZATION"].memberships("books", book["id"]) == []


@pytest.mark.parametrize("suffix,status", [(".cbz", "active"), (".pdf", "active"), (".cbr", "unsupported")])
def test_file_books_only_move_current_document(tmp_path, monkeypatch, suffix, status):
    app, root = _app(tmp_path, monkeypatch)
    bdb = app.config["BOOK_DB"]
    path = root / f"book{suffix}"
    path.write_bytes(b"document")
    bdb.conn.execute("INSERT INTO books(kind,path,parent_path,title,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                     (suffix[1:], str(path), str(root), "文档", status, 1, 1))
    bdb.conn.commit()
    book = bdb.get_by_path(str(path))
    preview = app.test_client().get(f"/api/image_delete/book/{book['id']}").get_json()
    assert preview["can_delete_files"] and len(preview["files"]) == 1 and not preview["files"][0]["is_dir"]
    result = app.test_client().post(f"/api/image_delete/book/{book['id']}", json={"delete_files": True}).get_json()
    assert result["ok"] and not path.exists()
    assert app.test_client().post("/api/image_trash_restore", data={"id": result["id"]}).get_json()["ok"]
    assert path.read_bytes() == b"document" and bdb.get(book["id"])["status"] == status


def test_move_and_database_failures_roll_back_sources(tmp_path, monkeypatch):
    app, root = _app(tmp_path, monkeypatch)
    idb = app.config["IMAGE_DB"]
    bdb = app.config["BOOK_DB"]
    iid, path = _image(app, root)
    preview = image_trash.delete_preview("image", idb.get(iid), [str(root)], bdb)
    real_rename = image_trash.os.rename
    monkeypatch.setattr(image_trash.os, "rename", lambda *a: (_ for _ in ()).throw(OSError("injected move")))
    with pytest.raises(ValueError, match="已回滚"):
        image_trash.move_to_trash("image", idb.get(iid), preview["files"], idb, bdb)
    assert path.exists() and idb.get(iid)["status"] == "active" and image_trash.list_items() == []
    monkeypatch.setattr(image_trash.os, "rename", real_rename)
    monkeypatch.setattr(image_trash, "_soft_delete", lambda *a: (_ for _ in ()).throw(RuntimeError("injected db")))
    with pytest.raises(ValueError, match="已回滚"):
        image_trash.move_to_trash("image", idb.get(iid), preview["files"], idb, bdb)
    assert path.read_bytes() == b"single.jpg" and idb.get(iid)["status"] == "active"


def test_restore_database_failure_returns_file_to_trash(tmp_path, monkeypatch):
    app, root = _app(tmp_path, monkeypatch)
    idb, bdb = app.config["IMAGE_DB"], app.config["BOOK_DB"]
    iid, path = _image(app, root)
    preview = image_trash.delete_preview("image", idb.get(iid), [str(root)], bdb)
    tid = image_trash.move_to_trash("image", idb.get(iid), preview["files"], idb, bdb)
    monkeypatch.setattr(image_trash, "_restore_records", lambda *a: (_ for _ in ()).throw(RuntimeError("restore db")))
    with pytest.raises(ValueError, match="恢复失败"):
        image_trash.restore(tid, idb, bdb)
    assert not path.exists() and image_trash._read_manifest(tid)["state"] == "error"


def test_cross_volume_copy_verify_and_interrupted_manifest_preserves_both(tmp_path, monkeypatch):
    app, root = _app(tmp_path, monkeypatch)
    idb, bdb = app.config["IMAGE_DB"], app.config["BOOK_DB"]
    iid, path = _image(app, root)
    preview = image_trash.delete_preview("image", idb.get(iid), [str(root)], bdb)
    real_rename = image_trash.os.rename
    def cross(a, b):
        raise OSError(errno.EXDEV, "cross-device")
    monkeypatch.setattr(image_trash.os, "rename", cross)
    tid = image_trash.move_to_trash("image", idb.get(iid), preview["files"], idb, bdb)
    assert not path.exists() and idb.get(iid)["status"] == "deleted"
    data = image_trash._read_manifest(tid)
    data["state"] = "moving"
    path.write_bytes(b"new-source-must-survive")
    image_trash._write_manifest(image_trash._entry_dir(tid), data)
    image_trash.recover_interrupted()
    recovered = image_trash._read_manifest(tid)
    assert recovered["state"] == "error" and recovered["files"][0]["moved"]
    assert path.read_bytes() == b"new-source-must-survive"
    assert os.path.isfile(recovered["files"][0]["stored"])
    with pytest.raises(ValueError, match="原路径已存在"):
        image_trash.restore(tid, idb, bdb)
    monkeypatch.setattr(image_trash.os, "rename", real_rename)


def test_outside_root_and_injection_rejected_record_only_allowed(tmp_path, monkeypatch):
    app, root = _app(tmp_path, monkeypatch)
    idb = app.config["IMAGE_DB"]
    outside = tmp_path / "outside"
    outside.mkdir()
    iid, path = _image(app, outside)
    client = app.test_client()
    assert client.post(f"/api/image_delete/image/{iid}", json={"delete_files": True}).status_code == 400
    assert path.exists()
    assert client.post(f"/api/image_delete/image/{iid}", json={"delete_files": False}).get_json()["ok"]
    for bad in ("../x_image", "/tmp/x_image", "x_video", "x_image/../y"):
        assert client.post("/api/image_trash_purge", data={"id": bad}).status_code == 400
    with pytest.raises(ValueError):
        game_trash._entry_path("something_image")
    assert all(not item.get("orphan") for item in game_trash.list_items())


def test_purge_cleans_only_tool_caches_and_active_record_is_safe(tmp_path, monkeypatch):
    app, root = _app(tmp_path, monkeypatch)
    idb, bdb = app.config["IMAGE_DB"], app.config["BOOK_DB"]
    iid, path = _image(app, root)
    thumb = tmp_path / "tool" / "image_thumbs" / f"image_{iid}_x.jpg"
    thumb.parent.mkdir(parents=True, exist_ok=True)
    thumb.write_bytes(b"thumb")
    wallpaper = tmp_path / "tool" / "wallpaper" / f"image_{iid}.png"
    wallpaper.parent.mkdir(parents=True, exist_ok=True)
    wallpaper.write_bytes(b"wallpaper")
    idb.set_scan_result(iid, status="ok", path=str(thumb))
    tid = image_trash.move_to_trash("image", idb.get(iid), [], idb, bdb)
    # 模拟记录已另行恢复：旧清单不得删除记录或其新缓存。
    idb.conn.execute("UPDATE images SET status='active' WHERE id=?", (iid,))
    idb.conn.commit()
    image_trash.purge(tid, idb, bdb)
    assert idb.get(iid)["status"] == "active" and thumb.exists() and wallpaper.exists()
    again = image_trash.move_to_trash("image", idb.get(iid), [], idb, bdb)
    image_trash.purge(again, idb, bdb)
    assert idb.get(iid) is None and not thumb.exists() and not wallpaper.exists() and path.exists()
