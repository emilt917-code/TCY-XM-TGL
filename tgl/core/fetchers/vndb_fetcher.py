"""VNDB 元数据抓取：公开 HTTP API + 标题匹配。

实测（2026-12-05）：API 稳定无需 key，标题匹配效果好，字段全。
限速：官方 200 req/min，min_interval=0.5s 足够安全。
"""
from __future__ import annotations

import json

import requests

from . import BaseFetcher, FetchResult, FetcherRegistry


class VndbFetcher(BaseFetcher):
    platform = "vndb"
    min_interval = 0.5

    def cache_key(self, code: str, **kwargs) -> str:
        """标题搜索不能共用常量 search 缓存，否则不同游戏会拿到上一标题候选。"""
        if code == "search":
            title = (kwargs.get("search_title") or "").strip().casefold()
            return f"search:{title}"
        return code

    _API = "https://api.vndb.org/kana/vn"

    def fetch(self, code: str, **kwargs) -> FetchResult:
        """code = VNDB ID（v12345）或标题搜索（需 kwargs 指定 search=True）"""
        search_title = kwargs.get("search_title")
        if search_title:
            return self._search(search_title, **kwargs)

        # 直接按 VNDB ID 查询
        vid = code.strip()
        if not vid.startswith("v"):
            vid = "v" + vid
        payload = {
            "filters": ["id", "=", vid],
            "fields": "title,titles.title,titles.lang,titles.official,image.url,released,developers.name,developers.original,rating,votecount,length,tags.name,description",
            "results": 1,
        }
        return self._do_query(payload, code)

    def _search(self, title: str, **kwargs) -> FetchResult:
        """标题搜索，返回多个候选供选择。"""
        payload = {
            "filters": ["search", "=", title],
            "fields": "title,titles.title,titles.lang,titles.official,image.url,released,developers.name,developers.original,rating,votecount,length",
            "results": kwargs.get("results", 5),
            "sort": "rating",
            "reverse": True,
        }
        result = self._do_query(payload, title)
        if result.ok and result.meta.get("matches"):
            # 计算匹配置信度
            for m in result.meta["matches"]:
                m["confidence"] = self._match_confidence(title, m.get("title", ""))
        return result

    def _do_query(self, payload: dict, code: str) -> FetchResult:
        try:
            r = requests.post(
                self._API,
                json=payload,
                headers={"Content-Type": "application/json", "User-Agent": "TGL/0.3"},
                timeout=20,
            )
            r.raise_for_status()
            data = r.json()
        except requests.exceptions.HTTPError as e:
            return FetchResult(ok=False, platform=self.platform, code=code,
                             error=f"HTTP {r.status_code}: {str(e)[:100]}")
        except Exception as e:
            return FetchResult(ok=False, platform=self.platform, code=code,
                             error=str(e)[:200])

        results = data.get("results", [])
        if not results:
            return FetchResult(ok=False, platform=self.platform, code=code,
                             error="no results found")

        # 单条查询返回单条 meta，搜索返回列表
        if payload.get("results") == 1:
            meta = self.parse(json.dumps(results[0]))
            meta["fetch_ts"] = int(__import__("time").time())
            return FetchResult(ok=True, platform=self.platform, code=code, meta=meta)
        else:
            matches = [self.parse(json.dumps(r)) for r in results]
            return FetchResult(ok=True, platform=self.platform, code=code,
                             meta={"matches": matches, "count": len(matches)})

    def parse(self, raw: str) -> dict:
        d = json.loads(raw)
        # VNDB length: 1=很短 2=短 3=中等 4=长 5=很长
        length_map = {1: "很短(<2h)", 2: "短(2-10h)", 3: "中等(10-30h)",
                      4: "长(30-50h)", 5: "很长(>50h)"}
        length = d.get("length")
        return {
            "id": d.get("id", ""),
            "title": d.get("title", ""),
            "title_variants": [d.get("title", "")] + [t.get("title", "") for t in d.get("titles", [])],
            "cover_url": d.get("image", {}).get("url"),
            "release_date": d.get("released"),
            "developers": [dev.get("name") for dev in d.get("developers", [])],
            "developers_original": [dev.get("original") for dev in d.get("developers", []) if dev.get("original")],
            "rating": d.get("rating"),
            # 统一站点评分键（V04 游戏库版）：VNDB rating 为 0-100 加权分，votecount 为评价人数
            "rating_value": d.get("rating"), "rating_scale": 100.0,
            "rating_votes": d.get("votecount") or 0, "rating_source": "vndb",
            "length": length_map.get(length, "未知"),
            "tags": [t.get("name") for t in d.get("tags", [])[:10]],
            "description": d.get("description", "")[:500] if d.get("description") else "",
        }

    @staticmethod
    def _match_confidence(query: str, title: str) -> float:
        """标题匹配置信度（0.0~1.0）。"""
        q = query.lower().strip()
        t = title.lower().strip()
        if q == t:
            return 1.0
        if q in t or t in q:
            return 0.95
        # 编辑距离
        dist = _levenshtein(q, t)
        max_len = max(len(q), len(t))
        if max_len == 0:
            return 0.0
        similarity = 1.0 - dist / max_len
        return round(similarity, 2)

    def cover_url(self, meta: dict) -> str | None:
        return meta.get("cover_url")


def _levenshtein(a: str, b: str) -> int:
    """计算编辑距离（轻量实现）。"""
    if len(a) < len(b):
        a, b = b, a
    if len(b) == 0:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a):
        curr = [i + 1]
        for j, cb in enumerate(b):
            cost = 0 if ca == cb else 1
            curr.append(min(curr[-1] + 1, prev[j + 1] + 1, prev[j] + cost))
        prev = curr
    return prev[-1]


# 自动注册
FetcherRegistry.register(VndbFetcher())
