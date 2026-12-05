"""FANZA 手动输入抓取器：无自动抓取（登录墙限制），仅手动输入数据存储。

设计决策（TCY 2026-12-05 拍板）：放弃自动抓取，改手动输入。
原因：FANZA 作品页强制 DMM 账号登录，自动抓取不可行。

此 Fetcher 不发起 HTTP 请求，仅提供：
- 手动输入数据的验证/标准化
- 与其他平台一致的接口（FetcherRegistry 统一路由）
- 封面 URL 下载支持（用户粘贴 URL，工具下载到 covers/）
"""
from __future__ import annotations

import re
from datetime import datetime

from . import BaseFetcher, FetchResult, FetcherRegistry


class FanzaFetcher(BaseFetcher):
    platform = "fanza"
    min_interval = 0.0  # 无网络请求，不限速

    def fetch(self, code: str, **kwargs) -> FetchResult:
        """FANZA 不支持自动抓取，返回明确错误提示。"""
        return FetchResult(
            ok=False, platform=self.platform, code=code,
            error="FANZA 需 DMM 账号登录，自动抓取不可用。请使用「手动输入」填写作品信息。",
        )

    def parse(self, raw: str) -> dict:
        """FANZA 无 HTML 解析（手动输入数据已结构化）。"""
        raise NotImplementedError("FANZA 使用手动输入，无 HTML 解析")

    def validate_manual_input(self, data: dict) -> tuple[bool, str | None]:
        """验证手动输入数据。"""
        title = (data.get("title") or "").strip()
        if not title:
            return False, "作品标题为必填项"
        if len(title) > 200:
            return False, "标题过长（上限 200 字符）"

        cover = (data.get("cover_url") or "").strip()
        if cover and not self._valid_url(cover):
            return False, "封面 URL 格式不正确"

        fanza_url = (data.get("fanza_url") or "").strip()
        if fanza_url and not self._valid_url(fanza_url):
            return False, "FANZA 作品页 URL 格式不正确"

        date_str = (data.get("release_date") or "").strip()
        if date_str:
            try:
                datetime.strptime(date_str, "%Y-%m-%d")
            except ValueError:
                return False, "发售日期格式应为 YYYY-MM-DD"

        return True, None

    def normalize_manual_input(self, data: dict) -> dict:
        """标准化手动输入数据，返回与自动抓取一致的 meta 结构。"""
        return {
            "title": (data.get("title") or "").strip(),
            "cover_url": (data.get("cover_url") or "").strip() or None,
            "release_date": (data.get("release_date") or "").strip() or None,
            "circle": (data.get("circle") or "").strip() or None,
            "tags": [t.strip() for t in (data.get("tags") or "").split(",") if t.strip()],
            "fanza_url": (data.get("fanza_url") or "").strip() or None,
            "manual_input": True,  # 标记为手动输入（区别于自动抓取）
            "fetch_ts": int(__import__("time").time()),
        }

    @staticmethod
    def _valid_url(url: str) -> bool:
        return bool(re.match(r"^https?://[^\s<>\"']+$", url))

    def cover_url(self, meta: dict) -> str | None:
        return meta.get("cover_url")


# 自动注册
FetcherRegistry.register(FanzaFetcher())
