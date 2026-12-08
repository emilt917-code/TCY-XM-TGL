import os
import shutil
import subprocess
from unittest.mock import patch

from tgl.core.bookmark_thumbnails import BookmarkThumbRunner, generate_bookmark_thumbnail
from tgl.core.db import GameDB
from tgl.core.media_db import VideoDB
from tgl.core.video_scanner import VideoEntry


def entry(path):
    return VideoEntry(path=str(path), folder_name="x", title="x", size_bytes=0, file_mtime=0)


def test_bookmark_thumbnail_lifecycle_and_readonly_source(tmp_path):
    if not shutil.which("ffmpeg"):
        import pytest
        pytest.skip("FFmpeg 不可用")
    source = tmp_path / "media" / "clip.mp4"
    source.parent.mkdir()
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc=size=320x180:rate=10", "-t", "2", "-pix_fmt", "yuv420p", str(source)], check=True)
    original = source.read_bytes()
    db = GameDB(str(tmp_path / "db.sqlite"))
    vdb = VideoDB(db.conn); vdb.migrate()
    video_id = vdb.upsert(VideoEntry(path=str(source), folder_name="media", title="clip", size_bytes=source.stat().st_size, file_mtime=source.stat().st_mtime))
    bookmark_id = vdb.add_bookmark(video_id, 0.5, "test")
    out = tmp_path / "tool"
    status, path = generate_bookmark_thumbnail(vdb.get(video_id), vdb.bookmark(video_id, bookmark_id), lambda name: str(out / name))
    assert status == "ok" and os.path.isfile(path)
    assert os.path.dirname(path) == str(out / "bookmark_thumbs")
    assert source.read_bytes() == original
    assert not list(source.parent.glob("*.jpg"))
    vdb.set_bookmark_thumb(video_id, bookmark_id, status, path, source.stat().st_mtime)
    runner = BookmarkThumbRunner(vdb, lambda name: str(out / name))
    assert runner.status(video_id, bookmark_id)["status"] == "ok"
    with patch("tgl.core.bookmark_thumbnails.subprocess.run") as run:
        runner.ensure(video_id, bookmark_id)
        assert not run.called
    vdb.update_bookmark(video_id, bookmark_id, 1.0, "new time")
    assert vdb.bookmark(video_id, bookmark_id)["thumb_status"] == "pending"
    assert runner.status(video_id, bookmark_id)["status"] == "pending"


def test_bookmark_thumbnail_failures_do_not_retry_until_forced(tmp_path):
    db = GameDB(str(tmp_path / "db.sqlite"))
    vdb = VideoDB(db.conn); vdb.migrate()
    video_id = vdb.upsert(entry(tmp_path / "missing.mp4"))
    bookmark_id = vdb.add_bookmark(video_id, 3, "x")
    runner = BookmarkThumbRunner(vdb, lambda name: str(tmp_path / name))
    with patch("tgl.core.bookmark_thumbnails.generate_bookmark_thumbnail", return_value=("error", "decode failed")) as gen:
        runner.ensure(video_id, bookmark_id)
        runner._queue.join()
        runner.ensure(video_id, bookmark_id)
        assert gen.call_count == 1
        assert runner.status(video_id, bookmark_id)["status"] == "error"
        runner.ensure(video_id, bookmark_id, force=True)
        runner._queue.join()
        assert gen.call_count == 2
    assert set(vdb.all_bookmarks()[0]) == {"id", "video_id", "seconds", "title", "source", "source_key", "created_at", "updated_at", "video_path"}


def test_bookmark_thumbnail_routes_and_backup_boundary(tmp_path, monkeypatch):
    from tgl.web.app import create_app
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    vdb = VideoDB(app.config["DB"].conn)
    video_id = vdb.upsert(entry(tmp_path / "missing.mp4"))
    bookmark_id = vdb.add_bookmark(video_id, 1, "x")
    with app.test_client() as client:
        assert client.get("/bookmark_thumb/1/999").status_code == 404
        assert client.get("/api/bookmark_thumbs/1?ids=999").status_code == 404
        with patch.object(BookmarkThumbRunner, "ensure", autospec=True) as ensure, \
             patch.object(BookmarkThumbRunner, "status", return_value={"status": "pending", "pending": True, "url": "", "error": ""}):
            response = client.get(f"/api/bookmark_thumbs/1?ids={bookmark_id}")
            assert response.status_code == 200 and response.json["bookmarks"][str(bookmark_id)]["pending"]
            assert ensure.call_args.args[1:] == (1, bookmark_id)
            assert ensure.call_args.kwargs == {"force": False}
    assert set(vdb.all_bookmarks()[0]) == {"id", "video_id", "seconds", "title", "source", "source_key", "created_at", "updated_at", "video_path"}
    cache_dir = tmp_path / "tool" / "bookmark_thumbs"
    cache_dir.mkdir(parents=True)
    image = cache_dir / f"bookmark_{bookmark_id}.jpg"
    image.write_bytes(b"fake-jpeg-test")
    vdb.set_bookmark_thumb(video_id, bookmark_id, "ok", str(image), vdb.get(video_id)["file_mtime"])
    with app.test_client() as client:
        response = client.get(f"/bookmark_thumb/1/{bookmark_id}")
        assert response.status_code == 200 and response.data == b"fake-jpeg-test"
        vdb.set_bookmark_thumb(video_id, bookmark_id, "ok", str(tmp_path / "outside.jpg"), vdb.get(video_id)["file_mtime"])
        assert client.get(f"/bookmark_thumb/1/{bookmark_id}").status_code == 404
