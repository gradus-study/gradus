"""Write the weekly dead-code report: what the gates leave out because it needs a person to judge.

Sections: duplicated code (jscpd for web/, pylint for the Python programs), dependencies
(deptry), modules the programs never import, the full counts behind the gates, and how the entry
list and the baselines changed over the last week. A section whose tool fails says so and the
report goes on. It is not a gate: the command fails only when it cannot write the report.
Run by .github/workflows/dead-code-report.yml; locally it needs the Python development
dependencies on Python 3.14 or older (deptry has no free-threaded build) and npm with web/node_modules.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib

if __package__:
    from . import baselines, dead_symbols, reachable_modules
    from ._common import git
    from .entrypoints import load_entries
else:
    from _common import git
    import baselines
    import dead_symbols
    from entrypoints import load_entries
    import reachable_modules

ROOT = Path(__file__).resolve().parents[2]
MIN_LINES = 10
LIMIT = 40
PYLINT_SIMILAR = re.compile(r"^==(?P<module>[\w.]+):\[(?P<start>\d+):(?P<end>\d+)\]$")


class Unavailable(Exception):
    """A tool the section needs is missing or failed; the message says which and why."""


def run(command: list[str], cwd: Path = ROOT, ok: tuple[int, ...] = (0,)) -> str:
    result = subprocess.run(command, cwd=cwd, capture_output=True, text=True)
    if result.returncode not in ok:
        tail = (result.stderr or result.stdout).strip().splitlines()[-3:]
        raise Unavailable(
            f"`{' '.join(command[:4])}` 退出码 {result.returncode}：{' / '.join(tail)}"
        )
    return result.stdout


def npm_exec(*args: str, ok: tuple[int, ...] = (0,)) -> str:
    if not shutil.which("npm") or not (ROOT / "web/node_modules").is_dir():
        raise Unavailable("没有 npm 或 web/node_modules；在 web/ 里运行 npm ci 后再跑。")
    return run(["npm", "exec", "--no", "--", *args], cwd=ROOT / "web", ok=ok)


# Duplicated code -------------------------------------------------------------------------------


def web_duplicates() -> list[str]:
    with tempfile.TemporaryDirectory() as out:
        npm_exec(
            "jscpd",
            ".",
            "--silent",
            "--min-lines",
            str(MIN_LINES),
            "--reporters",
            "json",
            "--output",
            out,
            "--format",
            "typescript,tsx,javascript,jsx",
            "--ignore",
            "**/tests/**,**/node_modules/**,**/.next/**,**/dist/**,**/*.css,**/contracts/generated/**,"
            "**/*.generated.ts,**/contracts/schema/**,**/public/**",
        )
        report = json.loads((Path(out) / "jscpd-report.json").read_text(encoding="utf-8"))
    found = []
    for clone in report.get("duplicates", []):
        first, second = clone["firstFile"], clone["secondFile"]
        found.append(
            f"web/{first['name']}:{first['start']}–{first['end']} 和 "
            f"web/{second['name']}:{second['start']}–{second['end']}（{clone['lines']} 行）"
        )
    return found


def python_duplicates() -> list[str]:
    output = run(
        [
            sys.executable,
            "-m",
            "pylint",
            "--disable=all",
            "--enable=duplicate-code",
            f"--min-similarity-lines={MIN_LINES}",
            "--ignore-imports=y",
            "--ignore-docstrings=y",
            "--ignore-comments=y",
            "--ignore-patterns=test_.*,conftest.py",
            "--ignore=tests,gates",
            "--score=n",
            "deeptutor",
            "tutor",
        ],
        # pylint's exit code is a set of flags; findings set 8, a crash 1 and bad usage 32.
        ok=tuple(code for code in range(64) if not code & (1 | 32)),
    )
    return parse_pylint(output)


def parse_pylint(output: str) -> list[str]:
    """One line per duplicate: the places that share the lines."""
    found, places = [], []
    for line in output.splitlines():
        match = PYLINT_SIMILAR.match(line.strip())
        if match:
            places.append(f"{match['module']}:{match['start']}–{match['end']}")
        elif places and not line.startswith("=="):
            found.append(" 和 ".join(places))
            places = []
    if places:
        found.append(" 和 ".join(places))
    return found


# Dependencies ----------------------------------------------------------------------------------


def _toml_value(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


def deptry_config(root: Path) -> str:
    """A config whose dependencies are every module's requirements, with [tool.deptry] copied.

    The project declares its optional modules outside [project], so deptry would not see them.
    """
    requirements = []
    files = [root / "requirements/core.txt", *sorted((root / "requirements/modules").glob("*.txt"))]
    for path in files:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if line and not line.startswith("-"):
                requirements.append(line)
    settings = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    # Optional extras such as the security guard and edge-tts. Development tools are not imported by
    # the product, and the profiles that only name the project add nothing.
    extras = settings.get("tool", {}).get("deeptutor", {}).get("optional-dependencies", {})
    for name, extra in extras.items():
        if name != "dev":
            requirements += [
                r for r in extra if "{version}" not in r and not r.startswith("deeptutor")
            ]
    deptry = settings.get("tool", {}).get("deptry", {})
    lines = ["[project]", 'name = "report"', 'version = "0"']
    lines.append(f"dependencies = {_toml_value(sorted(set(requirements)))}")
    lines.append("[tool.deptry]")
    for key, value in deptry.items():
        if isinstance(value, dict):
            continue
        lines.append(f"{key} = {_toml_value(value)}")
    for key, value in deptry.items():
        if isinstance(value, dict):
            lines.append(f"[tool.deptry.{key}]")
            lines += [f"{_toml_value(k)} = {_toml_value(v)}" for k, v in value.items()]
    return "\n".join(lines) + "\n"


def dependencies() -> list[str]:
    with tempfile.TemporaryDirectory() as folder:
        config = Path(folder) / "pyproject.toml"
        config.write_text(deptry_config(ROOT), encoding="utf-8")
        report = Path(folder) / "deptry.json"
        run(
            [
                sys.executable,
                "-m",
                "deptry",
                "deeptutor",
                "--config",
                str(config),
                "--json-output",
                str(report),
                "--no-ansi",
            ],
            ok=(0, 1),
        )
        issues = json.loads(report.read_text(encoding="utf-8"))
    grouped: dict[str, list[str]] = {}
    for issue in issues:
        key = f"{issue['error']['code']} {issue['module']}"
        where = issue["location"]["file"]
        # Declared-but-unused points at the generated config; the declaration is under requirements/.
        grouped.setdefault(key, []).append("requirements/" if where == str(config) else where)
    return [
        f"{key}：{issue_message(key)}（{len(files)} 处，如 {files[0]}）"
        for key, files in sorted(grouped.items())
    ]


def issue_message(key: str) -> str:
    code = key.split()[0]
    return {
        "DEP001": "导入了但没声明",
        "DEP002": "声明了但没导入",
        "DEP003": "只靠别的包间接装上",
        "DEP004": "只在开发依赖里却被业务导入",
    }.get(code, code)


# Counts behind the gates -----------------------------------------------------------------------


def vulture_counts() -> list[str]:
    """Every kind vulture reports, not only the ones the gate checks, less the entry list."""
    listed = {(e.path, e.symbol.rsplit(".", 1)[-1]) for e in load_entries() if e.symbol}
    kinds: Counter[str] = Counter()
    for line in dead_symbols.run_vulture(ROOT).splitlines():
        match = dead_symbols.FINDING.match(line)
        if match and (match["path"], match["name"]) not in listed:
            kinds[match["kind"] or "unreachable"] += 1
    return [f"vulture {kind}：{count}" for kind, count in sorted(kinds.items())]


def ruff_counts() -> list[str]:
    ruff = [shutil.which("ruff")] if shutil.which("ruff") else [sys.executable, "-m", "ruff"]
    output = run(
        [
            *ruff,
            "check",
            "deeptutor",
            "tutor",
            "scripts",
            "--select",
            "ARG,C901,ERA001",
            "--statistics",
            "--exit-zero",
        ],
    )
    counts: Counter[str] = Counter()
    for line in output.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].isdigit():
            counts[parts[1]] += int(parts[0])
    return [f"ruff {code}：{count}" for code, count in sorted(counts.items())]


def knip_counts() -> list[str]:
    output = npm_exec(
        "knip",
        "--production",
        "--include",
        "exports,types,nsExports,nsTypes,duplicates",
        "--reporter",
        "json",
        "--no-progress",
        "--no-exit-code",
    )
    report = json.loads(output[output.index("{") :])
    counts: Counter[str] = Counter()
    for issue in report.get("issues", []):
        for kind in ("exports", "types", "nsExports", "nsTypes", "duplicates"):
            counts[kind] += len(issue.get(kind, []))
    return [f"knip {kind}：{count}" for kind, count in counts.items()]


# Week-on-week ----------------------------------------------------------------------------------

TRACKED = (
    ("入口清单", "scripts/checks/entrypoints.toml"),
    *((f"基线 {path}", path) for path in baselines.BASELINES),
)


def _entries(path: str, text: str) -> Counter[str]:
    if path.endswith(".toml"):
        raw = tomllib.loads(text)
        return Counter(
            f"{e.get('path')}{'#' + e['symbol'] if e.get('symbol') else ''}"
            for e in raw.get("entry", [])
        )
    return baselines.entries(path, text)


def week_changes(root: Path = ROOT, days: int = 7) -> list[str]:
    before = git(root, "rev-list", "-1", f"--before={days} days ago", "HEAD").strip()
    if not before:
        # A repository younger than that is compared with its first commit.
        roots = git(root, "rev-list", "--max-parents=0", "HEAD").split()
        if not roots:
            raise Unavailable("取不到历史；检出时要取完整历史（fetch-depth: 0）。")
        before = roots[-1]
    lines = []
    for label, path in TRACKED:
        now = (root / path).read_text(encoding="utf-8") if (root / path).is_file() else None
        try:
            then = git(root, "show", f"{before}:{path}")
        except subprocess.CalledProcessError:
            then = None
        current = _entries(path, now) if now is not None else Counter()
        if then is None:
            lines.append(
                f"{label}：现在 {sum(current.values())} 条，{before[:12]} 时还没有这个文件"
            )
            continue
        previous = _entries(path, then)
        added, removed = current - previous, previous - current
        lines.append(
            f"{label}：现在 {sum(current.values())} 条，比 {before[:12]} 多 {sum(added.values())}、"
            f"少 {sum(removed.values())}"
            + "".join(f"\n  - 新增 {entry}" for entry in sorted(added))
            + "".join(f"\n  - 去掉 {entry}" for entry in sorted(removed))
        )
    return lines


# Report ----------------------------------------------------------------------------------------

SECTIONS: tuple[tuple[str, str, Callable[[], list[str]]], ...] = (
    (
        "重复代码：web/（jscpd）",
        f"至少 {MIN_LINES} 行相同，不含 CSS、生成的文件和测试。",
        web_duplicates,
    ),
    (
        "重复代码：deeptutor/、tutor/（pylint）",
        f"至少 {MIN_LINES} 行相同，不算 import、注释和测试。",
        python_duplicates,
    ),
    (
        "依赖（deptry）",
        "声明了没用的、用了没声明的、靠间接依赖装上的。有意保留的写在 pyproject.toml 的 [tool.deptry]。",
        dependencies,
    ),
    (
        "业务代码到不了的模块",
        "从程序入口和入口清单出发，测试的导入不算。",
        reachable_modules.unreachable,
    ),
    ("全量数量：vulture", "门禁只拦新增，这里是仓库里的总数，所有种类都算。", vulture_counts),
    ("全量数量：knip 导出和类型", "前端门禁不查导出和类型，这里是总数。", knip_counts),
    ("全量数量：ruff ARG、C901、ERA001", "不进门禁的规则，这里是总数。", ruff_counts),
    ("入口清单和基线比上周", "基线应该只减不增；入口清单新增的项要核对调用方。", week_changes),
)


def collect(sections=SECTIONS) -> list[tuple[str, str, list[str] | str]]:
    """Run every section once: its lines, or why it could not run."""
    results = []
    for title, note, gather in sections:
        try:
            results.append((title, note, gather()))
        # A report keeps going: whatever stops one tool is written into its section.
        except Unavailable as exc:
            results.append((title, note, f"没跑出来：{exc}"))
        except Exception as exc:
            results.append((title, note, f"没跑出来：{type(exc).__name__}: {exc}"))
    return results


def render(results, commit: str, limit: int | None = LIMIT) -> str:
    """The report; with a limit, each section shows that many lines and says how many it left out."""
    parts = [
        f"# 死代码周报\n\n提交 {commit}。不是门禁，要处理的排进 docs/DEAD_CODE_REMEDIATION.md。\n"
    ]
    for title, note, body in results:
        if isinstance(body, str):
            text = f"- {body}"
        elif not body:
            text = "- 没有"
        else:
            shown = body if limit is None else body[:limit]
            text = "\n".join(f"- {line}" for line in shown)
            if len(shown) < len(body):
                text += f"\n- ……另有 {len(body) - len(shown)} 处，见构建产物里的完整报告"
        parts.append(
            f"## {title}\n\n{note}（{0 if isinstance(body, str) else len(body)} 处）\n\n{text}\n"
        )
    return "\n".join(parts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="write the full report here")
    parser.add_argument(
        "--summary", type=Path, help="append the short report here (the run summary)"
    )
    args = parser.parse_args(argv)
    results = collect()
    commit = git(ROOT, "rev-parse", "--short=12", "HEAD").strip()
    if args.output:
        args.output.write_text(render(results, commit, limit=None), encoding="utf-8")
    short = render(results, commit)
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as summary:
            summary.write(short)
    print(short)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
