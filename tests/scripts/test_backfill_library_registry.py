"""The registry backfill includes raw files that were never imported."""

import json
from pathlib import Path
import sqlite3
from uuid import UUID

import pytest

import scripts.migrate.backfill_library_registry as backfill_module
from scripts.migrate.backfill_library_registry import (
    backfill_registry,
    planned_document_ids,
    restore_registry,
)


@pytest.fixture
def library(tmp_path):
    store = tmp_path / "store"
    store.mkdir()
    with sqlite3.connect(store / "service-row-ids.sqlite3") as connection:
        connection.execute(
            "CREATE TABLE library_id_map "
            "(library_label TEXT, entity_kind TEXT, old_id TEXT, new_id TEXT)"
        )
        connection.execute(
            "INSERT INTO library_id_map VALUES ('books', 'document', 'book.pdf', 'imported')"
        )
    with sqlite3.connect(store / "books.sqlite3") as connection:
        connection.execute("CREATE TABLE library_documents (document_key TEXT)")
        connection.execute("INSERT INTO library_documents VALUES ('imported')")
    kb = tmp_path / "library"
    raw = kb / "raw"
    (raw / "folder").mkdir(parents=True)
    for name in ("book.pdf", "folder/failed.pdf", "waiting.pdf", "registered.pdf"):
        (raw / name).write_bytes(b"synthetic unparsed file")
    (raw / ".temporary").write_bytes(b"not a document")
    metadata = kb / "metadata.json"
    metadata.write_text(
        json.dumps(
            {
                "custom": "kept",
                "library_search_documents": {
                    "registered.pdf": {
                        "document_id": "already-registered",
                        "path": "registered.pdf",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    return store, metadata


def test_backfill_allocates_unimported_raw_ids_once_and_preserves_existing_ids(library):
    store, metadata = library
    before = metadata.read_bytes()
    assert planned_document_ids(store, "books", metadata) == {"book.pdf": "imported"}
    preview = backfill_registry(store, "books", metadata, dry_run=True)
    assert preview == {"documents": 1, "allocated": 2, "written": False, "dry_run": True}
    assert metadata.read_bytes() == before
    assert not metadata.with_name("metadata.json.lss05-backup").exists()

    outcome = backfill_registry(store, "books", metadata, dry_run=False)
    assert outcome == {"documents": 1, "allocated": 2, "written": True, "dry_run": False}
    saved = json.loads(metadata.read_text())
    assert saved["custom"] == "kept"
    entries = saved["library_search_documents"]
    assert set(entries) == {"book.pdf", "folder/failed.pdf", "waiting.pdf", "registered.pdf"}
    assert entries["book.pdf"] == {"document_id": "imported", "path": "book.pdf"}
    assert entries["registered.pdf"]["document_id"] == "already-registered"
    allocated = [entries[name]["document_id"] for name in ("folder/failed.pdf", "waiting.pdf")]
    assert len(set(allocated)) == 2
    assert all(UUID(value).version == 4 for value in allocated)
    migrated = metadata.read_bytes()
    assert backfill_registry(store, "books", metadata, dry_run=False) == {
        "documents": 1,
        "allocated": 0,
        "written": False,
        "dry_run": False,
    }
    assert metadata.read_bytes() == migrated
    assert planned_document_ids(store, "books", metadata) == {"book.pdf": "imported"}
    restore_registry(metadata)
    assert metadata.read_bytes() == before


def test_backfill_refuses_to_change_an_existing_imported_id(library):
    store, metadata = library
    saved = json.loads(metadata.read_text())
    saved["library_search_documents"]["book.pdf"] = {
        "document_id": "different-id",
        "path": "book.pdf",
    }
    metadata.write_text(json.dumps(saved))
    before = metadata.read_bytes()
    with pytest.raises(ValueError, match="conflicts with the service import map"):
        backfill_registry(store, "books", metadata, dry_run=False)
    assert metadata.read_bytes() == before


def _make_backfill_library(root: Path, label: str, document: str) -> tuple[Path, Path]:
    store = root / "store"
    store.mkdir(exist_ok=True)
    with sqlite3.connect(store / "service-row-ids.sqlite3") as connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS library_id_map "
            "(library_label TEXT, entity_kind TEXT, old_id TEXT, new_id TEXT)"
        )
        connection.execute(
            "INSERT INTO library_id_map VALUES (?, 'document', ?, ?)",
            (label, document, f"{label}-document"),
        )
    with sqlite3.connect(store / f"{label}.sqlite3") as connection:
        connection.execute("CREATE TABLE library_documents (document_key TEXT)")
        connection.execute("INSERT INTO library_documents VALUES (?)", (f"{label}-document",))
    metadata = root / label / "metadata.json"
    metadata.parent.mkdir()
    metadata.write_text(json.dumps({"custom": label}), encoding="utf-8")
    return store, metadata


def _run_two_library_backfill(root: Path) -> dict[str, bytes]:
    store, first = _make_backfill_library(root, "first", "first.pdf")
    _, second = _make_backfill_library(root, "second", "second.pdf")
    backfill_registry(store, "first", first, dry_run=False)
    backfill_registry(store, "second", second, dry_run=False)
    return {"first": first.read_bytes(), "second": second.read_bytes()}


def test_backfill_retry_after_second_library_write_failure_matches_clean_run(tmp_path, monkeypatch):
    interrupted = tmp_path / "interrupted"
    clean = tmp_path / "clean"
    interrupted.mkdir()
    clean.mkdir()
    store, first = _make_backfill_library(interrupted, "first", "first.pdf")
    _, second = _make_backfill_library(interrupted, "second", "second.pdf")
    calls = 0
    original_atomic_bytes = backfill_module._atomic_bytes

    def fail_before_second_metadata_write(path, value):
        nonlocal calls
        calls += 1
        if calls == 4:
            raise OSError("synthetic interruption before second library write")
        return original_atomic_bytes(path, value)

    monkeypatch.setattr(backfill_module, "_atomic_bytes", fail_before_second_metadata_write)
    backfill_registry(store, "first", first, dry_run=False)
    with pytest.raises(OSError, match="synthetic interruption"):
        backfill_registry(store, "second", second, dry_run=False)
    monkeypatch.setattr(backfill_module, "_atomic_bytes", original_atomic_bytes)

    backfill_registry(store, "second", second, dry_run=False)
    assert {
        "first": first.read_bytes(),
        "second": second.read_bytes(),
    } == _run_two_library_backfill(clean)
