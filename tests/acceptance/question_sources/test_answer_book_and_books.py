"""A source's separate answer book, its additive schema column, and the book list the registration form offers."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from pathlib import Path
import sqlite3

from tests.acceptance.question_sources.published_books import publish_book

BASE = "/api/question-bank"


def _textbook(**extra):
    return {"name": "SYNTH algebra", "kind": "textbook", "kb_name": "synth-kb", "document_key": "synth-book.pdf", **extra}


def test_answer_book_is_optional_saved_and_cleared(admin_api) -> None:
    client = admin_api()
    plain = client.post(f"{BASE}/sources", json=_textbook()).json()["source"]
    assert plain["solution_kb_name"] is None and plain["solution_document_key"] is None

    source = client.post(
        f"{BASE}/sources",
        json=_textbook(solution_kb_name="synth-kb", solution_document_key="synth-solutions.pdf"),
    ).json()["source"]
    assert (source["solution_kb_name"], source["solution_document_key"]) == ("synth-kb", "synth-solutions.pdf")

    # An edit that does not mention the answer book keeps it; empty strings clear it.
    kept = client.put(f"{BASE}/sources/{source['source_id']}", json={"edition": "4"}).json()["source"]
    assert kept["solution_document_key"] == "synth-solutions.pdf"
    cleared = client.put(
        f"{BASE}/sources/{source['source_id']}", json={"solution_kb_name": "", "solution_document_key": ""}
    ).json()["source"]
    assert cleared["solution_kb_name"] is None and cleared["solution_document_key"] is None


def test_answer_page_ranges_are_admin_editable_and_validated(admin_api) -> None:
    client = admin_api()
    plain = client.post(f"{BASE}/sources", json=_textbook()).json()["source"]
    assert plain["answer_page_index_ranges"] == []
    assert "answer_page_index_ranges_json" not in plain
    created = client.post(f"{BASE}/sources", json=_textbook(answer_page_index_ranges=[[310, 320], [300, 309]]))
    assert created.status_code == 201
    source = created.json()["source"]
    assert source["answer_page_index_ranges"] == [[300, 320]]
    url = f"{BASE}/sources/{source['source_id']}"
    assert client.put(url, json={"edition": "4"}).json()["source"]["answer_page_index_ranges"] == [[300, 320]]
    updated = client.put(url, json={"answer_page_index_ranges": [[1, 2]]}).json()["source"]
    assert updated["answer_page_index_ranges"] == [[1, 2]]
    for bad in ([[5, 4]], [[-1, 0]], [[1, 2, 3]], "1-2"):
        response = client.put(url, json={"answer_page_index_ranges": bad})
        assert response.status_code == 422, bad
    assert client.put(url, json={"answer_page_index_ranges": []}).json()["source"]["answer_page_index_ranges"] == []


def test_moving_a_source_to_another_book_clears_its_answer_pages_and_chapter_spans(admin_api) -> None:
    client = admin_api()
    source = client.post(f"{BASE}/sources", json=_textbook(answer_page_index_ranges=[[300, 320]])).json()["source"]
    url = f"{BASE}/sources/{source['source_id']}"
    store = client.store
    store.set_chapter_spans(source["source_id"], {"ch1": (1, 9)})
    same = client.put(url, json={"document_key": "synth-book.pdf", "edition": "5"}).json()["source"]
    assert same["answer_page_index_ranges"] == [[300, 320]]
    assert store.chapter_spans([source["source_id"]]) == {(source["source_id"], "ch1"): (1, 9)}
    moved = client.put(url, json={"document_key": "synth-other.pdf"}).json()["source"]
    assert moved["answer_page_index_ranges"] == []
    assert store.chapter_spans([source["source_id"]]) == {}
    store.set_chapter_spans(source["source_id"], {"ch1": (1, 9)})
    again = client.put(
        url, json={"kb_name": "synth-kb-2", "answer_page_index_ranges": [[10, 12]]}
    ).json()["source"]
    assert again["answer_page_index_ranges"] == [[10, 12]]  # new pages given in the same request are kept
    assert store.chapter_spans([source["source_id"]]) == {}


def test_an_older_bank_gains_the_answer_book_columns_without_touching_rows(tmp_path: Path) -> None:
    db = tmp_path / "old.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE qb_sources (source_id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,"
            " subject TEXT NOT NULL DEFAULT '', kb_name TEXT, document_key TEXT, edition TEXT NOT NULL DEFAULT '',"
            " url TEXT NOT NULL DEFAULT '', adapter TEXT NOT NULL DEFAULT '', license TEXT NOT NULL DEFAULT '',"
            " attribution TEXT NOT NULL DEFAULT '', display_mode TEXT NOT NULL DEFAULT 'original',"
            " enabled INTEGER NOT NULL DEFAULT 0, owner_user_id TEXT,"
            " import_status TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, updated_at REAL NOT NULL)"
        )
        conn.execute(
            "INSERT INTO qb_sources (source_id, name, kind, kb_name, document_key, created_at, updated_at)"
            " VALUES ('synth-old', 'SYNTH old', 'textbook', 'synth-kb', 'synth-book.pdf', 1, 1)"
        )
    from deeptutor.learning.qbank.schema import ensure_schema
    from deeptutor.learning.qbank.store import QuestionBankStore

    for _ in range(2):  # running it again changes nothing
        with sqlite3.connect(db) as conn:
            ensure_schema(conn)
    store = QuestionBankStore(db)
    row = store.get_source("synth-old")
    assert row["document_key"] == "synth-book.pdf"
    assert row["solution_kb_name"] is None and row["solution_document_key"] is None


class _Library:
    """A stand-in for the administrator's knowledge-base manager over a temporary folder."""

    def __init__(self, root: Path, names: list[str]) -> None:
        self.root, self.names = root, names

    def list_knowledge_bases(self) -> list[str]:
        return self.names

    def get_knowledge_base_path(self, name: str) -> Path:
        return self.root / name


