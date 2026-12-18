"""SQLite 数据层：games 表与常用操作。"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time

from .platforms import preferred_platform
from .codes import primary_code as prioritized_code

DEFAULT_DB = "tgl.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    path           TEXT NOT NULL UNIQUE,       -- 游戏目录绝对路径
    folder_name    TEXT NOT NULL,
    codes          TEXT NOT NULL DEFAULT '{}', -- JSON: {dlsite:[],pro:[],steam:[]}
    primary_code   TEXT,
    title          TEXT DEFAULT '',
    title_manual   TEXT DEFAULT '',            -- 手动修正的标题
    date           TEXT DEFAULT '',            -- 下载日期（归一化）
    size_bytes     INTEGER DEFAULT 0,
    size_mb   REAL,                       -- 文件名标注的体积
    engine         TEXT DEFAULT '未知',
    tags           TEXT NOT NULL DEFAULT '[]', -- JSON 数组
    rating         INTEGER DEFAULT 0,          -- 0-5
    notes          TEXT DEFAULT '',
    cover_path     TEXT DEFAULT '',
    screenshot_dir TEXT DEFAULT '',            -- Steam 官方截图目录（自动发现，只读）
    launch_mode    TEXT DEFAULT 'direct',      -- direct / mtool
    exe_candidates TEXT NOT NULL DEFAULT '[]', -- JSON 数组
    status         TEXT DEFAULT 'active',      -- active / missing
    created_at     REAL,
    updated_at     REAL
);
CREATE INDEX IF NOT EXISTS idx_games_code ON games(primary_code);
CREATE INDEX IF NOT EXISTS idx_games_date ON games(date);
"""


class _LockedConn:
    """线程安全包装：后台扫描线程与 Flask 主线程共用连接。"""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()

    def execute(self, sql, params=()):
        with self._lock:
            return self._conn.execute(sql, params)

    def executemany(self, sql, params):
        with self._lock:
            return self._conn.executemany(sql, params)

    def fetchone(self, sql, params=()):
        """单查询与取行同一临界区，避免共享连接的游标竞争。"""
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    def fetchall(self, sql, params=()):
        """查询与完整结果读取同一临界区。"""
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def commit(self):
        with self._lock:
            self._conn.commit()

    def rollback(self):
        with self._lock:
            self._conn.rollback()

    def executescript(self, sql):
        with self._lock:
            self._conn.executescript(sql)

    def close(self):
        with self._lock:
            self._conn.close()


