from __future__ import annotations

from datetime import datetime, timezone
import io
import json
import runpy
import subprocess
import sys
import zipfile

import pytest

from scripts.checks import flaky_report
from scripts.checks.flaky_report import FlakyRow, Observation, parse_artifact, rank, render


def _zip(name: str, content: bytes) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(name, content)
    return stream.getvalue()


def test_junit_artifact_preserves_failed_and_passed_test_outcomes():
    xml = b"""<testsuite><testcase file="tests/a.py" name="test_one"><failure /></testcase>
    <testcase file="tests/a.py" name="test_two" /></testsuite>"""

    assert parse_artifact(_zip("backend.xml", xml)) == [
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
    previous.write_text(
        "| 测试 | 不稳定次数 | 跑过次数 | 失败率 | 最近失败 |\n"
        "|---|---:|---:|---:|---|\n"
        "| old test | 1 | 2 | 50.0% | [url](url) |\n",
        encoding="utf-8",
    )

    report = render([FlakyRow("new test", 1, 2, 1, "https://run/1")], previous)

    assert "**本周新出现**：new test" in report
    assert "**上周有、本周没有**：old test" in report


def test_render_does_not_compare_with_a_failed_previous_report(tmp_path):
    previous = tmp_path / "previous.md"
    previous.write_text("## 测试不稳定周报\n\n生成失败，请查看步骤日志。\n", encoding="utf-8")

    report = render([FlakyRow("new test", 1, 1, 1, "url")], previous)

    assert "**本周新出现**：上周无可比数据" in report
    assert "**上周有、本周没有**：上周无可比数据" in report


def test_render_marks_new_tests_unavailable_without_a_previous_report():
    report = render([FlakyRow("new test", 1, 1, 1, "url")])

    assert "**本周新出现**：上周无可比数据" in report
    assert "**上周有、本周没有**：上周无可比数据" in report


@pytest.fixture
def history(monkeypatch):
    class History:
        def __init__(self, repository):
            assert repository == "sample/project"
            self.request_count = 0

        def runs(self, since):
            return [
                {
                    "id": 1,
                    "head_sha": "abc",
                    "created_at": "2026-12-01",
                    "html_url": "https://run/1",
                },
                {
                    "id": 2,
                    "head_sha": "abc",
                    "created_at": "2026-12-02",
                    "html_url": "https://run/2",
                },
                {"id": 3, "head_sha": "def", "html_url": "https://run/3"},
            ]

        def artifacts(self, since):
            return [
                {
                    "id": 1,
                    "name": "test-results-backend-attempt-1",
                    "workflow_run": {"id": 1, "head_sha": "abc"},
                },
                {
                    "id": 2,
                    "name": "test-results-backend-attempt-2",
                    "workflow_run": {"id": 1, "head_sha": "abc"},
                },
                {
                    "id": 3,
                    "name": "test-results-backend",
                    "expired": False,
                    "workflow_run": {"id": 2, "head_sha": "abc"},
                },
                {
                    "id": 4,
                    "name": "test-results-browser-attempt-1",
                    "workflow_run": {"id": 1, "head_sha": "abc"},
                },
                {
                    "id": 5,
                    "name": "test-results-expired",
                    "expired": True,
                    "workflow_run": {"id": 1, "head_sha": "abc"},
                },
                {
                    "id": 6,
                    "name": "test-results-deleted",
                    "workflow_run": {"id": 1, "head_sha": "abc"},
                },
                {
                    "id": 7,
                    "name": "diff-coverage",
                    "workflow_run": {"id": 1, "head_sha": "abc"},
                },
                {
                    "id": 8,
                    "name": "test-results-browser-stale",
                    "workflow_run": {"id": 1, "head_sha": "wrong"},
                },
            ]

        def artifact_zip(self, artifact_id):
            if artifact_id == 6:
                return None
            if artifact_id == 4:
                payload = {
                    "suites": [
                        {
                            "suites": [
                                {
                                    "specs": [
                                        {
                                            "file": "a.spec.ts",
                                            "title": "opens",
                                            "tests": [
                                                {"status": "flaky", "projectName": "chromium"},
                                                {"status": "unexpected", "projectName": "firefox"},
                                                {"status": "expected", "projectName": "webkit"},
                                                {"status": "skipped"},
                                                {},
                                            ],
                                        }
                                    ]
                                }
                            ]
                        }
                    ]
                }
                return _zip("results.json", json.dumps(payload).encode())
            failure = "<error />" if artifact_id == 1 else ""
            return _zip(
                "backend.xml",
                (
                    f'<testsuite><testcase classname="a" name="same">{failure}</testcase>'
                    f'<testcase name="separate">{failure}</testcase>'
                    '<testcase file="a" name="same"><skipped /></testcase></testsuite>'
                ).encode(),
            )

    monkeypatch.setattr(flaky_report, "Github", History)
    return History("sample/project")


def test_collect_compares_attempts_and_separate_runs_and_preserves_browser_flaky(history):
    collection = flaky_report.collect(history, datetime(2026, 12, 1, tzinfo=timezone.utc))

    assert collection.missing_runs == 0
    assert collection.expired_artifacts == 2
    observations = collection.observations
    same = [item for item in observations if item.test == "a › same" and item.outcome != "skipped"]
    assert [(item.run_id, item.attempt, item.outcome) for item in same] == [
        (1, 1, "failed"),
        (1, 2, "passed"),
        (2, 1, "passed"),
    ]
    [browser, backend, fallback] = rank(observations)
    assert (browser.test, browser.unstable, browser.runs, browser.failures) == (
        "a.spec.ts › opens [chromium]",
        1,
        1,
        1,
    )
    assert (backend.test, backend.unstable, backend.runs, backend.failures) == ("a › same", 1, 3, 1)
    assert (fallback.test, fallback.runs) == ("backend.xml › separate", 3)
    cross_run = [item for item in same if item.attempt == 1]
    assert rank(cross_run)[0].unstable == 1


def test_collect_includes_browser_flaky_in_a_single_successful_run():
    class SingleRun:
        request_count = 0

        def runs(self, since):
            return [
                {
                    "id": 1,
                    "head_sha": "only",
                    "html_url": "https://run/1",
                    "created_at": "2026-12-01",
                    "status": "completed",
                    "conclusion": "success",
                    "run_attempt": 1,
                }
            ]

        def artifacts(self, since):
            return [
                {
                    "id": 11,
                    "name": "test-results-browser-0-1-attempt-1",
                    "workflow_run": {"id": 1, "head_sha": "only"},
                },
                {
                    "id": 12,
                    "name": "test-results-backend-0-1-attempt-1",
                    "workflow_run": {"id": 1, "head_sha": "only"},
                },
            ]

        def artifact_zip(self, artifact_id):
            assert artifact_id == 11, "single-run non-browser artifacts stay filtered"
            payload = {
                "suites": [
                    {
                        "specs": [
                            {
                                "file": "a.spec.ts",
                                "title": "opens",
                                "tests": [{"status": "flaky", "projectName": "chromium"}],
                            }
                        ]
                    }
                ]
            }
            return _zip("results.json", json.dumps(payload).encode())

    collection = flaky_report.collect(
        SingleRun(), datetime(2026, 12, 1, tzinfo=timezone.utc)
    )

    [row] = rank(collection.observations)
    assert (row.test, row.unstable, row.runs, row.failures) == (
        "a.spec.ts › opens [chromium]",
        1,
        1,
        1,
    )
    assert collection.missing_runs == 0


def test_collect_skips_cancelled_and_skipped_runs():
    class IgnoredRuns:
        request_count = 0

        def runs(self, since):
            return [
                {"id": 1, "head_sha": "cancelled", "conclusion": "cancelled"},
                {"id": 2, "head_sha": "skipped", "conclusion": "skipped"},
            ]

        def artifacts(self, since):
            return []

    collection = flaky_report.collect(
        IgnoredRuns(), datetime(2026, 12, 1, tzinfo=timezone.utc)
    )

    assert collection.observations == []
    assert collection.missing_runs == 0


def test_render_explains_when_the_api_request_budget_is_exhausted():
    report = render([], api_requests=600, incomplete=True)

    assert "本次用了 600 次 API 调用" in report
    assert "请求数达到上限，结果不完整" in report


def test_collect_stops_before_the_request_after_the_budget(monkeypatch):
    def api(command, **kwargs):
        path = command[2]
        if "/workflows/ci.yml/runs?" in path:
            response = {
                "workflow_runs": [
                    {"id": 1, "head_sha": "same", "conclusion": "success"},
                    {"id": 2, "head_sha": "same", "conclusion": "success"},
                ]
            }
        else:
            response = {
                "artifacts": [
                    {
                        "id": 10,
                        "name": "test-results-backend",
                        "created_at": "2026-12-01T00:00:00Z",
                        "workflow_run": {"id": 1, "head_sha": "same"},
                    }
                ]
            }
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(response).encode())

    monkeypatch.setattr(subprocess, "run", api)
    collection = flaky_report.collect(
        flaky_report.Github("sample/project", request_limit=2),
        datetime(2026, 12, 1, tzinfo=timezone.utc),
    )

    assert collection.incomplete is True
    assert collection.api_requests == 2


