"""封面候选与默认封面选取。"""
from __future__ import annotations

import os

from .settings import Settings

IMAGE_EXTS = [".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"]
# 排除明显非封面的文件名
_EXCLUDE = ["thumbnail", "readme", "banner_small"]


def _ok_name(f: str) -> bool:
    low = f.lower()
    return (os.path.splitext(low)[1] in IMAGE_EXTS
            and not any(x in low for x in _EXCLUDE))


def list_images(game_path: str, subdirs: bool = False) -> list[str]:
    """封面候选：外层目录第一层图片（子目录游戏插图不进候选）。

    game_path 传外层目录；如存在 [DLFetch] 抓取目录则一并纳入候选。
    """
    out: list[str] = []
    seen = set()
    try:
        for dirpath, dirnames, filenames in os.walk(game_path):
            if dirpath != game_path and not subdirs:
                # 仅一层子目录：walk 天然一层层走，靠深度控制
                depth = dirpath[len(game_path):].count(os.sep)
                if depth >= 1:
                    dirnames[:] = []
                    continue
            for f in sorted(filenames):
                full = os.path.join(dirpath, f)
                if full in seen or not os.path.isfile(full):
                    continue
                if _ok_name(f):
                    out.append(full)
                    seen.add(full)
    except OSError:
        pass
    return out


def list_all_cover_candidates(game_path: str, game_root: str = "") -> list[str]:
    """详情页图片九宫格候选 = 外层第一层图片 + [DLFetch] 抓取图。"""
    out = list_images(game_path, subdirs=False)
    fetch_dir = os.path.join(game_path, "[DLFetch]")
    if os.path.isdir(fetch_dir):
        seen = set(out)
        for img in list_images(fetch_dir, subdirs=True):
            if img not in seen:
                out.append(img)
                seen.add(img)
    return out


def pick_default_cover(game_path: str) -> str:
    """默认封面：文件名含 cover 的优先，否则取最大体积图片。"""
    imgs = list_images(game_path)
    if not imgs:
        return ""
    for img in imgs:
        if "cover" in os.path.basename(img).lower():
            return img
    return max(imgs, key=lambda p: (os.path.getsize(p), p))


def is_image_filename(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in IMAGE_EXTS
