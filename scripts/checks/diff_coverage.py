"""Check coverage of executable lines changed by a pull request."""

from __future__ import annotations

import argparse
import ast
from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass
import difflib
from functools import cache
import io
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import tokenize

ROOT = Path(__file__).resolve().parents[2]
THRESHOLD = 95
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
EXCLUSION_MARKER = re.compile(
    # Coverage.py matches a prefix ending at "cover", with no suffix boundary.
    r"(?:#\s*pragma\s*:?\s*no\s*cover\S*|"
    r"(?:istanbul|v8|c8|node:coverage)\s+ignore"
    r"(?:\s+(?:next(?:\s+\d+)?|if|else|file|start|stop))?\b)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class FileCoverage:
    executable: frozenset[int]
    executed: frozenset[int]
    statement_map: tuple[tuple[int, int, int], ...] = ()
    statement_hits: tuple[tuple[tuple[int, int, int], int], ...] = ()


@dataclass(frozen=True)
class BlockResult:
    total: int
    covered: int
    missing: dict[str, tuple[int, ...]]
    report_missing: tuple[str, ...]

    @property
    def passed(self) -> bool:
        return not self.report_missing and self.covered * 100 >= THRESHOLD * self.total


def added_lines(diff: str) -> dict[str, dict[int, str]]:
    """Map new-side paths and line numbers to added source lines."""
    result: dict[str, dict[int, str]] = defaultdict(dict)
    path: str | None = None
    new_line: int | None = None
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            path = None
            new_line = None
        elif line.startswith("+++ ") and new_line is None:
            raw_path = line[4:].removesuffix("\t")
            path = None if raw_path == "/dev/null" else raw_path.removeprefix("b/")
        elif match := HUNK.match(line):
            new_line = int(match.group(1))
        elif new_line is not None and path is not None:
            if line.startswith("+") and not line.startswith("+++"):
                result[path][new_line] = line[1:]
                new_line += 1
            elif line.startswith(" "):
                new_line += 1
            elif line.startswith("-"):
                continue
    return dict(result)


def source_block(path: str) -> str | None:
    """Return the product area for a source path, excluding tests and generated code."""
    parts = PurePosixPath(path).parts
    if any(part in {"tests", "docs", "generated", "__pycache__"} for part in parts):
        return None
    name = PurePosixPath(path).name
    if (
        re.search(r"\.(?:spec|test)\.[^.]+$", name)
        or re.search(r"\.generated\.[^.]+$", name)
        or name.endswith(".d.ts")
        or ".config." in name
    ):
        return None
    if path.startswith(("deeptutor/", "library_search_service/")) and path.endswith(".py"):
        return "backend"
    if path.startswith(("tutor/plugin/", "tutor/service/")) and path.endswith(".py"):
        return "tutor"
    if path.startswith("web/") and path.endswith((".js", ".jsx", ".mjs", ".ts", ".tsx", ".mts")):
        relative = path.removeprefix("web/")
        if any(part in {"eslint", "scripts", "probe"} for part in PurePosixPath(relative).parts):
            return None
        if relative.startswith(("contracts/generated/", "contracts/schema/")):
            return None
        return "web"
    if path.startswith("packages/chat-engine/src/") and path.endswith(
        (".js", ".mjs", ".ts", ".tsx")
    ):
        return "chat-engine"
    return None


def changed_sources(diff: str) -> tuple[dict[str, dict[str, set[int]]], list[tuple[str, int, str]]]:
    by_block: dict[str, dict[str, set[int]]] = {
        name: {} for name in ("backend", "tutor", "web", "chat-engine")
    }
    markers: list[tuple[str, int, str]] = []
    for path, lines in added_lines(diff).items():
        markers.extend((path, line_number, text) for line_number, text in lines.items())
        block = source_block(path)
        if block is None:
            continue
        by_block[block][path] = set(lines)
    return by_block, markers


def marker_problems(markers: list[tuple[str, int, str]]) -> list[str]:
    problems = []
    for path, line_number, text in markers:
        if source_block(path) is None:
            continue
        match = EXCLUSION_MARKER.search(text)
        if match is None:
            continue
        reason = text[match.end() :]
        if "*/" in reason:
            reason = reason.split("*/", maxsplit=1)[0]
        reason = reason.strip()
        if not re.match(r"^--\s*\S", reason):
            problems.append(f"{path}:{line_number}：覆盖排除标记必须在同一行用 `--` 写明原因。")
    return problems


def normalize_path(path: str, block: str, root: Path = ROOT) -> str:
    """Convert report paths to repository-root paths."""
    path = path.replace("\\", "/")
    candidate = Path(path)
    if candidate.is_absolute():
        try:
            path = candidate.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            path = candidate.as_posix().removeprefix("/w/").removeprefix("/workspace/")
            if path.startswith("/"):
                path = candidate.name
    path = path.removeprefix("./")
    if block == "tutor" and path.startswith(("plugin/", "service/")):
        return f"tutor/{path}"
    if block == "web" and not path.startswith("web/"):
        return f"web/{path}"
    if block == "chat-engine" and not path.startswith("packages/chat-engine/"):
        return f"packages/chat-engine/{path}"
    return path


def python_report_files(
    paths: list[Path], report_dir: Path, root: Path = ROOT
) -> dict[str, FileCoverage]:
    """Combine Python data shards and return executable and executed line sets."""
    import coverage

    merged_data = report_dir / ".coverage.merged"
    collector = coverage.Coverage(data_file=str(merged_data), config_file=False)
    collector.combine(data_paths=[str(path) for path in paths], strict=True, keep=True)
    json_path = report_dir / "coverage-python.json"
    collector.json_report(outfile=str(json_path), pretty_print=True)
    document = json.loads(json_path.read_text(encoding="utf-8"))
    files = {}
    for raw_path, data in document["files"].items():
        path = normalize_path(
            raw_path, "tutor" if raw_path.startswith(("plugin/", "service/")) else "backend", root
        )
        files[path] = FileCoverage(
            executable=frozenset(data["executed_lines"]) | frozenset(data["missing_lines"]),
            executed=frozenset(data["executed_lines"]),
        )
    return files


@cache
def _python_statement_ranges(source: str) -> tuple[list[tuple[int, int, int]], dict[int, int]]:
    tree = ast.parse(source)
    compound = (
        ast.AsyncFunctionDef,
        ast.ClassDef,
        ast.FunctionDef,
        ast.If,
        ast.For,
        ast.AsyncFor,
        ast.While,
        ast.With,
        ast.AsyncWith,
        ast.Try,
        ast.ExceptHandler,
        ast.Match,
        ast.match_case,
    )
    docstrings = set()
    for scope in ast.walk(tree):
        body = getattr(scope, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr):
            value = body[0].value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                docstrings.add(id(body[0]))
    ranges: list[tuple[int, int, int]] = []
    decorators: dict[int, int] = {}
    tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    token_lines = [token.start[0] for token in tokens]
    case_lines = [
        token.start[0]
        for token in tokens
        if token.string == "case" and not token.line[: token.start[1]].strip()
    ]
    for node in ast.walk(tree):
        if not isinstance(node, (ast.stmt, ast.ExceptHandler, ast.match_case)):
            continue
        if id(node) in docstrings:
            continue
        if isinstance(node, ast.match_case):
            # The tree has no position for a `case`, and its pattern may start on a later line.
            start = max(line for line in case_lines if line <= node.pattern.lineno)
        else:
            start = node.lineno
        end = getattr(node, "end_lineno", None) or start
        if isinstance(node, compound):
            depth = 0
            for token in tokens[bisect_left(token_lines, start) :]:
                if token.type == tokenize.OP:
                    if token.string in "([{":
                        depth += 1
                    elif token.string in ")]}":
                        depth -= 1
                    elif token.string == ":" and depth == 0:
                        end = token.start[0]
                        break
        ranges.append((start, end, start))
        if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef, ast.ClassDef)):
            for decorator in node.decorator_list:
                decorators.update(
                    {
                        line: node.lineno
                        for line in range(
                            decorator.lineno, (decorator.end_lineno or decorator.lineno) + 1
                        )
                    }
                )
    return ranges, decorators


