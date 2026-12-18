"""数据层测试。"""
import concurrent.futures
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from tgl.core.db import GameDB  # noqa: E402
from tgl.core.scanner import ScanEntry  # noqa: E402


def _entry(tmp_path, name="game1"):
    d = tmp_path / name
    d.mkdir(exist_ok=True)
    e = ScanEntry(path=str(d), folder_name=name)
    e.codes = {"dlsite": ["RJ299002"], "pro": [], "steam": []}
    e.primary_code = "RJ299002"
    e.title = "测试游戏"
    e.date = "2023-10-14"
    e.genre_tags = ["RPG"]
    e.exe_candidates = ["Game.exe"]
    return e


def test_upsert_and_preserve_manual(tmp_path):
    db = GameDB(str(tmp_path / "db.sqlite"))
    e = _entry(tmp_path, "g1")
    gid = db.upsert_from_scan(e)
    db.set_rating(gid, 4)
    db.set_notes(gid, "好玩")
    db.set_cover(gid, "cover.jpg")
    # 二次扫描（模拟重扫）人工数据应保留
    gid2 = db.upsert_from_scan(_entry(tmp_path, "g1"))
    assert gid2 == gid
    g = db.get_game(gid)
    assert g["rating"] == 4 and g["notes"] == "好玩" and g["cover_path"] == "cover.jpg"
    assert g["codes"]["dlsite"] == ["RJ299002"]


def test_rating_bounds(tmp_path):
    db = GameDB(str(tmp_path / "db.sqlite"))
    gid = db.upsert_from_scan(_entry(tmp_path, "g"))
    for bad in (-1, 6):
        try:
            db.set_rating(gid, bad)
            assert False, "应拒绝非法评分"
        except AssertionError:
            pass


def test_list_order_and_stats(tmp_path):
    db = GameDB(str(tmp_path / "db.sqlite"))
    e1 = _entry(tmp_path, "a"); e1.date = "2024-01-01"; e1.size_bytes = 100
    e2 = _entry(tmp_path, "b"); e2.date = "2025-01-01"; e2.size_bytes = 200
    e2.engine = "Unity"; e2.genre_tags = ["Unity"]
    db.upsert_from_scan(e1)
    db.upsert_from_scan(e2)
    games = db.list_games("date DESC")
    assert games[0]["folder_name"] == "b"
    st = db.stats()
    assert st["total"] == 2 and st["total_bytes"] == 300
    assert st["engines"].get("Unity") == 1


def test_mark_missing(tmp_path):
    db = GameDB(str(tmp_path / "db.sqlite"))
    gid = db.upsert_from_scan(_entry(tmp_path, "gone"))
    db.mark_missing(gid)
    assert db.get_game(gid)["status"] == "missing"
    assert db.stats()["total"] == 0


def test_launch_mode_and_title(tmp_path):
    db = GameDB(str(tmp_path / "db.sqlite"))
    gid = db.upsert_from_scan(_entry(tmp_path, "g"))
    db.set_launch_mode(gid, "mtool")
    db.set_title_manual(gid, "手动标题")
    g = db.get_game(gid)
    assert g["launch_mode"] == "mtool" and g["title_manual"] == "手动标题"


def test_concurrent_get_game_reads_keep_query_and_fetch_in_one_lock(tmp_path):
    """封面墙并发读取不得错行、返回 None 或抛 sqlite3.InterfaceError。"""
    db = GameDB(str(tmp_path / "db.sqlite"))
    gid = db.upsert_from_scan(_entry(tmp_path, "concurrent"))
    path = str(tmp_path / "concurrent")

    def read(i):
        by_id = db.get_game(gid)
        by_path = db.get_game_by_path(path)
        assert by_id is not None and by_id["id"] == gid
        assert by_path is not None and by_path["id"] == gid
        assert db.get_game(gid + 1) is None

    # 修复前同一压力序列实测出现错行、None 与 InterfaceError。
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(read, range(400)))
