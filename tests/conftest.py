"""共享测试夹具。"""

import pytest

from tgl.core.video_scrapers import JavDbScraper


@pytest.fixture(autouse=True)
def _reset_javdb_breaker():
    """每个测试重置 JavDB 熔断器类属性，避免测试间状态污染。"""
    JavDbScraper._fail_streak = 0
    JavDbScraper._blocked_until = 0.0
    yield
    JavDbScraper._fail_streak = 0
    JavDbScraper._blocked_until = 0.0
