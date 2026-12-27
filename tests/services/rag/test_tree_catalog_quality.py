"""Reader-catalog quality rules on real-book OCR shapes.

Every fixture is invented: synthetic headings, synthetic prose and synthetic
page furniture. No textbook text is used.
"""

from __future__ import annotations

from typing import Any

from deeptutor.services.rag.pipelines.library_search.book_catalog import (
    TreeCatalogBuilder,
)


def _block(kind: str, text: str, **extra: Any) -> dict[str, Any]:
    return {"kind": kind, "text": text, **extra}


def _page(index: int, blocks: list[dict[str, Any]]) -> dict[str, Any]:
    return {"page_index": index, "blocks": blocks}


def _body(index: int, text: str = "Synthetic body prose that fills the page.") -> dict[str, Any]:
    return _page(index, [_block("text", text)])


def _contents_rows(prefix: str) -> list[dict[str, Any]]:
    """Five numbered rows with printed folios, no ``Contents`` title."""
    return [
        _block("text", f"Chapter 1 {prefix} Alpha 3"),
        _block("text", f"1.1 {prefix} First Part 4"),
        _block("text", f"Chapter 2 {prefix} Beta 9"),
        _block("text", f"2.1 {prefix} Second Part 10"),
        _block("text", f"Chapter 3 {prefix} Gamma 15"),
    ]


def _chapter(index: int, number: str, name: str) -> dict[str, Any]:
    return _page(
        index,
        [
            _block("furniture", f"Chapter {number}"),
            _block("heading", name),
            _block("heading", f"{number}.1 Synthetic Section"),
            _block("text", "Synthetic prose that belongs to the chapter opening."),
        ],
    )


# --- group 1: contents pages ------------------------------------------------


def test_untitled_contents_rows_start_a_run() -> None:
    pages = [
        _page(0, _contents_rows("Alpha")),
        _page(1, _contents_rows("Beta")),
        _body(2),
    ]

    assert TreeCatalogBuilder._toc_page_indexes(pages) == {0, 1}


def test_contents_table_rows_are_rows() -> None:
    table = (
        "<table>"
        "<tr><td>Chapter 1</td><td>Alpha</td><td>3</td></tr>"
        "<tr><td>1.1</td><td>First Part</td><td>4</td></tr>"
        "<tr><td>Chapter 2</td><td>Beta</td><td>9</td></tr>"
        "<tr><td>2.1</td><td>Second Part</td><td>10</td></tr>"
        "</table>"
    )
    pages = [
        _page(0, [_block("heading", "Contents"), _block("table", "", table_html=table)]),
        _body(1),
    ]

    assert TreeCatalogBuilder._toc_page_indexes(pages) == {0}


def test_table_with_body_prose_is_not_a_contents_page() -> None:
    table = (
        "<table>"
        "<tr><td>Chapter 1</td><td>Alpha</td><td>3</td></tr>"
        "<tr><td>Chapter 2</td><td>Beta</td><td>9</td></tr>"
        "</table>"
    )
    page = [
        _block("table", "", table_html=table),
        _block(
            "text",
            "Synthetic body prose that continues the chapter for many words and "
            "keeps going so that this paragraph is clearly longer than eighty "
            "characters in total.",
        ),
    ]

    assert TreeCatalogBuilder._toc_like_page(page) is False


def test_long_toc_rows_with_blank_lines_are_not_prose() -> None:
    """A contents page can arrive as one block with blank lines between rows."""
    raw = "\n\n".join(
        (
            "Chapter 1 Synthetic Title About Long Signals and Systems 3",
            "Chapter 2 Another Synthetic Title About Long Filters 9",
            "Chapter 3 A Third Synthetic Title About Long Channels 15",
        )
    )
    blocks = [_block("text", raw)]

    assert TreeCatalogBuilder._toc_metrics(blocks)["prose"] == 0
    assert TreeCatalogBuilder._toc_like_page(blocks) is True


def test_body_paragraphs_with_blank_lines_are_prose() -> None:
    raw = (
        "Synthetic prose paragraph that runs long enough to be body text here.\n\n"
        "A second synthetic paragraph also runs long enough to be ordinary prose."
    )
    blocks = [_block("text", raw)]

    assert TreeCatalogBuilder._toc_metrics(blocks)["prose"] == 1
    assert TreeCatalogBuilder._toc_like_page(blocks) is False


def test_brief_contents_and_folio_titles() -> None:
    pages = [
        _page(
            0,
            [
                _block("heading", "Brief Contents"),
                _block("text", "Chapter 1 Alpha 3"),
                _block("text", "Chapter 2 Beta 9"),
            ],
        ),
        _page(
            1,
            [_block("heading", "vi Contents"), _block("text", "Chapter 3 Gamma 15")],
        ),
        _body(2),
    ]

    assert TreeCatalogBuilder._toc_page_indexes(pages) == {0, 1}


def test_contents_at_a_glance_is_a_one_page_contents_run() -> None:
    """The title itself must match; a following contents page is not required."""
    assert TreeCatalogBuilder._toc_title_line("Contents at a Glance") is True
    pages = [
        _page(
            0,
            [
                _block("heading", "Contents at a Glance"),
                _block("text", "Chapter 1 Alpha 3"),
                _block("text", "Chapter 2 Beta 9"),
            ],
        ),
        _body(1),
    ]

    assert TreeCatalogBuilder._toc_page_indexes(pages) == {0}


def test_single_page_brief_contents_needs_no_following_contents_page() -> None:
    pages = [
        _page(
            0,
            [
                _block("heading", "Brief Contents"),
                _block("text", "Chapter 1 Alpha 3"),
                _block("text", "Chapter 2 Beta 9"),
            ],
        ),
        _chapter(1, "1", "Alpha"),
    ]

    assert TreeCatalogBuilder._toc_page_indexes(pages) == {0}


