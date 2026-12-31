"""Offline migration acceptance tests using only synthetic stores."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
from types import SimpleNamespace

import pytest

from scripts.migrate.document_identity import Migration, MigrationError, main

OLD_CANDIDATE = "cand_ce6f587e9b9dd8cb"
NEW_CANDIDATE = "cand_e7ff5d6efec49986"
BOOK = {"kb_name": "admin:kb:books", "document_key": "unit/a.pdf", "unresolved": False}
SOURCE = {
    "id": "source-1",
    "kind": "file",
    "source_id": "unit/a.pdf",
    "label": "Synthetic",
    "metadata": {
        "kb_name": "admin:kb:books",
        "path": "unit/a.pdf",
        "documents": ["unit/a.pdf"],
        "course_draft_candidate": OLD_CANDIDATE,
    },
}


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value) + "\n", encoding="utf-8")


def read_json(path):
    return json.loads(path.read_bytes())


def snapshots(root):
    return {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def sql(path, statement, parameters=()):
    with closing(sqlite3.connect(path)) as db, db:
        return db.execute(statement, parameters).fetchall()


@pytest.fixture
def stores(tmp_path, monkeypatch):
    import socket

    def blocked(*args, **kwargs):
        pytest.fail("Migration attempted network access")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    root = tmp_path / "data"
    library = root / "knowledge_bases" / "books"
    write_json(
        library / "metadata.json",
        {
            "library_search_label": "synthetic-library",
            "library_search_documents": {
                "unit/a.pdf": {"document_id": "doc-a", "path": "unit/a.pdf"},
                "b.pdf": {"document_id": "doc-b", "path": "b.pdf"},
                "unknown.md": {"document_id": "doc-unknown", "path": "unknown.md"},
            },
        },
    )
    write_json(
        library.parent / "kb_config.json",
        {"knowledge_bases": {"books": {"tag_weights": {"preferred": 2.0, "note": 0.5}}}},
    )
    write_json(
        library / "doc_meta.json",
        {
            "unit/a.pdf": {"tags": ["preferred"], "bib": {"title": "Synthetic"}, "custom": 17},
            "doc-b": {"tags": ["note"], "bib": {"page_count": 12, "title": "Kept"}},
            "unknown.md": {"tags": ["preferred", "note"], "custom": 91},
        },
    )
    write_json(
        library / "parse_artifacts" / "source_pages.json",
        {
            "schema_version": 1,
            "pages": [
                {
                    "document_key": "unit/a.pdf",
                    "page_index": 0,
                    "page_count": 7,
                    "source_digest": "a" * 64,
                },
                {"document_key": "doc-b", "page_index": 0, "page_count": 12},
            ],
        },
    )
    write_json(
        library / "parse_artifacts" / "parse_signatures.json",
        {
            "documents": {
                "unit/a.pdf": {
                    "source_digest": "a" * 64,
                    "engine": "ovisocr",
                    "parser_signature": "synthetic",
                }
            }
        },
    )
    cache = library / ".library_search_service"
    write_json(
        cache / "p1b11d_tree_catalog.json",
        {
            "documents": [{"document_key": "unit/a.pdf", "min_page": 0, "max_page": 6}],
            "parser_signatures": {"unit/a.pdf": "synthetic"},
        },
    )
    cache_name = "p1b11d_document_catalog_" + hashlib.sha256(b"unit/a.pdf").hexdigest() + ".json"
    write_json(
        cache / cache_name,
        {
            "document_key": "unit/a.pdf",
            "document": {"document_key": "unit/a.pdf", "max_page": 6},
            "sections": [{"title": "Synthetic", "start_page": 0}],
        },
    )
    reading = root / "system" / "reading" / "positions.sqlite3"
    reading.parent.mkdir(parents=True)
    sql(
        reading,
        """CREATE TABLE reading_positions (
        user_id TEXT, kb_id TEXT, document_key TEXT, page INTEGER,
        read_at REAL, size INTEGER, sha256 TEXT,
        PRIMARY KEY(user_id, kb_id, document_key))""",
    )
    sql(
        reading,
        "INSERT INTO reading_positions VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("student", "admin:kb:books", "unit/a.pdf", 4, 123.0, 100, "a" * 64),
    )
    learning = (
        root
        / "users"
        / "student"
        / "user"
        / "workspace"
        / "learning"
        / "mastery"
        / "mastery.sqlite3"
    )
    learning.parent.mkdir(parents=True)
    with closing(sqlite3.connect(learning)) as db, db:
        db.executescript("""
            CREATE TABLE tm_courses (course_id TEXT PRIMARY KEY, books_json TEXT, revision INTEGER);
            CREATE TABLE mastery_paths (path_id TEXT PRIMARY KEY, state_json TEXT, revision INTEGER);
            CREATE TABLE tm_course_draft_versions (path_id TEXT, version INTEGER, snapshot_json TEXT,
                                                  PRIMARY KEY(path_id, version));
            CREATE TABLE tm_course_draft_choices (path_id TEXT, candidate_id TEXT, checked INTEGER,
                                                 updated_at REAL, PRIMARY KEY(path_id, candidate_id));
            CREATE TABLE tm_course_draft_jev (path_id TEXT, question_key TEXT, p REAL);
            CREATE TABLE tm_events (event_id TEXT PRIMARY KEY, schema TEXT, payload_json TEXT);
            CREATE TABLE tm_answer_exposures (
                id INTEGER PRIMARY KEY, event_id TEXT, kind TEXT, exercise_id TEXT DEFAULT '',
                document_key TEXT DEFAULT '', chapter_key TEXT, user_id TEXT,
                UNIQUE(event_id, kind, exercise_id, document_key, chapter_key));
            CREATE TABLE unrelated (key TEXT PRIMARY KEY, value BLOB) WITHOUT ROWID;
        """)
        db.execute("INSERT INTO tm_courses VALUES ('course', ?, 9)", (json.dumps([BOOK]),))
        db.execute(
            "INSERT INTO mastery_paths VALUES ('path', ?, 3)",
            (
                json.dumps(
                    {"topic": {"sources": [SOURCE]}, "name": "Synthetic", "books": ["b.pdf"]}
                ),
            ),
        )
        db.execute(
            "INSERT INTO tm_course_draft_versions VALUES ('path', 2, ?)",
            (json.dumps({"name": "Historic", "sources": [SOURCE]}),),
        )
        db.executemany(
            "INSERT INTO tm_course_draft_choices VALUES ('path', ?, ?, 42)",
            [(OLD_CANDIDATE, 0), ("__pending_first_build_attach__", 1)],
        )
        db.execute("INSERT INTO tm_course_draft_jev VALUES ('path', 'question-hash', 0.75)")
        db.execute(
            "INSERT INTO tm_events VALUES ('event', 'tm.learning_event.v5', ?)",
            (
                json.dumps(
                    {
                        "kind": "chapter_answers_seen",
                        "document_key": "unit/a.pdf",
                        "chapter_key": "chapter",
                    }
                ),
            ),
        )
        db.execute("""INSERT INTO tm_answer_exposures
            (event_id, kind, document_key, chapter_key, user_id)
            VALUES ('event', 'chapter_answers_seen', 'unit/a.pdf', 'chapter', 'student')""")
        db.execute("""INSERT INTO tm_answer_exposures (event_id, kind, exercise_id, user_id)
            VALUES ('other', 'answer_shown', 'exercise', 'student')""")
        db.execute("INSERT INTO unrelated VALUES ('keep', x'1234')")
    return SimpleNamespace(
        root=root,
        library=library,
        reading=reading,
        learning=learning,
        backup=tmp_path / "backup",
        cache_name=cache_name,
    )


def arguments(stores, *extra):
    return ["--data-root", str(stores.root), "--account-id", "student", *extra]


def test_preview_is_read_only_and_reports_counts(stores, capsys):
    before = snapshots(stores.root)
    assert main(arguments(stores)) == 0
    assert snapshots(stores.root) == before
    assert not stores.backup.exists()
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    by_kind = {row["kind"]: row for row in rows if "kind" in row}
    assert by_kind["reading_positions"]["changed"] == 1
    assert by_kind["tm_answer_exposures"]["changed"] == 1
    assert by_kind["tm_courses"]["changed"] == 1
    assert by_kind["tm_course_draft_choices"]["changed"] == 1
    assert by_kind["doc_meta"]["changed"] == 2
    assert all(row["before"] == row["after"] for row in by_kind.values())
    assert rows[-1] == {"mode": "preview", "files_changed": 7}


def test_apply_preserves_reading_position_and_current_reader_opens_it(stores, monkeypatch):
    from deeptutor.multi_user import paths
    from deeptutor.services.kb_catalog.reading import ReadingPosition, ReadingPositions

    assert main(arguments(stores, "--apply", "--backup-dir", str(stores.backup))) == 0
    assert sql(stores.reading, "SELECT * FROM reading_positions") == [
        ("student", "admin:kb:books", "doc-a", 4, 123.0, 100, "a" * 64)
    ]
    assert [row[1] for row in sql(stores.reading, "PRAGMA table_info(reading_positions)")][
        2
    ] == "document_id"
    monkeypatch.setattr(paths, "SYSTEM_ROOT", stores.root / "system")
    item = SimpleNamespace(kb_id="admin:kb:books", document_id="doc-a", size=100, sha256="a" * 64)
    assert ReadingPositions(user_id="student", is_admin=False).of(item) == ReadingPosition(4, 123.0)


def test_metadata_weights_and_measured_page_counts_use_registered_ids(stores):
    from deeptutor.services.rag.doc_meta_page_count import DocMetaPageCount
    from deeptutor.services.rag.doc_weights import doc_multipliers

    assert main(arguments(stores, "--apply", "--backup-dir", str(stores.backup))) == 0
    assert read_json(stores.library / "doc_meta.json") == {
        "doc-a": {
            "tags": ["preferred"],
            "bib": {"title": "Synthetic", "page_count": 7},
            "custom": 17,
            "sha256": "a" * 64,
        },
        "doc-b": {"tags": ["note"], "bib": {"page_count": 12, "title": "Kept"}},
        "doc-unknown": {"tags": ["preferred", "note"], "custom": 91},
    }
    assert doc_multipliers(stores.library) == {"doc-a": 2.0, "doc-b": 0.5}
    assert DocMetaPageCount.page_count_of(DocMetaPageCount.read(stores.library)["doc-a"]) == 7


def test_parse_artifacts_and_catalog_cache_keep_all_other_fields(stores):
    assert main(arguments(stores, "--apply", "--backup-dir", str(stores.backup))) == 0
    artifacts = stores.library / "parse_artifacts"
    assert read_json(artifacts / "source_pages.json") == {
        "schema_version": 1,
        "pages": [
            {"document_key": "doc-a", "page_index": 0, "page_count": 7, "source_digest": "a" * 64},
            {"document_key": "doc-b", "page_index": 0, "page_count": 12},
        ],
    }
    assert read_json(artifacts / "parse_signatures.json") == {
        "documents": {
            "doc-a": {
                "source_digest": "a" * 64,
                "engine": "ovisocr",
                "parser_signature": "synthetic",
            }
        }
    }
    cache = stores.library / ".library_search_service"
    assert read_json(cache / "p1b11d_tree_catalog.json") == {
        "documents": [{"document_key": "doc-a", "min_page": 0, "max_page": 6}],
        "parser_signatures": {"doc-a": "synthetic"},
    }
    new_name = "p1b11d_document_catalog_" + hashlib.sha256(b"doc-a").hexdigest() + ".json"
    assert not (cache / stores.cache_name).exists()
    assert read_json(cache / new_name) == {
        "document_key": "doc-a",
        "document": {"document_key": "doc-a", "max_page": 6},
        "sections": [{"title": "Synthetic", "start_page": 0}],
    }


def test_courses_paths_snapshots_choices_events_and_exposures_are_readable(stores):
    from deeptutor.learning.course_books import CourseBooks
    from deeptutor.learning.teaching_repository import TeachingRepository

    assert main(arguments(stores, "--apply", "--backup-dir", str(stores.backup))) == 0
    books, revision = sql(stores.learning, "SELECT books_json, revision FROM tm_courses")[0]
    assert json.loads(books) == [
        {"kb_name": "admin:kb:books", "document_id": "doc-a", "unresolved": False}
    ]
    assert CourseBooks.resolve(json.loads(books)) == [
        {"kb_name": "admin:kb:books", "document_id": "doc-a", "unresolved": False}
    ]
    assert revision == 9
    expected_source = {
        **SOURCE,
        "source_id": "doc-a",
        "metadata": {
            **SOURCE["metadata"],
            "documents": ["doc-a"],
            "course_draft_candidate": NEW_CANDIDATE,
        },
    }
    state, revision = sql(stores.learning, "SELECT state_json, revision FROM mastery_paths")[0]
    assert json.loads(state) == {
        "topic": {"sources": [expected_source]},
        "name": "Synthetic",
        "books": [{"kb_name": None, "document_id": "doc-b", "unresolved": True}],
    }
    assert revision == 3
    snapshot = sql(stores.learning, "SELECT snapshot_json FROM tm_course_draft_versions")[0][0]
    assert json.loads(snapshot) == {"name": "Historic", "sources": [expected_source]}
    assert sql(
        stores.learning,
        "SELECT candidate_id, checked, updated_at FROM tm_course_draft_choices ORDER BY candidate_id",
    ) == [("__pending_first_build_attach__", 1, 42.0), (NEW_CANDIDATE, 0, 42.0)]
    assert sql(stores.learning, "SELECT * FROM tm_course_draft_jev") == [
        ("path", "question-hash", 0.75)
    ]
    schema, payload = sql(stores.learning, "SELECT schema, payload_json FROM tm_events")[0]
    assert schema == "tm.learning_event.v6"
    assert json.loads(payload) == {
        "kind": "chapter_answers_seen",
        "document_id": "doc-a",
        "chapter_key": "chapter",
    }
    with closing(sqlite3.connect(stores.learning)) as db:
        assert TeachingRepository(db).answers_seen_chapters(user_id="student") == {
            ("doc-a", "chapter")
        }
        assert TeachingRepository(db).answer_shown_exercise_ids(user_id="student") == {"exercise"}
    assert sql(stores.learning, "SELECT * FROM unrelated") == [("keep", b"\x12\x34")]


def test_all_backups_exist_before_any_publish_and_restore_original_bytes(stores, monkeypatch):
    import scripts.migrate.document_identity as module

    before = snapshots(stores.root)
    replace = module.os.replace
    seen = []

    def checked_replace(source, target):
        if Path(target).is_relative_to(stores.root):
            backups = snapshots(stores.backup)
            assert len(backups) == 7
            assert all(data == before[path] for path, data in backups.items())
            seen.append(Path(target))
        replace(source, target)

    monkeypatch.setattr(module.os, "replace", checked_replace)
    assert main(arguments(stores, "--apply", "--backup-dir", str(stores.backup))) == 0
    assert len(seen) == 7
    for relative, data in snapshots(stores.backup).items():
        target = stores.root / relative
        shutil.copyfile(stores.backup / relative, target)
        assert target.read_bytes() == data == before[relative]
    assert all((stores.root / relative).read_bytes() == data for relative, data in before.items())


@pytest.mark.parametrize(
    "failure", ["missing", "ambiguous", "missing-library", "candidate", "outside-account"]
)
def test_unresolved_references_abort_every_store_without_writes(stores, failure, capsys):
    metadata = read_json(stores.library / "metadata.json")
    if failure == "missing":
        del metadata["library_search_documents"]["unit/a.pdf"]
    elif failure == "ambiguous":
        metadata["library_search_documents"]["alias"] = {
            "document_id": "doc-other",
            "path": "unit/a.pdf",
        }
    elif failure == "missing-library":
        sql(stores.reading, "UPDATE reading_positions SET kb_id='admin:kb:absent'")
    elif failure == "candidate":
        sql(
            stores.learning,
            "UPDATE tm_course_draft_choices SET candidate_id='cand-missing' WHERE candidate_id=?",
            (OLD_CANDIDATE,),
        )
    else:
        sql(stores.reading, "UPDATE reading_positions SET user_id='outside'")
    write_json(stores.library / "metadata.json", metadata)
    before = snapshots(stores.root)
    assert main(arguments(stores, "--apply", "--backup-dir", str(stores.backup))) == 1
    assert snapshots(stores.root) == before
    assert not stores.backup.exists()
    error = capsys.readouterr().err
    if failure != "outside-account":
        assert "storage=" in error and "library=" in error and "unresolved_or_ambiguous=" in error
    else:
        assert "outside the explicit scope" in error
    assert "Synthetic" not in error


def test_registered_entries_are_not_damaged_by_a_later_preview_or_apply(stores):
    assert main(arguments(stores, "--apply", "--backup-dir", str(stores.backup))) == 0
    before = snapshots(stores.root)
    assert main(arguments(stores)) == 0
    assert (
        main(arguments(stores, "--apply", "--backup-dir", str(stores.backup.parent / "second")))
        == 0
    )
    assert snapshots(stores.root) == before


@pytest.mark.parametrize("backup", ["inside", "existing", "ancestor"])
def test_invalid_backup_locations_do_not_modify_data(stores, backup):
    directory = {
        "inside": stores.root / "backup",
        "existing": stores.backup,
        "ancestor": stores.root.parent,
    }[backup]
    if backup == "existing":
        directory.mkdir()
    before = snapshots(stores.root)
    assert main(arguments(stores, "--apply", "--backup-dir", str(directory))) == 1
    assert snapshots(stores.root) == before


def test_nonempty_sqlite_log_requires_checkpoint_without_writes(stores, capsys):
    Path(str(stores.reading) + "-wal").write_bytes(b"synthetic unfinished log")
    before = snapshots(stores.root)
    assert main(arguments(stores)) == 1
    assert snapshots(stores.root) == before
    assert "checkpoint" in capsys.readouterr().err


def test_count_mismatch_is_a_hard_failure(stores):
    migration = Migration(stores.root, ["student"], [])
    with pytest.raises(MigrationError, match="Count mismatch"):
        migration.report("synthetic", 2, 1, 1)


def test_cli_requires_explicit_scope_and_backup(stores, capsys):
    for args in (["--data-root", str(stores.root)], arguments(stores, "--apply")):
        with pytest.raises(SystemExit) as error:
            main(args)
        assert error.value.code == 2
    with pytest.raises(SystemExit) as error:
        main(["--help"])
    assert error.value.code == 0
    assert "Stop the backend and all services" in capsys.readouterr().out


def test_pdf_measurements_use_existing_rules_and_record_real_digest(stores):
    from tests._support.pdf_fixtures import PDFBuilder

    pdf = PDFBuilder()
    for _ in range(3):
        pdf.add_page().text((60, 60), "Synthetic page")
    raw = stores.library / "raw" / "unit" / "a.pdf"
    raw.parent.mkdir(parents=True)
    pdf.write(raw)
    assert main(arguments(stores, "--apply", "--backup-dir", str(stores.backup))) == 0
    entry = read_json(stores.library / "doc_meta.json")["doc-a"]
    assert entry == {
        "tags": ["preferred"],
        "custom": 17,
        "bib": {"title": "Synthetic", "page_count": 3, "has_text_layer": True},
        "sha256": hashlib.sha256(raw.read_bytes()).hexdigest(),
    }


@pytest.mark.parametrize("cached_count", [None, 8])
def test_page_count_falls_back_only_to_existing_exact_signature_cache(stores, cached_count):
    from deeptutor.services.rag.tm_blocks.cache import TmBlocksCache
    from deeptutor.services.rag.tm_blocks.models import TmBlocksDocument

    artifacts = stores.library / "parse_artifacts"
    payload = read_json(artifacts / "source_pages.json")
    payload["pages"] = []
    write_json(artifacts / "source_pages.json", payload)
    cache = TmBlocksCache(stores.root / "parse_cache")
    cache.store(
        TmBlocksDocument(
            adapter={"name": "ovisocr", "version": "3"},
            source={
                "source_hash": "a" * 64,
                "parser_signature": "synthetic",
                "engine": "ovisocr",
                "file_name": "a.pdf",
            },
            locator_kind="page",
            page_count=cached_count,
            derivations={"search_view": {"name": "search_view", "version": "1"}},
        )
    )
    before = snapshots(stores.root / "parse_cache")
    assert main(arguments(stores, "--apply", "--backup-dir", str(stores.backup))) == 0
    entry = read_json(stores.library / "doc_meta.json")["doc-a"]
    expected = {"title": "Synthetic"}
    if cached_count:
        expected["page_count"] = 8
    assert entry["bib"] == expected
    assert entry.get("sha256") == ("a" * 64 if cached_count else None)
    assert snapshots(stores.root / "parse_cache") == before


@pytest.mark.parametrize(
    "failure",
    [
        "invalid-registry",
        "invalid-path",
        "invalid-account",
        "symlink",
        "meta-collision",
        "db-collision",
        "conflicting-fields",
        "cache-destination",
    ],
)
def test_invalid_inputs_and_collisions_fail_before_backup(stores, failure, capsys):
    args = arguments(stores, "--apply", "--backup-dir", str(stores.backup))
    if failure in {"invalid-registry", "invalid-path"}:
        path = stores.library / "metadata.json"
        value = read_json(path)
        if failure == "invalid-registry":
            value["library_search_documents"] = []
        else:
            value["library_search_documents"]["unit/a.pdf"]["path"] = "../outside.pdf"
        write_json(path, value)
    elif failure == "invalid-account":
        args[3] = "../outside"
    elif failure == "symlink":
        (stores.library / "raw").symlink_to(stores.library, target_is_directory=True)
    elif failure == "meta-collision":
        path = stores.library / "doc_meta.json"
        value = read_json(path)
        value["doc-a"] = {"tags": []}
        write_json(path, value)
    elif failure == "db-collision":
        sql(
            stores.reading,
            "INSERT INTO reading_positions VALUES ('student', 'admin:kb:books', 'doc-a', 2, 1, 100, '')",
        )
    elif failure == "conflicting-fields":
        sql(
            stores.learning,
            "UPDATE tm_courses SET books_json=?",
            (json.dumps([{**BOOK, "document_id": "doc-a"}]),),
        )
    else:
        new_name = "p1b11d_document_catalog_" + hashlib.sha256(b"doc-a").hexdigest() + ".json"
        shutil.copyfile(
            stores.library / ".library_search_service" / stores.cache_name,
            stores.library / ".library_search_service" / new_name,
        )
    before = snapshots(stores.root)
    assert main(args) == 1
    assert snapshots(stores.root) == before
    assert not stores.backup.exists()
    assert capsys.readouterr().err.strip()


def test_unrelated_table_count_change_aborts_the_entire_audit(stores, capsys):
    with closing(sqlite3.connect(stores.learning)) as db, db:
        db.executescript("""
            CREATE TRIGGER synthetic_count_change AFTER UPDATE ON tm_courses BEGIN
                DELETE FROM unrelated;
            END;
        """)
    before = snapshots(stores.root)
    assert main(arguments(stores, "--apply", "--backup-dir", str(stores.backup))) == 1
    assert snapshots(stores.root) == before
    assert not stores.backup.exists()
    assert "Count mismatch" in capsys.readouterr().err


def test_source_change_before_backup_stops_publication(stores):
    migration = Migration(stores.root, ["student"], [])
    migration.audit()
    before = snapshots(stores.root)
    stores.reading.write_bytes(b"synthetic concurrent writer")
    with pytest.raises(MigrationError, match="source changed"):
        migration.apply(stores.backup)
    assert stores.reading.read_bytes() == b"synthetic concurrent writer"
    assert (stores.library / "doc_meta.json").read_bytes() == before[
        Path("knowledge_bases/books/doc_meta.json")
    ]


def test_io_failure_during_publication_leaves_original_bytes_in_backup(stores, monkeypatch):
    import scripts.migrate.document_identity as module

    before = snapshots(stores.root)
    replace = module.os.replace

    def fail_on_data(source, target):
        if Path(target).is_relative_to(stores.root):
            raise OSError("synthetic publication failure")
        replace(source, target)

    monkeypatch.setattr(module.os, "replace", fail_on_data)
    assert main(arguments(stores, "--apply", "--backup-dir", str(stores.backup))) == 1
    assert snapshots(stores.root) == before
    backup = snapshots(stores.backup)
    assert len(backup) == 7
    assert all(data == before[path] for path, data in backup.items())


def test_stale_parse_measurement_does_not_invent_current_file_length(stores):
    raw = stores.library / "raw" / "unit" / "a.pdf"
    raw.parent.mkdir(parents=True)
    raw.write_bytes(b"synthetic unreadable replacement")
    assert main(arguments(stores, "--apply", "--backup-dir", str(stores.backup))) == 0
    entry = read_json(stores.library / "doc_meta.json")["doc-a"]
    assert entry == {"tags": ["preferred"], "bib": {"title": "Synthetic"}, "custom": 17}


def test_ordinary_and_shared_admin_scopes_use_existing_path_layout(stores):
    private = stores.root / "users" / "student" / "knowledge_bases" / "private"
    write_json(
        private / "metadata.json",
        {
            "library_search_documents": {
                "notes.md": {"document_id": "doc-notes", "path": "notes.md"}
            }
        },
    )
    write_json(private / "doc_meta.json", {"notes.md": {"tags": ["personal"]}})
    sql(
        stores.reading,
        "INSERT INTO reading_positions VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("student", "user:kb:private", "notes.md", 1, 33.0, 5, ""),
    )
    sql(
        stores.reading,
        "INSERT INTO reading_positions VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("admin-one", "admin:kb:books", "b.pdf", 3, 33.0, 7, ""),
    )
    shared_learning = stores.root / "user" / "workspace" / "learning" / "mastery.sqlite3"
    shared_learning.parent.mkdir(parents=True)
    shutil.copyfile(stores.learning, shared_learning)
    assert (
        main(
            arguments(
                stores,
                "--admin-account-id",
                "admin-one",
                "--admin-account-id",
                "admin-two",
                "--apply",
                "--backup-dir",
                str(stores.backup),
            )
        )
        == 0
    )
    assert read_json(private / "doc_meta.json") == {"doc-notes": {"tags": ["personal"]}}
    assert sql(
        stores.reading, "SELECT document_id FROM reading_positions ORDER BY user_id, page"
    ) == [("doc-b",), ("doc-notes",), ("doc-a",)]
    assert json.loads(sql(shared_learning, "SELECT books_json FROM tm_courses")[0][0])[0] == {
        "kb_name": "admin:kb:books",
        "document_id": "doc-a",
        "unresolved": False,
    }
    assert (stores.backup / shared_learning.relative_to(stores.root)).read_bytes()


def test_minimal_selected_layout_does_not_create_missing_stores(tmp_path):
    root = tmp_path / "selected-data"
    root.mkdir()
    library = root / "knowledge_bases" / "empty"
    write_json(library / "metadata.json", {"library_search_documents": {}})
    before = snapshots(root)
    assert main(["--data-root", str(root), "--account-id", "student"]) == 0
    assert snapshots(root) == before


def test_selected_store_cannot_escape_data_root(stores):
    migration = Migration(stores.root, ["student"], [])
    with pytest.raises(MigrationError, match="leaves the data root"):
        migration.checked(stores.root.parent / "outside")


def test_normalized_topic_source_projection_preserves_row_identity_and_metadata(stores):
    from deeptutor.learning.path_repository import PathRepository

    with closing(sqlite3.connect(stores.learning)) as db, db:
        db.execute("""CREATE TABLE mastery_topic_sources (
            source_id TEXT PRIMARY KEY, path_id TEXT, kind TEXT, external_id TEXT,
            label TEXT, excerpt TEXT, position INTEGER, available INTEGER,
            metadata_json TEXT, created_at REAL)""")
        db.execute(
            "INSERT INTO mastery_topic_sources VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "source-1",
                "path",
                "file",
                "unit/a.pdf",
                "Synthetic",
                "Synthetic excerpt",
                2,
                1,
                json.dumps(SOURCE["metadata"]),
                11.0,
            ),
        )
    assert main(arguments(stores, "--apply", "--backup-dir", str(stores.backup))) == 0
    expected_metadata = {
        **SOURCE["metadata"],
        "documents": ["doc-a"],
        "course_draft_candidate": NEW_CANDIDATE,
    }
    row = sql(stores.learning, "SELECT * FROM mastery_topic_sources")[0]
    assert row[:8] == ("source-1", "path", "file", "doc-a", "Synthetic", "Synthetic excerpt", 2, 1)
    assert json.loads(row[8]) == expected_metadata
    assert row[9] == 11.0
    with closing(sqlite3.connect(stores.learning)) as db:
        db.row_factory = sqlite3.Row
        rows = PathRepository(db).path_topic_sources_select_topic_sources(("path",)).fetchall()
        assert rows[0]["external_id"] == "doc-a"
        assert json.loads(rows[0]["metadata_json"]) == expected_metadata


def test_pending_source_preview_keeps_candidate_choices_and_library_inventories(stores):
    preview = {
        "add": [SOURCE],
        "remove": [],
        "candidates": [{"candidate_id": OLD_CANDIDATE, "checked": False}],
        "affected_candidates": [OLD_CANDIDATE],
        "base_revision": 3,
        "inventory": {
            "kind": "knowledge_base",
            "source_id": "admin:kb:books",
            "metadata": {"documents": ["b.pdf"], "documents_omitted": 0},
        },
    }
    with closing(sqlite3.connect(stores.learning)) as db, db:
        db.execute("""CREATE TABLE mastery_events (
            id INTEGER PRIMARY KEY, path_id TEXT, revision INTEGER,
            event_type TEXT, payload_json TEXT, created_at REAL)""")
        db.execute(
            "INSERT INTO mastery_events VALUES (4, 'path', 3, 'topic.sources_previewed', ?, 8.0)",
            (json.dumps(preview),),
        )
    assert main(arguments(stores, "--apply", "--backup-dir", str(stores.backup))) == 0
    row = sql(stores.learning, "SELECT * FROM mastery_events")[0]
    assert row[:4] == (4, "path", 3, "topic.sources_previewed")
    assert row[5] == 8.0
    expected_source = {
        **SOURCE,
        "source_id": "doc-a",
        "metadata": {
            **SOURCE["metadata"],
            "documents": ["doc-a"],
            "course_draft_candidate": NEW_CANDIDATE,
        },
    }
    assert json.loads(row[4]) == {
        **preview,
        "add": [expected_source],
        "candidates": [{"candidate_id": NEW_CANDIDATE, "checked": False}],
        "affected_candidates": [NEW_CANDIDATE],
        "inventory": {
            "kind": "knowledge_base",
            "source_id": "admin:kb:books",
            "metadata": {"documents": ["doc-b"], "documents_omitted": 0},
        },
    }


def test_course_proposal_bibliography_is_migrated_without_reopening_proposal(stores):
    with closing(sqlite3.connect(stores.learning)) as db, db:
        db.execute("""CREATE TABLE tm_course_proposals (
            proposal_id TEXT PRIMARY KEY, status TEXT, payload_json TEXT, jev_json TEXT)""")
        db.execute(
            "INSERT INTO tm_course_proposals VALUES ('proposal', 'dismissed', ?, '{}')",
            (json.dumps({"candidates": [{"course_id": "course", "books": [BOOK]}]}),),
        )
    assert main(arguments(stores, "--apply", "--backup-dir", str(stores.backup))) == 0
    identity, status, payload, jev = sql(stores.learning, "SELECT * FROM tm_course_proposals")[0]
    assert (identity, status, jev) == ("proposal", "dismissed", "{}")
    assert json.loads(payload) == {
        "candidates": [
            {
                "course_id": "course",
                "books": [
                    {"kb_name": "admin:kb:books", "document_id": "doc-a", "unresolved": False}
                ],
            }
        ]
    }


def test_explicit_foreign_library_reference_uses_only_its_selected_registry(stores):
    other = stores.root / "users" / "other" / "knowledge_bases" / "shared"
    write_json(
        other / "metadata.json",
        {
            "library_search_documents": {
                "shared.pdf": {"document_id": "doc-shared", "path": "shared.pdf"}
            }
        },
    )
    sql(
        stores.learning,
        "UPDATE tm_courses SET books_json=?",
        (
            json.dumps(
                [
                    {
                        "kb_name": "account:other:kb:shared",
                        "document_key": "shared.pdf",
                        "unresolved": False,
                    }
                ]
            ),
        ),
    )
    assert (
        main(
            arguments(
                stores,
                "--account-id",
                "other",
                "--apply",
                "--backup-dir",
                str(stores.backup),
            )
        )
        == 0
    )
    assert json.loads(sql(stores.learning, "SELECT books_json FROM tm_courses")[0][0]) == [
        {
            "kb_name": "account:other:kb:shared",
            "document_id": "doc-shared",
            "unresolved": False,
        }
    ]
