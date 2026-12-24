"""The check rejects new internal numbers and change notes, and nothing that was there before."""

from pathlib import Path
import subprocess
import sys

import pytest

from scripts.checks import plain_comments
from scripts.checks._common import git

SCRIPT = Path(plain_comments.__file__)


def failures(repo, exempt=()):
    base = plain_comments.merge_base(repo, "origin/dev")
    return plain_comments.check_diff(plain_comments.read_diff(repo, base), list(exempt))


def commit_base(repo, name, text):
    """Make text part of the base that the PR is compared with."""
    write(repo, name, text)
    git(repo, "add", name)
    git(repo, "commit", "-m", "Synthetic base file")
    git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")


def write(repo, name, text):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize(
    ("name", "line"),
    [
        ("a.py", "x = 1  # kept for old rows (GR-590)"),
        ("a.py", '"""GR-817: few pages go first."""'),
        ("a.md", "会话摘要归账号与会话（D-0022 第 1 条）"),
        ("a.md", "见 docs/0022-log.md（D-0022-log）"),
        ("a.ts", "// see app#607"),
        ("a.ts", "// see h3-saki/gradus-tutor#332"),
        ("a.py", "# PR #251 changed this"),
        ("a.py", "# Modified by the Gradus project, 2026: drop the old mode (GR-351)."),
        ("a.md", "<!-- v37 (2026-12-22, review): shorter -->"),
        ("a.md", "v12：改了开头"),
        ("a.md", "- **2026-12-22**：改了开头"),
        ("a.md", "### 2026-12-14 — digest releases"),
        ("a.md", "<!-- version: 38 (2026-12-22, shorter) -->"),
        ("a.md", "## Version history"),
        ("a.md", "## 修订记录"),
        ("a.py", "# v3: state now comes from the record"),
        ("a.ts", " * v2 (2026-12-22) renamed"),
        ("a.py", "    v4 (2026-12-22): in a docstring"),
    ],
)
def test_new_numbers_and_change_notes_fail(repo, name, line):
    write(repo, name, f"intro\n{line}\n")
    messages = failures(repo)
    assert len(messages) == 1
    assert messages[0].startswith(f"失败：{name}:2 ")
    assert "提交信息和 PR" in messages[0]


@pytest.mark.parametrize(
    ("name", "line"),
    [
        ("a.md", "<!-- version: 38 -->"),
        ("a.py", "# Modified by the Gradus project, 2026: drop the old mode."),
        ("a.md", "**v0.3.0**（开发中）：上传资料、阅读器重排"),
        ("a.md", "- **v0.3.0**：上传资料"),
        ("a.md", "- V1（计算等）：答案须经程序核验"),
        ("a.py", "# v1.3.0: provider defaults are full URLs."),
        ("a.md", "接口 v2 比 v1 多一个字段"),
        ("a.md", "2026-12-22 的实测：三次都在 6 秒内返回"),
        ("a.ts", "  v1: number;"),
        ("a.ts", "// 2023-01-01 was a Sunday."),
        ("a.css", "color: #123456;"),
        ("a.py", "part = 'MD-1000 AGR-12 4F3D-1234-ABCD D-20261'"),
        ("a.md", "矩阵 D-1，图 D-12，题目 page#3"),
        ("a.md", "正文写 `Refs: GR-<n>`"),
    ],
)
def test_ordinary_content_passes(repo, name, line):
    write(repo, name, line + "\n")
    assert failures(repo) == []


OLD = "def f():\n    # needed by old rows (GR-590)\n    return 1\n"


def test_moved_and_reindented_lines_pass(repo):
    commit_base(repo, "a.py", OLD)
    write(repo, "a.py", "")
    write(repo, "sub/b.py", "class C:\n" + "".join(f"    {x}\n" for x in OLD.splitlines()))
    assert failures(repo) == []


def test_a_second_copy_of_an_old_line_fails(repo):
    commit_base(repo, "a.py", OLD)
    write(repo, "a.py", OLD + OLD)
    assert len(failures(repo)) == 1


