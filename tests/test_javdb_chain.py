"""JavDB 代理、回退顺序、登录页诊断与搜索缓存边界。"""
import requests
import pytest

from tgl.core.fetchers import FetchResult
from tgl.core.settings import Settings
from tgl.core.video_scrapers import JavBusScraper, JavDbScraper


@pytest.fixture(autouse=True)
def reset_breaker():
    JavDbScraper._fail_streak = 0
    JavDbScraper._blocked_until = 0.0
    yield
    JavDbScraper._fail_streak = 0
    JavDbScraper._blocked_until = 0.0


def _response(text="<html>ok</html>", status=200, url="https://javdb.com/search?q=ADN-476"):
    response = requests.Response()
    response.status_code = status
    response._content = text.encode("utf-8")
    response.url = url
    return response


def test_proxy_without_scheme_is_normalized_for_both_http_clients(tmp_path, monkeypatch):
    settings = Settings(str(tmp_path / "settings.json"))
    settings.update(proxy="127.0.0.1:6696")
    scraper = JavDbScraper(settings=settings)
    assert scraper._proxy_dict() == {"http": "http://127.0.0.1:6696",
                                     "https": "http://127.0.0.1:6696"}
    seen = {}

    def fake_get(url, **kwargs):
        seen["kwargs"] = kwargs
        return _response()

    monkeypatch.setattr(requests, "get", fake_get)
    scraper._request("https://javdb.com/search?q=ADN-476")
    assert seen["kwargs"]["proxies"]["https"] == "http://127.0.0.1:6696"
    bus = JavBusScraper(settings=settings)
    bus._http_request("https://www.javbus.com/ADN-476")
    assert seen["kwargs"]["proxies"]["http"] == "http://127.0.0.1:6696"


def test_connection_reset_uses_curl_cffi_before_browser(tmp_path, monkeypatch):
    scraper = JavDbScraper(settings=Settings(str(tmp_path / "settings.json")))
    monkeypatch.setattr(requests, "get", lambda *a, **kw: (_ for _ in ()).throw(
        requests.ConnectionError("simulated SNI reset")))
    monkeypatch.setattr(scraper, "_curl_cffi_get", lambda url: "<html>recovered</html>")
    monkeypatch.setattr("tgl.core.browser_html.fetch_browser_html",
                        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("不应跳过 curl 直接开浏览器")))
    assert scraper._request_with_browser_fallback("https://javdb.com/search?q=ADN-476") == "<html>recovered</html>"


def test_login_redirect_is_explicit_error_not_empty_candidates(tmp_path, monkeypatch):
    scraper = JavDbScraper(settings=Settings(str(tmp_path / "settings.json")))
    monkeypatch.setattr(requests, "get", lambda *a, **kw: _response(
        '<form action="/login"><input name="username"><input name="password"></form>',
        url="https://javdb.com/login"))
    with pytest.raises(ValueError, match="登录"):
        scraper._request("https://javdb.com/search?q=ADN-476")


def test_empty_search_is_not_cached_and_cache_files_are_provider_specific(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("tgl.core.fetchers.BaseFetcher._throttle", lambda self: None)
    scraper = JavDbScraper(settings=Settings(str(tmp_path / "settings.json")))
    calls = []

    def empty(code, **kwargs):
        calls.append(code)
        return FetchResult(ok=True, platform="javdb", code=code, meta={"candidates": []})

    scraper.fetch = empty
    scraper.fetch_with_retry("ADN-476")
    scraper.fetch_with_retry("ADN-476")
    assert len(calls) == 2
    assert scraper._cache_file.name == "fetch_cache_javdb.json"
    scraper.fetch = lambda code, **kw: FetchResult(
        ok=True, platform="javdb", code=code, meta={"candidates": [{"id": "/v/a"}]})
    assert scraper.fetch_with_retry("ADN-476").cached is False
    assert scraper.fetch_with_retry("ADN-476").cached is True
    bus = JavBusScraper()
    assert bus._cache_file.name == "fetch_cache_javbus.json"


def test_legacy_empty_cached_search_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("tgl.core.fetchers.BaseFetcher._throttle", lambda self: None)
    scraper = JavDbScraper(settings=Settings(str(tmp_path / "settings.json")))
    scraper._cache["search:adn-476"] = {"candidates": []}
    calls = []
    scraper.fetch = lambda code, **kw: calls.append(code) or FetchResult(
        ok=True, platform="javdb", code=code, meta={"candidates": [{"id": "/v/a"}]})
    result = scraper.fetch_with_retry("ADN-476")
    assert result.ok and not result.cached and len(calls) == 1


def test_search_page_embedded_login_form_is_not_login_wall():
    raw = '<form action="/login"><input name="username"><input name="password"></form><a href="/v/abc">work</a>'
    assert not JavDbScraper._is_login_page(raw, "https://javdb.com/search?q=ADN-476")
    assert JavDbScraper._is_login_page('<form action="/login"><input name="username"><input name="password"></form>')
