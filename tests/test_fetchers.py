"""多平台抓取器测试：BaseFetcher/SteamFetcher/VndbFetcher/FanzaFetcher。

测试策略：
- 单元测试：parse/validate/normalize 等纯函数（不发起 HTTP）
- 集成测试：真实 API 调用（标记 @pytest.mark.integration，可选执行）
- 边界测试：无效输入/网络错误/空响应/特殊字符
"""
from __future__ import annotations

import json
import pytest

from tgl.core.fetchers import BaseFetcher, FetchResult, FetcherRegistry
from tgl.core.fetchers.steam_fetcher import SteamFetcher
from tgl.core.fetchers.vndb_fetcher import VndbFetcher, _levenshtein
from tgl.core.fetchers.fanza_fetcher import FanzaFetcher


# ---------- BaseFetcher ----------

class TestBaseFetcher:
    def test_fetch_result_dataclass(self):
        r = FetchResult(ok=True, platform="test", code="123", meta={"title": "T"})
        assert r.ok is True
        assert r.platform == "test"
        assert r.cached is False

    def test_fetcher_registry_register_and_get(self):
        f = SteamFetcher()
        FetcherRegistry.register(f)
        assert FetcherRegistry.get("steam") is f
        assert "steam" in FetcherRegistry.platforms()

    def test_fetcher_registry_unknown_platform(self):
        r = FetcherRegistry.fetch("unknown", "123")
        assert r.ok is False
        assert "no fetcher registered" in r.error


# ---------- SteamFetcher ----------

class TestSteamFetcher:
    def test_parse_normal(self):
        f = SteamFetcher()
        raw = json.dumps({
            "name": "艾尔登法环",
            "type": "game",
            "header_image": "https://cdn.akamai.steamstatic.com/steam/apps/1245620/header.jpg",
            "release_date": {"date": "2022年2月25日"},
            "developers": ["FromSoftware"],
            "publishers": ["Bandai Namco"],
            "categories": [{"description": "单人"}, {"description": "多人"}],
            "genres": [{"description": "动作"}, {"description": "角色扮演"}],
            "is_free": False,
            "dlc": [1, 2, 3],
            "short_description": "魂系开放世界",
        })
        meta = f.parse(raw)
        assert meta["title"] == "艾尔登法环"
        assert meta["cover_url"] == "https://cdn.akamai.steamstatic.com/steam/apps/1245620/header.jpg"
        assert meta["release_date"] == "2022-02-25"
        assert meta["developers"] == ["FromSoftware"]
        assert meta["publishers"] == ["Bandai Namco"]
        assert "单人" in meta["tags"]
        assert "动作" in meta["tags"]
        assert meta["dlc_count"] == 3

    def test_parse_date_chinese(self):
        assert SteamFetcher._parse_date("2022年2月25日") == "2022-02-25"
        assert SteamFetcher._parse_date("2024年12月1日") == "2024-12-01"

    def test_parse_date_english(self):
        assert SteamFetcher._parse_date("Feb 25, 2022") == "2022-02-25"
        assert SteamFetcher._parse_date("Dec 1, 2024") == "2024-12-01"

    def test_parse_date_iso(self):
        assert SteamFetcher._parse_date("2022-02-25") == "2022-02-25"

    def test_parse_date_invalid(self):
        assert SteamFetcher._parse_date("") is None
        assert SteamFetcher._parse_date("unknown") is None
        assert SteamFetcher._parse_date("2022-13-45") is None  # 无效月份日期

    def test_fetch_invalid_appid(self):
        f = SteamFetcher()
        r = f.fetch("not_a_number")
        assert r.ok is False
        assert "invalid Steam AppID" in r.error

    def test_fetch_empty_appid(self):
        f = SteamFetcher()
        r = f.fetch("")
        assert r.ok is False

    def test_cover_url(self):
        f = SteamFetcher()
        assert f.cover_url({"cover_url": "http://x"}) == "http://x"
        assert f.cover_url({}) is None

    def test_force_bypasses_cache(self, monkeypatch):
        f = SteamFetcher()
        f._cache = {"3782910": {"title": "旧缓存"}}
        monkeypatch.setattr(f, "_throttle", lambda: None)
        monkeypatch.setattr(f, "fetch", lambda code, **kwargs: FetchResult(
            ok=True, platform="steam", code=code, meta={"title": "新抓取"}))
        assert f.fetch_with_retry("3782910").meta["title"] == "旧缓存"
        assert f.fetch_with_retry("3782910", force=True).meta["title"] == "新抓取"

    def test_fetch_region_fallback(self, monkeypatch):
        """3782910 实测形态：国区 false、美区有效，不能把区域限制误报成无效。"""
        calls = []

        class Resp:
            def __init__(self, payload):
                self.payload = payload

            def raise_for_status(self):
                pass

            def json(self):
                return self.payload

        def fake_get(url, params, proxies, timeout):
            calls.append(params["cc"])
            ok = params["cc"] == "us"
            return Resp({"3782910": {"success": ok, "data": {
                "type": "game", "name": "Goblin Nest", "release_date": {"date": ""}
            } if ok else {}}})

        monkeypatch.setattr("tgl.core.fetchers.steam_fetcher.requests.get", fake_get)
        r = SteamFetcher().fetch("3782910")
        assert r.ok is True
        assert r.meta["title"] == "Goblin Nest"
        assert r.meta["type"] == "game"
        assert r.meta["store_region"] == "us"
        assert r.meta["requested_region"] == "cn"
        assert calls == ["cn", "us"]

    def test_fetch_all_regions_missing_is_not_dlc_diagnosis(self, monkeypatch):
        class Resp:
            def raise_for_status(self):
                pass

            def json(self):
                return {"9999999": {"success": False}}

        monkeypatch.setattr("tgl.core.fetchers.steam_fetcher.requests.get",
                            lambda *args, **kwargs: Resp())
        r = SteamFetcher().fetch("9999999")
        assert r.ok is False
        assert "疑似无效或已下架" in r.error
        assert "DLC" not in r.error


