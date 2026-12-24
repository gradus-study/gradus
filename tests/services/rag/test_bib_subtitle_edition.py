# MIT-licensed project file (not derived from DeepTutor sources).
"""BIB-SUBTITLE-EDITION: edition-only subtitles move into the edition item.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from deeptutor.services.kb_catalog.books import (
    BookCatalog,
    CatalogRequest,
    CatalogSearch,
    CatalogText,
    LibraryRow,
)
from deeptutor.services.rag import book_meta_merge as mm
from deeptutor.services.rag.book_meta_merge import SubtitleEdition
from deeptutor.services.rag.book_meta_publish import build_bib

ISBN = "9787111000013"


@pytest.mark.parametrize(
    "subtitle",
    [
        "New Millennium Edition",
        "Pearson New International Edition",
        "International Edition",
        "Global Edition",
        "Second Edition",
        "2nd Edition",
        "2nd ed.",
        "Third edition",
        "Revised Edition",
        "Revised and Updated Edition",
        "Student Edition",
        "International Student Edition",
        "第2版",
        "修订版",
        "（第3版）",
    ],
)
def test_edition_only_subtitles_are_moved(subtitle: str) -> None:
    assert SubtitleEdition.is_edition_only(subtitle) is True
    assert SubtitleEdition.resolve(subtitle, None) == (None, subtitle.strip("（）"))


@pytest.mark.parametrize(
    "subtitle",
    [
        "A Modern Approach, Third Edition",
        "New Millennium Edition: The Quantum World",
        "Third Edition of the Manual",
        "International Relations",
        "Global Perspectives on Learning",
        "Student Handbook",
        "Revised and Expanded: A Memoir",
        "Vol. 1",
        "The Quantum World",
    ],
)
def test_mixed_or_real_subtitles_are_untouched(subtitle: str) -> None:
    assert SubtitleEdition.is_edition_only(subtitle) is False
    assert SubtitleEdition.resolve(subtitle, "3") == (subtitle, "3")


def test_existing_edition_keeps_values_and_absorbs_new_version_names() -> None:
    assert SubtitleEdition.resolve("New Millennium Edition", "3rd ed.") == (
        None,
        "3rd ed.; New Millennium Edition",
    )
    assert SubtitleEdition.resolve("New Millennium Edition", "New Millennium ed.") == (
        None,
        "New Millennium ed.",
    )
    assert SubtitleEdition.resolve("3rd ed.", "3") == (None, "3")
    assert SubtitleEdition.resolve("2nd ed.", "3") == (None, "3; 2nd ed.")


def test_display_label_drops_an_old_edition_subtitle_suffix() -> None:
    assert (
        SubtitleEdition.display_label_without(
            "Calculus: New Millennium Edition", "New Millennium Edition"
        )
        == "Calculus"
    )
    assert (
        SubtitleEdition.display_label_without(
            "Calculus: New Millennium Edition (3 ed.)", "New Millennium Edition"
        )
        == "Calculus (3 ed.)"
    )
    assert SubtitleEdition.display_label_without("微积分：第2版", "第2版") == "微积分"
    assert SubtitleEdition.display_label_without("Calculus", "New Millennium Edition") == "Calculus"


def test_search_text_keeps_a_version_name_but_not_a_bare_number() -> None:
    assert SubtitleEdition.search_text(None, "New Millennium Edition") == "New Millennium Edition"
    assert SubtitleEdition.search_text("New Millennium Edition", None) == "New Millennium Edition"
    assert SubtitleEdition.search_text(None, "3") is None
    assert SubtitleEdition.search_text(None, "3rd ed.") is None


def _doc(kind: str = "book") -> dict:
    return {
        "source_path": "s/calculus.pdf",
        "kb": "k",
        "kind": kind,
        "language": "en",
        "review": [],
        "isbn_primary": ISBN,
        "isbn_alternates": [],
        "doi_primary": None,
        "volume": None,
        "candidates": {"filename_title": [{"value": "Calculus", "confidence": "medium"}]},
    }


def _ol(**overrides) -> dict:
    record = {
        "status": "hit",
        "title": "Calculus",
        "subtitle": None,
        "authors": [],
        "publishers": ["Synthetic Press"],
        "publish_date": "2000",
        "edition_name": None,
        "isbn_mismatch": False,
    }
    record.update(overrides)
    return record


def test_merge_moves_subtitle_and_publishes_an_edition_without_a_subtitle() -> None:
    out = mm.merge_document(_doc(), ol_record=_ol(subtitle="New Millennium Edition"))
    fields = out["fields"]

    assert fields["subtitle"]["value"] is None
    assert fields["edition"]["value"] == "New Millennium Edition"
    assert out["display_label"] == "Calculus"
    bib = build_bib(out)
    assert "subtitle" not in bib
    assert bib["edition"] == "New Millennium Edition"


def test_merge_keeps_an_existing_edition_and_its_number() -> None:
    out = mm.merge_document(
        _doc(), ol_record=_ol(subtitle="Pearson New International Edition", edition_name="3rd ed.")
    )
    fields = out["fields"]

    assert fields["subtitle"]["value"] is None
    assert fields["edition"]["value"] == "3rd ed.; Pearson New International Edition"
    assert fields["edition_num"]["value"] == 3


def test_merge_keeps_the_number_of_a_bare_edition() -> None:
    out = mm.merge_document(
        _doc(), ol_record=_ol(subtitle="New Millennium Edition", edition_name="3")
    )
    fields = out["fields"]

    assert fields["subtitle"]["value"] is None
    assert fields["edition"]["value"] == "3; New Millennium Edition"
    assert fields["edition_num"]["value"] == 3


def test_merge_leaves_a_real_subtitle_alone() -> None:
    out = mm.merge_document(
        _doc(), ol_record=_ol(subtitle="A Modern Approach, Third Edition", edition_name="3")
    )
    fields = out["fields"]

    assert fields["subtitle"]["value"] == "A Modern Approach, Third Edition"
    assert fields["edition"]["value"] == "3"
    assert out["display_label"] == "Calculus: A Modern Approach, Third Edition"


def _catalog() -> BookCatalog:
    return BookCatalog(is_admin=True, user_id="admin", request=CatalogRequest())


def _catalog_item(bib: dict):
    library = LibraryRow(
        kb_id="admin:kb:x",
        name="x",
        source="admin",
        read_only=False,
        available=True,
        base_dir=Path("/tmp"),
    )
    return _catalog()._item(
        library,
        document_key="calculus.pdf",
        upload_id="",
        file_name="calculus.pdf",
        size=None,
        modified=None,
        entry={"bib": bib},
        sha="",
        row=None,
        known=set(),
    )


def test_catalog_reads_old_published_subtitle_as_edition() -> None:
    item = _catalog_item(
        {
            "kind": "book",
            "title": "Calculus",
            "subtitle": "New Millennium Edition",
            "display_label": "Calculus: New Millennium Edition",
        }
    )

    assert item.subtitle is None
    assert item.edition == "New Millennium Edition"
    assert item.display_label == "Calculus"
    assert "new millennium" in item.norm_title_fields
    assert CatalogSearch.score(item, CatalogText.terms("new millennium")) > 0


def test_catalog_combines_old_edition_and_subtitle_without_a_rewrite() -> None:
    item = _catalog_item(
        {
            "kind": "book",
            "title": "Calculus",
            "subtitle": "New Millennium Edition",
            "edition": "3rd ed.",
        }
    )

    assert item.subtitle is None
    assert item.edition == "3rd ed.; New Millennium Edition"


def test_catalog_search_still_finds_the_published_edition_phrase() -> None:
    bib = build_bib(mm.merge_document(_doc(), ol_record=_ol(subtitle="New Millennium Edition")))
    item = _catalog_item(bib)

    assert item.subtitle is None
    assert CatalogSearch.score(item, CatalogText.terms("new millennium")) > 0


def test_catalog_keeps_a_real_subtitle_and_does_not_move_paper_subtitles() -> None:
    book = _catalog_item(
        {
            "kind": "book",
            "title": "Calculus",
            "subtitle": "A Modern Approach, Third Edition",
            "edition": "3",
        }
    )
    paper = _catalog_item({"kind": "paper", "title": "A Paper", "subtitle": "Third Edition"})

    assert book.subtitle == "A Modern Approach, Third Edition"
    assert book.edition == "3"
    assert paper.subtitle == "Third Edition"
    assert paper.edition is None
