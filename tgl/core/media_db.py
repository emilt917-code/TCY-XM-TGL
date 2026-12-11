"""视频库独立数据层；复用 GameDB 的线程安全连接，不改 games 表。"""
from __future__ import annotations

import json
import math
import time

VIDEO_FILTER_KEYS = ("library", "playlist", "folder", "smart", "recursive", "q", "codec", "favorite", "watched", "sort",
                     "year_from", "year_to", "genre", "studio", "actor", "director", "resolution", "duration",
                     "bookmarked", "rating_min", "provider", "subtitles", "series", "season", "episode")


def _json_text(path: str) -> str:
    """损坏旧 JSON 不参与筛选或排序，不能让整页报 malformed JSON。"""
    return f"CASE WHEN json_valid(scrape_json) THEN COALESCE(json_extract(scrape_json,'$.{path}'),'') ELSE '' END"


def _json_document() -> str:
    return "CASE WHEN json_valid(scrape_json) THEN scrape_json ELSE '{}' END"


class VideoDB:
    def __init__(self, conn):
        self.conn = conn

    def migrate(self):
        self.conn.executescript("""
CREATE TABLE IF NOT EXISTS videos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL UNIQUE,
    folder_name TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    title_manual TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    file_mtime REAL NOT NULL DEFAULT 0,
    duration_seconds REAL NOT NULL DEFAULT 0,
    width INTEGER NOT NULL DEFAULT 0,
    height INTEGER NOT NULL DEFAULT 0,
    video_codec TEXT NOT NULL DEFAULT '',
    audio_codec TEXT NOT NULL DEFAULT '',
    probe_status TEXT NOT NULL DEFAULT 'pending',
    probe_error TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    rating INTEGER NOT NULL DEFAULT 0,
    favorite INTEGER NOT NULL DEFAULT 0,
    play_seconds REAL NOT NULL DEFAULT 0,
    preview_seconds REAL NOT NULL DEFAULT 0,
    play_count INTEGER NOT NULL DEFAULT 0,
    last_played REAL NOT NULL DEFAULT 0,
    watch_status TEXT NOT NULL DEFAULT '',
    thumb_path TEXT NOT NULL DEFAULT '',
    thumb_status TEXT NOT NULL DEFAULT 'pending',
    thumb_error TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    created_at REAL,
    updated_at REAL
);
CREATE INDEX IF NOT EXISTS idx_videos_path ON videos(path);
CREATE INDEX IF NOT EXISTS idx_videos_favorite ON videos(favorite);
CREATE TABLE IF NOT EXISTS video_bookmarks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    video_id INTEGER NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
    seconds REAL NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'manual',
    source_key TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_video_bookmarks_video ON video_bookmarks(video_id, seconds);
CREATE UNIQUE INDEX IF NOT EXISTS idx_video_bookmarks_pbf
    ON video_bookmarks(video_id, source_key) WHERE source='pbf';
""")
        # 后续新增列使用 ALTER，保证老视频库可升级。
        bookmark_cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(video_bookmarks)")}
        for name, ddl in (
            ("thumb_path", "ALTER TABLE video_bookmarks ADD COLUMN thumb_path TEXT NOT NULL DEFAULT ''"),
            ("thumb_status", "ALTER TABLE video_bookmarks ADD COLUMN thumb_status TEXT NOT NULL DEFAULT 'pending'"),
            ("thumb_error", "ALTER TABLE video_bookmarks ADD COLUMN thumb_error TEXT NOT NULL DEFAULT ''"),
            ("thumb_source_mtime", "ALTER TABLE video_bookmarks ADD COLUMN thumb_source_mtime REAL NOT NULL DEFAULT 0"),
        ):
            if name not in bookmark_cols:
                self.conn.execute(ddl)
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(videos)")}
        if "preview_seconds" not in cols:
            self.conn.execute("ALTER TABLE videos ADD COLUMN preview_seconds REAL NOT NULL DEFAULT 0")
        for name, ddl in (
            ("poster_path", "ALTER TABLE videos ADD COLUMN poster_path TEXT NOT NULL DEFAULT ''"),
            ("poster_status", "ALTER TABLE videos ADD COLUMN poster_status TEXT NOT NULL DEFAULT ''"),
            ("poster_error", "ALTER TABLE videos ADD COLUMN poster_error TEXT NOT NULL DEFAULT ''"),
            ("poster_source_url", "ALTER TABLE videos ADD COLUMN poster_source_url TEXT NOT NULL DEFAULT ''"),
            ("scrape_provider", "ALTER TABLE videos ADD COLUMN scrape_provider TEXT NOT NULL DEFAULT ''"),
            ("scrape_id", "ALTER TABLE videos ADD COLUMN scrape_id TEXT NOT NULL DEFAULT ''"),
            ("scrape_json", "ALTER TABLE videos ADD COLUMN scrape_json TEXT NOT NULL DEFAULT '{}'"),
            ("scrape_rating", "ALTER TABLE videos ADD COLUMN scrape_rating REAL"),          # 站点评分原值（JavDB 5 星制/IMDb 10 分制），NULL=未评分
            ("scrape_rating_scale", "ALTER TABLE videos ADD COLUMN scrape_rating_scale REAL"),
            ("scrape_rating_votes", "ALTER TABLE videos ADD COLUMN scrape_rating_votes INTEGER"),
            ("scrape_rating_source", "ALTER TABLE videos ADD COLUMN scrape_rating_source TEXT NOT NULL DEFAULT ''"),
            ("scraped_at", "ALTER TABLE videos ADD COLUMN scraped_at REAL NOT NULL DEFAULT 0"),
            ("series_title", "ALTER TABLE videos ADD COLUMN series_title TEXT NOT NULL DEFAULT ''"),
            ("season", "ALTER TABLE videos ADD COLUMN season TEXT NOT NULL DEFAULT ''"),
            ("episode", "ALTER TABLE videos ADD COLUMN episode TEXT NOT NULL DEFAULT ''"),
            ("series_title_manual", "ALTER TABLE videos ADD COLUMN series_title_manual TEXT NOT NULL DEFAULT ''"),
            ("season_manual", "ALTER TABLE videos ADD COLUMN season_manual TEXT NOT NULL DEFAULT ''"),
            ("episode_manual", "ALTER TABLE videos ADD COLUMN episode_manual TEXT NOT NULL DEFAULT ''"),
            ("subtitle_path_manual", "ALTER TABLE videos ADD COLUMN subtitle_path_manual TEXT NOT NULL DEFAULT ''"),
            ("subtitle_count", "ALTER TABLE videos ADD COLUMN subtitle_count INTEGER NOT NULL DEFAULT 0"),
            ("subtitle_track_manual", "ALTER TABLE videos ADD COLUMN subtitle_track_manual TEXT NOT NULL DEFAULT ''"),
            ("audio_track_manual", "ALTER TABLE videos ADD COLUMN audio_track_manual TEXT NOT NULL DEFAULT ''"),
            ("playback_profile_id", "ALTER TABLE videos ADD COLUMN playback_profile_id INTEGER NOT NULL DEFAULT 0"),
            ("library_id", "ALTER TABLE videos ADD COLUMN library_id INTEGER NOT NULL DEFAULT 0"),
            ("library_manual", "ALTER TABLE videos ADD COLUMN library_manual INTEGER NOT NULL DEFAULT 0"),
        ):
            if name not in cols:
                self.conn.execute(ddl)
        # 存量回填（V04）：旧绑定的 TMDb/TVMaze 评分只存在 scrape_json 的 rating 键里，
        # 新列全空导致站点评分排序无感；一次性回填，幂等（只回填 NULL 行）。
        self.conn.execute("""UPDATE videos SET scrape_rating=json_extract(scrape_json,'$.rating'),
            scrape_rating_scale=10.0, scrape_rating_votes=0, scrape_rating_source='tmdb'
            WHERE scrape_rating IS NULL AND scrape_provider IN ('tmdb_movie','tmdb_tv')
            AND json_valid(scrape_json) AND json_extract(scrape_json,'$.rating') IS NOT NULL""")
        self.conn.execute("""UPDATE videos SET scrape_rating=json_extract(scrape_json,'$.rating'),
            scrape_rating_scale=10.0, scrape_rating_votes=0, scrape_rating_source='tv_maze'
            WHERE scrape_rating IS NULL AND scrape_provider='tv_maze'
            AND json_valid(scrape_json) AND json_extract(scrape_json,'$.rating') IS NOT NULL""")
        self.conn.executescript("""
CREATE TABLE IF NOT EXISTS video_playlists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS video_playlist_items (
    playlist_id INTEGER NOT NULL REFERENCES video_playlists(id) ON DELETE CASCADE,
    video_id INTEGER NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    PRIMARY KEY(playlist_id, video_id)
);
CREATE INDEX IF NOT EXISTS idx_video_playlist_order ON video_playlist_items(playlist_id, position);
CREATE TABLE IF NOT EXISTS playback_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    subtitle_font TEXT NOT NULL DEFAULT '',
    subtitle_encoding TEXT NOT NULL DEFAULT '',
    subtitle_font_size REAL NOT NULL DEFAULT 55,
    subtitle_position REAL NOT NULL DEFAULT 100,
    subtitle_delay REAL NOT NULL DEFAULT 0,
    audio_delay REAL NOT NULL DEFAULT 0,
    audio_channels TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS video_smart_folders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    filters_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS video_libraries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    roots_json TEXT NOT NULL DEFAULT '[]',
    default_provider TEXT NOT NULL DEFAULT '',
    default_sort TEXT NOT NULL DEFAULT 'title',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_videos_library ON videos(library_id);
""")
        from .video_libraries import DEFAULT_VIDEO_LIBRARIES
        self.conn.executemany(
            "INSERT OR IGNORE INTO video_libraries(id,name,default_provider,default_sort,created_at,updated_at) VALUES(?,?,?,?,?,?)",
            [(i, name, provider, sort, time.time(), time.time()) for i, name, provider, sort in DEFAULT_VIDEO_LIBRARIES])
        # V04（TCY 2026-12-11 拍板）：存量 JAV 库默认源 javbus → auto_jav（自动合并），用户仍可在库管理改回
        self.conn.execute("UPDATE video_libraries SET default_provider='auto_jav',updated_at=? WHERE id=1 AND default_provider='javbus'", (time.time(),))
        self.conn.commit()

    def upsert(self, entry, library_id: int = 0) -> int:
        now = time.time()
        old = self.conn.execute("SELECT id, title, title_manual FROM videos WHERE path=?",
                                (entry.path,)).fetchone()
        values = (entry.folder_name, entry.title, entry.size_bytes, entry.file_mtime,
                  entry.duration_seconds, entry.width, entry.height, entry.video_codec,
                  entry.audio_codec, entry.probe_status, entry.probe_error,
                  entry.metadata_json, "active", now)
        if old:
            title = entry.title if not old["title_manual"] else old["title"]
            self.conn.execute("""UPDATE videos SET folder_name=?, title=?, size_bytes=?, file_mtime=?,
                duration_seconds=?, width=?, height=?, video_codec=?, audio_codec=?,
                probe_status=?, probe_error=?, metadata_json=?, status=?, updated_at=? WHERE id=?""",
                (entry.folder_name, title, entry.size_bytes, entry.file_mtime,
                 entry.duration_seconds, entry.width, entry.height, entry.video_codec,
                 entry.audio_codec, entry.probe_status, entry.probe_error,
                 entry.metadata_json, "active", now, old["id"]))
            self.conn.commit()
            if library_id > 0 and not self.get(old["id"]).get("library_id"):
                self.conn.execute("UPDATE videos SET library_id=? WHERE id=? AND library_id=0 AND library_manual=0", (int(library_id), old["id"]))
                self.conn.commit()
            return old["id"]
        cur = self.conn.execute("""INSERT INTO videos(
            folder_name,title,size_bytes,file_mtime,duration_seconds,width,height,
            video_codec,audio_codec,probe_status,probe_error,metadata_json,status,updated_at,
            path,created_at,library_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (*values, entry.path, now, max(0, int(library_id))))
        self.conn.commit()
        return cur.lastrowid

    @staticmethod
    def _dict(row) -> dict:
        d = dict(row)
        d["title_scan"] = d.get("title") or ""
        d["series_title_effective"] = d.get("series_title_manual") or d.get("series_title") or ""
        d["season_effective"] = d.get("season_manual") or d.get("season") or ""
        d["episode_effective"] = d.get("episode_manual") or d.get("episode") or ""
        d["episode_label"] = (f"S{int(d['season_effective']):02d}E{int(d['episode_effective']):02d}"
                               if d["season_effective"].isdigit() and d["episode_effective"].isdigit() else "")
        if d.get("title_manual"):
            d["title"] = d["title_manual"]
        try:
            d["metadata"] = json.loads(d.get("metadata_json") or "{}")
        except ValueError:
            d["metadata"] = {}
        return d

    def get(self, video_id: int) -> dict | None:
        row = self.conn.execute("SELECT v.*,p.name AS playback_profile_name,l.name AS library_name FROM videos v LEFT JOIN playback_profiles p ON p.id=v.playback_profile_id LEFT JOIN video_libraries l ON l.id=v.library_id WHERE v.id=?", (video_id,)).fetchone()
        return self._dict(row) if row else None

    def get_by_path(self, path: str) -> dict | None:
        row = self.conn.execute("SELECT v.*,p.name AS playback_profile_name,l.name AS library_name FROM videos v LEFT JOIN playback_profiles p ON p.id=v.playback_profile_id LEFT JOIN video_libraries l ON l.id=v.library_id WHERE v.path=?", (path,)).fetchone()
        return self._dict(row) if row else None

    @staticmethod
    def _metadata_where(filters: dict | None) -> tuple[list[str], list]:
        filters = filters or {}
        where, params = [], []
        def number(key, low=None, high=None):
            raw = str(filters.get(key) or "").strip()
            if not raw:
                return None
            try:
                value = float(raw)
            except ValueError as e:
                raise ValueError(f"筛选数值无效：{key}") from e
            if not math.isfinite(value) or (low is not None and value < low) or (high is not None and value > high):
                raise ValueError(f"筛选数值超出范围：{key}")
            return value
        for key in ("year_from", "year_to"):
            value = number(key, 0, 9999)
            if value is not None:
                where.append(f"json_valid(scrape_json) AND {_json_text('year')}<>'' AND CAST({_json_text('year')} AS INTEGER) {'>=' if key == 'year_from' else '<='} ?")
                params.append(int(value))
        rating = number("rating_min", 0, 5)
        if rating is not None:
            where.append("rating>=?")
            params.append(rating)
        for key in ("genre", "studio", "actor", "director"):
            value = str(filters.get(key) or "").strip()
            if not value:
                continue
            pattern = f"%{value}%"
            where.append("json_valid(scrape_json)")
            if key == "genre":
                where.append(f"EXISTS (SELECT 1 FROM json_each({_json_document()},'$.genres') WHERE value LIKE ?)")
                params.append(pattern)
            elif key == "studio":
                where.append(f"{_json_text('studio')} LIKE ?")
                params.append(pattern)
            elif key == "actor":
                where.append(f"EXISTS (SELECT 1 FROM json_each({_json_document()},'$.credits') WHERE json_valid(CAST(value AS TEXT))=1 AND COALESCE(json_extract(CASE WHEN json_valid(CAST(value AS TEXT)) THEN CAST(value AS TEXT) END,'$.name'),'') LIKE ?)")
                params.append(pattern)
            else:
                where.append(f"(COALESCE({_json_text('director')},'') LIKE ? OR EXISTS (SELECT 1 FROM json_each({_json_document()},'$.credits') WHERE json_valid(CAST(value AS TEXT))=1 AND json_extract(CASE WHEN json_valid(CAST(value AS TEXT)) THEN CAST(value AS TEXT) END,'$.job')='Director' AND COALESCE(json_extract(CASE WHEN json_valid(CAST(value AS TEXT)) THEN CAST(value AS TEXT) END,'$.name'),'') LIKE ?))")
                params.extend([pattern, pattern])
        resolution = str(filters.get("resolution") or "")
        resolution_cases = {
            "4k": "(height>=2000 OR width>=3400)",
            "1440p": "(height>=1400 AND height<2000 OR width>=2400 AND width<3400)",
            "1080p": "(height>=1000 AND height<1400 OR width>=1700 AND width<2400)",
            "720p": "(height>=700 AND height<1000 OR width>=1200 AND width<1700)",
            "sd": "((height>0 AND height<700) OR (width>0 AND width<1200 AND height=0))",
            "unknown": "width=0 AND height=0",
        }
        if resolution:
            if resolution not in resolution_cases:
                raise ValueError("分辨率筛选无效")
            where.append(resolution_cases[resolution])
        duration = str(filters.get("duration") or "")
        duration_cases = {
            "lt10": "duration_seconds>0 AND duration_seconds<600",
            "10to60": "duration_seconds>=600 AND duration_seconds<3600",
            "gt60": "duration_seconds>=3600",
            "unknown": "duration_seconds<=0",
        }
        if duration:
            if duration not in duration_cases:
                raise ValueError("时长筛选无效")
            where.append(duration_cases[duration])
        if str(filters.get("bookmarked") or "") == "1":
            where.append("EXISTS (SELECT 1 FROM video_bookmarks b WHERE b.video_id=videos.id)")
        subtitles = str(filters.get("subtitles") or "")
        if subtitles:
            if subtitles not in ("0", "1"):
                raise ValueError("字幕筛选无效")
            where.append("subtitle_count>0" if subtitles == "1" else "subtitle_count=0")
        if str(filters.get("provider") or ""):
            where.append("scrape_provider=?")
            params.append(str(filters["provider"]))
        series = str(filters.get("series") or "").strip()
        if series:
            where.append("COALESCE(NULLIF(series_title_manual,''),series_title) LIKE ?")
            params.append(f"%{series}%")
        for key in ("season", "episode"):
            value = number(key, 0, 99999)
            if value is not None:
                where.append(f"CAST(COALESCE(NULLIF({key}_manual,''),{key}) AS INTEGER)=?")
                params.append(int(value))
        return where, params

    def list(self, q: str = "", codec: str = "", favorite: bool = False,
             watched: str = "", sort: str = "title", filters: dict | None = None) -> list[dict]:
        sort = str((filters or {}).get("sort") or sort)
        where = ["status='active'"]
        params: list = []
        if q:
            where.append("(title LIKE ? OR title_manual LIKE ? OR folder_name LIKE ? OR path LIKE ?)")
            params.extend([f"%{q}%"] * 4)
        if codec:
            where.append("video_codec=?")
            params.append(codec)
        if favorite:
            where.append("favorite=1")
        if watched == "watched":
            where.append("(watch_status='watched' OR (duration_seconds>0 AND play_seconds>=duration_seconds*0.9))")
        elif watched == "watching":
            where.append("play_seconds>0 AND watch_status!='watched'")
        elif watched == "unwatched":
            where.append("play_seconds=0 AND watch_status!='watched'")
        extra_where, extra_params = self._metadata_where(filters)
        if "library" in (filters or {}) and str(filters.get("library") or "") != "":
            raw_library = str(filters.get("library"))
            if raw_library != "all":
                where.append("library_id=?")
                params.append(max(0, int(raw_library)))
        where.extend(extra_where)
        params.extend(extra_params)
        order = {"title": "COALESCE(NULLIF(title_manual,''),title) COLLATE NOCASE",
                 "duration": "duration_seconds DESC",
                 "size": "size_bytes DESC",
                 "recent": "COALESCE(last_played,0) DESC",
                 "rating": "rating DESC,COALESCE(NULLIF(title_manual,''),title) COLLATE NOCASE",
                 "scrape_rating": "CASE WHEN scrape_rating IS NULL THEN -1 ELSE scrape_rating*CASE COALESCE(scrape_rating_scale,10) WHEN 5 THEN 2 ELSE 1 END END DESC,COALESCE(scrape_rating_votes,0) DESC",
                 "year": f"CASE WHEN {_json_text('year')}='' THEN 1 ELSE 0 END,{_json_text('year')} DESC",
                 "studio": f"CASE WHEN {_json_text('studio')}='' THEN 1 ELSE 0 END,{_json_text('studio')} COLLATE NOCASE",
                 "episode": "CASE WHEN COALESCE(NULLIF(series_title_manual,''),series_title)='' THEN 1 ELSE 0 END,COALESCE(NULLIF(series_title_manual,''),series_title) COLLATE NOCASE,CASE WHEN COALESCE(NULLIF(season_manual,''),season)='' THEN 1 ELSE 0 END,CAST(COALESCE(NULLIF(season_manual,''),season) AS INTEGER),CASE WHEN COALESCE(NULLIF(episode_manual,''),episode)='' THEN 1 ELSE 0 END,CAST(COALESCE(NULLIF(episode_manual,''),episode) AS INTEGER)",
                 "scraped_at": "COALESCE(scraped_at,0) DESC"}.get(sort, "title")
        rows = self.conn.execute(
            f"SELECT * FROM videos WHERE {' AND '.join(where)} ORDER BY {order},COALESCE(NULLIF(title_manual,''),title) COLLATE NOCASE", params).fetchall()
        return [self._dict(r) for r in rows]

    def all(self) -> list[dict]:
        rows = self.conn.execute("SELECT v.*,p.name AS playback_profile_name,l.name AS library_name FROM videos v LEFT JOIN playback_profiles p ON p.id=v.playback_profile_id LEFT JOIN video_libraries l ON l.id=v.library_id WHERE v.status!='deleted' ORDER BY v.id").fetchall()
        return [self._dict(r) for r in rows]

    def hard_delete(self, video_id: int):
        """仅彻底清空回收站时调用；普通删除用 status=deleted 保留关联。"""
        with self.conn._lock:
            self.conn._conn.execute("BEGIN")
            try:
                self.conn._conn.execute("DELETE FROM video_bookmarks WHERE video_id=?", (int(video_id),))
                self.conn._conn.execute("DELETE FROM video_playlist_items WHERE video_id=?", (int(video_id),))
                self.conn._conn.execute("DELETE FROM videos WHERE id=?", (int(video_id),))
                self.conn._conn.commit()
            except Exception:
                self.conn._conn.execute("ROLLBACK")
                raise

    def libraries(self) -> list[dict]:
        rows = self.conn.execute("SELECT l.*,COUNT(v.id) AS video_count FROM video_libraries l LEFT JOIN videos v ON v.library_id=l.id AND v.status='active' GROUP BY l.id ORDER BY l.id").fetchall()
        result = []
        for row in rows:
            item = dict(row)
            try:
                item["roots"] = json.loads(item.get("roots_json") or "[]")
            except ValueError:
                item["roots"] = []
            result.append(item)
        return result

    def library(self, library_id: int) -> dict | None:
        return next((item for item in self.libraries() if item["id"] == int(library_id)), None)

    def save_library(self, data: dict, library_id: int = 0) -> int:
        from .video_libraries import normalize_library
        values = normalize_library(data)
        now = time.time()
        if library_id:
            if not self.library(library_id):
                raise ValueError("视频分区不存在")
            self.conn.execute("UPDATE video_libraries SET name=?,roots_json=?,default_provider=?,default_sort=?,updated_at=? WHERE id=?",
                              (values["name"], json.dumps(values["roots"], ensure_ascii=False), values["default_provider"], values["default_sort"], now, int(library_id)))
            self.conn.commit()
            return int(library_id)
        cur = self.conn.execute("INSERT INTO video_libraries(name,roots_json,default_provider,default_sort,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                                (values["name"], json.dumps(values["roots"], ensure_ascii=False), values["default_provider"], values["default_sort"], now, now))
        self.conn.commit()
        return cur.lastrowid

    def delete_library(self, library_id: int):
        if not self.library(library_id):
            raise ValueError("视频分区不存在")
        with self.conn._lock:
            self.conn._conn.execute("BEGIN")
            try:
                self.conn._conn.execute("UPDATE videos SET library_id=0,library_manual=0 WHERE library_id=?", (int(library_id),))
                self.conn._conn.execute("DELETE FROM video_libraries WHERE id=?", (int(library_id),))
                self.conn._conn.commit()
            except Exception:
                self.conn._conn.execute("ROLLBACK")
                raise

    def assign_library(self, video_ids: list[int], library_id: int) -> int:
        ids = list(dict.fromkeys(int(v) for v in video_ids))[:500]
        if library_id and not self.library(library_id):
            raise ValueError("目标分区不存在")
        if not ids:
            raise ValueError("请先勾选要移动的视频")
        placeholders = ",".join("?" for _ in ids)
        cur = self.conn.execute(f"UPDATE videos SET library_id=?,library_manual=1 WHERE id IN ({placeholders})", (int(library_id), *ids))
        self.conn.commit()
        return cur.rowcount

    def assign_initial_library(self, video_id: int, library_id: int):
        """只补旧库/未人工干预记录的初始归属，不覆盖用户主动移出分区。"""
        if int(library_id) > 0:
            self.conn.execute("UPDATE videos SET library_id=? WHERE id=? AND library_id=0 AND library_manual=0",
                              (int(library_id), int(video_id)))
            self.conn.commit()

    def restore_libraries(self, records: list[dict]) -> dict[str, int]:
        mapping = {}
        for record in records:
            existing = next((x for x in self.libraries() if x["name"] == str(record.get("name") or "")), None)
            library_id = self.save_library(record, existing["id"] if existing else 0)
            mapping[str(record.get("name") or "")] = library_id
        return mapping

    def playback_profiles(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM playback_profiles ORDER BY name COLLATE NOCASE,id").fetchall()]

    def playback_profile(self, profile_id: int) -> dict | None:
        row = self.conn.execute("SELECT * FROM playback_profiles WHERE id=?", (int(profile_id),)).fetchone()
        return dict(row) if row else None

    def save_playback_profile(self, data: dict, profile_id: int = 0) -> int:
        from tgl.core.playback_profiles import normalize_profile
        values = normalize_profile(data)
        now = time.time()
        keys = list(values)
        if profile_id:
            if not self.playback_profile(profile_id):
                raise ValueError("播放 profile 不存在")
            self.conn.execute(f"UPDATE playback_profiles SET {','.join(k+'=?' for k in keys)},updated_at=? WHERE id=?",
                              (*values.values(), now, profile_id))
            self.conn.commit()
            return int(profile_id)
        cur = self.conn.execute(f"INSERT INTO playback_profiles({','.join(keys)},created_at,updated_at) VALUES({','.join('?' for _ in keys)},?,?)",
                                (*values.values(), now, now))
        self.conn.commit()
        return cur.lastrowid

    def restore_playback_profiles(self, profiles: list[dict]) -> dict:
        restored = 0
        for profile in profiles:
            old = self.conn.execute("SELECT id FROM playback_profiles WHERE name=?", (str(profile.get("name") or ""),)).fetchone()
            self.save_playback_profile(profile, old["id"] if old else 0)
            restored += 1
        return {"profiles": restored}

    def delete_playback_profile(self, profile_id: int):
        with self.conn._lock:
            self.conn._conn.execute("BEGIN")
            try:
                self.conn._conn.execute("UPDATE videos SET playback_profile_id=0,updated_at=? WHERE playback_profile_id=?", (time.time(), profile_id))
                self.conn._conn.execute("DELETE FROM playback_profiles WHERE id=?", (profile_id,))
                self.conn._conn.commit()
            except Exception:
                self.conn._conn.execute("ROLLBACK")
                raise

    def bind_playback_profile(self, video_id: int, profile_id: int) -> int:
        if not self.get(video_id):
            raise ValueError("视频不存在")
        if profile_id and not self.playback_profile(profile_id):
            raise ValueError("播放 profile 不存在")
        self.set(video_id, playback_profile_id=int(profile_id))
        return int(profile_id)

    def refresh_subtitles(self, video_id: int, video_path: str = "") -> list[dict]:
        """刷新只读扫描缓存；不写媒体目录，也不改用户的字幕/音轨选择。"""
        from tgl.core.subtitles import discover_subtitles
        video = self.get(video_id)
        if not video:
            raise ValueError("视频不存在")
        found = discover_subtitles(video_path or video["path"])
        self.set(video_id, subtitle_count=len(found))
        return found

    def set(self, video_id: int, **fields):
        fields["updated_at"] = time.time()
        self.conn.execute(
            f"UPDATE videos SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?",
            (*fields.values(), video_id))
        self.conn.commit()

    def playlists(self) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM video_playlists ORDER BY name COLLATE NOCASE").fetchall()
        return [dict(r) for r in rows]

    def playlist(self, playlist_id: int) -> dict | None:
        row = self.conn.execute("SELECT * FROM video_playlists WHERE id=?", (playlist_id,)).fetchone()
        return dict(row) if row else None

    def create_playlist(self, name: str, video_ids: list[int] | None = None) -> int:
        name = " ".join(str(name or "").split())[:200]
        if not name:
            raise ValueError("播放列表名称不能为空")
        now = time.time()
        cur = self.conn.execute("INSERT INTO video_playlists(name,created_at,updated_at) VALUES(?,?,?)", (name,now,now))
        self.conn.commit()
        self.replace_playlist_items(cur.lastrowid, video_ids or [])
        return cur.lastrowid

    def playlist_items(self, playlist_id: int, filters: dict | None = None) -> list[dict]:
        if filters:
            filtered = self.list(q=str(filters.get("q") or "").strip(), codec=str(filters.get("codec") or ""),
                                 favorite=str(filters.get("favorite") or "") == "1",
                                 watched=str(filters.get("watched") or ""), sort=str(filters.get("sort") or "title"),
                                 filters=filters)
            positions = {row["video_id"]: row["position"] for row in self.conn.execute(
                "SELECT video_id,position FROM video_playlist_items WHERE playlist_id=?", (playlist_id,)).fetchall()}
            return sorted((video for video in filtered if video["id"] in positions), key=lambda video: (positions[video["id"]], video["id"]))
        rows = self.conn.execute("""SELECT v.* FROM video_playlist_items i JOIN videos v ON v.id=i.video_id
            WHERE i.playlist_id=? AND v.status='active' ORDER BY i.position,i.video_id""", (playlist_id,)).fetchall()
        return [self._dict(r) for r in rows]

    def replace_playlist_items(self, playlist_id: int, video_ids: list[int], _transaction: bool = True):
        ids = list(dict.fromkeys(int(v) for v in video_ids))
        if _transaction:
            with self.conn._lock:
                self._replace_playlist_transaction(playlist_id, ids)
        else:
            self._replace_playlist_unlocked(playlist_id, ids)

    def _replace_playlist_unlocked(self, playlist_id: int, ids: list[int]):
        # 调用方负责事务边界；恢复流程可在一个完整事务中调用多次。
        self.conn._conn.execute("DELETE FROM video_playlist_items WHERE playlist_id=?", (playlist_id,))
        self.conn._conn.executemany("INSERT INTO video_playlist_items(playlist_id,video_id,position) VALUES(?,?,?)",
                                    [(playlist_id, video_id, position) for position, video_id in enumerate(ids)])
        self.conn._conn.execute("UPDATE video_playlists SET updated_at=? WHERE id=?", (time.time(), playlist_id))

    def _replace_playlist_transaction(self, playlist_id: int, ids: list[int]):
        # execute() 的锁只覆盖单条 SQL；整段重排必须独占连接，防止并发 BEGIN 交错。
        try:
            self.conn._conn.execute("BEGIN")
            if not self.conn._conn.execute("SELECT 1 FROM video_playlists WHERE id=?", (playlist_id,)).fetchone():
                raise ValueError("播放列表不存在")
            for video_id in ids:
                if not self.conn._conn.execute("SELECT 1 FROM videos WHERE id=?", (video_id,)).fetchone():
                    raise ValueError("播放列表包含不存在的视频")
            self._replace_playlist_unlocked(playlist_id, ids)
            self.conn._conn.execute("COMMIT")
        except Exception:
            self.conn._conn.execute("ROLLBACK")
            raise

    def delete_playlist(self, playlist_id: int):
        self.conn.execute("DELETE FROM video_playlist_items WHERE playlist_id=?", (playlist_id,))
        self.conn.execute("DELETE FROM video_playlists WHERE id=?", (playlist_id,))
        self.conn.commit()

    def smart_folders(self) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM video_smart_folders ORDER BY name COLLATE NOCASE").fetchall()
        return [dict(r) | {"filters": self._filters(r["filters_json"])} for r in rows]

    def smart_folder(self, folder_id: int) -> dict | None:
        row = self.conn.execute("SELECT * FROM video_smart_folders WHERE id=?", (folder_id,)).fetchone()
        return dict(row) | {"filters": self._filters(row["filters_json"])} if row else None

    @staticmethod
    def _filters(raw: str) -> dict:
        try:
            return json.loads(raw or "{}")
        except ValueError:
            return {}

    def create_smart_folder(self, name: str, filters: dict) -> int:
        name = " ".join(str(name or "").split())[:200]
        if not name or not isinstance(filters, dict):
            raise ValueError("智能文件夹名称或规则无效")
        allowed = set(VIDEO_FILTER_KEYS) - {"playlist", "smart"}
        filters = {key: value for key, value in filters.items() if key in allowed and isinstance(value, (str, int, bool))}
        now = time.time()
        cur = self.conn.execute("INSERT INTO video_smart_folders(name,filters_json,created_at,updated_at) VALUES(?,?,?,?)",
                                (name, json.dumps(filters, ensure_ascii=False), now, now))
        self.conn.commit()
        return cur.lastrowid

    def delete_smart_folder(self, folder_id: int):
        self.conn.execute("DELETE FROM video_smart_folders WHERE id=?", (folder_id,))
        self.conn.commit()

    def active_paths(self, library_id: int | None = None) -> set[str]:
        if library_id is None:
            return {r["path"] for r in self.conn.execute(
                "SELECT path FROM videos WHERE status='active'").fetchall()}
        return {r["path"] for r in self.conn.execute(
            "SELECT path FROM videos WHERE status='active' AND library_id=?", (int(library_id),)).fetchall()}

    def mark_missing_by_path(self, path: str):
        self.conn.execute("UPDATE videos SET status='missing',updated_at=? WHERE path=?",
                          (time.time(), path))
        self.conn.commit()

    def codecs(self) -> list[str]:
        return [r["video_codec"] for r in self.conn.execute(
            "SELECT DISTINCT video_codec FROM videos WHERE status='active' AND video_codec!='' ORDER BY video_codec")]

    def metadata_facets(self) -> dict:
        # 不把外部文本直接交给 SQLite JSON 扩展：坏数据只跳过，不拖垮整墙。
        facets = {"genres": set(), "years": set(), "studios": set(), "directors": set(), "actors": set(), "series": set()}
        rows = self.conn.execute("SELECT scrape_json,series_title,series_title_manual FROM videos WHERE status='active'").fetchall()
        for row in rows:
            series = row["series_title_manual"] or row["series_title"]
            if series:
                facets["series"].add(series)
            try:
                meta = json.loads(row["scrape_json"] or "{}")
                if not isinstance(meta, dict):
                    continue
            except (ValueError, TypeError):
                continue
            genres = meta.get("genres")
            if isinstance(genres, list):
                facets["genres"].update(str(x).strip() for x in genres if str(x or "").strip())
            for key, field in (("years", "year"), ("studios", "studio"), ("directors", "director")):
                if str(meta.get(field) or "").strip():
                    facets[key].add(str(meta[field]).strip())
            credits = meta.get("credits")
            if not isinstance(credits, list):
                continue
            for credit in credits:
                name = str(credit.get("name") if isinstance(credit, dict) else credit or "").strip()
                if name:
                    facets["actors"].add(name)
                    if isinstance(credit, dict) and credit.get("job") == "Director":
                        facets["directors"].add(name)
        return {key: sorted(values, key=str.casefold) for key, values in facets.items()}

    def save_scrape(self, video_id: int, provider: str, meta: dict, apply_title: bool = False):
        video = self.get(video_id)
        if not video:
            raise ValueError("视频不存在")
        if not meta.get("id") or not meta.get("title"):
            raise ValueError("刮削候选缺少 ID 或标题")
        raw = json.dumps(meta, ensure_ascii=False)
        if len(raw.encode("utf-8")) > 512 * 1024:
            raise ValueError("刮削元数据过大")
        changed = video.get("scrape_provider") != provider or video.get("scrape_id") != str(meta["id"])
        if changed:
            self.conn.execute("UPDATE videos SET poster_path='',poster_status='',poster_error='',poster_source_url='' WHERE id=?", (video_id,))
        if apply_title:
            self.conn.execute("UPDATE videos SET scrape_provider=?,scrape_id=?,scrape_json=?,scraped_at=?,title_manual=?,updated_at=? WHERE id=?",
                              (provider, str(meta["id"]), raw, time.time(), meta["title"], time.time(), video_id))
        else:
            self.conn.execute("UPDATE videos SET scrape_provider=?,scrape_id=?,scrape_json=?,scraped_at=?,updated_at=? WHERE id=?",
                              (provider, str(meta["id"]), raw, time.time(), time.time(), video_id))
        # 站点评分列：新候选一律先清空，再由携带 rating_* 键的 meta（或评分补全步骤）回填。
        rv = meta.get("rating_value")
        if rv is not None:
            self.conn.execute("UPDATE videos SET scrape_rating=?,scrape_rating_scale=?,scrape_rating_votes=?,scrape_rating_source=? WHERE id=?",
                              (float(rv), float(meta.get("rating_scale") or 10), int(meta.get("rating_votes") or 0),
                               str(meta.get("rating_source") or ""), video_id))
        else:
            self.conn.execute("UPDATE videos SET scrape_rating=NULL,scrape_rating_scale=NULL,scrape_rating_votes=NULL,scrape_rating_source='' WHERE id=?", (video_id,))
        self.conn.commit()
        if provider == "nfo" or any(key in meta for key in ("series_title", "season", "episode")):
            self.refresh_series(video_id, meta)

    def refresh_series(self, video_id: int, meta: dict | None = None):
        from tgl.core.series import normalize_episode_number, parse_episode_title
        video = self.get(video_id)
        if not video:
            raise ValueError("视频不存在")
        meta = meta or {}
        fallback = parse_episode_title(video["title_scan"])
        series_title = str(meta.get("series_title") or "").strip()[:200]
        if not series_title and meta.get("kind") == "tvshow":
            series_title = str(meta.get("title") or "").strip()[:200]
        try:
            season = normalize_episode_number(meta.get("season"), season=True)
            episode = normalize_episode_number(meta.get("episode"))
        except ValueError:
            season = episode = ""
        self.set(video_id, series_title=series_title or fallback["series_title"],
                 season=season or fallback["season"], episode=episode or fallback["episode"])

    def set_series(self, video_id: int, series_title: str, season: str, episode: str):
        from tgl.core.series import normalize_episode_number
        if not self.get(video_id):
            raise ValueError("视频不存在")
        title = " ".join(str(series_title or "").split())[:200]
        self.set(video_id, series_title_manual=title,
                 season_manual=normalize_episode_number(season, season=True),
                 episode_manual=normalize_episode_number(episode))

    def set_poster(self, video_id: int, status: str, value: str, source_url: str = ""):
        if status == "ok":
            self.conn.execute("UPDATE videos SET poster_path=?,poster_status='ok',poster_error='',poster_source_url=? WHERE id=?",
                              (value, source_url, video_id))
        else:
            self.conn.execute("UPDATE videos SET poster_status=?,poster_error=?,poster_source_url='' WHERE id=?",
                              (status, value[:500], video_id))
        self.conn.commit()

    def bookmarks(self, video_id: int) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * "
            "FROM video_bookmarks WHERE video_id=? ORDER BY seconds,id", (video_id,)).fetchall()
        return [dict(r) for r in rows]

    def bookmark(self, video_id: int, bookmark_id: int) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM video_bookmarks WHERE id=? AND video_id=?",
            (bookmark_id, video_id)).fetchone()
        return dict(row) if row else None

    def add_bookmark(self, video_id: int, seconds: float, title: str,
                     source: str = "manual", source_key: str = "") -> int:
        if not self.get(video_id):
            raise ValueError("视频不存在")
        if not math.isfinite(seconds) or not 0 <= seconds < 864000:
            raise ValueError("书签时间超出合理范围")
        now = time.time()
        cur = self.conn.execute(
            "INSERT INTO video_bookmarks(video_id,seconds,title,source,source_key,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (video_id, seconds, title.strip()[:500], source, source_key, now, now))
        self.conn.commit()
        return cur.lastrowid

    def update_bookmark(self, video_id: int, bookmark_id: int, seconds: float, title: str):
        if not self.bookmark(video_id, bookmark_id):
            raise ValueError("书签不存在或不属于此视频")
        if not math.isfinite(seconds) or not 0 <= seconds < 864000:
            raise ValueError("书签时间超出合理范围")
        self.conn.execute(
            "UPDATE video_bookmarks SET seconds=?,title=?,updated_at=?,thumb_status='pending',thumb_source_mtime=0,thumb_error='' WHERE id=? AND video_id=?",
            (seconds, title.strip()[:500], time.time(), bookmark_id, video_id))
        self.conn.commit()

    def set_bookmark_thumb(self, video_id: int, bookmark_id: int, status: str, value: str, source_mtime: float):
        if status == "ok":
            self.conn.execute("UPDATE video_bookmarks SET thumb_path=?,thumb_status='ok',thumb_error='',thumb_source_mtime=? WHERE id=? AND video_id=?",
                              (value, source_mtime, bookmark_id, video_id))
        else:
            self.conn.execute("UPDATE video_bookmarks SET thumb_status='error',thumb_error=?,thumb_source_mtime=? WHERE id=? AND video_id=?",
                              (value[:500], source_mtime, bookmark_id, video_id))
        self.conn.commit()

    def delete_bookmark(self, video_id: int, bookmark_id: int) -> bool:
        cur = self.conn.execute("DELETE FROM video_bookmarks WHERE id=? AND video_id=?",
                                (bookmark_id, video_id))
        self.conn.commit()
        return cur.rowcount > 0

    def import_pbf_bookmarks(self, video_id: int, bookmarks: list[dict]) -> dict:
        """PBF 追加导入；只跳过同源同毫秒，绝不清空手工或既有 PBF 书签。"""
        inserted = duplicate = 0
        now = time.time()
        # 自动扫描与手工导入可并发；整段去重和插入必须独占连接。
        with self.conn._lock:
            self.conn._conn.execute("BEGIN")
            try:
                for b in bookmarks:
                    key = str(b["source_key"])
                    exists = self.conn._conn.execute(
                        "SELECT 1 FROM video_bookmarks WHERE video_id=? AND source='pbf' AND source_key=?",
                        (video_id, key)).fetchone()
                    if exists:
                        duplicate += 1
                        continue
                    self.conn._conn.execute(
                        "INSERT INTO video_bookmarks(video_id,seconds,title,source,source_key,created_at,updated_at) "
                        "VALUES(?,?,?,'pbf',?,?,?)",
                        (video_id, b["seconds"], b["title"][:500], key, now, now))
                    inserted += 1
                self.conn._conn.commit()
            except Exception:
                self.conn._conn.execute("ROLLBACK")
                raise
        return {"imported": inserted, "duplicate": duplicate}

    def all_bookmarks(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT b.id,b.video_id,b.seconds,b.title,b.source,b.source_key,b.created_at,b.updated_at,v.path AS video_path FROM video_bookmarks b "
            "JOIN videos v ON v.id=b.video_id WHERE v.status!='deleted' ORDER BY v.path,b.seconds,b.id")]

    def restore_bookmarks(self, records: list[dict], by_path: dict[str, dict]) -> dict:
        """按视频 path 恢复个人书签；source_key 去重，不删除库内现有记录。"""
        inserted = duplicate = missing = 0
        now = time.time()
        self.conn.execute("BEGIN")
        try:
            for b in records:
                video = by_path.get(b.get("video_path") or "")
                if not video:
                    missing += 1
                    continue
                source = "pbf" if b.get("source") == "pbf" else "manual"
                key = str(b.get("source_key") or "") if source == "pbf" else ""
                exists = self.conn.execute(
                    "SELECT 1 FROM video_bookmarks WHERE video_id=? AND source=? AND source_key=? "
                    "AND ((source='pbf') OR (seconds=? AND title=?))",
                    (video["id"], source, key, float(b.get("seconds") or 0),
                     str(b.get("title") or ""))).fetchone()
                if exists:
                    duplicate += 1
                    continue
                self.conn.execute(
                    "INSERT INTO video_bookmarks(video_id,seconds,title,source,source_key,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (video["id"], max(0.0, float(b.get("seconds") or 0)),
                     str(b.get("title") or "")[:500], source, key,
                     float(b.get("created_at") or now), now))
                inserted += 1
            self.conn.commit()
        except Exception:
            self.conn.execute("ROLLBACK")
            raise
        return {"imported": inserted, "duplicate": duplicate, "missing": missing}

    def restore_collections(self, playlists: list[dict], smart_folders: list[dict],
                            by_path: dict[str, dict]) -> dict:
        """恢复个人列表/规则；按视频 path 重映射，不覆盖未涉及的其他列表。"""
        restored = missing = 0
        self.conn._lock.acquire()
        self.conn._conn.execute("BEGIN")
        try:
            for record in playlists:
                old_id = int(record.get("id") or 0) or None
                existing = self.conn._conn.execute("SELECT id FROM video_playlists WHERE name=?", (record.get("name") or "",)).fetchone()
                if existing:
                    playlist_id = existing["id"]
                elif old_id and self.conn._conn.execute("SELECT 1 FROM video_playlists WHERE id=?", (old_id,)).fetchone():
                    playlist_id = old_id
                else:
                    cur = self.conn._conn.execute("INSERT INTO video_playlists(id,name,created_at,updated_at) VALUES(?,?,?,?)",
                                            (old_id, str(record.get("name") or "未命名列表")[:200],
                                             float(record.get("created_at") or time.time()), time.time()))
                    playlist_id = old_id or cur.lastrowid
                ids = []
                for item in record.get("items") or []:
                    video = by_path.get(item.get("video_path") or "")
                    if video:
                        ids.append(video["id"])
                    else:
                        missing += 1
                self._replace_playlist_unlocked(playlist_id, ids)
                restored += 1
            for record in smart_folders:
                filters = record.get("filters") or self._filters(record.get("filters_json") or "{}")
                if not isinstance(filters, dict):
                    filters = {}
                filters = {key: value for key, value in filters.items() if key in {"q","codec","favorite","watched","sort","folder","recursive"}}
                existing = self.conn._conn.execute("SELECT id FROM video_smart_folders WHERE name=?", (record.get("name") or "",)).fetchone()
                values = (json.dumps(filters, ensure_ascii=False), time.time(), str(record.get("name") or "未命名规则")[:200])
                if existing:
                    self.conn._conn.execute("UPDATE video_smart_folders SET filters_json=?,updated_at=? WHERE id=?", (values[0],values[1],existing["id"]))
                else:
                    self.conn._conn.execute("INSERT INTO video_smart_folders(name,filters_json,created_at,updated_at) VALUES(?,?,?,?)",
                                      (values[2], values[0], float(record.get("created_at") or time.time()), values[1]))
            self.conn._conn.commit()
        except Exception:
            self.conn._conn.rollback()
            raise
        finally:
            self.conn._lock.release()
        return {"playlists": restored, "missing": missing}

    def missing_videos(self, limit: int = 200) -> list[dict]:
        rows = self.conn.execute(
            "SELECT v.*,p.name AS playback_profile_name,l.name AS library_name FROM videos v "
            "LEFT JOIN playback_profiles p ON p.id=v.playback_profile_id LEFT JOIN video_libraries l ON l.id=v.library_id "
            "WHERE v.status='missing' ORDER BY v.library_id,COALESCE(NULLIF(v.title_manual,''),v.title) COLLATE NOCASE LIMIT ?",
            (max(1, min(int(limit), 1000)),)).fetchall()
        return [self._dict(row) for row in rows]

    def missing_count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) n FROM videos WHERE status='missing'").fetchone()["n"])

    def stats(self) -> dict:
        r = self.conn.execute("""SELECT COUNT(*) n,COALESCE(SUM(size_bytes),0) size,
            COALESCE(SUM(duration_seconds),0) duration,
            COALESCE(SUM(favorite),0) favorites,
            COALESCE(SUM(CASE WHEN play_seconds>0 THEN 1 ELSE 0 END),0) started
            FROM videos WHERE status='active'""").fetchone()
        return {"total": r["n"], "total_bytes": r["size"], "total_duration": r["duration"],
                "favorites": r["favorites"], "started": r["started"]}