def test_collect_counts_diagnostic_runs_without_matching_artifacts():
    class MissingArtifacts:
        request_count = 0

        def runs(self, since):
            return [
                {"id": run_id, "head_sha": "same", "conclusion": "success"}
                for run_id in (1, 2)
            ]

        def artifacts(self, since):
            return []

    collection = flaky_report.collect(
        MissingArtifacts(), datetime(2026, 12, 1, tzinfo=timezone.utc)
    )

    assert collection.missing_runs == 2


def test_collect_stops_before_artifact_listing_when_budget_is_exhausted(monkeypatch):
    def api(command, **kwargs):
        return subprocess.CompletedProcess(
            command,
            0,
            stdout=json.dumps({"workflow_runs": []}).encode(),
        )

    monkeypatch.setattr(subprocess, "run", api)
    collection = flaky_report.collect(
        flaky_report.Github("sample/project", request_limit=1),
        datetime(2026, 12, 1, tzinfo=timezone.utc),
    )

    assert collection.incomplete is True
    assert collection.api_requests == 1


def test_main_writes_report_and_appends_summary(history, tmp_path, capsys):
    output, summary = tmp_path / "report.md", tmp_path / "summary.md"
    summary.write_text("Existing summary\n")
    assert (
        flaky_report.main(
            [
                "--repo",
                "sample/project",
                "--output",
                str(output),
                "--summary",
                str(summary),
                "--previous-report",
                str(tmp_path / "missing.md"),
            ]
        )
        == 0
    )
    report = output.read_text()
    assert "0 次运行没有结果产物，2 个产物已过期" in report
    assert "| a › same | 1 | 3 | 33.3%" in report
    assert summary.read_text() == "Existing summary\n" + report
    assert capsys.readouterr().out == report