def statement_changed_lines(
    path: str,
    changed_lines: set[int],
    source: str | None,
    block: str,
    coverage: FileCoverage | None = None,
) -> set[int]:
    """Map changed physical lines to executable statement start lines."""
    if block in {"backend", "tutor"} and source is not None:
        ranges, decorators = _python_statement_ranges(source)
        mapped = set()
        for line in changed_lines:
            if line in decorators:
                mapped.add(decorators[line])
                continue
            candidates = [item for item in ranges if item[0] <= line <= item[1]]
            if candidates:
                mapped.add(min(candidates, key=lambda item: (item[1] - item[0], item[0]))[2])
        return mapped
    if block == "web" and coverage is not None and coverage.statement_map:
        mapped = set()
        for line in changed_lines:
            candidates = [item for item in coverage.statement_map if item[1] <= line <= item[2]]
            if candidates:
                mapped.add(min(candidates, key=lambda item: (item[2] - item[1], item[1]))[0])
            elif line in coverage.executable:
                mapped.add(line)
        return mapped
    return set(changed_lines)


def lcov_report_files(paths: list[Path], block: str, root: Path = ROOT) -> dict[str, FileCoverage]:
    """Merge LCOV shards, summing hit counts for each source line."""
    hits: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    for report_path in paths:
        current_path: str | None = None
        for line in report_path.read_text(encoding="utf-8").splitlines():
            if line.startswith("SF:"):
                current_path = normalize_path(line[3:], block, root)
                hits.setdefault(current_path, defaultdict(int))
            elif line.startswith("DA:") and current_path is not None:
                fields = line[3:].split(",")
                hits[current_path][int(fields[0])] += int(fields[1])
    return {
        path: FileCoverage(
            executable=frozenset(lines),
            executed=frozenset(line for line, count in lines.items() if count > 0),
            statement_hits=tuple(((line, line, line), count) for line, count in lines.items()),
        )
        for path, lines in hits.items()
    }


