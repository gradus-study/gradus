# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from deeptutor.services.rag.source_pages import SourcePageError
from deeptutor.services.rag.tm_blocks import (
    AdapterSource,
    MinerUBlockAdapter,
    MinerUBlockMapper,
    PageTextBuilder,
    TmBlocksChunker,
)
from tests._support.pdf_fixtures import PDFBuilder


def _pdf(path: Path, texts: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with PDFBuilder() as pdf:
        for text in texts:
            page = pdf.add_page(width=200, height=100)
            if text:
                page.text((10, 30), text)
        pdf.write(path)


def _source(
    path: Path,
    blocks: list[dict[str, object]] | None,
    *,
    markdown: str = "Fallback markdown.",
    engine: str = "mineru",
) -> AdapterSource:
    return AdapterSource(
        path=path,
        kb_dir=path.parent.parent,
        document_key=path.name,
        source_digest="a" * 64,
        parsed=SimpleNamespace(
            markdown=markdown,
            blocks=blocks,
            asset_dir=None,
            engine=engine,
            parser_signature="mineru-test",
        ),
    )


def test_mineru_version_fields_and_approved_caption_differences(tmp_path: Path) -> None:
    path = tmp_path / "raw" / "fields.pdf"
    _pdf(path, ["Native 1"])
    adapter = MinerUBlockAdapter()
    document = adapter.convert(
        _source(
            path,
            [
                {
                    "type": "text",
                    "text": "first",
                    "content": "second",
                    "page_index": 0,
                },
                {
                    "type": "list",
                    "list_items": [
                        "one",
                        ["two", 7, {"ignored": True}, ["three"]],
                    ],
                    "page_idx": 0,
                },
                {
                    "type": "chart",
                    "chart_caption": ["Chart cap"],
                    "chart_footnote": ["Chart note"],
                    "page_idx": 0,
                },
                {
                    "type": "image",
                    "image_caption": ["Image cap"],
                    "image_footnote": ["Image note"],
                    "page_idx": 0,
                },
                {
                    "type": "table",
                    "table_body": "<table>cell</table>",
                    "table_caption": ["Table cap"],
                    "table_footnote": ["Table note"],
                    "page_idx": 0,
                },
            ],
        )
    )
    assert document.pages[0].blocks[0].text == "first\nsecond"
    assert document.pages[0].blocks[1].text == "one\ntwo\nthree"
    block_ids = [
        block.block_id for page in document.pages for block in page.blocks
    ]
    assert block_ids == [f"p0-b{index}" for index in range(5)]
    assert len(block_ids) == len(set(block_ids))
    page = PageTextBuilder(path, document_key=path.name).build(document)[0]
    assert "Chart cap" in page.text
    assert "Chart note" in page.text
    assert "Image cap" in page.text
    assert "Image note" in page.text
    assert "Table cap" in page.text
    assert "Table note" in page.text
    document_ids = {
        block.block_id
        for page_item in document.pages
        for block in page_item.blocks
    }
    chunk_ids = [
        block_id
        for _text, block_ids in TmBlocksChunker().chunks(page)
        for block_id in block_ids
    ]
    assert chunk_ids
    assert set(chunk_ids) <= document_ids


def test_furniture_only_page_never_falls_back_to_text_layer(tmp_path: Path) -> None:
    path = tmp_path / "raw" / "furniture.pdf"
    _pdf(path, ["11", "Real prose"])
    document = MinerUBlockAdapter().convert(
        _source(
            path,
            [
                {"type": "page_number", "text": "11", "page_idx": 0},
                {"type": "header", "text": "Running", "page_idx": 1},
                {"type": "text", "text": "Real prose", "page_idx": 1},
            ],
        )
    )
    pages = PageTextBuilder(path, document_key=path.name).build(document)
    assert pages[0].text == ""
    assert pages[0].metadata["page_status"] == "needs_ocr"
    assert pages[1].text == "Real prose"
    assert pages[1].metadata["page_status"] == "searchable"


def test_empty_nonfurniture_page_uses_native_pdf_fallback(tmp_path: Path) -> None:
    path = tmp_path / "raw" / "fallback.pdf"
    _pdf(path, ["Text layer caption"])
    document = MinerUBlockAdapter().convert(
        _source(
            path,
            [{"type": "image", "page_idx": 0}],
            markdown="",
        )
    )
    native = [
        block for block in document.pages[0].blocks if block.origin == "native_pdf"
    ]
    assert len(native) == 1
    assert native[0].block_id == "p0-b1"
    pages = PageTextBuilder(path, document_key=path.name).build(document)
    assert pages[0].text == "Text layer caption"
    assert pages[0].metadata["parse_engine"] == "native_pdf"


def test_unlocated_and_out_of_range_pages_collapse_into_one_document(
    tmp_path: Path,
) -> None:
    path = tmp_path / "raw" / "unlocated.pdf"
    _pdf(path, ["Page"])
    document = MinerUBlockAdapter().convert(
        _source(
            path,
            [
                {"type": "text", "text": "Page", "page_idx": 0},
                {"type": "text", "text": "No page"},
                {"type": "text", "text": "Beyond", "page_idx": 4},
                {"type": "header", "text": "Dropped furniture"},
            ],
            markdown="Should not replace unlocated prose.",
        )
    )
    pages = PageTextBuilder(path, document_key=path.name).build(document)
    assert pages[-1].metadata["page_status"] == "unlocated"
    assert pages[-1].text == "No page\n\nBeyond"
    assert [block.text for block in document.unlocated] == ["No page", "Beyond"]
    assert [block.block_id for block in document.unlocated] == ["u-b0", "u-b1"]


def test_whole_markdown_becomes_unlocated_but_text_only_engine_does_not(
    tmp_path: Path,
) -> None:
    path = tmp_path / "raw" / "markdown.pdf"
    _pdf(path, [""])
    mineru = MinerUBlockAdapter().convert(
        _source(path, [], markdown="Whole markdown.", engine="mineru")
    )
    assert mineru.unlocated[0].origin == "markdown"
    assert mineru.unlocated[0].text == "Whole markdown."

    text_only = MinerUBlockAdapter().convert(
        _source(path, [], markdown="Do not add.", engine="text_only")
    )
    assert text_only.unlocated == []
    pages = PageTextBuilder(path, document_key=path.name).build(text_only)
    assert all(page.metadata["page_status"] != "unlocated" for page in pages)


def test_mineru_bbox_conversion_and_invalid_values() -> None:
    page_size = (200.0, 100.0)
    converted = MinerUBlockMapper._norm_bbox([0, 0, 500, 500], page_size)
    assert converted == (0.0, 0.0, 100.0, 50.0)
    assert MinerUBlockMapper._norm_bbox([1, 2, 3], page_size) is None
    assert MinerUBlockMapper._norm_bbox([0, 0, float("nan"), 1], page_size) is None
    assert MinerUBlockMapper._norm_bbox([0, 0, 1, 1], None) is None


def test_mineru_bbox_boundaries_float_tolerance_and_clamping() -> None:
    page_size = (200.0, 100.0)
    assert MinerUBlockMapper._norm_bbox([0, 0, 1000, 1000], page_size) == (
        0.0,
        0.0,
        200.0,
        100.0,
    )
    assert MinerUBlockMapper._norm_bbox(
        [1000.5, 500, 1000.5, 500],
        page_size,
    ) == (200.0, 50.0, 200.0, 50.0)
    assert MinerUBlockMapper._norm_bbox(
        [-0.5, -0.5, 500, 500],
        page_size,
    ) == (0.0, 0.0, 100.0, 50.0)


@pytest.mark.parametrize(
    "bbox",
    [
        [1001.5, 0, 10, 10],
        [-1.5, 0, 10, 10],
        [1500, 0, 10, 10],
        [-1500, 0, 10, 10],
    ],
)
def test_mineru_bbox_out_of_tolerance_is_dropped_without_losing_text(
    bbox: list[float],
) -> None:
    page_size = (200.0, 100.0)
    block = MinerUBlockMapper.map(
        {"type": "text", "text": "still searchable", "bbox": bbox},
        block_id="p0-b0",
        page_size=page_size,
    )
    assert block.bbox is None
    assert block.text == "still searchable"


def test_encrypted_pdf_is_rejected_with_existing_source_error(tmp_path: Path) -> None:
    path = tmp_path / "raw" / "locked.pdf"
    path.parent.mkdir(parents=True)
    with PDFBuilder() as pdf:
        page = pdf.add_page()
        page.text((10, 30), "secret")
        pdf.write(
            path,
            owner_password="owner",
            user_password="user",
        )
    with pytest.raises(
        SourcePageError,
        match="Password protected PDFs",
    ):
        MinerUBlockAdapter().convert(_source(path, []))