def test_book_list_uses_published_metadata_and_falls_back_to_the_file_name(
    admin_api, tmp_path: Path, monkeypatch
) -> None:
    from deeptutor.api.routers import question_bank

    root = tmp_path / "kbs"
    for kb, files in (
        ("synth-kb", ["SYNTH Algebra 4th edition.pdf", "sub/synth-notes.pdf", "SYNTH Analysis 2nd edition.pdf"]),
        ("synth-kb-2", ["线性代数（第3版）.pdf"]),
    ):
        for name in files:
            path = root / kb / "raw" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("SYNTH placeholder", encoding="utf-8")
    # The record is published by the real pipeline (extraction measures the file, merge carries it, publish
    # writes it), not hand-written into doc_meta.json: that is the only way the bound is reachable in production.
    bib = publish_book(root, "synth-kb", "SYNTH Analysis 2nd edition.pdf", pages=420)
    assert bib["page_count"] == 420
    (root / "synth-empty").mkdir()
    monkeypatch.setattr(question_bank, "_kb_manager", lambda: _Library(root, ["synth-kb", "synth-kb-2", "synth-empty"]))

    books = admin_api().get(f"{BASE}/books").json()["books"]
    by_key = {(b["kb_name"], b["document_key"]): b for b in books}
    assert by_key[("synth-kb", "SYNTH Algebra 4th edition.pdf")] == {
        "kb_name": "synth-kb", "document_key": "SYNTH Algebra 4th edition.pdf", "title": "SYNTH Algebra", "edition": "4",
        "authors": [], "authors_et_al": False, "page_count": None,
    }
    published = by_key[("synth-kb", "SYNTH Analysis 2nd edition.pdf")]
    assert published["title"] == "SYNTH Analysis"
    assert published["edition"] == "2"
    # The measured length bounds the page ranges the form accepts; a book without a record has no bound.
    assert published["page_count"] == 420
    assert by_key[("synth-kb", "sub/synth-notes.pdf")]["page_count"] is None
    assert by_key[("synth-kb-2", "线性代数（第3版）.pdf")]["edition"] == "3"
    assert by_key[("synth-kb-2", "线性代数（第3版）.pdf")]["page_count"] is None
    assert len(books) == 4


