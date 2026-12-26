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
    assert document["permissions"] == {"contents": "read"}
    # YAML 1.1 reads the key "on" as true.
    assert "pull_request_target" not in document[True]


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)
def test_machines_come_from_the_repository_variable(path: Path) -> None:
    allowed = {"ubuntu-latest", """${{ fromJSON(vars.CI_RUNS_ON || '"ubuntu-latest"') }}"""}
    assert {job["runs-on"] for job in load(path)["jobs"].values()} <= allowed


def run_ci_result(results: dict[str, str]) -> int:
    script = load(ROOT / ".github/workflows/ci.yml")["jobs"]["ci-result"]["steps"][0]["run"]
    needs = json.dumps(
        {name: {"result": result, "outputs": {}} for name, result in results.items()}
    )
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


def test_web_diff_coverage_runs_and_uploads_node_and_vitest_reports() -> None:
    workflow = load(ROOT / ".github/workflows/ci.yml")
    jobs = workflow["jobs"]
    web_steps = jobs["web"]["steps"]
    static_checks = next(
        step for step in web_steps if step.get("name", "").startswith("Static checks")
    )
    static_run = static_checks["run"]

    assert 'if [ "$DIFF_COVERAGE" = true ]; then' in static_run
    assert 'NODE_TEST_COVERAGE_FILE="$RUNNER_TEMP/web-node.lcov" npm run test:node' in static_run
    assert "else\n  npm run test:node\n" in static_run
    node_upload = next(step for step in web_steps if step.get("name") == "Save web Node coverage")
    assert node_upload["if"] == "success() && env.DIFF_COVERAGE == 'true'"
    assert node_upload["with"]["path"] == "${{ runner.temp }}/web-node.lcov"

    web_unit_steps = jobs["web-unit"]["steps"]
    vitest_run = next(
        step for step in web_unit_steps if step.get("name", "").startswith("Unit tests")
    )
    assert "coverage-final.json" in vitest_run["run"]
    vitest_upload = next(
        step for step in web_unit_steps if step.get("name") == "Save web coverage shard"
    )
    assert vitest_upload["with"]["path"] == "${{ runner.temp }}/web.${{ strategy.job-index }}.json"

    diff_job = jobs["diff-coverage"]
    assert "web" in diff_job["needs"]
    assert "needs.web.result != 'failure'" in diff_job["if"]
    assert "needs.web.result != 'cancelled'" in diff_job["if"]

    checker = (ROOT / "scripts/checks/diff_coverage.py").read_text(encoding="utf-8")
    local_script = (ROOT / "scripts/checks/local_diff_coverage.sh").read_text(encoding="utf-8")
    assert 'glob("web.*.json")' in checker
    assert 'glob("web-node*.lcov")' in checker
    assert 'cp -a web "$web_source"' in local_script
    assert '-v "$web_source:$PWD/web"' in local_script
    assert "NODE_TEST_COVERAGE_FILE=/reports/web-node.lcov npm run test:node" in local_script
    assert "coverage-final.json /reports/web.0.json" in local_script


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
