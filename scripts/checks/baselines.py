"""Baselines of known dead code only shrink: a change may take entries out, never put new ones in.

A baseline records problems that were there before a check existed, so the check can stop new
ones without fixing every old one first. Each tool fails by itself when an entry no longer
matches a problem; this check covers the other direction, against the merge-base with the
target branch. A baseline that does not exist there yet is a first record and passes.
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import subprocess
import sys

if __package__:
    from ._common import default_base_ref, git, merge_base
else:
    from _common import default_base_ref, git, merge_base

ROOT = Path(__file__).resolve().parents[2]

BASELINES = (
    # Written by `npx knip --production --include files,dependencies,unlisted,binaries --suppress-all`.
    "web/.knip-suppressions.production.json",
    "scripts/checks/forwarding_modules.txt",
    "web/scripts/i18n_unreferenced_keys.txt",
)

HELP = (
    "基线只许删条目，不许加。新问题请直接改掉：删掉没人用的代码或依赖；业务确实在用、只是静态引用查不到的，"
    "按 docs/rules/dead-code.md 登记进入口清单并写明调用方。不要重新生成基线。"
)


def entries(path: str, text: str) -> Counter[str]:
    """Split a baseline into the entries a change can add or take out.

    In JSON an entry is the path to a leaf, so dropping the last key of an object, which also
    changes a comma on the line before, does not read as an added entry. Elsewhere it is a line.
    """
    if not path.endswith(".json"):
        return Counter(line for line in text.splitlines() if line.strip())
    found: Counter[str] = Counter()

    def walk(node: object, prefix: str) -> None:
        if isinstance(node, dict) and node:
            for key, value in node.items():
                walk(value, f"{prefix}/{key}")
        elif isinstance(node, list) and node:
            for item in node:
                walk(item, f"{prefix}[]")
        else:
            found[f"{prefix} = {json.dumps(node, ensure_ascii=False)}"] += 1

    walk(json.loads(text), "")
    return found


def added_entries(repo: Path, base: str, path: str) -> list[str]:
    """Entries in the working copy of path that the base did not have."""
    current = repo / path
    if not current.exists():
        return []
    try:
        before = git(repo, "show", f"{base}:{path}")
    except subprocess.CalledProcessError:
        return []
    old = entries(path, before)
    added = entries(path, current.read_text(encoding="utf-8")) - old
    # An object or list that lost its last entry is left empty; that is not a new entry.
    emptied = {
        entry
        for entry in added
        if entry.endswith((" = {}", " = []"))
        and any(o.startswith((entry[:-5] + "/", entry[:-5] + "[]")) for o in old)
    }
    return sorted(entry for entry in added.elements() if entry not in emptied)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-ref", default=default_base_ref())
    args = parser.parse_args(argv)
    try:
        base = merge_base(ROOT, args.base_ref)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    failed = False
    for path in BASELINES:
        for entry in added_entries(ROOT, base, path):
            print(f"失败：{path} 新增了 {entry}。{HELP}", file=sys.stderr)
            failed = True
    if failed:
        return 1
    print(f"基线只减不增：通过（merge-base {base[:12]}）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