def test_main_discovers_repository_when_not_supplied(history, monkeypatch, capsys):
    def repo_view(command, **kwargs):
        assert command == [
            "gh",
            "repo",
            "view",
            "--json",
            "nameWithOwner",
            "--jq",
            ".nameWithOwner",
        ]
        return subprocess.CompletedProcess(command, 0, stdout="sample/project\n")

    monkeypatch.setattr(subprocess, "run", repo_view)
    assert flaky_report.main([]) == 0
    assert "测试不稳定周报" in capsys.readouterr().out


@pytest.mark.parametrize(
    "stderr", [b"API rate limit exceeded (HTTP 403)", b"Bad gateway (HTTP 502)"]
)
def test_main_fails_visibly_on_api_errors(monkeypatch, tmp_path, capsys, stderr):
    def failed_api(command, **kwargs):
        raise subprocess.CalledProcessError(1, command, stderr=stderr)

    monkeypatch.setattr(subprocess, "run", failed_api)
    output, summary = tmp_path / "report.md", tmp_path / "summary.md"
    assert (
        flaky_report.main(
            [
                "--repo",
                "sample/project",
                "--output",
                str(output),
                "--summary",
                str(summary),
            ]
        )
        == 1
    )
    error_output = capsys.readouterr().err
    assert error_output == stderr.decode() + "\n"
    assert "生成失败，请查看步骤日志" in output.read_text()
    assert output.read_text() == summary.read_text()


def test_main_reports_repository_lookup_failure(monkeypatch, capsys):
    def failed_lookup(command, **kwargs):
        raise subprocess.CalledProcessError(1, command, stderr="authentication required")

    monkeypatch.setattr(subprocess, "run", failed_lookup)
    assert flaky_report.main([]) == 1
    assert "authentication required" in capsys.readouterr().err


def test_github_collect_fetches_all_ci_run_and_artifact_pages(monkeypatch):
    def api(command, **kwargs):
        path = command[2]
        if "/zip" in path:
            assert command == ["gh", "api", path]
            blob = _zip("junit.xml", b'<testsuite><testcase name="works" /></testsuite>')
            return subprocess.CompletedProcess(command, 0, stdout=blob)
        assert command == ["gh", "api", path]
        if "/workflows/ci.yml/runs?" in path:
            page_num = int(path.split("page=")[1].split("&")[0])
            page_runs = (
                [
                    {
                        "id": n,
                        "head_sha": "abc" if n in {1, 2} else f"sha-{n}",
                        "html_url": f"https://run/{n}",
                    }
                    for n in range(1, 101)
                ]
                if page_num == 1
                else [{"id": 101, "head_sha": "sha-101", "html_url": "https://run/101"}]
            )
            response = {"workflow_runs": page_runs}
        else:
            page_num = int(path.split("page=")[1].split("&")[0])
            page_artifacts = (
                [
                    {
                        "id": n,
                        "name": "test-results-backend-attempt-1",
                        "created_at": "2026-12-02T00:00:00Z",
                        "workflow_run": {"id": 1, "head_sha": "abc"},
                    }
                    if n == 10
                    else {
                        "id": n,
                        "name": "irrelevant",
                        "created_at": "2026-12-02T00:00:00Z",
                    }
                    for n in range(1, 101)
                ]
                if page_num == 1
                else [
                    {
                        "id": 101,
                        "name": "test-results-backend-attempt-1",
                        "created_at": "2026-12-02T00:00:00Z",
                        "workflow_run": {"id": 2, "head_sha": "abc"},
                    }
                ]
            )
            response = {"artifacts": page_artifacts}
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(response).encode())

    monkeypatch.setattr(subprocess, "run", api)
    collection = flaky_report.collect(
        flaky_report.Github("sample/project"), datetime(2026, 12, 1, tzinfo=timezone.utc)
    )
    assert collection.missing_runs == 0
    observations = collection.observations
    assert [(item.run_id, item.test, item.outcome) for item in observations] == [
        (1, "junit.xml › works", "passed"),
        (2, "junit.xml › works", "passed"),
    ]
    assert collection.api_requests == 6


