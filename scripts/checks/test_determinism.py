"""Gate new backend test lines in CI lint and local_dead_code.sh; --report lists remediation.

Ruff's TID251 flags direct imports rather than their later uses. For analysis only, rewrite
those imports into module aliases and expand their loaded names, preserving line numbers.
Ruff then resolves aliases and local shadowing itself, including uses of existing imports.
Run with --ignore-noqa so only reasoned, same-line TID251 exemptions are accepted here.
"""

from __future__ import annotations

import argparse
import ast
from collections import defaultdict
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tokenize
import tomllib
from typing import NamedTuple

if __package__:
    from ._common import default_base_ref, incremental_base
    from .dead_symbols import added_lines
else:
    from _common import default_base_ref, incremental_base
    from dead_symbols import added_lines

ROOT = Path(__file__).resolve().parents[2]
TEST_DIRS = ("tests", "tutor/tests", "deeptutor/learning/tests")
NOQA = re.compile(r"#\s*noqa:\s*(?:[A-Z]+\d+\s*,\s*)*TID251\b", re.IGNORECASE)
REASON = re.compile(r"^\s*(?:,\s*[A-Z]+\d+)*\s*(?:--|#|:|—|–|-)?\s*(.*)$")


class Finding(NamedTuple):
    path: str
    line: int
    message: str


def normalized(source: str, banned: dict) -> str:
    """Expose direct-import uses to Ruff without changing their source line numbers."""
    tree = ast.parse(source)
    lines = source.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line.encode("utf-8")))
    edits = []
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    scopes = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
    aliases = defaultdict(dict)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and not node.level:
            if not any(f"{node.module}.{alias.name}" in banned for alias in node.names):
                continue
            scope = parents[node]
            while not isinstance(scope, scopes):
                scope = parents[scope]
            parts = []
            for alias in node.names:
                api = f"{node.module}.{alias.name}"
                if api in banned:
                    name = alias.asname or alias.name
                    aliases[scope][name] = alias.name
                    parts.append(f"import {node.module} as {name}")
                else:
                    parts.append(f"from {node.module} import {ast.unparse(alias)}")
            replacement = "; ".join(parts) + "\n" * (node.end_lineno - node.lineno)
            edits.append((node, replacement))
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            scope = parents[node]
            while True:
                if node.id in aliases.get(scope, {}):
                    edits.append((node, f"{node.id}.{aliases[scope][node.id]}"))
                    break
                if scope not in parents:
                    break
                scope = parents[scope]
    raw = source.encode("utf-8")
    spans = [
        (
            offsets[node.lineno - 1] + node.col_offset,
            offsets[node.end_lineno - 1] + node.end_col_offset,
            text.encode("utf-8"),
        )
        for node, text in edits
    ]
    for start, end, text in sorted(spans, reverse=True):
        raw = raw[:start] + text + raw[end:]
    return raw.decode("utf-8")


