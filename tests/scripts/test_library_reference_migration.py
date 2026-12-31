"""Synthetic offline migration tests using the real backend session schema."""

from __future__ import annotations

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys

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


def test_turn_points_are_preserved_and_excluded_from_registered_reference_counts(stored):
    points = {
        "schema": "tm.turn_points.v1",
        "materials": [
            {
                "chunk_ids": ["a" * 32],
                "n": 1,
                "page": 2,
                "source_identity": "public_reference",
                "title": "Synthetic material",
            }
        ],
    }
    with closing(sqlite3.connect(stored["db"])) as db, db:
        value = json.loads(db.execute("SELECT metadata_json FROM messages").fetchone()[0])
        value["tm_turn_points"] = points
        db.execute("UPDATE messages SET metadata_json=?", (json.dumps(value),))
    before = snapshot(stored["root"].parent)
    preview = run(stored)
    assert preview["references_before"] == preview["references_after"] == 3
    assert snapshot(stored["root"].parent) == before
    result = run(stored, apply=True, offline=True)
    assert result["references_before"] == result["references_after"] == 3
    with closing(sqlite3.connect(stored["db"])) as db:
        value = json.loads(db.execute("SELECT metadata_json FROM messages").fetchone()[0])
    assert value["tm_turn_points"] == points
    assert value["sources"][0]["document_id"] == "authoritative-document"


@pytest.mark.parametrize("failure", [False, True])
def test_top_level_attachment_progress_events_are_preserved(stored, failure):
    event = {
        "attachment_id": "synthetic-unregistered",
        "filename": "synthetic.pdf",
        "phase": "parse",
    }
    if failure:
        event["failure"] = "Synthetic parse failure"
    change(stored, "metadata_json", event, table="turn_events")
    before = snapshot(stored["root"].parent)
    assert run(stored)["references_before"] == 2
    assert snapshot(stored["root"].parent) == before
    result = run(stored, apply=True, offline=True)
    assert result["references_before"] == result["references_after"] == 2
    with closing(sqlite3.connect(stored["db"])) as db:
        assert (
            json.loads(db.execute("SELECT metadata_json FROM turn_events").fetchone()[0]) == event
        )


def test_workspace_item_source_is_preserved_byte_for_byte_and_not_counted(stored):
    source = {
        "caption": "Synthetic generated file",
        "data_workspace_id": "synthetic-data-workspace",
        "filename": "synthetic-output.txt",
        "generated": True,
        "mime_type": "text/plain",
        "relative_path": "outputs/synthetic-output.txt",
        "sha256": "a" * 64,
        "size_bytes": 17,
        "title": "Synthetic output",
        "type": "workspace_item",
        "url": "/files/workspace-items/synthetic-workspace/synthetic-item",
        "workspace_id": "synthetic-workspace",
        "workspace_item_id": "synthetic-item",
    }
    raw = (
        '{"sources" : [ { "caption":"Synthetic generated file",'
        '"data_workspace_id":"synthetic-data-workspace",'
        '"filename":"synthetic-output.txt","generated":true,'
        '"mime_type":"text/plain","relative_path":"outputs/synthetic-output.txt",'
        '"sha256":"' + "a" * 64 + '","size_bytes":17,"title":"Synthetic output",'
        '"type":"workspace_item",'
        '"url":"/files/workspace-items/synthetic-workspace/synthetic-item",'
        '"workspace_id":"synthetic-workspace","workspace_item_id":"synthetic-item"}]}'
    )
    with closing(sqlite3.connect(stored["db"])) as db, db:
        db.execute("UPDATE turn_events SET metadata_json=?", (raw,))
    before = snapshot(stored["root"].parent)
    preview = run(stored)
    assert preview["references_before"] == preview["references_after"] == 2
    assert snapshot(stored["root"].parent) == before
    result = run(stored, apply=True, offline=True)
    assert result["references_before"] == result["references_after"] == 2
    with closing(sqlite3.connect(stored["db"])) as db:
        (persisted,) = db.execute("SELECT metadata_json FROM turn_events").fetchone()
    assert persisted == raw
    assert json.loads(persisted)["sources"] == [source]