# ---------- VndbFetcher ----------

class TestVndbFetcher:
    def test_search_cache_isolated_by_title(self, monkeypatch):
        f = VndbFetcher()
        f._cache = {}
        monkeypatch.setattr(f, "_throttle", lambda: None)
        monkeypatch.setattr(f, "fetch", lambda code, **kwargs: FetchResult(
            ok=True, platform="vndb", code=code,
            meta={"matches": [{"title": kwargs["search_title"], "confidence": 1.0}]}))
        first = f.fetch_with_retry("search", search_title="Alpha")
        second = f.fetch_with_retry("search", search_title="Beta")
        assert first.meta["matches"][0]["title"] == "Alpha"
        assert second.meta["matches"][0]["title"] == "Beta"
        assert set(f._cache) == {"search:alpha", "search:beta"}

    def test_parse_normal(self):
        f = VndbFetcher()
        raw = json.dumps({
            "title": "Senren * Banka",
            "image": {"url": "https://t.vndb.org/cv/123.jpg"},
            "released": "2016-07-29",
            "developers": [{"name": "Yuzusoft"}],
            "rating": 76.4,
            "length": 4,
            "tags": [{"name": "Romance"}, {"name": "Fantasy"}],
            "description": "A visual novel...",
        })
        meta = f.parse(raw)
        assert meta["title"] == "Senren * Banka"
        assert meta["cover_url"] == "https://t.vndb.org/cv/123.jpg"
        assert meta["release_date"] == "2016-07-29"
        assert meta["developers"] == ["Yuzusoft"]
        assert meta["rating"] == 76.4
        assert meta["length"] == "长(30-50h)"
        assert "Romance" in meta["tags"]

    def test_match_confidence_exact(self):
        assert VndbFetcher._match_confidence("Steins;Gate", "STEINS;GATE") == 1.0
        assert VndbFetcher._match_confidence("clannad", "CLANNAD") == 1.0

    def test_match_confidence_contains(self):
        c = VndbFetcher._match_confidence("Steins", "Steins;Gate")
        assert c >= 0.9

    def test_match_confidence_levenshtein(self):
        assert _levenshtein("abc", "abc") == 0
        assert _levenshtein("abc", "abd") == 1
        assert _levenshtein("abc", "abcd") == 1
        assert _levenshtein("", "abc") == 3

    def test_cover_url(self):
        f = VndbFetcher()
        assert f.cover_url({"cover_url": "http://x"}) == "http://x"
        assert f.cover_url({}) is None


