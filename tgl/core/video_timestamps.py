"""播放时间戳校正（原片只读）。

部分 MP4(H.264) 含 B 帧却缺少 ctts（合成时间偏移表），每帧时间戳按解码顺序写入。
画面按播放顺序输出、时间戳却是解码顺序，浏览器就会丢帧或「来回抽动」。

本模块不修改原片、不生成副本、不转码：
- quick()            只读封装索引，判断是否属于可疑文件。
- analyze()          逐帧读切片头，按码流里的显示顺序编号推算真实播放顺序，生成修正方案。
- patched_moov()     播放时在内存里生成修正后的索引；视频数据仍从原片按字节区间读取。
修正方案是可重建的运行缓存，只写工具目录，不随全量备份。文件变化后按身份键自动失效。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import threading

PLAN_VERSION = 1
MAX_MOOV_BYTES = 64 * 1024 * 1024
MAX_CADENCE_RATIO = 2.0
_CONTAINERS = (b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts")
_RANGE = re.compile(r"bytes=(\d*)-(\d*)")


class Unsupported(Exception):
    """无法无损处理；调用方应直接播放原片。"""


class _Bits:
    def __init__(self, data: bytes):
        self.d, self.p = data, 0

    def u(self, n):
        if n < 0 or self.p + n > len(self.d) * 8:
            raise Unsupported("切片头不完整")
        v = 0
        for i in range(n):
            v = (v << 1) | ((self.d[(self.p + i) >> 3] >> (7 - ((self.p + i) & 7))) & 1)
        self.p += n
        return v

    def ue(self):
        z = 0
        while self.u(1) == 0:
            z += 1
            if z > 31:
                raise Unsupported("切片头异常")
        return (1 << z) - 1 + (self.u(z) if z else 0)

    def se(self):
        k = self.ue()
        return (k + 1) // 2 if k % 2 else -(k // 2)


def _ep(data: bytes) -> bytes:
    out, i = bytearray(), 0
    while i < len(data):
        if i + 2 < len(data) and data[i] == 0 and data[i + 1] == 0 and data[i + 2] == 3:
            out += data[i:i + 2]
            i += 3
        else:
            out.append(data[i])
            i += 1
    return bytes(out)


def _boxes(data: bytes, start: int, end: int):
    i = start
    while i + 8 <= end:
        size, kind = struct.unpack(">I4s", data[i:i + 8])
        head = 8
        if size == 1:
            if i + 16 > end:
                return
            size = struct.unpack(">Q", data[i + 8:i + 16])[0]
            head = 16
        elif size == 0:
            size = end - i
        if size < head or i + size > end:
            return
        yield kind, i, i + head, i + size
        i += size


def _walk(data, start, end, out):
    for kind, o, a, z in _boxes(data, start, end):
        out.append((kind, o, a, z))
        if kind in _CONTAINERS:
            _walk(data, a, z, out)


def _table(data, box):
    count = struct.unpack(">I", data[box[2] + 4:box[2] + 8])[0]
    return [struct.unpack(">II", data[box[2] + 8 + 8 * i:box[2] + 16 + 8 * i]) for i in range(count)]


def _cadence_uniform(stts):
    deltas = [d for _c, d in stts if d > 0]
    return not deltas or max(deltas) <= min(deltas) * MAX_CADENCE_RATIO


class _Sps:
    def __init__(self, payload: bytes):
        r = _Bits(_ep(payload[1:]))
        profile = r.u(8)
        r.u(8)
        r.u(8)
        self.sps_id = r.ue()
        if profile in (100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135):
            if r.ue() == 3:
                r.u(1)
            r.ue()
            r.ue()
            r.u(1)
            if r.u(1):
                raise Unsupported("含缩放矩阵的 SPS 暂不支持")
        self.log2_max_frame_num = r.ue() + 4
        self.poc_type = r.ue()
        self.log2_max_poc_lsb = r.ue() + 4 if self.poc_type == 0 else 0
        r.ue()
        r.u(1)
        r.ue()
        r.ue()
        self.frame_mbs_only = r.u(1)
        if not self.frame_mbs_only:
            raise Unsupported("场编码（隔行）视频暂不支持")


class _Pps:
    def __init__(self, payload: bytes):
        r = _Bits(_ep(payload[1:]))
        self.pps_id = r.ue()
        self.sps_id = r.ue()
        r.u(1)
        self.pic_order_present = r.u(1)


class _Mp4:
    """只读解析一个 MP4 的封装索引。"""

    def __init__(self, path: str):
        self.path = path
        self.size = os.path.getsize(path)
        self.moov_start = self.mdat_start = -1
        fragmented = False
        with open(path, "rb") as f:
            pos = 0
            while pos + 8 <= self.size:
                f.seek(pos)
                head = f.read(16)
                if len(head) < 8:
                    break
                size, kind = struct.unpack(">I4s", head[:8])
                head_len = 8
                if size == 1:
                    size = struct.unpack(">Q", head[8:16])[0]
                    head_len = 16
                elif size == 0:
                    size = self.size - pos
                if size < head_len:
                    break
                if kind == b"moov" and self.moov_start < 0:
                    self.moov_start, self.moov_len = pos, size
                elif kind == b"mdat" and self.mdat_start < 0:
                    self.mdat_start = pos
                elif kind == b"moof":
                    fragmented = True
                pos += size
        if fragmented:
            raise Unsupported("分片 MP4 暂不支持")
        if self.moov_start < 0 or self.moov_len > MAX_MOOV_BYTES:
            raise Unsupported("未找到可读取的封装索引")
        with open(path, "rb") as f:
            f.seek(self.moov_start)
            self.moov = f.read(self.moov_len)
        if len(self.moov) != self.moov_len:
            raise Unsupported("封装索引读取不完整")
        if any(k == b"cmov" for k, *_ in _boxes(self.moov, 8, len(self.moov))):
            raise Unsupported("压缩索引暂不支持")
        self.nodes = []
        _walk(self.moov, 8, len(self.moov), self.nodes)
        video = [n for n in self.nodes if n[0] == b"trak" and self._handler(n) == b"vide"]
        if len(video) != 1:
            raise Unsupported("视频轨数量不是 1")
        self.trak = video[0]
        self.sub = [n for n in self.nodes if self.trak[2] <= n[1] and n[3] <= self.trak[3]]
        stsd = self.one(b"stsd")
        if self.moov[stsd[2] + 12:stsd[2] + 16] not in (b"avc1", b"avc3"):
            raise Unsupported("仅支持 H.264 视频轨")
        self.ctts = self.one(b"ctts")
        self.timescale = self._u32(self.one(b"mdhd"), 12)
        self.parameter_nals = self._avcc(stsd)
        stts = self.one(b"stts")
        entries = _table(self.moov, stts)
        self.cadence_ok = _cadence_uniform(entries)
        dts, t = [], 0
        for count, delta in entries:
            dts += [t + k * delta for k in range(count)]
            t += count * delta
        self.dts = dts
        count = len(dts)
        stsz = self.one(b"stsz")
        fixed = self._u32(stsz, 4)
        self.sizes = [fixed] * count if fixed else list(
            struct.unpack(">%dI" % count, self.moov[stsz[2] + 12:stsz[2] + 12 + 4 * count]))
        stco = self.one(b"stco") or self.one(b"co64")
        stsc_box = self.one(b"stsc")
        stsc = [struct.unpack(">III", self.moov[stsc_box[2] + 8 + 12 * i:stsc_box[2] + 20 + 12 * i])
                for i in range(self._u32(stsc_box, 4))]
        width = 4 if stco[0] == b"stco" else 8
        fmt = ">I" if width == 4 else ">Q"
        offsets = [struct.unpack(fmt, self.moov[stco[2] + 8 + width * i:stco[2] + 8 + width * i + width])[0]
                   for i in range(self._u32(stco, 4))]
        self.sample_offsets, index = [], 0
        for i, (first, per, _desc) in enumerate(stsc):
            end = stsc[i + 1][0] - 1 if i + 1 < len(stsc) else len(offsets)
            for chunk in range(first - 1, end):
                if index >= count or chunk >= len(offsets):
                    break
                pos = offsets[chunk]
                for _ in range(per):
                    if index >= count:
                        break
                    self.sample_offsets.append(pos)
                    pos += self.sizes[index]
                    index += 1
        if len(self.sample_offsets) != count:
            raise Unsupported("样本索引不完整")

    def _avcc(self, stsd):
        """从 avcC 读取随封装携带的 SPS/PPS；码流内再出现时以码流内的为准。"""
        entry = stsd[2] + 8
        end = stsd[3]
        pos = self.moov.find(b"avcC", entry + 8, end)
        if pos < 0:
            return []
        pos, nals = pos + 4, []
        try:
            if self.moov[pos + 4] & 3 != 3 or self.moov[pos + 5] == 0:   # 仅支持 4 字节长度前缀
                return []
            pos += 5
            for count_at in (True, False):
                count = self.moov[pos] & 31
                pos += 1
                for _ in range(count):
                    length = struct.unpack(">H", self.moov[pos:pos + 2])[0]
                    nals.append(self.moov[pos + 2:pos + 2 + length])
                    pos += 2 + length
        except (struct.error, IndexError):
            return nals
        return nals

    def _handler(self, trak):
        for n in self.nodes:
            if n[0] == b"hdlr" and trak[2] <= n[1] and n[3] <= trak[3]:
                return self.moov[n[2] + 8:n[2] + 12]
        return b""

    def one(self, kind):
        for n in self.sub:
            if n[0] == kind:
                return n
        return None

    def _u32(self, box, at):
        return struct.unpack(">I", self.moov[box[2] + at:box[2] + at + 4])[0]


def quick(path: str) -> dict:
    """只读封装索引的快速判断。candidate 表示需要逐帧分析。"""
    try:
        info = _Mp4(path)
    except Unsupported as e:
        return {"status": "unsupported", "reason": str(e)}
    except (OSError, ValueError, struct.error, IndexError) as e:
        return {"status": "error", "reason": f"读取封装索引失败：{e}"}
    if info.ctts is not None and len({o for _c, o in _table(info.moov, info.ctts)}) > 1:
        return {"status": "ok", "reason": "播放时刻偏移表完整"}
    return {"status": "candidate", "reason": "缺少播放时刻偏移表，需要逐帧检查"}


def _slice_header(nal_type: int, payload: bytes, pps_map: dict, sps_map: dict):
    r = _Bits(_ep(payload[1:]))
    r.ue()
    slice_type = r.ue()
    pps = pps_map.get(r.ue())
    if pps is None:
        raise Unsupported("切片引用的图像参数集尚未出现")
    sps = sps_map.get(pps.sps_id)
    if sps is None:
        raise Unsupported("图像参数集引用的序列参数集尚未出现")
    r.u(sps.log2_max_frame_num)
    if nal_type == 5:
        r.ue()
    if sps.poc_type == 0:
        poc_lsb = r.u(sps.log2_max_poc_lsb)
        if pps.pic_order_present:
            r.se()
    else:
        poc_lsb = 0   # 没有 B 帧时用不到显示顺序；有 B 帧则在 analyze 中拒绝

    return slice_type, nal_type == 5, poc_lsb, sps.log2_max_poc_lsb


def _display_order(frames):
    """以 IDR 为界分段，段内按已展开回绕的显示顺序编号升序。"""
    order, segment, msb, prev_lsb, limit = [], [], 0, 0, 1
    for k, (_st, idr, lsb, bits) in enumerate(frames):
        if idr:
            order += _sorted_segment(segment)
            order.append(k)
            segment, msb, prev_lsb, limit = [], 0, 0, 1 << bits
            continue
        if lsb < prev_lsb and prev_lsb - lsb >= limit // 2:
            msb += limit
        elif lsb > prev_lsb and lsb - prev_lsb > limit // 2:
            msb -= limit
        prev_lsb = lsb
        segment.append((msb + lsb, k))
    order += _sorted_segment(segment)
    if sorted(order) != list(range(len(frames))):
        raise Unsupported("显示顺序推算不完整")
    return order


def _sorted_segment(segment):
    values = [p for p, _k in segment]
    if len(set(values)) != len(values):
        raise Unsupported("同一显示时刻出现多帧，无法确定播放顺序")
    return [k for _p, k in sorted(segment)]


def analyze(path: str) -> dict:
    """逐帧分析并生成修正方案。无法处理时抛 Unsupported。"""
    info = _Mp4(path)
    if not info.dts:
        raise Unsupported("视频轨没有帧")
    if not info.cadence_ok:
        raise Unsupported("帧间隔不均匀，无法无损推算播放时刻")
    if info.ctts is not None:
        return {"status": "ok", "reason": "原片已有播放时刻偏移表，无需修正"}
    sps_map, pps_map, frames = {}, {}, []
    for kind, nal in [(n[0] & 31, n) for n in info.parameter_nals if n]:
        if kind == 7:
            parsed = _Sps(nal)
            sps_map[parsed.sps_id] = parsed
        elif kind == 8:
            parsed = _Pps(nal)
            pps_map[parsed.pps_id] = parsed
    with open(path, "rb") as f:
        for off, size in zip(info.sample_offsets, info.sizes):
            found = False
            pos = 0
            while pos + 5 <= size:
                f.seek(off + pos)
                buf = f.read(min(size - pos, 64))
                if len(buf) < 5:
                    raise Unsupported("样本数据不完整")
                length = struct.unpack(">I", buf[:4])[0]
                if length == 0 or pos + 4 + length > size:
                    raise Unsupported("样本内的数据单元长度异常")
                kind = buf[4] & 31
                head = buf[4:pos + 4 + length]
                if kind in (1, 5):
                    if pos + 5 + length > len(buf):
                        f.seek(off + pos + 4)
                        head = f.read(min(length + 1, 128))
                    st, idr, lsb, bits = _slice_header(kind, head, pps_map, sps_map)
                    frames.append((st, idr, lsb, bits))
                    found = True
                    break
                if kind in (7, 8):
                    if pos + 4 + length > len(buf):
                        f.seek(off + pos + 4)
                        head = f.read(length + 1)
                    if kind == 7:
                        parsed = _Sps(head)
                        sps_map[parsed.sps_id] = parsed
                    else:
                        parsed = _Pps(head)
                        pps_map[parsed.pps_id] = parsed
                pos += 4 + length
            if not found:
                raise Unsupported("有样本不含图像切片")
    b_frames = sum(1 for st, *_ in frames if st % 5 == 1)
    if not b_frames:
        return {"status": "ok", "reason": "没有 B 帧，时间戳无需修正", "frames": len(frames), "b_frames": 0}
    if any(s.poc_type != 0 for s in sps_map.values()):
        raise Unsupported("仅支持显示顺序编号类型为 0 的 H.264")
    order = _display_order(frames)
    times = sorted(info.dts)
    cts = [0] * len(frames)
    for i, k in enumerate(order):
        cts[k] = times[i] - info.dts[k]
    shift = -min(cts)
    runs = []
    for c in (v + shift for v in cts):
        if runs and runs[-1][1] == c:
            runs[-1][0] += 1
        else:
            runs.append([1, c])
    return {"status": "fix", "reason": "已生成播放时间戳修正方案", "frames": len(frames), "b_frames": b_frames,
            "moov_start": info.moov_start, "moov_len": info.moov_len, "ctts": runs, "shift": shift,
            "delay_ms": round(shift / info.timescale * 1000, 1)}


def patched_moov(path: str, plan: dict) -> bytes:
    """在内存里生成修正后的封装索引；不写任何文件。"""
    info = _Mp4(path)
    if (info.moov_start, info.moov_len) != (plan["moov_start"], plan["moov_len"]):
        raise Unsupported("原片已变化，修正方案失效")
    if info.ctts is not None:
        raise Unsupported("原片已有播放时刻偏移表")
    if sum(c for c, _o in plan["ctts"]) != len(info.dts):
        raise Unsupported("修正方案与原片帧数不一致")
    ctts = struct.pack(">I4sII", 16 + 8 * len(plan["ctts"]), b"ctts", 0, len(plan["ctts"])) + b"".join(
        struct.pack(">II", c, o) for c, o in plan["ctts"])
    insertions = [(info.one(b"stts")[3], ctts)]
    elst = info.one(b"elst")
    if elst is None:
        insertions.append((info.one(b"tkhd")[3], _new_edts(info, plan["shift"])))
    total = sum(len(d) for _p, d in insertions)
    out = bytearray(info.moov)
    for pos, data in sorted(insertions, key=lambda x: x[0], reverse=True):
        out[pos:pos] = data
    for kind, o, a, z in info.nodes:
        grow = sum(len(d) for p, d in insertions if a <= p < z)
        if grow:
            if info.moov[o:o + 4] == b"\x00\x00\x00\x01":
                struct.pack_into(">Q", out, o + 8, z - o + grow)
            else:
                struct.pack_into(">I", out, o, z - o + grow)
    if info.moov[:4] == b"\x00\x00\x00\x01":
        struct.pack_into(">Q", out, 8, len(info.moov) + total)
    else:
        struct.pack_into(">I", out, 0, len(info.moov) + total)
    if 0 <= info.mdat_start and info.moov_start < info.mdat_start:
        # 索引在数据区之前：数据区整体后移，块偏移同步顺延。
        for kind, o, a, z in info.nodes:
            if kind not in (b"stco", b"co64"):
                continue
            base = o + sum(len(d) for q, d in insertions if q <= o)
            width = 4 if kind == b"stco" else 8
            fmt = ">I" if width == 4 else ">Q"
            for i in range(struct.unpack(">I", out[base + 12:base + 16])[0]):
                at = base + 16 + width * i
                struct.pack_into(fmt, out, at, struct.unpack(fmt, out[at:at + width])[0] + total)
    if elst is not None:
        base = elst[2] + sum(len(d) for p, d in insertions if p <= elst[2])
        version = info.moov[elst[2]]
        count = struct.unpack(">I", out[base + 4:base + 8])[0]
        at = base + 8
        for _ in range(count):
            if version == 0:
                media = struct.unpack(">i", out[at + 4:at + 8])[0]
                if media >= 0:
                    struct.pack_into(">i", out, at + 4, media + plan["shift"])
                    break
                at += 12
            else:
                media = struct.unpack(">q", out[at + 8:at + 16])[0]
                if media >= 0:
                    struct.pack_into(">q", out, at + 8, media + plan["shift"])
                    break
                at += 20
    return bytes(out)


def _new_edts(info, shift):
    mdhd = info.one(b"mdhd")
    if info.moov[mdhd[2]] == 0:
        duration = struct.unpack(">I", info.moov[mdhd[2] + 16:mdhd[2] + 20])[0]
    else:
        duration = struct.unpack(">Q", info.moov[mdhd[2] + 24:mdhd[2] + 32])[0]
    mvhd = next(n for n in info.nodes if n[0] == b"mvhd")
    movie_scale = struct.unpack(">I", info.moov[mvhd[2] + 12:mvhd[2] + 16])[0]
    segment = int(duration * movie_scale / info.timescale)
    return struct.pack(">I4s", 36, b"edts") + struct.pack(">I4sIIiHH", 28, b"elst", 0, 1, segment, shift, 1, 0)


def identity_key(path: str) -> str:
    st = os.stat(path)
    return hashlib.sha1(f"{os.path.realpath(path)}|{st.st_size}|{st.st_mtime_ns}".encode("utf-8")).hexdigest()


def _read(path, offset, length):
    with open(path, "rb") as f:
        f.seek(offset)
        return f.read(length)


def virtual_stream(path: str, moov: bytes, moov_start: int, moov_len: int, range_header: str = ""):
    """虚拟文件 = 原片，仅索引区换成内存修正版。返回 (状态码, 响应头, 数据块迭代器)。"""
    size = os.path.getsize(path) - moov_len + len(moov)
    start, end = 0, size - 1
    partial = bool(range_header)
    headers = {"Accept-Ranges": "bytes", "Cache-Control": "no-cache"}
    if partial:
        match = _RANGE.fullmatch(range_header.strip())
        if not match:
            return 416, {"Content-Range": f"bytes */{size}"}, []
        first, last = match.groups()
        if not first and not last:
            return 416, {"Content-Range": f"bytes */{size}"}, []
        if not first:
            suffix = int(last)
            if suffix <= 0:
                return 416, {"Content-Range": f"bytes */{size}"}, []
            start = max(0, size - suffix)
        else:
            start = int(first)
            if last:
                end = min(int(last), end)
        if start >= size or end < start:
            return 416, {"Content-Range": f"bytes */{size}"}, []
    length = max(0, end - start + 1)
    headers["Content-Length"] = str(length)
    if partial:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"

    def pieces():
        a, b = start, start + length
        head = min(b, moov_start) - a
        if head > 0:
            yield _read(path, a, head)
            a += head
        mid = min(b, moov_start + len(moov)) - max(a, moov_start)
        if mid > 0:
            yield moov[max(a, moov_start) - moov_start:max(a, moov_start) - moov_start + mid]
            a = max(a, moov_start) + mid
        tail_start = moov_start + len(moov)
        if b > tail_start:
            a = max(a, tail_start)
            if b > a:
                yield _read(path, a - len(moov) + moov_len, b - a)

    return (206 if partial else 200), headers, pieces()


def _public(plan: dict) -> dict:
    """给页面看的摘要；修正表本身留在缓存，不随每次状态查询传输。"""
    keys = ("status", "reason", "frames", "b_frames", "delay_ms")
    return {k: plan[k] for k in keys if k in plan} | {"fix": plan["status"] == "fix"}


class VideoTimestampRunner:
    """按需分析（每部片一次）与可选的整库后台补全。状态以服务端为准。"""

    def __init__(self, data_file_fn, on_result=None, on_scan_done=None):
        self._data_file = data_file_fn
        self._on_result, self._on_scan_done = on_result, on_scan_done   # 由应用层写操作日志
        self._lock = threading.RLock()
        self._jobs = {}
        self._memory = {}
        self._moov_cache = []
        self._scan = {"running": False, "done": 0, "total": 0, "fix": 0, "skipped": 0, "failed": 0, "stopped": False}
        self._scan_stop = threading.Event()

    def _cache_path(self, key):
        return self._data_file(os.path.join("video_timestamps", key + ".json"))

    def _load(self, path):
        key = identity_key(path)
        with self._lock:
            if key in self._memory:
                return key, self._memory[key]
        plan = None
        try:
            with open(self._cache_path(key), "r", encoding="utf-8") as f:
                plan = json.load(f)
            if not isinstance(plan, dict) or plan.get("v") != PLAN_VERSION:
                plan = None
        except (OSError, ValueError):
            plan = None
        with self._lock:
            self._memory[key] = plan
        return key, plan

    def _save(self, key, plan):
        with self._lock:
            self._memory[key] = plan
        target = self._cache_path(key)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        temp = target + ".tmp"
        with open(temp, "w", encoding="utf-8") as f:
            json.dump({"v": PLAN_VERSION, **plan}, f, ensure_ascii=False)
        os.replace(temp, target)

    def status(self, video) -> dict:
        path = str(video.get("path") or "")
        if not path or not os.path.isfile(path):
            return {"status": "missing", "reason": "视频文件不存在", "fix": False}
        with self._lock:
            if video.get("id") in self._jobs:
                return {"status": "analyzing", "reason": "正在逐帧检查播放时间戳", "fix": False}
        try:
            key, plan = self._load(path)
        except OSError:
            return {"status": "error", "reason": "无法读取视频文件信息", "fix": False}
        if plan is None:
            plan = quick(path)
            if plan["status"] == "candidate":
                return {**plan, "fix": False}
            self._save(key, plan)
        return _public(plan)

    def cancel_all(self):
        self.stop_scan()
        with self._lock:
            self._jobs.clear()

    def start(self, video) -> bool:
        path = str(video.get("path") or "")
        vid = video.get("id")
        if not path or not os.path.isfile(path):
            return False
        with self._lock:
            if vid in self._jobs:
                return False
            try:
                key, plan = self._load(path)
            except OSError:
                return False
            if plan is not None and plan["status"] != "candidate":
                return False
            self._jobs[vid] = path
        threading.Thread(target=self._run, args=(vid, path), daemon=True, name=f"video-ts-{vid}").start()
        return True

    def _run(self, vid, path):
        try:
            plan = self._analyze_and_save(path)
            if self._on_result:
                try:
                    self._on_result(vid, plan)
                except Exception:
                    pass
        finally:
            with self._lock:
                self._jobs.pop(vid, None)

    def _analyze_and_save(self, path):
        try:
            plan = analyze(path)
        except Unsupported as e:
            plan = {"status": "unsupported", "reason": str(e)}
        except (OSError, ValueError, struct.error, IndexError) as e:
            plan = {"status": "error", "reason": f"逐帧检查失败：{e}"}
        try:
            self._save(identity_key(path), plan)
        except OSError:
            pass
        return plan

    def patched(self, video):
        """已生成修正方案时返回 (修正后的索引, 原索引位置, 原索引长度)，否则 None。"""
        path = str(video.get("path") or "")
        if not path or not os.path.isfile(path):
            return None
        try:
            key, plan = self._load(path)
        except OSError:
            return None
        if not plan or plan.get("status") != "fix":
            return None
        cache_key = (key, plan["moov_len"])
        with self._lock:
            for stored, moov in self._moov_cache:
                if stored == cache_key:
                    return moov, plan["moov_start"], plan["moov_len"]
        try:
            moov = patched_moov(path, plan)
        except (Unsupported, OSError, ValueError, struct.error, IndexError):
            return None
        with self._lock:
            self._moov_cache.insert(0, (cache_key, moov))
            del self._moov_cache[4:]
        return moov, plan["moov_start"], plan["moov_len"]

    def start_scan(self, videos) -> bool:
        with self._lock:
            if self._scan["running"]:
                return False
            self._scan.update({"running": True, "done": 0, "total": len(videos), "fix": 0, "skipped": 0,
                               "failed": 0, "stopped": False})
            self._scan_stop.clear()
            threading.Thread(target=self._scan_loop, args=(list(videos),), daemon=True, name="video-ts-scan").start()
        return True

    def _scan_loop(self, videos):
        try:
            for _vid, path in videos:
                if self._scan_stop.is_set():
                    with self._lock:
                        self._scan["stopped"] = True
                    break
                outcome = "skipped"
                try:
                    if os.path.isfile(path):
                        key, plan = self._load(path)
                        if plan is not None and plan["status"] != "candidate":
                            outcome = "skipped"      # 之前已检查过，不重复逐帧读取
                        else:
                            plan = quick(path) if plan is None else plan
                            if plan["status"] == "candidate":
                                plan = self._analyze_and_save(path)
                            else:
                                self._save(key, plan)
                            outcome = ("fix" if plan["status"] == "fix"
                                       else "failed" if plan["status"] in ("error", "unsupported") else "skipped")
                except OSError:
                    outcome = "failed"
                with self._lock:
                    self._scan["done"] += 1
                    self._scan[outcome] += 1
        finally:
            with self._lock:
                self._scan["running"] = False
                final = dict(self._scan)
            if self._on_scan_done:
                try:
                    self._on_scan_done(final)
                except Exception:
                    pass

    def scan_status(self):
        with self._lock:
            return dict(self._scan)

    def stop_scan(self):
        self._scan_stop.set()
