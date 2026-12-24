"""The site's checks must keep covering this repository when the private ones are absent."""

import importlib.util
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


drift = _load(ROOT / "docs/site/drift.py")
Places = _load(ROOT / "docs/domain/map/places.py").Places

PLACES = {
    "app": {"shown": "app", "read": ["."]},
    "contracts": {"shown": "app/contracts", "read": ["./contracts"]},
    "ocr": {"shown": "ocr", "read": ["ocr"]},
    "viz": {"shown": "viz", "read": ["viz"]},
}


def _domain(**changes):
    relation = {
        "from": "a",
        "to": "b",
        "contracts": ["dt.search.v2", "dt.page.v1", "viz.render.v1"],
    }
    return {
        "contexts": [],
        "contracts_elsewhere": {},
        "deviations": [],
        "flows": [],
        "relations": [relation | changes],
    }


@pytest.fixture
def workspace(tmp_path):
    """Only this repository, as on the CI runner: there is no repos/ directory."""
    (tmp_path / "contracts").mkdir()
    for name in ("dt.search.v2", "dt.page.v1"):
        (tmp_path / f"contracts/{name}.json").write_text("{}", encoding="utf-8")
    (tmp_path / "code.py").write_text("handoff = False\nclass TurnPlan: ...\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True)
    return tmp_path


def _places(root, allow_missing=True):
    return Places(PLACES, root, root, allow_missing)


def _contracts(root, domain):
    places = _places(root)
    files = drift.published(places)
    return drift.contracts(domain, files, drift.unreadable(domain, places, files))


def test_absent_repository_fails_unless_allowed(workspace):
    with pytest.raises(FileNotFoundError):
        drift.published(_places(workspace, allow_missing=False))
    assert _places(workspace).missing_repos() == ["ocr", "viz"]


def test_only_interfaces_of_the_absent_repository_are_skipped(workspace):
    assert _contracts(workspace, _domain()) == []

    (workspace / "contracts/dt.page.v1.json").rename(workspace / "contracts/dt.page.v2.json")
    problems = _contracts(workspace, _domain())
    assert len(problems) == 2
    assert "接口 dt.page.v1 对不上，现在是 dt.page.v2" in problems[0]
    assert "新接口 app/contracts/dt.page.v2.json 不在图上" in problems[1]


def test_deleted_interface_of_this_repository_is_reported(workspace):
    (workspace / "contracts/dt.page.v1.json").unlink()
    assert "接口 dt.page.v1 对不上，已经删除" in _contracts(workspace, _domain())[0]


def test_stale_claims_about_this_repository_are_reported(workspace):
    places = _places(workspace)
    assert drift.still_true(_domain(still=["app/code.py", "handoff = False"]), places) == []
    assert drift.still_true(_domain(still=["viz/any.py", "x"]), places) == []
    assert drift.still_true(_domain(still=["app/code.py", "handoff = True"]), places)


def test_names_that_left_the_code_are_reported(workspace):
    pages = {"p.html": "<code>TurnPlan</code> <code>OldPlan</code>"}
    problems = drift.code_names(pages, _places(workspace))
    assert len(problems) == 1
    assert "没有 OldPlan" in problems[0]
