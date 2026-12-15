"""视频刮削：独立数据源、候选预览与人工确认；不自动覆盖手写标题。"""
from __future__ import annotations

import html
import re
import time
from urllib.parse import urlencode, urljoin, quote

import requests

from .fetchers import BaseFetcher, FetchResult

PROVIDERS = {
    "auto_jav": "JAV 自动（JavBus 主源 + JavDB 补全）",
    "tmdb_movie": "TMDB 电影（需 API key）",
    "tmdb_tv": "TMDB 剧集（需 API key）",
    "tv_maze": "TVmaze 剧集（免 key）",
    "anilist": "AniList 动画（免 key）",
    "javdb": "JavDB 番号（免 key）",
    "javbus": "JavBus 番号（自动绑定首选）",
}


def extract_unique_jav_code(text: str) -> str:
    """从文件名/标题提取唯一明确番号；多个候选不擅自二选一。"""
    # 先去掉末尾扩展名，避免 .mp4 被当成 MP-4 与真实番号并列。
    text = re.sub(r"\.[A-Za-z0-9]{2,5}$", "", str(text or "").strip())
    codes = {
        f"{letters.upper()}-{digits}"
        for letters, digits in re.findall(
            r"(?<![A-Za-z0-9])([A-Za-z]{2,12})[-_ ]?([0-9]{1,7})(?![A-Za-z0-9])",
            text,
        )
    }
    return next(iter(codes)) if len(codes) == 1 else ""


def _meta(provider, ident, title, **kwargs):
    base = {"provider": provider, "id": str(ident), "title": str(title or "").strip(),
            "original_title": "", "year": "", "release_date": "", "overview": "",
            "genres": [], "poster_url": "", "source_url": "", "rating": None,
            "studio": "", "credits": [], "kind": ""}
    base.update(kwargs)
    base["genres"] = [str(x) for x in base["genres"] if x][:30]
    people = []
    for item in base["credits"][:50]:
        if isinstance(item, dict):
            name = str(item.get("name") or "").strip()
            if name:
                people.append({"name": name, "role": str(item.get("role") or item.get("character") or "").strip(),
                               "job": str(item.get("job") or "").strip(),
                               "thumb_url": str(item.get("thumb_url") or "").strip()})
        elif str(item or "").strip():
            people.append({"name": str(item).strip(), "role": "", "job": "", "thumb_url": ""})
    base["credits"] = people
    return base


def _json(response):
    if response.status_code == 404:
        raise ValueError("404 作品不存在")
    if response.status_code in (401, 403):
        raise ValueError(f"数据源拒绝访问（HTTP {response.status_code}），请检查 key/地区/站点限制")
    response.raise_for_status()
    return response.json()


class VideoScraper(BaseFetcher):
    platform = "video"
    min_interval = 1.0

    def cache_key(self, code, **kwargs):
        return ("detail:" if kwargs.get("detail") else "search:") + code.casefold()

    def fetch(self, code, **kwargs):
        return self.details(code) if kwargs.get("detail") else self.search(code)

    def parse(self, raw):
        raise NotImplementedError


