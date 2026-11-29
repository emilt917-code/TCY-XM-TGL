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


def detect_engine(path: str) -> str:
    """返回引擎名；无法判定返回 '未知'。"""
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
    if _has(path, "UnityPlayer.dll") or _has(path, "UnityCrashHandler64.exe"):
        return "Unity"
    # SRPG Studio：srpg 映射文件
    if _has(path, "srpg_project.srpgs"):
        return "SRPG Studio"
    # Godot：.pck
    if _glob_exists(path, [".pck"]):
        return "Godot"
    # Unreal：*.pak（Engine/Contents 或游戏名/Content/Paks）
    if _glob_exists(path, [".pak"]):
        return "Unreal"
    # RPG Maker 2000/2003：RPG_RT.exe
    if _has(path, "RPG_RT.exe"):
        return "RPGMaker 2000/2003"
    # 通用 exe 但无法判引擎
    exes = [f for f in os.listdir(path) if f.lower().endswith(".exe")]
    if exes:
        return "未知(exe)"
    return "未知"