def test_book_entry_includes_authors_and_et_al() -> None:
    from deeptutor.api.routers.question_bank import _book_entry

    entry = _book_entry(
        "synth-kb",
        "synth-book.pdf",
        {"title": "SYNTH Algebra", "authors": ["Alice", "Bob", "Carol", "Dave"]},
    )
    assert entry["authors"] == ["Alice", "Bob", "Carol"]
    assert entry["authors_et_al"] is True

    manual = _book_entry(
        "synth-kb",
        "synth-manual.pdf",
        {"title": "SYNTH Manual", "kind": "manual", "authors": ["Alice"]},
    )
    assert manual["authors"] == []
    assert manual["authors_et_al"] is False


def test_book_list_is_for_administrators_only(admin_api) -> None:
    assert admin_api(role="user").get(f"{BASE}/books").status_code == 403


def test_answer_book_needs_both_parts_differs_from_the_question_book_and_needs_a_book_kind(admin_api) -> None:
    client = admin_api()
    half = client.post(f"{BASE}/sources", json=_textbook(solution_kb_name="synth-kb"))
    assert half.json()["detail"]["code"] == "incomplete_answer_book"
    same = client.post(f"{BASE}/sources", json=_textbook(solution_kb_name="synth-kb", solution_document_key="synth-book.pdf"))
    assert same.json()["detail"]["code"] == "answer_book_is_question_book"

    # A kind without books keeps no answer book, on create and when an edit switches the kind.
    exam = client.post(
        f"{BASE}/sources",
        json={"name": "SYNTH exam", "kind": "final_exam", "solution_kb_name": "synth-kb", "solution_document_key": "x.pdf"},
    ).json()["source"]
    assert exam["solution_kb_name"] is None and exam["solution_document_key"] is None
    book = client.post(
        f"{BASE}/sources", json=_textbook(solution_kb_name="synth-kb", solution_document_key="synth-solutions.pdf")
    ).json()["source"]
    switched = client.put(f"{BASE}/sources/{book['source_id']}", json={"kind": "final_exam"}).json()["source"]
    assert switched["solution_kb_name"] is None and switched["solution_document_key"] is None

    # Moving the question book onto the answer book is refused.
    book = client.post(
        f"{BASE}/sources", json=_textbook(solution_kb_name="synth-kb", solution_document_key="synth-solutions.pdf")
    ).json()["source"]
    moved = client.put(f"{BASE}/sources/{book['source_id']}", json={"document_key": "synth-solutions.pdf"})
    assert moved.json()["detail"]["code"] == "answer_book_is_question_book"


def test_a_column_added_by_another_process_meanwhile_is_not_an_error(tmp_path: Path, monkeypatch) -> None:
    from deeptutor.learning.qbank import schema

    db = tmp_path / "race.sqlite3"
    with sqlite3.connect(db) as conn:
        schema.ensure_schema(conn)

    class RacingConnection:
        """Reports the new columns as missing, as if read just before another process added them."""

        def __init__(self, inner: sqlite3.Connection) -> None:
            self.inner = inner

        def execute(self, sql: str, *args):
            if sql.startswith("PRAGMA table_info"):
                return [row for row in self.inner.execute(sql) if not str(row[1]).startswith("solution_")]
            return self.inner.execute(sql, *args)

        def __getattr__(self, name: str):
            return getattr(self.inner, name)

    with sqlite3.connect(db) as conn:
        schema.ensure_schema(RacingConnection(conn))  # type: ignore[arg-type]
        columns = {row[1] for row in conn.execute("PRAGMA table_info(qb_sources)")}
    assert {"solution_kb_name", "solution_document_key"} <= columns


