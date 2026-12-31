"""Synthetic offline attachment migration, without HTTP or model processes."""

from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
from types import SimpleNamespace

import pytest

from deeptutor.access.account import account_context
from deeptutor.services.rag.attachment_catalog import owned_document, resolve_attachment_original
from deeptutor.services.rag.attachments import attachment_parse_status
from deeptutor.services.session.events import SessionScope
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from scripts.migrate import conversation_attachment_migration as migration
from scripts.migrate import library_reference_migration as registered


def snapshot(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def expected_backend_backup(before):
    return {
        name: content
        for name, content in before.items()
        if name == "system/auth/users.json"
        or (
            name.startswith("users/synthetic-owner/")
            and "knowledge_bases/" not in name
            and not name.endswith(".lock")
        )
    }


@pytest.fixture
def world(tmp_path, make_user):
    user = make_user("synthetic-owner")
    root = tmp_path / "data"
    account = user.scope.root
    database = account / "user/chat_history.db"
    SQLiteSessionStore(db_path=database, session_scope=SessionScope(user.id, ""))
    attachment = {
        "attachment_id": "synthetic-file",
        "filename": "synthetic.pdf",
        "mime_type": "application/pdf",
        "url": "/files/attachments/synthetic-chat/synthetic-file/synthetic.pdf?workspace=old",
    }
    sources = [
        {
            "type": "rag",
            "document_id": "attachment:synthetic-file",
            "chunk_id": "attachment:synthetic-file:0:0",
        },
        {"type": "rag", "document_key": "old-book", "chunk_ids": ["old-paragraph"]},
    ]
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            "INSERT INTO sessions(id,title,created_at,updated_at,preferences_json) "
            "VALUES('synthetic-chat','Synthetic',1,2,?)",
            (json.dumps({"partner_group_references": []}),),
        )
        db.execute(
            "INSERT INTO messages(id,session_id,role,content,created_at,attachments_json,metadata_json,events_json) "
            "VALUES(1,'synthetic-chat','user','Synthetic question',1,?,?,?)",
            (
                json.dumps([attachment, {"type": "quote", "id": "synthetic-quote"}]),
                json.dumps({"sources": sources}),
                json.dumps([{"type": "sources", "metadata": {"sources": sources}}]),
            ),
        )
        db.execute(
            "INSERT INTO turns(id,session_id,created_at,updated_at,status) "
            "VALUES('synthetic-turn','synthetic-chat',1,2,'completed')"
        )
        db.execute(
            "INSERT INTO turn_events(turn_id,seq,type,timestamp,created_at,metadata_json) "
            "VALUES('synthetic-turn',1,'sources',1,1,?)",
            (json.dumps({"sources": sources}),),
        )
    original = (
        account / "user/workspace/chat/attachments/synthetic-chat/synthetic-file_synthetic.pdf"
    )
    original.parent.mkdir(parents=True)
    original.write_bytes(b"Synthetic original bytes\x00\xff")
    product = original.with_name("synthetic-file_parsed-" + "a" * 64 + "-p0.md")
    product.write_text("Synthetic recognized page")
    parse = account / "parse_cache/chat_attachments.sqlite"
    parse.parent.mkdir()
    with closing(sqlite3.connect(parse)) as db, db:
        db.executescript("""
            CREATE TABLE attachment_chunks(
                session_id TEXT, attachment_id TEXT, page_index INTEGER, ordinal INTEGER, text TEXT
            );
            CREATE TABLE attachment_parses(
                session_id TEXT, attachment_id TEXT, state TEXT,
                PRIMARY KEY(session_id,attachment_id)
            );
            CREATE TABLE attachment_jobs(
                session_id TEXT, attachment_id TEXT, filename TEXT, request_id TEXT, snapshot TEXT,
                PRIMARY KEY(session_id,attachment_id)
            );
            CREATE TABLE attachment_copies(
                session_id TEXT, attachment_id TEXT, library_ref TEXT,
                PRIMARY KEY(session_id,attachment_id)
            );
            INSERT INTO attachment_chunks VALUES
                ('synthetic-chat','synthetic-file',0,0,'Synthetic recognized paragraph');
            INSERT INTO attachment_parses VALUES ('synthetic-chat','synthetic-file','parsed');
            INSERT INTO attachment_jobs VALUES
                ('synthetic-chat','synthetic-file','synthetic.pdf','synthetic-request',
                 '{"state":"parsed","page_count":21,"unread_pages":[2],"failure":"synthetic-partial"}');
        """)
    metadata = account / "knowledge_bases/synthetic/metadata.json"
    metadata.parent.mkdir(parents=True)
    metadata.write_text(
        json.dumps(
            {
                "library_search_label": "synthetic-library",
                "library_search_documents": {
                    "book.pdf": {"path": "book.pdf", "document_id": "current-book"}
                },
            }
        )
    )
    raw = metadata.parent / "raw/book.pdf"
    raw.parent.mkdir()
    raw.write_bytes(b"Synthetic registered original")
    service = tmp_path / "service"
    service.mkdir()
    registry = migration.LibraryRegistry(service)
    migration.add_document(
        registry,
        "synthetic-library",
        "current-book",
        False,
        [
            {
                "chunk_id": "current-paragraph",
                "text": "Synthetic book paragraph",
                "search_view": "Synthetic book paragraph",
                "source_digest": "synthetic-digest",
                "file_name": "book.pdf",
                "page_index": 0,
                "page": 1,
                "page_label": "1",
                "section": None,
                "locator_kind": "page",
                "block_ids": [],
                "page_source": None,
                "alignment_score": None,
                "alignment_method": None,
                "reference_text": "",
            }
        ],
        [],
    )
    exported = tmp_path / "id-map.json"
    exported.write_text(
        json.dumps(
            {
                "format": "gradus-private-library-id-map",
                "version": 1,
                "library_label": "synthetic-library",
                "mappings": [
                    {"entity_kind": "document", "old_id": "old-book", "new_id": "current-book"},
                    {
                        "entity_kind": "passage",
                        "old_id": "old-paragraph",
                        "new_id": "current-paragraph",
                    },
                ],
            }
        )
    )
    inventory = tmp_path / "registered-inventory.json"
    inventory.write_text(
        json.dumps(
            {
                "sources": [
                    {
                        "source_id": "synthetic-owner/synthetic",
                        "kind": "library",
                        "metadata_file": str(metadata),
                        "library_label": "synthetic-library",
                        "document_keys": ["book.pdf"],
                    }
                ]
            }
        )
    )
    return {
        "root": root,
        "account": account,
        "service": service,
        "database": database,
        "parse": parse,
        "original": original,
        "product": product,
        "exported": exported,
        "backup": tmp_path / "backup",
        "inventory": inventory,
    }


def run(world, **options):
    return migration.migrate(
        world["root"],
        world["service"],
        world["backup"],
        ["synthetic-owner"],
        id_maps=[world["exported"], *world.get("extra_maps", [])],
        **options,
    )


def test_empty_sqlite_sidecars_are_allowed_but_nonempty_write_logs_are_refused(world):
    database = world["service"] / "sidecar.sqlite3"
    database.write_bytes(b"synthetic")
    Path(f"{database}-wal").touch()
    Path(f"{database}-shm").write_bytes(b"s" * 32768)
    migration._safe_tree(world["service"])
    Path(f"{database}-wal").write_bytes(b"pending")
    with pytest.raises(migration.MigrationError, match="stop writers and checkpoint SQLite first"):
        migration._safe_tree(world["service"])