def json_report_files(paths: list[Path], block: str, root: Path = ROOT) -> dict[str, FileCoverage]:
    """Merge Istanbul JSON reports, adding statement counts from every shard."""
    counts: dict[str, dict[tuple[int, int, int], int]] = defaultdict(lambda: defaultdict(int))
    for report_path in paths:
        document = json.loads(report_path.read_text(encoding="utf-8"))
        for raw_path, data in document.items():
            path = normalize_path(data.get("path", raw_path), block, root)
            # A file with only types or re-exports has no statement, but it was measured.
            counts[path]
            for key, location in data["statementMap"].items():
                start = location["start"]["line"]
                end = location["end"]["line"]
                counts[path][(start, start, end)] += data["s"][key]
    return {
        path: FileCoverage(
            executable=frozenset(item[0] for item in statements),
            executed=frozenset(item[0] for item, count in statements.items() if count > 0),
            statement_map=tuple(statements),
            statement_hits=tuple(statements.items()),
        )
        for path, statements in counts.items()
    }


def merge_web_reports(
    json_paths: list[Path], lcov_paths: list[Path], root: Path = ROOT
) -> dict[str, FileCoverage]:
    """Add the Node tests' hits to the statements Vitest lists for the same file.

    Only Vitest decides what counts: Node's compiled output also has lines for imports and
    signatures, and for code left out by an exclusion comment.
    """
    statements = json_report_files(json_paths, "web", root) if json_paths else {}
    node_lines = lcov_report_files(lcov_paths, "web", root) if lcov_paths else {}
    merged = {}
    for path in statements.keys() | node_lines.keys():
        statement_coverage = statements.get(path)
        node_coverage = node_lines.get(path)
        if statement_coverage is None:
            merged[path] = node_coverage
            continue
        if node_coverage is None:
            merged[path] = statement_coverage
            continue

        line_counts = {statement[0]: count for statement, count in node_coverage.statement_hits}
        executed_statements = set(statement_coverage.executed)
        statement_hits = dict(statement_coverage.statement_hits)
        for statement, vitest_hits in statement_coverage.statement_hits:
            start, range_start, range_end = statement
            node_hits = sum(
                count for line, count in line_counts.items() if range_start <= line <= range_end
            )
            if node_hits:
                executed_statements.add(start)
            statement_hits[statement] = vitest_hits + node_hits

        merged[path] = FileCoverage(
            executable=statement_coverage.executable,
            executed=frozenset(executed_statements),
            statement_map=statement_coverage.statement_map,
            statement_hits=tuple(statement_hits.items()),
        )
    return merged


