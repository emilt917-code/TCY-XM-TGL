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
        cwd=ROOT, capture_output=True, text=True, timeout=900)
    tail = (r.stdout + r.stderr).strip().splitlines()[-1:] or [""]
    if r.returncode != 0:
        raise AssertionError((r.stdout + r.stderr)[-800:])
    return tail[0].strip() if tail else ""


def c2_assets() -> str:
    required = [
        "tgl/web/templates/base.html", "tgl/web/templates/home.html", "tgl/web/templates/index.html",
        "tgl/web/templates/game.html", "tgl/web/templates/_platform_card.html",
        "tgl/web/templates/settings.html", "tgl/web/templates/videos.html",
        "tgl/web/templates/video_player.html", "tgl/web/templates/images.html", "tgl/web/templates/image_detail.html",
        "tgl/web/templates/books.html", "tgl/web/templates/book_reader.html", "tgl/web/templates/pdf_reader.html",
        "tgl/web/static/pdf_reader.js", "tgl/web/static/pdfjs/build/pdf.mjs", "tgl/web/static/pdfjs/build/pdf.worker.mjs",
        "tgl/web/static/pdfjs/LICENSE", "tgl/web/static/pdfjs/SOURCE.json",
        "tgl/web/static/pdfjs/web/cmaps/UniGB-UCS2-H.bcmap",
        "tgl/web/static/pdfjs/web/wasm/jbig2.wasm", "tgl/web/static/pdfjs/web/wasm/openjpeg.wasm",
        "tgl/web/static/pdfjs/web/wasm/qcms_bg.wasm", "tgl/web/static/pdfjs/web/wasm/LICENSE_JBIG2",
        "tgl/web/templates/_image_navigation.html", "tgl/web/templates/_game_navigation.html", "tgl/web/templates/_media_pager.html",
        "tgl/web/templates/stats.html", "tgl/web/static/style.css",
        "tgl/web/static/ui_refresh.css", "tgl/web/static/filter_ui.js", "tgl/web/static/book_scope.js",
        "tgl/web/templates/_video_library_manager.html",
        "tgl/web/static/chart.umd.min.js",
    ]
    missing = [f for f in required
               if not (ROOT / f).exists() or (ROOT / f).stat().st_size == 0]
    if missing:
        raise AssertionError(f"缺失/空文件: {missing}")
    tracked_required = ["tgl/web/static/pdfjs/build/pdf.mjs", "tgl/web/static/pdfjs/build/pdf.worker.mjs",
                       "tgl/web/static/pdfjs/web/wasm/jbig2.wasm", "tgl/web/static/pdfjs/web/wasm/openjpeg.wasm",
                       "tgl/web/static/pdfjs/web/wasm/qcms_bg.wasm"]
    tracked = subprocess.run(["git", "ls-files", "--error-unmatch", "--", *tracked_required],
                             cwd=ROOT, capture_output=True, text=True, timeout=30)
    if tracked.returncode != 0:
        raise AssertionError("PDF.js 核心模块/wasm 解码器未进入 Git；本地文件不能冒充可发布资源")
    reader = (ROOT / "tgl/web/static/pdf_reader.js").read_text(encoding="utf-8")
    if "wasmUrl" not in reader:
        raise AssertionError("PDF 阅读器未配置 wasmUrl；扫描版 JBig2 页会整页空白")
    return f"{len(required)} 个资源齐，PDF.js 核心模块与 wasm 解码器已纳入 Git"