def test_roman_words_in_heading_positions_are_not_page_numbers() -> None:
    """``Civil`` / ``Mix`` / ``Dim`` are all roman letters, none is a folio."""
    assert TreeCatalogBuilder._is_toc_row("Introduction to Civil") is False
    assert TreeCatalogBuilder._is_toc_row("Chapter 2 Mix") is False
    assert TreeCatalogBuilder._is_toc_row("Chapter 3 Dim") is False
    # Only the canonical spelling in one case is a printed roman folio.
    assert TreeCatalogBuilder._is_toc_row("Chapter 2 xiv") is True
    assert TreeCatalogBuilder._is_toc_row("Chapter 2 XIV") is True
    assert TreeCatalogBuilder._is_toc_row("Chapter 2 Iv") is False
    assert TreeCatalogBuilder._is_toc_row("Chapter 2 iix") is False
    roman_page = [
        _block("text", "Chapter 1 Alpha ..... iv"),
        _block("text", "Chapter 2 Beta ..... vi"),
    ]
    assert TreeCatalogBuilder._toc_like_page(roman_page) is True


def test_a_body_page_of_roman_words_is_not_a_contents_page() -> None:
    page = [
        _block("heading", "Introduction to Civil"),
        _block("heading", "Chapter 2 Mix"),
        _block("heading", "Chapter 3 Dim"),
    ]

    assert TreeCatalogBuilder._toc_like_page(page) is False


def test_image_only_page_inside_a_contents_run_is_bridged() -> None:
    pages = [
        _page(
            0,
            [_block("heading", "目录")]
            + [line for line in _contents_rows("Alpha")],
        ),
        _page(1, [_block("image", "")]),
        _page(2, _contents_rows("Beta")),
        _body(3),
    ]

    assert TreeCatalogBuilder._toc_page_indexes(pages) == {0, 1, 2}


def test_image_only_page_without_rows_after_it_is_not_bridged() -> None:
    pages = [
        _page(0, [_block("heading", "目录")] + _contents_rows("Alpha")),
        _page(1, [_block("image", "")]),
        _body(2),
    ]

    assert TreeCatalogBuilder._toc_page_indexes(pages) == {0}


def test_two_image_only_pages_inside_a_contents_run_are_bridged() -> None:
    pages = [
        _page(0, [_block("heading", "目录")] + _contents_rows("Alpha")),
        _page(1, [_block("image", "")]),
        _page(2, [_block("image", "")]),
        _page(3, _contents_rows("Beta")),
        _page(4, _contents_rows("Gamma")),
        _body(5),
    ]

    assert TreeCatalogBuilder._toc_page_indexes(pages) == {0, 1, 2, 3, 4}


def test_multi_page_list_of_figures_is_a_contents_run() -> None:
    pages = [
        _page(
            0,
            [
                _block("heading", "List of Figures"),
                _block("text", "Figure 1.1 Synthetic shape 3"),
                _block("text", "Figure 1.2 Synthetic curve 5"),
                _block("text", "Figure 1.3 Synthetic grid 8"),
                _block("text", "Figure 1.4 Synthetic loop 11"),
            ],
        ),
        _page(
            1,
            [
                _block("text", "Figure 2.1 Synthetic shape 21"),
                _block("text", "Figure 2.2 Synthetic curve 24"),
                _block("text", "Figure 2.3 Synthetic grid 27"),
                _block("text", "Figure 2.4 Synthetic loop 30"),
            ],
        ),
        _page(
            2,
            [
                _block("text", "Figure 3.1 Synthetic shape 41"),
                _block("text", "表 3-1 合成数据 44"),
                _block("text", "图 3-2 合成示意 47"),
                _block("text", "Figure 3.4 Synthetic loop 50"),
            ],
        ),
        _body(3),
    ]

    assert TreeCatalogBuilder._toc_page_indexes(pages) == {0, 1, 2}


# --- group 2: back matter ---------------------------------------------------


def test_index_page_stops_the_catalog() -> None:
    pages = [
        _chapter(0, "1", "Alpha"),
        _body(1),
        _chapter(2, "2", "Beta"),
        _body(3),
        _page(4, [_block("heading", "Index"), _block("text", "alpha, 3 beta, 9")]),
        _page(
            5,
            [
                _block("furniture", "Index"),
                _block("text", "gamma, 15"),
            ],
        ),
    ]

    assert TreeCatalogBuilder._back_matter_start(pages) == 4
    heads = TreeCatalogBuilder._chapter_heads(
        pages, TreeCatalogBuilder._toc_page_indexes(pages), 4
    )
    assert [head["title"] for head in heads] == ["Chapter 1 Alpha", "Chapter 2 Beta"]


def test_answers_to_exercises_stop_the_catalog() -> None:
    pages = [
        _chapter(0, "1", "Alpha"),
        _body(1),
        _chapter(2, "2", "Beta"),
        _page(3, [_block("heading", "Answers to Selected Exercises")]),
        _page(4, [_block("text", "1. Synthetic answer.")]),
    ]

    assert TreeCatalogBuilder._back_matter_start(pages) == 3


def test_notes_watermark_mid_page_does_not_truncate() -> None:
    pages = [
        _chapter(0, "1", "Alpha"),
        _body(1),
        _chapter(2, "2", "Beta"),
        _body(3),
        _chapter(4, "3", "Gamma"),
        _body(5),
        _chapter(6, "4", "Delta"),
        _body(7),
        _page(
            8,
            [
                _block("text", "Synthetic prose that continues the chapter."),
                _block("image", ""),
                _block("text", "More synthetic prose for this page."),
                _block("heading", "9.2 Synthetic Section"),
                _block("text", "Synthetic prose under the section heading."),
                _block("furniture", "NOTES"),
                _block("furniture", "NOTES"),
            ],
        ),
    ]

    assert TreeCatalogBuilder._back_matter_start(pages) is None


