"""Backend read paths preserve synthetic legacy content through the real service."""

import asyncio
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from uuid import UUID, uuid5

from deeptutor.services.rag.hybrid.recall import book_languages
from deeptutor.services.rag.pipelines.library_search.chunk_types import ChunkIdentity
from deeptutor.services.rag.pipelines.library_search.document_language import document_language
from deeptutor.services.rag.pipelines.library_search.figure_locator import figure_locator_rows
from deeptutor.services.rag.pipelines.library_search.figure_refs import ChunkRefReader
from deeptutor.services.rag.pipelines.library_search.position import (
    PositionRef,
    load_exercise_rows,
    position_matches,
)

NAMESPACE = UUID("a7d95ea5-8c12-5ae8-a4bc-8fe4b5b6a79c")
READ_DOCUMENT = "exercise-synthetic.pdf"


def imported_id(label: str, kind: str, legacy_id: str) -> str:
    return str(uuid5(NAMESPACE, f"gradus-library-import-v1\0{label}\0{kind}\0{legacy_id}"))


def legacy_rows(version: Path) -> list[dict]:
    connection = sqlite3.connect(version / "fulltext_index.sqlite3")
    connection.row_factory = sqlite3.Row
    try:
        return [
            dict(row)
            for row in connection.execute(
                "SELECT id, document_key, source_digest, file_name, page_index, page, "
                "page_label, section, locator_kind, content, block_ids, page_source, "
                "alignment_score, alignment_method, reference_text FROM chunks "
                "WHERE document_key=? ORDER BY id",
                (READ_DOCUMENT,),
            )
        ]
    finally:
        connection.close()


def legacy_candidate(row: dict, *, service_id: str) -> dict:
    return {
        "chunk_id": service_id,
        "row_id": row["id"],
        "file_name": row["file_name"],
        "document_key": imported_id("backend-reads", "document", row["document_key"]),
        "source_digest": row["source_digest"],
        "page": row["page"],
        "page_label": row["page_label"],
        "page_index": row["page_index"],
        "section": row["section"],
        "locator_kind": row["locator_kind"],
        "content": row["content"],
        "block_ids": json.loads(row["block_ids"]),
        "page_source": row["page_source"],
        "alignment_score": row["alignment_score"],
        "alignment_method": row["alignment_method"],
        "reference_text": row["reference_text"],
        "snippet": "",
        "score": 0.0,
    }


def test_chunk_reference_read_preserves_legacy_passage_fields(library_search) -> None:
    label = "backend-reads"
    version = library_search.libraries[label]
    old = legacy_rows(version)[0]
    legacy_id, _ = ChunkIdentity.of(old)
    service_id = imported_id(label, "passage", legacy_id)

    actual = ChunkRefReader.read(version, [service_id])[0]

    assert actual is not None
    assert actual["chunk_id"] == service_id
    assert actual["document_key"] == imported_id(label, "document", READ_DOCUMENT)
    assert actual["text"] == old["content"]
    assert actual["reference_text"] == old["reference_text"]
    assert actual["block_ids"] == json.loads(old["block_ids"])
    assert actual["page_index"] == old["page_index"]
    assert actual["page"] == old["page"]
    assert actual["section"] == old["section"]
    assert actual["source_digest"] == old["source_digest"]
    expected = {
        "chunk_id": service_id,
        "file_name": old["file_name"],
        "title": old["file_name"],
        "document_key": imported_id(label, "document", old["document_key"]),
        "source_digest": old["source_digest"],
        "page": old["page"],
        "page_label": old["page_label"],
        "page_index": old["page_index"],
        "section": old["section"],
        "locator_kind": old["locator_kind"],
        "text": old["content"],
        "content": old["content"],
        "block_ids": json.loads(old["block_ids"]),
        "reference_text": old["reference_text"],
        "neighbor_of": None,
    }
    assert {key: actual[key] for key in expected} == expected
    assert isinstance(actual["row_id"], int)


def test_figure_locator_reads_the_same_synthetic_page(library_search) -> None:
    version = library_search.libraries["backend-reads"]
    old = legacy_rows(version)[0]

    actual = figure_locator_rows(
        version,
        ["2-1"],
        document_keys=[imported_id("backend-reads", "document", old["document_key"])],
    )

    expected = legacy_candidate(
        old, service_id=imported_id("backend-reads", "passage", ChunkIdentity.of(old)[0])
    )
    assert len(actual) == 1
    expected_without_row_id = {key: value for key, value in expected.items() if key != "row_id"}
    assert {
        key: actual[0][key] for key in expected_without_row_id
    } == expected_without_row_id
    assert actual[0]["figure_label"] == "2-1"
    assert isinstance(actual[0]["row_id"], int)


def test_book_language_scan_uses_all_service_passages(library_search) -> None:
    version = library_search.libraries["backend-reads"]
    old = legacy_rows(version)
    document_id = imported_id("backend-reads", "document", READ_DOCUMENT)
    expected = document_language([row["content"] for row in old])
    pipeline = SimpleNamespace(_document_languages={})

    actual = asyncio.run(book_languages(pipeline, version, [document_id]))

    assert actual == (expected,)


def test_position_rows_keep_public_ids_and_matching_order(library_search) -> None:
    version = library_search.libraries["backend-reads"]
    old = legacy_rows(version)
    document_id = imported_id("backend-reads", "document", READ_DOCUMENT)

    actual = load_exercise_rows(version, document_keys=[document_id])
    matches = position_matches(actual, PositionRef(1, 2, None))

    expected = [
        legacy_candidate(
            row,
            service_id=imported_id("backend-reads", "passage", ChunkIdentity.of(row)[0]),
        )
        for row in old
    ]
    assert [row["chunk_id"] for row in actual] == [row["chunk_id"] for row in expected]
    assert [row["content"] for row in actual] == [row["content"] for row in expected]
    assert [row["document_key"] for row in actual] == [row["document_key"] for row in expected]
    assert all(isinstance(row["row_id"], int) for row in actual)
    assert len(matches) == 2
    matched, method = matches[0]
    assert matched["content"] == old[1]["content"]
    assert matched["chunk_id"] == imported_id(
        "backend-reads", "passage", ChunkIdentity.of(old[1])[0]
    )
    assert method == "heading"
