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


@pytest.fixture(autouse=True)
def _isolated_tgl_data_dir(tmp_path, monkeypatch):
    """每个用例独占工具数据目录，避免并行测试争用导出包和运行状态。"""
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tgl-data"))
    yield
