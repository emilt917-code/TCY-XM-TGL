"""游戏启动器：direct（直接运行 exe）/ mtool（经 MTool 启动）双模式。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

from .pathguard import path_within
from .paths import data_file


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


def get_tracked(game_id: int):
    """查看已跟踪进程不移除（TCY 2026-12-04）：运行全程保持登记，
    is_running/409 防重复启动/重连后运行中状态才持续有效。"""
    return _ACTIVE_PROCS.get(int(game_id))


def untrack(game_id: int):
    """进程退出后清除登记（watch 线程收尾调用）。"""
    _ACTIVE_PROCS.pop(int(game_id), None)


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


_ASSOCIATED_SUFFIXES = {".html", ".htm"}
_UNTRACKED_LAUNCHES: set[int] = set()


def _is_associated_document(path: str) -> bool:
    """手填或候选里的 html/同类文件。自动扫描仍只收 GameStart.html。"""
    return os.path.splitext(path)[1].lower() in _ASSOCIATED_SUFFIXES


def take_untracked_launch(game_id: int) -> bool:
    """HTML 已打开但没有可跟踪的游戏进程。取走一次，避免重复记次。"""
    gid = int(game_id)
    if gid not in _UNTRACKED_LAUNCHES:
        return False
    _UNTRACKED_LAUNCHES.discard(gid)
    return True


def _shell_execute(path: str, folder: str) -> None:
    import ctypes
    fn = ctypes.windll.shell32.ShellExecuteW
    # 64 位下不设 restype 会把成功句柄截成 32 位，可能被误判成失败。
    try:
        fn.argtypes = [
            ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
            ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_int]
        fn.restype = ctypes.c_void_p
    except AttributeError:
        pass
    rc = fn(None, "open", path, None, folder, 1) or 0
    if int(rc) <= 32:
        raise LaunchError(f"系统无法打开 {os.path.basename(path)}（错误码 {int(rc)}）")


def _open_associated(path: str) -> None:
    """按系统关联打开。工作目录固定为该文件所在目录，相对资源才找得到。"""
    folder = os.path.dirname(os.path.abspath(path)) or "."
    if sys.platform == "win32":
        _shell_execute(path, folder)
        return
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    subprocess.Popen([opener, path], cwd=folder)


def _spawn_env() -> dict:
    """打包态会把解压目录放进 PATH，外部程序会加载到错误的 DLL。

    只在子进程环境里拿掉这段，不改 TGL 自己的搜索路径。
    """
    env = os.environ.copy()
    meipass = getattr(sys, "_MEIPASS", "") or ""
    if not meipass:
        return env
    skip = os.path.normcase(os.path.abspath(meipass))
    kept = []
    for item in env.get("PATH", "").split(os.pathsep):
        if not item:
            continue
        try:
            if os.path.normcase(os.path.abspath(item)) == skip:
                continue
        except OSError:
            pass
        kept.append(item)
    env["PATH"] = os.pathsep.join(kept)
    return env


class _WinProcess:
    """ShellExecuteEx 返回的进程句柄。兼容 is_running/poll 和时长跟踪。"""

    def __init__(self, handle, pid: int):
        self._handle = handle
        self.pid = int(pid)
        self.returncode = None

    def poll(self):
        if self.returncode is not None:
            return self.returncode
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        if kernel32.WaitForSingleObject(self._handle, 0) != 0:
            return None
        code = ctypes.c_ulong()
        kernel32.GetExitCodeProcess(self._handle, ctypes.byref(code))
        self.returncode = int(code.value)
        kernel32.CloseHandle(self._handle)
        return self.returncode


def _spawn_windows(args: list, cwd: str):
    """用资源管理器同款方式启动。

    MTool 在系统里勾了「以管理员身份运行」。CreateProcess 不会弹 UAC，
    直接报 WinError 740。ShellExecute 的默认打开才会弹出确认。
    """
    import ctypes
    from ctypes import wintypes

    class ShellExecuteInfo(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", ctypes.c_ulong),
            ("hwnd", ctypes.c_void_p),
            ("lpVerb", ctypes.c_wchar_p),
            ("lpFile", ctypes.c_wchar_p),
            ("lpParameters", ctypes.c_wchar_p),
            ("lpDirectory", ctypes.c_wchar_p),
            ("nShow", ctypes.c_int),
            ("hInstApp", ctypes.c_void_p),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", ctypes.c_wchar_p),
            ("hkeyClass", ctypes.c_void_p),
            ("dwHotKey", wintypes.DWORD),
            ("hIcon", ctypes.c_void_p),
            ("hProcess", ctypes.c_void_p),
        ]

    info = ShellExecuteInfo()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
    info.lpFile = args[0]
    info.lpParameters = subprocess.list2cmdline(args[1:]) if len(args) > 1 else None
    info.lpDirectory = cwd
    info.nShow = 1  # SW_SHOWNORMAL
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(ShellExecuteInfo)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        err = ctypes.get_last_error()
        if err == 1223:
            raise LaunchError("已取消管理员确认，MTool 没有启动")
        raise LaunchError(f"无法启动：Windows 错误 {err}")
    if not info.hProcess:
        class _Untracked:
            pid = None

            def poll(self):
                return 0
        return _Untracked()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetProcessId.argtypes = [ctypes.c_void_p]
    kernel32.GetProcessId.restype = wintypes.DWORD
    return _WinProcess(info.hProcess, int(kernel32.GetProcessId(info.hProcess)))


def _spawn(args: list, cwd: str):
    """启动外部程序。Windows 走 ShellExecute，才能处理「以管理员身份运行」。"""
    if sys.platform == "win32":
        return _spawn_windows(list(args), cwd)
    try:
        return subprocess.Popen(list(args), cwd=cwd, env=_spawn_env(),
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
    except OSError as exc:
        raise LaunchError(f"无法启动：{exc}") from exc


def resolve_exe(game: dict) -> str:
    """决定要启动的文件：手动指定 > 候选第一个 > 实时扫描兜底。

    兜底场景：记录由旧版代码扫描入库，exe_candidates 字段为空，
    但文件实际存在（诊断能扫到）。实时扫描复用 scanner 的候选逻辑。
    候选里 exe 始终排在 GameStart.html 前面。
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
        raise LaunchError("目录下未找到可执行文件或 GameStart.html（其他 html 不会自动当启动器）")
    return os.path.join(root, cands[0])