def test_github_artifacts_filters_old_items_and_stops_after_old_page(monkeypatch):
    since = datetime(2026, 12, 20, tzinfo=timezone.utc)
    requested_pages = []

    def api(command, **kwargs):
        path = command[2]
        page = int(path.split("page=")[1].split("&")[0])
        requested_pages.append(page)
        if page == 1:
            artifacts = [
                {"id": 1, "created_at": "2026-12-21T00:00:00Z"},
                *[
                    {"id": item_id, "created_at": "2026-12-19T00:00:00Z"}
                    for item_id in range(2, 101)
                ],
            ]
        elif page == 2:
            artifacts = [
                {"id": item_id, "created_at": "2026-12-19T00:00:00Z"}
                for item_id in range(101, 201)
            ]
        else:
            artifacts = []
        return subprocess.CompletedProcess(
            command, 0, stdout=json.dumps({"artifacts": artifacts}).encode()
        )

    monkeypatch.setattr(subprocess, "run", api)

    artifacts = flaky_report.Github("sample/project").artifacts(since)

    assert requested_pages == [1, 2]
    assert [artifact["id"] for artifact in artifacts] == [1]


@pytest.mark.parametrize("status", [404, 410, 403, 500])
def test_github_only_skips_missing_or_expired_downloads(monkeypatch, capsys, status):
    stderr = f"gh: download failed (HTTP {status})".encode()

    def download(command, **kwargs):
        assert command == ["gh", "api", "repos/sample/project/actions/artifacts/42/zip"]
        raise subprocess.CalledProcessError(1, command, stderr=stderr)

    monkeypatch.setattr(subprocess, "run", download)
    client = flaky_report.Github("sample/project")
    if status in (404, 410):
        assert client.artifact_zip(42) is None
    else:
        with pytest.raises(subprocess.CalledProcessError) as error:
            client.artifact_zip(42)
        assert error.value.stderr == stderr
    assert capsys.readouterr().err == ""


def test_render_round_trips_names_with_pipes_and_does_not_treat_header_as_test(tmp_path):
    previous = tmp_path / "previous.md"
    previous.write_text(render([FlakyRow("a | b", 1, 2, 1, "url")]))
    report = render([FlakyRow("a | b", 1, 2, 1, "url")], previous)
    assert "| a \\| b | 1 | 2 | 50.0%" in report
    assert "**本周新出现**：没有\n" in report
    assert "**上周有、本周没有**：没有\n" in report


def test_rank_does_not_compare_different_commits_or_pass_before_failure():
    assert (
        rank(
            [
                Observation("abc", "test", "passed", 1, 1, "2026-12-01", "url"),
                Observation("abc", "test", "failed", 2, 1, "2026-12-02", "url"),
                Observation("def", "test", "passed", 3, 1, "2026-12-03", "url"),
            ]
        )
        == []
    )


def test_cli_exits_successfully_with_an_empty_history(monkeypatch, capsys):
    def empty_runs(command, **kwargs):
        response = (
            {"artifacts": []}
            if "/actions/artifacts?" in command[2]
            else {"workflow_runs": []}
        )
        return subprocess.CompletedProcess(
            command, 0, stdout=json.dumps(response).encode()
        )

    monkeypatch.setattr(subprocess, "run", empty_runs)
    monkeypatch.setattr(sys, "argv", ["flaky_report.py", "--repo", "sample/project"])
    with pytest.raises(SystemExit) as exit_status:
        runpy.run_path(flaky_report.__file__, run_name="__main__")
    assert exit_status.value.code == 0
    report = capsys.readouterr().out
    assert "0 次运行没有结果产物，0 个产物已过期" in report
    assert "**本周新出现**：上周无可比数据" in report