@pytest.mark.parametrize("slot", ["message", "nested-event", "non-progress", "extra-reference"])
def test_attachment_progress_delegation_does_not_allow_other_reference_locations(stored, slot):
    event = {"attachment_id": "synthetic-file", "filename": "synthetic.pdf", "phase": "parse"}
    table = "turn_events"
    value = event
    if slot == "message":
        table = "messages"
    elif slot == "nested-event":
        value = {"nested": event}
    elif slot == "non-progress":
        value = {"attachment_id": "synthetic-file"}
    else:
        value = {**event, "document_id": "synthetic-document"}
    change(stored, "metadata_json", value, table=table)
    before = snapshot(stored["root"].parent)
    with pytest.raises(
        migration.MigrationError, match="unsupported reference or legacy field location"
    ):
        run(stored, apply=True, offline=True)
    assert snapshot(stored["root"].parent) == before
    assert not stored["backup"].exists()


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
    ],
)
def test_archives_and_unrecognized_storage_shapes_are_not_silently_skipped(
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


@pytest.mark.parametrize("identity", ["document_key", "document_id"])
def test_registered_attachment_identity_passes_through_unchanged(stored, identity):
    source = {key: value for key, value in stored["source"].items() if key != "document_key"}
    change(stored, "metadata_json", {"sources": [{**source, identity: "attachment:synthetic"}]})
    run(stored, apply=True, offline=True)
    with closing(sqlite3.connect(stored["db"])) as db:
        metadata = json.loads(db.execute("SELECT metadata_json FROM messages").fetchone()[0])
    assert metadata == {"sources": [{**source, identity: "attachment:synthetic"}]}


@pytest.mark.parametrize(
    "extra",
    [
        {"chunk_id": "old-passage"},
        {"chunkId": "old-passage"},
        {"chunk_ids": ["old-passage"]},
        {"passage_id": "old-passage"},
        {"passage_ids": ["old-passage"]},
        {"attachment": {"id": "old-file"}},
        {"attachment_id": "old-file"},
        {"document_id": "current-document", "chunk_id": "current-passage"},
    ],
)
def test_attachment_and_passage_payloads_are_unchanged_while_retired_fields_are_cleaned(
    stored, extra
):
    source = {**stored["source"], **extra}
    attachments = [{"attachment_id": "old-file", "filename": "synthetic.pdf"}]
    change(stored, "metadata_json", {"sources": [source]})
    change(stored, "events_json", [{"type": "sources", "metadata": {"sources": [source]}}])
    change(stored, "metadata_json", {"sources": [source]}, table="turn_events")
    change(stored, "attachments_json", attachments)
    result = run(stored, apply=True, offline=True)
    assert result["partner_keys_removed"] == 1
    assert result["document_keys_changed"] == 0
    with closing(sqlite3.connect(stored["db"])) as db:
        metadata, events, encoded = db.execute(
            "SELECT metadata_json,events_json,attachments_json FROM messages"
        ).fetchone()
        trace = db.execute("SELECT metadata_json FROM turn_events").fetchone()[0]
    assert json.loads(metadata)["sources"] == [source]
    assert json.loads(events)[0]["metadata"]["sources"] == [source]
    assert json.loads(trace)["sources"] == [source]
    assert json.loads(encoded) == attachments


@pytest.mark.parametrize("location", ["source", "packet", "turn", "message"])
def test_hidden_unsupported_references_are_audited_before_cleanup(stored, location):
    turn = {
        "version": 1,
        "messages": [
            {"role": "user", "content": "Synthetic retired", "_lesson_packet": True},
            {"role": "assistant", "content": "Synthetic answer"},
        ],
    }
    value = {"model_turn": turn}
    hidden = {"nested": {"chunkId": "synthetic-passage"}}
    if location == "source":
        value["sources"] = [{**stored["source"], **hidden}]
    elif location == "packet":
        turn["messages"][0].update(hidden)
    elif location == "turn":
        turn.update(hidden)
    else:
        turn["messages"][1].update(hidden)
    change(stored, "metadata_json", value)
    before = snapshot(stored["root"].parent)
    with pytest.raises(migration.MigrationError, match="unsupported reference"):
        run(stored, apply=True, offline=True)
    assert snapshot(stored["root"].parent) == before


def test_retired_packet_cannot_hide_an_interrupted_tool_protocol(stored):
    change(
        stored,
        "metadata_json",
        {
            "model_turn": {
                "version": 1,
                "messages": [
                    {
                        "role": "assistant",
                        "tool_calls": [{"id": "synthetic-call", "function": {"name": "lookup"}}],
                    },
                    {"role": "user", "content": "Retired", "_lesson_packet": True},
                    {"role": "tool", "tool_call_id": "synthetic-call", "content": "Synthetic"},
                ],
            }
        },
    )
    before = snapshot(stored["root"].parent)
    with pytest.raises(migration.MigrationError, match="original model protocol"):
        run(stored, apply=True, offline=True)
    assert snapshot(stored["root"].parent) == before


def test_original_validation_does_not_pass_retired_marker_to_strict_normalizer(stored, monkeypatch):
    normalize = migration.normalize_model_turn

    def strict(turn):
        if any("_lesson_packet" in message for message in turn["messages"]):
            return None
        return normalize(turn)

    monkeypatch.setattr(migration, "normalize_model_turn", strict)
    assert run(stored, apply=True, offline=True)["lesson_messages_removed"] == 1


@pytest.mark.parametrize("number", ["1e999", "-1e999", "NaN", "Infinity", "-Infinity"])
@pytest.mark.parametrize("location", ["database", "inventory", "metadata"])
def test_nonfinite_json_refuses_without_writing(stored, number, location):
    if location == "database":
        with closing(sqlite3.connect(stored["db"])) as conn, conn:
            conn.execute("UPDATE messages SET metadata_json=?", ('{"extra":' + number + "}",))
    else:
        path = stored[location]
        raw = path.read_text()
        path.write_text('{"extra":' + number + "," + raw[1:])
    before = snapshot(stored["root"].parent)
    with pytest.raises(migration.MigrationError):
        run(stored, apply=True, offline=True)
    assert snapshot(stored["root"].parent) == before


@pytest.mark.parametrize("number", [float("inf"), float("-inf"), float("nan")])
def test_encoder_refuses_nonfinite_values(number):
    with pytest.raises(ValueError, match="compliant"):
        migration._encode({"nested": [number]})


@pytest.mark.parametrize("bad_source", ["foreign-account", "foreign-path", "attachment-kind"])
def test_entire_inventory_is_scoped_before_any_metadata_read(stored, monkeypatch, bad_source):
    payload = json.loads(stored["inventory"].read_text())
    other = {**payload["sources"][0], "source_id": "other-owner/other", "library_label": "other"}
    other["metadata_file"] = str(stored["root"].parent / "foreign" / "metadata.json")
    if bad_source == "foreign-account":
        other["metadata_file"] = str(stored["metadata"].parent.parent / "other" / "metadata.json")
    elif bad_source == "attachment-kind":
        other["source_id"] = "synthetic-owner/other"
        other["metadata_file"] = str(stored["metadata"].parent.parent / "other" / "metadata.json")
        other["kind"] = "attachment"
    payload["sources"].append(other)
    stored["inventory"].write_text(json.dumps(payload))
    reads = []
    read_bytes = Path.read_bytes

    def guarded(path):
        if path.name == "metadata.json":
            reads.append(path)
            pytest.fail("metadata read before validating the complete inventory scope")
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", guarded)
    with pytest.raises(migration.MigrationError, match="storage"):
        run(stored)
    assert reads == []


@pytest.mark.parametrize("filename", ["before.sqlite3", "after.sqlite3", "receipt.json"])
@pytest.mark.parametrize("when", ["before-link", "after-link"])
def test_process_death_around_backup_link_resumes_and_reverses_exactly(stored, filename, when):
    original = stored["db"].read_bytes()
    code = """
import os
import sys
from pathlib import Path
from scripts.migrate import library_reference_migration as migration
link = os.link
def interrupted(source, target):
    if target.name == sys.argv[4] and sys.argv[5] == "before-link":
        os._exit(73)
    link(source, target)
    if target.name == sys.argv[4]:
        os._exit(73)
migration.os.link = interrupted
migration.migrate(Path(sys.argv[1]), "synthetic-owner", Path(sys.argv[2]),
                  Path(sys.argv[3]), apply=True, offline=True)
"""
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            code,
            str(stored["root"]),
            str(stored["inventory"]),
            str(stored["backup"]),
            filename,
            when,
        ],
        capture_output=True,
        check=False,
    )
    assert result.returncode == 73, result.stderr.decode()
    assert stored["db"].read_bytes() == original
    linked = stored["backup"] / filename
    staged = list(stored["backup"].glob(".reference-migration-*"))
    assert len(staged) == 1
    if when == "after-link":
        assert linked.stat().st_nlink == staged[0].stat().st_nlink == 2
    else:
        assert not linked.exists()
        assert staged[0].stat().st_nlink == 1
    before_preview = snapshot(stored["root"].parent)
    assert run(stored)["mode"] == "dry-run"
    assert snapshot(stored["root"].parent) == before_preview
    assert run(stored, apply=True, offline=True)["database_changed"] is True
    assert set(path.name for path in stored["backup"].iterdir()) == {
        "before.sqlite3",
        "after.sqlite3",
        "receipt.json",
    }
    assert all(path.stat().st_nlink == 1 for path in stored["backup"].iterdir())
    run(stored, reverse=True, apply=True, offline=True)
    assert stored["db"].read_bytes() == original