# ---------- FanzaFetcher ----------

class TestFanzaFetcher:
    def test_fetch_returns_manual_required(self):
        f = FanzaFetcher()
        r = f.fetch("d_848845")
        assert r.ok is False
        assert "手动输入" in r.error

    def test_validate_manual_input_valid(self):
        f = FanzaFetcher()
        ok, err = f.validate_manual_input({
            "title": "测试作品",
            "cover_url": "https://pics.dmm.co.jp/test.jpg",
            "release_date": "2024-01-15",
        })
        assert ok is True
        assert err is None

    def test_validate_manual_input_missing_title(self):
        f = FanzaFetcher()
        ok, err = f.validate_manual_input({"title": ""})
        assert ok is False
        assert "必填" in err

    def test_validate_manual_input_long_title(self):
        f = FanzaFetcher()
        ok, err = f.validate_manual_input({"title": "x" * 201})
        assert ok is False
        assert "过长" in err

    def test_validate_manual_input_invalid_url(self):
        f = FanzaFetcher()
        ok, err = f.validate_manual_input({
            "title": "Test",
            "cover_url": "not_a_url",
        })
        assert ok is False
        assert "URL" in err

    def test_validate_manual_input_invalid_date(self):
        f = FanzaFetcher()
        ok, err = f.validate_manual_input({
            "title": "Test",
            "release_date": "2024-13-45",
        })
        assert ok is False
        assert "日期" in err

    def test_normalize_manual_input(self):
        f = FanzaFetcher()
        meta = f.normalize_manual_input({
            "title": "  测试作品  ",
            "cover_url": "https://pics.dmm.co.jp/test.jpg",
            "release_date": "2024-01-15",
            "circle": "测试社团",
            "tags": "标签1, 标签2 ,标签3",
            "fanza_url": "https://www.dmm.co.jp/dc/doujin/-/detail/=/cid=d_123456/",
        })
        assert meta["title"] == "测试作品"
        assert meta["cover_url"] == "https://pics.dmm.co.jp/test.jpg"
        assert meta["release_date"] == "2024-01-15"
        assert meta["circle"] == "测试社团"
        assert meta["tags"] == ["标签1", "标签2", "标签3"]
        assert meta["manual_input"] is True
        assert "fetch_ts" in meta

    def test_normalize_manual_input_empty_tags(self):
        f = FanzaFetcher()
        meta = f.normalize_manual_input({"title": "Test", "tags": ""})
        assert meta["tags"] == []

    def test_cover_url(self):
        f = FanzaFetcher()
        assert f.cover_url({"cover_url": "http://x"}) == "http://x"
        assert f.cover_url({}) is None


# ---------- 集成测试（真实 API，可选执行） ----------

@pytest.mark.integration
class TestSteamIntegration:
    def test_fetch_real_appid(self):
        f = SteamFetcher()
        r = f.fetch_with_retry("1245620")  # 艾尔登法环
        assert r.ok is True
        assert r.meta["title"] == "艾尔登法环"
        assert r.meta["cover_url"].startswith("https://")
        assert r.meta["release_date"] == "2022-02-24"  # Steam 实际返回 2022 年 2 月 24 日（带空格）


@pytest.mark.integration
class TestVndbIntegration:
    def test_search_real_title(self):
        f = VndbFetcher()
        r = f.fetch_with_retry("search", search_title="千恋万花")
        assert r.ok is True
        assert r.meta["count"] >= 1
        assert r.meta["matches"][0]["title"] == "Senren * Banka"
