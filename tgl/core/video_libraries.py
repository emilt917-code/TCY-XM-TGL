"""可配置视频媒体库：根目录只提供初始归属，移动只改数据库映射。"""
from __future__ import annotations

import json
import os

DEFAULT_VIDEO_LIBRARIES = (
    (1, "JAV", "auto_jav", "title"),
    (2, "电影", "tmdb_movie", "year"),
    (3, "剧集", "tmdb_tv", "episode"),
    (4, "动画", "anilist", "episode"),
    (5, "其他", "", "title"),
)
LIBRARY_SORTS = {"title", "episode", "duration", "size", "recent", "rating", "scrape_rating", "year", "studio", "scraped_at"}


def normalize_roots(value) -> list[str]:
    if isinstance(value, str):
        value = value.replace("\r", "\n").split("\n")
    if not isinstance(value, list) or len(value) > 20:
        raise ValueError("分区根目录需为最多20行的绝对路径列表")
    result = []
    for item in value:
        raw = str(item or "").strip()
        if not raw:
            continue
        root = os.path.normpath(raw)
        if not os.path.isabs(root) or root == os.path.abspath(os.sep):
            raise ValueError("分区根目录必须是非系统根目录的绝对路径")
        key = os.path.normcase(os.path.realpath(root))
        if key not in {os.path.normcase(os.path.realpath(x)) for x in result}:
            result.append(root)
    return result


def normalize_library(data: dict) -> dict:
    name = " ".join(str(data.get("name") or "").split()).strip()
    if not name or len(name) > 60:
        raise ValueError("分区名称需为1–60个字符")
    sort = str(data.get("default_sort") or "title")
    if sort not in LIBRARY_SORTS:
        raise ValueError("分区默认排序无效")
    return {"name": name, "roots": normalize_roots(data.get("roots") or []),
            "default_provider": str(data.get("default_provider") or ""), "default_sort": sort}


def library_for_path(path: str, mapping: dict[str, int]) -> int:
    """最长根路径优先；根不存在于 mapping 时返回未分区0。"""
    real = os.path.normcase(os.path.realpath(path))
    matches = []
    for root, library_id in mapping.items():
        base = os.path.normcase(os.path.realpath(root)).rstrip(os.sep) + os.sep
        if real.startswith(base):
            matches.append((len(base), int(library_id)))
    return max(matches)[1] if matches else 0


def roots_payload(libraries: list[dict]) -> dict[str, int]:
    result = {}
    for library in libraries:
        roots = library.get("roots")
        if roots is None:
            try:
                roots = json.loads(library.get("roots_json") or "[]")
            except ValueError:
                roots = []
        for root in roots:
            result[root] = int(library["id"])
    return result
