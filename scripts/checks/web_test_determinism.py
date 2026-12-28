"""Gate ESLint determinism findings on changed lines in CI web; --report lists remediation.

Local container users can pass --eslint-json from GRADUS_TEST_DETERMINISM=1 eslint . -f json.
The backend's test_determinism.py --report and this report form the remediation inventory.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
import os
from pathlib import Path
import subprocess
import sys

if __package__:
    from ._common import default_base_ref, incremental_base
    from .dead_symbols import added_lines
else:
    from _common import default_base_ref, incremental_base
    from dead_symbols import added_lines

ROOT = Path(__file__).resolve().parents[2]
RULES = {
    "no-restricted-syntax",
    "no-restricted-properties",
    "test-determinism/require-disable-reason",
}


def findings(root: Path, results: list[dict]) -> list[tuple[str, int, str]]:
    """Read only the vitest rule scope, including reasonless suppression failures."""
    found = []
    for result in results:
        path = Path(result["filePath"]).relative_to(root).as_posix()
        if not (
            path.startswith("web/tests/")
            and path.endswith((".spec.ts", ".spec.tsx"))
            or path.startswith("web/lib/reader/")
            and path.endswith(".spec.ts")
            or path.startswith("web/features/ui-layout/tm/reader/")
            and path.endswith(".spec.tsx")
        ):
            continue
        issues = result["messages"] + [
            issue
            for issue in result.get("suppressedMessages", [])
            if issue.get("ruleId") == "test-determinism/require-disable-reason"
        ]
        for issue in issues:
            if issue.get("fatal"):
                raise ValueError(f"{path}:{issue['line']}：{issue['message']}")
            if issue.get("ruleId") in RULES:
                found.append((path, issue["line"], issue["message"]))
    return sorted(set(found))


def report(root: Path, found: list[tuple[str, int, str]]) -> str:
    """Use the same contexts.yml ownership and file-count format as the backend inventory."""
    if __package__:
        from .context_scope import context_for_path, load_contexts
    else:
        from context_scope import context_for_path, load_contexts

    contexts = load_contexts(root / "contexts.yml")
    groups = defaultdict(list)
    for path, line, message in found:
        owner = context_for_path(path, contexts) or f"未映射（{Path(path).parent}）"
        groups[owner].append((path, line, message))
    lines = [
        "# 前端测试稳定性存量",
        "",
        "按 contexts.yml 归属，与后端 --report 一起作为修复清单。",
        "",
        "| 归属或目录 | 文件数 | 处数 |",
        "| --- | ---: | ---: |",
    ]
    for owner, items in sorted(groups.items()):
        lines.append(f"| {owner} | {len({f[0] for f in items})} | {len(items)} |")
    for owner, items in sorted(groups.items()):
        lines += ["", f"## {owner}：{len({f[0] for f in items})} 个文件，{len(items)} 处", ""]
        lines += [f"- {path}:{line}：{message}" for path, line, message in items]
    lines += ["", f"合计：{len({f[0] for f in found})} 个文件，{len(found)} 处。"]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """Run the changed-line gate or print the complete, non-gating inventory."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-ref", default=default_base_ref())
    parser.add_argument("--eslint-json", type=Path)
    parser.add_argument("--report", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.eslint_json:
            results = json.loads(args.eslint_json.read_text("utf-8"))
        else:
            run = subprocess.run(
                [
                    "npx",
                    "--no-install",
                    "eslint",
                    "--format",
                    "json",
                    "--no-error-on-unmatched-pattern",
                    "tests/**/*.spec.{ts,tsx}",
                    "lib/reader/**/*.spec.ts",
                    "features/ui-layout/tm/reader/**/*.spec.tsx",
                ],
                cwd=ROOT / "web",
                capture_output=True,
                text=True,
                env={**os.environ, "GRADUS_TEST_DETERMINISM": "1"},
            )
            if run.returncode not in (0, 1):
                raise ValueError(f"ESLint 运行失败：{run.stderr.strip()}")
            results = json.loads(run.stdout)
        found = findings(ROOT, results)
        if args.report:
            print(report(ROOT, found))
            return 0
        base, skip_reason = incremental_base(ROOT, args.base_ref)
        if base is None:
            print(f"没有可用的增量基线，跳过比较（{skip_reason}）。")
            return 0
        added = added_lines(ROOT, base)
        found = [f for f in found if (f[0], f[1]) in added]
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"失败：前端测试稳定性检查无法完成：{exc}", file=sys.stderr)
        return 2
    for path, line, message in found:
        print(f"失败：{path}:{line}：{message}", file=sys.stderr)
    if found:
        return 1
    print(f"没有新增的真实等待、当前时间或随机数（merge-base {base[:12]}）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
