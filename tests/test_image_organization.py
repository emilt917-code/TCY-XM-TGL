"""IMG-D 虚拟组织、组合标签、批量与阅读列表的隔离数据链回归。"""
import json

import pytest

from tgl.core.book_db import BookDB
from tgl.core.db import GameDB
from tgl.core.image_db import ImageDB
from tgl.core.image_organization import ImageOrganization, clean_tags
from tgl.web.app import create_app


@pytest.fixture
def bundle(tmp_path):
    from tgl.core.settings import Settings
    media = tmp_path / "media"
    media.mkdir()
    settings_path = tmp_path / "tool" / "settings.json"
    Settings(str(settings_path)).update(image_scan_roots=[str(media)])
    app = create_app(str(tmp_path / "tool" / "test.db"), str(settings_path))
    idb = app.config["IMAGE_DB"]
    bdb = app.config["BOOK_DB"]
    org = app.config["IMAGE_ORGANIZATION"]
    rows = []
    for i, tags in enumerate((["作者:甲", "系列:A"], ["作者:甲", "类型:壁纸"], ["作者:乙", "系列:A"]), 1):
        rows.append(idb.upsert({"path": str(media / f"{i}.jpg"), "folder_name": "root", "title": f"{i}",
                                "size_bytes": 100+i, "file_mtime": i, "format": "jpg", "width": 1000,
                                "height": 1000+i, "tags": tags}))
    return app, app.test_client(), idb, bdb, org, rows


def test_namespace_validation_and_and_or_not(bundle):
    _app, client, idb, _bdb, _org, ids = bundle
    assert client.get("/images", query_string=[("tags", "作者:甲"), ("tags", "系列:A")]).data.count(b'class="image-card"') == 1
    assert client.get("/images", query_string=[("tags", "系列:A"), ("tags", "类型:壁纸"), ("tag_mode", "or")]).data.count(b'class="image-card"') == 3
    items, total = idb.list({"tags": ["作者:甲"], "tags_not": ["类型:壁纸"]}, per_page=60)
    assert total == 1 and items[0]["id"] == ids[0]
    items, total = idb.list({"tag_namespace": "作者"}, per_page=60)
    assert total == 3
    assert clean_tags(["作者:甲", "作者:甲", " 类型:壁纸 "]) == ["作者:甲", "类型:壁纸"]
    assert clean_tags(["作者:甲:乙:丙"]) == ["作者:甲:乙:丙"]  # 值内冒号保留，不额外猜测。
    with pytest.raises(ValueError):
        clean_tags(["作者:"])
    assert client.get("/images?tag_namespace=not%20valid").status_code == 200
    assert client.get("/images?tags=%E4%BD%9C%E8%80%85:").status_code == 200  # 非法标签降级为空条件，不让整墙 500。


def test_collection_multi_membership_type_and_page(bundle):
    _app, client, idb, _bdb, org, ids = bundle
    first = org.create_collection("合集一")
    second = org.create_collection("合集二")
    assert org.add_items(first, "images", ids)["added"] == 3
    assert org.add_items(second, "images", ids[:2])["added"] == 2
    assert org.add_items(first, "images", ids[:2])["existing"] == 2
    items, total = idb.list({"collection": second}, per_page=60)
    assert total == 2
    assert {item["name"] for item in org.memberships("images", ids[0])} == {"合集一", "合集二"}
    assert client.post(f"/api/image_collections/{first}/items", json={"target": "books", "item_ids": ids}).status_code == 400
    org.remove_item(second, "images", ids[0])
    assert org.list_collections("images")[1]["item_count"] == 1
    org.delete_collection(first)
    assert org.memberships("images", ids[0]) == []  # 上面已显式从合集二移除，删除合集一不能误删合集二其他成员。
    assert org.memberships("images", ids[1]) == [{"id": second, "name": "合集二", "kind": "collection", "target": "images"}]
    assert all(idb.get(i)["status"] == "active" for i in ids)


def test_batch_partial_results_duplicate_and_safe_undo(bundle):
    _app, client, idb, _bdb, _org, ids = bundle
    request = {"image_ids": [ids[0], 999999, ids[1]], "operation": "rating", "value": 4, "request_id": "batch-one"}
    response = client.post("/api/image_batch", json=request)
    data = response.get_json()
    assert response.status_code == 200 and data["succeeded"] == 2 and data["failed_ids"] == [999999]
    assert client.post("/api/image_batch", json=request).status_code == 400
    idb.set_personal(ids[1], rating=5)
    undo = client.post(f"/api/image_batch/{data['batch_id']}/undo", json={}).get_json()
    assert undo["undone"] == 1 and undo["skipped"] == 1
    assert idb.get(ids[0])["rating"] == 0 and idb.get(ids[1])["rating"] == 5
    assert client.post(f"/api/image_batch/{data['batch_id']}/undo", json={}).status_code == 400


