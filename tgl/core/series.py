"""明确的系列/分集识别；不从任意数字或相似标题猜测剧集关系。"""
from __future__ import annotations

import re

EPISODE_PATTERN = re.compile(r"(?<![A-Za-z0-9])S(\d{1,3})E(\d{1,5})(?!\d)", re.I)


def normalize_episode_number(value, *, season=False) -> str:
    text = str(value if value is not None else "").strip()
    if not text:
        return ""
    if not re.fullmatch(r"\d{1,5}", text):
        raise ValueError("季/集必须是非负整数")
    number = int(text)
    limit = 999 if season else 99999
    if number > limit:
        raise ValueError("季/集数值超出合理范围")
    return str(number)


def parse_episode_title(text: str) -> dict:
    """仅接受显式 SxxEyy；返回标准化字符串，未知为空。"""
    text = re.sub(r"\.[A-Za-z0-9]{2,5}$", "", str(text or "").strip())
    matches = list(EPISODE_PATTERN.finditer(text))
    if len(matches) != 1:
        return {"series_title": "", "season": "", "episode": ""}
    match = matches[0]
    try:
        season = normalize_episode_number(match.group(1), season=True)
        episode = normalize_episode_number(match.group(2))
    except ValueError:
        return {"series_title": "", "season": "", "episode": ""}
    prefix = re.sub(r"[\s._\-–—\[\]（）()]+$", "", text[:match.start()]).strip()
    return {"series_title": prefix[:200], "season": season, "episode": episode}
