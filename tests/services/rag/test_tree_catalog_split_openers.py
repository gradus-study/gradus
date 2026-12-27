# MIT-licensed project file (not derived from DeepTutor sources).
"""Chapter openers whose word and number are separate blocks, beside printed page numbers.

All parse-cache fixtures are synthetic (invented headings and short strings).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder
from tests._support.parsed_pages import block as _block
from tests._support.parsed_pages import document as _document
from tests._support.parsed_pages import page as _page
from tests._support.parsed_pages import seed_cache as _seed_cache


def test_split_english_chapter_opener_keeps_the_chapter_at_its_first_page(
    tmp_path: Path,
) -> None:
    pages = [
        _page(
            0,
            [
                _block("furniture", "CHAPTER"),
                _block("heading", "INTRODUCTION"),
                _block("text", "1"),
                _block("text", "合成正文一。"),
            ],
        ),
        # The running header starts with the printed page number, so it can
        # never be the first evidence of this chapter.
        _page(1, [_block("furniture", "2 CHAPTER 1 INTRODUCTION"), _block("text", "合成正文二。")]),
        _page(
            2,
            [
                _block("furniture", "CHAPTER"),
                _block("heading", "NEXT CHAPTER"),
                _block("text", "2"),
                _block("text", "合成正文三。"),
            ],
        ),
        _page(3, [_block("furniture", "4 CHAPTER 2 NEXT CHAPTER"), _block("text", "合成正文四。")]),
    ]
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=3), tmp_path)
    chapters = [
        (section["title"], section["start_page"], section["end_page"])
        for section in sections
        if section["level"] == 1
    ]

    # The opener itself is the chapter start; the later running header is not.
    assert chapters == [
        ("CHAPTER 1 INTRODUCTION", 0, 1),
        ("CHAPTER 2 NEXT CHAPTER", 2, 3),
    ]


def test_split_english_chapter_opener_rejects_a_page_number() -> None:
    """A running CHAPTER header above the page number is not a chapter opener."""
    blocks = [
        _block("furniture", "CHAPTER"),
        _block("text", "42"),
        _block("heading", "INTRODUCTION"),
    ]

    assert TreeCatalogBuilder._split_chapter_opener(blocks, 0) is None


def test_split_english_chapter_opener_accepts_the_number_after_the_title() -> None:
    blocks = [
        _block("furniture", "CHAPTER"),
        _block("heading", "METHODS"),
        _block("text", "3"),
    ]

    assert TreeCatalogBuilder._split_chapter_opener(blocks, 0) == (
        "chapter 3",
        "CHAPTER 3 METHODS",
        "methods",
    )


def test_split_english_chapter_opener_accepts_the_number_before_the_title() -> None:
    """Two-column OCR may put a designed numeral block left of the title."""
    blocks = [
        _block("furniture", "CHAPTER"),
        _block("furniture", "4"),
        _block("heading", "RESULTS"),
    ]

    assert TreeCatalogBuilder._split_chapter_opener(blocks, 0) == (
        "chapter 4",
        "CHAPTER 4 RESULTS",
        "results",
    )


def test_split_english_chapter_opener_rejects_a_year() -> None:
    blocks = [
        _block("furniture", "CHAPTER"),
        _block("text", "2024"),
        _block("heading", "INTRODUCTION"),
    ]

    assert TreeCatalogBuilder._split_chapter_opener(blocks, 0) is None


def test_split_english_chapter_opener_rejects_a_trailing_year() -> None:
    blocks = [
        _block("furniture", "CHAPTER"),
        _block("heading", "INTRODUCTION"),
        _block("text", "2024"),
    ]

    assert TreeCatalogBuilder._split_chapter_opener(blocks, 0) is None


def test_split_english_chapter_opener_rejects_a_furniture_page_number() -> None:
    """A running page number is furniture too, so a bare numeral is not enough."""
    blocks = [
        _block("furniture", "CHAPTER"),
        _block("furniture", "42"),
        _block("heading", "INTRODUCTION"),
    ]

    # Page 42's printed number is 42: the leading furniture numeral is the
    # page number, not a chapter number.
    assert (
        TreeCatalogBuilder._split_chapter_opener(
            blocks,
            0,
            page_index=41,
            page_numbers={41: 42},
        )
        is None
    )
    # Without a pagination model, a numeral next to the physical page number
    # is still treated as that page's number.
    assert TreeCatalogBuilder._split_chapter_opener(blocks, 0, page_index=41) is None
    # A numeral that is not the page's number keeps its chapter meaning.
    assert TreeCatalogBuilder._split_chapter_opener(
        [
            _block("furniture", "CHAPTER"),
            _block("furniture", "4"),
            _block("heading", "INTRODUCTION"),
        ],
        0,
        page_index=41,
        page_numbers={41: 42},
    ) == ("chapter 4", "CHAPTER 4 INTRODUCTION", "introduction")


def test_split_english_chapter_opener_keeps_number_equal_to_its_printed_page() -> None:
    """Chapter 1 on printed page 1 is proved by the page's ``1.1`` section."""
    before = [
        _block("furniture", "CHAPTER"),
        _block("furniture", "1"),
        _block("heading", "INTRODUCTION"),
        _block("heading", "1.1 SCOPE"),
        _block("text", "合成正文。"),
    ]
    assert TreeCatalogBuilder._split_chapter_opener(
        before,
        0,
        page_index=0,
        page_numbers={0: 1},
    ) == ("chapter 1", "CHAPTER 1 INTRODUCTION", "introduction")

    after = [
        _block("furniture", "CHAPTER"),
        _block("heading", "INTRODUCTION"),
        _block("furniture", "1"),
        _block("heading", "1.1 SCOPE"),
        _block("text", "合成正文。"),
    ]
    assert TreeCatalogBuilder._split_chapter_opener(
        after,
        0,
        page_index=0,
        page_numbers={0: 1},
    ) == ("chapter 1", "CHAPTER 1 INTRODUCTION", "introduction")


