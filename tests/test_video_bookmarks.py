"""P1 内部书签、PotPlayer PBF 只读导入及个人数据恢复边界。"""
import json
import os
import zipfile

import pytest

from tgl.core.pbf import allowed_pbf_path, parse_pbf
from tgl.core.paths import data_file
from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app


def _video(app, path):
    path.write_bytes(b"fake-video")
    stat = path.stat()
    return app.config["VIDEO_DB"].upsert(VideoEntry(
        path=str(path), folder_name=path.name, title=path.stem,
        size_bytes=stat.st_size, file_mtime=stat.st_mtime, duration_seconds=300))


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    return app


def test_pbf_utf16le_milliseconds_titles_and_jpeg_suffix(tmp_path):
    pbf = tmp_path / "a.pbf"
    # 格式依据 LosslessCut 官方 parsePbf；尾部二进制/图片不应当被复制。
    pbf.write_bytes(("\ufeff[Bookmark]\r\n0=101*开场*FFD8FFE0JPEGDATA\r\n"
                     "1=61234*第二幕*FFD8FFE0MOREJPEG\r\n").encode("utf-16-le"))
    result = parse_pbf(str(pbf))
    assert result["bookmarks"] == [
        {"seconds": 0.101, "title": "开场", "source_key": "101"},
        {"seconds": 61.234, "title": "第二幕", "source_key": "61234"}]
    with pytest.raises(ValueError, match="没有识别"):
        bad = tmp_path / "bad.pbf"
        bad.write_bytes(b"not-a-potplayer-file")
        parse_pbf(str(bad))


def test_pbf_utf8_bom_official_issue867_variant(tmp_path):
    pbf = tmp_path / "a.pbf"
    pbf.write_bytes("[Bookmark]\r\n0=104612*A*2800000048\r\n1=71819*B*2800000048".encode("utf-8-sig"))
    assert [x["seconds"] for x in parse_pbf(str(pbf))["bookmarks"]] == [104.612, 71.819]


def test_pbf_only_sibling_matching_filename(tmp_path):
    video = tmp_path / "movie.mp4"
    assert allowed_pbf_path(str(video), str(tmp_path / "movie.pbf"))
    assert allowed_pbf_path(str(video), str(tmp_path / "movie.mp4.pbf"))
    assert not allowed_pbf_path(str(video), str(tmp_path / "other.pbf"))
    assert not allowed_pbf_path(str(video), str(tmp_path / "sub" / "movie.pbf"))


