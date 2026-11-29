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
