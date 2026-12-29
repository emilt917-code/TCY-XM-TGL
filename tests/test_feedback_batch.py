"""2026-12-14 用户反馈：全量预览、应用停止、auto_jav 海报与部分源诊断。"""
import threading
from unittest.mock import patch

from tgl.core.fetchers import FetchResult
from tgl.core.video_batch_scrape import VideoBatchScrapeRunner
from tgl.core.video_posters import download_video_poster
from tgl.core.video_query import normalize_media_title
from tgl.core.video_scrapers import AutoJavScraper, VideoScraperRegistry


class FakeDB:
    def get(self, video_id):
        return {"id": video_id, "title": f"Clip {video_id}", "path": f"/media/{video_id}.mp4", "library_id": 0}


def candidate(ident="ADN-476", provider="javbus"):
    return {"id": ident, "provider": provider, "original_title": ident, "title": "Example", "source_url": ""}


def make_runner(tmp_path, ids=(1, 2)):
    (tmp_path / "tool").mkdir(exist_ok=True)
    runner = VideoBatchScrapeRunner(FakeDB(), None, lambda name: str(tmp_path / "tool" / name))
    with patch.object(VideoScraperRegistry, "search", classmethod(
            lambda cls, provider, query, settings=None: FetchResult(
                ok=True, platform=provider, code=query, meta={"candidates": [candidate()]}))):
        assert runner.start("javbus", list(ids))
        runner._thread.join(5)
    assert not runner._thread.is_alive()
    return runner


def test_preview_no_longer_silently_truncates_at_200(tmp_path):
    runner = make_runner(tmp_path, range(1, 206))
    assert len(runner.status()["items"]) == 205
    assert runner.status()["counts"]["ready"] + runner.status()["counts"]["review"] == 205


def test_stop_apply_finishes_current_marks_remaining_and_allows_retry(tmp_path):
    runner = make_runner(tmp_path)
    entered, release = threading.Event(), threading.Event()
    calls = []

    def binder(video_id, provider, meta, apply_title, download_poster):
        calls.append(video_id)
        if video_id == 1:
            entered.set()
            assert release.wait(5)

    assert runner.apply_start([1, 2], binder) == 2
    assert entered.wait(2)
    runner.stop()
    release.set()
    runner._thread.join(5)
    status = runner.status()
    assert status["status"] == "interrupted" and not status["applying"]
    assert status["items"][0]["apply_status"] == "applied"
    assert "人工停止" in status["items"][1]["apply_error"]
    assert calls == [1]

    def retry(video_id, provider, meta, apply_title, download_poster):
        calls.append(video_id)

    assert runner.apply_start([2], retry) == 1
    runner._thread.join(5)
    assert calls == [1, 2]
    assert runner.status()["status"] == "ready"
    assert all(item["apply_status"] == "applied" for item in runner.status()["items"])


def test_stop_during_failing_binder_records_error_not_false_success(tmp_path):
    runner = make_runner(tmp_path)
    entered, release = threading.Event(), threading.Event()

    def binder(video_id, provider, meta, apply_title, download_poster):
        entered.set()
        release.wait(5)
        raise ValueError("detail failed")

    runner.apply_start([1, 2], binder)
    assert entered.wait(2)
    runner.stop()
    release.set()
    runner._thread.join(5)
    status = runner.status()
    assert status["status"] == "interrupted"
    assert status["items"][0]["apply_status"] == "error"
    assert "detail failed" in status["items"][0]["apply_error"]
    assert "人工停止" in status["items"][1]["apply_error"]


def test_auto_jav_poster_uses_official_hosts_and_correct_headers(tmp_path):
    # 复用已有测试的 JPEG 响应助手，不新增依赖或真实网络。
    from test_video_posters import Response, image_bytes
    for url, referer in (
            ("https://www.javbus.com/pics/cover/a.jpg", "https://www.javbus.com/ADN-476"),
            ("https://c0.jdbstatic.com/a.jpg", None)):
        with patch("tgl.core.video_posters.requests.get", return_value=Response(image_bytes())) as get:
            status, _, _ = download_video_poster(
                1, "auto_jav", url, lambda name: str(tmp_path / name),
                source_page="https://www.javbus.com/ADN-476")
            assert status == "ok", url
            headers = get.call_args.kwargs["headers"]
            if referer:
                assert headers["Referer"] == referer and "Chrome/" in headers["User-Agent"]
            else:
                assert "Referer" not in headers
    with patch("tgl.core.video_posters.requests.get") as get:
        assert download_video_poster(1, "auto_jav", "https://evil.test/a.jpg", lambda n: str(tmp_path / n))[0] == "error"
        assert not get.called


def test_auto_jav_normalizes_unique_code_and_rating_failure_is_diagnosed(tmp_path):
    assert normalize_media_title("ADN-476 example.mp4", "auto_jav") == "ADN-476"
    assert normalize_media_title("[1080p] Movie Name (2020)", "tmdb_movie") == "Movie Name (2020)"
    assert "[Studio]" in normalize_media_title("[Studio] Movie Name", "tmdb_movie")
    auto = AutoJavScraper(None)

    class Broken:
        def fetch_with_retry(self, code, **kwargs):
            raise ValueError("JavDB 已熔断")

    auto._javdb = Broken()
    with patch("tgl.core.oplog.log") as log:
        meta = auto.rating_completion("ADN-476", candidate())
    assert meta.get("rating_value") is None
    assert log.called and "已熔断" in log.call_args.args[1]
