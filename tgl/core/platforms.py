"""多平台单一来源：显示顺序、元数据读取与主显示平台选择。"""
from __future__ import annotations

import json

PLATFORM_ORDER = ("dlsite", "steam", "fanza", "vndb")
PLATFORM_LABELS = {"dlsite": "DLsite", "steam": "Steam", "fanza": "FANZA", "vndb": "VNDB"}


def _dict_value(raw) -> dict:
    if isinstance(raw, dict):
        return dict(raw)
    try:
        value = json.loads(raw or "{}")
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}


def platform_manual_overrides(game: dict, platform: str) -> dict:
    """统一平台手写覆盖层：{platform: {field: value}}，坏数据按空处理。"""
    all_manual = _dict_value(game.get("platform_meta_manual") or {})
    values = all_manual.get(platform) or {}
    return dict(values) if isinstance(values, dict) else {}


def platform_meta(game: dict, platform: str) -> dict:
    """有效平台元数据 = 原始抓取/手动表单 + 统一手写覆盖层（手写优先）。"""
    raw = _dict_value(game.get(f"{platform}_meta") or {})
    raw.update(platform_manual_overrides(game, platform))
    return raw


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
