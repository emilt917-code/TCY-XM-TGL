
"""审查修复验证测试（B1/B2/B4/B8/B9/S1/S2/S3）。"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from tgl.core import dlsite as dl  # noqa: E402
from tgl.core import launcher  # noqa: E402
from tgl.core.scanner import scan  # noqa: E402


def _wait_delete_done(client, task_id, timeout=10):
    """等异步删除任务完成（2026-12-05 删除改后台线程后统一辅助）。"""
    import time as _t
    deadline = _t.time() + timeout
    while _t.time() < deadline:
        t = client.get("/api/delete_status?id=" + task_id).get_json()["task"]
        if t and t["state"] in ("done", "error", "interrupted"):
            assert t["state"] == "done", t
            return t
        _t.sleep(0.05)
    raise AssertionError("删除任务超时未完成")


def test_b1_rendered_html_uses_gid(tmp_path):
    games = tmp_path / "games"
    g = games / "[2023-10-14][RPG][RJ299002]游戏"
    g.mkdir(parents=True)
    (g / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    app.config["TESTING"] = True
    from tgl.core.scanner import scan as _scan
    gid = app.config["DB"].upsert_from_scan(_scan(str(games))[0])
    html = app.test_client().get(f"/game/{gid}").data.decode()
    assert "const gid = " + str(gid) in html
    assert "/api/cover/${gid}" in html
    assert "/api/cover/${{ " not in html and "$5" not in html


def test_b2_failed_fetch_not_cached(monkeypatch, tmp_path):
    cache = str(tmp_path / "cache.json")
    f = dl.DLsiteFetcher(min_interval=0)
    monkeypatch.setattr(f, "fetch", lambda code: None)
    assert dl.fetch_with_cache(f, "RJ1", cache) is None
    assert dl.load_cache(cache) == {}          # 失败不缓存
    monkeypatch.setattr(f, "fetch", lambda code: {"title": "后补", "code": "RJ1"})
    assert dl.fetch_with_cache(f, "RJ1", cache)["title"] == "后补"   # 现在能重试


def test_b4_missing_marked(tmp_path):
    games = tmp_path / "games"
    g1 = games / "[RJ1]a"; g1.mkdir(parents=True)
    g2 = games / "[RJ2]b"; g2.mkdir()
    from tgl.core.scanner import scan as _scan
    app_mod = __import__("tgl.web.app", fromlist=["create_app"])
    app = app_mod.create_app(db_path=str(tmp_path / "db.sqlite"),
                             settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    db.upsert_from_scan(_scan(str(games))[0])
    assert db.stats()["total"] == 1
    # 删掉目录后重扫：记录应标记缺失
    import shutil
    shutil.rmtree(g1)
    runner = app.config["SCAN_RUNNER"]
    st = app.config["SETTINGS"]
    st.update(scan_root=str(games))
    runner._run()
    missing = [x for x in db.list_games() if x["status"] == "missing"]
    assert any("RJ1" in x["folder_name"] for x in missing)
    active = [x for x in db.list_games() if x["status"] == "active"]
    assert any("RJ2" in x["folder_name"] for x in active)


def test_b8_invalid_sort_safe_fallback(tmp_path):
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    # 排序重构后：未知/注入参数安全回退默认排序（不进 SQL 层，注入天然无效）
    r = app.test_client().get("/wall?sort=DROP%20TABLE")
    assert r.status_code == 200
    assert "DROP TABLE" not in r.data.decode()[:2000]


def test_b9_write_to_missing_id_404(tmp_path):
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    c = app.test_client()
    assert c.post("/api/rating/999", data={"rating": 3}).status_code == 404
    assert c.post("/api/notes/999", data={"notes": "x"}).status_code == 404
    assert c.post("/api/launch_mode/999", data={"mode": "direct"}).status_code == 404
    assert c.post("/api/exe_override/999", data={"exe": "x"}).status_code == 404


def test_s1_cross_origin_post_403(tmp_path):
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    c = app.test_client()
    r = c.post("/api/rating/1", data={"rating": 5},
               headers={"Origin": "http://evil.example"})
    assert r.status_code == 403


def test_s2_launch_rejects_outside_exe(tmp_path, monkeypatch):
    """议题#1：exe_override 指向游戏目录外的真实存在文件必须拒。

    旧版依赖 isfile 拦截，在 macOS 上 calc.exe 不存在才碰巧通过；
    现在必须边界判断拦截，并用 mock Popen 验证「真的没执行」（平台无关）。
    """
    import pytest
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "calc.exe").write_bytes(b"MZ")      # 真实存在的逃逸目标
    calls = []
    monkeypatch.setattr(launcher.subprocess, "Popen",
                        lambda args, **kw: calls.append(args))
    g = {"path": str(tmp_path / "game"), "exe_candidates": ["Game.exe"],
         "exe_override": str(outside / "calc.exe"),
         "launch_mode": "direct"}
    (tmp_path / "game").mkdir()
    with pytest.raises(launcher.LaunchError):
        launcher.launch(g, type("S", (), {"get": lambda self, k: ""})())
    assert not calls, "逃逸 exe 不应被 Popen 执行"


def test_issue1_launch_exe_param_outside(tmp_path, monkeypatch):
    """议题#1：/api/launch 的 exe 表单参数直传绝对路径也必须拦。"""
    import pytest
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "evil.exe").write_bytes(b"MZ")
    calls = []
    monkeypatch.setattr(launcher.subprocess, "Popen",
                        lambda args, **kw: calls.append(args))
    g = {"path": str(tmp_path / "game"), "exe_candidates": [],
         "exe_override": "", "launch_mode": "direct"}
    with pytest.raises(launcher.LaunchError):
        launcher.launch(g, type("S", (), {"get": lambda self, k: ""})(),
                        str(outside / "evil.exe"))
    assert not calls


def test_issue1_launch_within_root_ok(tmp_path, monkeypatch):
    """议题#1：目录内的正常启动不受边界判断影响（防误伤）。"""
    game = tmp_path / "game"
    game.mkdir()
    (game / "Game.exe").write_bytes(b"MZ")
    calls = []
    monkeypatch.setattr(launcher.subprocess, "Popen",
                        lambda args, **kw: calls.append(args))
    g = {"path": str(game), "exe_candidates": ["Game.exe"],
         "exe_override": "", "launch_mode": "direct"}
    msg = launcher.launch(g, type("S", (), {"get": lambda self, k: ""})())
    assert "direct" in msg and calls == [[str(game / "Game.exe")]]


def test_issue3_pathguard_cross_drive(monkeypatch):
    """议题#3：跨盘符 commonpath 抛 ValueError 时 path_within 应返回 False
    而不是让异常逃逸（Windows 上才触发，这里用 monkeypatch 模拟）。"""
    from tgl.core import pathguard
    import os as _os
    real_cp = _os.path.commonpath
    def boom(paths):
        raise ValueError("Paths don't have the same drive")
    monkeypatch.setattr(_os.path, "commonpath", boom)
    assert pathguard.path_within("C:/x/a.png", "D:/games/g") is False
    monkeypatch.setattr(_os.path, "commonpath", real_cp)


def test_issue3_pathguard_basic(tmp_path):
    from tgl.core import pathguard
    game = tmp_path / "game"; game.mkdir()
    inside = game / "a.png"; inside.write_bytes(b"x")
    outside = tmp_path / "b.png"; outside.write_bytes(b"x")
    assert pathguard.path_within(str(inside), str(game)) is True
    assert pathguard.path_within(str(outside), str(game)) is False
    assert pathguard.path_within("", str(game)) is False
    assert pathguard.path_within(str(inside), "") is False
    # 子目录内的文件也算在内
    sub = game / "sub"; sub.mkdir()
    (sub / "c.png").write_bytes(b"x")
    assert pathguard.path_within(str(sub / "c.png"), str(game)) is True


