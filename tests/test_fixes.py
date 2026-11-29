
"""审查修复验证测试（B1/B2/B4/B8/B9/S1/S2/S3）。"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from tgl.core import dlsite as dl  # noqa: E402
from tgl.core import launcher  # noqa: E402
from tgl.core.scanner import scan  # noqa: E402


def test_b1_rendered_html_uses_gid(tmp_path):
    games = tmp_path / "games"
    g = games / "[2023-10-14][RPG][RJ299002]游戏"
    g.mkdir(parents=True)
    (g / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    app.config["TESTING"] = True
    from tgl.core.scanner import scan as _scan
    gid = app.config["DB"].upsert_from_scan(_scan(str(games))[0])
    html = app.test_client().get(f"/game/{gid}").data.decode()
    assert "const gid = " + str(gid) in html
    assert "/api/cover/${gid}" in html
    assert "/api/cover/${{ " not in html and "$5" not in html


def test_b2_failed_fetch_not_cached(monkeypatch, tmp_path):
    cache = str(tmp_path / "cache.json")
    f = dl.DLsiteFetcher(min_interval=0)
    monkeypatch.setattr(f, "fetch", lambda code: None)
    assert dl.fetch_with_cache(f, "RJ1", cache) is None
    assert dl.load_cache(cache) == {}          # 失败不缓存
    monkeypatch.setattr(f, "fetch", lambda code: {"title": "后补", "code": "RJ1"})
    assert dl.fetch_with_cache(f, "RJ1", cache)["title"] == "后补"   # 现在能重试


def test_b4_missing_marked(tmp_path):
    games = tmp_path / "games"
    g1 = games / "[RJ1]a"; g1.mkdir(parents=True)
    g2 = games / "[RJ2]b"; g2.mkdir()
    from tgl.core.scanner import scan as _scan
    app_mod = __import__("tgl.web.app", fromlist=["create_app"])
    app = app_mod.create_app(db_path=str(tmp_path / "db.sqlite"),
                             settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    db.upsert_from_scan(_scan(str(games))[0])
    assert db.stats()["total"] == 1
    # 删掉目录后重扫：记录应标记缺失
    import shutil
    shutil.rmtree(g1)
    runner = app.config["SCAN_RUNNER"]
    st = app.config["SETTINGS"]
    st.update(scan_root=str(games))
    runner._run()
    missing = [x for x in db.list_games() if x["status"] == "missing"]
    assert any("RJ1" in x["folder_name"] for x in missing)
    active = [x for x in db.list_games() if x["status"] == "active"]
    assert any("RJ2" in x["folder_name"] for x in active)


def test_b8_invalid_sort_400(tmp_path):
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    r = app.test_client().get("/?sort=DROP%20TABLE")
    assert r.status_code == 400


def test_b9_write_to_missing_id_404(tmp_path):
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    c = app.test_client()
    assert c.post("/api/rating/999", data={"rating": 3}).status_code == 404
    assert c.post("/api/notes/999", data={"notes": "x"}).status_code == 404
    assert c.post("/api/launch_mode/999", data={"mode": "direct"}).status_code == 404
    assert c.post("/api/exe_override/999", data={"exe": "x"}).status_code == 404


def test_s1_cross_origin_post_403(tmp_path):
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    c = app.test_client()
    r = c.post("/api/rating/1", data={"rating": 5},
               headers={"Origin": "http://evil.example"})
    assert r.status_code == 403


def test_s2_launch_rejects_outside_exe(tmp_path):
    g = {"path": str(tmp_path / "game"), "exe_candidates": ["Game.exe"],
         "exe_override": "C:/Windows/System32/calc.exe",
         "launch_mode": "direct"}
    import pytest
    with pytest.raises(launcher.LaunchError):
        launcher.launch(g, type("S", (), {"get": lambda self, k: ""})())


def test_s3_cover_must_be_image(tmp_path):
    games = tmp_path / "games"
    g = games / "[RJ1]x"; g.mkdir(parents=True)
    (g / "Game.exe").write_bytes(b"MZ")
    (g / "save.dat").write_bytes(b"data")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    from tgl.core.scanner import scan as _scan
    gid = db.upsert_from_scan(_scan(str(games))[0])
    c = app.test_client()
    r = c.post(f"/api/cover/{gid}",
               data={"image": os.path.join(g, "save.dat")})
    assert r.status_code == 400
