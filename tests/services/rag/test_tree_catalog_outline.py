"""Embedded PDF outlines win over heading inference.

Every PDF and every title here is synthetic and built in ``tmp_path``. No book
text is used.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from deeptutor.services.rag.pipelines.library_search.book_catalog import (
    TreeCatalogBuilder,
)
from tests._support.pdf_fixtures import PDFBuilder


def _make_pdf(
    path: Path,
    *,
    pages: int = 6,
    toc: list[list[Any]] | None = None,
) -> Path:
    document = PDFBuilder()
    for index in range(pages):
        page = document.add_page()
        page.text((72, 72), f"Synthetic page {index + 1}")
    if toc is not None:
        document.outline = toc
    document.write(str(path))

    return path


def _document(file_name: str, max_page: int) -> dict[str, Any]:
    return {
        "document_key": file_name,
        "source_digest": "synthetic-digest",
        "file_name": file_name,
        "min_page": 0,
        "max_page": max_page,
    }


def _no_inference(monkeypatch: Any) -> None:
    def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the inference path must not run when an outline exists")

    monkeypatch.setattr(
        TreeCatalogBuilder,
        "_cached_headings",
        classmethod(fail),
    )
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "_cached_layout",
        classmethod(fail),
    )


def _infer_one(monkeypatch: Any, title: str) -> None:
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "_cached_headings",
        classmethod(
            lambda cls, *args, **kwargs: [
                {"page_index": 1, "title": title, "structural": True}
            ]
        ),
    )
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "_cached_layout",
        classmethod(
            lambda cls, *args, **kwargs: {
                "toc_pages": set(),
                "back_matter": None,
                "chapters": [],
            }
        ),
    )


def test_pdf_outline_builds_the_catalog_and_skips_inference(
    tmp_path: Path, monkeypatch: Any
) -> None:
    kb_dir = tmp_path / "library"
    raw = kb_dir / "raw"
    raw.mkdir(parents=True)
    _make_pdf(
        raw / "synthetic-outline.pdf",
        toc=[
            [1, "Synthetic Chapter One", 1],
            [2, "Synthetic Section One", 2],
            [1, "Synthetic Chapter Two", 4],
            [2, "Synthetic Section Two", 5],
        ],
    )
    _no_inference(monkeypatch)

    sections = TreeCatalogBuilder._pdf_sections(
        _document("synthetic-outline.pdf", 5),
        tmp_path / "cache",
        limit=None,
        kb_dir=kb_dir,
    )

    assert [(item["level"], item["title"], item["start_page"]) for item in sections] == [
        (1, "Synthetic Chapter One", 0),
        (2, "Synthetic Section One", 1),
        (1, "Synthetic Chapter Two", 3),
        (2, "Synthetic Section Two", 4),
    ]
    assert {item["source"] for item in sections} == {"pdf_outline"}
    assert sections[0]["end_page"] == 2
    assert sections[2]["end_page"] == 5


def test_outline_titles_are_not_run_through_heading_filters(
    tmp_path: Path, monkeypatch: Any
) -> None:
    kb_dir = tmp_path / "library"
    raw = kb_dir / "raw"
    raw.mkdir(parents=True)
    _make_pdf(
        raw / "synthetic-filter-proof.pdf",
        toc=[
            [1, "iv", 1],
            [2, "Synthetic Section One", 2],
            [1, "Synthetic Chapter Two", 4],
        ],
    )
    _no_inference(monkeypatch)

    sections = TreeCatalogBuilder._pdf_outline_sections(
        _document("synthetic-filter-proof.pdf", 5), kb_dir, limit=None
    )

    assert sections is not None
    assert "iv" in {item["title"] for item in sections}


def test_pdf_without_an_outline_uses_inference(
    tmp_path: Path, monkeypatch: Any
) -> None:
    kb_dir = tmp_path / "library"
    raw = kb_dir / "raw"
    raw.mkdir(parents=True)
    _make_pdf(raw / "synthetic-plain.pdf", toc=None)
    _infer_one(monkeypatch, "Synthetic Inferred Section")

    assert (
        TreeCatalogBuilder._pdf_outline_sections(
            _document("synthetic-plain.pdf", 5), kb_dir, limit=None
        )
        is None
    )
    sections = TreeCatalogBuilder._pdf_sections(
        _document("synthetic-plain.pdf", 5),
        tmp_path / "cache",
        limit=None,
        kb_dir=kb_dir,
    )

    assert [item["title"] for item in sections] == ["Synthetic Inferred Section"]


def test_implausible_outline_falls_back_to_inference(
    tmp_path: Path, monkeypatch: Any
) -> None:
    kb_dir = tmp_path / "library"
    raw = kb_dir / "raw"
    raw.mkdir(parents=True)
    _make_pdf(
        raw / "synthetic-broken.pdf",
        toc=[
            [1, "Synthetic Chapter One", 5],
            [2, "Synthetic Section One", 4],
            [1, "Synthetic Chapter Two", 1],
        ],
    )
    _infer_one(monkeypatch, "Synthetic Inferred Section")

    assert (
        TreeCatalogBuilder._pdf_outline_sections(
            _document("synthetic-broken.pdf", 5), kb_dir, limit=None
        )
        is None
    )
    sections = TreeCatalogBuilder._pdf_sections(
        _document("synthetic-broken.pdf", 5),
        tmp_path / "cache",
        limit=None,
        kb_dir=kb_dir,
    )

    assert [item["title"] for item in sections] == ["Synthetic Inferred Section"]


def test_chapter_header_repeat_never_becomes_a_section(monkeypatch: Any) -> None:
    """A chapter title and its page header collapse to the parent, not a child."""
    headings = [
        {"page_index": 2, "title": "Synthetic Chapter Alpha", "structural": False},
        {"page_index": 2, "title": "SyntheticChapter Alpha", "structural": False},
        {"page_index": 2, "title": "1.1 Synthetic First Part", "structural": True},
        {"page_index": 3, "title": "SYNTHETIC CHAPTER ALPHA", "structural": False},
        {"page_index": 3, "title": "1.2 Synthetic Second Part", "structural": True},
        {"page_index": 5, "title": "Synthetic Beta", "structural": False},
        {"page_index": 5, "title": "2.1 Synthetic Second Part", "structural": True},
    ]
    chapters = [
        {"page_index": 2, "title": "Chapter 1 Synthetic Chapter Alpha"},
        {"page_index": 5, "title": "Chapter 2 Synthetic Beta"},
    ]
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "_cached_headings",
        classmethod(lambda cls, *args, **kwargs: list(headings)),
    )
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "_cached_layout",
        classmethod(
            lambda cls, *args, **kwargs: {
                "toc_pages": set(),
                "back_matter": None,
                "chapters": list(chapters),
            }
        ),
    )

    sections = TreeCatalogBuilder._pdf_sections(
        _document("synthetic-header.pdf", 6), None, limit=None  # type: ignore[arg-type]
    )

    assert [item["title"] for item in sections] == [
        "Chapter 1 Synthetic Chapter Alpha",
        "1.1 Synthetic First Part",
        "1.2 Synthetic Second Part",
        "Chapter 2 Synthetic Beta",
        "2.1 Synthetic Second Part",
    ]
    chapter_keys = {
        TreeCatalogBuilder._chapter_name_key(
            TreeCatalogBuilder._title_without_chapter_number(item["title"])
        )
        for item in sections
        if item["level"] == 1
    }
    assert all(
        TreeCatalogBuilder._chapter_name_key(item["title"]) not in chapter_keys
        for item in sections
        if item["level"] == 2
    )


def test_cover_title_lines_are_dropped_before_the_first_chapter(
    monkeypatch: Any,
) -> None:
    headings = [
        {"page_index": 0, "title": "SyntheticBook Title", "structural": False},
        {"page_index": 1, "title": "Synthetic Book Title", "structural": False},
        {"page_index": 2, "title": "Synthetic Book Title Subtitle", "structural": False},
        {"page_index": 4, "title": "Foreword", "structural": False},
        {"page_index": 5, "title": "Synthetic Alpha", "structural": False},
        {"page_index": 5, "title": "1.1 Synthetic First Part", "structural": True},
        {"page_index": 8, "title": "2.1 Synthetic Second Part", "structural": True},
    ]
    chapters = [
        {"page_index": 5, "title": "Chapter 1 Synthetic Alpha"},
        {"page_index": 8, "title": "Chapter 2 Synthetic Beta"},
    ]
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "_cached_headings",
        classmethod(lambda cls, *args, **kwargs: list(headings)),
    )
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "_cached_layout",
        classmethod(
            lambda cls, *args, **kwargs: {
                "toc_pages": set(),
                "back_matter": None,
                "chapters": list(chapters),
            }
        ),
    )

    sections = TreeCatalogBuilder._pdf_sections(
        _document("Synthetic Book Title Subtitle (Author).pdf", 20),
        None,  # type: ignore[arg-type]
        limit=None,
    )

    assert [item["title"] for item in sections] == [
        "Foreword",
        "Chapter 1 Synthetic Alpha",
        "1.1 Synthetic First Part",
        "Chapter 2 Synthetic Beta",
        "2.1 Synthetic Second Part",
    ]


def test_mutual_cover_variants_drop_even_when_the_file_name_differs(
    monkeypatch: Any,
) -> None:
    """A repeated cover title is cover matter, not a catalog entry."""
    headings = [
        {"page_index": 0, "title": "BOOKTITLE", "structural": False},
        {"page_index": 1, "title": "Book Title", "structural": False},
        {"page_index": 2, "title": "BOOKTITLE Subtitle", "structural": False},
        {"page_index": 4, "title": "Foreword", "structural": False},
        {"page_index": 5, "title": "Synthetic Alpha", "structural": False},
        {"page_index": 5, "title": "1.1 Synthetic First Part", "structural": True},
        {"page_index": 8, "title": "2.1 Synthetic Second Part", "structural": True},
    ]
    chapters = [
        {"page_index": 5, "title": "Chapter 1 Synthetic Alpha"},
        {"page_index": 8, "title": "Chapter 2 Synthetic Beta"},
    ]
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "_cached_headings",
        classmethod(lambda cls, *args, **kwargs: list(headings)),
    )
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "_cached_layout",
        classmethod(
            lambda cls, *args, **kwargs: {
                "toc_pages": set(),
                "back_matter": None,
                "chapters": list(chapters),
            }
        ),
    )

    sections = TreeCatalogBuilder._pdf_sections(
        _document("scan-0007.pdf", 20),
        None,  # type: ignore[arg-type]
        limit=None,
    )

    assert [item["title"] for item in sections] == [
        "Foreword",
        "Chapter 1 Synthetic Alpha",
        "1.1 Synthetic First Part",
        "Chapter 2 Synthetic Beta",
        "2.1 Synthetic Second Part",
    ]
