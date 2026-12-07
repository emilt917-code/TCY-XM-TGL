"""Steam 客户端截图目录只读发现；不写 userdata，也不把库目录误当客户端目录。"""
from __future__ import annotations

import os


def default_steam_client_roots() -> list[str]:
    """只列实际存在的默认客户端路径；非默认安装位置由设置页显式补充。"""
    candidates = []
    if os.name == "nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
                value, _ = winreg.QueryValueEx(key, "SteamPath")
                if value:
                    candidates.append(value)
        except OSError:
            pass
        for env in ("ProgramFiles(x86)", "ProgramFiles"):
            base = os.environ.get(env)
            if base:
                candidates.append(os.path.join(base, "Steam"))
    return [os.path.abspath(p) for p in candidates if os.path.isdir(os.path.join(p, "userdata"))]


def screenshot_dirs(appid: str, roots: list[str]) -> list[str]:
    """Steam 官方 userdata/<用户>/760/remote/<AppID>/screenshots；允许跨账号发现候选。"""
    if not str(appid).isdigit():
        return []
    found = []
    for root in roots:
        userdata = os.path.join(os.path.abspath(root), "userdata")
        if not os.path.isdir(userdata):
            continue
        try:
            users = os.listdir(userdata)
        except OSError:
            continue
        for user in users:
            if not user.isdigit():
                continue
            path = os.path.join(userdata, user, "760", "remote", str(appid), "screenshots")
            if os.path.isdir(path):
                found.append(path)
    return sorted(set(found))


def auto_screenshot_dir(appid: str, roots: list[str]) -> str:
    """只有一个官方候选才自动绑定；多账号留待人工选择，绝不按 mtime 猜。"""
    dirs = screenshot_dirs(appid, roots)
    return dirs[0] if len(dirs) == 1 else ""
