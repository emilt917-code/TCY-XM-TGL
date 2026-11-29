"""游戏启动器：direct（直接运行 exe）/ mtool（经 MTool 启动）双模式。"""
from __future__ import annotations

import os
import subprocess


class LaunchError(Exception):
    pass


def resolve_exe(game: dict) -> str:
    """决定要启动的 exe：手动指定 > 候选第一个 > 实时扫描兜底。

    兜底场景：记录由旧版代码扫描入库，exe_candidates 字段为空，
    但文件实际存在（诊断能扫到）。实时扫描复用 scanner 的候选逻辑。
    """
    exe = game.get("exe_override") or ""
    if exe:
        return exe
    cands = game.get("exe_candidates") or []
    if not cands:
        from tgl.core.scanner import _exe_candidates
        root = game.get("game_root") or game.get("path") or ""
        cands = _exe_candidates(root) if root and os.path.isdir(root) else []
    if not cands:
        raise LaunchError("目录下未找到可执行文件（或被排除规则滤掉）")
    return os.path.join(game.get("game_root") or game["path"], cands[0])


def launch(game: dict, settings, exe: str | None = None) -> str:
    """启动游戏，返回实际执行的命令行描述。

    mode=direct：直接运行游戏 exe（cwd=游戏目录，转区工具/存档依赖 cwd 时不被破坏）
    mode=mtool：先拉起 MTool，并把游戏 exe 作为参数传入（MTool 支持命令行传参时直连，
                不支持时用户在 MTool 里手动选，目录路径会打日志方便找）
    """
    game_exe = exe or resolve_exe(game)
    if not os.path.isfile(game_exe):
        raise LaunchError(f"exe 不存在: {game_exe}")
    base = game.get("game_root") or game.get("path") or ""
    mode = game.get("launch_mode", "direct")
    if mode == "mtool":
        mtool = settings.get("mtool_path") or ""
        if not mtool or not os.path.isfile(mtool):
            raise LaunchError("未配置 MTool 路径或路径无效（设置页填写）")
        subprocess.Popen([mtool, game_exe], cwd=os.path.dirname(mtool))
        return f"MTool 启动: {game_exe}"
    subprocess.Popen([game_exe], cwd=base or os.path.dirname(game_exe))
    return f"direct 启动: {game_exe}"
