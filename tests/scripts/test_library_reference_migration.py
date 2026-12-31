"""Synthetic offline migration tests using the real backend session schema."""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import stat

import pytest

from deeptutor.knowledge.document_registry import document_path_for_id, register_library_document
from deeptutor.services.session.events import SessionScope
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from scripts.migrate import library_reference_migration as migration


@pytest.fixture
def stored(tmp_path):
    root = tmp_path / "backend-data"
    account = root / "users" / "synthetic-owner"
    db = account / "user" / "chat_history.db"
    # An explicit scope prevents initialization of any ambient account.
    SQLiteSessionStore(db_path=db, session_scope=SessionScope("synthetic-owner", ""))
    metadata = account / "knowledge_bases" / "synthetic" / "metadata.json"
    metadata.parent.mkdir(parents=True)
    metadata.write_text(json.dumps({"library_search_label": "original-synthetic-label"}))
    register_library_document(metadata, "folder/book.pdf", document_id="authoritative-document")
    raw = metadata.parent / "raw" / "folder" / "book.pdf"
    raw.parent.mkdir(parents=True)
    raw.write_bytes(b"Synthetic original, not a real book")
    inventory = tmp_path / "inventory.json"
    inventory.write_text(
        json.dumps(
            {
                "sources": [
                    {
                        "source_id": "synthetic-owner/synthetic",
                        "kind": "library",
                        "metadata_file": str(metadata),
                        "library_label": "original-synthetic-label",
                        "document_keys": ["folder/book.pdf"],
                    }
                ],
            }
        )
    )
    source = {
        "n": 1,
        "type": "rag",
        "kb_name": "user:kb:synthetic",
        "document_key": "folder/book.pdf",
        "page": 3,
        "title": "Synthetic source",
    }
    model_turn = {
        "version": 1,
        "messages": [
            {"role": "user", "content": "Synthetic question"},
            {"role": "user", "content": "Synthetic retired packet", "_lesson_packet": True},
            {"role": "assistant", "content": "Synthetic answer"},
        ],
    }
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO sessions(id,title,created_at,updated_at,preferences_json) "
            "VALUES('synthetic-session','Synthetic session',1,2,?)",
            (json.dumps({"partner_group_references": [], "unrelated": 42}),),
        )
        conn.execute(
            "INSERT INTO messages(id,session_id,role,content,created_at,metadata_json,events_json) "
            "VALUES(1,'synthetic-session','assistant','Synthetic answer',1,?,?)",
            (
                json.dumps({"sources": [source], "model_turn": model_turn}),
                json.dumps([{"type": "sources", "metadata": {"sources": [source]}}]),
            ),
        )
        conn.execute(
            "INSERT INTO turns(id,session_id,created_at,updated_at,status) "
            "VALUES('synthetic-turn','synthetic-session',1,2,'completed')",
        )
        conn.execute(
            "INSERT INTO turn_events(turn_id,seq,type,timestamp,created_at,metadata_json) "
            "VALUES('synthetic-turn',1,'sources',1,1,?)",
            (json.dumps({"sources": [source]}),),
        )
    return {
        "root": root,
        "db": db,
        "inventory": inventory,
        "metadata": metadata,
        "backup": tmp_path / "private-backup",
        "source": source,
    }


def run(stored, **options):
    return migration.migrate(
        stored["root"],
        "synthetic-owner",
        stored["inventory"],
        stored["backup"],
        **options,
    )


