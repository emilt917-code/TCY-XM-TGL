"""PotPlayer PBF 书签只读解析；不写回原文件，也不保存内嵌 JPEG。

格式依据 LosslessCut src/renderer/src/edlFormats.ts 的 parsePbf：
UTF-16LE，记录 ``序号=毫秒*标题``，其余字段可能是内嵌缩略图。
"""
from __future__ import annotations

import os
import re

MAX_PBF_BYTES = 64 * 1024 * 1024
MAX_BOOKMARKS = 5000
_RECORD = re.compile(r"^\d+=(\d+)\*([^*\r\n]*)")


def allowed_pbf_path(video_path: str, pbf_path: str) -> bool:
    """只接受视频同目录、同文件 stem 的 .pbf，避免接口成为任意文件读取器。"""
    if not pbf_path or os.path.dirname(os.path.abspath(pbf_path)) != os.path.dirname(os.path.abspath(video_path)):
        return False
    video_name = os.path.basename(video_path).casefold()
    stem = os.path.splitext(video_name)[0]
    return os.path.basename(pbf_path).casefold() in {stem + ".pbf", video_name + ".pbf"}


def sidecar_pbf_path(video_path: str) -> str:
    """扫描用同名 PBF 发现：优先 PotPlayer 常见的 stem.pbf，其次 filename.ext.pbf。"""
    directory = os.path.dirname(os.path.abspath(video_path))
    video_name = os.path.basename(video_path)
    stem = os.path.splitext(video_name)[0]
    for name in (stem + ".pbf", video_name + ".pbf"):
        candidate = os.path.join(directory, name)
        if os.path.isfile(candidate):
            return candidate
    return ""


def parse_pbf(path: str) -> dict:
    """返回书签及警告；即使文件含 JPEG 也不解码、不复制、不修改原文件。"""
    bookmarks, invalid = _parse_pbf_records(path)
    return {"bookmarks": bookmarks, "invalid": invalid}


def existing_source_keys(bookmarks: list[dict]) -> set[str]:
    """给已有书签集合拿同源毫秒键，供预览判断重复。"""
    return {str(b.get("source_key") or "") for b in bookmarks if b.get("source") == "pbf"} - {""}


def preview_pbf(path: str, existing: set[str]) -> dict:
    """只读预览：标注每条是否会导入还是重复；不写库。"""
    parsed = parse_pbf(path)
    items = []
    for bookmark in parsed["bookmarks"]:
        duplicate = str(bookmark["source_key"]) in existing
        items.append({"seconds": bookmark["seconds"], "title": bookmark["title"],
                      "source_key": bookmark["source_key"], "duplicate": duplicate})
    return {"items": items, "invalid": parsed["invalid"],
            "total": len(items), "duplicate": sum(item["duplicate"] for item in items),
            "importable": sum(not item["duplicate"] for item in items)}


def _parse_pbf_records(path: str) -> tuple[list[dict], list[str]]:
    if os.path.getsize(path) > MAX_PBF_BYTES:
        raise ValueError("PBF 超过 64MB 上限")
    with open(path, "rb") as f:
        raw = f.read()
    if len(raw) < 4:
        raise ValueError("PBF 文件为空或内容不足")
    # PotPlayer 常见 UTF-16LE；官方 issue 867 样本实际为 UTF-8 BOM，按 BOM 分流。
    if raw.startswith(b"\xef\xbb\xbf") or raw.startswith(b"[Bookmark]"):
        text = raw.decode("utf-8-sig", errors="strict")
    else:
        # UTF-16 尾部孤立半个换行与 Node 解码一致地忽略。
        if len(raw) % 2:
            raw = raw[:-1]
        encoding = "utf-16-be" if raw.startswith(b"\xfe\xff") else "utf-16-le"
        text = raw.decode(encoding, errors="strict").lstrip("\ufeff")
    bookmarks, invalid = [], []
    for line_no, line in enumerate(text.splitlines(), 1):
        match = _RECORD.match(line.strip())
        if not match:
            continue  # [Bookmark] 等节头不是错误
        milliseconds = int(match.group(1))
        title = match.group(2).strip()[:500]
        if len(bookmarks) >= MAX_BOOKMARKS:
            raise ValueError(f"PBF 书签超过 {MAX_BOOKMARKS} 条上限")
        bookmarks.append({"seconds": milliseconds / 1000, "title": title,
                          "source_key": str(milliseconds)})
    if not bookmarks:
        raise ValueError("没有识别到 PotPlayer 书签记录（需要 序号=毫秒*标题 格式）")
    return bookmarks, invalid
