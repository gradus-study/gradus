"""New backend code that nothing but tests calls fails; framework-registered code and old findings pass."""

import pytest

from scripts.checks import dead_symbols
from scripts.checks._common import git
from scripts.checks.entrypoints import Entry

PYPROJECT = """[tool.vulture]
paths = ["app"]
exclude = ["*/tests/*"]
min_confidence = 60
ignore_decorators = ["@router.*"]
"""


@pytest.fixture
def project(repo):
    """A synthetic project whose base already has one unused function."""
    write(repo, "pyproject.toml", PYPROJECT)
    write(repo, "app/__init__.py", "")
    write(repo, "app/old.py", "def old_unused():\n    return 1\n")
    write(repo, "app/main.py", "from app.used import helper\n\nprint(helper())\n")
    write(repo, "app/used.py", "def helper():\n    return 1\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "Synthetic base project")
    git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")
    return repo


def write(repo, name, text):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def new(repo, entries=()):
    findings = dead_symbols.listed(dead_symbols.parse(dead_symbols.run_vulture(repo)), entries)
    base = dead_symbols.merge_base(repo, "origin/dev")
    return dead_symbols.new_findings(repo, findings, dead_symbols.added_lines(repo, base))


def test_a_new_function_only_a_test_calls_fails(project):
    write(project, "app/feature.py", "def only_tested():\n    return 2\n")
    write(
        project,
        "app/tests/test_feature.py",
        "from app.feature import only_tested\n\nonly_tested()\n",
    )

    assert [f.what for f in new(project)] == ["unused function 'only_tested'"]


def test_a_new_function_the_product_calls_passes(project):
    write(project, "app/feature.py", "def wired():\n    return 2\n")
    write(project, "app/main.py", "from app.feature import wired\n\nprint(wired())\n")

    assert new(project) == []


def test_a_new_route_passes_because_the_framework_calls_it(project):
    write(project, "app/routes.py", "@router.get('/x')\ndef page():\n    return {}\n")

    assert new(project) == []


def test_unused_code_already_on_the_target_branch_is_not_reported_while_untouched(project):
    write(project, "app/other.py", "def other():\n    return 2\n\n\nprint(other())\n")

    assert new(project) == []


def test_editing_the_body_of_old_unused_code_reports_it(project):
    write(project, "app/old.py", "def old_unused():\n    return 2\n")

    assert [f.what for f in new(project)] == ["unused function 'old_unused'"]


def test_a_symbol_in_the_entry_list_passes_in_its_own_file_only(project):
    write(project, "app/worker.py", "def run():\n    return 2\n")
    write(project, "app/elsewhere.py", "def run():\n    return 3\n")
    entries = [Entry(path="app/worker.py", kind="k", caller="c", symbol="run")]

    assert [f.path for f in new(project, entries)] == ["app/elsewhere.py"]


def test_only_functions_classes_methods_properties_and_unreachable_code_count():
    report = "\n".join(
        [
            "a.py:1: unused function 'f' (60% confidence)",
            "a.py:2: unused variable 'v' (60% confidence)",
            "a.py:3: unused attribute 'x' (60% confidence)",
            "a.py:4: unused method 'm' (60% confidence)",
            "a.py:5: unreachable code after 'return' (100% confidence)",
            "a.py:6: unused import 'os' (90% confidence)",
        ]
    )

    assert [f.line for f in dead_symbols.parse(report)] == [1, 4, 5]


def test_the_command_fails_with_what_to_do(project, monkeypatch, capsys):
    monkeypatch.setattr(dead_symbols, "ROOT", project)
    monkeypatch.setattr(dead_symbols, "load_entries", lambda: [])
    write(project, "app/feature.py", "class Unused:\n    pass\n")

    assert dead_symbols.main(["--base-ref", "origin/dev"]) == 1
    message = capsys.readouterr().err
    assert "app/feature.py:1" in message and "entrypoints.toml" in message

    (project / "app/feature.py").unlink()
    assert dead_symbols.main(["--base-ref", "origin/dev"]) == 0