class TmdbScraper(VideoScraper):
    min_interval = .35

    def __init__(self, media_type="movie", settings=None):
        self.platform = f"tmdb_{media_type}"
        super().__init__()
        self.media_type = media_type
        self.provider_name = f"tmdb_{media_type}"
        self.settings = settings

    def _key(self):
        key = self.settings.get("tmdb_api_key") if self.settings else None
        if not key:
            raise ValueError("TMDB 需要在设置页填写 API key；其他数据源可免 key 使用")
        return key

    def _convert(self, item):
        date = item.get("release_date") or item.get("first_air_date") or ""
        return _meta(self.provider_name, item["id"], item.get("title") or item.get("name"),
                     original_title=item.get("original_title") or item.get("original_name") or "",
                     year=date[:4], release_date=date, overview=item.get("overview") or "",
                     genres=[], poster_url=("https://image.tmdb.org/t/p/w500" + item["poster_path"]) if item.get("poster_path") else "",
                     source_url=f"https://www.themoviedb.org/{self.media_type}/{item['id']}",
                     rating=item.get("vote_average"), kind=self.media_type)

    def _request(self, url):
        try:
            return _json(requests.get(url, timeout=20, headers={"Accept": "application/json"}))
        except requests.RequestException as e:
            raise ValueError(str(e).replace(self._key(), "***"))

    def search(self, query):
        query = " ".join(str(query or "").split())
        if len(query) < 2:
            return FetchResult(ok=False, platform=self.provider_name, code=query, error="搜索词至少 2 个字符")
        url = f"https://api.themoviedb.org/3/search/{self.media_type}?{urlencode({'api_key': self._key(), 'query': query, 'include_adult': 'true', 'language': 'zh-CN'})}"
        data = _json(self._request(url))
        return FetchResult(ok=True, platform=self.provider_name, code=query,
                           meta={"candidates": [self._convert(x) for x in data.get("results", [])[:10]]})

    def details(self, ident):
        if not str(ident).isdigit():
            return FetchResult(ok=False, platform=self.provider_name, code=str(ident), error="TMDB ID 必须为数字")
        url = f"https://api.themoviedb.org/3/{self.media_type}/{ident}?{urlencode({'api_key': self._key(), 'language': 'zh-CN', 'append_to_response': 'credits,genres'})}"
        raw = self._request(url)
        data = self._convert(raw)
        data["genres"] = [x.get("name") for x in raw.get("genres", []) if x.get("name")]
        credits = raw.get("credits") or {}
        cast = credits.get("cast") or []
        crew = credits.get("crew") or []
        def person(item, director=False):
            profile = item.get("profile_path") or ""
            return {"name": item.get("name"), "role": "" if director else (item.get("character") or ""),
                    "job": "Director" if director else "",
                    "thumb_url": "https://image.tmdb.org/t/p/w185" + profile if profile else ""}
        data["credits"] = [person(x) for x in cast[:15] if x.get("name")]
        data["credits"] += [person(x, True) for x in crew if x.get("name") and x.get("job") == "Director"]
        data["imdb_id"] = str(raw.get("imdb_id") or "")  # V04：供 IMDb 官方数据集查分
        return FetchResult(ok=True, platform=self.provider_name, code=str(ident), meta=data)


class TvMazeScraper(VideoScraper):
    platform = "tv_maze"

    min_interval = .5

    def _convert(self, show):
        network = show.get("network") or show.get("webChannel") or {}
        image = show.get("image") or {}
        return _meta("tv_maze", show["id"], show.get("name"), year=(show.get("premiered") or "")[:4],
                     release_date=show.get("premiered") or "", overview=re.sub(r"<[^>]+>", "", show.get("summary") or ""),
                     genres=show.get("genres") or [], poster_url=image.get("original") or image.get("medium") or "",
                     source_url=show.get("url") or "", rating=(show.get("rating") or {}).get("average"),
                     studio=network.get("name") or "", kind="series")

    def search(self, query):
        url = "https://api.tvmaze.com/search/shows?" + urlencode({"q": str(query or "").strip()})
        data = _json(requests.get(url, timeout=20))
        return FetchResult(ok=True, platform="tv_maze", code=query,
                           meta={"candidates": [self._convert(x["show"]) for x in data[:10]]})

    def details(self, ident):
        if not str(ident).isdigit():
            return FetchResult(ok=False, platform="tv_maze", code=str(ident), error="TVmaze ID 必须为数字")
        return FetchResult(ok=True, platform="tv_maze", code=str(ident),
                           meta=self._convert(_json(requests.get(f"https://api.tvmaze.com/shows/{ident}", timeout=20))))


