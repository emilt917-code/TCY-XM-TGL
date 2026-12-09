"""外挂字幕、音轨与只读路径边界。"""
import os
from pathlib import Path

import pytest

from tgl.core.mpv_ipc import MpvController
from tgl.core.subtitles import discover_subtitles, resolve_subtitle, srt_to_vtt
from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(db_path=str(tmp_path / "db.sqlite"), settings_path=str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    return app


def _video(app, path):
    return app.config["VIDEO_DB"].upsert(VideoEntry(
        path=str(path), folder_name=path.parent.name, title=path.stem,
        size_bytes=path.stat().st_size, file_mtime=path.stat().st_mtime))


def test_subtitle_discovery_vtt_srt_and_ass_boundary(tmp_path, monkeypatch):
    video = tmp_path / "Movie.mp4"
    video.write_bytes(b"video")
    candidates = {
        "Movie.srt": b"1\n00:00:01,250 --> 00:00:02,500\nChinese, text\n",
        "Movie.chs.vtt": b"WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nVTT\n",
        "Movie.ass": b"[Script Info]\nTitle: test\n",
        "Movie.mp4.ssa": b"[Script Info]\n",
    }
    for name, raw in candidates.items():
        (tmp_path / name).write_bytes(raw)
    (tmp_path / "Movie2.srt").write_text("not same movie")
    (tmp_path / "unrelated.srt").write_text("not same movie")
    found = discover_subtitles(str(video))
    assert [item["name"] for item in found] == ["Movie.ass", "Movie.chs.vtt", "Movie.mp4.ssa", "Movie.srt"]
    assert [item["web_supported"] for item in found] == [False, True, False, True]
    before = {name: (tmp_path / name).read_bytes() for name in candidates}
    app = _app(tmp_path, monkeypatch)
    vid = _video(app, video)
    c = app.test_client()
    refreshed = c.get(f"/api/video_subtitles/{vid}").get_json()
    assert len(refreshed["subtitles"]) == 4
    assert app.config["VIDEO_DB"].get(vid)["subtitle_count"] == 4
    html = c.get(f"/video/{vid}").get_data(as_text=True)
    assert f'/video_subtitle/{vid}/1' in html and f'/video_subtitle/{vid}/3' in html
    assert f'/video_subtitle/{vid}/0' not in html and f'/video_subtitle/{vid}/2' not in html
    vtt = c.get(f"/video_subtitle/{vid}/3")
    assert vtt.status_code == 200 and vtt.data.decode().startswith("WEBVTT")
    assert "00:00:01.250 --> 00:00:02.500" in vtt.data.decode()
    assert "Chinese, text" in vtt.data.decode()
    assert c.get(f"/video_subtitle/{vid}/0").status_code == 415
    assert c.get(f"/video_subtitle/{vid}/1").data == candidates["Movie.chs.vtt"]
    assert c.get(f"/video_subtitle/{vid}/99").status_code == 404
    selected = str(tmp_path / "Movie.srt")
    assert c.post(f"/api/video_subtitles/{vid}", json={"path": selected}).get_json()["selected"] == selected
    assert c.post(f"/api/video_subtitles/{vid}", json={"path": str(tmp_path / "unrelated.srt")}).status_code == 400
    assert c.post(f"/api/video_subtitles/{vid}", json={"path": "none"}).get_json()["selected"] == "none"
    assert app.config["VIDEO_DB"].get(vid)["subtitle_path_manual"] == "none"
    assert c.post(f"/api/video_subtitles/{vid}", json={"path": ""}).get_json()["selected"] == ""
    assert before == {name: (tmp_path / name).read_bytes() for name in candidates}
    assert resolve_subtitle(str(video), str(tmp_path / "unrelated.srt")) is None


def test_srt_encoding_limit_and_symlink_escape(tmp_path):
    assert srt_to_vtt(b"\xef\xbb\xbf1\n00:00:01,000 --> 00:00:02,000\nA,B")\
        .endswith("A,B")
    assert srt_to_vtt("1\n00:00:01,000 --> 00:00:02,000\n中文".encode("utf-16"))\
        .endswith("中文")
    with pytest.raises(ValueError, match="4MB"):
        srt_to_vtt(b"x" * (4 * 1024 * 1024 + 1))
    video = tmp_path / "A.mp4"
    video.write_bytes(b"a")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.srt").write_text("not allowed")
    try:
        os.symlink(outside / "secret.srt", tmp_path / "A.srt")
    except (OSError, NotImplementedError):
        pytest.skip("当前平台不允许建立符号链接")
    assert discover_subtitles(str(video)) == []


class _FakeMpv:
    def __init__(self):
        self.calls = []
        self.video_id = None
        self.mpv_bin = "mpv"

    def status(self):
        return {"connected": self.video_id is not None, "video_id": self.video_id,
                "tracks": [{"id": 2, "type": "sub", "title": "简体"},
                           {"id": 3, "type": "audio", "lang": "jpn"}],
                "sid": 2, "aid": 3}

    def launch(self, video, volume):
        self.video_id = video["id"]
        return self.status()

    def apply_profile(self, profile):
        self.profile = profile
        return self.status()

    def action(self, name, value=None):
        if name in {"subtitle_track", "audio_track"} and str(value) not in {"auto", "no"} and not str(value).isdigit():
            raise ValueError("轨道 ID 无效")
        self.calls.append((name, value))
        return self.status()


def test_mpv_track_actions_persist_and_restore_choices(tmp_path, monkeypatch):
    video = tmp_path / "Movie.mp4"
    video.write_bytes(b"video")
    subtitle = tmp_path / "Movie.chs.srt"
    subtitle.write_text("1\n00:00:01,000 --> 00:00:02,000\n中文")
    app = _app(tmp_path, monkeypatch)
    vid = _video(app, video)
    fake = _FakeMpv()
    app.config["MPV_CONTROLLER"] = fake
    c = app.test_client()
    vdb = app.config["VIDEO_DB"]
    vdb.set(vid, subtitle_path_manual=str(subtitle), subtitle_track_manual="2", audio_track_manual="3")
    launched = c.post(f"/api/video_play_mpv/{vid}").get_json()
    assert launched["ok"] and fake.calls == [("subtitle_file", str(subtitle)), ("subtitle_track", "2"), ("audio_track", "3")]
    assert c.post(f"/api/video_mpv_action/{vid}", json={"action": "audio_track", "value": "3"}).get_json()["state"]["tracks"][1]["lang"] == "jpn"
    assert vdb.get(vid)["audio_track_manual"] == "3"
    assert c.post(f"/api/video_mpv_action/{vid}", json={"action": "subtitle_file", "value": str(tmp_path / "other.srt")}).status_code == 400
    assert c.post(f"/api/video_mpv_action/{vid}", json={"action": "subtitle_file", "value": str(subtitle)}).get_json()["ok"]
    assert vdb.get(vid)["subtitle_path_manual"] == str(subtitle)
    assert vdb.get(vid)["subtitle_track_manual"] == ""
    assert c.post(f"/api/video_mpv_action/{vid}", json={"action": "subtitle_track", "value": "bad"}).status_code == 400
    assert c.post(f"/api/video_mpv_action/{vid}", json={"action": "subtitle_file", "value": ""}).get_json()["ok"]
    assert vdb.get(vid)["subtitle_path_manual"] == "none"


def test_mpv_ipc_track_commands_and_status(monkeypatch):
    controller = MpvController("/tmp/not-used")
    monkeypatch.setattr(MpvController, "connected", property(lambda self: True))
    responses = []
    monkeypatch.setattr(controller, "request", lambda command: responses.append(command) or ({"sid": 2, "aid": 3}.get(command[1]) if command[0] == "get_property" else None))
    controller.action("subtitle_file", "movie.srt")
    controller.action("subtitle_file", "")
    controller.action("subtitle_track", "2")
    controller.action("audio_track", "auto")
    assert [command for command in responses if command[0] != "get_property"] == [["sub-add", "movie.srt", "select"], ["set_property", "sid", "no"],
                         ["set_property", "sid", 2], ["set_property", "aid", "auto"]]
    state = controller.status()
    assert state["sid"] == 2 and state["aid"] == 3 and "tracks" in state
    with pytest.raises(ValueError):
        controller.action("audio_track", "../../etc/passwd")
    with pytest.raises(ValueError):
        controller.action("subtitle_track", "bad")


def test_subtitle_choices_full_export_import_preserves_scan_fields(tmp_path, monkeypatch):
    import zipfile
    from tgl.core.paths import data_file
    video = tmp_path / "Movie.mp4"
    video.write_bytes(b"video")
    subtitle = tmp_path / "Movie.srt"
    subtitle.write_text("1\n00:00:01,000 --> 00:00:02,000\n字幕")
    app = _app(tmp_path, monkeypatch)
    vid = _video(app, video)
    vdb = app.config["VIDEO_DB"]
    vdb.set(vid, subtitle_path_manual=str(subtitle), subtitle_track_manual="2", audio_track_manual="3",
            title_manual="手写标题", width=1920, duration_seconds=100)
    vdb.refresh_subtitles(vid)
    c = app.test_client()
    assert c.post("/api/export_full").get_json()["ok"]
    with zipfile.ZipFile(data_file("TGL全量导出.zip")) as archive:
        payload = __import__("json").loads(archive.read("TGL全量导出.json"))
    record = next(item for item in payload["videos"] if item["id"] == vid)
    assert record["subtitle_path_manual"] == str(subtitle)
    assert record["subtitle_track_manual"] == "2" and record["audio_track_manual"] == "3"
    assert "subtitle_count" not in record
    vdb.set(vid, subtitle_path_manual="none", subtitle_track_manual="", audio_track_manual="")
    assert c.post("/api/import_full").get_json()["ok"]
    restored = vdb.get(vid)
    assert restored["subtitle_path_manual"] == str(subtitle)
    assert restored["subtitle_track_manual"] == "2" and restored["audio_track_manual"] == "3"
    assert restored["title"] == "手写标题" and restored["width"] == 1920 and restored["duration_seconds"] == 100
    assert restored["subtitle_count"] == 1
