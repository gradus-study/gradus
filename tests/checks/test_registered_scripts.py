"""A new script must be registered where people look for commands, or say when it will be deleted."""

import pytest

from scripts.checks import registered_scripts as rs


def write(repo, name, text):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def failures(repo):
    return rs.check(repo, rs.changed_files(repo, rs.merge_base(repo, "origin/dev")))


def test_a_new_script_nobody_runs_fails_with_what_to_do(repo):
    write(repo, "scripts/measure.py", "print(1)\n")

    messages = failures(repo)

    assert len(messages) == 1
    assert messages[0].startswith("scripts/measure.py：") and "Delete when:" in messages[0]


@pytest.mark.parametrize(
    "header",
    [
        "# Delete when: the production migration has run and the rollback window is over.\n",
        '"""Move old rows.\n\nDelete when: every server has run it once.\n"""\n',
        "// Delete when: the new loader ships.\n",
    ],
)
def test_a_one_off_script_with_a_delete_condition_passes(repo, header):
    write(repo, "scripts/migrate/rename.py", header + "print(1)\n")

    assert failures(repo) == []


@pytest.mark.parametrize(
    "line", ["# Delete when:\n", "# Delete when:   \n", '"""Delete when: """\n']
)
def test_an_empty_delete_condition_fails(repo, line):
    write(repo, "scripts/migrate/rename.py", line + "print(1)\n")

    messages = failures(repo)

    assert len(messages) == 1 and "后面是空的" in messages[0]


@pytest.mark.parametrize(
    ("place", "text", "script"),
    [
        ("web/package.json", '{"scripts": {"x": "node ./scripts/x.mjs"}}', "web/scripts/x.mjs"),
        (".github/workflows/ci.yml", "run: python scripts/checks/x.py\n", "scripts/checks/x.py"),
        ("docs/development.md", "| x | `python scripts/x.py` |\n", "scripts/x.py"),
        ("scripts/rescan/README.md", "Run `x.py` after a scan.\n", "scripts/rescan/x.py"),
        ("tutor/README.md", "unrelated\n", None),
    ],
)
def test_a_script_named_where_commands_are_written_passes(repo, place, text, script):
    write(repo, place, text)
    path = script or "tutor/scripts/x.py"
    write(repo, path, "print(1)\n")

    assert (failures(repo) == []) is (script is not None)


def test_a_path_under_web_does_not_register_the_root_script_of_the_same_name(repo):
    write(repo, "docs/development.md", "`node web/scripts/x.py`\n")
    write(repo, "scripts/x.py", "print(1)\n")

    assert len(failures(repo)) == 1


def test_helpers_and_data_of_a_registered_script_pass_and_others_do_not(repo):
    write(repo, ".github/workflows/ci.yml", "run: python scripts/checks/tool.py\n")
    write(repo, "scripts/checks/tool.py", "from ._helper import x\nPath('table.json')\n")
    write(repo, "scripts/checks/_helper.py", "x = 1\n")
    write(repo, "scripts/checks/tool.toml", "a = 1\n")
    write(repo, "scripts/checks/table.json", "{}\n")
    write(repo, "scripts/checks/orphan.py", "print(1)\n")

    assert [m.split("：")[0] for m in failures(repo)] == ["scripts/checks/orphan.py"]


@pytest.mark.parametrize(
    ("place", "text"),
    [
        (".github/pull_request_template.md", "We used to run scripts/x.py by hand.\n"),
        (".github/workflows/ci.yml", "# We no longer run scripts/x.py\nrun: echo ok\n"),
        (".github/workflows/ci.yml", "on: push\n#! scripts/x.py\n"),
        ("docs/development.md", "`python scripts/x.py.old`\n"),
        ("docs/development.md", "`python scripts/x.py-v2`\n"),
    ],
)
def test_a_mention_that_does_not_run_the_script_does_not_register_it(repo, place, text):
    write(repo, place, text)
    write(repo, "scripts/x.py", "print(1)\n")

    assert len(failures(repo)) == 1


def test_a_script_sharing_a_name_with_a_registered_one_is_not_registered_by_it(repo):
    write(repo, ".github/workflows/ci.yml", "run: bash scripts/review_pair.sh\n")
    write(repo, "scripts/review_pair.sh", "echo 1\n")
    write(repo, "scripts/review_pair.py", "print(1)\n")

    assert [m.split("：")[0] for m in failures(repo)] == ["scripts/review_pair.py"]


@pytest.mark.parametrize(
    "owner_text",
    [
        "# x.py was replaced by this script\nprint(1)\n",
        "print(1)#x.py\n",
        "Path('x.py.old').read_text()\n",
    ],
)
def test_a_registered_script_that_only_mentions_a_neighbour_does_not_register_it(repo, owner_text):
    write(repo, ".github/workflows/ci.yml", "run: python scripts/tool.py\n")
    write(repo, "scripts/tool.py", owner_text)
    write(repo, "scripts/x.py", "print(1)\n")

    assert [m.split("：")[0] for m in failures(repo)] == ["scripts/x.py"]


def test_a_registered_script_that_imports_a_helper_after_a_comment_registers_it(repo):
    write(repo, "web/package.json", '{"scripts": {"x": "node scripts/tool.mjs"}}')
    write(repo, "web/scripts/tool.mjs", "// builds the index\nimport { x } from './helper.mjs';\n")
    write(repo, "web/scripts/helper.mjs", "export const x = 1;\n")

    assert failures(repo) == []


def test_files_outside_the_script_directories_are_not_checked(repo):
    write(repo, "deeptutor/tool.py", "print(1)\n")

    assert failures(repo) == []
