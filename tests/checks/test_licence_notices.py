"""The notices follow where a file came from, and writing them never changes what a program sees."""

import pytest

from scripts import licence_notices as notices
from scripts.checks._common import git

BASE = "upstream/v1"
CODE = "".join(f"value_{n} = compute_something({n}, limit={n})\n" for n in range(20))
CONFIG = '[[content]]\npaths = ["skill.md"]\nreason = "Read as it is."\n\n[derived]\n'
LIST = f"# Third-party notices\n\n{notices._BEGIN}\n{notices._END}\n"
NOTICE = f"# {notices.NOTICE}\n"
OWN = f"# {notices.OWN}\n"


def write(repo, files):
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")


@pytest.fixture
def forked(repo):
    """Return a function that commits upstream files, tags them, and puts our versions on top."""

    def fork(upstream, ours):
        write(repo, upstream)
        git(repo, "add", ".")
        git(repo, "commit", "-m", "Synthetic upstream")
        git(repo, "tag", BASE)
        write(repo, {notices.CONFIG: CONFIG, notices.LIST_FILE: LIST} | ours)
        return repo

    return fork


def apply(repo):
    plan = notices.make_plan(repo, BASE)
    write(repo, plan.texts)
    assert notices.make_plan(repo, BASE).texts == {}
    return plan


@pytest.mark.parametrize(
    ("name", "upstream", "ours", "expected"),
    [
        ("a.py", "x = 1\n", "x = 2\n", NOTICE + "x = 2\n"),
        # The reason goes, with the lines that continue its sentence; the comment after it stays.
        (
            "a.py",
            "# Why x.\nx = 1\n",
            "# Modified by the Gradus project, 2026: drop\n# the old mode.\n# Why x.\nx = 2\n",
            NOTICE + "# Why x.\nx = 2\n",
        ),
        # An unfinished sentence does not take the author's own comment with it.
        (
            "a.py",
            "# Why x\nx = 1\n",
            "# Modified by the Gradus project, 2026: drop it\n# Why x\nx = 2\n",
            NOTICE + "# Why x\nx = 2\n",
        ),
        (
            "a.py",
            "#!/usr/bin/env python\nx = 1\n",
            "# Modified by the Gradus project, 2026: a.\n#!/usr/bin/env python\nx = 2\n",
            "#!/usr/bin/env python\n" + NOTICE + "x = 2\n",
        ),
        (
            "a.py",
            '"""Doc."""\nx = 1\n',
            '"""Doc.\n\nModified by the Gradus project, 2026: a.\n"""\nx = 2\n',
            NOTICE + '"""Doc.\n"""\nx = 2\n',
        ),
        # A file whose only change was its notice is not a changed file.
        ("a.py", "x = 1\n", NOTICE + "x = 1\n", "x = 1\n"),
        (
            "a.ts",
            '"use client";\nrun();\n',
            '"use client";\nrun(1);\n',
            f'"use client";\n// {notices.NOTICE}\nrun(1);\n',
        ),
        (
            "a.css",
            "a { top: 0 }\n",
            "a { top: 1px }\n",
            f"/* {notices.NOTICE} */\na {{ top: 1px }}\n",
        ),
        ("a.md", "# A\n", "# B\n", f"<!-- {notices.NOTICE} -->\n# B\n"),
        (
            "Dockerfile",
            "# syntax=x\nRUN a\n",
            "# syntax=x\nRUN b\n",
            f"# syntax=x\n{NOTICE}RUN b\n",
        ),
    ],
)
def test_a_changed_upstream_file_says_so_once(forked, name, upstream, ours, expected):
    repo = forked({name: upstream}, {name: ours})
    assert apply(repo).problems == []
    assert (repo / name).read_text(encoding="utf-8") == expected


def test_unchanged_upstream_files_are_left_alone(forked):
    repo = forked({"a.py": "x = 1\n"}, {})
    assert "a.py" not in apply(repo).texts


def test_a_copy_at_another_path_is_recognised_and_recorded(forked):
    repo = forked({"old_code.py": CODE}, {"new/place.py": OWN + CODE + "extra = True\n"})
    apply(repo)
    assert (repo / "new/place.py").read_text().startswith(NOTICE + "value_0")
    assert '"new/place.py" = "old_code.py"' in (repo / notices.CONFIG).read_text()
    # Once recorded it stays derived, however little of the original is left.
    write(repo, {"new/place.py": "changed = True\n"})
    apply(repo)
    assert (repo / "new/place.py").read_text() == NOTICE + "changed = True\n"


