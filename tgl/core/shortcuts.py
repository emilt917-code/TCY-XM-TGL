"""视频/未来图片播放器共享的快捷键单一注册表。"""
from __future__ import annotations

import re

SHORTCUT_ACTIONS = {
    "play_pause": "播放 / 暂停",
    "seek_back": "后退（短档）",
    "seek_forward": "前进（短档）",
    "seek_back_medium": "后退（中档）",
    "seek_forward_medium": "前进（中档）",
    "seek_back_long": "后退（长档）",
    "seek_forward_long": "前进（长档）",
    "back_to_library": "返回当前媒体墙",
    "fullscreen": "全屏切换",
    "mute": "静音 / 取消静音",
    "bookmark_add": "添加书签",
    "bookmark_prev": "上一书签",
    "bookmark_next": "下一书签",
    "video_prev": "上一视频 / 图片",
    "video_next": "下一视频 / 图片",
    "frame_back": "后退一帧",
    "frame_forward": "前进一帧",
    "ab_loop": "A-B 循环（设 A/设 B/清除）",
}
DEFAULT_SHORTCUTS = {
    "play_pause": "Space", "seek_back": "ArrowLeft", "seek_forward": "ArrowRight",
    "seek_back_medium": "Ctrl+ArrowLeft", "seek_forward_medium": "Ctrl+ArrowRight",
    "seek_back_long": "Shift+ArrowLeft", "seek_forward_long": "Shift+ArrowRight",
    "back_to_library": "Escape",
    "fullscreen": "Enter", "mute": "KeyM", "bookmark_add": "KeyP",
    "bookmark_prev": "Shift+PageUp", "bookmark_next": "Shift+PageDown",
    "video_prev": "Ctrl+PageUp", "video_next": "Ctrl+PageDown",
    "frame_back": "BracketLeft", "frame_forward": "BracketRight",
    "ab_loop": "Shift+Backslash",
}
DEFAULT_SECONDARY = {"fullscreen": "MouseMiddle", "bookmark_add": "KeyB",
                     "video_prev": "Alt+PageUp", "video_next": "Alt+PageDown"}
DEFAULT_SEEK_SECONDS = {"short": 2, "medium": 5, "long": 10}
_CODE = re.compile(r"(?:Key[A-Z]|Digit[0-9]|F(?:[1-9]|1[0-2])|Space|Enter|Escape|Tab|Backspace|Delete|Home|End|PageUp|PageDown|Arrow(?:Left|Right|Up|Down)|BracketLeft|BracketRight|Comma|Period|Slash|Backslash|Semicolon|Quote|Minus|Equal|Backquote|Numpad[0-9]|MouseMiddle)")


def normalize_shortcut(value: str) -> str:
    parts = str(value or "").strip().split("+")
    if len(parts) > 4 or any(not p for p in parts):
        raise ValueError("快捷键格式无效")
    modifiers = [p.capitalize() for p in parts[:-1]]
    if any(p not in ("Ctrl", "Alt", "Shift", "Meta") for p in modifiers):
        raise ValueError("修饰键只支持 Ctrl/Alt/Shift/Meta")
    if len(set(modifiers)) != len(modifiers):
        raise ValueError("修饰键重复")
    code = parts[-1]
    if not _CODE.fullmatch(code):
        raise ValueError("键位无效，请点击输入框后按实际按键")
    return "+".join([p for p in ("Ctrl", "Alt", "Shift", "Meta") if p in modifiers] + [code])


def shortcut_from_event(event) -> str:
    code = event.get("code") or ""
    if code in ("ControlLeft", "ControlRight", "ShiftLeft", "ShiftRight", "AltLeft", "AltRight", "MetaLeft", "MetaRight"):
        return ""
    return "+".join([name for name, key in (("Ctrl", "ctrlKey"), ("Alt", "altKey"), ("Shift", "shiftKey"), ("Meta", "metaKey")) if event.get(key)] + [code])


def validated_bindings(custom: dict | None) -> dict[str, list[str]]:
    """动作 -> 最多两个绑定；读取旧字符串设置时自动升级，不改原设置文件。"""
    if custom is None:
        custom = {}
    if not isinstance(custom, dict):
        raise ValueError("快捷键设置格式无效")
    normalized = {}
    for action in SHORTCUT_ACTIONS:
        raw = custom.get(action, [DEFAULT_SHORTCUTS[action]] + ([DEFAULT_SECONDARY[action]] if action in DEFAULT_SECONDARY else []))
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, list) or not 1 <= len(raw) <= 2:
            raise ValueError("每个动作支持一到两个快捷键")
        normalized[action] = list(dict.fromkeys(normalize_shortcut(key) for key in raw))
    flattened = [key for bindings in normalized.values() for key in bindings]
    if len(set(flattened)) != len(flattened):
        raise ValueError("多个动作使用了同一快捷键，请修改冲突后再保存")
    return normalized


def validated_shortcuts(custom: dict | None) -> dict:
    """旧调用方的主键视图；网页和 API 使用 validated_bindings 保留双键。"""
    return {action: keys[0] for action, keys in validated_bindings(custom).items()}


def validated_seek_seconds(value: dict | None) -> dict[str, int]:
    """三档相对跳转秒数：正整数、上限一小时，旧设置缺项补默认值。"""
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise ValueError("跳转秒数设置格式无效")
    result = {}
    for tier, default in DEFAULT_SEEK_SECONDS.items():
        raw = value.get(tier, default)
        if isinstance(raw, bool):
            raise ValueError("跳转秒数必须是 1–3600 的整数")
        try:
            seconds = int(raw)
        except (TypeError, ValueError) as e:
            raise ValueError("跳转秒数必须是 1–3600 的整数") from e
        if str(raw).strip() != str(seconds) or not 1 <= seconds <= 3600:
            raise ValueError("跳转秒数必须是 1–3600 的整数")
        result[tier] = seconds
    return result
