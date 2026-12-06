"""Web 界面冒烟测试（Flask test client，无真服务器）。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from tgl.web.app import create_app  # noqa: E402


def _mk_game_dir(tmp_path):
    d = tmp_path / "games" / "[2023-10-14][RPG][RJ299002]测试游戏"
    d.mkdir(parents=True)
    (d / "Game.exe").write_bytes(b"MZ")
    (d / "cover.jpg").write_bytes(b"\xff\xd8\xff\xe0fake")
    (d / "screenshot.png").write_bytes(b"\x89PNGfake")
    return str(tmp_path / "games")


def _app(tmp_path):
    db = str(tmp_path / "tgl.db")
    st = str(tmp_path / "settings.json")
    app = create_app(db_path=db, settings_path=st)
    app.config["TESTING"] = True
    return app, app.config["DB"], app.config["SETTINGS"]


def test_index_empty(tmp_path):
    app, db, st = _app(tmp_path)
    c = app.test_client()
    r = c.get("/")
    assert r.status_code == 200
    import tgl
    assert tgl.VERSION.encode() in r.data and b"TCY-XM" in r.data


def test_scan_and_index_flow(tmp_path):
    games_dir = _mk_game_dir(tmp_path)
    app, db, st = _app(tmp_path)
    st.update(scan_root=games_dir)
    c = app.test_client()
    # 触发扫描（线程）→ 轮询等完成
    assert c.post("/scan/start").get_json()["ok"] is True
    import time
    for _ in range(50):
        if not app.config["SCAN_RUNNER"].running:
            break
        time.sleep(0.05)
    assert db.stats()["total"] == 1
    r = c.get("/")
    assert r.status_code == 200
    assert "RJ299002".encode() in r.data


def test_game_detail_and_cover(tmp_path):
    games_dir = _mk_game_dir(tmp_path)
    app, db, st = _app(tmp_path)
    st.update(scan_root=games_dir)
    c = app.test_client()
    from tgl.core.scanner import scan
    entry = scan(games_dir)[0]
    gid = db.upsert_from_scan(entry)
    r = c.get(f"/game/{gid}")
    assert r.status_code == 200
    assert "RJ299002".encode() in r.data
    # 封面图端点
    r2 = c.get(f"/cover/{gid}")
    assert r2.status_code == 200 and r2.data[:3] == b"\xff\xd8\xff"
    # 设封面为另一张图
    r3 = c.post(f"/api/cover/{gid}", data={"image": os.path.join(games_dir, list(os.listdir(games_dir))[0], "screenshot.png")})
    assert r3.get_json()["ok"] is True
    # 路径穿越防护
    r4 = c.post(f"/api/cover/{gid}", data={"image": "C:/Windows/notepad.exe"})
    assert r4.status_code == 400


def test_rating_notes_api(tmp_path):
    games_dir = _mk_game_dir(tmp_path)
    app, db, st = _app(tmp_path)
    st.update(scan_root=games_dir)
    from tgl.core.scanner import scan
    gid = db.upsert_from_scan(scan(games_dir)[0])
    c = app.test_client()
    assert c.post(f"/api/rating/{gid}", data={"rating": 5}).get_json()["ok"]
    assert db.get_game(gid)["rating"] == 5
    assert c.post(f"/api/rating/{gid}", data={"rating": 9}).status_code == 400
    assert c.post(f"/api/notes/{gid}", data={"notes": "测试备注"}).get_json()["ok"]
    assert db.get_game(gid)["notes"] == "测试备注"


def test_settings_page(tmp_path):
    app, db, st = _app(tmp_path)
    c = app.test_client()
    r = c.post("/settings", data={"scan_root": "G:/games",
                                  "mtool_path": "M:/MTool.exe",
                                  "whitelist_extra": "工具A\n工具B"}, follow_redirects=False)
    assert r.status_code == 302
    assert st.get("scan_root") == "G:/games"
    assert st.get("whitelist_extra") == ["工具A", "工具B"]
    r2 = c.get("/settings")
    assert r2.status_code == 200


def test_steam_fetch_consistency_and_failure_guard(tmp_path, monkeypatch):
    """成功补 codes 不覆盖主平台；失败不写番号、元数据或平台。"""
    import json
    from tgl.core.fetchers import FetchResult, FetcherRegistry
    from tgl.core.scanner import scan

    games_dir = _mk_game_dir(tmp_path)
    app, db, st = _app(tmp_path)
    gid = db.upsert_from_scan(scan(games_dir)[0])
    db._set(gid, platform="dlsite", codes=json.dumps({
        "dlsite": ["RJ299002"], "pro": [], "steam": []
    }))

    def success(code, **kwargs):
        return FetchResult(ok=True, platform="steam", code=code,
                           meta={"title": "Steam 测试", "appid": code, "type": "game"})

    monkeypatch.setattr(FetcherRegistry.get("steam"), "fetch_with_retry", success)
    c = app.test_client()
    r = c.post(f"/api/steam_fetch/{gid}", json={"appid": "4419990"})
    assert r.status_code == 200 and r.get_json()["ok"] is True
    saved = db.get_game(gid)
    assert saved["platform"] == "dlsite"
    assert saved["codes"]["steam"] == ["4419990"]
    assert json.loads(saved["steam_meta"])["appid"] == "4419990"
    before_failure = (saved["codes"], saved["platform"], saved["steam_meta"])

    def missing(code, **kwargs):
        return FetchResult(ok=False, platform="steam", code=code,
                           error="Steam 各区域均未返回有效数据（疑似无效或已下架）")

    monkeypatch.setattr(FetcherRegistry.get("steam"), "fetch_with_retry", missing)
    r = c.post(f"/api/steam_fetch/{gid}", json={"appid": "9999999"})
    assert r.status_code == 400
    assert "未保存，番号与平台未改动" in r.get_json()["message"]
    after = db.get_game(gid)
    assert (after["codes"], after["platform"], after["steam_meta"]) == before_failure


def test_image_path_traversal_blocked(tmp_path):
    games_dir = _mk_game_dir(tmp_path)
    app, db, st = _app(tmp_path)
    st.update(scan_root=games_dir)
    from tgl.core.scanner import scan
    gid = db.upsert_from_scan(scan(games_dir)[0])
    c = app.test_client()
    r = c.get(f"/image/{gid}/..%2f..%2f..%2fsecret.txt")
    assert r.status_code in (403, 404)