def test_batch_tags_preserves_effective_and_does_not_overwrite_later_edit(bundle):
    _app, _client, idb, _bdb, org, ids = bundle
    result = org.batch(ids[:2], "tags_add", ["自定义:重点"], "tags-one")
    assert result["succeeded"] == 2
    assert idb.get(ids[0])["tags"] == ["作者:甲", "系列:A", "自定义:重点"]
    idb.set_personal(ids[1], tags_manual=["后续人工"])
    undo = org.undo(result["batch_id"])
    assert undo["undone"] == 1 and undo["skipped"] == 1
    assert idb.get(ids[0])["tags_manual"] == []
    assert idb.get(ids[0])["tags"] == ["作者:甲", "系列:A"]
    assert idb.get(ids[1])["tags"] == ["后续人工"]
    result = org.batch(ids[:1], "tags_remove", ["系列:A"], "tags-two")
    assert idb.get(ids[0])["tags"] == ["作者:甲"]
    org.undo(result["batch_id"])
    assert idb.get(ids[0])["tags"] == ["作者:甲", "系列:A"]


def test_scoped_batch_uses_complete_server_filter(bundle):
    _app, client, idb, _bdb, _org, ids = bundle
    data = client.post("/api/image_batch", json={"scope": "filtered", "filters": {"tags": ["系列:A"], "tags_not": ["作者:乙"]}, "operation": "favorite_on"}).get_json()
    assert data["ok"] and data["results"][0]["id"] == ids[0] and len(data["results"]) == 1
    assert idb.get(ids[0])["favorite"] == 1 and idb.get(ids[1])["favorite"] == 0
    assert client.post("/api/image_batch", json={"scope": "filtered", "filters": {"tags": ["不存在"]}, "operation": "favorite_on"}).status_code == 400


def _book(bdb, path, title, tags):
    bdb.conn.execute("INSERT INTO books(kind,path,title,page_count,status,tags_manual,created_at,updated_at) VALUES('folder',?,?,3,'active',?,1,1)", (path, title, json.dumps(tags, ensure_ascii=False)))
    bdb.conn.commit()
    return bdb.get_by_path(path)["id"]


def test_book_tags_and_reading_list_order_cross_format(bundle):
    _app, client, idb, bdb, org, _ids = bundle
    first = _book(bdb, "/media/folder", "第一本", ["系列:A", "作者:甲"])
    second = _book(bdb, "/media/a.cbz", "第二本", ["系列:A"])
    third = _book(bdb, "/media/a.pdf", "第三本", ["类型:PDF"])
    collection = org.create_collection("漫画", "books")
    org.add_items(collection, "books", [first, second])
    assert len(bdb.list({"collection": collection})) == 2
    assert [book["id"] for book in bdb.list({"tags": ["系列:A"], "tags_not": ["作者:甲"]})] == [second]
    reading = org.create_collection("今晚阅读", "books", "reading")
    org.add_items(reading, "books", [first, third, second])
    assert [book["id"] for book in bdb.list({"reading_list": reading})] == [first, third, second]
    assert bdb.list({"reading_list": reading}, page=1, per_page=12)[1] == 3
    assert org.reorder(reading, "books", second, "up")
    assert [book["id"] for book in bdb.list({"reading_list": reading})] == [first, second, third]
    assert not org.reorder(reading, "books", first, "up")
    page = client.get(f"/books?reading_list={reading}").data.decode()
    assert "阅读列表：今晚阅读" in page and "上移" in page
    assert client.post(f"/api/image_collections/{reading}/reorder", json={"target": "books", "item_id": second, "direction": "down"}).get_json()["ok"]
    smart_id = org.create_smart_folder("系列A排除甲", "books", {"tags": ["系列:A"], "tag_mode": "and", "tags_not": ["作者:甲"]})
    assert org.smart_folders("books")[0]["filters"]["tags"] == ["系列:A"]
    assert smart_id > 0
    assert client.get(f"/book/{third}?reading_list=not-an-int").status_code == 200
    cbr = _book(bdb, "/media/unsupported.cbr", "仅外部打开", [])
    bdb.conn.execute("UPDATE books SET kind='cbr',status='unsupported' WHERE id=?", (cbr,))
    bdb.conn.commit()
    assert org.add_items(reading, "books", [cbr]) == {"added": 0, "existing": 0, "invalid": [cbr]}


def test_reading_list_concurrent_append_positions_are_unique(bundle):
    from concurrent.futures import ThreadPoolExecutor
    _app, _client, _idb, bdb, org, _ids = bundle
    first = _book(bdb, "/media/concurrent-a", "并发A", [])
    second = _book(bdb, "/media/concurrent-b", "并发B", [])
    reading = org.create_collection("并发加入", "books", "reading")
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda book_id: org.add_items(reading, "books", [book_id]), [first, second]))
    positions = [row["position"] for row in org.conn.fetchall("SELECT position FROM image_collection_items WHERE collection_id=? ORDER BY position", (reading,))]
    assert positions == [0, 1]


