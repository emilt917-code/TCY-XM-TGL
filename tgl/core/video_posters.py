"""刮削海报：显式绑定后下载到工具目录，失败不影响资料绑定。"""
from __future__ import annotations

import io
import os
import uuid
from urllib.parse import urlsplit

import requests
from PIL import Image

POSTER_HOSTS = {
    "javdb": {"javdb.com", "jdbstatic.com"},
    "javbus": {"javbus.com"},
    "auto_jav": {"javbus.com", "javdb.com", "jdbstatic.com"},
    "tmdb_movie": {"tmdb.org"},
    "tmdb_tv": {"tmdb.org"},
    "tv_maze": {"tvmaze.com"},
    "anilist": {"anilist.co"},
}
MAX_POSTER_BYTES = 12 * 1024 * 1024
MAX_POSTER_PIXELS = 40_000_000


def download_video_poster(video_id: int, provider: str, url: str, data_file_fn, source_page: str = "") -> tuple[str, str, str]:
    """返回 status/value/source_url；value 成功是路径，失败是精简错误。"""
    if not url:
        return "empty", "该资料没有海报", ""
    host = (urlsplit(url).hostname or "").casefold()
    allowed = POSTER_HOSTS.get(provider, set())
    if urlsplit(url).scheme != "https" or urlsplit(url).username or urlsplit(url).password \
            or not any(host == suffix or host.endswith("." + suffix) for suffix in allowed):
        return "error", "海报地址不是该数据源允许的 HTTPS 官方图片域名", ""
    out_dir = data_file_fn("video_posters")
    os.makedirs(out_dir, exist_ok=True)
    temp = os.path.join(out_dir, f"video_{video_id}_{uuid.uuid4().hex}.tmp")
    final = os.path.join(out_dir, f"video_{video_id}.jpg")
    headers = {"User-Agent": "Mozilla/5.0 (compatible; TGL/0.3)", "Accept": "image/*"}
    is_javbus = provider == "javbus" or (provider == "auto_jav" and (
        host == "javbus.com" or host.endswith(".javbus.com")))
    if is_javbus:
        headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/79.0.3945.130 Safari/537.36"
        source = urlsplit(source_page)
        source_host = (source.hostname or "").casefold()
        headers["Referer"] = source_page if source.scheme == "https" and (
            source_host == "javbus.com" or source_host.endswith(".javbus.com")) else "https://www.javbus.com/"
    try:
        with requests.get(url, timeout=(8, 20), stream=True, allow_redirects=False,
                          headers=headers) as response:
            if response.status_code != 200:
                return "error", f"海报下载 HTTP {response.status_code}", ""
            length = int(response.headers.get("Content-Length") or 0)
            if length > MAX_POSTER_BYTES:
                return "error", "海报超过 12MB 上限", ""
            buf = io.BytesIO()
            for chunk in response.iter_content(64 * 1024):
                buf.write(chunk)
                if buf.tell() > MAX_POSTER_BYTES:
                    return "error", "海报超过 12MB 上限", ""
        with Image.open(io.BytesIO(buf.getvalue())) as image:
            if image.width * image.height > MAX_POSTER_PIXELS:
                return "error", "海报像素超过安全上限", ""
            image.load()
            if max(image.size) > 1600:
                image.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
            if image.mode not in ("RGB", "L"):
                image = image.convert("RGB")
            image.save(temp, format="JPEG", quality=82, optimize=True)
        os.replace(temp, final)
        return "ok", final, url
    except requests.RequestException as e:
        return "error", f"海报下载失败：{str(e)[:160]}", ""
    except (OSError, ValueError, Image.DecompressionBombError) as e:
        return "error", f"海报处理失败：{str(e)[:160]}", ""
    finally:
        try:
            if os.path.exists(temp):
                os.unlink(temp)
        except OSError:
            pass
