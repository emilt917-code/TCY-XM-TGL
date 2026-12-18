from pathlib import Path

from PIL import Image

from tgl.web.app import create_app


ROOT = Path(__file__).parents[1]


def test_shared_pager_has_real_edges_numbers_size_and_explicit_jump(tmp_path):
    root = tmp_path / "images"
    root.mkdir()
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    app.config["SETTINGS"].update(image_scan_roots=[str(root)], image_page_size=12)
    idb = app.config["IMAGE_DB"]
    for index in range(32):
        path = root / f"{index}.jpg"
        Image.new("RGB", (20, 30), "navy").save(path)
        stat = path.stat()
        idb.upsert({"path": str(path), "folder_name": "images", "title": path.stem,
                    "size_bytes": stat.st_size, "file_mtime": stat.st_mtime,
                    "format": "jpg", "width": 20, "height": 30})
    html = app.test_client().get("/images?page=2").get_data(as_text=True)
    assert html.count('class="jump-input"') == 2
    assert html.count('class="pager-jump" data-pager-jump') == 2
    assert 'data-page="first"' in html and 'data-page="last"' in html
    assert 'class="pager-number active" href="/images?page=2" aria-current="page"' in html
    assert "每页 12 张" in html and "共 32 张" in html
    assert 'data-icon="ph:arrow-elbow-right"' in html
    assert 'aria-disabled="true"' in app.test_client().get("/images?page=3").get_data(as_text=True)


def test_library_icon_accessibility_grouped_filters_and_memory_keys():
    base = (ROOT / "tgl/web/templates/base.html").read_text(encoding="utf-8")
    assert base.count('class="sr-only">游戏库</span>') == 1
    assert base.count('class="sr-only">视频库</span>') == 1
    assert base.count('class="sr-only">图片库</span>') == 1
    assert 'aria-label="游戏库"' in base and 'aria-label="视频库"' in base and 'aria-label="图片库"' in base
    images = (ROOT / "tgl/web/templates/images.html").read_text(encoding="utf-8")
    books = (ROOT / "tgl/web/templates/books.html").read_text(encoding="utf-8")
    videos = (ROOT / "tgl/web/templates/videos.html").read_text(encoding="utf-8")
    assert "tgl-image-filters-v1" in images and "tgl-book-filters-v1" in books
    assert images.count('class="filter-primary"') == 1 and books.count('class="filter-primary"') == 1
    assert videos.count('class="filter-primary"') == 1
    assert "id=\"video-maintenance\"" in videos and "_video_library_manager.html" in videos
    assert "id=\"video-wall-controls\"" not in videos  # class，不是 id
    assert 'class="video-wall-controls"' in videos
    script = (ROOT / "tgl/web/static/filter_ui.js").read_text(encoding="utf-8")
    assert "if (memoryKey && !location.search)" in script
    assert "current.delete('page')" in script and "event.isComposing" in script
    assert "localStorage.removeItem(memoryKey)" in script
    css = (ROOT / "tgl/web/static/ui_refresh.css").read_text(encoding="utf-8")
    assert ".image-filters>.filter-primary,.image-filters>.filter-advanced{grid-column:1/-1}" in css
    assert ".filter-primary>button[type=submit]{grid-column:2}" in css


def test_log_library_mapping_is_explicit_and_neutral_for_unknown(tmp_path):
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    classify = app.jinja_env.filters["log_library"]
    assert classify("[IMAGE-SCAN] done") == "image"
    assert classify("[COMIC-FOLDER-EXCLUDE] path") == "image"
    assert classify("[VIDEO-DELETE] id") == "video"
    assert classify("[MPV-IPC] eof") == "video"
    assert classify("[STEAM-IMPORT] done") == "game"
    assert classify("[SCAN] ordinary global scan") == ""
    assert classify("unclassified message") == ""


def test_folder_book_reader_has_reversible_exclude_and_distinct_jump_icon(tmp_path):
    reader = (ROOT / "tgl/web/templates/book_reader.html").read_text(encoding="utf-8")
    shelf = (ROOT / "tgl/web/templates/books.html").read_text(encoding="utf-8")
    shared = (ROOT / "tgl/web/static/book_scope.js").read_text(encoding="utf-8")
    assert 'id="reader-folder-exclude"' in reader
    assert 'data-icon="ph:folder-minus"' in reader and 'data-icon="ph:folder-minus"' in shelf
    assert '/api/book_folder_exclude/' in shared
    assert "comic_exclude_paths" in shared and "不删除单图、个人资料或原文件" in shared
    assert 'data-icon="ph:arrow-elbow-right"' in reader
    jump = reader.split('id="reader-jump"', 1)[1].split("</form>", 1)[0]
    assert 'data-icon="ph:caret-right"' not in jump


def test_theme_scope_and_chart_palette_do_not_reuse_library_colors():
    css = (ROOT / "tgl/web/static/ui_refresh.css").read_text(encoding="utf-8")
    stats = (ROOT / "tgl/web/templates/stats.html").read_text(encoding="utf-8")
    logs = (ROOT / "tgl/web/templates/logs.html").read_text(encoding="utf-8")
    assert "#stats-game .sec" in css and "#stats-video .sec" in css and "#stats-image .sec" in css
    assert "#settings-game .sec" in css and "#settings-video .sec" in css and "#settings-image .sec" in css
    assert ".log-line[data-library=game]" in css and ".log-line[data-library=video]" in css and ".log-line[data-library=image]" in css
    assert "log_library" in logs and "未知来源保持中性" in logs
    for color in ("#4fc3f7", "#81c784", "#ffb74d", "#f48fb1", "#ce93d8"):
        assert color not in stats.split("const chartColors", 1)[1].split("];", 1)[0]