def test_book_list_skips_other_files_bare_numbers_and_a_malformed_record(admin_api, tmp_path: Path, monkeypatch) -> None:
    from deeptutor.api.routers import question_bank

    root = tmp_path / "kbs"
    raw = root / "synth-kb" / "raw"
    raw.mkdir(parents=True)
    for name in ("2023.pdf", "9787040123456.pdf", "SYNTH notes.md", "SYNTH data.json", "SYNTH Algebra 3e.epub"):
        (raw / name).write_text("SYNTH placeholder", encoding="utf-8")
    (root / "synth-kb" / "doc_meta.json").write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(question_bank, "_kb_manager", lambda: _Library(root, ["synth-kb"]))

    books = {b["document_key"]: b for b in admin_api().get(f"{BASE}/books").json()["books"]}
    assert set(books) == {"2023.pdf", "9787040123456.pdf", "SYNTH Algebra 3e.epub"}
    assert books["2023.pdf"]["edition"] == "" and books["9787040123456.pdf"]["edition"] == ""
    assert books["SYNTH Algebra 3e.epub"]["edition"] == "3"


def test_edition_needs_a_marker_and_a_small_number() -> None:
    from deeptutor.api.routers.question_bank import edition_from_text

    assert edition_from_text("2023") == ""
    assert edition_from_text("9787040123456") == ""
    assert edition_from_text("SYNTH 第120版") == ""
    assert edition_from_text("SYNTH 第4版") == "4"
    assert edition_from_text("SYNTH 5th edition") == "5"


def test_exercises_include_answers_round_trips_and_defaults_to_off(admin_api) -> None:
    client = admin_api()
    plain = client.post(f"{BASE}/sources", json=_textbook()).json()["source"]
    assert plain["exercises_include_answers"] is False
    ticked = client.post(
        f"{BASE}/sources", json=_textbook(exercises_include_answers=True, answer_page_index_ranges=[[20, 24]])
    ).json()["source"]
    assert ticked["exercises_include_answers"] is True
    url = f"{BASE}/sources/{ticked['source_id']}"
    assert client.put(url, json={"edition": "4"}).json()["source"]["exercises_include_answers"] is True
    off = client.put(url, json={"exercises_include_answers": False}).json()["source"]
    assert off["exercises_include_answers"] is False
    listed = {row["source_id"]: row for row in client.get(f"{BASE}/sources").json()["sources"]}
    assert listed[ticked["source_id"]]["exercises_include_answers"] is False


def test_answers_in_the_book_need_an_answer_page_range(admin_api) -> None:
    """「就在这本书里」 without a page range would make the whole book an answer source."""
    client = admin_api()
    refused = client.post(f"{BASE}/sources", json=_textbook(exercises_include_answers=True))
    assert refused.status_code == 422
    assert refused.json()["detail"]["code"] == "answer_pages_required"
    source = client.post(
        f"{BASE}/sources", json=_textbook(exercises_include_answers=True, answer_page_index_ranges=[[20, 24]])
    ).json()["source"]
    url = f"{BASE}/sources/{source['source_id']}"
    cleared = client.put(url, json={"answer_page_index_ranges": []})
    assert cleared.status_code == 422 and cleared.json()["detail"]["code"] == "answer_pages_required"
    # Switching the in-book answers off together with the pages is fine.
    off = client.put(url, json={"exercises_include_answers": False, "answer_page_index_ranges": []})
    assert off.status_code == 200 and off.json()["source"]["exercises_include_answers"] is False


def test_an_older_bank_without_the_column_reads_it_as_off_and_gains_it(tmp_path: Path) -> None:
    db = tmp_path / "old.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE qb_sources (source_id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,"
            " subject TEXT NOT NULL DEFAULT '', kb_name TEXT, document_key TEXT,"
            " enabled INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL)"
        )
        conn.execute(
            "INSERT INTO qb_sources (source_id, name, kind, kb_name, document_key, enabled, created_at, updated_at)"
            " VALUES ('synth-old', 'SYNTH old', 'textbook', 'synth-kb', 'synth-book.pdf', 1, 1, 1)"
        )
    from deeptutor.learning.qbank.store import QuestionBankStore

    # Read-only, before any migration: the missing column reads as off.
    rows = QuestionBankStore.read_exercise_sources(db, ["synth-kb"])
    assert [(row["source_id"], row["exercises_include_answers"]) for row in rows] == [("synth-old", False)]
    # Opening the store migrates it: the column exists and the existing row keeps the default 0.
    store = QuestionBankStore(db)
    assert store.get_source("synth-old")["exercises_include_answers"] == 0


