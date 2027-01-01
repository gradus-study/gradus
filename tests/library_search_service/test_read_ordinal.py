"""Behavior and opt-in scaling checks for passage ordinal reads."""

from __future__ import annotations

import os
from pathlib import Path
import time

import pytest

from library_search_service.contracts import ReadRequest
from library_search_service.storage.library import LibraryRegistry, content_fingerprint
from library_search_service.storage.read import read
from library_search_service.storage.recall import read_passages


def _populate(
    registry: LibraryRegistry,
    count_by_document: dict[str, int],
    *,
    multiple_versions: bool = True,
) -> None:
    store = registry.open("synthetic")
    with store.transaction() as connection:
        for doc_number, (document_key, count) in enumerate(count_by_document.items()):
            connection.execute("INSERT INTO library_documents VALUES (?, 0)", (document_key,))
            for ordinal in range(count):
                internal_id = doc_number * 1000 + ordinal + 1
                digest = "version-a" if not multiple_versions or ordinal % 2 == 0 else "version-b"
                text = f"synthetic passage {document_key} {ordinal}"
                connection.execute(
                    """INSERT INTO chunks
                       (id, document_key, source_digest, file_name, page_index, page,
                        section, locator_kind, content, block_ids, reference_text)
                       VALUES (?, ?, ?, 'synthetic.pdf', ?, ?, ?, 'page', ?, '[]', '')""",
                    (
                        internal_id,
                        document_key,
                        digest,
                        ordinal // 5,
                        ordinal // 5 + 1,
                        "Even" if ordinal % 2 == 0 else "Odd",
                        text,
                    ),
                )
                connection.execute(
                    """INSERT INTO library_passages
                       (chunk_id, internal_chunk_id, document_key, row_id,
                        content_fingerprint, vector_pending)
                       VALUES (?, ?, ?, ?, ?, 0)""",
                    (
                        f"{document_key}-{ordinal}",
                        internal_id,
                        document_key,
                        internal_id,
                        content_fingerprint(text),
                    ),
                )
    store.close()


def _old_ordinal_oracle(registry: LibraryRegistry, label: str) -> dict[str, int]:
    """Return ordinals from the previous correlated-count SQL for equivalence checks."""
    store = registry.open(label, create=False, read_only=True)
    try:
        return {
            str(row["chunk_id"]): int(row["ordinal"])
            for row in store.connection.execute(
                """SELECT p.chunk_id,
                          (SELECT count(*) FROM library_passages AS prior
                           JOIN chunks AS pc ON pc.id=prior.internal_chunk_id
                           WHERE prior.document_key=p.document_key
                             AND pc.source_digest=c.source_digest AND pc.id<c.id) AS ordinal
                   FROM library_passages AS p
                   JOIN chunks AS c ON c.id=p.internal_chunk_id"""
            )
        }
    finally:
        store.close()


def _request(registry: LibraryRegistry, payload: dict[str, object]):
    return read(
        registry,
        ReadRequest.model_validate({"schema_version": "lib.read.v1", **payload}),
    )


def test_document_passages_paginate_with_inclusive_cursors_in_both_directions(
    tmp_path: Path,
) -> None:
    registry = LibraryRegistry(tmp_path)
    _populate(registry, {"doc-a": 7}, multiple_versions=False)

    for direction in ("forward", "backward"):
        cursor: int | None = None
        passages = []
        cursors: list[int | None] = []
        for _ in range(4):
            response = _request(
                registry,
                {
                    "kind": "document_passages",
                    "library_id": "synthetic",
                    "document_key": "doc-a",
                    "source_digest": "version-a",
                    "start_ordinal": cursor,
                    "direction": direction,
                    "limit": 3,
                },
            )
            passages.extend(response.passages)
            cursors.append(response.next_start_ordinal)
            if not response.truncated:
                break
            cursor = response.next_start_ordinal
        assert [item.passage.ordinal for item in passages] == (
            list(range(7)) if direction == "forward" else list(range(6, -1, -1))
        )
        assert len({item.passage.chunk_id for item in passages}) == 7
        assert cursors[-1] is None
        assert cursors == ([3, 6, None] if direction == "forward" else [3, 0, None])


