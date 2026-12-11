"""顶部平台库：多平台归属、多选并集、范围统计、持久化与旧链接兼容。"""
import json

from tgl.core.settings import Settings
from tgl.web.app import create_app


def _app(tmp_path):
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    db = app.config["DB"]
    fixtures = [
        ("双平台游戏", {"dlsite": ["RJ01"], "steam": ["1174180"], "pro": []}, 1073741824, 5, "dlsite", "Unity"),
        ("Steam独立游戏", {"dlsite": [], "steam": ["1245620"], "pro": []}, 2147483648, 0, "steam", "RPG"),
        ("无平台游戏", {"dlsite": [], "steam": [], "pro": []}, 3221225472, 3, "", "Unity"),
        ("FANZA游戏", {"dlsite": [], "steam": [], "pro": ["d_12345"]}, 4294967296, 0, "fanza", "RPG"),
    ]
    for name, codes, size, rating, platform, engine in fixtures:
        gid = db.create_manual_game(name, "")
        db._set(gid, codes=json.dumps(codes), size_bytes=size, rating=rating,
                platform=platform, engine=engine)
    return app


def test_scope_uses_platform_membership_not_single_main_platform(tmp_path):
    app = _app(tmp_path)
    app.config["SETTINGS"].update(library_platforms=["steam"])
    html = app.test_client().get("/wall").get_data(as_text=True)
    assert "双平台游戏" in html       # 主显示为 DLsite，但仍属于 Steam 库
    assert "Steam独立游戏" in html
    assert "无平台游戏" not in html and "FANZA游戏" not in html
    assert "总库存 4 款" in html
    assert "当前范围：2 款" in html and "已评分 1" in html


def test_scope_multi_select_stats_and_regular_filter_and(tmp_path):
    app = _app(tmp_path)
    app.config["SETTINGS"].update(library_platforms=["dlsite", "steam"])
    c = app.test_client()
    html = c.get("/wall").get_data(as_text=True)
    assert "当前范围：2 款" in html and "3.00 GB" in html
    filtered = c.get("/wall?engine=Unity").get_data(as_text=True)
    assert "双平台游戏" in filtered and "Steam独立游戏" not in filtered
    assert "无平台游戏" not in filtered
    assert "结果 1 / 当前范围 2" in filtered


def test_scope_none_api_persistence_and_legacy_mapping(tmp_path):
    app = _app(tmp_path)
    st = app.config["SETTINGS"]
    c = app.test_client()
    assert c.post("/api/library_platforms", json={"platforms": ["none"]}).get_json()["ok"]
    assert Settings(st.path).get("library_platforms") == ["none"]
    html = c.get("/wall").get_data(as_text=True)
    assert "无平台游戏" in html and "双平台游戏" not in html
    assert c.post("/api/library_platforms", json={"platforms": ["none", "steam"]}).status_code == 400
    legacy_html = c.get("/wall?platform=steam").get_data(as_text=True)
    assert "Steam独立游戏" in legacy_html and "无平台游戏" not in legacy_html
    # 旧链接只影响本次 GET，不再偷偷覆盖已保存的平台范围。
    assert Settings(st.path).get("library_platforms") == ["none"]
    empty_html = c.get("/wall?platform=").get_data(as_text=True)
    assert "无平台游戏" in empty_html and "Steam独立游戏" in empty_html
    assert Settings(st.path).get("library_platforms") == ["none"]
