"""引擎识别回归：2026-11-29 TCY 实测 257 款误判 Unreal（裸 .pak 触发）。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tgl.core.engine_detect import detect_engine


def _mk(root, files_dirs):
    d = os.path.join(root, "g")
    for item in files_dirs:
        full = os.path.join(d, item)
        if item.endswith("/") or item.endswith("\\"):
            os.makedirs(full, exist_ok=True)
        else:
            os.makedirs(os.path.dirname(full), exist_ok=True)
            open(full, "w").write("x")
    return d


def test_rpgmaker_extracted_with_stray_pak(tmp_path):
    """RPGMaker 提取版带裸 .pak → 必须判 RPGMaker 而非 Unreal。"""
    d = _mk(tmp_path, ["Game.exe", "Data/Actors.json", "video.pak"])
    assert detect_engine(d) == "RPGMaker MV/MZ"


def test_real_unreal(tmp_path):
    d = _mk(tmp_path, ["Engine/Binaries/x.exe", "Content/Paks/main.pak"])
    assert detect_engine(d) == "Unreal"


def test_mz(tmp_path):
    d = _mk(tmp_path, ["Game.rpgproject", "js/rmmz_scenes.js"])
    assert detect_engine(d) == "RPGMaker MZ"


def test_mv(tmp_path):
    d = _mk(tmp_path, ["Game.rpgproject", "www/js/rmmv_scenes.js"])
    assert detect_engine(d) == "RPGMaker MV"


def test_wolf(tmp_path):
    d = _mk(tmp_path, ["Game.exe", "Data/BasicData/x"])
    assert detect_engine(d) == "Wolf RPG"


def test_rpgmaker_web_export_mz(tmp_path):
    """网页导出（index.html + js/rmmz_*）→ MZ 而非 网页/HTML（TCY 实测 177 款误判）。"""
    d = _mk(tmp_path, ["index.html", "js/rmmz_scenes.js", "data/Map001.json"])
    assert detect_engine(d) == "RPGMaker MZ"


def test_rpgmaker_web_export_mv_www(tmp_path):
    d = _mk(tmp_path, ["www/index.html", "www/js/rmmv_plugins.js"])
    assert detect_engine(d) == "RPGMaker MV"
