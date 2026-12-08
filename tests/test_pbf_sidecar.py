"""真实目录验证对应的同名 PBF 自动导入与幂等边界。"""
import threading

from tgl.core.db import GameDB
from tgl.core.media_db import VideoDB
from tgl.core.pbf import sidecar_pbf_path
from tgl.core.settings import Settings
from tgl.core.video_scanner import VideoEntry, VideoScanRunner


def _database(tmp_path):
    gdb = GameDB(str(tmp_path / "db.sqlite"))
    return gdb, VideoDB(gdb.conn)


def test_scan_imports_sidecar_even_when_video_unchanged(tmp_path, monkeypatch):
    media = tmp_path / "media"
    media.mkdir()
    video = media / "sample.mp4"
    video.write_bytes(b"video")
    pbf = media / "sample.pbf"
    pbf.write_text("[Bookmark]\n0=1000*一\n1=2500*二\n", encoding="utf-16")
    assert sidecar_pbf_path(str(video)) == str(pbf)
    gdb, vdb = _database(tmp_path)
    settings = Settings(str(tmp_path / "settings.json"))
    settings.update(video_scan_roots=[str(media)])
    monkeypatch.setattr("tgl.core.video_scanner.probe_video", lambda *args: {
        "duration_seconds": 12, "width": 320, "height": 180,
        "video_codec": "h264", "audio_codec": "aac", "probe_status": "ok", "probe_error": ""})
    runner = VideoScanRunner(vdb, settings)
    def scan():
        assert runner.start(False)
        runner.thread.join()
    scan()
    vid = vdb.all()[0]["id"]
    assert len(vdb.bookmarks(vid)) == 2
    assert runner.status()["pbf_files"] == 1 and runner.status()["bookmarks"] == 2
    scan()
    assert runner.status()["skipped"] == 1 and runner.status()["bookmarks"] == 0
    assert runner.status()["pbf_duplicates"] == 2
    vdb.add_bookmark(vid, 3, "手工")
    pbf.unlink()  # 原书签文件消失，不删除已导入的个人数据
    scan()
    assert len(vdb.bookmarks(vid)) == 3
    gdb.close()


def test_concurrent_pbf_import_is_idempotent(tmp_path):
    gdb, vdb = _database(tmp_path)
    video = tmp_path / "v.mp4"
    video.write_bytes(b"v")
    vid = vdb.upsert(VideoEntry(path=str(video), folder_name="v", title="v", size_bytes=1, file_mtime=1))
    records = [{"seconds": 1.25, "title": "同一毫秒", "source_key": "1250"}]
    barrier = threading.Barrier(3)
    results = []
    def work():
        barrier.wait()
        results.append(vdb.import_pbf_bookmarks(vid, records))
    threads = [threading.Thread(target=work) for _ in range(2)]
    for thread in threads: thread.start()
    barrier.wait()
    for thread in threads: thread.join()
    assert sum(item["imported"] for item in results) == 1
    assert sum(item["duplicate"] for item in results) == 1
    assert len(vdb.bookmarks(vid)) == 1
    gdb.close()