class AniListScraper(VideoScraper):
    platform = "anilist"

    min_interval = 1.0
    endpoint = "https://graphql.anilist.co"
    fields = "id title{romaji english native} startDate{year month day} coverImage{large} genres averageScore description(asHtml:false) siteUrl studios(isMain:true){nodes{name}}"

    def _convert(self, item):
        title = item["title"]
        date = item.get("startDate") or {}
        release = f"{date.get('year') or ''}-{str(date.get('month') or '').zfill(2)}-{str(date.get('day') or '').zfill(2)}" if date.get("year") else ""
        studios = (item.get("studios") or {}).get("nodes") or []
        return _meta("anilist", item["id"], title.get("english") or title.get("romaji") or title.get("native"),
                     original_title=title.get("native") or title.get("romaji") or "",
                     year=str(date.get("year") or ""), release_date=release,
                     overview=html.unescape(re.sub(r"<[^>]+>", "", item.get("description") or "")),
                     genres=item.get("genres") or [], poster_url=(item.get("coverImage") or {}).get("large") or "",
                     source_url=item.get("siteUrl") or "", rating=item.get("averageScore"),
                     studio=" / ".join(x["name"] for x in studios), kind="anime")

    def _call(self, query, variables):
        data = _json(requests.post(self.endpoint, json={"query": query, "variables": variables}, timeout=20))
        if data.get("errors"):
            raise ValueError("AniList 返回错误：" + str(data["errors"][0].get("message"))[:160])
        return data["data"]

    def search(self, query):
        query = str(query or "").strip()
        data = self._call(f"query($search:String!){{Page(perPage:10){{media(search:$search,type:ANIME){{{self.fields}}}}}}}", {"search": query})
        return FetchResult(ok=True, platform="anilist", code=query,
                           meta={"candidates": [self._convert(x) for x in data["Page"]["media"]]})

    def details(self, ident):
        if not str(ident).isdigit():
            return FetchResult(ok=False, platform="anilist", code=str(ident), error="AniList ID 必须为数字")
        data = self._call(f"query($id:Int!){{Media(id:$id,type:ANIME){{{self.fields}}}}}", {"id": int(ident)})
        return FetchResult(ok=True, platform="anilist", code=str(ident), meta=self._convert(data["Media"]))


