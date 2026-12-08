"""命名播放 profile：数据、mpv 映射、备份恢复与页面闭环。"""
import json
import zipfile

import pytest

from tgl.core.mpv_ipc import MpvController
from tgl.core.paths import data_file
from tgl.core.playback_profiles import normalize_profile
from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app

PROFILE = {"name": "影院", "subtitle_font": "Noto Sans CJK", "subtitle_encoding": "UTF-8",
           "subtitle_font_size": 62, "subtitle_position": 88, "subtitle_delay": -1.25,
           "audio_delay": 0.5, "audio_channels": "stereo"}


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(db_path=str(tmp_path / "db.sqlite"), settings_path=str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    return app


def _video(app, tmp_path):
    path = tmp_path / "movie.mp4"
    path.write_bytes(b"video")
    return app.config["VIDEO_DB"].upsert(VideoEntry(path=str(path), folder_name=path.parent.name,
                                                  title="电影", size_bytes=5, file_mtime=1))


def test_profile_crud_binding_validation_and_delete(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vid = _video(app, tmp_path)
    vdb = app.config["VIDEO_DB"]
    c = app.test_client()
    saved = c.post("/api/playback_profiles", json=PROFILE).get_json()
    assert saved["ok"]
    pid = saved["profile"]["id"]
    assert c.post("/api/playback_profiles", json=PROFILE).status_code == 400
    assert c.post("/api/playback_profiles", json={**PROFILE, "name": ""}).status_code == 400
    assert c.post("/api/playback_profiles", json={**PROFILE, "name": "bad", "subtitle_delay": 61}).status_code == 400
    assert c.post("/api/playback_profiles", json={**PROFILE, "name": "bad", "audio_channels": "surround"}).status_code == 400
    assert c.post(f"/api/video_profile/{vid}", json={"profile_id": pid}).get_json()["profile_id"] == pid
    assert vdb.get(vid)["playback_profile_id"] == pid
    assert c.post(f"/api/video_profile/{vid}", json={"profile_id": 999}).status_code == 400
    assert vdb.get(vid)["playback_profile_id"] == pid
    page = c.get(f"/video/{vid}").get_data(as_text=True)
    assert 'id="profile-save"' in page and '影院' in page and 'id="profile-audio-delay"' in page
    changed = c.post("/api/playback_profiles", json={**PROFILE, "id": pid, "subtitle_position": 70}).get_json()
    assert changed["profile"]["subtitle_position"] == 70 and changed["profile"]["id"] == pid
    assert c.delete(f"/api/playback_profiles/{pid}").get_json()["ok"]
    assert vdb.get(vid)["playback_profile_id"] == 0
    assert vdb.playback_profiles() == []
    with pytest.raises(ValueError):
        normalize_profile({**PROFILE, "subtitle_encoding": "UTF-7"})
    with pytest.raises(ValueError):
        normalize_profile({**PROFILE, "subtitle_font_size": "nan"})


def test_profile_backup_restores_by_name_not_raw_id(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vid = _video(app, tmp_path)
    vdb = app.config["VIDEO_DB"]
    old_id = vdb.save_playback_profile(PROFILE)
    vdb.bind_playback_profile(vid, old_id)
    c = app.test_client()
    assert c.post("/api/export_full").get_json()["ok"]
    with zipfile.ZipFile(data_file("TGL全量导出.zip")) as archive:
        payload = json.loads(archive.read("TGL全量导出.json"))
    assert payload["playback_profiles"][0]["name"] == "影院"
    assert payload["videos"][0]["playback_profile_name"] == "影院"
    vdb.delete_playback_profile(old_id)
    assert vdb.get(vid)["playback_profile_id"] == 0
    assert c.post("/api/import_full").get_json()["ok"]
    restored = vdb.get(vid)
    assert restored["playback_profile_name"] == "影院"
    assert restored["playback_profile_id"] != 0
    assert vdb.playback_profile(restored["playback_profile_id"])["subtitle_position"] == 88


class _FakeMpv:
    def __init__(self):
        self.video_id = None
        self.profiles = []
        self.mpv_bin = "mpv"

    def status(self):
        return {"connected": self.video_id is not None, "video_id": self.video_id}

    def launch(self, video, volume):
        self.video_id = video["id"]
        return self.status()

    def apply_profile(self, profile):
        self.profiles.append(profile)
        return self.status()


def test_launch_and_rebind_apply_profile_and_neutral_reset(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    vid = _video(app, tmp_path)
    fake = _FakeMpv()
    app.config["MPV_CONTROLLER"] = fake
    vdb = app.config["VIDEO_DB"]
    pid = vdb.save_playback_profile(PROFILE)
    vdb.bind_playback_profile(vid, pid)
    c = app.test_client()
    assert c.post(f"/api/video_play_mpv/{vid}").get_json()["ok"]
    assert fake.profiles[-1]["subtitle_font"] == "Noto Sans CJK"
    assert c.post(f"/api/video_profile/{vid}", json={"profile_id": 0}).get_json()["ok"]
    assert fake.profiles[-1] == {}


def test_mpv_profile_property_mapping_and_reset(monkeypatch):
    controller = MpvController("/tmp/not-used")
    monkeypatch.setattr(MpvController, "connected", property(lambda self: True))
    calls = []
    monkeypatch.setattr(controller, "request", lambda command: calls.append(command))
    controller.apply_profile(PROFILE)
    assert ["set_property", "sub-font", "Noto Sans CJK"] in calls
    assert ["set_property", "sub-codepage", "UTF-8"] in calls
    assert ["set_property", "sub-pos", 88.0] in calls
    assert ["set_property", "sub-delay", -1.25] in calls
    assert ["set_property", "audio-delay", 0.5] in calls
    assert ["set_property", "audio-channels", "stereo"] in calls
    calls.clear()
    controller.apply_profile({})
    assert ["set_property", "sub-codepage", "auto"] in calls
    assert ["set_property", "audio-channels", "auto"] in calls
    assert ["set_property", "sub-font-size", 55.0] in calls
    assert ["set_property", "sub-pos", 100.0] in calls
