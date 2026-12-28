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
import sys
import xml.etree.ElementTree as ElementTree
import zipfile

ARTIFACT_PREFIX = "test-results-"
MAX_API_REQUESTS = 600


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


@dataclass(frozen=True)
class Collection:
    observations: list[Observation]
    missing_runs: int
    expired_artifacts: int
    api_requests: int
    incomplete: bool


class RequestBudgetExceeded(RuntimeError):
    """Raised before an API call would exceed the report's request budget."""


def _junit(data: bytes, source: str) -> list[tuple[str, str]]:
    root = ElementTree.fromstring(data)
    results = []
    for case in root.iter("testcase"):
        name = f"{case.get('file') or case.get('classname') or source} › {case.get('name') or ''}"
        outcome = (
            "failed"
            if case.find("failure") is not None or case.find("error") is not None
            else "passed"
        )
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
                outcome = (
                    "flaky"
                    if status == "flaky"
                    else "failed"
                    if status == "unexpected"
                    else "passed"
                )
                if status == "skipped":
                    outcome = "skipped"
                project = test.get("projectName", "")
                suffix = f" [{project}]" if project else ""
                results.append(
                    (f"{spec.get('file', '')} › {spec.get('title', '')}{suffix}", outcome)
                )
        for child in suite.get("suites", []):
            visit(child)

    for suite in payload.get("suites", []):
        visit(suite)
    return results


def parse_artifact(blob: bytes) -> list[tuple[str, str]]:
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
    def __init__(self, repository: str, request_limit: int = MAX_API_REQUESTS):
        self.repository = repository
        self.request_limit = request_limit
        self.request_count = 0

    def api(self, path: str, *, output: bool = False) -> bytes | dict:
        if self.request_count >= self.request_limit:
            raise RequestBudgetExceeded
        self.request_count += 1
        command = ["gh", "api", path]
        result = subprocess.run(command, check=True, capture_output=True)
        return result.stdout if output else json.loads(result.stdout)

    def runs(self, since: datetime) -> list[dict]:
        stamp = since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        runs = []
        page = 1
        while True:
            response = self.api(
                f"repos/{self.repository}/actions/workflows/ci.yml/runs?"
                f"created=>={stamp}&page={page}&per_page=100"
            )
            page_runs = response["workflow_runs"]
            runs.extend(page_runs)
            if len(page_runs) < 100:
                return runs
            page += 1

    def artifacts(self, since: datetime) -> list[dict]:
        cutoff = since.astimezone(timezone.utc)
        artifacts = []
        page = 1
        while True:
            response = self.api(
                f"repos/{self.repository}/actions/artifacts?page={page}&per_page=100"
            )
            page_artifacts = response["artifacts"]
            created_at = [
                datetime.fromisoformat(artifact["created_at"].replace("Z", "+00:00"))
                for artifact in page_artifacts
            ]
            artifacts.extend(
                artifact
                for artifact, artifact_created_at in zip(page_artifacts, created_at, strict=True)
                if artifact_created_at >= cutoff
            )
            if len(page_artifacts) < 100 or max(created_at) < cutoff:
                return artifacts
            page += 1

    def artifact_zip(self, artifact_id: int) -> bytes | None:
        try:
            return self.api(
                f"repos/{self.repository}/actions/artifacts/{artifact_id}/zip", output=True
            )
        except subprocess.CalledProcessError as error:
            if re.search(rb"\bHTTP (404|410)\b", error.stderr):
                return None
            raise


def _eligible_runs(runs: list[dict], browser_run_ids: set[int] | None = None) -> list[dict]:
    browser_run_ids = browser_run_ids or set()
    active = [
        run
        for run in runs
        if run.get("conclusion") not in {"cancelled", "skipped"}
        and run.get("status", "completed") == "completed"
    ]
    commits = defaultdict(int)
    for run in active:
        commits[run["head_sha"]] += 1
    return [
        run
        for run in active
        if commits[run["head_sha"]] > 1
        or int(run.get("run_attempt", 1)) > 1
        or run.get("conclusion") == "failure"
        or int(run["id"]) in browser_run_ids
    ]