def test_smart_folder_rules_and_backup_remap_by_path(bundle, tmp_path):
    _app, client, idb, bdb, org, ids = bundle
    book = _book(bdb, "/media/folder", "第一本", ["系列:A"])
    assert client.post("/api/image_smart_folders", json={"name": "作者甲壁纸", "target": "images", "filters": {"tag_namespace": "作者", "rating": "3", "unknown": "drop"}}).get_json()["ok"]
    assert client.post("/api/image_smart_folders", json={"name": "空", "target": "images", "filters": {}}).status_code == 400
    collection = org.create_collection("混合测试")
    org.add_items(collection, "images", ids[:2])
    reading = org.create_collection("阅读", "books", "reading")
    org.add_items(reading, "books", [book])
    exported = org.export_data()
    assert len(exported["image_collections"]) == 2 and exported["image_smart_folders"][0]["target"] == "images"
    other = GameDB(str(tmp_path / "other.db"))
    new_idb, new_bdb = ImageDB(other.conn), BookDB(other.conn)
    new_org = ImageOrganization(other.conn, new_idb, new_bdb)
    _book(new_bdb, "/media/folder", "第一本", ["系列:A"])
    # 新库 ID 可不同，恢复必须按 path 而不是旧整数 ID。
    for old_id in ids[:2]:
        image = idb.get(old_id)
        new_idb.upsert({key: image[key] for key in ("path", "folder_name", "title", "size_bytes", "file_mtime", "format", "width", "height", "tags")})
    result = new_org.restore_data(exported["image_collections"], exported["image_smart_folders"])
    assert result["items"] == 3 and result["smart_folders"] == 1
    new_collection = new_org.list_collections("images")[0]
    assert new_idb.list({"collection": new_collection["id"]}, per_page=60)[1] == 2
    assert new_bdb.list({"reading_list": new_org.list_collections("books", "reading")[0]["id"]})[0]["path"] == "/media/folder"


def test_full_zip_export_import_remaps_virtual_organization(tmp_path, monkeypatch):
    import zipfile
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "runtime"))
    app = create_app(str(tmp_path / "one" / "db.sqlite"), str(tmp_path / "one" / "settings.json"))
    idb, bdb, org = app.config["IMAGE_DB"], app.config["BOOK_DB"], app.config["IMAGE_ORGANIZATION"]
    image_id = idb.upsert({"path": "/media/export.png", "folder_name": "root", "title": "export", "size_bytes": 10, "file_mtime": 1, "format": "png", "width": 20, "height": 30, "tags": ["作者:甲"]})
    book_id = _book(bdb, "/media/export-book", "导出书籍", ["系列:A"])
    collection = org.create_collection("导出合集")
    org.add_items(collection, "images", [image_id])
    reading = org.create_collection("导出阅读", "books", "reading")
    org.add_items(reading, "books", [book_id])
    org.create_smart_folder("导出规则", "images", {"tag_namespace": "作者"})
    assert app.test_client().post("/api/export_full").get_json()["ok"]
    with zipfile.ZipFile(tmp_path / "runtime" / "TGL全量导出.zip") as archive:
        payload = json.loads(archive.read("TGL全量导出.json"))
    assert payload["image_collections"][0]["items"] == [{"path": "/media/export.png", "position": 0}]
    other = create_app(str(tmp_path / "two" / "db.sqlite"), str(tmp_path / "two" / "settings.json"))
    new_idb, new_bdb, new_org = other.config["IMAGE_DB"], other.config["BOOK_DB"], other.config["IMAGE_ORGANIZATION"]
    new_idb.upsert({"path": "/media/dummy.png", "folder_name": "root", "title": "dummy", "size_bytes": 10, "file_mtime": 1, "format": "png", "width": 20, "height": 30})
    new_idb.upsert({"path": "/media/export.png", "folder_name": "root", "title": "export", "size_bytes": 10, "file_mtime": 1, "format": "png", "width": 20, "height": 30, "tags": ["作者:甲"]})
    new_book = _book(new_bdb, "/media/export-book", "导出书籍", ["系列:A"])
    result = other.test_client().post("/api/import_full").get_json()
    assert result["ok"], result
    restored_id = new_idb.get_by_path("/media/export.png")["id"]
    assert restored_id != image_id
    assert new_org.memberships("images", restored_id)[0]["name"] == "导出合集"
    assert new_org.memberships("books", new_book)[0]["name"] == "导出阅读"
    assert new_org.smart_folders("images")[0]["filters"]["tag_namespace"] == "作者"


def test_slideshow_queue_and_detail_collection_controls(bundle):
    _app, client, idb, _bdb, org, ids = bundle
    page = client.get("/image_slideshow", query_string={"tag_namespace": "作者"}).data.decode()
    assert '"id":' in page and page.count(f'"id": {ids[0]}') == 1
    assert "后台标签页自动暂停" in page and "sessionStorage" in page
    detail = client.get(f"/image/{ids[0]}").data.decode()
    assert "image-collection-form" in detail and "选择合集" in detail
    collection = org.create_collection("详情加入")
    data = client.post(f"/api/image_collections/{collection}/items", json={"target": "images", "item_ids": [ids[0]]}).get_json()
    assert data["added"] == 1
