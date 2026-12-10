import json
import subprocess

from tgl.core.video_details import media_details, metadata_source_url
from tgl.core.video_scanner import probe_video


def test_media_details_uses_real_probe_fields_and_old_records_stay_honest():
    raw = {"format": {"format_long_name": "Matroska", "bit_rate": "9000000"}, "streams": [
        {"codec_type": "video", "codec_name": "hevc", "width": 1920, "height": 1080,
         "avg_frame_rate": "30000/1001", "bit_rate": "8000000", "color_space": "bt709",
         "pix_fmt": "yuv420p10le", "profile": "Main 10", "level": 120},
        {"codec_type": "audio", "codec_name": "aac", "channels": 2, "channel_layout": "stereo",
         "sample_rate": "48000", "bit_rate": "128000", "tags": {"language": "jpn"}}]}
    details = media_details({"metadata_json": json.dumps(raw), "width": 0, "height": 0})
    assert details["has_extended"] and details["container"] == "Matroska"
    assert ("帧率", "29.97 fps") in details["video"]
    assert ("位深", "10 bit") in details["video"]
    assert ("宽高比", "16:9") in details["video"]
    assert ("语言", "jpn") in details["audio"] and ("声道", "stereo") in details["audio"]
    assert details["container_bitrate"] == "9.00 Mbps"
    old = media_details({"metadata_json": "not-json", "width": 1280, "height": 720,
                         "video_codec": "h264", "audio_codec": "aac"})
    assert not old["has_extended"] and ("分辨率", "1280 × 720") in old["video"]
    assert old["audio"] == [("编码器", "aac")]
    assert metadata_source_url({"source_url": "javascript:alert(1)"}) == ""
    assert metadata_source_url({"source_url": "https://example.invalid/item"}) == "https://example.invalid/item"


def test_probe_stores_raw_stream_metadata(tmp_path, monkeypatch):
    payload = {"format": {"duration": "12.5", "bit_rate": "1000"}, "streams": [
        {"codec_type": "video", "codec_name": "h264", "width": 1280, "height": 720,
         "avg_frame_rate": "24/1", "pix_fmt": "yuv420p"},
        {"codec_type": "audio", "codec_name": "aac", "channels": 2}]}
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
        a, 0, stdout=json.dumps(payload).encode(), stderr=b""))
    result = probe_video(str(tmp_path / "dummy.mp4"))
    assert result["duration_seconds"] == 12.5
    assert json.loads(result["metadata_json"])["streams"][0]["avg_frame_rate"] == "24/1"
