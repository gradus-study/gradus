"""Build a non-gating report of flaky tests from the last seven days of CI.

The weekly workflow runs this script with the authenticated ``gh`` CLI. It downloads the
JUnit and Playwright result artifacts produced by CI and compares test outcomes on the same
commit, including separate attempts of one run.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import re
import subprocess
import xml.etree.ElementTree as ElementTree
import zipfile

ARTIFACT_PREFIX = "test-results-"


@dataclass(frozen=True)
class Observation:
    commit: str
    test: str
    outcome: str
    run_id: int
    attempt: int
    created_at: str
    url: str


@dataclass
class FlakyRow:
    test: str
    unstable: int
    runs: int
    failures: int
    recent_failure: str

    @property
    def failure_rate(self) -> float:
        return self.failures / self.runs if self.runs else 0.0


def _junit(data: bytes, source: str) -> list[tuple[str, str]]:
    root = ElementTree.fromstring(data)
    results = []
    for case in root.iter("testcase"):
        name = f"{case.get('file') or case.get('classname') or source} › {case.get('name') or ''}"
        outcome = "failed" if case.find("failure") is not None or case.find("error") is not None else "passed"
        if case.find("skipped") is not None:
            outcome = "skipped"
        results.append((name, outcome))
    return results


def _playwright(data: bytes) -> list[tuple[str, str]]:
    payload = json.loads(data)
    results = []

    def visit(suite: dict) -> None:
        for spec in suite.get("specs", []):
            for test in spec.get("tests", []):
                status = test.get("status", "skipped")
                outcome = "flaky" if status == "flaky" else "failed" if status == "unexpected" else "passed"
                if status == "skipped":
                    outcome = "skipped"
                project = test.get("projectName", "")
                suffix = f" [{project}]" if project else ""
                results.append((f"{spec.get('file', '')} › {spec.get('title', '')}{suffix}", outcome))
        for child in suite.get("suites", []):
            visit(child)

    for suite in payload.get("suites", []):
        visit(suite)
    return results


def parse_artifact(blob: bytes, name: str) -> list[tuple[str, str]]:
    """Read one uploaded result artifact and return test names with outcomes."""
    results = []
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        for member in archive.namelist():
            if member.endswith(".xml"):
                results.extend(_junit(archive.read(member), member))
            elif member.endswith(".json") and "results" in member:
                results.extend(_playwright(archive.read(member)))
    return results


class Github:
    def __init__(self, repository: str):
        self.repository = repository

    def api(self, path: str, *, output: bool = False) -> bytes:
        result = subprocess.run(
            ["gh", "api", path],
            check=True,
            capture_output=True,
        )
        return result.stdout if output else json.loads(result.stdout)

    def runs(self, since: datetime) -> list[dict]:
        stamp = since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return self.api(
            f"repos/{self.repository}/actions/runs?created=>={stamp}&per_page=100"
        )["workflow_runs"]

    def artifacts(self, run_id: int) -> list[dict]:
        path = f"repos/{self.repository}/actions/runs/{run_id}/artifacts?per_page=100"
        return self.api(path).get("artifacts", [])

    def artifact_zip(self, artifact_id: int) -> bytes:
        return self.api(f"repos/{self.repository}/actions/artifacts/{artifact_id}/zip", output=True)


def collect(client: Github, since: datetime) -> list[Observation]:
    observations = []
    for run in client.runs(since):
        if run.get("name") != "CI" and run.get("workflow_name") != "CI":
            continue
        for artifact in client.artifacts(int(run["id"])):
            name = artifact.get("name", "")
            if not name.startswith(ARTIFACT_PREFIX):
                continue
            match = re.search(r"-attempt-(\d+)$", name)
            attempt = int(match.group(1)) if match else int(run.get("run_attempt", 1))
            for test, outcome in parse_artifact(client.artifact_zip(int(artifact["id"])), name):
                observations.append(
                    Observation(
                        run["head_sha"],
                        test,
                        outcome,
                        int(run["id"]),
                        attempt,
                        run.get("created_at", ""),
                        run["html_url"],
                    )
                )
    return sorted(observations, key=lambda item: (item.commit, item.created_at, item.attempt))


def rank(observations: list[Observation]) -> list[FlakyRow]:
    grouped: dict[str, list[Observation]] = defaultdict(list)
    for item in observations:
        grouped[item.test].append(item)
    rows = []
    for test, items in grouped.items():
        unstable_commits: set[str] = set()
        failures = 0
        recent_failure = ""
        recent_failure_at = ""
        by_commit: dict[str, list[Observation]] = defaultdict(list)
        for item in items:
            by_commit[item.commit].append(item)
            if item.outcome in {"failed", "flaky"}:
                failures += 1
                if item.created_at >= recent_failure_at:
                    recent_failure = item.url
                    recent_failure_at = item.created_at
        for commit_items in by_commit.values():
            saw_failure = False
            for item in commit_items:
                if item.outcome in {"failed", "flaky"}:
                    saw_failure = True
                    if item.outcome == "flaky":
                        unstable_commits.add(item.commit)
                elif item.outcome == "passed" and saw_failure:
                    unstable_commits.add(item.commit)
        if unstable_commits:
            rows.append(FlakyRow(test, len(unstable_commits), len(items), failures, recent_failure))
    return sorted(rows, key=lambda row: (-row.unstable, -row.failure_rate, row.test))


def _previous_names(path: Path | None) -> set[str]:
    if path is None or not path.exists():
        return set()
    return {
        line.split("|", 2)[1].strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.startswith("| ") and " | " in line and not line.startswith("|---")
    }


def render(rows: list[FlakyRow], previous: Path | None = None) -> str:
    names = {row.test for row in rows}
    old_names = _previous_names(previous)
    lines = [
        "## 测试不稳定周报",
        "",
        "来自最近 7 天 CI 结果；报告只供排查，不阻挡合入。",
        "",
        "| 测试 | 不稳定次数 | 跑过次数 | 失败率 | 最近失败 |",
        "|---|---:|---:|---:|---|",
    ]
    lines += [
        f"| {row.test} | {row.unstable} | {row.runs} | {row.failure_rate:.1%} | [{row.recent_failure}]({row.recent_failure}) |"
        for row in rows
    ]
    lines += [
        "",
        f"**本周新出现**：{', '.join(sorted(names - old_names)) or '没有'}",
        f"**上周有、本周没有**：{', '.join(sorted(old_names - names)) or '没有'}",
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=None)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--summary", type=Path)
    parser.add_argument("--previous-report", type=Path)
    args = parser.parse_args(argv)
    repository = args.repo or subprocess.run(
        ["gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    client = Github(repository)
    report = render(
        rank(collect(client, datetime.now(timezone.utc) - timedelta(days=7))),
        args.previous_report,
    )
    if args.output:
        args.output.write_text(report, encoding="utf-8")
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as stream:
            stream.write(report)
    print(report, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
