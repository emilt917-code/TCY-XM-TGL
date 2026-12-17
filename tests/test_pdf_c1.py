import base64
import hashlib
import io
import os

from PIL import Image

from tgl.core.book_db import BookDB
from tgl.core.db import GameDB
from tgl.core.image_db import ImageDB
from tgl.core.image_scanner import ImageScanRunner
from tgl.core.settings import Settings
from tgl.web.app import create_app


def _setup(tmp_path):
    root = tmp_path / 'source'; root.mkdir()
    tool = tmp_path / 'tool'; tool.mkdir()
    app = create_app(str(tool / 'db.sqlite'), str(tool / 'settings.json'))
    app.config['SETTINGS'].update(image_scan_roots=[str(root)])
    return root, tool, app


def _scan(tool, app):
    runner = ImageScanRunner(app.config['IMAGE_DB'], app.config['SETTINGS'], lambda name: str(tool / name), book_db=app.config['BOOK_DB'])
    runner.start(); runner._thread.join(20)
    assert not runner._thread.is_alive()
    assert runner.status()['status'] == 'ready', runner.status()
    return runner


def _register(root, tool, app, name='book.pdf', payload=None):
    path = root / name
    path.write_bytes(payload or b'%PDF-1.4\nlocal test only\n%%EOF\n')
    _scan(tool, app)
    return path, app.config['BOOK_DB'].get_by_path(str(path))


def _signature(book):
    return {'size_bytes': book['size_bytes'], 'file_mtime': book['file_mtime']}


def _jpeg(size=(80, 120)):
    output = io.BytesIO(); Image.new('RGB', size, 'navy').save(output, format='JPEG')
    return output.getvalue()


def test_pdf_scan_is_registration_only_and_does_not_touch_source(tmp_path):
    root, tool, app = _setup(tmp_path)
    path, book = _register(root, tool, app)
    assert book['kind'] == 'pdf' and book['status'] == 'active' and book['page_count'] == 0
    assert book['pages'] == [] and book['cover_status'] == 'pending'
    assert app.config['IMAGE_DB'].get_by_path(str(path)) is None
    assert not list(root.iterdir())[0].is_dir()
    assert hashlib.sha256(path.read_bytes()).hexdigest() == hashlib.sha256(b'%PDF-1.4\nlocal test only\n%%EOF\n').hexdigest()
    assert app.test_client().get('/books?kind=pdf').status_code == 200
    assert len(app.config['BOOK_DB'].list({'kind': 'pdf'})) == 1
    assert not list(tool.glob('book_covers/*.jpg'))


def test_pdf_range_full_get_and_signature_root_boundary(tmp_path):
    root, tool, app = _setup(tmp_path)
    path, book = _register(root, tool, app)
    c = app.test_client()
    url = f"/pdf/{book['id']}/file?size={book['size_bytes']}&mtime={book['file_mtime']}"
    response = c.get(url, headers={'Range': 'bytes=1-4'})
    assert response.status_code == 206 and response.data == b'PDF-'
    assert response.headers['Content-Range'] == f'bytes 1-4/{book["size_bytes"]}'
    assert response.headers['Accept-Ranges'] == 'bytes'
    assert c.get(url).status_code == 200 and c.get(url).data == path.read_bytes()
    assert c.head(url).status_code == 200
    assert c.get(f"/pdf/{book['id']}/file?size={book['size_bytes']}&mtime=0").status_code == 404
    app.config['SETTINGS'].update(image_scan_roots=[str(tmp_path / 'other')])
    assert c.get(url).status_code == 404


