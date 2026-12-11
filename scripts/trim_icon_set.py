#!/usr/bin/env python3
"""Keep every statically referenced Phosphor icon, drop the unused thousands.

Run from the repository root after adding an icon:
    python scripts/trim_icon_set.py

Only Python/templates/static source literals are scanned. Dynamic icon names must
therefore always come from a quoted literal in one of those files. The pytest lock
in test_audit_hardening.py enforces the same contract.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ICON_FILE = ROOT / "tgl/web/static/icons/ph.json"
# Canonical upstream set stays outside web/static so PyInstaller only bundles
# the subset. It also lets this script add newly referenced icons later.
SOURCE_FILE = ROOT / "scripts/icon_source_ph.json"


def referenced_literals() -> set[str]:
    files = list((ROOT / "tgl").rglob("*.py"))
    files += list((ROOT / "tgl/web/templates").glob("*.html"))
    files += list((ROOT / "tgl/web/static").glob("*.js"))
    files += list((ROOT / "tgl/web/static").glob("*.css"))
    text = "\n".join(path.read_text(encoding="utf-8") for path in files)
    return set(re.findall(r"[\"'](?:ph:)?([a-z0-9-]+)[\"']", text))


def main() -> None:
    full = json.loads(SOURCE_FILE.read_text(encoding="utf-8"))
    available = set(full.get("icons", {})) | set(full.get("aliases", {}))
    used = referenced_literals() & available
    icons: dict[str, dict] = {}
    aliases: dict[str, dict] = {}
    pending = list(used)
    while pending:
        name = pending.pop()
        if name in icons or name in aliases:
            continue
        if name in full.get("icons", {}):
            icons[name] = full["icons"][name]
        elif name in full.get("aliases", {}):
            aliases[name] = full["aliases"][name]
            parent = full["aliases"][name].get("parent")
            if parent:
                pending.append(parent)
    subset = dict(full)
    subset["icons"] = {name: icons[name] for name in sorted(icons)}
    if aliases:
        subset["aliases"] = {name: aliases[name] for name in sorted(aliases)}
    else:
        subset.pop("aliases", None)
    ICON_FILE.write_text(json.dumps(subset, ensure_ascii=False, separators=(",", ":")),
                         encoding="utf-8")
    print(f"kept {len(icons)} icons + {len(aliases)} aliases; {ICON_FILE.stat().st_size} bytes")


if __name__ == "__main__":
    main()