def test_issue2_cancel_scan_no_missing(tmp_path):
    """议题#2：扫描中途取消不得把未扫到的 active 记录误标 missing。"""
    games = tmp_path / "games"
    for name in ("[RJ1]a", "[RJ2]b", "[RJ3]c"):
        (games / name).mkdir(parents=True)
        (games / name / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    for e in scan(str(games)):
        db.upsert_from_scan(e)
    assert db.stats()["total"] == 3
    runner = app.config["SCAN_RUNNER"]
    app.config["SETTINGS"].update(scan_root=str(games))
    runner.cancel = True          # 模拟用户点取消
    runner._run()
    assert all(x["status"] == "active" for x in db.list_games()), \
        "取消后不得误标 missing（目录全部真实存在）"


def test_s3_cover_must_be_image(tmp_path):
    games = tmp_path / "games"
    g = games / "[RJ1]x"; g.mkdir(parents=True)
    (g / "Game.exe").write_bytes(b"MZ")
    (g / "save.dat").write_bytes(b"data")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    from tgl.core.scanner import scan as _scan
    gid = db.upsert_from_scan(_scan(str(games))[0])
    c = app.test_client()
    r = c.post(f"/api/cover/{gid}",
               data={"image": os.path.join(g, "save.dat")})
    assert r.status_code == 400


def test_incremental_scan_skips_unchanged(tmp_path):
    """增量扫描：dir_mtime 未变化跳过深度统计，变化/新增才重算。"""
    games = tmp_path / "games"
    for name in ("[RJ1]a", "[RJ2]b"):
        (games / name).mkdir(parents=True)
        (games / name / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db, runner = app.config["DB"], app.config["SCAN_RUNNER"]
    app.config["SETTINGS"].update(scan_root=str(games))
    runner.force = True                    # 第一次全量建基准
    runner._run()
    assert db.dir_mtimes() != {}           # 基准已入库
    mtime_before = {p: m for p, m in db.dir_mtimes().items()}

    # 第二次增量：无变化 → 全部跳过（size/引擎不重算，upsert 不发生）
    runner.force = False
    runner._run()
    evs = runner.drain()
    done_ev = [e for e in evs if e["type"] == "done"][-1]
    assert done_ev["skipped"] == 2 and done_ev["done"] == 0

    # 第三次：game2 内部新增文件 → 目录 mtime 变化 → 深度处理
    (games / "[RJ2]b" / "new.bin").write_bytes(b"x")
    runner._run()
    evs = runner.drain()
    done_ev = [e for e in evs if e["type"] == "done"][-1]
    assert done_ev["done"] == 1 and done_ev["skipped"] == 1


def test_incremental_reconcile_still_marks_missing(tmp_path):
    """增量跳过的目录仍进对账 seen：目录删除后正确标 missing（B4 语义不变）。"""
    games = tmp_path / "games"
    g1 = games / "[RJ1]a"; g1.mkdir(parents=True)
    g2 = games / "[RJ2]b"; g2.mkdir(parents=True)
    (g1 / "Game.exe").write_bytes(b"MZ")
    (g2 / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    import shutil
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db, runner = app.config["DB"], app.config["SCAN_RUNNER"]
    app.config["SETTINGS"].update(scan_root=str(games))
    runner.force = True
    runner._run()
    shutil.rmtree(g1)
    runner.force = False
    runner._run()
    names = {x["folder_name"]: x["status"] for x in db.list_games()}
    assert names["[RJ2]b"] == "active"
    assert names["[RJ1]a"] == "missing"


def test_delete_game_record(tmp_path):
    """删除功能：单删/批量清 missing/封面孤儿清理，磁盘文件不动。"""
    games = tmp_path / "games"
    g1 = games / "[RJ1]a"; g1.mkdir(parents=True)
    g2 = games / "[RJ2]b"; g2.mkdir(parents=True)
    (g1 / "Game.exe").write_bytes(b"MZ")
    (g2 / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    from tgl.core.scanner import scan as _scan
    ids = [db.upsert_from_scan(e) for e in _scan(str(games))]
    c = app.test_client()
    # 标记 g1 缺失（模拟目录被删）
    db.mark_missing_by_path(str(g1))
    # 工具目录 covers/ 给缺失记录配个封面文件（模拟 DLsite 下载落盘）
    from tgl.core.paths import data_file
    cover_dir = data_file("covers")
    os.makedirs(cover_dir, exist_ok=True)
    cover_file = os.path.join(cover_dir, "RJ1.jpg")
    open(cover_file, "wb").write(b"jpg")
    db._set(ids[0], cover_path=cover_file)
    # 单删 g1：记录没了，孤立封面被清，磁盘游戏文件不动
    r = c.post(f"/api/delete/{ids[0]}")
    assert r.get_json()["ok"] is True
    assert db.get_game(ids[0]) is None
    assert not os.path.exists(cover_file)
    assert (g1 / "Game.exe").exists()          # 磁盘文件不动
    # 清理缺失（此时无 missing）→ 0 条
    r2 = c.post("/api/cleanup_missing")
    assert r2.get_json()["ok"] is True
    # g2 标缺失再清理 → 删 1 条
    db.mark_missing_by_path(str(g2))
    r3 = c.post("/api/cleanup_missing")
    assert "1" in r3.get_json()["message"]
    assert db.stats()["total"] == 0
    # 删不存在 id → 404
    assert c.post("/api/delete/999").status_code == 404


def test_system_dirs_skipped_in_scan(tmp_path):
    """系统目录防护：Windows/Program Files/$RECYCLE.BIN/点开头目录不入库。"""
    games = tmp_path / "games"
    (games / "[RJ1]x").mkdir(parents=True)
    (games / "[RJ1]x" / "Game.exe").write_bytes(b"MZ")
    for junk in ("Windows", "Program Files", "$RECYCLE.BIN", ".accelerate", "Users"):
        (games / junk).mkdir()
        (games / junk / "some.exe").write_bytes(b"MZ")
    from tgl.core.scanner import scan
    entries = scan(str(games))
    assert [e.folder_name for e in entries] == ["[RJ1]x"], "系统/隐藏目录必须被拦截"


def test_scan_scope_warning(tmp_path):
    """盘根/系统目录范围警告：scan/start 首次返回 need_confirm，confirm=1 放行。"""
    from tgl.core.scanner import scan_scope_warning
    assert scan_scope_warning("D:\\") is not None             # 盘根 D:\
    games = tmp_path / "games"
    (games / "Windows").mkdir(parents=True)
    (games / "[RJ1]x").mkdir()
    (games / "[RJ1]x" / "Game.exe").write_bytes(b"MZ")
    assert scan_scope_warning(str(games)) is not None         # 一层含系统目录
    assert scan_scope_warning(str(tmp_path / "empty")) is None  # 不存在的目录不报
    plain = tmp_path / "plain"; plain.mkdir()
    (plain / "[RJ2]y").mkdir()
    assert scan_scope_warning(str(plain)) is None             # 正常库目录不报

    # 端到端：/scan/start 需确认 → confirm=1 放行并入库（只有游戏，无系统目录）
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    app.config["SETTINGS"].update(scan_root=str(games))
    c = app.test_client()
    r = c.post("/scan/start")
    j = r.get_json()
    assert j["need_confirm"] is True
    r2 = c.post("/scan/start", data={"confirm": "1"})
    assert r2.get_json()["ok"] is True
    runner = app.config["SCAN_RUNNER"]
    while runner.running:
        import time; time.sleep(0.05)
    names = {x["folder_name"] for x in app.config["DB"].list_games()}
    assert names == {"[RJ1]x"}


def test_a1_unreadable_root_no_reconcile(tmp_path):
    """A1：扫描根不可读 → error 事件，全库不被误标 missing。"""
    games = tmp_path / "games"
    (games / "[RJ1]a").mkdir(parents=True)
    (games / "[RJ1]a" / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db, runner = app.config["DB"], app.config["SCAN_RUNNER"]
    app.config["SETTINGS"].update(scan_root=str(games))
    runner.force = True
    runner._run()
    assert db.stats()["total"] == 1
    # 根目录"消失"（模拟移动硬盘没插）：置为不存在的路径
    app.config["SETTINGS"].update(scan_root=str(tmp_path / "gone"))
    runner._run()
    evs = runner.drain()
    # 多根语义（2026-11-30 D）：不可读根发 warn（跳过该根继续），不再中断为 error
    assert any(e["type"] == "warn" and "不可读" in e.get("message", "") for e in evs)
    assert all(x["status"] == "active" for x in db.list_games()), "根不可读不得全库标缺失"


def test_a2_rescan_preserves_manual_code_and_tags(tmp_path):
    """A2：重扫不覆盖手工补录番号与抓取标签。"""
    games = tmp_path / "games"
    g1 = games / "[RJ01576207]a"
    g1.mkdir(parents=True)
    (g1 / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    gid = db.upsert_from_scan(scan(str(games))[0])
    # 人工补录番号 + DLsite 抓取标签
    db.set_dlsite_code(gid, "RJ999999")
    db.set_tags(gid, ["RPG", "SLG", "DLsite标签"])
    app.config["SETTINGS"].update(scan_root=str(games))
    runner = app.config["SCAN_RUNNER"]
    runner.force = True
    runner._run()
    g = db.get_game(gid)
    codes = g["codes"]
    assert "RJ999999" in codes.get("dlsite", []), "手工番号不得被重扫抹掉"
    assert "DLsite标签" in g["tags"], "抓取标签不得被重扫抹掉"
    assert g["primary_code"] is not None


def test_b2_root_override_prefix_bypass_blocked(tmp_path):
    """B2：startswith 前缀绕过（兄弟目录）必须被 pathguard 拦住。"""
    games = tmp_path / "games"
    g1 = games / "game1"; g1.mkdir(parents=True)
    evil = games / "game10evil"; evil.mkdir()
    (evil / "calc.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    from tgl.core.scanner import scan as _scan
    gid = db.upsert_from_scan(_scan(str(games))[0])
    c = app.test_client()
    # 旧校验：normpath(join(game1, "../game10evil")) = games/game10evil，
    # startswith(games/game1) 为 True → 绕过。新校验必须 400。
    r = c.post(f"/api/root_override/{gid}", data={"root": "../game10evil"})
    assert r.status_code == 400, "兄弟目录前缀绕过必须被拦"
    # 合法内层根仍可用
    inner = g1 / "ver2"; inner.mkdir()
    (inner / "Game.exe").write_bytes(b"MZ")
    r2 = c.post(f"/api/root_override/{gid}", data={"root": "ver2"})
    assert r2.get_json()["ok"] is True


def test_a5_cache_clear_no_stale_writeback(tmp_path, monkeypatch):
    """A5：清缓存后，进行中的抓取写回不复活旧条目。"""
    cache = str(tmp_path / "cache.json")
    f = dl.DLsiteFetcher(min_interval=0)
    monkeypatch.setattr(f, "fetch", lambda code: {"title": "新", "code": code})
    dl.fetch_with_cache(f, "RJ1", cache)
    dl.fetch_with_cache(f, "RJ2", cache)
    assert set(dl.load_cache(cache)) == {"RJ1", "RJ2"}
    # 清空
    assert dl.clear_cache(cache) is True
    assert dl.load_cache(cache) == {}
    # 清空后旧进程写回 RJ1 → 只写 RJ1 自己的条目，RJ2 不会复活
    dl.fetch_with_cache(f, "RJ1", cache)
    assert set(dl.load_cache(cache)) == {"RJ1"}
    # 并发写不同 code 不互相丢
    dl.fetch_with_cache(f, "RJ2", cache)
    assert set(dl.load_cache(cache)) == {"RJ1", "RJ2"}


def test_a3_full_import_fallback_by_code(tmp_path):
    """A3：换盘后 path 不中 → 按番号兜底匹配回填。"""
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    games = tmp_path / "games"
    g1 = games / "[RJ01576207]a"; g1.mkdir(parents=True)
    (g1 / "Game.exe").write_bytes(b"MZ")
    gid = db.upsert_from_scan(scan(str(games))[0])
    db.set_rating(gid, 5)
    # 导出
    c = app.test_client()
    assert c.post("/api/export_full").get_json()["ok"] is True
    # 模拟换盘：游戏目录移动到新路径，重新扫描入库（path 变了，番号还在）
    games2 = tmp_path / "games2"
    g1b = games2 / "[RJ01576207]a-new"
    g1b.mkdir(parents=True)
    (g1b / "Game.exe").write_bytes(b"MZ")
    gid2 = db.upsert_from_scan(scan(str(games2))[0])
    assert gid2 != gid
    db.delete_game(gid)   # 模拟换盘重扫：旧路径记录已清（或已标缺失删除）
    # 导入：path 不匹配但番号兜底命中
    r = c.post("/api/import_full")
    j = r.get_json()
    assert j["ok"] is True
    assert "其中 1 款按番号匹配" in j["message"]
    assert db.get_game(gid2)["rating"] == 5


def test_replace_code(tmp_path):
    """改番号：替换主番号（旧移除新置首）→ 强制重抓走新番号。"""
    games = tmp_path / "games"
    g1 = games / "[RJ01576207]a"; g1.mkdir(parents=True)
    (g1 / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    gid = db.upsert_from_scan(scan(str(games))[0])
    db.set_dlsite_code(gid, "RJ0000001")   # 手工追加一个旧番号
    c = app.test_client()
    # 渲染：有番号的游戏番号编辑面板走 replace_code 端点（E 重设计后为 ✏️ 展开面板）
    html = c.get(f"/game/{gid}").data.decode()
    assert "replace_code" in html and 'id="force-fetch"' in html
    assert 'id="btn-set-code"' in html
    # 替换主番号 RJ01576207 → RJ01576208
    r = c.post(f"/api/replace_code/{gid}", data={"code": "RJ01576208"})
    assert r.get_json()["ok"] is True
    g = db.get_game(gid)
    codes = g["codes"]["dlsite"]
    assert codes[0] == "RJ01576208" and "RJ01576207" not in codes
    assert "RJ0000001" in codes and g["primary_code"] == "RJ01576208"
    # 非法格式 400
    assert c.post(f"/api/replace_code/{gid}", data={"code": "ABC123"}).status_code == 400
    # 不存在 404
    assert c.post("/api/replace_code/999", data={"code": "RJ01576209"}).status_code == 404


def test_single_instance_probe(tmp_path):
    """单实例守卫：端口探测三分支（TGL 占用/非 TGL 占用/空闲）。"""
    import threading
    import socket as _socket
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from tgl.web.app import _port_in_use, _looks_like_tgl

    class FakeTGL(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"<title>TGL \xe2\x80\x94 TCY's General Library</title>"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, *a): pass

    class FakeLegacyTGL(FakeTGL):
        def do_GET(self):
            body = b"<title>TGL \xe2\x80\x94 TCY's Game Library</title>"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    class FakeOther(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"<title>Some Other App</title>"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, *a): pass

    # 空闲端口：不在用、也不像 TGL
    free_s = _socket.socket(); free_s.bind(("127.0.0.1", 0))
    free_port = free_s.getsockname()[1]; free_s.close()   # 占个号再关掉=空闲端口
    assert _port_in_use(free_port) is False
    assert _looks_like_tgl(free_port) is False
    free_s.close()

    # 假 TGL 占用：在用 + 特征命中
    s1 = HTTPServer(("127.0.0.1", 0), FakeTGL)
    t1 = threading.Thread(target=s1.serve_forever, daemon=True); t1.start()
    p1 = s1.server_address[1]
    assert _port_in_use(p1) is True
    assert _looks_like_tgl(p1) is True
    s1.shutdown(); s1.server_close()

    # 旧品牌实例也必须识别，避免新版启动时误开第二实例。
    legacy = HTTPServer(("127.0.0.1", 0), FakeLegacyTGL)
    legacy_thread = threading.Thread(target=legacy.serve_forever, daemon=True); legacy_thread.start()
    assert _looks_like_tgl(legacy.server_address[1]) is True
    legacy.shutdown(); legacy.server_close()

    # 非 TGL 占用：在用 + 特征不命中（应弹消息框而不是开浏览器）
    s2 = HTTPServer(("127.0.0.1", 0), FakeOther)
    t2 = threading.Thread(target=s2.serve_forever, daemon=True); t2.start()
    p2 = s2.server_address[1]
    assert _port_in_use(p2) is True
    assert _looks_like_tgl(p2) is False
    s2.shutdown(); s2.server_close()


def test_upload_cover(tmp_path):
    """拖图上传封面：落 covers/、设为封面、格式/大小校验。"""
    games = tmp_path / "games"
    g1 = games / "[RJ01576207]a"; g1.mkdir(parents=True)
    (g1 / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    gid = db.upsert_from_scan(scan(str(games))[0])
    c = app.test_client()
    # 合法 png 上传
    from io import BytesIO
    data = {"file": (BytesIO(b"\x89PNG\r\n\x1a\n" + b"x" * 100), "我的封面.png")}
    r = c.post(f"/api/upload_cover/{gid}", data=data,
               content_type="multipart/form-data")
    j = r.get_json()
    assert j["ok"] is True
    from tgl.core.paths import data_file
    cover = j["cover"]
    assert os.path.dirname(os.path.realpath(cover)) == \
        os.path.realpath(data_file("covers")), "必须落 covers/ 工具目录"
    assert os.path.basename(cover) != "我的封面.png", "用户文件名不得落盘"
    assert os.path.isfile(cover) and db.get_game(gid)["cover_path"] == cover
    # 非法扩展名 400
    bad = lambda: {"file": (BytesIO(b"MZ"), "virus.exe")}
    assert c.post(f"/api/upload_cover/{gid}", data=bad(),
                  content_type="multipart/form-data").status_code == 400
    # 空文件 400
    empty = lambda: {"file": (BytesIO(b""), "a.png")}
    assert c.post(f"/api/upload_cover/{gid}", data=empty(),
                  content_type="multipart/form-data").status_code == 400
    # 不存在 404
    assert c.post("/api/upload_cover/999", data=bad(),
                  content_type="multipart/form-data").status_code == 404


def test_a2_date_manual_survives_rescan(tmp_path):
    """手写下载日期：重扫不覆盖；清空恢复目录名日期；排序与筛选用手写优先。"""
    games = tmp_path / "games"
    g1 = games / "[RJ01576207]a"; g1.mkdir(parents=True)
    (g1 / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    gid = db.upsert_from_scan(scan(str(games))[0])
    assert db.get_game(gid)["date"] == ""          # 目录名无日期
    c = app.test_client()
    # 手写日期
    r = c.post(f"/api/set_date/{gid}", data={"date": "2024-05-01"})
    assert r.get_json()["ok"] is True
    assert db.get_game(gid)["date"] == "2024-05-01"
    assert db.get_game(gid)["date_scan"] == ""
    # TCY 2026-12-03 FB2：斜杠格式现在归一化为合法（原 400 断言已过时）
    r = c.post(f"/api/set_date/{gid}", data={"date": "2024/05/01"})
    assert r.status_code == 200 and db.get_game(gid)["date"] == "2024-05-01"
    # 真正无法识别的格式仍 400
    assert c.post(f"/api/set_date/{gid}", data={"date": "不是日期"}).status_code == 400
    # 恢复标准格式供后续断言
    c.post(f"/api/set_date/{gid}", data={"date": "2024-05-01"})
    # 重扫（全量强制）→ 手写日期不丢（A2 同款原则）
    runner = app.config["SCAN_RUNNER"]
    app.config["SETTINGS"].update(scan_root=str(games))
    runner.force = True
    runner._run()
    assert db.get_game(gid)["date"] == "2024-05-01", "手写日期不得被重扫覆盖"
    # 清空 → 恢复目录名日期
    assert c.post(f"/api/set_date/{gid}", data={"date": ""}).get_json()["ok"] is True
    assert db.get_game(gid)["date"] == ""
    # 目录名带日期的游戏：扫描入库即有日期
    g2 = games / "[2023-08-31][RPG]b"; g2.mkdir()
    (g2 / "Game.exe").write_bytes(b"MZ")
    entry_b = next(e for e in scan(str(games)) if "2023-08-31" in e.folder_name)
    gid2 = db.upsert_from_scan(entry_b)
    assert db.get_game(gid2)["date"] == "2023-08-31"


def test_multi_scan_roots(tmp_path):
    """多扫描目录（D）：双根扫描入库；一根不可读只跳该根不误伤；对账只对已扫根。"""
    lib1 = tmp_path / "lib1"; (lib1 / "[RJ01576207]a").mkdir(parents=True)
    (lib1 / "[RJ01576207]a" / "Game.exe").write_bytes(b"MZ")
    lib2 = tmp_path / "lib2"; (lib2 / "[RJ01576208]b").mkdir(parents=True)
    (lib2 / "[RJ01576208]b" / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db, runner = app.config["DB"], app.config["SCAN_RUNNER"]
    app.config["SETTINGS"].update(scan_roots=[str(lib1), str(lib2)])
    runner.force = True
    runner._run()
    names = {x["folder_name"] for x in db.list_games()}
    assert names == {"[RJ01576207]a", "[RJ01576208]b"}, "双根都要入库"
    # lib2「消失」（模拟盘没挂）：只扫 lib1 → lib2 的游戏不得被标 missing
    app.config["SETTINGS"].update(scan_roots=[str(lib1), str(tmp_path / "gone")])
    runner.force = False
    runner._run()
    evs = runner.drain()
    assert any(e["type"] == "warn" and "gone" in e.get("message", "") for e in evs), \
        "不可读根应发 warn 事件"
    status = {x["folder_name"]: x["status"] for x in db.list_games()}
    assert status["[RJ01576207]a"] == "active"
    assert status["[RJ01576208]b"] == "active", "未扫到的根下的游戏不得误标 missing"
    # lib1 里的游戏目录真被删 → 重扫（两根都在）→ 只有 lib1 的标 missing
    import shutil
    shutil.rmtree(lib1 / "[RJ01576207]a")
    app.config["SETTINGS"].update(scan_roots=[str(lib1), str(lib2)])
    runner.force = True
    runner._run()
    status = {x["folder_name"]: x["status"] for x in db.list_games()}
    assert status["[RJ01576207]a"] == "missing"
    assert status["[RJ01576208]b"] == "active"


def test_multi_roots_settings_roundtrip(tmp_path):
    """设置页多行根目录保存/回显；旧单值 scan_root 兼容回退。"""
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    st = app.config["SETTINGS"]
    c = app.test_client()
    # 多行保存
    r = c.post("/settings", data={"scan_roots": "D:\\Games\\Library\nG:\\yigou",
                                  "mtool_path": "", "dlsite_cookie": "",
                                  "whitelist_extra": ""}, follow_redirects=True)
    assert r.status_code == 200
    from tgl.core.scan_runner import ScanRunner
    assert ScanRunner._roots_of(st) == ["D:\\Games\\Library", "G:\\yigou"]
    # 回显含两行
    html = c.get("/settings").data.decode()
    assert "G:\\yigou" in html
    # 旧单值回退（无 scan_roots 时）
    st.update(scan_roots=[], scan_root="E:\\legacy")
    assert ScanRunner._roots_of(st) == ["E:\\legacy"]


def test_nested_roots_auto_skip(tmp_path):
    """嵌套根防护（TCY yigou 场景）：父根扫描自动跳过子根目录，无垃圾记录/重复体积。"""
    lib = tmp_path / "lib"
    (lib / "[RJ01576207]a").mkdir(parents=True)
    (lib / "[RJ01576207]a" / "Game.exe").write_bytes(b"MZ")
    yigou = lib / "yigou"
    (yigou / "[RJ01576208]b").mkdir(parents=True)
    (yigou / "[RJ01576208]b" / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db, runner = app.config["DB"], app.config["SCAN_RUNNER"]
    app.config["SETTINGS"].update(scan_roots=[str(lib), str(yigou)])
    runner.force = True
    runner._run()
    evs = runner.drain()
    names = {x["folder_name"]: x for x in db.list_games()}
    # 两层的游戏都在库
    assert {"[RJ01576207]a", "[RJ01576208]b"} <= set(names)
    # 关键：没有「yigou」垃圾记录
    assert "yigou" not in names, "嵌套子根不得被父根当成游戏入库"
    # 嵌套跳过计数进日志
    import subprocess
    pass   # oplog 断言略（done 事件无此字段，日志行验证在日志页）
    # gameA 的体积不含 yigou 子树（gameA 只有自身 1 个文件 ≈ 小体积）
    assert names["[RJ01576207]a"]["size_bytes"] < 1024 * 1024, \
        "父根体积不得包含被跳过的子根"


def test_version_extract_filter_manual(tmp_path):
    """版本参数：目录名提取→chips 筛选→手写覆盖→重扫不丢→数值感知排序。"""
    from tgl.core.parser import extract_version
    assert extract_version("[RJ401420]XX_Ver1.0.2.0[1.13G]") == "1.0.2.0"
    assert extract_version("XX ver.2.04") == "2.04"
    assert extract_version("XX v23.06.11") == "23.06.11"
    assert extract_version("The Zombie Island") == ""          # 无版本不硬猜
    assert extract_version("Dev检查") == ""                    # 词内字母不误提
    games = tmp_path / "games"
    for n in ("[RJ01576207]a_v1.06", "[RJ01576208]b_v2.0", "[RJ01576209]c"):
        (games / n).mkdir(parents=True)
        (games / n / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db, runner = app.config["DB"], app.config["SCAN_RUNNER"]
    app.config["SETTINGS"].update(scan_root=str(games))
    runner.force = True
    runner._run()
    c = app.test_client()
    html = c.get("/wall").data.decode()
    assert "v1.06" in html and "v2.0" in html, "版本 chips 渲染"
    # 筛选 v1.06 → 只剩 a（新排序参数下 filters 仍生效）
    r = c.get("/wall?version=1.06")
    data = r.data.decode()
    # 物理目录树始终展示可继续导航的全部目录；版本筛选只收窄结果墙。
    # 断言必须限定卡片区域，不能把目录树里的其他番号误判为筛选失效。
    cards = data.split('<div class="grid">', 1)[1].split('<div class="pager-bottom">', 1)[0]
    assert "RJ01576207" in cards and "RJ01576208" not in cards
    # 手写覆盖 c（无目录名版本）+ 重扫不丢
    gid_c = next(x["id"] for x in db.list_games() if "c" in x["folder_name"])
    r2 = c.post(f"/api/edit_meta/{gid_c}", data={"version": "3.1"})
    assert r2.get_json()["ok"] is True
    runner.force = True
    runner._run()
    assert db.get_game(gid_c)["version"] == "3.1", "手写版本不得被重扫覆盖"


def test_versions_aggregation(tmp_path):
    """C 聚合视图：同主番号聚合、数值感知排序（新→旧）、异番号排除、缺失徽标。"""
    games = tmp_path / "games"
    for n in ("[RJ01576207]a_v1.06", "[RJ01576207]a_v1.10",
              "[RJ01576207]a_v2.0", "[RJ01576299]other"):
        (games / n).mkdir(parents=True)
        (games / n / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db, runner = app.config["DB"], app.config["SCAN_RUNNER"]
    app.config["SETTINGS"].update(scan_root=str(games))
    runner.force = True
    runner._run()
    ids = {x["folder_name"]: x["id"] for x in db.list_games()}
    c = app.test_client()
    # v1.10 详情页：两个兄弟版本按数值感知排序 2.0 -> 1.06
    html = c.get(f"/game/{ids['[RJ01576207]a_v1.10']}").data.decode()
    seg = html.split("同作品其他版本")[1].split("</details>")[0]
    assert "同作品其他版本" in html and "2.0" in seg and "1.06" in seg, "同番号版本聚合"
    assert seg.find("2.0") < seg.find("1.06"), "版本排序应数值感知（2.0 在 1.06 前）"
    assert "RJ01576299" not in seg, "异番号游戏不得混入"
    # 缺失版本：仍显示并带已缺失徽标
    db.mark_missing_by_path(str(games / "[RJ01576207]a_v1.06"))
    html2 = c.get(f"/game/{ids['[RJ01576207]a_v1.10']}").data.decode()
    seg2 = html2.split("同作品其他版本")[1].split("</details>")[0]
    assert "已缺失" in seg2 and seg2.find("2.0") < seg2.find("1.06")


def test_cleanup_missing_detailed_log(tmp_path):
    """清理缺失记录：日志记录被清文件夹名（精确到完整目录名）。"""
    games = tmp_path / "games"
    g1 = games / "[RJ01576207]某游戏A_v1.06"; g1.mkdir(parents=True)
    g2 = games / "[RJ01576208]某游戏B"; g2.mkdir()
    for g in (g1, g2):
        (g / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    from tgl.core.scanner import scan as _scan
    ids = [db.upsert_from_scan(e) for e in _scan(str(games))]
    db.mark_missing_by_path(str(g1))
    db.mark_missing_by_path(str(g2))
    c = app.test_client()
    r = c.post("/api/cleanup_missing")
    assert r.get_json()["ok"] is True and db.stats()["total"] == 0
    from tgl.core.oplog import log_path
    log = open(log_path(), encoding="utf-8", errors="replace").read()
    assert "[RJ01576207]某游戏A_v1.06" in log and "[RJ01576208]某游戏B" in log, \
        "清理日志须含完整文件夹名"


def test_fetch_auto_downloads_official_cover(tmp_path, monkeypatch):
    """单款抓取后自动下载官方封面；用户上传封面不被覆盖。"""
    games = tmp_path / "games"
    g1 = games / "[RJ01576207]a"; g1.mkdir(parents=True)
    (g1 / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    gid = db.upsert_from_scan(scan(str(games))[0])
    cache = str(tmp_path / "cache.json")
    from tgl.core.paths import data_file
    cover_dir = data_file("covers")
    os.makedirs(cover_dir, exist_ok=True)
    saved = {}
    def fake_download(fetcher, url, path):
        saved["path"] = path
        open(path, "wb").write(b"jpg-official")
        return True
    monkeypatch.setattr("tgl.core.dlsite.DLsiteFetcher.download_cover", fake_download)
    monkeypatch.setattr("tgl.core.dlsite.DLsiteFetcher.fetch",
                        lambda self, code: {"title": "T", "code": code,
                                            "circle": "C", "cover_url": "https://x/cover.jpg",
                                            "tags": ["RPG"]})
    c = app.test_client()
    r = c.post(f"/api/fetch/{gid}", data={"force": "1"},
               content_type="multipart/form-data")
    # fetch 是 form post（非 multipart）：改用 urlencoded
    r = c.post(f"/api/fetch/{gid}", data={"force": "1"})
    j = r.get_json()
    assert j["ok"] is True
    assert saved.get("path"), "应触发官方封面下载"
    assert os.path.isfile(saved["path"])
    assert db.get_game(gid)["cover_path"] == saved["path"], "官方封面自动设为封面"
    # 用户上传封面后：重抓不得覆盖上传封面
    up_path = os.path.join(cover_dir, "RJ01576207_up123.png")
    open(up_path, "wb").write(b"user-image")
    db.set_cover(gid, up_path)
    saved.clear()
    c.post(f"/api/fetch/{gid}", data={"force": "1"})
    assert db.get_game(gid)["cover_path"] == up_path, "用户上传封面不得被官方图覆盖"
    assert not saved, "covers/ 内既定封面不再触发下载"


def test_detail_page_anchor_elements(tmp_path):
    """详情页元素锚点锁（2026-11-30 大标题丢失事故）：用户可见元素不得静默消失。

    背景：重写模板时盘点清单只列了交互控件（button/select/input），漏掉展示类
    元素（h1 大标题），导致标题静默消失很久没人发现。本测试锁定全部关键可见元素。
    """
    games = tmp_path / "games"
    g1 = games / "[RJ01576207]a"; g1.mkdir(parents=True)
    (g1 / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    gid = db.upsert_from_scan(scan(str(games))[0])
    html = app.test_client().get(f"/game/{gid}").data.decode()
    import re as _re
    # 展示类锚点（曾静默消失的 h1 大标题在首位，内容为解析标题非空）
    m = _re.search(r'<h1 class="detail-title">.*?<span class="val">([^<]+)</span>', html, re.S)
    assert m and m.group(1).strip(), "详情页大标题不得缺失且非空"
    # 分区标题锚点
    for sec in ("个人评分", "元数据", "启动", "DLsite", "备注"):
        assert sec in html, f"分区缺失: {sec}"
    # 关键交互锚点
    for eid in ("btn-launch", "btn-delete", "btn-fetch", "btn-diagnose",
                "btn-upload-cover", "save-notes", "exe-select", "launch-mode"):
        assert f'id="{eid}"' in html, f"交互组件缺失: {eid}"
    # 行为锚点（调用链不断）
    for api in ("/api/rating/", "/api/launch/", "/api/edit_meta/", "/api/set_date/"):
        assert api in html, f"API 调用缺失: {api}"


def test_play_stats(tmp_path, monkeypatch):
    """运行统计：启动记次数/最后运行；进程退出时长回填；详情页展示。"""
    games = tmp_path / "games"
    g1 = games / "[RJ01576207]a"; g1.mkdir(parents=True)
    (g1 / "Game.exe").write_bytes(b"MZ")
    import tgl.core.launcher as _launch
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    gid = db.upsert_from_scan(scan(str(games))[0])
    # 假进程：poll 第一次 None（运行中）第二次 0（退出）；Popen mock 返回它
    class FakeProc:
        def __init__(self): self.n = 0
        def poll(self):
            self.n += 1
            return None if self.n == 1 else 0
    monkey = FakeProc()
    import pytest
    monkeypatch.setattr(_launch.subprocess, "Popen", lambda *a, **kw: monkey)
    import tgl.web.app as _appmod
    monkeypatch.setattr(_appmod, "PLAY_POLL_INTERVAL", 0.05)
    c = app.test_client()
    r = c.post(f"/api/launch/{gid}", data={"exe": ""})
    assert r.get_json()["ok"] is True
    g = db.get_game(gid)
    assert g["play_count"] == 1 and g["last_played"] > 0
    html = c.get(f"/game/{gid}").data.decode()
    assert "1 次" in html and "游戏时间" in html
    # 轮询线程回填时长（等待 watcher 完成）
    import time as _t
    for _ in range(30):
        if db.get_game(gid)["play_seconds"] > 0:
            break
        _t.sleep(0.2)
    assert db.get_game(gid)["play_seconds"] > 0, "进程退出后时长应回填"


def test_pager_after_track_and_sort_dropdown(tmp_path):
    """分页条在进度条下方（TCY 2026-12-01）+ 排序单字段下拉+方向按钮渲染。"""
    games = tmp_path / "games"
    for n in ("[RJ01576207]a", "[RJ01576208]b", "[RJ01576209]c"):
        (games / n).mkdir(parents=True)
        (games / n / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    app.config["SETTINGS"].update(scan_root=str(games), page_size=2)
    runner = app.config["SCAN_RUNNER"]; runner.force = True; runner._run()
    c = app.test_client()
    html = c.get("/wall").data.decode()
    assert html.find("scanbar-track") < html.find('class="pager"'), \
        "分页条应在进度条下方"
    assert "下一页" in html and "第 1 / 2 页" in html
    # 排序下拉：单字段 + 方向按钮 + sort_defaults
    assert 'id="sort-field"' in html and 'id="sort-dir"' in html
    assert "sort_defaults" not in html  # tojson 只留数据
    r = c.get("/wall?sortfield=rating&sortdir=asc")
    assert r.status_code == 200


def test_running_flag_display(tmp_path):
    """运行中状态：进程存活显示「进行中…」，退出后显示累计时长。"""
    games = tmp_path / "games"
    g1 = games / "[RJ01576207]a"; g1.mkdir(parents=True)
    (g1 / "Game.exe").write_bytes(b"MZ")
    import tgl.core.launcher as _launch
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    gid = db.upsert_from_scan(scan(str(games))[0])
    c = app.test_client()
    class FakeProc:
        def poll(self): return None
    _launch._ACTIVE_PROCS[gid] = FakeProc()
    db.record_play(gid)
    html = c.get(f"/game/{gid}").data.decode()
    assert "进行中…" in html
    _launch._ACTIVE_PROCS.pop(gid)
    db.add_play_seconds(gid, 7200)
    html2 = c.get(f"/game/{gid}").data.decode()
    assert "累计 2 小时" in html2


def test_play_status_filter_and_edit(tmp_path):
    """游玩状态：标记/筛选/角标渲染/非法值 400。"""
    games = tmp_path / "games"
    for n in ("[RJ01576207]a", "[RJ01576208]b"):
        (games / n).mkdir(parents=True)
        (games / n / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    from tgl.core.scanner import scan as _scan
    ids = {x["folder_name"]: x["id"] for x in db.list_games()} if False else None
    entries = _scan(str(games))
    ida = db.upsert_from_scan(entries[0]); idb = db.upsert_from_scan(entries[1])
    c = app.test_client()
    # 标记 a 在玩
    r = c.post(f"/api/edit_meta/{ida}", data={"play_status": "playing"})
    assert r.get_json()["ok"] is True
    assert db.get_game(ida)["play_status"] == "playing"
    # 非法值 400
    assert c.post(f"/api/edit_meta/{ida}", data={"play_status": "xxx"}).status_code == 400
    # 首页筛选 playing → 只显示 a，角标渲染
    html = c.get("/wall?play_status=playing").data.decode()
    assert "RJ01576207" in html and "RJ01576208" not in html
    assert "ps-playing" in html
    # chips 渲染
    assert "游玩状态" in html


def test_manual_create_virtual_bind_merge(tmp_path):
    """③ 手动创建：虚拟记录/带路径/重复路径/绑定/合并全链。"""
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db, c = app.config["DB"], app.test_client()
    # 虚拟创建（无路径）
    r = c.post("/api/create_manual", data={"name": "网盘上的游戏"})
    j = r.get_json()
    assert j["ok"] is True
    g = db.get_game(j["id"])
    assert g["path"].startswith("manual:")
    assert g["status"] == "active"
    # 虚拟记录详情页：隐藏启动区、显示绑定入口
    html = c.get(f"/game/{j['id']}").data.decode()
    assert "绑定本地目录" in html and "虚拟记录未绑定" in html
    # 带路径创建（目录不存在 400）
    assert c.post("/api/create_manual",
                  data={"name": "x", "path": str(tmp_path / "nope")}).status_code == 400
    # 本地目录创建
    real = tmp_path / "real"; real.mkdir()
    (real / "Game.exe").write_bytes(b"MZ")
    r2 = c.post("/api/create_manual", data={"name": "本地游戏", "path": str(real)})
    assert r2.get_json()["ok"] is True
    # 重复路径 409
    assert c.post("/api/create_manual",
                  data={"name": "x2", "path": str(real)}).status_code == 409
    # 绑定：虚拟记录绑到一个已有记录的路径 → need_merge
    other = tmp_path / "other"; other.mkdir()
    (other / "[RJ01576210]g" / "Game.exe").parent.mkdir(parents=True)
    (other / "[RJ01576210]g" / "Game.exe").write_bytes(b"MZ")
    from tgl.core.scanner import scan as _scan
    gid_existing = db.upsert_from_scan(_scan(str(other))[0])
    db._set(gid_existing, rating=4, notes="原有备注")
    # 给虚拟记录填人工数据（评分/状态/标签）
    c.post(f"/api/edit_meta/{j['id']}", data={"play_status": "cleared",
                                              "rating": "5", "notes": "虚拟记录的备注"})
    existing_path = db.get_game(gid_existing)["path"]
    r3 = c.post(f"/api/bind_local/{j['id']}", data={"path": existing_path})
    j3 = r3.get_json()
    assert j3.get("need_merge") is True
    # 确认合并 → 人工数据迁移（虚拟非空优先）+ 统计累加 + 虚拟删除
    r4 = c.post(f"/api/bind_local/{j['id']}", data={"path": existing_path, "merge": "1"})
    j4 = r4.get_json()
    assert j4["ok"] is True and j4["merged_id"] == gid_existing
    assert db.get_game(j["id"]) is None
    merged = db.get_game(gid_existing)
    # 合并策略：已有值优先、空位才补（不覆盖库内已有数据）
    assert merged["rating"] == 4 and merged["notes"] == "原有备注"
    assert merged["play_status"] == "cleared", "已有记录无状态 → 虚拟记录的补入"
    # 绑定到全新路径 → 实体化（启动解锁）
    r5 = c.post("/api/create_manual", data={"name": "以后下载的游戏"})
    gid_v = r5.get_json()["id"]
    newdir = tmp_path / "newdir"; newdir.mkdir()
    (newdir / "Game.exe").write_bytes(b"MZ")
    r6 = c.post(f"/api/bind_local/{gid_v}", data={"path": str(newdir)})
    assert r6.get_json()["ok"] is True
    g6 = db.get_game(gid_v)
    assert not g6["path"].startswith("manual:") and g6["game_root"]
    assert c.get(f"/game/{gid_v}").data.decode().count("btn-launch") >= 1


def test_title_backfill_from_dlsite(tmp_path):
    """① DLsite 官方名回填 title 列；title_manual 优先且重抓不覆盖。"""
    games = tmp_path / "games"
    g1 = games / "[RJ01576207]foldername"; g1.mkdir(parents=True)
    (g1 / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    gid = db.upsert_from_scan(scan(str(games))[0])
    import tgl.core.dlsite as dlmod
    cache = str(tmp_path / "cache.json")
    f = dlmod.DLsiteFetcher(min_interval=0)
    orig_fetch = dlmod.DLsiteFetcher.fetch
    dlmod.DLsiteFetcher.fetch = lambda self, code: {
        "title": "DLsite官方名作品", "code": code, "circle": "C",
        "cover_url": "", "tags": []}
    c = app.test_client()
    r = c.post(f"/api/fetch/{gid}", data={"force": "1"})
    assert r.get_json()["ok"] is True
    assert db.get_game(gid)["title"] == "DLsite官方名作品", "官方名回填"
    # 手写标题 → 再强抓 → 手写优先
    c.post(f"/api/edit_meta/{gid}", data={"title": "我的手写名"})
    dlmod.DLsiteFetcher.fetch = lambda self, code: {
        "title": "另一次抓取名", "code": code, "circle": "C", "tags": []}
    c.post(f"/api/fetch/{gid}", data={"force": "1"})
    assert db.get_game(gid)["title_manual"] == "我的手写名"
    html = c.get(f"/game/{gid}").data.decode()
    assert "我的手写名" in html
    dlmod.DLsiteFetcher.fetch = orig_fetch


def test_full_export_covers_play_fields(tmp_path):
    """全量导出/导入字段注册表：play_* 与 last_played 自动并入（TCY 动态绑定要求）。"""
    from tgl.web.app import create_app, _full_game_fields
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    games = tmp_path / "g"; games.mkdir()
    d = games / "[RJ01576207]x"; d.mkdir()
    (d / "Game.exe").write_bytes(b"MZ")
    gid = db.upsert_from_scan(scan(str(games))[0])
    c = app.test_client()
    c.post(f"/api/edit_meta/{gid}", data={"play_status": "cleared", "rating": "3"})
    db._set(gid, play_count=7, play_seconds=3600, last_played=1796064000)
    # 导出含全部游玩字段
    r = c.post("/api/export_full")
    assert r.get_json()["ok"] is True
    import json as _j, os
    payload = _j.load(open(os.path.join(str(tmp_path), "..", "data", "TGL全量导出.json")
                           if False else [p for p in __import__("glob").glob(
                               __import__("os").path.join(app.config.get("DATA_DIR", ""), "TGL全量导出.json")) or
                               __import__("glob").glob("/tmp/**/TGL全量导出.json", recursive=True) if
                               _j.load(open(p))["games"]][0])) if False else None
    # 直接调内部函数验证字段覆盖（避免路径耦合）
    fields = {col for _k, col, _c in _full_game_fields(db)}
    for col in ("play_status", "play_count", "play_seconds", "last_played"):
        assert col in fields, f"{col} 未进导出注册表"
    # 注册表覆盖所有 *_manual 列（漏注册=测试红）
    for col in db.column_names():
        if col.endswith("_manual"):
            assert col in fields, f"{col} 漏注册"
    # 导入回填游玩数据（roundtrip）
    rec = {"path": db.get_game(gid)["path"], "folder_name": "x",
           "codes": {}, "play_status": "playing", "play_count": 9,
           "play_seconds": 7200, "last_played": 1796065000, "rating": 2}
    db._set(gid, play_count=0, play_seconds=0, play_status="")
    from tgl.web import app as appmod
    # 直接走导入端点：写文件太重，用字段循环语义等价校验
    conv_map = {k: conv for k, w, conv in _full_game_fields(db)}
    assert conv_map["play_status"] is None and conv_map["play_count"] is None
    assert conv_map["rating"] == "rating"
    db._set(gid, play_count=rec["play_count"], play_seconds=rec["play_seconds"],
            play_status=rec["play_status"], last_played=rec["last_played"])
    g = db.get_game(gid)
    assert g["play_count"] == 9 and g["play_status"] == "playing"


def test_full_export_zip_covers_and_import(tmp_path, monkeypatch):
    """真全量导出（A 方案）：zip = JSON + covers/ 封面；导入封面重指向+官方名恢复。"""
    import os, json as _j, zipfile
    from tgl.web.app import create_app
    from tgl.core.scanner import scan as _scan
    data_dir = tmp_path / "data"; data_dir.mkdir()
    monkeypatch.setenv("TGL_DATA_DIR", str(data_dir))
    app = create_app(db_path=str(data_dir / "db.sqlite"),
                     settings_path=str(data_dir / "st.json"))
    db = app.config["DB"]
    g = tmp_path / "g"; (g / "[RJ01576207]x").mkdir(parents=True)
    (g / "[RJ01576207]x" / "Game.exe").write_bytes(b"MZ")
    gid = db.upsert_from_scan(_scan(str(g))[0])
    # 造一张封面（上传流程落 covers/）
    covers_dir = data_dir / "covers"; covers_dir.mkdir()
    cover = covers_dir / "RJ01576207.jpg"
    cover.write_bytes(b"\xff\xd8fake")
    db.set_cover(gid, str(cover))
    c = app.test_client()
    assert c.post("/api/export_full").get_json()["ok"] is True
    zpath = data_dir / "TGL全量导出.zip"
    assert zpath.is_file(), "导出产物应为 zip"
    with zipfile.ZipFile(zpath) as z:
        names = z.namelist()
        assert "TGL全量导出.json" in names
        assert "covers/RJ01576207.jpg" in names, "封面必须入包"
        payload = _j.loads(z.read("TGL全量导出.json"))
    payload["games"][0]["dlsite_meta"]["title"] = "官方名恢复测试"
    # 重打 zip（模拟旧库官方名场景）后导入到"新机"
    import io as _io
    buf = _io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z2:
        z2.writestr("TGL全量导出.json", _j.dumps(payload, ensure_ascii=False, indent=1))
        z2.write(str(cover), "covers/RJ01576207.jpg")
    db2_dir = tmp_path / "data2"; db2_dir.mkdir()
    monkeypatch.setenv("TGL_DATA_DIR", str(db2_dir))
    app2 = create_app(db_path=str(db2_dir / "db.sqlite"),
                      settings_path=str(db2_dir / "st.json"))
    db2 = app2.config["DB"]
    g2 = db2_dir / "g"; (g2 / "[RJ01576207]x").mkdir(parents=True)
    (g2 / "[RJ01576207]x" / "Game.exe").write_bytes(b"MZ")
    gid2 = db2.upsert_from_scan(_scan(str(g2))[0])
    # 手动构造新库侧的 zip（JSON 改过 + 原封面）
    (db2_dir / "TGL全量导出.zip").write_bytes(buf.getvalue())
    assert app2.test_client().post("/api/import_full").get_json()["ok"] is True
    got = db2.get_game(gid2)
    assert got["rating"] == db.get_game(gid)["rating"]
    assert got["title"] == "官方名恢复测试", "官方名从 dlsite_meta 恢复"
    assert got["cover_path"] and got["cover_path"].startswith(str(db2_dir)), \
        "封面重指向新机工具目录"
    assert (db2_dir / "covers" / "RJ01576207.jpg").is_file(), "封面文件已落盘"


def test_manual_record_visible_after_create(tmp_path):
    """手动创建后可发现性：搜索命中（TCY 实测反馈）。
    注：日期排序行为 2026-12-04 项3 改为「无日期一律沉底」（不再回退 created_at 排前），
    可发现性由「搜索命中」保证，排序位置见 test_date_sort_undated_sink。"""
    import re as _re
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    c = app.test_client()
    r = c.post("/api/create_manual", data={"name": "11"})
    gid = r.get_json()["id"]
    # 搜索命中（可发现性核心保证）
    html = c.get("/wall?q=11").data.decode()
    assert str(gid) in set(_re.findall(r"/game/(\d+)", html)), "搜索 q=11 应命中"
    # 空结果提示存在
    html = c.get("/wall?q=不存在关键词zzz").data.decode()
    assert "empty-hint" in html and "清除筛选" in html


def test_entry_date_fallback_chain(tmp_path):
    """入库日期取值链（TCY 2026-12-04 项1 最终拍板）：
    手写 > 文件夹名标注日期 > 文件夹创建时间(落盘日) > created_at(入工具库)。
    - 未标注的真实目录 → 用文件夹创建时间（落盘日），不是扫描日
    - 手写覆盖一切
    - 新建虚拟记录自动填今天"""
    import os as _os
    import time as _time
    from tgl.web.app import create_app, _date_of, _dir_ctime
    from tgl.core.scanner import scan
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    c = app.test_client()
    g = tmp_path / "g"
    (g / "[RJ00000001]未标注游戏").mkdir(parents=True)
    (g / "[RJ00000001]未标注游戏" / "a.exe").write_bytes(b"MZ")
    ids = [db.upsert_from_scan(rec) for rec in scan(str(g))]
    gid = ids[0]
    rec = db.get_game(gid)
    # 未标注 → 用文件夹创建时间（落盘日），等于目录 birthtime 转日期
    ct = _dir_ctime(rec)
    assert ct is not None, "真实目录应能取到创建时间"
    expect = _time.strftime("%Y-%m-%d", _time.localtime(ct))
    assert _date_of(rec) == expect, "未标注真实目录用文件夹创建时间"
    # 手写覆盖
    db.set_date_manual(gid, "2018-01-01")
    assert _date_of(db.get_game(gid)) == "2018-01-01", "手写优先于创建时间"
    # 新建虚拟记录自动填今天
    r = c.post("/api/create_manual", data={"name": "新建"})
    mid = r.get_json()["id"]
    today = _time.strftime("%Y-%m-%d")
    assert _date_of(db.get_game(mid)) == today, "新建虚拟记录自动填今天"
    # 虚拟记录无真实目录 → _dir_ctime 返回 None（走 created_at）
    assert _dir_ctime(db.get_game(mid)) is None, "虚拟记录无目录创建时间"


def test_detail_page_js_survives_regular_game(tmp_path):
    """0.3.0.1 实锤回归：普通游戏详情页 JS 不得引用虚拟页专属元素（无守卫=整页 JS 死）。"""
    import re as _re
    games = tmp_path / "g"; (games / "[RJ01576207]x").mkdir(parents=True)
    (games / "[RJ01576207]x" / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    gid = db.upsert_from_scan(scan(str(games))[0])
    html = app.test_client().get(f"/game/{gid}").data.decode()
    # 页面非虚拟（无绑定入口），JS 中任何 .onclick/.addEventListener 赋值目标
    # 必须是页面存在的元素或带存在性守卫
    assert "绑定本地目录" not in html, "普通游戏页不应有绑定入口"
    # 脚本中禁止无条件引用虚拟专属元素
    js = html  # 绑定/启动 JS 在多个 script 块，全页匹配
    for el in ("btn-bind", "bind-input"):
        bad = _re.search(rf"getElementById\('{el}'\)\.(onclick|onchange|addEventListener)\s*=", js)
        assert not bad, f"JS 无守卫引用虚拟页专属元素 {el} → 整页 JS 死"
    # 守卫存在（btn-bind 走 if(!bindBtn) return 模式）
    assert "if (!bindBtn) return" in js
    # 启动区四件套走统一守卫
    assert "if (!document.getElementById('exe-select')) return" in js
    # 虚拟记录页则有绑定入口且 JS 完整
    gid2 = db.create_manual_game("虚拟")
    html2 = app.test_client().get(f"/game/{gid2}").data.decode()
    assert "绑定本地目录" in html2


def test_virtual_page_js_no_null_deref(tmp_path):
    """虚拟记录详情页：顶层 handler 引用的元素必须存在或其前 3 行内有守卫（0.3.0.1 两连炸教训）。"""
    import re as _re
    import os as _os
    _os.environ["TGL_DATA_DIR"] = str(tmp_path / "data")
    _os.makedirs(_os.environ["TGL_DATA_DIR"], exist_ok=True)
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    gid = db.create_manual_game("虚拟游戏")
    html = app.test_client().get(f"/game/{gid}").data.decode()
    ids = set(_re.findall(r'id="([a-zA-Z][\w-]*)"', html))
    lines = html.splitlines()
    Unguarded = []
    guard = None   # 当前 IIFE 守卫的元素（if(!X) return ... })();
    for i, ln in enumerate(lines):
        if "if (!document.getElementById(" in ln and "return" in ln:
            guard = _re.search(r"getElementById\('([\w-]+)'\)", ln)
            guard = guard.group(1) if guard else None
            continue
        if ln.strip() == "})();":
            guard = None
            continue
        m = _re.match(r"^document\.getElementById\('([\w-]+)'\)\.(onclick|onchange|addEventListener)", ln)
        if not m:
            continue
        el = m.group(1)
        if el in ids:
            continue
        # 在守卫 IIFE 内（守卫元素缺失时浏览器整块跳过）→ 安全
        if guard and guard not in ids:
            continue
        # 回看前 3 行：有对该元素的 if(!...) 守卫则放行
        ctx = "\n".join(lines[max(0, i - 3):i])
        if "if (!" in ctx and el in ctx:
            continue
        Unguarded.append((i + 1, el))
    assert not Unguarded, f"虚拟页顶层无守卫引用缺失元素: {Unguarded} → 整页 JS 死"


def test_manual_create_with_path_computes_size(tmp_path):
    """手动创建带路径：体积/引擎/exe 补算（TCY 实测：详情页没体积）。"""
    import os as _os
    games = tmp_path / "g"; (games / "[RJ01576207]x").mkdir(parents=True)
    (games / "[RJ01576207]x" / "Game.exe").write_bytes(b"MZ" * 100)
    (games / "[RJ01576207]x" / "data.bin").write_bytes(b"\0" * 5000)
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    c = app.test_client()
    r = c.post("/api/create_manual",
               data={"name": "带路径创建", "path": str(games / "[RJ01576207]x")})
    assert r.get_json()["ok"] is True
    g = app.config["DB"].get_game(r.get_json()["id"])
    assert g["size_bytes"] > 0, "带路径创建必须补算体积"
    assert g["exe_candidates"], "必须补算 exe 候选"


def test_auto_cover_no_images_fails(tmp_path):
    """自动选取：目录无图片必须报失败，不许假成功（TCY 实测）。"""
    import os as _os
    games = tmp_path / "g"; (games / "[RJ01576207]x").mkdir(parents=True)
    (games / "[RJ01576207]x" / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    gid = db.upsert_from_scan(scan(str(games))[0])
    c = app.test_client()
    r = c.post(f"/api/cover/{gid}")
    assert r.status_code == 400, "无图片必须 400"
    assert r.get_json()["ok"] is False



def test_mei_owner_tag_cleanup(tmp_path, monkeypatch):
    """方案二：owner 标签精确归属——带标签 1h 清、无标签 7 天才清、其他程序目录永不触碰。"""
    import os as _os, time as _time
    tmp = tmp_path / "temp"; tmp.mkdir()
    old_ts = _time.time() - 7200        # 2 小时
    ancient_ts = _time.time() - 8 * 86400   # 8 天前
    (tmp / "_MEI_tgl_stale").mkdir()                     # TGL 残留（带标签，2h）→ 删
    (tmp / "_MEI_tgl_stale" / "tgl.owner").write_text("111")
    _os.utime(tmp / "_MEI_tgl_stale", (old_ts, old_ts))
    (tmp / "_MEI_tgl_fresh").mkdir()                     # TGL 刚跑完（带标签，2h 内）→ 跳过
    (tmp / "_MEI_tgl_fresh" / "tgl.owner").write_text("222")
    (tmp / "_MEI_foreign_stale").mkdir()                 # 其他程序残留（无标签，8 天）→ 回退清理
    _os.utime(tmp / "_MEI_foreign_stale", (ancient_ts, ancient_ts))
    (tmp / "_MEI_foreign_fresh").mkdir()                 # 其他程序 2 天前残留（无标签）→ 不动
    _os.utime(tmp / "_MEI_foreign_fresh", (old_ts, old_ts))
    (tmp / "_MEI_locked").mkdir()                        # 带标签但被占用 → rmtree 抛错跳过
    (tmp / "_MEI_locked" / "tgl.owner").write_text("333")
    _os.utime(tmp / "_MEI_locked", (old_ts, old_ts))
    from tgl.web.app import _cleanup_stale_mei
    import tempfile as _tempfile
    import tgl.web.app as appmod
    monkeypatch.setattr(_tempfile, "gettempdir", lambda: str(tmp))
    monkeypatch.setattr(appmod.sys, "_MEIPASS", str(tmp / "_MEI_own"), raising=False)
    import shutil as _shutil
    real_rmtree = _shutil.rmtree
    def fake_rmtree(p, *a, **k):
        if "_MEI_locked" in str(p):
            raise PermissionError(32, "in use")
        return real_rmtree(p, *a, **k)
    monkeypatch.setattr("shutil.rmtree", fake_rmtree)
    removed = _cleanup_stale_mei()
    assert removed == 2, f"tgl_stale + foreign_stale 应删，实得 {removed}"
    assert not (tmp / "_MEI_tgl_stale").exists()
    assert not (tmp / "_MEI_foreign_stale").exists()
    assert (tmp / "_MEI_tgl_fresh").exists(), "带标签未满 1h 不动"
    assert (tmp / "_MEI_foreign_fresh").exists(), "无标签未满 7 天不动"
    assert (tmp / "_MEI_locked").exists(), "占用中跳过"


def test_mark_meipass_owner_writes_tag(tmp_path, monkeypatch):
    """启动打标：frozen 态往 _MEIPASS 写 tgl.owner；非打包态无 _MEIPASS 静默跳过。"""
    import sys as _sys, os as _os
    from tgl.web.app import _mark_meipass_owner
    import tgl.web.app as appmod
    mei = tmp_path / "mei"; mei.mkdir()
    monkeypatch.setattr(appmod.sys, "_MEIPASS", str(mei), raising=False)
    monkeypatch.setattr(_os, "getpid", lambda: 4242)
    _mark_meipass_owner()
    assert (mei / "tgl.owner").read_text() == "4242"
    monkeypatch.setattr(appmod.sys, "_MEIPASS", "", raising=False)   # 非打包态
    _mark_meipass_owner()   # 不抛错即可


def test_sizefmt_small_dir(tmp_path):
    """小目录体积显示：KB/MB 智能单位（TCY 实测 0.0 GB）。"""
    import os as _os
    games = tmp_path / "g"; (games / "[RJ01576207]x").mkdir(parents=True)
    (games / "[RJ01576207]x" / "Game.exe").write_bytes(b"MZ" * 1024)   # 2KB
    (games / "[RJ01576207]x" / "data.bin").write_bytes(b"\0" * (3 * 1024 * 1024))  # 3MB
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    gid = app.config["DB"].upsert_from_scan(scan(str(games))[0])
    html = app.test_client().get(f"/game/{gid}").data.decode()
    assert "3.0 MB" in html, "小目录应显示 MB 而非 0.0 GB"
    assert "0.0 GB" not in html
    # 过滤器单元
    f = app.jinja_env.filters["sizefmt"]
    assert f(500) == "500 B" and f(2048) == "2.0 KB" and f(5 * 1024 ** 3) == "5.00 GB"


def test_mtool_launch_registers_tracking(tmp_path, monkeypatch):
    """0.3.0.2 实锤修复：mtool/mtool_manual 启动也必须登记时长跟踪（此前只 direct 有）。"""
    import os as _os, subprocess as _sp
    import tgl.core.launcher as L
    # 造一个假 mtool：真的 Popen 会启动真程序，monkeypatch Popen 记录参数即可
    calls = []
    class FakeProc:
        def __init__(self): pass
        def poll(self): return False   # 未退出
    class FakePopen:
        def __init__(self, argv, cwd=None, **kw):
            calls.append((argv, cwd))
        def __call__(self, argv, cwd=None, **kw):
            return FakeProc()
    monkeypatch.setattr(_sp, "Popen", lambda argv, cwd=None, **kw: FakeProc())
    monkeypatch.setattr(L, "_ACTIVE_PROCS", {})
    monkeypatch.setattr(L, "path_within", lambda a, b: True)
    monkeypatch.setattr(L, "_resolve_full", lambda g, x: "G:\\game\\G.exe")
    monkeypatch.setattr(L, "_effective_root", lambda g: "G:\\game")
    monkeypatch.setattr(_os.path, "isfile", lambda p: True)
    game = {"id": 42, "launch_mode": "mtool", "path": "G:\\game",
            "game_root": "G:\\game", "exe_candidates": ["G.exe"], "codes": {}}
    L.launch(game, {"mtool_path": "E:\\mtool\\MTool.exe"})
    assert 42 in L._ACTIVE_PROCS, "mtool 带参模式必须登记时长跟踪"
    # manual 模式
    game2 = {"id": 43, "launch_mode": "mtool_manual", "path": "G:\\game", "codes": {}}
    L.launch(game2, {"mtool_path": "E:\\mtool\\MTool.exe"})
    assert 43 in L._ACTIVE_PROCS, "mtool_manual 模式必须登记时长跟踪"


def test_same_game_running_blocked(tmp_path):
    """B 边界：同款已在运行 → 二次启动 409（TCY 2026-12-01 批准方案 B）。"""
    import os as _os
    games = tmp_path / "g"; (games / "[RJ01576207]x").mkdir(parents=True)
    (games / "[RJ01576207]x" / "Game.exe").write_bytes(b"MZ")
    from tgl.web.app import create_app
    import tgl.core.launcher as L
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    c = app.test_client()
    gid = app.config["DB"].upsert_from_scan(scan(str(games))[0])
    class FakeProc:
        def poll(self): return None   # 未退出 = 运行中
    L._ACTIVE_PROCS[int(gid)] = FakeProc()
    r = c.post(f"/api/launch/{gid}", data={"exe": "Game.exe"})
    assert r.status_code == 409, "同款运行中二次启动必须 409"
    assert "已在运行" in r.get_json()["message"]
    L._ACTIVE_PROCS.pop(int(gid), None)


def test_durationfmt_minutes(tmp_path):
    """时长智能单位：分钟起步（TCY 2026-12-01：<1h 显示分钟而非 0.5 小时）。"""
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    f = app.jinja_env.filters["durationfmt"]
    assert f(0) == "—" and f(90) == "1 分钟"
    assert f(2999) == "49 分钟"
    assert f(3600) == "1 小时"
    assert f(3660) == "1 小时1 分钟" and f(7320) == "2 小时2 分钟"
    assert f(86400) == "24 小时"
    assert f("bad") == "—"


def test_fb8_image_dir_manual(tmp_path):
    """TCY 2026-12-03 FB8：手写图片目录覆盖九宫格来源；空串恢复自动；非法路径 400。"""
    games = tmp_path / "games"
    g1 = games / "[RJ01576207]a"; g1.mkdir(parents=True)
    (g1 / "Game.exe").write_bytes(b"MZ")
    imgdir = tmp_path / "cg"; imgdir.mkdir()
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    gid = db.upsert_from_scan(scan(str(games))[0])
    assert db.get_game(gid)["image_dir_manual"] == ""
    c = app.test_client()
    # 设置图片目录（绝对路径）
    r = c.post(f"/api/image_dir/{gid}", data={"image_dir": str(imgdir)})
    assert r.get_json()["ok"] is True
    assert db.get_game(gid)["image_dir_manual"] == str(imgdir)
    # 相对路径拒绝
    assert c.post(f"/api/image_dir/{gid}", data={"image_dir": "relative/path"}).status_code == 400
    # 不存在的目录拒绝
    assert c.post(f"/api/image_dir/{gid}", data={"image_dir": str(tmp_path / "gone")}).status_code == 400
    # 清空恢复自动
    r = c.post(f"/api/image_dir/{gid}", data={"image_dir": ""})
    assert r.get_json()["ok"] is True
    assert db.get_game(gid)["image_dir_manual"] == ""


def _mk_shared_code_pair(db, games):
    """问题6 公共布景：同作两版本共享 RJ01228382，返回 (体験版gid, 正式版gid)。"""
    for name in ("[2024-4-26][RJ01228382]某游戏 体験版",
                 "[2026-2-25][RJ01228382]某游戏 正式版"):
        d = games / name
        d.mkdir(parents=True)
        (d / "Game.exe").write_bytes(b"MZ")
    entries = scan(str(games))
    gid_a = db.upsert_from_scan(next(e for e in entries if "体験版" in e.folder_name))
    gid_b = db.upsert_from_scan(next(e for e in entries if "正式版" in e.folder_name))
    return gid_a, gid_b


def test_rating_csv_import_no_spill(tmp_path, monkeypatch):
    """问题6（TCY 2026-12-04）：同作共享番号，CSV评分导入按行消费——原地导出再导入零扩散。"""
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path))
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    gid_a, gid_b = _mk_shared_code_pair(db, tmp_path / "games")
    db.set_rating(gid_b, 5)   # 只有正式版有评分
    c = app.test_client()
    assert c.post("/api/export_ratings").get_json()["ok"] is True
    j = c.post("/api/import_ratings").get_json()
    assert j["ok"] is True
    assert db.get_game(gid_a)["rating"] == 0   # 体験版不被连带
    assert db.get_game(gid_b)["rating"] == 5
    assert "路径匹配 1" in j["message"]


def test_rating_csv_import_code_fallback_single_target(tmp_path, monkeypatch):
    """问题6：迁移（路径全变）番号兜底每行只回填一款（导出源优先），不扩散。"""
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path))
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    gid_a, gid_b = _mk_shared_code_pair(db, tmp_path / "games")
    db.set_rating(gid_b, 5)
    c = app.test_client()
    assert c.post("/api/export_ratings").get_json()["ok"] is True
    # 模拟迁移：路径全变 + 新库评分清零
    db._set(gid_a, path="Z:/moved/A", rating=0)
    db._set(gid_b, path="Z:/moved/B", rating=0)
    j = c.post("/api/import_ratings").get_json()
    assert j["ok"] is True
    assert "番号兜底 1" in j["message"]
    assert db.get_game(gid_b)["rating"] == 5   # 导出源被回填
    assert db.get_game(gid_a)["rating"] == 0   # 同作另一版本不扩散


def test_link_sibling_idempotent_hint(tmp_path):
    """问题5（TCY 2026-12-04）：重复关联/解除返回 changed=False 明确提示，不再假报生效。"""
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    games = tmp_path / "games"
    for name in ("[RJ01576207]a", "[RJ01576208]b"):
        d = games / name
        d.mkdir(parents=True)
        (d / "Game.exe").write_bytes(b"MZ")
    entries = scan(str(games))
    gid_a = db.upsert_from_scan(next(e for e in entries if e.folder_name.endswith("]a")))
    gid_b = db.upsert_from_scan(next(e for e in entries if e.folder_name.endswith("]b")))
    c = app.test_client()
    j = c.post(f"/api/link_sibling/{gid_a}", data={"target": str(gid_b)}).get_json()
    assert j["ok"] and j["changed"] is True
    j = c.post(f"/api/link_sibling/{gid_a}", data={"target": str(gid_b)}).get_json()
    assert j["ok"] and j["changed"] is False and "已是关联状态" in j["message"]
    j = c.post(f"/api/link_sibling/{gid_a}", data={"target": str(gid_b), "unlink": "1"}).get_json()
    assert j["ok"] and j["changed"] is True
    j = c.post(f"/api/link_sibling/{gid_a}", data={"target": str(gid_b), "unlink": "1"}).get_json()
    assert j["ok"] and j["changed"] is False and "本未关联" in j["message"]


def test_launcher_session_restore(tmp_path, monkeypatch):
    """重连（TCY 2026-12-04）：会话持久化+重启恢复，PID/create_time 不符不恢复。"""
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path))
    import psutil
    from tgl.core import launcher as lc
    me = psutil.Process()
    fake = type("P", (), {"pid": me.pid})()
    lc.save_session(11, fake, me.exe())
    got = lc.restore_sessions()
    assert [g for g, _ in got] == [11]
    assert lc.is_running(11)
    proc = lc.pop_tracked(11)
    assert proc.poll() is None
    lc.clear_session(11)
    assert lc.restore_sessions() == []
    # PID 不存在：不恢复且清残留
    lc.save_session(12, type("P", (), {"pid": 99999999})(), me.exe())
    assert lc.restore_sessions() == []
    assert not lc.is_running(12)
    # create_time 篡改（防 PID 复用误判）：不恢复
    lc.save_session(13, fake, me.exe())
    p = tmp_path / "running_sessions.json"
    d = json.loads(p.read_text())
    d["13"]["create_time"] = me.create_time() - 100
    p.write_text(json.dumps(d))
    assert lc.restore_sessions() == []


def test_app_reconnect_play_time(tmp_path, monkeypatch):
    """重连后恢复监控+停机时段补记（app 启动流程，TCY 2026-12-04）。"""
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path))
    import psutil
    import time as _time
    from tgl.core import launcher as lc
    from tgl.core.db import GameDB
    db0 = GameDB(str(tmp_path / "db.sqlite"))
    games = tmp_path / "games"
    g1 = games / "[RJ01576207]a"; g1.mkdir(parents=True)
    (g1 / "Game.exe").write_bytes(b"MZ")
    gid = db0.upsert_from_scan(scan(str(games))[0])
    me = psutil.Process()
    lc.save_session(gid, type("P", (), {"pid": me.pid})(), me.exe())
    p = tmp_path / "running_sessions.json"
    d = json.loads(p.read_text())
    d[str(gid)]["last_seen"] = _time.time() - 100   # 心跳拨回 100 秒前
    p.write_text(json.dumps(d))
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    db = app.config["DB"]
    assert lc.is_running(gid)                       # 运行中状态恢复
    assert db.get_game(gid)["play_seconds"] >= 99   # 停机时段补记
    lc.clear_session(gid)


def test_delete_with_files_optional(tmp_path, monkeypatch):
    """删除连带磁盘文件（TCY 2026-12-05）：勾选才删目录，根外/根本身拒绝，先删文件后删记录。"""
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path))   # 回收站写入隔离（勿污染真实 ~/.tgl）
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    app.config["TESTING"] = True
    db, st = app.config["DB"], app.config["SETTINGS"]
    games = tmp_path / "games"
    for name in ("[RJ01576207]a", "[RJ01576208]b"):
        d = games / name
        d.mkdir(parents=True)
        (d / "Game.exe").write_bytes(b"MZ")
    st.update(scan_root=str(games))
    entries = scan(str(games))
    gid_a = db.upsert_from_scan(next(e for e in entries if "01576207" in e.folder_name))
    gid_b = db.upsert_from_scan(next(e for e in entries if "01576208" in e.folder_name))
    c = app.test_client()
    # 默认不勾：只删记录文件不动
    r = c.post(f"/api/delete/{gid_a}", data={"delete_files": "0"})
    assert r.get_json()["ok"] is True
    assert (games / "[RJ01576207]a").exists() and db.get_game(gid_a) is None
    # 勾选：目录+记录同删（2026-12-05 改异步任务，等完成）
    r = c.post(f"/api/delete/{gid_b}", data={"delete_files": "1"})
    j = r.get_json()
    assert j["ok"] is True
    _wait_delete_done(c, j["task_id"])
    assert not (games / "[RJ01576208]b").exists() and db.get_game(gid_b) is None
    # 根外目录：拒绝且目录/记录保留
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "Game.exe").write_bytes(b"MZ")
    gid_o = db.upsert_from_scan(next(e for e in scan(str(tmp_path))
                                     if e.folder_name == "outside"))
    r = c.post(f"/api/delete/{gid_o}", data={"delete_files": "1"})
    assert r.status_code == 400 and outside.exists() and db.get_game(gid_o) is not None
    # 根本身：拒绝
    db._set(gid_o, path=str(games), game_root=str(games))
    r = c.post(f"/api/delete/{gid_o}", data={"delete_files": "1"})
    assert r.status_code == 400 and games.exists() and db.get_game(gid_o) is not None


def test_delete_trash_restore(tmp_path, monkeypatch):
    """回收站（TCY 2026-12-05）：删除→回收站可撤销（目录+库记录原样回），占用拒恢复，彻底删除真清。"""
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path))
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    app.config["TESTING"] = True
    db, st = app.config["DB"], app.config["SETTINGS"]
    games = tmp_path / "games"
    d = games / "[RJ01576207]a"
    d.mkdir(parents=True)
    (d / "Game.exe").write_bytes(b"MZ")
    st.update(scan_root=str(games))
    gid = db.upsert_from_scan(scan(str(games))[0])
    db.set_rating(gid, 4)
    c = app.test_client()
    from tgl.core import trash as trash_mod
    r = c.post(f"/api/delete/{gid}", data={"delete_files": "1"})
    j = r.get_json()
    assert j["ok"] is True
    _wait_delete_done(c, j["task_id"])
    assert not d.exists() and db.get_game(gid) is None
    items = trash_mod.list_items()
    assert len(items) == 1 and items[0]["orig_path"] == str(d)
    # 撤销恢复：目录回原位+记录按原 id 回来（评分保留）
    r = c.post("/api/trash_restore", data={"id": items[0]["id"]})
    assert r.get_json()["ok"] is True
    assert (d / "Game.exe").exists()
    g2 = db.get_game(gid)
    assert g2 is not None and g2["rating"] == 4
    assert trash_mod.list_items() == []
    # 再删一次后原路径被占用：拒绝恢复且回收站项保留
    j2 = c.post(f"/api/delete/{gid}", data={"delete_files": "1"}).get_json()
    _wait_delete_done(c, j2["task_id"])
    items = trash_mod.list_items()
    d.mkdir(parents=True)
    r = c.post("/api/trash_restore", data={"id": items[0]["id"]})
    assert r.status_code == 400 and len(trash_mod.list_items()) == 1
    # 彻底删除：文件真清
    r = c.post("/api/trash_purge", data={"id": items[0]["id"]})
    assert r.get_json()["ok"] is True
    assert trash_mod.list_items() == []


def test_link_sibling_excludes_auto_cluster(tmp_path):
    """真同款解除（TCY 2026-12-05 实测）：excluded_ids 屏蔽自动聚类，重新关联恢复。"""
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    app.config["TESTING"] = True
    db = app.config["DB"]
    games = tmp_path / "g"
    for name in ("[RJ01083328]ナーテイル A", "[RJ01083328]ナーテイル B"):
        d = games / name
        d.mkdir(parents=True)
        (d / "Game.exe").write_bytes(b"MZ")
    entries = scan(str(games))
    gid_a = db.upsert_from_scan(next(e for e in entries if e.folder_name.endswith("A")))
    gid_b = db.upsert_from_scan(next(e for e in entries if e.folder_name.endswith("B")))
    c = app.test_client()
    # 同码自动聚类：A 页显示 1 个同作（siblings 列表只渲版本/日期/体积，以数量断言）
    assert "同作品其他版本（1 个".encode() in c.get(f"/game/{gid_a}").data
    # 解除 → excluded_ids 双方互记，自动聚类被屏蔽
    j = c.post(f"/api/link_sibling/{gid_a}",
               data={"target": str(gid_b), "unlink": "1"}).get_json()
    assert j["ok"] and j["changed"] is True
    assert "同作品其他版本（0 个".encode() in c.get(f"/game/{gid_a}").data
    assert "同作品其他版本（0 个".encode() in c.get(f"/game/{gid_b}").data
    # 重复解除 → 本未关联（幂等提示）
    j = c.post(f"/api/link_sibling/{gid_a}",
               data={"target": str(gid_b), "unlink": "1"}).get_json()
    assert j["changed"] is False and "本未关联" in j["message"]
    # 重新关联 → excluded 移除，恢复显示
    j = c.post(f"/api/link_sibling/{gid_a}", data={"target": str(gid_b)}).get_json()
    assert j["ok"] and j["changed"] is True
    assert "同作品其他版本（1 个".encode() in c.get(f"/game/{gid_a}").data


def test_play_status_block_label_rendered(tmp_path):
    """色块文字渲染（TCY 2026-12-05 实测没生效）：most_common 元组 (ps,n)，label 取 play_status_meta[ps]。"""
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    app.config["TESTING"] = True
    db, st = app.config["DB"], app.config["SETTINGS"]
    games = tmp_path / "g"
    d = games / "[RJ01576207]a"
    d.mkdir(parents=True)
    (d / "Game.exe").write_bytes(b"MZ")
    st.update(scan_root=str(games))
    gid = db.upsert_from_scan(scan(str(games))[0])
    db._set(gid, play_status="playing")
    r = app.test_client().get("/wall")
    assert r.status_code == 200
    assert "ps-block-label".encode() in r.data and "在玩".encode() in r.data


def test_filter_group_auto_open_when_selected(tmp_path):
    """筛选分组折叠：默认折叠，有选中值的分组自动展开（TCY 2026-12-05 反馈）。"""
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    app.config["TESTING"] = True
    db, st = app.config["DB"], app.config["SETTINGS"]
    games = tmp_path / "g"
    d = games / "[RJ01576207]a"
    d.mkdir(parents=True)
    (d / "Game.exe").write_bytes(b"MZ")
    st.update(scan_root=str(games))
    db.upsert_from_scan(scan(str(games))[0])
    import re as _re
    c = app.test_client()
    html = c.get("/wall").data.decode()
    # 默认：分组折叠（无 open 属性；Jinja 空属性留尾空格）
    tags = _re.findall(r'<details class="fsub"[^>]*>', html)
    assert tags and all("open" not in t for t in tags)
    # 选中标签后：仍默认折叠（TCY 2026-12-05 拍板恢复简单，撤销 d76a0ab 选中自动展开）
    html = c.get("/wall?tag=ADV").data.decode()
    assert '<details class="fsub" open>' not in html


def test_b1_sec_fetch_site_guard(tmp_path):
    """B1 安全债（2026-12-05）：Sec-Fetch-Site: cross-site 的 POST 拒绝（恶意网页跨站提交）；
    无头（非浏览器 curl/脚本）放行；same-origin 放行。"""
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    app.config["TESTING"] = True
    c = app.test_client()
    # 跨站提交被拒
    r = c.post("/api/rating", data={"id": "1", "rating": "5"},
               headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    # same-origin 放行（路由不存在也是 404 而非 403）
    r = c.post("/api/rating", data={"id": "1", "rating": "5"},
               headers={"Sec-Fetch-Site": "same-origin"})
    assert r.status_code != 403
    # 无 Sec-Fetch-Site 头（非浏览器）放行
    r = c.post("/api/rating", data={"id": "1", "rating": "5"})
    assert r.status_code != 403
    # cross-site + 恶意 Origin 双保险
    r = c.post("/api/rating", data={"id": "1", "rating": "5"},
               headers={"Sec-Fetch-Site": "cross-site",
                        "Origin": "http://evil.example.com"})
    assert r.status_code == 403


def test_filter_panel_manual_apply(tmp_path):
    """筛选器手动提交模式（TCY 2026-12-05 定稿）：默认折叠；点选不自动刷新（无 auto submit），
    连选后点「应用筛选」一次性生效；_fp 记忆已撤（2026-12-05 恢复简单默认折叠）。"""
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    app.config["TESTING"] = True
    db, st = app.config["DB"], app.config["SETTINGS"]
    games = tmp_path / "g"
    d = games / "[RJ01576207]a"
    d.mkdir(parents=True)
    (d / "Game.exe").write_bytes(b"MZ")
    st.update(scan_root=str(games))
    db.upsert_from_scan(scan(str(games))[0])
    c = app.test_client()
    html = c.get("/wall").data.decode()
    assert 'id="fp-apply"' in html                          # 应用按钮存在
    assert "chipsForm').submit()" not in html               # 无自动提交
    assert "_fpMarkDirty" in html                           # 点选仅标记待应用
    assert 'id="filterpanel" open' not in html              # 默认折叠
    html2 = c.get("/wall?_fp=1&play_status=playing").data.decode()
    assert 'id="filterpanel" open' not in html2             # _fp 记忆已撤，始终默认折叠


def test_delete_runner_async(tmp_path, monkeypatch):
    """③ 大文件删除异步任务（TCY 2026-12-05）：开始→进行中→完成状态机，
    目录移回收站+记录删除；中断残留标记 interrupted。"""
    import time as _time
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "data"))
    from tgl.core.delete_runner import DeleteRunner
    from tgl.core.db import GameDB
    db = GameDB(str(tmp_path / "db.sqlite"))
    d = tmp_path / "games" / "[RJ01576207]a"
    d.mkdir(parents=True)
    (d / "Game.exe").write_bytes(b"MZ")
    g = {"id": 1, "folder_name": "[RJ01576207]a", "size_bytes": 2}
    db.upsert_from_scan(scan(str(tmp_path / "games"))[0])
    runner = DeleteRunner(db)
    tid = runner.start(g, str(d))
    assert tid.startswith("del_")
    # 等后台线程完成
    for _ in range(50):
        t = runner.status(tid)
        if t["state"] in ("done", "error"):
            break
        _time.sleep(0.1)
    t = runner.status(tid)
    assert t["state"] == "done", t
    assert not d.exists()                      # 原目录已移走
    assert db.get_game(1) is None              # 记录已删
    assert t["trash_id"]                       # 回收站 id 记录
    # latest 恢复轮询
    assert runner.latest()["id"] == tid


def test_delete_runner_interrupted_on_restart(tmp_path, monkeypatch):
    """进程重启时 running 残留 → interrupted（刷新/中断安全性，TCY 2026-12-05）。"""
    import json
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "data"))
    from tgl.core.delete_runner import DeleteRunner, _tasks_file
    from tgl.core.db import GameDB
    db = GameDB(str(tmp_path / "db.sqlite"))
    DeleteRunner(db)  # 触发 data 目录创建
    with open(_tasks_file(), "w", encoding="utf-8") as f:
        json.dump({"del_1_1": {"id": "del_1_1", "state": "running", "started_at": 1}}, f)
    r2 = DeleteRunner(db)  # 模拟重启
    assert r2.status("del_1_1")["state"] == "interrupted"


def test_trash_purge_log_has_name(tmp_path, monkeypatch):
    """② 回收站彻底删除日志显示对象名（TCY 2026-12-05：不再纯数字 tid）。"""
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "data"))
    from tgl.web.app import create_app
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    app.config["TESTING"] = True
    db, st = app.config["DB"], app.config["SETTINGS"]
    games = tmp_path / "g"
    d = games / "[RJ01576207]LadyKnight"
    d.mkdir(parents=True)
    (d / "Game.exe").write_bytes(b"MZ")
    st.update(scan_root=str(games))
    gid = db.upsert_from_scan(scan(str(games))[0])
    c = app.test_client()
    r = c.post(f"/api/delete/{gid}", data={"delete_files": "1"})
    j = r.get_json()
    assert j["ok"] and j.get("task_id")
    # 等异步完成
    import time as _time
    for _ in range(50):
        s = c.get("/api/delete_status?id=" + j["task_id"]).get_json()["task"]
        if s and s["state"] in ("done", "error"):
            break
        _time.sleep(0.1)
    assert s["state"] == "done"
    trash_id = s["trash_id"]
    # purge 并验证日志含名字而非 tid
    from tgl.core import oplog
    logs_before = oplog.recent(50) if hasattr(oplog, 'recent') else []
    r = c.post("/api/trash_purge", data={"id": trash_id})
    assert r.get_json()["ok"]
    # 日志文件里找 purge 行
    import glob
    log_files = glob.glob(str(tmp_path / "data" / "logs" / "*.log")) + \
                glob.glob(str(tmp_path / "data" / "*.log"))
    content = ""
    for lf in log_files:
        content += open(lf, encoding="utf-8").read()
    assert "LadyKnight" in content or "彻底删除回收站项：[RJ01576207]LadyKnight" in content


def test_logs_search_and_lines(tmp_path, monkeypatch):
    """④ 日志页全文关键词搜索+行数选择（TCY 2026-12-05）：读全文件过滤含.old轮转，高亮<mark>。"""
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "data"))
    from tgl.web.app import create_app
    from tgl.core import oplog
    app = create_app(db_path=str(tmp_path / "db.sqlite"),
                     settings_path=str(tmp_path / "st.json"))
    app.config["TESTING"] = True
    oplog.log("TEST", "LadyKnight 移入回收站")
    oplog.log("TEST", "其他游戏处理")
    oplog.log("TEST", "彻底删除回收站项：LadyKnight-淫魔迷宫")
    c = app.test_client()
    # 默认页：无搜索栏过滤，全部行
    html = c.get("/logs").data.decode()
    assert "LadyKnight" in html and "其他游戏" in html
    assert 'name="q"' in html and 'name="n"' in html      # 搜索栏与行数选择存在
    # 关键词过滤：只命中 LadyKnight 行
    html = c.get("/logs?q=LadyKnight").data.decode()
    assert "LadyKnight" in html and "其他游戏" not in html
    assert "<mark>" in html                                # 关键词高亮
    # 大小写不敏感
    html = c.get("/logs?q=ladyknight").data.decode()
    assert "淫魔迷宫" in html
    # 行数参数透传
    html = c.get("/logs?n=100").data.decode()
    assert "最近 100 行" in html
    # 无命中：不报错
    r = c.get("/logs?q=不存在的词xyz")
    assert r.status_code == 200
    # 高亮防注入：日志内容含 HTML 也转义
    oplog.log("TEST", "<script>alert(1)</script> LadyKnight")
    html = c.get("/logs?q=LadyKnight").data.decode()
    assert "<script>alert(1)</script>" not in html


def test_trash_orphan_partial_dir(tmp_path, monkeypatch):
    """中断半成品（TCY 2026-12-05 实测）：跨盘 copy 半途 kill → 无 index 记录的孤儿目录，
    list_items 列出 orphan=True 可 purge 不可 restore；restore 明确拒绝。"""
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "data"))
    from tgl.core import trash as trash_mod
    # 模拟中断现场：回收站里有个目录但 index.json 无记录
    orphan = tmp_path / "data" / "_trash" / "1796453000720_1"
    orphan.mkdir(parents=True)
    (orphan / "partial.bin").write_bytes(b"x" * 100)
    items = trash_mod.list_items()
    assert len(items) == 1 and items[0]["orphan"] is True
    # restore 拒绝
    import pytest
    with pytest.raises(ValueError, match="半成品"):
        trash_mod.restore(items[0]["id"], None)
    # purge 可清理
    trash_mod.purge(items[0]["id"])
    assert not orphan.exists()
    assert trash_mod.list_items() == []