def test_references_chapter_is_not_back_matter() -> None:
    pages = [
        _chapter(0, "11", "Alpha"),
        _body(1),
        _page(
            2,
            [
                _block("furniture", "References"),
                _block("furniture", "12-293"),
                _block("heading", "Chapter 12\nReferences"),
                _block("text", "Synthetic citation one. Synthetic citation two."),
            ],
        ),
    ]

    assert TreeCatalogBuilder._back_matter_start(pages) is None


def test_split_references_header_does_not_truncate_chapters() -> None:
    names = [
        "Alpha",
        "Beta",
        "Gamma",
        "Delta",
        "Epsilon",
        "Zeta",
        "Eta",
        "Theta",
        "Iota",
        "Kappa",
        "Lambda",
        "Mu",
    ]
    pages = []
    for number, name in enumerate(names, start=1):
        pages.append(
            _page(
                len(pages),
                [
                    _block("furniture", "References"),
                    _block("furniture", "12-293"),
                    _block("heading", f"Chapter {number}"),
                    _block("heading", f"Synthetic Topic {name}"),
                    _block("text", "Synthetic prose that belongs to the chapter opening."),
                ],
            )
        )
        pages.append(_body(len(pages)))

    assert TreeCatalogBuilder._back_matter_start(pages) is None
    heads = TreeCatalogBuilder._chapter_heads(pages, set())
    titles = [head["title"] for head in heads]
    assert [
        f"Chapter {number} Synthetic Topic {name}"
        for number, name in enumerate(names, start=1)
    ] == titles


def test_real_references_back_matter_after_last_chapter_stops_the_catalog() -> None:
    pages = []
    for number in range(1, 13):
        pages.append(_chapter(len(pages), str(number), f"Topic {number}"))
        pages.append(_body(len(pages)))
    references = len(pages)
    pages.append(
        _page(
            references,
            [
                _block("heading", "References"),
                _block("text", "Synthetic back-matter citation."),
            ],
        )
    )
    pages.append(
        _page(
            len(pages),
            [_block("heading", "Index"), _block("text", "alpha, 3")],
        )
    )

    assert TreeCatalogBuilder._back_matter_start(pages) == references
    heads = TreeCatalogBuilder._chapter_heads(pages, set(), references)
    assert len(heads) == 12


def test_chinese_references_back_matter_after_last_chapter_stops_the_catalog() -> None:
    pages = []
    for number in range(1, 13):
        pages.append(
            _page(
                len(pages),
                [
                    _block("furniture", f"第{number}章"),
                    _block("heading", f"合成主题{number}"),
                    _block("text", "合成正文内容用于填充页面。"),
                ],
            )
        )
        pages.append(_body(len(pages)))
    references = len(pages)
    pages.append(
        _page(
            references,
            [
                _block("heading", "参考文献"),
                _block("text", "合成引用一。合成引用二。"),
            ],
        )
    )
    pages.append(
        _page(
            len(pages),
            [_block("heading", "索引"), _block("text", "合成主题，3")],
        )
    )

    assert TreeCatalogBuilder._back_matter_start(pages) == references


def test_misbound_index_before_a_later_chapter_is_not_back_matter() -> None:
    pages = [
        _chapter(0, "1", "Alpha"),
        _body(1),
        _page(2, [_block("heading", "Index"), _block("text", "alpha, 3")]),
        _page(3, [_block("text", "alpha, 3 beta, 9 gamma, 15")]),
        _chapter(4, "2", "Beta"),
    ]

    assert TreeCatalogBuilder._back_matter_start(pages) is None


def test_misbound_index_before_a_numeric_opener_keeps_later_chapter() -> None:
    """A bare numeral opener is a chapter start when the index is misbound."""
    pages = [
        _chapter(0, "1", "Alpha"),
        _body(1),
        _body(2),
        _body(3),
        _body(4),
        _page(5, [_block("heading", "Index"), _block("text", "alpha, 3")]),
        _body(6),
        _page(
            7,
            [
                _block("text", "2"),
                _block("heading", "Beta"),
                _block("heading", "2.1 Synthetic Section"),
                _block("text", "Synthetic prose that belongs to the chapter opening."),
            ],
        ),
        _body(8),
    ]

    back_matter = TreeCatalogBuilder._back_matter_start(pages)
    assert back_matter is None
    heads = TreeCatalogBuilder._chapter_heads(
        pages, TreeCatalogBuilder._toc_page_indexes(pages), back_matter
    )
    assert [head["title"] for head in heads] == ["Chapter 1 Alpha", "Chapter 2 Beta"]


def test_misbound_index_before_a_chinese_text_opener_keeps_later_chapter() -> None:
    """The text-marker path counts in the back-matter veto too."""
    pages = [
        _chapter(0, "1", "Alpha"),
        _body(1),
        _body(2),
        _body(3),
        _body(4),
        _page(5, [_block("heading", "Index"), _block("text", "alpha, 3")]),
        _body(6),
        _page(
            7,
            [
                _block("text", "第二章 合成主题"),
                _block("text", "合成正文内容用于填充页面。"),
            ],
        ),
        _body(8),
    ]

    back_matter = TreeCatalogBuilder._back_matter_start(pages)
    assert back_matter is None
    heads = TreeCatalogBuilder._chapter_heads(
        pages, TreeCatalogBuilder._toc_page_indexes(pages), back_matter
    )
    assert [head["title"] for head in heads] == ["Chapter 1 Alpha", "第二章 合成主题"]


# --- group 3: running headers and exercise titles ---------------------------


def test_exercise_heading_is_not_a_chapter() -> None:
    pages = [
        _chapter(0, "1", "Alpha"),
        _body(1),
        _page(
            2,
            [
                _block("furniture", "Chapter 1 Exercises"),
                _block("heading", "Exercises"),
                _block("text", "1.1 Synthetic exercise."),
            ],
        ),
        _chapter(3, "2", "Beta"),
    ]

    heads = TreeCatalogBuilder._chapter_heads(
        pages, TreeCatalogBuilder._toc_page_indexes(pages)
    )
    assert [head["title"] for head in heads] == ["Chapter 1 Alpha", "Chapter 2 Beta"]


