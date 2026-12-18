import os
import subprocess
import sys
import textwrap
import time

import pytest

from tgl.core import image_trash
from tgl.web.app import create_app


def _child_script():
    return textwrap.dedent("""
        import errno, os, time
        from tgl.core import image_trash
        from tgl.web.app import create_app
        scenario = os.environ['SCENARIO']
        app = create_app(os.environ['DB_PATH'], os.environ['SETTINGS_PATH'])
        root = os.environ['MEDIA_ROOT']
        source = os.path.join(root, 'single.jpg')
        with open(source, 'wb') as f:
            f.write(b'original-image')
        stat = os.stat(source)
        iid = app.config['IMAGE_DB'].upsert({'path':source,'folder_name':'media','title':'单图',
            'size_bytes':stat.st_size,'file_mtime':stat.st_mtime,'format':'jpg','width':1,'height':1})
        idb, bdb = app.config['IMAGE_DB'], app.config['BOOK_DB']
        preview = image_trash.delete_preview('image', idb.get(iid), [root], bdb)
        if scenario == 'before':
            print('READY', flush=True)
            time.sleep(30)
        if scenario == 'copy_half':
            def cross(a,b):
                raise OSError(errno.EXDEV, 'cross')
            image_trash.os.rename = cross
            original_copy = image_trash.shutil.copy2
            def slow_copy(a,b):
                print('COPY_STARTED', flush=True)
                time.sleep(30)
                return original_copy(a,b)
            image_trash.shutil.copy2 = slow_copy
        if scenario == 'moved_before_flag':
            original_rename = image_trash.os.rename
            def moved(a,b):
                result = original_rename(a,b)
                print('MOVED', flush=True)
                time.sleep(30)
                return result
            image_trash.os.rename = moved
        if scenario in {'before_db','db_done'}:
            original_soft = image_trash._soft_delete
            def soft(*args):
                if scenario == 'before_db':
                    print('BEFORE_DB', flush=True)
                    time.sleep(30)
                result = original_soft(*args)
                if scenario == 'db_done':
                    print('DB_DONE', flush=True)
                    time.sleep(30)
                return result
            image_trash._soft_delete = soft
        tid = image_trash.move_to_trash('image', idb.get(iid), preview['files'], idb, bdb)
        print('DONE '+tid, flush=True)
    """)


def _run_scenario(tmp_path, monkeypatch, scenario):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    root = tmp_path / "media"
    root.mkdir()
    env = dict(os.environ, SCENARIO=scenario, DB_PATH=str(tmp_path / "db.sqlite"),
               SETTINGS_PATH=str(tmp_path / "settings.json"), MEDIA_ROOT=str(root))
    process = subprocess.Popen([sys.executable, "-c", _child_script()], cwd=os.getcwd(), env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    marker = {"before": "READY", "copy_half": "COPY_STARTED", "moved_before_flag": "MOVED",
              "before_db": "BEFORE_DB", "db_done": "DB_DONE", "normal": "DONE"}[scenario]
    tid = ""
    if scenario == "normal":
        output, error = process.communicate(timeout=30)
        assert process.returncode == 0, error
        tid = next(line.split()[1] for line in output.splitlines() if line.startswith("DONE "))
    else:
        line = process.stdout.readline().strip()
        assert marker in line, (scenario, line, process.stderr.read())
        process.kill()
        process.wait(timeout=10)
    return root, tid


def _recover_app(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    return create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))


@pytest.mark.parametrize("scenario", ["before", "copy_half", "moved_before_flag", "before_db", "db_done", "normal"])
def test_real_process_interrupt_boundaries(tmp_path, monkeypatch, scenario):
    root, tid = _run_scenario(tmp_path, monkeypatch, scenario)
    source = root / "single.jpg"
    app = _recover_app(tmp_path, monkeypatch)
    idb = app.config["IMAGE_DB"]
    image = idb.get_by_path(str(source))
    items = image_trash.list_items()
    if scenario == "before":
        assert source.read_bytes() == b"original-image" and image["status"] == "active" and not items
        return
    assert len(items) == 1
    item = items[0]
    tid = tid or item["id"]
    if scenario == "copy_half":
        assert source.read_bytes() == b"original-image" and image["status"] == "active"
        assert item["state"] == "error" and item["file_count"] == 0
    elif scenario in {"moved_before_flag", "before_db"}:
        assert not source.exists() and image["status"] == "active"
        assert item["state"] == "error" and item["file_count"] == 1
    else:
        assert not source.exists() and image["status"] == "deleted"
        assert item["state"] in {"error", "deleted"}
    # 启动对账后显式恢复：任何已验证中断点都不抛掉唯一副本、不重复删除记录。
    assert image_trash.restore(tid, idb, app.config["BOOK_DB"]) == str(source)
    assert source.read_bytes() == b"original-image" and idb.get_by_path(str(source))["status"] == "active"
    assert not image_trash.list_items()
