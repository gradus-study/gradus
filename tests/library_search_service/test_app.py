"""Behavioral tests for the library search HTTP application."""

from __future__ import annotations

import asyncio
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
from library_search_service.storage.library import LibraryStore, content_fingerprint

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
            yield value


async def test_health_is_public_and_status_requires_bearer(client: httpx.AsyncClient) -> None:
    health = await client.get("/healthz")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}

    for headers in ({}, {"Authorization": "Bearer wrong-token"}):
        response = await client.post("/internal/lib/status", json={}, headers=headers)
        assert response.status_code == 401
        assert ErrorEnvelope.model_validate(response.json()).error.code == "unauthorized"


async def test_status_with_token_returns_valid_contract(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/internal/lib/status",
        json={"schema_version": "lib.status.v1", "library_ids": []},
        headers={"Authorization": "Bearer synthetic-service-token"},
    )
    assert response.status_code == 200
    payload = StatusResponse.model_validate(response.json())
    assert payload.service_state == "ready"
    assert payload.libraries == []
    assert payload.contract_versions["status"] == "lib.status.v1"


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
                json={"schema_version": "lib.status.v1", "library_ids": []},
                headers=headers,
            )
            assert StatusResponse.model_validate(loading.json()).service_state == "loading"
            release.set()
            assert await asyncio.to_thread(finished.wait, 1)
            ready = await value.post(
                "/internal/lib/status",
                json={"schema_version": "lib.status.v1", "library_ids": []},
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
            "schema_version": "lib.search.v1",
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
            "schema_version": "lib.search.v1",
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
            "schema_version": "lib.search.v1",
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
            "schema_version": "lib.search.v1",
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
