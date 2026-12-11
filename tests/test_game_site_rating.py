"""V04 游戏库版：站点评分汇聚（DLsite/VNDB/Steam）排序与筛选测试。"""
import json
import os
import sys
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from tgl.core.db import GameDB  # noqa: E402
from tgl.core.scanner import ScanEntry  # noqa: E402


def _db(tmp_path):
    db = GameDB(str(tmp_path / "games.db"))
    d = tmp_path / "G1"; d.mkdir(exist_ok=True)
    gid = db.upsert_from_scan(ScanEntry(path=str(d), folder_name="G1"))
    return db, gid


def test_site_rating_columns_and_update(tmp_path):
    db, gid = _db(tmp_path)
    cols = {r["name"] for r in db.conn.execute("PRAGMA table_info(games)")}
    assert {"site_rating", "site_rating_scale", "site_rating_votes", "site_rating_source"} <= cols
    assert db.get_game(gid)["site_rating"] is None
    # DLsite 5 星制写入
    db.update_site_rating(gid, {"rating_value": 4.54, "rating_scale": 5.0, "rating_votes": 6204, "rating_source": "dlsite"})
    row = db.get_game(gid)
    assert row["site_rating"] == 4.54 and row["site_rating_scale"] == 5.0 and row["site_rating_source"] == "dlsite"
    # 多平台汇聚：绑定无评分平台（Steam 评分接口失败）不清空已有评分
    db.update_site_rating(gid, {"title": "x"})
    row = db.get_game(gid)
    assert row["site_rating"] == 4.54 and row["site_rating_source"] == "dlsite"
    # 有评分平台覆盖（VNDB 0-100 制）
    db.update_site_rating(gid, {"rating_value": 90, "rating_scale": 100.0, "rating_votes": 11589, "rating_source": "vndb"})
    row = db.get_game(gid)
    assert row["site_rating"] == 90 and row["site_rating_source"] == "vndb"


def test_dlsite_parse_emits_site_rating_keys():
    from tgl.core.dlsite import parse_work_page
    raw = ('<meta property="og:title" content="作品标题">'
           '<script>var product_name = {"ratingValue":"4.54","ratingCount":"6,204"};</script>')
    meta = parse_work_page(raw)
    assert meta.get("dl_rating") == 4.54
    assert meta.get("rating_value") == 4.54 and meta.get("rating_source") == "dlsite"
    assert meta.get("rating_scale") == 5.0 and meta.get("rating_votes") == 6204


def _mock_response(payload):
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = payload
    resp.raise_for_status = lambda: None
    return resp


def test_vndb_fetcher_maps_rating_and_votes():
    from tgl.core.fetchers.vndb_fetcher import VndbFetcher
    payload = {"results": [{"id": "v92", "title": "示例作品", "image": {"url": "https://img/x.jpg"},
                            "released": "2020-04-01", "developers": [{"name": "社团"}],
                            "rating": 90, "votecount": 11589, "length": None,
                            "tags": [], "description": ""}]}
    with patch("requests.post", return_value=_mock_response(payload)):
        result = VndbFetcher().fetch("v92")
    assert result.ok
    meta = result.meta
    assert meta["rating_value"] == 90 and meta["rating_scale"] == 100.0
    assert meta["rating_votes"] == 11589 and meta["rating_source"] == "vndb"


def test_steam_fetcher_maps_review_score():
    from tgl.core.fetchers.steam_fetcher import SteamFetcher
    appdetails = {"1091500": {"success": True, "data": {"name": "示例游戏", "type": "game",
                                                        "header_image": "https://img/h.jpg",
                                                        "release_date": {"date": "Dec 10, 2020"},
                                                        "categories": [], "genres": []}}}
    appreviews = {"query_summary": {"num_reviews": 0, "review_score_desc": "好评如潮",
                                    "total_positive": 96000, "total_reviews": 100000}}
    responses = {"appdetails": _mock_response(appdetails), "appreviews": _mock_response(appreviews)}

    def fake_get(url, **kwargs):
        if "appreviews" in url:
            return responses["appreviews"]
        return responses["appdetails"]

    with patch("requests.get", side_effect=fake_get):
        result = SteamFetcher().fetch("1091500")
    assert result.ok
    meta = result.meta
    assert meta["rating_value"] == 96.0 and meta["rating_scale"] == 100.0
    assert meta["rating_votes"] == 100000 and meta["rating_source"] == "steam"