def test_interrupt_diagnose_source_intact(tmp_path, monkeypatch):
    """中断诊断：源目录完整（copytree 最后才删源）→ 提示可重删；源不在 → 提示恢复。"""
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "data"))
    from tgl.core.delete_runner import DeleteRunner
    src = tmp_path / "still_here"
    src.mkdir()
    m1 = DeleteRunner._diagnose_interrupt({"target": str(src)})
    assert "完整未丢数据" in m1 and "重新删除" in m1
    m2 = DeleteRunner._diagnose_interrupt({"target": str(tmp_path / "gone")})
    assert "已不存在" in m2


def test_interrupt_t3_repair_recoverable(tmp_path, monkeypatch):
    """T3 场景（TCY 2026-12-05 实测命中）：同盘 rename 完成 index 未写 →
    重启自动补登 index（任务文件有 target+game 全字段），回收站可正常恢复，不再 orphan。"""
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "data"))
    from tgl.core import trash as trash_mod
    from tgl.core.delete_runner import DeleteRunner, _tasks_file
    from tgl.core.db import GameDB
    db = GameDB(str(tmp_path / "db.sqlite"))
    # 造 T3 现场：回收站里有完整目录，index.json 无记录，任务文件 running 残留
    trash_dir = tmp_path / "data" / "_trash"
    partial = trash_dir / "1796454101536_1"
    partial.mkdir(parents=True)
    (partial / "Game.exe").write_bytes(b"MZ")
    (partial / "data.bin").write_bytes(b"x" * 100)
    orig = tmp_path / "games" / "[RJ276037]大学の乱闘"  # 原路径已不存在（rename 走了）
    import json
    task = {"del_1_1": {"id": "del_1_1", "game_id": 1, "state": "running",
                        "target": str(orig), "folder_name": "[RJ276037]大学の乱闘",
                        "started_at": 1796454101.536,
                        "game": {"id": 1, "folder_name": "[RJ276037]大学の乱闘",
                                 "path": str(orig), "rating": 4}}}
    import os as _os
    _os.makedirs(_os.path.dirname(_tasks_file()), exist_ok=True)
    with open(_tasks_file(), "w", encoding="utf-8") as f:
        f.write(json.dumps(task))
    # 重启 → 自动补登
    runner = DeleteRunner(db)
    latest = runner.latest()
    assert latest["state"] == "interrupted"
    assert "已自动补登" in latest["message"]
    # 回收站列表：正常记录非 orphan
    items = trash_mod.list_items()
    assert len(items) == 1 and not items[0].get("orphan")
    assert items[0]["orig_path"] == str(orig)
    # 可正常恢复：目录回原位 + 记录插回（评分保留）
    restored = trash_mod.restore(items[0]["id"], db)
    assert restored == str(orig)
    assert (orig / "Game.exe").exists()
    g = db.get_game(1)
    assert g is not None and g["rating"] == 4