class JavDbScraper(VideoScraper):
    platform = "javdb"
    min_interval = 3.0
    # 403 类连续失败熔断：避免批量时每部都白打一次请求（TCY 实机 javdb 常态 403）。
    BREAK_THRESHOLD = 3
    BREAK_COOLDOWN = 180.0  # 网络波动窗口通常 1-3 分钟即恢复（2026-12-11 实机：连不上→3分钟后恢复）
    _fail_streak = 0
    _blocked_until = 0.0

    def __init__(self, base_url="https://javdb.com", settings=None):
        super().__init__()
        self.base_url = str(base_url or "https://javdb.com").rstrip("/")
        self.settings = settings
        if not self.base_url.startswith(("https://", "http://")):
            raise ValueError("JavDB 域名必须以 http(s):// 开头")
        if any(x in self.base_url for x in ("?", "#", "\n", "\r")):
            raise ValueError("JavDB 域名只能是站点根地址")

    def _proxy_dict(self):
        proxy = str((self.settings.get("proxy") if self.settings else "") or "").strip()
        if proxy and "://" not in proxy:
            proxy = "http://" + proxy   # 设置页允许填 127.0.0.1:6696
        return {"http": proxy, "https": proxy} if proxy else None

    @staticmethod
    def _is_login_page(raw, final_url=""):
        """JavDB 对部分数据中心出口 302 到登录页，不能误报成“无候选”。"""
        if "/login" in str(final_url or ""):
            return True
        # 正常搜索/详情页也内嵌 username/password 登录表单；有作品链接
        # 时绝不能按登录墙拒绝。只有无候选的纯登录表单才据此判定。
        return ('name="username"' in raw and 'name="password"' in raw
                and 'action="/login"' in raw and 'href="/v/' not in raw)

    def _failure(self, message):
        JavDbScraper._fail_streak += 1
        if JavDbScraper._fail_streak >= JavDbScraper.BREAK_THRESHOLD:
            JavDbScraper._blocked_until = time.time() + JavDbScraper.BREAK_COOLDOWN
        return ValueError(message)

    def _curl_cffi_get(self, url):
        """curl_cffi 模拟真实浏览器 TLS 指纹（TCY 2026-12-11 批准，wheel 2MB）；
        JavDB 官方封禁 Python 类 TLS 指纹（JavSP #581），这是社区标准解法。"""
        try:
            from curl_cffi import requests as curl_requests
        except ImportError:
            self._last_curl_error = "curl_cffi 未安装"
            return None
        self._last_curl_error = ""
        # 实机网络对 javdb 间歇 reset/超时（单次成功率约 75%），内部重试 3 次大幅提升稳定性
        for attempt in range(3):
            try:
                # 实机实验（TCY-PC26 2026-12-11）：JavDB 的 CF 拦 Chrome 系指纹（chrome/edge 全 403），
                # Firefox/Safari 系指纹放行（200+完整候选）——用 safari184。
                r = curl_requests.get(url, impersonate="safari184", timeout=20,
                                      proxies=self._proxy_dict(),
                                      headers={"Accept-Language": "zh-CN,zh;q=0.9"})
                if r.status_code == 200 and "Just a moment" not in r.text:
                    if self._is_login_page(r.text, getattr(r, "url", "")):
                        self._last_curl_error = "当前出口被 JavDB 跳转登录页"
                        break
                    JavDbScraper._fail_streak = 0
                    return r.text
                self._last_curl_error = f"HTTP {r.status_code} / Cloudflare 挑战页"
                time.sleep(2)
            except Exception as exc:
                self._last_curl_error = f"{type(exc).__name__}: {str(exc)[:160]}"
                time.sleep(2)
        return None

    def _request(self, url):
        if time.time() < JavDbScraper._blocked_until:
            raise ValueError("JavDB 已熔断（连续多次失败），本轮跳过；稍后自动恢复")
        try:
            response = requests.get(url, timeout=20, proxies=self._proxy_dict(),
                                    headers={"User-Agent": "Mozilla/5.0 (compatible; TGL/0.3)"})
        except requests.RequestException as exc:
            # 直连 reset/超时也是 curl_cffi 的适用场景；旧代码只有收到
            # 403 响应才走指纹回退，网络异常会错误地直接拉起 Chrome。
            fingerprint = self._curl_cffi_get(url)
            if fingerprint and "Just a moment" not in fingerprint:
                return fingerprint
            raise self._failure(
                f"JavDB 请求失败：{str(exc)[:160]}；curl_cffi 回退也失败："
                f"{self._last_curl_error or '未返回页面'}") from exc
        is_challenge = response.status_code in (401, 403, 503) or "Just a moment" in response.text
        if is_challenge:
            # TLS 指纹被 CF 拦（403 或 200 挑战页）→ curl_cffi 指纹模拟 → 浏览器兜底（三级回退）
            fingerprint = self._curl_cffi_get(url)
            if fingerprint and "Just a moment" not in fingerprint:
                return fingerprint
            raise self._failure(
                f"JavDB 返回 HTTP {response.status_code}；curl_cffi："
                f"{self._last_curl_error or '未返回可用页面'}（不自动换镜像绕过）")
        JavDbScraper._fail_streak = 0
        response.raise_for_status()
        response.encoding = "utf-8"
        if self._is_login_page(response.text, getattr(response, "url", "")):
            raise self._failure("JavDB 当前出口跳转登录页，搜索需要登录态；请更换代理出口或粘贴详情页 HTML 离线绑定")
        return response.text

    def _request_with_browser_fallback(self, url):
        """403/验证页兜底：真实 Chrome 指纹通常能过 Cloudflare（TCY 实机 javdb 常态 403 的应对）。
        熔断激活时不兑底——兑底会掉进真浏览器绕过熔断，也拖慢批量。"""
        if time.time() < JavDbScraper._blocked_until:
            raise ValueError("JavDB 已熔断（连续多次失败），本轮跳过；稍后自动恢复")
        try:
            return self._request(url)
        except (requests.RequestException, ValueError) as http_error:
            from .browser_html import fetch_browser_html
            from .paths import data_file
            try:
                raw = fetch_browser_html(url, data_file("browser_profiles/javdb"), browser_path="")
            except ValueError as browser_error:
                raise ValueError(f"{http_error}；浏览器自动获取也失败：{browser_error}") from browser_error
            if "Just a moment" in raw or "cf-challenge" in raw:
                raise ValueError("浏览器自动获取也遇到 Cloudflare 验证页")
            if self._is_login_page(raw, url):
                raise ValueError("JavDB 当前出口要求登录；请更换代理出口或粘贴详情页 HTML 离线绑定")
            JavDbScraper._fail_streak = 0
            return raw

    @staticmethod
    def _parse_rating(raw):
        """JavDB 详情页评分：`…</span>&nbsp;4.18分, 由507人評價`（繁/简体兼容）；无评分返回空 dict。"""
        m = re.search(r"([\d.]+)\s*分\s*,\s*由\s*([\d,]+)\s*人[評评][价價]", raw) \
            or re.search(r"([\d.]+)\s*,\s*by\s*([\d,]+)\s*users", raw) \
            or re.search(r"([\d.]+)\s*分", raw)
        if not m:
            return {}
        try:
            value = float(m.group(1))
        except ValueError:
            return {}
        votes = 0
        if m.lastindex and m.lastindex >= 2:
            try:
                votes = int(m.group(2).replace(",", ""))
            except ValueError:
                votes = 0
        return {"rating_value": value, "rating_scale": 5.0, "rating_votes": votes, "rating_source": "javdb"}

    def _candidate(self, ident, title, poster="", source=""):
        code = ""
        match = re.search(r"([A-Za-z]{2,12})[-_ ]?(\d{1,7})", title or "")
        if match:
            code = f"{match.group(1).upper()}-{match.group(2)}"
        return _meta("javdb", ident, title, original_title=code, poster_url=poster,
                     source_url=source, kind="adult_video")

    def search(self, query):
        query = str(query or "").strip()
        raw = self._request_with_browser_fallback(self.base_url + "/search?" + urlencode({"q": query, "f": "all"}))
        return self.parse_search_html(query, raw)

    def parse_search_html(self, query, raw):
        found = []
        seen = set()
        for match in re.finditer(r'<a[^>]+href="(/v/[^"?#]+)"[^>]*>(.*?)</a>', raw, re.S | re.I):
            href, block = match.group(1), match.group(2)
            if href in seen:
                continue
            seen.add(href)
            img = re.search(r'<img[^>]+(?:src|data-src)="([^"]+)"[^>]*>', block, re.I)
            alt = re.search(r'<img[^>]+alt="([^"]*)"', block, re.I)
            strong = re.search(r"<strong[^>]*>(.*?)</strong>", block, re.S | re.I)
            title = html.unescape(re.sub(r"<[^>]+>", "", (strong.group(1) if strong else (alt.group(1) if alt else "")))).strip()
            if title:
                found.append(self._candidate(href, title, html.unescape(img.group(1)) if img else "", self.base_url + href))
            if len(found) >= 10:
                break
        return FetchResult(ok=True, platform="javdb", code=query, meta={"candidates": found})

    def details(self, ident):
        if not re.fullmatch(r"/v/[A-Za-z0-9_-]+", str(ident)):
            return FetchResult(ok=False, platform="javdb", code=str(ident), error="JavDB 候选链接无效")
        url = self.base_url + str(ident)
        raw = self._request_with_browser_fallback(url)
        title_match = re.search(r'<meta\s+property="og:title"\s+content="([^"]+)"', raw, re.I) or re.search(r"<h2[^>]*>(.*?)</h2>", raw, re.S | re.I)
        image_match = re.search(r'<meta\s+property="og:image"\s+content="([^"]+)"', raw, re.I)
        title = html.unescape(title_match.group(1) if title_match else "").strip()
        title = re.sub(r"<[^>]+>", "", title).strip()
        if not title:
            raise ValueError("JavDB 详情页未解析到标题，页面结构可能已变化")
        meta = self._candidate(ident, title, html.unescape(image_match.group(1)) if image_match else "", url)
        meta.update(self._parse_rating(raw))
        date = re.search(r'(\d{4}-\d{2}-\d{2})', raw)
        if date:
            meta["release_date"] = meta["year"] = date.group(1)[:4]
            meta["release_date"] = date.group(1)
        return FetchResult(ok=True, platform="javdb", code=str(ident), meta=meta)

    def import_detail_html(self, ident, raw):
        if not re.fullmatch(r"/v/[A-Za-z0-9_-]+", str(ident)):
            raise ValueError("JavDB 候选链接无效")
        title_match = re.search(r'<meta\s+property="og:title"\s+content="([^"]+)"', raw, re.I) or re.search(r"<h2[^>]*>(.*?)</h2>", raw, re.S | re.I)
        image_match = re.search(r'<meta\s+property="og:image"\s+content="([^"]+)"', raw, re.I)
        title = html.unescape(title_match.group(1) if title_match else "").strip()
        title = re.sub(r"<[^>]+>", "", title).strip()
        if not title:
            raise ValueError("粘贴页面未解析到 JavDB 标题，请确认是详情页 HTML")
        meta = self._candidate(ident, title, html.unescape(image_match.group(1)) if image_match else "", self.base_url + str(ident))
        date = re.search(r'(\d{4}-\d{2}-\d{2})', raw)
        if date:
            meta["year"] = date.group(1)[:4]
            meta["release_date"] = date.group(1)
        meta.update(self._parse_rating(raw))
        return meta


