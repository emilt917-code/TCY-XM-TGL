"""Steam 官方 appmanifest：installdir → AppID/官方名，只读游戏库文件。"""
from __future__ import annotations

import os
import re


def _field(raw: str, key: str) -> str:
    match = re.search(rf'"{re.escape(key)}"\s+"([^"]*)"', raw)
    return match.group(1).strip() if match else ""


def _dir_key(name: str) -> str:
    # Windows 大小写不敏感；兼容开发机测试及前后空格差异。
    return os.path.normcase(name.strip()).casefold()


def load_steam_manifest_map(root: str) -> dict[str, dict[str, str]]:
    """扫描根为 steamapps/common 时，读取父级官方清单并返回唯一目录映射。

    文件名与内容 AppID 不一致、缺 installdir、同目录多 AppID 均保守跳过。
    Steam 将来改变布局时自然返回空映射，退回目录名识别，不猜标题绑定。
    """
    root = os.path.abspath(root)
    parent = os.path.dirname(root)
    if os.path.basename(root).casefold() != "common" \
            or os.path.basename(parent).casefold() != "steamapps":
        return {}
    try:
        filenames = [n for n in os.listdir(parent)
                     if re.fullmatch(r"appmanifest_\d+\.acf", n, re.I)]
    except OSError:
        return {}
    found: dict[str, dict[str, str] | None] = {}
    for filename in sorted(filenames):
        path = os.path.join(parent, filename)
        try:
            with open(path, encoding="utf-8-sig", errors="replace") as f:
                raw = f.read()
        except OSError:
            continue
        file_appid = re.fullmatch(r"appmanifest_(\d+)\.acf", filename, re.I).group(1)
        appid = _field(raw, "appid")
        installdir = _field(raw, "installdir")
        name = _field(raw, "name")
        if not installdir or not appid or appid != file_appid:
            continue
        key = _dir_key(installdir)
        record = {"appid": appid, "name": name, "installdir": installdir}
        if key in found:
            found[key] = None   # 同 installdir 多清单：不自动绑定
        else:
            found[key] = record
    return {key: value for key, value in found.items() if value is not None}


def apply_steam_manifest(folder_name: str, codes: dict, manifest_map: dict) -> tuple[dict, str, bool]:
    """目录名没有 Steam 码时补官方 AppID；已有不同来源码不擅自覆盖。"""
    manifest = manifest_map.get(_dir_key(folder_name))
    if not manifest or (codes.get("steam") or []):
        return codes, "", False
    merged = {key: list(values or []) for key, values in codes.items()}
    for key in ("dlsite", "pro", "steam"):
        merged.setdefault(key, [])
    merged["steam"] = [manifest["appid"]]
    return merged, manifest.get("name") or "", True
