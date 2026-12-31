"""Synthetic acceptance tests for registered-reference inventory generation."""

from contextlib import closing
import json
from pathlib import Path
import runpy
import sqlite3
import sys

import pytest

from deeptutor.services.session.events import SessionScope
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from scripts.migrate import library_reference_migration as migration
from scripts.migrate import library_reference_preflight as preflight
from scripts.migrate import registered_reference_inventory as inventory


@pytest.fixture
def layout(tmp_path):
    root = tmp_path / "inventory-backend"
    output = tmp_path / "inventories"
    output.mkdir()
    for account_id, account in (
        ("local-admin", root),
        ("synthetic-owner", root / "users" / "synthetic-owner"),
    ):
        for name, paths in (("first", ["folder/one.pdf", "two.pdf"]), ("second", ["three.pdf"])):
            metadata = account / "knowledge_bases" / name / "metadata.json"
            metadata.parent.mkdir(parents=True)
            metadata.write_text(
                json.dumps(
                    {
                        "library_search_label": f"stored-{account_id}-{name}",
                        "library_search_documents": {
                            path: {"document_id": f"{account_id}-{path}", "path": path}
                            for path in paths
                        },
                        "description": "SYNTHETIC BODY MUST NOT BE EXPORTED",
                    }
                ),
                encoding="utf-8",
            )
        for name, value in (("unregistered", {}), ("empty", {"library_search_documents": {}})):
            metadata = account / "knowledge_bases" / name / "metadata.json"
            metadata.parent.mkdir()
            metadata.write_text(json.dumps(value), encoding="utf-8")
        (account / "user").mkdir()
        (account / "user" / "chat_history.db").write_bytes(b"NOT A DATABASE OR INPUT")
    return root, output


def arguments(root, output, *accounts):
    args = ["--data-root", str(root), "--output-dir", str(output)]
    for account in accounts:
        args.extend(["--account-id", account])
    return args


def test_explicit_accounts_export_all_paths_without_body_or_data_writes(layout, capsys):
    root, output = layout
    before = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    assert inventory.main(arguments(root, output, "local-admin", "synthetic-owner")) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert [json.loads(line) for line in captured.out.splitlines()] == [
        {"libraries": 2, "paths": 3, "skipped_libraries": 2},
        {"libraries": 2, "paths": 3, "skipped_libraries": 2},
    ]
    assert {path: path.read_bytes() for path in root.rglob("*") if path.is_file()} == before
    assert sorted(path.name for path in output.iterdir()) == [
        "local-admin-inventory.json",
        "synthetic-owner-inventory.json",
    ]
    for account_id, account in (
        ("local-admin", root),
        ("synthetic-owner", root / "users" / "synthetic-owner"),
    ):
        target = output / f"{account_id}-inventory.json"
        assert json.loads(target.read_text()) == {
            "sources": [
                {
                    "source_id": f"{account_id}/{name}",
                    "kind": "library",
                    "library_label": f"stored-{account_id}-{name}",
                    "metadata_file": str(account / "knowledge_bases" / name / "metadata.json"),
                    "document_keys": keys,
                }
                for name, keys in (
                    ("first", ["folder/one.pdf", "two.pdf"]),
                    ("second", ["three.pdf"]),
                )
            ]
        }
        assert preflight.preflight(target) == preflight.PreflightResult(2, 3)


@pytest.mark.parametrize("account_id", ["local-admin", "synthetic-owner"])
def test_generated_inventory_is_accepted_by_real_migration_preview(layout, account_id):
    root, output = layout
    account = root if account_id == "local-admin" else root / "users" / account_id
    database = account / "user" / "chat_history.db"
    database.unlink()
    SQLiteSessionStore(db_path=database, session_scope=SessionScope(account_id, ""))
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute(
            "INSERT INTO sessions(id,title,created_at,updated_at) VALUES('session','Synthetic',1,2)"
        )
        conn.execute(
            "INSERT INTO messages(id,session_id,role,content,created_at,metadata_json) "
            "VALUES(1,'session','assistant','SYNTHETIC CONVERSATION BODY',1,?)",
            (
                json.dumps(
                    {
                        "sources": [
                            {"type": "rag", "kb_name": name, "document_key": key}
                            for name, key in (
                                ("first", "folder/one.pdf"),
                                ("second", "three.pdf"),
                            )
                        ]
                    }
                ),
            ),
        )
    before = database.read_bytes()
    assert inventory.main(arguments(root, output, account_id)) == 0
    target = output / f"{account_id}-inventory.json"
    backup = output / "unused-backup"
    result = migration.migrate(root, account_id, target, backup)
    assert result == {
        "mode": "dry-run",
        "full_migration_ready": False,
        "database_changed": False,
        "references_before": 2,
        "references_after": 2,
        "document_keys_changed": 2,
        "partner_keys_removed": 0,
        "lesson_messages_removed": 0,
        "cells_changed": 1,
    }
    assert database.read_bytes() == before
    assert not backup.exists()
    assert "SYNTHETIC" not in target.read_text()


