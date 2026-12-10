"""各平台已有元数据的封面补抓；只写工具 covers，不覆盖手工/有效现有封面。"""
from __future__ import annotations

import os
import re
from urllib.parse import urlsplit

import requests

from . import covers


COVER_HOSTS = {
    "dlsite": {"img.dlsite.jp", "pics.dmm.co.jp"},
    "steam": {"cdn.akamai.steamstatic.com", "shared.steamstatic.com", "cdn.cloudflare.steamstatic.com"},
    "vndb": {"t.vndb.org", "s.vndb.org"},
}


def metadata_cover_url(meta: dict, platform: str) -> str:
    value = str((meta or {}).get("cover_url") or "").strip()
    parsed = urlsplit(value)
    return value if parsed.scheme == "https" and parsed.hostname in COVER_HOSTS.get(platform, set()) else ""


def download_missing_cover(platform: str, code: str, meta: dict, current_cover: str,
                           covers_dir: str, dlsite_fetcher=None) -> tuple[str, str]:
    """返回 (状态, 路径或原因)。状态 ok/existing/empty/error；绝不删除旧图。"""
    if current_cover and os.path.isfile(current_cover):
        return "existing", current_cover
    url = metadata_cover_url(meta, platform)
    if not url:
        return "empty", "已存元数据没有有效 HTTPS 封面地址；先重抓资料或手工上传"
    safe_code = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(code or "unknown"))[:100]
    os.makedirs(covers_dir, exist_ok=True)
    path = os.path.join(covers_dir, f"{platform}_{safe_code}.jpg")
    temporary = path + ".download"
    try:
        if platform == "dlsite" and dlsite_fetcher is not None:
            from .dlsite import DLsiteFetcher
            if not DLsiteFetcher.download_cover(dlsite_fetcher, url, temporary):
                raise ValueError("DLsite 封面下载返回失败")
        else:
            with requests.get(url, timeout=20, stream=True, headers={"User-Agent": "Mozilla/5.0 (compatible; TGL/0.3)"}) as response:
                if response.status_code != 200:
                    raise ValueError(f"封面 HTTP {response.status_code}")
                size = 0
                with open(temporary, "wb") as output:
                    for chunk in response.iter_content(65536):
                        size += len(chunk)
                        if size > 20 * 1024 * 1024:
                            raise ValueError("封面超过 20MB 安全上限")
                        output.write(chunk)
        covers.compress_image_file(temporary)
        # compress_image_file 保留扩展名；转为实际 JPEG 文件并原子替换工具派生图。
        from PIL import Image
        with Image.open(temporary) as image:
            image.convert("RGB").save(path + ".new", "JPEG", quality=88, optimize=True)
        os.replace(path + ".new", path)
        return "ok", path
    except (OSError, ValueError, requests.RequestException) as exc:
        return "error", str(exc)[:300]
    finally:
        for candidate in (temporary, path + ".new"):
            try:
                if os.path.isfile(candidate):
                    os.remove(candidate)
            except OSError:
                pass
