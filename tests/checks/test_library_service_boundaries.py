"""Tests for the library service's process and storage boundaries."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.checks.library_service_boundary import violations as import_violations
from scripts.checks.library_sqlite_boundary import violations as sqlite_violations

pytestmark = pytest.mark.no_account


def write(root: Path, name: str, source: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")


def test_service_cannot_import_backend(tmp_path: Path) -> None:
    write(tmp_path, "library_search_service/bad.py", "import deeptutor.learning")
    messages = import_violations(tmp_path)
    assert len(messages) == 1
    assert "lib.* HTTP" in messages[0]


def test_backend_cannot_import_service(tmp_path: Path) -> None:
    write(tmp_path, "deeptutor/bad.py", "import library_search_service.app")
    messages = import_violations(tmp_path)
    assert len(messages) == 1
    assert "lib.* HTTP" in messages[0]


def test_unapproved_script_cannot_import_service(tmp_path: Path) -> None:
    write(tmp_path, "scripts/bad.py", "from library_search_service import app")
    messages = import_violations(tmp_path)
    assert len(messages) == 1
    assert "只能导入契约" in messages[0]


def test_contract_export_and_service_tests_may_import_service(tmp_path: Path) -> None:
    write(tmp_path, "scripts/export_contracts.py", "import library_search_service.contracts")
    write(
        tmp_path, "tests/library_search_service/test_contract.py", "import library_search_service"
    )
    write(tmp_path, "tests/contracts/test_contract.py", "import library_search_service.contracts")
    assert import_violations(tmp_path) == []


def test_contract_tests_cannot_import_service_implementation(tmp_path: Path) -> None:
    write(tmp_path, "tests/contracts/test_contract.py", "import library_search_service.app")
    messages = import_violations(tmp_path)
    assert len(messages) == 1
    assert "只能导入契约" in messages[0]


def test_vector_migration_may_import_only_service_storage(tmp_path: Path) -> None:
    write(
        tmp_path,
        "scripts/migrate/import_library_vectors.py",
        "from library_search_service.storage.library import LibraryRegistry",
    )
    assert import_violations(tmp_path) == []
    write(
        tmp_path,
        "scripts/migrate/import_library_vectors.py",
        "from library_search_service.app import app",
    )
    assert len(import_violations(tmp_path)) == 1


def test_sqlite_import_in_service_logic_fails_with_storage_guidance(tmp_path: Path) -> None:
    write(tmp_path, "library_search_service/search.py", "import sqlite3")
    messages = sqlite_violations(tmp_path)
    assert len(messages) == 1
    assert "经 storage/ 存储层" in messages[0]


def test_sqlite_import_in_storage_layer_is_allowed(tmp_path: Path) -> None:
    write(tmp_path, "library_search_service/storage/database.py", "import sqlite3")
    assert sqlite_violations(tmp_path) == []


def test_repository_respects_service_boundaries() -> None:
    root = Path(__file__).resolve().parents[2]
    assert import_violations(root) == []
    assert sqlite_violations(root) == []