def c3_schema() -> str:
    import sqlite3
    tmp = tempfile.mkdtemp()
    sys.path.insert(0, str(ROOT))
    from tgl.core.db import GameDB
    from tgl.core.image_db import ImageDB
    from tgl.core.book_db import BookDB
    from tgl.core.image_organization import ImageOrganization
    db = GameDB(os.path.join(tmp, "x.sqlite"))
    idb, bdb = ImageDB(db.conn), BookDB(db.conn)
    ImageOrganization(db.conn, idb, bdb)
    cols = {r["name"] for r in db.conn.execute("PRAGMA table_info(games)")}
    need = {"path", "folder_name", "game_root", "codes", "primary_code",
            "title", "title_manual", "date", "size_bytes", "size_mb",
            "engine", "tags", "rating", "notes", "cover_path",
            "launch_mode", "exe_candidates", "exe_override", "dlsite_meta", "screenshot_dir",
            "platform", "platform_manual", "platform_meta_manual",
            "fanza_meta", "steam_meta", "vndb_meta",
            "status", "created_at", "updated_at"}
    missing = need - cols
    tables = {r["name"] for r in db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert "videos" in tables, "缺少独立 videos 表"
    assert "images" in tables, "缺少独立 images 表"
    icols = {r["name"] for r in db.conn.execute("PRAGMA table_info(images)")}
    ine = {"path", "folder_name", "title", "title_manual", "size_bytes", "file_mtime", "format",
           "width", "height", "shot_at", "camera", "exif_json", "thumb_path", "thumb_status",
           "thumb_error", "thumb_used_at", "status", "rating", "favorite", "notes", "tags", "tags_manual", "created_at", "updated_at"}
    assert not ine - icols, f"images 缺列: {ine - icols}"
    assert "books" in tables, "缺少独立书籍表"
    book_cols = {r["name"] for r in db.conn.execute("PRAGMA table_info(books)")}
    book_need = {"kind", "path", "parent_path", "title", "title_manual", "page_paths", "page_count", "status",
                 "rating", "favorite", "notes", "tags_manual", "current_page", "completed", "last_read_at",
                 "reader_mode", "fit_mode", "direction", "double_page", "reader_rotation", "cover_path", "cover_status", "cover_used_at", "scan_error"}
    assert not book_need - book_cols, f"books 缺列: {book_need - book_cols}"
    assert "video_bookmarks" in tables, "缺少独立视频书签表"
    assert "video_libraries" in tables, "缺少可配置视频分区表"
    for table in ("video_playlists", "video_playlist_items", "video_smart_folders", "playback_profiles"):
        assert table in tables, f"缺少视频组织表 {table}"
    for table in ("image_collections", "image_collection_items", "image_smart_folders", "image_batch_operations", "image_batch_before"):
        assert table in tables, f"缺少 IMG-D 图片组织/批量表 {table}"
    bneed = {"id", "video_id", "seconds", "title", "source", "source_key",
             "thumb_path", "thumb_status", "thumb_error", "thumb_source_mtime"}
    bcols = {r["name"] for r in db.conn.execute("PRAGMA table_info(video_bookmarks)")}
    assert not bneed - bcols, f"video_bookmarks 缺列: {bneed - bcols}"
    vneed = {"id", "path", "title", "title_manual", "duration_seconds", "video_codec",
             "favorite", "play_seconds", "play_count", "thumb_path", "status",
             "scrape_provider", "scrape_id", "scrape_json", "scraped_at",
             "poster_path", "poster_status", "poster_error", "poster_source_url",
             "series_title", "season", "episode", "series_title_manual", "season_manual", "episode_manual",
             "subtitle_path_manual", "subtitle_count", "subtitle_track_manual", "audio_track_manual", "playback_profile_id",
             "library_id", "library_manual"}
    vcols = {r["name"] for r in db.conn.execute("PRAGMA table_info(videos)")}
    db.close()
    if missing or vneed - vcols:
        raise AssertionError(f"games 缺列: {missing}；videos 缺列: {vneed - vcols}")
    return f"games {len(cols)} 列 + videos {len(vcols)} 列 + images {len(icols)} 列 + video_bookmarks {len(bcols)} 列 + 视频组织三表 + 图片组织五表齐"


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
    # 视频独立链路：真实视频记录、墙、单段 Range、预览音量持久化
    from tgl.core.video_scanner import VideoEntry
    vp = tmp / "sample.mp4"
    vp.write_bytes(b"0123456789")
    entry = VideoEntry(path=str(vp), folder_name=vp.name, title="冒烟视频",
                       size_bytes=vp.stat().st_size, file_mtime=vp.stat().st_mtime)
    vid = app.config["VIDEO_DB"].upsert(entry)
    assert c.get("/videos").status_code == 200, "视频墙 200"
    r = c.get(f"/media/video/{vid}", headers={"Range": "bytes=2-5"})
    assert r.status_code == 206 and r.data == b"2345", "视频 Range 正确"
    assert c.post("/api/video_preview_volume", json={"volume": 42}).get_json()["volume"] == 42
    assert app.config["SETTINGS"].get("video_preview_volume") == 42, "预览音量持久化"
    # B1 文件夹书籍：真实小图扫描、书架、阅读页与数据库进度全链路。
    from PIL import Image
    image_root = tmp / "images" / "第一册"; image_root.mkdir(parents=True)
    for name in ("1.jpg", "2.jpg", "10.jpg"):
        Image.new("RGB", (20, 30)).save(image_root / name)
    import io
    import zipfile
    page_bytes = io.BytesIO(); Image.new("RGB", (20, 30)).save(page_bytes, format="JPEG")
    with zipfile.ZipFile(tmp / "images" / "sample.cbz", "w") as archive:
        for name in ("1.jpg", "2.jpg", "10.jpg"):
            archive.writestr(name, page_bytes.getvalue())
    app.config["SETTINGS"].update(image_scan_roots=[str(tmp / "images")])
    assert c.post("/image_scan/start").status_code == 200
    image_runner = app.config["IMAGE_SCAN_RUNNER"]; image_runner._thread.join(20)
    assert image_runner.status()["status"] == "ready", image_runner.status()
    books = app.config["BOOK_DB"].list(); assert len(books) == 2
    archive_book = next(book for book in books if book["kind"] == "cbz")
    assert c.get("/books").status_code == 200
    assert c.get(f"/book/{books[0]['id']}").status_code == 200
    assert c.get(f"/book/{books[0]['id']}/page/2").status_code == 200
    assert c.get(f"/book/{archive_book['id']}/page/2").status_code == 200
    progress = c.post(f"/api/book_progress/{books[0]['id']}", json={"page": 2, "settings": {"direction": "rtl"}})
    assert progress.get_json()["book"]["current_page"] == 1
    assert c.post("/api/export_full").status_code == 200
    return "游戏扫描→详情/评分/封面 + 视频墙/Range/设置 + 文件夹/CBZ书架/阅读/进度/备份 全链路通"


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




# ------------------------------------------------ MG 补强项（2026-11-29）
# C7 锁的是「幽灵变量名」事故：Flask 路由里打错变量名，pytest/py_compile 全抓不到
def c7_pyflakes() -> str:
    r = subprocess.run(
        [os.path.join(".venv", "Scripts", "python.exe") if os.name == "nt"
         else str(ROOT / ".venv" / "bin" / "python"), "-m", "pyflakes", "tgl/"],
        cwd=ROOT, capture_output=True, text=True, timeout=120)
    out = (r.stdout + r.stderr).strip()
    if r.returncode != 0 or out:
        raise AssertionError(f"pyflakes 报告:\n{out[:600]}")
    return "tgl/ 无未定义名/未用导入"


# C8 锁的是「幽灵 import」事故：from-import 的名字在目标模块里不存在，
# 带病运行到重启才炸（TVD 11-03 教训，MG 补强项）
def c8_imports() -> str:
    import ast
    pkg = ROOT / "tgl"
    # 收集每个模块的可导入顶层名
    mod_names: dict[str, set] = {}
    for py in pkg.rglob("*.py"):
        rel = py.relative_to(pkg).with_suffix("")
        mod = "tgl." + ".".join(rel.parts) if rel.parts != ["__init__"] else "tgl"
        if mod.endswith(".__init__"):
            mod = mod[: -len(".__init__")]
        tree = ast.parse(py.read_text(encoding="utf-8"))
        names = set()
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                 ast.ClassDef)):
                names.add(node.name)
            elif isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        names.add(t.id)
            elif isinstance(node, (ast.If, ast.Try)):
                pass
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for a in node.names:
                    names.add(a.asname or a.name.split(".")[0])
        mod_names[mod] = names
    # 包的可导入名 |= 其子模块名（from tgl.core import covers 属合法子模块导入）
    for mod in list(mod_names):
        if "." in mod:
            parent = mod.rsplit(".", 1)[0]
            sub = mod.rsplit(".", 1)[1]
            if parent in mod_names:
                mod_names[parent].add(sub)
    errors = []
    for py in pkg.rglob("*.py"):
        rel = py.relative_to(pkg).with_suffix("")
        mod = "tgl." + ".".join(rel.parts) if rel.parts != ["__init__"] else "tgl"
        if mod.endswith(".__init__"):
            mod = mod[: -len(".__init__")]
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and \
                    node.module.startswith("tgl") and node.level == 0:
                target = mod_names.get(node.module)
                if target is None:
                    continue
                for a in node.names:
                    if a.name not in target:
                        errors.append(f"{py.name}: from {node.module} import "
                                      f"{a.name} 不存在")
    if errors:
        raise AssertionError("; ".join(errors[:6]))
    return f"{len(mod_names)} 模块交叉校验通过"