def test_pdf_metadata_validation_error_retry_and_old_signature_rejected(tmp_path):
    root, tool, app = _setup(tmp_path)
    path, book = _register(root, tool, app)
    c = app.test_client(); source = _signature(book)
    assert c.post(f"/api/pdf_metadata/{book['id']}", json={'page_count': 0, 'source': source}).status_code == 400
    assert c.post(f"/api/pdf_metadata/{book['id']}", json={'page_count': True, 'source': source}).status_code == 400
    assert c.post(f"/api/pdf_metadata/{book['id']}", json={'page_count': 200001, 'source': source}).status_code == 400
    assert c.post(f"/api/pdf_metadata/{book['id']}", json={'page_count': 9, 'source': {}}).status_code == 409
    assert c.post(f"/api/pdf_metadata/{book['id']}", json={'page_count': 9, 'source': source}).json['book']['page_count'] == 9
    assert c.post(f"/api/book_progress/{book['id']}", json={'page': 7, 'settings': {'reader_rotation': 90, 'reader_mode': 'continuous'}}).json['book']['current_page'] == 6
    assert c.post(f"/api/pdf_metadata/{book['id']}", json={'page_count': 4, 'source': source}).json['book']['current_page'] == 3
    error = c.post(f"/api/pdf_error/{book['id']}", json={'message': '损坏测试', 'source': source})
    assert error.status_code == 200 and error.json['book']['status'] == 'error'
    assert len(app.config['BOOK_DB'].list({'reading': 'error'})) == 1
    assert c.post(f"/api/book_progress/{book['id']}", json={'page': 2}).status_code == 400
    retry = c.post(f"/api/pdf_metadata/{book['id']}", json={'page_count': 4, 'source': source})
    assert retry.json['book']['status'] == 'active' and retry.json['book']['scan_error'] == ''
    path.write_bytes(b'%PDF-new-source\n%%EOF')
    os.utime(path, (path.stat().st_mtime + 10, path.stat().st_mtime + 10))
    assert c.post(f"/api/pdf_metadata/{book['id']}", json={'page_count': 2, 'source': source}).status_code == 409
    assert c.post(f"/api/book_progress/{book['id']}", json={'page': 1, 'source': source}).status_code == 409
    _scan(tool, app)
    assert c.post(f"/api/pdf_metadata/{book['id']}", json={'page_count': 2, 'source': source}).status_code == 409
    new_source = _signature(app.config['BOOK_DB'].get(book['id']))
    assert c.post(f"/api/pdf_metadata/{book['id']}", json={'page_count': 2, 'source': new_source}).status_code == 200


def test_pdf_cover_validates_jpeg_and_signed_source(tmp_path):
    root, tool, app = _setup(tmp_path)
    path, book = _register(root, tool, app)
    c = app.test_client(); source = _signature(book)
    assert c.post(f"/api/pdf_cover/{book['id']}", json={'jpeg': 'not-base64', 'source': source}).status_code == 400
    assert c.post(f"/api/pdf_cover/{book['id']}", json={'jpeg': base64.b64encode(b'not jpeg').decode(), 'source': source}).status_code == 400
    stale = dict(source, file_mtime=0)
    assert c.post(f"/api/pdf_cover/{book['id']}", json={'jpeg': base64.b64encode(_jpeg()).decode(), 'source': stale}).status_code == 409
    response = c.post(f"/api/pdf_cover/{book['id']}", json={'jpeg': base64.b64encode(_jpeg()).decode(), 'source': source})
    assert response.status_code == 200 and response.json['cover_status'] == 'ok'
    cover = c.get(f"/book_cover/{book['id']}")
    assert cover.status_code == 200 and cover.data[:2] == b'\xff\xd8'
    assert app.config['BOOK_DB'].get(book['id'])['cover_status'] == 'ok'
    assert not list(tool.glob('book_covers/*.tmp'))


def test_pdf_missing_restore_and_rescan_preserves_personal_progress(tmp_path):
    root, tool, app = _setup(tmp_path)
    path, book = _register(root, tool, app)
    bdb = app.config['BOOK_DB']; source = _signature(book)
    bdb.update_pdf_metadata(book['id'], 6, source)
    bdb.set_progress(book['id'], page=4, settings={'reader_rotation': 270})
    bdb.set_personal(book['id'], {'rating': 5, 'favorite': True, 'notes': '个人笔记'})
    path = path.rename(root / 'elsewhere.tmp'); _scan(tool, app)
    assert bdb.get(book['id'])['status'] == 'missing'
    path = path.rename(root / 'book.pdf'); _scan(tool, app)
    restored = bdb.get(book['id'])
    assert restored['status'] == 'active' and restored['rating'] == 5 and restored['favorite']
    assert restored['notes'] == '个人笔记' and restored['current_page'] == 3 and restored['reader_rotation'] == 270


