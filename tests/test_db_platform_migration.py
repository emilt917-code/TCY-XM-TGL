"""数据库平台字段迁移测试：schema 升级 + 导出导入新字段。"""
import json
import os
import tempfile
import pytest

from tgl.core.db import GameDB


class TestPlatformMigration:
    def test_new_columns_exist(self):
        with tempfile.TemporaryDirectory() as td:
            db = GameDB(os.path.join(td, "test.db"))
            cols = [r["name"] for r in db.conn.execute("PRAGMA table_info(games)")]
            for col in ("platform", "platform_manual", "platform_meta_manual",
                        "fanza_meta", "steam_meta", "vndb_meta"):
                assert col in cols, f"missing column: {col}"
            db.close()

    def test_old_db_upgrade(self):
        """模拟旧库（无 platform 列）升级后新列存在。"""
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "old.db")
            # 先建一个不含新列的旧库
            import sqlite3
            conn = sqlite3.connect(path)
            conn.execute("""CREATE TABLE games (
                id INTEGER PRIMARY KEY, path TEXT UNIQUE, folder_name TEXT,
                codes TEXT DEFAULT '{}', primary_code TEXT, title TEXT DEFAULT '',
                date TEXT DEFAULT '', size_bytes INTEGER DEFAULT 0, size_mb REAL,
                engine TEXT DEFAULT '未知', tags TEXT DEFAULT '[]',
                rating INTEGER DEFAULT 0, notes TEXT DEFAULT '', cover_path TEXT DEFAULT '',
                launch_mode TEXT DEFAULT 'direct', exe_candidates TEXT DEFAULT '[]',
                status TEXT DEFAULT 'active', created_at REAL, updated_at REAL
            )""")
            conn.commit()
            conn.close()
            # 用 GameDB 打开（触发迁移）
            db = GameDB(path)
            cols = [r["name"] for r in db.conn.execute("PRAGMA table_info(games)")]
            for col in ("platform", "platform_manual", "platform_meta_manual",
                        "fanza_meta", "steam_meta", "vndb_meta"):
                assert col in cols, f"upgrade missing column: {col}"
            db.close()

    def test_auto_migration_repairs_old_platform_and_preserves_manual(self):
        """旧版后抓覆盖的 Steam 自动改回 DLsite；新版手动 Steam 不被迁移覆盖。"""
        with tempfile.TemporaryDirectory() as td:
            db = GameDB(os.path.join(td, "test.db"))
            codes = json.dumps({"dlsite": ["RJ01000001"], "steam": ["3782910"], "pro": []})
            for path, manual in (("/test/auto", 0), ("/test/manual", 1)):
                db.conn.execute(
                    "INSERT INTO games(path, folder_name, codes, platform, platform_manual) VALUES(?,?,?,?,?)",
                    (path, "Test", codes, "steam", manual))
            db.conn.commit()
            db._migrate_platform()
            rows = db.conn.execute("SELECT path, platform FROM games ORDER BY path").fetchall()
            assert {r["path"]: r["platform"] for r in rows} == {
                "/test/auto": "dlsite", "/test/manual": "steam"}
            db.close()

    def test_platform_field_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            db = GameDB(os.path.join(td, "test.db"))
            # 插入一条记录
            db.conn.execute(
                "INSERT INTO games(path, folder_name, platform, fanza_meta, steam_meta, vndb_meta) "
                "VALUES(?,?,?,?,?,?)",
                ("/test/game", "TestGame", "steam",
                 json.dumps({"title": "FanzaGame"}),
                 json.dumps({"title": "SteamGame", "appid": "12345"}),
                 json.dumps({"title": "VndbGame", "rating": 85.0}))
            )
            db.conn.commit()
            g = db.conn.execute("SELECT * FROM games WHERE path=?", ("/test/game",)).fetchone()
            assert g["platform"] == "steam"
            assert json.loads(g["fanza_meta"])["title"] == "FanzaGame"
            assert json.loads(g["steam_meta"])["appid"] == "12345"
            assert json.loads(g["vndb_meta"])["rating"] == 85.0
            db.close()


class TestExportImportPlatform:
    def test_full_export_includes_platform_fields(self):
        """全量导出包含 platform/fanza_meta/steam_meta/vndb_meta。"""
        with tempfile.TemporaryDirectory() as td:
            db = GameDB(os.path.join(td, "test.db"))
            db.conn.execute(
                "INSERT INTO games(path, folder_name, platform, steam_meta) VALUES(?,?,?,?)",
                ("/test/game", "TestGame", "steam", json.dumps({"title": "Test"}))
            )
            db.conn.commit()
            from tgl.web.app import _full_game_fields
            fields = _full_game_fields(db)
            keys = [f[0] for f in fields]
            for k in ("platform", "platform_manual", "platform_meta_manual",
                      "fanza_meta", "steam_meta", "vndb_meta"):
                assert k in keys, f"export field missing: {k}"
            db.close()

    def test_import_conv_meta_json(self):
        """导入时 meta 字段走 JSON 序列化（与 dlsite_meta 一致）。"""
        from tgl.web.app import _full_game_fields
        with tempfile.TemporaryDirectory() as td:
            db = GameDB(os.path.join(td, "test.db"))
            fields = _full_game_fields(db)
            for key, write_to, conv in fields:
                if key in ("fanza_meta", "steam_meta", "vndb_meta", "platform_meta_manual"):
                    assert conv in ("fanza_meta", "steam_meta", "vndb_meta", "platform_meta_manual"), \
                        f"conv not set for {key}: {conv}"
            db.close()
