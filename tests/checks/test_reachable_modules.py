"""Modules the running programs never import are listed, however they import each other."""

from scripts.checks.reachable_modules import unreachable


def write(root, name, text=""):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def program(root):
    write(root, "deeptutor/__init__.py")
    write(root, "deeptutor/api/__init__.py")
    write(root, "deeptutor/api/main.py", "from deeptutor.services import used\n")
    write(root, "deeptutor/services/__init__.py")
    write(root, "deeptutor/services/used.py", "from . import helper\n")
    write(root, "deeptutor/services/helper.py")
    write(root, "tutor/service/tm_service/app.py", "from tm.services import plan\n")
    write(root, "tutor/plugin/tm/services/plan.py", "from plugin.tm.services import steps\n")
    write(root, "tutor/plugin/tm/services/steps.py")


def test_two_modules_that_only_import_each_other_are_listed(tmp_path):
    program(tmp_path)
    write(tmp_path, "deeptutor/services/island_a.py", "from deeptutor.services import island_b\n")
    write(tmp_path, "deeptutor/services/island_b.py", "from deeptutor.services import island_a\n")

    assert unreachable(tmp_path, listed=[]) == [
        "deeptutor/services/island_a.py",
        "deeptutor/services/island_b.py",
    ]


def test_an_import_from_a_test_does_not_count(tmp_path):
    program(tmp_path)
    write(tmp_path, "deeptutor/services/only_tested.py")
    write(
        tmp_path,
        "deeptutor/services/tests/test_it.py",
        "from deeptutor.services import only_tested\n",
    )

    assert unreachable(tmp_path, listed=[]) == ["deeptutor/services/only_tested.py"]


def test_the_tutor_reaches_its_modules_by_either_import_path(tmp_path):
    program(tmp_path)

    assert unreachable(tmp_path, listed=[]) == []


def test_a_module_name_inside_a_sentence_is_not_an_import(tmp_path):
    program(tmp_path)
    write(
        tmp_path,
        "deeptutor/services/used.py",
        'from . import helper\nLOG = "see deeptutor.services.old for why"\n',
    )
    write(tmp_path, "deeptutor/services/old.py")

    assert unreachable(tmp_path, listed=[]) == ["deeptutor/services/old.py"]


def test_a_lazy_import_by_name_reaches_the_module(tmp_path):
    program(tmp_path)
    write(
        tmp_path,
        "deeptutor/services/__init__.py",
        'from importlib import import_module\nimport_module(f"{__name__}.lazy")\n',
    )
    write(tmp_path, "deeptutor/services/lazy.py")

    assert unreachable(tmp_path, listed=[]) == []


def test_a_module_named_in_a_manifest_or_the_entry_list_is_reached(tmp_path):
    program(tmp_path)
    write(
        tmp_path,
        "deeptutor/modules/manifests/x.json",
        '{"reference": "deeptutor.services.routed:router"}',
    )
    write(tmp_path, "deeptutor/services/routed.py", "from . import behind_route\n")
    write(tmp_path, "deeptutor/services/behind_route.py")
    write(tmp_path, "deeptutor/services/worker.py")

    assert unreachable(tmp_path, listed=["deeptutor/services/worker.py"]) == []
