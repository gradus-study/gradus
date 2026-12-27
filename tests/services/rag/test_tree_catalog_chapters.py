# MIT-licensed project file (not derived from DeepTutor sources).
"""Chapter nodes of the tree catalog: where they start, their names, levels and number.

All parse-cache fixtures are synthetic (invented headings and short strings).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from deeptutor.services.rag.pipelines.library_search.book_catalog import (
    TreeCatalogBuilder,
    TreeDocument,
    TreeSection,
)
from deeptutor.services.rag.pipelines.library_search.fulltext_index.section_view import (
    SectionViewAnnotator,
    section_title_for_page,
)
from tests._support.parsed_pages import DIGEST
from tests._support.parsed_pages import block as _block
from tests._support.parsed_pages import document as _document
from tests._support.parsed_pages import page as _page
from tests._support.parsed_pages import seed_cache as _seed_cache
from tests._support.parsed_pages import toc_pages as _toc_pages


def test_single_chapter_head_does_not_create_chapter_nodes(tmp_path: Path) -> None:
    pages = [
        _page(0, [_block("heading", "目录")]),
        _page(1, [_block("furniture", "第一章"), _block("furniture", "合成主题")]),
        _page(2, [_block("text", "合成正文。")]),
    ]
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=2), tmp_path)

    # One chapter head is not enough evidence; it stays out of the catalog and
    # ``build`` falls back to the whole-book section.
    assert sections == []


def test_english_book_without_chapter_markers_keeps_its_sections(
    tmp_path: Path,
) -> None:
    pages = [
        _page(0, [_block("heading", "Introduction")]),
        _page(1, [_block("heading", "Methods")]),
        _page(2, [_block("heading", "Results")]),
    ]
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=2), tmp_path)

    assert [(s["title"], s["start_page"], s["level"]) for s in sections] == [
        ("Introduction", 0, 2),
        ("Methods", 1, 2),
        ("Results", 2, 2),
    ]


def test_chapter_nodes_survive_section_sampling() -> None:
    items = [
        {"title": "第一章", "start_page": 0, "end_page": 9, "level": 1},
        {"title": "第二章", "start_page": 10, "end_page": 19, "level": 1},
    ] + [
        {"title": f"节{index}", "start_page": index, "end_page": index, "level": 2}
        for index in range(30)
    ]

    sampled = TreeCatalogBuilder._sample_sections(items, 6)

    assert {item["title"] for item in sampled if item["level"] == 1} == {
        "第一章",
        "第二章",
    }
    assert len(sampled) == 6

    many_chapters = [
        {"title": f"第{index}章", "start_page": index, "end_page": index, "level": 1}
        for index in range(6)
    ] + [
        {"title": f"节{index}", "start_page": index, "end_page": index, "level": 2}
        for index in range(6)
    ]
    capped = TreeCatalogBuilder._sample_sections(many_chapters, 3)
    assert len(capped) == 3
    assert len([item for item in capped if item["level"] == 1]) == 1

    # A book with more chapters than the catalog cap samples them evenly
    # instead of pushing every section out.
    huge = [
        {"title": f"第{index}章", "start_page": index, "end_page": index, "level": 1}
        for index in range(124)
    ] + [
        {"title": f"节{index}", "start_page": index, "end_page": index, "level": 2}
        for index in range(40)
    ]
    huge_capped = TreeCatalogBuilder._sample_sections(huge, 80)
    assert len(huge_capped) <= 80
    assert len([item for item in huge_capped if item["level"] == 1]) <= 80 // 3
    assert any(item["level"] == 2 for item in huge_capped)

    assert TreeCatalogBuilder._sample_sections(items, None) == items


def test_repeated_running_header_keeps_one_chapter_head(tmp_path: Path) -> None:
    pages = [
        _page(0, [_block("heading", "目录")]),
        _page(
            1,
            [_block("furniture", "第一章"), _block("furniture", "合成主题")],
        ),
        _page(2, [_block("furniture", "第一章"), _block("furniture", "合成主题")]),
        _page(
            3,
            [_block("furniture", "第二章"), _block("furniture", "另一主题")],
        ),
    ]
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=3), tmp_path)
    chapters = [section for section in sections if section["level"] == 1]

    assert [(s["title"], s["start_page"], s["end_page"]) for s in chapters] == [
        ("第一章 合成主题", 1, 2),
        ("第二章 另一主题", 3, 3),
    ]


def test_section_and_chapter_levels_round_trip() -> None:
    document = TreeDocument(
        document_key="synthetic.pdf",
        source_digest=DIGEST,
        file_name="synthetic.pdf",
        min_page=0,
        max_page=5,
        sections=(
            TreeSection("第一章 合成主题", 2, 5, "page", 1),
            TreeSection("第一节 | 合成小节", 2, 3, "page", 2),
        ),
        parse_state={"file": "ovisocr@3.json", "size": 12, "mtime_ns": 34},
    )

    restored = TreeCatalogBuilder._deserialize(
        json.loads(json.dumps(TreeCatalogBuilder._serialize([document])))
    )

    assert restored == [document]
    assert [section.level for section in restored[0].sections] == [1, 2]


def test_old_section_without_level_reads_as_two() -> None:
    payload = {
        "catalog_version": 3,
        "rule_version": 1,
        "documents": [
            {
                "document_key": "synthetic.pdf",
                "source_digest": DIGEST,
                "file_name": "synthetic.pdf",
                "min_page": 0,
                "max_page": 5,
                "parse_state": {"file": "", "size": 0, "mtime_ns": 0},
                "sections": [
                    {
                        "title": "旧节",
                        "start_page": 0,
                        "end_page": 5,
                        "locator_kind": "page",
                    }
                ],
            }
        ],
    }

    documents = TreeCatalogBuilder._deserialize(payload)

    assert documents[0].sections[0].level == 2


def test_section_view_prefers_the_section_over_its_chapter() -> None:
    sections = [
        {"title": "第一章", "start_page": 2, "end_page": 9, "level": 1},
        {"title": "第一节", "start_page": 2, "end_page": 4, "level": 2},
        {"title": "第二节", "start_page": 5, "end_page": 9, "level": 2},
    ]

    assert section_title_for_page(sections, 3) == "第一节"
    assert section_title_for_page(sections, 5) == "第二节"
    assert section_title_for_page(sections, 0) is None
    legacy = [
        {"title": "早", "start_page": 0, "end_page": 9},
        {"title": "晚", "start_page": 0, "end_page": 9},
    ]
    assert section_title_for_page(legacy, 4) == "早"


def test_page_map_sections_include_chapters_for_search_views(
    tmp_path: Path,
) -> None:
    _seed_cache(tmp_path, _toc_pages())
    chunks = [
        {
            "document_key": "synthetic.pdf",
            "source_digest": DIGEST,
            "locator_kind": "page",
            "page_index": 2,
            "content": "合成正文一。",
        },
        {
            "document_key": "synthetic.pdf",
            "source_digest": DIGEST,
            "locator_kind": "page",
            "page_index": 3,
            "content": "合成正文二。",
        },
        {
            "document_key": "synthetic.pdf",
            "source_digest": DIGEST,
            "locator_kind": "page",
            "page_index": 5,
            "content": "合成正文四。",
        },
    ]

    sections = SectionViewAnnotator(tmp_path).sections(chunks)

    assert sections is not None
    assert any(section.get("level") == 1 for section in sections)
    views = SectionViewAnnotator(tmp_path).annotate(chunks)
    assert views[1]["search_view"].endswith("第一节 | 合成小节")


def test_running_page_headers_do_not_create_per_page_chapters(tmp_path: Path) -> None:
    pages = [
        _page(
            0,
            [
                _block("heading", "目录"),
                _block("text", "第一章 绪论 ..... 3"),
                _block("text", "第二章 线性表 ..... 9"),
                _block("text", "第三章 树 ..... 20"),
            ],
        ),
        _page(1, [_block("heading", "第一章 绪论"), _block("text", "正文一。")]),
        _page(2, [_block("furniture", "第二章"), _block("text", "例 2.1")]),
        _page(3, [_block("furniture", "第二章"), _block("text", "解：正文继续。")]),
        _page(
            4,
            [
                _block("furniture", "第二章"),
                _block("heading", "第一节 | 线性表的定义"),
                _block("text", "正文二。"),
            ],
        ),
        _page(5, [_block("furniture", "第二章"), _block("text", "正文三。")]),
        # A heading-style running header later in the chapter is no new start.
        _page(6, [_block("heading", "第二章 续论"), _block("text", "正文四。")]),
    ]
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=6), tmp_path)
    chapters = [
        (section["title"], section["start_page"]) for section in sections if section["level"] == 1
    ]

    assert chapters == [("第一章 绪论", 1), ("第二章", 2)]


def test_english_running_headers_and_page_numbers_keep_one_chapter(
    tmp_path: Path,
) -> None:
    pages = [
        _page(
            0,
            [
                _block("heading", "Contents"),
                _block("text", "Chapter 1 Breadth ..... 1"),
                _block("text", "Chapter 2 Vectors ..... 9"),
            ],
        ),
        _page(1, [_block("furniture", "Chapter 1 The Breadth and Depth of DSP 3")]),
        _page(2, [_block("furniture", "Chapter 1 The Breadth and Depth of DSP 5")]),
        _page(3, [_block("furniture", "Chapter 1 The Breadth and Depth of DSP 7")]),
        _page(
            4,
            [
                _block("furniture", "CHAPTER 2"),
                _block("text", "In this chapter we study vectors."),
            ],
        ),
        _page(5, [_block("furniture", "CHAPTER 2"), _block("text", "More prose.")]),
    ]
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=5), tmp_path)
    chapters = [
        (section["title"], section["start_page"]) for section in sections if section["level"] == 1
    ]

    assert chapters == [("Chapter 1 The Breadth and Depth of DSP", 1), ("CHAPTER 2", 4)]


def test_repeated_chapter_number_under_a_new_part_stays(tmp_path: Path) -> None:
    pages = [
        _page(1, [_block("heading", "第一章 总论")]),
        _page(2, [_block("heading", "第二章 脏腑")]),
        _page(30, [_block("heading", "第一章 概论")]),
        _page(31, [_block("heading", "第二章 证治")]),
        _page(60, [_block("heading", "第一章 概论")]),
    ]
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=60), tmp_path)
    chapters = [section["title"] for section in sections if section["level"] == 1]

    # A new part restarts the numbering under a different title; the same
    # title under the same marker keeps its first page only.
    assert chapters == ["第一章 总论", "第二章 脏腑", "第一章 概论", "第二章 证治"]


def test_single_character_chapter_name_is_kept(tmp_path: Path) -> None:
    pages = [
        _page(1, [_block("furniture", "第四章"), _block("furniture", "树")]),
        _page(2, [_block("furniture", "第五章"), _block("furniture", "图")]),
    ]
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=2), tmp_path)
    chapters = [section["title"] for section in sections if section["level"] == 1]

    assert chapters == ["第四章 树", "第五章 图"]


def test_catalog_limit_counts_chapter_nodes_too(tmp_path: Path) -> None:
    _seed_cache(tmp_path, _toc_pages())

    sections = TreeCatalogBuilder._pdf_sections(_document(), tmp_path, limit=2)

    assert len(sections) == 2
    assert any(section["level"] == 1 for section in sections)
    assert any(section["level"] == 2 for section in sections)


def test_english_chapter_number_keeps_its_first_body_page(tmp_path: Path) -> None:
    pages = [
        _page(1, [_block("heading", "Chapter 1 First Part")]),
        _page(2, [_block("heading", "Chapter 2 Middle")]),
        _page(30, [_block("heading", "Chapter 1 Another Part")]),
        _page(31, [_block("text", "body")]),
    ]
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=31), tmp_path)
    chapters = [section["title"] for section in sections if section["level"] == 1]

    assert chapters == ["Chapter 1 First Part", "Chapter 2 Middle"]


def test_chapter_style_heading_without_a_recorded_head_stays_section(
    tmp_path: Path,
) -> None:
    pages = [
        _page(
            0,
            [
                _block("heading", "目录"),
                _block("text", "第一章 甲 ..... 2"),
                _block("text", "第二章 乙 ..... 3"),
                _block("text", "第三章 丁 ..... 4"),
            ],
        ),
        _page(1, [_block("furniture", "第一章"), _block("furniture", "甲")]),
        _page(
            2,
            [
                _block("furniture", "第二章"),
                _block("furniture", "乙"),
                _block("heading", "第二章 丙"),
                _block("text", "正文。"),
            ],
        ),
        _page(
            3,
            [
                *[_block("text", f"正文{index}。") for index in range(8)],
                _block("heading", "第三章 丁"),
            ],
        ),
    ]
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=3), tmp_path)
    chapters = {section["title"] for section in sections if section["level"] == 1}
    section_nodes = {section["title"] for section in sections if section["level"] == 2}

    assert chapters == {"第一章 甲", "第二章 丙"}
    # Recorded chapter marker: the level-2 chapter heading goes away.
    assert "第二章 丙" not in section_nodes
    # No chapter head was recorded for it: keep the heading as a section.
    assert "第三章 丁" in section_nodes
