# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import json

import pytest

from deeptutor.services.rag.tm_blocks import (
    AdapterIdentity,
    DocumentFinalizer,
    SourceIdentity,
    TmBlock,
    TmBlocksDocument,
    TmBlocksError,
    TmPage,
)


def _document() -> TmBlocksDocument:
    document = TmBlocksDocument(
        adapter=AdapterIdentity(name="mineru", version="2"),
        source=SourceIdentity(
            source_hash="a" * 64,
            parser_signature="mineru-test",
            engine="mineru",
            file_name="book.pdf",
        ),
        locator_kind="page",
        page_count=2,
        pages=[
            TmPage(
                page_index=0,
                page_label="1",
                blocks=[
                    TmBlock(
                        block_id="temporary",
                        kind="text",
                        text=r"The map is defined by $\mathcal{L}(V)$",
                        source_kind="text",
                        source_extra={"layout": {"column": 1}},
                        origin="mineru",
                    )
                ],
                visual_status="unknown",
            ),
            TmPage(
                page_index=1,
                page_label="2",
                blocks=[
                    TmBlock(
                        block_id="temporary",
                        kind="text",
                        text="linear near the origin.",
                        origin="mineru",
                    )
                ],
                visual_status="unknown",
            ),
        ],
    )
    document.assign_block_ids()
    DocumentFinalizer().finalize(document)
    return document


def test_v2_document_finalization_and_json_round_trip() -> None:
    document = _document()

    assert document.version == 2
    assert document.derivations["search_view"].name == "search_view"
    assert document.derivations["search_view"].version == "1"
    assert document.pages[0].blocks[0].spans
    assert document.pages[0].blocks[0].provenance is not None
    assert document.pages[1].blocks[0].relations.continues_from == "p0-b0"
    restored = TmBlocksDocument.from_json(document.to_json())

    assert restored == document
    assert json.loads(document.to_json())["version"] == 2


def test_document_integrity_requires_derivation_and_valid_relation_target() -> None:
    document = _document()
    document.derivations = {}
    with pytest.raises(TmBlocksError, match="search_view"):
        document.validate_integrity()

    document = _document()
    document.pages[1].blocks[0].relations.continues_from = "missing"
    with pytest.raises(TmBlocksError, match="unknown block"):
        document.validate_integrity()
