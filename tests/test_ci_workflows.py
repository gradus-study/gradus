"""Rules every workflow keeps, and the split of the long suites."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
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
    ],
)
def test_the_tests_that_need_more_than_the_backend_job_may_not_be_skipped(job, paths) -> None:
    steps = load(ROOT / ".github/workflows/ci.yml")["jobs"][job]["steps"]
    commands = [step.get("run", "") for step in steps]
    assert all(any(path in command for command in commands) for path in paths)
    assert any("run_summary.py" in command and "--require-all" in command for command in commands)


def test_runtime_integration_steps_run_after_cancellation_and_install_pinned_dependencies() -> None:
    workflow = load(ROOT / ".github/workflows/ci.yml")
    runtime_job = workflow["jobs"]["runtime-integration"]
    steps = runtime_job["steps"]
    by_name = {step.get("name"): step for step in steps}

    assert (
        runtime_job["services"]["redis"]["image"]
        == "redis:7-alpine@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe"
    )
    for name in ("Redis tests", "Search bridge tests"):
        assert by_name[name]["if"] == "${{ !cancelled() }}"
    assert_runtime_dependency_pins(by_name["Install Python dependencies"]["run"])


def run_lines(script: str) -> list[list[str]]:
    """Tokenize shell lines without treating comments or quoted text as commands."""
    lines = []
    for line in script.replace("\\\n", " ").splitlines():
        lexer = shlex.shlex(line, posix=True, punctuation_chars=";&|")
        lexer.whitespace_split = True
        tokens = list(lexer)
        if tokens:
            lines.append(tokens)
    return lines


def assert_runtime_dependency_pins(script: str) -> None:
    required = {"flask", "requests"}
    installed = set()
    for tokens in run_lines(script):
        commands = [[]]
        for token in tokens:
            if token in {";", "&&", "||", "|", "&"}:
                commands.append([])
            else:
                commands[-1].append(token)
        for command in commands:
            starts = [
                i + 2
                for i in range(len(command) - 1)
                if re.fullmatch(r"(?:.*/)?pip3?", command[i]) and command[i + 1] == "install"
            ]
            if not starts:
                continue
            arguments = [arg for arg in command[starts[0] :] if not arg.startswith("-")]
            for argument in arguments:
                package = re.split(r"[<>=!~\[]", argument, maxsplit=1)[0].lower()
                if package in required:
                    assert re.fullmatch(rf"{package}==\d+\.\d+\.\d+", argument), (
                        f"Expected an exact version pin: {argument}"
                    )
                    installed.add(package)
    assert installed == required, "Missing executable pinned Flask/Requests install"


@pytest.mark.parametrize(
    "script",
    [
        "pip install flask==3.* requests==2.34.2",
        "pip install flask==3.1.3 requests==2.*",
        "pip install flask requests",
        "# pip install flask==3.1.3 requests==2.34.2\npip install flask requests",
        "# pip install flask==3.1.3 requests==2.34.2",
        'echo "pip install flask==3.1.3 requests==2.34.2"',
        "pip install flask==3.1.3 requests==2.34.2\npip install flask requests",
        "pip install flask==3.1.3 requests==2.34.2\npython3 -m pip install --upgrade flask requests",
    ],
)
def test_runtime_dependency_pin_check_rejects_unpinned_or_non_executable_installs(script):
    with pytest.raises(AssertionError, match="exact version pin|Missing executable"):
        assert_runtime_dependency_pins(script)


def test_runtime_dependency_pin_check_accepts_exact_executable_installs_with_comments():
    assert_runtime_dependency_pins(
        "# pip install flask requests\n"
        "python -m pip install \\\n"
        "  flask==3.1.3 requests==2.34.2 # pip install flask requests"
    )


def test_runtime_integration_path_filter_includes_shared_test_support() -> None:
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    filter_line = next(
        line for line in workflow.splitlines() if line.lstrip().startswith("'runtime_integration=")
    )

    assert "tests/(_support/" in filter_line


def test_web_job_runs_production_route_budgets() -> None:
    steps = load(ROOT / ".github/workflows/ci.yml")["jobs"]["web"]["steps"]

    step = next(step for step in steps if step.get("name") == "Production route budgets")
    assert_route_budget_enforcement(step)


def assert_route_budget_enforcement(step: dict) -> None:
    assert "if" not in step, "Route budgets must run unconditionally"
    assert step.get("continue-on-error", False) is False, "Route budgets must propagate failure"
    assert run_lines(step["run"]) == [["npm", "run", "build", "&&", "npm", "run", "perf:check"]], (
        "Route budgets must build and check without swallowing failure"
    )


@pytest.mark.parametrize(
    "override",
    [
        {"if": False},
        {"if": "${{ false }}"},
        {"continue-on-error": True},
        {"run": "npm run build && npm run perf:check || true"},
        {"run": "npm run build && npm run perf:check; true"},
        {"run": "# npm run build && npm run perf:check"},
        {"run": 'echo "npm run build && npm run perf:check"'},
    ],
)
def test_route_budget_enforcement_check_rejects_disabled_or_swallowed_failures(override):
    step = yaml.safe_load("run: npm run build && npm run perf:check")
    step.update(override)

    with pytest.raises(
        AssertionError, match="unconditionally|propagate failure|swallowing failure"
    ):
        assert_route_budget_enforcement(step)


def test_route_budget_enforcement_check_accepts_comments_and_explicit_failure_propagation():
    assert_route_budget_enforcement(
        yaml.safe_load(
            "continue-on-error: false\n"
            "run: |\n"
            "  # Enforce the production bundle budgets.\n"
            "  npm run build && npm run perf:check # Fail the job on excess size.\n"
        )
    )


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
