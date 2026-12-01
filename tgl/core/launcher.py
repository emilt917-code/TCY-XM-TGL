"""游戏启动器：direct（直接运行 exe）/ mtool（经 MTool 启动）双模式。"""
from __future__ import annotations

import os
import subprocess

from .pathguard import path_within


class LaunchError(Exception):
    pass


# 运行中进程跟踪（TCY 2026-12-01 游戏时长统计）：game_id -> Popen
_ACTIVE_PROCS: dict = {}


def is_running(game_id: int) -> bool:
    """该游戏当前是否在本实例内运行中（时长统计进行中）。"""
    gid = int(game_id)
    proc = _ACTIVE_PROCS.get(gid)
    return proc is not None and proc.poll() is None


def pop_tracked(game_id: int):
    """取出并移除已跟踪的进程句柄（供时长轮询线程）。"""
    return _ACTIVE_PROCS.pop(int(game_id), None)


def _effective_root(game: dict) -> str:
    """生效游戏根目录：root_override（相对 path）> 扫描 game_root > path。"""
    ovr = game.get("root_override") or ""
    base = game.get("path") or ""
    if ovr:
        return os.path.normpath(os.path.join(base, ovr))
    return game.get("game_root") or base


def _resolve_full(game: dict, game_exe: str) -> str:
    """相对路径 exe 补全为绝对路径（相对 game_root/path）。

    前端下拉框/DB 里的候选都是相对路径，直接传回会被当成相对 cwd 而找不到。
    """
    if game_exe and not os.path.isabs(game_exe):
        root = _effective_root(game)
        joined = os.path.join(root, game_exe)
        if os.path.isfile(joined):
            return joined
        # 兼容：候选里含 \ 分隔符（Windows 扫描产物），按 os.sep 再试一次
        alt = os.path.join(root, game_exe.replace("\\", os.sep))
        if os.path.isfile(alt):
            return alt
    return game_exe


def resolve_exe(game: dict) -> str:
    """决定要启动的 exe：手动指定 > 候选第一个 > 实时扫描兜底。

    兜底场景：记录由旧版代码扫描入库，exe_candidates 字段为空，
    但文件实际存在（诊断能扫到）。实时扫描复用 scanner 的候选逻辑。
    """
    exe = game.get("exe_override") or ""
    if exe:
        return _resolve_full(game, exe)
    root = _effective_root(game)
    cands = game.get("exe_candidates") or []
    # 候选相对的是扫描时自动识别的根；手动切根后相对基准变了，必须按新根实时重扫
    if not cands or (game.get("root_override") and
                     not os.path.isfile(_resolve_full(game, cands[0]))):
        from tgl.core.scanner import _exe_candidates
        cands = _exe_candidates(root) if root and os.path.isdir(root) else []
    if not cands:
        raise LaunchError("目录下未找到可执行文件（或被排除规则滤掉）")
    return os.path.join(root, cands[0])


def launch(game: dict, settings, exe: str | None = None) -> str:
    """启动游戏，返回实际执行的命令行描述。

    mode=direct：直接运行游戏 exe（cwd=游戏目录，转区工具/存档依赖 cwd 时不被破坏）
    mode=mtool：先拉起 MTool，并把游戏 exe 作为参数传入（MTool 支持命令行传参时直连，
                不支持时用户在 MTool 里手动选，目录路径会打日志方便找）
    """
    mode = game.get("launch_mode", "direct")
    mtool = settings.get("mtool_path") or ""
    if mode == "mtool_manual":
        # TCY 2026-11-29：CLI 传游戏路径会导致 MTool 重启游戏；
        # 手动模式只拉起 MTool 主页，游戏由用户在 MTool 里选，退出即回主页不重启。
        if not mtool or not os.path.isfile(mtool):
            raise LaunchError("未配置 MTool 路径或路径无效（设置页填写）")
        proc = subprocess.Popen([mtool], cwd=os.path.dirname(mtool))
        if game.get("id"):
            # 时长跟踪盯 MTool 进程（0.3.0.2 实锤修复）：mode=mtool 下游戏是 MTool
            # 子进程/手动自选，TGL 拿不到游戏句柄——盯 MTool 开着=在用，不丢时长
            _ACTIVE_PROCS[int(game["id"])] = proc
        return "MTool 启动（手动模式：请在 MTool 里选择游戏）"
    game_exe = _resolve_full(game, exe or resolve_exe(game))
    if not os.path.isfile(game_exe):
        raise LaunchError(f"exe 不存在: {game_exe}（游戏根目录: "
                          f"{game.get('game_root') or game.get('path')}）")
    base = _effective_root(game)
    # 议题#1（2026-11-30）：exe 参数/exe_override 绝对路径此前直通 Popen，
    # 只监听 127.0.0.1 但浏览器任意网页可向 localhost POST（无 Origin 放行），
    # 可触发任意程序启动。边界判断必须覆盖 exe 参数、exe_override、候选拼接
    # 三条路径——统一在 game_exe 解析完成后拦（mtool_path 是设置页用户自配，不受限）。
    if not path_within(game_exe, base):
        raise LaunchError("exe 必须位于游戏目录内：" + game_exe)
    if mode == "mtool":
        if not mtool or not os.path.isfile(mtool):
            raise LaunchError("未配置 MTool 路径或路径无效（设置页填写）")
        proc = subprocess.Popen([mtool, game_exe], cwd=os.path.dirname(mtool))
        if game.get("id"):
            _ACTIVE_PROCS[int(game["id"])] = proc   # 盯 MTool（游戏是其子进程）
        return f"MTool 启动: {game_exe}"
    proc = subprocess.Popen([game_exe], cwd=base or os.path.dirname(game_exe))
    if game.get("id"):
        _ACTIVE_PROCS[int(game["id"])] = proc
    return f"direct 启动: {game_exe}"
