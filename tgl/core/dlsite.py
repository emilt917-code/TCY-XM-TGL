"""DLsite 信息抓取：限速 + 本地缓存 + 年龄确认 cookie + 可选代理。

设计原则（TCY 定）：谨慎反爬 —— 请求间隔 ≥3s、结果永久缓存、失败即弃不重试轰炸。
cookie/proxy 由 TCY 提供配置。
"""
from __future__ import annotations

import json
import re
import threading
import time

import requests

_MIN_INTERVAL = 3.0          # 两次请求最小间隔（秒）
_LAST_REQUEST = [0.0]

# 番号前缀 → 候选作品页（按序尝试）
_SECTIONS = ["maniax", "home", "pro", "books"]


def _work_urls(code: str) -> list[str]:
    base = "https://www.dlsite.com"
    return [f"{base}/{sec}/work/=/product_id/{code}.html" for sec in _SECTIONS]


def _strip_tags(html: str) -> str:
    return re.sub(r"<[^>]+>", "", html).strip()


_DEFAULT_COVER_MARK = "/home/summary_large_image"      # 站点兜底图（非作品封面）
_CIRCLE_JUNK = {"サークル一覧", "サークル", "サークル検索"}


def parse_work_page(html: str) -> dict:
    """从作品页 HTML 提取元数据（正则轻解析，不依赖 bs4）。

    2026-11-29 加固（TCY 实测 RJ242995 抓到 サークル一覧/站点兜底图）：
    - 旧作品页是 Vue/SPA 壳，DOM 正则全落空 → 从 og:title 括号与内嵌 JSON 取社团
    - og:image 为站点兜底图时丢弃（避免下载到横幅）
    - 通用日期兜底移除（会抓到无关年份）
    """
    meta: dict = {}
    m = re.search(r'<meta property="og:title" content="([^"]+)"', html)
    if m:
        raw_title = _strip_tags(m.group(1))
        clean = re.sub(r"\s*\|\s*DLsite\s*$", "", raw_title)
        m2 = re.match(r"^(.*?)\s*\[([^\[\]]+)\]\s*$", clean)
        if m2:
            meta["title"] = m2.group(1).strip()
            meta["circle_from_title"] = m2.group(2).strip()
        else:
            meta["title"] = clean.strip()
    m = re.search(r'<meta property="og:image" content="([^"]+)"', html)
    if m and _DEFAULT_COVER_MARK not in m.group(1):
        meta["cover_url"] = m.group(1)
    m = re.search(r'class="maker_name"[^>]*>.*?<a[^>]*>([^<]+)</a>', html, re.S)
    if m:
        meta["circle"] = _strip_tags(m.group(1))
    if not meta.get("circle"):
        m = re.search(r'<a href="[^"]*circle[^"]*"[^>]*>([^<]{2,60})</a>', html)
        if m:
            meta["circle"] = _strip_tags(m.group(1))
    # 社团可信度裁决：导航垃圾词 / 缺失 → og:title 括号 → 内嵌 SPA JSON（RG\d+ 相邻串）
    if not meta.get("circle") or meta["circle"] in _CIRCLE_JUNK:
        if meta.get("circle_from_title"):
            meta["circle"] = meta["circle_from_title"]
        else:
            m = re.search(r'"(RG\d+)","((?:[^"\\]|\\.){1,80})"', html)
            if m:
                meta["circle"] = m.group(2).encode().decode("unicode_escape")
    meta.pop("circle_from_title", None)
    # 类型标签：2026 现行 dt/dd 区块内链接夹 Vue 注释，必须先限定作品信息
    # 区块再去注释；不能全页抓 /genre/，否则会把页头热门关键词混入作品标签。
    genres = []
    modern = re.search(
        r'<dt[^>]*>\s*ジャンル\s*</dt>\s*<dd[^>]*>(.*?)</dd>', html, re.S)
    if modern:
        block = re.sub(r"<!--.*?-->", "", modern.group(1), flags=re.S)
        genres = [_strip_tags(a) for a in
                  re.findall(r"<a\b[^>]*>(.*?)</a>", block, re.S)]
    if not genres:
        genres = re.findall(r'class="_genre[^"]*"[^>]*>([^<]+)</a>', html)
    if not genres:
        genres = re.findall(r'href="[^"]*/genre/[^"]*"[^>]*>([^<]{1,30})</a>', html)
    if not genres:
        genres = re.findall(r'<th>ジャンル</th>\s*<td>(.*?)</td>', html, re.S) and \
            re.findall(r'>([^<>]{1,30})</a>', re.findall(
                r'<th>ジャンル</th>\s*<td>(.*?)</td>', html, re.S)[0])
    meta["tags"] = sorted({g.strip() for g in genres if g.strip()})
    m = re.search(r'作品発売日[^<]*<[^>]*>(?:\s|<[^>]*>)*([0-9／/-]{8,12})', html)
    if m:
        meta["release_date"] = m.group(1).replace("／", "/")
    if "release_date" not in meta:
        m = re.search(r'発売日[^0-9]{0,20}(20\d{2}年\d{1,2}月\d{1,2}日|\d{4}-\d{2}-\d{2})', html)
        if m:
            meta["release_date"] = m.group(1)
    # 新版 SPA 页面（TCY 2026-12-04 项3 实测 RJ01578853）：
    # <dt class="c-productInfo__key">販売日</dt><dd class="c-productInfo__value">...<a>2026年4月1日</a></dd>
    # 旧正则不匹配「販売日」且日期隔在多层标签+含数字属性里，单独处理 dt/dd 结构
    if "release_date" not in meta:
        m = re.search(r'<dt[^>]*>販売日</dt>\s*<dd[^>]*>(.*?)</dd>', html, re.S)
        if m:
            seg = m.group(1)
            dm = re.search(r'(20\d{2})年(\d{1,2})月(\d{1,2})日', seg) or \
                 re.search(r'(20\d{2})[／/](\d{1,2})[／/](\d{1,2})', seg) or \
                 re.search(r'(20\d{2})-(\d{2})-(\d{2})', seg)
            if dm:
                meta["release_date"] = f"{dm.group(1)}/{int(dm.group(2)):02d}/{int(dm.group(3)):02d}"
    # 官方更新日（TCY 2026-12-05：新资源比对用——>本地入库日期即提示官方有新版）
    if "update_date" not in meta:
        m = re.search(r'最終更新日[^0-9]{0,20}(20\d{2}年\d{1,2}月\d{1,2}日|\d{4}-\d{2}-\d{2}|\d{4}[／/]\d{1,2}[／/]\d{1,2})', html)
        if m:
            meta["update_date"] = m.group(1)
    if "update_date" not in meta:
        m = re.search(r'<dt[^>]*>最終更新日</dt>\s*<dd[^>]*>(.*?)</dd>', html, re.S)
        if m:
            seg = m.group(1)
            dm = re.search(r'(20\d{2})年(\d{1,2})月(\d{1,2})日', seg) or \
                 re.search(r'(20\d{2})[／/](\d{1,2})[／/](\d{1,2})', seg) or \
                 re.search(r'(20\d{2})-(\d{2})-(\d{2})', seg)
            if dm:
                meta["update_date"] = f"{dm.group(1)}/{int(dm.group(2)):02d}/{int(dm.group(3)):02d}"
    # DLsite 评分（SPA 壳页也带 schema.org 微数据）："ratingValue":"4.54" / "ratingCount":"6204"
    m = re.search(r'"ratingValue"\s*:\s*"?([\d.]+)"?', html) or \
        re.search(r'itemprop="ratingValue"[^>]*>\s*([\d.]+)', html)
    if m:
        meta["dl_rating"] = float(m.group(1))
    m = re.search(r'"ratingCount"\s*:\s*"?([\d,]+)"?', html) or \
        re.search(r'itemprop="ratingCount"[^>]*>\s*([\d,]+)', html)
    if m:
        meta["dl_rating_count"] = int(m.group(1).replace(",", ""))
    # 统一站点评分键（V04 游戏库版）：多平台汇聚写入 games.site_rating，5 星制
    if meta.get("dl_rating") is not None:
        meta["rating_value"] = meta["dl_rating"]
        meta["rating_scale"] = 5.0
        meta["rating_votes"] = meta.get("dl_rating_count") or 0
        meta["rating_source"] = "dlsite"
    # 隐藏/受限/已下架作品：og:title 是站点默认标语或正文含"未找到"
    if "ダウンロードなら「DLsite" in meta.get("title", "") or \
            "一致する作品は見つかりませんでした" in html:
        meta["unavailable"] = True
    meta["r18"] = bool(re.search(r"R18|18禁|成人向け", html))
    return meta


