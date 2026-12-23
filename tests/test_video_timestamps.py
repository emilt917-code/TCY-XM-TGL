import hashlib
import json
import struct
import subprocess
import time

import pytest

from tgl.core import video_timestamps as vt
from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app

@pytest.fixture(scope="module")
def ffmpeg():
    try:
        subprocess.run(["ffmpeg", "-version"], check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("需要 FFmpeg")


def _encode(path, extra=()):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc=size=320x180:rate=25", "-t", "4", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-g", "25", *extra, "-y", str(path)], check=True)


def _boxes(data, start, end):
    i = start
    while i + 8 <= end:
        size, kind = struct.unpack(">I4s", data[i:i + 8])
        yield kind, i, i + 8, i + size
        i += size


def _break_timestamps(src, dst):
    """把一个正常的 H.264 MP4 改成「时间戳按解码顺序写」：删除 ctts 并清零编辑列表起点。只用于造测试数据。"""
    raw = bytearray(open(src, "rb").read())
    tops = list(_boxes(raw, 0, len(raw)))
    moov = next(b for b in tops if b[0] == b"moov")
    mdat = next(b for b in tops if b[0] == b"mdat")
    o = moov[1]
    nodes = []
    vt._walk(raw, moov[2], moov[3], nodes)
    traks = [n for n in nodes if n[0] == b"trak"]
    video = traks[0]
    ctts = next(n for n in nodes if n[0] == b"ctts" and video[2] <= n[1] < video[3])
    elst = next(n for n in nodes if n[0] == b"elst" and video[2] <= n[1] < video[3])
    raw[elst[2] + 8 + 4:elst[2] + 8 + 8] = b"\0\0\0\0"
    length = ctts[3] - ctts[1]
    del raw[ctts[1]:ctts[3]]
    for kind, bo, ba, bz in nodes:
        if ba <= ctts[1] < bz and kind != b"ctts":
            struct.pack_into(">I", raw, bo, bz - bo - length)
    struct.pack_into(">I", raw, o, moov[3] - moov[1] - length)
    if mdat[1] > o:
        for kind, bo, ba, bz in nodes:
            if kind == b"stco" and video[2] <= bo < video[3]:
                for i in range(struct.unpack(">I", raw[bo + 12:bo + 16])[0]):
                    at = bo + 16 + 4 * i
                    struct.pack_into(">I", raw, at, struct.unpack(">I", raw[at:at + 4])[0] - length)
    open(dst, "wb").write(raw)


def _pts(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "frame=pts_time",
                          "-of", "csv=p=0", str(path)], check=True, capture_output=True, text=True).stdout
    return [float(x.strip(",")) for x in out.split()]


def test_quick_and_analyze_on_broken_file(tmp_path, ffmpeg):
    good, bad = tmp_path / "good.mp4", tmp_path / "bad.mp4"
    _encode(good)
    _break_timestamps(good, bad)
    assert vt.quick(str(good))["status"] == "ok"
    assert vt.quick(str(bad))["status"] == "candidate"
    broken_pts = _pts(bad)
    assert any(b < a for a, b in zip(broken_pts, broken_pts[1:])), "造数应有乱序时间戳"
    plan = vt.analyze(str(bad))
    assert plan["status"] == "fix" and plan["b_frames"] > 0 and plan["delay_ms"] > 0
    moov = vt.patched_moov(str(bad), plan)
    out = tmp_path / "fixed.mp4"
    out.write_bytes(open(bad, "rb").read()[:plan["moov_start"]] + moov)
    fixed, original = _pts(out), _pts(good)
    # 修正后的播放时刻必须回到单调递增，并与正常文件逐帧一致。
    assert all(b > a for a, b in zip(fixed, fixed[1:]))
    assert len(fixed) == len(original)
    assert max(abs(a - b) for a, b in zip(fixed, original)) < 0.002


def test_virtual_stream_matches_whole_file_and_range_edges(tmp_path, ffmpeg):
    good, bad = tmp_path / "good.mp4", tmp_path / "bad.mp4"
    _encode(good)
    _break_timestamps(good, bad)
    plan = vt.analyze(str(bad))
    moov = vt.patched_moov(str(bad), plan)
    whole = open(bad, "rb").read()[:plan["moov_start"]] + moov

    def get(header):
        status, headers, chunks = vt.virtual_stream(str(bad), moov, plan["moov_start"], plan["moov_len"], header)
        return status, headers, b"".join(chunks)

    status, headers, body = get("")
    assert status == 200 and body == whole and headers["Content-Length"] == str(len(whole))
    for start, end in ((0, 99), (plan["moov_start"] - 50, plan["moov_start"] + 99),
                       (len(whole) - 4096, len(whole) - 1), (100, len(whole) - 1)):
        status, headers, body = get(f"bytes={start}-{end}")
        assert status == 206 and body == whole[start:end + 1]
        assert headers["Content-Range"] == f"bytes {start}-{end}/{len(whole)}"
    assert get("bytes=-100")[2] == whole[-100:]
    assert get(f"bytes={len(whole)}-")[0] == 416 and get("bytes=abc")[0] == 416


