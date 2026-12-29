"""TGL Flask 应用工厂与路由。"""
from __future__ import annotations
import sqlite3
from urllib.parse import urlencode, urlsplit

import hashlib
import json
import os
import re
import sys
import tempfile
import time

from flask import Flask, Response, jsonify, redirect, render_template, request, send_file, url_for

import tgl
from tgl.core import covers
from tgl.core.db import GameDB
from tgl.core import dlsite as dlsite_mod
from tgl.core.paths import data_file
from tgl.core.media_db import VideoDB, VIDEO_FILTER_KEYS
from tgl.core.media_tools import capabilities, ensure_thumbnail_cache_version, generate_thumbnail, placeholder_svg, resolve_media_binary
from tgl.core.mpv_ipc import MpvController, MpvError
from tgl.core.nfo import discover_nfo, parse_nfo, build_nfo
from tgl.core.thumb_runner import ThumbnailRunner
from tgl.core.bookmark_thumbnails import BookmarkThumbRunner
from tgl.core.video_posters import download_video_poster
from tgl.core.video_batch_scrape import VideoBatchScrapeRunner
from tgl.core.video_proxy import VideoProxyRunner, browser_may_need_proxy
from tgl.core.video_timestamps import VideoTimestampRunner, virtual_stream
from tgl.core.video_details import scrape_metadata, similar_videos, metadata_people, metadata_genres
from tgl.core.shortcuts import SHORTCUT_ACTIONS, validated_bindings, validated_seek_seconds
from tgl.core.subtitles import discover_subtitles, resolve_subtitle, srt_to_vtt
from tgl.core.video_scanner import VideoScanRunner
from tgl.core.platforms import (PLATFORM_LABELS, available_platforms, platform_meta,
                                platform_manual_overrides, preferred_platform, selected_platform)
from tgl.core import launcher as launcher_mod
from tgl.core import pathguard
from tgl.core import recovery as recovery_mod
from tgl.core import trash as trash_mod
from tgl.core import parser as parser_mod
from tgl.core.scan_runner import ScanRunner
from tgl.core.delete_runner import DeleteRunner
from tgl.core.scanner import scan_scope_warning
from tgl.core.settings import (Settings, validated_video_proxy_cache_limit, validated_image_thumb_cache_limit,
                               validated_video_timestamp_wait, video_timestamp_wait, MAX_VIDEO_TIMESTAMP_WAIT_SECONDS)
from tgl.core.image_db import ImageDB
from tgl.core.image_scanner import ImageScanRunner
from tgl.core.image_thumbs import ImageThumbRunner
from tgl.core.book_db import BookDB, natural_key
from tgl.core.image_organization import ImageOrganization
from tgl.core.book_covers import BookCoverRunner

_scan_runner: ScanRunner | None = None
_GITHUB_REPO = "emilt917-code/TCY-XM-TGL"


def _circle_of(g) -> str:
    """作者/社团有效值：手写 > DLsite 元数据 > 目录名解析（模块级：首页/导出共用）。"""
    if g.get("circle_manual"):
        return g["circle_manual"]
    try:
        meta = json.loads(g.get("dlsite_meta") or "{}")
        if meta.get("circle"):
            return " ".join(str(meta["circle"]).split())
    except ValueError:
        pass
    return " ".join(parser_mod.extract_circle(g["folder_name"]).split())


# 排序字段表（#7 原则：单一来源；新增可排序维度只改这里）
# key -> (标签, 排序键函数, 默认方向)——点击一次正序、再点倒序（TCY 2026-12-01）
def _ver_key(v):
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return (0,)


PLAY_POLL_INTERVAL = 10   # 游戏进程时长轮询间隔（秒）

# 游玩状态（TCY 2026-12-01 论坛反馈⑤）：值 -> 显示文案
_PLAY_STATUS_META = {
    "playing": "在玩", "cleared": "已通关", "dropped": "弃坑", "on_hold": "搁置",
}

def _dir_ctime(g):
    """文件夹创建时间（落盘日期最佳近似，TCY 2026-12-04 项1 拍板主锚点）。
    解压/下载到本地那天≈创建时间，比 created_at（入工具库扫描日）更接近真入库日。
    虚拟记录（manual: 路径）无真实目录返回 None；读取失败返回 None。"""
    p = (g.get("path") or "").strip()
    if not p or p.startswith("manual:") or not os.path.isdir(p):
        return None
    try:
        st = os.stat(p)
        # Windows: st_ctime=创建时间；macOS: st_birthtime=创建时间（st_ctime 是元数据变更时间）
        ct = getattr(st, "st_birthtime", None)
        if ct is None:
            ct = st.st_ctime
        return ct
    except (OSError, ValueError):
        return None


def _date_of(g):
    """有效入库日期（TCY 2026-12-04 项1 拍板取值链）：
    手写(date_manual) > 文件夹名标注日期(date) > 文件夹创建时间(落盘日) > created_at(入工具库)。
    入库日期=游戏首次落到本地磁盘的日期，不是被 TGL 扫描到的日期。
    详情页「入库日期」显示与排序/筛选统一走这里。"""
    d = (g.get("date_manual") or g.get("date") or "").strip()
    if d:
        return d
    ct = _dir_ctime(g)
    if ct is None:
        ct = g.get("created_at")
    if ct:
        try:
            return time.strftime("%Y-%m-%d", time.localtime(ct))
        except (ValueError, OSError, OverflowError):
            return ""
    return ""


def _norm_meta_date(raw):
    """DLsite 日期归一化（2024/05/01、2024-05-01、2024年5月1日 → YYYY-MM-DD）。"""
    import re as _re
    raw = (raw or "").strip()
    if not raw:
        return ""
    m = _re.search(r"(20\d{2})[年/\-.](\d{1,2})[月/\-.](\d{1,2})", raw)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return f"{y:04d}-{mo:02d}-{d:02d}"
    return ""


def _release_date_of(g):
    """发布日期（DLsite 販売日，TCY 2026-12-04 项1）：从 dlsite_meta.release_date 取并归一化。"""
    try:
        meta = json.loads(g.get("dlsite_meta") or "{}")
    except ValueError:
        return ""
    return _norm_meta_date(meta.get("release_date"))


def _update_date_of(g):
    """官方更新日（DLsite 最終更新日，TCY 2026-12-05）：从 dlsite_meta.update_date 取并归一化。
    >本地入库日期即「官方有新版」（详情页提示+首页角标）。"""
    try:
        meta = json.loads(g.get("dlsite_meta") or "{}")
    except ValueError:
        return ""
    return _norm_meta_date(meta.get("update_date"))


def _cover_source(g):
    """封面来源标注（TCY 2026-12-04 项4）：目录自动识别 / 手动上传 / 抓取获取。
    判断依据 cover_path 位置与命名约定：
    - 工具 covers/ 内含 _up{ts} → 手动上传
    - 工具 covers/ 内其他（{code}.jpg）→ 抓取获取
    - 非 covers/（游戏目录/自定义图片目录）→ 目录自动识别
    """
    cp = (g.get("cover_path") or "").strip()
    if not cp:
        return ""
    try:
        cover_dir = os.path.realpath(data_file("covers"))
        real = os.path.realpath(cp)
        if os.path.dirname(real) == cover_dir:
            base = os.path.basename(real)
            return "手动上传" if "_up" in base else "抓取获取"
    except (OSError, ValueError):
        pass
    return "目录自动识别"


def _site_rating_norm(g: dict) -> float:
    """站点评分归一化 0-10（V04 游戏库版）：DLsite 5 星×2，VNDB/Steam 0-100÷10，10 分制原样；无评分 0。"""
    value = g.get("site_rating")
    if value is None:
        return 0
    scale = float(g.get("site_rating_scale") or 10)
    if scale == 5:
        return float(value) * 2
    if scale == 100:
        return float(value) / 10
    return float(value)


_SORT_FIELDS = {
    # 入库日期排序（TCY 2026-12-04 项2 拍板改名）：新建记录自动填今天天然排前，老文件没标注入库日期不明的沉底
    # key 返回 (有日期1/无日期0, 日期字符串)，排序处对 date 特判把无日期稳定沉底（双向都沉底）
    "date": ("入库日期", "calendar-blank",
             lambda g: (1 if _date_of(g) else 0, _date_of(g)), "desc"),
    # 发布日期排序（TCY 2026-12-04 项1：DLsite 販売日，从 dlsite_meta 取归一化）
    "release_date": ("发布日期", "calendar-check",
                     lambda g: (1 if _release_date_of(g) else 0, _release_date_of(g)), "desc"),
    "update_date": ("官方更新", "calendar-plus",
                    lambda g: (1 if _update_date_of(g) else 0, _update_date_of(g)), "desc"),
    "last_played": ("最近运行", "joystick", lambda g: g.get("last_played") or 0, "desc"),
    "play_count": ("运行次数", "arrows-clockwise", lambda g: g.get("play_count") or 0, "desc"),
    "rating": ("个人评分", "star-fill", lambda g: g.get("rating") or 0, "desc"),
    "site_rating": ("站点评分", "globe-hemisphere-west",
                    lambda g: _site_rating_norm(g), "desc"),
    "circle": ("社团", "buildings", lambda g: _circle_of(g).lower(), "asc"),
    "folder_name": ("名称", "file", lambda g: (g.get("folder_name") or "").lower(), "asc"),
    "version": ("版本", "game-controller", lambda g: _ver_key(g.get("version_manual")
                                              or g.get("version") or "0"), "desc"),
    "size_bytes": ("体积", "hard-drives", lambda g: g.get("size_bytes") or 0, "desc"),
}

# 全量导出/导入字段注册表（单一来源，TCY 硬编码原则：新增列只改这里）。
# (导出键名, 库列名, 导入转换)；转换 None=原样回填。
# 游玩统计类列（play_*）由 _full_game_fields() 按表结构自动并入，
# 以后加新列只要列名以 play_ 开头或在此显式登记，导出/导入自动生效。
_FULL_GAME_FIELDS = [
    ("rating", "rating", "rating"),
    ("notes", "notes", None),
    ("tags", "tags_manual", "tags"),
    ("title_manual", "title_manual", None),
    ("cover_path", "cover_path", None),
    ("launch_mode", "launch_mode", None),
    ("exe_override", "exe_override", None),
    ("root_override", "root_override", None),
    ("image_dir_manual", "image_dir_manual", None),  # TCY 2026-12-03 FB8 手写图片目录
    ("linked_ids", "linked_ids", None),  # TCY 2026-12-04 FB5-B 手动关联同作 id 列表
    ("excluded_ids", "excluded_ids", None),  # TCY 2026-12-05 人工排除同作名单（解除连自动聚类也屏蔽）
    ("dlsite_meta", "dlsite_meta", "dlsite_meta"),
    ("fanza_meta", "fanza_meta", "fanza_meta"),  # TCY 2026-12-05 多平台集成 FANZA 手动输入
    ("steam_meta", "steam_meta", "steam_meta"),  # TCY 2026-12-05 多平台集成 Steam API
    ("vndb_meta", "vndb_meta", "vndb_meta"),    # TCY 2026-12-05 多平台集成 VNDB API
    ("platform", "platform", None),              # 主显示平台
    ("platform_manual", "platform_manual", None),  # 0=自动默认 1=用户手动选择（导出导入保留）
    ("platform_meta_manual", "platform_meta_manual", "platform_meta_manual"),  # 平台字段手写覆盖层
    ("version", "version_manual", None),
    ("date", "date_manual", None),
    ("engine", "engine_manual", None),
    ("circle", "circle_manual", None),
]


def _full_game_fields(db) -> list[tuple[str, str, str | None]]:
    """注册表 + 游玩统计类列自动并入（play_status/play_count/play_seconds/
    last_played 及未来 play_* 新列），确保导出永远覆盖全部个人数据。"""
    fields = list(_FULL_GAME_FIELDS)
    registered = {col for _k, col, _c in fields}
    for col in db.column_names():
        if col.startswith("play_") or col == "last_played":
            if col not in registered:
                fields.append((col, col, None))
    return fields


def _platform_cards(g: dict, local_circle: str) -> list[dict]:
    """统一平台卡片视图模型：缺失字段留空，不以一个平台覆盖另一个平台。"""
    codes = g.get("codes") or {}
    local_title = g.get("title_manual") or g.get("title") or g.get("folder_name") or "—"
    cards = []
    for key in available_platforms(g):
        meta = platform_meta(g, key)
        devs = meta.get("developers") or []
        if isinstance(devs, str):
            devs = [devs]
        code_values = codes.get("pro" if key == "fanza" else key) or []
        code = meta.get("appid") or ", ".join(code_values)
        # V04：统一评分键 rating_value 优先（steam 好评率/vndb 加权/dlsite 星制都已汇聚），
        # 兼容旧键 dl_rating/rating；评分制式随 meta 提供给卡片显示。
        rating = meta.get("rating_value")
        if rating is None:
            rating = meta.get("dl_rating") if key == "dlsite" else meta.get("rating")
        card = {
            "key": key, "label": PLATFORM_LABELS[key], "meta": meta,
            "manual_fields": sorted(platform_manual_overrides(g, key)),
            "title": meta.get("title") or local_title,
            "circle": (meta.get("circle") or local_circle) if key == "dlsite"
                      else (meta.get("circle") or ", ".join(devs)),
            "release_date": meta.get("release_date") or "",
            "code": code, "rating": rating,
            "rating_scale": meta.get("rating_scale") or (5 if key == "dlsite" else None),
            "rating_count": meta.get("rating_votes") or meta.get("dl_rating_count"),
            "tags": meta.get("tags") or [], "has_meta": bool(meta),
            "length": meta.get("length") or "", "region": meta.get("store_region") or "",
            "url": meta.get("fanza_url") or meta.get("url") or "",
        }
        if key == "dlsite" and code_values:
            card["url"] = f"https://www.dlsite.com/maniax/work/=/product_id/{code_values[0]}.html"
        elif key == "steam" and code:
            card["url"] = f"https://store.steampowered.com/app/{code}/"
        cards.append(card)
    return cards


