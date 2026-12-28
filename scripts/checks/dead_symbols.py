"""Stop new backend functions, classes and methods that nothing calls, or that only tests call.

vulture reads deeptutor/ and tutor/ without their tests (settings in [tool.vulture] of
pyproject.toml), so a name that only a test uses counts as unused. A finding is reported when
this change adds or edits any line of it, from its decorators to its last line, as in
plain_comments.py: whoever edits dead code deletes it instead. The ones nobody touches are left to
the remediation list. Symbols listed in entrypoints.toml count as used, in their own file only.

Two kinds of dead code are out of its reach and go to the weekly report: a function whose last
caller this change removes (its own line is not touched), and a whole module nothing imports
(vulture counts calls between the functions inside it).
"""

from __future__ import annotations

import argparse
import ast
from pathlib import Path
import re
import subprocess
import sys
from typing import NamedTuple

if __package__:
    from ._common import default_base_ref, merge_base
    from .entrypoints import load_entries
    from .plain_comments import changed_lines, read_diff
else:
    from _common import default_base_ref, merge_base
    from entrypoints import load_entries
    from plain_comments import changed_lines, read_diff

ROOT = Path(__file__).resolve().parents[2]
# Unused variables and attributes are left out: model and dataclass fields are read by name, which
# vulture cannot see, and ruff already reports unused locals.
KINDS = ("function", "method", "class", "property")
FINDING = re.compile(
    r"^(?P<path>.+?):(?P<line>\d+): (?P<what>(?:unused (?P<kind>\w+) '(?P<name>[^']+)'"
    r"|unreachable code after '[^']+'))"
)
HELP = (
    "业务代码里没人调用它（只被测试调用也算）。删掉它，只测它的测试一起删；"
    "业务确实在用、只是静态引用查不到的，按 docs/rules/dead-code.md 登记进 "
    "scripts/checks/entrypoints.toml，写明调用方（带 symbol）。不要加忽略标记。"
)


class Finding(NamedTuple):
    path: str
    line: int
    what: str
    name: str | None = None


def run_vulture(root: Path) -> str:
    """Run vulture with the settings in pyproject.toml and return its report."""
    command = [sys.executable, "-m", "vulture"]
    result = subprocess.run(command, cwd=root, capture_output=True, text=True)
    # 0: nothing found, 3: something unused. Anything else is a broken run.
    if result.returncode not in (0, 3):
        raise RuntimeError(f"vulture 运行失败（{result.returncode}）：{result.stderr.strip()}")
    return result.stdout


def parse(report: str) -> list[Finding]:
    """Keep unreachable code and the kinds of unused names this check gates on."""
    findings = []
    for line in report.splitlines():
        match = FINDING.match(line)
        if match and (match["kind"] is None or match["kind"] in KINDS):
            findings.append(
                Finding(match["path"], int(match["line"]), match["what"], match["name"])
            )
    return findings


def added_lines(root: Path, base: str) -> set[tuple[str, int]]:
    """Lines the change adds or edits, against base, with local edits and untracked files."""
    return {
        (line.path, line.number)
        for line in changed_lines(read_diff(root, base))
        if line.sign == "+"
    }


def _spans(root: Path, path: str) -> dict[int, range]:
    """The lines of each definition in a file, keyed by the line vulture reports for it."""
    try:
        tree = ast.parse((root / path).read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return {}
    spans = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            spans[node.lineno] = range(first, (node.end_lineno or node.lineno) + 1)
    return spans


def new_findings(root: Path, findings: list[Finding], added: set[tuple[str, int]]) -> list[Finding]:
    """Findings with at least one line this change adds or edits."""
    spans: dict[str, dict[int, range]] = {}
    found = []
    for finding in findings:
        if finding.name is None:
            lines = range(finding.line, finding.line + 1)
        else:
            if finding.path not in spans:
                spans[finding.path] = _spans(root, finding.path)
            lines = spans[finding.path].get(finding.line, range(finding.line, finding.line + 1))
        if any((finding.path, line) in added for line in lines):
            found.append(finding)
    return found


def listed(findings: list[Finding], entries) -> list[Finding]:
    """Drop the symbols the entry list names, matched by file and name."""
    names = {(entry.path, entry.symbol.rsplit(".", 1)[-1]) for entry in entries if entry.symbol}
    return [finding for finding in findings if (finding.path, finding.name) not in names]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-ref", default=default_base_ref())
    args = parser.parse_args(argv)
    try:
        base = merge_base(ROOT, args.base_ref)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    findings = listed(parse(run_vulture(ROOT)), load_entries())
    found = new_findings(ROOT, findings, added_lines(ROOT, base))
    for finding in found:
        print(f"失败：{finding.path}:{finding.line}：{finding.what}。{HELP}", file=sys.stderr)
    if found:
        return 1
    print(f"没有新增的死函数、类或方法（merge-base {base[:12]}）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
