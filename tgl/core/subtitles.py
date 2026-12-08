"""只读发现同目录外挂字幕；网页仅支持 VTT 与内存转换的 SRT。"""
from __future__ import annotations

import os
from pathlib import Path

SUBTITLE_EXTENSIONS = {".srt", ".ass", ".ssa", ".vtt"}
WEB_EXTENSIONS = {".srt", ".vtt"}


def discover_subtitles(video_path: str) -> list[dict]:
    """仅发现视频同目录的同名/带语言后缀字幕，拒绝目录外链接。"""
    source = Path(video_path)
    try:
        directory = source.parent.resolve()
        if not source.is_file() or not directory.is_dir():
            return []
    except OSError:
        return []
    prefixes = {source.stem.casefold(), source.name.casefold()}
    found = []
    try:
        children = list(directory.iterdir())
    except OSError:
        return []
    for child in children:
        suffix = child.suffix.casefold()
        name = child.name.casefold()
        if suffix not in SUBTITLE_EXTENSIONS:
            continue
        matched = any(name == prefix + suffix or any(
            name.startswith(prefix + separator) and name.endswith(suffix)
            for separator in (".", " ", "_", "-")) for prefix in prefixes)
        if not matched:
            continue
        try:
            # 即使目录项是链接，也只能落在当前视频目录，不能借字幕路由越界。
            if not child.is_file() or child.resolve().parent != directory:
                continue
            size = child.stat().st_size
        except OSError:
            continue
        found.append({"path": str(child), "name": child.name,
                      "format": suffix[1:], "size": size,
                      "web_supported": suffix in WEB_EXTENSIONS})
    return sorted(found, key=lambda item: (item["name"].casefold(), item["path"]))


def resolve_subtitle(video_path: str, selected_path: str) -> dict | None:
    selected = os.path.normcase(os.path.normpath(str(selected_path or "")))
    for item in discover_subtitles(video_path):
        if os.path.normcase(os.path.normpath(item["path"])) == selected:
            return item
    return None


def srt_to_vtt(raw: bytes) -> str:
    """SRT 只转时间戳与容器，不声称支持 ASS/SSA 的样式或特效。"""
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("SRT 超过网页转换的 4MB 上限，请改用 mpv")
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        text = raw.decode("utf-16")
    elif raw.startswith(b"\xef\xbb\xbf"):
        text = raw.decode("utf-8-sig")
    else:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("gb18030", errors="replace")
    lines = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if "-->" in line:
            line = line.replace(",", ".")
        lines.append(line)
    return "WEBVTT\n\n" + "\n".join(lines).lstrip("\ufeff")