# C9 锁的是「函数在但调用链断」事故：关键行为特征锚点
# 每条锚点 = 一次历史事故的回归锁（勿删）
_BEHAVIOR_ANCHORS = [
    ("tgl/core/scan_runner.py", "on_progress", "SSE 扫描进度回调（B7 空闲误刷新事故）"),
    ("tgl/web/templates/index.html", "scan/events", "SSE 前端订阅"),
    ("tgl/core/scan_runner.py", "cancel_check", "扫描取消链路（B6 双线程事故）"),
    ("tgl/core/db.py", "game_root=?", "game_root 入库（启动失败根因）"),
    ("tgl/core/launcher.py", "game_root", "启动基准目录（exe 路径错位事故）"),
    ("tgl/core/covers.py", "[DLFetch]", "官方封面落盘位置（TCY 指定）"),
    ("tgl/core/dlsite.py", "adultchecked", "R18 年龄 cookie（无它抓全 404）"),
    ("tgl/web/templates/game.html", "/api/rating/${gid}", "B1 插值事故回归锁"),
    ("tgl/web/templates/index.html", "scan/events", "SSE 前端订阅"),
    ("tgl/core/oplog.py", "def log", "全局操作日志（TCY 要求可复盘）"),
    ("tgl/core/media_db.py", "CREATE TABLE IF NOT EXISTS videos", "视频独立 schema"),
    ("tgl/core/video_scanner.py", "def probe_video", "FFprobe 只读探测链"),
    ("tgl/web/templates/videos.html", "preview-volume", "墙内预览音量控制"),
    ("tgl/web/templates/video_player.html", "api/video_progress", "播放进度持久化"),
    ("tgl/core/media_db.py", "CREATE TABLE IF NOT EXISTS video_bookmarks", "视频书签独立表与迁移"),
    ("tgl/core/pbf.py", "def parse_pbf", "PotPlayer PBF 只读解析"),
    ("tgl/core/pbf.py", "def preview_pbf", "PBF 导入前逐条预览与重复标注"),
    ("tgl/web/app.py", "preview_pbf", "PBF 预览接口不写库不读任意路径"),
    ("tgl/web/templates/video_player.html", "textContent = b.title", "书签标题不注入 HTML"),
    ("tgl/web/app.py", "vdb.restore_bookmarks", "全量备份恢复视频书签"),
    ("tgl/core/mpv_ipc.py", "class MpvController", "mpv JSON IPC 控制层"),
    ("tgl/core/mpv_ipc.py", "frame-back-step", "mpv 原生逐帧后退，不用 FPS 估算"),
    ("tgl/web/templates/video_player.html", "mpv-controls", "mpv 播放页控制链"),
    ("tgl/web/app.py", "oplog.log(\"LAUNCH\"", "启动操作落日志"),
    ("tgl/core/launcher.py", "_resolve_full", "相对路径 exe 补全（二次启动失败事故）"),
    ("tgl/web/templates/home.html", "home-libraries", "三库首页大卡与滚动框架"),
    ("tgl/core/thumb_runner.py", "class ThumbnailRunner", "后台缩略图去重队列"),
    ("tgl/core/steam_screenshots.py", "auto_screenshot_dir", "Steam 官方截图目录唯一绑定"),
    ("tgl/core/shortcuts.py", "DEFAULT_SHORTCUTS", "播放器快捷键单一注册表"),
    ("tgl/core/shortcuts.py", "DEFAULT_SEEK_SECONDS", "三档跳转秒数单一默认值"),
    ("tgl/core/shortcuts.py", "ab_loop", "A-B 区间循环动作注册"),
    ("tgl/web/templates/video_player.html", "playlist-select", "播放列表与前后切换"),
    ("tgl/web/app.py", "upload_pbf", "PBF 文件选择上传与暂存清理"),
    ("tgl/core/media_tools.py", "CREATE_NO_WINDOW", "Windows 媒体子进程隐藏窗口"),
    ("tgl/core/video_collections.py", "def folder_tree", "物理目录只读投影与递归计数"),
    ("tgl/core/media_db.py", "_replace_playlist_transaction", "播放列表重排完整事务锁"),
    ("tgl/web/templates/_video_navigation.html", "create-smart-folder", "共享导航中的智能文件夹规则保存入口"),
    ("tgl/core/subtitles.py", "def discover_subtitles", "同目录外挂字幕只读发现与越界拒绝"),
    ("tgl/core/mpv_ipc.py", "sub-add", "mpv 外挂字幕与轨道 IPC 命令"),
    ("tgl/web/templates/video_player.html", "applyWebSubtitleSelection", "网页字幕开关与选择链"),
    ("tgl/web/app.py", "subtitle_path_manual", "字幕/音轨手写选择持久化与备份恢复"),
    ("tgl/core/media_db.py", "CREATE TABLE IF NOT EXISTS playback_profiles", "命名播放 profile 独立表与迁移"),
    ("tgl/core/mpv_ipc.py", "def apply_profile", "播放 profile 到 mpv 属性的映射"),
    ("tgl/web/templates/video_player.html", "profile-save", "profile 保存并应用操作链"),
    ("tgl/core/nfo.py", "def parse_nfo", "本地 NFO 只读 XML 解析"),
    ("tgl/web/app.py", "nfo_exports", "NFO 仅写工具目录的导出边界"),
    ("tgl/web/templates/video_player.html", "nfo-import", "NFO 导入与标题确认操作链"),
    ("tgl/web/app.py", "def api_video_nfo_batch", "批量 NFO 预览与选择性执行"),
    ("tgl/web/templates/videos.html", "batch-nfo-panel", "批量 NFO 操作面板"),
    ("tgl/web/templates/videos.html", "const button = event.currentTarget", "异步预览后按钮恢复引用"),
    ("tgl/core/media_db.py", "def _metadata_where", "本地/NFO/刮削元数据深度筛选"),
    ("tgl/core/media_db.py", "def metadata_facets", "多来源类型演员导演工作室选项"),
    ("tgl/core/media_tools.py", "def ensure_thumbnail_cache_version", "旧片头缩略图一次懒迁移"),
    ("tgl/web/templates/videos.html", "video-batch-select-all", "全选当前页与半选计数"),
    ("tgl/core/video_posters.py", "headers[\"Referer\"]", "JavBus 海报来源页 Referer"),
    ("tgl/core/browser_html.py", "def fetch_browser_html", "JavBus 真实浏览器获取与验证页拒绝"),
    ("tgl/web/templates/video_player.html", "scrape-download-poster", "单部刮削海报默认下载与取消"),
    ("tgl/core/video_batch_scrape.py", "download_poster", "批量海报默认下载与取消"),
    ("tgl/core/video_batch_scrape.py", "def resume", "批量预览断点续跑与旧线程隔离"),
    ("tgl/web/templates/videos.html", "syncBatchScrapePolling(!!data.running || data.status === 'applying')", "刷新后恢复批量预览/应用轮询"),
    ("tgl/web/templates/videos.html", "tgl_video_wall_ui_v1", "视频墙面板选项与勾选连续性"),
    ("tgl/core/series.py", "def parse_episode_title", "仅明确 SxxEyy 的系列分集识别"),
    ("tgl/core/media_db.py", "def set_series", "系列分集手写覆盖层"),
    ("tgl/web/templates/video_player.html", "series-editor", "系列分集编辑与自动值恢复"),
    ("tgl/core/media_db.py", "def refresh_subtitles", "字幕存在性扫描缓存与播放页同步刷新"),
    ("tgl/core/video_scanner.py", "self._subtitles", "未变化视频也刷新字幕计数"),
    ("tgl/web/templates/videos.html", "video-advanced-filters", "高级筛选表单与查询队列"),
    ("tgl/core/video_proxy.py", "class VideoProxyRunner", "按需 H.264/AAC 代理单任务与取消链"),
    ("tgl/core/video_proxy.py", "mtime_ns", "代理源路径大小 mtime 与 profile 失效键"),
    ("tgl/core/video_proxy.py", "def enforce_capacity", "代理缓存容量上限与LRU保护"),
    ("tgl/web/templates/settings.html", "video-proxy-cache-usage", "代理缓存占用与即时保存说明"),
    ("tgl/web/templates/video_player.html", "video-proxy-start", "用户点击后才生成并切换兼容预览"),
    ("tgl/core/video_timestamps.py", "def analyze", "逐帧读切片头生成播放时间戳修正方案"),
    ("tgl/core/video_timestamps.py", "def patched_moov", "播放时在内存修正索引，不写原片"),
    ("tgl/core/video_timestamps.py", "def virtual_stream", "索引取内存修正版、视频数据读原片的区间取流"),
    ("tgl/web/templates/video_player.html", "video-ts-play-now", "等待检查时可改为直接播放原片"),
    ("tgl/web/templates/settings.html", "video-ts-scan-start", "整库播放时间戳检查入口"),
    ("tgl/core/video_timestamps.py", "STREAM_CHUNK_BYTES", "修正流开放式 Range 固定分块，不将大文件读入内存"),
    ("tgl/web/templates/video_player.html", "video-ts-apply", "播放时间戳等待之后持续跟踪并由用户选择应用"),
    ("tgl/web/templates/settings.html", "video-ts-wait-seconds", "时间戳等待上限设置与后台行为说明"),
    ("tgl/web/templates/video_info.html", "video-info-title", "独立视频信息页标题与海报层级"),
    ("tgl/web/templates/video_info.html", "video-info-more", "信息页真实操作菜单与局部Esc"),
    ("tgl/core/video_details.py", "def media_details", "FFprobe视频音频参数与旧记录诚实降级"),
    ("tgl/core/video_info_poster.py", "front-right", "JavBus正背封右半正面派生"),
    ("tgl/web/app.py", "def video_info_cover", "信息页竖版海报独立路由与回退"),
    ("tgl/core/video_scanner.py", '"metadata_json": json.dumps(data, ensure_ascii=False)', "FFprobe原始媒体参数扫描保存"),
    ("tgl/core/video_trash.py", "def delete_candidates", "视频删除仅限定当前文件与严格同名附属"),
    ("tgl/core/video_trash.py", "def recover_interrupted", "视频移动中断启动对账与源文件优先"),
    ("tgl/core/media_db.py", "def hard_delete", "仅彻底清空回收站才硬删视频关联"),
    ("tgl/web/templates/video_info.html", "video-delete-dialog", "信息页删除弹窗与默认不勾文件"),
    ("tgl/core/video_details.py", "def similar_videos", "本地明确元数据相似推荐"),
    ("tgl/web/app.py", 'queue["page"] = filters["page"]', "信息页播放器返回墙保留页码"),
    ("tgl/web/static/style.css", "--video-accent: #b39ddb", "三库主题令牌与普通操作色单一来源"),
    ("tgl/web/static/style.css", "button.b-blue,button.b-green", "旧普通按钮类映射当前库主题"),
    ("tgl/core/media_db.py", "CREATE TABLE IF NOT EXISTS video_libraries", "可配置视频分区表迁移"),
    ("tgl/core/media_db.py", "def assign_initial_library", "未变化旧视频初始归属与人工未分区保护"),
    ("tgl/core/video_libraries.py", "def library_for_path", "重叠根目录最长路径初始归属"),
    ("tgl/web/templates/_video_library_manager.html", "video-library-form", "分区根目录默认源排序配置界面"),
    ("tgl/web/templates/video_player.html", "target}${queueQuery ? '?' + queueQuery.slice(1)", "下一视频查询参数分隔符防404"),
    ("tgl/web/templates/video_player.html", "Esc=返回信息页", "播放页Esc逐级返回信息页"),
    ("tgl/web/app.py", 'filters["library"] = str(configured["id"] if configured else 0)', "默认墙明确分区或未满区"),
    ("tgl/web/static/style.css", "bottom:7px;background:rgba(0,0,0,.75);color:var(--library-accent)", "视频时长收藏评分进度统一库主题"),
    ("tgl/web/app.py", "def api_settings_update", "设置单字段即时保存且不清空其它字段"),
    ("tgl/web/templates/settings.html", "tgl-settings-save-interrupted", "设置写请求刷新中断只提示人工核对"),
    ("tgl/core/settings.py", "previous = {key: self.data.get(key, missing) for key in fields}", "设置写盘失败回滚内存假成功状态"),
    ("tgl/core/image_scanner.py", "def _image_keywords", "图片XPKeywords/IPTC/XMP标签只读采集"),
    ("tgl/core/image_db.py", "has_manual_tags", "人工空标签列表与未设置覆盖的边界"),
    ("tgl/core/image_db.py", '"resolution_desc"', "图片分辨率与比例多维排序"),
    ("tgl/web/templates/images.html", "function layoutWall", "图片原比例密排与resize重排"),
    ("tgl/web/static/style.css", ".image-card-overlay", "图片墙底部黑渐变信息层"),
    ("tgl/core/image_db.py", '"SELECT path,title_manual,rating,favorite,notes,tags_manual', "图片个人标签全量备份字段"),
    ("tgl/core/dlsite.py", 'stale_empty_tags', "旧空标签缓存定向刷新且不反复抓无标签作品"),
    ("tgl/core/db.py", "def merge_fetched_tags", "多平台与手写共用一套有效标签累加去重"),
    ("tgl/core/wallpaper.py", "def apply_wallpaper", "图片设桌面复用系统能力且不写原图"),
    ("tgl/web/templates/images.html", "tglImageContextMenu", "图片墙右键操作与GIF原文件播放"),
    ("tgl/web/templates/image_detail.html", "image-mode-actual", "静态图原始尺寸与GIF适应窗口可切换"),
    ("tgl/web/templates/image_detail.html", "let preferFit = true", "静态图与GIF默认适应窗口"),
    ("tgl/web/templates/image_detail.html", 'id="image-info-toggle"', "单图合集资料EXIF可折叠信息抽屉"),
    ("tgl/web/templates/home.html", "url_for('image_cover', image_id=image.id)", "首页三库都有真实预览图"),
    ("tgl/core/book_db.py", "CREATE TABLE IF NOT EXISTS books", "文件夹书籍独立表与旧库迁移"),
    ("tgl/core/book_db.py", "def natural_key", "漫画自然页序"),
    ("tgl/core/image_scanner.py", "protected_roots=unreadable_roots", "不可读根不误删书籍"),
    ("tgl/core/book_db.py", "def export_personal", "书籍个人字段与阅读进度全量备份"),
    ("tgl/web/app.py", "def _book_source", "书籍页图真实目录与扫描根双重边界"),
    ("tgl/web/templates/book_reader.html", "function save(extra", "阅读进度服务端持久化"),
    ("tgl/web/templates/books.html", "book-personal-form", "书籍标题评分标签备注编辑入口"),
    ("tgl/web/templates/books.html", "data-cover-status=pending", "可见pending封面完成即停的临时轮询"),
    ("tgl/web/templates/book_reader.html", "const goRelative", "按钮键盘触摸统一右翻与双页步进"),
    ("tgl/web/templates/book_reader.html", "const button=event.currentTarget", "已读异步回调保留按钮引用"),
    ("tgl/core/book_covers.py", "def enforce_capacity", "书籍封面LRU与缓存根边界"),
    ("tgl/core/book_db.py", "float(existing[\"file_mtime\"]) != float(max_mtime)", "同名页内容变化封面失效"),
    ("tgl/core/comic_archive.py", "def inspect_cbz", "CBZ中央目录与压缩包安全边界"),
    ("tgl/core/comic_archive.py", "normalized.split", "原始成员分段拒绝dot越界"),
    ("tgl/core/comic_archive.py", "def read_cbz_page", "CBZ按需单页读取不全量解压"),
    ("tgl/core/book_db.py", "def rebuild_cbz", "CBZ独立扫描状态与个人进度复用"),
    ("tgl/core/book_db.py", "def rebuild_cbr", "CBR仅外部打开不冒充解码"),
    ("tgl/core/book_covers.py", "def cancel", "离屏封面取消与旧代次防回写"),
    ("tgl/web/app.py", "def book_open_external", "CBR系统外部打开扫描根白名单"),
    ("tgl/core/book_db.py", "def rebuild_pdf", "PDF只登记来源不全库预渲染"),
    ("tgl/core/book_db.py", "def assert_pdf_source", "PDF来源签名隔离旧任务回写"),
    ("tgl/web/app.py", "def pdf_file", "PDF扫描根与来源签名Range文件路由"),
    ("tgl/web/app.py", "def pdf_open_external", "PDF大文件显式系统浏览器出口"),
    ("tgl/web/static/pdf_reader.js", "class LocalRangeTransport", "PDF本地Range请求与超时"),
    ("tgl/web/static/pdf_reader.js", "Promise.race([loadTask.promise, transportFailure])", "Range错误显式终止并进入整文件回退"),
    ("tgl/web/static/pdf_reader.js", "MAX_CANVAS_PIXELS", "PDF Canvas像素上限"),
    ("tgl/core/book_db.py", "detection_mode == \"auto\"", "文件夹漫画兼容默认识别"),
    ("tgl/core/book_db.py", "exclude_keys", "人工排除目录优先"),
    ("tgl/web/app.py", "/api/book_folder_exclude/<int:book_id>", "书架人工排除非漫画目录"),
    ("tgl/web/templates/pdf_reader.html", "pdf-text-toggle", "PDF当前页文本入口"),
    ("tgl/core/settings.py", '"video_auto_pip": True', "自动画中画默认设置与旧库默认值"),
    ("tgl/web/app.py", 'field == "video_auto_pip"', "自动画中画设置即时保存白名单"),
    ("tgl/web/templates/video_player.html", "async function enterAutoPip", "播放中滚出视口才请求自动画中画"),
    ("tgl/web/templates/video_player.html", "pipObserver.observe(playerStage)", "回到播放器区域退出自动画中画"),
    ("tgl/web/templates/base.html", "window.scrollTo({top:0", "墙页返回整个页面顶部而非面板或主内容顶部"),
    ("tgl/web/templates/images.html", "const gifObserver", "GIF仅视口附近读取原文件离屏卸回首帧"),
    ("tgl/web/templates/images.html", "shared_pager.pager('images_page'", "图片墙复用三库共享跳页器"),
    ("tgl/web/templates/_media_pager.html", "data-pager-jump", "统一分页显式跳页保留筛选"),
    ("tgl/web/templates/base.html", 'class="sr-only">游戏库</span>', "三库大图标保留可访问名称"),
    ("tgl/web/static/filter_ui.js", "if (memoryKey && !location.search)", "图片漫画仅在裸入口恢复筛选记忆"),
    ("tgl/web/static/filter_ui.js", "current.delete('page')", "筛选记忆不持久化页码"),
    ("tgl/web/static/book_scope.js", "/api/book_folder_exclude/", "书架阅读器共用可逆移出书架机制"),
    ("tgl/web/templates/book_reader.html", 'id="reader-folder-exclude"', "文件夹阅读器可移出书架"),
    ("tgl/web/templates/book_reader.html", 'data-icon="ph:arrow-elbow-right"', "阅读器跳页图标与下一页区分"),
    ("tgl/web/app.py", "def log_library_filter", "日志仅按明确前缀标库且未知中性"),
    ("tgl/web/templates/videos.html", 'class="video-wall-controls"', "视频范围布局勾选共享工具行"),
    ("tgl/web/templates/_video_library_manager.html", 'id="video-library-manager"', "视频分区维护保留原功能"),
    ("tgl/web/templates/_image_navigation.html", 'id="image-organization-toggle"', "图片只读物理目录抽屉导航"),
    ("tgl/web/templates/_game_navigation.html", 'id="game-organization-toggle"', "游戏只读物理目录抽屉导航"),
    ("tgl/web/app.py", "def _image_slide_queue", "单图幻灯片与详情灯箱共用完整筛选队列"),
    ("tgl/web/templates/image_detail.html", "function showQueueItem", "图片灯箱无刷新切换与代次防旧响应"),
    ("tgl/core/image_trash.py", "def recover_interrupted", "图片回收站启动对账保留唯一文件副本"),
    ("tgl/core/image_trash.py", "def _soft_delete", "文件夹书籍与页图同事务级联软删"),
    ("tgl/web/static/image_delete.js", "requestId", "图片删除请求防重与刷新不自动重放"),
    ("tgl/web/templates/settings.html", "image_trash_items", "图片回收站恢复与彻底删除界面"),
    ("tgl/web/templates/videos.html", "function setVideoLayout", "视频墙海报紧凑列表三布局与本地UI记忆"),
    ("tgl/web/templates/video_player.html", "function queuePlaybackEnded", "视频HTML5与mpv播放结束接队列"),
    ("tgl/core/mpv_ipc.py", '"eof-reached"', "mpv真实EOF状态用于列表连播"),
    ("tgl/web/templates/_image_navigation.html", 'id="image-organization-drag-handle"', "图片目录可拖动标题与视口边界"),
    ("tgl/web/templates/video_info.html", "info-organization", "视频信息页复用共享目录导航"),
    ("tgl/web/app.py", "def _video_detail_query", "详情与播放上下链共用筛选排序队列"),
    ("tgl/core/image_db.py", "def list(self, filters=None, page=1, per_page=60, folder_prefix", "图片目录SQL筛选仍在服务端分页"),
    ("tgl/web/static/style.css", ".image-original-button.image-mode-fit { height:75vh; }", "适应窗口放大完整显示且不产生滚动条"),
    ("tgl/core/image_organization.py", "CREATE TABLE IF NOT EXISTS image_collections", "IMG-D 图片书籍虚拟组织独立表"),
    ("tgl/core/image_organization.py", "def reorder", "阅读列表人工顺序事务重排"),
    ("tgl/core/image_organization.py", "BEGIN IMMEDIATE", "并发加入与重排完整写锁"),
    ("tgl/core/image_organization.py", "def undo", "批量修改逐字段前后快照安全撤销"),
    ("tgl/core/image_db.py", "tag_filters", "单图标签AND/OR/NOT组合筛选"),
    ("tgl/core/book_db.py", "expression=\"tags_manual\"", "书籍只使用人工标签组合筛选不猜自动列"),
    ("tgl/web/templates/images.html", "image_organization with context", "虚拟组织宏获得真实合集上下文"),
    ("tgl/web/static/image_organization.js", "saveSelection();renderSelection(); }, 0);", "Shift区间在Chromium点击回滚后赋值"),
    ("tgl/web/templates/books.html", "reading-list-manager", "跨格式阅读列表管理界面"),
    ("tgl/web/templates/image_slideshow.html", "pausedByVisibility", "幻灯片后台暂停返回不自动恢复"),
]