def test_existing_output_refuses_all_accounts_without_overwriting(layout, capsys):
    root, output = layout
    target = output / "synthetic-owner-inventory.json"
    target.write_bytes(b"existing private inventory")
    assert inventory.main(arguments(root, output, "local-admin", "synthetic-owner")) == 1
    assert target.read_bytes() == b"existing private inventory"
    assert list(output.iterdir()) == [target]
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "inventory refused: unsafe or unreadable offline inputs\n"


@pytest.mark.parametrize("case", ["missing", "inside", "same", "relative", "parent", "symlink"])
def test_unsafe_output_directory_is_refused(layout, case, capsys):
    root, output = layout
    if case == "missing":
        output = output / "absent"
    elif case == "inside":
        output = root / "exports"
        output.mkdir()
    elif case == "same":
        output = root
    elif case == "relative":
        output = Path("relative-output")
    elif case == "parent":
        output = output / ".." / "inventories"
    else:
        link = output / "link"
        link.symlink_to(output, target_is_directory=True)
        output = link
    assert inventory.main(arguments(root, output, "synthetic-owner")) == 1
    assert not (output / "synthetic-owner-inventory.json").exists()
    assert "refused" in capsys.readouterr().err


@pytest.mark.parametrize(
    "accounts",
    [[], [""], [".."], ["a/b"], ["a\\b"], ["a:b"], ["absent"], ["local-admin", "local-admin"]],
)
def test_invalid_or_absent_accounts_do_not_create_outputs(layout, accounts):
    root, output = layout
    with pytest.raises(ValueError, match="account"):
        inventory.generate(root, accounts, output)
    assert list(output.iterdir()) == []


def test_account_without_libraries_gets_empty_inventory(layout, capsys):
    root, output = layout
    (root / "users" / "empty-owner").mkdir()
    assert inventory.main(arguments(root, output, "empty-owner")) == 0
    assert json.loads((output / "empty-owner-inventory.json").read_text()) == {"sources": []}
    assert json.loads(capsys.readouterr().out) == {
        "libraries": 0,
        "paths": 0,
        "skipped_libraries": 0,
    }


def test_symlinked_library_is_refused_without_reading_foreign_metadata(layout):
    root, output = layout
    libraries = root / "users" / "synthetic-owner" / "knowledge_bases"
    (libraries / "foreign").symlink_to(root / "knowledge_bases" / "first", target_is_directory=True)
    assert inventory.main(arguments(root, output, "synthetic-owner")) == 1
    assert list(output.iterdir()) == []


def test_unreadable_metadata_refuses_without_logging_paths_or_body(layout, capsys, caplog):
    root, output = layout
    metadata = root / "knowledge_bases" / "first" / "metadata.json"
    metadata.write_text("SYNTHETIC INVALID JSON BODY", encoding="utf-8")
    assert inventory.main(arguments(root, output, "local-admin")) == 1
    assert list(output.iterdir()) == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "inventory refused: unsafe or unreadable offline inputs\n"
    assert caplog.text == ""


def test_module_entrypoint_writes_an_inventory(layout, monkeypatch, capsys):
    root, output = layout
    monkeypatch.setattr(sys, "argv", ["inventory", *arguments(root, output, "local-admin")])
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(inventory.__file__, run_name="__main__")
    assert stopped.value.code == 0
    assert preflight.preflight(output / "local-admin-inventory.json").references == 3
    assert json.loads(capsys.readouterr().out)["libraries"] == 2