def steam_appid(game: dict) -> str:
    codes = game.get("codes") or {}
    appid = (codes.get("steam") or [""])[0]
    return appid if appid.isdigit() else ""


def effective_launch_mode(game: dict) -> str:
    # 老库 direct 是默认值，不代表用户明确拒绝 Steam。显式 exe_override
    # 才是原生 exe 诊断路径；否则已识别 AppID 的游戏走官方客户端。
    if game.get("launch_mode") == "direct" and not game.get("exe_override") and steam_appid(game):
        return "steam"
    return game.get("launch_mode", "direct")


def launch(game: dict, settings, exe: str | None = None, on_process=None,
           force_native: bool = False) -> str:
    """启动游戏，返回实际执行的命令行描述。

    mode=direct：直接运行游戏 exe（cwd=游戏目录，转区工具/存档依赖 cwd 时不被破坏）
    mode=mtool：先拉起 MTool，并把游戏 exe 作为参数传入（MTool 支持命令行传参时直连，
                不支持时用户在 MTool 里手动选，目录路径会打日志方便找）
    """
    mode = "direct" if force_native else effective_launch_mode(game)
    mtool = settings.get("mtool_path") or ""
    if mode == "steam":
        appid = steam_appid(game)
        if not appid:
            raise LaunchError("Steam 启动模式需要有效 AppID，请先识别或绑定 Steam")
        game_exe = _resolve_full(game, exe or resolve_exe(game))
        if not os.path.isfile(game_exe):
            raise LaunchError(f"exe 不存在: {game_exe}（游戏根目录: {game.get('game_root') or game.get('path')}）")
        base = _effective_root(game)
        if not path_within(game_exe, base):
            raise LaunchError("exe 必须位于游戏目录内：" + game_exe)
        if sys.platform != "win32":
            raise LaunchError("Steam 官方启动仅支持 Windows；可切换原生 exe 或 MTool")
        try:
            os.startfile(f"steam://rungameid/{appid}")  # noqa: S606 — 数字 AppID 白名单，非用户任意 URI
        except OSError as e:
            raise LaunchError(f"无法请求 Steam 启动，请确认 Steam 客户端已安装：{e}") from e
        _watch_steam_process(game, game_exe, on_process)
        return f"已请求 Steam 启动 AppID {appid}；等待真实游戏进程后开始计时"
    if mode == "mtool_manual":
        # TCY 2026-11-29：CLI 传游戏路径会导致 MTool 重启游戏；
        # 手动模式只拉起 MTool 主页，游戏由用户在 MTool 里选，退出即回主页不重启。
        if not mtool or not os.path.isfile(mtool):
            raise LaunchError("未配置 MTool 路径或路径无效（设置页填写）")
        proc = _spawn([mtool], os.path.dirname(mtool))
        if game.get("id"):
            # 时长跟踪盯 MTool 进程（0.3.0.2 实锤修复）：mode=mtool 下游戏是 MTool
            # 子进程/手动自选，TGL 拿不到游戏句柄——盯 MTool 开着=在用，不丢时长
            _ACTIVE_PROCS[int(game["id"])] = proc
            save_session(int(game["id"]), proc, mtool)
        return "MTool 启动（手动模式：请在 MTool 里选择游戏）"
    game_exe = _resolve_full(game, exe or resolve_exe(game))
    if not os.path.isfile(game_exe):
        raise LaunchError(f"启动文件不存在: {game_exe}（游戏根目录: "
                          f"{game.get('game_root') or game.get('path')}）")
    base = _effective_root(game)
    # 议题#1（2026-11-30）：exe 参数/exe_override 绝对路径此前直通 Popen，
    # 只监听 127.0.0.1 但浏览器任意网页可向 localhost POST（无 Origin 放行），
    # 可触发任意程序启动。边界判断必须覆盖 exe 参数、exe_override、候选拼接
    # 三条路径——统一在 game_exe 解析完成后拦（mtool_path 是设置页用户自配，不受限）。
    if not path_within(game_exe, base):
        raise LaunchError("启动文件必须位于游戏目录内：" + game_exe)
    if _is_associated_document(game_exe):
        if mode == "mtool":
            raise LaunchError("HTML 启动器不能交给 MTool，请改用 direct")
        _open_associated(game_exe)
        if game.get("id"):
            _UNTRACKED_LAUNCHES.add(int(game["id"]))
        return f"已按系统关联打开: {game_exe}（记一次运行，不统计浏览器时长）"
    if mode == "mtool":
        if not mtool or not os.path.isfile(mtool):
            raise LaunchError("未配置 MTool 路径或路径无效（设置页填写）")
        proc = _spawn([mtool, game_exe], os.path.dirname(mtool))
        if game.get("id"):
            _ACTIVE_PROCS[int(game["id"])] = proc   # 盯 MTool（游戏是其子进程）
            save_session(int(game["id"]), proc, mtool)
        return f"MTool 启动: {game_exe}"
    proc = subprocess.Popen([game_exe], cwd=base or os.path.dirname(game_exe))
    if game.get("id"):
        _ACTIVE_PROCS[int(game["id"])] = proc
        save_session(int(game["id"]), proc, game_exe)
    return f"direct 启动: {game_exe}"


