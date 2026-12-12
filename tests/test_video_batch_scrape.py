from unittest.mock import patch
from pathlib import Path
import threading
import time

from tgl.core.fetchers import FetchResult
from tgl.core.video_batch_scrape import VideoBatchScrapeRunner, match_confidence
from tgl.core.video_scrapers import AutoJavScraper, VideoScraperRegistry
from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app


def candidate(code="ADN-476", title="示例标题"):
    return {"provider": "javbus", "id": code, "original_title": code, "title": title, "source_url": "https://www.javbus.com/" + code}


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    for index, title in enumerate(("ADN-476", "Unknown title"), 1):
        path = tmp_path / f"{index}.mp4"; path.write_bytes(b"video")
        app.config["VIDEO_DB"].upsert(VideoEntry(path=str(path), folder_name=path.name, title=title, size_bytes=5, file_mtime=1))
    return app


def test_confidence_exact_title_and_review():
    assert match_confidence("ADN-476", candidate())[0] == 100
    assert match_confidence("示例标题", candidate("X-1"))[0] == 95
    assert match_confidence("完全不同的文件", candidate())[0] == 40


def test_batch_preview_select_apply_and_persistence(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    runner = app.config["VIDEO_BATCH_SCRAPER"]
    with patch.object(VideoScraperRegistry, "search", classmethod(lambda cls, provider, query, settings=None: FetchResult(ok=True, platform=provider, code=query, meta={"candidates": [candidate()]}))):
        assert runner.start("javbus", [1, 2])
        runner._thread.join(10)
    assert not runner._thread.is_alive()
    assert runner.status()["counts"]["ready"] == 1 and runner.status()["counts"]["review"] == 1
    assert not vdb.get(1)["scrape_provider"] and not vdb.get(2)["scrape_provider"]
    restored = VideoBatchScrapeRunner(vdb, app.config["SETTINGS"], lambda name: str(Path(runner.path).parent / name))._read()
    assert len(restored["items"]) == 2
    with patch.object(VideoScraperRegistry, "details", classmethod(lambda cls, provider, ident, settings=None: FetchResult(ok=True, platform=provider, code=ident, meta=candidate(ident)))), \
         patch.object(AutoJavScraper, "rating_completion", lambda self, code, meta: meta), \
         patch("tgl.web.app.download_video_poster", return_value=("empty", "无图", "")):
        result = app.test_client().post("/api/video_batch_scrape/apply", json={"video_ids": [2]}).get_json()
    assert result["ok"] and result["count"] == 1
    assert not vdb.get(1)["scrape_provider"] and vdb.get(2)["scrape_provider"] == "javbus"
    assert vdb.get(2)["title"] == "Unknown title"
    # 任一坏元数据都不能拖垮整面视频墙。
    vdb.conn.execute("UPDATE videos SET scrape_json='not-json' WHERE id=1")
    assert vdb.metadata_facets()["actors"] == []
    assert app.test_client().get("/videos").status_code == 200


def test_batch_api_cancel_does_not_recomplete(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    client = app.test_client()
    with patch.object(VideoScraperRegistry, "search", classmethod(lambda cls, provider, query, settings=None: FetchResult(ok=True, platform=provider, code=query, meta={"candidates": [candidate()]}))):
        started = client.post("/api/video_batch_scrape/start", json={"provider": "javbus", "video_ids": [1, 2]}).get_json()
        assert started["ok"]
        assert client.post("/api/video_batch_scrape/stop").get_json()["ok"]
        status = client.get("/api/video_batch_scrape/status").get_json()
        assert status["status"] == "cancelled"
        assert client.post("/api/video_batch_scrape/apply", json={"video_ids": [1]}).status_code == 400
    assert not app.config["VIDEO_DB"].get(1)["scrape_provider"]


def test_batch_download_poster_option_persists_and_skips_download(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    runner = app.config["VIDEO_BATCH_SCRAPER"]
    with patch.object(VideoScraperRegistry, "search", classmethod(lambda cls, provider, query, settings=None: FetchResult(ok=True, platform=provider, code=query, meta={"candidates": [candidate()]}))):
        assert runner.start("javbus", [1], download_poster=False)
        runner._thread.join(10)
    assert runner.status()["download_poster"] is False
    with patch.object(VideoScraperRegistry, "details", classmethod(lambda cls, provider, ident, settings=None: FetchResult(ok=True, platform=provider, code=ident, meta=candidate(ident)))), \
         patch("tgl.web.app.download_video_poster") as poster:
        result = app.test_client().post("/api/video_batch_scrape/apply", json={"video_ids": [1]}).get_json()
    assert result["ok"] and result["count"] == 1
    assert not poster.called and app.config["VIDEO_DB"].get(1)["scrape_provider"] == "javbus"


def test_resume_after_process_interruption_only_requests_unfinished(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    runner = app.config["VIDEO_BATCH_SCRAPER"]
    entered = threading.Event()
    release = threading.Event()

    def interrupted_search(cls, provider, query, settings=None):
        if query == "Unknown title":
            entered.set()
            release.wait(3)
        return FetchResult(ok=True, platform=provider, code=query, meta={"candidates": [candidate()]})

    with patch.object(VideoScraperRegistry, "search", classmethod(interrupted_search)):
        assert runner.start("javbus", [1, 2])
        assert entered.wait(2)
        before = runner._read()
        assert before["items"][0]["state"] == "ready" and before["items"][1]["state"] == "running"
        # 模拟原进程消失：旧线程稍后放行，但 run_token 已变化，不得回写。
        restored = VideoBatchScrapeRunner(app.config["VIDEO_DB"], app.config["SETTINGS"],
                                          lambda name: str(Path(runner.path).parent / name))
        interrupted = restored._read()
        assert interrupted["status"] == "interrupted"
        assert interrupted["items"][0]["candidates"] and interrupted["items"][1]["state"] == "pending"
        runner._cancel = True
        release.set()
        runner._thread.join(2)
        calls = []

        def resumed_search(cls, provider, query, settings=None):
            calls.append(query)
            return FetchResult(ok=True, platform=provider, code=query, meta={"candidates": [candidate()]})

        with patch.object(VideoScraperRegistry, "search", classmethod(resumed_search)):
            assert restored.resume()
            restored._thread.join(3)
    assert calls == ["Unknown title"]
    assert restored.status()["status"] == "ready"
    assert restored.status()["items"][0]["candidates"] == interrupted["items"][0]["candidates"]


def test_batch_history_archive_applied_items_and_no_duplicate_apply(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    runner = app.config["VIDEO_BATCH_SCRAPER"]
    with patch.object(VideoScraperRegistry, "search", classmethod(lambda cls, provider, query, settings=None: FetchResult(ok=True, platform=provider, code=query, meta={"candidates": [candidate()]}))):
        assert runner.start("javbus", [1])
        runner._thread.join(10)
    first_id = runner.status()["id"]
    with patch.object(VideoScraperRegistry, "details", classmethod(lambda cls, provider, ident, settings=None: FetchResult(ok=True, platform=provider, code=ident, meta=candidate(ident)))), \
         patch.object(AutoJavScraper, "rating_completion", lambda self, code, meta: meta), \
         patch("tgl.web.app.download_video_poster", return_value=("empty", "无图", "")):
        assert app.test_client().post("/api/video_batch_scrape/apply", json={"video_ids": [1]}).get_json()["count"] == 1
    assert runner.status()["applied"] == 1 and runner.status()["items"][0]["applied_at"]
    assert app.test_client().post("/api/video_batch_scrape/apply", json={"video_ids": [1]}).status_code == 400
    with patch.object(VideoScraperRegistry, "search", classmethod(lambda cls, provider, query, settings=None: FetchResult(ok=True, platform=provider, code=query, meta={"candidates": [candidate()]}))):
        assert runner.start("javbus", [2])
        runner._thread.join(10)
    status = runner.status()
    assert status["id"] != first_id and status["history"][0]["id"] == first_id
    assert status["history"][0]["applied"] == 1
    history = app.test_client().get(f"/api/video_batch_scrape/history/{first_id}")
    assert history.status_code == 200 and history.get_json()["batch"]["items"][0]["apply_status"] == "applied"
    assert app.test_client().get("/api/video_batch_scrape/history/not-found").status_code == 404


def test_cancel_then_resume_api_retries_only_unfinished(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    runner = app.config["VIDEO_BATCH_SCRAPER"]
    calls = []
    entered = threading.Event()
    release = threading.Event()

    def search(cls, provider, query, settings=None):
        calls.append(query)
        entered.set()
        release.wait(3)
        return FetchResult(ok=True, platform=provider, code=query, meta={"candidates": [candidate()]})

    with patch.object(VideoScraperRegistry, "search", classmethod(search)):
        assert app.test_client().post("/api/video_batch_scrape/start", json={"provider": "javbus", "video_ids": [1, 2]}).get_json()["ok"]
        assert entered.wait(2)
        assert app.test_client().post("/api/video_batch_scrape/stop").get_json()["ok"]
        release.set()
        runner._thread.join(10)
        calls.clear()
        resumed = app.test_client().post("/api/video_batch_scrape/resume", json={"retry_errors": True}).get_json()
        assert resumed["ok"]
        runner._thread.join(10)
    assert sorted(calls) == ["ADN-476", "Unknown title"]
    assert runner.status()["status"] == "ready"


def test_interrupted_all_completed_batch_can_still_be_applied(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    runner = app.config["VIDEO_BATCH_SCRAPER"]
    with patch.object(VideoScraperRegistry, "search", classmethod(lambda cls, provider, query, settings=None: FetchResult(ok=True, platform=provider, code=query, meta={"candidates": [candidate()]}))):
        assert runner.start("javbus", [1])
        runner._thread.join(10)
    # 模拟进程中断：全部项目其实已完成，但状态停在 interrupted
    interrupted = runner._read()
    interrupted["status"] = "interrupted"
    interrupted["run_token"] = ""
    runner._write(interrupted)
    assert runner.status()["status"] == "interrupted"

    # 没有待跑项时，中断状态不得挡住审核应用（否则 apply/resume 都走不通）
    with patch.object(VideoScraperRegistry, "details", classmethod(lambda cls, provider, ident, settings=None: FetchResult(ok=True, platform=provider, code=ident, meta=candidate(ident)))), \
         patch.object(AutoJavScraper, "rating_completion", lambda self, code, meta: meta), \
         patch("tgl.web.app.download_video_poster", return_value=("empty", "无图", "")):
        result = app.test_client().post("/api/video_batch_scrape/apply", json={"video_ids": [1]}).get_json()
    assert result["ok"] and result["count"] == 1


def test_pending_items_block_apply_even_if_status_interrupted(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    runner = app.config["VIDEO_BATCH_SCRAPER"]
    entered = threading.Event()
    release = threading.Event()

    def search(cls, provider, query, settings=None):
        if query == "Unknown title":
            entered.set()
            release.wait(3)
        return FetchResult(ok=True, platform=provider, code=query, meta={"candidates": [candidate()]})

    with patch.object(VideoScraperRegistry, "search", classmethod(search)):
        assert runner.start("javbus", [1, 2])
        assert entered.wait(2)
        data = runner._read()
        data["status"] = "interrupted"
        data["run_token"] = ""
        for item in data["items"]:
            if item["state"] == "running":
                item["state"] = "pending"
        runner._write(data)
        runner._cancel = True
        release.set()
        runner._thread.join(10)
        blocked = app.test_client().post("/api/video_batch_scrape/apply", json={"video_ids": [1]}).get_json()
    assert blocked["ok"] is False and "续跑" in blocked["message"]


def test_apply_background_progress_and_failure_continues(tmp_path, monkeypatch):
    """应用改为后台逐项：一部失败不中断整批，进度可从 status 读取。"""
    app = _app(tmp_path, monkeypatch)
    client = app.test_client()
    vdb = app.config["VIDEO_DB"]
    runner = app.config["VIDEO_BATCH_SCRAPER"]
    first_id, second_id = [row["id"] for row in vdb.conn.execute("SELECT id FROM videos ORDER BY id").fetchall()]
    with patch.object(VideoScraperRegistry, "search", classmethod(lambda cls, provider, query, settings=None: FetchResult(ok=True, platform=provider, code=query, meta={"candidates": [candidate()]}))):
        assert runner.start("javbus", [first_id, second_id])
        runner._thread.join(10)
    calls = {"n": 0}
    def fake_details(cls, provider, ident, settings=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return FetchResult(ok=False, platform=provider, code=ident, error="模拟详情失败")
        return FetchResult(ok=True, platform=provider, code=ident, meta=candidate(ident))

    with patch.object(VideoScraperRegistry, "details", classmethod(fake_details)), \
         patch("tgl.web.app.download_video_poster", return_value=("empty", "无图", "")), \
         patch.object(AutoJavScraper, "rating_completion", lambda self, code, meta: meta):
        # 本测试目标是后台进度/失败继续，不让 JavDB 评分补全变成真实联网测试。
        started = client.post("/api/video_batch_scrape/apply_start", json={"video_ids": [first_id, second_id]})
        assert started.status_code == 200 and started.get_json()["count"] == 2
        assert runner.status()["applying"]
        deadline = time.time() + 30
        while time.time() < deadline:
            status = runner.status()
            if status["status"] == "ready" and not status["applying"]:
                break
            time.sleep(0.2)
        status = runner.status()
        assert status["status"] == "ready" and not status["applying"]
        states = {i["video_id"]: i["apply_status"] for i in status["items"]}
        assert states[first_id] == "error" and states[second_id] == "applied", [(i["video_id"], i["apply_status"], i["apply_error"]) for i in status["items"]]
        assert "模拟详情失败" in next(i for i in status["items"] if i["video_id"] == first_id)["apply_error"]
        assert not vdb.get(first_id)["scrape_provider"] and vdb.get(second_id)["scrape_provider"] == "javbus"
    # 失败项可单独重试，不再被首轮失败拖垮
    with patch.object(VideoScraperRegistry, "details", classmethod(lambda cls, provider, ident, settings=None: FetchResult(ok=True, platform=provider, code=ident, meta=candidate(ident)))), \
         patch.object(AutoJavScraper, "rating_completion", lambda self, code, meta: meta), \
         patch("tgl.web.app.download_video_poster", return_value=("empty", "无图", "")):
        assert client.post("/api/video_batch_scrape/apply_start", json={"video_ids": [first_id]}).get_json()["count"] == 1
        runner._thread.join(10)
        states = {i["video_id"]: i["apply_status"] for i in runner.status()["items"]}
        assert states[first_id] == "applied" and vdb.get(first_id)["scrape_provider"] == "javbus"


def test_apply_process_interrupt_marks_result_unknown(tmp_path, monkeypatch):
    """应用阶段进程中断：不自动重放，标记结果未知等人工核对。"""
    app = _app(tmp_path, monkeypatch)
    runner = app.config["VIDEO_BATCH_SCRAPER"]
    data = {"schema_version": 2, "id": "b1", "provider": "javbus", "status": "applying", "apply_title": False,
            "download_poster": True,
            "items": [{"video_id": 1, "title": "t", "path": "p", "query": "t", "series_key": "", "state": "ready",
                       "candidates": [candidate()], "selected": 0, "confidence": 100, "reason": "", "error": "",
                       "applied_at": "", "apply_status": "applying", "apply_error": ""}],
            "logs": [], "history": [], "created_at": "", "updated_at": "", "run_token": "x"}
    runner._write(data)
    recovered = VideoBatchScrapeRunner(app.config["VIDEO_DB"], app.config["SETTINGS"],
                                       lambda name: str(tmp_path / "tool" / name))._read()
    assert recovered["status"] == "interrupted"
    assert recovered["items"][0]["apply_status"] == ""
    assert "结果未知" in recovered["items"][0]["apply_error"]
