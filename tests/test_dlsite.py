"""DLsite 抓取与合并测试（monkeypatch 网络，不发真请求）。"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from tgl.core import dlsite as dl  # noqa: E402

FAKE_HTML = '''
<html><head>
<meta property="og:title" content="テスト作品　完成版">
<meta property="og:image" content="https://img.dlsite.jp/resize/test.jpg">
</head><body>
<div class="maker_name"><a href="...">テストサークル</a></div>
<a class="_genre" href="#">RPG</a><a class="_genre" href="#">石刻</a>
作品発売日 2023年10月14日
<span>R18</span></body></html>
'''


class FakeResponse:
    def __init__(self, status=200, text="", url=""):
        self.status_code = status
        self.text = text
        self.url = url


def test_parse_work_page():
    meta = dl.parse_work_page(FAKE_HTML)
    assert meta["title"] == "テスト作品　完成版"
    assert meta["cover_url"].endswith("test.jpg")
    assert meta["circle"] == "テストサークル"
    assert "RPG" in meta["tags"] and "石刻" in meta["tags"]
    assert meta["release_date"] == "2023年10月14日"
    assert meta["r18"] is True


def test_work_urls_order():
    urls = dl._work_urls("RJ299002")
    assert urls[0].startswith("https://www.dlsite.com/maniax/")
    assert "product_id/RJ299002.html" in urls[0]


def test_fetch_tries_sections(monkeypatch):
    f = dl.DLsiteFetcher(min_interval=0)
    calls = []

    def fake_get(url, **kw):
        calls.append(url)
        if "maniax" in url:
            return FakeResponse(404, url=url)
        return FakeResponse(200, url=url, text=FAKE_HTML)

    monkeypatch.setattr(f.session, "get", fake_get)
    meta = f.fetch("RG123456")
    assert meta["code"] == "RG123456"
    assert len(calls) == 2   # maniax 404 → home 命中


def test_fetch_all_fail_returns_none(monkeypatch):
    f = dl.DLsiteFetcher(min_interval=0)
    monkeypatch.setattr(f.session, "get",
                        lambda url, **kw: FakeResponse(404, url=url))
    assert f.fetch("RJ999999") is None


def test_fetch_with_cache(monkeypatch, tmp_path):
    cache = str(tmp_path / "cache.json")
    f = dl.DLsiteFetcher(min_interval=0)
    monkeypatch.setattr(f, "fetch", lambda code: {"title": "x", "code": code})
    m1 = dl.fetch_with_cache(f, "RJ1", cache)
    assert m1["title"] == "x"
    # 第二次走缓存（fetch 被替换为会抛错的版本以证明未调用）
    def boom(code):
        raise RuntimeError("should not be called")
    monkeypatch.setattr(f, "fetch", boom)
    m2 = dl.fetch_with_cache(f, "RJ1", cache)
    assert m2["title"] == "x"


def test_rate_limit(monkeypatch):
    tick = [0]
    def clock():
        tick[0] += 1
        return [0, 0, 10, 10, 10, 10, 10, 10][tick[0] - 1] if tick[0] <= 8 else 10
    f = dl.DLsiteFetcher(min_interval=3.0, clock=clock)
    slept = []
    monkeypatch.setattr(time_mod := __import__("time"), "sleep",
                        lambda s: slept.append(s))
    monkeypatch.setattr(f.session, "get", lambda url, **kw: FakeResponse(404, url=url))
    f.fetch("RJ1")
    assert any(s >= 3 for s in slept)


def test_parse_modern_genre_block_with_vue_comments():
    html = '''<dt class="c-productInfo__key">ジャンル</dt>
    <dd class="c-productInfo__value"><div><!--[--><a href="/maniax/fsr/=/genre/073/"><!--[--><!--[-->アニメ<!--]--></a>
    <a href="/maniax/fsr/=/genre/060/"><!--[-->女性視点<!--]--></a><!--]--></div></dd>
    <a href="/maniax/fsr/=/genre/048/"><span>页头热门词</span></a>'''
    meta = dl.parse_work_page(html)
    assert meta["tags"] == ["アニメ", "女性視点"]
    assert "页头热门词" not in meta["tags"]


def test_fetch_cache_refreshes_only_legacy_empty_tags(monkeypatch, tmp_path):
    cache_path = str(tmp_path / "cache.json")
    dl.save_cache(cache_path, {"RJ1": {"tags": []}, "RJ2": {"tags": [], "_tags_parser": 2}})
    f = dl.DLsiteFetcher(min_interval=0)
    calls = []

    def fresh(code):
        calls.append(code)
        return {"code": code, "tags": ["新标签"], "_tags_parser": 2}

    monkeypatch.setattr(f, "fetch", fresh)
    assert dl.fetch_with_cache(f, "RJ1", cache_path)["tags"] == ["新标签"]
    assert dl.fetch_with_cache(f, "RJ2", cache_path)["tags"] == []
    assert calls == ["RJ1"]


def test_merge_meta():
    tags = ["RPG"]
    out = dl.merge_meta(tags, {"tags": ["RPG", "石刻", "魔法"]})
    assert out["tags_added"] == ["石刻", "魔法"]
    assert tags == ["RPG", "石刻", "魔法"]
    out2 = dl.merge_meta(tags, None)
    assert out2["tags_added"] == []


def test_parse_update_date():
    """官方更新日（TCY 2026-12-05）：最終更新日解析，旧文本+新 SPA dt/dd 双路径。"""
    html_old = '<html><body>最終更新日 2026年4月1日</body></html>'
    assert dl.parse_work_page(html_old)["update_date"] == "2026年4月1日"
    html_spa = ('<dt class="c-productInfo__key">最終更新日</dt>'
                '<dd class="c-productInfo__value"><a>2026/04/01</a></dd>')
    assert dl.parse_work_page(html_spa)["update_date"] == "2026/04/01"


def test_update_date_norm():
    """_update_date_of 归一化 YYYY-MM-DD；>入库日期即官方有新版。"""
    from tgl.web.app import _update_date_of, _date_of
    g = {"dlsite_meta": json.dumps({"update_date": "2026/04/01"}), "date": "2024-01-01"}
    assert _update_date_of(g) == "2026-04-01"
    assert _update_date_of(g) > _date_of(g)
    g2 = {"dlsite_meta": json.dumps({"update_date": "2026年4月1日"}), "date": "2024-01-01"}
    assert _update_date_of(g2) == "2026-04-01"
    g3 = {"dlsite_meta": "{}", "date": "2024-01-01"}
    assert _update_date_of(g3) == ""
