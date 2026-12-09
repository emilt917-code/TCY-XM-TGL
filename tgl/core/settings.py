"""设置持久化：JSON 文件（便携，随程序目录）。"""
from __future__ import annotations

import json
import os

DEFAULTS = {
    "scan_root": "",        # 单根（旧版兼容；scan_roots 优先）
    "scan_roots": [],       # 多扫描根目录（TCY 2026-11-30：正版库等特殊目录单独收录）
    "page_size": 0,         # 每页显示数（0=全部展示；TCY 2026-12-01 库存大可选分页）
    "bg_custom": "",        # 自定义背景图（TCY 2026-12-01：空=默认 hero_bg）
    "whitelist_extra": [],
    "mtool_path": "",
    "port": 8081,
    "dlsite_cookie": "",
    "batch_platforms": ["dlsite"],  # 批量抓取平台（启动时记住上次勾选；FANZA 仅手动）
    "library_platforms": [],        # 顶部平台库范围：[]=总库；多选并集；none=未识别（独立普通筛选）
    "active_library": "game",       # 当前媒体库：game/video（image 后续）
    "video_scan_roots": [],         # 视频扫描根（与游戏根完全分离）
    "steam_client_roots": [],       # Steam 客户端路径（截图 userdata；非库 common）
    "media_shortcuts": {},          # 播放器动作→键位；空值用默认动作注册表
    "video_preview_volume": 0,      # 墙内预览默认静音，用户可开启 0-100
    "video_seek_seconds": {"short": 2, "medium": 5, "long": 10},  # 普通/Ctrl/Shift 方向键
    "mpv_path": "mpv",              # 完整播放器路径（未安装不阻塞扫描/预览）
    "cover_exts": [".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"],
}


class Settings:
    def __init__(self, path: str):
        self.path = path
        self.data = dict(DEFAULTS)
        self.load()

    def load(self):
        if os.path.exists(self.path):
            try:
                with open(self.path, encoding="utf-8") as f:
                    self.data.update(json.load(f))
            except (OSError, ValueError):
                pass

    def save(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=1)

    def get(self, key: str):
        return self.data.get(key, DEFAULTS.get(key))

    def update(self, **fields):
        self.data.update(fields)
        self.save()
