"""扫描引擎：遍历游戏根目录，白名单跳过工具目录，产出结构化条目。"""
from __future__ import annotations

import os
import re
import stat as stat_mod
from dataclasses import dataclass, field

from .codes import extract_codes, primary_code
from .engine_detect import detect_engine
from .parser import parse_name
from .steam_manifest import apply_steam_manifest, load_steam_manifest_map

# 默认工具白名单（实测发现，可被设置覆盖）
DEFAULT_WHITELIST = [
    "MTool",
    "RPG三件套[转码]", "RPG存档修改器", "SpoilerAL",
    "crass-0.4.14.0-final", "ntlea", "游戏转区Locale.Emulator.2.4.1.0",
    "RPGVXAce", "GTA按键宏", "MC RTX", "头瞄", ".accelerate",
]

# 系统/非游戏目录黑名单（论坛反馈①防坑：用户把扫描范围设成整个盘）
SYSTEM_DIRS = {
    "windows", "program files", "program files (x86)", "users",
    "programdata", "appdata", "$recycle.bin", "system volume information",
    "recovery", "perflogs",
}


def _dir_is_protected(full: str, name: str) -> bool:
    """系统/隐藏目录判定：名字黑名单 + 点开头 + Windows 隐藏/系统属性。"""
    if name.startswith('.') or name.lower() in SYSTEM_DIRS:
        return True
    try:
        attrs = getattr(os.stat(full), "st_file_attributes", 0)
    except OSError:
        return True   # stat 不了的当受保护处理，宁可不扫
    if attrs & getattr(stat_mod, "FILE_ATTRIBUTE_HIDDEN", 0) \
            or attrs & getattr(stat_mod, "FILE_ATTRIBUTE_SYSTEM", 0):
        return True
    return False


def scan_scope_warning(root: str) -> str | None:
    """扫描范围体检：盘根/包含系统目录时返回警告文案，否则 None。"""
    if not root:
        return None
    if re.match(r"^[A-Za-z]:[\\/]?$", root.strip()):
        return (f"扫描范围「{root}」是整个盘根，通常会包含大量非游戏目录和系统文件夹，"
                f"扫描会非常慢且产生大量垃圾记录。建议指向「每个子文件夹是一款游戏」的库目录"
                f"（如 D:\\Games\\Library）。仍要继续吗？")
    try:
        first_level = os.listdir(root)
    except OSError:
        return None
    if any(n.lower() in SYSTEM_DIRS for n in first_level):
        return (f"扫描范围「{root}」第一层包含系统目录（如 Windows/Program Files/Users），"
                f"疑似设成了过大范围。仍要继续吗？")
    return None


@dataclass
class ScanEntry:
    path: str
    folder_name: str
    game_root: str = ""           # 真游戏目录（番号同名子目录），为空时 = path
    codes: dict = field(default_factory=dict)
    primary_code: str | None = None
    date: str = ""
    genre_tags: list[str] = field(default_factory=list)
    size_mb: float | None = None
    size_bytes: int = 0
    circle: str = ""
    title: str = ""
    version: str = ""                # 游戏版本号（目录名提取，手写可覆盖）
    engine: str = "未知"
    exe_candidates: list[str] = field(default_factory=list)
    dir_mtime: float = 0.0        # 扫描时点目录 mtime（增量扫描基准）
    unchanged: bool = False       # True=增量扫描命中未变化，无需入库重算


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


_EXE_EXCLUDE = ("unins", "setup", "crash", "redist", "dotnet", "dxsetup",
                "vcredist", "unitycrash", "install")
# 只认这个精确文件名。说明书、鉴赏、index.html 都不是启动器。
_HTML_LAUNCH_NAMES = {"gamestart.html"}


def _exe_ok(name: str) -> bool:
    low = name.lower()
    return low.endswith(".exe") and not any(k in low for k in _EXE_EXCLUDE)