def test_split_chapter_opener_rejects_furniture_page_numbers_on_both_sides(
    tmp_path: Path,
) -> None:
    """A running page number before or after the name never starts a chapter."""
    before = [
        _page(
            index,
            [
                _block("furniture", "CHAPTER"),
                _block("furniture", str(index + 1)),
                _block("heading", "RUNNING SECTION"),
                _block("text", "合成正文。"),
            ],
        )
        for index in range(6)
    ]
    _seed_cache(tmp_path / "before", before)
    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=5), tmp_path / "before")
    assert [section for section in sections if section["level"] == 1] == []

    after = [
        _page(
            index,
            [
                _block("furniture", "CHAPTER"),
                _block("heading", "RUNNING SECTION"),
                _block("furniture", str(index + 1)),
                _block("text", "合成正文。"),
            ],
        )
        for index in range(6)
    ]
    _seed_cache(tmp_path / "after", after)
    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=5), tmp_path / "after")
    assert [section for section in sections if section["level"] == 1] == []


def test_split_chapter_opener_keeps_a_real_number_beside_running_page_numbers(
    tmp_path: Path,
) -> None:
    """Pagination on every page must not hide a real split chapter opener."""
    pages = [
        _page(index, [_block("text", "合成正文。"), _block("furniture", str(index + 1))])
        for index in range(6)
    ]
    pages.extend(
        [
            _page(
                10,
                [
                    _block("furniture", "CHAPTER"),
                    _block("furniture", "2"),
                    _block("heading", "FIRST"),
                ],
            ),
            _page(
                20,
                [
                    _block("furniture", "CHAPTER"),
                    _block("heading", "SECOND"),
                    _block("furniture", "3"),
                ],
            ),
        ]
    )
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=20), tmp_path)
    chapters = [
        (section["title"], section["start_page"]) for section in sections if section["level"] == 1
    ]

    assert chapters == [("CHAPTER 2 FIRST", 10), ("CHAPTER 3 SECOND", 20)]


def test_a_real_chapter_opener_on_a_page_numbered_like_its_chapter(
    tmp_path: Path,
) -> None:
    """The page's ``1.1`` section proves chapter 1 on printed page 1."""
    pages = [
        _page(
            0,
            [
                _block("furniture", "CHAPTER"),
                _block("furniture", "1"),
                _block("heading", "INTRODUCTION"),
                _block("heading", "1.1 SCOPE"),
                _block("text", "合成正文。"),
            ],
        )
    ]
    pages.extend(
        _page(index, [_block("text", "合成正文。"), _block("furniture", str(index + 1))])
        for index in range(1, 6)
    )
    pages.append(
        _page(
            6,
            [
                _block("furniture", "CHAPTER"),
                _block("furniture", "2"),
                _block("heading", "NEXT"),
                _block("heading", "2.1 SCOPE"),
            ],
        )
    )
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=6), tmp_path)
    chapters = [
        (section["title"], section["start_page"]) for section in sections if section["level"] == 1
    ]

    assert chapters == [("CHAPTER 1 INTRODUCTION", 0), ("CHAPTER 2 NEXT", 6)]


def test_running_page_numbers_need_a_pagination_pattern() -> None:
    pages = [_page(index, [_block("furniture", str(index + 1))]) for index in range(8)]
    assert TreeCatalogBuilder._running_page_numbers(pages) == {
        index: index + 1 for index in range(8)
    }

    # Two openers whose numerals happen to differ from their pages are not a
    # pagination model, so they stay chapter numbers.
    sparse = [
        _page(0, [_block("furniture", "3")]),
        _page(40, [_block("furniture", "4")]),
    ]
    assert TreeCatalogBuilder._running_page_numbers(sparse) == {}