def create_app(db_path: str | None = None, settings_path: str | None = None) -> Flask:
    global _scan_runner
    app = Flask(__name__)
    db_path = db_path or data_file("tgl.db")
    settings_path = settings_path or data_file("tgl_settings.json")
    db = GameDB(db_path)
    settings = Settings(settings_path)
    _scan_runner = ScanRunner(db, settings)
    _delete_runner = DeleteRunner(db)
    vdb = VideoDB(db.conn)
    mpv_controller = MpvController(data_file("mpv"), settings.get("mpv_path") or "mpv")
    thumb_runner = ThumbnailRunner(vdb, data_file)
    bookmark_thumb_runner = BookmarkThumbRunner(vdb, data_file)
    video_batch_scraper = VideoBatchScrapeRunner(vdb, settings, data_file)
    from tgl.core.video_trash import recover_interrupted
    recover_interrupted()
    video_proxy_runner = VideoProxyRunner(vdb, data_file, settings)
    idb = ImageDB(db.conn)
    bdb = BookDB(db.conn)
    iorg = ImageOrganization(db.conn, idb, bdb)
    from tgl.core.image_trash import recover_interrupted as recover_image_trash
    recover_image_trash()
    image_scan_runner = ImageScanRunner(idb, settings, data_file, book_db=bdb)
    import threading
    comic_rule_lock = threading.RLock()
    image_thumb_runner = ImageThumbRunner(idb, settings, data_file)
    book_cover_runner = BookCoverRunner(bdb, data_file, settings)
    app.config["BOOK_DB"] = bdb
    app.config["BOOK_COVER_RUNNER"] = book_cover_runner
    app.config["IMAGE_DB"] = idb
    app.config["IMAGE_ORGANIZATION"] = iorg
    app.config["IMAGE_SCAN_RUNNER"] = image_scan_runner
    app.config["IMAGE_THUMB_RUNNER"] = image_thumb_runner
    ensure_thumbnail_cache_version(settings, vdb)
    app.config["VIDEO_BATCH_SCRAPER"] = video_batch_scraper
    app.config["VIDEO_PROXY_RUNNER"] = video_proxy_runner
    def _video_ts_start(video_id, source):
        origin = "整库" if source == "scan" else "单片"
        oplog.log("VIDEO-TS", f"#{video_id} 开始{origin}逐帧检查；只读原片")

    def _video_ts_result(video_id, plan, source):
        origin = "整库" if source == "scan" else "单片"
        result = f"{plan['status']}（{plan['reason']}），耗时 {plan['elapsed_seconds']:g} 秒"
        warning = f"；{plan['cache_warning']}" if plan.get("cache_warning") else ""
        oplog.log("VIDEO-TS", f"#{video_id} {origin}检查结束：{result}{warning}；原片未修改")

    def _video_ts_scan_done(final):
        oplog.log("VIDEO-TS-SCAN", f"整库播放时间戳检查结束：共 {final['done']}/{final['total']}，需修正 {final['fix']}，"
                                  f"跳过 {final['skipped']}，失败 {final['failed']}{'，已手动停止' if final['stopped'] else ''}；原片未修改")

    video_timestamps_runner = VideoTimestampRunner(data_file, on_result=_video_ts_result,
                                                    on_scan_done=_video_ts_scan_done, on_start=_video_ts_start)
    app.config["VIDEO_TIMESTAMPS_RUNNER"] = video_timestamps_runner
    _video_scan_runner = VideoScanRunner(vdb, settings)
    @app.context_processor
    def _bg_ctx():
        custom = settings.get("bg_custom") or ""
        # 只有当前库页面高亮；统计/日志/版本/设置不延续上次库的高亮。
        page_library = {"index": "game", "game_page": "game",
                        "videos_page": "video", "video_page": "video", "video_info_page": "video",
                        "images_page": "image", "image_page": "image",
                        "books_page": "image", "book_reader": "image"}.get(request.endpoint, "")
        ctx = {"active_library": page_library,
               "update_startup_id": app.config["STARTUP_ID"]}
        if custom and os.path.isfile(custom):
            ctx.update({"bg_url": "/bg-image", "bg_ver": int(os.path.getmtime(custom))})
        else:
            ctx.update({"bg_url": "/static/hero_bg.jpg", "bg_ver": 0})
        return ctx

    app.jinja_env.filters["timestampdate"] = (
        lambda t: time.strftime("%Y-%m-%d %H:%M", time.localtime(t)) if t else "—")

    def _sizefmt(n):
        """智能体积单位（TCY 2026-12-01：小目录不再是 0.0 GB）"""
        if not n:
            return "—"
        if n < 1024:
            return f"{n} B"
        if n < 1024 ** 2:
            return f"{n / 1024:.1f} KB"
        if n < 1024 ** 3:
            return f"{n / 1024 ** 2:.1f} MB"
        return f"{n / 1024 ** 3:.2f} GB"

    app.jinja_env.filters["sizefmt"] = _sizefmt

    def _durationfmt(sec):
        """时长智能单位（TCY 2026-12-01：分钟起步不再只见小时）"""
        try:
            sec = float(sec or 0)
        except (TypeError, ValueError):
            return "—"
        if sec <= 0:
            return "—"
        m = int(sec // 60)
        if m < 60:
            return f"{m} 分钟"
        h, rem = divmod(m, 60)
        return f"{h} 小时{rem} 分钟" if rem else f"{h} 小时"

    app.jinja_env.filters["durationfmt"] = _durationfmt
    from tgl.core.batch_fetch import BatchFetchRunner  # 批量抓取线程（懒初始化）
    _batch_runner: BatchFetchRunner | None = None
    app.config["DB"] = db
    app.config["VIDEO_DB"] = vdb
    app.config["MPV_CONTROLLER"] = mpv_controller
    app.config["THUMB_RUNNER"] = thumb_runner
    app.config["SETTINGS"] = settings
    app.config["SCAN_RUNNER"] = _scan_runner
    app.config["VIDEO_SCAN_RUNNER"] = _video_scan_runner
    # 每次 TGL 进程启动都有独立 ID；浏览器据此只在本次启动首次打开页面时检查更新。
    app.config["STARTUP_ID"] = str(time.time_ns())

    # ------------------------------------------------ 全局操作日志（TVD 同款，TCY 要求可复盘）
    # 设计对齐 TVD：显式 oplog.log 记"attempt 行"（做了什么），
    # after_request 钩子统一补"result 行"（结果如何）—— 零侵入覆盖所有 POST。
    import tgl.core.oplog as oplog

    @app.template_filter("log_color")
    def log_color_filter(line):
        """TVD 同款日志着色：内容关键词 → CSS 类。"""
        lower = line.lower()
        if any(k in lower for k in ("fatal", "error", "fail", "crit", "❌")):
            return "log-fatal"
        if any(k in lower for k in ("✅", "ok]", "启动", "已下载", "已保存")):
            return "log-success"
        if any(k in lower for k in ("scan", "扫描", "诊断")):
            return "log-step"
        if any(k in lower for k in ("warn", "跳过", "skip", "先抓取")):
            return "log-warn"
        if any(k in lower for k in ("dlsite", "封面", "抓取")):
            return "log-gate"
        return ""

    @app.template_filter("log_library")
    def log_library_filter(line):
        """只按明确的动作前缀标库；普通扫描、未知与全局行保持中性。"""
        import re as _re
        upper = line.upper()
        if _re.search(r"\b(?:IMAGE|BOOK|COMIC|IMG|PDF)-", upper):
            return "image"
        if _re.search(r"\b(?:VIDEO|MPV|PBF|NFO|JAVDB|JAVBUS|TMDB|TVMAZE|ANILIST)-", upper):
            return "video"
        if _re.search(r"\b(?:GAME|LAUNCH|STEAM|DLSITE|VNDB|FANZA)-", upper):
            return "game"
        return ""

    @app.template_filter("highlight")
    def highlight_filter(text, q=""):
        """日志关键词高亮（TCY 2026-12-05 日志搜索）：先整体转义防注入，再包 <mark>。"""
        from markupsafe import Markup, escape
        if not q:
            return escape(text)
        import re as _re
        esc = str(escape(text))
        pattern = _re.compile(_re.escape(str(escape(q))), _re.IGNORECASE)
        return Markup(pattern.sub(lambda m: "<mark>" + m.group(0) + "</mark>", esc))

    def _oplog_tag(path: str) -> str:
        """路由路径 → 日志 TAG：/api/rating/1 → RATING，/scan/start → SCAN-START。"""
        segs = [seg for seg in path.strip("/").split("/") if seg]
        if segs and segs[0] == "api":
            segs = segs[1:]
        if segs and segs[-1].isdigit():
            segs = segs[:-1]
        return "-".join(segs).upper() or "POST"

    @app.before_request
    def _oplog_request():
        request.environ["_oplog_t0"] = time.time()
        if request.path.startswith("/api/video_progress/"):
            return  # 自动进度保存不是扫描日志，禁止通用 POST 钩子刷屏
        if request.method == "POST" and request.path.startswith(("/api/", "/scan", "/settings")):
            tag = _oplog_tag(request.path)
            form_keys = {k for k in request.form if k not in
                         ("dlsite_cookie", "proxy")}
            oplog.log(tag, "操作 " + (" ".join(sorted(form_keys)) or ""))

    @app.after_request
    def _log_post_result(resp):
        """TVD 同款：POST 结果统一补一行，tag 从路径派生。"""
        try:
            if request.method != "POST" or not request.path.startswith(("/api/", "/scan", "/settings")):
                return resp
            if request.path.startswith("/api/video_progress/"):
                return resp
            tag = "SETTINGS-SAVE" if request.path == "/settings" else _oplog_tag(request.path)
            body = resp.get_json(silent=True) or {}
            ok = body.get("ok")
            if ok is None:
                ok = resp.status_code < 400
            msg = str(body.get("message") or body.get("error") or "").replace("\n", " ")[:150]
            oplog.log(tag, ("✅" if ok else "❌") + f" 结果 status={resp.status_code}"
                      + (f" {msg}" if msg else ""))
        except Exception:
            pass
        return resp

    # ------------------------------------------------ 安全：POST 来源校验（S1+B1 缓解）
    @app.before_request
    def _check_origin():
        # 本机服务只接受本机 Host。否则 DNS rebinding 下攻击页面的 Host/Origin
        # 会同时变成攻击者域名，仅比较 Origin==Host 等于没有校验。
        local_names = {"127.0.0.1", "localhost", "::1"}
        # 只认本机 hostname；端口以当前监听为准，不跟设置里的旧端口绑定，
        # 否则导入另一台机器的备份后会把当前本机页面也拒掉。
        if urlsplit(f"//{request.host}").hostname not in local_names:
            return jsonify({"ok": False, "message": "非本机 Host 请求被拒绝"}), 403
        if request.method != "POST":
            return None
        # B1（2026-12-05）：Sec-Fetch-Site 优先——现代浏览器必带，
        # cross-site 即恶意网页跨站提交，直接拒；无头=非浏览器（curl/脚本）放行。
        sfs = request.headers.get("Sec-Fetch-Site")
        if sfs and sfs.lower() not in ("same-origin", "same-site", "none"):
            return jsonify({"ok": False, "message": "跨站请求被拒绝"}), 403
        origin = request.headers.get("Origin")
        if not origin:
            return None   # 无 Origin 且 Sec-Fetch-Site 同源/缺失：传统提交/非浏览器放行
        parsed_origin = urlsplit(origin)
        if parsed_origin.scheme != "http" or parsed_origin.hostname not in local_names:
            return jsonify({"ok": False, "message": "来源被拒绝"}), 403
        return None

    @app.route("/bg-image")
    def bg_image():
        """背景图：自定义（data 目录 bg.jpg）优先，默认 hero_bg。"""
        custom = settings.get("bg_custom") or ""
        if custom and os.path.isfile(custom):
            return send_file(custom, mimetype="image/jpeg")
        return send_file(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                      "static", "hero_bg.jpg"), mimetype="image/jpeg")

    # ------------------------------------------------ 页面
    @app.route("/")
    def home():
        # 旧封面墙筛选链接全部保留，自动迁移到 /wall，不让书签/分享链接失效。
        if request.query_string:
            return redirect(url_for("index", **request.args))
        games = db.list_games()[:6]
        videos = [v for v in vdb.list(sort="recent")
                  if v.get("thumb_status") == "ok" and os.path.isfile(v.get("thumb_path") or "")][:6]
        images = [image for image in idb.list({"sort": "newest"}, per_page=60)[0]
                  if image.get("thumb_status") == "ok" and os.path.isfile(image.get("thumb_path") or "")][:6]
        return render_template("home.html", games=games, videos=videos, images=images,
                               game_stats=db.stats(), video_stats=vdb.stats(), image_stats=idb.stats(),
                               version=tgl.VERSION, author=tgl.AUTHOR)

    @app.route("/icon/<path:icon_name>")
    def serve_icon(icon_name):
        """Iconify SVG 图标（MG 看板同款体系，TCY 2026-12-01 禁 emoji 规矩）。

        /icon/ph:play-fill → static/icons/ph.json 取 body 拼 1em svg，
        currentColor 继承文字色；内存缓存图标集。
        """
        parts = icon_name.split(":", 1)
        if len(parts) != 2:
            return Response("", status=404)
        prefix, name = parts
        json_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 "static", "icons", f"{prefix}.json")
        if not os.path.isfile(json_path):
            return Response("", status=404)
        from flask import Response
        if not hasattr(app, "_iconify_cache"):
            app._iconify_cache = {}
        cache = app._iconify_cache
        if prefix not in cache:
            with open(json_path, encoding="utf-8") as fh:
                cache[prefix] = json.load(fh)
        data = cache[prefix]
        icon = (data.get("icons", {}).get(name)
                or data.get("aliases", {}).get(name))
        if not icon:
            return Response("", status=404)
        width = data.get("width", 24)
        height = data.get("height", 24)
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" '
               f'viewBox="0 0 {width} {height}" width="1em" height="1em">'
               f'{icon.get("body", "")}</svg>')
        return Response(svg, mimetype="image/svg+xml")

    @app.route("/wall")
    def index():
        """封面墙：搜索 + 多组并行筛选（引擎/作者/标签/评分/体积/年份）。"""
        from collections import Counter

        q = request.args.get("q", "").strip()
        sort_raw = request.args.get("sortfield") or request.args.get("sort") or "date:desc"
        if ":" in sort_raw:
            sort_field, _, sort_dir = sort_raw.partition(":")
        else:
            sort_field = sort_raw
            sort_dir = request.args.get("sortdir", "desc")
        if sort_field not in _SORT_FIELDS or sort_dir not in ("asc", "desc"):
            sort_field, sort_dir = "date", "desc"
        page = max(request.args.get("page", 1, type=int) or 1, 1)
        page_size = int(settings.get("page_size") or 0)
        engines_sel = [e for e in request.args.getlist("engine") if e]
        circles_sel = [c for c in request.args.getlist("circle") if c]
        tags_sel = [t for t in request.args.getlist("tag") if t]
        versions_sel = [v for v in request.args.getlist("version") if v]
        play_status_sel = [p for p in request.args.getlist("play_status") if p]
        # 顶部平台库是独立范围，不属于普通筛选；旧 ?platform= 链接兼容映射一次。
        scope_allowed = {"dlsite", "steam", "fanza", "vndb", "none"}
        library_platforms = [p for p in (settings.get("library_platforms") or [])
                             if p in scope_allowed]
        # 旧 ?platform= 链接只对本次请求生效。GET 必须保持只读，不能因打开
        # 旧书签/空参数而覆盖用户在设置里保存的平台库范围。
        if "platform" in request.args:
            legacy = request.args.get("platform", "").strip()
            if not legacy:
                library_platforms = []
            elif legacy in scope_allowed:
                library_platforms = [legacy]
        if "none" in library_platforms and len(library_platforms) > 1:
            library_platforms = ["none"]
        rating_min = request.args.get("rating", "", type=str).strip()
        dl_rating_min = request.args.get("dl_rating", "", type=str).strip()
        site_rating_min = request.args.get("site_rating", "", type=str).strip()  # V04：统一站点评分筛选（10 分制阈值）
        size_min = request.args.get("size_min", "", type=str).strip()
        size_max = request.args.get("size_max", "", type=str).strip()
        year_from = request.args.get("year_from", "", type=str).strip()
        year_to = request.args.get("year_to", "", type=str).strip()
        date_exact = request.args.get("date_exact", "", type=str).strip()  # TCY 2026-12-04：详情页点日期→同一天精确筛选
        release_year = request.args.get("release_year", "", type=str).strip()  # TCY 2026-12-04 项4：发布日期年份筛选

        library_games = db.list_games(order="id")
        if library_platforms:
            scope_set = set(library_platforms)
            if scope_set == {"none"}:
                all_games = [g for g in library_games if not available_platforms(g)]
            else:
                all_games = [g for g in library_games
                             if scope_set & set(available_platforms(g))]
        else:
            all_games = library_games
        from tgl.core.game_folders import game_folder_tree, filter_game_folder
        from tgl.core.video_collections import unique_roots
        selected_folder = request.args.get("folder", "").strip()
        folder_recursive = request.args.get("recursive", "1") != "0"
        game_roots = unique_roots((settings.get("scan_roots") or []) or
                                  ([settings.get("scan_root")] if settings.get("scan_root") else []))
        game_folders = game_folder_tree(all_games, game_roots)
        if selected_folder:
            all_games = filter_game_folder(all_games, game_roots, selected_folder, folder_recursive)
        game_nav_filters = {key: request.args.getlist(key) for key in request.args}
        scope_stats = {"total": len(all_games),
                       "total_bytes": sum(g.get("size_bytes") or 0 for g in all_games),
                       "rated": sum(bool(g.get("rating")) for g in all_games)}
        scope_label = ("总库" if not library_platforms else
                       " + ".join("未识别" if p == "none" else PLATFORM_LABELS[p]
                                   for p in library_platforms))
        if selected_folder:
            scope_label += " / " + (selected_folder.split(":", 1)[-1] or "扫描根")
        release_years_all = sorted({_release_date_of(g)[:4] for g in all_games if _release_date_of(g)}, reverse=True)

        # ── 筛选器候选项（基于全量库）──
        engines_all = sorted(Counter(g["engine"] for g in all_games).items(),
                             key=lambda kv: -kv[1])
        circles_all = Counter(_circle_of(g) for g in all_games if _circle_of(g))
        # 版本候选：数值感知排序（1.0 < 1.02 < 1.1 < 2.0，非字典序）
        def _vkey(v):
            try:
                return tuple(int(x) for x in v.split("."))
            except ValueError:
                return (0,)
        versions_all = sorted({g["version"] for g in all_games if g.get("version")},
                              key=_vkey)
        play_status_all = Counter(g["play_status"] for g in all_games
                                  if g.get("play_status"))
        tags_all = Counter(t for g in all_games for t in g["tags"])
        years_all = sorted({g["date"][:4] for g in all_games if g.get("date")})
        size_max_gb = int((max((g["size_bytes"] for g in all_games), default=0)
                           / 1073741824) + 1)

        # ── 逐组过滤（组间 AND，组内 OR）──
        games = all_games
        if q:
            tokens = q.lower().split()
            def _text(g):
                return json.dumps([g["folder_name"], g["title"], g["title_manual"],
                                   str(g["codes"]), g["notes"], _circle_of(g),
                                   g["engine"]], ensure_ascii=False).lower()
            games = [g for g in games if all(t in _text(g) for t in tokens)]
        if engines_sel:
            games = [g for g in games if g["engine"] in engines_sel]
        if circles_sel:
            sel = {c.lower() for c in circles_sel}
            games = [g for g in games if _circle_of(g).lower() in sel]
        if tags_sel:
            sel = {t.lower() for t in tags_sel}
            games = [g for g in games if sel & {t.lower() for t in g["tags"]}]
        if versions_sel:
            games = [g for g in games if g.get("version") in versions_sel]
        if play_status_sel:
            games = [g for g in games if g.get("play_status") in play_status_sel]
        if rating_min:
            try:
                games = [g for g in games if g["rating"] >= int(rating_min)]
            except ValueError:
                pass
        if dl_rating_min:
            try:
                _thr = float(dl_rating_min) * 2  # 兼容旧参数：dl_rating 5 星制阈值×2 折 10 分制
                games = [g for g in games if _site_rating_norm(g) >= _thr]
            except (ValueError, TypeError):
                pass
        if site_rating_min:
            try:
                _thr = float(site_rating_min)
                games = [g for g in games if _site_rating_norm(g) >= _thr]
            except (ValueError, TypeError):
                pass
        if size_min:
            try:
                games = [g for g in games
                         if g["size_bytes"] >= float(size_min) * 1073741824]
            except ValueError:
                pass
        if size_max:
            try:
                games = [g for g in games
                         if g["size_bytes"] <= float(size_max) * 1073741824]
            except ValueError:
                pass
        # 年份滑块默认停在最小/最大年份=未启用；无日期游戏不受年份筛选影响
        # （旧逻辑把无日期游戏当 9999 年，被 year_to 默认值整体排除——TCY 实测 5 星游戏消失根因）
        _ymin = years_all[0] if years_all else None
        _ymax = years_all[-1] if years_all else None
        if year_from and _ymin and year_from > _ymin:
            games = [g for g in games if (g.get("date") or "") >= year_from]
        if year_to and _ymax and year_to < _ymax:
            games = [g for g in games if (g.get("date") or "0000")[:4] <= year_to]
        # 同一天精确筛选（详情页点下载日期跳转；date_manual 优先于扫描 date）
        if date_exact:
            games = [g for g in games if (g.get("date_manual") or g.get("date") or "") == date_exact]
        # 发布日期年份筛选（TCY 2026-12-04 项4：DLsite 販売日，从 meta 归一化取年份）
        if release_year:
            games = [g for g in games if _release_date_of(g)[:4] == release_year]

        # 滑块默认停在极值=未启用，不计入生效数也不参与过滤
        year_used = bool(year_from and (not years_all or year_from > years_all[0])) \
            or bool(year_to and years_all and year_to < years_all[-1])
        size_used = bool(size_min or size_max)
        active_count = sum(bool(x) for x in (engines_sel, circles_sel, tags_sel,
                                             versions_sel, play_status_sel,
                                             rating_min, year_used, size_used, date_exact, release_year))

        # ── 排序（#2：字段字典 + 点击切向）──
        _lbl, _ic, key_fn, _defdir = _SORT_FIELDS[sort_field]
        try:
            games = sorted(games, key=key_fn, reverse=(sort_dir == "desc"))
            # date/release_date 特判：无日期项无论升/降序都稳定沉底（TCY 2026-12-04 项2/项1）
            if sort_field == "date":
                games = [g for g in games if _date_of(g)] + [g for g in games if not _date_of(g)]
            elif sort_field == "release_date":
                games = ([g for g in games if _release_date_of(g)]
                         + [g for g in games if not _release_date_of(g)])
        except TypeError:
            games = sorted(games, key=lambda g: 0)

        # ── 分页（#3：page_size 设置，0=全部展示）──
        total = len(games)
        total_pages = (total + page_size - 1) // page_size if page_size > 0 else 1
        page = min(page, max(total_pages, 1))
        if page_size > 0:
            games = games[(page - 1) * page_size: page * page_size]
        # 官方有新版角标（TCY 2026-12-05：DLsite 最終更新日 > 入库日期）
        for g in games:
            ud = _update_date_of(g)
            g["_ud"] = ud
            g["_platforms"] = available_platforms(g)
            g["has_update"] = bool(ud and _date_of(g) and ud > _date_of(g))
        pager_qs = {k: v for k, v in request.args.to_dict().items() if k != "page"}
        page_info = {"page": page, "total_pages": total_pages, "total": total,
                     "page_size": page_size}
        # 搜索/筛选行为落全局日志（复盘用；纯浏览 GET 不记）
        if q or active_count:
            oplog.log("SEARCH", f"q={q or '无'} 引擎{engines_sel or '[]'} "
                      f"社团{len(circles_sel)}个 标签{len(tags_sel)}个 "
                      f"个人评分>={rating_min or 0} DLsite评分>={dl_rating_min or 0} "
                      f"年份[{year_from or ''}~{year_to or ''}] "
                      f"体积[{size_min or ''}~{size_max or ''}] → {len(games)} 结果")
        versions_count = Counter(g["version"] for g in all_games if g.get("version"))

        # 排序下拉：仅字段（方向由旁边按钮翻转；同项重选浏览器不触发 change 的技术限制）
        sort_options = [{"val": f, "label": lbl, "sel": f == sort_field}
                        for f, (lbl, icn, _kf, dd) in _SORT_FIELDS.items()]
        sort_icon = "caret-up" if sort_dir == "asc" else "caret-down"
        sort_defaults = {f: dd for f, (lbl, icn, _kf, dd) in _SORT_FIELDS.items()}

        return render_template("index.html", games=games, stats=db.stats(),
                               pager_qs=pager_qs,
                               sort_options=sort_options, sort_field=sort_field,
                               sort_dir=sort_dir, sort_icon=sort_icon,
                               sort_defaults=sort_defaults, page_info=page_info,
                               game_folders=game_folders, selected_folder=selected_folder,
                               folder_recursive=folder_recursive, game_nav_filters=game_nav_filters,
                               versions_all=versions_all, versions_sel=versions_sel,
                               versions_count=versions_count,
                               play_status_all=play_status_all.most_common(),
                               play_status_sel=play_status_sel,
                               play_status_meta=_PLAY_STATUS_META,
                               library_platforms=library_platforms,
                               scope_stats=scope_stats, scope_label=scope_label,
                               platform_labels=PLATFORM_LABELS,
                               engines_all=engines_all, circles_all=circles_all.most_common(),
                               tags_all=tags_all.most_common(), years_all=years_all,
                               size_max_gb=size_max_gb, q=q,
                               engines_sel=engines_sel, circles_sel=circles_sel,
                               tags_sel=tags_sel, rating_min=rating_min,
                               size_min=size_min, size_max=size_max,
                               release_year=release_year, release_years_all=release_years_all,
                               year_from=year_from, year_to=year_to,
                               year_used=year_used, size_used=size_used,
                               dl_rating_min=dl_rating_min, site_rating_min=site_rating_min,
                               active_count=active_count,
                               version=tgl.VERSION, author=tgl.AUTHOR,
                               scanning=_scan_runner.running)

    # ------------------------------------------------ 图片库 A（静态图/动图垂直切片）
    image_sort_options = {
        "newest": "拍摄/文件时间（新）", "oldest": "拍摄/文件时间（旧）",
        "rating_desc": "个人评分（高→低）", "rating_asc": "个人评分（低→高，未评分沉底）",
        "resolution_desc": "分辨率（高→低）", "resolution_asc": "分辨率（低→高）",
        "aspect_desc": "画面比例（宽→窄）", "aspect_asc": "画面比例（窄→宽）",
        "size_desc": "文件大小（大→小）", "size_asc": "文件大小（小→大）",
        "name_asc": "文件名 A→Z", "name_desc": "文件名 Z→A",
        "folder_asc": "目录名 A→Z", "indexed_desc": "入库顺序（新）",
    }

    def _image_filters(params):
        result = {key: params.get(key, "").strip() for key in
                  ("q", "format", "orientation", "aspect", "resolution", "year", "rating", "favorite", "tag", "sort", "folder", "recursive", "collection")}
        for key in ("tags", "tags_not"):
            values = params.getlist(key) if hasattr(params, "getlist") else [params.get(key, "")]
            result[key] = [value.strip() for value in ",".join(values).split(",") if value.strip()][:20]
            from tgl.core.image_organization import clean_tags
            try:
                result[key] = clean_tags(result[key], limit=20)
            except ValueError:
                result[key] = []
        result["tag_mode"] = "or" if params.get("tag_mode") == "or" else ""
        result["tag_namespace"] = params.get("tag_namespace", "").strip()[:40]
        if not re.fullmatch(r"[^\s:：]{1,40}", result["tag_namespace"]):
            result["tag_namespace"] = ""
        if result["format"].lower() not in {"", "jpg", "jpeg", "png", "webp", "gif"}:
            result["format"] = ""
        else:
            result["format"] = result["format"].lower()
        if result["orientation"] not in {"", "landscape", "portrait", "square", "unknown"}:
            result["orientation"] = ""
        if result["aspect"] not in {"", "16-9", "4-3", "3-2", "1-1", "9-16", "3-4", "2-3", "panorama", "long"}:
            result["aspect"] = ""
        if result["resolution"] not in {"", "lt1", "1-2", "2-4", "4-9", "9-16", "gte16", "unknown"}:
            result["resolution"] = ""
        if result["year"] and not re.fullmatch(r"\d{4}", result["year"]):
            result["year"] = ""
        if result["rating"]:
            try:
                value = int(result["rating"])
                result["rating"] = str(value) if 1 <= value <= 5 else ""
            except ValueError:
                result["rating"] = ""
        result["favorite"] = "1" if result["favorite"] == "1" else ""
        if result["collection"] and not result["collection"].isdigit():
            result["collection"] = "0"
        result["recursive"] = "0" if result["recursive"] == "0" else ""
        if result["sort"] not in image_sort_options:
            result["sort"] = ""
        return result

    def _image_query(filters, page):
        values = {key: value for key, value in filters.items() if value and not (key == "tag_mode" and value == "and")}
        if page > 1:
            values["page"] = page
        return urlencode(values, doseq=True)

    @app.context_processor
    def _image_organization_context():
        if request.endpoint not in {"images_page", "books_page"}:
            return {}
        target = "books" if request.endpoint == "books_page" else "images"
        return {"image_collections": iorg.list_collections(target),
                "image_reading_lists": iorg.list_collections("books", "reading"),
                "image_smart_folders": iorg.smart_folders(target)}

    @app.route("/api/image_collections", methods=["POST"])
    def api_image_collection_create():
        data = request.get_json(silent=True) or {}
        try:
            collection_id = iorg.create_collection(data.get("name"), data.get("target", "images"), data.get("kind", "collection"))
            oplog.log("IMAGE-COLLECTION", f"创建 #{collection_id} {data.get('target')} {data.get('kind')}")
            return jsonify({"ok": True, "id": collection_id, "message": "已创建虚拟组织，不移动原文件"})
        except (ValueError, TypeError) as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400

    @app.route("/api/image_collections/<int:collection_id>", methods=["PATCH", "DELETE"])
    def api_image_collection_update(collection_id):
        try:
            if request.method == "DELETE":
                removed = iorg.delete_collection(collection_id)
                oplog.log("IMAGE-COLLECTION", f"删除虚拟组织 #{collection_id}，未删除媒体")
                return jsonify({"ok": True, "message": f"已删除{removed['name']}；原媒体及个人资料保留"})
            current = iorg.rename_collection(collection_id, (request.get_json(silent=True) or {}).get("name"))
            oplog.log("IMAGE-COLLECTION", f"重命名 #{collection_id}")
            return jsonify({"ok": True, "collection": current})
        except (ValueError, TypeError) as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400

    @app.route("/api/image_collections/<int:collection_id>/items", methods=["POST", "DELETE"])
    def api_image_collection_items(collection_id):
        data = request.get_json(silent=True) or {}
        target = data.get("target", "images")
        try:
            if request.method == "DELETE":
                removed = iorg.remove_item(collection_id, target, data.get("item_id"))
                result = {"ok": True, "removed": removed, "message": "已从虚拟组织移除，未删除媒体"}
            else:
                result = {"ok": True, **iorg.add_items(collection_id, target, data.get("item_ids") or []), "message": "已加入虚拟组织"}
            oplog.log("IMAGE-COLLECTION-ITEM", f"#{collection_id} {request.method} {target} {len(data.get('item_ids') or [data.get('item_id')])} 项")
            return jsonify(result)
        except (ValueError, TypeError) as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400

    @app.route("/api/image_collections/<int:collection_id>/reorder", methods=["POST"])
    def api_image_collection_reorder(collection_id):
        data = request.get_json(silent=True) or {}
        try:
            moved = iorg.reorder(collection_id, data.get("target", "books"), int(data.get("item_id")), data.get("direction"))
            oplog.log("IMAGE-READING-ORDER", f"#{collection_id} 书籍 {data.get('item_id')} {data.get('direction')}")
            return jsonify({"ok": True, "moved": moved, "message": "阅读顺序已保存" if moved else "已在列表边界"})
        except (ValueError, TypeError) as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400

    @app.route("/api/image_smart_folders", methods=["POST"])
    def api_image_smart_folder_create():
        data = request.get_json(silent=True) or {}
        try:
            folder_id = iorg.create_smart_folder(data.get("name"), data.get("target", "images"), data.get("filters") or {})
            oplog.log("IMAGE-SMART-FOLDER", f"保存 #{folder_id} 当前筛选")
            return jsonify({"ok": True, "id": folder_id, "message": "已保存当前筛选；规则匹配，不复制图片"})
        except (ValueError, TypeError) as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400

    @app.route("/api/image_smart_folders/<int:folder_id>", methods=["DELETE"])
    def api_image_smart_folder_delete(folder_id):
        removed = iorg.delete_smart_folder(folder_id)
        if not removed:
            return jsonify({"ok": False, "message": "智能筛选不存在"}), 404
        oplog.log("IMAGE-SMART-FOLDER", f"删除 #{folder_id}")
        return jsonify({"ok": True, "message": "已删除智能筛选，不影响媒体与标签"})

    @app.route("/api/image_batch", methods=["POST"])
    def api_image_batch():
        from werkzeug.datastructures import MultiDict
        data = request.get_json(silent=True) or {}
        try:
            ids = data.get("image_ids") or []
            if data.get("scope") == "filtered":
                filters = _image_filters(MultiDict(data.get("filters") or {}))
                ids, total = _image_list(filters, 1, 5000)
                if total > 5000:
                    raise ValueError(f"当前筛选共 {total} 张，超过 5000 张安全上限，请缩小范围")
                ids = [image["id"] for image in ids]
            operation = data.get("operation")
            value = data.get("value")
            if operation in {"favorite_on", "favorite_off"}:
                value = operation == "favorite_on"
                operation = "favorite"
            result = iorg.batch(ids, operation, value, data.get("request_id"))
            oplog.log("IMAGE-BATCH", f"{operation} 成功 {result['succeeded']} 失败 {result['failed']} 批 {result['batch_id']}")
            return jsonify({"ok": True, **result, "message": f"成功 {result['succeeded']} 项，失败 {result['failed']} 项"})
        except (ValueError, TypeError) as exc:
            oplog.log("IMAGE-BATCH", f"请求拒绝 {data.get('operation')} {exc}")
            return jsonify({"ok": False, "message": str(exc)}), 400

    @app.route("/api/image_batch/<batch_id>/undo", methods=["POST"])
    def api_image_batch_undo(batch_id):
        try:
            result = iorg.undo(batch_id)
            oplog.log("IMAGE-BATCH-UNDO", f"{batch_id} 还原 {result['undone']} 跳过 {result['skipped']}")
            return jsonify({"ok": True, **result, "message": f"已还原 {result['undone']} 个字段；后续有修改的 {result['skipped']} 项已跳过"})
        except (ValueError, TypeError) as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400

    def _image_slide_queue(filters):
        items, total = _image_list(filters, 1, 5000)
        slides = [{"id": image["id"], "title": image["title"], "url": url_for("image_file", image_id=image["id"]), "detail": url_for("image_page", image_id=image["id"])} for image in items]
        return slides, total

    @app.route("/image_slideshow")
    def image_slideshow():
        filters = _image_filters(request.args)
        slides, total = _image_slide_queue(filters)
        return render_template("image_slideshow.html", slides=slides, total=total, back=_image_query(filters, 1),
                               version=tgl.VERSION, author=tgl.AUTHOR)

    @app.route("/books")
    def books_page():
        filters = {key: request.args.get(key, "").strip() for key in ("q", "reading", "rating", "favorite", "sort", "kind", "collection", "reading_list")}
        for key in ("tags", "tags_not"):
            filters[key] = [value.strip() for value in ",".join(request.args.getlist(key)).split(",") if value.strip()][:20]
            from tgl.core.image_organization import clean_tags
            try:
                filters[key] = clean_tags(filters[key], limit=20)
            except ValueError:
                filters[key] = []
        filters["tag_mode"] = "or" if request.args.get("tag_mode") == "or" else ""
        if filters["reading"] not in {"", "unread", "reading", "completed", "error"}:
            filters["reading"] = ""
        if filters["sort"] not in {"", "name", "rating", "pages"}:
            filters["sort"] = ""
        if filters["rating"]:
            try:
                filters["rating"] = str(int(filters["rating"])) if 1 <= int(filters["rating"]) <= 5 else ""
            except ValueError:
                filters["rating"] = ""
        filters["favorite"] = "1" if filters["favorite"] == "1" else ""
        for key in ("collection", "reading_list"):
            if filters[key] and not filters[key].isdigit():
                filters[key] = "0"
        if filters["kind"] not in {"", "comic", "folder", "cbz", "cbr", "pdf"}:
            filters["kind"] = ""
        try:
            page = max(1, int(request.args.get("page", 1)))
        except ValueError:
            page = 1
        per_page = max(12, min(500, int(settings.get("image_page_size") or 60)))
        items, total = bdb.list(filters, page=page, per_page=per_page)
        pages = max(1, (total + per_page - 1) // per_page)
        if page > pages and total:
            return redirect(url_for("books_page", **filters, page=pages))
        pager_qs = {key: value for key, value in filters.items() if value}
        page_info = {"page": page, "total_pages": pages, "total": total, "page_size": per_page}
        try:
            reading_collection = iorg.collection(filters["reading_list"]) if filters["reading_list"] else None
            if reading_collection and (reading_collection["target"] != "books" or reading_collection["kind"] != "reading"):
                reading_collection = None
        except ValueError:
            reading_collection = None
        return render_template("books.html", items=items, total=total, filters=filters,
                               page=page, pages=pages, pager_qs=pager_qs, page_info=page_info,
                               reading_collection=reading_collection,
                               version=tgl.VERSION, author=tgl.AUTHOR)

    def _book_source(book, page):
        if not book or book["status"] != "active" or book["kind"] not in {"folder", "cbz"} or isinstance(page, bool):
            return ""
        if not isinstance(page, int) or not 1 <= page <= book["page_count"]:
            return ""
        path = os.path.realpath(book["pages"][page - 1] if book["kind"] == "folder" else book["path"])
        if not os.path.isfile(path) or os.path.splitext(path)[1].lower() not in ({".cbz"} if book["kind"] == "cbz" else {".jpg", ".jpeg", ".png", ".webp", ".gif"}):
            return ""
        if book["kind"] == "cbz":
            try:
                stat = os.stat(path)
                if int(stat.st_size) != int(book["size_bytes"]) or float(stat.st_mtime) != float(book["file_mtime"]):
                    return ""
            except OSError:
                return ""
        try:
            inside_book = book["kind"] == "cbz" or os.path.commonpath([os.path.realpath(book["path"]), path]) == os.path.realpath(book["path"])
        except ValueError:
            return ""
        return path if inside_book and any(pathguard.path_within(path, root) for root in settings.get("image_scan_roots") or []) else ""

    @app.route("/book/<int:book_id>")
    def book_reader(book_id):
        book = bdb.get(book_id)
        if not book or book["status"] not in {"active", "error"}:
            return redirect(url_for("books_page"))
        if book["kind"] == "pdf":
            try:
                reading_list = max(0, int(request.args.get("reading_list", 0)))
            except ValueError:
                reading_list = 0
            siblings = bdb.list({"reading_list": reading_list}) if reading_list else []
            index = next((i for i, item in enumerate(siblings) if item["id"] == book_id), -1)
            next_book = siblings[index + 1] if 0 <= index < len(siblings) - 1 else None
            return render_template("pdf_reader.html", book=book, reading_list=reading_list, next_book=next_book,
                                   version=tgl.VERSION, author=tgl.AUTHOR)
        try:
            start_page = int(request.args.get("page", book["current_page"] + 1))
        except ValueError:
            start_page = book["current_page"] + 1
        start_page = max(1, min(book["page_count"], start_page))
        try:
            reading_list = max(0, int(request.args.get("reading_list", 0)))
        except ValueError:
            reading_list = 0
        siblings = bdb.list({"reading_list": reading_list}) if reading_list else sorted(bdb.list({"q": ""}), key=lambda item: natural_key(item["title"]))
        if not reading_list:
            siblings = [item for item in siblings if item["parent_path"] == book["parent_path"]]
        index = next((i for i, item in enumerate(siblings) if item["id"] == book_id), -1)
        previous_book = siblings[index - 1] if index > 0 else None
        next_book = siblings[index + 1] if index >= 0 and index + 1 < len(siblings) else None
        return render_template("book_reader.html", book=book, start_page=start_page,
                               page_names=[os.path.basename(path) for path in book["pages"]],
                               previous_book=previous_book, next_book=next_book, reading_list=reading_list,
                               version=tgl.VERSION, author=tgl.AUTHOR)

    @app.route("/book/<int:book_id>/page/<int:page>")
    def book_page_file(book_id, page):
        import mimetypes
        book = bdb.get(book_id)
        path = _book_source(book, page)
        if not path:
            return Response("页图不存在、越界或已不可读", status=404)
        if book["kind"] == "cbz":
            from tgl.core.comic_archive import read_cbz_page
            try:
                data, mime = read_cbz_page(path, book["pages"][page - 1])
            except (OSError, ValueError) as exc:
                return Response(f"CBZ 页读取失败：{exc}", status=422)
            return Response(data, mimetype=mime)
        return send_file(path, mimetype=mimetypes.guess_type(path)[0] or "application/octet-stream")

    @app.route("/book_cover/<int:book_id>")
    def book_cover(book_id):
        book = bdb.get(book_id)
        if not book or book["status"] not in {"active", "error"}:
            return Response(placeholder_svg("书籍不存在"), mimetype="image/svg+xml", status=404)
        path = os.path.realpath(book.get("cover_path") or "")
        if book["cover_status"] == "ok" and pathguard.path_within(path, book_cover_runner.root) and os.path.isfile(path):
            bdb.touch_cover(book_id)
            return send_file(path, mimetype="image/jpeg")
        if book["kind"] == "pdf":
            return Response(placeholder_svg("PDF 封面待打开生成"), mimetype="image/svg+xml", status=202)
        if book["cover_status"] == "error" and not request.args.get("force"):
            return Response(placeholder_svg("封面生成失败，请检查首页图片"), mimetype="image/svg+xml", status=422)
        if _book_source(book, 1):
            if request.args.get("force"):
                oplog.log("BOOK-COVER", f"#{book_id} 显式重试封面")
            book_cover_runner.ensure(book_id)
        return Response(placeholder_svg("封面生成中"), mimetype="image/svg+xml", status=202)

    @app.route("/api/book_progress/<int:book_id>", methods=["POST"])
    def book_progress(book_id):
        data = request.get_json(silent=True) or {}
        book = bdb.get(book_id)
        if book and book["kind"] == "pdf" and "source" in data and not _pdf_source(book, data.get("source")):
            return jsonify({"ok": False, "message": "PDF 来源签名已过期；旧页面未覆盖新文件进度"}), 409
        try:
            book = bdb.set_progress(book_id, page=data.get("page"), completed=data.get("completed"), settings=data.get("settings") or {})
            return jsonify({"ok": True, "book": book, "message": "阅读进度已保存"})
        except (ValueError, TypeError) as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400

    @app.route("/api/book_personal/<int:book_id>", methods=["POST"])
    def book_personal(book_id):
        data = request.get_json(silent=True) or {}
        field = data.get("field")
        try:
            payload = {field: data.get("value")} if field in {"title_manual", "rating", "favorite", "notes", "tags_manual"} else data
            if field and field not in {"title_manual", "rating", "favorite", "notes", "tags_manual"}:
                raise ValueError("不支持的书籍字段")
            book = bdb.set_personal(book_id, payload)
            oplog.log("BOOK-PERSONAL", f"#{book_id} 更新 {field or '个人资料'}")
            return jsonify({"ok": True, "book": book, "message": "书籍资料已保存"})
        except (ValueError, TypeError) as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400

    def _comic_rule_options():
        return {"detection_mode": settings.get("comic_detection_mode") or "auto",
                "comic_roots": settings.get("comic_scan_roots") or [],
                "include_paths": settings.get("comic_include_paths") or [],
                "exclude_paths": settings.get("comic_exclude_paths") or []}

    def _normalized_comic_paths(values):
        if not isinstance(values, list):
            raise ValueError("漫画目录规则必须是逐行路径列表")
        roots = [os.path.realpath(root) for root in settings.get("image_scan_roots") or [] if root]
        normalized = []
        for value in values:
            if not isinstance(value, str) or not value.strip():
                continue
            path = os.path.realpath(value.strip())
            if not any(pathguard.path_within(path, root) for root in roots):
                raise ValueError(f"漫画根或人工目录必须位于图片扫描根内：{path}")
            normalized.append(path)
        return list(dict.fromkeys(normalized))

    @app.route("/api/book_folder_exclude/<int:book_id>", methods=["POST"])
    def book_folder_exclude(book_id):
        book = bdb.get(book_id)
        if not book or book["kind"] != "folder" or book["status"] != "active":
            return jsonify({"ok": False, "message": "仅当前文件夹漫画可执行此操作"}), 400
        path = os.path.realpath(book["path"])
        if not any(pathguard.path_within(path, root) for root in settings.get("image_scan_roots") or []):
            return jsonify({"ok": False, "message": "目录不在当前图片扫描根内"}), 409
        with comic_rule_lock:
            previous = {key: list(settings.get(key) or []) for key in ("comic_include_paths", "comic_exclude_paths")}
            included = [p for p in previous["comic_include_paths"] if os.path.normcase(os.path.realpath(p)) != os.path.normcase(path)]
            excluded = [p for p in previous["comic_exclude_paths"] if os.path.normcase(os.path.realpath(p)) != os.path.normcase(path)]
            excluded.append(path)
            try:
                settings.update(comic_include_paths=_normalized_comic_paths(included),
                                comic_exclude_paths=_normalized_comic_paths(excluded))
                images = [dict(row) for row in idb.conn.fetchall("SELECT path,file_mtime,size_bytes FROM images WHERE status='active'")]
                roots = list(dict.fromkeys(os.path.realpath(root) for root in settings.get("image_scan_roots") or [] if root))
                result = bdb.rebuild(images, roots, protected_roots=roots, **_comic_rule_options())
            except Exception:
                settings.update(**previous)
                raise
        oplog.log("COMIC-FOLDER-EXCLUDE", f"#{book_id} 排除文件夹目录 {path}")
        return jsonify({"ok": True, "book": bdb.get(book_id), "result": result,
                        "message": "已标为非漫画并移出书架；单图与原文件未删除。可在图片设置移除该排除路径后重扫恢复。"})

    def _pdf_source(book, source=None):
        if not book or book["kind"] != "pdf" or book["status"] not in {"active", "error"}:
            return ""
        if source is not None:
            try:
                bdb.assert_pdf_source(book, source)
            except (ValueError, TypeError):
                return ""
        path = os.path.realpath(book["path"])
        try:
            stat = os.stat(path)
            if int(stat.st_size) != int(book["size_bytes"]) or float(stat.st_mtime) != float(book["file_mtime"]):
                return ""
        except OSError:
            return ""
        if not os.path.isfile(path) or os.path.splitext(path)[1].lower() != ".pdf":
            return ""
        return path if any(pathguard.path_within(path, root) for root in settings.get("image_scan_roots") or []) else ""

    @app.route("/pdf/<int:book_id>/file")
    def pdf_file(book_id):
        signature = {"size_bytes": request.args.get("size", -1), "file_mtime": request.args.get("mtime", -1)}
        path = _pdf_source(bdb.get(book_id), signature)
        if not path:
            return Response("PDF 不存在、已变化或不在扫描根内，请重新扫描", status=404)
        return send_file(path, mimetype="application/pdf", conditional=True, max_age=0)

    @app.route("/api/pdf_metadata/<int:book_id>", methods=["POST"])
    def pdf_metadata(book_id):
        data = request.get_json(silent=True) or {}
        if not _pdf_source(bdb.get(book_id), data.get("source")):
            return jsonify({"ok": False, "message": "PDF 已变化、来源签名过期或越界，请刷新重扫"}), 409
        page_count = data.get("page_count")
        if isinstance(page_count, bool) or not isinstance(page_count, int):
            return jsonify({"ok": False, "message": "页数必须是整数"}), 400
        try:
            book = bdb.update_pdf_metadata(book_id, page_count, data.get("source"))
            return jsonify({"ok": True, "book": book})
        except (ValueError, TypeError) as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400

    @app.route("/api/pdf_cover/<int:book_id>", methods=["POST"])
    def pdf_cover(book_id):
        data = request.get_json(silent=True) or {}
        book = bdb.get(book_id)
        if not _pdf_source(book, data.get("source")):
            return jsonify({"ok": False, "message": "PDF 已变化、来源签名过期或越界，请刷新重扫"}), 409
        import base64
        import io
        from PIL import Image, ImageOps
        encoded = str(data.get("jpeg") or "")
        if encoded.startswith("data:"):
            encoded = encoded.split(",", 1)[-1]
        try:
            blob = base64.b64decode(encoded, validate=True)
        except ValueError:
            return jsonify({"ok": False, "message": "封面不是有效 Base64"}), 400
        if not blob or len(blob) > 2 * 1024 * 1024:
            return jsonify({"ok": False, "message": "封面 JPEG 必须小于 2MiB"}), 400
        try:
            with Image.open(io.BytesIO(blob)) as source:
                if source.format != "JPEG":
                    raise ValueError("仅接受 PDF.js 生成的 JPEG")
                if source.width * source.height > 8_000_000:
                    raise ValueError("封面像素过大")
                source.verify()
            with Image.open(io.BytesIO(blob)) as source:
                image = ImageOps.exif_transpose(source)
                image.thumbnail((600, 850), Image.Resampling.LANCZOS)
                if image.mode != "RGB":
                    image = image.convert("RGB")
                digest = hashlib.sha256(f"{book['path']}|{book['size_bytes']}|{book['file_mtime']}".encode()).hexdigest()[:20]
                output = os.path.join(book_cover_runner.root, f"book_{book_id}_{digest}.jpg")
                temp = output + ".tmp"
                image.save(temp, format="JPEG", quality=84, optimize=True)
            os.replace(temp, output)
            bdb.set_pdf_cover(book_id, output, data.get("source"))
            bdb.touch_cover(book_id)
            return jsonify({"ok": True, "cover_status": "ok"})
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
            return jsonify({"ok": False, "message": f"封面校验失败：{exc}"}), 400

    @app.route("/api/pdf_error/<int:book_id>", methods=["POST"])
    def pdf_error(book_id):
        data = request.get_json(silent=True) or {}
        if not _pdf_source(bdb.get(book_id), data.get("source")):
            return jsonify({"ok": False, "message": "PDF 已变化、来源签名过期或越界"}), 409
        message = str(data.get("message") or "PDF 读取失败")[:400]
        book = bdb.set_pdf_error(book_id, message, data.get("source"))
        return jsonify({"ok": True, "book": book})

    @app.route("/api/pdf_open_external/<int:book_id>", methods=["POST"])
    def pdf_open_external(book_id):
        """大文件只交给已安装的 Chrome/Edge，不随工具复制浏览器，也不写媒体目录。"""
        import subprocess
        from tgl.core.browser_html import find_browser
        from tgl.core.media_tools import NO_WINDOW
        data = request.get_json(silent=True) or {}
        path = _pdf_source(bdb.get(book_id), data.get("source"))
        if not path:
            return jsonify({"ok": False, "message": "PDF 已变化、来源签名过期或不在扫描根内"}), 409
        try:
            browser = find_browser()
            subprocess.Popen([browser, path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=NO_WINDOW)
            oplog.log("PDF-EXTERNAL", f"#{book_id} 使用系统 Chrome/Edge 打开")
            return jsonify({"ok": True, "message": "已调用系统 Chrome/Edge；实际打开效果请在浏览器中确认"})
        except (OSError, ValueError) as exc:
            return jsonify({"ok": False, "message": str(exc)}), 500

    @app.route("/api/book_work_cancel/<int:book_id>", methods=["POST"])
    def book_work_cancel(book_id):
        book_cover_runner.cancel(book_id)
        return jsonify({"ok": True, "message": "已取消本书未完成的离屏封面任务"})

    @app.route("/api/book_open_external/<int:book_id>", methods=["POST"])
    def book_open_external(book_id):
        import subprocess
        book = bdb.get(book_id)
        if not book or book["kind"] != "cbr" or book["status"] != "unsupported":
            return jsonify({"ok": False, "message": "仅未验证内置解码的 CBR 支持此操作"}), 400
        path = os.path.realpath(book["path"])
        if not os.path.isfile(path) or not any(pathguard.path_within(path, root) for root in settings.get("image_scan_roots") or []):
            return jsonify({"ok": False, "message": "CBR 不存在或不在扫描根内"}), 400
        try:
            if sys.platform == "win32":
                os.startfile(path)  # noqa: S606 — 用户显式选择库内 CBR
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            oplog.log("BOOK-EXTERNAL", f"#{book_id} 系统外部打开 CBR")
            return jsonify({"ok": True, "message": "已调用系统外部程序打开 CBR"})
        except OSError as exc:
            return jsonify({"ok": False, "message": f"外部打开失败：{exc}"}), 500

    def _image_folder_context(filters):
        from tgl.core.video_collections import folder_tree, unique_roots
        roots = unique_roots(settings.get("image_scan_roots") or [])
        folders = folder_tree([{"path": path} for path in idb.active_paths()], roots)
        selected_folder = filters.get("folder") or ""
        folder_prefix = ""
        if selected_folder:
            selected_node = None
            def find_folder(nodes):
                for node in nodes:
                    if node["key"] == selected_folder:
                        return node
                    found = find_folder(node["children"])
                    if found:
                        return found
                return None
            selected_node = find_folder(folders)
            if selected_node:
                root_index = int(selected_node["key"].split(":", 1)[0])
                folder_prefix = os.path.realpath(os.path.join(roots[root_index], selected_node["path"])).replace("\\", "/").rstrip("/") + "/"
            else:
                folder_prefix = None  # 无效/旧目录 key 安全返回空，不退回整库
        return roots, folders, folder_prefix

    def _image_list(filters, page, per_page):
        _roots, _folders, folder_prefix = _image_folder_context(filters)
        return idb.list(filters, page=page, per_page=per_page,
                        folder_prefix=folder_prefix,
                        recursive=filters.get("recursive") != "0")

    @app.route("/images")
    def images_page():
        filters = _image_filters(request.args)
        roots, folders, _folder_prefix = _image_folder_context(filters)
        try:
            page = max(1, int(request.args.get("page", 1)))
        except ValueError:
            page = 1
        per_page = max(12, min(500, int(settings.get("image_page_size") or 60)))
        items, total = _image_list(filters, page, per_page)
        pages = max(1, (total + per_page - 1) // per_page)
        if page > pages and total:
            return redirect(url_for("images_page", **filters, page=pages))
        pager_qs = {key: value for key, value in filters.items() if value}
        page_info = {"page": page, "total_pages": pages, "total": total, "page_size": per_page}
        return render_template("images.html", items=items, total=total, pages=pages, page=page,
                               filters=filters, facets=idb.facets(), scan=image_scan_runner.status(),
                               roots=roots, folders=folders, pager_qs=pager_qs, page_info=page_info,
                               sort_options=image_sort_options,
                               query_string=_image_query(filters, page),
                               version=tgl.VERSION, author=tgl.AUTHOR)

    @app.route("/image/<int:image_id>")
    def image_page(image_id):
        image = idb.get(image_id)
        if not image or image.get("status") == "deleted":
            return redirect(url_for("images_page"))
        filters = _image_filters(request.args)
        try:
            current_page = max(1, int(request.args.get("page", 1)))
        except ValueError:
            current_page = 1
        per_page = max(12, min(500, int(settings.get("image_page_size") or 60)))
        items, total = _image_list(filters, current_page, per_page)
        pages = max(1, (total + per_page - 1) // per_page)
        ids = [item["id"] for item in items]
        previous_link = next_link = ""
        if image_id in ids:
            index = ids.index(image_id)
            if index:
                previous_link = url_for("image_page", image_id=ids[index - 1], **filters, page=current_page)
            elif current_page > 1:
                previous_items, _ = _image_list(filters, current_page - 1, per_page)
                if previous_items:
                    previous_link = url_for("image_page", image_id=previous_items[-1]["id"], **filters, page=current_page - 1)
            if index + 1 < len(ids):
                next_link = url_for("image_page", image_id=ids[index + 1], **filters, page=current_page)
            elif current_page < pages:
                next_items, _ = _image_list(filters, current_page + 1, per_page)
                if next_items:
                    next_link = url_for("image_page", image_id=next_items[0]["id"], **filters, page=current_page + 1)
        lightbox_items, lightbox_total = _image_slide_queue(filters)
        current_in_queue = image_id in {item["id"] for item in lightbox_items}
        if not current_in_queue:
            # 直达、missing 或超过 5000 张安全边界的当前图仍可看，不伪称它在筛选队列中。
            lightbox_items = [{"id": image["id"], "title": image["title"],
                               "url": url_for("image_file", image_id=image["id"]),
                               "detail": url_for("image_page", image_id=image["id"])}]
        lightbox_queue = {"items": lightbox_items,
                          "total": lightbox_total if current_in_queue else 1,
                          "truncated": current_in_queue and lightbox_total > len(lightbox_items),
                          "current_in_queue": current_in_queue}
        return render_template("image_detail.html", image=image, previous_link=previous_link, next_link=next_link,
                               back=_image_query(filters, current_page), memberships=iorg.memberships("images", image_id),
                               collections=iorg.list_collections("images"), lightbox_queue=lightbox_queue,
                               version=tgl.VERSION, author=tgl.AUTHOR)

    def _image_source(image):
        if not image or image.get("status") == "deleted":
            return ""
        path = os.path.realpath(image["path"])
        if not os.path.isfile(path):
            return ""
        roots = settings.get("image_scan_roots") or []
        return path if any(pathguard.path_within(path, root) for root in roots) else ""

    @app.route("/image/<int:image_id>/file")
    def image_file(image_id):
        import mimetypes
        path = _image_source(idb.get(image_id))
        if not path:
            return Response("图片不存在或不在扫描根内", status=404)
        return send_file(path, mimetype=mimetypes.guess_type(path)[0] or "application/octet-stream")

    @app.route("/image_cover/<int:image_id>")
    def image_cover(image_id):
        image = idb.get(image_id)
        if not image or image.get("status") == "deleted":
            return Response(placeholder_svg("图片不存在或已移除"), mimetype="image/svg+xml", status=404)
        path = os.path.realpath(image.get("thumb_path") or "")
        if image.get("thumb_status") == "ok" and pathguard.path_within(path, image_thumb_runner.root) and os.path.isfile(path):
            idb.touch_thumbnail(image_id)
            return send_file(path, mimetype="image/jpeg")
        if _image_source(image):
            image_thumb_runner.ensure(image_id)
        return Response(placeholder_svg("缩略图生成中"), mimetype="image/svg+xml", status=202)

    @app.route("/image_scan/start", methods=["POST"])
    def image_scan_start():
        try:
            started = image_scan_runner.start(force=bool(request.form.get("force")))
            if not started:
                return jsonify({"ok": False, "message": "图片扫描已在进行"}), 400
            oplog.log("IMAGE-SCAN", "启动图片只读扫描")
            return jsonify({"ok": True, "status": image_scan_runner.status()})
        except ValueError as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400

    @app.route("/image_scan/stop", methods=["POST"])
    def image_scan_stop():
        image_scan_runner.stop()
        return jsonify({"ok": True})

    @app.route("/image_scan/status")
    def image_scan_status():
        return jsonify(image_scan_runner.status())

    @app.route("/api/image_personal/<int:image_id>", methods=["POST"])
    @app.route("/image/<int:image_id>/meta", methods=["POST"])
    def api_image_personal(image_id):
        data = request.get_json(silent=True) or {}
        field = data.get("field")
        value = data.get("value")
        try:
            if field is None:
                image = idb.set_personal(image_id, title_manual=data.get("title", ""),
                                         rating=data.get("rating"), favorite=data.get("favorite"),
                                         notes=data.get("notes", ""), tags_manual=data.get("tags"))
            elif field in {"title_manual", "rating", "favorite", "notes", "tags_manual"}:
                image = idb.set_personal(image_id, **{field: value})
            else:
                raise ValueError("不支持的图片字段")
            oplog.log("IMAGE-PERSONAL", f"#{image_id} 更新 {field}")
            return jsonify({"ok": True, "image": image, "rating": image["rating"],
                            "favorite": image["favorite"], "message": "已保存"})
        except (ValueError, TypeError) as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400

    def _image_delete_roots():
        return list(dict.fromkeys(os.path.realpath(root) for root in settings.get("image_scan_roots") or [] if root))

    @app.route("/api/image_delete/<target>/<int:item_id>", methods=["GET"])
    def api_image_delete_preview(target, item_id):
        from tgl.core.image_trash import delete_preview
        if target not in {"image", "book"}:
            return jsonify({"ok": False, "message": "未知图片项目类型"}), 404
        record = (idb if target == "image" else bdb).get(item_id)
        if not record or record.get("status") == "deleted":
            return jsonify({"ok": False, "message": "图片项目不存在或已移除"}), 404
        preview = delete_preview(target, record, _image_delete_roots(), bdb)
        return jsonify({"ok": True, **preview})

    @app.route("/api/image_delete/<target>/<int:item_id>", methods=["POST"])
    def api_image_delete(target, item_id):
        from tgl.core import image_trash
        if target not in {"image", "book"}:
            return jsonify({"ok": False, "message": "未知图片项目类型"}), 404
        data = request.get_json(silent=True) or {}
        request_id = str(data.get("request_id") or "")[:100]
        previous = image_trash.find_request(request_id)
        if previous and (previous.get("target") != target or int(previous.get("item_id")) != item_id):
            return jsonify({"ok": False, "message": "请求 ID 已用于其他图片项目，请刷新后使用新请求 ID"}), 409
        if previous and previous.get("state") == "deleted":
            return jsonify({"ok": True, "id": previous["id"], "duplicate": True,
                            "message": "该删除请求已完成，未重复移动文件或修改记录"})
        record = (idb if target == "image" else bdb).get(item_id)
        if not record or record.get("status") == "deleted":
            return jsonify({"ok": False, "message": "图片项目不存在或已移除"}), 404
        delete_files = data.get("delete_files") is True
        if target == "image":
            image_thumb_runner.cancel(item_id)
        else:
            book_cover_runner.cancel(item_id)
            if record.get("kind") == "folder":
                for member in image_trash._book_members(record, bdb):
                    image_thumb_runner.cancel(member["id"])
        try:
            preview = image_trash.delete_preview(target, record, _image_delete_roots(), bdb)
            if delete_files and not preview["can_delete_files"]:
                raise ValueError(preview["warning"] or "文件边界不安全，拒绝移动")
            tid = image_trash.move_to_trash(target, record, preview["files"] if delete_files else [],
                                            idb, bdb, request_id=request_id,
                                            extras=preview.get("extra_files") if delete_files else [])
        except ValueError as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400
        oplog.log("IMAGE-DELETE", f"{target} #{item_id} {record.get('title') or ''} 入库回收站 {tid}；连带文件={len(preview['files']) if delete_files else 0}")
        return jsonify({"ok": True, "id": tid,
                        "message": f"已移除「{record.get('title') or item_id}」，{len(preview['files'])} 个文件/目录已移入图片回收站" if delete_files
                        else f"已从图片库移除「{record.get('title') or item_id}」，磁盘文件未动；普通重扫不会自动恢复，可在图片回收站显式恢复"})

    @app.route("/api/image_open_folder/<int:image_id>", methods=["POST"])
    def api_image_open_folder(image_id: int):
        """只打开扫描根内仍存在的图片；系统文件管理器失败时不写源目录。"""
        import subprocess
        path = _image_source(idb.get(image_id))
        if not path:
            return jsonify({"ok": False, "message": "图片不存在、已不可读或不在扫描根内，未打开目录"}), 400
        folder = os.path.dirname(path)
        try:
            if sys.platform == "win32":
                try:
                    subprocess.Popen(f'explorer.exe /select,"{path}"',  # noqa: S606 — 固定 Explorer + 库内文件
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except OSError:
                    os.startfile(folder)  # noqa: S606 — 仅回退所在目录
                    return jsonify({"ok": True, "message": "选中文件调用失败，已回退打开图片所在目录", "path": folder})
            elif sys.platform == "darwin":
                subprocess.Popen(["open", "-R", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                subprocess.Popen(["xdg-open", folder], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            oplog.log("IMAGE-OPEN-FOLDER", f"#{image_id} 打开图片所在目录")
            message = "已调用系统文件管理器打开目录" + ("（Linux 是否选中文件由桌面环境决定）" if not sys.platform.startswith(("win", "darwin")) else "并选中当前图片")
            return jsonify({"ok": True, "message": message, "path": path})
        except OSError as exc:
            return jsonify({"ok": False, "message": f"打开目录失败：{exc}"}), 500

    @app.route("/api/image_wallpaper/<int:image_id>", methods=["POST"])
    def api_image_wallpaper(image_id: int):
        """显式点击才设置；不写原图，GIF/透明图先转工具目录中的静态派生图。"""
        from tgl.core import wallpaper
        image = idb.get(image_id)
        path = _image_source(image)
        if not path:
            return jsonify({"ok": False, "message": "图片不存在、已不可读或不在扫描根内，未设置桌面背景"}), 400
        try:
            prepared = wallpaper.prepare_wallpaper(path, image_id, data_file("wallpaper"))
            wallpaper.apply_wallpaper(prepared)
        except (OSError, ValueError) as exc:
            return jsonify({"ok": False, "message": f"设置桌面背景失败：{exc}"}), 500
        oplog.log("IMAGE-WALLPAPER", f"#{image_id} 设为桌面背景：{image.get('filename') or path}")
        return jsonify({"ok": True, "message": "已设为桌面背景；原图未修改，GIF 使用首帧"})

    @app.route("/api/image_thumb_cache")
    def api_image_thumb_cache():
        return jsonify({"ok": True, **image_thumb_runner.cache_stats()})

    # ------------------------------------------------ 视频库（独立 videos 表，P0 垂直切片）
    @app.route("/library/<library>")
    def switch_library(library: str):
        if library not in ("game", "video", "image"):
            return jsonify({"ok": False, "message": "未知媒体库"}), 400
        settings.update(active_library=library)
        oplog.log("LIBRARY", f"切换媒体库：{library}")
        destinations = {"game": "index", "video": "videos_page", "image": "images_page"}
        return redirect(url_for(destinations[library]))

    def _video_query(params, paginate: bool = False):
        from tgl.core.video_collections import filter_folder, folder_tree, unique_roots
        filters = params.to_dict() if hasattr(params, "to_dict") else dict(params)
        smart_id = int(filters.get("smart") or 0)
        smart = vdb.smart_folder(smart_id) if smart_id else None
        if smart_id and not smart:
            raise ValueError("智能文件夹不存在")
        if smart:
            filters.update(smart["filters"])
        if "library" not in filters and not smart and not filters.get("playlist"):
            # 主页面不再默认混墙：优先进入首个已配置根的分区，否则明确显示未分区。
            # 播放列表/智能文件夹没有 library 时保留其自身跨分区语义。
            configured = next((lib for lib in vdb.libraries() if lib["roots"]), None)
            filters["library"] = str(configured["id"] if configured else 0)
        selected_library_id = None
        selected_library = None
        if "library" in filters and str(filters.get("library") or "") != "":
            raw_library = str(filters.get("library") or "all")
            if raw_library != "all":
                selected_library_id = max(0, int(raw_library))
                selected_library = vdb.library(selected_library_id) if selected_library_id else {"id": 0, "name": "未分区", "roots": [], "default_provider": "", "default_sort": "title"}
                if not selected_library:
                    raise ValueError("视频分区不存在")
        if selected_library and not filters.get("sort") and selected_library["default_sort"] != "title":
            filters["sort"] = selected_library["default_sort"]
        library_roots = selected_library["roots"] if selected_library_id else [root for lib in vdb.libraries() for root in lib["roots"]]
        roots = unique_roots((settings.get("video_scan_roots") or []) + library_roots)
        folder = str(filters.get("folder") or "")
        recursive = str(filters.get("recursive", "1")) != "0"
        playlist_id = int(filters.get("playlist") or 0)
        playlist = vdb.playlist(playlist_id) if playlist_id else None
        if playlist_id and not playlist:
            raise ValueError("播放列表不存在")
        if playlist:
            videos = vdb.playlist_items(playlist_id, filters)
        else:
            videos = vdb.list(q=str(filters.get("q") or "").strip(), codec=str(filters.get("codec") or ""),
                              favorite=str(filters.get("favorite") or "") == "1",
                              watched=str(filters.get("watched") or ""), sort=str(filters.get("sort") or "title"),
                              filters=filters)
            videos = filter_folder(videos, roots, folder, recursive=recursive)
        queue = {key: filters[key] for key in VIDEO_FILTER_KEYS if filters.get(key) not in (None, "")}
        # 页码不属于播放筛选，但属于返回墙的位置；信息页→播放器→墙必须保留。
        if filters.get("page") not in (None, ""):
            queue["page"] = filters["page"]
        queue_videos = videos
        page_info = None
        pager_qs = {}
        if paginate:
            page_size = int(settings.get("page_size") or 0)
            total = len(videos)
            total_pages = (total + page_size - 1) // page_size if page_size > 0 else 1
            page = min(max(int(filters.get("page") or 1), 1), max(total_pages, 1))
            if page_size > 0:
                videos = videos[(page - 1) * page_size: page * page_size]
            page_info = {"page": page, "total_pages": total_pages, "total": total, "page_size": page_size}
            pager_qs = {key: value for key, value in filters.items() if key != "page"}
        return videos, {"filters": filters, "roots": roots, "folder": folder, "recursive": recursive,
                        "playlist": playlist, "smart": smart, "queue_videos": queue_videos,
                        "selected_library": selected_library, "selected_library_id": selected_library_id,
                        "page_info": page_info, "pager_qs": pager_qs,
                        "folders": folder_tree([v for v in vdb.all() if v.get("status") == "active" and (selected_library_id is None or v.get("library_id") == selected_library_id)], roots),
                        "queue_query": "&" + urlencode(queue) if queue else ""}

    def _video_detail_query(video, params):
        # 无显式条件的直达详情保持当前视频所在分区；一旦带来墙页筛选/排序，
        # 信息页、播放器和上下链必须共用同一份完整有序队列。
        values = params.to_dict() if hasattr(params, "to_dict") else dict(params)
        if not any(values.get(key) not in (None, "") for key in VIDEO_FILTER_KEYS):
            values["library"] = str(video.get("library_id") or 0)
        return _video_query(values)

    @app.route("/videos")
    def videos_page():
        try:
            videos, context = _video_query(request.args, paginate=True)
        except (ValueError, TypeError) as e:
            return str(e), 400
        return render_template("videos.html", videos=videos, stats=vdb.stats(), codecs=vdb.codecs(), **context,
                               video_libraries=vdb.libraries(),
                               facets=vdb.metadata_facets(),
                               q=context["filters"].get("q", ""), codec=context["filters"].get("codec", ""),
                               favorite=context["filters"].get("favorite") == "1",
                               watched=context["filters"].get("watched", ""), sort=context["filters"].get("sort", "title"),
                               scanning=_video_scan_runner.running, capabilities=capabilities(),
                               missing_videos=vdb.missing_videos(), missing_count=vdb.missing_count(),
                               playlists=vdb.playlists(), smart_folders=vdb.smart_folders(),
                               preview_volume=int(settings.get("video_preview_volume") or 0), version=tgl.VERSION, author=tgl.AUTHOR,
                               scrape_providers=__import__("tgl.core.video_scrapers", fromlist=["PROVIDERS"]).PROVIDERS)

    @app.route("/api/video_playlists", methods=["POST"])
    def api_video_playlist_create():
        data = request.get_json(silent=True) or {}
        try:
            playlist_id = vdb.create_playlist(data.get("name"), data.get("video_ids") or [])
            oplog.log("VIDEO-PLAYLIST", f"新建播放列表 #{playlist_id}")
            return jsonify({"ok": True, "id": playlist_id, "message": "播放列表已创建"})
        except (ValueError, sqlite3.IntegrityError) as e:
            return jsonify({"ok": False, "message": str(e)}), 400

    @app.route("/api/video_playlists/<int:playlist_id>", methods=["PATCH", "DELETE"])
    def api_video_playlist_update(playlist_id: int):
        if request.method == "DELETE":
            if not vdb.playlist(playlist_id):
                return jsonify({"ok": False, "message": "播放列表不存在"}), 404
            vdb.delete_playlist(playlist_id)
            return jsonify({"ok": True, "message": "播放列表已删除，不影响原视频"})
        data = request.get_json(silent=True) or {}
        try:
            vdb.replace_playlist_items(playlist_id, data.get("video_ids") or [])
            return jsonify({"ok": True, "message": "播放顺序已保存"})
        except (ValueError, TypeError) as e:
            return jsonify({"ok": False, "message": str(e)}), 400

    @app.route("/api/video_playlists/<int:playlist_id>/items", methods=["POST"])
    def api_video_playlist_add(playlist_id: int):
        data = request.get_json(silent=True) or {}
        try:
            video_id = int(data.get("video_id") or 0)
            if not vdb.get(video_id):
                raise ValueError("视频不存在")
            ids = [v["id"] for v in vdb.playlist_items(playlist_id)]
            if video_id in ids:
                raise ValueError("该视频已在播放列表中")
            vdb.replace_playlist_items(playlist_id, ids + [video_id])
            return jsonify({"ok": True, "message": "已加入播放列表"})
        except (ValueError, TypeError) as e:
            return jsonify({"ok": False, "message": str(e)}), 400

    @app.route("/api/video_playlists/<int:playlist_id>/items/<int:video_id>", methods=["DELETE"])
    def api_video_playlist_remove(playlist_id: int, video_id: int):
        if not vdb.playlist(playlist_id):
            return jsonify({"ok": False, "message": "播放列表不存在"}), 404
        vdb.replace_playlist_items(playlist_id, [v["id"] for v in vdb.playlist_items(playlist_id) if v["id"] != video_id])
        return jsonify({"ok": True, "message": "已从播放列表移除，不删除视频"})

    @app.route("/api/video_smart_folders", methods=["POST"])
    def api_video_smart_folder_create():
        data = request.get_json(silent=True) or {}
        try:
            folder_id = vdb.create_smart_folder(data.get("name"), data.get("filters") or {})
            return jsonify({"ok": True, "id": folder_id, "message": "智能文件夹已保存，只保存筛选规则"})
        except (ValueError, sqlite3.IntegrityError) as e:
            return jsonify({"ok": False, "message": str(e)}), 400

    @app.route("/api/video_smart_folders/<int:folder_id>", methods=["DELETE"])
    def api_video_smart_folder_delete(folder_id: int):
        if not vdb.smart_folder(folder_id):
            return jsonify({"ok": False, "message": "智能文件夹不存在"}), 404
        vdb.delete_smart_folder(folder_id)
        return jsonify({"ok": True, "message": "智能文件夹已删除，不影响视频或播放列表"})

    @app.route("/api/video_libraries", methods=["POST"])
    def api_video_library_save():
        from tgl.core.video_scrapers import PROVIDERS
        data = request.get_json(silent=True) or {}
        try:
            if data.get("default_provider") and data.get("default_provider") not in PROVIDERS:
                raise ValueError("默认刮削源无效")
            library_id = vdb.save_library(data, int(data.get("id") or 0))
            oplog.log("VIDEO-LIBRARY", f"保存视频分区 #{library_id} {data.get('name')}")
            return jsonify({"ok": True, "id": library_id, "library": vdb.library(library_id), "message": "分区已保存；不移动原文件"})
        except (ValueError, TypeError, sqlite3.IntegrityError) as e:
            return jsonify({"ok": False, "message": str(e)}), 400

    @app.route("/api/video_libraries/<int:library_id>", methods=["DELETE"])
    def api_video_library_delete(library_id: int):
        try:
            vdb.delete_library(library_id)
            oplog.log("VIDEO-LIBRARY", f"删除分区配置 #{library_id}，视频转为未分区，原文件不动")
            return jsonify({"ok": True, "message": "分区配置已删除，视频转为未分区；原文件未删除"})
        except ValueError as e:
            return jsonify({"ok": False, "message": str(e)}), 400

    @app.route("/api/video_library_assignment", methods=["POST"])
    def api_video_library_assignment():
        data = request.get_json(silent=True) or {}
        try:
            count = vdb.assign_library(data.get("video_ids") or [], max(0, int(data.get("library_id") or 0)))
            oplog.log("VIDEO-LIBRARY", f"移动 {count} 部到分区 #{int(data.get('library_id') or 0)}；不改文件")
            return jsonify({"ok": True, "count": count, "message": f"已移动 {count} 部的库内归属，原文件未移动"})
        except (ValueError, TypeError) as e:
            return jsonify({"ok": False, "message": str(e)}), 400

    @app.route("/video_scan/start", methods=["POST"])
    def video_scan_start():
        raw_library = request.form.get("library", "all")
        try:
            library_id = -1 if raw_library == "all" else int(raw_library)
            if library_id < -1:
                raise ValueError("扫描分区无效")
        except ValueError:
            return jsonify({"ok": False, "message": "扫描分区无效"}), 400
        legacy_roots = list(settings.get("video_scan_roots") or [])
        libraries = vdb.libraries()
        if library_id > 0:
            selected = vdb.library(library_id)
            if not selected:
                return jsonify({"ok": False, "message": "视频分区不存在"}), 404
            roots = selected["roots"]
            library_map = {root: library_id for root in roots}
        elif library_id == 0:
            roots = legacy_roots
            library_map = {root: 0 for root in roots}
        else:
            roots = legacy_roots + [root for lib in libraries for root in lib["roots"]]
            library_map = {root: 0 for root in legacy_roots}
            library_map.update({root: lib["id"] for lib in libraries for root in lib["roots"]})
        if not roots:
            return jsonify({"ok": False, "message": "请先在分区设置中配置扫描根目录"}), 400
        force = bool(request.form.get("force"))
        if not _video_scan_runner.start(force=force, roots=roots, library_map=library_map):
            return jsonify({"ok": False, "message": "视频扫描已在进行"}), 400
        oplog.log("VIDEO-SCAN", f"启动视频扫描（{'全量' if force else '增量'}）")
        return jsonify({"ok": True})

    @app.route("/api/video_missing")
    def api_video_missing():
        items = [{"id": video["id"], "title": video["title"], "path": video["path"],
                  "library_name": video.get("library_name") or "未分区", "thumb_status": video.get("thumb_status"),
                  "poster_status": video.get("poster_status")}
                 for video in vdb.missing_videos()]
        return jsonify({"ok": True, "total": vdb.missing_count(), "items": items})

    @app.route("/video_scan/stop", methods=["POST"])
    def video_scan_stop():
        _video_scan_runner.stop()
        return jsonify({"ok": True})

    @app.route("/video_scan/status")
    def video_scan_status():
        return jsonify(_video_scan_runner.status())

    def _bind_scrape(video_id: int, provider: str, meta: dict, apply_title: bool, download_poster: bool = True) -> dict:
        from tgl.core import imdb_ratings
        from tgl.core.video_scrapers import VideoScraperRegistry
        meta = dict(meta or {})
        # V04 评分融合（TCY 2026-12-11 拍板）：JavBus 主源绑定后用 JavDB 补评分（失败/熔断静默留空）；
        # TMDB 绑定用 IMDb 官方数据集查分，无记录时回退 TMDb 自带评分（来源标注区分）。
        if provider in ("javbus", "auto_jav") and meta.get("rating_value") is None:
            try:
                meta = VideoScraperRegistry.get("auto_jav", settings).rating_completion(meta.get("original_title") or "", meta)
            except (ValueError, TypeError):
                pass
        if provider in ("tmdb_movie", "tmdb_tv") and meta.get("imdb_id"):
            hits = imdb_ratings.lookup_many(data_file("imdb_title.ratings.tsv.gz"), [str(meta["imdb_id"])])
            hit = hits.get(str(meta["imdb_id"]))
            if hit:
                meta.setdefault("rating_value", hit[0])
                meta["rating_scale"] = 10.0
                meta.setdefault("rating_votes", hit[1])
                meta["rating_source"] = "imdb"
            elif meta.get("rating"):
                meta.setdefault("rating_value", meta.get("rating"))
                meta["rating_scale"] = 10.0
                meta.setdefault("rating_votes", 0)
                meta["rating_source"] = "tmdb"
        vdb.save_scrape(video_id, provider, meta, apply_title=apply_title)
        if not download_poster:
            return {"poster_status": "disabled", "poster_message": "按选项未下载海报，保留现有缩略图"}
        status, value, source_url = download_video_poster(video_id, provider, meta.get("poster_url") or "", data_file,
                                                          source_page=meta.get("source_url") or "")
        vdb.set_poster(video_id, status, value, source_url)
        oplog.log("VIDEO-POSTER", f"#{video_id} {provider}/{meta['id']} 海报 {status}：{value if status != 'ok' else source_url}")
        return {"poster_status": status, "poster_message": "海报已下载到工具目录，视频墙将优先使用" if status == "ok" else value}

    @app.route("/api/video_batch_scrape/start", methods=["POST"])
    def api_video_batch_scrape_start():
        data = request.get_json(silent=True) or {}
        try:
            ids = list(dict.fromkeys(int(x) for x in data.get("video_ids") or []))
            started = video_batch_scraper.start(str(data.get("provider") or ""), ids, bool(data.get("apply_title")),
                                                bool(data.get("download_poster", True)))
            if not started:
                return jsonify({"ok": False, "message": "预览队列正在运行"}), 400
            oplog.log("VIDEO-BATCH-SCRAPE", f"开始 {len(ids)} 部预览，不改写资料")
            return jsonify({"ok": True, "status": video_batch_scraper.status()})
        except (ValueError, TypeError) as e:
            return jsonify({"ok": False, "message": str(e)}), 400
        except Exception as e:
            return jsonify({"ok": False, "message": f"批量预览失败：{e}"}), 500

    @app.route("/api/video_batch_scrape/status")
    def api_video_batch_scrape_status():
        return jsonify({"ok": True, **video_batch_scraper.status()})

    @app.route("/api/video_batch_scrape/stop", methods=["POST"])
    def api_video_batch_scrape_stop():
        applying = video_batch_scraper.status()["applying"]
        video_batch_scraper.stop()
        message = "已请求停止应用；当前项完成后保留结果，其余未应用项可重试" if applying else "已停止后续预览；未应用的数据未改变"
        return jsonify({"ok": True, "message": message})

    @app.route("/api/video_batch_scrape/resume", methods=["POST"])
    def api_video_batch_scrape_resume():
        data = request.get_json(silent=True) or {}
        try:
            started = video_batch_scraper.resume(retry_errors=bool(data.get("retry_errors", True)))
            if not started:
                return jsonify({"ok": False, "message": "预览队列正在运行"}), 400
            oplog.log("VIDEO-BATCH-SCRAPE", "人工续跑未完成/失败项；已应用项目不重复请求")
            return jsonify({"ok": True, "status": video_batch_scraper.status(), "message": "已续跑未完成项目"})
        except (ValueError, TypeError) as e:
            return jsonify({"ok": False, "message": str(e)}), 400

    @app.route("/api/video_batch_scrape/history/<batch_id>")
    def api_video_batch_scrape_history(batch_id):
        data = video_batch_scraper.history(batch_id)
        if not data:
            return jsonify({"ok": False, "message": "批次不存在"}), 404
        return jsonify({"ok": True, "batch": data})

    @app.route("/api/video_batch_scrape/select", methods=["POST"])
    def api_video_batch_scrape_select():
        data = request.get_json(silent=True) or {}
        try:
            video_batch_scraper.select(int(data.get("video_id")), int(data.get("index")))
            return jsonify({"ok": True})
        except (ValueError, TypeError) as e:
            return jsonify({"ok": False, "message": str(e)}), 400

    @app.route("/api/video_batch_scrape/apply_start", methods=["POST"])
    def api_video_batch_scrape_apply_start():
        """后台逐项应用，前端轮询 /status 拿进度（TCY 2026-12-11：应用要有进度闭环）。"""
        data = request.get_json(silent=True) or {}
        try:
            ids = list(dict.fromkeys(int(x) for x in data.get("video_ids") or []))
            from tgl.core.video_scrapers import VideoScraperRegistry
            def apply_selected(video_id, provider, candidate, apply_title, download_poster):
                detail = VideoScraperRegistry.details(provider, candidate["id"], settings)
                if not detail.ok:
                    raise ValueError(f"#{video_id} 详情获取失败：{detail.error}")
                _bind_scrape(video_id, provider, detail.meta, apply_title, download_poster=download_poster)
            count = video_batch_scraper.apply_start(ids, apply_selected)
            oplog.log("VIDEO-BATCH-SCRAPE", f"启动后台应用 {count} 部候选")
            return jsonify({"ok": True, "count": count, "message": f"已开始后台应用 {count} 部，进度见下方状态"})
        except (ValueError, TypeError) as e:
            return jsonify({"ok": False, "message": str(e)}), 400

    @app.route("/api/video_batch_scrape/apply", methods=["POST"])
    def api_video_batch_scrape_apply():
        data = request.get_json(silent=True) or {}
        try:
            ids = list(dict.fromkeys(int(x) for x in data.get("video_ids") or []))
            from tgl.core.video_scrapers import VideoScraperRegistry
            def apply_selected(video_id, provider, candidate, apply_title, download_poster):
                detail = VideoScraperRegistry.details(provider, candidate["id"], settings)
                if not detail.ok:
                    raise ValueError(f"#{video_id} 详情获取失败：{detail.error}")
                _bind_scrape(video_id, provider, detail.meta, apply_title, download_poster=download_poster)
            count = video_batch_scraper.apply(ids, apply_selected)
            oplog.log("VIDEO-BATCH-SCRAPE", f"明确应用 {count} 部候选")
            return jsonify({"ok": True, "count": count, "message": f"已应用 {count} 部；未勾选视频未改变"})
        except (ValueError, TypeError) as e:
            return jsonify({"ok": False, "message": str(e)}), 400

    def _video_delete_roots():
        roots = list(settings.get("video_scan_roots") or [])
        for library in vdb.libraries():
            roots.extend(library.get("roots") or [])
        return list(dict.fromkeys(os.path.realpath(root) for root in roots if root))

    @app.route("/api/video_delete/<int:video_id>", methods=["GET"])
    def api_video_delete_candidates(video_id):
        from tgl.core.video_trash import delete_candidates
        video = vdb.get(video_id)
        if not video or video.get("status") == "deleted":
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        try:
            files = delete_candidates(video, _video_delete_roots())
            warning = ""
        except ValueError as exc:
            files, warning = [], str(exc)
        return jsonify({"ok": True, "video": {"id": video_id, "title": video["title"], "path": video["path"]},
                        "files": files, "can_delete_files": not warning, "warning": warning})

    @app.route("/api/video_delete/<int:video_id>", methods=["POST"])
    def api_video_delete(video_id):
        from tgl.core.video_trash import delete_candidates, move_to_trash
        video = vdb.get(video_id)
        if not video or video.get("status") == "deleted":
            return jsonify({"ok": False, "message": "视频不存在或已移除"}), 404
        data = request.get_json(silent=True) or {}
        delete_files = bool(data.get("delete_files"))
        try:
            candidates = delete_candidates(video, _video_delete_roots()) if delete_files else []
            tid = move_to_trash(video, candidates, vdb)
        except ValueError as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400
        oplog.log("VIDEO-DELETE", f"#{video_id} {video['title']} 入库回收站 {tid}；连带文件={len(candidates)}")
        return jsonify({"ok": True, "id": tid,
                        "message": f"已移除「{video['title']}」；{len(candidates)} 个文件已移入回收站" if delete_files
                        else f"已从媒体库移除「{video['title']}」，磁盘文件未动；以后重扫可能再次入库"})

    @app.route("/video/<int:video_id>/info")
    def video_info_page(video_id: int):
        video = vdb.get(video_id)
        if not video or video.get("status") == "deleted":
            return redirect(url_for("videos_page"))
        from tgl.core.video_scrapers import PROVIDERS as VIDEO_SCRAPE_PROVIDERS
        from tgl.core.video_details import media_details, metadata_source_url
        meta = scrape_metadata(video)
        duration = max(0.0, float(video.get("duration_seconds") or 0))
        seconds = max(0.0, min(float(video.get("play_seconds") or 0), duration) if duration else float(video.get("play_seconds") or 0))
        progress = round(seconds / duration * 100, 1) if duration else 0.0
        remaining = max(0.0, duration - seconds)
        watched = video.get("watch_status") == "watched" or (duration > 0 and seconds >= duration * .9)
        try:
            playlist, nav = _video_detail_query(video, request.args)
        except (ValueError, TypeError) as e:
            return str(e), 400
        queue_ids = [item["id"] for item in playlist]
        queue_index = queue_ids.index(video_id) if video_id in queue_ids else -1
        previous_video = playlist[queue_index - 1] if queue_index > 0 else None
        next_video = playlist[queue_index + 1] if 0 <= queue_index < len(playlist) - 1 else None
        scope = nav["selected_library_id"] if "library" in request.args else int(video.get("library_id") or 0)
        similar_pool = [v for v in vdb.all() if scope is None or int(v.get("library_id") or 0) == scope]
        return render_template(
            "video_info.html", v=video, scrape=meta, genres=metadata_genres(meta), people=metadata_people(meta),
            similar=similar_videos(video, similar_pool), queue_query=nav["queue_query"],
            previous_video=previous_video, next_video=next_video,
            playlists=vdb.playlists(), smart_folders=vdb.smart_folders(), video_nav_data=nav,
            progress_percent=progress, remaining_label=f"剩余 {_durationfmt(remaining)}" if duration and not watched else ("已看完" if watched else "时长未知"),
            play_label="重新播放" if watched else ("继续播放" if seconds > 0 else "播放"),
            watch_label="已看完" if watched else ("在看" if seconds > 0 else "未看"),
            play_time_label=f"已观看 {_durationfmt(seconds)} · {video.get('play_count') or 0} 次",
            provider_label=VIDEO_SCRAPE_PROVIDERS.get(video.get("scrape_provider"), "本地 NFO" if video.get("scrape_provider") == "nfo" else "本地扫描"),
            media=media_details(video), source_url=metadata_source_url(meta),
            capabilities=capabilities(), version=tgl.VERSION, author=tgl.AUTHOR)

    @app.route("/video/<int:video_id>")
    def video_page(video_id: int):
        import mimetypes
        video = vdb.get(video_id)
        if not video or video.get("status") == "deleted":
            return redirect(url_for("videos_page"))
        try:
            video["scrape"] = json.loads(video.get("scrape_json") or "{}")
        except ValueError:
            video["scrape"] = {}
        from tgl.core.video_scrapers import PROVIDERS as VIDEO_SCRAPE_PROVIDERS
        try:
            playlist, video_nav_data = _video_detail_query(video, request.args)
        except (ValueError, TypeError) as e:
            return str(e), 400
        return render_template("video_player.html", v=video,
                               bookmarks=vdb.bookmarks(video_id),
                               mime_type=mimetypes.guess_type(video["path"])[0] or "application/octet-stream",
                               preview_volume=int(settings.get("video_preview_volume") or 0),
                               auto_pip=bool(settings.get("video_auto_pip")),
                               playlist=playlist,
                               queue_query=video_nav_data["queue_query"],
                               playlists=vdb.playlists(), shortcuts=validated_bindings(settings.get("media_shortcuts") or {}),
                               seek_seconds=validated_seek_seconds(settings.get("video_seek_seconds")),
                               proxy_needed=browser_may_need_proxy(video), proxy_status=video_proxy_runner.status(video_id),
                               ts_status=video_timestamps_runner.status(video),
                               ts_wait_seconds=video_timestamp_wait(settings.get("video_timestamp_wait_seconds")),
                               default_scrape_provider=(vdb.library(video.get("library_id") or 0) or {}).get("default_provider", ""),
                               smart_folders=vdb.smart_folders(), video_nav_data=video_nav_data,
                               capabilities=capabilities(),
                               scrape_providers=VIDEO_SCRAPE_PROVIDERS,
                               javdb_base_url=settings.get("javdb_base_url") or "https://javdb.com",
                               javbus_base_url="https://www.javbus.com",
                               subtitles=discover_subtitles(video["path"]),
                               nfo_info=discover_nfo(video["path"]),
                               playback_profiles=vdb.playback_profiles(),
                               version=tgl.VERSION, author=tgl.AUTHOR)

    @app.route("/api/video_scrape/<int:video_id>", methods=["POST"])
    def api_video_scrape(video_id):
        from tgl.core.video_scrapers import VideoScraperRegistry
        video = vdb.get(video_id)
        if not video:
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        data = request.get_json(silent=True) or {}
        action = str(data.get("action") or "search")
        provider = str(data.get("provider") or "")
        try:
            if action == "import_html":
                if provider not in {"javdb", "javbus"}:
                    return jsonify({"ok": False, "message": "HTML 导入目前仅用于 JavDB/JavBus"}), 400
                raw = str(data.get("html") or "")
                if not raw or len(raw.encode("utf-8")) > 2 * 1024 * 1024:
                    return jsonify({"ok": False, "message": "HTML 为空或超过 2MB 上限"}), 400
                scraper = VideoScraperRegistry.get(provider, settings)
                if data.get("kind") == "detail":
                    meta = scraper.import_detail_html(str(data.get("id") or ""), raw)
                    poster = _bind_scrape(video_id, provider, meta, bool(data.get("apply_title")),
                                          bool(data.get("download_poster", True)))
                    oplog.log("VIDEO-SCRAPE-HTML", f"#{video_id} 通过浏览器 HTML 绑定 {meta['id']}")
                    return jsonify({"ok": True, "message": "已从粘贴页面绑定资料；" + poster["poster_message"], "scrape": meta, **poster})
                candidates = scraper.parse_search_html(str(data.get("query") or video["title"]), raw).meta["candidates"]
                return jsonify({"ok": True, "provider": provider, "candidates": candidates})
            if action == "search":
                query = " ".join(str(data.get("query") or video["title"]).split())
                result = VideoScraperRegistry.search(provider, query, settings)
                if not result.ok:
                    error = result.error or "刮削搜索失败"
                    response = {"ok": False, "message": error}
                    if provider in {"javdb", "javbus"}:
                        response.update(can_import_html=True,
                                        browser_url=((settings.get("javdb_base_url") or "https://javdb.com").rstrip("/") + "/search?" + urlencode({"q": query, "f": "all"})) if provider == "javdb" else "https://www.javbus.com/search/" + query + "&type=1")
                    return jsonify(response), 502
                candidates = result.meta.get("candidates", [])
                if provider == "javbus" and candidates:
                    detail = VideoScraperRegistry.details(provider, candidates[0]["id"], settings)
                    if not detail.ok:
                        return jsonify({"ok": False, "message": detail.error or "首选详情获取失败", "can_import_html": True,
                                        "browser_url": candidates[0]["source_url"], "candidates": candidates}), 502
                    poster = _bind_scrape(video_id, provider, detail.meta, bool(data.get("apply_title")),
                                          bool(data.get("download_poster", True)))
                    oplog.log("VIDEO-SCRAPE", f"#{video_id} JavBus 自动绑定首选 {detail.meta['id']}")
                    return jsonify({"ok": True, "provider": provider, "query": query, "candidates": candidates,
                                    "auto_applied": True, "scrape": detail.meta,
                                    "message": "已自动绑定首选：" + detail.meta["title"] + "；" + poster["poster_message"], **poster})
                return jsonify({"ok": True, "provider": provider, "query": query,
                                "candidates": candidates, "cached": result.cached,
                                "source_errors": result.meta.get("source_errors") or []})
            if action == "apply":
                result = VideoScraperRegistry.details(provider, str(data.get("id") or ""), settings)
                if not result.ok:
                    return jsonify({"ok": False, "message": result.error or "候选详情获取失败"}), 502
                meta = result.meta
                apply_title = bool(data.get("apply_title"))
                poster = _bind_scrape(video_id, provider, meta, apply_title,
                                      bool(data.get("download_poster", True)))
                oplog.log("VIDEO-SCRAPE", f"#{video_id} 绑定 {provider}/{meta['id']}；改标题={apply_title}")
                return jsonify({"ok": True, "message": "刮削资料已绑定" + ("，标题已更新" if apply_title else "，原标题保留") + "；" + poster["poster_message"],
                                "scrape": meta, "title": vdb.get(video_id)["title"], **poster})
            return jsonify({"ok": False, "message": "未知刮削操作"}), 400
        except (ValueError, TypeError) as e:
            return jsonify({"ok": False, "message": str(e)}), 400
        except Exception as e:
            return jsonify({"ok": False, "message": f"数据源请求失败：{str(e)[:200]}"}), 502

    @app.route("/api/video_scrape/<int:video_id>", methods=["GET"])
    def api_video_scrape_current(video_id):
        video = vdb.get(video_id)
        if not video:
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        try:
            meta = json.loads(video.get("scrape_json") or "{}")
        except ValueError:
            meta = {}
        return jsonify({"ok": True, "provider": video.get("scrape_provider") or "",
                        "id": video.get("scrape_id") or "", "scrape": meta})

    def _import_video_nfo(video, apply_title=False):
        found = discover_nfo(video["path"])
        if not found:
            raise FileNotFoundError("未找到视频同目录的 视频名.nfo / 视频名.扩展名.nfo")
        meta = parse_nfo(found["path"])
        vdb.save_scrape(video["id"], "nfo", meta, apply_title=apply_title)
        return found, meta

    def _export_video_nfo(video):
        try:
            meta = json.loads(video.get("scrape_json") or "{}")
        except ValueError:
            meta = {}
        if not meta.get("title"):
            raise ValueError("请先绑定资料，再导出 NFO")
        meta["series_title"] = video.get("series_title_effective") or ""
        meta["season"] = video.get("season_effective") or ""
        meta["episode"] = video.get("episode_effective") or ""
        folder = data_file("nfo_exports")
        os.makedirs(folder, exist_ok=True)
        import tempfile
        fd, temporary = tempfile.mkstemp(prefix=".video-", suffix=".nfo.tmp", dir=folder)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(build_nfo(meta))
            target = os.path.join(folder, f"video-{video['id']}.nfo")
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return target, f"/api/video_nfo_export/{video['id']}/download"

    @app.route("/api/video_nfo/<int:video_id>", methods=["POST"])
    def api_video_nfo(video_id: int):
        video = vdb.get(video_id)
        if not video:
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        data = request.get_json(silent=True) or {}
        action = str(data.get("action") or "import")
        try:
            if action == "import":
                apply_title = bool(data.get("apply_title"))
                found, meta = _import_video_nfo(video, apply_title)
                oplog.log("VIDEO-NFO", f"#{video_id} 只读导入 {found['name']}；改标题={apply_title}")
                return jsonify({"ok": True, "message": "NFO 已绑定" + ("，标题已更新" if apply_title else "，原标题保留"), "scrape": meta})
            if action == "export":
                target, download_url = _export_video_nfo(video)
                oplog.log("VIDEO-NFO", f"#{video_id} 导出到工具目录 nfo_exports/video-{video_id}.nfo")
                return jsonify({"ok": True, "path": target, "download_url": download_url,
                                "message": "NFO 已写入工具目录 nfo_exports，未修改视频目录"})
            return jsonify({"ok": False, "message": "未知 NFO 操作"}), 400
        except FileNotFoundError as e:
            return jsonify({"ok": False, "message": str(e)}), 404
        except (OSError, ValueError) as e:
            return jsonify({"ok": False, "message": str(e)}), 400

    @app.route("/api/video_series/<int:video_id>", methods=["POST"])
    def api_video_series(video_id: int):
        if not vdb.get(video_id):
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        data = request.get_json(silent=True) or {}
        try:
            vdb.set_series(video_id, str(data.get("series_title") or ""),
                           str(data.get("season") or ""), str(data.get("episode") or ""))
        except ValueError as e:
            return jsonify({"ok": False, "message": str(e)}), 400
        video = vdb.get(video_id)
        oplog.log("VIDEO-SERIES", f"#{video_id} 手写系列/季/集：{video['series_title_effective'] or '未设'} {video['episode_label']}")
        return jsonify({"ok": True, "message": "系列/分集手写覆盖已保存", "series_title": video["series_title_effective"],
                        "season": video["season_effective"], "episode": video["episode_effective"]})

    @app.route("/api/video_nfo_batch", methods=["POST"])
    def api_video_nfo_batch():
        data = request.get_json(silent=True) or {}
        action = str(data.get("action") or "preview")
        operation = str(data.get("operation") or "import")
        if action not in {"preview", "apply"} or operation not in {"import", "export"}:
            return jsonify({"ok": False, "message": "NFO 批量操作无效"}), 400
        raw_ids = data.get("video_ids")
        if not isinstance(raw_ids, list):
            return jsonify({"ok": False, "message": "video_ids 必须是列表"}), 400
        try:
            ids = list(dict.fromkeys(int(value) for value in raw_ids))
        except (ValueError, TypeError):
            return jsonify({"ok": False, "message": "视频 ID 无效"}), 400
        if not ids or len(ids) > 200:
            return jsonify({"ok": False, "message": "请选择 1–200 部视频"}), 400
        apply_title = bool(data.get("apply_title"))
        items = []
        for video_id in ids:
            video = vdb.get(video_id)
            item = {"video_id": video_id, "title": video["title"] if video else f"#{video_id}",
                    "ok": False, "ready": False, "detail": ""}
            if not video or video.get("status") != "active":
                item["detail"] = "视频不存在或已缺失"
                items.append(item)
                continue
            try:
                if action == "preview":
                    if operation == "import":
                        found = discover_nfo(video["path"])
                        if not found:
                            raise ValueError("未找到同名 NFO")
                        meta = parse_nfo(found["path"])
                        item["detail"] = f"{found['name']} → {meta['title']}"
                    else:
                        try:
                            meta = json.loads(video.get("scrape_json") or "{}")
                        except ValueError:
                            meta = {}
                        if not meta.get("title"):
                            raise ValueError("尚未绑定可导出的资料")
                        item["detail"] = f"{video.get('scrape_provider') or '未知来源'} / {meta['title']}"
                    item.update(ok=True, ready=True)
                elif operation == "import":
                    found, meta = _import_video_nfo(video, apply_title)
                    item.update(ok=True, detail=f"已导入 {found['name']} → {meta['title']}",
                                display_title=vdb.get(video_id)["title"])
                else:
                    target, download_url = _export_video_nfo(video)
                    item.update(ok=True, detail="已写入工具目录 nfo_exports",
                                path=target, download_url=download_url)
            except (OSError, ValueError) as e:
                item["detail"] = str(e)
            items.append(item)
        succeeded = sum(bool(item["ok"]) for item in items)
        failed = len(items) - succeeded
        if action == "apply":
            oplog.log("VIDEO-NFO-BATCH", f"{operation}：成功 {succeeded}，失败 {failed}；改标题={apply_title if operation == 'import' else False}")
        return jsonify({"ok": True, "action": action, "operation": operation, "items": items,
                        "succeeded": succeeded, "failed": failed,
                        "message": (f"预览 {len(items)} 部" if action == "preview" else f"完成 {succeeded} 部，失败 {failed} 部；未勾选视频未改变")})

    @app.route("/api/video_nfo_export/<int:video_id>/download")
    def api_video_nfo_download(video_id: int):
        if not vdb.get(video_id):
            return Response("视频不存在", status=404)
        path = data_file(os.path.join("nfo_exports", f"video-{video_id}.nfo"))
        if not os.path.isfile(path):
            return Response("尚未生成 NFO", status=404)
        return send_file(path, mimetype="application/xml", as_attachment=True,
                         download_name=f"video-{video_id}.nfo")

    @app.route("/video_cover/<int:video_id>")
    def video_cover(video_id: int):
        video = vdb.get(video_id)
        if not video:
            return Response(placeholder_svg("记录不存在"), mimetype="image/svg+xml", status=404)
        poster = os.path.realpath(video.get("poster_path") or "")
        if not request.args.get("thumb") and video.get("poster_status") == "ok" and os.path.isfile(poster) \
                and os.path.dirname(poster) == os.path.realpath(data_file("video_posters")):
            return send_file(poster, mimetype="image/jpeg")
        if video.get("thumb_status") == "ok" and os.path.isfile(video.get("thumb_path") or ""):
            return send_file(video["thumb_path"])
        if request.args.get("force"):
            status, value = generate_thumbnail(video, data_file, force=True)
            if status == "ok":
                vdb.set(video_id, thumb_path=value, thumb_status="ok", thumb_error="")
                return send_file(value)
            vdb.set(video_id, thumb_status="error", thumb_error=value)
            return Response(placeholder_svg("暂无缩略图"), mimetype="image/svg+xml")
        # 普通墙/首页绝不在请求线程执行 FFmpeg；骨架图由后台队列完成后替换。
        thumb_runner.ensure(video_id)
        return Response(placeholder_svg("封面生成中"), mimetype="image/svg+xml", status=202)

    @app.route("/video_info_cover/<int:video_id>")
    def video_info_cover(video_id: int):
        video = vdb.get(video_id)
        if not video:
            return Response(placeholder_svg("记录不存在"), mimetype="image/svg+xml", status=404)
        from tgl.core.video_info_poster import info_poster_path
        poster = info_poster_path(video, data_file)
        if poster:
            return send_file(poster, mimetype="image/jpeg")
        # 派生失败不反复解码，也不让坏海报阻塞信息页；回退视频中点缩略图。
        return redirect(url_for("video_cover", video_id=video_id, thumb=1))

    @app.route("/api/video_thumb_status")
    def api_video_thumb_status():
        try:
            ids = list(dict.fromkeys(int(x) for x in request.args.get("ids", "").split(",") if x))[:200]
        except ValueError:
            return jsonify({"ok": False, "message": "视频 id 无效"}), 400
        return jsonify({"ok": True, **thumb_runner.status(ids)})

    @app.route("/api/video_favorite/<int:video_id>", methods=["POST"])
    def api_video_favorite(video_id: int):
        video = vdb.get(video_id)
        if not video:
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        data = request.get_json(silent=True) or {}
        favorite = (1 - int(bool(video["favorite"]))) if "favorite" not in data else int(bool(data["favorite"]))
        vdb.set(video_id, favorite=favorite)
        oplog.log("VIDEO-FAVORITE", f"#{video_id} favorite={favorite}")
        return jsonify({"ok": True, "favorite": favorite,
                        "message": "已收藏" if favorite else "已取消收藏"})

    @app.route("/api/video_rating/<int:video_id>", methods=["POST"])
    def api_video_rating(video_id: int):
        if not vdb.get(video_id) or vdb.get(video_id).get("status") == "deleted":
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        data = request.get_json(silent=True) or {}
        try:
            rating = int(data.get("rating"))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "message": "评分必须是 0–5 的整数"}), 400
        if not 0 <= rating <= 5:
            return jsonify({"ok": False, "message": "评分必须是 0–5 的整数"}), 400
        vdb.set(video_id, rating=rating)
        oplog.log("VIDEO-RATING", f"#{video_id} 个人评分={rating}")
        return jsonify({"ok": True, "rating": rating, "message": "评分已保存" if rating else "评分已清除"})

    @app.route("/api/video_open_folder/<int:video_id>", methods=["POST"])
    def api_video_open_folder(video_id: int):
        import subprocess
        video = vdb.get(video_id)
        if not video or video.get("status") == "deleted":
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        path = os.path.realpath(video.get("path") or "")
        if not os.path.isfile(path):
            return jsonify({"ok": False, "message": "视频文件当前不可访问，未打开目录"}), 400
        folder = os.path.dirname(path)
        try:
            if sys.platform == "win32":
                try:
                    # Explorer 对命令行有自己的解析规则；使用它兼容的完整字符串，
                    # 不让 list2cmdline 把整个 /select,路径 当成普通带空格参数。
                    subprocess.Popen(f'explorer.exe /select,"{path}"',  # noqa: S606 — 固定系统 Explorer + 当前库内文件
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except OSError:
                    os.startfile(folder)  # noqa: S606 — 选中调用不可用时只回退所在目录
                    return jsonify({"ok": True, "message": "选中文件调用失败，已回退打开视频所在目录", "path": folder})
            elif sys.platform == "darwin":
                subprocess.Popen(["open", "-R", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                subprocess.Popen(["xdg-open", folder], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            message = "已调用系统文件管理器打开目录" + ("（Linux 是否选中文件由桌面环境决定）" if not sys.platform.startswith(("win", "darwin")) else "并选中当前视频")
            return jsonify({"ok": True, "message": message, "path": path})
        except OSError as exc:
            return jsonify({"ok": False, "message": f"打开目录失败：{exc}"}), 500

    @app.route("/api/video_title/<int:video_id>", methods=["POST"])
    def api_video_title(video_id: int):
        if not vdb.get(video_id):
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        data = request.get_json(silent=True) or {}
        title = (data.get("title") or "").strip()
        vdb.set(video_id, title_manual=title)
        oplog.log("VIDEO-TITLE", f"#{video_id} 手写标题：{title or '恢复自动'}")
        return jsonify({"ok": True, "title": title or vdb.get(video_id)["title_scan"],
                        "message": "标题已保存"})

    @app.route("/api/video_progress/<int:video_id>", methods=["POST"])
    def api_video_progress(video_id: int):
        video = vdb.get(video_id)
        if not video:
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        data = request.get_json(silent=True) or {}
        try:
            seconds = max(0.0, float(data.get("seconds") or 0))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "message": "播放进度无效"}), 400
        duration = video["duration_seconds"] or float(data.get("duration") or 0)
        if duration > 0:
            seconds = min(seconds, duration)
        status = "watched" if duration > 0 and seconds >= duration * 0.9 \
            else ("watching" if seconds > 0 else "")
        fields = {"play_seconds": seconds, "watch_status": status,
                  "last_played": time.time()}
        if data.get("count_play"):
            fields["play_count"] = int(video["play_count"] or 0) + 1
            oplog.log("VIDEO-PROGRESS", f"开始播放《{video['title']}》：{seconds:.1f}s，第 {fields['play_count']} 次")
        if status == "watched" and video.get("watch_status") != "watched":
            oplog.log("VIDEO-PROGRESS", f"看完《{video['title']}》：{seconds:.1f}s / {duration:.1f}s")
        vdb.set(video_id, **fields)
        return jsonify({"ok": True, "seconds": seconds, "watch_status": status})

    @app.route("/api/video_preview_progress/<int:video_id>", methods=["POST"])
    def api_video_preview_progress(video_id: int):
        video = vdb.get(video_id)
        if not video:
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        data = request.get_json(silent=True) or {}
        try:
            seconds = float(data.get("seconds") or 0)
            duration = float(data.get("duration") or video["duration_seconds"] or 0)
        except (TypeError, ValueError):
            return jsonify({"ok": False, "message": "预览位置无效"}), 400
        import math
        if not math.isfinite(seconds) or seconds < 0:
            return jsonify({"ok": False, "message": "预览位置无效"}), 400
        if duration > 0:
            seconds = min(seconds, duration)
            if seconds >= duration * .95:
                seconds = 0
        vdb.set(video_id, preview_seconds=seconds)
        return jsonify({"ok": True, "preview_seconds": seconds})

    @app.route("/api/video_preview_volume", methods=["POST"])
    def api_video_preview_volume():
        data = request.get_json(silent=True) or {}
        try:
            volume = max(0, min(100, int(data.get("volume") or 0)))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "message": "音量无效"}), 400
        settings.update(video_preview_volume=volume)
        return jsonify({"ok": True, "volume": volume})

    def _save_mpv_progress(video: dict, state: dict, count_play: bool = False):
        if not state.get("connected") or state.get("video_id") != video["id"]:
            return
        seconds = max(0.0, float(state.get("seconds") or 0))
        duration = max(0.0, float(state.get("duration") or 0))
        if duration:
            seconds = min(seconds, duration)
        fields = {"play_seconds": seconds, "last_played": time.time(),
                  "watch_status": "watched" if duration and seconds >= duration * .9
                  else ("watching" if seconds else "")}
        if count_play:
            fields["play_count"] = int(video.get("play_count") or 0) + 1
        vdb.set(video["id"], **fields)

    @app.route("/api/video_play_mpv/<int:video_id>", methods=["POST"])
    def api_video_play_mpv(video_id: int):
        video = vdb.get(video_id)
        if not video:
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        controller = app.config["MPV_CONTROLLER"]
        controller.mpv_bin = resolve_media_binary("mpv", settings.get("mpv_path") or "mpv")
        was_same = controller.video_id == video_id and controller.status().get("connected")
        try:
            state = controller.launch(video, int(settings.get("video_preview_volume") or 0))
            warnings = []
            state = controller.apply_profile(vdb.playback_profile(video.get("playback_profile_id") or 0) or {})
            subtitle_path = video.get("subtitle_path_manual") or ""
            if subtitle_path == "none":
                state = controller.action("subtitle_track", "no")
            elif subtitle_path:
                if resolve_subtitle(video["path"], subtitle_path):
                    state = controller.action("subtitle_file", subtitle_path)
                else:
                    warnings.append("已保存的外挂字幕不在当前同名候选中，未加载")
            if video.get("subtitle_track_manual"):
                state = controller.action("subtitle_track", video["subtitle_track_manual"])
            if video.get("audio_track_manual"):
                state = controller.action("audio_track", video["audio_track_manual"])
        except (MpvError, ValueError) as e:
            return jsonify({"ok": False, "message": str(e)}), 400
        _save_mpv_progress(video, state, count_play=not was_same)
        oplog.log("VIDEO-MPV", f"#{video_id} IPC 启动/接管，pid={state.get('pid')}")
        return jsonify({"ok": True, "state": state,
                        "message": "；".join(warnings) if warnings else "mpv 已连接，可用下方控制；Windows 逐帧效果以实机为准"})

    @app.route("/api/video_mpv_status/<int:video_id>")
    def api_video_mpv_status(video_id: int):
        video = vdb.get(video_id)
        if not video:
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        state = app.config["MPV_CONTROLLER"].status()
        _save_mpv_progress(video, state)
        return jsonify({"ok": True, "state": state})

    @app.route("/api/video_mpv_action/<int:video_id>", methods=["POST"])
    def api_video_mpv_action(video_id: int):
        video = vdb.get(video_id)
        if not video:
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        controller = app.config["MPV_CONTROLLER"]
        if not controller.status().get("connected") or controller.video_id != video_id:
            return jsonify({"ok": False, "message": "当前视频没有已连接的 mpv，请先启动"}), 409
        data = request.get_json(silent=True) or {}
        action = str(data.get("action") or "")
        if action not in {"pause", "seek", "seek_absolute", "frame_step", "frame_back", "volume", "mute", "fullscreen", "subtitle_file", "subtitle_track", "audio_track", "quit"}:
            return jsonify({"ok": False, "message": "不支持的 mpv 操作"}), 400
        try:
            if action == "subtitle_file" and data.get("value") and not resolve_subtitle(video["path"], str(data["value"])):
                return jsonify({"ok": False, "message": "字幕不属于当前视频同目录同名候选"}), 400
            state = controller.action(action, data.get("value"))
        except (MpvError, ValueError, TypeError) as e:
            return jsonify({"ok": False, "message": str(e)}), 400
        _save_mpv_progress(video, state)
        if action == "subtitle_file":
            vdb.set(video_id, subtitle_path_manual=str(data.get("value") or "none"),
                    subtitle_track_manual="")
        elif action == "subtitle_track":
            vdb.set(video_id, subtitle_track_manual=str(data.get("value") or "auto"))
        elif action == "audio_track":
            vdb.set(video_id, audio_track_manual=str(data.get("value") or "auto"))
        oplog.log("VIDEO-MPV", f"#{video_id} {action} {data.get('value', '')}")
        return jsonify({"ok": True, "state": state})

    @app.route("/api/playback_profiles", methods=["GET", "POST"])
    def api_playback_profiles():
        if request.method == "GET":
            return jsonify({"ok": True, "profiles": vdb.playback_profiles()})
        data = request.get_json(silent=True) or {}
        try:
            profile_id = int(data.get("id") or 0)
            saved_id = vdb.save_playback_profile(data, profile_id)
        except (ValueError, TypeError, sqlite3.IntegrityError) as e:
            return jsonify({"ok": False, "message": str(e)}), 400
        oplog.log("PLAYBACK-PROFILE", f"保存 profile #{saved_id}")
        return jsonify({"ok": True, "profile": vdb.playback_profile(saved_id), "profiles": vdb.playback_profiles()})

    @app.route("/api/playback_profiles/<int:profile_id>", methods=["DELETE"])
    def api_playback_profile_delete(profile_id: int):
        if not vdb.playback_profile(profile_id):
            return jsonify({"ok": False, "message": "播放 profile 不存在"}), 404
        vdb.delete_playback_profile(profile_id)
        oplog.log("PLAYBACK-PROFILE", f"删除 profile #{profile_id}，视频仅解除绑定")
        return jsonify({"ok": True, "profiles": vdb.playback_profiles(), "message": "profile 已删除，视频绑定已解除"})

    @app.route("/api/video_profile/<int:video_id>", methods=["POST"])
    def api_video_profile(video_id: int):
        video = vdb.get(video_id)
        if not video:
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        data = request.get_json(silent=True) or {}
        try:
            profile_id = int(data.get("profile_id") or 0)
            vdb.bind_playback_profile(video_id, profile_id)
            controller = app.config["MPV_CONTROLLER"]
            if controller.status().get("connected") and controller.video_id == video_id:
                controller.apply_profile(vdb.playback_profile(profile_id) or {})
        except (ValueError, TypeError, MpvError) as e:
            return jsonify({"ok": False, "message": str(e)}), 400
        oplog.log("PLAYBACK-PROFILE", f"#{video_id} 绑定 profile #{profile_id or '默认'}")
        return jsonify({"ok": True, "profile_id": profile_id, "message": "播放 profile 已保存"})

    @app.route("/api/video_subtitles/<int:video_id>", methods=["GET", "POST"])
    def api_video_subtitles(video_id):
        video = vdb.get(video_id)
        if not video:
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        if request.method == "GET":
            return jsonify({"ok": True, "subtitles": vdb.refresh_subtitles(video_id, video["path"]),
                            "selected": video.get("subtitle_path_manual") or ""})
        data = request.get_json(silent=True) or {}
        selected = str(data.get("path") or "")
        if selected not in ("", "none") and not resolve_subtitle(video["path"], selected):
            return jsonify({"ok": False, "message": "字幕不属于当前视频同目录同名候选"}), 400
        vdb.set(video_id, subtitle_path_manual=selected, subtitle_track_manual="")
        oplog.log("VIDEO-SUBTITLE", f"#{video_id} 外挂字幕选择：{os.path.basename(selected) or selected or '自动'}")
        return jsonify({"ok": True, "selected": selected, "message": "网页字幕选择已保存"})

    @app.route("/video_subtitle/<int:video_id>/<int:index>")
    def video_subtitle(video_id: int, index: int):
        video = vdb.get(video_id)
        if not video:
            return Response("视频不存在", status=404)
        subtitles = discover_subtitles(video["path"])
        if index < 0 or index >= len(subtitles):
            return Response("字幕不存在", status=404)
        item = subtitles[index]
        if not item["web_supported"]:
            return Response("ASS/SSA 请使用 mpv；网页不宣称完整支持其样式", status=415)
        if item["format"] == "vtt":
            return send_file(item["path"], mimetype="text/vtt")
        try:
            with open(item["path"], "rb") as handle:
                return Response(srt_to_vtt(handle.read(4 * 1024 * 1024 + 1)), mimetype="text/vtt")
        except (OSError, ValueError) as e:
            return Response(str(e), status=400)

    @app.route("/api/video_bookmarks/<int:video_id>", methods=["GET", "POST"])
    def api_video_bookmarks(video_id: int):
        if not vdb.get(video_id):
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        if request.method == "GET":
            return jsonify({"ok": True, "bookmarks": vdb.bookmarks(video_id)})
        data = request.get_json(silent=True) or {}
        try:
            seconds = float(data.get("seconds"))
            bookmark_id = vdb.add_bookmark(video_id, seconds, str(data.get("title") or ""))
        except (ValueError, TypeError) as e:
            return jsonify({"ok": False, "message": str(e) if str(e) else "书签时间无效"}), 400
        oplog.log("VIDEO-BOOKMARK", f"#{video_id} 新增书签 {seconds:.3f}s")
        return jsonify({"ok": True, "bookmark": vdb.bookmark(video_id, bookmark_id),
                        "message": "书签已保存（B 键也可在当前位置添加）"})

    @app.route("/api/video_bookmarks/<int:video_id>/<int:bookmark_id>", methods=["PATCH", "DELETE"])
    def api_video_bookmark(video_id: int, bookmark_id: int):
        if not vdb.bookmark(video_id, bookmark_id):
            return jsonify({"ok": False, "message": "书签不存在或不属于此视频"}), 404
        if request.method == "DELETE":
            vdb.delete_bookmark(video_id, bookmark_id)
            oplog.log("VIDEO-BOOKMARK", f"#{video_id} 删除书签 #{bookmark_id}")
            return jsonify({"ok": True, "message": "已删除库内书签，不影响 PotPlayer 原文件"})
        data = request.get_json(silent=True) or {}
        try:
            seconds = float(data.get("seconds"))
            title = str(data.get("title") or "")
            vdb.update_bookmark(video_id, bookmark_id, seconds, title)
        except (ValueError, TypeError) as e:
            return jsonify({"ok": False, "message": str(e) if str(e) else "书签时间无效"}), 400
        oplog.log("VIDEO-BOOKMARK", f"#{video_id} 编辑书签 #{bookmark_id}")
        return jsonify({"ok": True, "bookmark": vdb.bookmark(video_id, bookmark_id),
                        "message": "书签已更新"})

    @app.route("/api/bookmark_thumbs/<int:video_id>")
    def api_bookmark_thumbs(video_id: int):
        if not vdb.get(video_id):
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        try:
            ids = list(dict.fromkeys(int(x) for x in request.args.get("ids", "").split(",") if x))[:200]
        except ValueError:
            return jsonify({"ok": False, "message": "书签 id 无效"}), 400
        if not ids:
            return jsonify({"ok": True, "bookmarks": {}})
        force_ids = set()
        if request.args.get("retry"):
            try:
                force_ids = {int(x) for x in request.args["retry"].split(",") if x}
            except ValueError:
                return jsonify({"ok": False, "message": "重试书签 id 无效"}), 400
        result = {}
        for bookmark_id in ids:
            if not vdb.bookmark(video_id, bookmark_id):
                return jsonify({"ok": False, "message": "书签不存在或不属于此视频"}), 404
            bookmark_thumb_runner.ensure(video_id, bookmark_id, force=bookmark_id in force_ids)
            result[str(bookmark_id)] = bookmark_thumb_runner.status(video_id, bookmark_id)
        return jsonify({"ok": True, "bookmarks": result})

    @app.route("/bookmark_thumb/<int:video_id>/<int:bookmark_id>")
    def bookmark_thumb(video_id: int, bookmark_id: int):
        video = vdb.get(video_id)
        bookmark = vdb.bookmark(video_id, bookmark_id)
        if not video or not bookmark:
            return Response(placeholder_svg("书签不存在"), mimetype="image/svg+xml", status=404)
        cached = bookmark_thumb_runner.status(video_id, bookmark_id)
        if cached["status"] != "ok" or not cached["url"]:
            return Response(placeholder_svg("暂无书签画面"), mimetype="image/svg+xml", status=404)
        cache_root = os.path.realpath(data_file("bookmark_thumbs"))
        path = os.path.realpath(bookmark["thumb_path"])
        if os.path.dirname(path) != cache_root or not os.path.isfile(path):
            return Response(placeholder_svg("缓存不可用"), mimetype="image/svg+xml", status=404)
        return send_file(path, mimetype="image/jpeg")

    @app.route("/api/video_bookmarks/<int:video_id>/preview_pbf", methods=["POST"])
    def api_video_bookmarks_preview_pbf(video_id: int):
        """只读预览 PBF：逐条标注是否已存在，不写库、不改原文件。"""
        from tgl.core.pbf import allowed_pbf_path, existing_source_keys, preview_pbf
        video = vdb.get(video_id)
        if not video:
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        path = str((request.get_json(silent=True) or {}).get("path") or "").strip()
        if not allowed_pbf_path(video["path"], path):
            return jsonify({"ok": False, "message": "只接受视频同目录、同名 .pbf 或 .mp4.pbf 文件"}), 400
        if not os.path.isfile(path):
            return jsonify({"ok": False, "message": "PBF 文件不存在或磁盘未挂载"}), 404
        try:
            existing = existing_source_keys(vdb.bookmarks(video_id))
            preview = preview_pbf(path, existing)
        except (OSError, ValueError, UnicodeError) as e:
            return jsonify({"ok": False, "message": f"PBF 读取失败：{e}"}), 400
        return jsonify({"ok": True, "name": os.path.basename(path), **preview,
                        "message": f"共 {preview['total']} 条，可导入 {preview['importable']} 条，重复 {preview['duplicate']} 条；未写库，原文件未修改"})

    @app.route("/api/video_bookmarks/<int:video_id>/import_pbf", methods=["POST"])
    def api_video_import_pbf(video_id: int):
        from tgl.core.pbf import allowed_pbf_path, parse_pbf
        video = vdb.get(video_id)
        if not video:
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        data = request.get_json(silent=True) or {}
        path = str(data.get("path") or "").strip()
        if not allowed_pbf_path(video["path"], path):
            return jsonify({"ok": False, "message": "只接受视频同目录、同名 .pbf 或 .mp4.pbf 文件"}), 400
        if not os.path.isfile(path):
            return jsonify({"ok": False, "message": "PBF 文件不存在或磁盘未挂载"}), 404
        try:
            parsed = parse_pbf(path)
            # 选择性导入：选中的毫秒键为白名单，仅导入这部分；未选中不变。
            keys = data.get("source_keys")
            if keys is not None:
                allowed_keys = {str(k) for k in keys} if isinstance(keys, list) else set()
                parsed["bookmarks"] = [b for b in parsed["bookmarks"] if str(b["source_key"]) in allowed_keys]
                if not parsed["bookmarks"]:
                    raise ValueError("未选择要导入的书签")
            result = vdb.import_pbf_bookmarks(video_id, parsed["bookmarks"])
        except (OSError, ValueError, UnicodeError) as e:
            return jsonify({"ok": False, "message": f"PBF 读取失败：{e}"}), 400
        oplog.log("VIDEO-PBF", f"#{video_id} 只读导入 {result['imported']}，重复 {result['duplicate']}；原文件未修改")
        return jsonify({"ok": True, **result, "bookmarks": vdb.bookmarks(video_id),
                        "message": f"导入 {result['imported']} 条，跳过重复 {result['duplicate']} 条；PotPlayer 原文件未修改"})

    @app.route("/api/video_bookmarks/<int:video_id>/upload_pbf", methods=["POST"])
    def api_video_upload_pbf(video_id: int):
        from tgl.core.pbf import MAX_PBF_BYTES, parse_pbf
        import uuid
        if not vdb.get(video_id):
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        upload = request.files.get("file")
        if not upload or not (upload.filename or "").casefold().endswith(".pbf"):
            return jsonify({"ok": False, "message": "请选择 .pbf 文件"}), 400
        blob = upload.read(MAX_PBF_BYTES + 1)
        if len(blob) > MAX_PBF_BYTES:
            return jsonify({"ok": False, "message": "PBF 超过 64MB 上限"}), 400
        os.makedirs(data_file("imports"), exist_ok=True)
        temp_path = data_file(os.path.join("imports", f"pbf_{uuid.uuid4().hex}.pbf"))
        try:
            with open(temp_path, "wb") as f:
                f.write(blob)
            parsed = parse_pbf(temp_path)
            result = vdb.import_pbf_bookmarks(video_id, parsed["bookmarks"])
        except (OSError, ValueError, UnicodeError) as e:
            return jsonify({"ok": False, "message": f"PBF 读取失败：{e}"}), 400
        finally:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
        oplog.log("VIDEO-PBF", f"#{video_id} 上传只读导入 {result['imported']}，重复 {result['duplicate']}；原文件未修改")
        return jsonify({"ok": True, **result, "bookmarks": vdb.bookmarks(video_id),
                        "message": f"导入 {result['imported']} 条，跳过重复 {result['duplicate']} 条；原 PBF 未覆盖，上传暂存已清理"})

    @app.route("/media/video/<int:video_id>", methods=["GET", "HEAD"])
    def video_stream(video_id: int):
        import mimetypes
        video = vdb.get(video_id)
        if not video or not os.path.isfile(video["path"]):
            return jsonify({"ok": False, "message": "视频文件不存在"}), 404
        mimetype = mimetypes.guess_type(video["path"])[0] or "application/octet-stream"
        patched = None if request.args.get("timestamps") == "raw" else video_timestamps_runner.patched(video)
        if patched:
            moov, moov_start, moov_len = patched
            status, headers, chunks = virtual_stream(video["path"], moov, moov_start, moov_len,
                                                      request.headers.get("Range", ""))
            return Response(chunks, status=status, mimetype=mimetype, headers=headers)
        return _stream_file(video["path"], mimetype)

    def _stream_file(path, mimetype):
        size = os.path.getsize(path)
        if size == 0:
            return Response(b"", mimetype="application/octet-stream")
        start, end = 0, size - 1
        range_header = request.headers.get("Range", "")
        partial = bool(range_header)
        if partial:
            import re
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
            if not match:
                return Response(status=416, headers={"Content-Range": f"bytes */{size}"})
            first, last = match.groups()
            if not first and not last:
                return Response(status=416, headers={"Content-Range": f"bytes */{size}"})
            if not first:
                suffix = int(last)
                if suffix <= 0:
                    return Response(status=416, headers={"Content-Range": f"bytes */{size}"})
                start = max(0, size - suffix)
            else:
                start = int(first)
                if last:
                    end = min(int(last), end)
            if start >= size or end < start:
                return Response(status=416, headers={"Content-Range": f"bytes */{size}"})
        length = end - start + 1

        def chunks():
            with open(path, "rb") as f:
                f.seek(start)
                remaining = length
                while remaining > 0:
                    blob = f.read(min(1024 * 1024, remaining))
                    if not blob:
                        break
                    remaining -= len(blob)
                    yield blob

        response = Response(chunks(), status=206 if partial else 200,
                            mimetype=mimetype)
        response.headers.update({"Accept-Ranges": "bytes", "Content-Length": str(length),
                                 "Cache-Control": "no-cache"})
        if partial:
            response.headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        return response

    @app.route("/media/video_proxy/<int:video_id>", methods=["GET", "HEAD"])
    def video_proxy_stream(video_id: int):
        path = video_proxy_runner.media_path(video_id)
        if not path:
            return jsonify({"ok": False, "message": "代理尚未生成完成", "status": video_proxy_runner.status(video_id)}), 409
        return _stream_file(path, "video/mp4")

    @app.route("/api/video_timestamps/scan/start", methods=["POST"])
    def api_video_timestamps_scan_start():
        videos = [(v["id"], v["path"]) for v in vdb.all() if v.get("status") == "active" and v.get("path")]
        started = video_timestamps_runner.start_scan(videos)
        if started:
            oplog.log("VIDEO-TS-SCAN", f"开始整库播放时间戳检查，共 {len(videos)} 部；只读原片")
        return jsonify({"ok": True, "started": started, **video_timestamps_runner.scan_status()})

    @app.route("/api/video_timestamps/scan/status")
    def api_video_timestamps_scan_status():
        return jsonify({"ok": True, **video_timestamps_runner.scan_status()})

    @app.route("/api/video_timestamps/scan/stop", methods=["POST"])
    def api_video_timestamps_scan_stop():
        video_timestamps_runner.stop_scan()
        oplog.log("VIDEO-TS-SCAN", "请求停止整库播放时间戳检查")
        return jsonify({"ok": True, **video_timestamps_runner.scan_status()})

    @app.route("/api/video_timestamps/<int:video_id>")
    def api_video_timestamps_status(video_id):
        video = vdb.get(video_id)
        if not video:
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        return jsonify({"ok": True, **video_timestamps_runner.status(video)})

    @app.route("/api/video_timestamps/<int:video_id>/start", methods=["POST"])
    def api_video_timestamps_start(video_id):
        video = vdb.get(video_id)
        if not video:
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        payload = request.get_json(silent=True)
        retry = isinstance(payload, dict) and payload.get("retry") is True
        started = video_timestamps_runner.start(video, retry=retry)
        return jsonify({"ok": True, "started": started, **video_timestamps_runner.status(video)})

    @app.route("/api/video_proxy/cache")
    def api_video_proxy_cache():
        return jsonify({"ok": True, **video_proxy_runner.cache_stats()})

    @app.route("/api/video_proxy/<int:video_id>", methods=["GET"])
    def api_video_proxy_status(video_id):
        return jsonify({"ok": True, **video_proxy_runner.status(video_id)})

    @app.route("/api/video_proxy/<int:video_id>/start", methods=["POST"])
    def api_video_proxy_start(video_id):
        try:
            started = video_proxy_runner.start(video_id)
            status = video_proxy_runner.status(video_id)
            if not started:
                return jsonify({"ok": False, "message": "已有代理任务在运行", "status": status}), 409
            oplog.log("VIDEO-PROXY", f"#{video_id} 按需生成 H.264/AAC 预览代理")
            return jsonify({"ok": True, "status": status, "message": "代理已就绪" if status["ready"] else "开始生成代理，原始视频不修改"})
        except ValueError as e:
            return jsonify({"ok": False, "message": str(e)}), 400

    @app.route("/api/video_proxy/<int:video_id>/cancel", methods=["POST"])
    def api_video_proxy_cancel(video_id):
        video_proxy_runner.cancel(video_id)
        oplog.log("VIDEO-PROXY", f"#{video_id} 取消代理转码")
        return jsonify({"ok": True, "message": "已请求取消，原始视频不变"})

    @app.route("/api/library_platforms", methods=["POST"])
    def api_library_platforms():
        """保存顶部平台库范围；普通筛选/清除筛选不修改此设置。"""
        data = request.get_json(silent=True) or {}
        selected = data.get("platforms") or []
        if not isinstance(selected, list):
            return jsonify({"ok": False, "message": "平台范围格式无效"}), 400
        selected = list(dict.fromkeys(str(p) for p in selected))
        allowed = {"dlsite", "steam", "fanza", "vndb", "none"}
        if any(p not in allowed for p in selected):
            return jsonify({"ok": False, "message": "平台范围无效"}), 400
        if "none" in selected and len(selected) > 1:
            return jsonify({"ok": False, "message": "未识别不能与其他平台同时选择"}), 400
        settings.update(library_platforms=selected)
        oplog.log("LIBRARY-SCOPE", f"顶部平台库范围：{'/'.join(selected) if selected else '总库'}")
        return jsonify({"ok": True, "platforms": selected,
                        "message": "已切换平台库范围（普通筛选保持不变）"})

    @app.route("/game/<int:game_id>")
    def game_page(game_id: int):
        from tgl.core.scanner import find_root_candidates
        g = db.get_game(game_id)
        if not g:
            return redirect(url_for("index"))
        from tgl.core.steam_screenshots import default_steam_client_roots
        steam_roots = (settings.get("steam_client_roots") or []) or default_steam_client_roots()
        steam_ids = (g.get("codes") or {}).get("steam") or []
        db.bind_steam_screenshot(g["path"], steam_ids, steam_roots)
        g = db.get_game(game_id)
        # 手写目录 > 唯一 Steam 官方截图目录 > 原目录图片识别；均只读。
        _img_dir = (g.get("image_dir_manual") or g.get("screenshot_dir") or "").strip()
        if _img_dir and os.path.isdir(_img_dir):
            imgs = covers.list_images(_img_dir, subdirs=True)
        else:
            imgs = covers.list_all_cover_candidates(g["path"], g.get("game_root") or "")
        root_cands = [os.path.relpath(r, g["path"]) if r != g["path"] else "（外层目录）"
                      for r in find_root_candidates(g["path"])]
        # C 聚合视图（TCY 2026-11-30 多版本比对）：同主番号的其他记录
        def _vkey(v):
            try:
                return tuple(int(x) for x in str(v).split("."))
            except ValueError:
                return (0,)
        running_now = launcher_mod.is_running(g["id"])
        virtual = g["path"].startswith("manual:")
        siblings = []
        # TCY 2026-12-04 FB5-bug 修复：聚类基于「双方完整码集合交集」而非主码单值。
        # 原逻辑 pc in xcodes or xpc==pc 有两个问题：
        # ① 单向聚类：A 多码能链 B，但 B 主码不同/集合不含 A 主码时 B 链不回 A（不对称）
        # ② 误聚类：不同游戏无 RJ 时裸数字兜底进 steam 桶，主码恰好相同就误配
        # 修复：比较 dlsite+steam+pro 全集交集（对称），且要求交集非空才有关系。
        def _all_codes(rec):
            cs = rec.get("codes") or {}
            out = set()
            for k in ("dlsite", "steam", "pro"):
                for c in cs.get(k) or []:
                    out.add(c.strip().upper())
            return out
        g_codes = _all_codes(g)
        # FB5-A（TCY 2026-12-04）：标题归一化二次匹配——同作不同番号时靠核心标题聚类。
        # 仅在双方都有非空归一化标题时启用，且要求标题完全一致（保守防误聚类）。
        from tgl.core.parser import normalize_title_for_cluster
        g_title_key = normalize_title_for_cluster(
            g.get("title_manual") or g.get("title") or g["folder_name"])
        # FB5-B：手动关联的同作 id（双向绑定，最高优先级）
        try:
            manual_linked = set(json.loads(g.get("linked_ids") or "[]"))
        except ValueError:
            manual_linked = set()
        try:
            manual_excluded = set(json.loads(g.get("excluded_ids") or "[]"))
        except ValueError:
            manual_excluded = set()
        for x in db.list_games():
            if x["id"] == g["id"] or x["id"] in manual_excluded:
                continue   # 人工排除（TCY 2026-12-05：解除关联连自动聚类也屏蔽）
            if x["id"] in manual_linked:
                siblings.append(x)   # ③手动绑定（FB5-B 人工兑底）
                continue
            matched = bool(g_codes & _all_codes(x))   # ①码集合交集（对称）
            if not matched and g_title_key:
                x_title_key = normalize_title_for_cluster(
                    x.get("title_manual") or x.get("title") or x["folder_name"])
                # ②标题归一化完全一致（同作不同番号兑底）
                if x_title_key and x_title_key == g_title_key:
                    matched = True
            if matched:
                siblings.append(x)
        siblings.sort(key=lambda x: _vkey(x.get("version_manual") or x.get("version") or "0"),
                      reverse=True)
        try:
            _meta = json.loads(g.get("dlsite_meta") or "{}")
            circle = _meta.get("circle") or ""
            dl_rating = _meta.get("dl_rating")
            dl_rating_count = _meta.get("dl_rating_count")
        except ValueError:
            circle, circle_src = "", ""
            dl_rating = dl_rating_count = None
        if g.get("circle_manual"):
            circle, circle_src = g["circle_manual"], "手写"
        else:
            circle_src = "DLsite" if circle else ""
            if not circle:
                circle = parser_mod.extract_circle(g["folder_name"])
                circle_src = "目录名" if circle else ""
        update_date = _update_date_of(g)
        has_update = bool(update_date and _date_of(g) and update_date > _date_of(g))
        cards = _platform_cards(g, circle)
        info_card = next((card for card in cards if card["key"] == selected_platform(g)), None)
        image_entries = [{"path": img, "url": os.path.relpath(img, _img_dir or g["path"]).replace(os.sep, "/")}
                         for img in imgs]
        return render_template("game.html", root_cands=root_cands,
                              circle=circle, circle_src=circle_src,
                              siblings=siblings, running_now=running_now, virtual=virtual,
                              update_date=update_date, has_update=has_update,
                              dl_rating=dl_rating, dl_rating_count=dl_rating_count, g=g, images=imgs,
                              image_entries=image_entries,
                              cover_source=_cover_source(g),
                              release_date=_release_date_of(g),
                              entry_date=_date_of(g),
                              info_card=info_card,
                              display_title=(g.get("title_manual") or (info_card or {}).get("title") or g["title"] or g["folder_name"]),
                              platform_cards=cards,
                              display_platform=selected_platform(g),
                              effective_launch_mode=launcher_mod.effective_launch_mode(g),
                              platform_labels=PLATFORM_LABELS,
                               version=tgl.VERSION, author=tgl.AUTHOR)

    @app.route("/api/platform_display/<int:game_id>", methods=["POST"])
    def api_platform_display(game_id: int):
        """保存主显示平台；auto 恢复自动优先级，不影响任何平台元数据。"""
        g = db.get_game(game_id)
        if not g:
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        data = request.get_json(silent=True) or request.form
        target = (data.get("platform") or "").strip().lower()
        if target == "auto":
            target = preferred_platform(g)
            db._set(game_id, platform=target, platform_manual=0)
            mode = "自动默认"
        else:
            if target not in available_platforms(g):
                return jsonify({"ok": False, "message": "该平台尚无可展示的番号或元数据"}), 400
            db._set(game_id, platform=target, platform_manual=1)
            mode = "手动选择"
        label = PLATFORM_LABELS.get(target, "无平台")
        oplog.log("PLATFORM-DISPLAY", f"#{game_id} 主显示平台={target or '无'}（{mode}）")
        return jsonify({"ok": True, "platform": target, "label": label,
                        "manual": target != "auto" and mode == "手动选择",
                        "message": f"主显示平台：{label}（{mode}）"})

    @app.route("/api/platform_meta/<int:game_id>/<platform>", methods=["POST"])
    def api_platform_meta_edit(game_id: int, platform: str):
        """平台字段手写覆盖：只写覆盖层，重抓原始元数据不会冲掉手写值。"""
        g = db.get_game(game_id)
        if not g:
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        if platform not in available_platforms(g):
            return jsonify({"ok": False, "message": "该平台尚无可编辑的番号或元数据"}), 400
        data = request.get_json(silent=True) or {}
        changes = data.get("changes")
        if not isinstance(changes, dict):
            return jsonify({"ok": False, "message": "修改内容格式无效"}), 400
        allowed = {"title", "circle", "release_date", "rating", "tags"}
        if any(field not in allowed for field in changes):
            return jsonify({"ok": False, "message": "包含不允许编辑的字段"}), 400
        try:
            all_manual = json.loads(g.get("platform_meta_manual") or "{}")
        except ValueError:
            all_manual = {}
        overrides = dict(all_manual.get(platform) or {})
        normalized = {}
        for field, value in changes.items():
            if field == "rating" and value not in (None, ""):
                try:
                    value = float(value)
                    if value < 0:
                        raise ValueError
                except (TypeError, ValueError):
                    return jsonify({"ok": False, "message": "评分必须是非负数字"}), 400
            elif field == "release_date" and value:
                value = _norm_meta_date(str(value))
                if not value:
                    return jsonify({"ok": False, "message": "发布日期格式应为 YYYY-MM-DD"}), 400
            elif field == "tags":
                if isinstance(value, str):
                    value = [v.strip() for v in value.replace("，", ",").split(",") if v.strip()]
                elif not isinstance(value, list):
                    return jsonify({"ok": False, "message": "标签应为逗号分隔文本或列表"}), 400
            elif isinstance(value, str):
                value = value.strip()
            normalized[field] = value
        for field, value in normalized.items():
            if value in (None, "", []):
                overrides.pop(field, None)   # 清空=恢复平台原始值
            else:
                overrides[field] = value
        if overrides:
            all_manual[platform] = overrides
        else:
            all_manual.pop(platform, None)
        db._set(game_id, platform_meta_manual=json.dumps(all_manual, ensure_ascii=False))
        oplog.log("PLATFORM-META-EDIT", f"#{game_id} {platform} 手写字段：{','.join(normalized)}")
        updated = db.get_game(game_id)
        return jsonify({"ok": True, "message": "平台字段已保存（重抓保留手写值）",
                        "meta": platform_meta(updated, platform),
                        "manual_fields": sorted(overrides)})

    @app.route("/settings", methods=["GET", "POST"])
    def settings_page():
        if request.method == "POST":
            scan_roots = [ln.strip() for ln in
                          request.form.get("scan_roots", "").splitlines() if ln.strip()]
            try:
                page_size = max(int(request.form.get("page_size", 0) or 0), 0)
            except ValueError:
                page_size = 0
            bg_file = request.files.get("bg_file")
            bg_clear = request.form.get("bg_clear") == "1"
            bg_custom_val = ""
            if bg_file and bg_file.filename:
                ext = os.path.splitext(bg_file.filename)[1].lower()
                if ext not in (".jpg", ".jpeg", ".png", ".webp"):
                    return jsonify({"ok": False, "message": "背景图仅支持 jpg/png/webp"}), 400
                blob = bg_file.read()
                if len(blob) > 15 * 1024 * 1024:
                    return jsonify({"ok": False, "message": "背景图超过 15MB 上限"}), 400
                bg_path = data_file("bg" + ext)
                with open(bg_path, "wb") as out:
                    out.write(blob)
                bg_custom_val = bg_path
            if bg_clear == "1":
                settings.update(bg_custom="")
            video_roots = [ln.strip() for ln in
                           request.form.get("video_scan_roots", "").splitlines() if ln.strip()]
            steam_roots = [ln.strip() for ln in
                           request.form.get("steam_client_roots", "").splitlines() if ln.strip()]
            try:
                preview_volume = max(0, min(100, int(request.form.get("video_preview_volume", 0) or 0)))
            except ValueError:
                preview_volume = 0
            try:
                ts_wait_seconds = validated_video_timestamp_wait(request.form.get(
                    "video_timestamp_wait_seconds", video_timestamp_wait(settings.get("video_timestamp_wait_seconds"))))
                proxy_cache_limit = validated_video_proxy_cache_limit(
                    request.form.get("video_proxy_cache_limit_mb", settings.get("video_proxy_cache_limit_mb")))
                image_page_size = max(12, min(500, int(request.form.get("image_page_size", settings.get("image_page_size") or 60))))
                image_cache_limit = validated_image_thumb_cache_limit(
                    request.form.get("image_thumb_cache_limit_mb", settings.get("image_thumb_cache_limit_mb")))
            except ValueError as exc:
                return jsonify({"ok": False, "message": str(exc)}), 400
            image_roots = [line.strip() for line in request.form.get("image_scan_roots", "").splitlines() if line.strip()]
            comic_updates = {}
            try:
                for field in ("comic_scan_roots", "comic_include_paths", "comic_exclude_paths"):
                    if field in request.form:
                        comic_updates[field] = _normalized_comic_paths([
                            line.strip() for line in request.form.get(field, "").splitlines() if line.strip()])
                if "comic_detection_mode" in request.form:
                    mode = request.form.get("comic_detection_mode", "auto")
                    if mode not in {"auto", "roots"}:
                        raise ValueError("无效的漫画识别方式")
                    comic_updates["comic_detection_mode"] = mode
            except ValueError as exc:
                return jsonify({"ok": False, "message": str(exc)}), 400
            current_seek = validated_seek_seconds(settings.get("video_seek_seconds"))
            try:
                seek_seconds = validated_seek_seconds({
                    tier: request.form.get(f"video_seek_{tier}", current)
                    for tier, current in current_seek.items()})
            except ValueError as e:
                return jsonify({"ok": False, "message": str(e)}), 400
            settings.update(
                scan_roots=scan_roots,
                **({"video_scan_roots": video_roots} if "video_scan_roots" in request.form else {}),
                steam_client_roots=steam_roots,
                video_preview_volume=preview_volume,
                video_auto_pip=request.form.get("video_auto_pip") == "1",
                video_proxy_cache_limit_mb=proxy_cache_limit,
                video_timestamp_wait_seconds=ts_wait_seconds,
                image_scan_roots=image_roots,
                **comic_updates,
                image_page_size=image_page_size,
                image_thumb_cache_limit_mb=image_cache_limit,
                video_seek_seconds=seek_seconds,
                mpv_path=request.form.get("mpv_path", "").strip() or "mpv",
                tmdb_api_key=request.form.get("tmdb_api_key", "").strip(),
                javdb_base_url=request.form.get("javdb_base_url", "").strip() or "https://javdb.com",
                proxy=request.form.get("proxy", "").strip(),  # V04：JavDB 抓取代理（TCY 实机直连被阻断）
                page_size=page_size,
                **({"bg_custom": bg_custom_val} if bg_custom_val else {}),
                # 旧单值字段兼容：表单没有就不动（旧测试/脚本仍可用）
                **({"scan_root": request.form.get("scan_root", "")}
                   if "scan_root" in request.form else {}),
                mtool_path=request.form.get("mtool_path", ""),
                dlsite_cookie=request.form.get("dlsite_cookie", "").strip(),
                whitelist_extra=[w.strip() for w in
                                 request.form.get("whitelist_extra", "").splitlines()
                                 if w.strip()],
            )
            video_proxy_runner.enforce_capacity()
            image_thumb_runner.enforce_capacity()
            return redirect(url_for("settings_page", saved=1))
        bg_custom = settings.get("bg_custom") or ""
        roots_show = (settings.get("scan_roots")
                      or ([settings.get("scan_root")] if settings.get("scan_root") else []))
        from tgl.core import image_trash, video_trash
        return render_template("settings.html", s=settings.data,
                               ts_wait_seconds=video_timestamp_wait(settings.get("video_timestamp_wait_seconds")),
                               ts_wait_max=MAX_VIDEO_TIMESTAMP_WAIT_SECONDS,
                               roots_show=roots_show,
                               github_repo_url=f"https://github.com/{_GITHUB_REPO}",
                               bg_custom=bg_custom,
                               saved=request.args.get("saved"),
                               shortcut_actions=SHORTCUT_ACTIONS,
                               shortcuts=validated_bindings(settings.get("media_shortcuts") or {}),
                               seek_seconds=validated_seek_seconds(settings.get("video_seek_seconds")),
                               missing_n=db.count_missing(),
                               version=tgl.VERSION, author=tgl.AUTHOR,
                               scanning=_scan_runner.running,
                               recovery_queue=recovery_mod.load_queue(),
                               trash_items=trash_mod.list_items(),
                               video_trash_items=video_trash.list_items(),
                               image_trash_items=image_trash.list_items(),
                               settings_warning=settings.load_warning)

    @app.route("/api/settings/update", methods=["POST"])
    def api_settings_update():
        """即时保存一个逻辑字段；未提交的其它字段保持原值。"""
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"ok": False, "message": "设置请求格式无效"}), 400
        field = data.get("field")
        value = data.get("value")

        def text():
            if not isinstance(value, str):
                raise ValueError("设置值必须是文本")
            return value.strip()

        def lines():
            if isinstance(value, str):
                return [line.strip() for line in value.splitlines() if line.strip()]
            if isinstance(value, list) and all(isinstance(line, str) for line in value):
                return [line.strip() for line in value if line.strip()]
            raise ValueError("目录/名单设置必须是逐行文本")

        def integer(minimum, maximum=None):
            if isinstance(value, bool):
                raise ValueError("数值设置无效")
            try:
                normalized = int(value)
            except (TypeError, ValueError) as exc:
                raise ValueError("数值设置必须是整数") from exc
            if str(value).strip() != str(normalized) and not isinstance(value, int):
                raise ValueError("数值设置必须是整数")
            if normalized < minimum or (maximum is not None and normalized > maximum):
                interval = f"{minimum}–{maximum}" if maximum is not None else f"不小于 {minimum}"
                raise ValueError(f"数值设置必须在{interval}范围内")
            return normalized

        try:
            if field in {"comic_scan_roots", "comic_include_paths", "comic_exclude_paths"}:
                normalized = _normalized_comic_paths(lines())
            elif field == "comic_detection_mode":
                normalized = text()
                if normalized not in {"auto", "roots"}:
                    raise ValueError("无效的漫画识别方式")
            elif field in {"scan_roots", "steam_client_roots", "whitelist_extra", "image_scan_roots"}:
                normalized = lines()
            elif field == "mtool_path":
                normalized = text()
            elif field in {"dlsite_cookie", "tmdb_api_key", "proxy"}:
                normalized = text()
            elif field == "mpv_path":
                normalized = text() or "mpv"
            elif field == "javdb_base_url":
                normalized = text() or "https://javdb.com"
            elif field == "page_size":
                normalized = integer(0)
            elif field == "image_page_size":
                normalized = integer(12, 500)
            elif field == "image_thumb_cache_limit_mb":
                normalized = validated_image_thumb_cache_limit(value)
            elif field == "video_proxy_cache_limit_mb":
                normalized = validated_video_proxy_cache_limit(value)
            elif field == "video_timestamp_wait_seconds":
                normalized = validated_video_timestamp_wait(value)
            elif field == "video_preview_volume":
                normalized = integer(0, 100)
            elif field == "video_auto_pip":
                if not isinstance(value, bool):
                    raise ValueError("自动画中画开关必须是布尔值")
                normalized = value
            elif field == "video_seek_seconds":
                if not isinstance(value, dict):
                    raise ValueError("跳转秒数格式无效")
                normalized = validated_seek_seconds(value)
            elif field == "batch_platforms":
                if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                    raise ValueError("抓取平台格式无效")
                normalized = list(dict.fromkeys(value))
                invalid = set(normalized) - {"dlsite", "steam", "vndb"}
                if invalid:
                    raise ValueError("包含不支持的抓取平台")
            else:
                return jsonify({"ok": False, "message": "不支持即时保存该字段"}), 400
            settings.update(**{field: normalized})
            if field == "video_proxy_cache_limit_mb":
                video_proxy_runner.enforce_capacity()
            elif field == "image_thumb_cache_limit_mb":
                image_thumb_runner.enforce_capacity()
        except ValueError as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400
        except OSError:
            return jsonify({"ok": False, "message": "设置写入失败，请检查工具目录权限；修改尚未确认"}), 500
        oplog.log("SETTINGS-AUTO", f"单字段已保存：{field}")
        response = {"ok": True, "field": field, "value": normalized,
                    "message": "设置已保存"}
        if field == "video_proxy_cache_limit_mb":
            response["cache"] = video_proxy_runner.cache_stats()
        elif field == "image_thumb_cache_limit_mb":
            response["cache"] = image_thumb_runner.cache_stats()
        return jsonify(response)

    @app.route("/api/settings/background", methods=["POST"])
    def api_settings_background():
        """背景独立即时保存，避免普通字段请求重复上传文件。"""
        try:
            if request.form.get("clear") == "1":
                settings.update(bg_custom="")
                return jsonify({"ok": True, "value": "", "message": "已恢复默认背景"})
            upload = request.files.get("bg_file")
            if not upload or not upload.filename:
                return jsonify({"ok": False, "message": "请先选择背景图"}), 400
            ext = os.path.splitext(upload.filename)[1].lower()
            if ext not in (".jpg", ".jpeg", ".png", ".webp"):
                return jsonify({"ok": False, "message": "背景图仅支持 jpg/png/webp"}), 400
            blob = upload.read(15 * 1024 * 1024 + 1)
            if len(blob) > 15 * 1024 * 1024:
                return jsonify({"ok": False, "message": "背景图超过 15MB 上限"}), 400
            bg_path = data_file("bg" + ext)
            os.makedirs(os.path.dirname(bg_path), exist_ok=True)
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(dir=os.path.dirname(bg_path), prefix=".bg-",
                                                 suffix=ext, delete=False) as out:
                    temporary = out.name
                    out.write(blob)
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(temporary, bg_path)
            finally:
                if temporary and os.path.exists(temporary):
                    os.unlink(temporary)
            settings.update(bg_custom=bg_path)
        except OSError:
            return jsonify({"ok": False, "message": "背景写入失败，请检查工具目录权限；修改尚未确认"}), 500
        oplog.log("SETTINGS-AUTO", "背景图已更新")
        return jsonify({"ok": True, "message": "背景已保存，刷新后生效"})

    @app.route("/api/media_shortcuts", methods=["POST"])
    def api_media_shortcuts():
        data = request.get_json(silent=True) or {}
        try:
            normalized = validated_bindings(data)
        except ValueError as e:
            return jsonify({"ok": False, "message": str(e)}), 400
        settings.update(media_shortcuts={} if not data else normalized)
        oplog.log("SHORTCUTS", "播放器快捷键设置已保存" if data else "播放器快捷键恢复默认")
        return jsonify({"ok": True, "shortcuts": normalized, "message": "快捷键已保存"})

    @app.route("/api/video_playlist/<int:video_id>")
    def api_video_playlist(video_id: int):
        videos = vdb.list()
        index = next((i for i, v in enumerate(videos) if v["id"] == video_id), -1)
        if index < 0:
            return jsonify({"ok": False, "message": "视频不存在"}), 404
        return jsonify({"ok": True, "videos": [{"id": v["id"], "title": v["title"]} for v in videos],
                        "current_index": index,
                        "prev_id": videos[index - 1]["id"] if index > 0 else None,
                        "next_id": videos[index + 1]["id"] if index + 1 < len(videos) else None})

    # ------------------------------------------------ 动作
    @app.route("/api/recover_confirm", methods=["POST"])
    def api_recover_confirm():
        """改名找回人工确认（TCY 2026-12-05）：选定候选 missing 记录合并进新目录记录。"""
        try:
            new_id = int(request.form.get("new_id") or 0)
            old_id = int(request.form.get("old_id") or 0)
        except ValueError:
            return jsonify({"ok": False, "message": "id 无效"}), 400
        if not db.get_game(new_id) or not db.get_game(old_id):
            return jsonify({"ok": False, "message": "记录不存在（可能已处理）"}), 404
        db.merge_recovery(old_id, new_id)
        recovery_mod.queue_remove(new_id)
        oplog.log("RECOVER", f"人工确认找回 #{old_id}→#{new_id}")
        return jsonify({"ok": True,
                        "message": f"已合并：#{old_id} → #{new_id}（人工数据已迁移，旧记录已删除）"})

    @app.route("/api/recover_dismiss", methods=["POST"])
    def api_recover_dismiss():
        """忽略待确认项（不合并，新目录保持独立记录）。"""
        try:
            new_id = int(request.form.get("new_id") or 0)
        except ValueError:
            return jsonify({"ok": False, "message": "id 无效"}), 400
        recovery_mod.queue_remove(new_id)
        oplog.log("RECOVER", f"忽略待确认找回 #{new_id}")
        return jsonify({"ok": True, "message": "已忽略，该目录保持独立记录"})

    @app.route("/api/trash_restore", methods=["POST"])
    def api_trash_restore():
        """回收站撤销（TCY 2026-12-05）：目录回原路径+库内记录按原 id 插回。"""
        tid = request.form.get("id") or ""
        try:
            orig = trash_mod.restore(tid, db)
        except ValueError as e:
            return jsonify({"ok": False, "message": str(e)}), 400
        oplog.log("TRASH", f"恢复回收站项：{orig}")
        return jsonify({"ok": True, "message": f"已恢复目录与库内记录：{orig}"})

    @app.route("/api/delete_status")
    def api_delete_status():
        """删除任务进度轮询（TCY 2026-12-05）：?id=xx 查单个；无参=最近一条（刷新恢复）。"""
        tid = request.args.get("id") or ""
        t = _delete_runner.status(tid) if tid else _delete_runner.latest()
        if not t:
            return jsonify({"ok": True, "task": None})
        return jsonify({"ok": True, "task": t})

    @app.route("/api/trash_purge", methods=["POST"])
    def api_trash_purge():
        tid = request.form.get("id") or ""
        # TCY 2026-12-05：日志显示对象名而非纯数字 tid（purge 后 index 删掉取不到，先取）
        it = next((x for x in trash_mod.list_items() if x["id"] == tid), None)
        name = (it.get("folder_name") or it.get("orig_path") or tid) if it else tid
        try:
            trash_mod.purge(tid)
        except ValueError as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400
        oplog.log("TRASH", f"彻底删除回收站项：{name}")
        return jsonify({"ok": True, "message": "已彻底删除（不可恢复）"})

    @app.route("/api/trash_purge_all", methods=["POST"])
    def api_trash_purge_all():
        from tgl.core import image_trash, video_trash
        count = 0
        errors = []
        for label, action in (("游戏", lambda: trash_mod.purge_all()),
                              ("视频", lambda: video_trash.purge_all(vdb)),
                              ("图片", lambda: image_trash.purge_all(idb, bdb))):
            try:
                count += action()
            except Exception as exc:
                errors.append(f"{label}：{exc}")
        oplog.log("TRASH", f"清空回收站 {count} 项；错误 {len(errors)}")
        if errors:
            return jsonify({"ok": False, "count": count,
                            "message": f"已清理 {count} 项，部分未完成：" + "；".join(errors)}), 400
        return jsonify({"ok": True, "message": f"已清空回收站（{count} 项，不可恢复）"})

    @app.route("/api/image_trash_restore", methods=["POST"])
    def api_image_trash_restore():
        from tgl.core import image_trash
        try:
            path = image_trash.restore(request.form.get("id") or "", idb, bdb)
        except ValueError as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400
        oplog.log("IMAGE-TRASH", f"恢复图片/书籍与记录：{path}")
        return jsonify({"ok": True, "message": f"已恢复文件与库内记录：{path}"})

    @app.route("/api/image_trash_purge", methods=["POST"])
    def api_image_trash_purge():
        from tgl.core import image_trash
        tid = request.form.get("id") or ""
        try:
            item = next((entry for entry in image_trash.list_items() if entry["id"] == tid), None)
            if item:
                if item["target"] == "image":
                    image_thumb_runner.cancel(int(item["item_id"]))
                else:
                    book_cover_runner.cancel(int(item["item_id"]))
                    for member in item.get("members") or []:
                        image_thumb_runner.cancel(int(member["id"]))
            image_trash.purge(tid, idb, bdb)
        except ValueError as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400
        oplog.log("IMAGE-TRASH", f"彻底删除图片/书籍回收站项：{tid}")
        return jsonify({"ok": True, "message": "已彻底删除文件、个人资料、合集关联与工具派生缓存（不可恢复）"})

    @app.route("/api/video_trash_restore", methods=["POST"])
    def api_video_trash_restore():
        from tgl.core import video_trash
        try:
            path = video_trash.restore(request.form.get("id") or "", vdb)
        except ValueError as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400
        oplog.log("VIDEO-TRASH", f"恢复视频与记录：{path}")
        return jsonify({"ok": True, "message": f"已恢复视频与库内记录：{path}"})

    @app.route("/api/video_trash_purge", methods=["POST"])
    def api_video_trash_purge():
        from tgl.core import video_trash
        tid = request.form.get("id") or ""
        try:
            video_trash.purge(tid, vdb)
        except ValueError as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400
        oplog.log("VIDEO-TRASH", f"彻底删除视频回收站项：{tid}")
        return jsonify({"ok": True, "message": "已彻底删除视频及关联记录（不可恢复）"})

    @app.route("/scan/start", methods=["POST"])
    def scan_start():
        force = request.form.get("force") == "1"
        confirmed = request.form.get("confirm") == "1"
        warnings = [w for w in (scan_scope_warning(r)
                                for r in ScanRunner._roots_of(settings)) if w]
        warn = "\n".join(warnings)
        if warn and not confirmed:
            return jsonify({"ok": False, "need_confirm": True, "message": warn})
        started = _scan_runner.start(force=force)
        return jsonify({"ok": started, "message": "" if started else "扫描已在进行"})

    @app.route("/scan/stop", methods=["POST"])
    def scan_stop():
        _scan_runner.stop()
        return jsonify({"ok": True})

    @app.route("/api/upload_cover/<int:game_id>", methods=["POST"])
    def api_upload_cover(game_id: int):
        """用户拖图上传封面（TCY 2026-11-30）：图片落工具目录 covers/，游戏目录零产物。

        安全：扩展名白名单 + 大小上限 10MB + 服务端生成文件名（用户文件名不落盘）。
        """
        import re as _re
        g = db.get_game(game_id)
        if not g:
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        f = request.files.get("file")
        if not f or not f.filename:
            return jsonify({"ok": False, "message": "未收到图片文件"}), 400
        ext = os.path.splitext(f.filename)[1].lower()
        if ext not in covers.IMAGE_EXTS:
            return jsonify({"ok": False,
                            "message": f"仅支持图片格式：{'/'.join(covers.IMAGE_EXTS)}"}), 400
        blob = f.read()
        if len(blob) > 10 * 1024 * 1024:
            return jsonify({"ok": False, "message": "图片超过 10MB 上限"}), 400
        if not blob[:8]:
            return jsonify({"ok": False, "message": "空文件"}), 400
        code = (g.get("primary_code") or
                (g.get("codes") or {}).get("dlsite", [""])[0] or "cover")
        safe_code = _re.sub(r"[^A-Za-z0-9_-]", "_", code)
        # TCY 2026-12-04 原则（TCY 拍板）：工具产生的文件统一存工具 covers/，永不写入游戏目录
        # （写入会改 dir_mtime 误触发重扫 + 污染原始目录）。image_dir_manual 只作「读取来源」
        # （从哪读图展示），不作「写入目的地」——读取与写入分离，写入永远走 covers/。
        cover_dir = data_file("covers")   # 统一存工具目录
        os.makedirs(cover_dir, exist_ok=True)
        save_path = os.path.join(cover_dir, f"{safe_code}_up{int(time.time())}{ext}")
        with open(save_path, "wb") as out:
            out.write(blob)
        # TCY 2026-12-04：入 covers/ 自动压缩（长边≤1600/JPEG82），控制导出体积
        covers.compress_image_file(save_path)
        _replace_cover(game_id, save_path)  # 换封面即清理旧图（项3 B 模型）
        oplog.log("COVER-UP", f"#{game_id} 上传封面 {len(blob)}B → {save_path}")
        return jsonify({"ok": True, "cover": save_path,
                        "message": "✓ 封面已上传并设置"})

    def _cleanup_cover_file(cover_path: str, keep_game_id: int | None = None):
        """删除记录后清理工具目录 covers/ 下的孤立封面文件。

        仅删 covers/ 内的文件；其他游戏仍引用同一路径时不删。
        """
        if not cover_path:
            return
        cover_dir = os.path.realpath(data_file("covers"))
        real = os.path.realpath(cover_path)
        if os.path.dirname(real) != cover_dir:
            return   # 游戏目录内的封面随目录走，不管
        still_used = any(
            g["cover_path"] == cover_path
            for g in db.list_games() if g["id"] != keep_game_id)
        if not still_used:
            try:
                os.remove(real)
            except OSError:
                pass

    def _replace_cover(game_id: int, new_path: str):
        """换封面即清理旧图（TCY 2026-12-04 项3 拍板 B 单一封面模型）：
        设置新封面后，删除 covers/ 内不再被引用的旧封面文件，防无限累积。
        游戏目录/自定义目录的原始图不动（那是用户文件）；只清理工具 covers/ 孤儿。"""
        old = db.get_game(game_id)
        old_path = (old.get("cover_path") or "") if old else ""
        db.set_cover(game_id, new_path)
        # 旧路径与新路径不同才清理（同路径覆盖写不删）
        if old_path and os.path.realpath(old_path) != os.path.realpath(new_path):
            _cleanup_cover_file(old_path, keep_game_id=game_id)

    @app.route("/api/delete/<int:game_id>", methods=["POST"])
    def api_delete(game_id: int):
        g = db.get_game(game_id)
        if not g:
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        # TCY 2026-12-05：可选连带删除磁盘游戏目录（默认不勾，高危险）。
        # 安全边界：仅生效扫描根内、非根本身、真实存在的目录；先删文件成功才删记录。
        delete_files = request.form.get("delete_files") == "1"
        if delete_files:
            target = os.path.realpath(launcher_mod._effective_root(g))
            roots = [os.path.realpath(r) for r in _scan_runner._roots()]
            if not os.path.isdir(target):
                return jsonify({"ok": False,
                                "message": "目录不存在（虚拟/已缺失记录），无法连带删文件，请改用只删记录"}), 400
            if not any(pathguard.path_within(target, r) and target != r for r in roots):
                return jsonify({"ok": False,
                                "message": "安全拦截：目标不在扫描根内或为根本身，拒绝删除"}), 400
            # TCY 2026-12-05：大文件改后台任务（同盘 rename 秒完，跨盘 copy 有进度），
            # 前端轮询 /api/delete_status；刷新页面可恢复，进程中断标记 interrupted。
            task_id = _delete_runner.start(g, target)
            return jsonify({"ok": True, "async": True, "task_id": task_id,
                            "message": "删除任务已开始，进度见下方提示"})
        ok = db.delete_game(game_id)
        if ok:
            _cleanup_cover_file(g.get("cover_path", ""), keep_game_id=game_id)
            msg = f"已删除记录「{g['folder_name']}」"
            msg += "（磁盘目录已移入回收站，设置页可恢复）" if delete_files else "（磁盘文件未动）"
            return jsonify({"ok": True, "message": msg})
        return jsonify({"ok": False, "message": "删除失败"}), 500

    @app.route("/api/cleanup_missing", methods=["POST"])
    def api_cleanup_missing():
        missing_games = [g for g in db.list_games()
                         if g["status"] == "missing"]
        covers_used = {g["cover_path"] for g in missing_games
                       if g.get("cover_path")}
        n = db.delete_all_missing()
        # 批量删完后统一清孤儿封面（已无任何记录引用的 covers/ 文件）
        cover_dir = os.path.realpath(data_file("covers"))
        all_cover_paths = {g.get("cover_path", "") for g in db.list_games()}
        removed = 0
        for p in covers_used:
            real = os.path.realpath(p)
            if p in all_cover_paths or os.path.dirname(real) != cover_dir:
                continue
            try:
                os.remove(real)
                removed += 1
            except OSError:
                pass
        oplog.log("CLEANUP-MISSING", f"清理 {n} 条缺失记录："
                 + ("；".join(g["folder_name"] for g in missing_games) if missing_games else "无")
                 + (f"；孤儿封面 {removed} 个" if removed else ""))
        return jsonify({"ok": True,
                        "message": f"已清理 {n} 条缺失记录" + (f"，删除孤立封面 {removed} 个" if removed else "")})

    def _orphan_covers():
        """扫描工具 covers/ 目录，返回未被任何游戏记录引用的封面文件路径列表（绝对路径）。"""
        cover_dir = os.path.realpath(data_file("covers"))
        if not os.path.isdir(cover_dir):
            return []
        used = {os.path.realpath(g["cover_path"]) for g in db.list_games()
                if g.get("cover_path")}
        out = []
        for fn in os.listdir(cover_dir):
            fp = os.path.join(cover_dir, fn)
            if not os.path.isfile(fp):
                continue
            if os.path.realpath(fp) not in used:
                out.append(fp)
        return out

    @app.route("/api/orphan_covers", methods=["GET"])
    def api_orphan_covers_preview():
        """预览无引用封面（TCY 2026-12-04 项3）：列出数量+总大小，供确认后清理。"""
        files = _orphan_covers()
        total = sum(os.path.getsize(f) for f in files if os.path.isfile(f))
        return jsonify({"ok": True, "count": len(files),
                        "bytes": total,
                        "names": [os.path.basename(f) for f in files][:50]})

    @app.route("/api/orphan_covers/clean", methods=["POST"])
    def api_orphan_covers_clean():
        """清理无引用封面（TCY 2026-12-04 项3）：删工具 covers/ 内没被任何记录引用的文件。"""
        files = _orphan_covers()
        removed, freed = 0, 0
        for f in files:
            try:
                freed += os.path.getsize(f)
                os.remove(f)
                removed += 1
            except OSError:
                pass
        oplog.log("CLEANUP-ORPHAN-COVER", f"清理无引用封面 {removed} 个，释放 {freed}B")
        return jsonify({"ok": True, "count": removed, "bytes": freed,
                        "message": f"已清理 {removed} 个无引用封面，释放 {freed // 1048576}MB"})

    @app.route("/scan/events")
    def scan_events():
        def gen():
            import time
            while True:
                for ev in _scan_runner.drain():
                    yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                if not _scan_runner.running:
                    yield "data: {\"type\": \"idle\"}\n\n"
                    break
                time.sleep(0.4)
        return Response(gen(), mimetype="text/event-stream")

    @app.route("/api/rating/<int:game_id>", methods=["POST"])
    def api_rating(game_id: int):
        if not db.get_game(game_id):
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        try:
            rating = int(request.form.get("rating", 0))
            if not 0 <= rating <= 5:
                return jsonify({"ok": False, "message": "评分需在 0-5"}), 400
            db.set_rating(game_id, rating)
            return jsonify({"ok": True})
        except ValueError:
            return jsonify({"ok": False, "message": "评分需为数字"}), 400

    @app.route("/api/notes/<int:game_id>", methods=["POST"])
    def api_notes(game_id: int):
        if not db.get_game(game_id):
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        db.set_notes(game_id, request.form.get("notes", ""))
        return jsonify({"ok": True})

    @app.route("/api/launch/<int:game_id>", methods=["POST"])
    def api_launch(game_id: int):
        g = db.get_game(game_id)
        if not g:
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        g["game_root"] = launcher_mod._effective_root(g)
        if not request.form.get("exe") and not (g.get("exe_candidates") or []):
            # 旧记录候选为空：实时扫描兜底并写回，下次启动直接可用
            from tgl.core.scanner import _exe_candidates
            root = g.get("game_root") or g["path"]
            if root and os.path.isdir(root):
                cands = _exe_candidates(root)
                if cands:
                    db._set(g["id"], exe_candidates=json.dumps(cands))
        # B 边界（TCY 2026-12-01）：同款已在运行中禁止二次启动——
        # steam 式单款单实例；多款异游戏各自可开（字典+独立线程天然支持）
        try:
            if launcher_mod.is_running(game_id):
                return jsonify({"ok": False,
                                "message": "该游戏已在运行中（时长统计进行中），先关闭再启动"}), 409
            def on_running(proc):
                db.record_play(game_id)
                oplog.log("LAUNCH", f"游戏 #{game_id} 真实进程已连接，开始计时")
                _start_watch(game_id, proc)

            force_native = request.form.get("native") == "1"
            steam_request = launcher_mod.effective_launch_mode(g) == "steam" and not force_native
            detail = launcher_mod.launch(g, settings, request.form.get("exe") or None,
                                        on_process=on_running if steam_request else None,
                                        force_native=force_native)
            oplog.log("LAUNCH", f"启动游戏 #{game_id}：{detail}")
            # Steam 官方启动先请求客户端，找到真实游戏进程才计次数与时长。
            # HTML 没有可跟踪的游戏进程：只记一次运行，不计浏览器时长。
            if launcher_mod.take_untracked_launch(game_id):
                db.record_play(game_id)
            else:
                proc = launcher_mod.get_tracked(game_id)
                if proc is not None:
                    db.record_play(game_id)
                    _start_watch(game_id, proc)
            return jsonify({"ok": True, "message": detail})
        except launcher_mod.LaunchError as e:
            oplog.log("LAUNCH", f"启动失败 #{game_id}：{e}")
            return jsonify({"ok": False, "message": str(e)}), 400
        except Exception as e:
            import traceback
            oplog.log("LAUNCH", "异常 " + traceback.format_exc().replace("\n", " | ")[:800])
            return jsonify({"ok": False, "message": f"启动异常：{e}"}), 500

    @app.route("/api/open_folder/<int:game_id>", methods=["POST"])
    def api_open_folder(game_id: int):
        """资源管理器打开游戏目录（仅限游戏目录本身）。"""
        g = db.get_game(game_id)
        if not g:
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        try:
            if sys.platform == "win32":
                os.startfile(g["path"])  # noqa: S606 — 仅系统资源管理器
                return jsonify({"ok": True})
            return jsonify({"ok": False, "message": "仅 Windows 支持资源管理器打开"}), 400
        except OSError as e:
            return jsonify({"ok": False, "message": str(e)}), 500

    @app.route("/api/diagnose/<int:game_id>")
    def api_diagnose(game_id: int):
        """启动诊断：全深度 exe 清单 + 顶层文件概览，用于排查打不开的问题。"""
        g = db.get_game(game_id)
        if not g:
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        path = launcher_mod._effective_root(g)
        all_exes, top_files = [], []
        try:
            for dirpath, dirnames, filenames in os.walk(path):
                depth = dirpath[len(path):].count(os.sep)
                for f in filenames:
                    rel = os.path.relpath(os.path.join(dirpath, f), path)
                    if f.lower().endswith(".exe"):
                        all_exes.append(rel)
                    if depth == 0:
                        top_files.append(f)
        except OSError as e:
            return jsonify({"ok": False, "message": str(e)}), 500
        return jsonify({"ok": True, "all_exes": all_exes[:40],
                        "exe_count": len(all_exes),
                        "top_files": top_files[:40]})

    @app.route("/api/root_override/<int:game_id>", methods=["POST"])
    def api_root_override(game_id: int):
        """手动指定游戏根目录（内层多版本并存场景）；空 = 恢复自动。"""
        g = db.get_game(game_id)
        if not g:
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        root = request.form.get("root", "")
        if root:
            full = os.path.normpath(os.path.join(g["path"], root))
            # B2（外部审查）：旧 startswith 字符串前缀校验可被兄弟目录前缀绕过
            # （game1 vs game10\evil），换 pathguard 做 pathname 级边界判断
            if not pathguard.path_within(full, g["path"]):
                return jsonify({"ok": False, "message": "根目录必须在游戏目录内"}), 400
            if not os.path.isdir(full):
                return jsonify({"ok": False, "message": "目录不存在"}), 400
            db.set_root_override(game_id, root)
            oplog.log("ROOT-SET", f"#{game_id} 根目录 → {root}")
            return jsonify({"ok": True, "message": f"游戏根目录已设为 {root}（重开详情页生效）"})
        db.set_root_override(game_id, "")
        return jsonify({"ok": True, "message": "已恢复自动识别的根目录"})

    @app.route("/api/image_dir/<int:game_id>", methods=["POST"])
    def api_image_dir(game_id: int):
        """手写图片目录（TCY 2026-12-03 FB8）：覆盖详情页九宫格图片来源；空=恢复自动扫描。"""
        g = db.get_game(game_id)
        if not g:
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        image_dir = (request.form.get("image_dir") or "").strip()
        if image_dir:
            if not os.path.isabs(image_dir):
                return jsonify({"ok": False, "message": "请填绝对路径（如 G:\\Games\\xxx\\CG）"}), 400
            full = os.path.normpath(image_dir)
            if not os.path.isdir(full):
                return jsonify({"ok": False, "message": "目录不存在"}), 400
            db.set_image_dir_manual(game_id, full)
            oplog.log("IMGDIR-SET", f"#{game_id} 图片目录 → {full}")
            return jsonify({"ok": True, "message": f"图片目录已设为 {full}（重开详情页生效）"})
        db.set_image_dir_manual(game_id, "")
        oplog.log("IMGDIR-CLEAR", f"#{game_id} 图片目录恢复自动扫描")
        return jsonify({"ok": True, "message": "已恢复自动扫描图片目录"})

    @app.route("/api/pick_image_dir", methods=["POST"])
    def api_pick_image_dir():
        """弹系统目录选择对话框选图片目录（TCY 2026-12-03 FB8）：本地 Flask 应用用 tkinter
        askdirectory 起原生窗口，选中返回绝对路径填进输入框，避免手打长路径。
        浏览器拿不到目录绝对路径（安全限制），故由后端调本地 GUI。"""
        try:
            import tkinter as tk
            from tkinter import filedialog
            root = tk.Tk()
            root.withdraw()                # 隐藏主窗口
            root.attributes("-topmost", True)  # 置顶，避免被浏览器挡住
            sel = filedialog.askdirectory(title="选择图片目录")
            root.destroy()
            if sel:
                return jsonify({"ok": True, "path": os.path.normpath(sel)})
            return jsonify({"ok": False, "message": "已取消选择"})
        except Exception as e:  # tkinter 不可用/无显示环境等
            return jsonify({"ok": False, "message": f"无法打开目录选择窗口：{e}"}), 500

    @app.route("/api/shutdown", methods=["POST"])
    def api_shutdown():
        latest_delete = _delete_runner.latest()
        if latest_delete and latest_delete.get("state") in {"pending", "running"}:
            return jsonify({"ok": False,
                            "message": "删除任务正在移动文件，请等待完成后再退出，避免跨盘复制中断"}), 409
        # Werkzeug 已移除 request.environ 的 shutdown 回调。先通知可取消
        # 任务收尾，再退出本机进程；硬退出只作为最后的进程退出手段。
        _scan_runner.stop()
        _video_scan_runner.stop()
        image_scan_runner.stop()
        video_batch_scraper.stop()
        if _batch_runner:
            _batch_runner.stop()
        video_proxy_runner.cancel_all()
        video_timestamps_runner.cancel_all()
        oplog.log("SHUTDOWN", "已请求扫描/批量任务/代理转码停止，服务即将退出")
        threading.Timer(1.5, lambda: os._exit(0)).start()
        return jsonify({"ok": True, "message": "TGL 正在退出；后台任务已收到停止请求"})

    @app.route("/api/cover_from_dlsite/<int:game_id>", methods=["POST"])
    def api_cover_from_dlsite(game_id: int):
        """DLsite 官方封面下载，统一落盘到工具目录 covers/（TCY 2026-11-30 定）。"""
        g = db.get_game(game_id)
        if not g:
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        meta = {}
        try:
            meta = json.loads(g.get("dlsite_meta") or "{}")
        except ValueError:
            pass
        url = meta.get("cover_url")
        if not url:
            if meta:
                return jsonify({"ok": False,
                                "message": "该作品元数据里没有官方封面地址（旧式/受限页面拿不到图），只能用目录内图片当封面"}), 400
            return jsonify({"ok": False, "message": "先抓取 DLsite 信息"}), 400
        fetcher = dlsite_mod.DLsiteFetcher(
            cookie=settings.get("dlsite_cookie") or "",
            proxy=settings.get("proxy") or "")
        code = (g.get("codes") or {}).get("dlsite", [""])[0] or "cover"
        cover_dir = data_file("covers")     # 统一存工具目录（TCY 2026-11-30 定：游戏目录不存工具产物）
        os.makedirs(cover_dir, exist_ok=True)
        save_path = os.path.join(cover_dir, f"{code}.jpg")
        if dlsite_mod.DLsiteFetcher.download_cover(fetcher, url, save_path):
            covers.compress_image_file(save_path)  # TCY 2026-12-04：入 covers/ 自动压缩控体积
            _replace_cover(game_id, save_path)  # 换封面即清理旧图（项3 B 模型）
            oplog.log("COVER-DL", f"封面已存游戏目录 [{code}]：{save_path}")
            return jsonify({"ok": True, "cover": save_path})
        oplog.log("COVER-DL", f"下载失败 [{code}]")
        return jsonify({"ok": False, "message": "封面下载失败"}), 502

    @app.route("/api/exe_override/<int:game_id>", methods=["POST"])
    def api_exe_override(game_id: int):
        if not db.get_game(game_id):
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        db.set_exe_override(game_id, request.form.get("exe", ""))
        return jsonify({"ok": True})

    @app.route("/api/launch_mode/<int:game_id>", methods=["POST"])
    def api_launch_mode(game_id: int):
        if not db.get_game(game_id):
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        mode = request.form.get("mode", "direct")
        try:
            db.set_launch_mode(game_id, mode)
            return jsonify({"ok": True})
        except AssertionError:
            return jsonify({"ok": False, "message": "mode 需为 steam/direct/mtool/mtool_manual"}), 400

    @app.route("/api/fetch/<int:game_id>", methods=["POST"])
    def api_fetch(game_id: int):
        g = db.get_game(game_id)
        if not g:
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        requested_code = str((request.get_json(silent=True) or {}).get("code") or "").strip().upper()
        codes = (g.get("codes") or {}).get("dlsite") or []
        if requested_code:
            import re as _re
            if not _re.fullmatch(r"[A-Z]+\d+", requested_code):
                return jsonify({"ok": False, "message": "DLsite 作品号格式不正确"}), 400
            codes = [requested_code]
        if not codes:
            return jsonify({"ok": False, "message": "此游戏无 DLsite 番号"}), 400
        fetcher = dlsite_mod.DLsiteFetcher(
            cookie=settings.get("dlsite_cookie") or "",
            proxy=settings.get("proxy") or "")
        merged = None
        for code in codes[:2]:
            meta = dlsite_mod.fetch_with_cache(
                fetcher, code, data_file("dlsite_cache.json"),
                force=bool(request.form.get("force")))
            if meta:
                merged = meta
                break
        if not merged:
            err = getattr(fetcher, "last_error", "") or "未知"
            return jsonify({"ok": False,
                            "message": f"抓取失败（{err}）。留空可稍后重试；频繁 404/重定向多为出口节点被限，换节点再试"})
        # 单款、批量及所有平台共用同一套有效标签，保留手写值并累加去重。
        if requested_code:
            all_codes = dict(g.get("codes") or {})
            dlsite_codes = list(all_codes.get("dlsite") or [])
            if requested_code not in dlsite_codes:
                dlsite_codes.append(requested_code)
            all_codes["dlsite"] = dlsite_codes
            db._set(game_id, codes=json.dumps(all_codes, ensure_ascii=False))
        result = {"tags_added": db.merge_fetched_tags(game_id, merged.get("tags") or [])}
        db.set_dlsite_meta(game_id, merged)
        db.update_site_rating(game_id, merged)  # V04：DLsite 评分汇聚到站点评分列
        if not g.get("platform"):
            db._set(game_id, platform="dlsite")
        # P1-标题（论坛反馈②）：DLsite 官方名回填 title 列（title_manual 手写优先展示，不受影响）
        if merged.get("title"):
            db._set(game_id, title=merged["title"])
        oplog.log("DLSITE-FETCH-SAVE", "元数据汇总至 dlsite_cache.json（统一文件，不再写游戏目录）")
        oplog.log("DLSITE-FETCH", f"抓取成功 [{codes[0]}] 新标签: {result['tags_added'] or '无'}")

        # 单款抓取后自动下载官方封面（TCY 2026-11-30：单款低频可接受；批量不加——避免加深风控）
        # 守则：仅当当前封面不是 covers/ 内的既定封面（用户上传的 _up 文件/已有官方图）时才覆盖；
        #       游戏目录内自动/手动选的图允许被更漂亮的官方图替换。失败不影响抓取结果。
        cover_url = merged.get("cover_url") or ""
        cur_cover = g.get("cover_path") or ""
        cur_in_covers = os.path.realpath(cur_cover).startswith(
            os.path.realpath(data_file("covers")) + os.sep) if cur_cover else False
        if cover_url and not cur_in_covers:
            try:
                cdir = data_file("covers")
                os.makedirs(cdir, exist_ok=True)
                save_path = os.path.join(cdir, f"{codes[0]}.jpg")
                if dlsite_mod.DLsiteFetcher.download_cover(fetcher, cover_url, save_path):
                    covers.compress_image_file(save_path)  # TCY 2026-12-04：入 covers/ 自动压缩控体积
                    _replace_cover(game_id, save_path)  # 换封面即清理旧图（项3 B 模型）
                    oplog.log("COVER-AUTO", f"#{game_id} 抓取后自动下载官方封面 [{codes[0]}]")
            except Exception as e:
                oplog.log("COVER-AUTO", f"#{game_id} 自动封面失败（不影响抓取）：{e}")

        return jsonify({"ok": True, "meta": merged,
                        "tags_added": result["tags_added"]})

    # ── 多平台抓取 API（TCY 2026-12-05 方案书） ──
    from tgl.core.fetchers import fetch_game
    from tgl.core.fetchers.fanza_fetcher import FanzaFetcher

    @app.route("/api/fanza_manual/<int:game_id>", methods=["POST"])
    def api_fanza_manual(game_id: int):
        """FANZA 手动输入保存（自动抓取已放弃，TCY 拍板）。"""
        g = db.get_game(game_id)
        if not g:
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        data = request.get_json() or {}
        f = FanzaFetcher()
        ok, err = f.validate_manual_input(data)
        if not ok:
            return jsonify({"ok": False, "message": err}), 400
        meta = f.normalize_manual_input(data)
        db._set(game_id, fanza_meta=json.dumps(meta, ensure_ascii=False))
        db.merge_fetched_tags(game_id, meta.get("tags") or [])
        if not g.get("platform"):
            db._set(game_id, platform="fanza")
        oplog.log("FANZA-MANUAL", f"#{game_id} 手动输入 FANZA 信息：{meta.get('title', '')}")
        # 封面下载（如有 URL）
        cover_url = meta.get("cover_url")
        if cover_url:
            try:
                cdir = data_file("covers")
                os.makedirs(cdir, exist_ok=True)
                save_path = os.path.join(cdir, f"fanza_{game_id}.jpg")
                import requests as _req
                r = _req.get(cover_url, timeout=15, stream=True)
                if r.status_code == 200:
                    with open(save_path, "wb") as f2:
                        for chunk in r.iter_content(8192):
                            f2.write(chunk)
                    covers.compress_image_file(save_path)
                    _replace_cover(game_id, save_path)
            except Exception as e:
                oplog.log("FANZA-COVER", f"#{game_id} 封面下载失败（不影响保存）：{e}")
        return jsonify({"ok": True, "message": "FANZA 信息已保存"})

    @app.route("/api/steam_fetch/<int:game_id>", methods=["POST"])
    def api_steam_fetch(game_id: int):
        """Steam 单款抓取（Storefront API）。"""
        g = db.get_game(game_id)
        if not g:
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        data = request.get_json() or {}
        appid = (data.get("appid") or "").strip()
        if not appid.isdigit():
            return jsonify({"ok": False, "message": "Steam AppID 应为纯数字"}), 400
        result = fetch_game("steam", appid)
        if not result.ok:
            return jsonify({"ok": False,
                            "message": f"{result.error or '抓取失败'}；未保存，番号与平台未改动"}), 400
        meta = result.meta
        # codes 同步（TCY 2026-12-06 实机案例6：目录名有 AppID 但 extract_codes 未识别时补录）
        codes = g.get("codes") or {}
        steam_list = list(codes.get("steam") or [])
        if appid not in steam_list:
            steam_list.append(appid)
            codes["steam"] = steam_list
        db._set(game_id, codes=json.dumps(codes, ensure_ascii=False),
                steam_meta=json.dumps(meta, ensure_ascii=False))
        db.merge_fetched_tags(game_id, meta.get("tags") or [])
        db.update_site_rating(game_id, meta)  # V04：Steam 好评率汇聚到站点评分列
        # platform 不再被覆盖（TCY 2026-12-06 多平台并存：platform=主显示平台由用户切换/默认优先级）
        if not g.get("platform"):
            db._set(game_id, platform="steam")
        oplog.log("STEAM-FETCH", f"#{game_id} 抓取 Steam [{appid}]：{meta.get('title', '')}")
        # 封面下载
        cover_url = meta.get("cover_url")
        if cover_url:
            try:
                cdir = data_file("covers")
                os.makedirs(cdir, exist_ok=True)
                save_path = os.path.join(cdir, f"steam_{appid}.jpg")
                import requests as _req
                r = _req.get(cover_url, timeout=15, stream=True)
                if r.status_code == 200:
                    with open(save_path, "wb") as f2:
                        for chunk in r.iter_content(8192):
                            f2.write(chunk)
                    covers.compress_image_file(save_path)
                    _replace_cover(game_id, save_path)
            except Exception as e:
                oplog.log("STEAM-COVER", f"#{game_id} 封面下载失败（不影响抓取）：{e}")
        return jsonify({"ok": True, "message": f"Steam 信息已保存：{meta.get('title', '')}"})

    @app.route("/api/game_identify/<int:game_id>", methods=["POST"])
    def api_game_identify(game_id: int):
        """无番号游戏跨平台候选识别；只读搜索，确认前绝不写库。"""
        g = db.get_game(game_id)
        if not g:
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        data = request.get_json() or {}
        title = (data.get("title") or "").strip()
        circle = (data.get("circle") or "").strip()
        if not title:
            return jsonify({"ok": False, "message": "请输入作品标题"}), 400
        platforms = data.get("platforms") or ["dlsite", "steam", "vndb"]
        platforms = [p for p in platforms if p in {"dlsite", "steam", "vndb"}]
        if not platforms:
            return jsonify({"ok": False, "message": "没有可搜索的平台；FANZA 请使用手动输入"}), 400
        from concurrent.futures import ThreadPoolExecutor
        from tgl.core.game_identify import score_candidate, search_dlsite, search_steam

        def _vndb():
            result = fetch_game("vndb", "search", search_title=title)
            if not result.ok:
                raise RuntimeError(result.error or "VNDB 搜索失败")
            out = []
            for meta in result.meta.get("matches") or []:
                titles = meta.get("title_variants") or [meta.get("title") or ""]
                developers = (meta.get("developers") or []) + (meta.get("developers_original") or [])
                out.append({**meta, "platform": "vndb", "meta": meta,
                            **score_candidate(title, circle, titles, developers)})
            return out

        def _dlsite():
            fetcher = dlsite_mod.DLsiteFetcher(
                cookie=settings.get("dlsite_cookie") or "",
                proxy=settings.get("proxy") or "")
            out = []
            for candidate in search_dlsite(title, fetcher):
                out.append({**candidate,
                            **score_candidate(title, circle, [candidate["title"]],
                                              candidate.get("developers") or [])})
            return out

        def _steam():
            candidates = search_steam(title, settings.get("proxy") or "")
            # 搜索页没有开发商；填写社团时只对前 3 个候选补详情，避免整页逐个请求。
            if circle:
                for candidate in candidates[:3]:
                    detail = fetch_game("steam", candidate["appid"])
                    if detail.ok:
                        candidate["developers"] = detail.meta.get("developers") or []
                        candidate["meta"] = detail.meta
            return [{**candidate,
                     **score_candidate(title, circle, [candidate["title"]],
                                       candidate.get("developers") or [])}
                    for candidate in candidates]

        functions = {"vndb": _vndb, "dlsite": _dlsite, "steam": _steam}
        results, errors = [], {}
        with ThreadPoolExecutor(max_workers=len(platforms)) as pool:
            futures = {platform: pool.submit(functions[platform]) for platform in platforms}
            for platform, future in futures.items():
                try:
                    results.extend(future.result())
                except Exception as exc:
                    errors[platform] = str(exc)[:200]
        results.sort(key=lambda item: (-float(item.get("confidence") or 0),
                                       item.get("platform") or "", item.get("title") or ""))
        return jsonify({"ok": True, "count": len(results), "results": results,
                        "errors": errors,
                        "manual_only": {"fanza": "FANZA 仍需账号登录，使用下方手动输入"},
                        "message": f"找到 {len(results)} 个候选；请核对标题与社团后逐条确认"})

    @app.route("/api/vndb_search/<int:game_id>", methods=["POST"])
    def api_vndb_search(game_id: int):
        """VNDB 标题搜索（返回候选列表供用户选择）。"""
        g = db.get_game(game_id)
        if not g:
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        data = request.get_json() or {}
        title = (data.get("title") or "").strip()
        if not title:
            return jsonify({"ok": False, "message": "请输入作品标题"}), 400
        result = fetch_game("vndb", "search", search_title=title)
        if not result.ok:
            return jsonify({"ok": False, "message": result.error or "搜索失败"}), 400
        matches = result.meta.get("matches", [])
        return jsonify({"ok": True, "count": len(matches), "matches": matches})

    @app.route("/api/vndb_bind/<int:game_id>", methods=["POST"])
    def api_vndb_bind(game_id: int):
        """VNDB 绑定（用户从候选列表选择一条绑定）。"""
        g = db.get_game(game_id)
        if not g:
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        data = request.get_json() or {}
        meta = data.get("meta")
        if not meta or not meta.get("title"):
            return jsonify({"ok": False, "message": "无效的 VNDB 数据"}), 400
        db._set(game_id, vndb_meta=json.dumps(meta, ensure_ascii=False))
        db.merge_fetched_tags(game_id, meta.get("tags") or [])
        db.update_site_rating(game_id, meta)  # V04：VNDB 评分汇聚到站点评分列
        if not g.get("platform"):
            db._set(game_id, platform="vndb")
        oplog.log("VNDB-BIND", f"#{game_id} 绑定 VNDB：{meta.get('title', '')}")
        # 封面下载
        cover_url = meta.get("cover_url")
        if cover_url:
            try:
                cdir = data_file("covers")
                os.makedirs(cdir, exist_ok=True)
                save_path = os.path.join(cdir, f"vndb_{game_id}.jpg")
                import requests as _req
                r = _req.get(cover_url, timeout=15, stream=True)
                if r.status_code == 200:
                    with open(save_path, "wb") as f2:
                        for chunk in r.iter_content(8192):
                            f2.write(chunk)
                    covers.compress_image_file(save_path)
                    _replace_cover(game_id, save_path)
            except Exception as e:
                oplog.log("VNDB-COVER", f"#{game_id} 封面下载失败（不影响绑定）：{e}")
        return jsonify({"ok": True, "message": "VNDB 数据已绑定"})

    def _get_batch_runner():
        nonlocal _batch_runner
        if _batch_runner is None:
            _batch_runner = BatchFetchRunner(
                db, settings,
                lambda: dlsite_mod.DLsiteFetcher(
                    cookie=settings.get("dlsite_cookie") or "",
                    proxy=settings.get("proxy") or ""),
                data_file)
        return _batch_runner

    @app.route("/api/set_code/<int:game_id>", methods=["POST"])
    def api_set_code(game_id: int):
        """手动补录 DLsite 番号（无番号游戏补全信息入口）。"""
        g = db.get_game(game_id)
        if not g:
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        code = (request.form.get("code") or "").strip().upper()
        import re as _re
        if not _re.fullmatch(r"(RJ|RE|VJ)\d+", code):
            return jsonify({"ok": False, "message": "番号格式应为 RJ/RE/VJ + 数字，如 RJ01576207"}), 400
        db.set_dlsite_code(game_id, code)
        oplog.log("SET-CODE", f"#{game_id} 补录番号 {code}")
        return jsonify({"ok": True, "message": f"番号 {code} 已补录，开始抓取…"})

    @app.route("/api/edit_meta/<int:game_id>", methods=["POST"])
    def api_edit_meta(game_id: int):
        """手写社团/引擎/标签（可编辑三件套）。传空串=清除手写恢复自动值。

        tags 传逗号分隔；只有出现的字段会被更新。
        """
        g = db.get_game(game_id)
        if not g:
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        circle = request.form.get("circle")
        engine = request.form.get("engine")
        version = request.form.get("version")
        title = request.form.get("title")
        play_status = request.form.get("play_status")
        if play_status is not None and play_status not in ("", "playing", "cleared", "dropped", "on_hold"):
            return jsonify({"ok": False, "message": "非法游玩状态"}), 400
        tags_raw = request.form.get("tags")
        if circle is None and engine is None and version is None \
                and title is None and play_status is None and tags_raw is None:
            return jsonify({"ok": False, "message": "没有要修改的字段"}), 400
        tags_manual = None
        if tags_raw is not None:
            tags_manual = [t.strip() for t in tags_raw.replace("，", ",").split(",")
                           if t.strip()]
        db.set_edit_meta(game_id,
                         circle_manual=None if circle is None else " ".join(circle.split()),
                         engine_manual=None if engine is None else " ".join(engine.split()),
                         tags_manual=tags_manual,
                         version_manual=None if version is None else " ".join(version.split()),
                         title_manual=None if title is None else " ".join(title.split()),
                         play_status=None if play_status is None else play_status)
        oplog.log("EDIT-META", f"#{game_id} 手写编辑元数据"
                 + f"（社团={circle if circle is not None else '-'}，"
                   f"引擎={engine if engine is not None else '-'}，"
                   f"版本={version if version is not None else '-'}，"
                   f"标题={title if title is not None else '-'}，"
                   f"状态={play_status if play_status is not None else '-'}，"
                   f"标签={tags_raw if tags_raw is not None else '-'}）")
        return jsonify({"ok": True, "message": "✓ 已保存（重扫/重抓不覆盖手写值）"})

    @app.route("/api/create_manual", methods=["POST"])
    def api_create_manual():
        """手动创建游戏记录（论坛反馈①）：名称必填；路径可选（本地目录）；
        番号可选。无路径时创建虚拟记录（manual: 占位，永不参与扫描对账）。"""
        name = " ".join((request.form.get("name") or "").split())
        if not name:
            return jsonify({"ok": False, "message": "名称必填"}), 400
        path = (request.form.get("path") or "").strip()
        code = (request.form.get("code") or "").strip().upper()
        import re as _re
        if code and not _re.fullmatch(r"(RJ|RE|VJ)\\d+", code):
            return jsonify({"ok": False, "message": "番号格式应为 RJ/RE/VJ + 数字"}), 400
        if path:
            if not os.path.isdir(path):
                return jsonify({"ok": False,
                                "message": "本地路径不存在（网盘/远程资源请留空路径创建虚拟记录）"}), 400
            dup = db.get_game_by_path(path)
            if dup:
                return jsonify({"ok": False,
                                "message": "该路径已存在记录：" + dup["folder_name"]}), 409
        gid = db.create_manual_game(name, path=path, code=code or "")
        if path:
            # 直接给路径的创建与 bind_local 同等待遇：补算体积/引擎/exe/根目录
            from tgl.core.scanner import find_game_root, dir_size_bytes, detect_engine, _exe_candidates
            codes0 = db.get_game(gid)["codes"] or {}
            game_root = find_game_root(path, codes0)
            db._set(gid, path=path, game_root=game_root,
                    size_bytes=dir_size_bytes(path), engine=detect_engine(game_root),
                    exe_candidates=json.dumps(_exe_candidates(game_root), ensure_ascii=False))
        oplog.log("MANUAL-CREATE", f"手动创建 #{gid} {name}" + ("（虚拟）" if not path else f" @ {path}"))
        return jsonify({"ok": True, "id": gid, "message": f"已创建：{name}"})

    @app.route("/api/bind_local/<int:game_id>", methods=["POST"])
    def api_bind_local(game_id: int):
        """虚拟记录绑定本地目录（含合并流程）。"""
        g = db.get_game(game_id)
        if not g:
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        if not g["path"].startswith("manual:"):
            return jsonify({"ok": False, "message": "该记录已绑定本地目录"}), 400
        path = (request.form.get("path") or "").strip()
        merge = request.form.get("merge") == "1"
        if not path or not os.path.isdir(path):
            return jsonify({"ok": False, "message": "目录不存在或不可读"}), 400
        existing = db.get_game_by_path(path)
        if existing and existing["id"] != game_id and not merge:
            return jsonify({"ok": False, "need_merge": True,
                            "existing_id": existing["id"],
                            "message": f"该目录已有记录「{existing['folder_name']}」，"
                                       f"确认将把人工数据（评分/状态/标签等）合并过去并删除本虚拟记录"}), 409
        if existing and existing["id"] != game_id and merge:
            # 合并：人工字段虚拟记录非空优先补充，游玩统计累加，然后删虚拟
            fields = {}
            for f in ("title_manual", "notes", "play_status",
                      "circle_manual", "engine_manual", "version_manual", "date_manual"):
                sv, tv = g.get(f), existing.get(f)
                if sv and not tv:
                    fields[f] = sv
            st = json.loads(g.get("tags_manual") or "[]")
            tt = json.loads(existing.get("tags_manual") or "[]")
            have = {t.lower() for t in tt}
            for t in st:
                if t.lower() not in have:
                    tt.append(t)
            fields["tags_manual"] = json.dumps(tt, ensure_ascii=False)
            if not existing.get("cover_path") and g.get("cover_path"):
                fields["cover_path"] = g["cover_path"]
            fields["play_count"] = (existing.get("play_count") or 0) + (g.get("play_count") or 0)
            fields["play_seconds"] = (existing.get("play_seconds") or 0) + (g.get("play_seconds") or 0)
            fields["last_played"] = max(existing.get("last_played") or 0, g.get("last_played") or 0)
            db._set(existing["id"], **fields)
            db.delete_game(game_id)
            oplog.log("BIND-MERGE", f"虚拟 #{game_id} 并入 #{existing['id']}（{existing['folder_name']}）")
            return jsonify({"ok": True, "merged_id": existing["id"],
                            "message": "已合并到已有记录"})
        # 正常绑定：path 实体化 + 本地信息补算
        from tgl.core.scanner import find_game_root, dir_size_bytes, detect_engine, _exe_candidates
        codes = g.get("codes") or {}
        game_root = find_game_root(path, codes or {"dlsite": [], "pro": [], "steam": []})
        db._set(game_id, path=path, game_root=game_root,
                size_bytes=dir_size_bytes(path), engine=detect_engine(game_root),
                exe_candidates=json.dumps(_exe_candidates(game_root), ensure_ascii=False),
                status="active")
        oplog.log("BIND-LOCAL", f"#{game_id} 绑定本地目录：{path}")
        return jsonify({"ok": True, "message": "✓ 已绑定本地目录，全部功能解锁"})

    @app.route("/api/set_date/<int:game_id>", methods=["POST"])
    def api_set_date(game_id: int):
        """手写下载日期（TCY 2026-11-30）：目录名缺失时的可靠来源；重扫不覆盖。
        传空串=清除手写值，恢复目录名日期。"""
        from tgl.core.parser import normalize_date_input
        g = db.get_game(game_id)
        if not g:
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        raw = (request.form.get("date") or "").strip()
        # TCY 2026-12-03 FB2：多格式归一化（YYYY-MM-DD/中文/紧凑8位/斜杠/点等）
        if raw:
            date = normalize_date_input(raw)
            if not date:
                return jsonify({"ok": False, "message": "无法识别日期格式，支持 2018-8-31 / 20180831 / 2018年8月31日 等"}), 400
        else:
            date = ""
        db.set_date_manual(game_id, date)
        oplog.log("DATE-SET", f"#{game_id} 手写下载日期 {date or '（清除，恢复目录名日期）'}")
        eff = date or g.get("date") or ""
        return jsonify({"ok": True,
                        "message": f"✓ 下载日期已设为 {eff}" + ("（手写）" if date else "（恢复目录名日期）")})

    @app.route("/api/link_sibling/<int:game_id>", methods=["POST"])
    def api_link_sibling(game_id: int):
        """FB5-B（TCY 2026-12-04）：手动关联同作，双向绑定。
        target 为对方游戏 id；unlink=1 时解除双向绑定。"""
        import json as _json
        g = db.get_game(game_id)
        if not g:
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        try:
            target_id = int(request.form.get("target") or 0)
        except ValueError:
            return jsonify({"ok": False, "message": "目标 id 无效"}), 400
        t = db.get_game(target_id)
        if not t:
            return jsonify({"ok": False, "message": f"目标游戏 #{target_id} 不存在"}), 404
        if target_id == game_id:
            return jsonify({"ok": False, "message": "不能关联自己"}), 400
        unlink = request.form.get("unlink") == "1"
        def _ids(rec):
            try:
                return set(_json.loads(rec.get("linked_ids") or "[]"))
            except ValueError:
                return set()
        ga, ta = _ids(g), _ids(t)

        def _ex(rec):
            try:
                return set(_json.loads(rec.get("excluded_ids") or "[]"))
            except ValueError:
                return set()
        gx, tx = _ex(g), _ex(t)
        # TCY 2026-12-04 问题5：幂等操作不再假报生效——已关联再关联/未关联再解除
        # 返回 changed=False + 明确提示，前端不刷新；真实变化才 changed=True。
        if unlink:
            existed = (target_id in ga or game_id in ta
                       or target_id not in gx or game_id not in tx)
            if not existed:
                return jsonify({"ok": True, "changed": False,
                                "message": f"#{game_id} 与 #{target_id} 本未关联，无需解除"})
            ga.discard(target_id)
            ta.discard(game_id)
            # TCY 2026-12-05 实测：真同款（码交集/标题归一化自动聚类）解除不了——
            # 解除时双方 excluded_ids 互记，自动聚类也被人工屏蔽；重新关联时移除。
            gx.add(target_id)
            tx.add(game_id)
            action = "解除关联"
        else:
            existed = target_id in ga and game_id in ta
            if existed:
                return jsonify({"ok": True, "changed": False,
                                "message": f"#{game_id} 与 #{target_id} 已是关联状态，无需重复操作"})
            ga.add(target_id)
            ta.add(game_id)
            gx.discard(target_id)
            tx.discard(game_id)
            action = "关联同作"
        db._set(game_id, linked_ids=_json.dumps(sorted(ga)),
                excluded_ids=_json.dumps(sorted(gx)))
        db._set(target_id, linked_ids=_json.dumps(sorted(ta)),
                excluded_ids=_json.dumps(sorted(tx)))
        oplog.log("LINK-SIBLING", f"#{game_id} ↔ #{target_id} {action}")
        return jsonify({"ok": True, "changed": True, "message": f"已{action}：#{game_id} ↔ #{target_id}"})

    @app.route("/api/replace_code/<int:game_id>", methods=["POST"])
    def api_replace_code(game_id: int):
        """改写主番号（TCY 2026-11-30）：旧主番号移除、新番号置首；
        前端随后强制重抓（绕旧缓存，避免又拉回错误信息）。"""
        g = db.get_game(game_id)
        if not g:
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        code = (request.form.get("code") or "").strip().upper()
        import re as _re
        if not _re.fullmatch(r"(RJ|RE|VJ)\d+", code):
            return jsonify({"ok": False,
                            "message": "番号格式应为 RJ/RE/VJ + 数字，如 RJ01576207"}), 400
        codes = dict(g.get("codes") or {})
        dlsite = list(codes.get("dlsite") or [])
        old = dlsite[0] if dlsite else ""
        dlsite = [x for x in dlsite if x != code and x != old]
        dlsite.insert(0, code)
        codes["dlsite"] = dlsite
        db._set(game_id, codes=json.dumps(codes), primary_code=code)
        oplog.log("REPLACE-CODE", f"#{game_id} 主番号 {old or '—'} → {code}")
        return jsonify({"ok": True, "message": f"主番号已改为 {code}"})

    @app.route("/api/batch_fetch/start", methods=["POST"])
    def api_batch_start():
        platforms = request.form.getlist("platforms")
        if not platforms:
            if request.form.get("platforms_present"):
                return jsonify({"ok": False, "message": "请至少勾选一个抓取平台"}), 400
            platforms = ["dlsite"]  # 旧 API/脚本兼容：未传平台时保持原 DLsite 行为
        allowed = {"dlsite", "steam", "vndb"}
        if any(p not in allowed for p in platforms):
            return jsonify({"ok": False, "message": "平台无效；FANZA 仅支持详情页手动保存"}), 400
        platforms = list(dict.fromkeys(platforms))
        runner = _get_batch_runner()
        started = runner.start(include_fetched=bool(request.form.get("all")),
                               force=bool(request.form.get("force")),
                               with_cover=bool(request.form.get("with_cover")),
                               platforms=platforms,
                               cover_only=bool(request.form.get("cover_only")))
        if not started:
            return jsonify({"ok": False, "message": "批量抓取已在进行"}), 400
        settings.update(batch_platforms=platforms)
        oplog.log("BATCH-FETCH-START", f"批量抓取平台：{'/'.join(platforms)}")
        return jsonify({"ok": True, "platforms": platforms})

    @app.route("/api/batch_fetch/stop", methods=["POST"])
    def api_batch_stop():
        _get_batch_runner().stop()
        return jsonify({"ok": True})

    @app.route("/api/batch_fetch/status")
    def api_batch_status():
        return jsonify(_get_batch_runner().status())

    @app.route("/api/batch_fetch/events")
    def api_batch_events():
        runner = _get_batch_runner()
        evs = runner.drain()
        evs.append({"type": "idle" if not runner.running else "running"})
        return Response("\n".join(json.dumps(e, ensure_ascii=False) for e in evs),
                        mimetype="text/event-stream")

    _RATING_CSV = "TGL评分导出.csv"

    @app.route("/api/export_ratings", methods=["POST"])
    def api_export_ratings():
        """评分导出 CSV（BOM 兼容 Excel），落工具目录（exe 旁，TCY 2026-11-29 定）。"""
        import csv as _csv
        path = data_file(_RATING_CSV)
        n = 0
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = _csv.writer(f)
            w.writerow(["番号", "标题", "个人评分", "DLsite评分", "引擎", "日期", "体积GB", "路径"])
            for g in db.list_games():
                if g["rating"] <= 0:
                    continue
                try:
                    dl_r = (json.loads(g.get("dlsite_meta") or "{}") or {}).get("dl_rating", "")
                except ValueError:
                    dl_r = ""
                w.writerow([",".join((g.get("codes") or {}).get("dlsite") or [""]),
                            g.get("title_manual") or g.get("title") or g["folder_name"],
                            g["rating"], dl_r, g["engine"], g.get("date") or "",
                            round(g["size_bytes"] / 1073741824, 2), g["path"]])
                n += 1
        oplog.log("RATING-EXPORT", f"导出 {n} 条 → {path}")
        return jsonify({"ok": True, "message": f"已导出 {n} 条评分 → {path}"})

    @app.route("/api/import_ratings", methods=["POST"])
    def api_import_ratings():
        """评分导入：按番号匹配更新评分（工具目录的导出文件，方便迁移/回填）。"""
        import csv as _csv
        path = data_file(_RATING_CSV)
        if not os.path.isfile(path):
            return jsonify({"ok": False,
                            "message": "工具目录没有 TGL评分导出.csv，请先导出"}), 400
        rows_in = []   # (codes:[...], path:str, rating:int) 每行一条评分
        bad = 0
        with open(path, encoding="utf-8-sig") as f:
            for row in _csv.DictReader(f):
                code_cell = (row.get("番号") or "").strip()
                rating_raw = row.get("个人评分") if "个人评分" in row else row.get("评分")
                try:
                    rating = int(rating_raw or 0)
                except ValueError:
                    bad += 1
                    continue
                # TCY 2026-12-04 根因修复：导出把多番号游戏的 dlsite 码 ",".join() 成单串
                # （如 "RJ123,RJ456"），导入读整串导致多番号游戏永不命中。
                # 按逗号拆回列表，逐个注册评分。
                codes_in_row = [c.strip() for c in code_cell.split(",") if c.strip()]
                row_path = (row.get("路径") or "").strip()
                if 0 < rating <= 5 and (codes_in_row or row_path):
                    rows_in.append((codes_in_row, row_path, rating))
        # 干跑匹配：统计会更新哪些游戏 + 预览变更（TCY 2026-12-04 导入确认+可回滚）
        preview = request.form.get("preview") == "1"
        changes = []   # (game_id, 标题, 旧评分, 新评分)
        # TCY 2026-12-04 问题6 根因：旧逻辑「每个游戏独立查码命中即更新」，
        # 同作不同版本共享番号时评分被广播到未评分版本（原地导出再导入评分+N，实测 20 组共享码）。
        # 改为「按行消费」：每行评分只回填一款游戏——路径精确优先（原地零副作用），
        # 路径不中再番号兜底（迁移场景），兜底优先导出源（同评分持有者）避免扩散。
        games = db.list_games()
        by_path = {g["path"]: g for g in games if g.get("path")}
        code_holders = {}
        for g in games:
            for code in (g.get("codes") or {}).get("dlsite", []):
                code_holders.setdefault(code, []).append(g)
        n_path = n_code = 0
        for codes_in_row, row_path, rating in rows_in:
            g = by_path.get(row_path) if row_path else None
            via = "path" if g else ""
            if not g:
                cands, seen = [], set()
                for c in codes_in_row:
                    for h in code_holders.get(c, []):
                        if h["id"] not in seen:
                            seen.add(h["id"])
                            cands.append(h)
                if cands:
                    g = (next((h for h in cands if h["rating"] == rating), None)
                         or next((h for h in cands if h["rating"] > 0), None)
                         or cands[0])
                    via = "code"
            if not g:
                continue
            if via == "path":
                n_path += 1
            else:
                n_code += 1
            if g["rating"] != rating:
                changes.append((g["id"],
                                g.get("title_manual") or g.get("title") or g["folder_name"],
                                g["rating"], rating))
        if preview:
            # 预览模式：只返回变更清单不落库
            return jsonify({"ok": True, "preview": True,
                            "changes": [{"title": t, "old": o, "new": n}
                                        for _id, t, o, n in changes],
                            "count": len(changes),
                            "valid": len(rows_in),
                            "message": f"预览：将更新 {len(changes)} 条评分（文件有效 {len(rows_in)} 条；路径匹配 {n_path}/番号兜底 {n_code}）"})
        # 执行模式：先备份当前评分（可回滚），再落库
        import json as _json
        backup = {str(g["id"]): g["rating"] for g in db.list_games()}
        backup_path = data_file("TGL评分导入备份.json")
        with open(backup_path, "w", encoding="utf-8") as bf:
            _json.dump(backup, bf)
        updated = 0
        for gid, _t, _o, new_r in changes:
            db.set_rating(gid, new_r)
            updated += 1
        oplog.log("RATING-IMPORT", f"导入更新 {updated} 条（文件 {len(rows_in)} 条有效，路径 {n_path}/番号 {n_code}，备份→{backup_path}）")
        return jsonify({"ok": True,
                        "message": f"导入完成：更新 {updated} 条评分（文件有效 {len(rows_in)} 条；路径匹配 {n_path}/番号兜底 {n_code}；已备份可回滚）"})

    @app.route("/api/import_ratings_rollback", methods=["POST"])
    def api_import_ratings_rollback():
        """评分导入回滚：从 TGL评分导入备份.json 恢复导入前的评分。"""
        import json as _json
        backup_path = data_file("TGL评分导入备份.json")
        if not os.path.isfile(backup_path):
            return jsonify({"ok": False, "message": "没有导入备份，无法回滚"}), 400
        with open(backup_path, encoding="utf-8") as bf:
            backup = _json.load(bf)
        restored = 0
        for gid_s, rating in backup.items():
            try:
                gid = int(gid_s)
                g = db.get_game(gid)
                if g and g["rating"] != rating:
                    db.set_rating(gid, rating)
                    restored += 1
            except (ValueError, TypeError):
                continue
        oplog.log("RATING-ROLLBACK", f"回滚恢复 {restored} 条评分")
        return jsonify({"ok": True, "message": f"已回滚：恢复 {restored} 条评分到导入前"})

    _FULL_EXPORT = "TGL全量导出.zip"
    _FULL_EXPORT_JSON = "TGL全量导出.json"

    @app.route("/api/export_full", methods=["POST"])
    def api_export_full():
        """全量个人数据导出 JSON：评分/备注/标签/标题/封面/启动配置/元数据 + 全局设置。

        cookie/proxy 为敏感凭据：默认不导出，勾选「包含凭据」才写入（TCY 2026-11-29 定）。
        """
        import json as _json
        cred_keys = ("dlsite_cookie", "proxy", "tmdb_api_key") if \
            request.form.get("include_credentials") else ()
        path = data_file(_FULL_EXPORT)
        payload = {"exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "has_credentials": bool(cred_keys), "games": [],
                   "videos": [{k: val for k, val in dict(v).items() if k not in {"poster_path", "poster_status", "poster_error", "poster_source_url", "subtitle_count", "series_title", "season", "episode", "series_title_effective", "season_effective", "episode_effective", "episode_label"}} for v in vdb.all()],
                   "video_libraries": vdb.libraries(),
                   "video_bookmarks": vdb.all_bookmarks(),
                   "video_playlists": [dict(p, items=[{"video_path": v["path"], "position": i}
                                                       for i, v in enumerate(vdb.playlist_items(p["id"]))])
                                       for p in vdb.playlists()],
                   "playback_profiles": vdb.playback_profiles(),
                   "video_smart_folders": vdb.smart_folders(),
                   "images": idb.export_personal(),
                   "books": bdb.export_personal(),
                   **iorg.export_data(),
                   "settings": {k: settings.get(k) for k in
                                ("scan_root", "scan_roots", "whitelist_extra", "mtool_path",
                                 "port", "cover_exts", "active_library", "video_scan_roots",
                                 "video_preview_volume", "video_auto_pip", "mpv_path", "library_platforms",
                                 "steam_client_roots", "media_shortcuts", "video_seek_seconds", "batch_platforms",
                                 "page_size", "video_proxy_cache_limit_mb", "video_timestamp_wait_seconds",
                                 "image_scan_roots", "comic_detection_mode", "comic_scan_roots", "comic_include_paths", "comic_exclude_paths",
                                 "image_page_size", "image_thumb_cache_limit_mb") + cred_keys
                                if settings.get(k) is not None}}
        cover_bundles: dict[str, str] = {}   # basename -> 绝对路径（zip 收录）
        for g in db.list_games():
            rec = {"path": g["path"], "folder_name": g["folder_name"],
                   "codes": g["codes"]}
            for key, _w, _c in _full_game_fields(db):
                rec[key] = g.get(key) or ""
            for mk in ("dlsite_meta", "fanza_meta", "steam_meta", "vndb_meta"):
                rec[mk] = (json.loads(g.get(mk) or "{}")
                           if g.get(mk) else {})
            cp = g.get("cover_path") or ""
            # TCY 2026-12-04 项2 拍板 A：导出只打包「工具 covers/ 目录内」的封面资产，
            # 游戏目录内的图（目录自动识别的 CG/纹理/动图）不打包——它们是用户原始文件，
            # 迁移后重新扫描自动识别即可，打进 zip 会膨胀到数百 MB（实测 539MB 根因）。
            if cp and os.path.isfile(cp):
                if os.path.dirname(os.path.realpath(cp)) == os.path.realpath(data_file("covers")):
                    cover_bundles.setdefault(os.path.basename(cp), cp)
            payload["games"].append(rec)
        # A 方案（TCY 2026-12-01）：zip 打包 = JSON + covers/ 封面，真全量可迁移
        import zipfile
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(_FULL_EXPORT_JSON,
                       _json.dumps(payload, ensure_ascii=False, indent=1))
            for base, src in sorted(cover_bundles.items()):
                z.write(src, f"covers/{base}")
        n_cover = len(cover_bundles)
        oplog.log("FULL-EXPORT", f"导出游戏 {len(payload['games'])} 款 + 视频 {len(payload['videos'])} 部 + 图片 {len(payload['images'])} 张 + 书籍 {len(payload['books'])} 本 + 书签 {len(payload['video_bookmarks'])} 条 + {n_cover} 张封面 → {path}")
        return jsonify({"ok": True,
                        "message": f"已导出游戏 {len(payload['games'])} 款 + 视频 {len(payload['videos'])} 部 + 图片 {len(payload['images'])} 张 + 书籍 {len(payload['books'])} 本个人数据 + {n_cover} 张封面 → {path}"})

    @app.route("/api/import_full", methods=["POST"])
    def api_import_full():
        """全量导入：按 path 匹配回填个人数据（不覆盖扫描字段，只填人工数据）+ 全局设置。
        支持 zip（JSON+封面，新版真全量）与旧版纯 JSON（封面路径不迁移）。"""
        import json as _json
        import zipfile
        path = data_file(_FULL_EXPORT)
        legacy = data_file(_FULL_EXPORT_JSON)
        cover_members = []
        if os.path.isfile(path):
            with zipfile.ZipFile(path) as z:
                infos = z.infolist()
                json_info = None
                total_cover_bytes = 0
                for info in infos:
                    # zip 固定使用 /，恶意包也可能写 \\；先统一再判断，
                    # 只收根下 JSON 与 covers/ 单层图片，绝不 extractall。
                    norm = os.path.normpath(info.filename.replace("\\", "/")).replace("\\", "/")
                    if norm.startswith("..") or os.path.isabs(norm):
                        return jsonify({"ok": False, "message": "zip 内含非法路径，已拒绝"}), 400
                    if info.is_dir() and norm.rstrip("/") == "covers":
                        continue
                    if norm == _FULL_EXPORT_JSON and not info.is_dir():
                        json_info = info
                        continue
                    base = os.path.basename(norm)
                    ext = os.path.splitext(base)[1].lower()
                    if (not norm.startswith("covers/") or norm != f"covers/{base}"
                            or ext not in covers.IMAGE_EXTS or info.is_dir()
                            or ((info.external_attr >> 16) & 0o170000) == 0o120000):
                        return jsonify({"ok": False,
                                        "message": f"zip 含非导出成员，已拒绝：{info.filename[:120]}"}), 400
                    total_cover_bytes += info.file_size
                    if info.file_size > 25 * 1024 * 1024 or total_cover_bytes > 2 * 1024 ** 3:
                        return jsonify({"ok": False, "message": "zip 封面体积超过安全上限"}), 400
                    cover_members.append((info, base))
                if json_info is None:
                    return jsonify({"ok": False, "message": "zip 缺少全量导出 JSON"}), 400
                if json_info.file_size > 64 * 1024 * 1024:
                    return jsonify({"ok": False, "message": "全量导出 JSON 超过 64MB 上限"}), 400
                try:
                    payload = _json.loads(z.read(json_info).decode("utf-8"))
                except (UnicodeError, ValueError) as exc:
                    return jsonify({"ok": False, "message": f"导出 JSON 无法解析：{exc}"}), 400
        elif os.path.isfile(legacy):
            try:
                with open(legacy, encoding="utf-8") as f:
                    payload = _json.load(f)
            except (OSError, ValueError) as exc:
                return jsonify({"ok": False, "message": f"导出 JSON 无法解析：{exc}"}), 400
        else:
            return jsonify({"ok": False,
                            "message": "工具目录没有 TGL全量导出.zip，请先导出"}), 400
        if not isinstance(payload, dict):
            return jsonify({"ok": False, "message": "全量导出顶层必须是 JSON 对象"}), 400

        # 覆盖任何数据前保留最近一份可恢复现场。数据库用 SQLite 在线
        # backup，避免直接复制到一半写中的 db；同名封面也一起备份。
        import shutil as _shutil
        backup_root = data_file("import_full_backup")
        staging = backup_root + ".tmp"
        _shutil.rmtree(staging, ignore_errors=True)
        os.makedirs(staging, exist_ok=True)
        with db.conn._lock:
            db.conn._conn.commit()
            backup_conn = sqlite3.connect(os.path.join(staging, "tgl.db"))
            try:
                db.conn._conn.backup(backup_conn)
            finally:
                backup_conn.close()
        if os.path.isfile(settings.path):
            _shutil.copy2(settings.path, os.path.join(staging, "tgl_settings.json"))
        for _info, base in cover_members:
            current = data_file(os.path.join("covers", base))
            if os.path.isfile(current):
                os.makedirs(os.path.join(staging, "covers"), exist_ok=True)
                _shutil.copy2(current, os.path.join(staging, "covers", base))
        _shutil.rmtree(backup_root, ignore_errors=True)
        os.replace(staging, backup_root)
        if cover_members:
            with zipfile.ZipFile(path) as z:
                for info, base in cover_members:
                    target = data_file(os.path.join("covers", base))
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    temporary = target + ".tmp"
                    with z.open(info) as source, open(temporary, "wb") as out:
                        _shutil.copyfileobj(source, out, 1024 * 1024)
                    os.replace(temporary, target)
        st = payload.get("settings") or {}
        if st:
            if "video_timestamp_wait_seconds" in st:
                try:
                    st["video_timestamp_wait_seconds"] = validated_video_timestamp_wait(st["video_timestamp_wait_seconds"])
                except ValueError:
                    st.pop("video_timestamp_wait_seconds")  # 坏字段不覆盖本机设置
            settings.update(**{k: v for k, v in st.items()
                               if k in ("scan_root", "scan_roots", "whitelist_extra", "mtool_path",
                                        "port", "dlsite_cookie", "proxy", "cover_exts",
                                        "active_library", "video_scan_roots", "video_preview_volume", "video_auto_pip",
                                        "mpv_path", "library_platforms", "steam_client_roots",
                                        "media_shortcuts", "video_seek_seconds", "batch_platforms",
                                        "page_size", "video_proxy_cache_limit_mb", "video_timestamp_wait_seconds",
                                        "image_scan_roots", "comic_detection_mode", "comic_scan_roots", "comic_include_paths", "comic_exclude_paths",
                                        "image_page_size", "image_thumb_cache_limit_mb")})
        by_path = {g["path"]: g for g in db.list_games()}
        # A3（外部审查）：换盘/路径变后 path 匹配失效——加番号兑底匹配
        by_code = {}
        for g in db.list_games():
            pc = (g.get("primary_code") or "").strip().upper()
            if pc and pc not in by_code:
                by_code[pc] = g
            for cd in ((g.get("codes") or {}).get("dlsite") or []):
                cd = str(cd).strip().upper()
                if cd and cd not in by_code:
                    by_code[cd] = g
        updated = 0
        matched_by_code = 0
        missing = []
        for rec in payload.get("games", []):
            g = by_path.get(rec.get("path") or "")
            if not g:   # path 不中：按导出记录里的番号兑底
                for cd in ((rec.get("codes") or {}).get("dlsite") or []):
                    cand = by_code.get(str(cd).strip().upper())
                    if cand:
                        g = cand
                        matched_by_code += 1
                        break
            if not g:
                missing.append(rec.get("folder_name") or rec.get("path"))
                continue
            fields = {}
            for key, write_to, conv in _full_game_fields(db):
                val = rec.get(key)
                if not val:
                    continue
                if conv == "rating":
                    fields[write_to] = min(int(val), 5)
                elif conv == "tags":
                    fields[write_to] = _json.dumps(
                        sorted(set(val)), ensure_ascii=False)
                elif conv in ("dlsite_meta", "fanza_meta", "steam_meta", "vndb_meta",
                              "platform_meta_manual"):
                    fields[write_to] = _json.dumps(val, ensure_ascii=False)
                else:
                    fields[write_to] = val
            if fields:
                # 封面迁移：zip 内含的封面落到工具目录 covers/，按 basename 重指向
                cp = rec.get("cover_path") or ""
                if cp:
                    cand = data_file(os.path.join("covers",
                                                  os.path.basename(cp)))
                    if os.path.isfile(cand):
                        fields["cover_path"] = cand
                # 官方名恢复：title_manual 为空且 dlsite_meta 有标题 → 回填 title
                dm = fields.get("dlsite_meta") or rec.get("dlsite_meta") or {}
                if isinstance(dm, str):
                    dm = _json.loads(dm)
                if dm.get("title") and not fields.get("title_manual"):
                    fields["title"] = dm["title"]
                db._set(g["id"], **fields)
                updated += 1
        # 视频独立导入：只按 path 回填人工数据，不覆盖 FFprobe/文件扫描字段。
        video_updated = video_missing = 0
        profile_result = vdb.restore_playback_profiles(payload.get("playback_profiles") or [])
        profiles_by_name = {p["name"]: p["id"] for p in vdb.playback_profiles()}
        library_map = vdb.restore_libraries(payload.get("video_libraries") or [])
        for rec in payload.get("videos", []):
            video = vdb.get_by_path(rec.get("path") or "")
            if not video:
                video_missing += 1
                continue
            fields = {}
            for key in ("title_manual", "watch_status", "preview_seconds", "scrape_provider", "scrape_id", "scrape_json", "series_title_manual", "season_manual", "episode_manual", "subtitle_path_manual", "subtitle_track_manual", "audio_track_manual"):
                if key in rec:
                    fields[key] = str(rec.get(key) or "")
            if "playback_profile_name" in rec:
                fields["playback_profile_id"] = profiles_by_name.get(str(rec.get("playback_profile_name") or ""), 0)
            if "library_name" in rec:
                fields["library_id"] = library_map.get(str(rec.get("library_name") or ""), 0)
                fields["library_manual"] = int(bool(rec.get("library_manual")))
            if "rating" in rec:
                fields["rating"] = max(0, min(5, int(rec.get("rating") or 0)))
            if "favorite" in rec:
                fields["favorite"] = int(bool(rec.get("favorite")))
            for key in ("play_seconds", "last_played", "scraped_at"):
                if key in rec:
                    fields[key] = max(0.0, float(rec.get(key) or 0))
            if "play_count" in rec:
                fields["play_count"] = max(0, int(rec.get("play_count") or 0))
            if "metadata_json" in rec:
                raw_meta = rec.get("metadata_json")
                fields["metadata_json"] = raw_meta if isinstance(raw_meta, str) else _json.dumps(
                    raw_meta or {}, ensure_ascii=False)
            if fields:
                vdb.set(video["id"], **fields)
                video_updated += 1
        by_video_path = {v["path"]: v for v in vdb.all()}
        bookmark_result = vdb.restore_bookmarks(payload.get("video_bookmarks") or [], by_video_path)
        collection_result = vdb.restore_collections(payload.get("video_playlists") or [],
                                                    payload.get("video_smart_folders") or [], by_video_path)
        image_result = idb.restore_personal(payload.get("images") or [])
        book_result = bdb.restore_personal(payload.get("books") or [])
        image_organization_result = iorg.restore_data(payload.get("image_collections") or [], payload.get("image_smart_folders") or [])
        oplog.log("IMAGE-ORGANIZATION-IMPORT", f"合集 {image_organization_result['collections']} 项 {image_organization_result['items']} 智能筛选 {image_organization_result['smart_folders']} 未匹配 {image_organization_result['missing']}")
        oplog.log("FULL-IMPORT", f"导入更新游戏 {updated} 款 + 视频 {video_updated} 部 + 图片 {image_result['updated']} 张 + 书籍 {book_result['updated']} 本 + 书签 {bookmark_result['imported']} 条（游戏未匹配 {len(missing)}，视频未匹配 {video_missing}，图片未匹配 {image_result['missing']}，书籍未匹配 {book_result['missing']}；path 兑底番号 {matched_by_code}）")
        msg = f"导入完成：更新游戏 {updated} 款 + 视频 {video_updated} 部 + 图片 {image_result['updated']} 张 + 书籍 {book_result['updated']} 本 + 书签 {bookmark_result['imported']} 条 + 播放列表 {collection_result['playlists']} 个 + 播放profile {profile_result['profiles']} 个"
        if matched_by_code:
            msg += f"（其中 {matched_by_code} 款按番号匹配）"
        if st:
            msg += " + 全局设置（含扫描根目录/白名单/MTool/cookie）"
        if missing or video_missing:
            msg += f"（游戏 {len(missing)} 款、视频 {video_missing} 部在本库未找到，多为不同机器的库）"
        msg += f" + 图片合集 {image_organization_result['collections']} 个/引用 {image_organization_result['items']} 项 + 智能筛选 {image_organization_result['smart_folders']} 个"
        msg += "；导入前数据库/设置/同名封面已备份到 import_full_backup"
        return jsonify({"ok": True, "message": msg})

    @app.route("/api/clear_fetch_cache", methods=["POST"])
    def api_clear_fetch_cache():
        """维护：清空 DLsite 缓存与已存元数据，下次批量抓取按新版格式全量重抓（含评分）。"""
        import shutil as _sh
        cache = data_file("dlsite_cache.json")
        # A5：清缓存与抓取共用锁，进行中的抓取不会把旧条目写回
        removed = dlsite_mod.clear_cache(cache)
        n = 0
        dfetch_cleaned = 0
        for g in db.list_games():
            if g.get("dlsite_meta"):
                db._set(g["id"], dlsite_meta="")
                n += 1
            df = os.path.join(g["path"], "[DLFetch]")
            if os.path.isdir(df):
                for fn in os.listdir(df):
                    if fn.startswith("cover_") or fn.endswith("_dlsite.json"):
                        try:
                            os.remove(os.path.join(df, fn))
                        except OSError:
                            pass
                if not os.listdir(df):
                    _sh.rmtree(df, ignore_errors=True)
                    dfetch_cleaned += 1
            if (g.get("cover_path") or "").startswith(os.path.join(g["path"], "[DLFetch]")):
                db._set(g["id"], cover_path="")
        # TCY 2026-12-04 问题1修复：清空缓存需同步清 covers/ 里「抓取来源」的封面，
        # 否则重抓时 cur_in_covers=True 永不重下，官方换封面拿不到+旧图成孤儿。
        # 仅清抓取来源（{RJ码}.jpg 等），手动上传的 _up{ts} 文件保留。
        covers_cleaned = 0
        cdir = os.path.realpath(data_file("covers"))
        for g in db.list_games():
            cp = g.get("cover_path") or ""
            if not cp or not os.path.isfile(cp):
                continue
            if os.path.dirname(os.path.realpath(cp)) == cdir:
                bn = os.path.basename(cp)
                if "_up" not in bn:   # 抓取来源（无 _up 时间戳标记）
                    try:
                        os.remove(cp)
                        covers_cleaned += 1
                    except OSError:
                        pass
                    db._set(g["id"], cover_path="")
        oplog.log("CACHE-CLEAR", f"缓存删除={removed}，清空 {n} 款元数据，清理 [DLFetch] {dfetch_cleaned} 个，抓取封面 {covers_cleaned} 张")
        return jsonify({"ok": True,
                        "message": f"已清空缓存与 {n} 款元数据，清理 [DLFetch] {dfetch_cleaned} 个 + 抓取封面 {covers_cleaned} 张（手动上传保留）——点「开始批量抓取」即全量重抓"})

    _batch_runner: BatchFetchRunner | None = None

    @app.route("/logs")
    def logs_page():
        """全局操作日志页（TCY 要求可复盘，样式对齐 TVD 流水线）。
        TCY 2026-12-05：全文关键词搜索（读全文件过滤，不只当前页）+ 展示行数选择。"""
        from tgl.core.batch_fetch import batch_log_tail
        src = request.args.get("src", "ops")
        q = (request.args.get("q") or "").strip().lower()
        try:
            n = max(50, min(int(request.args.get("n", "300")), 5000))
        except ValueError:
            n = 300
        if q:
            # 全文搜索：读全文件（含 .old 轮转），关键词过滤后取最近 n 行
            path = oplog.log_path() if src == "ops" else data_file("tgl-batch.log")
            candidates = []
            for p in (path + ".old", path):
                if os.path.exists(p):
                    try:
                        with open(p, encoding="utf-8") as f:
                            candidates.extend(f.readlines())
                    except OSError:
                        pass
            lines = [ln for ln in candidates if q in ln.lower()][-n:]
        elif src == "batch":
            lines = batch_log_tail(data_file, n)
        else:
            lines = oplog.tail(n)
        return render_template("logs.html", lines=lines, src=src, q=q, n=n,
                               version=tgl.VERSION, author=tgl.AUTHOR)

    @app.route("/version")
    def version_page():
        """版本页：工具简介 + tag 信息动态读取（TVD 同款：git 优先/CHANGELOG 兜底）。"""
        from tgl.core.version_info import get_version_info
        entries = get_version_info()
        return render_template("version.html", entries=entries,
                               version=tgl.VERSION, author=tgl.AUTHOR)

    @app.route("/api/logs")
    def api_logs():
        """全局操作日志最近 n 条（复盘用）。"""
        try:
            n = max(1, min(int(request.args.get("n", "100")), 500))
        except ValueError:
            n = 100
        return jsonify({"path": oplog.log_path(), "lines": oplog.tail(n)})

    @app.route("/api/device_stats")
    def api_device_stats():
        """FB10 设备监控（TCY 2026-12-04 拍板）：仅工具自身进程 + 扫描根所在盘容量。
        psutil 跨平台（Windows/macOS 同 API），纯读取无网络。"""
        try:
            import psutil
        except ImportError:
            return jsonify({"ok": False,
                            "message": "psutil 未安装（旧版 exe 未打包此库，请更新到最新版）"}), 500
        p = psutil.Process(os.getpid())
        mem_total = psutil.virtual_memory().total
        proc_mem = p.memory_info().rss
        # 磁盘：扫描根所在盘（多根取第一个存在的）
        roots = settings.get("scan_roots") or []
        scan_root = next((r for r in roots if r and os.path.isdir(r)), roots[0] if roots else "/")
        try:
            du = psutil.disk_usage(scan_root)
            disk = {"total": du.total, "used": du.used, "free": du.free,
                    "percent": du.percent, "root": scan_root}
        except OSError:
            disk = {"total": 0, "used": 0, "free": 0, "percent": 0, "root": scan_root}
        return jsonify({
            "ok": True,
            "proc": {"pid": p.pid, "mem_mb": round(proc_mem / 1048576, 1),
                     "mem_percent": round(proc_mem / mem_total * 100, 2) if mem_total else 0,
                     "cpu_percent": p.cpu_percent(interval=0.05),
                     "uptime_sec": int(time.time() - p.create_time()),
                     "version": tgl.VERSION},
            "disk": {"total_gb": round(disk["total"] / 1073741824, 1),
                     "used_gb": round(disk["used"] / 1073741824, 1),
                     "free_gb": round(disk["free"] / 1073741824, 1),
                     "percent": disk["percent"], "root": disk["root"]},
        })

    @app.route("/api/check_update")
    def api_check_update():
        """版本检查更新（TCY 2026-12-04）：多渠道兜底照顾无代理用户，只读不自动覆盖。
        依次尝试 GitHub 直连 → gh-proxy 镜像，都失败提示手动访问。"""
        import json as _json
        import urllib.request
        repo = _GITHUB_REPO
        api = f"https://api.github.com/repos/{repo}/releases/latest"
        mirror = f"https://mirror.ghproxy.com/https://api.github.com/repos/{repo}/releases/latest"
        proxy = settings.get("proxy") or ""
        handlers = []
        if proxy:
            handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        opener = urllib.request.build_opener(*handlers)
        opener.addheaders = [("User-Agent", "TGL-Update-Check")]

        def _ver_key(tag):
            try:
                return [int(x) for x in tag.replace("stable-v", "").replace("v", "").split(".")]
            except ValueError:
                return [0]

        last_err = ""
        for url in (api, mirror):
            try:
                with opener.open(url, timeout=8) as r:
                    data = _json.loads(r.read().decode("utf-8"))
                latest = data.get("tag_name") or ""
                cur = "stable-v" + tgl.VERSION
                has_new = _ver_key(latest) > _ver_key(cur)
                return jsonify({"ok": True, "current": cur, "latest": latest,
                                "has_update": has_new,
                                "url": data.get("html_url") or f"https://github.com/{repo}/releases",
                                "release_notes": str(data.get("body") or "")[:20000],
                                "published_at": data.get("published_at") or "",
                                "message": (f"发现新版本 {latest}（当前 {cur}）" if has_new
                                            else f"已是最新（{cur}）")})
            except Exception as e:
                last_err = str(e)
                continue
        return jsonify({"ok": False,
                        "message": f"检查失败（网络受限）：请手动访问 Release 页。{last_err[:60]}",
                        "url": f"https://github.com/{repo}/releases"})

    @app.route("/stats")
    def stats_page():
        stats = db.stats()
        tags = {}
        ratings = {}
        years = {}
        latest = ""
        for g in db.list_games():
            for t in g["tags"]:
                tags[t] = tags.get(t, 0) + 1
            ratings[g["rating"]] = ratings.get(g["rating"], 0) + 1
            if g["date"]:
                years[g["date"][:4]] = years.get(g["date"][:4], 0) + 1
                if g["date"] > latest:
                    latest = g["date"]
        top_tags = sorted(tags.items(), key=lambda kv: -kv[1])[:10]
        top_engines = sorted(stats["engines"].items(), key=lambda kv: -kv[1])
        # 游玩统计（TCY 2026-12-04：数据已采集 play_count/play_seconds/last_played，只差呈现）
        all_games = db.list_games()
        played = [g for g in all_games if (g.get("play_count") or 0) > 0]
        total_seconds = sum(g.get("play_seconds") or 0 for g in all_games)
        total_plays = sum(g.get("play_count") or 0 for g in all_games)
        # 最常玩 Top10（按总时长）
        top_played = sorted(played, key=lambda g: -(g.get("play_seconds") or 0))[:10]
        max_play_sec = (top_played[0].get("play_seconds") or 1) if top_played else 1
        # 最近游玩 Top5（按 last_played）
        recent_played = sorted([g for g in played if g.get("last_played")],
                               key=lambda g: g["last_played"], reverse=True)[:5]
        # 游玩状态分布
        ps_dist = {}
        for g in all_games:
            ps = g.get("play_status") or ""
            if ps:
                ps_dist[ps] = ps_dist.get(ps, 0) + 1
        play_stats = {
            "played_count": len(played),
            "total_seconds": total_seconds,
            "total_plays": total_plays,
            "avg_seconds": (total_seconds // total_plays) if total_plays else 0,
            "top_played": top_played,
            "max_play_sec": max_play_sec,
            "recent_played": recent_played,
            "ps_dist": ps_dist,
        }
        from tgl.core.video_statistics import build_video_statistics
        return render_template("stats.html", stats=stats,
                               top_tags=top_tags, play_stats=play_stats,
                               top_engines=top_engines, tag_count=len(tags), ratings=ratings,
                               max_year_count=max(years.values()) if years else 1,
                               years=sorted(years.items()), latest=latest,
                               video_stats=build_video_statistics(vdb.all(), vdb.all_bookmarks()),
                               image_stats=idb.stats(),
                               version=tgl.VERSION, author=tgl.AUTHOR)

    @app.route("/api/cover/<int:game_id>", methods=["POST"])
    def api_cover(game_id: int):
        g = db.get_game(game_id)
        if not g:
            return jsonify({"ok": False, "message": "游戏不存在"}), 404
        chosen = request.form.get("image", "")
        if chosen:
            # 议题#3（2026-11-30）：裸 commonpath 跨盘符抛 ValueError → 500，
            # 统一走 pathguard（跨盘/非法路径一律 False → 400）
            if not pathguard.path_within(chosen, g["path"]):
                return jsonify({"ok": False, "message": "封面必须来自游戏目录内"}), 400
            if os.path.splitext(os.path.realpath(chosen))[1].lower() not in covers.IMAGE_EXTS:
                return jsonify({"ok": False, "message": "封面必须是图片文件"}), 400
            _replace_cover(game_id, chosen)  # 换封面即清理旧图（项3 B 模型）
            return jsonify({"ok": True, "cover": chosen})
        auto = covers.pick_default_cover(g["path"])
        if not auto:
            return jsonify({"ok": False,
                            "message": "目录内没有图片文件（可拖图上传或先抓取官方封面）"}), 400
        _replace_cover(game_id, auto)  # 换封面即清理旧图（项3 B 模型）
        return jsonify({"ok": True, "cover": auto})

    @app.route("/cover/<int:game_id>")
    def cover(game_id: int):
        g = db.get_game(game_id)
        if not g:
            return _placeholder_svg()
        cover_path = g.get("cover_path", "")
        if not cover_path or not os.path.exists(cover_path):
            cover_path = covers.pick_default_cover(g["path"])   # 首次自动选取
            if cover_path:
                db.set_cover(game_id, cover_path)
        if not cover_path:
            return _placeholder_svg()
        return _send_image(cover_path)

    @app.route("/image/<int:game_id>/<path:filename>")
    def image(game_id: int, filename: str):
        g = db.get_game(game_id)
        if not g:
            return "", 404
        # Steam 截图在客户端 userdata，不在游戏安装目录。与详情页发现逻辑
        # 共用图片根目录；文件名仍限制在该根目录内，不能读任意磁盘路径。
        base = os.path.realpath(g.get("image_dir_manual") or g.get("screenshot_dir") or g["path"])
        full = os.path.realpath(os.path.join(base, filename))
        if not pathguard.path_within(full, base):
            return "", 403
        if not os.path.isfile(full) or not covers.is_image_filename(full):
            return "", 404
        return _send_image(full)

    def _send_image(path: str):
        ext = os.path.splitext(path)[1].lower().lstrip(".")
        mime = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
                "webp": "image/webp", "gif": "image/gif", "bmp": "image/bmp"}.get(
                    ext, "application/octet-stream")
        with open(path, "rb") as f:
            data = f.read()
        return Response(data, mimetype=mime)

    def _placeholder_svg():
        svg = ("<svg xmlns='http://www.w3.org/2000/svg' width='300' height='420'>"
               "<rect width='100%' height='100%' fill='%23222'/>"
               "<text x='50%' y='50%' fill='%23777' text-anchor='middle' "
               "font-size='20'>No Cover</text></svg>")
        return Response(svg.replace("%23", "#"), mimetype="image/svg+xml")

    def _start_watch(gid, pr):
        """时长监控线程（启动/重连共用，TCY 2026-12-04 抽取）：
        Steam 式边玩边写每周期落库+会话心跳；进程退出补尾段并清会话。"""
        def _watch(pid, proc):
            last = time.time()
            while proc.poll() is None:
                time.sleep(PLAY_POLL_INTERVAL)
                now = time.time()
                try:
                    db.add_play_seconds(pid, now - last)
                    last = now
                    launcher_mod.touch_session(pid)
                except Exception:
                    pass
            try:
                db.add_play_seconds(pid, time.time() - last)
            except Exception:
                pass
            launcher_mod.clear_session(pid)
            launcher_mod.untrack(pid)
        threading.Thread(target=_watch, args=(gid, pr), daemon=True).start()

    # TCY 2026-12-04：TGL 重启自动重连运行中游戏——PID+exe+create_time 三重校验后
    # 恢复时长监控；停机时段按会话心跳 last_seen 一次性补记，时长无缝。
    for _gid, _last_seen in launcher_mod.restore_sessions():
        try:
            gap = max(0.0, time.time() - _last_seen)
            if gap > 0:
                db.add_play_seconds(_gid, gap)
            oplog.log("RECONNECT", f"重连运行中游戏 #{_gid}，补记停机 {int(gap)}s")
        except Exception:
            pass
        _proc = launcher_mod.get_tracked(_gid)
        if _proc is not None:
            _start_watch(_gid, _proc)

    return app


def _port_in_use(port: int) -> bool:
    """单实例探测：TCP 连接 127.0.0.1:port 是否成功。"""
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", int(port))) == 0


def _looks_like_tgl(port: int) -> bool:
    """占用端口上跑的是不是 TGL（首页特征字符串），防止被其他程序占用的误会。"""
    try:
        import urllib.request
        with urllib.request.urlopen(
                f"http://127.0.0.1:{int(port)}/", timeout=1.5) as r:
            head = r.read(4096).decode("utf-8", "replace")
        # 兼容新旧品牌：旧版 Game Library 正在运行时也要能聚焦，而非误开第二实例。
        return "TGL" in head and ("TCY's General Library" in head or "TCY's Game Library" in head)
    except Exception:
        return False


def _fatal_msgbox(text: str):
    """无控制台（--windowed）下的致命错误提示：Windows 原生消息框，其他平台打印。"""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, text, "TGL", 0x10)   # MB_ICONERROR
    except Exception:
        print(text, file=sys.stderr)


def _mark_meipass_owner():
    """在自身解压目录写入 tgl.owner 标识（TCY 2026-12-01 采纳 DeepSeek 方案二）。
    清理时只删带标识的目录 → 精确归属，其他程序的 _MEI* 永不触碰。"""
    own = getattr(sys, "_MEIPASS", None)
    if own and os.path.isdir(own):
        try:
            with open(os.path.join(own, "tgl.owner"), "w") as f:
                f.write(str(os.getpid()))
        except OSError:
            pass


def _cleanup_stale_mei():
    r"""清理 PyInstaller onefile 强杀残留 _MEI*（方案二：owner 标签精确归属）。
    - 带 tgl.owner 标识的（TGL 自己的残留）：mtime > 1 小时 → 删
    - 无标识的（老版本残留/其他程序）：mtime > 7 天才删（超保守回退清理）
    - 自己的 sys._MEIPASS 始终跳过；被占用目录锁定删除自动失败 → 零风险。
    """
    import shutil as _shutil
    import tempfile as _tempfile
    own = getattr(sys, "_MEIPASS", None)
    tmp = _tempfile.gettempdir()
    removed = 0
    now = time.time()
    try:
        for name in os.listdir(tmp):
            if not name.startswith("_MEI"):
                continue
            d = os.path.join(tmp, name)
            if not os.path.isdir(d) or (own and os.path.realpath(d) == os.path.realpath(own)):
                continue
            # mtime 门槛：运行中/刚创建的目录 mtime 必然是刚刚（竞态免疫）
            try:
                age = now - os.path.getmtime(d)
            except OSError:
                continue
            tagged = os.path.isfile(os.path.join(d, "tgl.owner"))
            if tagged and age < 3600:
                continue
            if not tagged and age < 7 * 86400:
                continue
            try:
                _shutil.rmtree(d)          # 占用中 → 报错跳过
                removed += 1
            except OSError:
                pass
    except OSError:
        pass
    return removed


def main():
    import json as _json
    import webbrowser

    _mark_meipass_owner()   # 先打 owner 标签（清理精确归属的依据）

    # 单实例守卫（TCY/论坛朋友 2026-11-30）：探测在打开 SQLite 之前，
    # 避免双进程并发开库；关网页≠关程序，再次双击应「打开界面」而不是起第二个进程。
    try:
        with open(data_file("tgl_settings.json"), encoding="utf-8") as f:
            port = int(_json.load(f).get("port") or 8081)
    except (OSError, ValueError):
        port = 8081
    if _port_in_use(port):
        if _looks_like_tgl(port):
            webbrowser.open(f"http://127.0.0.1:{port}")
            return   # 已有实例：开浏览器指向它，本进程优雅退出
        _fatal_msgbox(f"端口 {port} 已被其他程序占用，TGL 无法启动。\n"
                      f"请关闭占用该端口的程序，或在设置文件中修改端口。")
        return

    app = create_app()
    threading.Thread(target=_cleanup_stale_mei, daemon=True).start()   # 启动顺手清残留，不阻塞开屏
    threading.Timer(1.0, lambda: webbrowser.open(f"http://127.0.0.1:{port}")).start()
    try:
        app.run(host="127.0.0.1", port=port, debug=False)
    except OSError as e:
        # 兼底：同秒双开等竞态导致绑定失败，不无声崩溃
        _fatal_msgbox(f"端口 {port} 绑定失败（可能已被占用）：{e}")


import threading  # noqa: E402  （main 使用）

if __name__ == "__main__":
    main()
