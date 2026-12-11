"""多平台抓取器注册表：统一路由、限速、错误处理。

设计原则（TCY 定）：
- 每平台独立限速器，互不干扰
- 失败即弃不重试轰炸（指数退避上限 3 次）
- 结果永久缓存，重复抓取直接读缓存
- 人工字段（*_manual）永不被抓取覆盖
"""
from __future__ import annotations

import json
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..paths import data_file


@dataclass
class FetchResult:
    """抓取结果统一封装。"""
    ok: bool
    platform: str
    code: str
    meta: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    cached: bool = False


class BaseFetcher(ABC):
    """平台抓取器抽象基类。"""

    platform: str = ""           # "dlsite" | "fanza" | "steam" | "vndb"
    min_interval: float = 3.0    # 两次请求最小间隔（秒）

    def __init__(self):
        self._last_request = 0.0
        self._lock = threading.Lock()
        # data_file 返回 str；此前直接调用 read_text/write_text 会被静默
        # except 吞掉，导致缓存实际从未落盘。统一转为 Path。
        self._cache_file = Path(data_file(f"fetch_cache_{self.platform}.json"))
        self._cache: dict[str, dict] = self._load_cache()

    def _load_cache(self) -> dict[str, dict]:
        try:
            value = json.loads(self._cache_file.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except Exception:
            return {}

    def _save_cache(self):
        try:
            temporary = self._cache_file.with_name(self._cache_file.name + ".tmp")
            temporary.write_text(json.dumps(self._cache, ensure_ascii=False, indent=1),
                                 encoding="utf-8")
            temporary.replace(self._cache_file)
        except Exception:
            pass

    def _throttle(self):
        """限速：确保两次请求间隔 >= min_interval。"""
        with self._lock:
            now = time.monotonic()
            elapsed = now - self._last_request
            if elapsed < self.min_interval:
                time.sleep(self.min_interval - elapsed)
            self._last_request = time.monotonic()

    def _get_cached(self, code: str) -> dict | None:
        with self._lock:
            cached = self._cache.get(code)
            # 旧版本曾把空候选永久写缓存，不能只阻止新写入而继续读旧毒数据。
            if (isinstance(cached, dict) and "candidates" in cached
                    and not cached["candidates"]):
                self._cache.pop(code, None)
                return None
            return cached

    def _set_cached(self, code: str, meta: dict):
        with self._lock:
            self._cache[code] = meta
            self._save_cache()

    @abstractmethod
    def fetch(self, code: str, **kwargs) -> FetchResult:
        """抓取单款作品元数据。

        Args:
            code: 平台识别码（RJ 码 / d_ 码 / Steam AppID / VNDB 标题）
            **kwargs: 平台特定参数（如 cookie、proxy、search_title）

        Returns:
            FetchResult: ok=True 时 meta 含标准字段
        """
        ...

    @abstractmethod
    def parse(self, raw: str) -> dict[str, Any]:
        """解析原始响应（HTML/JSON）→ 标准字段字典。"""
        ...

    def cover_url(self, meta: dict) -> str | None:
        """从元数据提取封面 URL（子类可覆盖）。"""
        return meta.get("cover_url")

    def cache_key(self, code: str, **kwargs) -> str:
        """缓存键默认只按作品码；搜索型 Fetcher 必须覆盖并包含查询条件。"""
        return code

    def fetch_with_retry(self, code: str, max_retries: int = 3,
                         force: bool = False, **kwargs) -> FetchResult:
        """带重试的抓取（指数退避 1s→2s→4s）；force=True 绕过读缓存并刷新缓存。"""
        cache_key = self.cache_key(code, **kwargs)
        cached = None if force else self._get_cached(cache_key)
        if cached:
            return FetchResult(ok=True, platform=self.platform, code=code,
                             meta=cached, cached=True)

        last_error = None
        for attempt in range(max_retries):
            try:
                self._throttle()
                result = self.fetch(code, **kwargs)
                if result.ok:
                    # 空搜索结果是有效响应，但绝不能永久缓存：反爬页、
                    # 登录页或站点结构变化曾导致空候选，网络恢复后必须能
                    # 立即重新搜索。非空详情/候选仍按原策略永久缓存。
                    empty_search = (isinstance(result.meta, dict)
                                    and "candidates" in result.meta
                                    and not result.meta["candidates"])
                    if not empty_search:
                        self._set_cached(cache_key, result.meta)
                    return result
                last_error = result.error
                # 特定错误不重试（如 404 作品不存在）
                if result.error and ("404" in result.error or "not found" in result.error.lower()):
                    break
            except Exception as e:
                last_error = str(e)[:200]

            if attempt < max_retries - 1:
                time.sleep(2 ** attempt)  # 1s, 2s, 4s

        return FetchResult(ok=False, platform=self.platform, code=code,
                         error=last_error or "unknown error")


class FetcherRegistry:
    """抓取器注册表：按平台路由到对应 Fetcher。"""

    _fetchers: dict[str, BaseFetcher] = {}
    _lock = threading.Lock()

    @classmethod
    def register(cls, fetcher: BaseFetcher):
        with cls._lock:
            cls._fetchers[fetcher.platform] = fetcher

    @classmethod
    def get(cls, platform: str) -> BaseFetcher | None:
        return cls._fetchers.get(platform)

    @classmethod
    def platforms(cls) -> list[str]:
        return list(cls._fetchers.keys())

    @classmethod
    def fetch(cls, platform: str, code: str, **kwargs) -> FetchResult:
        fetcher = cls.get(platform)
        if not fetcher:
            return FetchResult(ok=False, platform=platform, code=code,
                             error=f"no fetcher registered for platform: {platform}")
        return fetcher.fetch_with_retry(code, **kwargs)


# 便捷函数
def fetch_game(platform: str, code: str, **kwargs) -> FetchResult:
    """抓取游戏元数据（自动路由 + 限速 + 缓存 + 重试）。"""
    return FetcherRegistry.fetch(platform, code, **kwargs)


# 自动导入所有 fetcher 模块完成注册（TCY 2026-12-05 实机 bug：exe 打包后未触发 import）
from . import steam_fetcher as _sf
from . import vndb_fetcher as _vf
from . import fanza_fetcher as _ff

# 显式引用模块属性避免 pyflakes 未使用警告（注册副作用）
_REGISTERED = (_sf.SteamFetcher, _vf.VndbFetcher, _ff.FanzaFetcher)