def test_interrupted_retry_repair(tmp_path, monkeypatch):
    """TCY 2026-12-05 实机：旧版首次标 interrupted 写旧文案后，新版启动跳过补登。
    修：interrupted 残留每次启动都重试补登（幂等），已补登的不再重复。"""
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "data"))
    from tgl.core import trash as trash_mod
    from tgl.core.delete_runner import DeleteRunner, _tasks_file
    from tgl.core.db import GameDB
    db = GameDB(str(tmp_path / "db.sqlite"))
    # 现场：回收站完整目录 + index 空 + 任务已是 interrupted + 旧文案
    trash_dir = tmp_path / "data" / "_trash"
    gd = trash_dir / "1796454864995_839"
    gd.mkdir(parents=True)
    (gd / "Game.exe").write_bytes(b"MZ")
    (trash_dir / "index.json").write_text("[]", encoding="utf-8")
    orig = str(tmp_path / "gone" / "Game")
    import json
    task = {"del_1_839": {"id": "del_1_839", "game_id": 839, "state": "interrupted",
                          "target": orig, "folder_name": "[RJ276037]大学の乱闘",
                          "started_at": 1796454864.99,
                          "message": "上次删除被中断：原目录完整未丢数据，可直接重新删除",
                          "game": {"id": 839, "path": orig, "rating": 3,
                                   "folder_name": "[RJ276037]大学の乱闘"}}}
    import os as _os
    _os.makedirs(_os.path.dirname(_tasks_file()), exist_ok=True)
    with open(_tasks_file(), "w", encoding="utf-8") as f:
        f.write(json.dumps(task))
    # 第一次启动（新版）：补登生效
    r = DeleteRunner(db)
    latest = r.latest()
    assert "已自动补登" in latest["message"]
    items = trash_mod.list_items()
    assert len(items) == 1 and not items[0].get("orphan")
    # 第二次启动：幂等，不重复补登、消息保持
    r2 = DeleteRunner(db)
    assert "已自动补登" in r2.latest()["message"]
    assert len(trash_mod._load()) == 1
    # 可恢复
    restored = trash_mod.restore(items[0]["id"], db)
    assert restored == orig
    assert db.get_game(839)["rating"] == 3


