"""多平台批量抓取：参数持久化、平台任务与 VNDB 精确匹配保护。"""
import json

from tgl.core.batch_fetch import BatchFetchRunner
from tgl.core.fetchers import FetchResult, FetcherRegistry
from tgl.core.settings import Settings
from tgl.web.app import create_app


class FakeDB:
    def __init__(self, game):
        self.game = game

    def list_games(self):
        return [self.game]

    def _set(self, gid, **fields):
        self.game.update(fields)

    def merge_fetched_tags(self, gid, fetched_tags):
        tags = self.game.setdefault("tags", [])
        added = [tag for tag in fetched_tags if tag not in tags]
        tags.extend(added)
        return added


def _game():
    return {"id": 1, "folder_name": "Exact Title", "title": "Exact Title",
            "title_manual": "", "platform": "dlsite",
            "codes": {"dlsite": [], "steam": ["3782910"], "pro": []},
            "steam_meta": "", "vndb_meta": ""}


def _runner(db, tmp_path):
    return BatchFetchRunner(db, settings=None, fetcher_factory=lambda: None,
                            data_file_fn=lambda name: str(tmp_path / name))


def _finish(runner):
    runner.thread.join(3)
    assert not runner.running


def test_multi_batch_steam_success_and_vndb_nonexact_skip(tmp_path, monkeypatch):
    db = FakeDB(_game())
    steam = FetchResult(ok=True, platform="steam", code="3782910",
                        meta={"title": "Goblin Nest", "appid": "3782910"})
    vndb = FetchResult(ok=True, platform="vndb", code="search",
                       meta={"matches": [{"title": "近似标题", "confidence": 0.95}]})

    class Fake:
        def __init__(self, result):
            self.result = result

        def fetch_with_retry(self, code, **kwargs):
            return self.result

    monkeypatch.setattr(FetcherRegistry, "_fetchers",
                        {"steam": Fake(steam), "vndb": Fake(vndb)})
    monkeypatch.setattr("tgl.core.batch_fetch.time.sleep", lambda _: None)
    runner = _runner(db, tmp_path)
    assert runner.start(platforms=["steam", "vndb"])
    _finish(runner)
    assert json.loads(db.game["steam_meta"])["title"] == "Goblin Nest"
    assert not db.game["vndb_meta"]
    assert runner.status()["done"] == 2
    assert runner.status()["ok"] == 1
    assert runner.status()["skipped"] == 1
    assert runner.status()["failed"] == 0
    assert any("非精确匹配" in line for line in runner.status()["logs"])


def test_multi_batch_vndb_exact_match_binds(tmp_path, monkeypatch):
    db = FakeDB(_game())
    exact = FetchResult(ok=True, platform="vndb", code="search",
                        meta={"matches": [{"title": "Exact Title", "confidence": 1.0,
                                           "rating": 80}]})

    class Fake:
        def fetch_with_retry(self, code, **kwargs):
            return exact

    monkeypatch.setattr(FetcherRegistry, "_fetchers", {"vndb": Fake()})
    monkeypatch.setattr("tgl.core.batch_fetch.time.sleep", lambda _: None)
    runner = _runner(db, tmp_path)
    runner.start(platforms=["vndb"])
    _finish(runner)
    assert json.loads(db.game["vndb_meta"])["rating"] == 80
    assert runner.status()["ok"] == 1 and runner.status()["skipped"] == 0


def test_batch_platform_validation_and_persistence(tmp_path, monkeypatch):
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "settings.json"))
    calls = []

    def fake_start(self, **kwargs):
        calls.append(kwargs)
        return True

    monkeypatch.setattr(BatchFetchRunner, "start", fake_start)
    c = app.test_client()
    assert c.post("/api/batch_fetch/start", data={"platforms_present": "1"}).status_code == 400
    assert c.post("/api/batch_fetch/start", data={"platforms": "fanza"}).status_code == 400
    from werkzeug.datastructures import MultiDict
    r = c.post("/api/batch_fetch/start", data=MultiDict([
        ("platforms_present", "1"), ("platforms", "steam"),
        ("platforms", "vndb"), ("force", "1")]))
    assert r.status_code == 200 and r.get_json()["platforms"] == ["steam", "vndb"]
    assert calls[-1]["platforms"] == ["steam", "vndb"] and calls[-1]["force"] is True
    assert Settings(str(tmp_path / "settings.json")).get("batch_platforms") == ["steam", "vndb"]

    # 旧脚本不传平台仍走 DLsite，避免 API 升级破坏兼容性。
    assert c.post("/api/batch_fetch/start", data={}).get_json()["ok"] is True
    assert calls[-1]["platforms"] == ["dlsite"]
