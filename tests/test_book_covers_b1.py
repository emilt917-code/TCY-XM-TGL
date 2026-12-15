import os
import time
from types import SimpleNamespace

from PIL import Image

from tgl.core.book_covers import BookCoverRunner
from tgl.core.book_db import BookDB
from tgl.core.db import GameDB


def _book(db, folder):
    folder.mkdir(parents=True)
    paths = []
    for name in ("1.jpg", "2.jpg"):
        path = folder / name
        Image.new("RGB", (120, 180), "navy").save(path)
        paths.append(path)
    images = [{"path": str(path.resolve()), "file_mtime": path.stat().st_mtime, "size_bytes": path.stat().st_size} for path in paths]
    db.rebuild(images, [str(folder.parent)])
    return db.get_by_path(str(folder))


def test_cover_worker_and_same_names_content_change_invalidates(tmp_path):
    conn = GameDB(str(tmp_path / "db.sqlite")).conn
    db = BookDB(conn)
    book = _book(db, tmp_path / "media" / "book")
    tool = tmp_path / "tool"
    db.set_cover(book["id"], "ok", str(tool / "stale.jpg"))
    db.set_progress(book["id"], page=2)
    first = tmp_path / "media" / "book" / "1.jpg"
    Image.new("RGB", (150, 190), "green").save(first)
    os.utime(first, (time.time() + 10, time.time() + 10))
    images = [{"path": str(path.resolve()), "file_mtime": path.stat().st_mtime, "size_bytes": path.stat().st_size} for path in (tmp_path / "media" / "book").glob("*.jpg")]
    db.rebuild(images, [str(tmp_path / "media")])
    changed = db.get(book["id"])
    assert changed["cover_status"] == "pending" and changed["current_page"] == 1
    runner = BookCoverRunner(db, lambda name: str(tool / name))
    runner.ensure(book["id"]); runner._thread.join(10)
    assert not runner._thread.is_alive()
    generated = db.get(book["id"])
    assert generated["cover_status"] == "ok"
    assert generated["cover_path"].startswith(str(tool / "book_covers"))
    assert os.path.isfile(generated["cover_path"])


def test_cover_lru_only_deletes_registered_tool_cache(tmp_path):
    conn = GameDB(str(tmp_path / "db.sqlite")).conn
    db = BookDB(conn)
    root = tmp_path / "tool" / "book_covers"
    first = _book(db, tmp_path / "media" / "first")
    second = _book(db, tmp_path / "media" / "second")
    paths = []
    for book in (first, second):
        path = root / f"book_{book['id']}_fixture.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * (700 * 1024))
        db.set_cover(book["id"], "ok", str(path))
        paths.append(path)
    db.touch_cover(first["id"], when=1000)
    db.touch_cover(second["id"], when=time.time())
    stranger = tmp_path / "media" / "original.jpg"
    stranger.write_bytes(b"original")
    runner = BookCoverRunner(db, lambda name: str(tmp_path / "tool" / name),
                             settings=SimpleNamespace(get=lambda _key: 1))
    result = runner.enforce_capacity()
    assert result["deleted"] == 1
    assert not paths[0].exists() and paths[1].exists()
    assert db.get(first["id"])["cover_status"] == "pending"
    assert stranger.read_bytes() == b"original"