def test_stale_passages_are_removed_from_messages_and_turn_events(world):
    stale = "stale-synthetic-passage"
    message_source = {
        "type": "rag",
        "document_id": "current-book",
        "chunk_ids": ["current-paragraph", stale],
        "page": 4,
    }
    event_source = {
        "type": "rag",
        "document_id": "current-book",
        "chunk_id": stale,
        "page": 8,
    }
    with closing(sqlite3.connect(world["database"])) as db, db:
        db.execute(
            "UPDATE messages SET events_json=replace(events_json,'old-paragraph','current-paragraph')"
        )
        db.execute(
            "UPDATE turn_events SET metadata_json=replace(metadata_json,'old-paragraph','current-paragraph')"
        )
        db.execute(
            "UPDATE messages SET metadata_json=?",
            (json.dumps({"sources": [message_source]}),),
        )
        db.execute(
            "UPDATE turn_events SET metadata_json=?",
            (json.dumps({"sources": [event_source]}),),
        )
    preview = run(world)
    assert preview["stale_passages_messages"] == 1
    assert preview["stale_passages_turn_events"] == 1
    assert preview["stale_passage_references_messages"] == 1
    assert preview["stale_passage_references_turn_events"] == 1
    assert preview["mapped_passages_messages"] == 1
    assert preview["mapped_passages_turn_events"] == 0
    result = run(world, apply=True)
    assert result["stale_passages_messages"] == 1
    assert result["stale_passages_turn_events"] == 1
    assert result["mapped_passages_messages"] == 1
    assert result["mapped_passages_turn_events"] == 0
    with closing(sqlite3.connect(world["database"])) as db:
        message = json.loads(db.execute("SELECT metadata_json FROM messages").fetchone()[0])
        event = json.loads(db.execute("SELECT metadata_json FROM turn_events").fetchone()[0])
    assert message["sources"][0] == {
        "type": "rag",
        "document_id": "current-book",
        "chunk_ids": ["current-paragraph"],
        "page": 4,
    }
    assert event["sources"][0] == {
        "type": "rag",
        "document_id": "current-book",
        "page": 8,
    }
    world["backup"] = world["backup"].with_name("stale-rerun-backup")
    rerun = run(world, apply=True)
    assert rerun["stale_passages_messages"] == 0
    assert rerun["stale_passages_turn_events"] == 0
    assert rerun["mapped_passages_messages"] == 0
    assert rerun["mapped_passages_turn_events"] == 0


def test_scoped_mapping_wins_over_cross_library_collision(world):
    exported = json.loads(world["exported"].read_text())
    second_export = world["exported"].with_name("second-id-map.json")
    exported["library_label"] = "other-library"
    exported["mappings"] = [
        {
            "entity_kind": "passage",
            "old_id": "old-paragraph",
            "new_id": "unreferenced-other-library-passage",
        }
    ]
    second_export.write_text(json.dumps(exported))
    world["extra_maps"] = [second_export]
    with closing(sqlite3.connect(world["database"])) as db, db:
        db.execute(
            "UPDATE messages SET events_json=replace(events_json,'old-paragraph','current-paragraph')"
        )
        db.execute(
            "UPDATE turn_events SET metadata_json=replace(metadata_json,'old-paragraph','current-paragraph')"
        )
        db.execute(
            "UPDATE messages SET metadata_json=?",
            (
                json.dumps(
                    {
                        "sources": [
                            {
                                "type": "rag",
                                "kb_name": "synthetic",
                                "document_key": "old-book",
                                "chunk_id": "old-paragraph",
                            }
                        ]
                    }
                ),
            ),
        )
    result = run(world, apply=True)
    assert result["mapped_passages_messages"] == 2
    with closing(sqlite3.connect(world["database"])) as db:
        value = json.loads(db.execute("SELECT metadata_json FROM messages").fetchone()[0])
    assert value["sources"][0]["document_id"] == "current-book"
    assert value["sources"][0]["chunk_id"] == "current-paragraph"


@pytest.mark.parametrize("referenced", [True, False])
def test_unscoped_ambiguous_mapping_only_fails_when_referenced(world, referenced):
    exported = json.loads(world["exported"].read_text())
    exported["mappings"].append(
        {
            "entity_kind": "passage",
            "old_id": "old-paragraph",
            "new_id": "other-new-passage",
        }
    )
    world["exported"].write_text(json.dumps(exported))
    with closing(sqlite3.connect(world["database"])) as db, db:
        for table, column in (
            ("messages", "metadata_json"),
            ("messages", "events_json"),
            ("turn_events", "metadata_json"),
        ):
            db.execute(
                f"UPDATE {table} SET {column}=replace({column},'old-paragraph','current-paragraph')"
            )
    if referenced:
        with closing(sqlite3.connect(world["database"])) as db, db:
            db.execute(
                "UPDATE messages SET metadata_json=?",
                (json.dumps({"sources": [{"chunk_ids": ["old-paragraph"]}]}),),
            )
    before = snapshot(world["root"].parent)
    if referenced:
        with pytest.raises(
            migration.MigrationError,
            match=r"message:1:metadata_json/sources/0: missing or ambiguous mapping \(count=2\)",
        ):
            run(world, apply=True)
        assert snapshot(world["root"].parent) == before
        assert not world["backup"].exists()
    else:
        result = run(world)
        assert result["mapped_passages_messages"] == 2


def test_all_stale_passages_without_document_identity_refuse_without_writing(world):
    with closing(sqlite3.connect(world["database"])) as db, db:
        db.execute(
            "UPDATE messages SET metadata_json=?",
            (json.dumps({"sources": [{"chunk_ids": ["stale-synthetic-passage"]}]}),),
        )
    before = snapshot(world["root"].parent)
    with pytest.raises(migration.MigrationError, match="passage cannot open"):
        run(world, apply=True)
    assert snapshot(world["root"].parent) == before
    assert not world["backup"].exists()


def store_turn_points(world, materials):
    points = {"schema": "tm.turn_points.v1", "materials": materials}
    with closing(sqlite3.connect(world["database"])) as db, db:
        value = json.loads(db.execute("SELECT metadata_json FROM messages").fetchone()[0])
        value["tm_turn_points"] = points
        db.execute("UPDATE messages SET metadata_json=?", (json.dumps(value),))
    return points


def test_turn_point_passages_map_without_changing_material_fields_and_rerun_is_stable(world):
    exported = json.loads(world["exported"].read_text())
    exported["mappings"].append(
        {"entity_kind": "passage", "old_id": "a" * 32, "new_id": "current-paragraph"}
    )
    world["exported"].write_text(json.dumps(exported))
    points = store_turn_points(
        world,
        [
            {
                "source_identity": "public_reference",
                "chunk_ids": ["a" * 32, "current-paragraph"],
                "n": 1,
                "page": 1,
                "title": "Synthetic book",
            },
            {
                "source_identity": "from_student",
                "chunk_ids": ["attachment:synthetic-file:0:0"],
                "n": 2,
                "page": 1,
                "title": "Synthetic attachment",
            },
            {
                "source_identity": "web",
                "chunk_ids": ["w" * 29],
                "n": 3,
                "page": None,
                "title": "Synthetic web result",
            },
        ],
    )
    before = snapshot(world["root"].parent)
    preview = run(world)
    assert preview["turn_point_passages"] == 3
    assert preview["turn_point_web_items"] == 1
    assert preview["source_references"] == preview["passage_references"] == 6
    assert snapshot(world["root"].parent) == before
    result = run(world, apply=True)
    assert result["turn_point_passages"] == 3
    assert result["turn_point_web_items"] == 1
    with closing(sqlite3.connect(world["database"])) as db:
        value = json.loads(db.execute("SELECT metadata_json FROM messages").fetchone()[0])
    migrated = value["tm_turn_points"]
    attachment_chunk = value["sources"][0]["chunk_id"]
    assert migrated == {
        **points,
        "materials": [
            {**points["materials"][0], "chunk_ids": ["current-paragraph", "current-paragraph"]},
            {**points["materials"][1], "chunk_ids": [attachment_chunk]},
            points["materials"][2],
        ],
    }
    assert attachment_chunk != "attachment:synthetic-file:0:0"
    world["backup"] = world["backup"].with_name("rerun-backup")
    rerun = run(world, apply=True)
    assert rerun["turn_point_passages"] == 3
    assert rerun["turn_point_web_items"] == 1
    assert rerun["cells_changed"] == 0
    with closing(sqlite3.connect(world["database"])) as db:
        assert json.loads(db.execute("SELECT metadata_json FROM messages").fetchone()[0]) == value