def test_running_header_with_ocr_spacing_keeps_one_chapter() -> None:
    pages = [
        _chapter(0, "2", "Elementary Sockets"),
        _body(1),
        _page(
            2,
            [
                _block("furniture", "18 Elementar ySockets Chapter 2"),
                _block("text", "Synthetic prose that continues the chapter."),
            ],
        ),
        _page(
            3,
            [
                _block("furniture", "20 Elementary Sockets Chapter 2"),
                _block("text", "More synthetic prose for this page."),
            ],
        ),
    ]

    heads = TreeCatalogBuilder._chapter_heads(
        pages, TreeCatalogBuilder._toc_page_indexes(pages)
    )
    assert [head["page_index"] for head in heads] == [0]


def test_bilingual_chapter_opener_is_one_chapter_on_its_page() -> None:
    pages = [
        _page(
            0,
            [
                _block("heading", "第一章 信号"),
                _block("heading", "Chapter 1 Signals"),
                _block("text", "Synthetic prose that opens the chapter and fills the page."),
            ],
        ),
        _body(1),
    ]

    heads = TreeCatalogBuilder._chapter_heads(pages, set())

    assert len(heads) == 1
    assert heads[0]["page_index"] == 0


def test_bilingual_opener_keeps_its_page_when_a_header_repeats_later() -> None:
    pages = [
        _page(
            0,
            [
                _block("heading", "第一章 信号"),
                _block("heading", "Chapter 1 Signals"),
                _block("text", "Synthetic prose that opens the chapter and fills the page."),
            ],
        ),
        _body(1),
        _page(
            5,
            [
                _block("furniture", "Chapter 1 Signals"),
                _block("text", "Synthetic prose that continues the chapter."),
            ],
        ),
    ]

    heads = TreeCatalogBuilder._chapter_heads(pages, set())

    assert [head["page_index"] for head in heads] == [0]


def test_chinese_opener_and_english_running_head_are_one_chapter() -> None:
    """The opener prints only Chinese; later running heads print only English."""
    pages = [
        _page(
            4,
            [
                _block("heading", "第三章 无线信道"),
                _block("text", "Synthetic prose that opens the chapter and fills the page."),
            ],
        ),
        _page(
            5,
            [
                _block("furniture", "Chapter 3 Wireless Channels"),
                _block("text", "Synthetic prose that continues the chapter."),
            ],
        ),
        _body(6),
    ]

    heads = TreeCatalogBuilder._chapter_heads(pages, set())

    assert [(head["page_index"], head["title"]) for head in heads] == [
        (4, "第三章 无线信道")
    ]


# --- group 4: numbers, naming, gluing ---------------------------------------


def test_stacked_page_and_chapter_numerals() -> None:
    pages = [
        _page(
            0,
            [
                _block("text", "31"),
                _block("text", "2"),
                _block("heading", "The Address Architecture"),
                _block("text", "Synthetic prose that opens the chapter and fills most of the page."),
                _block("heading", "2.1 Introduction"),
            ],
        )
    ]

    heads = TreeCatalogBuilder._chapter_heads(pages, set())

    assert [(head["title"], head["page_index"]) for head in heads] == [
        ("Chapter 2 The Address Architecture", 0)
    ]


def test_page_number_under_a_header_is_not_a_chapter() -> None:
    pages = [
        _page(
            0,
            [
                _block("furniture", "Synthetic Circuits: Analysis and Design"),
                _block("furniture", "26"),
                _block("heading", "Mini Design Projects"),
                _block("text", "Synthetic prose about a design project."),
            ],
        )
    ]

    assert TreeCatalogBuilder._chapter_heads(pages, set()) == []


def test_text_page_number_at_the_page_top_is_not_a_chapter_opener() -> None:
    """OCR can deliver the running folio as a plain text block.

    Every page then starts ``1`` / heading / prose. Reading each numeral as a
    chapter number turns the running folios into one chapter per page.
    """
    names = ["Alpha", "Beta", "Gamma", "Delta", "Epsilon", "Zeta"]
    pages = [
        _page(
            index,
            [
                _block("text", str(index + 1)),
                _block("heading", f"Synthetic Topic {name}"),
                _block("text", "Synthetic prose that fills the rest of the page."),
            ],
        )
        for index, name in enumerate(names)
    ]

    assert TreeCatalogBuilder._chapter_heads(pages, set()) == []


def test_image_only_chapter_number_is_confirmed_by_the_running_header() -> None:
    pages = [
        _page(
            0,
            [
                _block("image", ""),
                _block("heading", "Alpha Topic"),
                _block("text", "Synthetic prose that opens the chapter and fills most of the page."),
            ],
        ),
        _page(1, [_block("text", "134 Alpha Topic Chapter 6")]),
        _body(2),
    ]

    heads = TreeCatalogBuilder._chapter_heads(pages, set())

    assert [(head["title"], head["page_index"]) for head in heads] == [
        ("Chapter 6 Alpha Topic", 0)
    ]


def test_blind_chapters_take_the_only_free_number() -> None:
    heads = [
        {"page_index": 0, "title": "Chapter 1 Alpha", "blind": False},
        {"page_index": 10, "title": "Beta", "blind": True},
        {"page_index": 20, "title": "Gamma", "blind": True},
        {"page_index": 30, "title": "Chapter 4 Delta", "blind": False},
    ]

    numbered = TreeCatalogBuilder._number_blind_chapters(heads)

    assert [item["title"] for item in numbered] == [
        "Chapter 1 Alpha",
        "Chapter 2 Beta",
        "Chapter 3 Gamma",
        "Chapter 4 Delta",
    ]


