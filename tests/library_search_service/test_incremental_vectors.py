"""Tests for incremental SQ8 vector updates, clipping ratio, and model mismatch protection."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import sqlite3

import httpx
import numpy as np
import pytest
import pytest_asyncio

from library_search_service.app import app
from library_search_service.storage.index_manager import VectorIndexManager
from library_search_service.storage.library import (
    LibraryRegistry,
    OperationConflict,
    content_fingerprint,
)
from library_search_service.storage.vectors import (
    _compute_clipped_ratio,
    load_faiss_index,
    persist_backfill,
    store_vector_parameters,
)
from library_search_service.storage.vectors import (
    search as faiss_search,
)
from tests.library_search_service.test_app import _passage

HEADERS = {"Authorization": "Bearer synthetic-service-token"}


def _seed_pending(
    registry: LibraryRegistry,
    label: str,
    documents: list[tuple[str, str]],
    *,
    start_id: int = 1,
) -> list:
    store = registry.open(label)
    try:
        with store.transaction() as connection:
            for offset, (doc_key, text) in enumerate(documents):
                internal_id = start_id + offset
                row_id = registry.allocate_row_id()
                connection.execute(
                    "INSERT INTO library_documents(document_key, vector_enabled) VALUES (?, 1)",
                    (doc_key,),
                )
                connection.execute(
                    """INSERT INTO chunks(id, document_key, source_digest, file_name,
                                          locator_kind, content, search_view)
                       VALUES (?, ?, 'source', 'synthetic', 'page', ?, ?)""",
                    (internal_id, doc_key, text, text),
                )
                connection.execute(
                    "INSERT INTO chunks_fts(rowid, search_text, document_key) VALUES (?, ?, ?)",
                    (internal_id, text, doc_key),
                )
                connection.execute(
                    """INSERT INTO library_passages
                       (chunk_id, internal_chunk_id, document_key, row_id,
                        content_fingerprint, vector_pending)
                       VALUES (?, ?, ?, ?, ?, 1)""",
                    (doc_key, internal_id, doc_key, row_id, content_fingerprint(text)),
                )
        return store.list_pending_passages()
    finally:
        store.close()


@pytest.mark.parametrize("vector_enabled", [False, True])
def test_status_reports_corrupt_when_a_passage_has_no_chunk(
    tmp_path: Path, vector_enabled: bool
) -> None:
    registry = LibraryRegistry(tmp_path)
    _seed_pending(registry, "status", [("doc-1", "synthetic passage")])
    store = registry.open("status", create=False)
    try:
        with store.transaction() as connection:
            connection.execute(
                "UPDATE library_documents SET vector_enabled=?", (int(vector_enabled),)
            )
    finally:
        store.close()
    manager = VectorIndexManager(registry)
    assert manager.statuses(["status"])[0].fulltext_available is True

    store = registry.open("status", create=False)
    try:
        with store.transaction() as connection:
            connection.execute(
                "DELETE FROM chunks WHERE id IN (SELECT internal_chunk_id FROM library_passages)"
            )
    finally:
        store.close()

    status = manager.statuses(["status"])[0]

    assert status.vector_state == "corrupt"
    assert status.reason_code == "vector_index_corrupt"
    assert status.fulltext_available is False


@pytest.mark.parametrize(
    "table", ["chunks", "library_passages", "library_vectors", "library_documents"]
)
def test_status_reports_corrupt_when_a_required_table_is_missing(
    tmp_path: Path, table: str
) -> None:
    registry = LibraryRegistry(tmp_path)
    store = registry.open("status")
    try:
        with store.transaction() as connection:
            connection.execute(f"DROP TABLE {table}")
    finally:
        store.close()

    status = VectorIndexManager(registry).statuses(["status"])[0]

    assert status.vector_state == "corrupt"
    assert status.reason_code == "vector_index_corrupt"
    assert status.fulltext_available is False


def test_status_counts_incomplete_documents_without_reading_passage_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = LibraryRegistry(tmp_path)
    _seed_pending(
        registry,
        "status",
        [
            ("pending", "pending passage"),
            ("fingerprint-mismatch", "mismatch passage"),
            ("missing-vector", "missing vector passage"),
            ("complete", "complete passage"),
        ],
    )
    store = registry.open("status", create=False)
    try:
        with store.transaction() as connection:
            passages = connection.execute(
                """SELECT document_key, chunk_id, row_id, content_fingerprint
                   FROM library_passages ORDER BY document_key"""
            ).fetchall()
            for document_key, chunk_id, row_id, fingerprint in passages:
                if document_key == "pending":
                    continue
                vector_fingerprint = (
                    "stale-fingerprint" if document_key == "fingerprint-mismatch" else fingerprint
                )
                if document_key != "missing-vector":
                    connection.execute(
                        """INSERT INTO library_vectors(row_id, chunk_id, content_fingerprint, code)
                           VALUES (?, ?, ?, ?)""",
                        (row_id, chunk_id, vector_fingerprint, bytes((1, 2, 3, 4))),
                    )
                connection.execute(
                    "UPDATE library_passages SET vector_pending=0 WHERE document_key=?",
                    (document_key,),
                )
    finally:
        store.close()

    original_open = registry.open

    def open_without_content(*args: object, **kwargs: object):
        opened = original_open(*args, **kwargs)
        opened.connection.set_authorizer(
            lambda action, table, column, _database, _trigger: (
                sqlite3.SQLITE_DENY
                if action == sqlite3.SQLITE_READ and table == "chunks" and column == "content"
                else sqlite3.SQLITE_OK
            )
        )
        return opened

    monkeypatch.setattr(registry, "open", open_without_content)
    status = VectorIndexManager(registry).statuses(["status"])[0]

    assert status.vector_documents_complete == 1
    assert status.vector_documents_backfilling == 3


def test_status_counts_all_documents_complete_when_every_vector_matches(tmp_path: Path) -> None:
    registry = LibraryRegistry(tmp_path)
    _seed_pending(registry, "complete", [("doc-1", "complete passage")])
    store = registry.open("complete", create=False)
    try:
        with store.transaction() as connection:
            passage = connection.execute(
                """SELECT chunk_id, row_id, content_fingerprint
                   FROM library_passages WHERE document_key='doc-1'"""
            ).fetchone()
            assert passage is not None
            chunk_id, row_id, fingerprint = passage
            connection.execute(
                """INSERT INTO library_vectors(row_id, chunk_id, content_fingerprint, code)
                   VALUES (?, ?, ?, ?)""",
                (row_id, chunk_id, fingerprint, bytes((1, 2, 3, 4))),
            )
            connection.execute(
                "UPDATE library_passages SET vector_pending=0 WHERE document_key='doc-1'"
            )
    finally:
        store.close()

    status = VectorIndexManager(registry).statuses(["complete"])[0]

    assert status.vector_documents_complete == 1
    assert status.vector_documents_backfilling == 0


def _read_codes(registry: LibraryRegistry, label: str) -> dict[str, bytes]:
    store = registry.open(label, create=False, read_only=True)
    try:
        return {
            str(row[0]): bytes(row[1])
            for row in store.connection.execute(
                "SELECT chunk_id, code FROM library_vectors ORDER BY row_id"
            )
        }
    finally:
        store.close()


def _read_params_row(registry: LibraryRegistry, label: str) -> dict[str, object]:
    store = registry.open(label, create=False, read_only=True)
    try:
        row = store.connection.execute(
            """SELECT dimensions, model_id, centroid, minima, ranges, clipped_ratio, updated_at
               FROM library_vector_parameters WHERE singleton=1"""
        ).fetchone()
        assert row is not None
        return {
            "dimensions": int(row[0]),
            "model_id": str(row[1]),
            "centroid": bytes(row[2]),
            "minima": bytes(row[3]),
            "ranges": bytes(row[4]),
            "clipped_ratio": None if row[5] is None else float(row[5]),
            "updated_at": str(row[6]),
        }
    finally:
        store.close()


def _pending_ids(registry: LibraryRegistry, label: str) -> set[str]:
    store = registry.open(label, create=False, read_only=True)
    try:
        return {
            str(row[0])
            for row in store.connection.execute(
                "SELECT chunk_id FROM library_passages WHERE vector_pending=1"
            )
        }
    finally:
        store.close()


class _SyntheticModels:
    """Minimal local embed and rerank server for deterministic HTTP tests."""

    def __init__(self, dimension: int = 1024) -> None:
        self.dimension = dimension
        self.embed_calls: list[list[str]] = []

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            header = await reader.readuntil(b"\r\n\r\n")
            length = int(
                next(
                    line.split(b":", 1)[1]
                    for line in header.split(b"\r\n")
                    if line.lower().startswith(b"content-length:")
                )
            )
            payload = json.loads(await reader.readexactly(length))
            if "input" in payload:
                texts = payload["input"]
                self.embed_calls.append(texts)
                result = {
                    "data": [
                        {
                            "index": index,
                            "embedding": [
                                (value + 1) / 256
                                for value in hashlib.shake_256(text.encode()).digest(self.dimension)
                            ],
                        }
                        for index, text in enumerate(texts)
                    ]
                }
            else:
                result = {
                    "results": [
                        {"index": index, "relevance_score": 0.9}
                        for index in range(len(payload["documents"]))
                    ]
                }
            body = json.dumps(result).encode()
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                + str(len(body)).encode()
                + b"\r\nConnection: close\r\n\r\n"
                + body
            )
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()


@pytest_asyncio.fixture
async def http_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    models = _SyntheticModels()
    server = await asyncio.start_server(models.handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    configuration = {
        "LIBRARY_SEARCH_TOKEN": "synthetic-service-token",
        "LIBRARY_SEARCH_DATA_DIR": str(tmp_path),
        "LIBRARY_SEARCH_EMBED_URL": f"http://127.0.0.1:{port}/embed",
        "LIBRARY_SEARCH_RERANK_URL": f"http://127.0.0.1:{port}/rerank",
        "LIBRARY_SEARCH_EMBED_MODEL": "synthetic-embed-a",
        "LIBRARY_SEARCH_API_KEY_ENV": "",
        "LIBRARY_SEARCH_ATTEMPTS": "1",
    }
    for key, value in configuration.items():
        monkeypatch.setenv(key, value)
    try:
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://service.test",
                headers=HEADERS,
            ) as client:
                yield client, models, tmp_path
    finally:
        server.close()
        await server.wait_closed()


async def _add_doc(client: httpx.AsyncClient, doc: str, text: str, *, label: str = "lib") -> None:
    response = await client.post(
        "/internal/lib/add_document",
        json={
            "schema_version": "lib.add_document.v1",
            "library_id": label,
            "document_key": doc,
            "vector_enabled": True,
            "passages": [_passage(doc, text)],
        },
    )
    assert response.status_code == 200, response.text


async def _status_for(client: httpx.AsyncClient, label: str = "lib") -> dict[str, object]:
    response = await client.post(
        "/internal/lib/status",
        json={"schema_version": "lib.status.v2", "library_ids": [label]},
    )
    assert response.status_code == 200, response.text
    return response.json()["libraries"][0]


def test_incremental_add_preserves_existing_codes_recalls_new_and_drops_removed(
    tmp_path: Path,
) -> None:
    registry = LibraryRegistry(tmp_path)
    initial_docs = [
        ("doc-1", "alpha"),
        ("doc-2", "beta"),
        ("doc-3", "gamma"),
        ("doc-4", "delta"),
    ]
    initial_vectors = np.array(
        [
            [1.0, 0.0, 0.0, 0.0],
            [0.0, 1.0, 0.0, 0.0],
            [0.0, 0.0, 1.0, 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ],
        dtype=np.float32,
    )
    pending = _seed_pending(registry, "inc", initial_docs)
    persist_backfill(registry, "inc", pending, initial_vectors, "model-a")

    original_codes = _read_codes(registry, "inc")
    original_params = _read_params_row(registry, "inc")
    assert len(original_codes) == 4
    assert original_params["clipped_ratio"] == 0.0

    # Incrementally add a new passage and verify existing codes are bit-for-bit identical.
    new_pending = _seed_pending(registry, "inc", [("doc-5", "epsilon")], start_id=5)
    raw_new = np.array([[1.0, 1.0, 0.0, 0.0]], dtype=np.float32)
    new_vector = raw_new / np.linalg.norm(raw_new, axis=1, keepdims=True)
    persist_backfill(registry, "inc", new_pending, new_vector, "model-a")

    after_add_codes = _read_codes(registry, "inc")
    for chunk_id, raw_code in original_codes.items():
        assert after_add_codes[chunk_id] == raw_code
    assert "doc-5" in after_add_codes

    after_add_params = _read_params_row(registry, "inc")
    assert after_add_params["centroid"] == original_params["centroid"]
    assert after_add_params["minima"] == original_params["minima"]
    assert after_add_params["ranges"] == original_params["ranges"]
    assert after_add_params["model_id"] == original_params["model_id"]
    assert after_add_params["clipped_ratio"] == 0.0

    # Load into FAISS via VectorIndexManager and verify new passage is recalled.
    manager = VectorIndexManager(registry, expected_model_id="model-a")
    manager.load_all()
    hits = manager.search("inc", new_vector, 5)[0]
    assert [chunk_id for chunk_id, _ in hits][0] == "doc-5"

    # Remove doc-2 and verify it is no longer recalled.
    from library_search_service.storage.library import remove_documents

    removed, count = manager.write(["inc"], remove_documents, registry, "inc", "doc-2")
    assert removed is True
    assert count == 1
    hits_after_remove = manager.search("inc", initial_vectors[1:2], 5)[0]
    recalled_ids = {chunk_id for chunk_id, _ in hits_after_remove}
    assert "doc-2" not in recalled_ids
    assert "doc-5" in recalled_ids


def test_delete_library_evicts_loaded_vector_index(tmp_path: Path) -> None:
    registry = LibraryRegistry(tmp_path)
    passages = _seed_pending(registry, "delete-vector", [("vector-doc", "alpha")])
    vectors = np.array([[1.0, 0.0, 0.0, 0.0]], dtype=np.float32)
    persist_backfill(registry, "delete-vector", passages, vectors, "model-a")
    manager = VectorIndexManager(registry, expected_model_id="model-a")
    manager.load_all()

    assert [chunk_id for chunk_id, _ in manager.search("delete-vector", vectors, 1)[0]] == [
        "vector-doc"
    ]
    assert manager.delete("delete-vector") == (True, 1)
    assert manager.search("delete-vector", vectors, 1) == [[]]


def test_clipped_ratio_tracks_in_range_and_out_of_range_batches(tmp_path: Path) -> None:
    registry = LibraryRegistry(tmp_path)
    centroid = np.array([0.0, 0.0, 0.0, 0.0], dtype=np.float32)
    minima = np.array([-1.0, -1.0, -1.0, -1.0], dtype=np.float32)
    ranges = np.array([2.0, 2.0, 2.0, 2.0], dtype=np.float32)

    assert (
        _compute_clipped_ratio(np.empty((0, 4), dtype=np.float32), centroid, minima, ranges) == 0.0
    )

    store = registry.open("clip")
    try:
        with store.transaction() as connection:
            store_vector_parameters(
                connection,
                4,
                "model-a",
                centroid,
                np.vstack((minima, ranges)),
                clipped_ratio=0.0,
            )
    finally:
        store.close()

    # Batch 1: both vectors inside trained bounds -> clipped_ratio == 0.0.
    pending_in = _seed_pending(registry, "clip", [("in-1", "a"), ("in-2", "b")], start_id=1)
    vectors_in = np.array(
        [
            [0.2, -0.3, 0.5, 0.0],
            [-0.9, 0.9, 0.0, 0.1],
        ],
        dtype=np.float32,
    )
    persist_backfill(registry, "clip", pending_in, vectors_in, "model-a")
    assert _read_params_row(registry, "clip")["clipped_ratio"] == 0.0

    manager = VectorIndexManager(registry, expected_model_id="model-a")
    manager.load_all()
    assert manager.statuses(["clip"])[0].clipped_ratio == 0.0

    # Batch 2: 1 of 2 vectors exceeds trained bounds -> clipped_ratio == 0.5.
    pending_out = _seed_pending(registry, "clip", [("out-1", "c"), ("out-2", "d")], start_id=3)
    vectors_out = np.array(
        [
            [0.0, 0.0, 0.0, 0.0],
            [1.5, 0.0, 0.0, 0.0],
        ],
        dtype=np.float32,
    )
    persist_backfill(registry, "clip", pending_out, vectors_out, "model-a")
    params_after = _read_params_row(registry, "clip")
    assert params_after["clipped_ratio"] == pytest.approx(0.5)
    assert params_after["centroid"] == centroid.tobytes()
    assert params_after["minima"] == minima.tobytes()
    assert params_after["ranges"] == ranges.tobytes()
    assert manager.statuses(["clip"])[0].clipped_ratio == pytest.approx(0.5)


def test_model_mismatch_blocks_backfill_and_preserves_parameters_and_pending(
    tmp_path: Path,
) -> None:
    registry = LibraryRegistry(tmp_path)
    initial_pending = _seed_pending(registry, "mismatch", [("doc-1", "first"), ("doc-2", "second")])
    initial_vectors = np.array(
        [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]],
        dtype=np.float32,
    )
    persist_backfill(registry, "mismatch", initial_pending, initial_vectors, "model-a")
    params_before = _read_params_row(registry, "mismatch")
    codes_before = _read_codes(registry, "mismatch")

    new_pending = _seed_pending(registry, "mismatch", [("doc-3", "third")], start_id=3)
    new_vector = np.array([[0.5, 0.5, 0.0, 0.0]], dtype=np.float32)

    with pytest.raises(ValueError, match="Vector model mismatch; manual rebuild required."):
        persist_backfill(registry, "mismatch", new_pending, new_vector, "model-b")

    assert _read_params_row(registry, "mismatch") == params_before
    assert _read_codes(registry, "mismatch") == codes_before
    assert _pending_ids(registry, "mismatch") == {"doc-3"}

    manager = VectorIndexManager(registry, expected_model_id="model-b")
    manager.load_all()
    status = manager.statuses(["mismatch"])[0]
    assert status.vector_state == "model_mismatch"
    assert status.reason_code == "vector_model_mismatch"
    assert status.clipped_ratio == params_before["clipped_ratio"]


def test_mid_backfill_failure_preserves_prior_batch_and_rolls_back_current_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = LibraryRegistry(tmp_path)
    # Batch 1 commits doc-1 cleanly.
    batch1 = _seed_pending(registry, "partial", [("doc-1", "first")], start_id=1)
    v1 = np.array([[1.0, 0.0, 0.0, 0.0]], dtype=np.float32)
    persist_backfill(registry, "partial", batch1, v1, "model-a")
    params_after_batch1 = _read_params_row(registry, "partial")
    codes_after_batch1 = _read_codes(registry, "partial")

    # Batch 2 fails partway after writing doc-2; entire batch 2 transaction must roll back.
    batch2 = _seed_pending(
        registry, "partial", [("doc-2", "second"), ("doc-3", "third")], start_id=2
    )
    vectors2 = np.array(
        [[0.0, 1.0, 0.0, 0.0], [5.0, 0.0, 0.0, 0.0]],
        dtype=np.float32,
    )
    from library_search_service.storage.library import LibraryStore

    original_commit = LibraryStore.commit_passage_code
    calls = 0

    def failing_commit(
        self, connection, chunk_id: str, expected_fingerprint: str, code: bytes
    ) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("synthetic mid-batch failure")
        original_commit(self, connection, chunk_id, expected_fingerprint, code)

    monkeypatch.setattr(LibraryStore, "commit_passage_code", failing_commit)
    with pytest.raises(RuntimeError, match="synthetic mid-batch failure"):
        persist_backfill(registry, "partial", batch2, vectors2, "model-a")

    # Batch 2 rolled back atomically: no half-written doc-2 code and clipped_ratio unchanged.
    assert _read_codes(registry, "partial") == codes_after_batch1
    assert _pending_ids(registry, "partial") == {"doc-2", "doc-3"}
    assert _read_params_row(registry, "partial") == params_after_batch1

    # Batch 1 passage remains vector-searchable.
    store = registry.open("partial", create=False, read_only=True)
    try:
        index, chunk_by_id = load_faiss_index(store.connection)
        hits = faiss_search(index, chunk_by_id, v1, 5)[0]
        assert [chunk_id for chunk_id, _ in hits] == ["doc-1"]
    finally:
        store.close()


def test_mixed_conflict_batch_computes_clipped_ratio_over_committed_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = LibraryRegistry(tmp_path)
    centroid = np.zeros(4, dtype=np.float32)
    minima = np.array([-1.0, -1.0, -1.0, -1.0], dtype=np.float32)
    ranges = np.array([2.0, 2.0, 2.0, 2.0], dtype=np.float32)
    store = registry.open("mixed")
    try:
        with store.transaction() as connection:
            store_vector_parameters(
                connection,
                4,
                "model-a",
                centroid,
                np.vstack((minima, ranges)),
                clipped_ratio=0.0,
            )
    finally:
        store.close()

    pending = _seed_pending(
        registry, "mixed", [("keep-in", "in range"), ("drop-out", "out of range")]
    )
    vectors = np.array(
        [[0.2, 0.2, 0.0, 0.0], [5.0, 0.0, 0.0, 0.0]],
        dtype=np.float32,
    )
    from library_search_service.storage.library import LibraryStore

    original_commit = LibraryStore.commit_passage_code

    def conflict_second(
        self, connection, chunk_id: str, expected_fingerprint: str, code: bytes
    ) -> None:
        if chunk_id == "drop-out":
            raise OperationConflict("superseded")
        original_commit(self, connection, chunk_id, expected_fingerprint, code)

    monkeypatch.setattr(LibraryStore, "commit_passage_code", conflict_second)
    persist_backfill(registry, "mixed", pending, vectors, "model-a")

    # Only keep-in committed and it is in bounds, so clipped_ratio must be 0.0 (not 0.5).
    assert set(_read_codes(registry, "mixed")) == {"keep-in"}
    assert _read_params_row(registry, "mixed")["clipped_ratio"] == 0.0


@pytest.mark.parametrize("bad_ratio", [float("nan"), float("inf"), float("-inf"), -0.1, 1.1])
def test_store_vector_parameters_validates_clipped_ratio_bounds(
    tmp_path: Path, bad_ratio: float
) -> None:
    registry = LibraryRegistry(tmp_path)
    store = registry.open("bounds")
    try:
        with pytest.raises(ValueError, match="clipped_ratio"):
            with store.transaction() as connection:
                store_vector_parameters(
                    connection,
                    4,
                    "model-a",
                    np.zeros(4, dtype=np.float32),
                    np.array([[-1, -1, -1, -1], [2, 2, 2, 2]], dtype=np.float32),
                    clipped_ratio=bad_ratio,
                )
    finally:
        store.close()


def test_superseded_batch_does_not_overwrite_clipped_ratio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = LibraryRegistry(tmp_path)
    initial_pending = _seed_pending(registry, "superseded", [("doc-1", "first")])
    persist_backfill(
        registry,
        "superseded",
        initial_pending,
        np.array([[1.0, 0.0, 0.0, 0.0]], dtype=np.float32),
        "model-a",
    )
    params_before = _read_params_row(registry, "superseded")
    assert params_before["clipped_ratio"] == 0.0

    new_pending = _seed_pending(registry, "superseded", [("doc-2", "second")], start_id=2)
    from library_search_service.storage.library import LibraryStore

    def conflict_commit(
        self, connection, chunk_id: str, expected_fingerprint: str, code: bytes
    ) -> None:
        raise OperationConflict("superseded")

    monkeypatch.setattr(LibraryStore, "commit_passage_code", conflict_commit)
    persist_backfill(
        registry,
        "superseded",
        new_pending,
        np.array([[5.0, 5.0, 5.0, 5.0]], dtype=np.float32),
        "model-a",
    )
    params_after = _read_params_row(registry, "superseded")
    assert params_after["clipped_ratio"] == 0.0
    assert params_after["updated_at"] == params_before["updated_at"]


def test_initial_all_conflict_batch_leaves_clipped_ratio_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = LibraryRegistry(tmp_path)
    pending = _seed_pending(registry, "all-conflict", [("doc-1", "first")])
    from library_search_service.storage.library import LibraryStore

    def conflict_commit(
        self, connection, chunk_id: str, expected_fingerprint: str, code: bytes
    ) -> None:
        raise OperationConflict("superseded")

    monkeypatch.setattr(LibraryStore, "commit_passage_code", conflict_commit)
    persist_backfill(
        registry,
        "all-conflict",
        pending,
        np.array([[1.0, 0.0, 0.0, 0.0]], dtype=np.float32),
        "model-a",
    )
    assert _read_codes(registry, "all-conflict") == {}
    assert _read_params_row(registry, "all-conflict")["clipped_ratio"] is None


@pytest.mark.asyncio
async def test_http_status_surfaces_clipped_ratio_and_model_mismatch(http_env, caplog) -> None:
    client, _models, tmp_path = http_env
    await _add_doc(client, "doc-1", "passage first")
    await app.state.backfill.close()

    status_ready = await _status_for(client)
    assert status_ready["vector_state"] == "ready"
    assert status_ready["reason_code"] == "none"
    assert status_ready["clipped_ratio"] == 0.0

    # Simulate a library built with a different embed model; backfill must warn and not rebuild.
    registry = LibraryRegistry(tmp_path)
    store = registry.open("lib")
    try:
        with store.transaction() as connection:
            connection.execute(
                "UPDATE library_vector_parameters SET model_id='other-embed-model' "
                "WHERE singleton=1"
            )
    finally:
        store.close()
    params_before = _read_params_row(registry, "lib")
    codes_before = _read_codes(registry, "lib")

    await _add_doc(client, "doc-2", "passage second")
    await app.state.backfill.close()

    assert "Vector backfill failed for library lib: ValueError" in caplog.text
    assert _read_params_row(registry, "lib") == params_before
    assert _read_codes(registry, "lib") == codes_before
    assert _pending_ids(registry, "lib") == {"doc-2"}

    status_mismatch = await _status_for(client)
    assert status_mismatch["vector_state"] == "model_mismatch"
    assert status_mismatch["reason_code"] == "vector_model_mismatch"
    assert status_mismatch["clipped_ratio"] == 0.0

    # Pending passage still falls back to keyword recall while mismatch is reported.
    search_response = await client.post(
        "/internal/lib/search",
        json={
            "schema_version": "lib.search.v2",
            "library_ids": ["lib"],
            "limit": 10,
            "plan": {
                "question": "passage",
                "keyword_queries": [{"query": "passage", "lane": "synthetic", "recall_count": 10}],
                "vector_recall_count": 10,
                "candidate_cap": 10,
            },
        },
    )
    assert search_response.status_code == 200, search_response.text
    body = search_response.json()
    assert any(d["reason_code"] == "vector_model_mismatch" for d in body["degradations"])
    found = {row["document_key"] for row in body["results"]}
    assert found == {"doc-1", "doc-2"}
