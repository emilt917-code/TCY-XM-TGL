"""本地 NFO 只读导入与工具目录导出；XML 禁止 DTD，路径限定视频同目录。"""
from __future__ import annotations

from pathlib import Path
import re
import xml.etree.ElementTree as ET

MAX_NFO_BYTES = 1024 * 1024


def discover_nfo(video_path: str) -> dict | None:
    source = Path(video_path)
    try:
        directory = source.parent.resolve()
        if not source.is_file():
            return None
    except OSError:
        return None
    for candidate in (source.with_suffix(".nfo"), Path(str(source) + ".nfo")):
        try:
            if not candidate.is_file() or candidate.resolve().parent != directory:
                continue
            size = candidate.stat().st_size
        except OSError:
            continue
        return {"path": str(candidate), "name": candidate.name, "size": size}
    return None


def _text(root, name):
    node = root.find(name)
    return (node.text or "").strip() if node is not None and node.text else ""


def parse_nfo(path: str) -> dict:
    file = Path(path)
    if file.stat().st_size > MAX_NFO_BYTES:
        raise ValueError("NFO 超过 1MB 上限")
    raw = file.read_bytes()
    if re.search(br"<!DOCTYPE|<!ENTITY", raw, re.I):
        raise ValueError("NFO 不允许 DTD/ENTITY")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        raise ValueError(f"NFO XML 解析失败：{e}") from e
    if root.tag not in {"movie", "tvshow", "episodedetails", "musicvideo"}:
        raise ValueError("NFO 根元素不是支持的影视类型")
    title = _text(root, "title") or _text(root, "originaltitle")
    if not title:
        raise ValueError("NFO 缺少标题")
    date = _text(root, "premiered") or _text(root, "releasedate") or _text(root, "aired")
    year = _text(root, "year") or (date[:4] if re.match(r"\d{4}", date) else "")
    provider_ids = {}
    for node in root.findall("uniqueid"):
        kind = (node.get("type") or "").strip().lower()
        value = (node.text or "").strip()
        if kind in {"tmdb", "imdb", "tvdb", "anilist"} and value:
            provider_ids[kind] = value
    actors = [{"name": (actor.findtext("name") or "").strip(),
               "role": (actor.findtext("role") or "").strip(),
               "thumb_url": (actor.findtext("thumb") or "").strip()}
              for actor in root.findall("actor") if (actor.findtext("name") or "").strip()]
    return {
        "provider": "nfo", "id": file.name, "title": title,
        "original_title": _text(root, "originaltitle"),
        "series_title": _text(root, "showtitle"),
        "season": _text(root, "season") if _text(root, "season").isdigit() else "",
        "episode": _text(root, "episode") if _text(root, "episode").isdigit() else "",
        "year": year, "release_date": date,
        "overview": _text(root, "plot") or _text(root, "outline"),
        "studio": _text(root, "studio"),
        "genres": [(node.text or "").strip() for node in root.findall("genre") if (node.text or "").strip()],
        "director": _text(root, "director"), "credits": actors,
        "kind": root.tag, "poster_url": "", "source_url": "",
        "provider_ids": provider_ids, "source_path": str(file),
    }


def build_nfo(meta: dict) -> bytes:
    root = ET.Element(str(meta.get("kind") or "movie") if meta.get("kind") in {"movie", "tvshow", "episodedetails", "musicvideo"} else "movie")
    for tag, key in (("title", "title"), ("originaltitle", "original_title"),
                     ("showtitle", "series_title"), ("season", "season"), ("episode", "episode"),
                     ("year", "year"), ("premiered", "release_date"),
                     ("plot", "overview"), ("studio", "studio"), ("director", "director")):
        value = str(meta.get(key) or "").strip()
        if value:
            ET.SubElement(root, tag).text = value
    for genre in meta.get("genres") or []:
        if str(genre).strip():
            ET.SubElement(root, "genre").text = str(genre).strip()
    for actor in meta.get("credits") or []:
        if not isinstance(actor, dict) or not str(actor.get("name") or "").strip():
            continue
        node = ET.SubElement(root, "actor")
        ET.SubElement(node, "name").text = str(actor["name"]).strip()
        if actor.get("role"):
            ET.SubElement(node, "role").text = str(actor["role"]).strip()
        if actor.get("thumb_url"):
            ET.SubElement(node, "thumb").text = str(actor["thumb_url"]).strip()
    for kind, value in (meta.get("provider_ids") or {}).items():
        if kind in {"tmdb", "imdb", "tvdb", "anilist"} and str(value).strip():
            ET.SubElement(root, "uniqueid", {"type": kind}).text = str(value).strip()
    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)
