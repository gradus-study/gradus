# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

from deeptutor.services.rag.tm_blocks import (
    MinerUMiddleIndex,
    ProvenanceBuilder,
    TmBlock,
)


def test_provenance_counts_replacement_characters_and_uses_middle_identity() -> None:
    index = MinerUMiddleIndex(
        [],
        backend="vlm",
        engine_version="3.0",
    )
    block = TmBlock(
        block_id="p0-b0",
        kind="table",
        text="alpha\ufffd",
        caption=["caption\ufffd"],
        footnote=["note"],
        table_html="<table>\ufffd</table>",
        origin="mineru",
    )

    provenance = ProvenanceBuilder().for_mineru(block, index)

    assert provenance.engine == "mineru"
    assert provenance.engine_version == "3.0"
    assert provenance.backend == "vlm"
    assert provenance.method == "mineru"
    assert provenance.flags == ["fffd:3"]
    assert provenance.confidence == "low"


def test_provenance_without_replacement_characters_is_high() -> None:
    block = TmBlock(
        block_id="p0-b0",
        kind="text",
        text="clean",
        origin="mineru",
    )
    empty_index = MinerUMiddleIndex.from_artifact_dir(None)

    provenance = ProvenanceBuilder().for_mineru(block, empty_index)

    assert provenance.confidence == "high"
    assert provenance.flags == []
    assert provenance.engine_version is None
    assert provenance.backend is None


def test_pymupdf_and_markdown_provenance_methods() -> None:
    builder = ProvenanceBuilder()

    assert builder.for_pymupdf().engine == "pymupdf"
    assert builder.for_pymupdf().method == "native_pdf"
    assert builder.for_native_pdf().engine == "pymupdf"
    assert builder.for_native_pdf().method == "native_pdf"
    assert builder.for_markdown().engine == "markdown"
    assert builder.for_markdown().method == "markdown"
