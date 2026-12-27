from __future__ import annotations

import io
import zipfile

from scripts.checks.flaky_report import FlakyRow, Observation, parse_artifact, rank, render


def _zip(name: str, content: bytes) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(name, content)
    return stream.getvalue()


def test_junit_artifact_preserves_failed_and_passed_test_outcomes():
    xml = b"""<testsuite><testcase file="tests/a.py" name="test_one"><failure /></testcase>
    <testcase file="tests/a.py" name="test_two" /></testsuite>"""

    assert parse_artifact(_zip("backend.xml", xml), "test-results-backend") == [
        ("tests/a.py › test_one", "failed"),
        ("tests/a.py › test_two", "passed"),
    ]


def test_rank_counts_a_failure_then_pass_on_one_commit_once():
    observations = [
        Observation("abc", "tests/a.py › test_one", "failed", 1, 1, "2026-12-01", "https://run/1"),
        Observation("abc", "tests/a.py › test_one", "passed", 1, 2, "2026-12-01", "https://run/1"),
        Observation("def", "tests/a.py › test_one", "failed", 2, 1, "2026-12-02", "https://run/2"),
    ]

    [row] = rank(observations)
    assert (row.unstable, row.runs, row.failures, row.failure_rate) == (1, 3, 2, 2 / 3)
    assert row.recent_failure == "https://run/2"


def test_browser_flaky_result_counts_as_unstable_without_a_second_artifact():
    observations = [
        Observation("abc", "web/a.spec.ts › opens", "flaky", 1, 1, "2026-12-01", "https://run/1"),
    ]

    [row] = rank(observations)
    assert row.unstable == 1


def test_render_marks_new_and_missing_tests_from_previous_report(tmp_path):
    previous = tmp_path / "previous.md"
    previous.write_text("| old test | 1 | 2 | 50.0% | [url](url) |\n", encoding="utf-8")

    report = render([FlakyRow("new test", 1, 2, 1, "https://run/1")], previous)

    assert "**本周新出现**：new test" in report
    assert "**上周有、本周没有**：old test" in report
