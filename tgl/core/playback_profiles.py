"""可命名播放 profile 的输入边界；只生成 mpv 属性，不修改媒体。"""
from __future__ import annotations

import math

DEFAULT_PROFILE = {
    "name": "", "subtitle_font": "", "subtitle_encoding": "",
    "subtitle_font_size": 55.0, "subtitle_position": 100.0,
    "subtitle_delay": 0.0, "audio_delay": 0.0, "audio_channels": "",
}
ENCODINGS = {"", "UTF-8", "GBK", "BIG5", "SHIFT_JIS"}
CHANNELS = {"", "stereo", "mono", "5.1", "7.1"}


def normalize_profile(data: dict) -> dict:
    result = dict(DEFAULT_PROFILE)
    result["name"] = " ".join(str(data.get("name") or "").split())[:100]
    if not result["name"]:
        raise ValueError("profile 名称不能为空")
    result["subtitle_font"] = str(data.get("subtitle_font") or "").strip()[:100]
    result["subtitle_encoding"] = str(data.get("subtitle_encoding") or "").upper()
    if result["subtitle_encoding"] not in ENCODINGS:
        raise ValueError("字幕编码不受支持")
    result["audio_channels"] = str(data.get("audio_channels") or "")
    if result["audio_channels"] not in CHANNELS:
        raise ValueError("声道布局不受支持")
    for key, low, high in (("subtitle_font_size", 10, 200),
                           ("subtitle_position", 0, 100),
                           ("subtitle_delay", -60, 60),
                           ("audio_delay", -60, 60)):
        try:
            value = float(data.get(key, DEFAULT_PROFILE[key]))
        except (TypeError, ValueError) as e:
            raise ValueError(f"{key} 数值无效") from e
        if not math.isfinite(value) or not low <= value <= high:
            raise ValueError(f"{key} 超出允许范围 {low}–{high}")
        result[key] = value
    return result
