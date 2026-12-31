"""Course material identity and titles come from the public evidence catalog."""
# MIT-licensed project file (not derived from DeepTutor sources).

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deeptutor.evidence import catalog
from deeptutor.learning.course_draft import (
    CandidateMatcher,
    CourseDraft,
    Library,
    MatchContext,
    SourceRules,
)


@pytest.mark.parametrize("ref", ["", "admin:kb:books", "user:kb:books"])
def test_candidates_use_catalog_identity_and_titles(monkeypatch, ref):
    library = Library(name="books", upload=False, purpose="textbook", ref=ref)
    kb = ref or "admin:kb:books"
    books = [
        catalog.BookEntry(
            kb,
            "nested/shared.pdf",
            "Catalog Algebra",
            kind="book",
            discipline="math",
            authors=("Author",),
            document_id="doc-algebra",
        ),
        catalog.BookEntry(kb, "no-bib.pdf", "", document_id="doc-bare"),
        catalog.BookEntry("account:kb:books", "foreign.pdf", "Not this library"),
    ]
    monkeypatch.setattr(catalog, "list_books", lambda: books)

    candidates = CandidateMatcher([library]).match(MatchContext(discipline="math"))

    assert {item["source_id"]: item["title"] for item in candidates} == {
        "doc-algebra": "Catalog Algebra",
        "doc-bare": "no-bib.pdf",
    }
    algebra = next(item for item in candidates if item["source_id"] == "doc-algebra")
    assert algebra["document_kind"] == "book"
    assert algebra["discipline"] == "math"
    assert "Catalog Algebra" in algebra["_jev_question"]


def test_document_membership_never_opens_legacy_index(monkeypatch):
    def unexpected_index(_root):
        pytest.fail("document membership must use the catalog, not BookMetaIndex")

    monkeypatch.setattr("deeptutor.services.rag.book_meta_index.BookMetaIndex", unexpected_index)
    monkeypatch.setattr(
        catalog,
        "list_books",
        lambda: [
            catalog.BookEntry("admin:kb:books", "nested/book.pdf", "Book", document_id="doc-book"),
            catalog.BookEntry("user:kb:books", "mine.pdf", "Mine", document_id="doc-mine"),
        ],
    )
    assert CandidateMatcher.documents_keys(Library("books", False, ref="admin:kb:books")) == {
        "doc-book"
    }
    assert CandidateMatcher.documents_keys(Library("books", True, ref="user:kb:books")) == {
        "doc-mine"
    }


def test_file_access_uses_catalog_not_filesystem_fallback(tmp_path, monkeypatch):
    library = Library("books", False, ref="admin:kb:books")
    (tmp_path / "books").mkdir()
    (tmp_path / "books" / "uncatalogued.pdf").write_bytes(b"synthetic")
    monkeypatch.setattr(
        catalog,
        "list_books",
        lambda: [
            catalog.BookEntry("admin:kb:books", "nested/book.pdf", "Book", document_id="doc-book")
        ],
    )
    visible = SourceRules.normalize_add({"kind": "file", "source_id": "doc-book"})
    hidden = SourceRules.normalize_add({"kind": "file", "source_id": "uncatalogued.pdf"})
    assert SourceRules.accessible(visible, [library])["metadata"]["kb_name"] == "admin:kb:books"
    assert SourceRules.accessible(hidden, [library]) is None


def test_match_reads_catalog_once_for_all_libraries(monkeypatch):
    list_books = Mock(
        return_value=[
            catalog.BookEntry("admin:kb:a", "book.pdf", "Book A", document_id="doc-a"),
            catalog.BookEntry("admin:kb:b", "book.pdf", "Book B", document_id="doc-b"),
        ]
    )
    monkeypatch.setattr(catalog, "list_books", list_books)
    libraries = [
        Library(name, False, purpose="textbook", ref=f"admin:kb:{name}") for name in ("a", "b")
    ]

    candidates = CandidateMatcher(libraries).match(MatchContext())

    list_books.assert_called_once_with()
    assert {item["title"] for item in candidates} == {"Book A", "Book B"}


