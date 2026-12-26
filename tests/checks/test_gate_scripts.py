# MIT-licensed project file (not derived from DeepTutor sources).
"""Command-line behavior tests for repository gates that can run without services."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

import pytest

from scripts import build_modules, check_module_install, install_validation

ROOT = Path(__file__).resolve().parents[2]


def run_script(name: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / name), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_architecture_cli_allows_valid_synthetic_repository(tmp_path: Path) -> None:
    package = tmp_path / "deeptutor" / "core"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")

    result = run_script("check_architecture.py", "--root", str(tmp_path))

    assert result.returncode == 0
    assert "Architecture boundaries: OK" in result.stdout


def test_architecture_cli_reports_the_file_with_a_forbidden_import(tmp_path: Path) -> None:
    package = tmp_path / "deeptutor" / "core"
    package.mkdir(parents=True)
    source = package / "bad.py"
    source.write_text("from deeptutor.api import router\n", encoding="utf-8")

    result = run_script("check_architecture.py", "--root", str(tmp_path))

    assert result.returncode == 1
    assert "deeptutor/core/bad.py:1" in result.stderr
    assert "core may contain values/protocols only" in result.stderr


def test_architecture_rejects_each_forbidden_dependency_direction(tmp_path: Path) -> None:
    cases = [
        ("core", "core.py", "from deeptutor.runtime import home\n"),
        ("app", "app.py", "from deeptutor.api import router\n"),
        ("services", "service_api.py", "from deeptutor.api import router\n"),
        ("services", "service_app.py", "from deeptutor.app import DeepTutorApp\n"),
    ]
    for source, filename, import_line in cases:
        path = tmp_path / "deeptutor" / source
        path.mkdir(parents=True, exist_ok=True)
        (path / filename).write_text(import_line, encoding="utf-8")

    result = run_script("check_architecture.py", "--root", str(tmp_path))

    assert result.returncode == 1
    assert "core may contain values/protocols only" in result.stderr
    assert "application must not depend on API adapters" in result.stderr
    assert "domain/runtime code must not depend on API adapters" in result.stderr
    assert "domain/runtime code must not depend on the application facade" in result.stderr


@pytest.mark.parametrize(
    "import_line",
    [
        "import deeptutor.services.config",
        "from deeptutor import services",
        "from ..services import config",
        "from .. import services",
        "def later():\n    import deeptutor.services",
    ],
)
def test_architecture_finds_every_way_to_write_a_forbidden_import(
    tmp_path: Path, import_line: str
) -> None:
    package = tmp_path / "deeptutor" / "core"
    package.mkdir(parents=True)
    (package / "bad.py").write_text(import_line + "\n", encoding="utf-8")

    result = run_script("check_architecture.py", "--root", str(tmp_path))

    assert result.returncode == 1
    assert "core may contain values/protocols only: deeptutor.services" in result.stderr


def test_architecture_rejects_a_layer_cycle(tmp_path: Path) -> None:
    app = tmp_path / "deeptutor" / "app"
    api = tmp_path / "deeptutor" / "api"
    app.mkdir(parents=True)
    api.mkdir(parents=True)
    (app / "entry.py").write_text("from deeptutor.api import router\n", encoding="utf-8")
    (api / "router.py").write_text("from deeptutor.app import entry\n", encoding="utf-8")

    result = run_script("check_architecture.py", "--root", str(tmp_path))

    assert result.returncode == 1
    assert "architecture layers form a dependency cycle" in result.stderr


def test_module_install_cli_rejects_a_wheelhouse_without_the_core_wheel(
    tmp_path: Path,
) -> None:
    result = run_script("check_module_install.py", "--wheelhouse", str(tmp_path))

    assert result.returncode != 0
    assert "Wheelhouse must contain exactly one core version" in result.stderr


def test_module_install_accepts_one_core_wheel(
    tmp_path: Path,
) -> None:
    wheelhouse = tmp_path / "wheels"
    wheelhouse.mkdir()
    core = wheelhouse / "deeptutor-1.2.3-py3-none-any.whl"
    core.write_bytes(b"fixture")
    assert check_module_install.find_core_wheel(wheelhouse) == core


def test_module_install_rejects_multiple_core_wheels(tmp_path: Path) -> None:
    wheelhouse = tmp_path / "wheels"
    wheelhouse.mkdir()
    (wheelhouse / "deeptutor-1.2.3-py3-none-any.whl").write_bytes(b"fixture")
    (wheelhouse / "deeptutor-1.2.4-py3-none-any.whl").write_bytes(b"fixture")
    with pytest.raises(ValueError, match="exactly one core version"):
        check_module_install.find_core_wheel(wheelhouse)


def test_module_install_rejects_changed_data_but_ignores_module_registry(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    data = home / "state.json"
    registry = home / "modules.json"
    data.write_text('{"state":"before"}', encoding="utf-8")
    registry.write_text('{"research":true}', encoding="utf-8")
    before = check_module_install.data_snapshot(home)
    assert set(before) == {Path("state.json")}
    registry.write_text('{"research":false}', encoding="utf-8")
    after_registry_change = check_module_install.data_snapshot(home)
    assert after_registry_change == before
    check_module_install.ensure_data_preserved("research", before, after_registry_change)

    data.write_text('{"state":"after"}', encoding="utf-8")
    after_data_change = check_module_install.data_snapshot(home)
    with pytest.raises(RuntimeError, match="Removing research changed application data"):
        check_module_install.ensure_data_preserved("research", before, after_data_change)


def test_build_modules_plan_reports_ownership_and_dependencies() -> None:
    result = run_script("build_modules.py", "--plan", "--module", "research")

    assert result.returncode == 0
    plan = json.loads(result.stdout)
    assert plan["distribution"] == "deeptutor-research"
    assert "deeptutor/agents/research/capability.py" in plan["files"]
    assert "deeptutor/agents/chat/capability.py" not in plan["files"]
    assert len(plan["requirements"]) == 1
    assert plan["requirements"][0].startswith("deeptutor==")


def test_build_modules_plan_keeps_own_and_module_requirements() -> None:
    manifest = json.loads(
        (ROOT / "deeptutor/modules/manifests/mastery.json").read_text(encoding="utf-8")
    )
    assert manifest["requirements"] and manifest["requires"] == ["knowledge"]

    result = run_script("build_modules.py", "--plan", "--module", "mastery")

    assert result.returncode == 0
    requirements = json.loads(result.stdout)["requirements"]
    assert requirements[: len(manifest["requirements"])] == manifest["requirements"]
    assert [item.split("==")[0] for item in requirements[len(manifest["requirements"]) :]] == [
        "deeptutor",
        "deeptutor-knowledge",
    ]


def test_build_modules_plan_rejects_an_unknown_module() -> None:
    result = run_script("build_modules.py", "--plan", "--module", "does-not-exist")

    assert result.returncode != 0
    assert "Unknown module: does-not-exist" in result.stderr


def make_wheel(path: Path, *names: str) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name in names:
            archive.writestr(name, "")
    return path


def test_two_wheels_may_not_install_the_same_file(tmp_path: Path) -> None:
    core = make_wheel(tmp_path / "core.whl", "deeptutor/a.py", "core.dist-info/RECORD")
    other = make_wheel(tmp_path / "other.whl", "deeptutor/b.py", "core.dist-info/RECORD")
    build_modules.ensure_no_overlap([core, other])

    clash = make_wheel(tmp_path / "clash.whl", "deeptutor/a.py")
    with pytest.raises(RuntimeError, match="deeptutor/a.py in core.whl and clash.whl"):
        build_modules.ensure_no_overlap([core, other, clash])


def test_export_contracts_check_accepts_a_copy_of_current_contracts(tmp_path: Path) -> None:
    target = tmp_path / "contracts"
    shutil.copytree(ROOT / "contracts", target)
    result = run_script("export_contracts.py", "--check", "--contracts-dir", str(target))

    assert result.returncode == 0, result.stderr


def test_export_contracts_check_reports_an_expired_contract_file(tmp_path: Path) -> None:
    target = tmp_path / "contracts"
    shutil.copytree(ROOT / "contracts", target)
    stale = target / "examples" / "dt.about_me.v1" / "request.basic.json"
    stale.write_text(stale.read_text(encoding="utf-8") + "\nexpired\n", encoding="utf-8")

    result = run_script("export_contracts.py", "--check", "--contracts-dir", str(target))

    assert result.returncode == 1
    assert "examples/dt.about_me.v1/request.basic.json" in result.stderr


def test_export_contracts_check_reports_a_missing_contract_file(tmp_path: Path) -> None:
    target = tmp_path / "contracts"
    shutil.copytree(ROOT / "contracts", target)
    missing = target / "examples" / "dt.about_me.v1" / "request.basic.json"
    missing.unlink()

    result = run_script("export_contracts.py", "--check", "--contracts-dir", str(target))

    assert result.returncode == 1
    assert "examples/dt.about_me.v1/request.basic.json" in result.stderr


def test_export_contracts_check_reports_a_file_no_model_produces(tmp_path: Path) -> None:
    target = tmp_path / "contracts"
    shutil.copytree(ROOT / "contracts", target)
    extra = target / "examples" / "dt.about_me.v1" / "request.removed.json"
    extra.write_text("{}\n", encoding="utf-8")

    result = run_script("export_contracts.py", "--check", "--contracts-dir", str(target))

    assert result.returncode == 1
    assert "examples/dt.about_me.v1/request.removed.json" in result.stderr


def test_export_contracts_check_reports_a_changed_schema(tmp_path: Path) -> None:
    target = tmp_path / "contracts"
    shutil.copytree(ROOT / "contracts", target)
    schema = target / "dt.about_me.v1.json"
    text = schema.read_text(encoding="utf-8")
    assert '"maxLength": 2000' in text
    schema.write_text(text.replace('"maxLength": 2000', '"maxLength": 2001'), encoding="utf-8")

    result = run_script("export_contracts.py", "--check", "--contracts-dir", str(target))

    assert result.returncode == 1
    assert "dt.about_me.v1.json" in result.stderr


def test_export_contracts_never_writes_to_another_directory(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    unrelated = target / "examples" / "mine.json"
    unrelated.parent.mkdir(parents=True)
    unrelated.write_text("{}", encoding="utf-8")

    result = run_script("export_contracts.py", "--contracts-dir", str(target))

    assert result.returncode != 0
    assert [path for path in target.rglob("*") if path.is_file()] == [unrelated]


def test_minimal_install_run_checks_the_installed_capabilities() -> None:
    result = run_script(
        "check_minimal_install.py", "--source-core", "--capability", "deep_research"
    )

    assert result.returncode != 0
    assert "Installed capability contracts missing: deep_research" in result.stderr


def test_minimal_install_rejects_an_unexpected_capability_contract() -> None:
    with pytest.raises(RuntimeError, match="unexpected capability contracts"):
        install_validation.validate_capability_contracts(
            {"chat", "deep_research"}, "chat", full=False
        )


def test_minimal_install_rejects_a_missing_capability_contract() -> None:
    with pytest.raises(RuntimeError, match="deep_research"):
        install_validation.validate_capability_contracts({"chat"}, "deep_research", full=True)