_STEAM_PENDING: set[int] = set()


def _find_steam_process(game_exe: str, started: float, candidate_paths: list[str] | None = None):
    import psutil
    candidates = list(dict.fromkeys(candidate_paths or [game_exe]))
    expected = {os.path.normcase(os.path.realpath(path)): index for index, path in enumerate(candidates)}
    matches = []
    for proc in psutil.process_iter(["pid", "exe", "create_time"]):
        try:
            exe = proc.info["exe"] or ""
            normalized = os.path.normcase(os.path.realpath(exe)) if exe else ""
            if normalized in expected and proc.info["create_time"] >= started - 2:
                matches.append((expected[normalized], proc.info["create_time"], proc.pid, exe))
        except (OSError, ValueError, psutil.Error):
            continue
    if not matches:
        return None
    _priority, created, pid, exe = min(matches)
    # 只读适配现有进程；候选仅限已知游戏 exe，不拿 Steam 或任意进程计时。
    proc = _PsutilProc(pid, created)
    proc.exe = exe
    return proc


def _watch_steam_process(game: dict, game_exe: str, on_process):
    gid = int(game["id"])
    if gid in _STEAM_PENDING:
        raise LaunchError("Steam 启动请求已发出，正在等待游戏进程")
    _STEAM_PENDING.add(gid)
    started = time.time()
    candidate_exes = [game_exe]
    for candidate in game.get("exe_candidates") or []:
        resolved = _resolve_full(game, candidate)
        if resolved not in candidate_exes and os.path.isfile(resolved):
            candidate_exes.append(resolved)

    def wait():
        try:
            deadline = time.monotonic() + 120
            proc = None
            while time.monotonic() < deadline:
                proc = _find_steam_process(game_exe, started, candidate_exes)
                if proc is not None:
                    break
                time.sleep(.5)
            if proc is not None and game.get("id"):
                _ACTIVE_PROCS[gid] = proc
                save_session(gid, proc, getattr(proc, "exe", game_exe))
                if on_process:
                    on_process(proc)
        finally:
            _STEAM_PENDING.discard(gid)

    threading.Thread(target=wait, daemon=True).start()