def test_a_copy_in_the_front_end_names_its_origin(forked):
    code = CODE.replace("value", "export const value")
    repo = forked({"web/lib/a.ts": code}, {"web/lib/b.ts": code + "run();\n"})
    apply(repo)
    assert (repo / "web/lib/b.ts").read_text().split("\n")[:3] == [
        f"// {notices.NOTICE}",
        f"// {notices.APACHE}",
        "// Derived from DeepTutor: web/lib/a.ts.",
    ]


def test_an_upstream_file_moved_without_a_change_names_its_origin(forked):
    code = CODE.replace("value", "export const value")
    repo = forked({"web/lib/a.ts": code}, {"web/core/a.ts": code})
    (repo / "web/lib/a.ts").unlink()
    apply(repo)
    assert (repo / "web/core/a.ts").read_text() == (
        f"// {notices.NOTICE}\n// {notices.APACHE}\n// Derived from DeepTutor: web/lib/a.ts.\n{code}"
    )


@pytest.mark.parametrize(
    ("name", "ours", "expected"),
    [
        ("own.py", "y = 1\n", "y = 1\n"),
        ("own.py", NOTICE + "y = 1\n", "y = 1\n"),
        ("own.py", "# SPDX-License-Identifier: MIT\ny = 1\n", OWN + "y = 1\n"),
        (
            "own.py",
            '"""Doc (MIT-licensed project file)."""\ny = 1\n',
            OWN + '"""Doc."""\ny = 1\n',
        ),
        ("web/lib/own.ts", "run();\n", f"// {notices.OWN}\nrun();\n"),
        ("web/tests/own.ts", "run();\n", "run();\n"),
    ],
)
def test_our_own_files_do_not_claim_to_be_modified(forked, name, ours, expected):
    repo = forked({"a.py": "x = 1\n"}, {name: ours})
    assert apply(repo).problems == []
    assert (repo / name).read_text() == expected


def test_files_without_a_place_for_the_notice_are_listed_with_the_reason(forked):
    before = {"a.json": '{\n  "a": 1\n}\n', "skill.md": "Do this.\n"}
    after = {"a.json": '{\n  "a": 2\n}\n', "skill.md": "Do that.\n"}
    repo = forked(before, after)
    apply(repo)
    section = (repo / notices.LIST_FILE).read_text()
    assert "- `a.json`" in section
    assert "Read as it is.\n\n- `skill.md`" in section
    assert {name: (repo / name).read_text() for name in after} == after


def test_text_that_only_looks_like_a_notice_is_reported_and_not_touched(forked):
    ours = f"const a = `\n// {notices.NOTICE}\n`;\n"
    repo = forked({"a.ts": "const a = 1;\n"}, {"a.ts": ours})
    plan = notices.make_plan(repo, BASE)
    assert "a.ts" not in plan.texts
    assert len(plan.problems) == 1


def test_check_fails_until_the_notices_are_written(forked, monkeypatch, capsys):
    repo = forked({"a.py": "x = 1\n"}, {"a.py": "x = 2\n"})
    command = ["licence_notices.py", "--repo", str(repo), "--base", BASE]
    monkeypatch.setattr("sys.argv", [*command, "--check"])
    assert notices.main() == 1
    assert "a.py 的许可声明不对" in capsys.readouterr().out
    assert (repo / "a.py").read_text() == "x = 2\n"
    monkeypatch.setattr("sys.argv", command)
    assert notices.main() == 0
    monkeypatch.setattr("sys.argv", [*command, "--check"])
    assert notices.main() == 0


def test_a_missing_upstream_release_is_an_error(repo, monkeypatch, capsys):
    write(repo, {notices.CONFIG: CONFIG, notices.LIST_FILE: LIST})
    monkeypatch.setattr("sys.argv", ["licence_notices.py", "--check", "--repo", str(repo)])
    assert notices.main() == 1
    assert "找不到上游基点" in capsys.readouterr().out
