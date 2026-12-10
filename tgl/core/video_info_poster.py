"""信息页竖版海报：保留原横图，仅在工具目录生成展示派生图。"""
from __future__ import annotations

import os
import uuid

from PIL import Image, ImageOps

MAX_INFO_POSTER_PIXELS = 40_000_000
INFO_POSTER_SIZE = (600, 900)
INFO_POSTER_BACKGROUND = (12, 13, 20)


def _source_poster(video: dict, data_file_fn) -> str:
    source = os.path.realpath(video.get("poster_path") or "")
    source_root = os.path.realpath(data_file_fn("video_posters"))
    if video.get("poster_status") != "ok" or os.path.dirname(source) != source_root \
            or not os.path.isfile(source):
        return ""
    return source


def info_poster_path(video: dict, data_file_fn) -> str | None:
    """返回信息页海报；只有明确的 JavBus 正背横封才取右半正面。

    - 竖图/方图直接复用，不重复生成。
    - JavBus 约 3:2 的正背横封取右半，其余横图不猜左右构图。
    - 其他横图完整缩放进 2:3 画布，留暗色边，不裁内容、不拉伸。
    原图始终只读；派生图是运行时缓存，不进入全量备份。
    """
    source = _source_poster(video, data_file_fn)
    if not source:
        return None
    try:
        with Image.open(source) as opened:
            image = ImageOps.exif_transpose(opened)
            image.load()
            if image.width * image.height > MAX_INFO_POSTER_PIXELS:
                return None
            if image.width <= image.height:
                return source
            combined = video.get("scrape_provider") == "javbus" and 1.35 <= image.width / image.height <= 1.65
            strategy = "front-right" if combined else "padded"
            stat = os.stat(source)
            out_dir = os.path.realpath(data_file_fn("video_info_posters"))
            os.makedirs(out_dir, exist_ok=True)
            output = os.path.join(
                out_dir,
                f"video_{video['id']}_{strategy}_{stat.st_mtime_ns}_{stat.st_size}.jpg")
            if os.path.isfile(output):
                return output
            if combined:
                image = image.crop((image.width // 2, 0, image.width, image.height))
            image = ImageOps.pad(image, INFO_POSTER_SIZE, Image.Resampling.LANCZOS,
                                 color=INFO_POSTER_BACKGROUND, centering=(0.5, 0.5))
            if image.mode not in ("RGB", "L"):
                image = image.convert("RGB")
            temp = os.path.join(out_dir, f".{uuid.uuid4().hex}.tmp")
            try:
                image.save(temp, format="JPEG", quality=88, optimize=True)
                os.replace(temp, output)
            finally:
                try:
                    if os.path.exists(temp):
                        os.unlink(temp)
                except OSError:
                    pass
            return output
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
