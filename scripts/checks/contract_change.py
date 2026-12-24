"""Require user review and version accountability for provider contracts.

Vendor copies are not provider contracts. A change that keeps the version needs
a reason for each file, in the pull request's description.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess

if __package__:
    from ._common import (
        CONTRACTS,
        body_from_event,
        changed_files,
        default_base_ref,
        git,
        labels_from_event,
        merge_base,
    )
else:
    from _common import (
        CONTRACTS,
        body_from_event,
        changed_files,
        default_base_ref,
        git,
        labels_from_event,
        merge_base,
    )

ROOT = Path(__file__).resolve().parents[2]
VERSIONED = re.compile(r"^(contracts/(?!vendor/).+)\.v([1-9][0-9]*)\.json$")


def check_contracts(changes: dict[str, str], labels: set[str], description: str) -> list[str]:
    """Return failures when provider changes lack review or a reason to keep the version.

    ``description``: the pull request's text, empty when there is none.
    """
    provider = sorted(
        path
        for path in changes
        if path.startswith(CONTRACTS) and not path.startswith(f"{CONTRACTS}vendor/")
    )
    if not provider:
        return []
    failures = []
    if "待用户审阅" not in labels:
        failures.append(
            f"失败：提供方契约变更（{', '.join(provider)}）缺少「待用户审阅」标签；"
            "请先把接口商量好，接口单独一个提交，加上标签并请维护者确认。"
        )
    # A new version authorizes only its own contract family, never an unrelated edit.
    new_versions = [
        match
        for path, status in changes.items()
        if status == "A" and (match := VERSIONED.fullmatch(path))
    ]
    for path in provider:
        match = VERSIONED.fullmatch(path)
        if match and changes[path] == "A":
            continue
        if (
            match
            and any(bump[1] == match[1] and int(bump[2]) > int(match[2]) for bump in new_versions)
            and changes[path] == "D"
        ):
            continue
        # Entries use "- `path`: reason".
        rationale = re.search(
            rf"(?m)^[ \t]*-[ \t]+`?{re.escape(path)}`?[ \t]*[:：][ \t]*(\S.*)$",
            description,
        )
        if not rationale:
            failures.append(
                f"失败：{path} 没有换新版本，也没写原因；请新增同一接口的 .vN.json 文件"
                "（不要同时改旧版本），或在 PR 说明里加一行 "
                f"「- `{path}`: 不换版本的原因」。"
            )
    return failures


def without_moved_files(repo: Path, base: str, changes: dict[str, str]) -> dict[str, str]:
    """Drop files that entered contracts/ from elsewhere in the repository, byte for byte.

    "x/contracts/a.json" that becomes "contracts/a.json" is the same interface in a new place.
    """

    def moved(path: str) -> bool:
        return any(
            status == "D"
            and old.endswith(f"/{path}")
            and git(repo, "rev-parse", f"{base}:{old}") == git(repo, "hash-object", "--", path)
            for old, status in changes.items()
        )

    return {
        path: status
        for path, status in changes.items()
        if not (status == "A" and path.startswith(CONTRACTS) and moved(path))
    }


def main() -> int:
    """Check provider changes against the labels and description of the pull request."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=ROOT)
    parser.add_argument("--base-ref", default=default_base_ref())
    parser.add_argument("--event", default=os.environ.get("GITHUB_EVENT_PATH"))
    args = parser.parse_args()
    try:
        base = merge_base(args.repo, args.base_ref)
        changes = without_moved_files(args.repo, base, changed_files(args.repo, base))
        failures = check_contracts(
            changes, labels_from_event(args.event), body_from_event(args.event)
        )
        for message in failures:
            print(message)
        if failures and args.event:
            # A pull request event keeps the text it started with, also when the job is run again.
            print("提示：改了 PR 说明以后，去掉再加上标签，或推送一次，检查才会读到新的说明。")
        elif failures:
            print(
                "提示：标签和原因从 PR 读取，本地没有 PR，所以改了接口就会失败；"
                "可以用 --event 指定一个 PR 事件文件。"
            )
        if not failures:
            print(f"契约变更检查通过（merge-base {base[:12]}）。")
        return bool(failures)
    except (ValueError, OSError, subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        print(f"失败：contracts/ 检查无法完成：{exc}；请修复事件文件或 Git 历史后重跑。")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