def test_pdf_backup_rotation_progress_clamp_and_validation(tmp_path):
    root, tool, app = _setup(tmp_path)
    _, book = _register(root, tool, app)
    bdb = app.config['BOOK_DB']; source = _signature(book)
    bdb.update_pdf_metadata(book['id'], 4, source)
    bdb.set_progress(book['id'], page=3, completed=True, settings={'reader_mode': 'continuous', 'fit_mode': 'width', 'reader_rotation': 180})
    bdb.set_personal(book['id'], {'rating': 4, 'favorite': True, 'tags_manual': ['合集']})
    backup = bdb.export_personal()
    bdb.update_pdf_metadata(book['id'], 2, source)
    bdb.set_personal(book['id'], {'rating': 0, 'favorite': False, 'notes': '', 'tags_manual': []})
    assert bdb.restore_personal(backup)['updated'] == 1
    restored = bdb.get(book['id'])
    assert restored['current_page'] == 1 and restored['completed'] and restored['rating'] == 4
    assert restored['reader_rotation'] == 180 and restored['reader_mode'] == 'continuous' and restored['tags'] == ['合集']
    bad = dict(backup[0], reader_rotation=45)
    before = bdb.get(book['id'])['reader_rotation']
    try:
        bdb.restore_personal([bad])
    except ValueError:
        pass
    assert bdb.get(book['id'])['reader_rotation'] == before


def test_pdf_external_open_is_explicit_signed_and_mocked(tmp_path, monkeypatch):
    root, tool, app = _setup(tmp_path)
    _, book = _register(root, tool, app)
    calls = []
    monkeypatch.setattr('tgl.core.browser_html.find_browser', lambda: '/mock/chrome')
    monkeypatch.setattr('subprocess.Popen', lambda command, **kwargs: calls.append(command))
    c = app.test_client()
    assert c.post(f"/api/pdf_open_external/{book['id']}", json={'source': {}}).status_code == 409
    response = c.post(f"/api/pdf_open_external/{book['id']}", json={'source': _signature(book)})
    assert response.status_code == 200 and calls == [['/mock/chrome', book['path']]]
    assert '实际打开效果' in response.json['message']


def test_pdf_core_assets_serve_javascript_and_reader_opens_direct_new_tab(tmp_path):
    root, tool, app = _setup(tmp_path)
    _, book = _register(root, tool, app)
    client = app.test_client()
    for name in ('pdf.mjs', 'pdf.worker.mjs'):
        response = client.get(f'/static/pdfjs/build/{name}')
        assert response.status_code == 200 and response.data
        assert response.mimetype in {'text/javascript', 'application/javascript'}
    html = client.get(f"/book/{book['id']}").get_data(as_text=True)
    expected = f'/pdf/{book["id"]}/file?size={book["size_bytes"]}&amp;mtime={book["file_mtime"]}'
    assert f'id="pdf-open-external" href="{expected}" target="_blank" rel="noopener"' in html
    assert 'aria-label="浏览器新页打开"' in html
    assert 'title="目录"' in html and 'title="当前页文本"' in html
    assert f'"cover_status": "{book["cover_status"]}"' in html
    script = client.get('/static/pdf_reader.js').get_data(as_text=True)
    assert "/api/pdf_open_external/${cfg.id}" not in script
    assert "cfg.cover_status !== 'ok'" in script


def test_pdf_wasm_decoders_ship_and_reader_points_to_them(tmp_path):
    # 扫描版 PDF 的 JBig2/JPEG2000 图像缺 wasm 解码器时会整页空白且不报错（2026-12-18 白页事故）。
    root, tool, app = _setup(tmp_path)
    client = app.test_client()
    for name in ('jbig2.wasm', 'openjpeg.wasm', 'qcms_bg.wasm'):
        response = client.get(f'/static/pdfjs/web/wasm/{name}')
        assert response.status_code == 200 and response.data[:4] == b'\x00asm', name
    script = client.get('/static/pdf_reader.js').get_data(as_text=True)
    assert "wasmUrl: new URL('./pdfjs/web/wasm/', import.meta.url).href" in script
    assert 'cache.has(1)' not in script


def test_pdf_unreadable_root_does_not_mark_missing():
    # 与 CBZ 共用 protected_roots 策略；真实不可读根由扫描 runner 传入保护集合。
    conn = GameDB(':memory:').conn; bdb = BookDB(conn)
    bdb.conn.execute("INSERT INTO books(kind,path,title,status,page_count) VALUES('pdf','/unreadable/x.pdf','x','active',4)")
    result = bdb.rebuild_pdf([], ['/unreadable'], protected_roots=['/unreadable'])
    assert result['pdf_missing'] == 0 and bdb.get(1)['status'] == 'active'
