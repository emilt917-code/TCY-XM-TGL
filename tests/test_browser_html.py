"""真实浏览器获取降级链与前置条件；不自动处理验证页。"""
import subprocess
from unittest.mock import patch

import pytest

from tgl.core.browser_html import fetch_browser_html
from tgl.core.video_scrapers import JavBusScraper


SEARCH = '<a class="movie-box" href="https://www.javbus.com/HUNTB-202"><div class="photo-frame"><img src="/pics/thumb/x.jpg" title="HUNTB-202 示例"></div><date>HUNTB-202</date><date>2022-02-04</date></a>'


def test_browser_html_uses_tool_profile_and_real_browser(tmp_path):
    browser = tmp_path / "chrome"
    browser.write_bytes(b"")
    seen = {}

    def run(args, **kwargs):
        seen["args"] = args
        seen.update(kwargs)
        return subprocess.CompletedProcess(args, 0, stdout=SEARCH.encode(), stderr=b"")

    with patch("tgl.core.browser_html.subprocess.run", side_effect=run):
        raw = fetch_browser_html("https://www.javbus.com/HUNTB-202", str(tmp_path / "tool-profile"), str(browser))
    assert "HUNTB-202" in raw
    assert seen["args"][0] == str(browser)
    assert f"--user-data-dir={tmp_path / 'tool-profile'}" in seen["args"]
    assert "--dump-dom" in seen["args"]
    assert "Cookie" not in " ".join(seen["args"])
    with pytest.raises(ValueError, match="HTTP"):
        fetch_browser_html("file:///etc/passwd", str(tmp_path / "other"), str(browser))


def test_javbus_http_failure_uses_browser_but_never_accepts_age_page(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    scraper = JavBusScraper()
    with patch.object(scraper, "_http_request", side_effect=ValueError("普通 HTTP 请求遇到年龄验证页")), \
         patch("tgl.core.browser_html.fetch_browser_html", return_value=SEARCH) as browser:
        result = scraper.search("HUNTB-202 附加文本")
    assert result.ok and result.meta["candidates"][0]["original_title"] == "HUNTB-202"
    assert browser.call_args.args[0] == "https://www.javbus.com/search/HUNTB-202&type=1"
    with patch.object(scraper, "_http_request", side_effect=ValueError("普通 HTTP 请求遇到年龄验证页")), \
         patch("tgl.core.browser_html.fetch_browser_html", return_value="<title>Age Verification JavBus</title>"):
        with pytest.raises(ValueError, match="不自动点击或绕过"):
            scraper._request("https://www.javbus.com/HUNTB-202")