class JavBusScraper(JavDbScraper):
    platform = "javbus"
    min_interval = 2.0

    def __init__(self, base_url="https://www.javbus.com", browser_path="", settings=None):
        super().__init__(base_url, settings)
        self.browser_path = str(browser_path or "").strip()

    def _http_request(self, url):
        response = requests.get(url, timeout=20, proxies=self._proxy_dict(),
                                headers={"User-Agent": "Mozilla/5.0 (compatible; TGL/0.3)"})
        if response.status_code in (401, 403, 503):
            raise ValueError(f"JavBus 返回 HTTP {response.status_code}，不自动绕过验证")
        response.raise_for_status()
        response.encoding = "utf-8"
        raw = response.text
        if "Age Verification JavBus" in raw or "/doc/driver-verify" in raw:
            raise ValueError("普通 HTTP 请求遇到年龄验证页")
        return raw

    def _request(self, url):
        try:
            return self._http_request(url)
        except (requests.RequestException, ValueError) as http_error:
            # 不点击确认、不注入 Cookie；真实浏览器也遇验证页时仍失败。
            from .browser_html import fetch_browser_html
            from .paths import data_file
            try:
                raw = fetch_browser_html(url, data_file("browser_profiles/javbus"), browser_path=self.browser_path)
            except ValueError as browser_error:
                raise ValueError(f"{http_error}；浏览器自动获取也失败：{browser_error}；可粘贴详情页 HTML 离线绑定") from browser_error
            if "Age Verification JavBus" in raw or "/doc/driver-verify" in raw:
                raise ValueError("浏览器自动获取也遇到年龄验证页，不自动点击或绕过；可粘贴详情页 HTML 离线绑定")
            return raw

    def _candidate(self, ident, title, poster="", source="", code="", date="", director="", studio="", genres=None, actors=None):
        return _meta("javbus", ident, title, original_title=code, year=date[:4], release_date=date,
                     poster_url=poster, source_url=source, studio=studio, director=director,
                     genres=genres or [], credits=actors or [], kind="adult_video")

    @staticmethod
    def _text(block):
        return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", block)).split())

    def parse_search_html(self, query, raw):
        if "Age Verification JavBus" in raw or "/doc/driver-verify" in raw:
            raise ValueError("粘贴的是 JavBus 年龄确认页，请先在正常浏览器进入详情")
        found = []
        seen = set()
        for match in re.finditer(r'<a[^>]+class="[^"]*movie-box[^"]*"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', raw, re.S | re.I):
            source, block = html.unescape(match.group(1)), match.group(2)
            if source in seen:
                continue
            seen.add(source)
            title_tag = re.search(r"<img[^>]+title=\"([^\"]+)\"", block, re.I)
            dates = re.findall(r"<date[^>]*>(.*?)</date>", block, re.S | re.I)
            code = self._text(dates[0]).upper() if dates else ""
            title = html.unescape(title_tag.group(1)).strip() if title_tag else code
            if not code:
                code = (re.match(r"([A-Za-z0-9]+[-_ ][0-9]+)", title) or ["", ""])[1].upper()
            if not title or not code:
                continue
            image = re.search(r"<img[^>]+src=\"([^\"]+)\"", block, re.I)
            source = urljoin(self.base_url + "/", source)
            found.append(self._candidate(code, title, urljoin(source, html.unescape(image.group(1))) if image else "", source, code, self._text(dates[1]) if len(dates) > 1 else ""))
            if len(found) >= 10:
                break
        # 番号精确匹配优先，其余保留网页原顺序，不把编辑距离当作确定匹配。
        normalized = re.sub(r"[-_ ]", "", query).casefold()
        found.sort(key=lambda item: re.sub(r"[-_ ]", "", item["original_title"]).casefold() != normalized)
        return FetchResult(ok=True, platform="javbus", code=query, meta={"candidates": found})

    def search(self, query):
        query = str(query or "").strip()
        query = extract_unique_jav_code(query) or query
        raw = self._request(self.base_url + "/search/" + quote(query) + "&type=1")
        result = self.parse_search_html(query, raw)
        if result.meta["candidates"]:
            return result
        raw = self._request(self.base_url + "/uncensored/search/" + quote(query) + "&type=1")
        return self.parse_search_html(query, raw)

    def import_detail_html(self, ident, raw):
        if "Age Verification JavBus" in raw or "/doc/driver-verify" in raw:
            raise ValueError("粘贴的是 JavBus 年龄确认页，请先在正常浏览器进入详情")
        source = urljoin(self.base_url + "/", str(ident))
        title_tag = re.search(r"<h3[^>]*>(.*?)</h3>", raw, re.S | re.I)
        title = self._text(title_tag.group(1)) if title_tag else ""
        code = re.search(r"識別碼[^A-Za-z0-9]+([A-Za-z]+[-_ ]?[0-9]+)", self._text(raw), re.I)
        code = code.group(1).upper() if code else ""
        if code and title.upper().startswith(code):
            title = title[len(code):].strip()
        date = re.search(r"發行日期[^0-9]*([0-9]{4}-[0-9]{2}-[0-9]{2})", self._text(raw))
        cover = re.search(r'<a[^>]+class="[^"]*bigImage[^"]*"[^>]+href="([^"]+)"', raw, re.I)
        if not title:
            raise ValueError("粘贴页面未解析到 JavBus 详情标题")
        def field(name):
            match = re.search(r'<span[^>]+class="[^"]*header[^"]*"[^>]*>\s*' + re.escape(name) + r'\s*[:：]?\s*</span>(.*?)(?=<span|<br|</p|</div)', raw, re.S | re.I)
            return self._text(match.group(1))[:150] if match else ""
        genres = [self._text(x) for x in re.findall(r'<span[^>]+class="[^"]*genre[^"]*"[^>]*>(.*?)</span>', raw, re.S | re.I)]
        actors = []
        blocks = re.findall(r'<div[^>]+class="[^"]*avatar-box[^"]*"[^>]*>(.*?)(?=<div[^>]+class="[^"]*avatar-box|<div[^>]+class="[^"]*movie-info|$)', raw, re.S | re.I)
        if blocks:
            for block in blocks[:50]:
                name_match = re.search(r'<div[^>]+class="[^"]*star-name[^"]*"[^>]*>(.*?)</div>', block, re.S | re.I)
                if not name_match:
                    continue
                name = self._text(name_match.group(1))
                image = re.search(r'<img[^>]+(?:src|data-src)="([^"]+)"', block, re.I)
                actors.append({"name": name, "thumb_url": urljoin(source, html.unescape(image.group(1))) if image and name else ""})
        else:
            actors = [self._text(x) for x in re.findall(r'<div[^>]+class="[^"]*star-name[^"]*"[^>]*>(.*?)</div>', raw, re.S | re.I)]
        return self._candidate(source, title, urljoin(source, html.unescape(cover.group(1))) if cover else "", source,
                               code, date.group(1) if date else "", field("導演"), field("製作商"), genres, actors)

    def details(self, ident):
        if not re.fullmatch(r"[A-Za-z0-9]+[-_ ]?[0-9]+", str(ident)):
            return FetchResult(ok=False, platform="javbus", code=str(ident), error="JavBus 番号格式无效")
        return FetchResult(ok=True, platform="javbus", code=str(ident),
                           meta=self.import_detail_html(ident, self._request(self.base_url + "/" + quote(str(ident)))))


