"""B2：CBZ 中央目录检查与按需读页；不全量解压，不写原目录。"""
from __future__ import annotations

import io
import os
import re
import unicodedata
import zipfile
from pathlib import PurePosixPath

from PIL import Image

from .book_db import natural_key
from .image_scanner import SUPPORTED

MAX_PAGE_BYTES = 50 * 1024 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024
MAX_PAGES = 10000
MAX_RATIO = 200
MAX_PIXELS = 80_000_000


def _safe_name(name):
    if not name or "\x00" in name:
        raise ValueError("压缩包含空成员名")
    normalized = name.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise ValueError(f"压缩包含绝对路径：{name[:100]}")
    parts = normalized.split("/")
    if any(part in ("..", ".") for part in parts):
        raise ValueError(f"压缩包含越界/歧义路径：{name[:100]}")
    return normalized


def inspect_cbz(path):
    """只读 ZIP 目录；任何非法成员使该本失败，不猜测安全子集。"""
    stat = os.stat(path)
    result = {"path": os.path.realpath(path), "title": os.path.splitext(os.path.basename(path))[0],
              "parent_path": os.path.dirname(os.path.realpath(path)), "size_bytes": stat.st_size,
              "file_mtime": stat.st_mtime, "pages": [], "error": ""}
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_PAGES:
                raise ValueError(f"压缩包成员超过 {MAX_PAGES} 上限")
            pages = []
            seen = {}
            total = 0
            for info in infos:
                name = _safe_name(info.filename)
                mode = (info.external_attr >> 16) & 0o170000
                if mode == 0o120000:
                    raise ValueError(f"压缩包含符号链接：{name[:100]}")
                if info.is_dir():
                    continue
                if info.flag_bits & 1:
                    raise ValueError("加密 CBZ 暂不支持")
                if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA):
                    raise ValueError(f"不支持的压缩算法：{name[:100]}")
                if os.path.splitext(name)[1].lower() not in SUPPORTED:
                    continue
                total += info.file_size
                if info.file_size <= 0 or info.file_size > MAX_PAGE_BYTES or total > MAX_TOTAL_BYTES:
                    raise ValueError(f"页成员或总解压体积超限：{name[:100]}")
                if info.file_size > 1024 * 1024 and (not info.compress_size or info.file_size / max(1, info.compress_size) > MAX_RATIO):
                    raise ValueError(f"页成员压缩比异常：{name[:100]}")
                key = unicodedata.normalize("NFC", name).casefold()
                if key in seen:
                    raise ValueError(f"重复/大小写歧义页：{seen[key][:80]} / {name[:80]}")
                seen[key] = name
                pages.append(name)
            if not pages:
                raise ValueError("CBZ 中没有支持的图片页")
            collisions = {}
            for name in pages:
                digits = tuple(int(value) for value in re.findall(r"\d+", PurePosixPath(name).stem))
                if digits:
                    collisions.setdefault(digits, []).append(name)
            ambiguous = [names for names in collisions.values() if len(names) > 1]
            warning = "数字页序有歧义：" + "；".join(" / ".join(v) for v in ambiguous[:4]) if ambiguous else ""
            result.update(pages=sorted(pages, key=natural_key), error=warning)
    except (OSError, ValueError, zipfile.BadZipFile, NotImplementedError) as exc:
        result["error"] = str(exc)[:400]
        result["pages"] = []
    return result


def read_cbz_page(path, member):
    """每次只读指定成员；再次检查中央目录与页头，绝不 extract/extractall。"""
    info = inspect_cbz(path)
    if info["error"] and not info["pages"]:
        raise ValueError(info["error"])
    if member not in info["pages"]:
        raise ValueError("页成员不在当前 CBZ 清单中")
    with zipfile.ZipFile(path) as archive:
        with archive.open(member, "r") as source:
            data = source.read(MAX_PAGE_BYTES + 1)
    if len(data) > MAX_PAGE_BYTES:
        raise ValueError("页成员超过读取上限")
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.width * image.height > MAX_PIXELS:
                raise ValueError("页图像素超过安全上限")
            image.verify()
    except Image.DecompressionBombError as exc:
        raise ValueError("页图像素超过安全上限") from exc
    mime = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
            ".webp": "image/webp", ".gif": "image/gif"}[os.path.splitext(member)[1].lower()]
    return data, mime
