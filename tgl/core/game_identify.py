"""无番号游戏的标题/社团候选识别；只生成候选，不写数据库。"""
from __future__ import annotations

import difflib
import html
import re
import unicodedata
from urllib.parse import quote

import requests


def normalize_text(value: str) -> str:
    value = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return "".join(ch for ch in value if ch.isalnum())


def text_similarity(query: str, candidates: list[str]) -> float:
    q = normalize_text(query)
    if not q:
        return 0.0
    scores = []
    for candidate in candidates:
        c = normalize_text(candidate)
        if not c:
            continue
        if q == c:
            scores.append(1.0)
        elif q in c or c in q:
            scores.append(round(min(len(q), len(c)) / max(len(q), len(c)) * 0.12 + 0.86, 3))
        else:
            scores.append(round(difflib.SequenceMatcher(None, q, c).ratio(), 3))
    return max(scores, default=0.0)


def score_candidate(title: str, circle: str, titles: list[str], circles: list[str]) -> dict:
    title_score = text_similarity(title, titles)
    circle_score = text_similarity(circle, circles) if circle else None
    if circle and circles:
        total = title_score * 0.78 + (circle_score or 0) * 0.22
    else:
        total = title_score
    reasons = []
    if title_score >= 0.99:
        reasons.append("标题或多语言标题精确匹配")
    elif title_score >= 0.86:
        reasons.append("标题高度相近")
    else:
        reasons.append("标题相似度较低，需人工核对")
    if circle:
        if circle_score is not None and circle_score >= 0.99:
            reasons.append("社团/开发商精确匹配")
        elif circles:
            reasons.append("社团/开发商需核对")
        else:
            reasons.append("候选未提供社团/开发商")
    return {"confidence": round(total, 3), "title_confidence": round(title_score, 3),
            "circle_confidence": round(circle_score, 3) if circle_score is not None else None,
            "match_reason": "；".join(reasons)}


def _plain(fragment: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", fragment)).strip()


def parse_dlsite_search(raw: str) -> list[dict]:
    """解析现行 DLsite 搜索结果卡片，不依赖前端执行或伪造空结果。"""
    candidates = []
    seen = set()
    for block in re.findall(
            r'<li\s+data-component="search-result-item"(.*?)</li>', raw, re.S):
        code_match = re.search(r'data-list_item_product_id="([A-Z]+\d+)"', block)
        link = re.search(
            r'data-component="search-result-title-link"\s+href="([^"]+)"\s+title="([^"]*)"', block)
        if not code_match or not link:
            continue
        code = code_match.group(1)
        if code in seen:
            continue
        seen.add(code)
        maker = re.search(r'<dd class="maker_name">(.*?)</dd>', block, re.S)
        maker_text = _plain(maker.group(1)) if maker else ""
        # 社团后可能跟作者，用分隔符截断；链接中的第一作者不是社团。
        circle = re.split(r"\s*/\s*", maker_text, maxsplit=1)[0].strip()
        candidates.append({"platform": "dlsite", "code": code,
                           "title": html.unescape(link.group(2)),
                           "url": html.unescape(link.group(1)),
                           "circle": circle, "developers": [circle] if circle else []})
    return candidates


def search_dlsite(title: str, fetcher, limit: int = 8) -> list[dict]:
    url = "https://www.dlsite.com/maniax/fsr/=/keyword/" + quote(title)
    fetcher._throttle()
    response = fetcher.session.get(url, headers=fetcher.headers,
                                   proxies=fetcher.proxies, timeout=25)
    response.raise_for_status()
    response.encoding = "utf-8"
    return parse_dlsite_search(response.text)[:limit]


def parse_steam_search(raw: str) -> list[dict]:
    candidates = []
    seen = set()
    for match in re.finditer(r'data-ds-appid="(\d+)"[^>]*>(.*?)</a>', raw, re.S):
        appid, block = match.group(1), match.group(2)
        title = re.search(r'<span class="title">(.*?)</span>', block, re.S)
        if not title or appid in seen:
            continue
        seen.add(appid)
        candidates.append({"platform": "steam", "appid": appid,
                           "title": _plain(title.group(1)), "developers": [],
                           "url": f"https://store.steampowered.com/app/{appid}/"})
    return candidates


def search_steam(title: str, proxy: str = "", limit: int = 8) -> list[dict]:
    proxies = {"http": proxy, "https": proxy} if proxy else None
    response = requests.get("https://store.steampowered.com/search/",
                            params={"term": title, "l": "schinese"}, proxies=proxies,
                            headers={"User-Agent": "Mozilla/5.0 (compatible; TGL/0.4)"},
                            timeout=25)
    response.raise_for_status()
    return parse_steam_search(response.text)[:limit]