@pytest.mark.parametrize("apply", [False, True])
def test_stale_turn_point_passage_is_removed_and_empty_material_is_preserved(world, apply):
    store_turn_points(
        world,
        [{"source_identity": "public_reference", "chunk_ids": ["b" * 32]}],
    )
    before = snapshot(world["root"].parent)
    result = run(world, apply=apply)
    assert result["stale_turn_point_passages"] == 1
    if not apply:
        assert snapshot(world["root"].parent) == before
        return
    with closing(sqlite3.connect(world["database"])) as db:
        value = json.loads(db.execute("SELECT metadata_json FROM messages").fetchone()[0])
    assert value["tm_turn_points"]["materials"] == [
        {"source_identity": "public_reference", "chunk_ids": []}
    ]


def test_current_turn_point_passage_needs_no_legacy_map_entry(world):
    with closing(sqlite3.connect(world["database"])) as db, db:
        for table, column in (
            ("messages", "metadata_json"),
            ("messages", "events_json"),
            ("turn_events", "metadata_json"),
        ):
            db.execute(
                f"UPDATE {table} SET {column}=replace({column},'old-paragraph','current-paragraph')"
            )
    exported = json.loads(world["exported"].read_text())
    exported["mappings"] = [row for row in exported["mappings"] if row["entity_kind"] != "passage"]
    world["exported"].write_text(json.dumps(exported))
    points = store_turn_points(
        world, [{"source_identity": "own_material", "chunk_ids": ["current-paragraph"]}]
    )
    result = run(world, apply=True)
    assert result["turn_point_passages"] == 1
    assert result["turn_point_web_items"] == 0
    with closing(sqlite3.connect(world["database"])) as db:
        value = json.loads(db.execute("SELECT metadata_json FROM messages").fetchone()[0])
    assert value["tm_turn_points"] == points


@pytest.mark.parametrize(
    ("points", "error"),
    [
        ([], "invalid turn points"),
        ({"materials": {}}, "invalid turn point materials"),
        ({"materials": [None]}, "invalid turn point material"),
        ({"materials": [{"chunk_ids": "old-paragraph"}]}, "invalid passage list"),
        ({"materials": [{"chunk_ids": [None]}]}, "invalid passage identity"),
        ({"materials": [{"chunk_ids": [""]}]}, "invalid passage identity"),
    ],
)
def test_malformed_turn_points_refuse_before_any_write(world, points, error):
    with closing(sqlite3.connect(world["database"])) as db, db:
        db.execute("UPDATE messages SET metadata_json=?", (json.dumps({"tm_turn_points": points}),))
    before = snapshot(world["root"].parent)
    with pytest.raises(migration.MigrationError, match=error):
        run(world, apply=True)
    assert snapshot(world["root"].parent) == before
    assert not world["backup"].exists()


@pytest.mark.parametrize("points", [{}, {"materials": []}, {"materials": [{"chunk_ids": []}]}])
def test_empty_turn_points_are_preserved_without_counting_references(world, points):
    with closing(sqlite3.connect(world["database"])) as db, db:
        db.execute("UPDATE messages SET metadata_json=?", (json.dumps({"tm_turn_points": points}),))
    result = run(world, apply=True)
    assert result["turn_point_passages"] == result["turn_point_web_items"] == 0
    with closing(sqlite3.connect(world["database"])) as db:
        value = json.loads(db.execute("SELECT metadata_json FROM messages").fetchone()[0])
    assert value == {"tm_turn_points": points}


@pytest.mark.parametrize("failure", [False, True])
def test_only_unregistered_top_level_progress_events_are_preserved_and_counted(world, failure):
    event = {
        "attachment_id": "unregistered-file",
        "filename": "synthetic.pdf",
        "phase": "parse",
        "request_id": "synthetic-request",
        "session_id": "synthetic-chat",
        "unread_pages": [2],
    }
    if failure:
        event["failure"] = "Synthetic parse failure"
    known = {**event, "attachment_id": "synthetic-file"}
    with closing(sqlite3.connect(world["database"])) as db, db:
        for seq, value in enumerate((event, known), start=2):
            db.execute(
                "INSERT INTO turn_events(turn_id,seq,type,timestamp,created_at,metadata_json) "
                "VALUES('synthetic-turn',?,'attachment_progress',1,1,?)",
                (seq, json.dumps(value)),
            )
    before = snapshot(world["root"].parent)
    preview = run(world)
    assert preview["unregistered_attachment_events"] == 1
    assert preview["source_references"] == 7
    assert snapshot(world["root"].parent) == before
    result = run(world, apply=True)
    assert result["unregistered_attachment_events"] == 1
    assert result["source_references"] == 7
    with closing(sqlite3.connect(world["database"])) as db:
        events = [
            json.loads(row[0])
            for row in db.execute("SELECT metadata_json FROM turn_events WHERE seq>=2 ORDER BY seq")
        ]
    assert events == [
        event,
        {
            **{k: v for k, v in known.items() if k != "attachment_id"},
            "document_id": "synthetic-file",
            "type": "rag",
        },
    ]


def test_workspace_item_source_is_preserved_byte_for_byte_and_not_counted(world):
    raw = (
        '{"sources" : [ { "caption":"Synthetic generated file",'
        '"data_workspace_id":"synthetic-data-workspace",'
        '"filename":"synthetic-output.txt","generated":true,'
        '"mime_type":"text/plain","relative_path":"outputs/synthetic-output.txt",'
        '"sha256":"' + "b" * 64 + '","size_bytes":17,"title":"Synthetic output",'
        '"type":"workspace_item",'
        '"url":"/files/workspace-items/synthetic-workspace/synthetic-item",'
        '"workspace_id":"synthetic-workspace","workspace_item_id":"synthetic-item"}]}'
    )
    expected = {
        "caption": "Synthetic generated file",
        "data_workspace_id": "synthetic-data-workspace",
        "filename": "synthetic-output.txt",
        "generated": True,
        "mime_type": "text/plain",
        "relative_path": "outputs/synthetic-output.txt",
        "sha256": "b" * 64,
        "size_bytes": 17,
        "title": "Synthetic output",
        "type": "workspace_item",
        "url": "/files/workspace-items/synthetic-workspace/synthetic-item",
        "workspace_id": "synthetic-workspace",
        "workspace_item_id": "synthetic-item",
    }
    with closing(sqlite3.connect(world["database"])) as db, db:
        db.execute(
            "INSERT INTO turn_events(turn_id,seq,type,timestamp,created_at,metadata_json) "
            "VALUES('synthetic-turn',2,'sources',1,1,?)",
            (raw,),
        )
    result = run(world, apply=True)
    assert result["source_references"] == 6
    with closing(sqlite3.connect(world["database"])) as db:
        (persisted,) = db.execute("SELECT metadata_json FROM turn_events WHERE seq=2").fetchone()
    assert persisted == raw
    assert json.loads(persisted)["sources"] == [expected]


