"""视频在线查询规范化与同系列复用边界；不按目录粗绑整批。"""
from __future__ import annotations

import json
import os
import re
import unicodedata

SERIES_PROVIDERS = {"tmdb_tv", "tv_maze", "anilist"}
EPISODE_ONLY = re.compile(r"^(?:s\d{1,3}e\d{1,5}(?:e\d{1,5})?|e\d{1,5}|第\s*\d{1,5}\s*集)$", re.I)
EPISODE_MARKERS = re.compile(r"(?:\bs\d{1,3}e\d{1,5}(?:e\d{1,5})?\b|\b\d{1,2}x\d{1,5}\b|第\s*\d{1,5}\s*集)", re.I)
QUALITY = re.compile(r"^(?:\d{3,4}p|4k|8k|uhd|fhd|hd|sd|blu[- ]?ray|bdrip|web[- ]?dl|webrip|hdtv|x26[45]|hevc|av1|aac|dts|hdr10\+?|dv|remux|proper|repack|multi|dual audio|eng|chs|cht|jp|jpn|subbed|dubbed)$", re.I)
TECH_PHRASES = re.compile(r"\b(?:web[- ]?dl|blu[- ]?ray|dual audio)\b", re.I)


def normalize_media_title(value: str, provider: str = "", parent: str = "") -> str:
    """清理文件名中的分集/技术标记；保留作品名与电影年份，不猜目录归属。"""
    name = unicodedata.normalize("NFKC", os.path.basename(str(value or "").strip()))
    name = re.sub(r"\.[A-Za-z][A-Za-z0-9]{1,4}$", "", name).strip()
    if EPISODE_ONLY.fullmatch(name) and parent:
        name = os.path.basename(parent)
    if provider in {"javbus", "javdb", "auto_jav"}:
        from .video_scrapers import extract_unique_jav_code
        code = extract_unique_jav_code(name)
        if code:
            return code
    name = EPISODE_MARKERS.sub(" ", name)
    name = TECH_PHRASES.sub(" ", name)
    # 括号内必须是捕获组；(?:...) 没有 group(1)，标题一带括号整次刮削就崩溃。
    name = re.sub(r"[\[({]([^\])}]+)[\])}]", lambda m: " " if QUALITY.fullmatch(m.group(1).strip()) else m.group(0), name)
    tokens = [token for token in re.split(r"[\s._\-–—]+", name) if token and not QUALITY.fullmatch(token)]
    return " ".join(tokens).strip()


def series_key(video: dict, provider: str) -> str:
    """系列复用键：明确系列优先，否则使用清理后的作品名；没有键就禁止复用。"""
    if provider not in SERIES_PROVIDERS:
        return ""
    title = str(video.get("series_title_effective") or "").strip()
    if not title:
        title = normalize_media_title(video.get("title_scan") or video.get("title") or "", provider,
                                      os.path.dirname(video.get("path") or ""))
    return re.sub(r"[^0-9a-z\u0080-\uffff]+", "", unicodedata.normalize("NFKC", title).casefold())


def reusable_metadata(video: dict, provider: str) -> dict | None:
    if video.get("scrape_provider") != provider or not video.get("scrape_id"):
        return None
    try:
        meta = json.loads(video.get("scrape_json") or "{}")
    except (TypeError, ValueError):
        return None
    if not isinstance(meta, dict) or not meta.get("id") or not meta.get("title"):
        return None
    meta = dict(meta)
    meta.setdefault("provider", provider)
    return meta
