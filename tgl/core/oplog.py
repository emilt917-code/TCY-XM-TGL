"""全局操作日志：所有操作落 JSONL，供复盘。

文件位置与数据库同目录（便携定位）；单文件超 5MB 轮转为 .old。
格式：{"ts": ..., "event": ..., ...fields}
"""
from __future__ import annotations

import json
import os
import threading
import time

from tgl.core.paths import data_file

_LOCK = threading.Lock()
_MAX_BYTES = 5 * 1024 * 1024
_SILENT_FIELDS = {"dlsite_cookie", "proxy"}  # 不落盘的敏感字段


def log_path() -> str:
    return data_file("tgl-ops.log")


def log(event: str, **fields) -> None:
    """记一条操作日志（永不抛错，日志失败不影响主流程）。"""
    try:
        fields.pop("dlsite_cookie", None)
        fields.pop("proxy", None)
        rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"),
               "event": event, **fields}
        line = json.dumps(rec, ensure_ascii=False, default=str) + "\n"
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
    """读最近 n 条（设置页/复盘用）。"""
    path = log_path()
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            return f.readlines()[-n:]
    except OSError:
        return []
