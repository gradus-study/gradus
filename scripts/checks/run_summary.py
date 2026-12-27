"""List the tests that did not run, and the ones that only passed on a retry, for the CI job summary.

    python scripts/checks/run_summary.py TITLE RESULTS... [--browser-tests web/tests] [--require-all] >> "$GITHUB_STEP_SUMMARY"

RESULTS are JUnit files (.xml, from pytest, vitest or node) or a Playwright JSON report (.json). A missing file is
an error: a suite that left no results must not look like one without skips. With --browser-tests, every
*.audit.ts there must have run or be listed with a reason in its not-in-ci.json, every Playwright project that
`npm run test:e2e` names must have run, and no test may be skipped: these are the ones students depend on.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Iterator
import json
from pathlib import Path
import re
import sys
from typing import NamedTuple
import xml.etree.ElementTree as ElementTree


class Result(NamedTuple):
    file: str
    name: str
    outcome: str  # passed, failed, skipped or flaky
    reason: str = ""
    project: str = ""


def read_junit(path: Path) -> Iterator[Result]:
    for case in ElementTree.parse(path).iter("testcase"):
        file = case.get("file") or case.get("classname") or ""
        name = case.get("name") or ""
        skipped = case.find("skipped")
        if skipped is not None:
            yield Result(file, name, "skipped", skipped.get("message") or skipped.text or "")
        elif case.find("failure") is not None or case.find("error") is not None:
            yield Result(file, name, "failed")
        else:
            yield Result(file, name, "passed")


def read_playwright(path: Path) -> Iterator[Result]:
    outcomes = {"expected": "passed", "unexpected": "failed", "flaky": "flaky", "skipped": "skipped"}

    def walk(suite: dict) -> Iterator[Result]:
        for spec in suite.get("specs", []):
            for test in spec["tests"]:
                reason = "; ".join(note.get("description") or "" for note in test["annotations"])
                yield Result(
                    spec["file"], spec["title"], outcomes[test["status"]], reason, test["projectName"]
                )
        for inner in suite.get("suites", []):
            yield from walk(inner)

    for suite in json.loads(path.read_text(encoding="utf-8"))["suites"]:
        yield from walk(suite)


def browser_gaps(directory: Path, results: list[Result]) -> tuple[dict[str, str], list[str]]:
    """The browser test files left out on purpose with their reasons, and what else did not run."""
    listed: dict[str, str] = json.loads((directory / "not-in-ci.json").read_text(encoding="utf-8"))
    present = {path.relative_to(directory).as_posix() for path in directory.rglob("*.audit.ts")}
    ran = {result.file for result in results if result.outcome != "skipped"}
    wrong = [f"{name} did not run and is not in not-in-ci.json" for name in present - ran - set(listed)]
    wrong += [f"{name} is in not-in-ci.json but ran" for name in ran & set(listed)]
    wrong += [f"{name} is in not-in-ci.json but does not exist" for name in set(listed) - present]
    package = json.loads((directory.parent / "package.json").read_text(encoding="utf-8"))
    projects = set(re.findall(r"--project=(\S+)", package["scripts"]["test:e2e"]))
    ran_projects = {result.project for result in results if result.outcome != "skipped"}
    wrong += [f"no test of the project {name} ran" for name in projects - ran_projects]
    wrong += [f"{r.file} › {r.name} was skipped in {r.project}" for r in results if r.outcome == "skipped"]
    return listed, sorted(wrong)


def table(heading: str, rows: list[tuple[str, str]]) -> str:
    def cell(text: str) -> str:
        return " ".join(text.split()).replace("|", "\\|").replace("<", "&lt;")

    if not rows:
        return ""
    lines = [f"\n**{heading}**\n", "| Test | Reason |", "|---|---|"]
    lines += [f"| {cell(test)} | {cell(reason) or 'not given'} |" for test, reason in rows]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("title")
    parser.add_argument("results", nargs="+", type=Path)
    parser.add_argument("--browser-tests", type=Path)
    parser.add_argument(
        "--require-all",
        action="store_true",
        help="fail when no test ran or any test was skipped",
    )
    options = parser.parse_args(argv)

    results: list[Result] = []
    for path in options.results:
        if not path.exists():
            print(f"### {options.title}\n\nNo results: {path.name} is missing.")
            return 1
        results += read_playwright(path) if path.suffix == ".json" else read_junit(path)
    count = Counter(result.outcome for result in results)
    print(f"### {options.title}\n")
    print(", ".join(f"{count[outcome]} {outcome}" for outcome in ("passed", "failed", "skipped", "flaky")))
    strict_failure = options.require_all and (not results or bool(count["skipped"]))

    def rows(outcome: str) -> list[tuple[str, str]]:
        return [(f"{r.file} › {r.name}", r.reason) for r in results if r.outcome == outcome]

    print(table("Passed only on a retry", [(test, "failed once") for test, _ in rows("flaky")]), end="")
    print(table("Skipped", rows("skipped")), end="")
    if strict_failure:
        if not results:
            print("::error::No tests ran.")
        else:
            print(f"::error::{count['skipped']} test(s) were skipped.")
    if options.browser_tests is None:
        return int(strict_failure)
    listed, wrong = browser_gaps(options.browser_tests, results)
    print(table("Browser tests that do not run in CI", sorted(listed.items())), end="")
    for problem in wrong:
        print(f"\n- {problem}")
        print(f"::error::{problem}", file=sys.stderr)
    return int(strict_failure or bool(wrong))


if __name__ == "__main__":
    raise SystemExit(main())
