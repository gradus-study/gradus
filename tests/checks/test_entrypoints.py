"""The entry list accepts only single, existing files with a kind and a real caller."""

import pytest

from scripts.checks import entrypoints
from scripts.checks.entrypoints import Entry


@pytest.fixture
def root(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "worker.py").write_text(
        "def run():\n    pass\n\n\nclass Job:\n    def start(self):\n        pass\n",
        encoding="utf-8",
    )
    (tmp_path / "pkg" / "caller.py").write_text(
        "WORKER = 'worker.py'\nJob().start()\nfrom web import slugs\nslugs.SLUGS\n",
        encoding="utf-8",
    )
    (tmp_path / "pkg" / "unrelated.py").write_text("print('hello')\n", encoding="utf-8")
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "slugs.ts").write_text("export const SLUGS = [];\n", encoding="utf-8")
    return tmp_path


def entry(**fields):
    values = {"path": "pkg/worker.py", "kind": "动态加载", "caller": "`pkg/caller.py` starts it."}
    values.update(fields)
    return Entry(**values)


def test_a_complete_entry_passes(root):
    entries = [
        entry(),
        entry(symbol="Job.start"),
        entry(path="web/slugs.ts", symbol="SLUGS", kind="运维时手动执行"),
    ]
    assert entrypoints.check(entries, root) == []


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"caller": ""}, "缺 caller"),
        ({"caller": "  "}, "缺 caller"),
        ({"path": "pkg/gone.py"}, "文件不存在"),
        ({"path": "pkg"}, "整个目录"),
        ({"path": "pkg/*.py"}, "通配符"),
        ({"kind": "其他"}, "kind 必须是"),
        ({"caller": "`pkg/old_caller.py` starts it."}, "pkg/old_caller.py 不存在"),
        ({"symbol": "missing"}, "missing 在文件里找不到"),
        ({"symbol": "Job.stop"}, "Job.stop 在文件里找不到"),
    ],
)
def test_an_entry_without_what_the_rule_asks_for_fails(root, fields, expected):
    failures = entrypoints.check([entry(**fields)], root)

    assert len(failures) == 1
    assert expected in failures[0]


@pytest.mark.parametrize(
    "fields",
    [
        {"caller": "Something somewhere starts it."},
        {"caller": "`pkg/unrelated.py` starts it."},
        {"symbol": "run", "caller": "`pkg/unrelated.py` and `pkg/caller.py` start it."},
    ],
)
def test_a_caller_that_does_not_name_a_file_using_the_entry_fails(root, fields):
    failures = entrypoints.check([entry(**fields)], root)

    assert len(failures) == 1 and "真正用到它的文件" in failures[0]


def test_a_framework_folder_or_another_repository_can_be_the_caller(root):
    entries = [
        entry(caller="The framework loads it by its place under `pkg/`."),
        entry(
            path="web/slugs.ts", kind="给其他仓库用的接口", caller="The viz repository reads it."
        ),
    ]

    assert entrypoints.check(entries, root) == []


def test_a_typescript_symbol_must_be_exported(root):
    failures = entrypoints.check([entry(path="web/slugs.ts", symbol="OTHER")], root)

    assert failures and "OTHER 在文件里找不到" in failures[0]


def test_the_same_file_twice_fails(root):
    failures = entrypoints.check([entry(), entry()], root)

    assert len(failures) == 1 and "重复" in failures[0]


def test_unknown_fields_in_the_manifest_fail(root, tmp_path):
    manifest = tmp_path / "entrypoints.toml"
    manifest.write_text(
        '[[entry]]\npath = "pkg/worker.py"\nkind = "动态加载"\n'
        'caller = "`pkg/caller.py`"\nowner = "x"\n',
        encoding="utf-8",
    )

    failures = entrypoints.check_manifest(manifest, root)

    assert len(failures) == 1 and "owner" in failures[0]


def test_the_repository_list_passes():
    assert entrypoints.main([]) == 0
