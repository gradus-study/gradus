"""Synthetic acceptance tests for the offline conversation-reference inventory."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3

import pytest

from scripts.migrate import library_reference_inventory as inventory


def _database(path: Path, schema: str, rows: tuple[tuple, ...] = ()) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.executescript(schema)
        if rows:
            db.executemany(
                "INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?, ?)",
                rows,
            )


def _world(tmp_path: Path) -> tuple[Path, dict]:
    root = tmp_path / "synthetic-account"
    root.mkdir()
    sessions = root / "user" / "chat_history.db"
    _database(
        sessions,
        """
        CREATE TABLE sessions(id TEXT PRIMARY KEY, preferences_json TEXT);
        CREATE TABLE messages(
          id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, attachments_json TEXT,
          metadata_json TEXT, events_json TEXT, extra TEXT
        );
        CREATE TABLE turns(id TEXT, session_id TEXT);
        CREATE TABLE turn_events(id INTEGER, turn_id TEXT, metadata_json TEXT);
        INSERT INTO sessions VALUES
          ('chat-a', '{"archived":true,"sources":[{"document_key":"old-book"}]}');
        """,
    )
    with sqlite3.connect(sessions) as db:
        db.execute(
            "INSERT INTO messages VALUES (1,'chat-a','user',?,?,?,?)",
            (
                json.dumps(
                    [
                        {
                            "id": "att-1",
                            "filename": "paper.pdf",
                            "mime_type": "application/pdf",
                            "url": "/files/attachments/chat-a/att-1/paper.pdf",
                        },
                        {"type": "quote", "id": "quote-1", "extracted_text": "synthetic quote"},
                    ]
                ),
                json.dumps(
                    {
                        "sources": [
                            {
                                "type": "rag",
                                "document_id": "attachment:att-1",
                                "chunk_ids": ["attachment:att-1:0:0", "passage-new"],
                            }
                        ]
                    }
                ),
                json.dumps(
                    [
                        {
                            "type": "sources",
                            "metadata": {"sources": [{"type": "rag", "chunkId": "legacy-chunk"}]},
                        }
                    ]
                ),
                "",
            ),
        )
        db.execute(
            "INSERT INTO turn_events VALUES (1,'turn-a',?)",
            (json.dumps({"metadata": {"sources": [{"passage_id": "passage-old"}]}}),),
        )

    catalog = root / "evidence" / "attachments.sqlite"
    catalog.parent.mkdir()
    with sqlite3.connect(catalog) as db:
        db.executescript(
            """
            CREATE TABLE libraries(
              library_id TEXT, owner_id TEXT, session_id TEXT, workspace_id TEXT,
              access_list TEXT
            );
            CREATE TABLE documents(
              document_id TEXT, library_id TEXT, owner_id TEXT, session_id TEXT,
              workspace_id TEXT, filename TEXT, mime_type TEXT, size_bytes INTEGER,
              sha256 TEXT, vector_enabled INTEGER, original_path TEXT, saved_reference TEXT
            );
            INSERT INTO libraries VALUES ('library-a','synthetic-owner','chat-a','','["synthetic-owner"]');
            """
        )
        db.execute(
            "INSERT INTO documents VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "att-1",
                "library-a",
                "synthetic-owner",
                "chat-a",
                "",
                "paper.pdf",
                "application/pdf",
                12,
                "a" * 64,
                0,
                str(root / "old" / "chat-a" / "att-1_paper.pdf"),
                None,
            ),
        )

    parse = root / "parse_cache" / "chat_attachments.sqlite"
    parse.parent.mkdir()
    with sqlite3.connect(parse) as db:
        db.executescript(
            """
            CREATE TABLE attachment_chunks(
              session_id TEXT, attachment_id TEXT, page_index INTEGER, ordinal INTEGER, text TEXT
            );
            CREATE TABLE attachment_jobs(session_id TEXT, attachment_id TEXT, snapshot TEXT);
            CREATE TABLE attachment_parses(
              session_id TEXT NOT NULL, attachment_id TEXT NOT NULL, state TEXT NOT NULL,
              PRIMARY KEY(session_id, attachment_id)
            );
            CREATE TABLE attachment_copies(
              session_id TEXT, attachment_id TEXT, library_ref TEXT NOT NULL,
              PRIMARY KEY(session_id, attachment_id)
            );
            INSERT INTO attachment_chunks VALUES ('chat-a','att-1',0,0,'synthetic passage');
            INSERT INTO attachment_jobs VALUES ('chat-a','att-1','{"state":"parsed","page_count":1}');
            INSERT INTO attachment_parses VALUES ('chat-a','att-1','parsed');
            INSERT INTO attachment_copies VALUES ('chat-a','att-1','library-a');
            """
        )

    legacy_root = root / "user" / "workspace" / "chat" / "attachments"
    original = legacy_root / "chat-a" / "att-1_paper.pdf"
    original.parent.mkdir(parents=True)
    original.write_bytes(b"synthetic attachment bytes")
    archive = root / "archive" / "sessions.json"
    archive.parent.mkdir()
    archive.write_text(
        json.dumps(
            {
                "sessions": [
                    {
                        "session_id": "old-chat",
                        "messages": [
                            {
                                "attachments": [
                                    {
                                        "id": "archive-att-1",
                                        "filename": "archive-notes.pdf",
                                        "url": "/files/attachments/old-chat/archive-att-1/archive-notes.pdf",
                                        "message": "synthetic body must not be exported",
                                    }
                                ],
                                "sources": {
                                    "rag": [
                                        {
                                            "document_key": "legacy-doc",
                                            "chunk_id": "legacy-passage",
                                        }
                                    ],
                                    "web": [],
                                },
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    manifest = root / "inventory-input.json"
    value = {
        "format": "gradus-reference-inventory-input",
        "version": 1,
        "account_id": "synthetic-owner",
        "account_root": str(root),
        "session_db": str(sessions),
        "attachment_catalog": str(catalog),
        "parse_db": str(parse),
        "attachment_roots": [{"path": str(legacy_root), "workspace_id": "retired-ws"}],
        "archives": [{"path": str(archive), "workspace_id": "retired-ws"}],
    }
    manifest.write_text(json.dumps(value), encoding="utf-8")
    return manifest, value


def test_inventory_captures_reusable_references_attachments_and_archive_without_writes(tmp_path):
    manifest, value = _world(tmp_path)
    root = Path(value["account_root"])
    before = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}

    result = inventory.inventory(manifest)

    assert result["format"] == "gradus-private-library-reference-inventory"
    assert result["version"] == 1
    assert result["account_id"] == "synthetic-owner"
    assert result["read_only"] is True
    assert result["full_migration_ready"] is False
    assert {(item["kind"], item["value"]) for item in result["references"]} >= {
        ("document_key", "old-book"),
        ("document_id", "attachment:att-1"),
        ("chunk_id", "attachment:att-1:0:0"),
        ("chunkId", "legacy-chunk"),
        ("passage_id", "passage-old"),
        ("legacy_attachment_passage", "attachment:att-1:0:0"),
        ("document_key", "legacy-doc"),
        ("chunk_id", "legacy-passage"),
    }
    assert any(item.get("location") == "attachment_catalog" for item in result["attachments"])
    assert any(item.get("location") == "attachment_root" for item in result["attachments"])
    assert {
        (item["session_id"], item["attachment_id"], item.get("library_ref"))
        for item in result["attachments"]
        if item["location"] == "attachment_copies"
    } == {("chat-a", "att-1", "library-a")}
    assert {
        (item["session_id"], item["attachment_id"], item.get("parse_state"))
        for item in result["attachments"]
        if item["location"] == "attachment_parses"
    } == {("chat-a", "att-1", "parsed")}
    archive_attachment = next(
        item for item in result["attachments"] if item["location"].startswith("archive:")
    )
    assert archive_attachment["session_id"] == "old-chat"
    assert archive_attachment["url_session_id"] == "old-chat"
    assert archive_attachment["url_session_matches_archive"] is True
    assert archive_attachment["attachment_id"] == "archive-att-1"
    assert archive_attachment["filename"] == "archive-notes.pdf"
    assert "url" in archive_attachment
    assert "synthetic body must not be exported" not in json.dumps(result)
    assert result["archives"] == [
        {
            "archive_name": "sessions.json",
            "workspace_id": "retired-ws",
            "sessions": 1,
            "references": 2,
            "attachments": 1,
        }
    ]
    assert result["blockers"] == ["attachment_parse_state_is_inventoried_not_migrated"]
    assert before == {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    assert not list(root.rglob("*.partial"))


def test_inventory_cli_emits_only_versioned_private_report(tmp_path, capsys):
    manifest, _ = _world(tmp_path)

    assert inventory.main(["--manifest", str(manifest)]) == 0

    result = json.loads(capsys.readouterr().out)
    assert result["format"] == "gradus-private-library-reference-inventory"
    assert result["full_migration_ready"] is False


def test_inventory_rejects_catalog_owner_mismatch(tmp_path):
    manifest, value = _world(tmp_path)
    with sqlite3.connect(value["attachment_catalog"]) as db:
        db.execute("UPDATE documents SET owner_id='someone-else'")

    with pytest.raises(inventory.InventoryError, match="ownership is inconsistent"):
        inventory.inventory(manifest)


def test_inventory_rejects_foreign_catalog_library_even_when_document_owner_matches(tmp_path):
    manifest, value = _world(tmp_path)
    with sqlite3.connect(value["attachment_catalog"]) as db:
        db.execute("UPDATE libraries SET owner_id='someone-else'")

    with pytest.raises(inventory.InventoryError, match="ownership is inconsistent"):
        inventory.inventory(manifest)


def test_inventory_rejects_library_with_unexpected_access_list(tmp_path):
    manifest, value = _world(tmp_path)
    with sqlite3.connect(value["attachment_catalog"]) as db:
        db.execute("UPDATE libraries SET access_list='[]'")

    with pytest.raises(inventory.InventoryError, match="ownership is inconsistent"):
        inventory.inventory(manifest)


def test_inventory_rejects_catalog_original_outside_account_root(tmp_path):
    manifest, value = _world(tmp_path)
    with sqlite3.connect(value["attachment_catalog"]) as db:
        db.execute("UPDATE documents SET original_path='/synthetic-outside/file.pdf'")

    with pytest.raises(inventory.InventoryError, match="escapes account_root"):
        inventory.inventory(manifest)


def test_inventory_rejects_input_outside_explicit_account_root_before_open(tmp_path):
    manifest, value = _world(tmp_path)
    foreign = tmp_path / "foreign.db"
    foreign.write_bytes(b"not a database")
    value["session_db"] = str(foreign)
    manifest.write_text(json.dumps(value))

    with pytest.raises(inventory.InventoryError, match="inside account_root"):
        inventory.inventory(manifest)
    assert foreign.read_bytes() == b"not a database"


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_inventory_rejects_sqlite_sidecars_before_opening_any_database(
    tmp_path, monkeypatch, suffix
):
    manifest, value = _world(tmp_path)
    sidecar = Path(value["session_db"] + suffix)
    sidecar.write_bytes(b"synthetic pending writes")

    def forbidden(*_args, **_kwargs):
        pytest.fail("SQLite was opened before sidecar refusal")

    monkeypatch.setattr(inventory, "_read_database", forbidden)
    with pytest.raises(inventory.InventoryError, match="sidecars"):
        inventory.inventory(manifest)
    assert sidecar.read_bytes() == b"synthetic pending writes"


def test_inventory_rejects_hard_linked_archive_before_opening_session_database(
    tmp_path, monkeypatch
):
    manifest, value = _world(tmp_path)
    archive = Path(value["archives"][0]["path"])
    alias = archive.with_name("archive-alias.json")
    alias.hardlink_to(archive)
    value["archives"][0]["path"] = str(alias)
    manifest.write_text(json.dumps(value))

    def forbidden(*_args, **_kwargs):
        pytest.fail("session database was opened before all listed file links were checked")

    monkeypatch.setattr(inventory, "_read_database", forbidden)
    with pytest.raises(inventory.InventoryError, match="single-link"):
        inventory.inventory(manifest)


@pytest.mark.parametrize("encoded", ['{"sessions":[],"sessions":[]}', '{"sessions":[NaN]}'])
def test_inventory_rejects_duplicate_or_nonfinite_archive_json(tmp_path, encoded):
    manifest, value = _world(tmp_path)
    Path(value["archives"][0]["path"]).write_text(encoded, encoding="utf-8")

    with pytest.raises(inventory.InventoryError, match="duplicate keys|non-finite"):
        inventory.inventory(manifest)


def test_inventory_rejects_symlinked_attachment_root_child_before_reading_metadata(
    tmp_path, monkeypatch
):
    manifest, value = _world(tmp_path)
    root = Path(value["account_root"])
    outside = tmp_path / "outside"
    outside.write_bytes(b"synthetic")
    link = root / "user" / "workspace" / "chat" / "attachments" / "chat-a" / "att-2_notes.pdf"
    link.symlink_to(outside)

    def forbidden(*_args, **_kwargs):
        pytest.fail("database metadata was read before attachment file paths were validated")

    monkeypatch.setattr(inventory, "_read_database", forbidden)
    with pytest.raises(inventory.InventoryError, match="symbolic links"):
        inventory.inventory(manifest)


def test_inventory_rejects_malformed_legacy_archive_instead_of_reporting_complete(tmp_path):
    manifest, value = _world(tmp_path)
    Path(value["archives"][0]["path"]).write_text('{"sessions":[{"id":"no-session-id"}]}')

    with pytest.raises(inventory.InventoryError, match="no identity"):
        inventory.inventory(manifest)


def test_inventory_rejects_noncanonical_and_duplicate_input_paths(tmp_path):
    manifest, value = _world(tmp_path)
    value["attachment_roots"].append(value["attachment_roots"][0])
    manifest.write_text(json.dumps(value))

    with pytest.raises(inventory.InventoryError, match="paths must be unique"):
        inventory.inventory(manifest)


def test_inventory_rejects_unknown_session_schema_without_traceback(tmp_path):
    manifest, value = _world(tmp_path)
    path = Path(value["session_db"])
    with sqlite3.connect(path) as db:
        db.execute("DROP TABLE messages")
        db.execute("CREATE TABLE messages(id INTEGER)")

    with pytest.raises(inventory.InventoryError, match="schema is unsupported"):
        inventory.inventory(manifest)


def test_inventory_rejects_invalid_reference_shape(tmp_path):
    manifest, value = _world(tmp_path)
    path = Path(value["session_db"])
    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE messages SET metadata_json=? WHERE id=1",
            (json.dumps({"sources": [{"document_id": 123}]}),),
        )

    with pytest.raises(inventory.InventoryError, match="identity fields"):
        inventory.inventory(manifest)


def test_inventory_rejects_unrecognized_legacy_original_filename(tmp_path):
    manifest, value = _world(tmp_path)
    root = Path(value["attachment_roots"][0]["path"])
    (root / "chat-a" / "unclassified-file").write_bytes(b"synthetic")

    with pytest.raises(inventory.InventoryError, match="filename is unsupported"):
        inventory.inventory(manifest)


def test_inventory_rejects_root_child_directory_that_is_not_a_session(tmp_path):
    manifest, value = _world(tmp_path)
    root = Path(value["attachment_roots"][0]["path"])
    (root / "not-a-session-file").write_bytes(b"synthetic")

    with pytest.raises(inventory.InventoryError, match="unsupported entry"):
        inventory.inventory(manifest)


def test_inventory_rejects_non_object_manifest(tmp_path):
    manifest, _ = _world(tmp_path)
    manifest.write_text("[]", encoding="utf-8")

    with pytest.raises(inventory.InventoryError, match="fields or version"):
        inventory.inventory(manifest)


def test_inventory_rejects_manifest_with_duplicate_keys(tmp_path):
    manifest, _ = _world(tmp_path)
    manifest.write_text('{"format":"one","format":"two"}', encoding="utf-8")

    with pytest.raises(inventory.InventoryError, match="duplicate keys"):
        inventory.inventory(manifest)


@pytest.mark.parametrize(
    ("field", "replacement", "message"),
    [
        ("version", 2, "fields or version"),
        ("account_id", "", "fields or version"),
        ("session_db", None, "database paths must be strings"),
        ("attachment_roots", {}, "must be lists"),
        ("archives", {}, "must be lists"),
        ("attachment_roots", [{"path": "/x"}], "attachment root must declare"),
        ("archives", [{"path": "/x", "workspace_id": 3}], "workspace_id must be a string"),
        ("attachment_roots", [{"path": "/x", "workspace_id": 3}], "workspace_id must be a string"),
        ("account_root", "/tmp/../synthetic", "canonical absolute path"),
    ],
)
def test_inventory_rejects_invalid_manifest_contract(tmp_path, field, replacement, message):
    manifest, value = _world(tmp_path)
    value[field] = replacement
    manifest.write_text(json.dumps(value), encoding="utf-8")

    with pytest.raises(inventory.InventoryError, match=message):
        inventory.inventory(manifest)


def test_inventory_rejects_relative_manifest_and_unavailable_manifest(tmp_path):
    with pytest.raises(inventory.InventoryError, match="manifest path must be absolute"):
        inventory.inventory(Path("relative-manifest.json"))

    with pytest.raises(inventory.InventoryError, match="manifest is unavailable"):
        inventory.inventory(tmp_path / "missing.json")


def test_path_and_database_helpers_refuse_unavailable_inputs(tmp_path, monkeypatch):
    with pytest.raises(inventory.InventoryError, match="input is unavailable"):
        inventory._validate_path(tmp_path / "missing.db", tmp_path)

    def refuse_connect(*_args, **_kwargs):
        raise sqlite3.OperationalError("synthetic refusal")

    monkeypatch.setattr(inventory.sqlite3, "connect", refuse_connect)
    with pytest.raises(inventory.InventoryError, match="cannot be opened read-only"):
        inventory._read_database(tmp_path / "fixture.db", "synthetic database")


def test_inventory_rejects_symlinked_and_hard_linked_manifest(tmp_path):
    manifest, _ = _world(tmp_path)
    linked = manifest.with_name("manifest-link.json")
    linked.symlink_to(manifest)
    with pytest.raises(inventory.InventoryError, match="symbolic links"):
        inventory.inventory(linked)

    alias = manifest.with_name("manifest-alias.json")
    alias.hardlink_to(manifest)
    with pytest.raises(inventory.InventoryError, match="unaliased regular file"):
        inventory.inventory(alias)


def test_inventory_rejects_unreadable_or_non_json_manifest(tmp_path):
    manifest, _ = _world(tmp_path)
    manifest.write_bytes(b"\xff")
    with pytest.raises(inventory.InventoryError, match="readable unique-key JSON"):
        inventory.inventory(manifest)


def test_inventory_rejects_noncanonical_input_path(tmp_path):
    manifest, value = _world(tmp_path)
    value["session_db"] = value["session_db"].replace("/user/", "/user/../user/")
    manifest.write_text(json.dumps(value), encoding="utf-8")

    with pytest.raises(inventory.InventoryError, match="canonical paths"):
        inventory.inventory(manifest)


def test_inventory_rejects_database_that_cannot_be_opened_read_only(tmp_path):
    manifest, value = _world(tmp_path)
    Path(value["session_db"]).write_bytes(b"not sqlite")

    with pytest.raises(inventory.InventoryError, match="malformed or unreadable"):
        inventory.inventory(manifest)


@pytest.mark.parametrize(
    ("table", "schema", "message"),
    [
        ("sessions", "CREATE TABLE sessions(id TEXT)", "session database schema is unsupported"),
        (
            "messages",
            "CREATE TABLE messages(id INTEGER)",
            "message database schema is unsupported",
        ),
    ],
)
def test_inventory_rejects_incomplete_session_schema(tmp_path, table, schema, message):
    manifest, value = _world(tmp_path)
    with sqlite3.connect(value["session_db"]) as db:
        db.execute(f"DROP TABLE {table}")
        if table == "messages":
            db.execute(schema)

    with pytest.raises(inventory.InventoryError, match=message):
        inventory.inventory(manifest)


def test_inventory_accepts_session_store_without_optional_turn_events(tmp_path):
    manifest, value = _world(tmp_path)
    with sqlite3.connect(value["session_db"]) as db:
        db.execute("DROP TABLE turn_events")

    result = inventory.inventory(manifest)

    assert not any(item["location"].startswith("turn_event:") for item in result["references"])


def test_inventory_rejects_invalid_catalog_and_parse_schemas(tmp_path):
    manifest, value = _world(tmp_path)
    with sqlite3.connect(value["attachment_catalog"]) as db:
        db.execute("DROP TABLE documents")

    with pytest.raises(inventory.InventoryError, match="catalog schema is unsupported"):
        inventory.inventory(manifest)

    second = tmp_path / "second"
    second.mkdir()
    manifest, value = _world(second)
    with sqlite3.connect(value["attachment_catalog"]) as db:
        db.execute("DROP TABLE documents")
        db.execute(
            "CREATE TABLE documents(document_id TEXT, library_id TEXT, owner_id TEXT, "
            "session_id TEXT, workspace_id TEXT, filename TEXT, mime_type TEXT, "
            "size_bytes INTEGER, sha256 TEXT, original_path TEXT)"
        )

    with pytest.raises(inventory.InventoryError, match="document ownership schema"):
        inventory.inventory(manifest)


def test_inventory_rejects_missing_catalog_ownership_columns(tmp_path):
    manifest, value = _world(tmp_path)
    with sqlite3.connect(value["attachment_catalog"]) as db:
        db.execute("DROP TABLE libraries")
        db.execute("CREATE TABLE libraries(library_id TEXT)")

    with pytest.raises(inventory.InventoryError, match="library ownership schema"):
        inventory.inventory(manifest)


def test_inventory_rejects_missing_catalog_library_and_duplicate_library_identity(tmp_path):
    manifest, value = _world(tmp_path)
    with sqlite3.connect(value["attachment_catalog"]) as db:
        db.execute("UPDATE documents SET library_id='missing'")

    with pytest.raises(inventory.InventoryError, match="ownership is inconsistent"):
        inventory.inventory(manifest)

    second = tmp_path / "second"
    second.mkdir()
    manifest, value = _world(second)
    with sqlite3.connect(value["attachment_catalog"]) as db:
        db.execute("INSERT INTO libraries SELECT * FROM libraries")

    with pytest.raises(inventory.InventoryError, match="identities are ambiguous"):
        inventory.inventory(manifest)


def test_inventory_rejects_unsafe_attachment_file_and_ignores_parsed_files(tmp_path):
    manifest, value = _world(tmp_path)
    root = Path(value["attachment_roots"][0]["path"]) / "chat-a"
    alias = root / "att-alias_notes.pdf"
    alias.hardlink_to(root / "att-1_paper.pdf")

    with pytest.raises(inventory.InventoryError, match="single-link"):
        inventory.inventory(manifest)

    alias.unlink()
    (root / "parsed-att-1.json").write_text("synthetic", encoding="utf-8")
    report = inventory.inventory(manifest)
    assert not any(item.get("filename") == "att-1.json" for item in report["attachments"])


def test_inventory_rejects_invalid_archive_json(tmp_path):
    manifest, value = _world(tmp_path)
    Path(value["archives"][0]["path"]).write_text("{", encoding="utf-8")

    with pytest.raises(inventory.InventoryError, match="readable unique-key JSON"):
        inventory.inventory(manifest)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("", {}),
        (None, []),
        ('{"x":1,"x":2}', "duplicate keys"),
        ("NaN", "non-finite"),
        ("{", "invalid JSON"),
    ],
)
def test_json_cell_uses_fallback_or_rejects_malformed_values(value, expected):
    if isinstance(expected, str):
        with pytest.raises(inventory.InventoryError, match=expected):
            inventory._json_cell(value, {}, "synthetic field")
    else:
        assert inventory._json_cell(value, expected, "synthetic field") == expected


def test_reference_collection_rejects_bad_lists_and_excessive_nesting():
    for key in ("chunk_ids", "passage_ids"):
        with pytest.raises(inventory.InventoryError, match="lists must contain"):
            inventory._collect_references({key: ["ok", ""]}, "synthetic", [])

    nested = {}
    for _ in range(82):
        nested = {"child": nested}
    with pytest.raises(inventory.InventoryError, match="nesting exceeds"):
        inventory._collect_references(nested, "synthetic", [])


@pytest.mark.parametrize(
    ("attachments", "message"),
    [
        ("{}", "attachments must be lists"),
        ("[3]", "attachment records must be objects"),
        ('[{"filename":"missing-id"}]', "no stable id"),
    ],
)
def test_inventory_rejects_malformed_message_attachments(tmp_path, attachments, message):
    manifest, value = _world(tmp_path)
    with sqlite3.connect(value["session_db"]) as db:
        db.execute("UPDATE messages SET attachments_json=?", (attachments,))

    with pytest.raises(inventory.InventoryError, match=message):
        inventory.inventory(manifest)


def test_inventory_rejects_duplicate_access_list_keys(tmp_path):
    manifest, value = _world(tmp_path)
    with sqlite3.connect(value["attachment_catalog"]) as db:
        db.execute("UPDATE libraries SET access_list='[\"synthetic-owner\"]'")
        db.execute('UPDATE libraries SET access_list=\'{"a":1,"a":2}\'')

    with pytest.raises(inventory.InventoryError, match="duplicate keys"):
        inventory.inventory(manifest)


def test_inventory_rejects_parse_store_schema_and_snapshot_json_errors(tmp_path):
    manifest, value = _world(tmp_path)
    with sqlite3.connect(value["parse_db"]) as db:
        db.execute("DROP TABLE attachment_chunks")
        db.execute("CREATE TABLE attachment_chunks(session_id TEXT)")

    with pytest.raises(inventory.InventoryError, match="passage schema is unsupported"):
        inventory.inventory(manifest)

    second = tmp_path / "second"
    second.mkdir()
    manifest, value = _world(second)
    with sqlite3.connect(value["parse_db"]) as db:
        db.execute("UPDATE attachment_jobs SET snapshot='{'")

    with pytest.raises(inventory.InventoryError, match="snapshot contains invalid JSON"):
        inventory.inventory(manifest)


@pytest.mark.parametrize(
    ("table", "schema", "message"),
    [
        ("attachment_copies", "CREATE TABLE attachment_copies(session_id TEXT)", "copy schema"),
        (
            "attachment_parses",
            "CREATE TABLE attachment_parses(session_id TEXT)",
            "parse state schema",
        ),
    ],
)
def test_inventory_rejects_incomplete_attachment_mapping_schemas(tmp_path, table, schema, message):
    manifest, value = _world(tmp_path)
    with sqlite3.connect(value["parse_db"]) as db:
        db.execute(f"DROP TABLE {table}")
        db.execute(schema)

    with pytest.raises(inventory.InventoryError, match=message):
        inventory.inventory(manifest)


@pytest.mark.parametrize(
    ("attachments", "message"),
    [
        ("{}", "attachments must be a list"),
        ("[2]", "attachment must be an object"),
        ('[{"filename":"missing-id.pdf"}]', "no stable id"),
        ('[{"id":"att-id"}]', "no filename"),
    ],
)
def test_inventory_rejects_malformed_archive_attachments(tmp_path, attachments, message):
    manifest, value = _world(tmp_path)
    archive = Path(value["archives"][0]["path"])
    data = json.loads(archive.read_text(encoding="utf-8"))
    data["sessions"][0]["messages"][0]["attachments"] = json.loads(attachments)
    archive.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(inventory.InventoryError, match=message):
        inventory.inventory(manifest)


def test_inventory_reports_archive_attachment_url_session_mismatch(tmp_path):
    manifest, value = _world(tmp_path)
    archive = Path(value["archives"][0]["path"])
    data = json.loads(archive.read_text(encoding="utf-8"))
    data["sessions"][0]["messages"][0]["attachments"] = [
        {
            "attachment_id": "archive-att-2",
            "filename": "mismatch.pdf",
            "url": "/files/attachments/other-session/archive-att-2/mismatch.pdf",
        }
    ]
    archive.write_text(json.dumps(data), encoding="utf-8")

    result = inventory.inventory(manifest)

    attachment = next(
        item for item in result["attachments"] if item["attachment_id"] == "archive-att-2"
    )
    assert attachment["session_id"] == "old-chat"
    assert attachment["url_session_id"] == "other-session"
    assert attachment["url_session_matches_archive"] is False


@pytest.mark.parametrize(
    ("archive", "message"),
    [
        ("[]", "archive format is unsupported"),
        ('{"sessions":[{"session_id":"s","messages":3}]}', "session format is unsupported"),
        ('{"sessions":[{"session_id":"s","messages":[2]}]}', "message format is unsupported"),
    ],
)
def test_inventory_rejects_malformed_archive_shapes(tmp_path, archive, message):
    manifest, value = _world(tmp_path)
    Path(value["archives"][0]["path"]).write_text(archive, encoding="utf-8")

    with pytest.raises(inventory.InventoryError, match=message):
        inventory.inventory(manifest)


def test_inventory_cli_reports_refusal_without_traceback(tmp_path, capsys):
    manifest, _ = _world(tmp_path)
    manifest.write_text("[]", encoding="utf-8")

    assert inventory.main(["--manifest", str(manifest)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("inventory refused:")
