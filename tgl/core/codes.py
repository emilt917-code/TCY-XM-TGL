"""番号提取：RJ/RG/RA/RE/VJ/VG、d_（DLsite Pro）、Steam App ID。

与 JVault 的差异：TGL 面向游戏目录名，码可能出现在任意位置、可多个共存
（如 RJ305687+RJ411830、[RJ299002RJ305971RJ381409]），因此返回列表。
"""
from __future__ import annotations

import re

# DLsite 系：RJ/RG/RA/RE/VJ/VG + 数字（8位新码或4-6位旧码），可带括号
_DLsite_RE = re.compile(r"(?i)(?<![A-Za-z])(RJ|RG|RA|RE|VJ|VG)[- ]?(\d{4,10})(?!\d)")
# DLsite Pro（双CHandle/d_ 前缀）
_PRO_RE = re.compile(r"(?i)(?<![A-Za-z0-9])d[_-](\d{4,10})(?!\d)")
# Steam：SteamApp_123 / Steam_123 / [1234567]（6-8位裸数字且前后无字母）
_STEAM_RE = re.compile(r"(?i)Steam[_ ]?App[_ ]?(\d{4,12})")
_STEAM2_RE = re.compile(r"(?i)\[Steam[_ ](\d{4,12})\]")
_BARE_RE = re.compile(r"(?<![A-Za-z0-9])(\d{6,8})(?!\d)")


def extract_codes(name: str) -> dict[str, list[str]]:
    """从目录名提取全部番号。

    返回 {"dlsite": [RJ01105257, ...], "pro": [d_682026, ...],
          "steam": [2652500, ...]}；键恒存在，值可为空列表。
    """
    dlsite: list[str] = []
    for m in _DLsite_RE.finditer(name):
        prefix, num = m.group(1).upper(), m.group(2)
        code = f"{prefix}{num}"   # 保留前导零（RJ01074279 与 RJ1074279 是不同码位习惯）
        if code not in dlsite:
            dlsite.append(code)
    pro: list[str] = []
    for m in _PRO_RE.finditer(name):
        code = f"d_{int(m.group(1))}"
        if code not in pro:
            pro.append(code)
    steam: list[str] = []
    for rex in (_STEAM_RE, _STEAM2_RE):
        for m in rex.finditer(name):
            if m.group(1) not in steam:
                steam.append(m.group(1))
    # 裸数字兜底：仅在完全没有任何码时尝试（避免把 RJ 码数字重复计入）
    if not dlsite and not pro and not steam:
        for m in _BARE_RE.finditer(name):
            num = m.group(1)
            # TCY 2026-12-04 问题2根因：排除日期格式数字，否则同日入库的不同游戏
            # 会因裸日期数字相同而误聚类（[261202]=2026-12-02 被当 Steam AppID）。
            # 6位 YYMMDD：2[0-9] 开头且后4位像日期；8位 YYYYMMDD：20xx 开头。
            if len(num) == 6 and num[0] == "2":
                yy, mm, dd = int(num[:2]), int(num[2:4]), int(num[4:6])
                if 0 <= yy <= 99 and 1 <= mm <= 12 and 1 <= dd <= 31:
                    continue   # 是 YYMMDD 日期，不是 Steam AppID
            if len(num) == 8 and num.startswith("20"):
                mm, dd = int(num[4:6]), int(num[6:8])
                if 1 <= mm <= 12 and 1 <= dd <= 31:
                    continue   # 是 YYYYMMDD 日期
            if num not in steam:
                steam.append(num)
    return {"dlsite": dlsite, "pro": pro, "steam": steam}


def primary_code(codes: dict[str, list[str]]) -> str | None:
    """主码：优先 dlsite，其次 steam，最后 pro。"""
    if codes["dlsite"]:
        return codes["dlsite"][0]
    if codes["steam"]:
        return "steam:" + codes["steam"][0]
    if codes["pro"]:
        return codes["pro"][0]
    return None