@pytest.mark.parametrize("slot", ["sources", "nested-event", "message", "non-progress"])
def test_unregistered_attachments_outside_top_level_progress_still_refuse(world, slot):
    event = {"attachment_id": "unregistered-file", "filename": "synthetic.pdf", "phase": "parse"}
    table = "turn_events"
    value = event
    if slot == "sources":
        value = {"sources": [event]}
    elif slot == "nested-event":
        value = {"nested": event}
    elif slot == "message":
        table = "messages"
    else:
        value = {"attachment_id": "unregistered-file"}
    with closing(sqlite3.connect(world["database"])) as db, db:
        db.execute(f"UPDATE {table} SET metadata_json=?", (json.dumps(value),))
    before = snapshot(world["root"].parent)
    with pytest.raises(migration.MigrationError, match="attachment registration missing"):
        run(world, apply=True)
    assert snapshot(world["root"].parent) == before
    assert not world["backup"].exists()


@pytest.mark.parametrize(
    "damage", ["missing-passage", "dropped-reference", "dropped-web", "dropped-event"]
)
def test_whole_run_verification_checks_turn_point_passages_and_counts(world, damage):
    with closing(sqlite3.connect(world["database"])) as db, db:
        db.execute(
            "INSERT INTO turn_events(turn_id,seq,type,timestamp,created_at,metadata_json) "
            "VALUES('synthetic-turn',2,'attachment_progress',1,1,?)",
            (
                json.dumps(
                    {"attachment_id": "unregistered", "filename": "synthetic.pdf", "phase": "parse"}
                ),
            ),
        )
    store_turn_points(
        world,
        [
            {"source_identity": "public_reference", "chunk_ids": ["old-paragraph"]},
            {"source_identity": "web", "chunk_ids": ["synthetic-web"]},
        ],
    )
    run(world, apply=True)
    plan = migration._prepare(
        world["root"], "synthetic-owner", world["service"], [world["exported"]], [], []
    )
    with closing(sqlite3.connect(world["database"])) as db, db:
        value = json.loads(db.execute("SELECT metadata_json FROM messages").fetchone()[0])
        materials = value["tm_turn_points"]["materials"]
        if damage == "missing-passage":
            materials[0]["chunk_ids"] = ["synthetic-unopenable"]
        elif damage == "dropped-reference":
            materials[0]["chunk_ids"] = []
        elif damage == "dropped-web":
            materials.pop()
        else:
            db.execute("DELETE FROM turn_events WHERE seq=2")
        db.execute("UPDATE messages SET metadata_json=?", (json.dumps(value),))
    expected = "passage cannot open" if damage == "missing-passage" else "reference counts changed"
    with account_context("synthetic-owner"):
        with pytest.raises(migration.MigrationError, match=expected):
            migration.verify(plan, world["service"])


@pytest.fixture
def two_accounts(world, make_user):
    user = make_user("synthetic-second-owner")
    shutil.copytree(world["account"], user.scope.root)
    second = user.scope.root
    for database in (
        second / "user/chat_history.db",
        second / "parse_cache/chat_attachments.sqlite",
    ):
        with closing(sqlite3.connect(database)) as db, db:
            if database.name == "chat_history.db":
                for column in ("attachments_json", "metadata_json", "events_json"):
                    db.execute(
                        f"UPDATE messages SET {column}=replace({column},'synthetic-file','second-file')"
                    )
                db.execute(
                    "UPDATE turn_events SET metadata_json=replace(metadata_json,'synthetic-file','second-file')"
                )
            else:
                for table in ("attachment_chunks", "attachment_parses", "attachment_jobs"):
                    db.execute(f"UPDATE {table} SET attachment_id='second-file'")
    for path in (second / "user/workspace/chat/attachments/synthetic-chat").iterdir():
        path.rename(path.with_name(path.name.replace("synthetic-file", "second-file")))
    return second


def run_two(world, **options):
    return migration.migrate(
        world["root"],
        world["service"],
        world["backup"],
        ["synthetic-owner", "synthetic-second-owner"],
        id_maps=[world["exported"]],
        **options,
    )


