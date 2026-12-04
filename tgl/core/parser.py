"""目录名解析：日期 / 类型标签 / 体积 / 标题残留。

实测命名风格（766 个样本归纳）：
  [2023-10-14][RPG][官繁][RJ299002...][Hoi Hoi Hoi]天堂地狱人妻与床催情偷窥
  [2025-10-11][SLG官中][RJ01473325][MofuMofuGames]忍法帖 6.67G
  2023-8-29[社保RPG][おふろワークス]シエルと淫堕の魔窟
  [261129][3D社保SLG官中][RJ01739734][Peach BumBum]暴君の玉座 917M
  [2023-3-30][RPG][RJ439552]...[1.25GB]
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_BRACKETS_RE = re.compile(r"[（\[【〔]\s*(.*?)\s*[）\]】〕]")
# 日期：2023-3-14 / 2023-10-14 / 261129（YYMMDD）
_DATE_FULL_RE = re.compile(r"^(20\d{2})[-.](\d{1,2})[-.](\d{1,2})$")
_DATE_YYMMDD_RE = re.compile(r"^(2[0-9])(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])$")
# TCY 2026-12-03 FB2：多格式扩容（手写输入 + 目录名解析共用 normalize_date_input）
_DATE_CN_RE = re.compile(r"^(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日?$")
_DATE_SLASH_RE = re.compile(r"^(20\d{2})[/.](\d{1,2})[/.](\d{1,2})$")
_DATE_8DIGIT_RE = re.compile(r"^(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])$")


def normalize_date_input(text: str) -> str:
    """多格式日期归一化为 YYYY-MM-DD；无法识别返回 ""（TCY 2026-12-03 FB2）。

    支持：YYYY-MM-DD / YYYY-M-D / YYYY.MM.DD / YYYY/MM/DD /
          YYYYMMDD（8位紧凑）/ YYYY年M月D日（中文）/ YYMMDD（6位）。
    容错：全角数字转半角、剥离不可见字符（零宽空格/BOM/LRM等）、首尾空白。
    """
    if not text:
        return ""
    # 全角数字 → 半角
    s = "".join(chr(ord(c) - 0xFEE0) if "０" <= c <= "９" else c for c in text)
    # 剥离不可见字符（零宽空格 U+200B、BOM U+FEFF、LRM/RLM U+200E/200F 等）
    s = re.sub(r"[​-‍‎‏﻿]", "", s).strip()
    if not s:
        return ""
    for rex in (_DATE_CN_RE, _DATE_8DIGIT_RE, _DATE_FULL_RE, _DATE_SLASH_RE):
        m = rex.match(s)
        if m:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if 1 <= mo <= 12 and 1 <= d <= 31:
                return f"{y}-{mo:02d}-{d:02d}"
            return ""
    m = _DATE_YYMMDD_RE.match(s)
    if m:
        return f"20{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return ""
_SIZE_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*(GB|MB|G|M|T)$", re.IGNORECASE)
# 类型关键词（出现即记为标签）
_GENRE_KEYWORDS = [
    "RPG", "ARPG", "SRPG", "ACT", "SLG", "RPGSLG", "FPS", "TPS", "VN", "ADV",
    "3D", "2.5D", "像素", "动态", "横版", "拔作", "音游", "卡牌", "rogue",
    "肉鸽", "Roguelite", "Roguelike", "模拟经营", "格斗", "拳击", "武侠",
    "东方", "魔物娘", "NTR", "社交恐惧", "高血压",
    # 2026-11-29 补：发布类/语言类 token（TCY 实测被当社团名提取）
    "官中", "官方中文", "汉化", "中文", "生肉", "熟肉", "机翻", "AI翻译",
    "人工翻译", "补丁", "无修正", "全CG", "CG", "HD", "4K", "同人", "新作",
    "合集", "DLC", "体验版", "demo", "Demo", "破解", "免安装", "整合",
    "更新", "Ver", "无限币", "AI汉化",
    "GAL", "galgame", "音声", "ASMR", "動画", "同人誌", "同人ゲーム",
    "育成", "养成", "R18", "DL版", "Android", "APK", "wall",
    # 2026-11-29 二轮补：TCY 实测漏网（发布/平台/杂项 token，出现即非社团名）
    "日文", "塔防", "文字游戏", "扫雷", "夜袭", "啪啪", "音乐节奏",
    "测试版", "正式版", "通常版", "全CV", "附存档", "附阿里网盘", "秒传",
    "修复BUG", "步兵", "NOWLOADING", "連連看", "连连看", "策略", "恐怖",
    "解谜", "冒险", "模拟", "休闲", "互动", "动态CG",
]
_GENRE_RE = re.compile("|".join(_GENRE_KEYWORDS), re.IGNORECASE)


@dataclass
class ParsedName:
    raw: str
    codes_bracket: str = ""          # 原始名里第一个方括号原样内容（调试用）
    date: str = ""                   # 归一化为 YYYY-MM-DD
    genre_tags: list[str] = field(default_factory=list)
    size_mb: float | None = None
    circle: str = ""                 # 疑似社团名（非日期/标签/体积的括号段）
    title: str = ""                  # 剩余标题
    version: str = ""                # 游戏版本号（目录名 v/ver 前缀提取）


def _norm_date(text: str) -> str:
    return normalize_date_input(text)


def _norm_size_mb(text: str) -> float | None:
    m = _SIZE_RE.match(text)
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2).upper()
    if unit in ("T",):
        return val * 1024 * 1024
    if unit in ("G", "GB"):
        return val * 1024
    return val  # MB/M


def _is_genre(text: str) -> bool:
    return bool(_GENRE_RE.search(text))


_KANA_RE = re.compile(r"[\u3040-\u30ff]")          # 假名（社团名几乎必含）
_JUNK_CIRCLE_RE = re.compile(
    r"(NOWLOADING|■|\d+年\d+月\d+日|\d+[+.]\d+[MGB]*|\d+\+\d+[MGB]*|"
    r"PC\s*[+・]\s*(安卓|Android)|安卓\+PC)", re.IGNORECASE)


def _clean_circle(seg: str) -> str:
    """只做修剪：去首尾空白 + 补回嵌套括号截断的闭合符。

    2026-11-29 TCY 指示：官方名可能自带括号（Elithheart[エリスハート]、369），
    一律不剥内容。
    """
    seg = seg.strip(" 　")
    if seg.count("[") > seg.count("]"):
        seg += "]" * (seg.count("[") - seg.count("]"))
    return seg
_LATIN_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 .&'’-]*$")


def _circle_pick(leftovers: list[str]) -> str:
    """从非日期/体裁/体积的括号段中挑社团名（2026-11-29 TCY 指示提高可靠度）。

    优先级：含假名的段（日文社团名）> 纯拉丁词组（西文品牌）> 最后一段。
    """
    _CODE_RE = re.compile(r"(RJ|RG|RE|VJ|BG)\d+", re.IGNORECASE)
    leftovers = [seg for seg in leftovers
                 if not _CODE_RE.search(seg) and not _JUNK_CIRCLE_RE.search(seg)]
    for seg in reversed(leftovers):
        if _KANA_RE.search(seg):
            return seg
    for seg in reversed(leftovers):
        if _LATIN_RE.match(seg) and not _is_genre(seg):
            return seg
    return leftovers[-1] if leftovers else ""


def extract_circle(folder_name: str) -> str:
    """便捷入口：目录名 → 疑似社团名（详情页/筛选共用）。"""
    c = parse_name(folder_name).circle
    return _clean_circle(c) if c else ""


_VERSION_RE = re.compile(
    r"(?i)(?<![a-z0-9])(?:v|ver|version)[.\ ]?(\d+(?:\.\d+){1,3})(?!\d)")


def extract_version(name: str) -> str:
    """目录名版本号提取（TCY 2026-11-30 实证：真库 188/760 命中，抽样 15/15 准确）。

    匹配 v/ver/version 前缀 + 2~4 段数字（Ver1.06 / v1.1.0 / Ver1.0.2.0 / v23.06.11）；
    前向无字母/数字（防 "Dev"、词内 v），后向无数字（防吞后续数字）。
    """
    m = _VERSION_RE.search(name)
    return m.group(1) if m else ""


def parse_name(name: str) -> ParsedName:
    parsed = ParsedName(raw=name)
    parsed.version = extract_version(name)
    # 去掉扩展名（个别目录带 .zip）
    stem = re.sub(r"\.(zip|7z|rar)$", "", name, flags=re.IGNORECASE)
    # 全文补充类型标签（括号外的也算，如 "2026-11-15-3D社保SLG汉化-RJ..."）
    for kw in _GENRE_KEYWORDS:
        if re.search(re.escape(kw), stem, re.IGNORECASE) and kw.upper() not in \
                [t.upper() for t in parsed.genre_tags]:
            parsed.genre_tags.append(kw)
    leftovers: list[str] = []
    for token in _BRACKETS_RE.findall(stem):
        token = token.strip()
        if not token:
            continue
        if _norm_date(token):
            parsed.date = _norm_date(token)
        elif _norm_size_mb(token) is not None:
            parsed.size_mb = _norm_size_mb(token)
        elif _is_genre(token):
            for piece in re.split(r"[+&,，、/]", token):
                piece = piece.strip()
                if piece and piece.upper() not in [t.upper() for t in parsed.genre_tags]:
                    if _is_genre(piece) or len(piece) <= 12:
                        parsed.genre_tags.append(piece)
        elif re.fullmatch(r"(RJ|RG|RE|VJ|BG)\d+", token, re.IGNORECASE):
            pass                          # 番号段：codes.py 负责提取，不进社团/标题
        else:
            leftovers.append(token)
    # 无括号日期兜底：前缀 2023-8-29 / 261129
    if not parsed.date:
        m = re.match(r"^(20\d{2}[-.]\d{1,2}[-.]\d{1,2}|2\d{5})", stem)
        if m:
            parsed.date = _norm_date(m.group(1))
    if leftovers:
        parsed.circle = _circle_pick(leftovers)
    # 括号外体积兜底（尾部 917M / 1.25GB 等）
    if parsed.size_mb is None:
        tail = re.search(r"(\d+(?:\.\d+)?)\s*(GB|G|MB|M)\b", stem, re.IGNORECASE)
        if tail:
            parsed.size_mb = _norm_size_mb(tail.group(1) + tail.group(2))
    # 标题 = 去掉全部括号段后的剩余文本
    rest = _BRACKETS_RE.sub(" ", stem)
    rest = re.sub(r"^\s*[\d.\-]+\s*", " ", rest)          # 去前导日期
    rest = re.sub(r"[\s.·\-–—]+$", "", rest).strip(" 　")
    parsed.title = re.sub(r"\s{2,}", " ", rest).strip()
    parsed.title = re.sub(r"^[-.、\s]+", "", parsed.title)
    if not parsed.title:
        parsed.title = leftovers[0] if leftovers else stem.strip()
    return parsed


def normalize_title_for_cluster(name: str) -> str:
    """FB5-A（TCY 2026-12-04）：标题归一化聚类键。
    剥版本号/日期/体积/语言 tag 后的核心标题，用于同作不同番号的二次匹配。
    例：「脳筋巫女カンナ 忍の里の危機 2026-02-25 ver1.02 官中」→「脳筋巫女カンナ忍の里の危機」
    """
    if not name:
        return ""
    # 先复用 parse_name 拿到去括号标题（已剥日期/体积/类型标签/番号/社团）
    title = parse_name(name).title or name
    # 去版本号：ver1.02 / v2.0 / Ver.1.1 / 1.02 等
    title = re.sub(r"(?i)\bver(?:sion)?[.\s]*\d[\d.]*", " ", title)
    title = re.sub(r"(?i)\bv\d[\d.]*\b", " ", title)
    # 去残留日期段（2026-02-25 / 2024.04.26 等）
    title = re.sub(r"20\d{2}[-./年]\d{1,2}[-./月]\d{1,2}日?", " ", title)
    # 去体积段（303M / 1.25GB / 917M 等）
    title = re.sub(r"\d+(?:\.\d+)?\s*(GB|G|MB|M)\b", " ", title, flags=re.IGNORECASE)
    # 去常见语言/汉化 tag
    title = re.sub(r"(?i)(官中|官繁|汉化|漢化|中文|日文|英文|简体|繁体|機翻|云翻|GPT|MTool|内置|外挂)", " ", title)
    # 去符号/空白/中英文括号，统一小写比较
    title = re.sub(r"[\s\-_·・.。、,，~～!！?？:：;；()（）\[\]【】]+", "", title)
    return title.strip().lower()
