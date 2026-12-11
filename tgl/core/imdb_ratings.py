"""IMDb 官方评分数据集懒更新与查询（V04，TCY 2026-12-11 拍板）。

数据源：https://datasets.imdbws.com/title.ratings.tsv.gz（IMDb 官方发布，日更，约 8.8MB）。
设计：缓存到工具目录，超过 max_age_days 才重新下载；查询为单遍扫描（实测全量 0.34s）；
下载/解析失败一律返回空（评分留空可后补），不阻塞刮削主流程。
"""
from __future__ import annotations

import gzip
import os
import time
import urllib.error
import urllib.request

DATASET_URL = "https://datasets.imdbws.com/title.ratings.tsv.gz"


def ensure_dataset(dest: str, max_age_days: float = 7.0, timeout: int = 90) -> bool:
    """保证本地数据集存在且未过期；失败返回 False（已有旧文件时保留旧文件继续用）。"""
    try:
        if os.path.exists(dest) and (time.time() - os.path.getmtime(dest)) < max_age_days * 86400:
            return True
        os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
        tmp = dest + ".tmp"
        with urllib.request.urlopen(DATASET_URL, timeout=timeout) as resp, open(tmp, "wb") as f:
            f.write(resp.read())
        os.replace(tmp, dest)
        return True
    except (OSError, urllib.error.URLError):
        return False


def lookup_many(dest: str, tconsts, max_age_days: float = 7.0, timeout: int = 90) -> dict[str, tuple[float, int]]:
    """单遍扫描返回 {tconst: (评分, 票数)}；数据集不可用时返回 {}。"""
    wanted = {str(t).strip() for t in (tconsts or []) if str(t).strip()}
    if not wanted:
        return {}
    if not ensure_dataset(dest, max_age_days, timeout):
        return {}
    found: dict[str, tuple[float, int]] = {}
    try:
        with gzip.open(dest, "rt", encoding="utf-8") as f:
            f.readline()  # 表头 tconst/averageRating/numVotes
            for line in f:
                tid = line.split("\t", 1)[0]
                if tid in wanted:
                    parts = line.rstrip("\n").split("\t")
                    try:
                        found[tid] = (float(parts[1]), int(parts[2]))
                    except (ValueError, IndexError):
                        pass
                    if len(found) == len(wanted):
                        break
    except OSError:
        return {}
    return found
