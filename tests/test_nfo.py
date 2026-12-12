"""本地 NFO 只读导入、XML 边界与工具目录导出。"""
import hashlib
import os
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

from tgl.core.nfo import build_nfo, discover_nfo, parse_nfo
from tgl.core.paths import data_file
from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app

NFO = """<?xml version="1.0" encoding="utf-8"?>
<movie><title>本地电影</title><originaltitle>Local &amp; Original</originaltitle>
<year>2024</year><premiered>2024-05-06</premiered><plot>简介 &lt;保留&gt;</plot>
<genre>剧情</genre><genre>纪录</genre><studio>工作室</studio><director>导演</director>
<actor><name>演员甲</name><role>角色乙</role></actor>
<uniqueid type="tmdb">12345</uniqueid><uniqueid type="imdb">tt12345</uniqueid></movie>"""


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(db_path=str(tmp_path / "db.sqlite"), settings_path=str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    return app


def _video(app, path):
    return app.config["VIDEO_DB"].upsert(VideoEntry(path=str(path), folder_name=path.parent.name,
                                                  title="保留标题", size_bytes=4, file_mtime=1))


def test_nfo_import_export_preserves_original_and_title_choice(tmp_path, monkeypatch):
    video = tmp_path / "movie.mp4"
    video.write_bytes(b"fake")
    nfo = tmp_path / "movie.nfo"
    nfo.write_text(NFO, encoding="utf-8")
    (tmp_path / "movie.mp4.nfo").write_text("<movie><title>次级文件</title></movie>")
    before = hashlib.sha256(nfo.read_bytes()).hexdigest()
    app = _app(tmp_path, monkeypatch)
    vid = _video(app, video)
    vdb = app.config["VIDEO_DB"]
    c = app.test_client()
    assert discover_nfo(str(video))["path"] == str(nfo)
    result = c.post(f"/api/video_nfo/{vid}", json={"action": "import"}).get_json()
    assert result["ok"] and result["scrape"]["provider"] == "nfo"
    assert result["scrape"]["provider_ids"] == {"tmdb": "12345", "imdb": "tt12345"}
    assert result["scrape"]["original_title"] == "Local & Original"
    assert vdb.get(vid)["title"] == "保留标题"
    assert hashlib.sha256(nfo.read_bytes()).hexdigest() == before
    page = c.get(f"/video/{vid}").get_data(as_text=True)
    assert "本地 NFO" in page and "movie.nfo" in page
    assert c.post(f"/api/video_nfo/{vid}", json={"action": "import", "apply_title": True}).get_json()["ok"]
    assert vdb.get(vid)["title"] == "本地电影"
    exported = c.post(f"/api/video_nfo/{vid}", json={"action": "export"}).get_json()
    assert exported["ok"]
    target = Path(exported["path"])
    assert target.parent == Path(data_file("nfo_exports")) and target.name == f"video-{vid}.nfo"
    assert not (video.parent / "video-1.nfo").exists()
    assert not list(target.parent.glob("*.tmp"))
    parsed = parse_nfo(str(target))
    assert parsed["title"] == "本地电影" and parsed["overview"] == "简介 <保留>"
    assert parsed["genres"] == ["剧情", "纪录"] and parsed["provider_ids"]["tmdb"] == "12345"
    downloaded = c.get(exported["download_url"])
    assert downloaded.status_code == 200 and downloaded.data == target.read_bytes()
    assert hashlib.sha256(nfo.read_bytes()).hexdigest() == before


def test_nfo_batch_preview_selective_import_export_and_source_boundary(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vdb = app.config["VIDEO_DB"]
    ids = {}
    for name in ("a", "b", "c"):
        path = tmp_path / f"{name}.mp4"
        path.write_bytes(b"fake")
        ids[name] = _video(app, path)
    source = tmp_path / "a.nfo"
    source.write_text(NFO, encoding="utf-8")
    invalid = tmp_path / "c.nfo"
    invalid.write_text("<movie>broken", encoding="utf-8")
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    original_updated = {name: vdb.get(vid)["updated_at"] for name, vid in ids.items()}
    c = app.test_client()
    page = c.get("/videos").get_data(as_text=True)
    assert 'id="batch-nfo-panel"' in page and 'id="batch-nfo-preview"' in page

    preview = c.post("/api/video_nfo_batch", json={
        "action": "preview", "operation": "import", "video_ids": list(ids.values())}).get_json()
    assert preview["ok"] and preview["succeeded"] == 1 and preview["failed"] == 2
    assert [item["ready"] for item in preview["items"]] == [True, False, False]
    assert "a.nfo" in preview["items"][0]["detail"]
    assert all(vdb.get(vid)["scrape_provider"] == "" for vid in ids.values())
    assert original_updated == {name: vdb.get(vid)["updated_at"] for name, vid in ids.items()}

    applied = c.post("/api/video_nfo_batch", json={
        "action": "apply", "operation": "import", "video_ids": [ids["a"]]}).get_json()
    assert applied["succeeded"] == 1 and applied["failed"] == 0
    assert vdb.get(ids["a"])["scrape_provider"] == "nfo"
    assert vdb.get(ids["a"])["title"] == "保留标题"
    assert vdb.get(ids["b"])["scrape_provider"] == "" and vdb.get(ids["c"])["scrape_provider"] == ""
    changed_title = c.post("/api/video_nfo_batch", json={
        "action": "apply", "operation": "import", "video_ids": [ids["a"]], "apply_title": True}).get_json()
    assert changed_title["items"][0]["display_title"] == "本地电影"

    export_preview = c.post("/api/video_nfo_batch", json={
        "action": "preview", "operation": "export", "video_ids": list(ids.values())}).get_json()
    assert export_preview["succeeded"] == 1 and export_preview["failed"] == 2
    exported = c.post("/api/video_nfo_batch", json={
        "action": "apply", "operation": "export", "video_ids": [ids["a"]]}).get_json()
    item = exported["items"][0]
    target = Path(item["path"])
    assert exported["succeeded"] == 1 and target.parent == Path(data_file("nfo_exports"))
    assert parse_nfo(str(target))["title"] == "本地电影"
    assert c.get(item["download_url"]).data == target.read_bytes()
    assert not (tmp_path / "video-1.nfo").exists() and not list(target.parent.glob("*.tmp"))
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    assert invalid.read_text(encoding="utf-8") == "<movie>broken"
    assert c.post("/api/video_nfo_batch", json={"action": "bad", "video_ids": [ids["a"]]}).status_code == 400
    assert c.post("/api/video_nfo_batch", json={"action": "preview", "video_ids": []}).status_code == 400
    assert c.post("/api/video_nfo_batch", json={"action": "preview", "video_ids": list(range(201))}).status_code == 400


def test_nfo_rejects_dtd_size_missing_and_symlink(tmp_path, monkeypatch):
    video = tmp_path / "movie.mp4"
    video.write_bytes(b"fake")
    app = _app(tmp_path, monkeypatch)
    vid = _video(app, video)
    c = app.test_client()
    assert c.post(f"/api/video_nfo/{vid}", json={"action": "import"}).status_code == 404
    assert c.post(f"/api/video_nfo/{vid}", json={"action": "export"}).status_code == 400
    assert c.get(f"/api/video_nfo_export/{vid}/download").status_code == 404
    nfo = tmp_path / "movie.nfo"
    nfo.write_text('<!DOCTYPE movie [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><movie><title>&xxe;</title></movie>')
    assert c.post(f"/api/video_nfo/{vid}", json={"action": "import"}).status_code == 400
    nfo.write_text("<movie><title>合法</title></movie>", encoding="utf-8")
    assert c.post(f"/api/video_nfo/{vid}", json={"action": "import"}).get_json()["ok"]
    nfo.write_bytes(b"x" * (1024 * 1024 + 1))
    assert c.post(f"/api/video_nfo/{vid}", json={"action": "import"}).status_code == 400
    nfo.unlink()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.nfo").write_text("<movie><title>越界</title></movie>")
    try:
        os.symlink(outside / "secret.nfo", nfo)
    except (OSError, NotImplementedError):
        pytest.skip("当前平台不允许建立符号链接")
    assert discover_nfo(str(video)) is None


def test_build_nfo_escapes_xml_and_ignores_unsupported_ids():
    raw = build_nfo({"title": "A&B <标题>", "kind": "unknown", "genres": ["剧情"],
                     "provider_ids": {"tmdb": "1", "bad": "2"}, "credits": [{"name": "演员", "role": "角色"}]})
    root = ET.fromstring(raw)
    assert root.tag == "movie" and root.findtext("title") == "A&B <标题>"
    assert root.findtext("genre") == "剧情"
    assert root.find("uniqueid").get("type") == "tmdb"
    assert len(root.findall("uniqueid")) == 1