def test_bookmark_crud_and_cross_video_isolation(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    c = app.test_client()
    first = _video(app, tmp_path / "a.mp4")
    second = _video(app, tmp_path / "b.mp4")
    assert c.post(f"/api/video_bookmarks/{first}", json={"seconds": 12.345, "title": "<剧透>"}).status_code == 200
    saved = app.config["VIDEO_DB"].bookmarks(first)[0]
    assert saved["seconds"] == 12.345 and saved["title"] == "<剧透>"
    assert c.patch(f"/api/video_bookmarks/{first}/{saved['id']}", json={"seconds": 20, "title": "改名"}).get_json()["ok"]
    assert c.patch(f"/api/video_bookmarks/{second}/{saved['id']}", json={"seconds": 0, "title": "越权"}).status_code == 404
    assert c.delete(f"/api/video_bookmarks/{second}/{saved['id']}").status_code == 404
    assert c.post(f"/api/video_bookmarks/{first}", json={"seconds": float("nan")}).status_code == 400
    page = c.get(f"/video/{first}").get_data(as_text=True)
    assert "&lt;剧透&gt;" not in page and "改名" in page
    assert c.delete(f"/api/video_bookmarks/{first}/{saved['id']}").get_json()["ok"]
    assert app.config["VIDEO_DB"].bookmarks(first) == []


def test_pbf_import_preserves_manual_deduplicates_and_never_writes_source(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    c = app.test_client()
    vid = _video(app, tmp_path / "movie.mp4")
    pbf = tmp_path / "movie.pbf"
    pbf.write_bytes("[Bookmark]\n0=101*开场*JPEGDATA\n1=61234*第二幕\n".encode("utf-16-le"))
    before = pbf.read_bytes()
    manual = c.post(f"/api/video_bookmarks/{vid}", json={"seconds": 0.101, "title": "手工保留"}).get_json()
    assert manual["ok"]
    result = c.post(f"/api/video_bookmarks/{vid}/import_pbf", json={"path": str(pbf)}).get_json()
    assert result["imported"] == 2 and result["duplicate"] == 0
    again = c.post(f"/api/video_bookmarks/{vid}/import_pbf", json={"path": str(pbf)}).get_json()
    assert again["imported"] == 0 and again["duplicate"] == 2
    rows = app.config["VIDEO_DB"].bookmarks(vid)
    assert len(rows) == 3 and any(x["source"] == "manual" and x["title"] == "手工保留" for x in rows)
    assert pbf.read_bytes() == before
    other = tmp_path / "other.pbf"
    other.write_bytes(before)
    assert c.post(f"/api/video_bookmarks/{vid}/import_pbf", json={"path": str(other)}).status_code == 400


def test_full_backup_restores_bookmarks_without_touching_probe_fields(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    c = app.test_client()
    vid = _video(app, tmp_path / "a.mp4")
    vdb = app.config["VIDEO_DB"]
    vdb.set(vid, video_codec="h264", width=1920, play_seconds=50)
    c.post(f"/api/video_bookmarks/{vid}", json={"seconds": 12.345, "title": "手工"})
    assert vdb.import_pbf_bookmarks(vid, [{"seconds": 61.234, "title": "PBF", "source_key": "61234"}])["imported"] == 1
    assert c.post("/api/export_full").get_json()["ok"]
    with zipfile.ZipFile(data_file("TGL全量导出.zip")) as z:
        payload = json.loads(z.read("TGL全量导出.json"))
    assert len(payload["video_bookmarks"]) == 2
    vdb.conn.execute("DELETE FROM video_bookmarks")
    vdb.conn.commit()
    vdb.set(vid, video_codec="changed", width=0, play_seconds=0)
    assert c.post("/api/import_full").get_json()["ok"]
    saved = vdb.get(vid)
    assert saved["video_codec"] == "changed" and saved["width"] == 0 and saved["play_seconds"] == 50
    rows = vdb.bookmarks(vid)
    assert [(x["seconds"], x["title"], x["source"]) for x in rows] == [
        (12.345, "手工", "manual"), (61.234, "PBF", "pbf")]
    # 幂等恢复，不在已有库上复制书签。
    assert c.post("/api/import_full").get_json()["ok"]
    assert len(vdb.bookmarks(vid)) == 2


def test_pbf_preview_marks_duplicates_without_writing(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    c = app.test_client()
    vid = _video(app, tmp_path / "movie.mp4")
    pbf = tmp_path / "movie.pbf"
    pbf.write_bytes("[Bookmark]\n0=101*开场\n1=61234*第二幕\n".encode("utf-16-le"))
    before = pbf.read_bytes()
    first = c.post(f"/api/video_bookmarks/{vid}/preview_pbf", json={"path": str(pbf)}).get_json()
    assert first["ok"] and first["total"] == 2 and first["importable"] == 2 and first["duplicate"] == 0
    assert all(not item["duplicate"] for item in first["items"])
    # 预览不写库
    assert app.config["VIDEO_DB"].bookmarks(vid) == []
    assert pbf.read_bytes() == before
    assert c.post(f"/api/video_bookmarks/{vid}/import_pbf", json={"path": str(pbf)}).get_json()["imported"] == 2
    second = c.post(f"/api/video_bookmarks/{vid}/preview_pbf", json={"path": str(pbf)}).get_json()
    assert second["duplicate"] == 2 and second["importable"] == 0
    assert all(item["duplicate"] for item in second["items"])


def test_pbf_selective_import_only_chosen_keys(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    c = app.test_client()
    vid = _video(app, tmp_path / "movie.mp4")
    pbf = tmp_path / "movie.pbf"
    pbf.write_bytes("[Bookmark]\n0=101*开场\n1=61234*第二幕\n".encode("utf-16-le"))
    before = pbf.read_bytes()
    result = c.post(f"/api/video_bookmarks/{vid}/import_pbf",
                    json={"path": str(pbf), "source_keys": ["61234"]}).get_json()
    assert result["ok"] and result["imported"] == 1 and result["duplicate"] == 0
    rows = app.config["VIDEO_DB"].bookmarks(vid)
    assert [(x["seconds"], x["title"]) for x in rows] == [(61.234, "第二幕")]
    assert pbf.read_bytes() == before
    # 未选择任何键 → 拒绝，且不改库
    empty = c.post(f"/api/video_bookmarks/{vid}/import_pbf", json={"path": str(pbf), "source_keys": []})
    assert empty.status_code == 400
    assert len(app.config["VIDEO_DB"].bookmarks(vid)) == 1
    # 白名单路径校验仍然生效
    other = tmp_path / "other.pbf"
    other.write_bytes(before)
    assert c.post(f"/api/video_bookmarks/{vid}/preview_pbf", json={"path": str(other)}).status_code == 400
