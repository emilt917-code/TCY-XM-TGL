"""视频/未来图片播放器共享的快捷键单一注册表。"""
from __future__ import annotations

import re

SHORTCUT_ACTIONS = {
    "play_pause": "播放 / 暂停",
    "seek_back": "后退 5 秒",
    "seek_forward": "前进 5 秒",
    "fullscreen": "全屏切换",
    "mute": "静音 / 取消静音",
    "bookmark_add": "添加书签",
    "bookmark_prev": "上一书签",
    "bookmark_next": "下一书签",
    "video_prev": "上一视频 / 图片",
    "video_next": "下一视频 / 图片",
    "frame_back": "后退一帧",
    "frame_forward": "前进一帧",
}
DEFAULT_SHORTCUTS = {
    "play_pause": "Space", "seek_back": "ArrowLeft", "seek_forward": "ArrowRight",
    "fullscreen": "Enter", "mute": "KeyM", "bookmark_add": "KeyB",
    "bookmark_prev": "Shift+PageUp", "bookmark_next": "Shift+PageDown",
    "video_prev": "PageUp", "video_next": "PageDown",
    "frame_back": "BracketLeft", "frame_forward": "BracketRight",
}
_CODE = re.compile(r"(?:Key[A-Z]|Digit[0-9]|F(?:[1-9]|1[0-2])|Space|Enter|Escape|Tab|Backspace|Delete|Home|End|PageUp|PageDown|Arrow(?:Left|Right|Up|Down)|BracketLeft|BracketRight|Comma|Period|Slash|Backslash|Semicolon|Quote|Minus|Equal|Backquote|Numpad[0-9])")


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


def validated_shortcuts(custom: dict | None) -> dict:
    if custom is None:
        custom = {}
    if not isinstance(custom, dict):
        raise ValueError("快捷键设置格式无效")
    normalized = dict(DEFAULT_SHORTCUTS)
    for action, key in custom.items():
        if action not in SHORTCUT_ACTIONS:
            raise ValueError("未知快捷键动作")
        normalized[action] = normalize_shortcut(key)
    if len(set(normalized.values())) != len(normalized):
        raise ValueError("多个动作使用了同一快捷键，请修改冲突后再保存")
    return normalized
