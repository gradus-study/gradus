"""Behavioral tests for the library search HTTP application."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import runpy
import sys
from threading import Event, Lock

import httpx
import pytest
import pytest_asyncio

from library_search_service import export_contracts
from library_search_service.app import app
from library_search_service.config import Settings
from library_search_service.contracts import ErrorEnvelope, StatusResponse
from library_search_service.storage.index_manager import VectorIndexManager
from library_search_service.storage.library import (
    LibraryRegistry,
    LibraryStore,
    content_fingerprint,
)

pytestmark = [pytest.mark.no_account, pytest.mark.asyncio]


@pytest_asyncio.fixture
async def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("LIBRARY_SEARCH_TOKEN", "synthetic-service-token")
    monkeypatch.setenv("LIBRARY_SEARCH_WORKER_THREADS", "2")
    monkeypatch.setenv("LIBRARY_SEARCH_OMP_THREADS", "1")
    monkeypatch.setenv("LIBRARY_SEARCH_DATA_DIR", str(tmp_path))
    async with app.router.lifespan_context(app):
        # Startup preloads indexes in the background; wait so "ready" does not race machine load.
        await app.state.preload
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://service.test") as value:
            async with asyncio.timeout(3):
                while True:
                    response = await value.post(
                        "/internal/lib/status",
                        json={"schema_version": "lib.status.v2", "library_ids": []},
                        headers={"Authorization": "Bearer synthetic-service-token"},
                    )
                    if response.json()["service_state"] == "ready":
                        break
            yield value


async def test_health_is_public_and_status_requires_bearer(client: httpx.AsyncClient) -> None:
    health = await client.get("/healthz")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}

    for headers in ({}, {"Authorization": "Bearer wrong-token"}):
        response = await client.post(
            "/internal/lib/status",
            json={"schema_version": "lib.status.v2", "library_ids": []},
            headers=headers,
        )
        assert response.status_code == 401
        assert ErrorEnvelope.model_validate(response.json()).error.code == "unauthorized"


async def test_status_with_token_returns_valid_contract(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/internal/lib/status",
        json={"schema_version": "lib.status.v2", "library_ids": []},
        headers={"Authorization": "Bearer synthetic-service-token"},
    )
    assert response.status_code == 200
    payload = StatusResponse.model_validate(response.json())
    assert payload.service_state == "ready"
    assert payload.libraries == []
    assert payload.contract_versions["status"] == "lib.status.v2"


async def test_status_reports_loading_until_startup_preload_finishes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("LIBRARY_SEARCH_TOKEN", "synthetic-service-token")
    monkeypatch.setenv("LIBRARY_SEARCH_DATA_DIR", str(tmp_path))
    entered = Event()
    release = Event()
    finished = Event()
    load_all = VectorIndexManager.load_all

    def blocked_load(manager) -> None:
        entered.set()
        release.wait(timeout=2)
        load_all(manager)
        finished.set()

    monkeypatch.setattr(
        "library_search_service.storage.index_manager.VectorIndexManager.load_all",
        blocked_load,
    )
    async with app.router.lifespan_context(app):
        assert await asyncio.to_thread(entered.wait, 1)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://service.test") as value:
            headers = {"Authorization": "Bearer synthetic-service-token"}
            loading = await value.post(
                "/internal/lib/status",
                json={"schema_version": "lib.status.v2", "library_ids": []},
                headers=headers,
            )
            assert StatusResponse.model_validate(loading.json()).service_state == "loading"
            release.set()
            assert await asyncio.to_thread(finished.wait, 1)
            ready = await value.post(
                "/internal/lib/status",
                json={"schema_version": "lib.status.v2", "library_ids": []},
                headers=headers,
            )
            assert StatusResponse.model_validate(ready.json()).service_state == "ready"


async def test_invalid_status_payload_is_rejected(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/internal/lib/status",
        json={"schema_version": "lib.status.v0"},
        headers={"Authorization": "Bearer synthetic-service-token"},
    )
    assert response.status_code == 400
    assert ErrorEnvelope.model_validate(response.json()).error.code == "unsupported_schema_version"


async def test_search_and_rerank_require_bearer_and_validate_contract(
    client: httpx.AsyncClient,
) -> None:
    for path, payload in (
        ("/internal/lib/search", {"schema_version": "lib.search.v0"}),
        ("/internal/lib/search", {"schema_version": "lib.search.v1"}),
        ("/internal/lib/rerank", {"schema_version": "lib.rerank.v0"}),
    ):
        unauthorized = await client.post(path, json=payload)
        assert unauthorized.status_code == 401
        assert ErrorEnvelope.model_validate(unauthorized.json()).error.code == "unauthorized"
        invalid = await client.post(
            path, json=payload, headers={"Authorization": "Bearer synthetic-service-token"}
        )
        assert invalid.status_code == 400
        assert (
            ErrorEnvelope.model_validate(invalid.json()).error.code == "unsupported_schema_version"
        )


async def test_read_without_schema_version_is_bad_request(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/internal/lib/read",
        json={"kind": "documents", "limit": 1},
        headers={"Authorization": "Bearer synthetic-service-token"},
    )
    assert response.status_code == 400
    assert ErrorEnvelope.model_validate(response.json()).error.code == "bad_request"


async def test_search_returns_visual_ids_for_matching_passage_blocks(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    store = LibraryStore.open(tmp_path, "synthetic-book")
    rows = [
        ("chunk-with-figure", "figure block evidence", '["figure-block"]'),
        ("chunk-without-figure", "plain passage evidence", '["text-block"]'),
    ]
    try:
        with store.transaction() as connection:
            connection.execute(
                "INSERT INTO library_documents(document_key, vector_enabled) VALUES (?, 0)",
                ("book.pdf",),
            )
            for index, (chunk_id, text, block_ids) in enumerate(rows, 1):
                connection.execute(
                    """INSERT INTO chunks(
                           id, document_key, source_digest, file_name, page_index, page,
                           page_label, section, locator_kind, content, search_view, block_ids,
                           page_source, alignment_score, alignment_method, reference_text
                       ) VALUES (?, 'book.pdf', 'source-v1', 'book.pdf', ?, ?, NULL, NULL,
                                 'page', ?, ?, ?, NULL, NULL, NULL, '')""",
                    (index, index - 1, index, text, text, block_ids),
                )
                connection.execute(
                    """INSERT INTO library_passages(
                           chunk_id, internal_chunk_id, document_key, row_id,
                           content_fingerprint, vector_pending
                       ) VALUES (?, ?, 'book.pdf', ?, ?, 0)""",
                    (chunk_id, index, index, content_fingerprint(text)),
                )
                connection.execute(
                    "INSERT INTO chunks_fts(rowid, search_text, document_key) VALUES (?, ?, ?)",
                    (index, text, "book.pdf"),
                )
            connection.execute(
                """INSERT INTO visual_blocks(
                       asset_id, document_key, source_digest, parser_signature, file_name,
                       block_id, block_order, kind, image_sha256, mime_type, size
                   ) VALUES
                       ('asset-for-figure-later', 'book.pdf', 'source-v1', 'parser-v1',
                        'book.pdf', 'figure-block', 3, 'image', 'digest-a', 'image/png', 1),
                       ('asset-for-figure-first', 'book.pdf', 'source-v1', 'parser-v1',
                        'book.pdf', 'figure-block', 1, 'image', 'digest-b', 'image/png', 1),
                       ('asset-old-version', 'book.pdf', 'source-old', 'parser-v1',
                        'book.pdf', 'figure-block', 0, 'image', 'digest-c', 'image/png', 1)"""
            )
    finally:
        store.close()

    response = await client.post(
        "/internal/lib/search",
        headers={"Authorization": "Bearer synthetic-service-token"},
        json={
            "schema_version": "lib.search.v2",
            "library_ids": ["synthetic-book"],
            "plan": {
                "question": "evidence",
                "keyword_queries": [{"query": "evidence", "lane": "synthetic"}],
                "vector_mode": "disabled",
            },
            "limit": 10,
        },
    )
    assert response.status_code == 200, response.text
    hits = {row["passage"]["chunk_id"]: row for row in response.json()["results"]}
    assert hits["chunk-with-figure"]["visual_asset_ids"] == [
        "asset-for-figure-first",
        "asset-for-figure-later",
    ]
    assert hits["chunk-without-figure"]["visual_asset_ids"] == []


async def test_keyword_search_filters_rows_before_recall_limit(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    store = LibraryStore.open(tmp_path, "synthetic-filtered-book")
    rows = [
        ("excluded-hit", "distinctive keyword evidence", 1),
        ("eligible-hit", "distinctive keyword evidence", 2),
    ]
    try:
        with store.transaction() as connection:
            connection.execute(
                "INSERT INTO library_documents(document_key, vector_enabled) VALUES (?, 0)",
                ("book.pdf",),
            )
            for chunk_id, text, index in rows:
                connection.execute(
                    """INSERT INTO chunks(
                           id, document_key, source_digest, file_name, page_index, page,
                           locator_kind, content, search_view
                       ) VALUES (?, 'book.pdf', 'source-v1', 'book.pdf', ?, ?, 'page', ?, ?)""",
                    (index, index - 1, index, text, text),
                )
                connection.execute(
                    """INSERT INTO library_passages(
                           chunk_id, internal_chunk_id, document_key, row_id,
                           content_fingerprint, vector_pending
                       ) VALUES (?, ?, 'book.pdf', ?, ?, 0)""",
                    (chunk_id, index, index, content_fingerprint(text)),
                )
                connection.execute(
                    "INSERT INTO chunks_fts(rowid, search_text, document_key) VALUES (?, ?, ?)",
                    (index, text, "book.pdf"),
                )
    finally:
        store.close()

    response = await client.post(
        "/internal/lib/search",
        headers={"Authorization": "Bearer synthetic-service-token"},
        json={
            "schema_version": "lib.search.v2",
            "library_ids": ["synthetic-filtered-book"],
            "plan": {
                "question": "distinctive keyword",
                "keyword_queries": [
                    {"query": "distinctive keyword", "lane": "synthetic", "recall_count": 1}
                ],
                "vector_mode": "disabled",
                "keyword_candidate_cap": 1,
                "candidate_cap": 1,
            },
            "exclude_chunk_ids": ["excluded-hit"],
            "limit": 1,
        },
    )
    assert response.status_code == 200, response.text
    assert [row["passage"]["chunk_id"] for row in response.json()["results"]] == ["eligible-hit"]


async def test_backfill_fills_the_deficit_with_rows_that_pass_exclusions(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    store = LibraryStore.open(tmp_path, "synthetic-backfill-book")
    rows = [
        ("excluded-hit", "distinctive keyword evidence", 1),
        ("eligible-hit", "distinctive keyword evidence", 2),
    ]
    try:
        with store.transaction() as connection:
            connection.execute(
                "INSERT INTO library_documents(document_key, vector_enabled) VALUES (?, 0)",
                ("book.pdf",),
            )
            for chunk_id, text, index in rows:
                connection.execute(
                    """INSERT INTO chunks(
                           id, document_key, source_digest, file_name, page_index, page,
                           locator_kind, content, search_view
                       ) VALUES (?, 'book.pdf', 'source-v1', 'book.pdf', ?, ?, 'page', ?, ?)""",
                    (index, index - 1, index, text, text),
                )
                connection.execute(
                    """INSERT INTO library_passages(
                           chunk_id, internal_chunk_id, document_key, row_id,
                           content_fingerprint, vector_pending
                       ) VALUES (?, ?, 'book.pdf', ?, ?, 0)""",
                    (chunk_id, index, index, content_fingerprint(text)),
                )
                connection.execute(
                    "INSERT INTO chunks_fts(rowid, search_text, document_key) VALUES (?, ?, ?)",
                    (index, text, "book.pdf"),
                )
    finally:
        store.close()

    response = await client.post(
        "/internal/lib/search",
        headers={"Authorization": "Bearer synthetic-service-token"},
        json={
            "schema_version": "lib.search.v2",
            "library_ids": ["synthetic-backfill-book"],
            "plan": {
                "question": "distinctive keyword",
                "keyword_queries": [{"query": "absent", "lane": "synthetic", "recall_count": 1}],
                "in_scope_document_keys": ["in-scope.pdf"],
                "backfill": {
                    "minimum_candidates": 1,
                    "queries": [
                        {"query": "distinctive keyword", "lane": "wide", "recall_count": 5}
                    ],
                },
                "vector_mode": "disabled",
                "keyword_candidate_cap": 1,
                "candidate_cap": 1,
            },
            "exclude_chunk_ids": ["excluded-hit"],
            "limit": 1,
        },
    )
    assert response.status_code == 200, response.text
    assert [row["passage"]["chunk_id"] for row in response.json()["results"]] == ["eligible-hit"]


async def test_reserved_passages_all_survive_the_keyword_cap(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    store = LibraryStore.open(tmp_path, "synthetic-reserved-book")
    rows = [
        ("hit-a", "distinctive keyword evidence alpha", 1),
        ("hit-b", "distinctive keyword evidence beta", 2),
        ("reserved-1", "unrelated located passage one", 3),
        ("reserved-2", "unrelated located passage two", 4),
    ]
    try:
        with store.transaction() as connection:
            connection.execute(
                "INSERT INTO library_documents(document_key, vector_enabled) VALUES (?, 0)",
                ("book.pdf",),
            )
            for chunk_id, text, index in rows:
                connection.execute(
                    """INSERT INTO chunks(
                           id, document_key, source_digest, file_name, page_index, page,
                           locator_kind, content, search_view
                       ) VALUES (?, 'book.pdf', 'source-v1', 'book.pdf', ?, ?, 'page', ?, ?)""",
                    (index, index - 1, index, text, text),
                )
                connection.execute(
                    """INSERT INTO library_passages(
                           chunk_id, internal_chunk_id, document_key, row_id,
                           content_fingerprint, vector_pending
                       ) VALUES (?, ?, 'book.pdf', ?, ?, 0)""",
                    (chunk_id, index, index, content_fingerprint(text)),
                )
                connection.execute(
                    "INSERT INTO chunks_fts(rowid, search_text, document_key) VALUES (?, ?, ?)",
                    (index, text, "book.pdf"),
                )
    finally:
        store.close()

    query = {"query": "distinctive keyword", "lane": "synthetic", "recall_count": 2}
    response = await client.post(
        "/internal/lib/search",
        headers={"Authorization": "Bearer synthetic-service-token"},
        json={
            "schema_version": "lib.search.v2",
            "library_ids": ["synthetic-reserved-book"],
            "plan": {
                "question": "distinctive keyword",
                # Repeated queries rank both hits above the first reserved passage.
                "keyword_queries": [query, query, query],
                "reserved_chunk_ids": ["reserved-1", "reserved-2"],
                "vector_mode": "disabled",
                "keyword_candidate_cap": 3,
                "candidate_cap": 3,
            },
            "limit": 3,
        },
    )
    assert response.status_code == 200, response.text
    found = [row["passage"]["chunk_id"] for row in response.json()["results"]]
    assert len(found) == 3
    assert {"reserved-1", "reserved-2"} <= set(found)


@pytest.mark.parametrize(
    ("environment", "message"),
    [
        ({}, "LIBRARY_SEARCH_TOKEN must be configured"),
        (
            {"LIBRARY_SEARCH_TOKEN": "synthetic", "LIBRARY_SEARCH_WORKER_THREADS": "0"},
            "LIBRARY_SEARCH_WORKER_THREADS must be a positive integer",
        ),
        (
            {"LIBRARY_SEARCH_TOKEN": "synthetic", "LIBRARY_SEARCH_OMP_THREADS": "invalid"},
            "LIBRARY_SEARCH_OMP_THREADS must be a positive integer",
        ),
    ],
)
async def test_startup_rejects_missing_or_invalid_operator_config(
    monkeypatch: pytest.MonkeyPatch, environment: dict[str, str], message: str
) -> None:
    for key in (
        "LIBRARY_SEARCH_TOKEN",
        "LIBRARY_SEARCH_WORKER_THREADS",
        "LIBRARY_SEARCH_OMP_THREADS",
    ):
        monkeypatch.delenv(key, raising=False)
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(ValueError, match=message):
        async with app.router.lifespan_context(app):
            pass


async def test_blocking_work_does_not_block_health_and_pool_is_bounded(
    client: httpx.AsyncClient,
) -> None:
    runner = app.state.runner
    release = Event()
    saturated = Event()
    lock = Lock()
    active = 0
    maximum = 0
    timed_out: list[bool] = []

    def blocking_work() -> None:
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(maximum, active)
            if active == 2:
                saturated.set()
        # A worker that times out means health only answered after the pool drained.
        released = release.wait(timeout=5)
        with lock:
            active -= 1
            timed_out.append(not released)

    tasks = [asyncio.create_task(runner.run_blocking(blocking_work)) for _ in range(4)]
    assert await asyncio.to_thread(saturated.wait, 5)
    health = await client.get("/healthz")
    release.set()
    await asyncio.gather(*tasks)

    assert health.status_code == 200
    assert maximum == 2
    assert timed_out == [False] * 4


async def test_runner_returns_blocking_result(client: httpx.AsyncClient) -> None:
    assert await app.state.runner.run_blocking(lambda left, right: left + right, 4, 5) == 9


def _passage(chunk_id: str, text: str, ordinal: int = 0) -> dict[str, object]:
    return {
        "chunk_id": chunk_id,
        "text": text,
        "search_view": text,
        "page_index": 0,
        "source_digest": "synthetic-digest",
        "file_name": "synthetic.txt",
        "page": 1,
        "page_label": "1",
        "locator_kind": "page",
        "block_ids": [],
        "page_source": None,
        "alignment_score": None,
        "alignment_method": None,
        "reference_text": text,
        "section": None,
        "ordinal": ordinal,
        "metadata": {},
    }


async def test_document_writes_are_atomic_and_move_preserves_settings(
    client: httpx.AsyncClient,
) -> None:
    headers = {"Authorization": "Bearer synthetic-service-token"}
    added = await client.post(
        "/internal/lib/add_document",
        json={
            "schema_version": "lib.add_document.v1",
            "library_id": "source",
            "document_key": "doc-a",
            "vector_enabled": False,
            "passages": [_passage("chunk-a", "first synthetic passage")],
        },
        headers=headers,
    )
    assert added.status_code == 200
    assert added.json()["vector_backfill"] == "not_applicable"

    moved = await client.post(
        "/internal/lib/move_document",
        json={
            "schema_version": "lib.move_document.v1",
            "source_library_id": "source",
            "target_library_id": "target",
            "document_key": "doc-a",
        },
        headers=headers,
    )
    assert moved.status_code == 200
    assert moved.json()["moved"] is True

    removed = await client.post(
        "/internal/lib/remove_document",
        json={
            "schema_version": "lib.remove_document.v1",
            "library_id": "target",
            "document_key": "doc-a",
        },
        headers=headers,
    )
    assert removed.status_code == 200
    assert removed.json() == {
        "schema_version": "lib.remove_document.v1",
        "removed": True,
        "passage_count": 1,
    }


async def test_concurrent_adds_coalesce_one_http_backfill(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    requests: list[int] = []
    completed = asyncio.Event()

    async def embedding_server(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        header = await reader.readuntil(b"\r\n\r\n")
        length = int(
            next(
                line.split(b":", 1)[1]
                for line in header.split(b"\r\n")
                if line.lower().startswith(b"content-length:")
            )
        )
        payload = json.loads((await reader.readexactly(length)).decode())
        requests.append(len(payload["input"]))
        rows = [
            {"index": index, "embedding": [1.0] * 1024} for index in range(len(payload["input"]))
        ]
        body = json.dumps({"data": rows}).encode()
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
            + str(len(body)).encode()
            + b"\r\n\r\n"
            + body
        )
        await writer.drain()
        writer.close()
        await writer.wait_closed()
        completed.set()

    server = await asyncio.start_server(embedding_server, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setenv("LIBRARY_SEARCH_TOKEN", "synthetic-service-token")
    monkeypatch.setenv("LIBRARY_SEARCH_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LIBRARY_SEARCH_EMBED_URL", f"http://127.0.0.1:{port}/embed")
    monkeypatch.setenv("LIBRARY_SEARCH_API_KEY_ENV", "")
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://service.test") as client:
            headers = {"Authorization": "Bearer synthetic-service-token"}
            payloads = [
                {
                    "schema_version": "lib.add_document.v1",
                    "library_id": "shared",
                    "document_key": f"doc-{index}",
                    "vector_enabled": True,
                    "passages": [_passage(f"chunk-{index}", f"passage {index}")],
                }
                for index in range(3)
            ]
            responses = await asyncio.gather(
                *(
                    client.post("/internal/lib/add_document", json=payload, headers=headers)
                    for payload in payloads
                )
            )
            assert all(response.status_code == 200 for response in responses)
            await asyncio.wait_for(completed.wait(), 2)
            await app.state.backfill.close()
            store = LibraryRegistry(tmp_path).open("shared", create=False, read_only=True)
            try:
                assert requests == [3]
                assert (
                    store.connection.execute("SELECT count(*) FROM library_vectors").fetchone()[0]
                    == 3
                )
                assert (
                    store.connection.execute(
                        "SELECT count(*) FROM library_passages WHERE vector_pending=1"
                    ).fetchone()[0]
                    == 0
                )
            finally:
                store.close()
    server.close()
    await server.wait_closed()


async def test_read_passages_adjacent_and_document_fields(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    registry = LibraryRegistry(tmp_path)
    store = registry.open("shared")
    with store.transaction() as connection:
        connection.execute("INSERT INTO library_documents VALUES ('doc-a', 0)")
        for idx, (chunk, text, page, section) in enumerate(
            [("p-a", "first", 3, "Intro"), ("p-b", "middle", 4, "Body"), ("p-c", "last", 5, "End")]
        ):
            connection.execute(
                """INSERT INTO chunks(id, document_key, source_digest, file_name,
                       page_index, page, page_label, section, locator_kind, content,
                       block_ids, reference_text)
                   VALUES (?, 'doc-a', 'v1', 'synthetic.pdf', ?, ?, ?, ?, 'page', ?, '["b1"]', 'Fig. 1')""",
                (idx + 1, page, page + 10, f"label-{page}", section, text),
            )
            if idx == 0:
                connection.execute("UPDATE chunks SET block_ids='not-json' WHERE id=1")
            connection.execute(
                "INSERT INTO library_passages VALUES (?, ?, 'doc-a', ?, ?, 0)",
                (chunk, idx + 1, idx + 11, content_fingerprint(text)),
            )
    store.close()
    headers = {"Authorization": "Bearer synthetic-service-token"}
    response = await client.post(
        "/internal/lib/read",
        headers=headers,
        json={
            "schema_version": "lib.read.v1",
            "kind": "passages",
            "library_id": "shared",
            "limit": 10,
            "chunk_ids": ["p-b"],
            "include_adjacent": True,
        },
    )
    assert response.status_code == 200
    rows = response.json()["passages"]
    assert [row["passage"]["chunk_id"] for row in rows] == ["p-b", "p-a", "p-c"]
    assert rows[0]["passage"] == {
        "chunk_id": "p-b",
        "text": "middle",
        "page_index": 4,
        "source_digest": "v1",
        "file_name": "synthetic.pdf",
        "page": 14,
        "page_label": "label-4",
        "locator_kind": "page",
        "block_ids": ["b1"],
        "page_source": None,
        "alignment_score": None,
        "alignment_method": None,
        "reference_text": "Fig. 1",
        "section": "Body",
        "ordinal": 1,
        "metadata": {},
    }
    unlabelled = await client.post(
        "/internal/lib/read",
        headers={"Authorization": "Bearer synthetic-service-token"},
        json={
            "schema_version": "lib.read.v1",
            "kind": "passages",
            "limit": 2,
            "chunk_ids": ["p-a"],
        },
    )
    assert unlabelled.status_code == 200
    assert unlabelled.json()["passages"][0]["passage"]["chunk_id"] == "p-a"
    other = registry.open("other")
    with other.transaction() as connection:
        connection.execute("INSERT INTO library_documents VALUES ('doc-b', 0)")
        connection.execute(
            "INSERT INTO chunks(id, document_key, source_digest, file_name, locator_kind, content) "
            "VALUES (1, 'doc-b', 'v1', 'synthetic', 'page', 'other')"
        )
        connection.execute(
            "INSERT INTO library_passages VALUES ('p-z', 1, 'doc-b', 99, ?, 0)",
            (content_fingerprint("other"),),
        )
    other.close()
    across_labels = await client.post(
        "/internal/lib/read",
        headers={"Authorization": "Bearer synthetic-service-token"},
        json={
            "schema_version": "lib.read.v1",
            "kind": "passages",
            "limit": 4,
            "chunk_ids": ["p-z", "p-b"],
        },
    )
    assert [row["passage"]["chunk_id"] for row in across_labels.json()["passages"]] == [
        "p-z",
        "p-b",
    ]


async def test_read_document_passages_text_and_visual_blocks(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    registry = LibraryRegistry(tmp_path)
    store = registry.open("shared")
    with store.transaction() as connection:
        connection.execute("INSERT INTO library_documents VALUES ('doc-a', 0)")
        connection.execute(
            "INSERT INTO chunks(id, document_key, source_digest, file_name, page_index, "
            "locator_kind, content, section) VALUES (1, 'doc-a', 'v1', 'synthetic.pdf', 0, 'page', 'alpha', 'A')"
        )
        connection.execute(
            "INSERT INTO library_passages VALUES ('p-a', 1, 'doc-a', 1, ?, 0)",
            (content_fingerprint("alpha"),),
        )
        connection.execute(
            """INSERT INTO visual_blocks VALUES
               ('asset-a', 'doc-a', 'v1', 'parser-v1', 'synthetic.pdf', 'block-a', 0,
                'image', 0, 1, 'Figure one', 'context', '[0,1,2,3]', 'Fig. 1',
                'sha', 'image/png', 12)"""
        )
        connection.execute(
            "INSERT INTO visual_labels VALUES ('doc-a', 'v1', 'asset-a', 'block-a', 'figure', '1', 'Fig. 1', 0)"
        )
        connection.execute(
            "INSERT INTO visual_extras VALUES ('asset-a', 'doc-a', 'Bound', 'layout', 'above', "
            "0.5, 1, 'caption-a', 0, 0)"
        )
    store.close()
    headers = {"Authorization": "Bearer synthetic-service-token"}
    base = {
        "schema_version": "lib.read.v1",
        "library_id": "shared",
        "document_key": "doc-a",
        "limit": 10,
    }
    scanned = await client.post(
        "/internal/lib/read",
        headers=headers,
        json={**base, "kind": "document_passages"},
    )
    assert scanned.status_code == 200
    assert [row["passage"]["chunk_id"] for row in scanned.json()["passages"]] == ["p-a"]
    page = await client.post(
        "/internal/lib/read",
        headers=headers,
        json={
            **base,
            "kind": "document_passages",
            "source_digest": "v1",
            "page_index_start": 0,
            "page_index_end": 0,
            "section_contains": ["A"],
            "text_prefix_contains": ["alpha"],
        },
    )
    assert [row["passage"]["chunk_id"] for row in page.json()["passages"]] == ["p-a"]
    all_kinds = await client.post(
        "/internal/lib/read",
        headers=headers,
        json={**base, "kind": "document_passages", "source_digest": "v1"},
    )
    assert [row["passage"]["chunk_id"] for row in all_kinds.json()["passages"]] == ["p-a"]
    text = await client.post(
        "/internal/lib/read",
        headers=headers,
        json={**base, "kind": "document_text", "max_chars": 3},
    )
    assert text.json()["full_text"] == "alp"
    assert text.json()["truncated"] is True
    visual = await client.post(
        "/internal/lib/read",
        headers=headers,
        json={
            "schema_version": "lib.read.v1",
            "kind": "visual_blocks",
            "library_id": "shared",
            "limit": 10,
            "labels": [{"kind": "figure", "label_key": "1"}],
        },
    )
    assert visual.status_code == 200
    block = visual.json()["visual_blocks"][0]["visual"]
    assert block["bbox"] == [0, 1, 2, 3]
    assert block["labels"] == [
        {"kind": "figure", "label_key": "1", "label_display": "Fig. 1", "occurrence": 0}
    ]
    assert block["extras"]["bound_caption"] == "Bound"
    store = LibraryRegistry(tmp_path).open("shared")
    with store.transaction() as connection:
        connection.execute("UPDATE visual_blocks SET bbox_json='not-json' WHERE asset_id='asset-a'")
        connection.execute("UPDATE chunks SET block_ids='not-json' WHERE document_key='doc-a'")
    store.close()
    all_visuals = await client.post(
        "/internal/lib/read",
        headers=headers,
        json={
            "schema_version": "lib.read.v1",
            "kind": "visual_blocks",
            "library_id": "shared",
            "limit": 1,
            "document_keys": ["doc-a"],
            "page_index_start": 0,
            "page_index_end": 0,
            "exclude_front_matter": False,
            "offset": 0,
        },
    )
    assert all_visuals.status_code == 200
    assert len(all_visuals.json()["visual_blocks"]) == 1
    assert all_visuals.json()["visual_blocks"][0]["visual"]["bbox"] is None
    unscoped_visual = await client.post(
        "/internal/lib/read",
        headers=headers,
        json={"schema_version": "lib.read.v1", "kind": "visual_blocks", "limit": 10},
    )
    assert [row["visual"]["asset_id"] for row in unscoped_visual.json()["visual_blocks"]] == [
        "asset-a"
    ]


async def test_read_uses_service_document_id_after_import_renumbering(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    registry = LibraryRegistry(tmp_path)
    store = registry.open("shared")
    with store.transaction() as connection:
        connection.execute("INSERT INTO library_documents VALUES ('global-doc', 0)")
        connection.execute(
            "INSERT INTO chunks(id, document_key, source_digest, file_name, page_index, "
            "locator_kind, content, section) VALUES (1, 'legacy-doc', 'v1', 'synthetic.pdf', "
            "0, 'page', 'synthetic passage', 'Synthetic section')"
        )
        connection.execute(
            "INSERT INTO library_passages VALUES ('global-chunk', 1, 'global-doc', 71, ?, 0)",
            (content_fingerprint("synthetic passage"),),
        )
        connection.execute(
            """INSERT INTO visual_blocks VALUES
               ('asset-a', 'legacy-doc', 'v1', 'parser-v1', 'synthetic.pdf', 'block-a', 0,
                'image', 0, 1, 'Figure one', 'context', NULL, 'Fig. 1',
                'sha', 'image/png', 12)"""
        )
        connection.execute(
            "INSERT INTO visual_labels VALUES ('legacy-doc', 'v1', 'asset-a', 'block-a', "
            "'figure', '1', 'Fig. 1', 0)"
        )
    store.close()
    headers = {"Authorization": "Bearer synthetic-service-token"}
    passages = await client.post(
        "/internal/lib/read",
        headers=headers,
        json={
            "schema_version": "lib.read.v1",
            "kind": "document_passages",
            "library_id": "shared",
            "document_key": "global-doc",
            "limit": 10,
        },
    )
    assert passages.status_code == 200
    assert passages.json()["passages"][0]["row_id"] == 71
    assert passages.json()["passages"][0]["passage"]["chunk_id"] == "global-chunk"

    visuals = await client.post(
        "/internal/lib/read",
        headers=headers,
        json={
            "schema_version": "lib.read.v1",
            "kind": "visual_blocks",
            "library_id": "shared",
            "document_keys": ["global-doc"],
            "labels": [{"kind": "figure", "label_key": "1"}],
            "limit": 10,
        },
    )
    assert visuals.status_code == 200
    assert visuals.json()["visual_blocks"][0]["document_key"] == "global-doc"


async def test_document_registered_without_text_returns_document_not_found(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    store = LibraryRegistry(tmp_path).open("shared")
    store.register_document("empty-doc", False)
    store.close()
    response = await client.post(
        "/internal/lib/read",
        headers={"Authorization": "Bearer synthetic-service-token"},
        json={
            "schema_version": "lib.read.v1",
            "kind": "document_text",
            "library_id": "shared",
            "document_key": "empty-doc",
            "limit": 5,
            "max_chars": 20,
        },
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "document_not_found"


async def test_document_text_reads_one_selected_source_version(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    store = LibraryRegistry(tmp_path).open("shared")
    with store.transaction() as connection:
        connection.execute("INSERT INTO library_documents VALUES ('doc-a', 0)")
        for row_id, digest, text in (
            (1, "old-version", "old text"),
            (2, "new-version", "new text"),
        ):
            connection.execute(
                "INSERT INTO chunks(id, document_key, source_digest, file_name, locator_kind, content) "
                "VALUES (?, 'doc-a', ?, 'synthetic', 'page', ?)",
                (row_id, digest, text),
            )
    store.close()
    response = await client.post(
        "/internal/lib/read",
        headers={"Authorization": "Bearer synthetic-service-token"},
        json={
            "schema_version": "lib.read.v1",
            "kind": "document_text",
            "library_id": "shared",
            "document_key": "doc-a",
            "limit": 5,
            "max_chars": 100,
        },
    )
    assert response.status_code == 200
    assert response.json()["source_digest"] == "new-version"
    assert response.json()["full_text"] == "new text"


async def test_read_auth_ownership_and_documents_inventory(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    registry = LibraryRegistry(tmp_path)
    store = registry.open("owner")
    with store.transaction() as connection:
        connection.execute("INSERT INTO library_documents VALUES ('doc-a', 0)")
        for index, (digest, text) in enumerate(
            (("version-a", "first"), ("version-a", "second"), ("version-b", "replacement")), 1
        ):
            connection.execute(
                "INSERT INTO chunks(id, document_key, source_digest, file_name, locator_kind, content) "
                "VALUES (?, 'doc-a', ?, 'synthetic', 'page', ?)",
                (index, digest, text),
            )
            connection.execute(
                "INSERT INTO library_passages VALUES (?, ?, 'doc-a', ?, ?, 0)",
                (f"chunk-{index}", index, index, content_fingerprint(text)),
            )
    store.close()
    payload = {
        "schema_version": "lib.read.v1",
        "kind": "document_text",
        "library_id": "owner",
        "document_key": "other",
        "limit": 5,
        "max_chars": 20,
    }
    missing_auth = await client.post("/internal/lib/read", json=payload)
    assert missing_auth.status_code == 401
    wrong_owner = await client.post(
        "/internal/lib/read",
        json=payload,
        headers={"Authorization": "Bearer synthetic-service-token"},
    )
    assert wrong_owner.status_code == 404
    assert wrong_owner.json()["error"]["code"] == "document_not_found"
    inventory = await client.post(
        "/internal/lib/read",
        json={
            "schema_version": "lib.read.v1",
            "kind": "documents",
            "library_id": "owner",
            "limit": 10,
        },
        headers={"Authorization": "Bearer synthetic-service-token"},
    )
    assert inventory.status_code == 200
    assert inventory.json()["document_keys"] == ["doc-a"]
    assert inventory.json()["documents"] == [
        {
            "document_key": "doc-a",
            "versions": [
                {"source_digest": "version-a", "passage_count": 2},
                {"source_digest": "version-b", "passage_count": 1},
            ],
        }
    ]


async def test_documents_read_empty_and_missing_labels(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    headers = {"Authorization": "Bearer synthetic-service-token"}
    empty_store = LibraryRegistry(tmp_path).open("empty")
    empty_store.close()

    empty = await client.post(
        "/internal/lib/read",
        json={
            "schema_version": "lib.read.v1",
            "kind": "documents",
            "library_id": "empty",
            "limit": 10,
        },
        headers=headers,
    )
    assert empty.status_code == 200
    assert empty.json()["documents"] == []
    assert empty.json()["document_keys"] == []

    missing = await client.post(
        "/internal/lib/read",
        json={
            "schema_version": "lib.read.v1",
            "kind": "documents",
            "library_id": "missing",
            "limit": 10,
        },
        headers=headers,
    )
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "library_not_found"


async def test_documents_read_by_key_without_label_and_wrong_label_ownership(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    registry = LibraryRegistry(tmp_path)
    store = registry.open("actual")
    with store.transaction() as connection:
        connection.execute("INSERT INTO library_documents VALUES ('doc-a', 0)")
        connection.execute(
            "INSERT INTO chunks(id, document_key, source_digest, file_name, locator_kind, content) "
            "VALUES (1, 'doc-a', 'version-a', 'synthetic', 'page', 'text')"
        )
        connection.execute(
            "INSERT INTO library_passages VALUES ('chunk-a', 1, 'doc-a', 1, ?, 0)",
            (content_fingerprint("text"),),
        )
    store.close()
    headers = {"Authorization": "Bearer synthetic-service-token"}

    unlabelled = await client.post(
        "/internal/lib/read",
        json={"schema_version": "lib.read.v1", "kind": "documents", "limit": 10},
        headers=headers,
    )
    assert unlabelled.status_code == 200
    assert unlabelled.json()["document_keys"] == ["doc-a"]

    wrong_label_store = registry.open("wrong")
    wrong_label_store.close()
    wrong_label = await client.post(
        "/internal/lib/read",
        json={
            "schema_version": "lib.read.v1",
            "kind": "document_passages",
            "library_id": "wrong",
            "document_key": "doc-a",
            "limit": 10,
        },
        headers=headers,
    )
    assert wrong_label.status_code == 404
    assert wrong_label.json()["error"]["code"] == "document_not_found"


async def test_label_mismatch_for_existing_passage_is_not_disclosed(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    registry = LibraryRegistry(tmp_path)
    store = registry.open("actual")
    with store.transaction() as connection:
        connection.execute("INSERT INTO library_documents VALUES ('doc-a', 0)")
        connection.execute(
            "INSERT INTO chunks(id, document_key, source_digest, file_name, locator_kind, content) "
            "VALUES (1, 'doc-a', 'v1', 'synthetic', 'page', 'text')"
        )
        connection.execute(
            "INSERT INTO library_passages VALUES ('known-passage', 1, 'doc-a', 1, ?, 0)",
            (content_fingerprint("text"),),
        )
    store.close()
    headers = {"Authorization": "Bearer synthetic-service-token"}
    payload = {
        "schema_version": "lib.read.v1",
        "kind": "passages",
        "library_id": "different",
        "limit": 2,
        "chunk_ids": ["known-passage"],
    }
    absent_label = await client.post("/internal/lib/read", headers=headers, json=payload)
    assert absent_label.status_code == 404
    assert absent_label.json()["error"]["code"] == "library_not_found"
    store = registry.open("different")
    store.close()
    mismatch = await client.post("/internal/lib/read", headers=headers, json=payload)
    assert mismatch.status_code == 404
    assert mismatch.json()["error"]["code"] == "document_not_found"


async def test_read_empty_and_missing_libraries_and_missing_passages(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    headers = {"Authorization": "Bearer synthetic-service-token"}
    empty = await client.post(
        "/internal/lib/read",
        headers=headers,
        json={
            "schema_version": "lib.read.v1",
            "kind": "passages",
            "library_id": "empty",
            "limit": 4,
            "chunk_ids": ["unknown"],
        },
    )
    assert empty.status_code == 404
    assert empty.json()["error"]["code"] == "library_not_found"
    store = LibraryRegistry(tmp_path).open("empty")
    store.close()
    missing_passage = await client.post(
        "/internal/lib/read",
        headers=headers,
        json={
            "schema_version": "lib.read.v1",
            "kind": "passages",
            "library_id": "empty",
            "limit": 4,
            "chunk_ids": ["unknown"],
        },
    )
    assert missing_passage.status_code == 200
    assert missing_passage.json()["missing_chunk_ids"] == ["unknown"]
    assert missing_passage.json()["passages"] == []
    unscoped = await client.post(
        "/internal/lib/read",
        headers=headers,
        json={
            "schema_version": "lib.read.v1",
            "kind": "passages",
            "limit": 2,
            "chunk_ids": ["unknown"],
        },
    )
    assert unscoped.status_code == 200
    assert unscoped.json()["missing_chunk_ids"] == ["unknown"]


async def test_document_passage_filters_direction_and_unknown_version(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    registry = LibraryRegistry(tmp_path)
    store = registry.open("shared")
    with store.transaction() as connection:
        connection.execute("INSERT INTO library_documents VALUES ('doc-a', 0)")
        for index, (text, section) in enumerate(
            [("one", "Intro"), ("exercise two", "Exercises"), ("three", "End")], 1
        ):
            connection.execute(
                "INSERT INTO chunks(id, document_key, source_digest, file_name, page_index, "
                "locator_kind, content, section) VALUES (?, 'doc-a', 'v1', 'synthetic', ?, 'page', ?, ?)",
                (index, index - 1, text, section),
            )
            connection.execute(
                "INSERT INTO library_passages VALUES (?, ?, 'doc-a', ?, ?, 0)",
                (f"p-{index}", index, index, content_fingerprint(text)),
            )
    store.close()
    headers = {"Authorization": "Bearer synthetic-service-token"}
    response = await client.post(
        "/internal/lib/read",
        headers=headers,
        json={
            "schema_version": "lib.read.v1",
            "kind": "document_passages",
            "library_id": "shared",
            "document_key": "doc-a",
            "limit": 2,
            "source_digest": "v1",
            "direction": "backward",
            "start_ordinal": 2,
            "section_contains": ["End", "Exercises"],
            "text_prefix_contains": ["three"],
        },
    )
    assert response.status_code == 200
    assert [row["passage"]["chunk_id"] for row in response.json()["passages"]] == ["p-3"]
    absent = await client.post(
        "/internal/lib/read",
        headers=headers,
        json={
            "schema_version": "lib.read.v1",
            "kind": "document_passages",
            "library_id": "shared",
            "document_key": "doc-a",
            "limit": 2,
            "source_digest": "missing-version",
        },
    )
    assert absent.status_code == 404
    assert absent.json()["error"]["code"] == "document_not_found"


async def test_read_invalid_fields_and_unknown_document_text_are_contract_errors(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    headers = {"Authorization": "Bearer synthetic-service-token"}
    mixed = await client.post(
        "/internal/lib/read",
        headers=headers,
        json={
            "schema_version": "lib.read.v1",
            "kind": "passages",
            "limit": 2,
            "chunk_ids": ["p"],
            "max_chars": 20,
        },
    )
    assert mixed.status_code == 400
    assert mixed.json()["error"]["code"] == "bad_request"
    store = LibraryRegistry(tmp_path).open("shared")
    store.close()
    missing = await client.post(
        "/internal/lib/read",
        headers=headers,
        json={
            "schema_version": "lib.read.v1",
            "kind": "document_text",
            "library_id": "shared",
            "document_key": "unknown",
            "limit": 2,
            "max_chars": 20,
        },
    )
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "document_not_found"


async def test_unlabelled_document_read_and_text_page_bounds(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    registry = LibraryRegistry(tmp_path)
    store = registry.open("shared")
    with store.transaction() as connection:
        connection.execute("INSERT INTO library_documents VALUES ('doc-a', 0)")
        for index, text in enumerate(("first", "second"), 1):
            connection.execute(
                "INSERT INTO chunks(id, document_key, source_digest, file_name, page_index, "
                "locator_kind, content) VALUES (?, 'doc-a', 'v1', 'synthetic', ?, 'page', ?)",
                (index, index - 1, text),
            )
    store.close()
    response = await client.post(
        "/internal/lib/read",
        headers={"Authorization": "Bearer synthetic-service-token"},
        json={
            "schema_version": "lib.read.v1",
            "kind": "document_text",
            "document_key": "doc-a",
            "limit": 3,
            "max_chars": 20,
            "page_index_start": 1,
            "page_index_end": 1,
        },
    )
    assert response.status_code == 200
    assert response.json()["full_text"] == "second"


def test_settings_defaults_are_operator_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LIBRARY_SEARCH_TOKEN", "synthetic")
    monkeypatch.delenv("LIBRARY_SEARCH_WORKER_THREADS", raising=False)
    monkeypatch.delenv("LIBRARY_SEARCH_OMP_THREADS", raising=False)
    assert Settings.from_environment().worker_threads == 4
    assert Settings.from_environment().omp_threads == 1


def test_settings_reject_non_integer_pool_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LIBRARY_SEARCH_TOKEN", "synthetic")
    monkeypatch.setenv("LIBRARY_SEARCH_WORKER_THREADS", "many")
    with pytest.raises(
        ValueError, match="LIBRARY_SEARCH_WORKER_THREADS must be a positive integer"
    ):
        Settings.from_environment()


def test_worker_exception_reaches_caller(client: httpx.AsyncClient) -> None:
    def fail() -> None:
        raise LookupError("synthetic failure")

    async def run() -> None:
        with pytest.raises(LookupError, match="synthetic failure"):
            await app.state.runner.run_blocking(fail)

    asyncio.run(run())


def test_generated_contracts_match_the_models(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["export_contracts.py", "--check"])
    with pytest.raises(SystemExit) as exit_code:
        runpy.run_path(str(Path(export_contracts.__file__)), run_name="__main__")
    assert exit_code.value.code == 0
