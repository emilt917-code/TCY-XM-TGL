"""Steam 官方 appmanifest 映射：普通扫描、增量补录与冲突防护。"""
import json

from tgl.core.db import GameDB
from tgl.core.scan_runner import ScanRunner
from tgl.core.scanner import scan
from tgl.core.settings import Settings
from tgl.core.steam_manifest import load_steam_manifest_map


def _library(tmp_path, with_manifest=True):
    steamapps = tmp_path / "steamapps"
    game = steamapps / "common" / "Red Dead Redemption 2"
    game.mkdir(parents=True)
    (game / "Game.exe").write_bytes(b"MZ")
    if with_manifest:
        (steamapps / "appmanifest_1174180.acf").write_text(
            '"AppState"\n{\n "appid" "1174180"\n "name" "Red Dead Redemption 2"\n'
            ' "installdir" "Red Dead Redemption 2"\n}', encoding="utf-8")
    return steamapps / "common", game


def test_scan_uses_official_manifest_without_folder_appid(tmp_path):
    common, game = _library(tmp_path)
    entry = scan(str(common))[0]
    assert entry.codes["steam"] == ["1174180"]
    assert entry.primary_code == "steam:1174180"
    assert entry.title == "Red Dead Redemption 2"
    assert entry.path == str(game)


def test_manifest_conflict_and_non_steam_root_fail_closed(tmp_path):
    common, _ = _library(tmp_path, with_manifest=False)
    steamapps = common.parent
    for appid in ("111", "222"):
        (steamapps / f"appmanifest_{appid}.acf").write_text(
            f'"appid" "{appid}" "installdir" "Red Dead Redemption 2"', encoding="utf-8")
    assert load_steam_manifest_map(str(common)) == {}
    assert load_steam_manifest_map(str(tmp_path)) == {}


def test_incremental_scan_enriches_old_record_without_overwriting_manual(tmp_path):
    common, game = _library(tmp_path, with_manifest=False)
    db = GameDB(str(tmp_path / "db.sqlite"))
    gid = db.upsert_from_scan(scan(str(common))[0])
    db._set(gid, rating=5, notes="保留备注", platform="dlsite", platform_manual=1)
    before_mtime = db.get_game(gid)["dir_mtime"]
    (common.parent / "appmanifest_1174180.acf").write_text(
        '"appid" "1174180" "name" "Red Dead Redemption 2" '
        '"installdir" "Red Dead Redemption 2"', encoding="utf-8")
    settings = Settings(str(tmp_path / "settings.json"))
    settings.update(scan_root=str(common))
    runner = ScanRunner(db, settings)
    assert runner.start(force=False)
    runner.thread.join(5)
    assert not runner.running
    saved = db.get_game(gid)
    assert saved["codes"]["steam"] == ["1174180"]
    assert saved["primary_code"] == "steam:1174180"
    assert saved["platform"] == "dlsite" and saved["platform_manual"] == 1
    assert saved["rating"] == 5 and saved["notes"] == "保留备注"
    assert saved["dir_mtime"] == before_mtime
    assert saved["size_bytes"] == 2  # 未变化目录没有被重扫字段覆盖
    db.close()