def _html_launch_ok(name: str) -> bool:
    return os.path.basename(name).lower() in _HTML_LAUNCH_NAMES


def _exe_candidates(path: str) -> list[str]:
    """启动候选：顶层加两层子目录。exe 在前，精确文件名 GameStart.html 附在后面。

    有 exe 时第一个仍是 exe，html 不抢默认。其他 html 不进候选。
    """
    out: list[str] = []
    htmls: list[str] = []
    try:
        for dirpath, dirnames, filenames in os.walk(path):
            depth = dirpath[len(path):].count(os.sep)
            if depth >= 3:
                dirnames[:] = []
                continue
            for f in sorted(filenames):
                rel = os.path.relpath(os.path.join(dirpath, f), path)
                if _exe_ok(f):
                    out.append(rel)
                elif _html_launch_ok(f):
                    htmls.append(rel)
    except OSError:
        pass
    return out + htmls


def find_game_root(top: str, codes: dict) -> str:
    """定位真游戏目录：若顶层存在与番号同名的子目录（如 RJ01739734）则用它。

    TCY 2026-11-29 确认的结构：
      [261129][...][RJ01739734][...] 暴君の玉座/
        └─ RJ01739734/  ← 真游戏目录（exe 在里面）
        └─ [DLFetch]/   ← 抓取资料存放
    """
    try:
        names = os.listdir(top)
    except OSError:
        return top
    known = {c.upper() for c in codes.get("dlsite", []) + codes.get("pro", [])}
    for n in names:
        if n.strip().upper() in known and os.path.isdir(os.path.join(top, n)):
            return os.path.join(top, n)
    return top


def scan(root: str, whitelist: list[str] | None = None) -> list[ScanEntry]:
    wl = set(DEFAULT_WHITELIST) | set(whitelist or [])
    wl_lower = {w.lower() for w in wl}
    manifest_map = load_steam_manifest_map(root)
    entries: list[ScanEntry] = []
    for name in sorted(os.listdir(root)):
        full = os.path.join(root, name)
        if not os.path.isdir(full):
            continue
        if name.lower() in wl_lower or _dir_is_protected(full, name):
            continue
        parsed = parse_name(name)
        codes = extract_codes(name)
        codes, manifest_title, _ = apply_steam_manifest(name, codes, manifest_map)
        game_root = find_game_root(full, codes)
        try:
            dir_mtime = os.path.getmtime(full)
        except OSError:
            dir_mtime = 0.0
        entry = ScanEntry(
            path=full,
            folder_name=name,
            dir_mtime=dir_mtime,
            game_root=game_root,
            codes=codes,
            primary_code=primary_code(codes),
            date=parsed.date,
            genre_tags=parsed.genre_tags,
            size_mb=parsed.size_mb,
            size_bytes=dir_size_bytes(full),
            circle=parsed.circle,
            title=manifest_title or parsed.title,
            version=parsed.version,
            engine=detect_engine(game_root),
            exe_candidates=_exe_candidates(game_root),
        )
        entries.append(entry)
    return entries


