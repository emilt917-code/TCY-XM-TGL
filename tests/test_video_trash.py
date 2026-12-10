import os

import pytest

from tgl.core import video_trash
from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    root = tmp_path / "media"
    root.mkdir()
    app.config["SETTINGS"].update(video_scan_roots=[str(root)])
    return app, root


def _add(app, root, name="movie.mp4", title="电影"):
    path = root / name
    path.write_bytes(b"video-data")
    vid = app.config["VIDEO_DB"].upsert(VideoEntry(path=str(path), folder_name=name, title=title,
                                                  size_bytes=path.stat().st_size, file_mtime=1))
    for candidate in (path.with_suffix(".pbf"), root / (name + ".pbf"),
                      path.with_suffix(".nfo"), path.with_suffix(".srt")):
        candidate.write_bytes(candidate.name.encode())
    (root / "other.mp4").write_bytes(b"other-video")
    (root / "notes.txt").write_bytes(b"unrelated")
    return vid, path


def test_record_only_restore_and_purge(tmp_path, monkeypatch):
    app, root = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    vid, path = _add(app, root)
    vdb.add_bookmark(vid, 3, "保留")
    client = app.test_client()
    result = client.post(f"/api/video_delete/{vid}", json={"delete_files": False}).get_json()
    assert result["ok"] and path.exists()
    assert vdb.get(vid)["status"] == "deleted" and vdb.list() == [] and vdb.all() == []
    assert vdb.all_bookmarks() == []
    assert client.get(f"/video/{vid}/info").status_code == 302
    assert "视频回收站（1）" in client.get("/settings").get_data(as_text=True)
    assert client.post("/api/video_trash_restore", data={"id": result["id"]}).get_json()["ok"]
    assert vdb.get(vid)["status"] == "active" and len(vdb.bookmarks(vid)) == 1
    again = client.post(f"/api/video_delete/{vid}", json={"delete_files": False}).get_json()
    assert client.post("/api/video_trash_purge", data={"id": again["id"]}).get_json()["ok"]
    assert vdb.get(vid) is None and vdb.bookmarks(vid) == []


def test_file_list_restore_preserves_associations_and_unrelated_files(tmp_path, monkeypatch):
    app, root = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    vid, path = _add(app, root)
    vdb.add_bookmark(vid, 5, "书签")
    playlist = vdb.create_playlist("列表", [vid])
    client = app.test_client()
    preview = client.get(f"/api/video_delete/{vid}").get_json()
    assert preview["can_delete_files"] and len(preview["files"]) == 5
    assert {item["kind"] for item in preview["files"]} == {"视频", "PBF 书签", "NFO", "外挂字幕"}
    result = client.post(f"/api/video_delete/{vid}", json={"delete_files": True}).get_json()
    assert result["ok"]
    assert not path.exists() and (root / "other.mp4").exists() and (root / "notes.txt").exists()
    assert vdb.get(vid)["status"] == "deleted" and len(vdb.bookmarks(vid)) == 1
    path.write_bytes(b"new-file-conflict")
    conflict = client.post("/api/video_trash_restore", data={"id": result["id"]})
    assert conflict.status_code == 400 and path.read_bytes() == b"new-file-conflict"
    path.unlink()
    assert client.post("/api/video_trash_restore", data={"id": result["id"]}).get_json()["ok"]
    assert path.read_bytes() == b"video-data" and vdb.get(vid)["status"] == "active"
    assert len(vdb.bookmarks(vid)) == 1 and [v["id"] for v in vdb.playlist_items(playlist)] == [vid]
    for item in preview["files"]:
        assert (root / item["name"]).exists()


