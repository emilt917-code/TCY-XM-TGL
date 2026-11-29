"""版本信息动态读取：移植 TVD 流水线 get_version_info（TCY 2026-11-30 指示同款逻辑）。

数据源三级兜底：
1. git 仓库（TCY 机器/源码运行）：git for-each-ref 读 stable-* 标签 + tag message
   分区解析（新功能/修复标题行 + - 条目）+ 版本间 commit 列表 + 未发布卡
2. 打包态（陌生人的 exe）：读 PyInstaller 包内的 CHANGELOG.md（build 时 --add-data
   自动打进去，tag+push 后 build 即自动同步，无需手工步骤）
3. 两者皆无：返回空（版本页显示提示）

tag message 规范（与《版本号管理标准》一致）：
  首行: stable-vX.Y.Z.W — 概述
  正文: 分区标题行 + "- " 条目
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

# --windowed 打包的应用里起 git.exe（控制台程序）会弹黑窗秒没（TCY 实测），
# Windows 下一律挂 CREATE_NO_WINDOW 压掉
_PFLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def _base_dir() -> str:
    """git 仓库根（源码运行）或 exe 所在目录（打包态）。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _bundled_changelog() -> str | None:
    """打包态从 PyInstaller 资源里读 CHANGELOG.md。"""
    candidates = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            candidates.append(os.path.join(meipass, "CHANGELOG.md"))
        candidates.append(os.path.join(_base_dir(), "CHANGELOG.md"))
    else:
        candidates.append(os.path.join(_base_dir(), "CHANGELOG.md"))
    for c in candidates:
        if os.path.isfile(c):
            try:
                with open(c, encoding="utf-8") as f:
                    return f.read()
            except OSError:
                return None
    return None


def _parse_sections(body: str) -> list[dict]:
    """分区解析：标题行（短行，可带：）+ "- " 条目。"""
    sections: list[dict] = []
    cur = None
    for ln in (body.split("\n") if body else []):
        ln = ln.strip()
        if not ln:
            continue
        sec_m = re.match(r"^([^：:|]{1,12})[:：]?\s*$", ln)
        if sec_m and not re.match(r"^[0-9a-fA-F]{4,}", sec_m.group(1)) \
                and not sec_m.group(1).startswith("-"):
            cur = {"title": sec_m.group(1).strip(), "points": []}
            sections.append(cur)
            continue
        item_m = re.match(r"^[-•]\s*(.+)$", ln)
        if item_m:
            if cur is None:
                cur = {"title": "变更", "points": []}
                sections.append(cur)
            cur["points"].append(item_m.group(1).strip())
    return sections


def _from_git() -> list[dict] | None:
    """TVD 同款：git for-each-ref 读 stable-* 标签。非 git 环境返回 None。"""
    try:
        result = subprocess.run(
            ["git", "for-each-ref", "refs/tags/stable-*",
             "--format=%(refname:short)%09%(creatordate:short)%09%(contents)%00"],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", cwd=_base_dir(), timeout=10,
            creationflags=_PFLAGS)
        if result.returncode != 0 or not result.stdout.strip():
            return None
    except (OSError, subprocess.SubprocessError):
        return None

    tags = []
    for rec in result.stdout.split("\x00"):
        parts = rec.split("\t", 2)
        if len(parts) >= 2 and parts[0].strip():
            tags.append((parts[0].strip(), parts[1].strip(),
                         parts[2].strip() if len(parts) == 3 else ""))
    if not tags:
        return None
    tags.sort(key=lambda t: [int(n) for n in
                             t[0].replace("stable-v", "").split(".")], reverse=True)

    versions: list[dict] = []
    for i, (tag, tag_date, desc_full) in enumerate(tags):
        date = tag_date[:10] if tag_date else "?"
        desc = desc_full.split("-----BEGIN")[0].strip()
        lines = desc.split("\n")
        first = lines[0].strip()
        summary = ""
        body = desc
        m = re.match(r"^" + re.escape(tag) + r"\s*(?:—|:|：|-)\s*(.+)$", first)
        if m:
            summary = m.group(1).strip()
            body = "\n".join(lines[1:]).strip()
        elif first == tag:
            body = "\n".join(lines[1:]).strip()
        sections = _parse_sections(body)
        if not summary and sections:
            feat = next((x for x in sections if "新功能" in x["title"] and x["points"]), None)
            if feat:
                summary = "新功能: " + "、".join(p.split("（")[0] for p in feat["points"][:3])
        if len(summary) > 80:
            summary = summary[:77] + "..."

        # 版本间 commit（最近 5 个版本算，更早 None 懒加载位）
        if i < 5:
            prev = tags[i + 1][0] if i < len(tags) - 1 else None
            rng = f"{prev}..{tag}" if prev else tag
            try:
                lr = subprocess.run(["git", "log", "--oneline", "--no-decorate", rng],
                                    capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", cwd=_base_dir(), timeout=10,
                                    creationflags=_PFLAGS)
                commits = [l.strip() for l in lr.stdout.splitlines() if l.strip()]
            except (OSError, subprocess.SubprocessError):
                commits = []
        else:
            commits = None

        # 最新 tag 之后的未发布 commit
        if i == 0:
            try:
                ur = subprocess.run(["git", "log", "--oneline", "--no-decorate",
                                     f"{tag}..HEAD"], capture_output=True,
                                    text=True, encoding="utf-8",
                                    errors="replace", cwd=_base_dir(), timeout=10,
                                    creationflags=_PFLAGS)
                unpublished = [l.strip() for l in ur.stdout.splitlines() if l.strip()]
            except (OSError, subprocess.SubprocessError):
                unpublished = []
            if unpublished:
                versions.append({"tag": "未发布", "date": "开发中",
                                 "commits": unpublished, "unpublished": True,
                                 "sections": [], "summary": "", "older": False,
                                 "count": len(unpublished)})

        n_points = sum(len(x["points"]) for x in sections)
        versions.append({"tag": tag, "date": date, "summary": summary,
                         "sections": sections, "commits": commits,
                         "older": commits is None, "unpublished": False,
                         "count": n_points})
    return versions


def _from_changelog() -> list[dict]:
    """打包态兜底：CHANGELOG.md（## stable-vX.Y.Z.W — 日期 + - 条目）。"""
    text = _bundled_changelog()
    if not text:
        return []
    versions = []
    for block in text.split("\n## "):
        lines = block.strip().splitlines()
        if not lines or not lines[0].strip().startswith("stable-v"):
            continue   # 非版本块（文件头/空段）跳过；首块也要解析（2026-11-30：CHANGELOG 头丢失时首块=最新版被丢的教训）
        header = lines[0].strip()
        tag = header.split(" — ")[0]
        date = header.split(" — ")[1] if " — " in header else ""
        items = [l.lstrip("- ").strip() for l in lines[1:] if l.strip().startswith("-")]
        versions.append({"tag": tag, "date": date,
                         "summary": "；".join(items[:2])[:80],
                         "sections": [{"title": "更新内容", "points": items}],
                         "commits": [], "older": False, "unpublished": False,
                         "count": len(items)})
    return versions


def get_version_info() -> list[dict]:
    """三级兜底：git 仓库 → 打包内 CHANGELOG → 空。"""
    try:
        v = _from_git()
        if v:
            return v
    except Exception:
        pass
    return _from_changelog()
