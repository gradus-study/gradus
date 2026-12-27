"""The CI summary names what did not run and what needed a retry."""

import json
from pathlib import Path

import pytest

from scripts.checks.run_summary import main

JUNIT = """<testsuites><testsuite><testsuite>
<testcase classname="tests.test_a" name="test_runs"/>
<testcase classname="tests.test_a" name="test_breaks"><failure message="no"/></testcase>
<testcase classname="tests.test_b" name="test_waits"><skipped message="needs a | Redis"/></testcase>
<testcase classname="tests.test_b" name="test_silent"><skipped/></testcase>
</testsuite></testsuite></testsuites>"""


def spec(file: str, title: str, status: str, project: str = "turns") -> dict:
    test = {"status": status, "annotations": [], "projectName": project}
    return {"file": file, "title": title, "tests": [test]}


def browser_tests(web: Path, files: list[str], listed: list[str]) -> Path:
    """A web/tests directory whose CI script runs the projects "turns" and "webkit"."""
    script = "playwright test --project=turns --project=webkit"
    (web / "package.json").write_text(json.dumps({"scripts": {"test:e2e": script}}))
    tests = web / "tests"
    tests.mkdir()
    for name in files:
        (tests / f"{name}.audit.ts").touch()
    (tests / "not-in-ci.json").write_text(json.dumps({f"{name}.audit.ts": "old" for name in listed}))
    return tests


def playwright(path: Path, *specs: dict) -> Path:
    path.write_text(json.dumps({"suites": [{"specs": [], "suites": [{"specs": specs}]}]}))
    return path


def test_junit_skips_are_listed_with_their_reasons(tmp_path: Path, capsys) -> None:
    results = tmp_path / "results.xml"
    results.write_text(JUNIT)

    assert main(["Backend", str(results)]) == 0

    shown = capsys.readouterr().out
    assert "1 passed, 1 failed, 2 skipped, 0 flaky" in shown
    assert "| tests.test_b › test_waits | needs a \\| Redis |" in shown
    assert "| tests.test_b › test_silent | not given |" in shown
    assert "test_runs" not in shown


def test_a_browser_test_that_passed_on_a_retry_is_named(tmp_path: Path, capsys) -> None:
    results = playwright(
        tmp_path / "results.json",
        spec("e2e/turn.audit.ts", "stops", "flaky"),
        spec("e2e/turn.audit.ts", "sends", "expected"),
    )

    assert main(["Browser", str(results)]) == 0

    shown = capsys.readouterr().out
    assert "1 passed, 0 failed, 0 skipped, 1 flaky" in shown
    assert "| e2e/turn.audit.ts › stops | failed once |" in shown
    assert "sends" not in shown


def test_missing_results_fail_instead_of_looking_like_no_skips(tmp_path: Path, capsys) -> None:
    assert main(["Backend", str(tmp_path / "gone.xml")]) == 1
    assert "gone.xml is missing" in capsys.readouterr().out


def test_require_all_fails_for_skips_and_empty_results(tmp_path: Path, capsys) -> None:
    results = tmp_path / "results.xml"
    results.write_text(JUNIT)
    assert main(["Runtime", str(results), "--require-all"]) == 1
    assert "test(s) were skipped" in capsys.readouterr().out

    empty = tmp_path / "empty.xml"
    empty.write_text("<testsuites/>")
    assert main(["Runtime", str(empty), "--require-all"]) == 1
    assert "No tests ran" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("files", "listed", "problem"),
    [
        (["a", "b"], ["b"], None),
        (["a", "b"], [], "b.audit.ts did not run and is not in not-in-ci.json"),
        (["a"], ["a"], "a.audit.ts is in not-in-ci.json but ran"),
        (["a"], ["b"], "b.audit.ts is in not-in-ci.json but does not exist"),
    ],
)
def test_every_browser_test_file_runs_or_is_listed(
    tmp_path: Path, capsys, files: list[str], listed: list[str], problem: str | None
) -> None:
    tests = browser_tests(tmp_path, files, listed)
    ran = [spec("a.audit.ts", "works", "expected", project) for project in ("turns", "webkit")]
    results = playwright(tmp_path / "results.json", *ran)

    code = main(["Browser", str(results), "--browser-tests", str(tests)])

    shown = capsys.readouterr().out
    assert code == (1 if problem else 0)
    assert (f"- {problem}" if problem else "| b.audit.ts | old |") in shown


@pytest.mark.parametrize(
    ("second", "problem"),
    [
        (spec("a.audit.ts", "stops", "skipped"), "a.audit.ts › stops was skipped in turns"),
        (spec("a.audit.ts", "stops", "expected"), "no test of the project webkit ran"),
        (spec("a.audit.ts", "stops", "skipped", "webkit"), "no test of the project webkit ran"),
    ],
)
def test_a_skipped_browser_test_or_a_project_without_tests_fails(
    tmp_path: Path, capsys, second: dict, problem: str
) -> None:
    tests = browser_tests(tmp_path, ["a"], [])
    results = playwright(tmp_path / "results.json", spec("a.audit.ts", "works", "expected"), second)

    assert main(["Browser", str(results), "--browser-tests", str(tests)]) == 1

    assert f"- {problem}" in capsys.readouterr().out
