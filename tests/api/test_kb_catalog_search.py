"""Catalogue search, title/author fallbacks, OCR state merge and page counts."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from deeptutor.services.kb_catalog.books import (
    OCR_DONE,
    OCR_EXCLUDED,
    OCR_FAILED,
    OCR_PARTIAL,
    OCR_QUEUED,
    OCR_RUNNING,
    BookCatalog,
    BookItem,
    CatalogRequest,
    CatalogSearch,
    CatalogText,
    DocMetaStore,
    LibraryRow,
)


def book(**overrides) -> BookItem:
    values = {
        "book_id": "id",
        "kb_id": "admin:kb:x",
        "kb_name": "x",
        "kb_source": "admin",
        "document_key": "a.pdf",
        "file_name": "a.pdf",
        "title": "Untitled",
        "display_label": None,
        "subtitle": None,
        "authors": (),
        "authors_et_al": False,
        "translators": (),
        "edition": None,
        "year": None,
        "publisher": None,
        "isbn": None,
        "kind": "book",
        "language": None,
        "discipline": "unknown",
        "size": None,
        "modified": None,
        "page_count": None,
        "has_text_layer": None,
        "ocr_state": OCR_DONE,
        "gap_pages": (),
        "ocr_updated_at": None,
        "ocr_error": None,
        "ocr_attempts": None,
        "indexed": True,
    }
    item = BookItem(**{**values, **overrides})
    return replace(
        item,
        norm_title=CatalogText.normalize(item.title),
        norm_title_fields=CatalogText.normalize(
            " ".join(part for part in (item.display_label, item.title, item.subtitle) if part)
        ),
        norm_people=CatalogText.normalize(" ".join((*item.authors, *item.translators))),
        norm_file=CatalogText.normalize(item.file_name),
        isbn_key=CatalogText.isbn_key(item.isbn),
    )


def score(item: BookItem, query: str) -> int:
    return CatalogSearch.score(item, CatalogText.terms(query))


@pytest.mark.parametrize(
    ("query", "item", "expected"),
    [
        ("CALCULUS", book(title="Calculus"), True),
        ("ｃａｌｃｕｌｕｓ", book(title="Calculus"), True),  # full-width -> NFKC
        ("微积", book(title="微积分入门"), True),  # CJK substring
        ("calculus early", book(title="Calculus Early Synthetics"), True),  # AND
        ("calculus missing", book(title="Calculus Early Synthetics"), False),  # AND miss
        ("978-7-04-012345-6", book(isbn="9787040123456"), True),  # hyphenated ISBN-13
        ("0-306-40615-2", book(isbn="9780306406157"), True),  # ISBN-10 -> ISBN-13
        ("0306406152", book(isbn="9780306406157"), True),
        ("978704012", book(isbn="9787040123456", file_name="9787040123456.pdf"), False),
        ("smith", book(authors=("John Smith",)), True),
        ("zhang", book(translators=("Zhang Wei",)), True),
        ("lecture-notes", book(file_name="lecture-notes.pdf"), True),
    ],
)
def test_metadata_search_matches_normalised_terms(
    query: str, item: BookItem, expected: bool
) -> None:
    assert bool(score(item, query)) is expected


def test_relevance_order_is_stable_and_weighted() -> None:
    exact = book(title="Calculus", isbn="9787040123456")
    prefix = book(title="Calculus Early Synthetics")
    contains = book(title="Advanced Calculus for Engineers")
    author = book(title="Analysis", authors=("Calculus Collective",))
    filename = book(title="Notes", file_name="calculus.pdf")
    terms = CatalogText.terms("calculus")

    scores = [
        CatalogSearch.score(item, terms) for item in (exact, prefix, contains, author, filename)
    ]
    assert scores == sorted(scores, reverse=True)
    assert len(set(scores)) == len(scores)
    assert CatalogSearch.score(exact, CatalogText.terms("9787040123456")) > CatalogSearch.score(
        exact, terms
    )


def test_discipline_alias_maps_to_parent_or_unknown() -> None:
    catalog = BookCatalog(is_admin=True, user_id="admin", request=CatalogRequest())
    assert catalog._discipline("Mathematics") == "math"
    assert catalog._discipline("计算机科学") == "cs"
    assert catalog._discipline("medical") == "medical"
    assert catalog._discipline("chemistry") == "chemistry"
    assert catalog._discipline("other") == "unknown"
    assert catalog._discipline(None) == "unknown"


def catalog() -> BookCatalog:
    return BookCatalog(is_admin=True, user_id="admin", request=CatalogRequest())


def row(state: str, **overrides) -> SimpleNamespace:
    values = {
        "file_id": f"f-{state}",
        "state": state,
        "sha256": "a" * 64,
        "name": "upload.pdf",
        "updated_at": 10.0,
        "error": "boom",
        "attempts": 2,
        "has_gaps": False,
        "gap_pages": [],
        "duplicate_of": None,
        "replaces": None,
    }
    return SimpleNamespace(**{**values, **overrides})


@pytest.mark.parametrize(
    ("queue_state", "has_gaps", "gap_pages", "expected"),
    [
        ("queued", False, [], OCR_QUEUED),
        ("ocr_running", False, [], OCR_RUNNING),
        ("failed_or_manual", False, [], OCR_FAILED),
        ("ingested", False, [], OCR_DONE),
        ("ingested", True, [], OCR_PARTIAL),
        ("ingested", False, [3, 4], OCR_PARTIAL),
        ("excluded", False, [], OCR_EXCLUDED),
    ],
)
def test_ocr_state_merges_the_queue_row(
    queue_state: str, has_gaps: bool, gap_pages: list[int], expected: str
) -> None:
    state, gaps, updated_at, error, attempts = catalog()._ocr(
        row(queue_state, has_gaps=has_gaps, gap_pages=gap_pages), {}
    )
    assert state == expected
    assert updated_at == 10.0
    assert error == "boom"
    assert attempts == 2
    if gap_pages:
        assert gaps


def test_ocr_state_without_a_queue_row_uses_recorded_gap_pages() -> None:
    state, gaps, updated_at, _, _ = catalog()._ocr(None, {"ocr_gap_pages": [7]})
    assert (state, gaps, updated_at) == (OCR_PARTIAL, [7], None)
    assert catalog()._ocr(None, {})[0] == OCR_DONE


def test_indexed_flag_is_tri_state() -> None:
    sha = "a" * 64
    assert catalog()._indexed(None, sha, {sha}) is True
    assert catalog()._indexed(None, sha, set()) is None
    assert catalog()._indexed(None, sha, {"b" * 64}) is False
    assert catalog()._indexed(row("queued"), sha, {sha}) is False


def test_missing_or_corrupt_doc_meta_reads_as_empty(tmp_path: Path) -> None:
    DocMetaStore.reset_for_tests()
    kb = tmp_path / "kb"
    kb.mkdir()
    try:
        assert DocMetaStore.entries(kb) == {}
        (kb / "doc_meta.json").write_text("{not json", encoding="utf-8")
        assert DocMetaStore.entries(kb) == {}
        (kb / "doc_meta.json").write_text(
            '{"a.pdf": {"bib": {"title": "T"}}, "junk": 1}', encoding="utf-8"
        )
        assert DocMetaStore.entries(kb) == {"a.pdf": {"bib": {"title": "T"}}}
    finally:
        DocMetaStore.reset_for_tests()


def test_excluded_rows_win_by_sha_and_by_file_name() -> None:
    rows = [
        row("excluded", sha256="a" * 64, name="sub/calculus.compare.pdf"),
        row("ingested", sha256="b" * 64, name="algebra.pdf"),
    ]
    by_sha, by_name = BookCatalog._excluded_rows(rows)

    assert by_sha["a" * 64].file_id == "f-excluded"
    assert "b" * 64 not in by_sha
    assert by_name["sub/calculus.compare.pdf"].file_id == "f-excluded"
    assert by_name["calculus.compare.pdf"].file_id == "f-excluded"
    assert "algebra.pdf" not in by_name


def test_title_and_author_fallbacks() -> None:
    library = LibraryRow(
        kb_id="admin:kb:x",
        name="x",
        source="admin",
        read_only=False,
        available=True,
        base_dir=Path("/tmp"),
    )
    no_bib = catalog()._item(
        library,
        document_key="Calculus Early Synthetics 8th Edition.pdf",
        upload_id="",
        file_name="Calculus Early Synthetics 8th Edition.pdf",
        size=1,
        modified=2.0,
        entry={},
        sha="",
        row=None,
        known=set(),
    )
    assert no_bib.title == "Calculus Early Synthetics"
    assert no_bib.authors == ()

    manual = catalog()._item(
        library,
        document_key="m.pdf",
        upload_id="",
        file_name="m.pdf",
        size=None,
        modified=None,
        entry={"bib": {"kind": "manual", "authors": [{"name": "Team"}], "title": "Manual"}},
        sha="",
        row=None,
        known=set(),
    )
    assert manual.authors == () and manual.authors_et_al is False

    many = catalog()._item(
        library,
        document_key="b.pdf",
        upload_id="",
        file_name="b.pdf",
        size=None,
        modified=None,
        entry={"bib": {"authors": [{"name": f"A{i}"} for i in range(5)]}},
        sha="",
        row=None,
        known=set(),
    )
    assert many.authors == ("A0", "A1", "A2")
    assert many.authors_et_al is True
    assert many.title == "b"


def test_library_counts_skip_excluded_rows() -> None:
    library = LibraryRow(
        kb_id="admin:kb:x",
        name="x",
        source="admin",
        read_only=False,
        available=True,
        base_dir=Path("/tmp"),
    )
    counted = BookCatalog._with_counts(
        library,
        [
            book(ocr_state=OCR_DONE),
            book(ocr_state=OCR_PARTIAL, document_key="b.pdf"),
            book(ocr_state=OCR_QUEUED, document_key="c.pdf"),
            book(ocr_state=OCR_EXCLUDED, document_key="d.pdf"),
        ],
    )
    assert counted.book_count == 3
    assert counted.ocr_counts == {
        "queued": 1,
        "running": 0,
        "failed": 0,
        "partial": 1,
        "done": 1,
    }