def test_an_older_bank_without_the_kind_column_reads_it_as_the_default_kind(tmp_path: Path) -> None:
    """A read-only bank older than ``kind`` has no unknown kinds to filter: every row reads as textbook."""
    db = tmp_path / "old.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE qb_sources (source_id TEXT PRIMARY KEY, name TEXT NOT NULL,"
            " subject TEXT NOT NULL DEFAULT '', kb_name TEXT, document_key TEXT,"
            " enabled INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL)"
        )
        conn.execute(
            "INSERT INTO qb_sources (source_id, name, kb_name, document_key, enabled, created_at, updated_at)"
            " VALUES ('synth-old', 'SYNTH old', 'synth-kb', 'synth-book.pdf', 1, 1, 1)"
        )
    from deeptutor.learning.qbank.store import QuestionBankStore

    rows = QuestionBankStore.read_exercise_sources(db, ["synth-kb"])
    assert [(row["source_id"], row["kind"]) for row in rows] == [("synth-old", "textbook")]


def test_the_book_picker_reads_only_enabled_sources_of_the_course_kbs(tmp_path: Path) -> None:
    from deeptutor.learning.qbank.store import QuestionBankStore

    store = QuestionBankStore(tmp_path / "bank.sqlite3")

    def add(source_id: str, **fields) -> None:
        store.add_source(
            source_id,
            name=source_id,
            kind="textbook",
            kb_name=fields.pop("kb_name", "kb-a"),
            document_key=fields.pop("document_key", f"{source_id}.pdf"),
            license_name="CC BY 4.0",
            **fields,
        )

    add("on", enabled=True, exercises_include_answers=True, answer_page_index_ranges=[[8, 9]])
    add("disabled")
    add("other-kb", enabled=True, kb_name="kb-z")
    add("unbound", enabled=True, document_key=None)
    store.set_chapter_spans("on", {"3": (10, 20)})

    rows = QuestionBankStore.read_exercise_sources(store.path, ["kb-a"])

    assert [row["source_id"] for row in rows] == ["on"]
    assert rows[0]["exercises_include_answers"] is True
    assert rows[0]["answer_page_index_ranges"] == [[8, 9]]
    assert rows[0]["chapter_spans"] == {"3": (10, 20)}
    assert QuestionBankStore.read_exercise_sources(store.path, ["kb-z"])[0]["source_id"] == "other-kb"
    assert QuestionBankStore.read_exercise_sources(store.path, []) == []


def test_an_old_bank_with_legacy_licence_flags_is_migrated_and_posed(tmp_path: Path) -> None:
    db = tmp_path / "bank.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE qb_sources (source_id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,"
            " subject TEXT NOT NULL DEFAULT '', kb_name TEXT, document_key TEXT,"
            " ai_restricted INTEGER NOT NULL DEFAULT 0,"
            " redistributable INTEGER NOT NULL DEFAULT 0,"
            " non_commercial INTEGER NOT NULL DEFAULT 0,"
            " share_alike INTEGER NOT NULL DEFAULT 0,"
            " enabled INTEGER NOT NULL DEFAULT 0,"
            " created_at REAL NOT NULL, updated_at REAL NOT NULL)"
        )
        conn.execute(
            "INSERT INTO qb_sources (source_id, name, kind, kb_name, document_key, ai_restricted,"
            " redistributable, non_commercial, share_alike, enabled, created_at, updated_at)"
            " VALUES ('legacy', 'SYNTH legacy', 'textbook', 'kb-a', 'legacy.pdf', 1, 1, 1, 1, 1, 1, 1)"
        )

    from deeptutor.learning.qbank.store import QuestionBankStore

    legacy_columns = ("ai_restricted", "redistributable", "non_commercial", "share_alike")
    QuestionBankStore(db)
    with sqlite3.connect(db) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(qb_sources)")}
    assert not set(legacy_columns) & columns
    assert [row["source_id"] for row in QuestionBankStore.read_exercise_sources(db, ["kb-a"])] == ["legacy"]
