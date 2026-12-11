"""2026-12-11 全面审查的安全与坏数据回归锁。"""
import json
import os

import pytest

from tgl.core import trash
from tgl.core.db import GameDB
from tgl.core.settings import Settings
from tgl.web.app import create_app


def test_trash_purge_rejects_traversal_and_preserves_data(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "data"))
    keeper = tmp_path / "data" / "tgl.db"
    keeper.parent.mkdir(parents=True)
    keeper.write_bytes(b"do-not-delete")
    for bad in ("..", ".", "../covers", "a/b", "a\\b", "", "170_1_video"):
        with pytest.raises(ValueError):
            trash.purge(bad)
        assert keeper.read_bytes() == b"do-not-delete"


def test_trash_purge_api_rejects_traversal(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "data"))
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    keeper = tmp_path / "data" / "keep.txt"
    keeper.parent.mkdir(parents=True, exist_ok=True)
    keeper.write_text("keep", encoding="utf-8")
    response = app.test_client().post("/api/trash_purge", data={"id": ".."})
    assert response.status_code == 400
    assert keeper.read_text(encoding="utf-8") == "keep"


def test_trash_purge_all_includes_orphans_but_not_video_entries(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "data"))
    root = tmp_path / "data" / "_trash"
    (root / "orphan").mkdir(parents=True)
    (root / "orphan" / "part.bin").write_bytes(b"x")
    (root / "170_2_video").mkdir()
    (root / "170_2_video" / "video.json").write_text("{}", encoding="utf-8")
    trash._save([{"id": "known", "orig_path": "x", "record": {}}])
    (root / "known").mkdir()
    assert trash.purge_all() == 2
    assert not (root / "orphan").exists() and not (root / "known").exists()
    assert (root / "170_2_video" / "video.json").is_file()


def test_local_host_and_origin_cannot_be_spoofed_by_rebinding(tmp_path):
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    client = app.test_client()
    hostile = {"Host": "evil.example:8081", "Origin": "http://evil.example:8081",
               "Sec-Fetch-Site": "same-origin"}
    assert client.get("/wall", headers=hostile).status_code == 403
    assert client.post("/api/trash_purge_all", headers=hostile).status_code == 403
    assert client.get("/wall", headers={"Host": "localhost:8081"}).status_code == 200


def test_settings_atomic_save_and_corrupt_main_recovers_backup(tmp_path):
    path = tmp_path / "settings.json"
    settings = Settings(str(path))
    settings.update(scan_roots=["D:/Games"], proxy="127.0.0.1:6696")
    settings.update(scan_roots=["E:/Games"])
    assert (tmp_path / "settings.json.bak").is_file()
    assert not (tmp_path / "settings.json.tmp").exists()
    path.write_text("{broken", encoding="utf-8")
    recovered = Settings(str(path))
    assert recovered.get("scan_roots") == ["D:/Games"]
    assert "已从最近备份恢复" in recovered.load_warning
    assert list(tmp_path.glob("settings.json.corrupt-*"))
    # 非对象 JSON 同样不能触发未捕获 TypeError。
    path.write_text("[]", encoding="utf-8")
    (tmp_path / "settings.json.bak").unlink()
    degraded = Settings(str(path))
    assert degraded.get("scan_roots") == []
    assert degraded.load_warning


def test_bad_json_cells_degrade_single_game_instead_of_wall_500(tmp_path):
    db_path = tmp_path / "db.sqlite"
    db = GameDB(str(db_path))
    gid = db.create_manual_game("坏记录", "")
    db._set(gid, codes="not-json", tags="", exe_candidates="")
    db._set(gid, tags_manual='{"wrong":"object"}')
    db.close()
    app = create_app(db_path=str(db_path), settings_path=str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    response = app.test_client().get("/wall")
    assert response.status_code == 200
    assert "坏记录" in response.get_data(as_text=True)


def test_full_import_rejects_non_export_members_and_keeps_settings(tmp_path, monkeypatch):
    import zipfile
    from tgl.core.paths import data_file
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "data"))
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    app.config["SETTINGS"].update(scan_roots=["D:/Games"])
    archive = data_file("TGL全量导出.zip")
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("TGL全量导出.json", json.dumps({"games": [], "videos": []}))
        z.writestr("tgl_settings.json", "{\"scan_roots\": []}")
    response = app.test_client().post("/api/import_full")
    assert response.status_code == 400
    assert app.config["SETTINGS"].get("scan_roots") == ["D:/Games"]
    assert Settings(str(tmp_path / "settings.json")).get("scan_roots") == ["D:/Games"]


def test_full_import_creates_database_settings_and_cover_backup(tmp_path, monkeypatch):
    import zipfile
    from pathlib import Path
    from tgl.core.paths import data_file
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "data"))
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    app.config["SETTINGS"].update(scan_roots=["D:/Games"])
    cover = Path(data_file("covers/same.jpg"))
    cover.parent.mkdir(parents=True, exist_ok=True)
    cover.write_bytes(b"old-cover")
    archive = data_file("TGL全量导出.zip")
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("TGL全量导出.json", json.dumps({
            "games": [], "videos": [], "settings": {"scan_roots": ["E:/Games"]}}))
        z.writestr("covers/same.jpg", b"new-cover")
    response = app.test_client().post("/api/import_full")
    assert response.get_json()["ok"], response.get_json()
    assert cover.read_bytes() == b"new-cover"
    backup = Path(data_file("import_full_backup"))
    assert (backup / "tgl.db").is_file()
    assert json.loads((backup / "tgl_settings.json").read_text(encoding="utf-8"))["scan_roots"] == ["D:/Games"]
    assert (backup / "covers/same.jpg").read_bytes() == b"old-cover"


def test_icon_subset_covers_every_source_literal():
    from scripts.trim_icon_set import SOURCE_FILE, referenced_literals
    source = json.loads(SOURCE_FILE.read_text(encoding="utf-8"))
    subset = json.loads((SOURCE_FILE.parents[1] / "tgl/web/static/icons/ph.json").read_text(encoding="utf-8"))
    available_source = set(source.get("icons", {})) | set(source.get("aliases", {}))
    available_subset = set(subset.get("icons", {})) | set(subset.get("aliases", {}))
    assert not (referenced_literals() & available_source) - available_subset
    for alias in subset.get("aliases", {}).values():
        assert alias["parent"] in subset["icons"]


def test_shutdown_requests_runner_stop_without_hard_exit_in_test(tmp_path, monkeypatch):
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    timers = []

    class FakeTimer:
        def __init__(self, delay, callback):
            self.delay, self.callback = delay, callback
            timers.append(self)

        def start(self):
            pass

    monkeypatch.setattr("tgl.web.app.threading.Timer", FakeTimer)
    response = app.test_client().post("/api/shutdown")
    assert response.get_json()["ok"]
    assert timers and timers[0].delay >= 1.5