def test_backup_directory_creation_is_synced_before_backup_publication(stored, monkeypatch):
    fsync = migration.os.fsync
    publish = migration._publish
    synced = []
    parent = stored["backup"].parent.stat()
    parent_id = (parent.st_dev, parent.st_ino)

    def record(descriptor):
        fsync(descriptor)
        info = os.fstat(descriptor)
        if stat.S_ISDIR(info.st_mode):
            synced.append((info.st_dev, info.st_ino))

    def checked(path, *args, **kwargs):
        if path.parent == stored["backup"]:
            assert parent_id in synced
        return publish(path, *args, **kwargs)

    monkeypatch.setattr(migration.os, "fsync", record)
    monkeypatch.setattr(migration, "_publish", checked)
    assert run(stored, apply=True, offline=True)["database_changed"] is True
    db_parent = stored["db"].parent.stat()
    assert synced[-1] == (db_parent.st_dev, db_parent.st_ino)


@pytest.mark.parametrize("damage", ["outside-link", "extra-link", "unrelated", "bytes", "symlink"])
def test_unverifiable_partial_backup_is_never_reused_or_cleaned(stored, damage):
    backup = stored["backup"]
    backup.mkdir(mode=0o700)
    target = backup / "before.sqlite3"
    target.write_bytes(stored["db"].read_bytes())
    target.chmod(0o600)
    if damage == "outside-link":
        os.link(target, backup.parent / "outside-backup")
    elif damage == "extra-link":
        os.link(target, backup / ".reference-migration-one")
        os.link(target, backup / ".reference-migration-two")
    elif damage == "unrelated":
        (backup / ".reference-migration-unrelated").write_bytes(b"Synthetic unrelated file")
    elif damage == "bytes":
        target.write_bytes(b"Synthetic damaged backup")
        os.link(target, backup / ".reference-migration-one")
    else:
        alias = backup / ".reference-migration-one"
        alias.symlink_to(target)
        os.link(target, backup.parent / "outside-backup")
    before = snapshot(stored["root"].parent)
    with pytest.raises(migration.MigrationError, match="backup|symbolic"):
        run(stored, apply=True, offline=True)
    assert snapshot(stored["root"].parent) == before