def scan(root: Path, paths: set[str] | None = None) -> list[Finding]:
    """Check only backend test trees, honoring reasoned exemptions and zero-delay yields."""
    config = root / "pyproject.toml"
    banned = tomllib.loads(config.read_text("utf-8"))["tool"]["ruff"]["lint"][
        "flake8-tidy-imports"
    ]["banned-api"]
    findings = []
    for folder in TEST_DIRS:
        for file in sorted((root / folder).rglob("*.py")):
            path = file.relative_to(root).as_posix()
            if paths is not None and path not in paths:
                continue
            source = file.read_text("utf-8")
            try:
                analysis = normalized(source, banned)
                tree = ast.parse(analysis)
                comments = {
                    token.start[0]: token.string
                    for token in tokenize.generate_tokens(io.StringIO(source).readline)
                    if token.type == tokenize.COMMENT
                }
            except (SyntaxError, tokenize.TokenError) as exc:
                raise ValueError(f"{path}：无法解析测试：{exc}") from exc
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "ruff",
                    "check",
                    "--config",
                    str(config),
                    "--select",
                    "TID251",
                    "--ignore-noqa",
                    "--output-format",
                    "json",
                    "--stdin-filename",
                    path,
                    "-",
                ],
                input=analysis,
                cwd=root,
                capture_output=True,
                text=True,
            )
            try:
                issues = json.loads(result.stdout) if result.returncode in (0, 1) else None
            except json.JSONDecodeError:
                issues = None
            # Exit code 1 also means Python could not start Ruff, e.g. when it is not installed.
            if issues is None:
                raise ValueError(
                    f"Ruff 运行失败（退出码 {result.returncode}）：{result.stderr.strip()}"
                )
            analysis_lines = analysis.splitlines()
            calls = {
                (
                    node.func.lineno,
                    len(
                        analysis_lines[node.func.lineno - 1]
                        .encode("utf-8")[: node.func.col_offset]
                        .decode("utf-8")
                    )
                    + 1,
                ): node
                for node in ast.walk(tree)
                if isinstance(node, ast.Call)
            }
            for row, comment in comments.items():
                if (mark := NOQA.search(comment)) and not REASON.fullmatch(comment[mark.end() :])[
                    1
                ].strip():
                    findings.append(Finding(path, row, "TID251 noqa 必须在同一行写明原因。"))
            for issue in issues:
                row = issue["location"]["row"]
                call = calls.get((row, issue["location"]["column"]))
                if "`asyncio.sleep`" in issue["message"] and call:
                    args = call.args or [k.value for k in call.keywords if k.arg == "delay"]
                    if (
                        args
                        and isinstance(args[0], ast.Constant)
                        and type(args[0].value) in (int, float)
                        and args[0].value == 0
                    ):
                        continue
                mark = NOQA.search(comments.get(row, ""))
                if mark and REASON.fullmatch(comments[row][mark.end() :])[1].strip():
                    continue
                findings.append(Finding(path, row, issue["message"]))
    return findings


def report(root: Path, findings: list[Finding]) -> str:
    """Summarize remediation by context or test directory, retaining each location."""
    # Lint installs only Ruff; context ownership needs PyYAML only for the optional report.
    if __package__:
        from .context_scope import context_for_path, load_contexts
    else:
        from context_scope import context_for_path, load_contexts

    contexts = load_contexts(root / "contexts.yml")
    groups = defaultdict(list)
    for finding in findings:
        owner = context_for_path(finding.path, contexts)
        if owner is None:
            test_root = next(
                folder for folder in TEST_DIRS if finding.path.startswith(folder + "/")
            )
            subdirs = Path(finding.path).relative_to(test_root).parts[:-1][:2]
            directory = Path(test_root, *subdirs).as_posix()
            owner = f"未映射（{directory}）"
        groups[owner].append(finding)
    lines = [
        "# 后端测试稳定性存量",
        "",
        "按 contexts.yml 归属；未映射的按测试根目录下最多两级目录分组，仍需逐处判断所属上下文。",
        "",
        "| 归属或目录 | 文件数 | 处数 |",
        "| --- | ---: | ---: |",
    ]
    lines += [
        f"| {owner} | {len({f.path for f in items})} | {len(items)} |"
        for owner, items in sorted(groups.items())
    ]
    lines.append("")
    for owner, items in sorted(groups.items()):
        lines += [f"## {owner}：{len({f.path for f in items})} 个文件，{len(items)} 处", ""]
        lines += [f"- {f.path}:{f.line}：{f.message}" for f in items]
        lines.append("")
    lines.append(f"合计：{len({f.path for f in findings})} 个文件，{len(findings)} 处。")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-ref", default=default_base_ref())
    parser.add_argument(
        "--report", action="store_true", help="list all remaining findings, not a gate"
    )
    args = parser.parse_args(argv)
    try:
        if args.report:
            print(report(ROOT, scan(ROOT)))
            return 0
        base, skip_reason = incremental_base(ROOT, args.base_ref)
        if base is None:
            print(f"没有可用的增量基线，跳过比较（{skip_reason}）。")
            return 0
        added = added_lines(ROOT, base)
        found = [f for f in scan(ROOT, {path for path, _ in added}) if (f.path, f.line) in added]
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"失败：测试稳定性检查无法完成：{exc}", file=sys.stderr)
        return 2
    for finding in found:
        print(f"失败：{finding.path}:{finding.line}：{finding.message}", file=sys.stderr)
    if found:
        return 1
    print(f"没有新增的真实等待、当前时间或随机数（merge-base {base[:12]}）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