# ── 运行会话持久化（TCY 2026-12-04：TGL 重启自动重连运行中游戏，时长无缝） ──
# 会话存工具目录 running_sessions.json（瞬态运行状态，非个人数据，不进全量导出）。
# 启动写入 / watch 每周期心跳 last_seen / 进程退出清除；重启按 PID+exe+create_time
# 三重校验恢复（防 PID 复用误判），停机时段按 last_seen 一次性补记。

_SESSION_LOCK = threading.Lock()


def _sess_path() -> str:
    return data_file("running_sessions.json")


def _load_sessions() -> dict:
    try:
        with open(_sess_path(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write_sessions(d: dict):
    with _SESSION_LOCK:
        tmp = _sess_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f)
        os.replace(tmp, _sess_path())


def _create_time_of(pid) -> float:
    try:
        import psutil
        return float(psutil.Process(int(pid)).create_time())
    except Exception:
        return time.time()   # 无 psutil/取不到：退化为当前时刻


def save_session(game_id: int, proc, exe_path: str):
    """启动成功即落会话：pid + exe 路径 + 进程创建时间 + 心跳。"""
    pid = getattr(proc, "pid", None)
    if pid is None:
        return   # 测试桩/异常对象无 pid：不存会话，不影响启动主流程
    d = _load_sessions()
    d[str(int(game_id))] = {"pid": pid, "exe": exe_path,
                            "create_time": _create_time_of(pid),
                            "last_seen": time.time()}
    _write_sessions(d)


def touch_session(game_id: int):
    """watch 线程每周期心跳：记录最后确认存活时刻（停机补记锚点）。"""
    d = _load_sessions()
    rec = d.get(str(int(game_id)))
    if rec:
        rec["last_seen"] = time.time()
        _write_sessions(d)


def clear_session(game_id: int):
    d = _load_sessions()
    if d.pop(str(int(game_id)), None) is not None:
        _write_sessions(d)


class _PsutilProc:
    """重连进程适配器：非 Popen 句柄，按 PID+create_time 盯活（防 PID 复用）。"""

    def __init__(self, pid, create_time):
        self.pid = int(pid)
        self._ct = float(create_time)

    def poll(self):
        try:
            import psutil
            p = psutil.Process(self.pid)
            if p.is_running() and abs(p.create_time() - self._ct) < 2:
                return None
        except Exception:
            pass
        return 0


def restore_sessions() -> list:
    """TGL 重启时恢复运行中游戏跟踪。

    返回 [(game_id, last_seen)]；命中进程已登记 _ACTIVE_PROCS（is_running 恢复），
    进程已退/信息不符的残留会话被清理。无 psutil 时降级为全部不恢复。"""
    d = _load_sessions()
    if not d:
        return []
    restored, changed = [], False
    for gid_s, rec in list(d.items()):
        try:
            import psutil
            pid, ct = int(rec["pid"]), float(rec["create_time"])
            exe = rec.get("exe") or ""
            p = psutil.Process(pid)
            ok = (p.is_running() and abs(p.create_time() - ct) < 2
                  and (not exe or os.path.normcase(p.exe()) == os.path.normcase(exe)))
        except Exception:
            ok = False
        if ok:
            _ACTIVE_PROCS[int(gid_s)] = _PsutilProc(pid, ct)
            restored.append((int(gid_s), float(rec.get("last_seen") or time.time())))
        else:
            d.pop(gid_s, None)
            changed = True
    if changed:
        _write_sessions(d)
    return restored