def test_multi_account_cli_migrates_both_and_estimates_only_actual_backup_files(
    world, two_accounts, capsys
):
    preview = run_two(world)
    assert preview["accounts"] == preview["attachments"] == preview["conversations"] == 2
    expected_files = [
        world["database"],
        world["parse"],
        world["original"],
        world["product"],
        two_accounts / "user/chat_history.db",
        two_accounts / "parse_cache/chat_attachments.sqlite",
        two_accounts / "user/workspace/chat/attachments/synthetic-chat/second-file_synthetic.pdf",
        two_accounts
        / (
            "user/workspace/chat/attachments/synthetic-chat/second-file_parsed-"
            + "a" * 64
            + "-p0.md"
        ),
        world["service"] / "service-row-ids.sqlite3",
        world["root"] / "system/auth/users.json",
    ]
    assert preview["backup_files"] == 10
    assert preview["backup_bytes"] == sum(path.stat().st_size for path in expected_files)
    assert (
        migration.main(
            [
                "--data-root",
                str(world["root"]),
                "--service-data-root",
                str(world["service"]),
                "--backup-dir",
                str(world["backup"]),
                "--id-map",
                str(world["exported"]),
                "--account-id",
                "synthetic-owner",
                "--account-id",
                "synthetic-second-owner",
                "--apply",
            ]
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert result["source_references"] == result["passage_references"] == 12
    backup_files = [
        path
        for name in ("backend", "service")
        for path in (world["backup"] / name).rglob("*")
        if path.is_file()
    ]
    assert len(backup_files) == preview["backup_files"]
    assert sum(path.stat().st_size for path in backup_files) == preview["backup_bytes"]
    assert not any("knowledge_bases" in path.parts for path in backup_files)
    assert not (world["backup"] / "service/synthetic-library.sqlite3").exists()
    manifest = json.loads((world["backup"] / "new-paths.json").read_text())
    assert sum(map(len, manifest.values())) == preview["new_paths"]
    assert len([p for p in manifest["service"] if p.endswith(".sqlite3")]) == 2
    for owner, identity in (
        ("synthetic-owner", "synthetic-file"),
        ("synthetic-second-owner", "second-file"),
    ):
        with account_context(owner):
            assert (
                resolve_attachment_original(
                    "synthetic-chat", identity, "synthetic.pdf"
                ).read_bytes()
                == b"Synthetic original bytes\x00\xff"
            )


def test_second_account_preflight_failure_prevents_all_writes(world, two_accounts):
    with closing(sqlite3.connect(two_accounts / "user/chat_history.db")) as db, db:
        db.execute("UPDATE messages SET attachments_json='[]'")
    before = snapshot(world["root"].parent)
    with pytest.raises(migration.MigrationError, match="registration"):
        run_two(world, apply=True)
    assert snapshot(world["root"].parent) == before
    assert not world["backup"].exists()


@pytest.mark.parametrize("free", [0, 1])
def test_insufficient_space_stops_before_creating_backup_or_changing_data(
    world, two_accounts, monkeypatch, free
):
    estimate = run_two(world)
    # Even enough room for the raw files alone is insufficient without headroom.
    monkeypatch.setattr(
        migration.shutil,
        "disk_usage",
        lambda _: SimpleNamespace(free=estimate["backup_bytes"] * free),
    )
    before = snapshot(world["root"].parent)
    with pytest.raises(migration.MigrationError, match="insufficient backup space"):
        run_two(world, apply=True)
    assert snapshot(world["root"].parent) == before
    assert not world["backup"].exists()


@pytest.mark.parametrize("existing_library", [False, True])
def test_readme_rollback_restores_both_accounts_byte_for_byte_and_removes_new_paths(
    world, two_accounts, existing_library
):
    if existing_library:
        from deeptutor.services.rag.attachment_catalog import catalog, register_original

        original = (
            two_accounts
            / "user/workspace/chat/attachments/synthetic-chat/second-file_synthetic.pdf"
        )
        with account_context("synthetic-second-owner"), catalog() as db:
            register_original(
                db,
                "synthetic-chat",
                "second-file",
                "synthetic.pdf",
                "application/pdf",
                original.stat().st_size,
                hashlib.sha256(original.read_bytes()).hexdigest(),
                original,
            )
            label = db.execute("SELECT library_id FROM documents").fetchone()[0]
        migration.add_document(
            migration.LibraryRegistry(world["service"]),
            label,
            "second-file",
            False,
            [],
            [],
        )
        relocated = world["service"] / "nested/existing-attachment.sqlite3"
        relocated.parent.mkdir()
        (world["service"] / f"{label}.sqlite3").rename(relocated)
        with closing(sqlite3.connect(world["service"] / "service-row-ids.sqlite3")) as db, db:
            db.execute("CREATE TABLE library_locations(label TEXT PRIMARY KEY,path TEXT)")
            db.execute("INSERT INTO library_locations VALUES (?,?)", (label, str(relocated)))
    archives = []
    for account in (world["account"], two_accounts):
        archive = account / "archived.json"
        archive.write_text('{\n  "sessions": []\n}\n')
        archives.append(archive)
    before = {name: snapshot(world[name]) for name in ("root", "service")}
    directories = {
        name: {str(p.relative_to(world[name])) for p in world[name].rglob("*") if p.is_dir()}
        for name in ("root", "service")
    }
    run_two(world, apply=True, archives=archives)
    if existing_library:
        assert (
            world["backup"] / "service/nested/existing-attachment.sqlite3"
        ).read_bytes() == before["service"]["nested/existing-attachment.sqlite3"]
    assert all(archive.read_text() == '{"sessions": []}' for archive in archives)
    assert (
        world["database"].read_bytes()
        != before["root"][str(world["database"].relative_to(world["root"]))]
    )
    readme = Path("scripts/migrate/README.md").read_text()
    command = (
        readme.split("Rollback, with **all writers still stopped**", 1)[1]
        .split("```bash\n", 1)[1]
        .split("```", 1)[0]
    )
    for example, actual in (
        ("/absolute/synthetic/attachment-backup", world["backup"]),
        ("/absolute/synthetic/runtime/data", world["root"]),
        ("/absolute/synthetic/search", world["service"]),
    ):
        command = command.replace(example, str(actual))
    subprocess.run(["bash", "-eu", "-c", command], check=True, capture_output=True, text=True)
    for name in ("root", "service"):
        assert snapshot(world[name]) == before[name]
        assert {
            str(p.relative_to(world[name])) for p in world[name].rglob("*") if p.is_dir()
        } == directories[name]
    manifest = json.loads((world["backup"] / "new-paths.json").read_text())
    for name, root in (("backend", world["root"]), ("service", world["service"])):
        assert all(not (root / path).exists() for path in manifest[name])


@pytest.mark.parametrize(
    "bad", ["duplicate", "unknown", "disabled", "wrong-scope", "foreign-input"]
)
def test_invalid_account_selection_or_explicit_input_never_writes(world, two_accounts, bad):
    owners = ["synthetic-owner", "synthetic-second-owner"]
    options = {}
    if bad == "duplicate":
        owners.append("synthetic-owner")
    elif bad == "foreign-input":
        options["archives"] = [world["root"].parent / "outside.json"]
    else:
        path = world["root"] / "system/auth/users.json"
        value = json.loads(path.read_text())
        if bad == "unknown":
            del value["synthetic-second-owner"]
        elif bad == "disabled":
            value["synthetic-second-owner"]["disabled"] = True
        else:
            value["synthetic-second-owner"]["role"] = "admin"
        path.write_text(json.dumps(value))
    before = snapshot(world["root"].parent)
    with pytest.raises(migration.MigrationError, match="distinct|missing|disabled|scope|outside"):
        migration.migrate(
            world["root"],
            world["service"],
            world["backup"],
            owners,
            id_maps=[world["exported"]],
            apply=True,
            **options,
        )
    assert snapshot(world["root"].parent) == before


def test_preview_does_not_create_or_change_any_files_and_only_prints_counts(world, capsys):
    before = snapshot(world["root"].parent)
    arguments = [
        "--data-root",
        str(world["root"]),
        "--service-data-root",
        str(world["service"]),
        "--backup-dir",
        str(world["backup"]),
        "--account-id",
        "synthetic-owner",
        "--id-map",
        str(world["exported"]),
    ]
    assert migration.main(arguments) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["conversations"] == result["attachments"] == result["original_files"] == 1
    assert result["message_attachments"] == 1
    assert result["source_references"] == result["source_rewrites"] == 6
    assert result["passage_references"] == result["passage_rewrites"] == 6
    assert result["original_bytes"] == 26
    assert result["parse_states"] == result["indexed_passages"] == result["parse_products"] == 1
    assert all(type(value) is int for value in result.values())
    assert snapshot(world["root"].parent) == before
    assert not world["backup"].exists()


@pytest.mark.parametrize("registered_first", [True, False])
def test_apply_opens_every_attachment_and_passage_preserves_bytes_and_parse_state(
    world, registered_first
):
    if registered_first:
        registered.migrate(
            world["root"],
            "synthetic-owner",
            world["inventory"],
            world["root"].parent / "registered-backup",
            apply=True,
            offline=True,
        )
    before = snapshot(world["root"])
    service_before = snapshot(world["service"])
    result = run(world, apply=True)
    assert result["source_references"] == result["passage_references"] == 6
    assert snapshot(world["backup"] / "backend") == expected_backend_backup(before)
    assert snapshot(world["backup"] / "service") == {
        "service-row-ids.sqlite3": service_before["service-row-ids.sqlite3"]
    }
    assert not world["original"].exists()
    assert not world["product"].exists()
    with account_context("synthetic-owner"):
        path = resolve_attachment_original("synthetic-chat", "synthetic-file", "synthetic.pdf")
        assert path.read_bytes() == b"Synthetic original bytes\x00\xff"
        assert (
            path.parent / ("parsed-" + "a" * 64 + "-p0.md")
        ).read_text() == "Synthetic recognized page"
        document = owned_document("synthetic-chat", "synthetic-file")
        assert document["vector_enabled"] == 0
        assert document["owner_id"] == "synthetic-owner"
        status = attachment_parse_status("synthetic-chat", "synthetic-file")
        assert status == {
            "state": "parsed",
            "page_count": 21,
            "unread_pages": [2],
            "failure": "synthetic-partial",
            "passage_count": 1,
        }
    with closing(sqlite3.connect(world["parse"])) as db:
        assert db.execute("SELECT state FROM attachment_parses").fetchall() == [("parsed",)]
    with closing(sqlite3.connect(world["database"])) as db:
        metadata, events, attachments = db.execute(
            "SELECT metadata_json,events_json,attachments_json FROM messages"
        ).fetchone()
        trace = db.execute("SELECT metadata_json FROM turn_events").fetchone()[0]
    for sources in (
        json.loads(metadata)["sources"],
        json.loads(events)[0]["metadata"]["sources"],
        json.loads(trace)["sources"],
    ):
        assert len(sources) == 2
        assert sources[0]["document_id"] == "synthetic-file"
        assert not sources[0]["chunk_id"].startswith("attachment:")
        assert sources[1] == {
            "type": "rag",
            "document_id": "current-book",
            "chunk_ids": ["current-paragraph"],
        }
        response = migration.read(
            migration.ReadOnlyRegistry(world["service"]),
            migration.ReadRequest.model_validate(
                {
                    "schema_version": "lib.read.v1",
                    "kind": "passages",
                    "chunk_ids": [sources[0]["chunk_id"]],
                    "limit": 1,
                }
            ),
        )
        assert response.passages[0].passage.text == "Synthetic recognized paragraph"
        assert response.passages[0].document_key == "synthetic-file"
    assert json.loads(attachments)[0] == {
        "id": "synthetic-file",
        "filename": "synthetic.pdf",
        "mime_type": "application/pdf",
        "url": "/files/attachments/synthetic-chat/synthetic-file/synthetic.pdf",
    }
    if not registered_first:
        result = registered.migrate(
            world["root"],
            "synthetic-owner",
            world["inventory"],
            world["root"].parent / "registered-backup",
            apply=True,
            offline=True,
        )
        assert result["partner_keys_removed"] == 1


@pytest.mark.parametrize("bad", ["missing-registration", "ambiguous-map"])
def test_missing_or_ambiguous_identities_abort_before_any_write(world, bad):
    if bad == "missing-registration":
        with closing(sqlite3.connect(world["database"])) as db, db:
            db.execute("UPDATE messages SET attachments_json='[]'")
    else:
        value = json.loads(world["exported"].read_text())
        if bad == "ambiguous-map":
            value["mappings"].append(
                {
                    "entity_kind": "passage",
                    "old_id": "old-paragraph",
                    "new_id": "another-paragraph",
                }
            )
        else:
            value["mappings"].pop()
        world["exported"].write_text(json.dumps(value))
    before = snapshot(world["root"].parent)
    with pytest.raises(migration.MigrationError, match="registration|ambiguous|cannot open"):
        run(world, apply=True)
    assert snapshot(world["root"].parent) == before
    assert not world["backup"].exists()


def test_all_scoped_backups_exist_before_the_first_original_move(world, monkeypatch):
    backend = snapshot(world["root"])
    service = snapshot(world["service"])
    move = migration.shutil.move

    def checked_move(source, destination):
        assert snapshot(world["backup"] / "backend") == expected_backend_backup(backend)
        assert snapshot(world["backup"] / "service") == {
            "service-row-ids.sqlite3": service["service-row-ids.sqlite3"]
        }
        assert (world["backup"] / "new-paths.json").is_file()
        return move(source, destination)

    monkeypatch.setattr(migration.shutil, "move", checked_move)
    run(world, apply=True)


@pytest.mark.parametrize(
    "damage", ["legacy-passage", "missing-file", "dropped-source", "legacy-attachment"]
)
def test_final_verifier_rejects_one_broken_reference_and_requires_restore(
    world, monkeypatch, damage
):
    verify = migration.verify

    def corrupt_then_verify(plan, service):
        with closing(sqlite3.connect(plan.database)) as db, db:
            value = json.loads(db.execute("SELECT metadata_json FROM messages").fetchone()[0])
            if damage == "legacy-passage":
                value["sources"][0]["chunk_id"] = "attachment:synthetic-file:0:0"
            elif damage == "dropped-source":
                value["sources"].pop()
            elif damage == "legacy-attachment":
                encoded = db.execute("SELECT attachments_json FROM messages").fetchone()[0]
                attachments = json.loads(encoded)
                attachments[0]["attachment_id"] = attachments[0].pop("id")
                db.execute("UPDATE messages SET attachments_json=?", (json.dumps(attachments),))
            else:
                material = plan.materials[("synthetic-chat", "synthetic-file")]
                material.destination.unlink()
            db.execute("UPDATE messages SET metadata_json=?", (json.dumps(value),))
        verify(plan, service)

    monkeypatch.setattr(migration, "verify", corrupt_then_verify)
    with pytest.raises(migration.MigrationError, match="restore backed-up files") as failure:
        run(world, apply=True)
    assert {
        "legacy-passage": "passage cannot open",
        "dropped-source": "counts changed",
        "missing-file": "attachment cannot open",
        "legacy-attachment": "unmigrated attachment",
    }[damage] in str(failure.value.__cause__)
    assert (world["backup"] / "backend").is_dir()
    assert (world["backup"] / "service").is_dir()


def test_unopenable_source_is_reported_before_moving_originals(world):
    with closing(sqlite3.connect(world["service"] / "synthetic-library.sqlite3")) as db, db:
        db.execute("DELETE FROM library_passages")
    before = snapshot(world["root"].parent)
    with pytest.raises(migration.MigrationError, match="passage cannot open"):
        run(world, apply=True)
    assert snapshot(world["root"].parent) == before


@pytest.mark.parametrize(
    "kind",
    [
        "attachment-id",
        "attachment-object",
        "attachment-string",
        "embedded-passage",
        "bare-passage",
        "passage-list",
        "current-passage",
        "registered-path",
        "web",
    ],
)
def test_supported_source_shapes_become_openable_current_references(world, kind):
    source = {
        "attachment-id": {"type": "attachment", "attachment_id": "synthetic-file"},
        "attachment-object": {"attachment": {"id": "synthetic-file"}},
        "attachment-string": {"attachment": "synthetic-file"},
        "embedded-passage": {"document_key": "attachment:synthetic-file:0:0"},
        "bare-passage": {"chunkId": "old-paragraph"},
        "passage-list": {"passage_ids": ["old-paragraph"]},
        "current-passage": {"document_id": "current-book", "passage_id": "current-paragraph"},
        "registered-path": {
            "type": "rag",
            "kb_name": "user:kb:synthetic",
            "document_key": "book.pdf",
            "chunk_id": "old-paragraph",
        },
        "web": {
            "type": "web",
            "url": "https://synthetic.invalid/",
            "snippet": '{"chunkId":"not-structured-data"}',
        },
    }[kind]
    with closing(sqlite3.connect(world["database"])) as db, db:
        db.execute("UPDATE messages SET metadata_json=?", (json.dumps({"sources": [source]}),))
    run(world, apply=True)
    with closing(sqlite3.connect(world["database"])) as db:
        rewritten = json.loads(db.execute("SELECT metadata_json FROM messages").fetchone()[0])[
            "sources"
        ][0]
    if kind == "web":
        assert rewritten == source
    elif kind.startswith("attachment") or kind == "embedded-passage":
        assert rewritten["document_id"] == "synthetic-file"
        assert rewritten["type"] == "rag"
        assert not ({"attachment", "attachment_id", "document_key"} & rewritten.keys())
    else:
        assert rewritten["document_id"] == "current-book"
        assert rewritten.get("chunk_id", rewritten.get("chunk_ids")) in (
            "current-paragraph",
            ["current-paragraph"],
        )


def test_explicit_archive_and_retired_attachment_root_are_migrated_without_discovery(world):
    legacy = world["account"] / "retired/attachments"
    original = legacy / "archived-chat/archived-file_notes.pdf"
    original.parent.mkdir(parents=True)
    original.write_bytes(b"Synthetic archived original")
    archive = world["account"] / "archived-sessions.json"
    archive.write_text(
        json.dumps(
            {
                "sessions": [
                    {
                        "session_id": "archived-chat",
                        "messages": [
                            {
                                "attachments": [{"id": "archived-file", "filename": "notes.pdf"}],
                                "sources": {
                                    "rag": [
                                        {"document_key": "old-book", "chunkId": "old-paragraph"}
                                    ]
                                },
                                "metadata": {
                                    "sources": [{"document_id": "attachment:archived-file"}]
                                },
                            }
                        ],
                    }
                ]
            }
        )
    )
    before = snapshot(world["root"].parent)
    preview = run(world, archives=[archive], legacy_roots=[legacy])
    assert preview["conversations"] == preview["attachments"] == 2
    assert snapshot(world["root"].parent) == before
    run(world, apply=True, archives=[archive], legacy_roots=[legacy])
    stored = json.loads(archive.read_text())["sessions"][0]["messages"][0]
    assert (
        stored["attachments"][0]["url"]
        == "/files/attachments/archived-chat/archived-file/notes.pdf"
    )
    assert stored["sources"] == {
        "rag": [{"document_id": "current-book", "chunk_id": "current-paragraph"}],
    }
    assert stored["metadata"]["sources"] == [{"document_id": "archived-file", "type": "rag"}]
    with account_context("synthetic-owner"):
        path = resolve_attachment_original("archived-chat", "archived-file", "notes.pdf")
        assert path.read_bytes() == b"Synthetic archived original"
    assert not original.exists()


def test_existing_evidence_registration_is_used_and_saved_library_is_untouched(world):
    from deeptutor.services.rag.attachment_catalog import catalog, register_original

    saved = world["account"] / "knowledge_bases/synthetic/raw/saved.pdf"
    saved.write_bytes(b"Synthetic saved original")
    metadata = saved.parent.parent / "metadata.json"
    value = json.loads(metadata.read_text())
    value["library_search_documents"]["saved.pdf"] = {
        "path": "saved.pdf",
        "document_id": "saved-file",
    }
    metadata.write_text(json.dumps(value))
    with account_context("synthetic-owner"), catalog() as db:
        register_original(
            db,
            "synthetic-chat",
            "synthetic-file",
            "synthetic.pdf",
            "application/pdf",
            world["original"].stat().st_size,
            hashlib.sha256(world["original"].read_bytes()).hexdigest(),
            world["original"],
        )
        register_original(
            db,
            "synthetic-chat",
            "saved-file",
            "saved.pdf",
            "application/pdf",
            saved.stat().st_size,
            hashlib.sha256(saved.read_bytes()).hexdigest(),
            saved,
        )
        db.execute(
            "UPDATE documents SET library_id='synthetic-library',saved_reference='user:kb:synthetic' "
            "WHERE document_id='saved-file'"
        )
    with closing(sqlite3.connect(world["database"])) as db, db:
        attachments = json.loads(db.execute("SELECT attachments_json FROM messages").fetchone()[0])
        attachments.append({"id": "saved-file", "filename": "saved.pdf"})
        db.execute("UPDATE messages SET attachments_json=?", (json.dumps(attachments),))
    with closing(sqlite3.connect(world["parse"])) as db, db:
        db.execute(
            "INSERT INTO attachment_copies VALUES ('synthetic-chat','saved-file','user:kb:synthetic')"
        )
        db.execute(
            "INSERT INTO attachment_chunks VALUES ('synthetic-chat','saved-file',0,0,'Synthetic saved passage')"
        )
        db.execute("INSERT INTO attachment_parses VALUES ('synthetic-chat','saved-file','parsed')")
    exported = json.loads(world["exported"].read_text())
    exported["mappings"].append(
        {
            "entity_kind": "passage",
            "old_id": "attachment:saved-file:0:0",
            "new_id": "saved-paragraph",
        }
    )
    world["exported"].write_text(json.dumps(exported))
    migration.add_document(
        migration.LibraryRegistry(world["service"]),
        "synthetic-library",
        "saved-file",
        False,
        [
            {
                "chunk_id": "saved-paragraph",
                "text": "Synthetic saved passage",
                "search_view": "Synthetic saved passage",
                "source_digest": "saved-digest",
                "file_name": "saved.pdf",
                "page_index": 0,
                "page": 1,
                "page_label": "1",
                "section": None,
                "locator_kind": "page",
                "block_ids": [],
                "page_source": None,
                "alignment_score": None,
                "alignment_method": None,
                "reference_text": "",
            }
        ],
        [],
    )
    library_before = snapshot(metadata.parent)
    service_before = (world["service"] / "synthetic-library.sqlite3").read_bytes()
    result = run(world, apply=True)
    assert result["attachments"] == 2
    assert result["original_files"] == 1
    assert snapshot(metadata.parent) == library_before
    assert (world["service"] / "synthetic-library.sqlite3").read_bytes() == service_before
    with account_context("synthetic-owner"):
        assert resolve_attachment_original("synthetic-chat", "saved-file", "saved.pdf") == saved
    with closing(sqlite3.connect(world["parse"])) as db:
        assert db.execute("SELECT * FROM attachment_copies").fetchall() == [
            ("synthetic-chat", "saved-file", "user:kb:synthetic"),
        ]


@pytest.mark.parametrize("state", ["pending", "parsing", "failed"])
def test_parse_states_are_not_promoted_to_parsed(world, state):
    with closing(sqlite3.connect(world["parse"])) as db, db:
        db.execute("UPDATE attachment_parses SET state=?", (state,))
    run(world, apply=True)
    with closing(sqlite3.connect(world["parse"])) as db:
        assert db.execute("SELECT state FROM attachment_parses").fetchall() == [(state,)]


@pytest.mark.parametrize(
    "invalid", ["nonempty-backup", "nested-backup", "sqlite-sidecar", "symlink"]
)
def test_unsafe_inputs_refuse_before_writing(world, invalid):
    if invalid == "nonempty-backup":
        world["backup"].mkdir()
        (world["backup"] / "unrelated.txt").write_text("Synthetic unrelated backup")
    elif invalid == "nested-backup":
        world["backup"] = world["root"] / "backup"
    elif invalid == "sqlite-sidecar":
        world["database"].with_name("chat_history.db-wal").write_bytes(b"pending")
    else:
        (world["account"] / "symlink").symlink_to(world["original"])
    before = snapshot(world["root"].parent)
    with pytest.raises(migration.MigrationError, match="backup|sidecars|checkpoint|symbolic"):
        run(world, apply=True)
    assert snapshot(world["root"].parent) == before


def test_cli_errors_are_redacted_without_a_traceback(world, capsys):
    assert (
        migration.main(
            [
                "--data-root",
                str(world["root"]),
                "--service-data-root",
                str(world["service"]),
                "--backup-dir",
                str(world["backup"]),
                "--account-id",
                "synthetic-owner",
            ]
        )
        == 1
    )
    output = capsys.readouterr()
    assert output.out == ""
    assert "refused:" in output.err
    assert "old-book" not in output.err and "synthetic.pdf" not in output.err
    assert "Traceback" not in output.err


def test_registered_migration_accepts_migrated_short_attachment_sources(world):
    with closing(sqlite3.connect(world["database"])) as db, db:
        db.execute(
            "UPDATE messages SET metadata_json=?",
            (json.dumps({"sources": [{"document_id": "attachment:synthetic-file"}]}),),
        )
    run(world, apply=True)
    result = registered.migrate(
        world["root"],
        "synthetic-owner",
        world["inventory"],
        world["root"].parent / "registered-backup",
        apply=True,
        offline=True,
    )
    assert result["partner_keys_removed"] == 1
    with closing(sqlite3.connect(world["database"])) as db:
        value = json.loads(db.execute("SELECT metadata_json FROM messages").fetchone()[0])
    assert value == {"sources": [{"document_id": "synthetic-file", "type": "rag"}]}


def test_already_copied_material_keeps_its_separate_library_copy(world):
    with closing(sqlite3.connect(world["parse"])) as db, db:
        db.execute(
            "INSERT INTO attachment_copies VALUES ('synthetic-chat','synthetic-file','user:kb:synthetic')"
        )
    metadata = world["account"] / "knowledge_bases/synthetic/metadata.json"
    original_library = snapshot(metadata.parent)
    run(world, apply=True)
    assert snapshot(metadata.parent) == original_library
    with closing(sqlite3.connect(world["parse"])) as db:
        assert db.execute("SELECT library_ref FROM attachment_copies").fetchall() == [
            ("user:kb:synthetic",)
        ]


def test_missing_parse_database_can_migrate_unparsed_originals(world):
    with closing(sqlite3.connect(world["database"])) as db, db:
        db.execute("UPDATE messages SET metadata_json='{}',events_json='[]'")
        db.execute("UPDATE turn_events SET metadata_json='{}'")
    world["parse"].unlink()
    result = run(world, apply=True)
    assert result["indexed_passages"] == result["parse_states"] == 0
    assert result["source_references"] == result["passage_references"] == 0
    assert result["source_rewrites"] == result["passage_rewrites"] == 0
    with account_context("synthetic-owner"):
        assert resolve_attachment_original(
            "synthetic-chat", "synthetic-file", "synthetic.pdf"
        ).read_bytes() == (b"Synthetic original bytes\x00\xff")


def test_empty_existing_backup_directory_is_accepted(world):
    world["backup"].mkdir()
    run(world, apply=True)
    assert (world["backup"] / "backend/users/synthetic-owner/user/chat_history.db").is_file()


def test_service_document_collision_without_passages_refuses_before_any_write(world):
    migration.add_document(
        migration.LibraryRegistry(world["service"]),
        "foreign-library",
        "synthetic-file",
        False,
        [],
        [],
    )
    before = snapshot(world["root"].parent)
    with pytest.raises(migration.MigrationError, match="identity collision"):
        run(world, apply=True)
    assert snapshot(world["root"].parent) == before


def test_service_write_failure_requires_restore_and_keeps_scoped_backups(world, monkeypatch):
    backend = snapshot(world["root"])
    service = snapshot(world["service"])

    def unavailable(*args, **kwargs):
        raise migration.OperationConflict("Synthetic service write failure")

    monkeypatch.setattr(migration, "add_document", unavailable)
    with pytest.raises(migration.MigrationError, match="restore backed-up files"):
        run(world, apply=True)
    assert snapshot(world["backup"] / "backend") == expected_backend_backup(backend)
    assert snapshot(world["backup"] / "service") == {
        "service-row-ids.sqlite3": service["service-row-ids.sqlite3"]
    }


@pytest.mark.parametrize("external", [True, False])
def test_service_locations_must_stay_inside_the_completely_backed_up_tree(world, external):
    location = world["service"] / "synthetic-library.sqlite3"
    if external:
        location = world["root"].parent / "outside-service.sqlite3"
    with closing(sqlite3.connect(world["service"] / "service-row-ids.sqlite3")) as db, db:
        db.execute("CREATE TABLE library_locations(label TEXT PRIMARY KEY,path TEXT)")
        db.execute("INSERT INTO library_locations VALUES ('synthetic-library',?)", (str(location),))
    before = snapshot(world["root"].parent)
    if external:
        with pytest.raises(migration.MigrationError, match="outside the backed-up tree"):
            run(world, apply=True)
    else:
        assert run(world)["attachments"] == 1
    assert snapshot(world["root"].parent) == before


@pytest.mark.parametrize(
    ("kb_name", "shared_name", "colliding"),
    [
        ("admin:kb:textbooks", "textbooks", False),
        ("textbooks", "textbooks", True),
        ("synthetic", "synthetic", True),
    ],
    ids=["explicit-public-name", "bare-public-name-collision", "owned-name-wins-collision"],
)
def test_shared_textbook_and_owned_material_passages_use_their_explicit_export_maps(
    world, kb_name, shared_name, colliding
):
    metadata = world["root"] / "knowledge_bases" / shared_name / "metadata.json"
    metadata.parent.mkdir(parents=True)
    metadata.write_text(
        json.dumps(
            {
                "library_search_label": "synthetic-textbooks",
                "library_search_documents": {
                    "textbook.pdf": {"path": "textbook.pdf", "document_id": "current-textbook"}
                },
            }
        )
    )
    raw = metadata.parent / "raw/textbook.pdf"
    raw.parent.mkdir()
    raw.write_bytes(b"Synthetic shared textbook original")
    migration.add_document(
        migration.LibraryRegistry(world["service"]),
        "synthetic-textbooks",
        "current-textbook",
        False,
        [
            {
                "chunk_id": "current-textbook-paragraph",
                "text": "Synthetic shared textbook passage",
                "search_view": "Synthetic shared textbook passage",
                "source_digest": "textbook-digest",
                "file_name": "textbook.pdf",
                "page_index": 0,
                "page": 1,
                "page_label": "1",
                "section": None,
                "locator_kind": "page",
                "block_ids": [],
                "page_source": None,
                "alignment_score": None,
                "alignment_method": None,
                "reference_text": "",
            }
        ],
        [],
    )
    exported = world["root"].parent / "textbook-id-map.json"
    exported.write_text(
        json.dumps(
            {
                "format": "gradus-private-library-id-map",
                "version": 1,
                "library_label": "synthetic-textbooks",
                "mappings": [
                    {
                        "entity_kind": "document",
                        "old_id": "old-book" if colliding else "old-textbook",
                        "new_id": "current-textbook",
                    },
                    {
                        "entity_kind": "passage",
                        "old_id": "old-paragraph" if colliding else "old-textbook-paragraph",
                        "new_id": "current-textbook-paragraph",
                    },
                ],
            }
        )
    )
    with closing(sqlite3.connect(world["database"])) as db, db:
        if colliding:
            for table, columns in (
                ("messages", ("metadata_json", "events_json")),
                ("turn_events", ("metadata_json",)),
            ):
                for column in columns:
                    db.execute(
                        f"UPDATE {table} SET {column}="
                        f"replace(replace({column},'old-book','current-book'),"
                        "'old-paragraph','current-paragraph')"
                    )
        value = json.loads(db.execute("SELECT metadata_json FROM messages").fetchone()[0])
        value["sources"].append(
            {
                "type": "rag",
                "kb_name": kb_name,
                "document_key": "old-book" if colliding else "old-textbook",
                "chunk_id": "old-paragraph" if colliding else "old-textbook-paragraph",
            }
        )
        db.execute("UPDATE messages SET metadata_json=?", (json.dumps(value),))
    registered.migrate(
        world["root"],
        "synthetic-owner",
        world["inventory"],
        world["root"].parent / "registered-backup",
        apply=True,
        offline=True,
    )
    result = migration.migrate(
        world["root"],
        world["service"],
        world["backup"],
        ["synthetic-owner"],
        id_maps=[world["exported"], exported],
        apply=True,
    )
    assert result["source_references"] == result["passage_references"] == 7
    with closing(sqlite3.connect(world["database"])) as db:
        sources = json.loads(db.execute("SELECT metadata_json FROM messages").fetchone()[0])[
            "sources"
        ]
    assert sources[1]["document_id"] == "current-book"
    assert sources[1]["chunk_ids"] == ["current-paragraph"]
    owned = kb_name == "synthetic"
    assert sources[2] == {
        "type": "rag",
        "kb_name": kb_name,
        "document_id": "current-book" if owned else "current-textbook",
        "chunk_id": "current-paragraph" if owned else "current-textbook-paragraph",
    }


@pytest.mark.parametrize(
    "row",
    [
        {"document_id": "current-book", "document_key": "old-book"},
        {"document_id": "missing-book"},
        {"document_id": ""},
        {"type": "attachment"},
        {"attachment": {}},
        {"document_id": "current-book", "chunkId": "old-paragraph", "passage_id": "old-paragraph"},
        {"document_id": "current-book", "chunk_ids": "old-paragraph"},
        {"document_id": "current-book", "chunk_id": 1},
    ],
)
def test_malformed_or_unregistered_source_is_rejected_without_partial_changes(world, row):
    with closing(sqlite3.connect(world["database"])) as db, db:
        db.execute("UPDATE messages SET metadata_json=?", (json.dumps({"sources": [row]}),))
    before = snapshot(world["root"].parent)
    with pytest.raises(
        migration.MigrationError, match="conflicting|mapping|identity|registration|list"
    ):
        run(world, apply=True)
    assert snapshot(world["root"].parent) == before