def collect(client: Github, since: datetime) -> Collection:
    observations = []
    missing_runs = 0
    expired_artifacts = 0
    incomplete = False
    try:
        all_runs = client.runs(since)
        artifacts = client.artifacts(since)
    except RequestBudgetExceeded:
        return Collection([], 0, 0, client.request_count, True)

    runs_by_id = {int(run["id"]): run for run in all_runs}
    artifacts_by_run: dict[int, list[dict]] = defaultdict(list)
    browser_run_ids = set()
    for artifact in artifacts:
        name = artifact.get("name", "")
        workflow_run = artifact.get("workflow_run", {})
        run_id = workflow_run.get("id")
        if run_id is None or int(run_id) not in runs_by_id:
            continue
        run_id = int(run_id)
        if workflow_run.get("head_sha") != runs_by_id[run_id]["head_sha"]:
            continue
        artifacts_by_run[run_id].append(artifact)
        if name.startswith(f"{ARTIFACT_PREFIX}browser-"):
            browser_run_ids.add(run_id)

    diagnostic_run_ids = {int(run["id"]) for run in _eligible_runs(all_runs)}
    runs = _eligible_runs(all_runs, browser_run_ids)
    try:
        for run in runs:
            run_id = int(run["id"])
            found = False
            for artifact in artifacts_by_run[run_id]:
                name = artifact.get("name", "")
                if not name.startswith(ARTIFACT_PREFIX):
                    continue
                is_browser = name.startswith(f"{ARTIFACT_PREFIX}browser-")
                if not is_browser and run_id not in diagnostic_run_ids:
                    continue
                found = True
                if artifact.get("expired"):
                    expired_artifacts += 1
                    continue
                blob = client.artifact_zip(int(artifact["id"]))
                if blob is None:
                    expired_artifacts += 1
                    continue
                match = re.search(r"-attempt-(\d+)$", name)
                attempt = int(match.group(1)) if match else int(run.get("run_attempt", 1))
                for test, outcome in parse_artifact(blob):
                    observations.append(
                        Observation(
                            run["head_sha"],
                            test,
                            outcome,
                            run_id,
                            attempt,
                            run.get("created_at", ""),
                            run["html_url"],
                        )
                    )
            if not found:
                missing_runs += 1
    except RequestBudgetExceeded:
        incomplete = True
    return Collection(
        sorted(observations, key=lambda item: (item.commit, item.created_at, item.attempt)),
        missing_runs,
        expired_artifacts,
        client.request_count,
        incomplete,
    )


def rank(observations: list[Observation]) -> list[FlakyRow]:
    grouped: dict[str, list[Observation]] = defaultdict(list)
    for item in observations:
        if item.outcome == "skipped":
            continue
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


def _previous_names(path: Path | None) -> set[str] | None:
    if path is None or not path.exists():
        return None
    lines = path.read_text(encoding="utf-8").splitlines()
    if not any(line.startswith("| 测试 |") for line in lines):
        return None
    return {
        re.split(r"(?<!\\)\|", line)[1].strip().replace(r"\|", "|")
        for line in lines
        if line.startswith("| ") and " | " in line and not line.startswith("| 测试 |")
    }


def render(
    rows: list[FlakyRow],
    previous: Path | None = None,
    missing_runs: int = 0,
    expired_artifacts: int = 0,
    api_requests: int = 0,
    incomplete: bool = False,
) -> str:
    names = {row.test for row in rows}
    old_names = _previous_names(previous)
    comparable_names = old_names or set()
    new_tests = (
        "上周无可比数据"
        if old_names is None
        else ", ".join(sorted(names - comparable_names)) or "没有"
    )
    comparison = (
        "**上周有、本周没有**：上周无可比数据"
        if old_names is None
        else f"**上周有、本周没有**：{', '.join(sorted(comparable_names - names)) or '没有'}"
    )
    lines = [
        "## 测试不稳定周报",
        "",
        "来自最近 7 天 CI 结果；报告只供排查，不阻挡合入。",
        f"{missing_runs} 次运行没有结果产物，{expired_artifacts} 个产物已过期。",
        f"本次用了 {api_requests} 次 API 调用。",
        "请求数达到上限，结果不完整。" if incomplete else "",
        "跑过次数只统计已下载结果的运行。",
        "",
        "| 测试 | 不稳定次数 | 跑过次数 | 失败率 | 最近失败 |",
        "|---|---:|---:|---:|---|",
    ]
    for row in rows:
        test_name = row.test.replace("|", r"\|")
        lines.append(
            f"| {test_name} | {row.unstable} | {row.runs} | {row.failure_rate:.1%} | "
            f"[{row.recent_failure}]({row.recent_failure}) |"
        )
    lines += [
        "",
        f"**本周新出现**：{new_tests}",
        comparison,
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=None)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--summary", type=Path)
    parser.add_argument("--previous-report", type=Path)
    args = parser.parse_args(argv)
    status = 0
    try:
        repository = (
            args.repo
            or subprocess.run(
                ["gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
        )
        collection = collect(
            Github(repository), datetime.now(timezone.utc) - timedelta(days=7)
        )
        report = render(
            rank(collection.observations),
            args.previous_report,
            collection.missing_runs,
            collection.expired_artifacts,
            collection.api_requests,
            collection.incomplete,
        )
    except (
        subprocess.CalledProcessError,
        OSError,
        ValueError,
        ElementTree.ParseError,
        zipfile.BadZipFile,
    ) as error:
        detail = error.stderr if isinstance(error, subprocess.CalledProcessError) else str(error)
        if isinstance(detail, bytes):
            detail = detail.decode(errors="replace")
        print(detail, file=sys.stderr)
        report = "## 测试不稳定周报\n\n生成失败，请查看步骤日志。\n"
        status = 1
    if args.output:
        args.output.write_text(report, encoding="utf-8")
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as stream:
            stream.write(report)
    print(report, end="")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
