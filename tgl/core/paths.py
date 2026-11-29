"""TGL 数据文件便携定位（与 JVault 同款思路；打包态存 exe 旁）。"""
from __future__ import annotations

import os
import sys


def data_file(name: str) -> str:
    if getattr(sys, "frozen", False):
        d = os.path.dirname(os.path.abspath(sys.executable))
    else:
        d = os.environ.get("TGL_DATA_DIR") or os.path.join(
            os.path.expanduser("~"), ".tgl")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, name)
