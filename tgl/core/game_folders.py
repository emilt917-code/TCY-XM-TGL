"""游戏物理目录投影：只读，记录本身是目录，不能套用视频文件父目录规则。"""
from __future__ import annotations

from tgl.core.video_collections import unique_roots


def _norm(path: str) -> str:
    return str(path or "").replace("\\", "/").rstrip("/").casefold()


def relative_game_folder(path: str, root: str) -> str | None:
    """返回游戏目录相对扫描根的路径；根外、手工虚拟记录不伪装成目录成员。"""
    raw, base = str(path or "").replace("\\", "/").rstrip("/"), str(root or "").replace("\\", "/").rstrip("/")
    if not raw or not base or not (_norm(raw) == _norm(base) or _norm(raw).startswith(_norm(base) + "/")):
        return None
    return raw[len(base):].strip("/")


def game_folder_tree(games: list[dict], roots: list[str]) -> list[dict]:
    roots = unique_roots(roots)
    nodes: dict[str, dict] = {}
    for game in games:
        for index, root in enumerate(roots):
            folder = relative_game_folder(game.get("path", ""), root)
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
    return sorted((attach(node) for key, node in nodes.items() if key.endswith(":")), key=lambda x: x["name"].casefold())


def filter_game_folder(games: list[dict], roots: list[str], selected: str, recursive: bool = True) -> list[dict]:
    """无效/旧目录 key 返回空，不退回整库；非递归只看该目录的直接游戏。"""
    if not selected:
        return games
    roots = unique_roots(roots)
    try:
        index_text, selected_rel = selected.split(":", 1)
        root = roots[int(index_text)]
    except (ValueError, IndexError):
        return []
    selected_norm = _norm(selected_rel)
    result = []
    for game in games:
        folder = relative_game_folder(game.get("path", ""), root)
        if folder is None:
            continue
        normalized = _norm(folder)
        if normalized == selected_norm or (recursive and (not selected_norm or normalized.startswith(selected_norm + "/"))):
            result.append(game)
    return result
