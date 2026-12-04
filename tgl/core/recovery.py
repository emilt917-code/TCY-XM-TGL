"""目录改名找回（TCY 2026-12-05 拍板集成；spike VALIDATED，误匹配全程 0）。

机制：新扫描目录 vs missing 记录三轮匹配——码集合交集 → 目录名精确 → 标题归一化键。
每轮内一对一=auto（自动合并迁移），一对多/多对一=queue（待确认人工），无候选 none。
queue 持久化在工具目录 recovery_queue.json（设置页人工确认/忽略）。
"""
from __future__ import annotations

import json
import os

from .parser import normalize_title_for_cluster
from .paths import data_file


def _code_set(rec) -> set:
    out = set()
    for lst in (rec.get("codes") or {}).values():
        for c in lst or []:
            c = str(c).strip().upper()
            if c:
                out.add(c)
    return out


def decide(missing_records, new_entries) -> dict:
    """返回 {entry.path: (verdict, payload)}，verdict ∈ auto/queue/none。
    auto payload=missing 记录 id；queue payload=候选 missing id 列表。"""
    missing = [dict(m) for m in missing_records]
    pend = list(new_entries)
    result = {}
    # 标题键预计算缓存（spike 实测：O(n²) 归一化会让全库扫描超时）
    _key_cache = {}

    def _title_key(name):
        if name not in _key_cache:
            _key_cache[name] = normalize_title_for_cluster(name)
        return _key_cache[name]

    def _round(entries, candidates_of):
        nonlocal missing, pend
        hit_by_missing, cand_of_entry = {}, {}
        for e in entries:
            cands = candidates_of(e, missing)
            if cands:
                cand_of_entry[e["path"]] = cands
                for mid in cands:
                    hit_by_missing.setdefault(mid, []).append(e["path"])
        for path, cands in cand_of_entry.items():
            if len(cands) == 1 and len(hit_by_missing[cands[0]]) == 1:
                result[path] = ("auto", cands[0])
            else:
                result[path] = ("queue", sorted(cands))
        decided_m = {m for c in cand_of_entry.values() for m in c}
        missing = [m for m in missing if m["id"] not in decided_m]
        pend = [e for e in entries if e["path"] not in cand_of_entry]

    _round(pend, lambda e, ms: [m["id"] for m in ms if _code_set(e) & _code_set(m)])
    _round(pend, lambda e, ms: [m["id"] for m in ms
                                if m["folder_name"] == e["folder_name"]])
    _round(pend, lambda e, ms: [
        m["id"] for m in ms
        if _title_key(e["folder_name"])
        and _title_key(e["folder_name"]) == _title_key(m["folder_name"])])
    for e in pend:
        result[e["path"]] = ("none", None)
    return result


# ── 待确认队列（冲突人工处理） ──

def _queue_path() -> str:
    return data_file("recovery_queue.json")


def load_queue() -> list:
    try:
        with open(_queue_path(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def _save_queue(items: list):
    tmp = _queue_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _queue_path())


def queue_add(new_game: dict, candidate_records: list):
    """追加待确认项（按 new_id 去重）。candidate_records 为候选 missing 完整记录。"""
    items = [q for q in load_queue() if q.get("new_id") != new_game["id"]]
    items.append({"new_id": new_game["id"], "path": new_game["path"],
                  "folder_name": new_game["folder_name"],
                  "candidates": [{"id": m["id"], "folder_name": m["folder_name"],
                                  "rating": m.get("rating") or 0}
                                 for m in candidate_records]})
    _save_queue(items)


def queue_remove(new_id: int):
    _save_queue([q for q in load_queue() if q.get("new_id") != int(new_id)])