def iter_scan(root: str, whitelist: list[str] | None = None,
              cancel_check=None, on_progress=None, unchanged_check=None,
              on_system_skip=None, skip_under: list[str] | None = None,
              on_nested_skip=None, manifest_map=None):
    """统一扫描生成器（供 Web 后台线程使用）：支持取消/进度/增量跳过/系统目录防护。

    unchanged_check(path, mtime) 返回 True 时跳过深度统计，仅产出
    unchanged=True 的轻量条目（供对账 seen 使用，不入库重算）。

    skip_under：其他扫描根列表——凡与它们重叠（其内/其上）的一层子目录整棵跳过，
    防嵌套根重复计体积与垃圾记录（TCY 2026-11-30：yigou 正版库嵌套场景）。
    """
    def _norm(p):
        return os.path.normcase(os.path.abspath(p))
    skip_norms = [_norm(x) for x in (skip_under or [])]
    wl_lower = {w.lower() for w in (DEFAULT_WHITELIST + (whitelist or []))}
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return
    if manifest_map is None:
        manifest_map = load_steam_manifest_map(root)
    dirs = [n for n in names if os.path.isdir(os.path.join(root, n))]
    if on_progress:
        on_progress(0, len(dirs), "")
    done = 0
    for name in dirs:
        if cancel_check and cancel_check():
            return
        full = os.path.join(root, name)
        if not os.path.isdir(full):
            done += 1
            if on_progress:
                on_progress(done, len(dirs), name)
            continue
        if name.lower() in wl_lower:
            done += 1
            if on_progress:
                on_progress(done, len(dirs), name)
            continue
        if _dir_is_protected(full, name):
            done += 1
            if on_system_skip:
                on_system_skip(name)
            if on_progress:
                on_progress(done, len(dirs), name)
            continue
        if skip_norms:
            nf = _norm(full)
            # 只挡「子目录本身是其他根」或「子目录包含其他根」；
            # 当前根在某个其他根之内时（深根扫描）其下目录属正常内容，不跳
            nested = any(nf == o or o.startswith(nf + os.sep) for o in skip_norms)
            if nested:
                done += 1
                if on_nested_skip:
                    on_nested_skip(name)
                if on_progress:
                    on_progress(done, len(dirs), name)
                continue
        try:
            dir_mtime = os.path.getmtime(full)
        except OSError:
            dir_mtime = 0.0
        if unchanged_check and unchanged_check(full, dir_mtime):
            done += 1
            if on_progress:
                on_progress(done, len(dirs), name)
            codes, manifest_title, _ = apply_steam_manifest(name, {}, manifest_map)
            yield ScanEntry(path=full, folder_name=name,
                            codes=codes, primary_code=primary_code(codes) if codes else None,
                            title=manifest_title, dir_mtime=dir_mtime, unchanged=True)
            continue
        parsed = parse_name(name)
        codes = extract_codes(name)
        codes, manifest_title, _ = apply_steam_manifest(name, codes, manifest_map)
        game_root = find_game_root(full, codes)
        entry = ScanEntry(
            path=full,
            folder_name=name,
            game_root=game_root,
            codes=codes,
            primary_code=primary_code(codes),
            date=parsed.date,
            genre_tags=parsed.genre_tags,
            size_mb=parsed.size_mb,
            size_bytes=dir_size_bytes(full),
            circle=parsed.circle,
            title=manifest_title or parsed.title,
            version=parsed.version,
            engine=detect_engine(game_root),
            exe_candidates=_exe_candidates(game_root),
            dir_mtime=dir_mtime,
        )
        done += 1
        if on_progress:
            on_progress(done, len(dirs), name)
        yield entry


def find_root_candidates(top: str, max_depth: int = 2) -> list[str]:
    """列出顶层及以内含游戏特征的候选根目录（内层多版本目录场景）。

    特征：目录内（含一层）存在可启动 exe 或 Game.rpgproject/Data/www。
    返回绝对路径列表，顶层在前。TCY 2026-11-29 指示：新旧版本并存时由用户选择。
    """
    def _is_gameish(d: str) -> bool:
        try:
            names = os.listdir(d)
        except OSError:
            return False
        if any(_exe_ok(n) for n in names):
            return True
        return any(n in ("Game.rpgproject", "Data", "www", "Game.exe", "RPG_RT.exe")
                   for n in names)

    out: list[str] = []
    if _is_gameish(top):
        out.append(top)
    try:
        for dirpath, dirnames, filenames in os.walk(top):
            depth = dirpath.rstrip(os.sep).count(os.sep) - top.rstrip(os.sep).count(os.sep)
            if depth >= max_depth:
                dirnames[:] = []
                continue
            for d in sorted(dirnames):
                full = os.path.join(dirpath, d)
                if _is_gameish(full):
                    out.append(full)
    except OSError:
        pass
    return out
