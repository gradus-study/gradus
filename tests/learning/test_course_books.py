"""KB-qualified course references and non-writing legacy resolution."""

import json

import pytest

from deeptutor.evidence import catalog
from deeptutor.learning.course_books import CourseBooks
from deeptutor.learning.course_draft import CourseDraft
from deeptutor.learning.course_store import CourseStore
from deeptutor.learning.models import TopicSource
from deeptutor.learning.storage import LearningStore


@pytest.fixture
def libraries(tmp_path, monkeypatch):
    books = [
        catalog.BookEntry("admin:kb:a", "nested/same.pdf", "Same A"),
        catalog.BookEntry("admin:kb:b", "nested/same.pdf", "Same B"),
        catalog.BookEntry("admin:kb:a", "unique.pdf", "Unique"),
    ]
    monkeypatch.setattr(catalog, "list_books", lambda: books)
    return tmp_path


def test_same_name_documents_survive_source_sync_and_reload(tmp_path):
    store = CourseStore(LearningStore(tmp_path / "learning"))
    course, _, _ = store.create_course(canonical_name="Synthetic", discipline="math")
    sources = [
        TopicSource(
            id=kb, kind="file", source_id="nested/book.pdf", label="Book", metadata={"kb_name": kb}
        )
        for kb in ("admin:kb:a", "admin:kb:b")
    ]
    entries = CourseDraft.books_from_sources(sources)
    store.sync_books(course.path_id, entries)
    actual = store.get_course(course.course_id).books
    assert actual == [
        {"kb_name": kb, "document_key": "nested/book.pdf", "unresolved": False}
        for kb in ("admin:kb:a", "admin:kb:b")
    ]
    with store._read() as conn:
        saved = conn.execute("SELECT books_json FROM tm_courses").fetchone()[0]
    assert json.loads(saved) == actual


def test_legacy_unique_ambiguous_missing_and_read_only_resolution(tmp_path, libraries):
    store = CourseStore(LearningStore(tmp_path / "learning"))
    course, _, _ = store.create_course(canonical_name="Legacy", discipline="math")
    legacy = ["nested/same.pdf", "unique.pdf", "missing.pdf", "other.pdf", "nested/same.pdf"]
    with store._write() as conn:
        conn.execute("UPDATE tm_courses SET books_json = ?", (json.dumps(legacy),))
    actual = store.get_course(course.course_id).model_dump()["books"]
    assert len(actual) == len(legacy), "ambiguous duplicate legacy rows must remain visible"
    assert actual[1] == {
        "kb_name": "admin:kb:a",
        "document_key": "unique.pdf",
        "unresolved": False,
    }
    assert all(
        book["kb_name"] is None and book["unresolved"]
        for index, book in enumerate(actual)
        if index != 1
    )
    with store._read() as conn:
        assert json.loads(conn.execute("SELECT books_json FROM tm_courses").fetchone()[0]) == legacy


def test_unavailable_inventory_or_wrong_owner_cannot_resolve(tmp_path, libraries, monkeypatch):
    store = CourseStore(LearningStore(tmp_path / "learning"))
    course, _, _ = store.create_course(
        canonical_name="Wrong owner",
        discipline="math",
        user_id="another-owner",
        books=["unique.pdf"],
    )
    assert store.get_course(course.course_id).books[0]["unresolved"]

    monkeypatch.setattr(catalog, "list_books", lambda: (_ for _ in ()).throw(OSError("offline")))
    course, _, _ = store.create_course(
        canonical_name="Incomplete",
        discipline="math",
        books=["unique.pdf"],
    )
    assert store.get_course(course.course_id).books[0]["unresolved"]


def test_missing_catalog_key_does_not_prevent_resolving_other_keys(tmp_path, libraries):
    store = CourseStore(LearningStore(tmp_path / "learning"))
    course, _, _ = store.create_course(
        canonical_name="Blocked path",
        discipline="math",
        books=["sub/book.pdf", "unique.pdf"],
    )

    assert store.get_course(course.course_id).books == [
        {"kb_name": None, "document_key": "sub/book.pdf", "unresolved": True},
        {"kb_name": "admin:kb:a", "document_key": "unique.pdf", "unresolved": False},
    ]


def test_qualified_books_need_no_catalog_lookup(monkeypatch):
    def unexpected_lookup():
        pytest.fail("qualified books must not trigger legacy resolution")

    monkeypatch.setattr(catalog, "list_books", unexpected_lookup)
    assert CourseBooks.resolve([{"kb_name": "admin:kb:a", "document_key": "book.pdf"}]) == [
        {"kb_name": "admin:kb:a", "document_key": "book.pdf", "unresolved": False}
    ]


def test_wrong_owner_does_not_read_the_ambient_catalog(monkeypatch):
    def unexpected_lookup():
        pytest.fail("another owner's books must not use the current account's catalog")

    monkeypatch.setattr(catalog, "list_books", unexpected_lookup)
    assert CourseBooks.resolve(["book.pdf"], owner_id="another-owner") == [
        {"kb_name": None, "document_key": "book.pdf", "unresolved": True}
    ]
