"""The weekly report lists what each tool found and keeps going when one tool cannot run."""

import os
import subprocess
import tomllib

import pytest

from scripts.checks import dead_code_report
from scripts.checks._common import git

PYLINT_OUTPUT = """\
************* Module deeptutor.a
deeptutor/a.py:1:0: R0801: Similar lines in 2 files
==deeptutor.a:[3:25]
==deeptutor.b:[10:32]
    first = 1
    second = 2
"""


def test_each_pylint_duplicate_names_every_place_that_shares_the_lines():
    assert dead_code_report.parse_pylint(PYLINT_OUTPUT) == ["deeptutor.a:3–25 和 deeptutor.b:10–32"]


def test_pylint_that_cannot_run_is_reported_rather_than_read_as_no_duplicates(monkeypatch):
    def missing(command, **kwargs):
        return subprocess.CompletedProcess(command, 1, "", "No module named pylint")

    monkeypatch.setattr(dead_code_report.subprocess, "run", missing)

    with pytest.raises(dead_code_report.Unavailable, match="No module named pylint"):
        dead_code_report.python_duplicates()


def test_the_dependency_config_declares_every_module_and_keeps_the_projects_exceptions(tmp_path):
    (tmp_path / "requirements/modules").mkdir(parents=True)
    (tmp_path / "requirements/core.txt").write_text("httpx>=0.27  # comment\n", encoding="utf-8")
    (tmp_path / "requirements/modules/a.txt").write_text(
        "-r ../core.txt\nfastapi>=0.100\n", encoding="utf-8"
    )
    (tmp_path / "pyproject.toml").write_text(
        '[tool.deeptutor.optional-dependencies]\nguard = ["fastapi-guard>=8"]\ndev = ["pytest>=9"]\n'
        'server = ["deeptutor-server=={version}"]\n'
        '[tool.deptry]\nknown_first_party = ["deeptutor"]\n'
        '[tool.deptry.per_rule_ignores]\nDEP002 = ["tzdata"]\n',
        encoding="utf-8",
    )

    config = tomllib.loads(dead_code_report.deptry_config(tmp_path))

    assert config["project"]["dependencies"] == [
        "fastapi-guard>=8",
        "fastapi>=0.100",
        "httpx>=0.27",
    ]
    assert config["tool"]["deptry"]["per_rule_ignores"] == {"DEP002": ["tzdata"]}


def test_a_section_whose_tool_fails_says_why_and_the_others_still_run():
    def missing():
        raise dead_code_report.Unavailable("没有 npm")

    def broken():
        raise RuntimeError("vulture 运行失败")

    results = dead_code_report.collect(
        (
            ("前端", "说明", missing),
            ("坏了", "说明", broken),
            ("后端", "说明", lambda: ["a", "b", "c"]),
        )
    )
    report = dead_code_report.render(results, "abc", limit=2)

    assert "- 没跑出来：没有 npm" in report
    assert "- 没跑出来：RuntimeError: vulture 运行失败" in report
    assert "- a\n- b\n- ……另有 1 处" in report


def test_the_weekly_change_lists_baseline_entries_added_since_a_week_ago(repo):
    baseline = "scripts/checks/forwarding_modules.txt"
    (repo / "scripts/checks").mkdir(parents=True)
    (repo / baseline).write_text("old.py\nother.py\n", encoding="utf-8")
    git(repo, "add", baseline)
    week_ago = {**os.environ, "GIT_COMMITTER_DATE": "2000-01-01T00:00:00"}
    subprocess.run(
        ["git", "commit", "-qm", "Synthetic old baseline"], cwd=repo, env=week_ago, check=True
    )
    (repo / baseline).write_text("old.py\nnew.py\n", encoding="utf-8")
    git(repo, "commit", "-qam", "Synthetic new baseline")

    changes = "\n".join(dead_code_report.week_changes(repo))

    assert "基线 scripts/checks/forwarding_modules.txt：现在 2 条" in changes
    assert "多 1、少 1\n  - 新增 new.py\n  - 去掉 other.py" in changes
