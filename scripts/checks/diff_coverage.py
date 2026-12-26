"""Check coverage of executable lines changed by a pull request."""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
import json
from pathlib import Path, PurePosixPath
import re
import subprocess

ROOT = Path(__file__).resolve().parents[2]
THRESHOLD = 95
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
EXCLUSION_MARKER = re.compile(
    r"\b(?:pragma:\s*no\s+cover|(?:v8|c8)\s+ignore(?:\s+(?:next|start|stop))?)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class FileCoverage:
    executable: frozenset[int]
    executed: frozenset[int]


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
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            path = None
            new_line = None
        elif line.startswith("+++ "):
            raw_path = line[4:]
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
    if any(part in {"tests", "test", "docs", "generated", "__pycache__"} for part in parts):
        return None
    name = PurePosixPath(path).name
    if (
        name.startswith("test_")
        or re.search(r"\.(?:spec|test)\.[^.]+$", name)
        or re.search(r"\.generated\.[^.]+$", name)
        or name.endswith(".d.ts")
        or ".config." in name
    ):
        return None
    if path.startswith("deeptutor/") and path.endswith(".py"):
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
        reason = text[match.end() :].split("*/", maxsplit=1)[0].strip()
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
        )
        for path, lines in hits.items()
    }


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


def _diff(base: str, root: Path = ROOT) -> str:
    merge_base = subprocess.run(
        ["git", "merge-base", base, "HEAD"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    result = subprocess.run(
        ["git", "diff", "--no-ext-diff", "--no-renames", "--unified=0", merge_base, "--"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard", "-z"],
        cwd=root,
        check=True,
        capture_output=True,
    ).stdout
    additions = []
    for raw_path in filter(None, untracked.split(b"\0")):
        path = raw_path.decode("utf-8")
        if source_block(path) is None:
            continue
        addition = subprocess.run(
            [
                "git",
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
        return sorted(report_dir.glob(".coverage.backend.*"))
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
    problems = marker_problems(markers)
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

    reports: dict[str, dict[str, FileCoverage]] = {"backend": python_files, "tutor": python_files}
    for block, pattern in (
        ("web", "web.*.lcov"),
        ("chat-engine", "chat-engine.lcov"),
    ):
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
            lines.append(f"  - `{path}` 未覆盖行：{', '.join(map(str, missing_lines))}。")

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
