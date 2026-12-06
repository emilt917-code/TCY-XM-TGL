"""多平台单一来源：显示顺序、元数据读取与主显示平台选择。"""
from __future__ import annotations

import json

PLATFORM_ORDER = ("dlsite", "steam", "fanza", "vndb")
PLATFORM_LABELS = {"dlsite": "DLsite", "steam": "Steam", "fanza": "FANZA", "vndb": "VNDB"}


def platform_meta(game: dict, platform: str) -> dict:
    """数据库原始 JSON 与已解析字典都接受；坏数据按空元数据处理。"""
    raw = game.get(f"{platform}_meta") or {}
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw)
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}


def available_platforms(game: dict) -> list[str]:
    """有平台码或元数据的平台可展示；兼容只有旧 platform 标记的记录。"""
    codes = game.get("codes") or {}
    if not isinstance(codes, dict):
        codes = {}
    out = []
    for platform in PLATFORM_ORDER:
        code_key = "pro" if platform == "fanza" else platform
        legacy_auto = (not game.get("platform_manual")
                       and game.get("platform") == platform)
        if codes.get(code_key) or platform_meta(game, platform) or legacy_auto:
            out.append(platform)
    return out


def preferred_platform(game: dict) -> str:
    """自动主显示平台：DLsite > Steam > FANZA > VNDB，无平台则空串。"""
    available = available_platforms(game)
    return available[0] if available else ""


def selected_platform(game: dict) -> str:
    """手动选择优先且必须仍可用，否则回退自动优先级。"""
    available = available_platforms(game)
    current = game.get("platform") or ""
    if game.get("platform_manual") and current in available:
        return current
    return preferred_platform(game)