def test_unglue_splits_only_unambiguous_joins() -> None:
    assert TreeCatalogBuilder._unglue_heading("LTEoverview") == "LTE overview"
    assert TreeCatalogBuilder._unglue_heading("5Gstandardization") == "5G standardization"
    assert (
        TreeCatalogBuilder._unglue_heading("Channelmeasurements")
        == "Channel measurements"
    )
    assert (
        TreeCatalogBuilder._unglue_heading("Uplinkpowerandtimingcontrol")
        == "Uplink power and timing control"
    )
    assert (
        TreeCatalogBuilder._unglue_heading("Radio-interfacearchitecture")
        == "Radio-interface architecture"
    )
    assert (
        TreeCatalogBuilder._unglue_heading("InterferencehandlinginTDD")
        == "Interference handling in TDD"
    )
    assert (
        TreeCatalogBuilder._unglue_heading("Non-terrestrialNR")
        == "Non-terrestrial NR"
    )
    assert (
        TreeCatalogBuilder._unglue_heading("5Gevolutionandthe")
        == "5G evolution and the"
    )
    assert TreeCatalogBuilder._unglue_heading("Keyconcepts") == "Key concepts"
    assert (
        TreeCatalogBuilder._unglue_heading("NRinunlicensedspectrum")
        == "NR in unlicensed spectrum"
    )
    # A word broken across two blocks is stitched back together.
    assert TreeCatalogBuilder._unglue_heading("Elementar yTCP") == "Elementary TCP"
    assert TreeCatalogBuilder._unglue_heading("Transpor tLayer") == "Transport Layer"
    # A lowercase run has no safe boundary; the text must stay untouched.
    assert TreeCatalogBuilder._unglue_heading("flurbgurble") == "flurbgurble"
    assert TreeCatalogBuilder._unglue_heading("command") == "command"
    # Names, short prefixes and plain words stay whole.
    assert TreeCatalogBuilder._unglue_heading("FreeRTOS") == "FreeRTOS"
    assert TreeCatalogBuilder._unglue_heading("macOS") == "macOS"
    assert TreeCatalogBuilder._unglue_heading("iOS") == "iOS"
    assert TreeCatalogBuilder._unglue_heading("mRNA") == "mRNA"
    assert TreeCatalogBuilder._unglue_heading("SelectIO") == "SelectIO"
    assert TreeCatalogBuilder._unglue_heading("PostgreSQL") == "PostgreSQL"
    assert TreeCatalogBuilder._unglue_heading("I/O Subsystem") == "I/O Subsystem"
    assert TreeCatalogBuilder._unglue_heading("A GLIMPSE INTO SEVERAL") == (
        "A GLIMPSE INTO SEVERAL"
    )
    assert TreeCatalogBuilder._unglue_heading("Chapter 4 Overview") == "Chapter 4 Overview"


def test_unglue_keeps_real_prefixed_words_whole() -> None:
    # A suffix that happens to be a catalog word is not proof of a lost
    # space: ``structure`` follows a stem in each of these real words.
    for word in (
        "Infrastructure",
        "Telecommunication",
        "Superstructure",
        "Microstructure",
        "Substructure",
        "Interconnection",
        "Multiprocessing",
        "Nonlinear",
    ):
        assert TreeCatalogBuilder._unglue_heading(word) == word


# --- chapter openers -------------------------------------------------------


def test_chapter_opener_skips_objectives_panel_and_numbered_section() -> None:
    blocks = [
        _block("furniture", "CHAPTER"),
        _block("heading", "CHAPTER OBJECTIVES"),
        _block("furniture", "3"),
        _block("heading", "3.1 Synthetic section heading"),
        _block("heading", "Synthetic Topic"),
    ]

    opener = TreeCatalogBuilder._split_chapter_opener(blocks, 0)

    assert opener == ("chapter 3", "CHAPTER 3 Synthetic Topic", "synthetic topic")


def test_chapter_opener_keeps_the_text_number_beside_an_image_number() -> None:
    """A designed numeral: an image block, then the same digit as text.

    The text digit is the chapter number, not the printed page number the
    running-number guard would otherwise see.
    """
    blocks = [
        _block("furniture", "CHAPTER"),
        _block("image", ""),
        _block("text", "3"),
        _block("heading", "Synthetic Topic"),
    ]

    opener = TreeCatalogBuilder._split_chapter_opener(blocks, 0, page_index=41)

    assert opener == ("chapter 3", "CHAPTER 3 Synthetic Topic", "synthetic topic")


def test_chapter_opener_does_not_take_a_section_line_as_the_name() -> None:
    blocks = [
        _block("furniture", "CHAPTER"),
        _block("heading", "CHAPTER OBJECTIVES"),
        _block("furniture", "3"),
        _block("heading", "3.1 Synthetic section heading"),
        _block("text", "Synthetic prose that belongs to the section."),
    ]

    assert TreeCatalogBuilder._split_chapter_opener(blocks, 0) is None


def test_chapter_name_after_skips_objectives_panel() -> None:
    blocks = [
        _block("furniture", "第一章"),
        _block("heading", "CHAPTER OBJECTIVES"),
        _block("heading", "1.1 Synthetic section heading"),
        _block("heading", "Synthetic Topic"),
    ]

    assert TreeCatalogBuilder._chapter_name_after(blocks, 0) == "Synthetic Topic"
    # The panel is skipped, but a numbered section is never a chapter name.
    assert TreeCatalogBuilder._chapter_name_after(blocks[:3], 0) is None