def snapshot(root):
    return {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def change(stored, column, value, table="messages"):
    with closing(sqlite3.connect(stored["db"])) as conn, conn:
        conn.execute(f"UPDATE {table} SET {column}=?", (json.dumps(value),))


def test_preview_is_completely_read_only_and_counts_every_persisted_copy(stored):
    before = snapshot(stored["root"].parent)
    result = run(stored)
    assert result == {
        "full_migration_ready": False,
        "mode": "dry-run",
        "database_changed": False,
        "references_before": 3,
        "references_after": 3,
        "document_keys_changed": 3,
        "partner_keys_removed": 1,
        "lesson_messages_removed": 1,
        "cells_changed": 4,
    }
    assert snapshot(stored["root"].parent) == before
    assert not stored["backup"].exists()


def test_apply_rerun_and_exact_reverse_preserve_original_messages_and_openable_references(stored):
    original = stored["db"].read_bytes()
    mode = stat.S_IMODE(stored["db"].stat().st_mode)
    result = run(stored, apply=True, offline=True)
    assert result["database_changed"] is True
    with closing(sqlite3.connect(stored["db"])) as conn:
        prefs = json.loads(conn.execute("SELECT preferences_json FROM sessions").fetchone()[0])
        metadata, events = conn.execute(
            "SELECT metadata_json, events_json FROM messages"
        ).fetchone()
        metadata, events = json.loads(metadata), json.loads(events)
        trace = json.loads(conn.execute("SELECT metadata_json FROM turn_events").fetchone()[0])
        assert conn.execute("SELECT content FROM messages").fetchall() == [("Synthetic answer",)]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    assert prefs == {"unrelated": 42}
    assert metadata["model_turn"]["messages"] == [
        {"role": "user", "content": "Synthetic question"},
        {"role": "assistant", "content": "Synthetic answer"},
    ]
    for row in [metadata["sources"][0], events[0]["metadata"]["sources"][0], trace["sources"][0]]:
        assert row == {
            "n": 1,
            "type": "rag",
            "kb_name": "user:kb:synthetic",
            "document_id": "authoritative-document",
            "page": 3,
            "title": "Synthetic source",
        }
        relative = document_path_for_id(stored["metadata"], row["document_id"])
        assert (stored["metadata"].parent / "raw" / relative).read_bytes() == (
            b"Synthetic original, not a real book"
        )
    assert stat.S_IMODE(stored["db"].stat().st_mode) == mode
    assert stat.S_IMODE(stored["backup"].stat().st_mode) == 0o700
    for name in ("before.sqlite3", "after.sqlite3", "receipt.json"):
        assert stat.S_IMODE((stored["backup"] / name).stat().st_mode) == 0o600
    after = stored["db"].read_bytes()
    backups = snapshot(stored["backup"])
    assert run(stored, apply=True, offline=True)["already_at_target"] is True
    assert stored["db"].read_bytes() == after
    assert snapshot(stored["backup"]) == backups
    assert run(stored, reverse=True, apply=True, offline=True)["database_changed"] is True
    assert stored["db"].read_bytes() == original
    assert run(stored, reverse=True, apply=True, offline=True)["already_at_target"] is True
    assert run(stored, apply=True, offline=True)["database_changed"] is True
    assert stored["db"].read_bytes() == after


@pytest.mark.parametrize(
    "failure", ["before.sqlite3", "after.sqlite3", "receipt.json", "chat_history.db"]
)
def test_failure_before_publication_can_be_retried_without_overwriting_backups(
    stored, monkeypatch, failure
):
    before = stored["db"].read_bytes()
    original_publish = migration._publish

    def interrupted(path, *args, **kwargs):
        if path.name == failure:
            raise OSError("synthetic interrupted operation")
        return original_publish(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(migration, "_publish", interrupted)
        with pytest.raises(OSError, match="synthetic interrupted"):
            run(stored, apply=True, offline=True)
    assert stored["db"].read_bytes() == before
    assert run(stored, apply=True, offline=True)["database_changed"] is True
    assert run(stored, apply=True, offline=True)["already_at_target"] is True
    run(stored, apply=True, reverse=True, offline=True)
    assert stored["db"].read_bytes() == before


@pytest.mark.parametrize("empty", [None, "", [], {}])
def test_removes_only_explicitly_empty_partner_fields(stored, empty):
    change(stored, "preferences_json", {"partner_group_references": empty}, table="sessions")
    assert run(stored)["partner_keys_removed"] == 1


@pytest.mark.parametrize("nonempty", [False, 0, ["synthetic"], {"key": "synthetic"}, "synthetic"])
def test_nonempty_or_mistyped_partner_fields_refuse_the_entire_account(stored, nonempty):
    change(stored, "preferences_json", {"partner_group_references": nonempty}, table="sessions")
    before = snapshot(stored["root"].parent)
    with pytest.raises(migration.MigrationError, match="non-empty partner"):
        run(stored, apply=True, offline=True)
    assert snapshot(stored["root"].parent) == before


@pytest.mark.parametrize(
    "field,value",
    [
        ("chunk_id", "old-passage"),
        ("chunk_ids", ["old-passage"]),
        ("attachment", {"missing": True}),
        ("document_id", "conflicting-id"),
    ],
)
def test_unsupported_or_conflicting_references_refuse_without_partial_cleanup(stored, field, value):
    source = {**stored["source"], field: value}
    change(stored, "metadata_json", {"sources": [source]})
    before = snapshot(stored["root"].parent)
    with pytest.raises(migration.MigrationError):
        run(stored, apply=True, offline=True)
    assert snapshot(stored["root"].parent) == before


@pytest.mark.parametrize("kb", ["admin:kb:synthetic", "account:other:kb:synthetic", "missing"])
def test_foreign_and_shared_libraries_never_fall_back_to_same_named_owned_library(stored, kb):
    change(stored, "metadata_json", {"sources": [{**stored["source"], "kb_name": kb}]})
    with pytest.raises(migration.MigrationError, match="inventoried account"):
        run(stored)


def test_rejects_wrong_account_inventory_even_with_matching_library_name(stored):
    payload = json.loads(stored["inventory"].read_text())
    payload["sources"][0]["source_id"] = "other-owner/synthetic"
    stored["inventory"].write_text(json.dumps(payload))
    with pytest.raises(migration.MigrationError, match="storage"):
        run(stored)


def test_rejects_unmapped_reference_and_does_not_use_file_name_as_id(stored):
    change(
        stored, "metadata_json", {"sources": [{**stored["source"], "document_key": "missing.pdf"}]}
    )
    with pytest.raises(migration.MigrationError, match="not inventoried"):
        run(stored)


def test_requires_complete_unchanged_backup_and_refuses_later_database_edits(stored):
    with pytest.raises(migration.MigrationError, match="complete backup"):
        run(stored, reverse=True)
    run(stored, apply=True, offline=True)
    with closing(sqlite3.connect(stored["db"])) as conn, conn:
        conn.execute("UPDATE sessions SET title='Synthetic later edit'")
    edited = stored["db"].read_bytes()
    with pytest.raises(migration.MigrationError, match="database changed"):
        run(stored, apply=True, reverse=True, offline=True)
    assert stored["db"].read_bytes() == edited


def test_detects_input_changes_before_database_publication(stored, monkeypatch):
    before = stored["db"].read_bytes()
    original_publish = migration._publish

    def mutate_after_receipt(path, *args, **kwargs):
        original_publish(path, *args, **kwargs)
        if path.name == "receipt.json":
            stored["inventory"].write_text('{"sources":[]}')

    monkeypatch.setattr(migration, "_publish", mutate_after_receipt)
    with pytest.raises(migration.MigrationError, match="input changed"):
        run(stored, apply=True, offline=True)
    assert stored["db"].read_bytes() == before


@pytest.mark.parametrize(
    "column,value,table",
    [
        ("preferences_json", {"workspace_id": "archived-workspace"}, "sessions"),
        ("metadata_json", {"sources": {"rag": [], "web": []}}, "messages"),
        ("metadata_json", {"unknown": {"document_key": "folder/book.pdf"}}, "messages"),
        ("attachments_json", [{"attachment_id": "old-file"}], "messages"),
    ],
)
def test_archives_attachments_and_unrecognized_storage_shapes_are_not_silently_skipped(
    stored, column, value, table
):
    change(stored, column, value, table)
    with pytest.raises(migration.MigrationError):
        run(stored)


def test_duplicate_keys_in_persisted_json_are_rejected(stored):
    with closing(sqlite3.connect(stored["db"])) as conn, conn:
        conn.execute("UPDATE messages SET metadata_json=?", ('{"x":{"y":1,"y":2}}',))
    with pytest.raises(migration.MigrationError, match="duplicate JSON"):
        run(stored)


def test_cli_error_is_redacted_and_has_no_stdout_or_traceback(stored, capsys, monkeypatch):
    monkeypatch.setattr(Path, "is_symlink", lambda _: (_ for _ in ()).throw(OSError("SECRET-PATH")))
    assert (
        migration.main(
            [
                "--data-root",
                str(stored["root"]),
                "--account-id",
                "synthetic-owner",
                "--inventory",
                str(stored["inventory"]),
                "--backup-dir",
                str(stored["backup"]),
            ]
        )
        == 1
    )
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == "reference migration refused: unsafe or unsupported offline inputs\n"
    assert "SECRET" not in output.err and "Traceback" not in output.err
