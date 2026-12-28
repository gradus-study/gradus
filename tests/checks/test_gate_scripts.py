# MIT-licensed project file (not derived from DeepTutor sources).
"""Command-line behavior tests for repository gates that can run without services."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys

import pytest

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
