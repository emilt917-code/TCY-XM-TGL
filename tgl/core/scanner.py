"""扫描引擎：遍历游戏根目录，白名单跳过工具目录，产出结构化条目。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from .codes import extract_codes, primary_code
from .engine_detect import detect_engine
from .parser import parse_name

# 默认工具白名单（实测发现，可被设置覆盖）
DEFAULT_WHITELIST = [
    "MTool_146F3A3F_不要分享", "MTool_20D8FB4A", "MTool",
    "RPG三件套[转码]", "RPG存档修改器", "SpoilerAL",
    "crass-0.4.14.0-final", "ntlea", "游戏转区Locale.Emulator.2.4.1.0",
    "RPGVXAce", "GTA按键宏", "MC RTX", "头瞄", ".accelerate",
]


@dataclass
class ScanEntry:
    path: str
    folder_name: str
    codes: dict = field(default_factory=dict)
    primary_code: str | None = None
    date: str = ""
    genre_tags: list[str] = field(default_factory=list)
    size_mb: float | None = None
    size_bytes: int = 0
    circle: str = ""
    title: str = ""
    engine: str = "未知"
    exe_candidates: list[str] = field(default_factory=list)


def dir_size_bytes(path: str) -> int:
    total = 0
    try:
        for dirpath, _dirnames, filenames in os.walk(path):
            for f in filenames:
                try:
                    total += os.path.getsize(os.path.join(dirpath, f))
                except OSError:
                    pass
    except OSError:
        pass
    return total


def _exe_candidates(path: str) -> list[str]:
    """可执行文件候选：仅顶层（不含 uninstall/setup/crash 等）。"""
    out: list[str] = []
    try:
        for f in sorted(os.listdir(path)):
            if f.lower().endswith(".exe"):
                low = f.lower()
                if any(k in low for k in ("unins", "setup", "crash", "redist",
                                          "dotnet", "dxsetup", "vcredist",
                                          "unitycrash", "install")):
                    continue
                out.append(f)
    except OSError:
        pass
    return out


def scan(root: str, whitelist: list[str] | None = None) -> list[ScanEntry]:
    wl = set(DEFAULT_WHITELIST) | set(whitelist or [])
    wl_lower = {w.lower() for w in wl}
    entries: list[ScanEntry] = []
    for name in sorted(os.listdir(root)):
        full = os.path.join(root, name)
        if not os.path.isdir(full):
            continue
        if name.lower() in wl_lower:
            continue
        parsed = parse_name(name)
        codes = extract_codes(name)
        entry = ScanEntry(
            path=full,
            folder_name=name,
            codes=codes,
            primary_code=primary_code(codes),
            date=parsed.date,
            genre_tags=parsed.genre_tags,
            size_mb=parsed.size_mb,
            size_bytes=dir_size_bytes(full),
            circle=parsed.circle,
            title=parsed.title,
            engine=detect_engine(full),
            exe_candidates=_exe_candidates(full),
        )
        entries.append(entry)
    return entries
