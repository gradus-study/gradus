"""Rules every workflow keeps, and the split of the long suites."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess

import pytest
import yaml

from scripts.checks.shards import problems
from tests._support.shard import parse_shard, split

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github/workflows").glob("*.yml"))
FILES = [*WORKFLOWS, *sorted((ROOT / ".github/actions").glob("*/action.yml"))]


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.parent.name + "/" + path.name)
def test_third_party_actions_are_pinned_to_a_commit_with_its_version(path: Path) -> None:
    for reference in re.findall(r"uses:\s*(.+)", path.read_text(encoding="utf-8")):
        assert reference.startswith("./") or re.fullmatch(
            r"[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+", reference
        ), reference


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)
def test_workflows_read_only_by_default_and_never_run_untrusted_code_with_secrets(
    path: Path,
) -> None:
    document = load(path)
    # The weekly report reads other runs' test results, which needs actions: read.
    extra = {"actions": "read"} if path.name == "dead-code-report.yml" else {}
    assert document["permissions"] == {"contents": "read", **extra}
    # YAML 1.1 reads the key "on" as true.
    assert "pull_request_target" not in document[True]


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)
def test_machines_come_from_the_repository_variable(path: Path) -> None:
    allowed = {"ubuntu-latest", """${{ fromJSON(vars.CI_RUNS_ON || '"ubuntu-latest"') }}"""}
    jobs = load(path)["jobs"]
    # Playwright has no browsers for ubuntu-latest yet, so only this job names an older system.
    browser = jobs.pop("browser", None)
    assert {job["runs-on"] for job in jobs.values()} <= allowed
    if browser:
        assert browser["runs-on"] == """${{ fromJSON(vars.CI_RUNS_ON || '"ubuntu-24.04"') }}"""


def run_ci_result(results: dict[str, str]) -> int:
    script = load(ROOT / ".github/workflows/ci.yml")["jobs"]["ci-result"]["steps"][0]["run"]
    needs = json.dumps({name: {"result": result, "outputs": {}} for name, result in results.items()})
    return subprocess.run(
        ["bash", "-e", "-c", script], env={**os.environ, "NEEDS": needs}, capture_output=True
    ).returncode


def test_ci_result_waits_for_every_job_and_fails_unless_each_passed_or_was_skipped() -> None:
    jobs = load(ROOT / ".github/workflows/ci.yml")["jobs"]
    assert set(jobs["ci-result"]["needs"]) == set(jobs) - {"ci-result"}
    assert jobs["ci-result"]["if"].startswith("always() && ")
    assert run_ci_result({"changes": "success", "web": "skipped"}) == 0
    for bad in ("failure", "cancelled", "", "new-state"):
        assert run_ci_result({"changes": "success", "web": bad}) != 0
    assert run_ci_result({}) != 0


@pytest.mark.parametrize(
    ("job", "paths"),
    [
        (
            "runtime-integration",
            [
                "tests/runtime/test_native_engine.py",
                "tests/runtime/test_ts_engine.py",
                "tests/runtime/coordination",
                "deploy/tm-searxng/bridge/tests/test_bridge.py",
            ],
        ),
        ("security-guard", ["tests/api/test_security_guard.py"]),
    ],
)
def test_the_tests_that_need_more_than_the_backend_job_may_not_be_skipped(job, paths) -> None:
    steps = load(ROOT / ".github/workflows/ci.yml")["jobs"][job]["steps"]
    commands = [step.get("run", "") for step in steps]
    assert all(any(path in command for command in commands) for path in paths)
    assert any("run_summary.py" in command and "--require-all" in command for command in commands)


def test_parts_cover_every_file_once_and_are_the_same_whatever_the_listing_order() -> None:
    sizes = {f"test_{index}.py": index * 7 % 50 for index in range(101)}
    parts = split(sizes, 4)
    assert sorted(name for part in parts for name in part) == sorted(sizes)
    assert parts == split(dict(reversed(sizes.items())), 4)


@pytest.mark.parametrize("value", ["0/4", "5/4", "1", "a/b", "1/0", "-1/4"])
def test_a_wrong_part_is_refused(value: str) -> None:
    with pytest.raises(ValueError, match="INDEX/TOTAL"):
        parse_shard(value)


def test_the_split_check_reports_tests_that_are_missing_or_repeated() -> None:
    assert problems(["a", "a", "b"], [["a", "b"], ["a"]]) == []
    assert problems(["a", "b"], [["a"], []]) == ["no part runs b"]
    assert len(problems(["a"], [["a"], ["a"]])) == 1
    assert problems([], [[], []])


def test_backend_tests_install_the_ruff_that_ci_lints_with() -> None:
    # The test-determinism tests start Ruff from the development dependencies.
    lint = re.search(r"pip install (ruff==\S+)", (ROOT / ".github/workflows/ci.yml").read_text())
    development = (ROOT / "requirements/dev.txt").read_text(encoding="utf-8").splitlines()
    assert lint and lint[1] in development