def test_editing_beside_an_old_number_passes_but_another_number_fails(repo):
    commit_base(repo, "a.md", "段落很长（GR-590），这里有错字。\n")
    write(repo, "a.md", "段落很长（GR-590），错字已改。\n")
    assert failures(repo) == []
    write(repo, "a.md", "段落很长（GR-590、GR-591），错字已改。\n")
    assert [("GR-591" in m, "GR-590" in m) for m in failures(repo)] == [(True, False)]


def test_next_version_note_fails_although_an_older_one_was_there(repo):
    commit_base(repo, "p.md", "<!-- version: 3 -->\n<!-- v3 (2026-12-21): a -->\n")
    write(repo, "p.md", "<!-- version: 4 -->\n<!-- v4 (2026-12-22): b -->\n")
    assert len(failures(repo)) == 1


def test_content_that_looks_like_a_diff_header_is_still_content(repo):
    write(repo, "a.md", "++ b/exempt.md\n@@ -1 +1 @@\nGR-590\n")
    assert failures(repo, ["exempt.md"])[0].startswith("失败：a.md:3 ")


def test_exempt_paths_are_skipped(repo):
    write(repo, "vendor/deep/a.js", "// GR-590\n")
    assert failures(repo, ["vendor/**"]) == []
    assert len(failures(repo)) == 1


def test_every_exemption_needs_a_reason(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text('[[exempt]]\npaths = ["a/**"]\n', encoding="utf-8")
    with pytest.raises(ValueError, match="reason"):
        plain_comments.load_config(config)
    assert "contracts/vendor/**" in plain_comments.load_config(plain_comments.CONFIG)


def test_standing_text_is_skipped_only_when_whole_files_are_read(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text(
        '[[exempt]]\npaths = ["a/**"]\nreason = "x"\n'
        '[[standing_text]]\npaths = ["b/**"]\nreason = "y"\n',
        encoding="utf-8",
    )
    assert plain_comments.load_config(config) == ["a/**"]
    assert plain_comments.load_config(config, whole=True) == ["a/**", "b/**"]
    config.write_text('[[standing_text]]\npaths = ["b/**"]\n', encoding="utf-8")
    with pytest.raises(ValueError, match="reason"):
        plain_comments.load_config(config)


def test_all_reads_lines_that_the_change_did_not_touch(repo):
    commit_base(repo, "old.py", OLD)
    write(repo, "new.py", "x = 1  # GR-591\n")
    command = [sys.executable, str(SCRIPT), "--repo", str(repo)]
    added = subprocess.run(command, capture_output=True, text=True)
    assert "new.py:1" in added.stdout and "old.py" not in added.stdout
    whole = subprocess.run([*command, "--all"], capture_output=True, text=True)
    assert whole.returncode == 1
    assert "new.py:1" in whole.stdout and "old.py:2" in whole.stdout
    write(repo, "old.py", "x = 1\n")
    write(repo, "new.py", "x = 1\n")
    clean = subprocess.run([*command, "--all"], capture_output=True, text=True)
    assert clean.returncode == 0 and "整个仓库" in clean.stdout, clean.stdout


def test_command_runs_alone_and_reports_through_its_exit_code(repo, tmp_path_factory, monkeypatch):
    """Copied with only its config, as another repository would use it."""
    home = tmp_path_factory.mktemp("copied")
    for source in (SCRIPT, plain_comments.CONFIG):
        (home / source.name).write_bytes(source.read_bytes())
    command = [sys.executable, str(home / SCRIPT.name), "--repo", str(repo)]
    write(repo, "a.py", "x = 1\n")
    passed = subprocess.run(command, capture_output=True, text=True)
    assert passed.returncode == 0, passed.stdout + passed.stderr
    write(repo, "a.py", "x = 1  # GR-590\n")
    failed = subprocess.run(command, capture_output=True, text=True)
    assert failed.returncode == 1 and "a.py:1" in failed.stdout
    monkeypatch.setenv("GITHUB_BASE_REF", "main")
    other_target = subprocess.run(command, capture_output=True, text=True)
    assert other_target.returncode == 1 and "origin/main" in other_target.stdout
    missing = subprocess.run([*command, "--base-ref", "none"], capture_output=True, text=True)
    assert missing.returncode == 1 and "无法完成" in missing.stdout
