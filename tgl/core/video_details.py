"""视频独立信息页：只使用已入库的明确资料，不联网、不猜测匹配。"""
from __future__ import annotations

import json
import math
from fractions import Fraction
from urllib.parse import urlsplit


def scrape_metadata(video: dict) -> dict:
    try:
        data = json.loads(video.get("scrape_json") or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _text(value) -> str:
    return " ".join(str(value or "").split()).strip()


def metadata_people(meta: dict) -> list[dict]:
    people = []
    seen = set()
    credits = meta.get("credits") or []
    if not isinstance(credits, list):
        return people
    for credit in credits[:50]:
        if isinstance(credit, str):
            name, role, job = _text(credit), "", ""
        elif isinstance(credit, dict):
            name, role, job = _text(credit.get("name")), _text(credit.get("role") or credit.get("character")), _text(credit.get("job"))
        else:
            continue
        thumb = _text(credit.get("thumb_url")) if isinstance(credit, dict) else ""
        if urlsplit(thumb).scheme != "https" or not urlsplit(thumb).hostname:
            thumb = ""
        key = (name.casefold(), role.casefold(), job.casefold())
        if name and key not in seen:
            seen.add(key)
            people.append({"name": name, "role": role, "job": job, "thumb_url": thumb})
    return people


def metadata_genres(meta: dict) -> list[str]:
    genres = meta.get("genres") or []
    if not isinstance(genres, list):
        return []
    return list(dict.fromkeys(name for item in genres[:30] if (name := _text(item))))


def metadata_source_url(meta: dict) -> str:
    value = str(meta.get("source_url") or "").strip()
    return value if urlsplit(value).scheme == "https" and urlsplit(value).hostname else ""


def _bitrate(value) -> str:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return ""
    if number <= 0:
        return ""
    if number >= 1_000_000:
        return f"{number / 1_000_000:.2f} Mbps"
    if number >= 1000:
        return f"{number / 1000:.0f} Kbps"
    return f"{number} bps"


def _frame_rate(value) -> str:
    try:
        rate = float(Fraction(str(value or "0")))
    except (ValueError, ZeroDivisionError):
        return ""
    return f"{rate:.2f} fps" if rate > 0 else ""


def _facts(items):
    return [(label, value) for label, value in items if str(value or "").strip()]


def media_details(video: dict) -> dict:
    """读取已存 FFprobe 原始字段；旧记录没有扩展字段时明确标待重探，不猜值。"""
    try:
        raw = json.loads(video.get("metadata_json") or "{}")
    except (TypeError, ValueError):
        raw = {}
    streams = raw.get("streams") if isinstance(raw, dict) else []
    if not isinstance(streams, list):
        streams = []
    vs = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"), {})
    au = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"), {})
    width = int(vs.get("width") or video.get("width") or 0)
    height = int(vs.get("height") or video.get("height") or 0)
    divisor = math.gcd(width, height) if width and height else 0
    aspect = str(vs.get("display_aspect_ratio") or "").strip()
    if not aspect or aspect == "0:1":
        aspect = f"{width // divisor}:{height // divisor}" if divisor else ""
    pix_fmt = str(vs.get("pix_fmt") or "")
    bit_depth = str(vs.get("bits_per_raw_sample") or "")
    if not bit_depth and "10" in pix_fmt:
        bit_depth = "10"
    elif not bit_depth and pix_fmt:
        bit_depth = "8"
    channels = int(au.get("channels") or 0)
    channel_text = str(au.get("channel_layout") or "").strip() or (f"{channels} 声道" if channels else "")
    language = str((au.get("tags") or {}).get("language") or "").strip()
    video_facts = _facts([
        ("编码", vs.get("codec_name") or video.get("video_codec")),
        ("分辨率", f"{width} × {height}" if width and height else ""),
        ("宽高比", aspect),
        ("帧率", _frame_rate(vs.get("avg_frame_rate") or vs.get("r_frame_rate"))),
        ("视频比特率", _bitrate(vs.get("bit_rate"))),
        ("色彩空间", vs.get("color_space")),
        ("色彩范围", vs.get("color_range")),
        ("位深", f"{bit_depth} bit" if bit_depth else ""),
        ("像素格式", pix_fmt),
        ("Profile / Level", f"{vs.get('profile') or ''} / {vs.get('level') or ''}" if vs.get("profile") else ""),
    ])
    audio_facts = _facts([
        ("语言", language),
        ("编码器", au.get("codec_name") or video.get("audio_codec")),
        ("声道", channel_text),
        ("音频比特率", _bitrate(au.get("bit_rate"))),
        ("采样率", f"{au.get('sample_rate')} Hz" if au.get("sample_rate") else ""),
    ])
    fmt = raw.get("format") if isinstance(raw, dict) else {}
    if not isinstance(fmt, dict):
        fmt = {}
    return {
        "video": video_facts, "audio": audio_facts,
        "video_badges": _facts([("视频", vs.get("codec_name") or video.get("video_codec")),
                                ("规格", f"{height}p" if height else "")]),
        "audio_badges": _facts([("音频", au.get("codec_name") or video.get("audio_codec")),
                                ("声道", channel_text)]),
        "container": str(fmt.get("format_long_name") or fmt.get("format_name") or ""),
        "container_bitrate": _bitrate(fmt.get("bit_rate")),
        "has_extended": bool(streams),
    }


def _tokens(meta: dict) -> tuple[set[str], set[str]]:
    people = {p["name"].casefold() for p in metadata_people(meta) if p.get("job") != "Director"}
    director = _text(meta.get("director")).casefold()
    if director:
        people.add(director)
    return {g.casefold() for g in metadata_genres(meta)}, people


def similar_videos(video: dict, candidates: list[dict], limit: int = 12) -> list[dict]:
    """确定性推荐：同系列 > 同工作室 > 导演/演员 > 类型；不做标题模糊猜测。"""
    source_meta = scrape_metadata(video)
    source_genres, source_people = _tokens(source_meta)
    source_series = _text(video.get("series_title_effective")).casefold()
    source_studio = _text(source_meta.get("studio")).casefold()
    source_director = _text(source_meta.get("director")).casefold()
    ranked = []
    for candidate in candidates:
        if candidate.get("id") == video.get("id") or candidate.get("status") != "active":
            continue
        meta = scrape_metadata(candidate)
        genres, people = _tokens(meta)
        series = _text(candidate.get("series_title_effective")).casefold()
        studio = _text(meta.get("studio")).casefold()
        director = _text(meta.get("director")).casefold()
        reasons, score = [], 0
        if source_series and series == source_series:
            score += 100
            reasons.append("同系列")
        if source_studio and studio == source_studio:
            score += 30
            reasons.append("同工作室")
        if source_director and director == source_director:
            score += 25
            reasons.append("同导演")
        shared_people = source_people & people
        if shared_people:
            score += min(20, len(shared_people) * 5)
            reasons.append("同演员/创作者")
        shared_genres = source_genres & genres
        if shared_genres:
            score += min(20, len(shared_genres) * 5)
            reasons.append("同类型")
        if not score:
            continue
        ranked.append((score, _text(candidate.get("title")).casefold(), int(candidate["id"]), candidate, " · ".join(reasons)))
    ranked.sort(key=lambda row: (-row[0], row[1], row[2]))
    return [{**row[3], "similar_reason": row[4]} for row in ranked[:max(0, min(int(limit), 24))]]
