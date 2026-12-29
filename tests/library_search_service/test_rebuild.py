"""Tests for full vector index rebuild endpoint and storage flow."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

import httpx
import numpy as np
import pytest
import pytest_asyncio

from library_search_service.app import app
from library_search_service.model_client import ModelUnavailable
from library_search_service.storage.index_manager import VectorIndexManager
from library_search_service.storage.library import (
    LibraryRegistry,
    OperationConflict,
    content_fingerprint,
)
from library_search_service.storage.vectors import (
    persist_backfill,
    persist_rebuild,
    store_vector_parameters,
)
from tests.library_search_service.test_app import _passage

HEADERS = {"Authorization": "Bearer synthetic-service-token"}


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


def _read_params_row(registry: LibraryRegistry, label: str) -> dict[str, object] | None:
    store = registry.open(label, create=False, read_only=True)
    try:
        row = store.connection.execute(
            """SELECT dimensions, model_id, centroid, minima, ranges, clipped_ratio, updated_at
               FROM library_vector_parameters WHERE singleton=1"""
        ).fetchone()
        if row is None:
            return None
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


def _seed_documents(
    registry: LibraryRegistry,
    label: str,
    documents: list[tuple[str, str, bool]],
    *,
    start_id: int = 1,
    pending: bool = True,
) -> None:
    store = registry.open(label)
    try:
        with store.transaction() as connection:
            for offset, (doc_key, text, vector_enabled) in enumerate(documents):
                internal_id = start_id + offset
                row_id = registry.allocate_row_id()
                connection.execute(
                    "INSERT INTO library_documents(document_key, vector_enabled) VALUES (?, ?)",
                    (doc_key, int(vector_enabled)),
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
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        doc_key,
                        internal_id,
                        doc_key,
                        row_id,
                        content_fingerprint(text),
                        int(pending and vector_enabled),
                    ),
                )
    finally:
        store.close()


class _SyntheticModels:
    """Minimal local embed and rerank server for deterministic HTTP tests."""

    def __init__(self, dimension: int = 1024) -> None:
        self.dimension = dimension
        self.embed_calls: list[list[str]] = []
        self.salt = "v1"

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
                                for value in hashlib.shake_256(
                                    f"{self.salt}:{text}".encode()
                                ).digest(self.dimension)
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
        "LIBRARY_SEARCH_EMBED_MODEL": "synthetic-embed-b",
        "LIBRARY_SEARCH_API_KEY_ENV": "",
        "LIBRARY_SEARCH_ATTEMPTS": "1",
    }
    for key, value in configuration.items():
        monkeypatch.setenv(key, value)
    try:
        async with app.router.lifespan_context(app):
            await app.state.startup_task
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://service.test",
                headers=HEADERS,
            ) as client:
                yield client, models, tmp_path
    finally:
        server.close()
        await server.wait_closed()


async def _add_doc(
    client: httpx.AsyncClient,
    doc: str,
    text: str,
    *,
    label: str = "lib",
    vector_enabled: bool = True,
) -> None:
    response = await client.post(
        "/internal/lib/add_document",
        json={
            "schema_version": "lib.add_document.v1",
            "library_id": label,
            "document_key": doc,
            "vector_enabled": vector_enabled,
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


async def _search(
    client: httpx.AsyncClient, question: str, *, label: str = "lib"
) -> dict[str, object]:
    response = await client.post(
        "/internal/lib/search",
        json={
            "schema_version": "lib.search.v2",
            "library_ids": [label],
            "limit": 10,
            "plan": {
                "question": question,
                "keyword_queries": [{"query": question, "lane": "synthetic", "recall_count": 10}],
                "vector_recall_count": 10,
                "candidate_cap": 10,
            },
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_list_vector_enabled_and_persist_rebuild_retrains_fresh(tmp_path: Path) -> None:
    registry = LibraryRegistry(tmp_path)
    _seed_documents(
        registry,
        "retrain",
        [
            ("doc-1", "alpha", True),
            ("doc-2", "beta", True),
            ("doc-off", "disabled", False),
        ],
    )
    store = registry.open("retrain", create=False, read_only=True)
    try:
        initial = store.list_pending_passages()
        assert [p.chunk_id for p in initial] == ["doc-1", "doc-2"]
    finally:
        store.close()

    old_embeddings = np.array(
        [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]],
        dtype=np.float32,
    )
    persist_backfill(registry, "retrain", initial, old_embeddings, "model-a")
    old_params = _read_params_row(registry, "retrain")
    assert old_params is not None

    # Add a pending doc so rebuild covers both vector_pending=0 and vector_pending=1 passages.
    _seed_documents(registry, "retrain", [("doc-3", "gamma", True)], start_id=4, pending=True)
    store = registry.open("retrain", create=False, read_only=True)
    try:
        all_enabled = store.list_vector_enabled_passages()
        assert [p.chunk_id for p in all_enabled] == ["doc-1", "doc-2", "doc-3"]
    finally:
        store.close()

    new_embeddings = np.array(
        [
            [2.0, 1.0, 0.0, 0.0],
            [0.0, 3.0, 1.0, 0.0],
            [1.0, 0.0, 4.0, 1.0],
        ],
        dtype=np.float32,
    )
    persist_rebuild(registry, "retrain", all_enabled, new_embeddings, "model-b")
    new_params = _read_params_row(registry, "retrain")
    assert new_params is not None
    assert new_params["model_id"] == "model-b"
    assert new_params["centroid"] != old_params["centroid"]
    assert new_params["minima"] != old_params["minima"]
    assert new_params["ranges"] != old_params["ranges"]
    assert new_params["clipped_ratio"] == 0.0
    assert set(_read_codes(registry, "retrain")) == {"doc-1", "doc-2", "doc-3"}

    manager = VectorIndexManager(registry, expected_model_id="model-b")
    manager.load_all()
    status = manager.statuses(["retrain"])[0]
    assert status.vector_state == "ready"
    assert status.reason_code == "none"
    assert status.vector_documents_disabled == 1
    assert status.vector_documents_complete == 3
    assert status.vector_documents_backfilling == 0


def test_persist_rebuild_empty_clears_stale_rows_and_validates_shape(tmp_path: Path) -> None:
    registry = LibraryRegistry(tmp_path)
    _seed_documents(registry, "empty", [("doc-1", "alpha", True)])
    store = registry.open("empty", create=False, read_only=True)
    try:
        passages = store.list_vector_enabled_passages()
    finally:
        store.close()

    with pytest.raises(ValueError, match="Embedding dimensions"):
        persist_rebuild(registry, "empty", passages, np.zeros((1, 0), dtype=np.float32), "model-a")

    with pytest.raises(ValueError, match="Embedding dimensions"):
        persist_rebuild(registry, "empty", passages, np.zeros((2, 4), dtype=np.float32), "model-a")

    persist_rebuild(
        registry,
        "empty",
        passages,
        np.array([[1.0, 0.0, 0.0, 0.0]], dtype=np.float32),
        "model-a",
    )
    assert _read_params_row(registry, "empty") is not None
    assert _read_codes(registry, "empty")

    persist_rebuild(registry, "empty", [], np.empty((0, 0), dtype=np.float32), "model-a")
    assert _read_params_row(registry, "empty") is None
    assert _read_codes(registry, "empty") == {}


def test_persist_rebuild_skips_superseded_passage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = LibraryRegistry(tmp_path)
    _seed_documents(registry, "conflict", [("doc-1", "alpha", True), ("doc-2", "beta", True)])
    store = registry.open("conflict", create=False, read_only=True)
    try:
        passages = store.list_vector_enabled_passages()
    finally:
        store.close()

    from library_search_service.storage.library import LibraryStore

    original_commit = LibraryStore.commit_passage_code

    def selective_conflict(
        self,
        connection,
        chunk_id: str,
        expected_fingerprint: str,
        code: bytes,
        *,
        require_pending: bool = True,
    ) -> None:
        if chunk_id == "doc-2":
            raise OperationConflict("superseded")
        original_commit(
            self,
            connection,
            chunk_id,
            expected_fingerprint,
            code,
            require_pending=require_pending,
        )

    monkeypatch.setattr(LibraryStore, "commit_passage_code", selective_conflict)
    persist_rebuild(
        registry,
        "conflict",
        passages,
        np.array([[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]], dtype=np.float32),
        "model-b",
    )
    assert set(_read_codes(registry, "conflict")) == {"doc-1"}
    params = _read_params_row(registry, "conflict")
    assert params is not None
    assert params["clipped_ratio"] == 0.0


@pytest.mark.asyncio
async def test_http_rebuild_retrains_and_recovers_from_model_mismatch(http_env) -> None:
    client, models, tmp_path = http_env
    await _add_doc(client, "doc-1", "passage alpha")
    await _add_doc(client, "doc-2", "passage beta")
    await _add_doc(client, "doc-off", "passage disabled", vector_enabled=False)
    await app.state.backfill.close()

    # Simulate an older index created by a different embedding model.
    registry = LibraryRegistry(tmp_path)
    store = registry.open("lib")
    try:
        with store.transaction() as connection:
            store_vector_parameters(
                connection,
                models.dimension,
                "legacy-embed-a",
                np.zeros(models.dimension, dtype=np.float32),
                np.vstack(
                    (
                        np.full(models.dimension, -1.0, dtype=np.float32),
                        np.full(models.dimension, 2.0, dtype=np.float32),
                    )
                ),
                clipped_ratio=0.25,
            )
    finally:
        store.close()
    params_before = _read_params_row(registry, "lib")
    assert params_before is not None

    mismatch = await _status_for(client)
    assert mismatch["vector_state"] == "model_mismatch"
    assert mismatch["reason_code"] == "vector_model_mismatch"

    models.salt = "v2"
    resp = await client.post(
        "/internal/lib/rebuild",
        json={"schema_version": "lib.rebuild.v1", "library_id": "lib"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["schema_version"] == "lib.rebuild.v1"
    assert body["library_id"] == "lib"
    assert body["state"] == "queued"
    assert body["operation_id"]

    await app.state.backfill.close()

    params_after = _read_params_row(registry, "lib")
    assert params_after is not None
    assert params_after["model_id"] == "synthetic-embed-b"
    assert params_after["centroid"] != params_before["centroid"]
    assert params_after["minima"] != params_before["minima"]
    assert params_after["ranges"] != params_before["ranges"]

    ready = await _status_for(client)
    assert ready["vector_state"] == "ready"
    assert ready["reason_code"] == "none"
    assert ready["operation_id"] is None
    assert ready["vector_documents_disabled"] == 1
    assert ready["vector_documents_complete"] == 2
    assert ready["vector_documents_backfilling"] == 0

    search_body = await _search(client, "passage alpha")
    assert search_body["degradations"] == []
    assert any(row["vector_rank"] is not None for row in search_body["results"])
    assert all(row["match_score"] is not None for row in search_body["results"])


@pytest.mark.asyncio
async def test_http_rebuild_in_flight_serves_old_index_and_deduplicates(
    http_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _models, _tmp_path = http_env
    await _add_doc(client, "doc-1", "passage alpha")
    await _add_doc(client, "doc-2", "passage beta")
    await app.state.backfill.close()

    started = asyncio.Event()
    release = asyncio.Event()
    original_embed = app.state.model_client.embed

    async def gated_embed(texts: list[str]) -> np.ndarray:
        if len(texts) >= 2 and not release.is_set():
            started.set()
            await release.wait()
        return await original_embed(texts)

    monkeypatch.setattr(app.state.model_client, "embed", gated_embed)

    try:
        first = await client.post(
            "/internal/lib/rebuild",
            json={"schema_version": "lib.rebuild.v1", "library_id": "lib"},
        )
        assert first.status_code == 200, first.text
        op_id = first.json()["operation_id"]
        assert first.json()["state"] == "queued"

        await asyncio.wait_for(started.wait(), timeout=5.0)

        # Duplicate call while running returns the same operation_id with state="running".
        second = await client.post(
            "/internal/lib/rebuild",
            json={"schema_version": "lib.rebuild.v1", "library_id": "lib"},
        )
        assert second.status_code == 200, second.text
        assert second.json()["operation_id"] == op_id
        assert second.json()["state"] == "running"

        # Status exposes active operation_id while rebuild is running.
        in_flight_status = await _status_for(client)
        assert in_flight_status["operation_id"] == op_id

        # Concurrent search continues to use the old live FAISS index.
        search_body = await _search(client, "passage alpha")
        assert search_body["degradations"] == []
        assert any(row["vector_rank"] is not None for row in search_body["results"])
        assert all(row["match_score"] is not None for row in search_body["results"])

        # A new document arriving while rebuild is paused is picked up by follow-up backfill.
        await _add_doc(client, "doc-3", "passage gamma")
    finally:
        release.set()
    await app.state.backfill.close()

    final_status = await _status_for(client)
    assert final_status["operation_id"] is None
    assert final_status["vector_state"] == "ready"
    assert final_status["reason_code"] == "none"
    assert final_status["vector_documents_complete"] == 3
    assert final_status["vector_documents_backfilling"] == 0


@pytest.mark.asyncio
async def test_http_rebuild_failure_preserves_old_index(
    http_env, monkeypatch: pytest.MonkeyPatch, caplog
) -> None:
    client, _models, tmp_path = http_env
    await _add_doc(client, "doc-1", "passage alpha")
    await app.state.backfill.close()

    registry = LibraryRegistry(tmp_path)
    params_before = _read_params_row(registry, "lib")
    codes_before = _read_codes(registry, "lib")

    async def failing_embed(_texts: list[str]) -> np.ndarray:
        raise ModelUnavailable("synthetic outage")

    monkeypatch.setattr(app.state.model_client, "embed", failing_embed)
    resp = await client.post(
        "/internal/lib/rebuild",
        json={"schema_version": "lib.rebuild.v1", "library_id": "lib"},
    )
    assert resp.status_code == 200, resp.text
    await app.state.backfill.close()

    assert "Vector rebuild failed for library lib: ModelUnavailable" in caplog.text
    assert _read_params_row(registry, "lib") == params_before
    assert _read_codes(registry, "lib") == codes_before
    status = await _status_for(client)
    assert status["operation_id"] is None
    assert status["vector_state"] == "ready"


@pytest.mark.asyncio
async def test_http_rebuild_clears_stale_vectors_when_all_documents_disabled(http_env) -> None:
    client, models, tmp_path = http_env
    await _add_doc(client, "doc-off", "passage disabled", vector_enabled=False)
    await app.state.backfill.close()

    registry = LibraryRegistry(tmp_path)
    store = registry.open("lib")
    try:
        with store.transaction() as connection:
            store_vector_parameters(
                connection,
                models.dimension,
                "legacy-embed-a",
                np.zeros(models.dimension, dtype=np.float32),
                np.vstack(
                    (
                        np.full(models.dimension, -1.0, dtype=np.float32),
                        np.full(models.dimension, 2.0, dtype=np.float32),
                    )
                ),
                clipped_ratio=0.0,
            )
    finally:
        store.close()
    assert _read_params_row(registry, "lib") is not None

    resp = await client.post(
        "/internal/lib/rebuild",
        json={"schema_version": "lib.rebuild.v1", "library_id": "lib"},
    )
    assert resp.status_code == 200, resp.text
    await app.state.backfill.close()

    assert _read_params_row(registry, "lib") is None
    status = await _status_for(client)
    assert status["vector_state"] == "disabled"
    assert status["operation_id"] is None
    assert status["vector_documents_disabled"] == 1
    assert status["vector_documents_complete"] == 0


@pytest.mark.asyncio
async def test_http_rebuild_missing_library_and_auth(http_env) -> None:
    client, _models, _tmp_path = http_env
    missing = await client.post(
        "/internal/lib/rebuild",
        json={"schema_version": "lib.rebuild.v1", "library_id": "does-not-exist"},
    )
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "library_not_found"

    unauthorized = await client.post(
        "/internal/lib/rebuild",
        headers={"Authorization": "Bearer wrong-token"},
        json={"schema_version": "lib.rebuild.v1", "library_id": "lib"},
    )
    assert unauthorized.status_code == 401
    assert unauthorized.json()["error"]["code"] == "unauthorized"


@pytest.mark.asyncio
async def test_http_rebuild_all_removed_during_embed_clears_parameters(
    http_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _models, tmp_path = http_env
    await _add_doc(client, "doc-1", "passage alpha")
    await app.state.backfill.close()

    started = asyncio.Event()
    release = asyncio.Event()
    original_embed = app.state.model_client.embed

    async def gated_embed(texts: list[str]) -> np.ndarray:
        started.set()
        await release.wait()
        return await original_embed(texts)

    monkeypatch.setattr(app.state.model_client, "embed", gated_embed)
    try:
        resp = await client.post(
            "/internal/lib/rebuild",
            json={"schema_version": "lib.rebuild.v1", "library_id": "lib"},
        )
        assert resp.status_code == 200, resp.text
        await asyncio.wait_for(started.wait(), timeout=5.0)

        removed = await client.post(
            "/internal/lib/remove_document",
            json={
                "schema_version": "lib.remove_document.v1",
                "library_id": "lib",
                "document_key": None,
            },
        )
        assert removed.status_code == 200, removed.text
    finally:
        release.set()
    await app.state.backfill.close()

    registry = LibraryRegistry(tmp_path)
    assert _read_codes(registry, "lib") == {}
    assert _read_params_row(registry, "lib") is None


@pytest.mark.asyncio
async def test_http_rebuild_skips_when_library_file_replaced_during_embed(
    http_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, models, tmp_path = http_env
    await _add_doc(client, "doc-1", "passage alpha")
    await app.state.backfill.close()

    started = asyncio.Event()
    release = asyncio.Event()
    original_embed = app.state.model_client.embed

    async def gated_embed(texts: list[str]) -> np.ndarray:
        if texts == ["passage alpha"] and not release.is_set():
            started.set()
            await release.wait()
        return await original_embed(texts)

    monkeypatch.setattr(app.state.model_client, "embed", gated_embed)
    try:
        resp = await client.post(
            "/internal/lib/rebuild",
            json={"schema_version": "lib.rebuild.v1", "library_id": "lib"},
        )
        assert resp.status_code == 200, resp.text
        await asyncio.wait_for(started.wait(), timeout=5.0)

        # Simulate deleting and recreating the library database file.
        db_path = tmp_path / "lib.sqlite3"
        db_path.unlink()
        registry = LibraryRegistry(tmp_path)
        _seed_documents(registry, "lib", [("doc-new", "replacement text", True)], pending=True)
        store = registry.open("lib")
        try:
            with store.transaction() as connection:
                store_vector_parameters(
                    connection,
                    models.dimension,
                    "new-library-model",
                    np.zeros(models.dimension, dtype=np.float32),
                    np.vstack(
                        (
                            np.full(models.dimension, -1.0, dtype=np.float32),
                            np.full(models.dimension, 2.0, dtype=np.float32),
                        )
                    ),
                    clipped_ratio=0.1,
                )
        finally:
            store.close()
        new_params = _read_params_row(registry, "lib")
        new_codes = _read_codes(registry, "lib")
    finally:
        release.set()
    await app.state.backfill.close()

    assert _read_params_row(registry, "lib") == new_params
    assert _read_codes(registry, "lib") == new_codes
