"""The backend and the tutor service must not import each other."""

import pytest

pytestmark = pytest.mark.no_account

from scripts.checks.tutor_boundary import ROOT, violations


def write(root, name, source):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("deeptutor/a.py", "from plugin.tm.services import turn_model"),
        ("deeptutor/a.py", "import tutor.plugin"),
        ("deeptutor/a.py", "def f():\n    from service.tm_service import app"),
        ("scripts/a.py", "import importlib\nimportlib.import_module('tm.infra')"),
        ("tutor/plugin/a.py", "from deeptutor.learning import service"),
        ("tutor/tests/a.py", "import deeptutor"),
    ],
)
def test_import_across_the_boundary_fails(tmp_path, path, source):
    write(tmp_path, path, source)
    messages = violations(tmp_path)
    assert len(messages) == 1
    assert path in messages[0] and "contracts/" in messages[0]


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("deeptutor/plugins/a.py", "from .service import start\nfrom deeptutor.plugins import x"),
        ("deeptutor/a.py", "import pluginlib\nname = 'plugin.tm'"),
        ("tutor/plugin/a.py", "from tm.infra import registry\nimport service.tm_service"),
    ],
)
def test_own_and_unrelated_imports_pass(tmp_path, path, source):
    write(tmp_path, path, source)
    assert violations(tmp_path) == []


def test_repository_respects_the_boundary():
    assert (ROOT / "tutor/plugin").is_dir()
    assert violations(ROOT) == []
