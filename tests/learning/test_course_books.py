"""Stable course references and non-writing rejection of legacy paths."""

import json

import pytest

from deeptutor.evidence import catalog
from deeptutor.learning.course_books import CourseBookAvailability, CourseBooks
from deeptutor.learning.course_draft import CourseDraft
from deeptutor.learning.course_store import CourseStore
from deeptutor.learning.models import TopicSource
from deeptutor.learning.storage import LearningStore


def test_same_name_documents_survive_source_sync_and_reload(tmp_path):
    store = CourseStore(LearningStore(tmp_path / "learning"))
    course, _, _ = store.create_course(canonical_name="Synthetic", discipline="math")
    sources = [
        TopicSource(id=kb, kind="file", source_id=identity, label="Book", metadata={"kb_name": kb})
        for kb, identity in (("admin:kb:a", "doc-a"), ("admin:kb:b", "doc-b"))
    ]
    entries = CourseDraft.books_from_sources(sources)
    store.sync_books(course.path_id, entries)
    actual = store.get_course(course.course_id).books
    assert actual == [
        {"kb_name": kb, "document_id": identity, "unresolved": False}
        for kb, identity in (("admin:kb:a", "doc-a"), ("admin:kb:b", "doc-b"))
    ]
    with store._read() as conn:
        saved = conn.execute("SELECT books_json FROM tm_courses").fetchone()[0]
    assert json.loads(saved) == actual


@pytest.mark.parametrize(
    "legacy",
    [
        ["nested/same.pdf", "unique.pdf", "missing.pdf", "other.pdf", "nested/same.pdf"],
        [{"kb_name": "admin:kb:a", "document_key": "unique.pdf"}],
    ],
)
def test_legacy_paths_require_explicit_migration_without_changing_rows(tmp_path, legacy):
    store = CourseStore(LearningStore(tmp_path / "learning"))
    course, _, _ = store.create_course(canonical_name="Legacy", discipline="math")
    with store._write() as conn:
        conn.execute("UPDATE tm_courses SET books_json = ?", (json.dumps(legacy),))
    with pytest.raises(ValueError, match="document_id migration"):
        store.get_course(course.course_id)
    with store._read() as conn:
        assert json.loads(conn.execute("SELECT books_json FROM tm_courses").fetchone()[0]) == legacy


def test_unavailable_inventory_or_wrong_owner_never_guesses_identity(tmp_path, monkeypatch):
    store = CourseStore(LearningStore(tmp_path / "learning"))
    course, _, _ = store.create_course(
        canonical_name="Wrong owner",
        discipline="math",
        user_id="another-owner",
        books=[{"document_id": "doc-a"}],
    )
    assert store.get_course(course.course_id).books[0]["unresolved"]

    monkeypatch.setattr(catalog, "list_books", lambda: (_ for _ in ()).throw(OSError("offline")))
    course, _, _ = store.create_course(
        canonical_name="Incomplete",
        discipline="math",
        books=[{"document_id": "doc-a"}],
    )
    assert store.get_course(course.course_id).books[0]["unresolved"]


def test_availability_follows_identity_to_a_current_readable_library(monkeypatch):
    monkeypatch.setattr(catalog, "library_document_ids", lambda kb: None)
    monkeypatch.setattr(
        catalog,
        "list_books",
        lambda: [
            catalog.BookEntry("admin:kb:new", "renamed.pdf", "Book", document_id="doc-a"),
        ],
    )
    snapshot = CourseBookAvailability([("admin:kb:old", "doc-a")])
    assert snapshot.books([{"kb_name": "admin:kb:old", "document_id": "doc-a"}]) == [
        {
            "kb_name": "admin:kb:new",
            "document_id": "doc-a",
            "available": True,
            "unavailable_reason": None,
        }
    ]


def test_duplicate_visible_document_id_is_unavailable_instead_of_overwritten(monkeypatch):
    monkeypatch.setattr(catalog, "library_document_ids", lambda kb: ("doc-a",))
    monkeypatch.setattr(
        catalog,
        "list_books",
        lambda: [
            catalog.BookEntry("admin:kb:a", "a.pdf", "A", document_id="doc-a"),
            catalog.BookEntry("admin:kb:b", "b.pdf", "B", document_id="doc-a"),
        ],
    )

    snapshot = CourseBookAvailability([("admin:kb:a", "doc-a")])

    assert snapshot.books([{"kb_name": "admin:kb:a", "document_id": "doc-a"}]) == [
        {
            "kb_name": "admin:kb:a",
            "document_id": "doc-a",
            "available": False,
            "unavailable_reason": "unresolved",
        }
    ]


def test_qualified_books_need_no_catalog_lookup(monkeypatch):
    def unexpected_lookup():
        pytest.fail("qualified books must not trigger legacy resolution")

    monkeypatch.setattr(catalog, "list_books", unexpected_lookup)
    assert CourseBooks.resolve([{"kb_name": "admin:kb:a", "document_id": "doc-a"}]) == [
        {"kb_name": "admin:kb:a", "document_id": "doc-a", "unresolved": False}
    ]


def test_wrong_owner_does_not_read_the_ambient_catalog(monkeypatch):
    def unexpected_lookup():
        pytest.fail("another owner's books must not use the current account's catalog")

    monkeypatch.setattr(catalog, "list_books", unexpected_lookup)
    assert CourseBooks.resolve([{"document_id": "doc-a"}], owner_id="another-owner") == [
        {"kb_name": None, "document_id": "doc-a", "unresolved": True}
    ]


def test_display_label_is_not_a_material_identity():
    assert CourseDraft.books_from_sources([TopicSource(id="s", kind="file", label="A title")]) == []


def test_duplicate_document_moved_between_libraries_is_one_book():
    assert CourseBooks.entries(
        [
            {"kb_name": "a", "document_id": "doc-a"},
            {"kb_name": "b", "document_id": "doc-a"},
        ]
    ) == [{"kb_name": "a", "document_id": "doc-a", "unresolved": False}]
