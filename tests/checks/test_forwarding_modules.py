"""Files that only pass names on from elsewhere fail when a change adds them; listed old ones pass."""

import pytest

from scripts.checks import forwarding_modules as fm
from scripts.checks._common import git


def write(repo, name, text):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def failures(repo, baseline=()):
    changed = fm.changed_files(repo, fm.merge_base(repo, "origin/dev"))
    return fm.check(repo, changed, list(baseline))


@pytest.mark.parametrize(
    "source",
    [
        "from app.new import thing\n",
        '"""Moved."""\nfrom __future__ import annotations\n\nfrom app.new import a, b\n\n__all__ = ["a", "b"]\n',
        "import app.new as new\n",
    ],
)
def test_python_files_with_only_imports_forward(source):
    assert fm.python_forwards(source)


@pytest.mark.parametrize(
    "source",
    [
        "from app.new import thing\n\nVALUE = thing()\n",
        "from __future__ import annotations\n",
        '"""Only a docstring."""\n',
        "from app.new import thing\n\n\ndef helper():\n    return thing\n",
        "from app.new import thing\n\n__all__ = register(thing)\n",
    ],
)
def test_python_files_that_do_something_do_not_forward(source):
    assert not fm.python_forwards(source)


@pytest.mark.parametrize(
    "source",
    [
        'export { a, b } from "@/core/new";\n',
        '"use client";\n// moved\nexport * from "./new";\nexport type { T } from "./types"\n',
        "/* moved */\nexport * as reader from '../reader';\n",
        'export * from "./new"; // moved\n',
        'export * from "./new"; // callers use "new" now, don\'t import this\n',
        'export * from "./new";// moved\n',
        'import { a } from "./new";\nexport { a };\n',
        'import Thing, { type T } from "./new";\nexport default Thing;\nexport type { T };\n',
    ],
)
def test_typescript_files_with_only_re_exports_forward(source):
    assert fm.script_forwards(source)


@pytest.mark.parametrize(
    "source",
    [
        'export { a } from "./new";\nexport const b = 1;\n',
        'import { a } from "./new";\nexport { a };\nregister(a);\n',
        'import "./side-effect";\nexport { a } from "./new";\n',
        'import { a } from "./new";\n',
        "// nothing here\n",
        'export { a } from "./new";\nexport const url = "https://example.invalid";\n',
    ],
)
def test_typescript_files_that_do_something_do_not_forward(source):
    assert not fm.script_forwards(source)


@pytest.mark.parametrize(
    "path",
    [
        "web/lib/index.ts",
        "deeptutor/app/__init__.py",
        "web/app/(workspace)/calendar/page.tsx",
        "web/tests/helpers.ts",
        "tutor/tests/support/x.py",
        "web/types/global.d.ts",
    ],
)
def test_barrels_route_files_tests_and_declarations_are_exempt(path):
    assert fm.exempt(path)


@pytest.mark.parametrize(
    "path", ["deeptutor/app/index.py", "web/lib/old.d.tsx", "deeptutor/old.d.py"]
)
def test_only_typescript_barrels_and_declaration_files_are_exempt(path):
    assert not fm.exempt(path)


def test_a_new_forwarding_file_fails_with_what_to_do(repo):
    write(repo, "app/old.py", "from app.new import thing\n")

    messages = failures(repo)

    assert len(messages) == 1
    assert messages[0].startswith("app/old.py：") and "改调用方" in messages[0]


def test_an_existing_file_turned_into_a_forwarder_fails(repo):
    write(repo, "web/lib/old.ts", "export const x = 1;\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "Synthetic base module")
    git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")
    write(repo, "web/lib/old.ts", 'export { x } from "./new";\n')

    assert [m.split("：")[0] for m in failures(repo)] == ["web/lib/old.ts"]


def test_a_listed_forwarder_passes_until_it_is_gone_or_does_more(repo):
    write(repo, "web/lib/old.ts", 'export { x } from "./new";\n')
    assert failures(repo, ["web/lib/old.ts"]) == []

    write(repo, "web/lib/old.ts", 'export { x } from "./new";\nexport const y = 2;\n')
    assert "已经不只是转发" in failures(repo, ["web/lib/old.ts"])[0]

    (repo / "web/lib/old.ts").unlink()
    assert "已经不在了" in failures(repo, ["web/lib/old.ts"])[0]


def test_the_repository_baseline_matches_the_forwarding_files():
    assert sorted(fm.read_baseline()) == sorted(fm.all_forwarding(fm.ROOT))
