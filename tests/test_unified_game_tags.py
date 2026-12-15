"""游戏只有一套有效标签：多平台累加去重，手写与批量抓取不互相遮挡。"""
import json
from unittest.mock import patch

from tgl.core.batch_fetch import BatchFetchRunner
from tgl.core.fetchers import FetchResult
from tgl.core.scanner import scan
from tgl.web.app import create_app


def _app_with_game(tmp_path):
    game = tmp_path / "games" / "[RJ242995]Example"
    game.mkdir(parents=True)
    (game / "Game.exe").write_bytes(b"MZ")
    app = create_app(db_path=str(tmp_path / "test.sqlite"),
                     settings_path=str(tmp_path / "settings.json"))
    db = app.config["DB"]
    gid = db.upsert_from_scan(scan(str(game.parent))[0])
    return app, db, gid


def test_all_platform_single_write_paths_share_tags(tmp_path, monkeypatch):
    steam = FetchResult(ok=True, platform="steam", code="123",
                        meta={"title": "Example", "tags": ["Action", "RPG"]})
    # create_app 在函数内部 import fetch_game，必须在创建 app 前替换来源。
    monkeypatch.setattr("tgl.core.fetchers.fetch_game", lambda *args, **kwargs: steam)
    app, db, gid = _app_with_game(tmp_path)
    db._set(gid, tags_manual=json.dumps(["手写"], ensure_ascii=False))
    client = app.test_client()
    dl_meta = {"code": "RJ242995", "title": "Example", "tags": ["RPG", "手写"]}
    with patch("tgl.core.dlsite.fetch_with_cache", return_value=dl_meta):
        response = client.post(f"/api/fetch/{gid}")
    assert response.status_code == 200
    assert sorted(response.get_json()["tags_added"]) == ["RPG"]

    assert client.post(f"/api/steam_fetch/{gid}", json={"appid": "123"}).status_code == 200
    assert client.post(f"/api/vndb_bind/{gid}", json={"meta": {"title": "Example", "tags": ["Drama"]}}).status_code == 200
    assert client.post(f"/api/fanza_manual/{gid}", json={"title": "Example", "tags": "FANZA标签, Action"}).status_code == 200

    game = db.get_game(gid)
    assert game["tags"] == ["手写", "RPG", "Action", "Drama", "FANZA标签"]
    assert json.loads(game["tags_manual"]) == game["tags"]
    html = client.get(f"/game/{gid}").get_data(as_text=True)
    assert "统一标签" in html and "FANZA标签" in html


def test_batch_dlsite_merges_into_effective_manual_tags(tmp_path):
    app, db, gid = _app_with_game(tmp_path)
    db._set(gid, tags_manual=json.dumps(["手写"], ensure_ascii=False))
    runner = BatchFetchRunner(db, settings=None, fetcher_factory=lambda: object(),
                              data_file_fn=lambda name: str(tmp_path / name))
    meta = {"code": "RJ242995", "title": "Example", "tags": ["アニメ", "女性視点"]}
    with patch("tgl.core.dlsite.fetch_with_cache", return_value=meta), \
            patch("tgl.core.batch_fetch.time.sleep", lambda _: None):
        assert runner.start(platforms=["dlsite"])
        runner.thread.join(5)
    assert runner.status()["ok"] == 1
    game = db.get_game(gid)
    assert game["tags"] == ["手写", "アニメ", "女性視点"]
    assert game["tags_scan"] == []
    assert json.loads(game["tags_manual"]) == game["tags"]
    # 再抓同标签不重复，也不清空任何手写值。
    assert db.merge_fetched_tags(gid, ["アニメ", "手写"]) == []
    assert db.get_game(gid)["tags"] == game["tags"]
