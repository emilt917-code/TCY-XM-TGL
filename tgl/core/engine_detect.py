"""游戏引擎识别：依据目录内特征文件判定。"""
from __future__ import annotations

import os


def _has(path: str, *names: str) -> bool:
    return any(os.path.exists(os.path.join(path, n)) for n in names)


def _glob_exists(path: str, patterns: list[str]) -> bool:
    try:
        for f in os.listdir(path):
            low = f.lower()
            if any(low.endswith(p) for p in patterns):
                return True
    except OSError:
        pass
    return False


def _unreal_layout(path: str) -> bool:
    """Unreal 目录布局判定：Paks 目录里的 .pak + Engine/Content 结构。"""
    if os.path.isdir(os.path.join(path, "Engine")):
        for sub in ("Content", "Binaries"):
            if os.path.isdir(os.path.join(path, sub)):
                return True
        if _glob_exists(path, [".pak"]):
            return True
    for sub in ("Content", ""):
        paks = os.path.join(path, sub, "Paks") if sub else os.path.join(path, "Paks")
        if os.path.isdir(paks):
            try:
                if any(f.lower().endswith(".pak") for f in os.listdir(paks)):
                    return True
            except OSError:
                pass
    return False


def _detect_one(path: str) -> str:
    """单目录探测（顶层特征文件）。"""
    # 返回引擎名；无法判定返回 '未知'。
    if not os.path.isdir(path):
        return "未知"
    # RPG Maker MZ/MV：Game.rpgproject（MZ 通常有 effects 目录、MV 有 www）
    if _has(path, "Game.rpgproject"):
        if _has(path, "js", "index.html") or os.path.isdir(os.path.join(path, "www")):
            # 区分：MZ 用 rmmz_ 前缀 js，MV 用 rmmv_
            try:
                jsdir = os.path.join(path, "js")
                if os.path.isdir(jsdir):
                    js = [f.lower() for f in os.listdir(jsdir)]
                    if any(f.startswith("rmmz_") for f in js):
                        return "RPGMaker MZ"
                    if any(f.startswith("rmmv_") for f in js):
                        return "RPGMaker MV"
                www = os.path.join(path, "www", "js")
                if os.path.isdir(www):
                    js = [f.lower() for f in os.listdir(www)]
                    if any(f.startswith("rmmz_") for f in js):
                        return "RPGMaker MZ"
                    if any(f.startswith("rmmv_") for f in js):
                        return "RPGMaker MV"
            except OSError:
                pass
            return "RPGMaker MV/MZ"
        return "RPGMaker MV/MZ"
    # RPG Maker XP/VX：RGSS 加密包
    if _has(path, "Game.rgss3a"):
        return "RPGMaker VX Ace"
    if _glob_exists(path, [".rgssad", ".rgss2a"]):
        return "RPGMaker XP/VX"
    # Wolf RPG：Game.exe + Data/BasicData
    if _has(path, "Data.wolf") or (
            os.path.exists(os.path.join(path, "Data", "BasicData"))):
        return "Wolf RPG"
    # KiriKiri：*.xp3
    if _glob_exists(path, [".xp3"]):
        return "KiriKiri"
    # Unity：UnityPlayer.dll + *_Data
    if _has(path, "UnityPlayer.dll", "UnityCrashHandler64.exe",
            "globalgamemanagers") or _glob_exists(path, ["_Data"]):
        return "Unity"
    # SRPG Studio：srpg 映射文件
    if _has(path, "srpg_project.srpgs"):
        return "SRPG Studio"
    # RPG Maker MV/MZ 提取版：Game.exe + Data/*.json（Map/Actors 等）
    data_dir = os.path.join(path, "Data")
    if os.path.isdir(data_dir):
        try:
            data_files = [f.lower() for f in os.listdir(data_dir)]
            if any(f.endswith(".rvdata2") for f in data_files):
                return "RPGMaker VX Ace"
            if any(f.endswith(".rvdata") for f in data_files):
                return "RPGMaker VX/XP"
            if any(f.endswith(".rxdata") for f in data_files):
                return "RPGMaker 2000/2003"
            if any(f.endswith(".json") for f in data_files) and \
                    _has(path, "Game.exe"):
                return "RPGMaker MV/MZ"
        except OSError:
            pass
    # RPG Maker MV/MZ 网页提取：save/*.rpgsave
    save_dir = os.path.join(path, "save")
    if os.path.isdir(save_dir) and _glob_exists(save_dir, [".rpgsave"]):
        return "RPGMaker MV/MZ"

    # Godot：.pck
    if _glob_exists(path, [".pck"]):
        return "Godot"
    # Unreal：.pak 必须伴随 Unreal 目录结构（Content/Paks 或 Engine）——
    # 裸 .pak 会把 RPGMaker 提取版等误判（TCY 2026-11-29 实测 257 款误报）
    if _unreal_layout(path):
        return "Unreal"
    # RPG Maker 2000/2003：RPG_RT.exe + *.lmu 地图
    if _has(path, "RPG_RT.exe"):
        if _glob_exists(path, [".lmu"]):
            return "RPGMaker 2000/2003"
        return "RPGMaker 2000/2003"
    # RPG Maker 广谱：Data 目录含 *.rpgsave 存档（VX Ace 提取版常见）
    data_dir = os.path.join(path, "Data")
    if os.path.isdir(data_dir) and _glob_exists(data_dir, [".rpgsave"]):
        return "RPGMaker"
    # RPG Maker MV/MZ 网页导出：index.html + js/rmmz_*/rmmv_*（无 Game.exe）
    # TCY 2026-11-29 实测 177 款误判网页/HTML
    for _base in (path, os.path.join(path, "www")):
        if not os.path.isfile(os.path.join(_base, "index.html")):
            continue
        for jsdir in (os.path.join(_base, "js"),):
            try:
                js = [f.lower() for f in os.listdir(jsdir)]
            except OSError:
                continue
            if any(f.startswith("rmmz_") for f in js):
                return "RPGMaker MZ"
            if any(f.startswith("rmmv_") for f in js):
                return "RPGMaker MV"
            datadir = os.path.join(_base, "data")
            if os.path.isdir(jsdir) and os.path.isdir(datadir) \
                    and _glob_exists(datadir, [".json"]):
                return "RPGMaker MV/MZ"
    # 像素/网页游戏：index.html
    if _has(path, "index.html") or os.path.isdir(os.path.join(path, "www")):
        return "网页/HTML"
    # 通用 exe 但无法判引擎
    try:
        exes = [f for f in os.listdir(path) if f.lower().endswith(".exe")]
    except OSError:
        return "未知(不可读)"
    if exes:
        return "未知(exe)"
    return "未知"


def detect_engine(path: str, max_depth: int = 3) -> str:
    """递归引擎探测：先查顶层，未识别则下探 max_depth 层子目录。

    场景：游戏根目录下套一层番号子目录（如 RJ01739734\）才是真身，
    旧逻辑只查顶层导致引擎全为未知（TCY 2026-11-29 实测反馈）。
    """
    top = _detect_one(path)
    if not top.startswith("未知"):
        return top
    root_depth = path.rstrip(os.sep).count(os.sep)
    best = top
    try:
        for dirpath, dirnames, filenames in os.walk(path):
            depth = dirpath.rstrip(os.sep).count(os.sep) - root_depth
            if depth > max_depth:
                dirnames[:] = []
                continue
            if depth == 0:
                continue
            r = _detect_one(dirpath)
            if not r.startswith("未知"):
                return r
            if best == "未知" and r == "未知(exe)":
                best = r
    except OSError:
        pass
    return best