def test_release_versions_in_chapter_names_are_not_page_numbers() -> None:
    """``Release 15`` is part of the name, so the three chapters stay distinct."""
    pages = []
    for index, number, release in ((0, "3", "15"), (4, "4", "16"), (8, "5", "17")):
        pages.append(_chapter(index, number, f"Release {release}"))
        pages.append(_body(index + 1))

    heads = TreeCatalogBuilder._chapter_heads(pages, set())

    assert [head["title"] for head in heads] == [
        "Chapter 3 Release 15",
        "Chapter 4 Release 16",
        "Chapter 5 Release 17",
    ]
    sections = [
        {
            "title": head["title"],
            "start_page": head["page_index"],
            "end_page": head["page_index"],
            "locator_kind": "page",
            "level": 1,
        }
        for head in heads
    ]
    assert TreeCatalogBuilder._catalog_is_trustworthy(
        {"min_page": 0, "max_page": 9}, sections
    )


def test_running_header_page_numbers_are_still_stripped_from_names() -> None:
    """A trailing number that tracks the folio is the page, not the title."""
    pages = [
        _page(
            index,
            [
                _block("furniture", "Chapter 3"),
                _block("heading", f"Release {index + 1}"),
                _block("text", "Synthetic prose that continues the chapter."),
            ],
        )
        for index in range(18, 21)
    ]

    heads = TreeCatalogBuilder._chapter_heads(pages, set())

    assert [head["title"] for head in heads] == ["Chapter 3 Release"]


# --- chapter marker dedupe -------------------------------------------------


def test_arabic_and_chinese_chapter_markers_dedupe_to_one_node() -> None:
    pages = [
        _page(4, [_block("furniture", "第7章"), _block("heading", "Synthetic Topic")]),
        _page(18, [_block("heading", "第七章 合成主题")]),
    ]

    heads = TreeCatalogBuilder._chapter_heads(pages, set())

    assert len(heads) == 1
    assert heads[0]["page_index"] == 4


def test_text_marker_with_title_opens_a_chapter() -> None:
    for opener, expected in (
        ("Chapter 1 Introduction", "Chapter 1 Introduction"),
        ("CHAPTER 1: Introduction", "CHAPTER 1 Introduction"),
        ("第一章 绪论", "第一章 绪论"),
        ("第1章 绪论", "第1章 绪论"),
        ("第三章 无线信道", "第三章 无线信道"),
        ("第3章 绪论", "第3章 绪论"),
    ):
        pages = [
            _page(
                0,
                [
                    _block("text", opener),
                    _block("text", "Synthetic prose that belongs to the chapter opening."),
                ],
            ),
            _body(1),
        ]

        heads = TreeCatalogBuilder._chapter_heads(pages, set())

        assert [head["title"] for head in heads] == [expected], opener


def test_text_block_that_mentions_a_chapter_is_not_an_opener() -> None:
    for sentence in (
        "Chapter 3 describes the synthetic method in more detail.",
        "Chapter 3 explains the synthetic method without a terminal period",
        "Chapter 3 shows that the channel",
    ):
        pages = [
            _page(
                0,
                [
                    _block("text", sentence),
                    _block("text", "Synthetic prose that continues the page."),
                ],
            ),
            _body(1),
        ]

        assert TreeCatalogBuilder._chapter_heads(pages, set()) == [], sentence


def test_chinese_body_sentence_after_a_marker_is_not_an_opener() -> None:
    """「第3章介绍了…，」 is prose; it must not hide the real Chapter 3."""
    for sentence in (
        "第3章介绍了无线通信的基本概念，",
        "第3章 中讨论了无线信道的建模，",
    ):
        pages = [
            _page(
                0,
                [
                    _block("text", sentence),
                    _block("text", "Synthetic prose that continues the page."),
                ],
            ),
            _page(
                5,
                [
                    _block("text", "第三章 无线信道"),
                    _block("text", "Synthetic prose that belongs to the opener."),
                ],
            ),
        ]

        heads = TreeCatalogBuilder._chapter_heads(pages, set())

        assert [(head["page_index"], head["title"]) for head in heads] == [
            (5, "第三章 无线信道")
        ], sentence


# --- back matter variants --------------------------------------------------


def test_notes_back_matter_survives_per_chapter_subheadings() -> None:
    pages = [_chapter(index, "1", "Alpha") for index in range(0, 8)]
    pages += [
        _page(
            9,
            [
                _block("furniture", "NOTES"),
                _block("heading", "Chapter 9"),
                _block("text", "Synthetic note one about an invented topic."),
            ],
        ),
        _page(
            10,
            [
                _block("furniture", "NOTES"),
                _block("heading", "Chapter 10"),
                _block("text", "Synthetic note two about another invented topic."),
            ],
        ),
    ]

    assert TreeCatalogBuilder._back_matter_start(pages) == 9


def test_wrapped_solutions_title_is_back_matter() -> None:
    pages = [_chapter(index, "1", "Alpha") for index in range(0, 9)]
    pages.append(
        _page(
            9,
            [
                _block("heading", "SOLUTIONS TO\nSELECTED EXERCISES"),
                _block("heading", "Chapter 1"),
                _block("text", "**1-1**. A synthetic worked answer."),
            ],
        )
    )

    assert TreeCatalogBuilder._back_matter_start(pages) == 9


def test_answers_to_check_yourself_is_back_matter() -> None:
    pages = [_chapter(index, "1", "Alpha") for index in range(0, 9)]
    pages.append(
        _page(
            9,
            [
                _block("heading", "Answers to Check Yourself"),
                _block("heading", "Chapter 1"),
                _block("text", "Synthetic answer to an invented question."),
            ],
        )
    )

    assert TreeCatalogBuilder._back_matter_start(pages) == 9


# --- chapter-head assembly --------------------------------------------------


def test_numbered_running_header_merges_with_image_number_title() -> None:
    heads = [
        {
            "page_index": 10,
            "title": "Noise and Linearity Analysis and Modelling",
            "blind": True,
        },
        {
            "page_index": 11,
            "title": "Chapter 9 • Noise and Linearity An",
            "blind": False,
        },
        {"page_index": 20, "title": "Chapter 10 Comparators", "blind": False},
    ]

    merged = TreeCatalogBuilder._drop_duplicate_heads(heads)

    assert [item["title"] for item in merged] == [
        "Chapter 9 Noise and Linearity Analysis and Modelling",
        "Chapter 10 Comparators",
    ]


