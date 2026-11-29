"""封面候选与默认封面选取。"""
from __future__ import annotations

import os

from .settings import Settings

IMAGE_EXTS = [".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"]
# 排除明显非封面的文件名
_EXCLUDE = (" THUMBNAIL", "README", "banner_small")


def list_images(game_path: str) -> list[str]:
    """游戏目录下（含一层子目录）的图片文件，绝对路径列表。"""
    out: list[str] = []
    try:
        for f in sorted(os.listdir(game_path)):
            full = os.path.join(game_path, f)
            if os.path.isfile(full) and \
                    os.path.splitext(f)[1].lower() in IMAGE_EXTS and \
                    not any(x in f.upper() for x in _EXCLUDE):
                out.append(full)
    except OSError:
        pass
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