def test_move_and_database_failures_roll_back_sources(tmp_path, monkeypatch):
    app, root = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    vid, path = _add(app, root)
    candidates = video_trash.delete_candidates(vdb.get(vid), [str(root)])
    real_move = video_trash.shutil.move
    failed = {"done": False}
    def flaky(source, target):
        if str(source).endswith(".nfo") and not failed["done"]:
            failed["done"] = True
            raise OSError("injected move failure")
        return real_move(source, target)
    monkeypatch.setattr(video_trash.shutil, "move", flaky)
    with pytest.raises(ValueError, match="已回滚"):
        video_trash.move_to_trash(vdb.get(vid), candidates, vdb)
    assert path.exists() and all((root / item["name"]).exists() for item in candidates)
    assert vdb.get(vid)["status"] == "active" and video_trash.list_items() == []
    monkeypatch.setattr(video_trash.shutil, "move", real_move)
    monkeypatch.setattr(vdb, "set", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("injected db failure")))
    with pytest.raises(ValueError, match="已回滚"):
        video_trash.move_to_trash(vdb.get(vid), candidates, vdb)
    assert path.exists() and all((root / item["name"]).exists() for item in candidates)


def test_restore_database_failure_returns_files_to_trash(tmp_path, monkeypatch):
    app, root = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    vid, path = _add(app, root)
    tid = video_trash.move_to_trash(vdb.get(vid), video_trash.delete_candidates(vdb.get(vid), [str(root)]), vdb)
    original_set = vdb.set
    monkeypatch.setattr(vdb, "set", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("restore db failure")))
    with pytest.raises(ValueError, match="恢复失败"):
        video_trash.restore(tid, vdb)
    assert not path.exists() and video_trash.list_items()[0]["state"] == "error"
    monkeypatch.setattr(vdb, "set", original_set)
    assert video_trash.restore(tid, vdb) == str(path) and path.exists()


def test_record_only_rescan_makes_old_manifest_safe_to_clean(tmp_path, monkeypatch):
    app, root = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    vid, path = _add(app, root)
    tid = video_trash.move_to_trash(vdb.get(vid), [], vdb)
    vdb.upsert(VideoEntry(path=str(path), folder_name=path.name, title="重扫恢复",
                          size_bytes=path.stat().st_size, file_mtime=1))
    assert vdb.get(vid)["status"] == "active"
    video_trash.purge(tid, vdb)
    assert vdb.get(vid)["status"] == "active" and path.exists()


def test_interrupted_move_reconciles_without_touching_source(tmp_path, monkeypatch):
    app, root = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    vid, path = _add(app, root)
    tid = video_trash.move_to_trash(vdb.get(vid), video_trash.delete_candidates(vdb.get(vid), [str(root)]), vdb)
    entry = video_trash._entry_dir(tid)
    manifest = video_trash._read_manifest(tid)
    manifest["state"] = "moving"
    # 模拟同盘移动完成但 moved 标志尚未落盘。
    manifest["files"][0]["moved"] = False
    # 模拟跨卷复制时源仍在，回收站有副本；源文件优先，副本清理。
    pbf = root / "movie.pbf"
    pbf.write_bytes(b"original-pbf")
    manifest["files"][1]["moved"] = True
    video_trash._write_manifest(entry, manifest)
    video_trash.recover_interrupted()
    recovered = video_trash._read_manifest(tid)
    assert recovered["state"] == "error"
    assert recovered["files"][0]["moved"] is True
    assert recovered["files"][1]["moved"] is False and pbf.read_bytes() == b"original-pbf"
    vdb.set(vid, status="deleted")
    video_trash.restore(tid, vdb)
    assert path.read_bytes() == b"video-data" and pbf.read_bytes() == b"original-pbf"


def test_outside_root_rejected_but_record_only_is_allowed(tmp_path, monkeypatch):
    app, root = _app(tmp_path, monkeypatch)
    outside = tmp_path / "outside"
    outside.mkdir()
    vid, path = _add(app, outside)
    with pytest.raises(ValueError, match="不在已配置扫描根"):
        video_trash.delete_candidates(app.config["VIDEO_DB"].get(vid), [str(root)])
    assert app.test_client().post(f"/api/video_delete/{vid}", json={"delete_files": True}).status_code == 400
    assert path.exists()
    assert app.test_client().post(f"/api/video_delete/{vid}", json={"delete_files": False}).get_json()["ok"]
    assert path.exists()