def test_passage_read_ordinals_match_the_previous_sql_on_filtered_pages_and_ties(
    tmp_path: Path,
) -> None:
    registry = LibraryRegistry(tmp_path)
    _populate(registry, {"doc-a": 230, "doc-b": 215, "doc-c": 205})
    expected = _old_ordinal_oracle(registry, "synthetic")
    requests = [
        {
            "kind": "document_passages",
            "library_id": "synthetic",
            "document_key": "doc-a",
            "source_digest": "version-a",
            "limit": 37,
            "page_index_start": 4,
            "page_index_end": 17,
            "section_contains": ["Even"],
            "text_prefix_contains": ["passage"],
        },
        {
            "kind": "document_passages",
            "library_id": "synthetic",
            "document_key": "doc-a",
            "source_digest": "version-b",
            "limit": 31,
            "start_ordinal": 15,
            "direction": "backward",
        },
        {
            "kind": "document_passages",
            "library_id": "synthetic",
            "document_key": "doc-b",
            "source_digest": "version-a",
            "limit": 29,
            "start_ordinal": 12,
            "direction": "forward",
        },
        {
            "kind": "passages",
            "library_id": "synthetic",
            "limit": 10,
            "chunk_ids": ["doc-a-0", "doc-a-14", "doc-b-41"],
            "include_adjacent": True,
        },
    ]
    for payload in requests:
        response = _request(registry, payload)
        for item in response.passages:
            assert item.passage.ordinal == expected[item.passage.chunk_id]
    adjacent_response = _request(registry, requests[-1])
    assert {item.passage.chunk_id: item.passage.ordinal for item in adjacent_response.passages} == {
        chunk_id: expected[chunk_id]
        for chunk_id in (
            "doc-a-0",
            "doc-a-2",
            "doc-a-14",
            "doc-a-12",
            "doc-a-16",
            "doc-b-41",
            "doc-b-39",
            "doc-b-43",
        )
    }
    store = registry.open("synthetic", create=False, read_only=True)
    try:
        expected_recall_ordinals = {
            str(row["chunk_id"]): int(row["ordinal"])
            for row in store.connection.execute(
                """SELECT p.chunk_id,
                          (SELECT count(*) FROM chunks AS earlier
                           WHERE earlier.document_key=c.document_key AND earlier.id<c.id) AS ordinal
                   FROM chunks AS c
                   JOIN library_passages AS p ON p.internal_chunk_id=c.id"""
            )
        }
    finally:
        store.close()
    requested_ids = [
        "doc-a-0",
        "doc-a-14",
        "doc-b-41",
        "doc-c-100",
        "doc-c-204",
        "missing-id",
    ]
    recall_rows = read_passages(registry, ["synthetic"], requested_ids)
    assert {str(row["chunk_id"]): int(row["ordinal"]) for row in recall_rows} == {
        chunk_id: expected_recall_ordinals[chunk_id] for chunk_id in requested_ids[:-1]
    }


@pytest.mark.perf
@pytest.mark.skipif(
    not os.environ.get("DEEPTUTOR_PERF"),
    reason="set DEEPTUTOR_PERF=1 to run ordinal scaling measurements",
)
def test_reading_passage_pages_scales_with_document_size(tmp_path: Path) -> None:
    timings: dict[int, float] = {}
    for count in (500, 2000, 8000):
        label_registry = LibraryRegistry(tmp_path / str(count))
        _populate(label_registry, {"doc-a": count}, multiple_versions=False)
        started = time.perf_counter()
        read_ids: list[str] = []
        for first_page in range(0, count // 5, 100):
            response = read(
                label_registry,
                ReadRequest.model_validate(
                    {
                        "schema_version": "lib.read.v1",
                        "kind": "document_passages",
                        "library_id": "synthetic",
                        "document_key": "doc-a",
                        "source_digest": "version-a",
                        "page_index_start": first_page,
                        "page_index_end": first_page + 99,
                        "limit": 500,
                    }
                ),
            )
            assert response.passages
            read_ids.extend(item.passage.chunk_id for item in response.passages)
        assert len(read_ids) == count
        assert len(set(read_ids)) == count
        timings[count] = time.perf_counter() - started
        if count == 500:
            assert timings[count] < 1.0
        if count == 2000:
            assert timings[count] < 1.0
    print(f"ordinal page-read timings: {timings}")
    assert timings[8000] < 4.0


@pytest.mark.perf
@pytest.mark.skipif(
    not os.environ.get("DEEPTUTOR_PERF"),
    reason="set DEEPTUTOR_PERF=1 to run ordinal scaling measurements",
)
def test_point_reads_do_not_scale_with_other_documents(tmp_path: Path) -> None:
    registry = LibraryRegistry(tmp_path)
    _populate(
        registry,
        {f"doc-{document}": 1000 for document in range(100)},
        multiple_versions=False,
    )
    ids = ["doc-5-10", "doc-50-500", "doc-99-999"]

    def request(adjacent: bool) -> ReadRequest:
        return ReadRequest.model_validate(
            {
                "schema_version": "lib.read.v1",
                "kind": "passages",
                "library_id": "synthetic",
                "chunk_ids": ids,
                "include_adjacent": adjacent,
                "limit": 10,
            }
        )

    started = time.perf_counter()
    assert read(registry, request(False)).passages
    point_seconds = time.perf_counter() - started

    started = time.perf_counter()
    assert read(registry, request(True)).passages
    adjacent_seconds = time.perf_counter() - started

    started = time.perf_counter()
    hydrated = read_passages(
        registry, ["synthetic"], [f"doc-{document}-{document * 7}" for document in range(10)]
    )
    hydrate_seconds = time.perf_counter() - started
    assert len(hydrated) == 10
    timings = {
        "point": point_seconds,
        "adjacent": adjacent_seconds,
        "hydrate_10": hydrate_seconds,
    }
    print(f"point-read timings across 100 documents: {timings}")
    assert all(elapsed < 1.0 for elapsed in timings.values())