def test_duplicate_visible_document_id_is_neither_a_candidate_nor_readable(monkeypatch):
    monkeypatch.setattr(
        catalog,
        "list_books",
        lambda: [
            catalog.BookEntry("admin:kb:a", "a.pdf", "Book A", document_id="doc-shared"),
            catalog.BookEntry("admin:kb:b", "b.pdf", "Book B", document_id="doc-shared"),
        ],
    )
    libraries = [
        Library("a", False, purpose="textbook", ref="admin:kb:a"),
        Library("b", False, purpose="textbook", ref="admin:kb:b"),
    ]

    candidates = CandidateMatcher(libraries).match(MatchContext(discipline="math"))
    item = SourceRules.normalize_add({"kind": "file", "source_id": "doc-shared"})

    assert all(candidate["source_id"] != "doc-shared" for candidate in candidates)
    assert SourceRules.accessible(item, libraries) is None


@pytest.mark.parametrize(
    ("authors", "et_al", "expected"),
    [
        (("A", "B"), False, "A、B"),
        (("A", "B"), True, "A、B 等"),
        (("A", "B", "C", "D"), False, "A、B、C 等"),
        ((), True, ""),
    ],
)
def test_author_line_keeps_the_et_al_marker(authors, et_al, expected):
    book = catalog.BookEntry("admin:kb:a", "a.pdf", "A", authors=authors, authors_et_al=et_al)
    assert CandidateMatcher._author(book) == expected


def _entry(knowledge_base, name, *, source="", purpose=None, discipline=None):
    return catalog.LibraryEntry(knowledge_base, name, source, purpose, discipline, None)


def _signed_in(monkeypatch, *, admin, assigned=frozenset()):
    monkeypatch.setattr(
        "deeptutor.access.account.get_current_user_or_none",
        lambda: SimpleNamespace(is_admin=admin),
    )
    monkeypatch.setattr("deeptutor.access.knowledge.assigned_admin_names", lambda: set(assigned))


def test_admin_libraries_come_from_catalog_with_bare_refs(monkeypatch):
    _signed_in(monkeypatch, admin=True)
    monkeypatch.setattr(
        catalog,
        "list_libraries",
        lambda: [
            _entry("admin:kb:zeta", "zeta", source="admin", purpose="textbook"),
            _entry("admin:kb:alpha", "alpha", source="user", discipline="Mathematics"),
        ],
    )

    libraries = CourseDraft.accessible_libraries()

    assert libraries == [
        Library("alpha", True, ref="", discipline="math"),
        Library("zeta", False, purpose="textbook", ref=""),
    ]
    assert [library.kb_ref for library in libraries] == ["alpha", "zeta"]


def test_learner_libraries_keep_shared_then_own_and_assigned_only(monkeypatch):
    _signed_in(monkeypatch, admin=False, assigned={"shared"})
    monkeypatch.setattr(
        catalog,
        "list_libraries",
        lambda: [
            _entry("user:kb:mine", "mine", source="admin"),
            _entry("admin:kb:shared", "shared", source="user", purpose="textbook"),
            _entry("admin:kb:unassigned", "unassigned", source="admin"),
        ],
    )

    libraries = CourseDraft.accessible_libraries()

    assert libraries == [
        Library("shared", False, purpose="textbook", ref="admin:kb:shared"),
        Library("mine", True, ref="user:kb:mine"),
    ]


def test_no_request_user_lists_no_libraries(monkeypatch):
    monkeypatch.setattr("deeptutor.access.account.get_current_user_or_none", lambda: None)
    monkeypatch.setattr(catalog, "list_libraries", Mock(side_effect=AssertionError))
    assert CourseDraft.accessible_libraries() == []
