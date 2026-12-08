"""视频物理目录投影：只读，不创建/修改用户目录，也不与播放列表混为一谈。"""
from __future__ import annotations


def _norm(path: str) -> str:
    return str(path or "").replace("\\", "/").rstrip("/").casefold()


def unique_roots(roots: list[str]) -> list[str]:
    """同一物理根的斜杠/大小写变体只保留一个，筛选与目录 key 共用同一序列。"""
    result = []
    seen = set()
    for root in roots:
        normalized = _norm(root)
        if normalized and normalized not in seen:
            seen.add(normalized)
            result.append(root)
    return result


def relative_folder(path: str, root: str) -> str | None:
    """返回视频文件相对扫描根的父目录；不把扫描根外路径伪装成目录成员。"""
    raw, base = str(path or "").replace("\\", "/"), str(root or "").replace("\\", "/").rstrip("/")
    if not base or not (_norm(raw) == _norm(base) or _norm(raw).startswith(_norm(base) + "/")):
        return None
    relative = raw[len(base):].strip("/")
    return relative.rsplit("/", 1)[0] if "/" in relative else ""


def folder_key(path: str, roots: list[str]) -> str:
    for index, root in enumerate(roots):
        folder = relative_folder(path, root)
        if folder is not None:
            return f"{index}:{folder.casefold()}"
    return ""


def folder_tree(videos: list[dict], roots: list[str]) -> list[dict]:
    nodes: dict[str, dict] = {}
    for video in videos:
        for index, root in enumerate(roots):
            folder = relative_folder(video["path"], root)
            if folder is None:
                continue
            parts = folder.split("/") if folder else []
            for depth in range(len(parts) + 1):
                rel = "/".join(parts[:depth])
                key = f"{index}:{rel.casefold()}"
                name = parts[depth - 1] if depth else (root.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or root)
                node = nodes.setdefault(key, {"key": key, "name": name, "path": rel,
                                              "count": 0, "direct_count": 0, "children": []})
                if depth == len(parts):
                    node["direct_count"] += 1
            break
    def attach(node):
        node["children"] = sorted((attach(child) for child in node["children"]), key=lambda x: x["name"].casefold())
        node["count"] = node["direct_count"] + sum(child["count"] for child in node["children"])
        return node
    for node in nodes.values():
        parent_rel = node["path"].rsplit("/", 1)[0].casefold() if "/" in node["path"] else ""
        parent = f"{node['key'].split(':', 1)[0]}:{parent_rel}" if node["path"] else ""
        if parent and parent in nodes:
            nodes[parent]["children"].append(node)
    # 只有 rel 为空的扫描根本身是顶层；一级子目录已 attach 到根节点，不能再次返回。
    return sorted((attach(n) for key, n in nodes.items() if key.endswith(":")), key=lambda x: x["name"].casefold())


def filter_folder(videos: list[dict], roots: list[str], selected: str, recursive: bool = True) -> list[dict]:
    if not selected:
        return videos
    try:
        index_text, selected_rel = selected.split(":", 1)
        root = roots[int(index_text)]
    except (ValueError, IndexError):
        return []
    selected_norm = _norm(selected_rel)
    result = []
    for video in videos:
        folder = relative_folder(video["path"], root)
        if folder is None:
            continue
        normalized = _norm(folder)
        if normalized == selected_norm or (recursive and (not selected_norm or normalized.startswith(selected_norm + "/"))):
            result.append(video)
    return result
