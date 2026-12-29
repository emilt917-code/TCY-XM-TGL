"""启动器测试（monkeypatch Popen，不真启动）。"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from tgl.core import launcher  # noqa: E402
from tgl.core.launcher import LaunchError, launch, resolve_exe  # noqa: E402


class FakeSettings:
    def __init__(self, mtool_path=""):
        self._m = mtool_path

    def get(self, key):
        return {"mtool_path": self._m}.get(key, "")


@pytest.fixture
def popen_spy(monkeypatch):
    calls = []

    def fake_popen(args, **kw):
        calls.append(args)
        return object()

    monkeypatch.setattr(launcher.subprocess, "Popen", fake_popen)
    return calls


def _game(tmp_path, exe="Game.exe", **fields):
    exe_full = tmp_path / exe
    exe_full.parent.mkdir(parents=True, exist_ok=True)
    exe_full.write_bytes(b"MZ")
    g = {"path": str(exe_full.parent), "exe_candidates": [exe],
         "exe_override": "", "launch_mode": "direct"}
    g.update(fields)
    return g


def test_resolve_direct(tmp_path):
    g = _game(tmp_path)
    assert resolve_exe(g) == os.path.join(g["path"], "Game.exe")


def test_resolve_override(tmp_path):
    g = _game(tmp_path, exe="Game.exe", exe_override="MyReal.exe")
    # override 相对游戏目录不存在时按字面返回（启动时报错兜底）
    assert resolve_exe(g) == "MyReal.exe"


def test_resolve_no_exe_raises(tmp_path):
    with pytest.raises(LaunchError):
        resolve_exe({"path": str(tmp_path), "exe_candidates": [],
                     "exe_override": ""})


def test_launch_direct(tmp_path, popen_spy):
    g = _game(tmp_path)
    msg = launch(g, FakeSettings())
    assert "direct" in msg
    assert popen_spy[0] == [os.path.join(g["path"], "Game.exe")]


def test_launch_mtool(tmp_path, popen_spy):
    mtool = tmp_path / "MTool.exe"
    mtool.write_bytes(b"MZ")
    g = _game(tmp_path, exe="Game.exe", launch_mode="mtool")
    msg = launch(g, FakeSettings(str(mtool)))
    assert "MTool" in msg
    assert popen_spy[0] == [str(mtool), os.path.join(g["path"], "Game.exe")]


def test_launch_mtool_not_configured(tmp_path):
    g = _game(tmp_path, exe="Game.exe", launch_mode="mtool")
    with pytest.raises(LaunchError):
        launch(g, FakeSettings(""))


def test_launch_exe_missing(tmp_path):
    g = {"path": str(tmp_path), "exe_candidates": [], "exe_override": "",
         "launch_mode": "direct"}
    with pytest.raises(LaunchError):
        launch(g, FakeSettings())


def test_steam_launch_uses_official_client_without_fake_process_success(tmp_path, monkeypatch):
    from tgl.core.launcher import effective_launch_mode
    g = _game(tmp_path, id=91, codes={"steam":["261550"],"dlsite":[],"pro":[]})
    opened=[];waiting=[]
    monkeypatch.setattr(launcher.sys,"platform","win32")
    monkeypatch.setattr(launcher.os,"startfile",lambda uri:opened.append(uri),raising=False)
    monkeypatch.setattr(launcher,"_watch_steam_process",lambda game,exe,callback:waiting.append(exe))
    msg=launch(g,FakeSettings())
    assert effective_launch_mode(g)=="steam"
    assert opened==["steam://rungameid/261550"]
    assert "已请求 Steam" in msg and "等待真实游戏进程" in msg
    assert waiting==[os.path.join(g["path"],"Game.exe")]
    # 显式原生 exe 保留诊断通道，不强行改走 Steam。
    g["exe_override"]="Game.exe"
    assert effective_launch_mode(g)=="direct"


def test_existing_process_wrapper_is_compatible_with_watch(tmp_path, monkeypatch):
    import time
    import psutil
    exe=str(tmp_path/'Game.exe');created=time.time()
    class Row:
        pid=456
        info={'exe':exe,'create_time':created}
    monkeypatch.setattr(psutil,'process_iter',lambda attrs:[Row()])
    class Existing:
        def __init__(self,pid): self.pid=pid
        def is_running(self): return True
        def create_time(self): return created
    monkeypatch.setattr(psutil,'Process',Existing)
    proc=launcher._find_steam_process(exe,created)
    assert proc is not None and proc.pid==456 and proc.poll() is None
    assert proc.exe==exe


def test_html_launcher_candidate_is_exact_name_and_does_not_steal_exe(tmp_path):
    from tgl.core.scanner import _exe_candidates
    (tmp_path / "Game.exe").write_bytes(b"MZ")
    (tmp_path / "readme.html").write_text("<p>manual</p>", encoding="utf-8")
    (tmp_path / "index.html").write_text("<p>index</p>", encoding="utf-8")
    (tmp_path / "GAMESTART.HTML").write_text("<p>start</p>", encoding="utf-8")
    (tmp_path / "note.html").write_text("<p>note</p>", encoding="utf-8")
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    (nested / "GameStart.html").write_text("<p>nested</p>", encoding="utf-8")
    deep = tmp_path / "a" / "b" / "c"
    deep.mkdir()
    (deep / "GameStart.html").write_text("<p>too deep</p>", encoding="utf-8")
    cands = _exe_candidates(str(tmp_path))
    assert cands[0] == "Game.exe"
    assert "GAMESTART.HTML" in cands
    assert os.path.join("a", "b", "GameStart.html") in cands
    assert all(not name.lower().endswith(("readme.html", "index.html", "note.html")) for name in cands)
    assert not any("c" + os.sep + "GameStart.html" in name for name in cands)
    only = tmp_path / "htmlonly"
    only.mkdir()
    (only / "GameStart.html").write_text("<p>only</p>", encoding="utf-8")
    (only / "manual.html").write_text("<p>no</p>", encoding="utf-8")
    assert _exe_candidates(str(only)) == ["GameStart.html"]


def test_html_launch_uses_association_not_popen(tmp_path, monkeypatch):
    html = tmp_path / "readme.html"
    html.write_text("<p>manual</p>", encoding="utf-8")
    g = {"id": 7, "path": str(tmp_path), "exe_candidates": [],
         "exe_override": "readme.html", "launch_mode": "direct"}
    opened = []
    monkeypatch.setattr(launcher, "_open_associated", lambda path: opened.append(path))
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(AssertionError("html 不能当 exe 拉起")))
    msg = launch(g, FakeSettings())
    assert opened == [str(html)]
    assert "系统关联" in msg and "不统计浏览器时长" in msg
    assert launcher.take_untracked_launch(7) is True
    assert launcher.take_untracked_launch(7) is False


def test_html_launch_rejects_mtool_and_outside_path(tmp_path, monkeypatch):
    html = tmp_path / "game" / "GameStart.html"
    html.parent.mkdir()
    html.write_text("<p>start</p>", encoding="utf-8")
    mtool = tmp_path / "MTool.exe"
    mtool.write_bytes(b"MZ")
    g = {"path": str(html.parent), "exe_candidates": ["GameStart.html"],
         "exe_override": "", "launch_mode": "mtool"}
    with pytest.raises(LaunchError, match="不能交给 MTool"):
        launch(g, FakeSettings(str(mtool)))
    outside = tmp_path / "outside.html"
    outside.write_text("<p>no</p>", encoding="utf-8")
    g["launch_mode"] = "direct"
    g["exe_override"] = str(outside)
    monkeypatch.setattr(launcher, "_open_associated", lambda path: (_ for _ in ()).throw(AssertionError("目录外不应打开")))
    with pytest.raises(LaunchError, match="游戏目录内"):
        launch(g, FakeSettings())


def test_associated_open_keeps_file_directory_as_cwd(tmp_path, monkeypatch):
    html = tmp_path / "GameStart.html"
    html.write_text("<p>start</p>", encoding="utf-8")
    calls = []
    monkeypatch.setattr(launcher.sys, "platform", "darwin")
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda args, **kw: calls.append((args, kw)))
    launcher._open_associated(str(html))
    assert calls == [( ["open", str(html)], {"cwd": str(tmp_path)} )]


def test_mtool_spawn_failure_is_a_visible_launch_error(tmp_path, monkeypatch):
    mtool = tmp_path / "MTool.exe"
    mtool.write_bytes(b"MZ")
    g = _game(tmp_path, exe="Game.exe", launch_mode="mtool")
    def boom(*args, **kwargs):
        raise OSError("[WinError 6] The handle is invalid")
    monkeypatch.setattr(launcher.subprocess, "Popen", boom)
    with pytest.raises(LaunchError, match="无法启动"):
        launch(g, FakeSettings(str(mtool)))


def test_spawn_env_removes_frozen_extract_dir(tmp_path, monkeypatch):
    pack = tmp_path / "pack"
    other = tmp_path / "other"
    pack.mkdir(); other.mkdir()
    monkeypatch.setattr(launcher.sys, "_MEIPASS", str(pack), raising=False)
    monkeypatch.setenv("PATH", os.pathsep.join([str(pack), str(other)]))
    env = launcher._spawn_env()
    parts = [os.path.normcase(os.path.abspath(p)) for p in env["PATH"].split(os.pathsep) if p]
    assert os.path.normcase(str(other)) in parts
    assert os.path.normcase(str(pack)) not in parts


def test_shell_execute_sets_working_directory(monkeypatch):
    import ctypes
    seen = {}

    class Shell:
        def ShellExecuteW(self, *args):
            seen["args"] = args
            return 42

    monkeypatch.setattr(ctypes, "windll", type("W", (), {"shell32": Shell()})(), raising=False)
    launcher._shell_execute(r"C:\game\GameStart.html", r"C:\game")
    hwnd, verb, path, params, folder, show = seen["args"]
    assert verb == "open" and path.endswith("GameStart.html")
    assert params is None and folder == r"C:\game" and show == 1
    seen.clear()

    class Fail:
        def ShellExecuteW(self, *args):
            return 2

    monkeypatch.setattr(ctypes, "windll", type("W", (), {"shell32": Fail()})(), raising=False)
    with pytest.raises(LaunchError, match="系统无法打开"):
        launcher._shell_execute(r"C:\game\GameStart.html", r"C:\game")


def test_steam_process_matches_actual_candidate_not_arbitrary_process(tmp_path, monkeypatch):
    import time
    import psutil
    main=_game(tmp_path)
    actual=tmp_path/'Launcher.exe';actual.write_bytes(b'MZ')
    class Row:
        pid=456
        info={'exe':str(actual),'create_time':time.time()-1}
    monkeypatch.setattr(psutil,'process_iter',lambda attrs:[Row()])
    proc=launcher._find_steam_process(str(tmp_path/'Game.exe'),time.time(),[str(tmp_path/'Game.exe'),str(actual)])
    assert proc.pid==456 and proc.exe==str(actual)