class DLsiteFetcher:
    def __init__(self, cookie: str = "", proxy: str = "",
                 min_interval: float = _MIN_INTERVAL, clock=None):
        self.session = requests.Session()
        # 年龄确认 cookie（R18 页面必须）
        self.session.cookies.set("adultchecked", "1", domain=".dlsite.com")
        if cookie:
            for pair in cookie.split(";"):
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    self.session.cookies.set(k.strip(), v.strip(), domain=".dlsite.com")
        self.proxies = {"http": proxy, "https": proxy} if proxy else None
        self.min_interval = min_interval
        self.clock = clock or time.monotonic
        self.last_error = ""                # 最近一次失败原因（日志诊断用）
        self.headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                      "AppleWebKit/537.36 Chrome/120 Safari/537.36",
                        "Referer": "https://www.dlsite.com/"}

    def _throttle(self):
        now = self.clock()
        wait = self.min_interval - (now - _LAST_REQUEST[0])
        if wait > 0:
            time.sleep(wait)
        _LAST_REQUEST[0] = self.clock()

    def fetch(self, code: str) -> dict | None:
        """抓取单码信息；失败返回 None，原因聚合进 self.last_error。

        仅接受真作品页：被删/不可见作品会 302 回首页或搜索页（仍是 200，
        og:title 为站点标语），旧判据因此把首页元数据当作品入库（RJ01576207 事故）。
        """
        html = None
        reasons = []
        for url in _work_urls(code):
            self._throttle()
            try:
                r = self.session.get(url, headers=self.headers,
                                     proxies=self.proxies, timeout=20)
            except requests.RequestException as e:
                reasons.append(f"网络:{type(e).__name__}")
                continue
            if r.status_code != 200:
                reasons.append(f"{url.split('.com')[1].split('/')[1]} HTTP {r.status_code}")
                continue
            r.encoding = "utf-8"   # DLsite 全站 UTF-8；缺 charset 时 requests 按 latin-1 解出乱码
            if "/product_id/" not in r.url:
                reasons.append(f"重定向非作品页({r.url.split('.com')[-1][:40]})")
                continue
            if "work_name" in r.text or "og:title" in r.text:
                html = r.text
                break
        self.last_error = " | ".join(reasons) if reasons else ""
        if not html:
            return None
        meta = parse_work_page(html)
        meta["code"] = code
        meta["_tags_parser"] = 2
        if meta.get("unavailable"):
            self.last_error = "作品不可见（IP限制/年龄墙/已下架）"
            return None
        return meta

    def download_cover(self, cover_url: str, save_path: str) -> bool:
        try:
            self._throttle()
            r = self.session.get(cover_url, headers=self.headers,
                                 proxies=self.proxies, timeout=30)
            if r.status_code == 200 and r.content[:2] != b"":
                with open(save_path, "wb") as f:
                    f.write(r.content)
                return True
        except (requests.RequestException, OSError):
            pass
        return False


