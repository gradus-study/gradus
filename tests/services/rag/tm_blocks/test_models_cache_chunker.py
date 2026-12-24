# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import json
import math
from pathlib import Path
import subprocess
import sys

import pytest

from deeptutor.services.rag.tm_blocks import (
    AdapterIdentity,
    DerivationRule,
    DocumentFinalizer,
    PageText,
    SourceIdentity,
    TmBlock,
    TmBlocksCache,
    TmBlocksChunker,
    TmBlocksDocument,
    TmBlocksError,
    TmPage,
)


def _document(*blocks: TmBlock) -> TmBlocksDocument:
    document = TmBlocksDocument(
        adapter=AdapterIdentity(name="test", version="1"),
        source=SourceIdentity(
            source_hash="a" * 64,
            parser_signature="parser",
            engine="test",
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


def test_readable_text_preserves_contract_order_and_skips_blank_pieces() -> None:
    block = TmBlock(
        block_id="b1",
        kind="table",
        text="body",
        table_html="<table>cell</table>",
        caption=["caption 1", " "],
        footnote=["note"],
        origin="mineru",
    )
    assert block.readable_text() == "body\n<table>cell</table>\ncaption 1\nnote"
    assert TmBlock(
        block_id="b2",
        kind="image",
        origin="mineru",
    ).readable_text() == ""


def test_json_round_trip_and_integrity_failures() -> None:
    document = _document(
        TmBlock(block_id="temporary", kind="text", text="hello", origin="mineru")
    )
    payload = json.loads(document.to_json())
    assert payload["schema"] == "tm_blocks"
    assert "schema_name" not in payload
    restored = TmBlocksDocument.from_json(document.to_json())
    assert restored.schema_name == "tm_blocks"
    assert TmBlocksDocument.from_json(document.to_json()) == document

    duplicate = _document(
        TmBlock(block_id="temporary", kind="text", text="one", origin="mineru"),
        TmBlock(block_id="temporary", kind="text", text="two", origin="mineru"),
    )
    duplicate.pages[0].blocks[1].block_id = duplicate.pages[0].blocks[0].block_id
    with pytest.raises(TmBlocksError, match="block_id"):
        duplicate.validate_integrity()

    invalid_kind = _document(
        TmBlock.model_construct(
            block_id="temporary",
            kind="not-a-kind",
            text="",
            heading_level=None,
            bbox=None,
            caption=[],
            footnote=[],
            image_path=None,
            table_html=None,
            origin="mineru",
        )
    )
    with pytest.raises(TmBlocksError, match="kind"):
        invalid_kind.validate_integrity()

    nan_bbox = _document(
        TmBlock(
            block_id="temporary",
            kind="text",
            bbox=(0.0, 0.0, math.nan, 1.0),
            origin="mineru",
        )
    )
    with pytest.raises(TmBlocksError, match="bbox"):
        nan_bbox.validate_integrity()

    noncanonical = _document(
        TmBlock(block_id="temporary", kind="text", text="hello", origin="mineru")
    )
    noncanonical.pages[0].blocks[0].block_id = "mineru-b0"
    with pytest.raises(TmBlocksError, match="canonical.*mineru-b0.*p0-b0"):
        noncanonical.validate_integrity()

    with pytest.raises(TmBlocksError, match="schema"):
        TmBlocksDocument.from_json(
            document.to_json().replace('"schema":"tm_blocks"', '"schema":"other"')
        )
    with pytest.raises(TmBlocksError, match="page_count"):
        TmBlocksDocument(
            adapter=AdapterIdentity(name="markdown", version="1"),
            source=document.source,
            locator_kind="section",
            page_count=1,
            derivations={
                "search_view": DerivationRule(name="search_view", version="1")
            },
            pages=[
                TmPage(
                    page_index=0,
                    page_label="1",
                    blocks=[],
                    visual_status="unknown",
                    section_title="Intro",
                )
            ],
        ).validate_integrity()


def test_cache_hit_miss_corruption_and_atomic_replace(tmp_path: Path, monkeypatch) -> None:
    cache = TmBlocksCache(tmp_path)
    document = _document(
        TmBlock(block_id="temporary", kind="text", text="cached", origin="mineru")
    )
    target = cache.store(document)
    assert cache.lookup("a" * 64, "parser", "test", "1") == document
    assert cache.lookup("a" * 64, "parser", "test", "2") is None

    target.write_text("{broken", encoding="utf-8")
    assert cache.lookup("a" * 64, "parser", "test", "1") is None

    target.write_text(
        document.to_json().replace('"version":2', '"version":1'),
        encoding="utf-8",
    )
    assert cache.lookup("a" * 64, "parser", "test", "1") is None
    target.write_text(
        document.to_json().replace('"schema":"tm_blocks"', '"schema":"other"'),
        encoding="utf-8",
    )
    assert cache.lookup("a" * 64, "parser", "test", "1") is None
    target.write_text(
        document.to_json().replace('"block_id":"p0-b0"', '"block_id":"mineru-b0"'),
        encoding="utf-8",
    )
    assert cache.lookup("a" * 64, "parser", "test", "1") is None

    second = document.model_copy(update={"unlocated": [
        TmBlock(block_id="temporary", kind="text", text="unlocated", origin="mineru")
    ]})
    second.assign_block_ids()
    def fail_replace(_source: Path, _target: Path) -> Path:
        raise OSError("interrupted")

    monkeypatch.setattr(
        "deeptutor.services.rag.tm_blocks.cache.os.replace",
        fail_replace,
    )
    with pytest.raises(OSError, match="interrupted"):
        cache.store(second)
    assert not list(target.parent.glob(f".{target.name}.*.tmp"))


def test_import_does_not_warn_about_schema_shadowing() -> None:
    script = """
import warnings

with warnings.catch_warnings(record=True) as caught:
    warnings.simplefilter("always")
    import deeptutor.services.rag.tm_blocks

messages = [str(item.message) for item in caught]
assert not any(
    'Field name "schema" shadows an attribute' in message
    for message in messages
), messages
"""
    subprocess.run([sys.executable, "-c", script], check=True)


def test_chunker_uses_real_offsets_and_excludes_empty_blocks() -> None:
    text = "a" * 1300
    page = PageText(
        page_index=0,
        text=text,
        metadata={},
        block_spans=[
            ("crosses", 0, 900),
            ("second", 900, 970),
            ("empty", 970, 970),
        ],
    )
    chunks = TmBlocksChunker().chunks(page)
    assert [len(value) for value, _ids in chunks] == [800, 600]
    assert chunks[0][1] == ["crosses"]
    assert chunks[1][1] == ["crosses", "second"]
    assert all("empty" not in ids for _value, ids in chunks)


def test_chunker_skips_offsets_for_chunks_dropped_as_whitespace() -> None:
    page = PageText(
        page_index=0,
        text=(" " * 800) + ("x" * 100),
        metadata={},
        block_spans=[("content", 800, 900)],
    )
    chunks = TmBlocksChunker().chunks(page)
    assert len(chunks) == 1
    assert chunks[0][0].strip() == "x" * 100
    assert chunks[0][1] == ["content"]


def test_chunker_overlap_uses_half_open_block_intersection() -> None:
    page = PageText(
        page_index=0,
        text="x" * 1200,
        metadata={},
        block_spans=[
            ("A", 0, 720),
            ("X", 720, 780),
            ("B", 780, 1000),
        ],
    )
    chunks = TmBlocksChunker(size=800, overlap=100).chunks(page)
    assert [len(value) for value, _ids in chunks] == [800, 500]
    assert chunks[0][1] == ["A", "X", "B"]
    assert chunks[1][1] == ["A", "X", "B"]