class AutoJavScraper(VideoScraper):
    """JAV 自动聚合（TCY 2026-12-11 拍板）：JavBus 主源，JavDB 补候选与评分；
    用户只需关心批量/单独刮削与要不要封面，不用分辨源。"""
    platform = "auto_jav"
    min_interval = 2.0

    def __init__(self, settings=None):
        super().__init__()
        self.settings = settings
        self._javbus = JavBusScraper(settings=settings)
        self._javdb = JavDbScraper(settings.get("javdb_base_url") if settings else "https://javdb.com", settings)

    def search(self, query):
        code = extract_unique_jav_code(query) or str(query or "").strip()
        errors = []
        candidates = []
        try:
            r = self._javbus.fetch_with_retry(code, max_retries=2)
            if r.ok:
                candidates.extend(r.meta.get("candidates", []))
            else:
                errors.append(f"JavBus：{r.error or '无候选'}")
        except (ValueError, TypeError) as e:
            errors.append(f"JavBus：{e}")
        try:
            r = self._javdb.fetch_with_retry(code, max_retries=1)
            if r.ok:
                existing = {re.sub(r"[-_ ]", "", c.get("original_title") or "").casefold() for c in candidates}
                for c in r.meta.get("candidates", []):
                    key = re.sub(r"[-_ ]", "", c.get("original_title") or "").casefold()
                    if key and key in existing:
                        continue
                    candidates.append(c)
            else:
                errors.append(f"JavDB：{r.error or '无候选'}")
        except (ValueError, TypeError) as e:
            errors.append(f"JavDB：{e}")
        if not candidates:
            raise ValueError("；".join(errors) or "两个源都没有候选")
        normalized = re.sub(r"[-_ ]", "", code).casefold()
        candidates.sort(key=lambda c: re.sub(r"[-_ ]", "", c.get("original_title") or "").casefold() != normalized)
        return FetchResult(ok=True, platform="auto_jav", code=code,
                           meta={"candidates": candidates[:10], "source_errors": errors})

    def details(self, ident):
        ident = str(ident or "")
        if re.fullmatch(r"/v/[A-Za-z0-9_-]+", ident):
            return self._javdb.fetch_with_retry(ident, detail=True, max_retries=1)
        return self._javbus.fetch_with_retry(ident, detail=True, max_retries=2)

    def rating_completion(self, code, meta):
        """JavBus 候选绑定后补 JavDB 评分；失败留空不阻塞绑定，并记录具体诊断。"""
        meta = dict(meta or {})
        if meta.get("rating_value") is not None:
            return meta
        normalized = re.sub(r"[-_ ]", "", str(code or "")).casefold()
        if not normalized:
            return meta
        reason = ""
        matched = False
        try:
            r = self._javdb.fetch_with_retry(str(code), max_retries=1)
            if not r.ok:
                reason = r.error or "搜索失败"
            for c in r.meta.get("candidates", []):
                if re.sub(r"[-_ ]", "", c.get("original_title") or "").casefold() == normalized:
                    matched = True
                    d = self._javdb.fetch_with_retry(c["id"], detail=True, max_retries=1)
                    if not d.ok:
                        reason = d.error or "详情获取失败"
                    elif d.meta.get("rating_value") is None:
                        reason = "详情页未解析到评分"
                    else:
                        for key in ("rating_value", "rating_scale", "rating_votes", "rating_source"):
                            meta[key] = d.meta[key]
                        reason = ""
                    break
            if not matched and not reason:
                reason = "搜索结果没有同番号候选，未擅自借用其他作品评分"
        except (ValueError, TypeError) as exc:
            reason = str(exc)
        if reason:
            from . import oplog
            oplog.log("VIDEO-SCRAPE-RATING", f"JavDB 评分补全未成功：{reason[:240]}")
        return meta


class VideoScraperRegistry:
    @staticmethod
    def get(provider, settings=None):
        if provider == "tmdb_movie":
            return TmdbScraper("movie", settings)
        if provider == "tmdb_tv":
            return TmdbScraper("tv", settings)
        if provider == "tv_maze":
            return TvMazeScraper()
        if provider == "anilist":
            return AniListScraper()
        if provider == "javdb":
            return JavDbScraper(settings.get("javdb_base_url") if settings else "https://javdb.com", settings)
        if provider == "javbus":
            return JavBusScraper(settings=settings)
        if provider == "auto_jav":
            return AutoJavScraper(settings)
        raise ValueError("未知视频数据源")

    @classmethod
    def search(cls, provider, query, settings=None):
        scraper = cls.get(provider, settings)
        return scraper.fetch_with_retry(str(query or "").strip(), max_retries=2)

    @classmethod
    def details(cls, provider, ident, settings=None):
        scraper = cls.get(provider, settings)
        return scraper.fetch_with_retry(str(ident), detail=True, max_retries=2)
