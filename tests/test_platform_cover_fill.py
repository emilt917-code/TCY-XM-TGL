"""各平台封面补抓：正常、已有封面、失败重试、缺资料与多平台边界。"""
import io
import json
from unittest.mock import patch

from PIL import Image

from tgl.core.batch_fetch import BatchFetchRunner
from tgl.core.platform_covers import download_missing_cover


class _Response:
    def __init__(self, status=200, content=None):
        self.status_code = status
        self.content = content

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def iter_content(self, size):
        yield self.content


def _image_bytes():
    output = io.BytesIO()
    Image.new("RGB", (8, 8), "navy").save(output, "PNG")
    return output.getvalue()


def test_download_missing_cover_is_atomic_and_preserves_existing(tmp_path):
    target = tmp_path / "manual.jpg"
    target.write_bytes(b"manual")
    with patch("tgl.core.platform_covers.requests.get") as request:
        assert download_missing_cover("steam", "1", {"cover_url": "https://cdn.akamai.steamstatic.com/steam/apps/a.jpg"}, str(target), str(tmp_path / "covers"))[0] == "existing"
        request.assert_not_called()
    with patch("tgl.core.platform_covers.requests.get", return_value=_Response(content=_image_bytes())):
        status, path = download_missing_cover("steam", "730", {"cover_url": "https://cdn.akamai.steamstatic.com/steam/apps/header.jpg"}, "", str(tmp_path / "covers"))
        assert status == "ok" and path.endswith("steam_730.jpg")
        with Image.open(path) as image:
            assert image.size == (8, 8)
        assert not list((tmp_path / "covers").glob("*.download"))
    assert target.read_bytes() == b"manual"


def test_download_failure_does_not_leave_partial_or_clear_old_reference(tmp_path):
    with patch("tgl.core.platform_covers.requests.get", return_value=_Response(status=503, content=b"bad")):
        status, message = download_missing_cover("vndb", "v1", {"cover_url": "https://t.vndb.org/cv/v1.jpg"}, str(tmp_path / "missing.jpg"), str(tmp_path / "covers"))
    assert status == "error" and "503" in message
    assert not list((tmp_path / "covers").glob("*.download"))


def test_cover_url_rejects_nonofficial_host(tmp_path):
    with patch("tgl.core.platform_covers.requests.get") as request:
        status, reason = download_missing_cover("steam", "730", {"cover_url": "https://example.com/steal.jpg"}, "", str(tmp_path / "covers"))
    assert status == "empty" and "没有有效 HTTPS 封面地址" in reason
    request.assert_not_called()


def test_batch_cover_fill_uses_saved_metadata_without_refetch(tmp_path, monkeypatch):
    class DB:
        def __init__(self):
            self.games = [
                {"id": 1, "folder_name": "Steam", "cover_path": "", "codes": {"steam": ["730"]},
                 "steam_meta": json.dumps({"title": "Steam", "cover_url": "https://cdn.akamai.steamstatic.com/steam/apps/730/header.jpg"}), "vndb_meta": ""},
                {"id": 2, "folder_name": "Manual", "cover_path": str(tmp_path / "manual.jpg"), "codes": {"steam": ["1"]},
                 "steam_meta": json.dumps({"title": "Manual", "cover_url": "https://cdn.akamai.steamstatic.com/steam/apps/1/header.jpg"}), "vndb_meta": ""},
                {"id": 3, "folder_name": "NoMeta", "cover_path": "", "codes": {"steam": ["2"]}, "steam_meta": "", "vndb_meta": ""},
            ]
            (tmp_path / "manual.jpg").write_bytes(b"manual")
        def list_games(self):
            return self.games
        def set_cover(self, gid, path):
            self.games[gid - 1]["cover_path"] = path
    db = DB()
    runner = BatchFetchRunner(db, None, lambda: (_ for _ in ()).throw(AssertionError("不应重抓 DLsite")), lambda name: str(tmp_path / name))
    monkeypatch.setattr("tgl.core.batch_fetch.time.sleep", lambda _: None)
    monkeypatch.setattr("tgl.core.batch_fetch.random.uniform", lambda a, b: 0)
    with patch("tgl.core.platform_covers.requests.get", return_value=_Response(content=_image_bytes())) as request:
        assert runner.start(platforms=["steam"], cover_only=True)
        runner.thread.join(3)
        assert request.call_count == 1
    assert runner.status()["mode"] == "covers" and runner.status()["ok"] == 1
    assert db.games[0]["cover_path"].endswith("steam_730.jpg")
    assert db.games[1]["cover_path"] == str(tmp_path / "manual.jpg")
    assert db.games[2]["cover_path"] == ""
    assert json.loads(db.games[0]["steam_meta"])["title"] == "Steam"
