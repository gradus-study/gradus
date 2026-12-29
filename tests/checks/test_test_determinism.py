"""Exercise the real Ruff policy through synthetic repositories and the gate's public CLI."""

from pathlib import Path
import subprocess
import sys

import pytest

from scripts.checks import test_determinism as check
from scripts.checks._common import git


def write(root, path, text):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


@pytest.fixture
def project(repo, monkeypatch):
    write(repo, "pyproject.toml", (check.ROOT / "pyproject.toml").read_text("utf-8"))
    write(repo, "contexts.yml", "contexts:\n  Tutor:\n    paths: [tutor/**]\n")
    write(repo, "tests/test_old.py", "import time\ntime.sleep(0.1)\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "Synthetic policy and legacy wait")
    git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")
    monkeypatch.setattr(check, "ROOT", repo)
    return repo


@pytest.mark.parametrize("folder", check.TEST_DIRS)
@pytest.mark.parametrize(
    "source,api",
    [
        ("import time\ntime.sleep(0.1)\n", "time.sleep"),
        ("from datetime import datetime\ndatetime.now()\n", "datetime.datetime.now"),
        ("import random\nrandom.random()\n", "random.random"),
        ("from time import sleep as wait\nwait(0.1)\n", "time.sleep"),
        ("from random import random\nrandom()\n", "random.random"),
    ],
)
def test_new_test_calls_fail_and_reasoned_exemptions_pass(project, capsys, folder, source, api):
    path = f"{folder}/test_new.py"
    write(project, path, source)
    assert check.main([]) == 1
    assert f"{path}:2：`{api}` is banned:" in capsys.readouterr().err
    write(project, path, source.rstrip() + "  # noqa: TID251 -- testing a real timeout boundary\n")
    assert check.main([]) == 0


def test_existing_direct_import_cannot_hide_a_new_call(project, capsys):
    write(project, "tests/test_direct.py", "from time import sleep\n")
    git(project, "add", ".")
    git(project, "commit", "-m", "Existing direct import")
    git(project, "update-ref", "refs/remotes/origin/dev", "HEAD")
    write(project, "tests/test_direct.py", "from time import sleep\nsleep(0.1)\n")
    assert check.main([]) == 1
    assert "tests/test_direct.py:2" in capsys.readouterr().err


def test_business_calls_and_untouched_legacy_do_not_fail(project):
    for path in (
        "deeptutor/main.py",
        "tutor/service/main.py",
        "scripts/sample.py",
        "other/tests/test_x.py",
    ):
        write(
            project,
            path,
            "import time, random\nfrom datetime import datetime\ntime.sleep(0.1)\ndatetime.now()\nrandom.random()\n",
        )
    assert check.main([]) == 0


def test_editing_a_legacy_call_fails_even_when_staged(project, capsys):
    write(project, "tests/test_old.py", "import time\ntime.sleep(0.2)\n")
    git(project, "add", ".")
    assert check.main([]) == 1
    assert "tests/test_old.py:2" in capsys.readouterr().err


@pytest.mark.parametrize("call", ["aio.sleep(0)", "aio.sleep(delay=0.0)", "yield_now(0)"])
def test_zero_delay_yields_pass_with_aliases(project, call):
    write(
        project,
        "tests/test_yield.py",
        f"import asyncio as aio\nfrom asyncio import sleep as yield_now\n{call}\n",
    )
    assert check.main([]) == 0


def test_nonzero_sleep_on_same_line_as_yield_still_fails(project, capsys):
    write(project, "tests/test_yield.py", "import asyncio\nasyncio.sleep(0); asyncio.sleep(1)\n")
    assert check.main([]) == 1
    assert "asyncio.sleep" in capsys.readouterr().err


@pytest.mark.parametrize(
    "comment", ["# noqa: TID251", "# noqa: TID251 --", "# noqa: F401, TID251, E501"]
)
def test_exemptions_without_reasons_fail(project, capsys, comment):
    write(project, "tests/test_noqa.py", f"import time\ntime.sleep(1)  {comment}\n")
    assert check.main([]) == 1
    assert "noqa 必须在同一行写明原因" in capsys.readouterr().err


def test_blanket_noqa_does_not_bypass_the_gate(project):
    write(project, "tests/test_noqa.py", "# ruff: noqa\nimport time\ntime.sleep(1)  # noqa\n")
    assert check.main([]) == 1


def test_seeded_instances_and_shadowed_names_pass(project):
    write(
        project,
        "tests/test_seed.py",
        "from random import Random\nfrom time import sleep\nrng = Random(42)\nrng.random()\ndef f(sleep):\n    sleep(1)\ntext = '# noqa: TID251'\n",
    )
    assert check.main([]) == 0


def test_policy_covers_all_listed_apis_and_not_seeded_instances(project):
    import tomllib

    policy = tomllib.loads((project / "pyproject.toml").read_text("utf-8"))["tool"]["ruff"]["lint"][
        "flake8-tidy-imports"
    ]["banned-api"]
    write(
        project,
        "tests/test_policy.py",
        "import time, asyncio, datetime, random, uuid\n" + "\n".join(f"{api}(1)" for api in policy),
    )
    actual = [f for f in check.scan(project) if f.path == "tests/test_policy.py"]
    assert len(actual) == len(policy)
    assert {f.message.split("`")[1] for f in actual} == set(policy)


def test_multiline_direct_imports_preserve_call_lines_and_unicode(project):
    write(
        project,
        "tests/test_multi.py",
        "from time import (\n    sleep as wait,\n    perf_counter,\n)\nlabel = '测试'; wait(1)\n",
    )
    actual = [f for f in check.scan(project) if f.path == "tests/test_multi.py"]
    assert [(f.line, f.message.split("`")[1]) for f in actual] == [(5, "time.sleep")]


def test_same_alias_in_separate_scopes_resolves_each_api(project):
    write(
        project,
        "tests/test_scopes.py",
        "from time import sleep as f\nf(1)\ndef nested():\n    from random import random as f\n    f()\n",
    )
    actual = [f for f in check.scan(project) if f.path == "tests/test_scopes.py"]
    assert [(f.line, f.message.split("`")[1]) for f in actual] == [
        (2, "time.sleep"),
        (5, "random.random"),
    ]


def test_unicode_before_zero_yield_preserves_column_matching(project):
    write(project, "tests/test_unicode.py", "import asyncio\nlabel = '测试'; asyncio.sleep(0)\n")
    assert check.main([]) == 0


def test_report_counts_files_by_owner_and_disappears_after_fix(project, capsys):
    write(project, "contexts.yml", "contexts:\n  Tutor:\n    paths: [tutor/tests/test_new.py]\n")
    write(project, "tutor/tests/test_new.py", "import random\nrandom.random()\nrandom.choice([])\n")
    for path in (
        "tests/agents/chat/test_chat.py",
        "tests/agents/chat/nested/test_more.py",
        "tests/api/test_routes.py",
        "tutor/tests/unit/test_unit.py",
        "tutor/tests/integration/test_flow.py",
        "deeptutor/learning/tests/unit/test_learning.py",
    ):
        write(project, path, "import time\ntime.sleep(1)\n")
    write(project, "tests/agents/chat/test_chat.py", "import time\ntime.sleep(1)\ntime.sleep(2)\n")
    assert check.main(["--report"]) == 0
    output = capsys.readouterr().out
    summary, details = output.split("## ", 1)
    assert "| 归属或目录 | 文件数 | 处数 |" in summary
    for group, files, occurrences in (
        ("Tutor", 1, 2),
        ("未映射（tests）", 1, 1),
        ("未映射（tests/agents/chat）", 2, 3),
        ("未映射（tests/api）", 1, 1),
        ("未映射（tutor/tests/unit）", 1, 1),
        ("未映射（tutor/tests/integration）", 1, 1),
        ("未映射（deeptutor/learning/tests/unit）", 1, 1),
    ):
        assert f"| {group} | {files} | {occurrences} |" in summary
        assert f"{group}：{files} 个文件，{occurrences} 处" in details
    chat_details = details.split("## 未映射（tests/agents/chat）：", 1)[1].split("## ", 1)[0]
    assert "tests/agents/chat/test_chat.py:2：" in chat_details
    assert "tests/agents/chat/test_chat.py:3：" in chat_details
    assert "tests/agents/chat/nested/test_more.py:2：" in chat_details
    assert "合计：8 个文件，10 处" in output
    write(project, "tutor/tests/test_new.py", "")
    assert check.main(["--report"]) == 0
    output = capsys.readouterr().out
    assert "Tutor" not in output
    assert "合计：7 个文件，8 处" in output


def test_missing_base_fails_closed(project, capsys):
    assert check.main(["--base-ref", "missing"]) == 2
    assert "merge-base" in capsys.readouterr().err


def test_push_uses_before_and_reports_only_lines_added_after_it(project, monkeypatch, capsys):
    write(project, "tests/test_new.py", "import time\ntime.sleep(0.1)\n")
    before = git(project, "rev-parse", "HEAD").strip()
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("GITHUB_EVENT_BEFORE", before)
    assert check.main([]) == 1
    error = capsys.readouterr().err
    assert "tests/test_new.py:2" in error
    assert "tests/test_old.py:2" not in error


@pytest.mark.parametrize("before", ["", "0" * 40, "not-in-history"])
def test_push_without_usable_before_skips_incremental_comparison(
    project, monkeypatch, capsys, before
):
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("GITHUB_EVENT_BEFORE", before)
    assert check.main([]) == 0
    assert "跳过比较" in capsys.readouterr().out


def test_invalid_test_syntax_fails_closed(project, capsys):
    write(project, "tests/test_invalid.py", "def (\n")
    assert check.main([]) == 2
    assert "无法解析测试" in capsys.readouterr().err


def test_ruff_failure_is_not_a_clean_result(project, monkeypatch, capsys):
    monkeypatch.setattr(
        check.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(a, 2, "", "invalid configuration"),
    )
    with pytest.raises(ValueError, match="Ruff 运行失败（退出码 2）：invalid configuration"):
        check.scan(project)


def test_ruff_that_cannot_start_fails_with_its_error(project, monkeypatch, tmp_path, capsys):
    # Python exits 1 when it cannot run a module, the same code as Ruff finding a problem.
    shadow = tmp_path / "shadow" / "ruff"
    shadow.mkdir(parents=True)
    (shadow / "__init__.py").write_text("", encoding="utf-8")
    (shadow / "__main__.py").write_text(
        "import sys\nsys.exit('ruff could not start')\n", encoding="utf-8"
    )
    monkeypatch.setenv("PYTHONPATH", str(shadow.parent))
    write(project, "tests/test_new.py", "import time\ntime.sleep(0.1)\n")
    assert check.main([]) == 2
    error = capsys.readouterr().err
    assert "Ruff 运行失败（退出码 1）：ruff could not start" in error


def test_raw_ruff_flags_direct_import_and_ignores_business_paths(project):
    command = [
        sys.executable,
        "-m",
        "ruff",
        "check",
        "--select",
        "TID251",
        "--output-format",
        "json",
        "--stdin-filename",
    ]
    for path, expected in [
        ("tests/test_x.py", 1),
        ("tutor/tests/test_x.py", 1),
        ("deeptutor/learning/tests/test_x.py", 1),
        ("deeptutor/main.py", 0),
    ]:
        result = subprocess.run(
            [*command, path, "-"],
            input="from time import sleep\nsleep(1)\n",
            text=True,
            capture_output=True,
            cwd=project,
        )
        assert result.returncode == expected
        if expected:
            import json

            assert [item["location"]["row"] for item in json.loads(result.stdout)] == [1]


def test_script_entrypoint_runs_report():
    result = subprocess.run(
        [sys.executable, str(Path(check.__file__)), "--help"], capture_output=True, text=True
    )
    assert result.returncode == 0
    assert "--report" in result.stdout
