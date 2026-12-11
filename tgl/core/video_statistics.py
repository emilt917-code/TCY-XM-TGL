"""视频库统计：只汇总 active 记录；missing/deleted 不混进在库指标。"""
from __future__ import annotations

from collections import Counter


def _resolution(video: dict) -> str:
    width, height = int(video.get("width") or 0), int(video.get("height") or 0)
    if height >= 2000 or width >= 3400:
        return "4K"
    if 1400 <= height < 2000 or 2400 <= width < 3400:
        return "1440p"
    if 1000 <= height < 1400 or 1700 <= width < 2400:
        return "1080p"
    if 700 <= height < 1000 or 1200 <= width < 1700:
        return "720p"
    if height > 0 or width > 0:
        return "标清"
    return "未知"


def _watch_status(video: dict) -> str:
    duration, seconds = float(video.get("duration_seconds") or 0), float(video.get("play_seconds") or 0)
    if video.get("watch_status") == "watched" or (duration > 0 and seconds >= duration * .9):
        return "已看完"
    return "在看" if seconds > 0 else "未看"


def build_video_statistics(videos: list[dict], bookmarks: list[dict]) -> dict:
    active = [video for video in videos if video.get("status") == "active"]
    active_ids = {int(video["id"]) for video in active}
    total_plays = sum(int(video.get("play_count") or 0) for video in active)
    played = [video for video in active if int(video.get("play_count") or 0) > 0 or float(video.get("play_seconds") or 0) > 0]
    ratings = Counter(int(video.get("rating") or 0) for video in active)
    return {
        "total": len(active),
        "total_bytes": sum(int(video.get("size_bytes") or 0) for video in active),
        "total_duration": sum(float(video.get("duration_seconds") or 0) for video in active),
        "favorites": sum(bool(video.get("favorite")) for video in active),
        "rated": sum(int(video.get("rating") or 0) > 0 for video in active),
        "ratings": ratings,
        "total_plays": total_plays,
        "played_count": len(played),
        "watch": Counter(_watch_status(video) for video in active),
        "resolutions": Counter(_resolution(video) for video in active),
        "codecs": Counter((video.get("video_codec") or "未知").lower() for video in active),
        "libraries": Counter((video.get("library_name") or "未分区") for video in active),
        "bookmarks": sum(int(bookmark["video_id"]) in active_ids for bookmark in bookmarks),
        "scraped": sum(bool(video.get("scrape_provider")) for video in active),
        "top_played": sorted(played, key=lambda video: (-float(video.get("play_seconds") or 0), -int(video.get("play_count") or 0), video["title"]))[:5],
        "recent": sorted((video for video in played if video.get("last_played")), key=lambda video: video["last_played"], reverse=True)[:5],
    }