def test_unsupported_and_broken_inputs(tmp_path, ffmpeg):
    hevc = tmp_path / "hevc.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=25",
                    "-t", "1", "-c:v", "libx265", "-pix_fmt", "yuv420p", "-y", str(hevc)], check=True)
    assert vt.quick(str(hevc))["status"] == "unsupported"
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"not a video at all")
    assert vt.quick(str(junk))["status"] in ("error", "unsupported")
    assert vt.quick(str(tmp_path / "missing.mp4"))["status"] == "error"
    nob = tmp_path / "nob.mp4"
    _encode(nob, ("-bf", "0"))
    assert vt.quick(str(nob))["status"] == "candidate"
    assert vt.analyze(str(nob))["status"] == "ok"


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    app.config["TESTING"] = True
    return app


def _add(app, path):
    return app.config["VIDEO_DB"].upsert(VideoEntry(path=str(path), folder_name=path.parent.name, title=path.stem,
                                                    size_bytes=path.stat().st_size, file_mtime=path.stat().st_mtime))


def test_runner_flow_serves_patched_bytes_without_touching_source(tmp_path, monkeypatch, ffmpeg):
    good, bad = tmp_path / "good.mp4", tmp_path / "bad.mp4"
    _encode(good)
    _break_timestamps(good, bad)
    before = hashlib.sha256(bad.read_bytes()).hexdigest()
    app = _app(tmp_path, monkeypatch)
    vid = _add(app, bad)
    client = app.test_client()
    runner = app.config["VIDEO_TIMESTAMPS_RUNNER"]
    page = client.get(f"/video/{vid}")
    assert page.status_code == 200 and 'id="video-ts-gate"' in page.get_data(as_text=True)
    assert 'src="/media/video/' not in page.get_data(as_text=True).split("<video")[1].split(">")[0]
    assert client.get(f"/api/video_timestamps/{vid}").json["status"] == "candidate"
    assert client.get(f"/media/video/{vid}", headers={"Range": "bytes=0-15"}).data == open(bad, "rb").read()[:16]
    assert client.post(f"/api/video_timestamps/{vid}/start").json["started"] is True
    assert client.post(f"/api/video_timestamps/{vid}/start").json["started"] is False  # 重复点击不重复分析
    for _ in range(200):
        result = client.get(f"/api/video_timestamps/{vid}").json
        if result["status"] not in ("candidate", "analyzing"):
            break
        time.sleep(0.05)
    assert result["status"] == "fix" and result["fix"] is True and "ctts" not in result
    plan = json.load(open(next((tmp_path / "tool" / "video_timestamps").glob("*.json"))))
    assert plan["status"] == "fix"
    whole = open(bad, "rb").read()[:plan["moov_start"]] + vt.patched_moov(str(bad), plan)
    response = client.get(f"/media/video/{vid}", headers={"Range": "bytes=0-1023"})
    assert response.status_code == 206 and response.data == whole[:1024]
    assert response.headers["Content-Range"] == f"bytes 0-1023/{len(whole)}"
    assert client.head("/media/video/" + str(vid)).headers["Content-Length"] == str(len(whole))
    page = client.get(f"/video/{vid}")
    assert 'id="video-ts-gate"' not in page.get_data(as_text=True)
    assert hashlib.sha256(bad.read_bytes()).hexdigest() == before
    # 原片变化后旧方案失效，重新进入待检查。
    bad.write_bytes(bad.read_bytes() + b"x")
    assert client.get(f"/api/video_timestamps/{vid}").json["status"] == "candidate"


def test_normal_video_has_no_gate_and_scan_reports_counts(tmp_path, monkeypatch, ffmpeg):
    good, bad = tmp_path / "good.mp4", tmp_path / "bad.mp4"
    _encode(good)
    _encode(tmp_path / "bad.mp4")
    _break_timestamps(tmp_path / "bad.mp4", bad)
    app = _app(tmp_path, monkeypatch)
    client = app.test_client()
    ok_id, bad_id = _add(app, good), _add(app, bad)
    page = client.get(f"/video/{ok_id}").get_data(as_text=True)
    assert 'id="video-ts-gate"' not in page and 'src="/media/video/' in page
    settings = client.get("/settings").get_data(as_text=True)
    assert 'id="video-ts-scan-start"' in settings
    assert client.post("/api/video_timestamps/scan/start").json["started"] is True
    runner = app.config["VIDEO_TIMESTAMPS_RUNNER"]
    for _ in range(200):
        state = client.get("/api/video_timestamps/scan/status").json
        if not state["running"]:
            break
        time.sleep(0.05)
    assert state["total"] == 2 and state["done"] == 2 and state["fix"] == 1 and state["failed"] == 0
    assert client.get(f"/api/video_timestamps/{bad_id}").json["status"] == "fix"
    assert client.get(f"/api/video_timestamps/{ok_id}").json["status"] == "ok"
    # 再查一遍：已检查的直接跳过，不重复逐帧读取。
    client.post("/api/video_timestamps/scan/start")
    for _ in range(200):
        state = client.get("/api/video_timestamps/scan/status").json
        if not state["running"]:
            break
        time.sleep(0.05)
    assert state["skipped"] == 2 and state["fix"] == 0
    runner.cancel_all()