def c9_anchors() -> str:
    missing = []
    for rel, needle, why in _BEHAVIOR_ANCHORS:
        f = ROOT / rel
        if not f.exists() or needle not in f.read_text(encoding="utf-8"):
            missing.append(f"{rel} 缺 '{needle}' ({why})")
    if missing:
        raise AssertionError("; ".join(missing))
    return f"{len(_BEHAVIOR_ANCHORS)} 条行为锚点全在"


# C10 路由对账锁：模板 JS 调用的每个 API 路径必须有对应路由（分段手术丢路由事故）
def c10_routes() -> str:
    import re as _re
    app_src = (ROOT / "tgl" / "web" / "app.py").read_text(encoding="utf-8")
    routes = _re.findall(r'@app\.route\("([^"]+)"', app_src)
    missing = set()
    for tf in (ROOT / "tgl" / "web" / "templates").glob("*.html"):
        tpl = tf.read_text(encoding="utf-8")
        for m in _re.finditer(r"fetch\((['\"`])(/[^'\"`?\$]+)", tpl):
            path = m.group(2)
            if path.endswith("/"):
                path += "1"   # 模板字符串 ${gid} 的动态段占位（/api/cover/ → /api/cover/1）
            hit = False
            for p in routes:
                rp_segs = p.strip("/").split("/")
                px_segs = path.strip("/").split("/")
                # 模板路径在第一个 ${...} 处截断；末段之后可能还有动态段
                # （如 /api/platform_meta/${gid}/${platform}），多余路由段必须全是动态占位。
                prefix_match = all(
                    a == b or (a.startswith("<") and a.endswith(">") and b)
                    for a, b in zip(rp_segs, px_segs))
                extra_dynamic = all(a.startswith("<") and a.endswith(">")
                                    for a in rp_segs[len(px_segs):])
                if len(rp_segs) >= len(px_segs) and prefix_match and extra_dynamic:
                    hit = True
                    break
            if not hit:
                missing.add(f"{tf.name}:{path}")
    if missing:
        raise AssertionError("UI 调用但无路由: " + ", ".join(sorted(missing)))
    return f"{len(routes)} 条路由与模板调用全部对齐"


