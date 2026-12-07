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