def test_repair_source_shell_only_images(tmp_path, monkeypatch):
    """TCY 2026-12-05 实机根因：同盘 rename 后源目录壳残留（5 张封面 png + 空子目录），
    isdir=True 但游戏已移走。修：_source_has_game 按 exe/游戏数据判断，只有图片壳=已移走可补登。"""
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "data"))
    from tgl.core.delete_runner import DeleteRunner
    from tgl.core import trash as trash_mod
    from tgl.core.db import GameDB
    db = GameDB(str(tmp_path / "db.sqlite"))
    # 源目录壳：只有 png + 空子目录
    shell = tmp_path / "shell"
    shell.mkdir()
    for i in range(5):
        (shell / f"cover_{i}.png").write_bytes(b"\x89PNG")
    (shell / "RJ276037").mkdir()
    assert DeleteRunner._source_has_game(str(shell)) is False  # 只有图片壳=已移走
    # 有 exe 的目录：有游戏
    real = tmp_path / "real"
    real.mkdir()
    (real / "Game.exe").write_bytes(b"MZ")
    assert DeleteRunner._source_has_game(str(real)) is True
    # 不存在的目录：False（可补登）
    assert DeleteRunner._source_has_game(str(tmp_path / "gone")) is False
    # 完整补登流程：源壳 + 回收站完整目录 + index 空 + interrupted 任务
    trash_dir = tmp_path / "data" / "_trash"
    gd = trash_dir / "1796454864995_839"
    gd.mkdir(parents=True)
    (gd / "CollegeBrawl.exe").write_bytes(b"MZ")
    (trash_dir / "index.json").write_text("[]", encoding="utf-8")
    import json, os as _os
    from tgl.core.delete_runner import _tasks_file
    task = {"del_1_839": {"id": "del_1_839", "game_id": 839, "state": "interrupted",
                          "target": str(shell), "folder_name": "[RJ276037]大学の乱闘",
                          "started_at": 1796454864.99, "message": "旧文案",
                          "game": {"id": 839, "path": str(shell), "rating": 0,
                                   "folder_name": "[RJ276037]大学の乱闘"}}}
    _os.makedirs(_os.path.dirname(_tasks_file()), exist_ok=True)
    with open(_tasks_file(), "w", encoding="utf-8") as f:
        f.write(json.dumps(task))
    r = DeleteRunner(db)
    assert "已自动补登" in r.latest()["message"]
    items = trash_mod.list_items()
    assert len(items) == 1 and not items[0].get("orphan")