def test_numbered_header_merge_does_not_repeat_the_shared_name() -> None:
    heads = [
        {"page_index": 10, "title": "Alpha Analysis Extended", "blind": False},
        {"page_index": 11, "title": "Chapter 9 Alpha Analysis", "blind": False},
    ]

    merged = TreeCatalogBuilder._drop_duplicate_heads(heads)

    assert [item["title"] for item in merged] == [
        "Chapter 9 Alpha Analysis Extended"
    ]


def test_bare_chapter_that_breaks_the_sequence_is_dropped() -> None:
    heads = [
        {"page_index": 14, "title": "CHAPTER 1", "blind": False},
        {"page_index": 152, "title": "CHAPTER 6", "blind": False},
        {"page_index": 156, "title": "CHAPTER 8", "blind": False},
        {"page_index": 178, "title": "CHAPTER 7", "blind": False},
        {"page_index": 228, "title": "CHAPTER 9", "blind": False},
    ]

    kept = TreeCatalogBuilder._drop_out_of_order_bare_heads(heads)

    assert [item["title"] for item in kept] == [
        "CHAPTER 1",
        "CHAPTER 6",
        "CHAPTER 7",
        "CHAPTER 9",
    ]


def test_wrapped_display_title_joins_its_continuation() -> None:
    blocks = [
        _block("text", "147"),
        _block("text", "7"),
        _block("heading", "Education, Research and"),
        _block("text", "Training"),
        _block("text", "Synthetic prose that opens the chapter and fills the page."),
    ]

    opener = TreeCatalogBuilder._chapter_opener_from_number(blocks, 0, None)

    assert opener is not None
    assert opener[1] == "Chapter 7 Education, Research and Training"


def test_lowercase_body_sentence_after_a_complete_title_is_not_joined() -> None:
    blocks = [
        _block("heading", "Synthetic Topic"),
        _block("text", "this is body prose."),
    ]

    assert (
        TreeCatalogBuilder._join_title_continuation(blocks, 0, "Synthetic Topic")
        == "Synthetic Topic"
    )


def test_connector_wrapped_title_is_joined() -> None:
    blocks = [
        _block("heading", "Principles of"),
        _block("heading", "Communication Systems"),
    ]

    assert (
        TreeCatalogBuilder._join_title_continuation(blocks, 0, "Principles of")
        == "Principles of Communication Systems"
    )


def test_short_title_shaped_continuation_is_joined() -> None:
    blocks = [
        _block("heading", "Synthetic Topic"),
        _block("heading", "Second Part"),
    ]

    assert (
        TreeCatalogBuilder._join_title_continuation(blocks, 0, "Synthetic Topic")
        == "Synthetic Topic Second Part"
    )


def test_capitalized_sentence_after_a_complete_title_is_not_joined() -> None:
    blocks = [
        _block("heading", "Synthetic Topic"),
        _block("text", "This sentence belongs to the body of the page."),
    ]

    assert (
        TreeCatalogBuilder._join_title_continuation(blocks, 0, "Synthetic Topic")
        == "Synthetic Topic"
    )


# --- quality gate -----------------------------------------------------------


def _section(title: str, page: int) -> dict[str, Any]:
    return {
        "title": title,
        "start_page": page,
        "end_page": page,
        "locator_kind": "page",
        "level": 1,
    }


def test_quality_gate_rejects_dot_leader_rows() -> None:
    sections = [_section("Chapter 1 Alpha ..... 3", 0), _section("Chapter 2 Beta ..... 9", 1)]

    assert not TreeCatalogBuilder._catalog_is_trustworthy({"min_page": 0, "max_page": 40}, sections)


def test_quality_gate_rejects_one_chapter_per_page() -> None:
    sections = [_section(f"Chapter {number} Alpha", number) for number in range(1, 7)]

    assert not TreeCatalogBuilder._catalog_is_trustworthy(
        {"min_page": 0, "max_page": 200}, sections
    )


def test_quality_gate_keeps_a_short_handout_with_one_chapter_per_page() -> None:
    """Ten pages, five chapters: a handout legitimately opens one per page."""
    names = ["Alpha", "Beta", "Gamma", "Delta", "Epsilon"]
    sections = [
        _section(f"Chapter {number} {name}", number)
        for number, name in enumerate(names)
    ]

    assert TreeCatalogBuilder._catalog_is_trustworthy({"min_page": 0, "max_page": 9}, sections)


def test_quality_gate_keeps_an_eighty_poem_anthology() -> None:
    """One distinct poem per page is a collection, not running-header debris."""
    names = [f"Synthetic Poem {number}" for number in range(1, 81)]
    sections = [_section(name, 5 + number) for number, name in enumerate(names)]

    assert TreeCatalogBuilder._catalog_is_trustworthy(
        {"min_page": 0, "max_page": 90}, sections
    )


def test_quality_gate_rejects_chapter_numbers_that_track_the_pages() -> None:
    """Distinct titles do not save a run whose chapter numbers are page numbers.

    A running folio read as a chapter opener produces ``Chapter 1`` on page 1,
    ``Chapter 2`` on page 2, and so on. The names differ, but the numbering is
    the page numbering, so the run is debris rather than an anthology.
    """
    names = [f"Synthetic Topic {number}" for number in range(1, 81)]
    sections = [
        _section(f"Chapter {number} {name}", 5 + number)
        for number, name in enumerate(names)
    ]

    assert not TreeCatalogBuilder._catalog_is_trustworthy(
        {"min_page": 0, "max_page": 90}, sections
    )


