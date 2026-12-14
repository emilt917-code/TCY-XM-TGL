"""设置页即时保存：单字段更新、校验、背景与失败回滚。"""
import io

import pytest

from tgl.core.settings import Settings
from tgl.web.app import create_app


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    return app


def _post(client, field, value):
    return client.post("/api/settings/update", json={"field": field, "value": value})


def test_settings_form_contains_global_fields_and_autosave_ui(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    html = app.test_client().get("/settings").get_data(as_text=True)
    assert html.index('id="settings-global"') < html.index("</form>")
    assert "保存全局 / 游戏库 / 视频库设置</button><span" not in html
    assert 'id="settings-save-state"' in html and "自动保存已开启" in html
    assert "/api/settings/update" in html and "/api/settings/background" in html
    assert "录入后立即自动检查冲突并保存" in html


def test_single_field_update_preserves_unrelated_settings(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    settings = app.config["SETTINGS"]
    settings.update(page_size=40, video_scan_roots=["D:/old-video"], proxy="http://127.0.0.1:6696")
    client = app.test_client()
    response = _post(client, "scan_roots", " D:/Games/A \n\nD:/Games/B\n")
    assert response.status_code == 200 and response.get_json()["value"] == ["D:/Games/A", "D:/Games/B"]
    assert settings.get("page_size") == 40
    assert settings.get("video_scan_roots") == ["D:/old-video"]
    assert settings.get("proxy") == "http://127.0.0.1:6696"
    saved = Settings(settings.path)
    assert saved.get("scan_roots") == ["D:/Games/A", "D:/Games/B"]
    assert saved.get("page_size") == 40


@pytest.mark.parametrize("field,value,expected", [
    ("steam_client_roots", "C:/Steam\nD:/Steam", ["C:/Steam", "D:/Steam"]),
    ("whitelist_extra", "Cache\nTemp", ["Cache", "Temp"]),
    ("mtool_path", " C:/MTool/MTool.exe ", "C:/MTool/MTool.exe"),
    ("dlsite_cookie", " secret-cookie ", "secret-cookie"),
    ("tmdb_api_key", " secret-key ", "secret-key"),
    ("proxy", " 127.0.0.1:6696 ", "127.0.0.1:6696"),
    ("mpv_path", "", "mpv"),
    ("javdb_base_url", "", "https://javdb.com"),
    ("page_size", "20", 20),
    ("video_proxy_cache_limit_mb", "2048", 2048),
    ("video_preview_volume", "37", 37),
    ("video_seek_seconds", {"short": "3", "medium": "7", "long": "12"},
     {"short": 3, "medium": 7, "long": 12}),
    ("batch_platforms", ["steam", "steam", "vndb"], ["steam", "vndb"]),
])
def test_all_immediate_setting_fields(tmp_path, monkeypatch, field, value, expected):
    app = _app(tmp_path, monkeypatch)
    response = _post(app.test_client(), field, value)
    assert response.status_code == 200, response.get_data(as_text=True)
    assert response.get_json()["value"] == expected
    assert app.config["SETTINGS"].get(field) == expected


@pytest.mark.parametrize("field,value", [
    ("page_size", "-1"), ("page_size", "2.5"),
    ("video_proxy_cache_limit_mb", "-1"), ("video_proxy_cache_limit_mb", "2.5"),
    ("video_proxy_cache_limit_mb", "1048577"),
    ("video_preview_volume", "101"), ("video_preview_volume", "abc"),
    ("video_seek_seconds", {"short": 0}),
    ("batch_platforms", ["fanza"]),
    ("scan_roots", {"not": "lines"}),
    ("not_a_setting", "x"),
])
def test_invalid_immediate_update_is_rejected_without_overwrite(tmp_path, monkeypatch, field, value):
    app = _app(tmp_path, monkeypatch)
    settings = app.config["SETTINGS"]
    before = dict(settings.data)
    response = _post(app.test_client(), field, value)
    assert response.status_code == 400
    assert response.get_json()["message"]
    assert settings.data == before


def test_background_upload_and_clear_are_independent(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    settings = app.config["SETTINGS"]
    settings.update(page_size=30)
    client = app.test_client()
    response = client.post("/api/settings/background", data={
        "bg_file": (io.BytesIO(b"\xff\xd8fake-image"), "background.jpg"),
    }, content_type="multipart/form-data")
    assert response.status_code == 200, response.get_data(as_text=True)
    bg_path = settings.get("bg_custom")
    assert bg_path.endswith("bg.jpg")
    with open(bg_path, "rb") as handle:
        assert handle.read() == b"\xff\xd8fake-image"
    assert settings.get("page_size") == 30
    cleared = client.post("/api/settings/background", data={"clear": "1"})
    assert cleared.status_code == 200 and settings.get("bg_custom") == ""
    assert settings.get("page_size") == 30
    assert client.post("/api/settings/background", data={}).status_code == 400


def test_failed_disk_write_rolls_back_memory_and_returns_error(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    settings = app.config["SETTINGS"]
    settings.update(scan_roots=["D:/before"], page_size=20)

    def fail_save():
        raise OSError("read-only test")

    monkeypatch.setattr(settings, "save", fail_save)
    with pytest.raises(OSError):
        settings.update(scan_roots=["D:/memory-only"])
    assert settings.get("scan_roots") == ["D:/before"]
    response = _post(app.test_client(), "scan_roots", "D:/after")
    assert response.status_code == 500
    assert settings.get("scan_roots") == ["D:/before"]
    assert Settings(settings.path).get("scan_roots") == ["D:/before"]
