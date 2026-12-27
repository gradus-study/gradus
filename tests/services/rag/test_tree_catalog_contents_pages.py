# MIT-licensed project file (not derived from DeepTutor sources).
"""Printed contents pages: which pages they are, and that they are no chapters.

All parse-cache fixtures are synthetic (invented headings and short strings).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder
from tests._support.parsed_pages import block as _block
from tests._support.parsed_pages import document as _document
from tests._support.parsed_pages import page as _page
from tests._support.parsed_pages import seed_cache as _seed_cache
from tests._support.parsed_pages import toc_pages as _toc_pages


def test_toc_pages_are_skipped_and_body_chapters_become_level_one(
    tmp_path: Path,
) -> None:
    _seed_cache(tmp_path, _toc_pages())

    sections = TreeCatalogBuilder._pdf_sections(_document(), tmp_path)
    by_title = {section["title"]: section for section in sections}

    assert "第一章 总则" not in by_title
    assert "第二章 过程" not in by_title
    assert "第三章 收尾" not in by_title
    chapters = [section for section in sections if section["level"] == 1]
    assert [(s["title"], s["start_page"], s["end_page"]) for s in chapters] == [
        ("第一章 合成主题", 2, 3),
        ("第二章 另一主题", 4, 5),
    ]
    section_nodes = [section for section in sections if section["level"] == 2]
    assert {s["title"] for s in section_nodes} == {
        "第一节 | 合成小节",
        "第一节 | 另一小节",
    }
    assert all(s["start_page"] >= 2 for s in section_nodes)


def test_toc_continuation_with_split_entries_is_skipped(tmp_path: Path) -> None:
    pages = [
        _page(
            0,
            [
                _block("heading", "目录"),
                _block("text", "第一章 总则 ..... 3"),
                _block("text", "第一节 开端 ..... 4"),
            ],
        ),
        _page(
            1,
            [
                _block("furniture", "第二章"),
                _block("heading", "过程"),
                _block("text", "9"),
                _block("furniture", "第三章"),
                _block("heading", "收尾"),
                _block("text", "20"),
                _block("furniture", "第四章"),
                _block("heading", "附录"),
                _block("text", "31"),
            ],
        ),
        _page(
            2,
            [
                _block("furniture", "第一章"),
                _block("furniture", "合成主题"),
                _block("heading", "第一节 | 合成小节"),
            ],
        ),
        _page(
            3,
            [_block("furniture", "第二章"), _block("furniture", "另一主题")],
        ),
    ]
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=3), tmp_path)

    assert [s["title"] for s in sections if s["level"] == 1] == [
        "第一章 合成主题",
        "第二章 另一主题",
    ]
    assert "第二章 过程" not in {s["title"] for s in sections}


def test_whole_page_multiline_text_toc_start_is_skipped(tmp_path: Path) -> None:
    pages = [
        _page(
            0,
            [
                _block(
                    "text",
                    "目录\n第一章 总则 ..... 3\n第一节 开端 ..... 4\n第二章 过程 ..... 9",
                ),
            ],
        ),
        _page(
            1,
            [
                _block(
                    "text",
                    "第三章 收尾 ..... 20\n第一节 终点 ..... 21\n第四章 附录 ..... 30",
                ),
            ],
        ),
        _page(
            2,
            [_block("heading", "第一章 合成主题"), _block("text", "合成正文一。")],
        ),
        _page(
            3,
            [_block("heading", "第二章 另一主题"), _block("text", "合成正文二。")],
        ),
    ]
    _seed_cache(tmp_path, pages)

    assert TreeCatalogBuilder._toc_page_indexes(pages) == {0, 1}
    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=3), tmp_path)
    titles = {section["title"] for section in sections}
    assert "第一章 总则" not in titles
    assert "第三章 收尾" not in titles
    assert [section["title"] for section in sections if section["level"] == 1] == [
        "第一章 合成主题",
        "第二章 另一主题",
    ]


def test_table_of_contents_start_page_is_recognized(tmp_path: Path) -> None:
    pages = [
        _page(
            0,
            [
                _block("heading", "Table of Contents"),
                _block("text", "Chapter 1 Breadth ..... 1"),
                _block("text", "Chapter 2 Vectors ..... 9"),
                _block("text", "Chapter 3 Signals ..... 20"),
            ],
        ),
        _page(
            1,
            [_block("heading", "Chapter 1 Breadth"), _block("text", "Synthetic body.")],
        ),
    ]
    _seed_cache(tmp_path, pages)

    assert TreeCatalogBuilder._toc_page_indexes(pages) == {0}
    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=1), tmp_path)
    headings = [section["title"] for section in sections if section["level"] == 2]
    assert "Chapter 1 Breadth" in headings


def test_bilingual_toc_title_is_recognized() -> None:
    pages = [
        _page(
            0,
            [
                _block("heading", "目录 CONTENTS"),
                _block("text", "第一章 总则 ..... 3"),
                _block("text", "第二章 过程 ..... 9"),
            ],
        )
    ]

    assert TreeCatalogBuilder._toc_page_indexes(pages) == {0}


def test_single_page_contents_at_a_glance_is_not_a_section(tmp_path: Path) -> None:
    """The brief contents title page is a TOC page though no contents follows."""
    pages = [
        _page(
            0,
            [
                _block("heading", "Contents at a Glance"),
                _block("text", "Chapter 1 Breadth 1"),
                _block("text", "Chapter 2 Vectors 9"),
            ],
        ),
        _page(
            1,
            [_block("heading", "Chapter 1 Breadth"), _block("text", "Synthetic body.")],
        ),
        _page(
            2,
            [_block("heading", "Chapter 2 Vectors"), _block("text", "Synthetic body.")],
        ),
    ]
    _seed_cache(tmp_path, pages)

    assert TreeCatalogBuilder._toc_page_indexes(pages) == {0}
    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=2), tmp_path)
    titles = [section["title"] for section in sections]
    assert "Contents at a Glance" not in titles
    assert "Chapter 1 Breadth" in titles


@pytest.fixture
def table_shaped_toc_pages(tmp_path: Path):
    """TOC rows OCR'd into empty-text tables still continue the contents run.

    ``table_html`` carries the marker rows, the chapter title stays a heading
    and the page number a digit-only short text block, as in the real
    《医学物理学》 pages 15/16.
    """
    pages = [
        _page(
            0,
            [
                _block("heading", "目录"),
                _block("heading", "第一章 力学基本定律"),
                _block(
                    "table",
                    "",
                    table_html=(
                        "<table><tr><td>第一节 运动的描述</td><td>1</td></tr>"
                        "<tr><td>第二节 运动定律</td><td>5</td></tr></table>"
                    ),
                ),
                _block("heading", "第二章 流体力学 血液流动 28"),
                _block(
                    "table",
                    "",
                    table_html=("<table><tr><td>第一节 理想流体</td><td>28</td></tr></table>"),
                ),
                _block("furniture", "13"),
            ],
        ),
        _page(
            1,
            [
                _block(
                    "text",
                    "第三节 阻尼振动 ..... 50\n一、阻尼振动 ..... 50\n二、受迫振动和共振 ..... 51",
                ),
                _block("heading", "第三章 振动"),
                _block(
                    "text",
                    "第一节 简谐振动 ..... 43\n第二节 简谐振动的合成 ..... 46",
                ),
                _block("heading", "第四章 机械波"),
                _block("furniture", "14"),
            ],
        ),
        _page(
            2,
            [
                _block(
                    "table",
                    "",
                    table_html=(
                        "<table><tr><td>第四节 多普勒效应</td><td>63</td></tr>"
                        "<tr><td>第五节 声波</td><td>64</td></tr>"
                        "<tr><td>第六节 超声波</td><td>67</td></tr></table>"
                    ),
                ),
                _block("heading", "第五章 分子动理论 液体的表面现象"),
                _block("text", "73"),
                _block(
                    "table",
                    "",
                    table_html=(
                        "<table><tr><td>第一节 分子动理论</td><td>73</td></tr>"
                        "<tr><td>第二节 理想气体</td><td>75</td></tr></table>"
                    ),
                ),
                _block("furniture", "15"),
            ],
        ),
        _page(
            3,
            [
                _block(
                    "table",
                    "",
                    table_html=("<table><tr><td>第三节 循环过程</td><td>96</td></tr></table>"),
                ),
                _block("heading", "第六章 热力学基础"),
                _block("text", "90"),
                _block(
                    "table",
                    "",
                    table_html=(
                        "<table><tr><td>第一节 热力学的基本概念</td><td>90</td></tr>"
                        "<tr><td>第二节 热力学第一定律</td><td>91</td></tr></table>"
                    ),
                ),
                _block("heading", "第七章 静电场"),
                _block("text", "104"),
                _block(
                    "table",
                    "",
                    table_html=("<table><tr><td>第一节 电场</td><td>104</td></tr></table>"),
                ),
                _block("furniture", "16"),
            ],
        ),
        # Body chapter opening: bare marker + name furniture, study goals and
        # real prose paragraphs. Must stay out of the TOC set.
        _page(
            4,
            [
                _block("furniture", "第五章"),
                _block("furniture", "分子动理论 液体的表面现象"),
                _block("heading", "学习要求"),
                _block(
                    "text",
                    "1. 掌握理想气体分子的状态方程、压强公式、能量公式；弯曲液面的附加压强。\n\n"
                    "2. 理解理想气体分子的微观模型、分子动理论的统计方法、液体的表面现象。",
                ),
                _block(
                    "text",
                    "分子动理论从物质的微观结构出发，用统计的方法研究大量分子的热运动，"
                    "本章讨论理想气体的压强与能量以及液体的表面现象。",
                ),
            ],
        ),
        _page(
            5,
            [
                _block("furniture", "第五章 分子动理论 液体的表面现象"),
                _block(
                    "text",
                    "当分子间距离大于平衡距离时，分子间表现为引力，随着距离增大，引力趋近于零。",
                ),
            ],
        ),
        _page(
            6,
            [
                _block("furniture", "第六章"),
                _block("furniture", "热力学基础"),
                _block("heading", "学习要求"),
                _block("text", "掌握热力学第一定律及其在理想气体各过程中的应用。"),
            ],
        ),
    ]
    _seed_cache(tmp_path, pages)
    return tmp_path, pages


def test_table_toc_rows_keep_all_four_continuation_pages(table_shaped_toc_pages) -> None:
    tmp_path, pages = table_shaped_toc_pages

    assert TreeCatalogBuilder._toc_page_indexes(pages) == {0, 1, 2, 3}


def test_table_toc_pages_are_excluded_from_body_chapter_sections(table_shaped_toc_pages) -> None:
    tmp_path, _pages = table_shaped_toc_pages

    chapters = [
        (section["title"], section["start_page"])
        for section in TreeCatalogBuilder._pdf_sections(_document(max_page=6), tmp_path)
        if section["level"] == 1
    ]
    assert chapters == [
        ("第五章 分子动理论 液体的表面现象", 4),
        ("第六章 热力学基础", 6),
    ]


def test_body_chapter_opening_with_learning_requirements_is_not_toc() -> None:
    blocks = [
        _block("furniture", "第五章"),
        _block("furniture", "分子动理论 液体的表面现象"),
        _block("heading", "学习要求"),
        _block(
            "text",
            "1. 掌握理想气体分子的状态方程、压强公式、能量公式；弯曲液面的附加压强。\n\n"
            "2. 理解理想气体分子的微观模型、分子动理论的统计方法、液体的表面现象。",
        ),
        _block(
            "table",
            "",
            table_html=(
                "<table><tr><td>第一节 分子动理论</td><td>73</td></tr>"
                "<tr><td>第二节 理想气体</td><td>75</td></tr></table>"
            ),
        ),
    ]

    assert TreeCatalogBuilder._toc_like_page(blocks) is False


def test_exercise_page_with_short_lines_is_not_toc() -> None:
    blocks = [
        _block("heading", "习题"),
        _block("text", "1. 求质点的运动方程。"),
        _block("text", "2. 计算两点的相差。"),
        _block("text", "3. 讨论阻尼振动的能量。"),
        _block("text", "4. 说明驻波的形成。"),
    ]

    assert TreeCatalogBuilder._toc_like_page(blocks) is False


def test_toc_start_must_be_near_the_front() -> None:
    pages = [_page(index, [_block("text", "合成正文。")]) for index in range(50)]
    pages[45] = _page(
        45,
        [
            _block("heading", "目录"),
            _block("text", "第一章 总则 ..... 3"),
            _block("text", "第二章 过程 ..... 9"),
        ],
    )

    assert TreeCatalogBuilder._toc_page_indexes(pages) == set()


def test_exercise_glossary_and_index_pages_are_not_toc() -> None:
    pages = [
        _page(
            0,
            [
                _block("heading", "目录"),
                _block("text", "第一章 总则 ..... 3"),
                _block("text", "第二章 过程 ..... 9"),
            ],
        ),
        _page(
            1,
            [
                _block("heading", "习题"),
                _block("text", "1. 计算 第一节 的篇幅。"),
                _block("text", "2. 证明 第二章 的结论。"),
                _block("text", "3. 讨论 随后的细节。"),
            ],
        ),
        _page(
            2,
            [
                _block("heading", "术语表"),
                _block("text", "线性表 linear list 12"),
                _block("text", "顺序表 sequential list 13"),
                _block("text", "链表 linked list 14"),
            ],
        ),
        _page(
            3,
            [
                _block("heading", "索引"),
                _block("text", "abstract 12"),
                _block("text", "algorithm 15"),
                _block("text", "array 18"),
            ],
        ),
    ]

    assert TreeCatalogBuilder._toc_page_indexes(pages) == {0}
