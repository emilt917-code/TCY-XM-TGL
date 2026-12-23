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


def _wait(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(0.02)
    pytest.fail("未达到期望状态")


def test_single_joins_scan_and_stop_does_not_discard_current_result(tmp_path, monkeypatch, ffmpeg):
    import threading

    good, one, two = (tmp_path / name for name in ("good.mp4", "one.mp4", "two.mp4"))
    _encode(good)
    _break_timestamps(good, one)
    _break_timestamps(good, two)
    app = _app(tmp_path, monkeypatch)
    client = app.test_client()
    one_id, two_id = _add(app, one), _add(app, two)
    release = threading.Event()
    calls = []
    real = vt.analyze

    def hold(path, progress):
        calls.append(path)
        progress("frames", 37, 100)
        if not release.wait(6):
            raise TimeoutError("测试未释放检查")
        return real(path, progress)

    monkeypatch.setattr(vt, "analyze", hold)
    assert client.post("/api/video_timestamps/scan/start").json["started"]
    try:
        def state():
            return client.get(f"/api/video_timestamps/{one_id}").json

        def frames_reached():
            result = state()
            return result if result.get("frames_done") == 37 else None

        progress = _wait(frames_reached)
        assert progress["source"] == "scan" and progress["stage"] == "frames"
        assert progress["frames_total"] == 100
        assert client.post(f"/api/video_timestamps/{one_id}/start").json["started"] is False
        assert 'id="video-ts-gate"' in client.get(f"/video/{one_id}").get_data(as_text=True)
        assert client.post("/api/video_timestamps/scan/stop").json["stopping"]
        end = one.stat().st_size
        raw = client.get(f"/media/video/{one_id}?timestamps=raw", headers={"Range": "bytes=-24"})
        assert raw.data == one.read_bytes()[-24:] and raw.headers["Content-Range"].endswith(f"/{end}")
    finally:
        release.set()
    _wait(lambda: state()["status"] == "fix")
    _wait(lambda: not client.get("/api/video_timestamps/scan/status").json["running"])
    scan = client.get("/api/video_timestamps/scan/status").json
    assert scan["stopped"] and scan["done"] == 1 and scan["fix"] == 1
    assert client.get(f"/api/video_timestamps/{two_id}").json["status"] == "candidate"
    assert calls == [str(one)]
    assert client.head(f"/media/video/{one_id}?timestamps=raw").headers["Content-Length"] == str(end)
    assert int(client.head(f"/media/video/{one_id}").headers["Content-Length"]) > end
    # 同一任务有头有尾；不在重进页面时重复记开始。
    log = (tmp_path / "tool" / "tgl-ops.log").read_text()
    assert log.count(f"#{one_id} 开始整库逐帧检查") == 1
    assert f"#{one_id} 整库检查结束：fix" in log


def test_single_error_visible_and_retries_only_on_request(tmp_path, monkeypatch, ffmpeg):
    good, bad = tmp_path / "good.mp4", tmp_path / "bad.mp4"
    _encode(good)
    _break_timestamps(good, bad)
    app = _app(tmp_path, monkeypatch)
    client = app.test_client()
    vid = _add(app, bad)
    url = f"/api/video_timestamps/{vid}"
    real = vt.analyze
    calls = []

    def flaky(path, progress):
        calls.append(path)
        if len(calls) == 1:
            raise TypeError("模拟解析出错")
        return real(path, progress)

    monkeypatch.setattr(vt, "analyze", flaky)
    assert client.post(url + "/start").json["started"]
    _wait(lambda: client.get(url).json["status"] == "error")
    assert "模拟解析出错" in client.get(url).json["reason"]
    page = client.get(f"/video/{vid}").get_data(as_text=True)
    assert f'/media/video/{vid}?timestamps=raw' in page and 'id="video-ts-retry"' in page
    assert not client.post(url + "/start").json["started"]
    assert client.post(url + "/start", json={"retry": True}).json["started"]
    _wait(lambda: client.get(url).json["status"] == "fix")
    log = (tmp_path / "tool" / "tgl-ops.log").read_text()
    assert log.count(f"#{vid} 开始单片逐帧检查") == 2
    assert log.index("单片检查结束：error") < log.index("单片检查结束：fix")


@pytest.mark.parametrize("faststart", [False, True])
def test_sparse_large_mp4_without_edit_list(tmp_path, ffmpeg, faststart):
    """使用真正的 64 位 mdat/co64 和 >10 GiB 的实际样本偏移，不占用同等物理磁盘。"""
    import os
    from contextlib import ExitStack, contextmanager

    if os.name == "nt":
        pytest.skip("此用例用 Unix 稀疏文件，避免在未标 sparse 的 NTFS 实际占用 10 GiB")
    @contextmanager
    def sparse_file(path):
        with path.open("w+b") as out:
            try:
                yield out
            finally:
                # 本机文件层在最后一次 close 时可能物化空洞；先解除测试文件名。
                path.unlink()

    with sparse_file(tmp_path / "sparse-probe") as out:
        out.seek(8 * 1024**2)
        out.write(b"0")
        out.flush()
        if os.fstat(out.fileno()).st_blocks * 512 >= 8 * 1024**2:
            pytest.skip("测试目录不支持稀疏文件")
    good, bad = tmp_path / "good.mp4", tmp_path / "bad.mp4"
    _encode(good)
    _break_timestamps(good, bad)
    data = bad.read_bytes()
    tops = list(_boxes(data, 0, len(data)))
    moov = next(b for b in tops if b[0] == b"moov")
    mdat = next(b for b in tops if b[0] == b"mdat")
    pad = 10 * 1024**3
    assert mdat[3] == moov[1] and moov[3] == len(data)

    def index(shift, start=moov[1], end=moov[3]):
        result = b""
        for kind, off, contents, stop in _boxes(data, start, end):
            if kind == b"edts":
                continue
            if kind == b"stco":
                count = struct.unpack_from(">I", data, contents + 4)[0]
                offsets = struct.unpack_from(f">{count}I", data, contents + 8)
                kind = b"co64"
                body = data[contents:contents + 8] + struct.pack(f">{count}Q", *(offset + shift for offset in offsets))
            elif kind in (b"moov", *vt._CONTAINERS):
                body = index(shift, contents, stop)
            else:
                body = data[contents:stop]
            result += struct.pack(">I4s", len(body) + 8, kind) + body
        return result

    before = len(index(0)) if faststart else 0
    source = tmp_path / "large.mp4"
    with ExitStack() as files:
        out = files.enter_context(sparse_file(source))
        out.write(data[:mdat[1]])
        if faststart:
            out.write(index(pad + 8 + before))
        out.write(struct.pack(">I4sQ", 1, b"mdat", mdat[3] - mdat[1] + pad + 8))
        out.seek(pad, os.SEEK_CUR)
        out.write(data[mdat[2]:mdat[3]])
        if not faststart:
            out.write(index(pad + 8))
        out.flush()
        events = []
        plan = vt.analyze(str(source), lambda *event: events.append(event))
        assert plan["status"] == "fix" and events[-1] == ("build", plan["frames"], plan["frames"])
        moov_bytes = vt.patched_moov(str(source), plan)
        old_offset = vt._Mp4(str(source), sample_index=True).sample_offsets[0]
        assert old_offset >= pad
        fixed = tmp_path / "fixed-sparse.mp4"
        # 用虚拟取流的区间结果重建少数真实字节，其余仍为空洞；FFprobe 验证整个虚拟文件的播放顺序。
        grow = len(moov_bytes) - plan["moov_len"]
        hole_start = mdat[1] + 16 + (len(moov_bytes) if faststart else 0)
        hole_end = hole_start + pad
        status, headers, pieces = vt.virtual_stream(str(source), moov_bytes, plan["moov_start"],
                                                      plan["moov_len"], "bytes=0-")
        assert status == 206 and int(headers["Content-Length"]) > pad
        try:
            # 开放式 Range 不能先把数 GiB 的文件积攒成一个 bytes。
            prefix = [next(pieces) for _ in range(3)]
            assert all(0 < len(part) <= vt.STREAM_CHUNK_BYTES for part in prefix)
            assert b"".join(prefix).startswith(data[:mdat[1]])
        finally:
            pieces.close()
        out = files.enter_context(sparse_file(fixed))
        for a, b in [(0, hole_start - 1), (hole_end, source.stat().st_size + grow - 1)]:
            status, headers, parts = vt.virtual_stream(str(source), moov_bytes, plan["moov_start"],
                                                       plan["moov_len"], f"bytes={a}-{b}")
            assert status == 206 and int(headers["Content-Length"]) == b - a + 1
            out.seek(a)
            for part in parts:
                out.write(part)
        out.flush()
        assert _pts(fixed) == _pts(good)
        assert vt._Mp4(str(source), sample_index=True).sample_offsets[0] == old_offset


def test_wait_setting_validation_persistence_and_backup(tmp_path, monkeypatch):
    import zipfile

    app = _app(tmp_path, monkeypatch)
    client = app.test_client()
    field = "video_timestamp_wait_seconds"
    assert app.config["SETTINGS"].get(field) == 90
    for bad in (True, -1, "1.5", 3601, None):
        assert client.post("/api/settings/update", json={"field": field, "value": bad}).status_code == 400
    assert client.post("/settings", data={field: "125"}).status_code == 302
    assert client.post("/api/settings/update", json={"field": field, "value": "0"}).json["value"] == 0
    assert json.loads((tmp_path / "settings.json").read_text())[field] == 0
    assert 'id="video-ts-wait-seconds"' in client.get("/settings").get_data(as_text=True)
    assert client.post("/api/export_full").status_code == 200
    with zipfile.ZipFile(tmp_path / "tool" / "TGL全量导出.zip") as archive:
        assert json.loads(archive.read("TGL全量导出.json"))["settings"][field] == 0
    app.config["SETTINGS"].update(**{field: 120})
    assert client.post("/api/import_full").status_code == 200
    assert app.config["SETTINGS"].get(field) == 0
