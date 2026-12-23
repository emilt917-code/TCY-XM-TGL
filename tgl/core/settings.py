"""设置持久化：JSON 文件（便携，随程序目录）。"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time

DEFAULT_VIDEO_PROXY_CACHE_LIMIT_MB = 10240


def validated_video_proxy_cache_limit(value) -> int:
    """视频代理缓存上限（MiB）：0 不限制，其余最大 1 TiB。"""
    if isinstance(value, bool):
        raise ValueError("视频代理缓存上限必须是整数")
    try:
        normalized = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("视频代理缓存上限必须是整数") from exc
    if str(value).strip() != str(normalized) and not isinstance(value, int):
        raise ValueError("视频代理缓存上限必须是整数")
    if normalized < 0 or normalized > 1048576:
        raise ValueError("视频代理缓存上限必须在 0–1048576 MiB 范围内")
    return normalized


DEFAULT_IMAGE_THUMB_CACHE_LIMIT_MB = 2048


def validated_image_thumb_cache_limit(value) -> int:
    if isinstance(value, bool):
        raise ValueError("图片缩略图缓存上限必须是整数")
    try:
        normalized = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("图片缩略图缓存上限必须是整数") from exc
    if str(value).strip() != str(normalized) and not isinstance(value, int):
        raise ValueError("图片缩略图缓存上限必须是整数")
    if normalized < 0 or normalized > 1048576:
        raise ValueError("图片缩略图缓存上限必须在 0–1048576 MiB 范围内")
    return normalized


DEFAULT_VIDEO_TIMESTAMP_WAIT_SECONDS = 90
MAX_VIDEO_TIMESTAMP_WAIT_SECONDS = 3600


def validated_video_timestamp_wait(value) -> int:
    if not isinstance(value, (int, str)) or isinstance(value, bool):
        raise ValueError("时间戳检查等待须为整数秒")
    try:
        seconds = int(value)
    except ValueError:
        raise ValueError("时间戳检查等待须为整数秒") from None
    if not 0 <= seconds <= MAX_VIDEO_TIMESTAMP_WAIT_SECONDS:
        raise ValueError(f"时间戳检查等待须在 0–{MAX_VIDEO_TIMESTAMP_WAIT_SECONDS} 秒之间")
    return seconds


def video_timestamp_wait(value) -> int:
    try:
        return validated_video_timestamp_wait(value)
    except ValueError:
        return DEFAULT_VIDEO_TIMESTAMP_WAIT_SECONDS


DEFAULTS = {
    "scan_root": "",        # 单根（旧版兼容；scan_roots 优先）
    "scan_roots": [],       # 多扫描根目录（TCY 2026-11-30：正版库等特殊目录单独收录）
    "page_size": 0,         # 每页显示数（0=全部展示；TCY 2026-12-01 库存大可选分页）
    "bg_custom": "",        # 自定义背景图（TCY 2026-12-01：空=默认 hero_bg）
    "whitelist_extra": [],
    "mtool_path": "",
    "port": 8081,
    "dlsite_cookie": "",
    "tmdb_api_key": "",
    "javdb_base_url": "https://javdb.com",
    "proxy": "",                # JavDB 等显式联网抓取代理；支持省略 http://
    "batch_platforms": ["dlsite"],  # 批量抓取平台（启动时记住上次勾选；FANZA 仅手动）
    "library_platforms": [],        # 顶部平台库范围：[]=总库；多选并集；none=未识别（独立普通筛选）
    "active_library": "game",       # 当前媒体库：game/video（image 后续）
    "video_scan_roots": [],         # 视频扫描根（与游戏根完全分离）
    "steam_client_roots": [],       # Steam 客户端路径（截图 userdata；非库 common）
    "media_shortcuts": {},          # 播放器动作→键位；空值用默认动作注册表
    "video_preview_volume": 0,      # 墙内预览默认静音，用户可开启 0-100
    "video_auto_pip": True,         # 播放中滚出播放器视口时自动进入画中画
    "video_seek_seconds": {"short": 2, "medium": 5, "long": 10},  # 普通/Ctrl/Shift 方向键
    "video_timestamp_wait_seconds": DEFAULT_VIDEO_TIMESTAMP_WAIT_SECONDS,  # 0=不等待，后台照查
    "video_proxy_cache_limit_mb": DEFAULT_VIDEO_PROXY_CACHE_LIMIT_MB,  # 可重建代理缓存；0=不限制
    "image_scan_roots": [],             # 图片库 A 只读扫描根
    "comic_detection_mode": "auto",     # auto=兼容旧行为；roots=仅漫画根与人工指定
    "comic_scan_roots": [],             # 仅文件夹漫画；CBZ/CBR/PDF 不收窄
    "comic_include_paths": [],          # 人工指定，优先于范围限制但仍需至少两张直接子图
    "comic_exclude_paths": [],          # 人工排除，优先级最高
    "image_page_size": 60,              # 图片墙分页，避免一次加载全库
    "image_thumb_cache_limit_mb": DEFAULT_IMAGE_THUMB_CACHE_LIMIT_MB,
    "mpv_path": "mpv",              # 完整播放器路径（未安装不阻塞扫描/预览）
    "cover_exts": [".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"],
}


class Settings:
    def __init__(self, path: str):
        self.path = path
        self.data = dict(DEFAULTS)
        self._lock = threading.RLock()
        self.load_warning = ""
        self.load()

    @staticmethod
    def _read_dict(path: str) -> dict:
        with open(path, encoding="utf-8") as f:
            value = json.load(f)
        if not isinstance(value, dict):
            raise ValueError("设置文件顶层必须是 JSON 对象")
        return value

    def load(self):
        with self._lock:
            if not os.path.exists(self.path):
                return
            try:
                self.data.update(self._read_dict(self.path))
                return
            except (OSError, ValueError, TypeError) as exc:
                main_error = exc
            # 原子替换前的最后一份好设置可兜底；不能让一次断电把扫描根、
            # cookie 等全部静默重置。备份不可用时保留坏文件供人工恢复。
            backup = self.path + ".bak"
            try:
                recovered = self._read_dict(backup)
            except (OSError, ValueError, TypeError):
                recovered = None
            if recovered is not None:
                self.data.update(recovered)
                self.load_warning = "设置文件损坏，已从最近备份恢复；原损坏文件已保留。"
            else:
                self.load_warning = f"设置文件无法读取（{main_error}），已暂时使用默认值；原文件已保留，请人工核对。"
            try:
                quarantine = self.path + ".corrupt-" + time.strftime("%Y%m%d-%H%M%S")
                os.replace(self.path, quarantine)
            except OSError:
                pass

    def save(self):
        with self._lock:
            directory = os.path.dirname(os.path.abspath(self.path))
            os.makedirs(directory, exist_ok=True)
            temporary = self.path + ".tmp"
            with open(temporary, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=1)
                f.flush()
                os.fsync(f.fileno())
            # 仅备份当前可解析的旧文件，避免把损坏内容循环复制成“备份”。
            try:
                self._read_dict(self.path)
                shutil.copy2(self.path, self.path + ".bak")
            except (OSError, ValueError, TypeError):
                pass
            os.replace(temporary, self.path)

    def get(self, key: str):
        with self._lock:
            return self.data.get(key, DEFAULTS.get(key))

    def update(self, **fields):
        with self._lock:
            missing = object()
            previous = {key: self.data.get(key, missing) for key in fields}
            self.data.update(fields)
            try:
                self.save()
            except Exception:
                # 写盘失败不能把「内存里已生效、磁盘里未保存」的假成功状态
                # 留给即时保存调用方；恢复旧值后由路由返回可重试错误。
                for key, value in previous.items():
                    if value is missing:
                        self.data.pop(key, None)
                    else:
                        self.data[key] = value
                raise
