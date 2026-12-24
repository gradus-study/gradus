# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import pytest

from deeptutor.services.rag.tm_blocks import (
    AdapterIdentity,
    ContinuationLinker,
    DerivationRule,
    SourceIdentity,
    TmBlock,
    TmBlocksDocument,
    TmPage,
)


def _text(block_id: str, text: str, *, kind: str = "text") -> TmBlock:
    return TmBlock(block_id=block_id, kind=kind, text=text, origin="mineru")


def _document(pages: list[TmPage], *, locator_kind: str = "page") -> TmBlocksDocument:
    document = TmBlocksDocument(
        adapter=AdapterIdentity(name="test", version="2"),
        source=SourceIdentity(
            source_hash="a" * 64,
            parser_signature="test",
            engine="mineru",
            file_name="book.pdf",
        ),
        locator_kind=locator_kind,
        page_count=None if locator_kind == "section" else len(pages),
        pages=pages,
        derivations={
            "search_view": DerivationRule(name="search_view", version="1")
        },
    )
    document.assign_block_ids()
    return document


def _page(index: int, *blocks: TmBlock, section: str | None = None) -> TmPage:
    return TmPage(
        page_index=index,
        page_label=str(index + 1),
        blocks=list(blocks),
        visual_status="unknown",
        section_title=section,
        section_path=[section] if section else None,
    )


def test_continuation_linker_links_unfinished_latin_and_chinese_prose() -> None:
    latin = _document(
        [
            _page(0, _text("temporary", "The map is")),
            _page(1, _text("temporary", "linear near the origin.")),
        ]
    )
    chinese = _document(
        [
            _page(0, _text("temporary", "这个结论说明")),
            _page(1, _text("temporary", "函数在原点连续。")),
        ]
    )

    ContinuationLinker().link(latin)
    ContinuationLinker().link(chinese)

    assert latin.pages[1].blocks[0].relations.continues_from == "p0-b0"
    assert chinese.pages[1].blocks[0].relations.continues_from == "p0-b0"


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("The map ends.", "linear near the origin."),
        ('The map ends."', "linear near the origin."),
        ("The map is", "Linear near the origin."),
    ],
)
def test_continuation_linker_rejects_finished_sentences_and_capitalized_starts(
    before: str,
    after: str,
) -> None:
    document = _document(
        [
            _page(0, _text("temporary", before)),
            _page(1, _text("temporary", after)),
        ]
    )

    ContinuationLinker().link(document)

    assert document.pages[1].blocks[0].relations.continues_from is None


def test_continuation_linker_requires_text_before_and_after() -> None:
    equation_first_page = _document(
        [
            _page(0, _text("temporary", "The map is"), _text("temporary", "$$x$$", kind="equation")),
            _page(1, _text("temporary", "linear.")),
        ]
    )
    heading_next_page = _document(
        [
            _page(0, _text("temporary", "The map is")),
            _page(1, _text("temporary", "Linear", kind="heading")),
        ]
    )
    empty_next_page = _document(
        [
            _page(0, _text("temporary", "The map is")),
            _page(1),
        ]
    )

    for document in (equation_first_page, heading_next_page, empty_next_page):
        ContinuationLinker().link(document)
        assert all(
            block.relations.continues_from is None
            for page in document.pages
            for block in page.blocks
        )


@pytest.mark.parametrize("excluded_kind", ["aside_text", "page_footnote"])
def test_continuation_linker_skips_excluded_trailing_blocks(
    excluded_kind: str,
) -> None:
    document = _document(
        [
            _page(
                0,
                _text("temporary", "The map is"),
                _text("temporary", "Margin.", kind=excluded_kind),
            ),
            _page(1, _text("temporary", "linear near the origin.")),
        ]
    )

    ContinuationLinker().link(document)

    assert document.pages[1].blocks[0].relations.continues_from == "p0-b0"


@pytest.mark.parametrize("excluded_kind", ["image", "table", "chart"])
def test_continuation_linker_skips_graphic_blocks_and_captions(
    excluded_kind: str,
) -> None:
    graphic = _text("temporary", "", kind=excluded_kind)
    graphic.caption = ["Figure caption."]
    document = _document(
        [
            _page(0, _text("temporary", "The map is"), graphic),
            _page(1, _text("temporary", "linear near the origin.")),
        ]
    )

    ContinuationLinker().link(document)

    assert document.pages[1].blocks[0].relations.continues_from == "p0-b0"


def test_continuation_linker_stops_at_non_text_trailing_block() -> None:
    document = _document(
        [
            _page(
                0,
                _text("temporary", "The map is"),
                _text("temporary", "$$x$$", kind="equation"),
            ),
            _page(1, _text("temporary", "linear near the origin.")),
        ]
    )

    ContinuationLinker().link(document)

    assert document.pages[1].blocks[0].relations.continues_from is None


def test_continuation_linker_skips_excluded_leading_blocks() -> None:
    document = _document(
        [
            _page(0, _text("temporary", "The map is")),
            _page(
                1,
                _text("temporary", "Margin.", kind="aside_text"),
                _text("temporary", "linear near the origin."),
            ),
        ]
    )

    ContinuationLinker().link(document)

    assert document.pages[1].blocks[0].relations.continues_from is None
    assert document.pages[1].blocks[1].relations.continues_from == "p0-b0"


def test_continuation_linker_requires_adjacent_page_indexes() -> None:
    document = _document(
        [
            _page(0, _text("temporary", "The map is")),
            _page(2, _text("temporary", "linear.")),
        ]
    )

    ContinuationLinker().link(document)

    assert document.pages[1].blocks[0].relations.continues_from is None


def test_continuation_linker_ignores_section_documents() -> None:
    document = _document(
        [
            _page(0, _text("temporary", "The map is"), section="One"),
            _page(1, _text("temporary", "linear."), section="Two"),
        ],
        locator_kind="section",
    )

    ContinuationLinker().link(document)

    assert document.pages[1].blocks[0].relations.continues_from is None
