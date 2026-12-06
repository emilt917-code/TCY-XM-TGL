"""目录改名找回测试（TCY 2026-12-05 拍板集成；spike 14 场景转 pytest + 端到端）。"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from tgl.core import recovery  # noqa: E402
from tgl.core.codes import extract_codes  # noqa: E402
from tgl.core.scanner import scan  # noqa: E402


def M(mid, folder):
    return {"id": mid, "folder_name": folder, "codes": extract_codes(folder)}


def E(folder):
    return {"path": folder, "folder_name": folder, "codes": extract_codes(folder)}


def test_decide_scenarios():
    """spike 14 场景：一对一 auto / 冲突 queue / 轮次衔接 / 防护（spike VALIDATED 同套语料）。"""
    # 有码一对一 → auto
    r = recovery.decide([M(1, "[2024][RPG][RJ01773277]某游戏 5.11G")],
                        [E("[261205][SLG][RJ01773277]某游戏改名")])
    assert r["[261205][SLG][RJ01773277]某游戏改名"] == ("auto", 1)
    # 两个 missing 同码 → queue
    r = recovery.decide([M(1, "[2024][RJ01773277]版本A"), M(2, "[2025][RJ01773277]版本B")],
                        [E("[261205][RJ01773277]新目录")])
    assert r["[261205][RJ01773277]新目录"][0] == "queue"
    # 一个 missing 被两个新目录命中 → 双 queue
    r = recovery.decide([M(1, "[2024][RJ01773277]某游戏")],
                        [E("[261205][RJ01773277]目录甲"), E("[261206][RJ01773277]目录乙")])
    assert r["[261205][RJ01773277]目录甲"][0] == "queue"
    assert r["[261206][RJ01773277]目录乙"][0] == "queue"
    # 无码目录名精确 → auto
    r = recovery.decide([M(1, "某无码游戏目录")], [E("某无码游戏目录")])
    assert r["某无码游戏目录"] == ("auto", 1)
    # 无码标题归一化（日期/版本变化）→ auto
    r = recovery.decide([M(1, "[2024-4-26][ACT]脳筋巫女カンナ 体験版 Ver.0.3.0")],
                        [E("[261204][ACT官中]脳筋巫女カンナ 体験版")])
    assert r["[261204][ACT官中]脳筋巫女カンナ 体験版"] == ("auto", 1)
    # 无码标题完全不同 → none
    r = recovery.decide([M(1, "[2024][ACT]迷宮堕落譚")], [E("[261204][RPG]RIALIVE Beta 2.0")])
    assert r["[261204][RPG]RIALIVE Beta 2.0"] == ("none", None)
    # RJ 相同日期前缀大变 → auto（码优先）
    r = recovery.decide([M(1, "[2024-4-26][RJ01228382]脳筋巫女カンナ 142M")],
                        [E("[261204][RJ01228382]随便改的名字")])
    assert r["[261204][RJ01228382]随便改的名字"] == ("auto", 1)
    # TCY 实测 Roshutsu&H 案例
    r = recovery.decide([M(833, "[261204][SLG官中][RJ01773277][塩糖俵]Roshutsu & H 5.11G")],
                        [E("[261205][SLG官中][RJ01773277][塩糖俵]Roshutsu & H 正式版")])
    assert r["[261205][SLG官中][RJ01773277][塩糖俵]Roshutsu & H 正式版"] == ("auto", 833)
    # 裸日期数字不形成码交集 → none（a2689d9 防护）
    r = recovery.decide([M(1, "[261202][ACT]迷宮堕落譚")], [E("[261202][RPG]dungeon keep her")])
    assert r["[261202][RPG]dungeon keep her"] == ("none", None)
    # 多码 missing，新目录只带其一 → auto
    r = recovery.decide([M(1, "[2023][RJ305687+RJ411830]モニカ 本体+追加")],
                        [E("[261204][RJ411830]追加パッチ单独")])
    assert r["[261204][RJ411830]追加パッチ单独"] == ("auto", 1)
    # 原样目录（码+名全同）→ auto
    r = recovery.decide([M(1, "[2024][RJ01773277]某游戏")], [E("[2024][RJ01773277]某游戏")])
    assert r["[2024][RJ01773277]某游戏"] == ("auto", 1)
    # 标题键多候选 → queue
    r = recovery.decide([M(1, "[2024]某游戏"), M(2, "[2025]某游戏")], [E("[261204]某游戏")])
    assert r["[261204]某游戏"][0] == "queue"
    # S13 边界：简化改名剥版本字样 → none（保守不找回）
    r = recovery.decide([M(1, "[2024]某游戏 体験版"), M(2, "[2025]某游戏 正式版")],
                        [E("[261204]某游戏")])
    assert r["[261204]某游戏"] == ("none", None)


def _mk_app(tmp_path):
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    app.config["TESTING"] = True
    return app, app.config["DB"], app.config["SETTINGS"]


def _run_scan(db, st):
    from tgl.core.scan_runner import ScanRunner
    runner = ScanRunner(db, st)
    runner.start(force=True)
    for _ in range(200):
        if not runner.running:
            break
        time.sleep(0.05)
    assert not runner.running


def test_scan_rename_recovery_e2e(tmp_path):
    """端到端：改名重扫 auto 找回——人工数据保留、旧记录删除、只剩一条。"""
    app, db, st = _mk_app(tmp_path)
    games = tmp_path / "games"
    d = games / "[2024][RJ01773277]某游戏"
    d.mkdir(parents=True)
    (d / "Game.exe").write_bytes(b"MZ")
    st.update(scan_root=str(games))
    gid = db.upsert_from_scan(scan(str(games))[0])
    db.set_rating(gid, 5)
    db._set(gid, notes="我的备注", play_seconds=3600)
    d.rename(games / "[261205][RJ01773277]某游戏改名")
    _run_scan(db, st)
    gs = db.list_games()
    assert len(gs) == 1
    g = gs[0]
    assert g["path"].endswith("某游戏改名")
    assert g["rating"] == 5 and g["notes"] == "我的备注"
    assert g["play_seconds"] == 3600 and g["status"] != "missing"


def test_scan_rename_queue_and_confirm(tmp_path, monkeypatch):
    """冲突进待确认队列 → 设置页可见 → 人工确认合并 → 队列与页面同步移除。"""
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path))
    app, db, st = _mk_app(tmp_path)
    games = tmp_path / "games"
    for name in ("[2024][RJ01773277]版本A", "[2025][RJ01773277]版本B"):
        d = games / name
        d.mkdir(parents=True)
        (d / "Game.exe").write_bytes(b"MZ")
    st.update(scan_root=str(games))
    entries = scan(str(games))
    gid_a = db.upsert_from_scan(next(e for e in entries if "版本A" in e.folder_name))
    gid_b = db.upsert_from_scan(next(e for e in entries if "版本B" in e.folder_name))
    db.set_rating(gid_a, 4)
    db.set_rating(gid_b, 2)
    # A/B 都改名 → 两条 missing 同码，两个新目录都多候选 → queue
    (games / "[2024][RJ01773277]版本A").rename(games / "[261205][RJ01773277]新目录甲")
    (games / "[2025][RJ01773277]版本B").rename(games / "[261206][RJ01773277]新目录乙")
    _run_scan(db, st)
    q = recovery.load_queue()
    assert len(q) == 2   # 甲/乙各一条待确认
    new_g = db.get_game_by_path(str(games / "[261205][RJ01773277]新目录甲"))
    assert new_g is not None
    c = app.test_client()
    # 页面实测：有冲突才出现队列，两个候选都能在下拉框选择
    html = c.get("/settings").get_data(as_text=True)
    assert "待确认找回（2）" in html
    assert f'id="recover-sel-{new_g["id"]}"' in html
    assert f'value="{gid_a}"' in html and f'value="{gid_b}"' in html
    r = c.post("/api/recover_confirm",
               data={"new_id": new_g["id"], "old_id": gid_a})
    assert r.get_json()["ok"] is True
    assert db.get_game(gid_a) is None            # 旧 A 已删
    merged = db.get_game(new_g["id"])
    assert merged["rating"] == 4                  # A 的评分迁入
    assert len(recovery.load_queue()) == 1        # 队列只剩乙
    assert "待确认找回（1）" in c.get("/settings").get_data(as_text=True)
    # 忽略乙 → 队列清空且乙保持独立，页面不再显示队列
    new_g2 = db.get_game_by_path(str(games / "[261206][RJ01773277]新目录乙"))
    c.post("/api/recover_dismiss", data={"new_id": new_g2["id"]})
    assert recovery.load_queue() == []
    assert db.get_game(new_g2["id"]) is not None
    assert db.get_game(gid_b) is not None         # B 未被误合并
    assert "待确认找回（" not in c.get("/settings").get_data(as_text=True)
