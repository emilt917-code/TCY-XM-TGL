"""统一平台字段手写覆盖：有效值、原始数据隔离、清空恢复与输入校验。"""
import json

from tgl.core.platforms import platform_meta
from tgl.web.app import create_app, _platform_cards


def _app(tmp_path):
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    db = app.config["DB"]
    gid = db.create_manual_game("测试游戏", "")
    raw = {"title": "Goblin Nest", "appid": "3782910", "developers": ["原始开发商"],
           "release_date": "2026-03-26", "tags": ["原始标签"]}
    db._set(gid, codes=json.dumps({"dlsite": [], "steam": ["3782910"], "pro": []}),
            platform="steam", steam_meta=json.dumps(raw))
    return app, gid, raw


def test_platform_edit_saves_overlay_without_mutating_raw(tmp_path):
    app, gid, raw = _app(tmp_path)
    db = app.config["DB"]
    c = app.test_client()
    r = c.post(f"/api/platform_meta/{gid}/steam", json={"changes": {
        "title": "手写标题", "circle": "手写开发商", "rating": "88.5",
        "release_date": "2026-04-01", "tags": "手写A，手写B"}})
    assert r.status_code == 200 and r.get_json()["meta"]["title"] == "手写标题"
    saved = db.get_game(gid)
    assert json.loads(saved["steam_meta"]) == raw       # 原始抓取未被编辑
    manual = json.loads(saved["platform_meta_manual"])["steam"]
    assert manual["title"] == "手写标题" and manual["tags"] == ["手写A", "手写B"]
    effective = platform_meta(saved, "steam")
    assert effective["title"] == "手写标题" and effective["circle"] == "手写开发商"
    assert effective["appid"] == "3782910"
    card = _platform_cards(saved, "")[0]
    assert card["title"] == "手写标题" and card["circle"] == "手写开发商"
    assert "title" in card["manual_fields"]

    # 清空标题手写值 → 恢复原始标题，其他覆盖保留
    r = c.post(f"/api/platform_meta/{gid}/steam", json={"changes": {"title": ""}})
    assert r.get_json()["meta"]["title"] == "Goblin Nest"
    assert json.loads(db.get_game(gid)["platform_meta_manual"])["steam"]["circle"] == "手写开发商"


def test_platform_edit_validation_does_not_write(tmp_path):
    app, gid, _ = _app(tmp_path)
    db = app.config["DB"]
    c = app.test_client()
    for changes in ({"unknown": "x"}, {"rating": "-1"}, {"release_date": "not-date"}):
        assert c.post(f"/api/platform_meta/{gid}/steam",
                      json={"changes": changes}).status_code == 400
    assert db.get_game(gid)["platform_meta_manual"] == "{}"
    assert c.post(f"/api/platform_meta/{gid}/vndb",
                  json={"changes": {"title": "不存在平台"}}).status_code == 400
