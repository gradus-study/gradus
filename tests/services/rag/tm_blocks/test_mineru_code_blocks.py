# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import json

import pytest

from deeptutor.services.rag.tm_blocks import (
    AdapterIdentity,
    CodeBodyCleaner,
    DocumentFinalizer,
    MinerUBlockMapper,
    PageTextBuilder,
    SourceExtraCollector,
    SourceIdentity,
    TmBlocksDocument,
    TmBlocksError,
    TmPage,
)


def _document(*blocks):
    document = TmBlocksDocument(
        adapter=AdapterIdentity(name="mineru", version="1"),
        source=SourceIdentity(
            source_hash="a" * 64,
            parser_signature="mineru-test",
            engine="mineru",
            file_name="book.pdf",
        ),
        locator_kind="page",
        page_count=1,
        pages=[
            TmPage(
                page_index=0,
                page_label="1",
                blocks=list(blocks),
                visual_status="unknown",
            )
        ],
    )
    document.assign_block_ids()
    DocumentFinalizer().finalize(document)
    return document


def test_code_body_plain_text_and_metadata() -> None:
    block = MinerUBlockMapper.map(
        {
            "type": "code",
            "code_body": "procedure Solve",
            "sub_type": "algorithm",
        },
        block_id="p0-b0",
        page_size=None,
    )

    assert block.text == "procedure Solve"
    assert block.kind == "code"
    assert block.source_kind == "code"
    assert block.sub_type == "algorithm"


def test_code_caption_and_footnote_are_preserved() -> None:
    block = MinerUBlockMapper.map(
        {
            "type": "code",
            "code_body": "return value",
            "code_caption": ["Listing 1"],
            "code_footnote": ["Generated for the example."],
        },
        block_id="p0-b0",
        page_size=None,
    )

    assert block.caption == ["Listing 1"]
    assert block.footnote == ["Generated for the example."]


def test_vlm_wrapper_is_removed_without_losing_math() -> None:
    block = MinerUBlockMapper.map(
        {
            "type": "code",
            "code_body": (
                '<div class="mineru-algorithm" '
                'style="white-space: pre-wrap; margin: 0">'
                "1.1 definition $a + b i$</div>"
            ),
        },
        block_id="p0-b0",
        page_size=None,
    )

    assert block.text == "1.1 definition $a + b i$"


def test_cleaner_keeps_comparisons_and_decodes_entities() -> None:
    cleaner = CodeBodyCleaner()

    assert cleaner.clean("if a<b then x") == "if a<b then x"
    assert cleaner.clean("$a<b$") == "$a<b$"
    assert cleaner.clean("if a&lt;b then &quot;x&quot;") == 'if a<b then "x"'
    assert cleaner.clean("x<sub>1</sub> + y<sup>2</sup>") == "x_{1} + y^{2}"
    assert cleaner.clean("x<sub>1<sup>2</sup></sub>") == "x_{1^{2}}"
    assert cleaner.clean("x<sub>1 and y</sup>") == "x1 and y"


def test_empty_code_body_keeps_caption_and_pipeline_fence() -> None:
    empty = MinerUBlockMapper.map(
        {
            "type": "code",
            "code_body": "",
            "code_caption": ["Empty listing"],
        },
        block_id="p0-b0",
        page_size=None,
    )
    fenced = MinerUBlockMapper.map(
        {
            "type": "code",
            "code_body": "```python\nprint('x')\n```",
        },
        block_id="p0-b1",
        page_size=None,
    )

    assert empty.text == ""
    assert empty.caption == ["Empty listing"]
    assert fenced.text == "```python\nprint('x')\n```"


def test_code_without_code_body_falls_back_to_legacy_text_fields() -> None:
    block = MinerUBlockMapper.map(
        {"type": "code", "text": "legacy text", "content": "legacy content"},
        block_id="p0-b0",
        page_size=None,
    )

    assert block.text == "legacy text\nlegacy content"


def test_aside_and_page_footnote_are_nonfurniture_page_text() -> None:
    aside = MinerUBlockMapper.map(
        {"type": "aside_text", "text": "Margin note."},
        block_id="p0-b0",
        page_size=None,
    )
    footnote = MinerUBlockMapper.map(
        {"type": "page_footnote", "text": "Author note."},
        block_id="p0-b1",
        page_size=None,
    )
    document = _document(aside, footnote)
    pages = PageTextBuilder().build(document)

    assert aside.kind == "aside_text"
    assert footnote.kind == "page_footnote"
    assert aside.kind != "furniture"
    assert footnote.kind != "furniture"
    assert aside.readable_text() == "Margin note."
    assert footnote.readable_text() == "Author note."
    assert pages[0].text == "Margin note.\n\nAuthor note."


def test_source_extra_collects_only_unread_serializable_fields() -> None:
    block = MinerUBlockMapper.map(
        {
            "type": "code",
            "code_body": "x",
            "sub_type": "algorithm",
            "text_format": "latex",
            "list_type": "ordered",
            "layout": {"column": 2},
            "unsupported": {1, 2},
        },
        block_id="p0-b0",
        page_size=None,
    )
    legacy = MinerUBlockMapper.map(
        {"type": "text", "text": "plain"},
        block_id="p0-b1",
        page_size=None,
    )

    assert "code_body" not in block.source_extra
    assert "sub_type" not in block.source_extra
    assert block.source_extra == {
        "text_format": "latex",
        "list_type": "ordered",
        "layout": {"column": 2},
    }
    assert legacy.source_extra == {}
    assert "code_body" in SourceExtraCollector.READ_KEYS
    assert "text_format" not in SourceExtraCollector.READ_KEYS


def test_v1_json_is_rejected() -> None:
    payload = {
        "schema": "tm_blocks",
        "version": 1,
        "adapter": {"name": "mineru", "version": "1"},
        "source": {
            "source_hash": "a" * 64,
            "parser_signature": "mineru-test",
            "engine": "mineru",
            "file_name": "book.pdf",
        },
        "locator_kind": "page",
        "page_count": 1,
        "pages": [
            {
                "page_index": 0,
                "page_label": "1",
                "blocks": [
                    {
                        "block_id": "p0-b0",
                        "kind": "text",
                        "text": "legacy",
                        "origin": "mineru",
                    }
                ],
                "visual_status": "unknown",
            }
        ],
        "unlocated": [],
    }

    with pytest.raises(TmBlocksError, match="version"):
        TmBlocksDocument.from_json(json.dumps(payload))