def evaluate_block(changed: dict[str, set[int]], report: dict[str, FileCoverage]) -> BlockResult:
    total = 0
    covered = 0
    missing: dict[str, tuple[int, ...]] = {}
    report_missing = []
    for path, changed_line_numbers in sorted(changed.items()):
        coverage = report.get(path)
        if coverage is None:
            report_missing.append(path)
            continue
        affected = changed_line_numbers & coverage.executable
        uncovered = tuple(sorted(affected - coverage.executed))
        total += len(affected)
        covered += len(affected) - len(uncovered)
        if uncovered:
            missing[path] = uncovered
    return BlockResult(total, covered, missing, tuple(report_missing))


def comment_only_lines(
    report_dir: Path, block: str, changed: dict[str, set[int]], root: Path
) -> dict[str, set[int]]:
    """Read the TypeScript scanner output required for a changed JS/TS block."""
    report_path = report_dir / f"comment-only-lines-{block}.json"
    document = json.loads(report_path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError("顶层必须是文件路径到行号列表的对象")
    result = {}
    for path, lines in document.items():
        if not isinstance(path, str) or not isinstance(lines, list):
            raise ValueError("每项必须是文件路径到行号列表")
        if any(type(line) is not int or line < 1 for line in lines):
            raise ValueError(f"{path}：注释行必须是正整数")
        result[normalize_path(path, block, root)] = set(lines)
    missing_paths = sorted(set(changed) - result.keys())
    if missing_paths:
        raise ValueError(f"扫描结果缺少改动文件：{', '.join(missing_paths)}")
    return result


def _diff(base: str, root: Path = ROOT) -> str:
    merge_base = subprocess.run(
        ["git", "-c", "core.quotepath=false", "merge-base", base, "HEAD"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    ).stdout.strip()
    result = subprocess.run(
        [
            "git",
            "-c",
            "core.quotepath=false",
            "diff",
            "--no-ext-diff",
            "-M",
            "--unified=0",
            merge_base,
            "--",
        ],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    untracked = subprocess.run(
        [
            "git",
            "-c",
            "core.quotepath=false",
            "ls-files",
            "--others",
            "--exclude-standard",
            "-z",
        ],
        cwd=root,
        check=True,
        capture_output=True,
    ).stdout
    deleted = subprocess.run(
        [
            "git",
            "-c",
            "core.quotepath=false",
            "diff",
            "--name-only",
            "--diff-filter=D",
            "-z",
            merge_base,
            "--",
        ],
        cwd=root,
        check=True,
        capture_output=True,
    ).stdout
    deleted_paths = [path.decode("utf-8") for path in filter(None, deleted.split(b"\0"))]
    additions = []
    for raw_path in filter(None, untracked.split(b"\0")):
        path = raw_path.decode("utf-8")
        if source_block(path) is None:
            continue
        new_text = (root / path).read_text(encoding="utf-8")
        rename_source = None
        rename_ratio = 0.0
        for old_path in deleted_paths:
            if source_block(old_path) != source_block(path):
                continue
            old_text_result = subprocess.run(
                ["git", "-c", "core.quotepath=false", "show", f"HEAD:{old_path}"],
                cwd=root,
                check=False,
                capture_output=True,
            )
            if old_text_result.returncode != 0:
                continue
            old_text = old_text_result.stdout.decode("utf-8")
            ratio = difflib.SequenceMatcher(None, old_text, new_text).ratio()
            if ratio > rename_ratio:
                rename_source, rename_ratio = old_path, ratio
        if rename_source is not None and rename_ratio >= 0.5:
            old_text = subprocess.run(
                ["git", "-c", "core.quotepath=false", "show", f"HEAD:{rename_source}"],
                cwd=root,
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            ).stdout
            patch = difflib.unified_diff(
                old_text.splitlines(keepends=True),
                new_text.splitlines(keepends=True),
                fromfile=f"a/{rename_source}",
                tofile=f"b/{path}",
                n=0,
            )
            rows = list(patch)
            if rows:
                additions.append(f"diff --git a/{rename_source} b/{path}\n" + "".join(rows))
            continue
        addition = subprocess.run(
            [
                "git",
                "-c",
                "core.quotepath=false",
                "diff",
                "--no-index",
                "--no-ext-diff",
                "--unified=0",
                "--",
                "/dev/null",
                path,
            ],
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if addition.returncode not in (0, 1):
            raise subprocess.CalledProcessError(
                addition.returncode, addition.args, output=addition.stdout, stderr=addition.stderr
            )
        if addition.stdout:
            additions.append(addition.stdout)
    return result.stdout + "".join(additions)


def _python_paths(report_dir: Path, block: str) -> list[Path]:
    if block == "backend":
        return sorted(report_dir.glob(".coverage.backend.*")) + sorted(
            report_dir.glob(".coverage.library-service")
        )
    return [report_dir / ".coverage.tutor"] if (report_dir / ".coverage.tutor").is_file() else []


def _write_summary(text: str, summary_path: str | None) -> None:
    print(text)
    if summary_path:
        with Path(summary_path).open("a", encoding="utf-8") as output:
            output.write(text + "\n")


def run(base: str, report_dir: Path, summary_path: str | None = None, root: Path = ROOT) -> int:
    try:
        diff = _diff(base, root)
    except subprocess.CalledProcessError as error:
        text = f"无法读取合并基点 `{base}` 的代码差异：{error.stderr.strip()}"
        _write_summary(text, summary_path)
        return 1

    changes, markers = changed_sources(diff)
    original_changes = {
        block: {path: set(lines) for path, lines in files.items()}
        for block, files in changes.items()
    }
    problems = marker_problems(markers)
    for block in ("web", "chat-engine"):
        if not changes[block]:
            continue
        try:
            comment_lines = comment_only_lines(report_dir, block, changes[block], root)
            for path, lines in changes[block].items():
                lines.difference_update(comment_lines[path])
        except (OSError, ValueError, json.JSONDecodeError) as error:
            problems.append(f"{block}：TypeScript 注释行扫描结果无法读取：{error}")

    python_files: dict[str, FileCoverage] = {}
    if any(changes[name] for name in ("backend", "tutor")):
        relevant_paths = [
            path
            for name in ("backend", "tutor")
            if changes[name]
            for path in _python_paths(report_dir, name)
        ]
        for name in ("backend", "tutor"):
            if changes[name] and not _python_paths(report_dir, name):
                problems.append(f"{name}：缺少 Python 覆盖报告。")
        if relevant_paths:
            try:
                python_files = python_report_files(relevant_paths, report_dir, root)
            except Exception as error:
                problems.append(f"Python 覆盖报告无法合并：{error}")

    reports: dict[str, dict[str, FileCoverage]] = {
        "backend": python_files,
        "tutor": python_files,
        "web": {},
    }
    for block, pattern in (("chat-engine", "chat-engine.lcov"),):
        paths = sorted(report_dir.glob(pattern))
        if changes[block] and not paths:
            problems.append(f"{block}：缺少 LCOV 覆盖报告。")
        if paths:
            try:
                reports[block] = lcov_report_files(paths, block, root)
            except (OSError, ValueError) as error:
                reports[block] = {}
                problems.append(f"{block}：LCOV 覆盖报告无法读取：{error}")
        else:
            reports[block] = {}

    web_json_paths = sorted(report_dir.glob("web.*.json"))
    web_node_paths = sorted(report_dir.glob("web-node*.lcov"))
    if changes["web"] and not web_json_paths:
        problems.append("web：缺少 JSON 覆盖报告。")
    if changes["web"] and not web_node_paths:
        problems.append("web：缺少 Node LCOV 覆盖报告。")

    if web_json_paths:
        try:
            vitest_report = json_report_files(web_json_paths, "web", root)
            if not any(file.executed for file in vitest_report.values()):
                problems.append("web：Vitest JSON 覆盖报告里没有一行被执行过，是测量出了问题。")
        except (OSError, ValueError, KeyError) as error:
            vitest_report = {}
            problems.append(f"web：Vitest JSON 覆盖报告无法读取：{error}")
    else:
        vitest_report = {}

    if web_node_paths:
        try:
            node_report = lcov_report_files(web_node_paths, "web", root)
            if not any(file.executed for file in node_report.values()):
                problems.append("web：Node LCOV 覆盖报告里没有一行被执行过，是测量出了问题。")
        except (OSError, ValueError) as error:
            node_report = {}
            problems.append(f"web：Node LCOV 覆盖报告无法读取：{error}")
    else:
        node_report = {}

    if web_json_paths or web_node_paths:
        try:
            reports["web"] = merge_web_reports(web_json_paths, web_node_paths, root)
        except (OSError, ValueError, KeyError) as error:
            reports["web"] = {}
            problems.append(f"web：覆盖报告无法合并：{error}")

    for block, files in changes.items():
        for path, lines in files.items():
            source_path = root / path
            source = (
                source_path.read_text(encoding="utf-8")
                if block in {"backend", "tutor"} and source_path.is_file()
                else None
            )
            files[path] = statement_changed_lines(
                path, lines, source, block, reports[block].get(path)
            )

    for block, report in reports.items():
        if changes[block] and report and not any(file.executed for file in report.values()):
            problems.append(f"{block}：覆盖报告里没有一行被执行过，是测量出了问题。")

    lines = [
        "### PR 改动代码覆盖率",
        "",
        f"最低要求：{THRESHOLD}%。未覆盖的改动行：",
    ]
    passed = not problems
    for block in ("backend", "tutor", "web", "chat-engine"):
        changed = changes[block]
        if not changed:
            lines.append(f"- `{block}`：没有新增或改动的产品源代码，跳过。")
            continue
        result = evaluate_block(changed, reports[block])
        if result.report_missing:
            passed = False
            paths = "、".join(f"`{path}`" for path in result.report_missing)
            lines.append(f"- `{block}`：报告缺少这些改动文件：{paths}")
            continue
        if result.total == 0:
            lines.append(f"- `{block}`：改动行中没有可执行行，跳过。")
            continue
        percentage = result.covered * 100 / result.total
        required = (result.total * THRESHOLD + 99) // 100
        if percentage < THRESHOLD:
            passed = False
            lines.append(
                f"- `{block}`：{percentage:.1f}%（{result.covered}/{result.total}），"
                f"低于门槛 {THRESHOLD - percentage:.1f} 个百分点，还需覆盖 {required - result.covered} 行。"
            )
        else:
            lines.append(
                f"- `{block}`：{percentage:.1f}%（{result.covered}/{result.total}），通过。"
            )
        for path, missing_lines in result.missing.items():
            uncovered = set(missing_lines)
            changed_lines = original_changes[block][path]
            source_path = root / path
            source = (
                source_path.read_text(encoding="utf-8")
                if block in {"backend", "tutor"} and source_path.is_file()
                else None
            )
            uncovered_changes = [
                line
                for line in sorted(changed_lines)
                if statement_changed_lines(path, {line}, source, block, reports[block].get(path))
                & uncovered
            ]
            lines.append(f"  - `{path}` 未覆盖行：{', '.join(map(str, uncovered_changes))}。")

    lines.extend(
        [
            "",
            "排除范围：测试和测试夹具（验证行为的代码不计入产品覆盖）；生成文件 "
            "`web/contracts/generated/`、`web/contracts/schema/`（由源头生成）；"
            "文档、`*.generated.*`、`*.config.*`、`*.d.ts` 和 `web/eslint/`（生成文件或配置，不属于运行时代码）；"
            "`scripts/`、`tutor/scripts/`、`web/scripts/`、`web/probe/`（只在 CI、维护或人工诊断时运行）。",
        ]
    )
    if problems:
        lines.extend(["", "检查错误：", *[f"- {problem}" for problem in problems]])
    if not passed:
        lines.extend(["", "本机重跑：`bash scripts/checks/local_diff_coverage.sh origin/main`。"])
    _write_summary("\n".join(lines), summary_path)
    return 0 if passed else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="target branch tip SHA or ref")
    parser.add_argument(
        "--reports", required=True, type=Path, help="directory holding coverage artifacts"
    )
    parser.add_argument(
        "--summary", default=None, help="append the result to this job summary file"
    )
    args = parser.parse_args()
    return run(args.base, args.reports, args.summary or None)


if __name__ == "__main__":
    raise SystemExit(main())
