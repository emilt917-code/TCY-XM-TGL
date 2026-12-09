import io
import json
import zipfile
from unittest.mock import patch

from PIL import Image

from tgl.core.db import GameDB
from tgl.core.media_db import VideoDB
from tgl.core.video_posters import download_video_poster
from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app


class Response:
    def __init__(self, body, status=200, length=None):
        self.body = body
        self.status_code = status
        self.headers = {"Content-Length": str(length if length is not None else len(body))}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def iter_content(self, size):
        yield self.body


def image_bytes(size=(1800, 900)):
    out = io.BytesIO()
    Image.new("RGB", size, (60, 80, 120)).save(out, "JPEG")
    return out.getvalue()


def entry(path):
    return VideoEntry(path=str(path), folder_name="media", title="clip", size_bytes=1, file_mtime=1)


def test_video_poster_download_official_only_and_compress(tmp_path):
    for url in ("http://c0.jdbstatic.com/a.jpg", "https://jdbstatic.com.evil.test/a.jpg",
                "https://user@jdbstatic.com/a.jpg", "https://127.0.0.1/a.jpg"):
        with patch("tgl.core.video_posters.requests.get") as get:
            status, message, _ = download_video_poster(1, "javdb", url, lambda name: str(tmp_path / name))
            assert status == "error" and not get.called
    with patch("tgl.core.video_posters.requests.get", return_value=Response(image_bytes())) as get:
        status, path, source = download_video_poster(1, "javdb", "https://c0.jdbstatic.com/a.jpg", lambda name: str(tmp_path / name))
        assert status == "ok" and source.endswith("/a.jpg")
        assert get.call_args.kwargs["allow_redirects"] is False
        with Image.open(path) as image:
            assert image.format == "JPEG" and max(image.size) <= 1600
    assert not list(tmp_path.glob("*.jpg"))


def test_video_poster_limit_and_invalid_image(tmp_path):
    with patch("tgl.core.video_posters.requests.get", return_value=Response(b"x", length=12 * 1024 * 1024 + 1)):
        assert download_video_poster(1, "javdb", "https://c0.jdbstatic.com/a.jpg", lambda name: str(tmp_path / name))[0] == "error"
    with patch("tgl.core.video_posters.requests.get", return_value=Response(b"<html>challenge</html>")):
        assert download_video_poster(1, "javdb", "https://c0.jdbstatic.com/a.jpg", lambda name: str(tmp_path / name))[0] == "error"


def test_scrape_binding_poster_fallback_and_backup_boundary(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    vdb = VideoDB(app.config["DB"].conn)
    vid = vdb.upsert(entry(tmp_path / "media" / "clip.mp4"))
    thumb = tmp_path / "thumb.jpg"
    thumb.write_bytes(b"original")
    vdb.set(vid, thumb_path=str(thumb), thumb_status="ok")
    client = app.test_client()
    detail = '<meta property="og:title" content="ADN-476 Test"><meta property="og:image" content="https://c0.jdbstatic.com/a.jpg">'
    with patch("tgl.web.app.download_video_poster", return_value=("error", "download failed", "")):
        result = client.post(f"/api/video_scrape/{vid}", json={"action": "import_html", "provider": "javdb", "kind": "detail", "id": "/v/test", "html": detail}).get_json()
    assert result["ok"] and result["poster_status"] == "error"
    assert client.get(f"/video_cover/{vid}").data == b"original"
    assert "download failed" in client.get(f"/video/{vid}").get_data(as_text=True)
    with patch("tgl.web.app.download_video_poster", return_value=("ok", str(tmp_path / "tool" / "video_posters" / "video_1.jpg"), "https://c0.jdbstatic.com/a.jpg")):
        (tmp_path / "tool" / "video_posters").mkdir(parents=True)
        (tmp_path / "tool" / "video_posters" / "video_1.jpg").write_bytes(b"poster")
        result = client.post(f"/api/video_scrape/{vid}", json={"action": "import_html", "provider": "javdb", "kind": "detail", "id": "/v/test", "html": detail}).get_json()
    assert result["poster_status"] == "ok" and client.get(f"/video_cover/{vid}").data == b"poster"
    assert client.post("/api/export_full").get_json()["ok"]
    from tgl.core.paths import data_file
    with zipfile.ZipFile(data_file("TGL全量导出.zip")) as z:
        payload = json.loads(z.read("TGL全量导出.json"))
    assert not {"poster_path", "poster_status", "poster_error", "poster_source_url"} & set(payload["videos"][0])
    assert not any(name.startswith("video_posters/") for name in z.namelist())


def test_scrape_download_poster_option_defaults_on_and_can_skip(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    vdb = VideoDB(app.config["DB"].conn)
    vid = vdb.upsert(entry(tmp_path / "media" / "clip.mp4"))
    detail = '<meta property="og:title" content="ADN-476 Test"><meta property="og:image" content="https://c0.jdbstatic.com/a.jpg">'
    with patch("tgl.web.app.download_video_poster") as poster:
        result = app.test_client().post(f"/api/video_scrape/{vid}", json={
            "action": "import_html", "provider": "javdb", "kind": "detail", "id": "/v/test",
            "html": detail, "download_poster": False}).get_json()
    assert result["ok"] and result["poster_status"] == "disabled"
    assert not poster.called and vdb.get(vid)["scrape_provider"] == "javdb"
    page = app.test_client().get(f"/video/{vid}").get_data(as_text=True)
    assert 'id="scrape-download-poster" checked' in page


def test_javbus_poster_uses_browser_headers_and_source_referer(tmp_path):
    with patch("tgl.core.video_posters.requests.get", return_value=Response(image_bytes())) as get:
        status, _, _ = download_video_poster(
            1, "javbus", "https://www.javbus.com/pics/cover/example_b.jpg",
            lambda name: str(tmp_path / name), source_page="https://www.javbus.com/HUNTB-202")
    assert status == "ok"
    headers = get.call_args.kwargs["headers"]
    assert headers["Referer"] == "https://www.javbus.com/HUNTB-202"
    assert "Chrome/" in headers["User-Agent"] and "TGL/" not in headers["User-Agent"]
