"""视频独立信息页：只使用已入库的明确资料，不联网、不猜测匹配。"""
from __future__ import annotations

import json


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
        key = (name.casefold(), role.casefold(), job.casefold())
        if name and key not in seen:
            seen.add(key)
            people.append({"name": name, "role": role, "job": job})
    return people


def metadata_genres(meta: dict) -> list[str]:
    genres = meta.get("genres") or []
    if not isinstance(genres, list):
        return []
    return list(dict.fromkeys(name for item in genres[:30] if (name := _text(item))))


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