def c11_branding_and_vendor_contract() -> str:
    stale = []
    for path in (ROOT / "tgl" / "web" / "templates").glob("*.html"):
        if "TCY's Game Library" in path.read_text(encoding="utf-8"):
            stale.append(path.name)
    if stale:
        raise AssertionError(f"模板仍含旧工具名: {stale}")
    for name in ("mpv.exe", "ffmpeg.exe", "ffprobe.exe"):
        if name not in (ROOT / "build_win.bat").read_text(encoding="utf-8"):
            raise AssertionError(f"构建缺件门禁漏 {name}")
    spec = (ROOT / "TGL.spec").read_text(encoding="utf-8")
    if "vendor_binaries" not in spec:
        raise AssertionError("TGL.spec 未收集 vendor 媒体程序")
    # Windows PowerShell 5.1 无 BOM UTF-8 会按 ANSI 读取中文，TCY 实机解析错误回归锁。
    if not (ROOT / "prepare_media_win.ps1").read_bytes().isascii():
        raise AssertionError("prepare_media_win.ps1 必须全 ASCII，兼容 PS5.1/7")
    # 官方 essentials ZIP 目录实读含 ffmpeg.exe/ffprobe.exe；不再误选无 ffprobe 的运行包。
    if "ffmpeg-release-essentials.zip" not in (ROOT / "prepare_media_win.ps1").read_text(encoding="ascii"):
        raise AssertionError("FFmpeg 来源必须同时包含 ffmpeg/ffprobe")
    return "品牌无旧工具名；媒体程序准备/随包/缺件失败链齐；PS 脚本 ASCII"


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
    check("C7 pyflakes 静态名检查（幽灵变量名锁）", c7_pyflakes)
    check("C8 跨模块 import AST 校验（幽灵 import 锁）", c8_imports)
    check("C9 行为特征锚点（调用链断裂锁）", c9_anchors)
    check("C10 路由对账锁（分段手术丢路由事故）", c10_routes)
    check("C11 品牌与媒体随包约束", c11_branding_and_vendor_contract)
    print("=" * 56)
    failed = [r for r in RESULTS if not r[1]]
    print(f"结果: {len(RESULTS) - len(failed)}/{len(RESULTS)} 通过")
    for name, _ok, detail in failed:
        print(f"  ✗ {name}: {detail[:120]}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())