def merge_meta(game_tags: list[str], meta: dict | None) -> dict:
    """合并抓取元数据（纯函数）：返回新标签列表，不修改入参。"""
    if not meta or not meta.get("tags"):
        return {"tags_new": list(game_tags), "tags_added": [], "meta": meta}
    existing = {t.lower() for t in game_tags}
    added = []
    for t in meta["tags"]:
        if t.lower() not in existing:
            game_tags.append(t)
            existing.add(t.lower())
            added.append(t)
    return {"tags_new": list(game_tags), "tags_added": added, "meta": meta}


_cache_lock = threading.Lock()   # A5：缓存读改写与清空共用锁，防并发丢缓存


def load_cache(cache_path: str) -> dict:
    with _cache_lock:
        return _load_cache_unlocked(cache_path)


def _load_cache_unlocked(cache_path: str) -> dict:
    try:
        with open(cache_path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_cache(cache_path: str, cache: dict):
    with _cache_lock:
        _save_cache_unlocked(cache_path, cache)


def _save_cache_unlocked(cache_path: str, cache: dict):
    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=1)


def clear_cache(cache_path: str) -> bool:
    """清空缓存文件（与抓取共用锁：清后写回会重新 load 空文件，旧条目不会复活）。"""
    import os as _os
    with _cache_lock:
        existed = _os.path.isfile(cache_path)
        if existed:
            _os.remove(cache_path)
        return existed


def fetch_with_cache(fetcher: DLsiteFetcher, code: str, cache_path: str,
                     force: bool = False) -> dict | None:
    """带永久缓存的抓取入口（cache: {code: meta|null}）。

    A5：网络请求在锁外；写回前在锁内重新 load，
    并发（单款+批量+清缓存）不再丢失其他 code 的条目，
    清空后进行中的任务也只会写回自己的新条目。
    """
    with _cache_lock:
        cache = _load_cache_unlocked(cache_path)
    if not force and code in cache:
        cached = cache[code]
        # 旧解析器曾把现行页面标签静默保存成 []。仅让这类旧条目自动
        # 重抓一次；新解析器确认无标签的作品仍走缓存，不反复请求。
        stale_empty_tags = (isinstance(cached, dict) and cached.get("tags") == []
                            and cached.get("_tags_parser") != 2)
        if not stale_empty_tags:
            return cached
    meta = fetcher.fetch(code)          # 网络请求，锁外
    if meta is not None:
        with _cache_lock:               # 只缓存成功结果；失败可随时重试
            fresh = _load_cache_unlocked(cache_path)
            fresh[code] = meta
            _save_cache_unlocked(cache_path, fresh)
    return meta