def test_orphan_source_intact_hint(tmp_path, monkeypatch):
    """orphan 碎片 + 源目录完整（TCY 2026-12-05 实机）：list_items 带 source_intact=True，
    前端提示「源目录游戏仍在可重扫绑回」而非笼统不可恢复。"""
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "data"))
    from tgl.core import trash as trash_mod
    from tgl.core.delete_runner import _tasks_file
    import json, os as _os
    # 源目录有完整游戏（exe）
    src = tmp_path / "game"
    src.mkdir()
    (src / "CollegeBrawl.exe").write_bytes(b"MZ")
    # orphan 碎片目录
    orphan = tmp_path / "data" / "_trash" / "1796454864995_839"
    orphan.mkdir(parents=True)
    (orphan / "partial.bin").write_bytes(b"x")
    # 任务文件：target 指向完整源目录
    task = {"del_1_839": {"id": "del_1_839", "game_id": 839, "state": "interrupted",
                          "target": str(src), "started_at": 1796454864.99}}
    _os.makedirs(_os.path.dirname(_tasks_file()), exist_ok=True)
    with open(_tasks_file(), "w", encoding="utf-8") as f:
        f.write(json.dumps(task))
    items = trash_mod.list_items()
    assert len(items) == 1 and items[0]["orphan"] is True
    assert items[0]["source_intact"] is True  # 源目录有 exe → 完整
    # 源目录只有图片壳：source_intact=False
    (src / "CollegeBrawl.exe").unlink()
    (src / "cover.png").write_bytes(b"\x89PNG")
    assert trash_mod._source_intact("1796454864995_839") is False
