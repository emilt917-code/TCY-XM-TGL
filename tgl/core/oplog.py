"""全局操作日志（TVD 流水线同款）：纯文本行 `[MM-DD HH:MM:SS] [TAG] msg`。

- 写入端：oplog.log(tag, msg)；tag 从路由自动派生的结果行由 app.py 的
  after_request 钩子统一补 `✅/❌ 结果 status=xxx`（零侵入覆盖所有 POST）。
- 文件位置与数据库同目录（便携定位）；单文件超 5MB 轮转为 .old。
- 渲染端配色见 app.py 的 log_color 过滤器 / logs.html。
"""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime as _dt

from tgl.core.paths import data_file

_LOCK = threading.Lock()
_MAX_BYTES = 5 * 1024 * 1024


def log_path() -> str:
    return data_file("tgl-ops.log")


def log(tag: str, msg: str = "") -> None:
    """记一条操作日志（永不抛错，日志失败不影响主流程）。"""
    try:
        ts = _dt.now().strftime("%m-%d %H:%M:%S")
        line = f"[{ts}] [{tag}] {msg}\n"
        path = log_path()
        with _LOCK:
            if os.path.exists(path) and os.path.getsize(path) > _MAX_BYTES:
                old = path + ".old"
                if os.path.exists(old):
                    os.remove(old)
                os.replace(path, old)
            with open(path, "a", encoding="utf-8") as f:
                f.write(line)
    except OSError:
        pass


def tail(n: int = 50) -> list[str]:
    """读最近 n 行（日志页/复盘用）。"""
    path = log_path()
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            return f.readlines()[-n:]
    except OSError:
        return []
