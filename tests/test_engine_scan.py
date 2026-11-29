"""引擎识别 + 扫描器测试。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from tgl.core.engine_detect import detect_engine  # noqa: E402
from tgl.core.scanner import scan  # noqa: E402


def _mk(tmp_path, name, files=None, dirs=None):
    d = tmp_path / name
    d.mkdir()
    for sub, fs in (dirs or {}).items():
        sd = d / sub
        sd.mkdir(parents=True, exist_ok=True)
        for f in fs:
            (sd / f).write_text("x")
    for f in files or []:
        (d / f).write_text("x")
    return d


def test_rpgmaker_mv(tmp_path):
    d = _mk(tmp_path, "[2023-1-1][RPG][RJ123456]测试",
            files=["Game.rpgproject", "Game.exe"],
            dirs={"www": ["index.html"], "www/js": ["rmmv_scenes.js"]})
    assert detect_engine(str(d)) == "RPGMaker MV"


def test_rpgmaker_mz(tmp_path):
    d = _mk(tmp_path, "mz游戏",
            files=["Game.rpgproject"],
            dirs={"js": ["rmmz_core.js"]})
    assert detect_engine(str(d)) == "RPGMaker MZ"


def test_rpgmaker_vxace(tmp_path):
    d = _mk(tmp_path, "vxace游戏", files=["Game.exe", "Game.rgss3a"])
    assert detect_engine(str(d)) == "RPGMaker VX Ace"


def test_kirikiri(tmp_path):
    d = _mk(tmp_path, "kr游戏", files=["data.xp3", "BGI.exe"])
    assert detect_engine(str(d)) == "KiriKiri"


def test_unity(tmp_path):
    d = _mk(tmp_path, "unity游戏", files=["UnityPlayer.dll", "game_Data/level0"],
            dirs={"game_Data": []})
    assert detect_engine(str(d)) == "Unity"


def test_wolf(tmp_path):
    d = _mk(tmp_path, "wolf游戏", files=["Game.exe"],
            dirs={"Data/BasicData": ["a.csv"]})
    assert detect_engine(str(d)) == "Wolf RPG"


def test_unknown(tmp_path):
    d = _mk(tmp_path, "空目录")
    assert detect_engine(str(d)) == "未知"


def test_scan_whitelist_and_fields(tmp_path):
    root = tmp_path / "games"
    root.mkdir()
    _mk(root, "[2023-10-14][RPG][RJ299002]天堂地狱", files=["Game.exe"])
    _mk(root, "MTool_146F3A3F_不要分享", files=["MTool.exe"])
    _mk(root, "RPG存档修改器", files=["edit.exe"])
    entries = scan(str(root))
    assert len(entries) == 1
    e = entries[0]
    assert e.primary_code == "RJ299002"
    assert e.engine == "未知(exe)"
    assert "Game.exe" in e.exe_candidates
    assert e.date == "2023-10-14"
    # 自定义白名单
    entries2 = scan(str(root), whitelist=["RPG存档修改器"])
    assert len(entries2) == 1


def test_scan_size(tmp_path):
    root = tmp_path / "g2"
    root.mkdir()
    d = root / "[2023-1-1][RPG][RJ1]大小测试"
    d.mkdir()
    (d / "a.dat").write_bytes(b"0" * 1024)
    entries = scan(str(root))
    assert entries[0].size_bytes >= 1024
