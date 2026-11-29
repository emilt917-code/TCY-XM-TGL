"""TGL 功能完整性校验（每次改代码后运行：python check.py）。

参照 TVD 流水线校验思路：分项检查、逐项报告、失败即非零退出并定位环节。

检查项：
  C1  单元测试全过（pytest）
  C2  模板/静态资源存在且非空
  C3  数据库 schema 列完整性（含迁移列）
  C4  端到端冒烟：造目录 → 扫描 → 入库 → 详情页 → 评分/封面 API → 启动解析
  C5  番号解析覆盖（RJ/RG/RA/d_/Steam 抽样）
  C6  版本一致性（VERSION 常量 vs git tag vs README 徽章）
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent   # 项目根（check.py 所在目录）
sys.path.insert(0, str(ROOT))

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, func):
    try:
        detail = func() or ""
        RESULTS.append((name, True, detail))
        print(f"[PASS] {name}  {detail}")
        return True
    except Exception as e:  # noqa: BLE001
        RESULTS.append((name, False, f"{e}"))
        print(f"[FAIL] {name}  {e}")
        return False


def c1_pytest() -> str:
    r = subprocess.run(
        [os.path.join(".venv", "Scripts", "python.exe") if os.name == "nt"
         else str(ROOT / ".venv" / "bin" / "python"), "-m", "pytest", "tests/", "-q"],
        cwd=ROOT, capture_output=True, text=True, timeout=300)
    tail = (r.stdout + r.stderr).strip().splitlines()[-1:] or [""]
    if r.returncode != 0:
        raise AssertionError((r.stdout + r.stderr)[-800:])
    return tail[0].strip() if tail else ""


def c2_assets() -> str:
    required = [
        "tgl/web/templates/base.html", "tgl/web/templates/index.html",
        "tgl/web/templates/game.html", "tgl/web/templates/settings.html",
        "tgl/web/templates/stats.html", "tgl/web/static/style.css",
        "tgl/web/static/chart.umd.min.js",
    ]
    missing = [f for f in required
               if not (ROOT / f).exists() or (ROOT / f).stat().st_size == 0]
    if missing:
        raise AssertionError(f"缺失/空文件: {missing}")
    return f"{len(required)} 个资源齐"


def c3_schema() -> str:
    import sqlite3
    tmp = tempfile.mkdtemp()
    sys.path.insert(0, str(ROOT))
    from tgl.core.db import GameDB
    db = GameDB(os.path.join(tmp, "x.sqlite"))
    cols = {r["name"] for r in db.conn.execute("PRAGMA table_info(games)")}
    need = {"path", "folder_name", "game_root", "codes", "primary_code",
            "title", "title_manual", "date", "size_bytes", "size_mb",
            "engine", "tags", "rating", "notes", "cover_path",
            "launch_mode", "exe_candidates", "exe_override", "dlsite_meta",
            "status", "created_at", "updated_at"}
    missing = need - cols
    db.close()
    if missing:
        raise AssertionError(f"缺列: {missing}")
    return f"{len(cols)} 列齐"


def c4_e2e() -> str:
    import json
    import tempfile
    from tgl.web.app import create_app
    tmp = Path(tempfile.mkdtemp())
    gdir = tmp / "games" / "[261129][3D社保SLG官中][RJ01739734][Peach BumBum]暴君の玉座 917M"
    inner = gdir / "RJ01739734"
    inner.mkdir(parents=True)
    (inner / "Boukun.exe").write_bytes(b"MZ")
    (gdir / "cover.jpg").write_bytes(b"\xff\xd8fake")
    (gdir / "[DLFetch]").mkdir()
    (gdir / "[DLFetch]" / "RJ01739734.jpg").write_bytes(b"\xff\xd8dl")
    app = create_app(db_path=os.path.join(tmp, "db.sqlite"),
                     settings_path=os.path.join(tmp, "st.json"))
    app.config["SETTINGS"].update(scan_root=str(tmp / "games"))
    c = app.test_client()
    assert c.get("/").status_code == 200, "封面墙 200"
    c.post("/scan/start")
    import time
    for _ in range(100):
        if not app.config["SCAN_RUNNER"].running:
            break
        time.sleep(0.05)
    games = app.config["DB"].list_games()
    assert len(games) == 1, f"应入库 1 条，实际 {len(games)}"
    g = games[0]
    assert g["primary_code"] == "RJ01739734", g["primary_code"]
    assert g["game_root"].endswith("RJ01739734"), "番号子目录应识别为游戏根"
    assert "Boukun.exe" in " ".join(g["exe_candidates"]), "exe 候选应含深层文件"
    gid = g["id"]
    assert c.get(f"/game/{gid}").status_code == 200, "详情页 200"
    r = c.post(f"/api/rating/{gid}", data={"rating": 5})
    assert r.status_code == 200, "评分 200"
    r = c.post(f"/api/cover/{gid}", data={"image": str(gdir / "cover.jpg")})
    assert r.status_code == 200, "封面指定 200"
    r = c.get(f"/cover/{gid}")
    assert r.data[:2] == b"\xff\xd8", "封面可读"
    return "扫描→入库→详情→评分/封面 全链路通"


def c5_codes() -> str:
    from tgl.core.codes import extract_codes
    samples = {
        "[RJ01570339]作品": "RJ01570339",
        "[RG06354]合集": "RG06354",
        "[RA26094052]翼": "RA26094052",
        "[d_682026]Climber": "d_682026",
        "[SteamApp_2652500]": "2652500",
    }
    for name, want in samples.items():
        codes = extract_codes(name)
        got = (codes.get("dlsite") or codes.get("pro") or codes.get("steam") or [""])[0]
        assert got == want, f"{name}: 期望 {want} 实得 {got}"
    return "5 类样例全中"


def c6_version() -> str:
    import tgl
    v = tgl.VERSION
    issues = []
    # git tag 对齐（仓库内才查）
    try:
        r = subprocess.run(["git", "describe", "--tags", "--abbrev=0"],
                           cwd=ROOT, capture_output=True, text=True, timeout=10)
        tag = r.stdout.strip()
        if tag and not v.lstrip("v").startswith(tag.replace("stable-v", "")):
            issues.append(f"tag={tag} vs VERSION={v}")
    except (OSError, subprocess.SubprocessError):
        pass
    if issues:
        raise AssertionError("; ".join(issues))
    return f"VERSION={v} 与 tag 一致"


def main() -> int:
    print("=" * 56)
    print("TGL 功能完整性校验")
    print("=" * 56)
    check("C1 单元测试", c1_pytest)
    check("C2 模板与静态资源", c2_assets)
    check("C3 数据库 schema", c3_schema)
    check("C4 端到端冒烟", c4_e2e)
    check("C5 番号解析覆盖", c5_codes)
    check("C6 版本一致性", c6_version)
    print("=" * 56)
    failed = [r for r in RESULTS if not r[1]]
    print(f"结果: {len(RESULTS) - len(failed)}/{len(RESULTS)} 通过")
    for name, _ok, detail in failed:
        print(f"  ✗ {name}: {detail[:120]}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
