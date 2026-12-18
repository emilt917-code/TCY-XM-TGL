"""启动更新与无番号候选识别（2026-12-18）。"""
import json
from io import BytesIO

from tgl import VERSION
from tgl.core.fetchers import FetchResult
from tgl.core.fetchers.vndb_fetcher import VndbFetcher
from tgl.core.game_identify import (parse_dlsite_search, parse_steam_search,
                                    score_candidate)
from tgl.web.app import create_app


def _app(tmp_path):
    app = create_app(str(tmp_path / "tgl.db"), str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    return app, app.config["DB"]


def test_update_api_includes_release_summary_and_current_version(tmp_path, monkeypatch):
    payload = {"tag_name": "stable-v99.99.99.99", "html_url": "https://example/release",
               "body": "新功能：\n- 启动更新提示", "published_at": "2026-12-18T00:00:00Z"}
    response = BytesIO(json.dumps(payload).encode())

    class Opener:
        def open(self, url, timeout):
            response.seek(0)
            return response

    opener = Opener()
    opener.addheaders = []
    monkeypatch.setattr("urllib.request.build_opener", lambda *args: opener)
    app, _ = _app(tmp_path)
    data = app.test_client().get("/api/check_update?source=startup").get_json()
    assert data["ok"] and data["has_update"]
    assert data["current"] == f"stable-v{VERSION}"
    assert data["latest"] == "stable-v99.99.99.99"
    assert data["release_notes"] == payload["body"]
    assert data["published_at"] == payload["published_at"]


def test_update_notifier_is_global_and_fails_open(tmp_path):
    app, _ = _app(tmp_path)
    html = app.test_client().get("/wall").get_data(as_text=True)
    assert 'id="update-available-dialog"' in html
    assert 'id="update-release-notes"' in html
    assert "update_notifier.js" in html
    assert "data-update-startup=" in html
    script = open("tgl/web/static/update_notifier.js", encoding="utf-8").read()
    assert "sessionStorage" in script and ".catch(() =>" in script
    assert "showModal" in script and "textContent" in script


def test_multilingual_title_and_developer_original_score_exact():
    score = score_candidate("千恋＊万花", "ゆずソフト",
                            ["Senren * Banka", "千恋＊万花"],
                            ["Yuzusoft", "ゆずソフト"])
    assert score["confidence"] == 1.0
    assert score["title_confidence"] == 1.0
    assert score["circle_confidence"] == 1.0


def test_vndb_parse_preserves_title_variants_and_developer_original():
    raw = json.dumps({"id": "v19073", "title": "Senren * Banka",
                      "titles": [{"title": "千恋＊万花", "lang": "ja", "official": True}],
                      "developers": [{"name": "Yuzusoft", "original": "ゆずソフト"}],
                      "image": {}, "released": "2016-07-29"}, ensure_ascii=False)
    meta = VndbFetcher().parse(raw)
    assert meta["id"] == "v19073"
    assert "千恋＊万花" in meta["title_variants"]
    assert meta["developers_original"] == ["ゆずソフト"]


def test_real_shape_dlsite_and_steam_search_parsers():
    dlsite = '''<li data-component="search-result-item"
      data-list_item_product_id="VJ015443"><dl><dd class="work_name"><div>
      <a data-component="search-result-title-link" href="https://www.dlsite.com/pro/work/=/product_id/VJ015443.html"
      title="RIDDLE JOKER">RIDDLE JOKER</a></div></dd>
      <dd class="maker_name"><a href="/circle">ゆずソフト</a><span>/</span><span>作者</span></dd></dl></li>'''
    candidates = parse_dlsite_search(dlsite)
    assert candidates[0]["code"] == "VJ015443"
    assert candidates[0]["title"] == "RIDDLE JOKER"
    assert candidates[0]["circle"] == "ゆずソフト"

    steam = '''<a data-ds-appid="413150"><span class="title">Stardew Valley</span></a>
    <a data-ds-appid="440820"><span class="title">Stardew Valley Soundtrack</span></a>'''
    assert parse_steam_search(steam) == [
        {"platform": "steam", "appid": "413150", "title": "Stardew Valley",
         "developers": [], "url": "https://store.steampowered.com/app/413150/"},
        {"platform": "steam", "appid": "440820", "title": "Stardew Valley Soundtrack",
         "developers": [], "url": "https://store.steampowered.com/app/440820/"}]


def test_identify_is_read_only_and_returns_platform_errors(tmp_path, monkeypatch):
    app, db = _app(tmp_path)
    gid = db.create_manual_game("无番号游戏")
    before = db.get_game(gid)

    def fake_fetch(platform, code, **kwargs):
        if platform == "vndb":
            return FetchResult(True, "vndb", code, meta={"matches": [{
                "id": "v1", "title": "Senren * Banka", "title_variants": ["千恋＊万花"],
                "developers": ["Yuzusoft"], "developers_original": ["ゆずソフト"]}]})
        if platform == "steam" and code == "413150":
            return FetchResult(True, "steam", code, meta={"developers": ["ConcernedApe"]})
        raise AssertionError((platform, code))

    monkeypatch.setattr("tgl.core.fetchers.FetcherRegistry.fetch", fake_fetch)
    monkeypatch.setattr("tgl.core.game_identify.search_dlsite", lambda title, fetcher: [])
    monkeypatch.setattr("tgl.core.game_identify.search_steam", lambda title, proxy="": [
        {"platform": "steam", "appid": "413150", "title": "Stardew Valley",
         "developers": [], "url": "https://store.steampowered.com/app/413150/"}])
    response = app.test_client().post(f"/api/game_identify/{gid}", json={
        "title": "千恋＊万花", "circle": "ゆずソフト"})
    data = response.get_json()
    assert response.status_code == 200 and data["ok"]
    assert data["results"][0]["platform"] == "vndb"
    assert data["results"][0]["confidence"] == 1.0
    assert data["results"][0]["meta"]["id"] == "v1"
    assert data["results"][1]["platform"] == "steam"
    assert data["manual_only"]["fanza"]
    assert db.get_game(gid) == before


def test_identify_requires_title_and_never_writes(tmp_path):
    app, db = _app(tmp_path)
    gid = db.create_manual_game("无番号游戏")
    before = db.get_game(gid)
    response = app.test_client().post(f"/api/game_identify/{gid}", json={"title": " "})
    assert response.status_code == 400
    assert db.get_game(gid) == before


def test_vndb_binding_render_uses_parsed_platform_card(tmp_path):
    app, db = _app(tmp_path)
    gid = db.create_manual_game("无番号游戏")
    response = app.test_client().post(f"/api/vndb_bind/{gid}", json={"meta": {
        "title": "Senren * Banka", "rating": 76.4,
        "developers": ["Yuzusoft"], "release_date": "2016-07-29", "length": "长"}})
    assert response.status_code == 200
    html = app.test_client().get(f"/game/{gid}").get_data(as_text=True)
    assert "Senren * Banka" in html
    assert "Yuzusoft" in html
    assert "built-in method title" not in html


def test_dlsite_candidate_code_binds_only_after_detail_success(tmp_path, monkeypatch):
    app, db = _app(tmp_path)
    gid = db.create_manual_game("无番号游戏")
    monkeypatch.setattr("tgl.core.dlsite.fetch_with_cache",
                        lambda fetcher, code, path, force=False: {
                            "code": code, "title": "确认作品", "circle": "确认社团", "tags": []})
    response = app.test_client().post(f"/api/fetch/{gid}", json={"code": "vj015443"})
    assert response.status_code == 200 and response.get_json()["ok"]
    game = db.get_game(gid)
    assert game["codes"]["dlsite"] == ["VJ015443"]
    assert game["title"] == "确认作品"
    assert json.loads(game["dlsite_meta"])["circle"] == "确认社团"


def test_dlsite_candidate_detail_failure_preserves_codes(tmp_path, monkeypatch):
    app, db = _app(tmp_path)
    gid = db.create_manual_game("无番号游戏")
    before = db.get_game(gid)
    monkeypatch.setattr("tgl.core.dlsite.fetch_with_cache",
                        lambda fetcher, code, path, force=False: None)
    response = app.test_client().post(f"/api/fetch/{gid}", json={"code": "VJ015443"})
    assert response.status_code == 200
    assert not response.get_json()["ok"]
    assert db.get_game(gid) == before