class GameDB:
    def __init__(self, db_path: str = DEFAULT_DB):
        os.makedirs(os.path.dirname(os.path.abspath(db_path)) or ".", exist_ok=True)
        self.conn = _LockedConn(sqlite3.connect(db_path, check_same_thread=False))
        self.conn.executescript(SCHEMA)
        if "screenshot_dir" not in [r["name"] for r in self.conn.execute("PRAGMA table_info(games)")]:
            self.conn.execute("ALTER TABLE games ADD COLUMN screenshot_dir TEXT DEFAULT ''")
        # 轻量迁移：exe_override 列（老库兼容）
        cols = [r["name"] for r in self.conn.execute("PRAGMA table_info(games)")]
        if "exe_override" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN exe_override TEXT DEFAULT ''")
        if "dlsite_meta" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN dlsite_meta TEXT DEFAULT ''")
        if "game_root" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN game_root TEXT DEFAULT ''")
        if "root_override" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN root_override TEXT DEFAULT ''")
        if "dir_mtime" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN dir_mtime REAL DEFAULT 0")   # 增量扫描基准
        if "date_manual" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN date_manual TEXT DEFAULT ''")  # 手写下载日期（重扫不覆盖）
        if "circle_manual" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN circle_manual TEXT DEFAULT ''")  # 手写社团
        if "engine_manual" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN engine_manual TEXT DEFAULT ''")  # 手写引擎
        if "tags_manual" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN tags_manual TEXT DEFAULT ''")  # 手写标签 JSON（重扫/抓取均不覆盖）
        if "version" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN version TEXT DEFAULT ''")
        if "version_manual" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN version_manual TEXT DEFAULT ''")  # 手写版本（重扫不覆盖）
        if "last_played" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN last_played REAL DEFAULT 0")   # 最后运行时间戳
        if "play_count" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN play_count INTEGER DEFAULT 0") # 运行次数
        if "play_seconds" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN play_seconds REAL DEFAULT 0")  # 累计游戏时长秒
        if "play_status" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN play_status TEXT DEFAULT ''")  # 游玩状态（playing/cleared/dropped/on_hold）
        if "image_dir_manual" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN image_dir_manual TEXT DEFAULT ''")  # 手写图片目录（重扫不覆盖，TCY 2026-12-03 FB8）
        if "linked_ids" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN linked_ids TEXT DEFAULT '[]'")  # 手动关联同作 id 列表（FB5-B 双向绑定，TCY 2026-12-04）
        if "excluded_ids" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN excluded_ids TEXT DEFAULT '[]'")  # 人工排除同作名单（解除关联连自动聚类也屏蔽，TCY 2026-12-05）
        # 多平台刮削集成（FB1/FB4/VNDB/Steam，TCY 2026-12-05 方案书）
        if "platform" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN platform TEXT DEFAULT ''")  # 主显示平台：dlsite/steam/fanza/vndb/空
        if "platform_manual" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN platform_manual INTEGER DEFAULT 0")  # 0=自动默认 1=用户手动主显示平台
        if "platform_meta_manual" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN platform_meta_manual TEXT DEFAULT '{}'")  # 平台字段手写覆盖层
        if "fanza_meta" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN fanza_meta TEXT DEFAULT ''")  # FANZA 手动输入元数据 JSON
        if "steam_meta" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN steam_meta TEXT DEFAULT ''")  # Steam API 元数据 JSON
        if "vndb_meta" not in cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN vndb_meta TEXT DEFAULT ''")  # VNDB API 元数据 JSON
        # 站点评分（V04 游戏库版，TCY 2026-12-11）：多平台汇聚，NULL=未评分。
        for _col, _ddl in (("site_rating", "ALTER TABLE games ADD COLUMN site_rating REAL"),
                           ("site_rating_scale", "ALTER TABLE games ADD COLUMN site_rating_scale REAL"),
                           ("site_rating_votes", "ALTER TABLE games ADD COLUMN site_rating_votes INTEGER"),
                           ("site_rating_source", "ALTER TABLE games ADD COLUMN site_rating_source TEXT DEFAULT ''")):
            if _col not in cols:
                self.conn.execute(_ddl)
        # 存量回填（TCY 2026-12-11 实机反馈：排序没动静——旧抓取的 DLsite 评分只存在
        # dlsite_meta JSON 里，新列全空）：一次性回填，幂等（只回填 NULL 行）。
        self.conn.execute("""UPDATE games SET site_rating=json_extract(dlsite_meta,'$.dl_rating'),
            site_rating_scale=5.0, site_rating_votes=COALESCE(json_extract(dlsite_meta,'$.dl_rating_count'),0),
            site_rating_source='dlsite'
            WHERE site_rating IS NULL AND json_valid(dlsite_meta)
            AND json_extract(dlsite_meta,'$.dl_rating') IS NOT NULL""")
        # 自动主显示平台随可用数据校正；手动选择永不覆盖。旧版没有手动切换，
        # 因此历史 platform 默认 platform_manual=0，可修复曾被后抓平台覆盖的错误值。
        self._migrate_platform()
        # 视频库使用独立 videos 表，复用同一连接与线程锁，不改变 games 表语义。
        from .media_db import VideoDB
        VideoDB(self.conn).migrate()

    def _migrate_platform(self):
        """自动记录按 dlsite>steam>fanza>vndb 校正；platform_manual=1 跳过。"""
        rows = self.conn.execute(
            "SELECT * FROM games WHERE COALESCE(platform_manual, 0)=0").fetchall()
        changed = False
        for r in rows:
            game = dict(r)
            try:
                game["codes"] = json.loads(game.get("codes") or "{}")
            except (TypeError, ValueError):
                game["codes"] = {}
            platform = preferred_platform(game)
            if (game.get("platform") or "") != platform:
                self.conn.execute("UPDATE games SET platform=? WHERE id=?",
                                  (platform, game["id"]))
                changed = True
        if changed:
            self.conn.commit()

    def close(self):
        self.conn.close()   # _LockedConn 提供 close

    def set_tags(self, game_id: int, tags: list[str]):
        self._set(game_id, tags=json.dumps(tags, ensure_ascii=False))

    def all_active_paths(self) -> set[str]:
        rows = self.conn.execute(
            "SELECT path FROM games WHERE status='active'").fetchall()
        return {r["path"] for r in rows}

    def dir_mtimes(self) -> dict:
        """{path: dir_mtime}：增量扫描的未变化检测基准。"""
        rows = self.conn.execute(
            "SELECT path, dir_mtime FROM games").fetchall()
        return {r["path"]: (r["dir_mtime"] or 0.0) for r in rows}

    # ------------------------------------------------ 写
    def upsert_from_scan(self, entry) -> int:
        """扫描条目入库：按 path upsert，保留人工数据（评分/备注/封面/标题修正）。

        A2（外部审查）：codes 与 tags 也是人工/抓取数据——手工补录的番号、
        DLsite 抓的标签不能被扫描产物覆盖。codes 做并集合并；tags 仅在为空时
        才落扫描解析的标签（重扫不再抹掉抓取标签）。
        """
        now = time.time()
        existing = self.conn.execute(
            "SELECT id, rating, notes, cover_path, title_manual, codes, tags, "
            "primary_code, platform, platform_manual FROM games WHERE path=?",
            (entry.path,)).fetchone()
        if existing:
            try:
                old_codes = json.loads(existing["codes"] or "{}")
            except ValueError:
                old_codes = {}
            merged_codes = dict(old_codes)
            for k, vals in (entry.codes or {}).items():
                merged = list(old_codes.get(k) or [])
                for v in (vals or []):
                    if v not in merged:
                        merged.append(v)
                merged_codes[k] = merged
            primary = entry.primary_code or existing["primary_code"]
            platform = existing["platform"] if existing["platform_manual"] else preferred_platform({
                "codes": merged_codes, "platform": existing["platform"]})
            try:
                old_tags = json.loads(existing["tags"] or "[]")
            except ValueError:
                old_tags = []
            new_tags = (json.dumps(entry.genre_tags, ensure_ascii=False)
                        if not old_tags else existing["tags"])
            self.conn.execute(
                "UPDATE games SET folder_name=?, codes=?, primary_code=?, platform=?, title=?, "
                "date=?, size_bytes=?, size_mb=?, engine=?, tags=?, "
                "exe_candidates=?, game_root=?, status='active', updated_at=?, "
                "dir_mtime=?, version=? WHERE id=?",
                (entry.folder_name, json.dumps(merged_codes), primary, platform,
                 entry.title, entry.date, entry.size_bytes, entry.size_mb,
                 entry.engine, new_tags,
                 json.dumps(entry.exe_candidates), entry.game_root,
                 now, getattr(entry, "dir_mtime", 0.0),
                 getattr(entry, "version", ""), existing["id"]))
            self.conn.commit()
            return existing["id"]
        cur = self.conn.execute(
            "INSERT INTO games(path, folder_name, game_root, codes, primary_code, platform, "
            "title, date, size_bytes, size_mb, engine, tags, exe_candidates, "
            "status, created_at, updated_at, dir_mtime, version) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (entry.path, entry.folder_name, entry.game_root,
             json.dumps(entry.codes), entry.primary_code,
             preferred_platform({"codes": entry.codes}), entry.title,
             entry.date, entry.size_bytes, entry.size_mb, entry.engine,
             json.dumps(entry.genre_tags), json.dumps(entry.exe_candidates),
             "active", now, now, getattr(entry, "dir_mtime", 0.0),
             getattr(entry, "version", "")))
        self.conn.commit()
        return cur.lastrowid

    def set_rating(self, game_id: int, rating: int):
        assert 0 <= rating <= 5
        self._set(game_id, rating=rating)

    def restore_record(self, rec: dict):
        """回收站撤销（TCY 2026-12-05）：整记录按原 id 插回（列按 PRAGMA 动态取）。"""
        cols = [r[1] for r in self.conn.execute("PRAGMA table_info(games)").fetchall()]
        data = {}
        for k in cols:
            if k not in rec:
                continue
            v = rec[k]
            # get_game 返回的记录里 codes/dlsite_meta/tags 等已解析为 dict/list，
            # 插回前必须重新 JSON 序列化（否则 sqlite ProgrammingError）
            if isinstance(v, (dict, list)):
                v = json.dumps(v, ensure_ascii=False)
            data[k] = v
        with self.conn._lock:
            self.conn._conn.execute(
                f"INSERT OR REPLACE INTO games ({','.join(data)}) "
                f"VALUES ({','.join('?' * len(data))})", tuple(data.values()))
            self.conn._conn.commit()

    # ------------------------------------------------ 删
    def delete_game(self, game_id: int) -> bool:
        """删除单条记录（仅库内记录，不动磁盘游戏目录）。"""
        with self.conn._lock:
            cur = self.conn._conn.execute("DELETE FROM games WHERE id=?", (game_id,))
            self.conn._conn.commit()
        return cur.rowcount > 0

    def count_missing(self) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) n FROM games WHERE status='missing'").fetchone()["n"]

    def missing_cover_paths(self) -> set[str]:
        """缺失记录引用的封面路径（清理时判他用）。"""
        rows = self.conn.execute(
            "SELECT cover_path FROM games WHERE status='missing' AND cover_path!=''").fetchall()
        return {r["cover_path"] for r in rows}

    def delete_all_missing(self) -> int:
        """批量删除全部 missing 记录，返回删除数。"""
        with self.conn._lock:
            cur = self.conn._conn.execute("DELETE FROM games WHERE status='missing'")
            self.conn._conn.commit()
        return cur.rowcount

    def set_notes(self, game_id: int, notes: str):
        self._set(game_id, notes=notes)

    def set_cover(self, game_id: int, cover_path: str):
        self._set(game_id, cover_path=cover_path)

    def set_title_manual(self, game_id: int, title: str):
        self._set(game_id, title_manual=title)

    def create_manual_game(self, name: str, path: str = "", code: str = "") -> int:
        """手动创建游戏记录（TCY 2026-12-01 论坛反馈①）。

        path 空 = 虚拟记录（manual: 占位，网盘/itch 等无本地文件场景），
        永不参与扫描对账；有路径则校验由调用方完成。
        """
        import uuid as _uuid
        p = path if path else f"manual:{_uuid.uuid4().hex[:12]}"
        now = time.time()
        # TCY 2026-12-04 项2：新建记录自动填「入库日期」= 今天（date_manual），天然排前可发现
        today = time.strftime("%Y-%m-%d", time.localtime(now))
        codes = {"dlsite": [code] if code else [], "pro": [], "steam": []}
        cur = self.conn.execute(
            "INSERT INTO games(path, folder_name, title, codes, primary_code, "
            "status, created_at, updated_at, date_manual) VALUES(?,?,?,?,?,?,?,?,?)",
            (p, name, name, json.dumps(codes), code or None, "active", now, now, today))
        self.conn.commit()
        return cur.lastrowid

    def get_game_by_path(self, path: str):
        # 查询与取行必须在同一临界区；并发封面/详情请求共用一个 SQLite 连接。
        row = self.conn.fetchone("SELECT * FROM games WHERE path=?", (path,))
        return self._rows_to_dicts([row])[0] if row else None

    def bind_steam_screenshot(self, path: str, appids: list[str], client_roots: list[str]) -> bool:
        """唯一官方截图目录可自动绑定；多账号不猜，手写目录在视图层另行优先。"""
        from .steam_screenshots import auto_screenshot_dir
        game = self.get_game_by_path(path)
        if not game:
            return False
        target = auto_screenshot_dir(appids[0], client_roots) if len(appids or []) == 1 else ""
        if target == (game.get("screenshot_dir") or ""):
            return False
        self._set(game["id"], screenshot_dir=target)
        return True

    def merge_steam_identity(self, path: str, scanned_codes: dict, official_title: str = "") -> bool:
        """增量跳过的老记录也可被官方清单补 AppID；只改身份，不碰扫描/人工字段。"""
        incoming = (scanned_codes or {}).get("steam") or []
        if len(incoming) != 1:
            return False
        appid = incoming[0]
        game = self.get_game_by_path(path)
        if not game:
            return False
        codes = dict(game.get("codes") or {})
        steam = list(codes.get("steam") or [])
        fields = {}
        if appid not in steam:
            steam.append(appid)
            codes["steam"] = steam
            fields["codes"] = json.dumps(codes, ensure_ascii=False)
        if not game.get("primary_code"):
            fields["primary_code"] = prioritized_code(codes)
        if not game.get("platform_manual"):
            auto = preferred_platform({"codes": codes, "platform": game.get("platform")})
            if auto != (game.get("platform") or ""):
                fields["platform"] = auto
        if official_title and not game.get("title") and not game.get("title_manual"):
            fields["title"] = official_title
        if not fields:
            return False
        self._set(game["id"], **fields)
        return True

    def bind_local(self, game_id: int, path: str):
        """虚拟记录绑定本地目录：path 实体化，状态恢复 active。"""
        self._set(game_id, path=path, status="active")

    def list_missing(self) -> list:
        """全部 missing 记录（改名找回候选池）。"""
        return [g for g in self.list_games() if g.get("status") == "missing"]

    def merge_recovery(self, old_id: int, new_id: int):
        """改名找回（TCY 2026-12-05 拍板）：旧 missing 记录人工数据并入新记录，旧记录删除。
        人工字段迁移（新记录已有值不覆盖）；dlsite_meta 随记录走（作品元数据非目录扫描字段）；
        play_count/seconds 累加，last_played 取大者；linked_ids 全库重指向 new_id；
        目录内封面按 path 前缀重映射（文件不在则置空待重扫），covers/ 内封面原样保留。"""
        old = self.get_game(old_id)
        new = self.get_game(new_id)
        if not old or not new:
            return
        fields = {}
        for k in ("title_manual", "circle_manual", "engine_manual", "tags_manual",
                  "version_manual", "date_manual", "image_dir_manual", "exe_override",
                  "launch_mode", "root_override", "rating", "notes", "play_status",
                  "dlsite_meta"):
            v = old.get(k)
            if v not in (None, "", 0) and not new.get(k):
                fields[k] = v
        fields["play_count"] = (new.get("play_count") or 0) + (old.get("play_count") or 0)
        fields["play_seconds"] = (new.get("play_seconds") or 0) + (old.get("play_seconds") or 0)
        fields["last_played"] = max(new.get("last_played") or 0, old.get("last_played") or 0)
        if old.get("linked_ids"):
            fields["linked_ids"] = old["linked_ids"]
        if old.get("excluded_ids"):
            fields["excluded_ids"] = old["excluded_ids"]
        cp = old.get("cover_path") or ""
        if cp:
            if old.get("path") and cp.startswith(old["path"]):
                cand = new["path"] + cp[len(old["path"]):]
                fields["cover_path"] = cand if os.path.isfile(cand) else ""
            else:
                fields["cover_path"] = cp
        self._set(new_id, **fields)
        for g in self.list_games():
            for field in ("linked_ids", "excluded_ids"):
                try:
                    ids = set(json.loads(g.get(field) or "[]"))
                except ValueError:
                    continue
                if old_id in ids:
                    ids.discard(old_id)
                    ids.add(new_id)
                    self._set(g["id"], **{field: json.dumps(sorted(ids))})
        self.delete_game(old_id)

    def record_play(self, game_id: int):
        """启动即记：次数 +1、最后运行时间戳（TCY 2026-12-01 运行统计）。"""
        with self.conn._lock:
            self.conn._conn.execute(
                "UPDATE games SET play_count=play_count+1, last_played=? WHERE id=?",
                (time.time(), game_id))
            self.conn._conn.commit()

    def add_play_seconds(self, game_id: int, secs: float):
        """游戏进程退出后累计时长（轮询线程回填）。"""
        with self.conn._lock:
            self.conn._conn.execute(
                "UPDATE games SET play_seconds=play_seconds+? WHERE id=?",
                (max(secs, 0), game_id))
            self.conn._conn.commit()

    def set_edit_meta(self, game_id: int, circle_manual: str | None = None,
                      engine_manual: str | None = None,
                      tags_manual: list[str] | None = None,
                      version_manual: str | None = None,
                      title_manual: str | None = None,
                      play_status: str | None = None):
        """手写社团/引擎/标签/版本（可编辑性）：None=不改，''=清除恢复自动值。"""
        fields = {}
        if circle_manual is not None:
            fields["circle_manual"] = circle_manual
        if engine_manual is not None:
            fields["engine_manual"] = engine_manual
        if tags_manual is not None:
            fields["tags_manual"] = json.dumps(tags_manual, ensure_ascii=False)
        if version_manual is not None:
            fields["version_manual"] = version_manual
        if title_manual is not None:
            fields["title_manual"] = title_manual
        if play_status is not None:
            fields["play_status"] = play_status
        if fields:
            self._set(game_id, **fields)

    def set_date_manual(self, game_id: int, date: str):
        """手写下载日期（TCY 2026-11-30：目录名缺失时唯一可靠来源，重扫不覆盖）。"""
        self._set(game_id, date_manual=date)

    def set_dlsite_code(self, game_id: int, code: str):
        """手动补录 DLsite 番号（无番号游戏补全信息入口）。"""
        g = self.get_game(game_id)
        codes = g["codes"] if g else {}
        dlsite = codes.get("dlsite") or []
        if code not in dlsite:
            dlsite.append(code)
        codes["dlsite"] = dlsite
        self._set(game_id, codes=json.dumps(codes))

    def set_root_override(self, game_id: int, root: str):
        """手动指定游戏根目录（内层多版本目录场景，TCY 2026-11-29）；空串恢复自动。"""
        self._set(game_id, root_override=root)

    def set_launch_mode(self, game_id: int, mode: str):
        assert mode in ("direct", "steam", "mtool", "mtool_manual")
        self._set(game_id, launch_mode=mode)

    def set_exe_override(self, game_id: int, exe: str):
        self._set(game_id, exe_override=exe)

    def set_image_dir_manual(self, game_id: int, image_dir: str):
        """手写图片目录（TCY 2026-12-03 FB8）：覆盖详情页九宫格图片来源，空串恢复自动扫描。"""
        self._set(game_id, image_dir_manual=image_dir)

    def set_dlsite_meta(self, game_id: int, meta: dict):
        self._set(game_id, dlsite_meta=json.dumps(meta, ensure_ascii=False))

    def merge_fetched_tags(self, game_id: int, fetched_tags: list[str]) -> list[str]:
        """所有平台共用一套有效标签：累加去重，手写与抓取共存。

        平台原始 tags 仍留在各自 meta 供比对；这里只维护墙、筛选和详情主信息
        使用的 games.tags。用户已编辑标签时写入同一手写覆盖层，避免新标签
        落进扫描层后又被手写层遮住。返回本次实际新增项。
        """
        if not fetched_tags:
            return []
        game = self.get_game(game_id)
        if not game:
            raise ValueError("游戏不存在")
        merged = list(game.get("tags") or [])
        seen = {str(tag).strip().lower() for tag in merged if str(tag).strip()}
        added = []
        for value in fetched_tags:
            tag = str(value).strip()
            if tag and tag.lower() not in seen:
                merged.append(tag)
                seen.add(tag.lower())
                added.append(tag)
        if not added:
            return []
        if game.get("tags_manual"):
            self._set(game_id, tags_manual=json.dumps(merged, ensure_ascii=False))
        else:
            self.set_tags(game_id, merged)
        return added

    def update_site_rating(self, game_id: int, meta: dict):
        """站点评分多平台汇聚（TCY 2026-12-11）：meta 携带 rating_value 时写入；
        无评分的平台绑定不清空其他平台已抓到的评分。"""
        rv = (meta or {}).get("rating_value")
        if rv is None:
            return
        self._set(game_id,
                  site_rating=float(rv),
                  site_rating_scale=float((meta or {}).get("rating_scale") or 10),
                  site_rating_votes=int((meta or {}).get("rating_votes") or 0),
                  site_rating_source=str((meta or {}).get("rating_source") or ""))

    def _set(self, game_id: int, **fields):
        fields["updated_at"] = time.time()
        sets = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE games SET {sets} WHERE id=?",
                          (*fields.values(), game_id))
        self.conn.commit()

    def mark_missing(self, game_id: int):
        self._set(game_id, status="missing")

    def mark_missing_by_path(self, path: str) -> bool:
        cur = self.conn.execute(
            "UPDATE games SET status='missing', updated_at=? WHERE path=? "
            "AND status='active'", (time.time(), path))
        self.conn.commit()
        return cur.rowcount > 0

    # ------------------------------------------------ 读
    def _rows_to_dicts(self, rows) -> list[dict]:
        out = []
        for r in rows:
            d = dict(r)
            # 单条历史/损坏记录不能把整个游戏墙拖成 500；坏字段按未采集
            # 降级，其它字段与记录仍正常展示，重扫可重建自动字段。
            for column, default, expected in (("codes", {}, dict), ("tags", [], list),
                                               ("exe_candidates", [], list)):
                try:
                    value = json.loads(d.get(column) or "")
                except (TypeError, ValueError):
                    value = default
                d[column] = value if isinstance(value, expected) else default
            # 有效下载日期：手写优先（date_scan 保留扫描原值）；A2 同款原则——人工数据不被扫描覆盖
            d["date_scan"] = d.get("date") or ""
            if d.get("date_manual"):
                d["date"] = d["date_manual"]
            # 引擎/标签手写覆盖（同款机制）；tags_manual 时 tags 即手写值（抓取合并也写入手写层）
            d["engine_scan"] = d.get("engine") or ""
            if d.get("engine_manual"):
                d["engine"] = d["engine_manual"]
            d["version_scan"] = d.get("version") or ""
            if d.get("version_manual"):
                d["version"] = d["version_manual"]
            d["tags_scan"] = list(d["tags"] or [])   # 此处 tags 已解析为 list
            if d.get("tags_manual"):
                try:
                    manual_tags = json.loads(d["tags_manual"])
                    d["tags"] = manual_tags if isinstance(manual_tags, list) else d["tags_scan"]
                except (TypeError, ValueError):
                    d["tags"] = d["tags_scan"]
            out.append(d)
        return out

    _ORDER_MAP = {
        "date DESC": "COALESCE(NULLIF(date_manual,''), date) DESC",
        "date ASC": "COALESCE(NULLIF(date_manual,''), date) ASC",
        "rating DESC": "rating DESC, COALESCE(NULLIF(date_manual,''), date) DESC",
        "rating ASC": "rating ASC",
        "size_bytes DESC": "size_bytes DESC",
        "size_bytes ASC": "size_bytes ASC",
        "folder_name": "folder_name COLLATE NOCASE",
        "folder_name DESC": "folder_name COLLATE NOCASE DESC",
        "id": "id", "id DESC": "id DESC", "id ASC": "id ASC",
    }

    def column_names(self) -> list[str]:
        """games 表全部列名（动态绑定：导出/导入字段注册表用）。"""
        return [r["name"] for r in
                self.conn.execute("PRAGMA table_info(games)").fetchall()]

    def list_games(self, order: str = "date DESC") -> list[dict]:
        sql_order = self._ORDER_MAP.get(order)
        if not sql_order:
            raise ValueError(f"非法排序字段: {order}")
        rows = self.conn.execute(
            f"SELECT * FROM games ORDER BY {sql_order}").fetchall()
        return self._rows_to_dicts(rows)

    def get_game(self, game_id: int) -> dict | None:
        # 不能只锁 execute 后在锁外 fetchone：并发请求会返回错行、None 或 InterfaceError。
        row = self.conn.fetchone("SELECT * FROM games WHERE id=?", (game_id,))
        return self._rows_to_dicts([row])[0] if row else None

    def stats(self) -> dict:
        row = self.conn.execute(
            "SELECT COUNT(*) n, SUM(size_bytes) s FROM games WHERE status='active'").fetchone()
        engines = self.conn.execute(
            "SELECT engine, COUNT(*) n FROM games WHERE status='active' "
            "GROUP BY engine ORDER BY n DESC").fetchall()
        rated = self.conn.execute(
            "SELECT COUNT(*) n FROM games WHERE rating>0").fetchone()
        return {"total": row["n"], "total_bytes": row["s"] or 0,
                "engines": {r["engine"]: r["n"] for r in engines},
                "rated": rated["n"]}
