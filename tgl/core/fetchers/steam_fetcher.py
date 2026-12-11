"""Steam 商店元数据抓取：Storefront API。

实测（2026-12-05）：API 稳定无需登录，字段全，中文支持好。
限速：~200 次/5 分钟，min_interval=1.5s 足够安全。
"""
from __future__ import annotations

import json
import re

import requests
from urllib.parse import quote

from . import BaseFetcher, FetchResult, FetcherRegistry


class SteamFetcher(BaseFetcher):
    platform = "steam"
    min_interval = 1.5  # Steam API 限制较宽松

    _API = "https://store.steampowered.com/api/appdetails"

    def fetch(self, code: str, **kwargs) -> FetchResult:
        """code = Steam AppID（纯数字字符串）"""
        appid = code.strip()
        if not appid.isdigit():
            return FetchResult(ok=False, platform=self.platform, code=code,
                             error=f"invalid Steam AppID: {appid}")

        requested_cc = (kwargs.get("cc") or "cn").lower()
        proxies = kwargs.get("proxies")
        # 国区 success=false 不等于 AppID 无效：成人/区域限制作品可能在其他区正常返回。
        # 实测 3782910 Goblin Nest：cn=false，us/jp=true（2026-12-06）。
        for cc in dict.fromkeys((requested_cc, "us", "jp")):
            params = {"appids": appid, "l": kwargs.get("lang", "schinese"), "cc": cc}
            try:
                r = requests.get(self._API, params=params, proxies=proxies, timeout=20)
                r.raise_for_status()
                data = r.json()
            except requests.exceptions.HTTPError as e:
                return FetchResult(ok=False, platform=self.platform, code=code,
                                 error=f"HTTP {r.status_code}: {str(e)[:100]}")
            except Exception as e:
                return FetchResult(ok=False, platform=self.platform, code=code,
                                 error=str(e)[:200])

            app_data = data.get(appid, {})
            if not app_data.get("success"):
                continue
            meta = self.parse(json.dumps(app_data.get("data", {})))
            meta["appid"] = appid
            meta["store_region"] = cc
            meta["requested_region"] = requested_cc
            meta["fetch_ts"] = int(__import__("time").time())
            # 站点评分（V04 游戏库版）：优先官方 appreviews；被劫持/反爬 302 时
            # 用搜索页 tooltip 好评率兜底（TCY 实机 2026-12-11：appreviews 全面 302，搜索页正常）。
            # 两条路都失败则评分留空，不影响元数据抓取。
            try:
                rating = self._fetch_rating(appid, str(meta.get("title") or ""), proxies)
                if rating:
                    meta.update(rating)
            except Exception:
                pass
            return FetchResult(ok=True, platform=self.platform, code=code, meta=meta)

        return FetchResult(ok=False, platform=self.platform, code=code,
                         error="Steam 各区域均未返回有效数据（疑似无效或已下架）")

    def _fetch_rating(self, appid: str, title: str, proxies=None) -> dict | None:
        """返回 {rating_value, rating_scale, rating_votes, rating_source} 或 None。

        路径 1：官方 appreviews JSON（需网络直通 Steam）。
        路径 2：搜索页 data-tooltip-html 好评率（TCY 实机唯一可用路径；按游戏名搜索后
        匹配 data-ds-appid 行，兼容中文「N 篇」与英文「N user reviews」格式）。"""
        h = {"User-Agent": "Mozilla/5.0 (compatible; TGL/0.3)"}
        try:
            rev = requests.get(
                f"https://store.steampowered.com/appreviews/{appid}?json=1&language=schinese&purchase_type=all",
                proxies=proxies, timeout=20, headers=h)
            summary = (rev.json() or {}).get("query_summary") or {}
            total = int(summary.get("total_reviews") or 0)
            if total > 0:
                return {"rating_value": round(int(summary.get("total_positive") or 0) / total * 100, 1),
                        "rating_scale": 100.0, "rating_votes": total, "rating_source": "steam"}
        except Exception:
            pass
        term = quote(title or appid)
        try:
            r = requests.get(f"https://store.steampowered.com/search/?term={term}&l=schinese",
                             proxies=proxies, timeout=20, headers=h)
            import html as _html
            for chunk in re.split(r'<a class="search_result_row', r.text)[1:]:
                m_id = re.search(r'data-ds-appid="([\d,]+)"', chunk)
                m_tip = re.search(r'data-tooltip-html="([^"]+)"', chunk)
                if not (m_id and m_tip):
                    continue
                if appid not in [x.strip() for x in m_id.group(1).split(",")]:
                    continue
                tip = _html.unescape(m_tip.group(1))
                mp = re.search(r"(\d+)\s*%", tip)
                if not mp:
                    continue
                mv = re.search(r"([\d,]+)\s*(?:篇|user reviews)", tip)
                votes = int(mv.group(1).replace(",", "")) if mv else 0
                return {"rating_value": float(mp.group(1)), "rating_scale": 100.0,
                        "rating_votes": votes, "rating_source": "steam"}
        except Exception:
            pass
        return None

    def parse(self, raw: str) -> dict:
        d = json.loads(raw)
        # 发售日期：Steam 返回 "2022年2月25日" 或 "Feb 25, 2022"
        release = d.get("release_date", {})
        date_str = release.get("date", "")
        date_iso = self._parse_date(date_str)

        # 标签：categories + genres 合并去重
        tags = []
        for c in d.get("categories", []):
            desc = c.get("description", "")
            if desc and desc not in tags:
                tags.append(desc)
        for g in d.get("genres", []):
            desc = g.get("description", "")
            if desc and desc not in tags:
                tags.append(desc)

        return {
            "title": d.get("name", ""),
            "type": d.get("type", ""),
            "cover_url": d.get("header_image"),
            "release_date": date_iso,
            "release_date_raw": date_str,
            "developers": d.get("developers", []),
            "publishers": d.get("publishers", []),
            "tags": tags,
            "is_free": d.get("is_free", False),
            "dlc_count": len(d.get("dlc", [])),
            "description": d.get("short_description", ""),
        }

    @staticmethod
    def _parse_date(date_str: str) -> str | None:
        """解析 Steam 日期为 YYYY-MM-DD。"""
        if not date_str:
            return None
        # 中文格式：2022年2月25日 或 2022 年 2 月 24 日（带空格）
        m = re.match(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", date_str)
        if m:
            y, mo, d = m.groups()
            return f"{y}-{int(mo):02d}-{int(d):02d}"
        # 英文格式：Feb 25, 2022
        m = re.match(r"([A-Za-z]+)\s+(\d{1,2}),\s+(\d{4})", date_str)
        if m:
            months = {"Jan":1,"Feb":2,"Mar":3,"Apr":4,"May":5,"Jun":6,
                      "Jul":7,"Aug":8,"Sep":9,"Oct":10,"Nov":11,"Dec":12}
            mo = months.get(m.group(1)[:3])
            if mo:
                return f"{m.group(3)}-{mo:02d}-{int(m.group(2)):02d}"
        # ISO 格式验证有效性
        if re.match(r"\d{4}-\d{2}-\d{2}", date_str):
            try:
                from datetime import datetime
                datetime.strptime(date_str[:10], "%Y-%m-%d")
                return date_str[:10]
            except ValueError:
                return None
        return None

    def cover_url(self, meta: dict) -> str | None:
        return meta.get("cover_url")


# 自动注册
FetcherRegistry.register(SteamFetcher())