@pytest.mark.parametrize("location", ["packet", "turn"])
@pytest.mark.parametrize("field", ["document_key", "attachment_id"])
def test_deleting_retired_packets_does_not_discard_unreviewed_references(stored, location, field):
    packet = {"role": "user", "content": "Retired synthetic", "_lesson_packet": True}
    turn = {
        "version": 1,
        "messages": [packet, {"role": "assistant", "content": "Synthetic answer"}],
    }
    (packet if location == "packet" else turn)["extra"] = {field: "synthetic-reference"}
    change(stored, "metadata_json", {"model_turn": turn})
    before = snapshot(stored["root"].parent)
    with pytest.raises(migration.MigrationError, match="unsupported reference"):
        run(stored, apply=True, offline=True)
    assert snapshot(stored["root"].parent) == before


def test_valid_tool_exchange_and_additional_turn_fields_are_preserved(stored):
    turn = {
        "version": 1,
        "extra": {"finite": 1.2e100},
        "messages": [
            {"role": "user", "content": "Synthetic retired", "_lesson_packet": True},
            {"role": "user", "content": "Synthetic question"},
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "synthetic-call",
                        "type": "function",
                        "function": {"name": "lookup", "arguments": "{}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "synthetic-call", "content": "Synthetic result"},
            {"role": "assistant", "content": "Synthetic answer"},
        ],
    }
    change(stored, "metadata_json", {"model_turn": turn})
    assert run(stored, apply=True, offline=True)["lesson_messages_removed"] == 1
    with closing(sqlite3.connect(stored["db"])) as conn:
        result = json.loads(conn.execute("SELECT metadata_json FROM messages").fetchone()[0])
    assert result["model_turn"] == {**turn, "messages": turn["messages"][1:]}


@pytest.mark.parametrize("number", ["1e999", "-1e999"])
def test_overflowing_json_numbers_are_rejected_directly(number):
    with pytest.raises(migration.MigrationError, match="non-finite"):
        migration._json('{"nested":[' + number + "]}")


def test_inventory_replacement_cannot_redirect_preflight_to_unscoped_metadata(stored, monkeypatch):
    payload = json.loads(stored["inventory"].read_text())
    foreign = stored["root"].parent / "foreign" / "metadata.json"
    payload["sources"][0]["metadata_file"] = str(foreign)
    payload["sources"][0]["source_id"] = "foreign-owner/foreign"
    replacement = json.dumps(payload).encode()
    read_bytes = Path.read_bytes
    manifest_reads = 0

    def changed(path):
        nonlocal manifest_reads
        if path == foreign:
            pytest.fail("changed inventory redirected preflight to foreign metadata")
        if path == stored["inventory"]:
            manifest_reads += 1
            if manifest_reads > 1:
                return replacement
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", changed)
    with pytest.raises(migration.MigrationError, match="preflight refused"):
        run(stored)
    assert not stored["backup"].exists()


def test_parent_directory_sync_failure_never_publishes_and_can_be_retried(stored, monkeypatch):
    original = stored["db"].read_bytes()
    fsync = migration.os.fsync
    parent = stored["backup"].parent.stat()

    def failed(descriptor):
        info = os.fstat(descriptor)
        if (info.st_dev, info.st_ino) == (parent.st_dev, parent.st_ino):
            raise OSError("synthetic parent fsync failure")
        fsync(descriptor)

    with monkeypatch.context() as patch:
        patch.setattr(migration.os, "fsync", failed)
        with pytest.raises(OSError, match="parent fsync"):
            run(stored, apply=True, offline=True)
    assert stored["db"].read_bytes() == original
    assert list(stored["backup"].iterdir()) == []
    assert run(stored, apply=True, offline=True)["database_changed"] is True


@pytest.mark.parametrize("apply", [False, True])
@pytest.mark.parametrize("complete", [False, True])
def test_unrelated_private_staging_file_refuses_without_cleaning_valid_staging(
    stored, apply, complete
):
    if complete:
        run(stored, apply=True, offline=True)
        expected = (stored["backup"] / "before.sqlite3").read_bytes()
    else:
        stored["backup"].mkdir(mode=0o700)
        expected = stored["db"].read_bytes()
    for name, raw in (
        (".reference-migration-valid", expected),
        (".reference-migration-unrelated", b"Synthetic unrelated private file"),
    ):
        path = stored["backup"] / name
        path.write_bytes(raw)
        path.chmod(0o600)
    before = snapshot(stored["root"].parent)
    with pytest.raises(migration.MigrationError, match="unrelated"):
        run(stored, apply=apply, offline=True)
    assert snapshot(stored["root"].parent) == before


def _legacy_snapshot(path, hidden):
    """Model the old writer retaining hidden references or dropping a retired packet."""
    with closing(sqlite3.connect(path)) as db:
        (encoded,) = db.execute("SELECT metadata_json FROM messages").fetchone()
        metadata = json.loads(encoded)
        if hidden == "source":
            metadata["sources"][0]["chunkId"] = "synthetic-legacy-passage"
        elif hidden == "turn":
            metadata["model_turn"]["extra"] = {"document_key": "folder/book.pdf"}
        else:
            for message in metadata["model_turn"]["messages"]:
                if "_lesson_packet" in message:
                    message["extra"] = {"attachment_id": "synthetic-retired-attachment"}
        db.execute("UPDATE messages SET metadata_json=?", (json.dumps(metadata),))
        db.commit()
    return path.read_bytes()


@pytest.mark.parametrize("hidden", ["source", "turn", "packet"])
@pytest.mark.parametrize("database_state", ["before", "after"])
@pytest.mark.parametrize("reverse", [False, True])
def test_legacy_receipt_cannot_authorize_snapshots_that_bypass_current_audit(
    stored, hidden, database_state, reverse
):
    run(stored, apply=True, offline=True)
    receipt_path = stored["backup"] / "receipt.json"
    receipt = json.loads(receipt_path.read_text())
    states = {}
    for state in ("before", "after"):
        path = stored["backup"] / f"{state}.sqlite3"
        raw = _legacy_snapshot(path, hidden)
        states[state] = raw
        receipt[f"{state}_sha256"] = hashlib.sha256(raw).hexdigest()
    receipt["version"] = 1
    receipt_path.write_text(json.dumps(receipt))
    stored["db"].write_bytes(states[database_state])
    before = snapshot(stored["root"].parent)

    with pytest.raises(migration.MigrationError, match="receipt version"):
        run(stored, apply=True, offline=True, reverse=reverse)
    assert snapshot(stored["root"].parent) == before


@pytest.mark.parametrize("invalid", ["hard-link", "directory", "fifo"])
def test_all_metadata_files_are_checked_before_migration_reads_any_metadata(
    stored, monkeypatch, invalid
):
    metadata = stored["metadata"].parent.parent / "other" / "metadata.json"
    metadata.parent.mkdir()
    if invalid == "hard-link":
        metadata.write_bytes(stored["metadata"].read_bytes())
        os.link(metadata, metadata.parent / "metadata-alias")
    elif invalid == "directory":
        metadata.mkdir()
    else:
        os.mkfifo(metadata, mode=0o600)
    payload = json.loads(stored["inventory"].read_text())
    payload["sources"].append(
        {
            **payload["sources"][0],
            "source_id": "synthetic-owner/other",
            "library_label": "other-synthetic-label",
            "metadata_file": str(metadata),
        }
    )
    stored["inventory"].write_text(json.dumps(payload))
    read_bytes = Path.read_bytes
    before = stored["db"].read_bytes()

    def guarded(path):
        if path.name == "metadata.json":
            pytest.fail("metadata was read before all file types and link counts were checked")
        return read_bytes(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", guarded)
        with pytest.raises(migration.MigrationError, match="preflight refused"):
            run(stored, apply=True, offline=True)
    assert stored["db"].read_bytes() == before
    assert not stored["backup"].exists()