def test_steam_fetcher_silent_without_reviews():
    from tgl.core.fetchers.steam_fetcher import SteamFetcher
    appdetails = {"1091500": {"success": True, "data": {"name": "示例游戏", "type": "game",
                                                        "header_image": "", "release_date": {"date": ""},
                                                        "categories": [], "genres": []}}}

    def fake_get(url, **kwargs):
        if "appreviews" in url:
            raise OSError("网络失败")
        return _mock_response(appdetails)

    with patch("requests.get", side_effect=fake_get):
        result = SteamFetcher().fetch("1091500")
    assert result.ok, "评分接口失败不影响元数据抓取"
    assert result.meta.get("rating_value") is None


def test_site_rating_sort_and_filter(tmp_path):
    from tgl.web.app import create_app
    monkey_root = tmp_path
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    db = app.config["DB"]
    # 造 3 款：DLsite 4.5(→9.0)、VNDB 70(→7.0)、未评分
    ids = []
    for name in ("R1", "R2", "R3"):
        d = monkey_root / name; d.mkdir(exist_ok=True)
        gid = db.upsert_from_scan(ScanEntry(path=str(d), folder_name=name))
        ids.append(gid)
    db.update_site_rating(ids[0], {"rating_value": 4.5, "rating_scale": 5.0, "rating_votes": 10, "rating_source": "dlsite"})
    db.update_site_rating(ids[1], {"rating_value": 70, "rating_scale": 100.0, "rating_votes": 20, "rating_source": "vndb"})
    client = app.test_client()
    html = client.get("/?sort=site_rating:desc", follow_redirects=True).get_data(as_text=True)
    pos1 = html.find(f'data-id="{ids[0]}"') if f'data-id="{ids[0]}"' in html else html.find(f"/game/{ids[0]}")
    pos2 = html.find(f"/game/{ids[1]}")
    pos3 = html.find(f"/game/{ids[2]}")
    assert 0 <= pos1 < pos2 < pos3 or (pos1 >= 0 and pos2 >= 0 and pos3 == -1), \
        f"排序：DLsite 9.0 → VNDB 7.0 → 未评分（实际 {pos1},{pos2},{pos3}）"
    # 筛选：8 以上只剩 DLsite 归一 9.0
    filtered = client.get("/?sort=site_rating:desc&site_rating=8", follow_redirects=True).get_data(as_text=True)
    assert f"/game/{ids[0]}" in filtered and f"/game/{ids[1]}" not in filtered


def test_dlsite_legacy_backfill_on_migration(tmp_path):
    """存量 DLsite 评分回填：旧 dlsite_meta 只带 dl_rating 的记录，迁移后进 site_rating 列。"""
    db, gid = _db(tmp_path)
    # 模拟旧记录：只有 dlsite_meta JSON（无 rating_value 键），site_rating 为空
    db._set(gid, dlsite_meta=json.dumps({"dl_rating": 4.68, "dl_rating_count": 1500}))
    assert db.get_game(gid)["site_rating"] is None
    db2 = GameDB(str(tmp_path / "games.db"))  # 重新打开触发迁移回填
    row = db2.get_game(gid)
    assert row["site_rating"] == 4.68 and row["site_rating_source"] == "dlsite"
    assert row["site_rating_votes"] == 1500 and row["site_rating_scale"] == 5.0


def test_steam_search_page_rating_fallback():
    """appreviews 被劫持时走搜索页 tooltip 好评率（TCY 实机唯一可用路径）。"""
    from tgl.core.fetchers.steam_fetcher import SteamFetcher
    fetcher = SteamFetcher()

    search_html = ('<a class="search_result_row" data-ds-appid="1091500">'
                   '<span class="title">赛博朋克 2077</span>'
                   '<span class="search_review_summary" data-tooltip-html="特别好评&lt;br&gt;此游戏的 3,777 篇用户评测中有 85% 为好评。"></span></a>')
    calls = {"n": 0}

    def fake_get(url, **kwargs):
        calls["n"] += 1
        if "appreviews" in url:
            # 模拟实机劫持：302→HTML（requests 默认跟随后是商店首页 HTML）
            resp = MagicMock(); resp.status_code = 200
            resp.json.side_effect = ValueError("no json")
            resp.text = "<html>store</html>"
            return resp
        resp = MagicMock(); resp.status_code = 200
        resp.text = search_html
        return resp

    with patch("requests.get", side_effect=fake_get):
        rating = fetcher._fetch_rating("1091500", "赛博朋克 2077")
    assert calls["n"] == 2, "appreviews 失败后应再走搜索页"
    assert rating["rating_value"] == 85.0 and rating["rating_votes"] == 3777
    assert rating["rating_scale"] == 100.0 and rating["rating_source"] == "steam"