def test_quality_gate_rejects_a_noisy_one_heading_per_page_catalog() -> None:
    sections = [_section(str(number), 5 + number) for number in range(1, 81)]

    assert not TreeCatalogBuilder._catalog_is_trustworthy(
        {"min_page": 0, "max_page": 90}, sections
    )


def test_quality_gate_rejects_dense_number_only_headings() -> None:
    sections = [_section(str(number), number * 2) for number in range(1, 61)]

    reason = TreeCatalogBuilder._catalog_rejection_reason(
        {"min_page": 0, "max_page": 118}, sections
    )

    assert reason is not None
    assert reason[0] == "chapters_too_dense"


def test_quality_gate_rejects_dense_spaced_headings() -> None:
    """Distinct names do not save chapters spread across every other page."""
    names = [f"Synthetic Poem {number}" for number in range(1, 61)]
    sections = [_section(name, number * 2) for number, name in enumerate(names)]

    reason = TreeCatalogBuilder._catalog_rejection_reason(
        {"min_page": 0, "max_page": 118}, sections
    )

    assert reason is not None
    assert reason[0] == "chapters_too_dense"


def test_quality_gate_keeps_sparse_distinct_headings() -> None:
    names = [f"Synthetic Poem {number}" for number in range(1, 31)]
    sections = [_section(name, number * 4) for number, name in enumerate(names)]

    assert (
        TreeCatalogBuilder._catalog_rejection_reason(
            {"min_page": 0, "max_page": 118}, sections
        )
        is None
    )


def test_quality_gate_rejects_decreasing_numbers() -> None:
    sections = [
        _section(f"Chapter {number} Alpha", number * 10)
        for number in (7, 6, 5, 4, 3, 2, 8)
    ]

    assert not TreeCatalogBuilder._catalog_is_trustworthy({"min_page": 0, "max_page": 200}, sections)


def test_quality_gate_rejects_duplicate_titles() -> None:
    sections = [
        _section(f"Chapter {number} Alpha", number * 20) for number in range(1, 7)
    ]
    sections = [dict(item, title="Alpha") for item in sections]

    assert not TreeCatalogBuilder._catalog_is_trustworthy({"min_page": 0, "max_page": 200}, sections)


def test_quality_gate_rejects_numbered_duplicate_titles() -> None:
    sections = [
        _section(f"Chapter {number} Alpha", number * 20) for number in range(1, 7)
    ]

    assert not TreeCatalogBuilder._catalog_is_trustworthy({"min_page": 0, "max_page": 200}, sections)


def test_chapter_number_prefixes_are_stripped_for_comparison() -> None:
    titles = [
        "Chapter 2 Alpha",
        "Part II Alpha",
        "Section V Alpha",
        "Chapter IV Alpha",
        "第二章 Alpha",
        "第二节 Alpha",
    ]

    keys = {
        TreeCatalogBuilder._chapter_name_key(
            TreeCatalogBuilder._title_without_chapter_number(title)
        )
        for title in titles
    }

    assert keys == {"alpha"}


def test_quality_gate_keeps_distinct_titles_after_stripping_numbers() -> None:
    sections = [
        _section("Chapter 1 Alpha", 0),
        _section("Chapter 2 Alpha", 40),
        _section("Chapter 3 Beta", 80),
        _section("Chapter 4 Gamma", 120),
        _section("Chapter 5 Delta", 160),
    ]

    assert TreeCatalogBuilder._catalog_is_trustworthy({"min_page": 0, "max_page": 300}, sections)


def test_quality_gate_keeps_a_plausible_catalog() -> None:
    names = ["Alpha", "Beta", "Gamma", "Delta", "Epsilon", "Zeta"]
    sections = [
        _section(f"Chapter {number} {name}", number * 40)
        for number, name in enumerate(names, start=1)
    ]

    assert TreeCatalogBuilder._catalog_is_trustworthy({"min_page": 0, "max_page": 300}, sections)


# --- section order ----------------------------------------------------------


def test_same_page_sections_keep_parse_order(monkeypatch: Any) -> None:
    """A later heading on the page must not outrank the one printed first.

    OCR returns two headings on one page: the real section title, then a
    bullet-style label. Sorting by title would promote the label (digits sort
    first), so the first heading in parse order supplies the page section.
    """
    headings = [
        {
            "page_index": 5,
            "title": "The Core Technology of Wireless Links",
            "structural": False,
        },
        {"page_index": 5, "title": "256-QAM", "structural": False},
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
                "chapters": [],
            }
        ),
    )
    document = {
        "document_key": "synthetic-doc",
        "source_digest": "synthetic-digest",
        "min_page": 0,
        "max_page": 20,
    }

    sections = TreeCatalogBuilder._pdf_sections(document, None)  # type: ignore[arg-type]

    assert [item["title"] for item in sections] == ["The Core Technology of Wireless Links"]


def test_pdf_sections_end_at_back_matter(monkeypatch: Any) -> None:
    """A body node must not stretch its page range through the index."""
    headings = [
        {"page_index": 5, "title": "Synthetic Topic One", "structural": False},
        {"page_index": 10, "title": "Synthetic Topic Two", "structural": False},
        {"page_index": 20, "title": "Synthetic Index", "structural": False},
    ]
    chapters = [
        {"page_index": 5, "title": "Chapter 1 Synthetic Topic One"},
        {"page_index": 10, "title": "Chapter 2 Synthetic Topic Two"},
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
                "back_matter": 15,
                "chapters": list(chapters),
            }
        ),
    )
    document = {
        "document_key": "synthetic-doc",
        "source_digest": "synthetic-digest",
        "min_page": 0,
        "max_page": 30,
    }

    sections = TreeCatalogBuilder._pdf_sections(document, None)  # type: ignore[arg-type]

    assert "Synthetic Index" not in {item["title"] for item in sections}
    assert sections
    assert all(item["start_page"] < 15 for item in sections)
    assert all(item["end_page"] <= 14 for item in sections)
