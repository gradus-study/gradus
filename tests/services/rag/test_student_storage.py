from __future__ import annotations

import hashlib
import json
import sqlite3
from unittest.mock import Mock

import pytest

from deeptutor.services.ocr_incremental import service as ocr_service
from deeptutor.services.ocr_incremental.deleted_materials import DeletedMaterialCleanup
from deeptutor.services.path_service import PathService
from deeptutor.services.rag import student_storage


def test_cleanup_library_directories_keeps_registered_legacy_workspace(
    tmp_path, monkeypatch
) -> None:
    account_root = tmp_path / "account"
    account = student_storage.AccountStorage("student", PathService(account_root))
    catalog = account.paths.get_runtime_state_dir() / "workspaces.sqlite3"
    catalog.parent.mkdir(parents=True)
    legacy_root = tmp_path / "legacy-folder"
    (legacy_root / ".deeptutor" / "data" / "knowledge_bases" / "old-book").mkdir(parents=True)
    with sqlite3.connect(catalog) as database:
        database.execute("CREATE TABLE workspaces (payload TEXT NOT NULL)")
        database.execute(
            "INSERT INTO workspaces VALUES (?)",
            (
                json.dumps(
                    {
                        "owner_id": "student",
                        "workspace_id": "legacy",
                        "kind": "workspace",
                        "path": str(legacy_root),
                    }
                ),
            ),
        )

    monkeypatch.setattr(student_storage, "account_storages", lambda: [account])

    assert student_storage.library_directories() == {}
    found = student_storage.cleanup_library_directories()
    assert found == ocr_service._all_library_dirs() == {
        legacy_root / ".deeptutor" / "data" / "knowledge_bases" / "old-book":
        "workspace legacy of account student"
    }


def test_ocr_cleanup_entrypoint_keeps_result_referenced_only_by_legacy_workspace(
    tmp_path, monkeypatch
) -> None:
    account = student_storage.AccountStorage("student", PathService(tmp_path / "account"))
    catalog = account.paths.get_runtime_state_dir() / "workspaces.sqlite3"
    catalog.parent.mkdir(parents=True)
    legacy_root = tmp_path / "legacy-folder"
    legacy_library = legacy_root / ".deeptutor" / "data" / "knowledge_bases" / "old-book"
    (legacy_library / "raw").mkdir(parents=True)
    content = b"synthetic OCR source"
    (legacy_library / "raw" / "renamed.pdf").write_bytes(content)
    with sqlite3.connect(catalog) as database:
        database.execute("CREATE TABLE workspaces (payload TEXT NOT NULL)")
        database.execute(
            "INSERT INTO workspaces VALUES (?)",
            (
                json.dumps(
                    {
                        "owner_id": "student",
                        "workspace_id": "legacy",
                        "kind": "workspace",
                        "path": str(legacy_root),
                    }
                ),
            ),
        )
    sha = hashlib.sha256(content).hexdigest()
    default_library = account.paths.get_knowledge_bases_root() / "default-book" / "raw"
    default_library.mkdir(parents=True)
    (default_library / "other.pdf").write_bytes(b"synthetic unrelated library source")
    other_content = b"synthetic unreferenced source"
    other_sha = hashlib.sha256(other_content).hexdigest()
    work_root = tmp_path / "work"
    book = work_root / sha[:16]
    book.mkdir(parents=True)
    (book / "meta.json").write_text(json.dumps({"sha256": sha}), encoding="utf-8")
    other_book = work_root / other_sha[:16]
    other_book.mkdir(parents=True)
    (other_book / "meta.json").write_text(json.dumps({"sha256": other_sha}), encoding="utf-8")
    queue = Mock()
    queue.list_files.return_value = []
    cleanup = DeletedMaterialCleanup(
        queue, Mock(), work_root, ocr_service._all_library_dirs, lambda: 1.0
    )
    monkeypatch.setattr(student_storage, "account_storages", lambda: [account])

    found = cleanup.find()
    assert found.unreadable is None
    assert found.results == [other_book]


def test_cleanup_workspace_storages_rejects_invalid_registered_rows(tmp_path) -> None:
    account = student_storage.AccountStorage("student", PathService(tmp_path / "account"))
    catalog = account.paths.get_runtime_state_dir() / "workspaces.sqlite3"
    catalog.parent.mkdir(parents=True)
    with sqlite3.connect(catalog) as database:
        database.execute("CREATE TABLE workspaces (payload TEXT NOT NULL)")
        database.execute(
            "INSERT INTO workspaces VALUES (?)",
            (json.dumps({"owner_id": "student", "kind": "workspace"}),),
        )

    with pytest.raises(student_storage.StorageUnreadable, match="is invalid"):
        list(student_storage.cleanup_workspace_storages(account))
