"""R08：物理目录、固定播放列表、智能文件夹及备份边界。"""
import json
import zipfile

from tgl.core.db import GameDB
from tgl.core.paths import data_file
from tgl.core.video_collections import filter_folder, folder_key, folder_tree, relative_folder, unique_roots
from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app


def _entry(path, title):
    return VideoEntry(path=path, folder_name=path.replace("\\", "/").rsplit("/", 1)[-1], title=title,
                      size_bytes=1, file_mtime=1)


def test_windows_physical_folder_projection_and_recursion():
    videos = [{"path": r"G:\Media\root.mp4"}, {"path": r"G:\Media\A\B\child.mp4"},
              {"path": r"G:\Media2\outside.mp4"}, {"path": "g:\\media\\a\\case.mp4"}]
    roots = [r"G:\Media", r"G:\Media2"]
    assert relative_folder(videos[1]["path"], roots[0]) == "A/B"
    assert relative_folder(videos[2]["path"], roots[0]) is None
    assert folder_key(videos[3]["path"], roots) == "0:a"
    tree = folder_tree(videos, roots)
    assert len(tree) == 2, "只能返回 Media/Media2 两个扫描根，不能把一级子目录重复提到顶层"
    assert unique_roots([r"G:\Media", "g:/media/", r"G:\Media2"]) == [r"G:\Media", r"G:\Media2"]
    media = next(node for node in tree if node["key"] == "0:")
    assert media["count"] == 3 and media["children"][0]["name"] == "A"
    assert media["children"][0]["children"][0]["name"] == "B"
    assert len(filter_folder(videos, roots, "0:")) == 3
    assert len(filter_folder(videos, roots, "0:", recursive=False)) == 1
    assert [v["path"] for v in filter_folder(videos, roots, "0:a")] == [videos[1]["path"], videos[3]["path"]]
    assert filter_folder(videos, roots, "99:x") == []


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    root = tmp_path / "media"
    paths = [root / "root.mp4", root / "a" / "one.mp4", root / "a" / "b" / "two.mp4"]
    for p in paths:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"fake")
    app = create_app(db_path=str(tmp_path / "db.sqlite"), settings_path=str(tmp_path / "st.json"))
    app.config["TESTING"] = True
    app.config["SETTINGS"].update(video_scan_roots=[str(root)])
    for p in paths:
        app.config["VIDEO_DB"].upsert(_entry(str(p), p.stem))
    return app, app.test_client()


def test_collection_routes_queue_and_backup(tmp_path, monkeypatch):
    app, c = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    root = str(tmp_path / "media")
    assert len(c.get("/videos?folder=0:").get_data(as_text=True).split('class="video-card"')) - 1 == 3
    assert len(c.get("/videos?folder=0:&recursive=0").get_data(as_text=True).split('class="video-card"')) - 1 == 1
    assert len(c.get("/videos?folder=0:a").get_data(as_text=True).split('class="video-card"')) - 1 == 2
    assert "只读目录" in c.get("/videos").get_data(as_text=True)
    created = c.post("/api/video_playlists", json={"name": "晚间列表", "video_ids": [3, 1]}).get_json()
    assert created["ok"]
    pid = created["id"]
    assert [v["id"] for v in vdb.playlist_items(pid)] == [3, 1]
    player = c.get(f"/video/3?playlist={pid}").get_data(as_text=True)
    assert "playlistIds = [3, 1]" in player and "queueQuery" in player
    assert "加入当前视频" in player
    assert c.post(f"/api/video_playlists/{pid}/items", json={"video_id": 2}).get_json()["ok"]
    assert c.post(f"/api/video_playlists/{pid}/items", json={"video_id": 2}).status_code == 400
    assert c.patch(f"/api/video_playlists/{pid}", json={"video_ids": [2, 3, 1]}).get_json()["ok"]
    assert [v["id"] for v in vdb.playlist_items(pid)] == [2, 3, 1]
    smart = c.post("/api/video_smart_folders", json={"name": "A目录", "filters": {"folder": "0:a", "sort": "title", "evil": "discard"}}).get_json()
    assert smart["ok"]
    sid = smart["id"]
    assert len(c.get(f"/videos?smart={sid}").get_data(as_text=True).split('class="video-card"')) - 1 == 2
    assert "evil" not in vdb.smart_folder(sid)["filters"]
    assert c.get("/videos?playlist=999").status_code == 400
    assert c.post("/api/export_full").get_json()["ok"]
    with zipfile.ZipFile(data_file("TGL全量导出.zip")) as z:
        payload = json.loads(z.read("TGL全量导出.json"))
    assert payload["video_playlists"][0]["items"][0]["video_path"].endswith("one.mp4")
    assert payload["video_smart_folders"][0]["filters"]["folder"] == "0:a"
    # 模拟换库 ID 顺序不同：恢复必须按 path，而不是沿用旧 video_id。
    target = GameDB(str(tmp_path / "target.sqlite"))
    target_vdb = __import__("tgl.core.media_db", fromlist=["VideoDB"]).VideoDB(target.conn)
    paths = [v["path"] for v in reversed(vdb.all())]
    new_ids = {path: target_vdb.upsert(_entry(path, "new")) for path in paths}
    result = target_vdb.restore_collections(payload["video_playlists"], payload["video_smart_folders"],
                                            {v["path"]: v for v in target_vdb.all()})
    assert result["playlists"] == 1
    assert [v["path"] for v in target_vdb.playlist_items(pid)] == [paths[1], paths[0], paths[2]]
    assert target_vdb.smart_folder(sid)["filters"]["folder"] == "0:a"
    target.close()
    assert c.delete(f"/api/video_playlists/{pid}/items/2").get_json()["ok"]
    assert vdb.get(2)["status"] == "active", "移除列表项绝不删除视频"
    assert c.delete(f"/api/video_playlists/{pid}").get_json()["ok"]
    assert len(vdb.all()) == 3
    assert c.delete(f"/api/video_smart_folders/{sid}").get_json()["ok"]


def test_playlist_reorder_concurrent_transactions(tmp_path, monkeypatch):
    app, _ = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    video_ids = [v["id"] for v in vdb.all()]
    pid = vdb.create_playlist("并发列表", video_ids)
    from concurrent.futures import ThreadPoolExecutor
    def reorder(ids):
        for _ in range(30):
            vdb.replace_playlist_items(pid, ids)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(reorder, list(reversed(video_ids)))
        b = pool.submit(reorder, video_ids)
        a.result(timeout=15)
        b.result(timeout=15)
    assert sorted(v["id"] for v in vdb.playlist_items(pid)) == sorted(video_ids)
