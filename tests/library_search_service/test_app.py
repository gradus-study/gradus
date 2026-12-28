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
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://service.test") as value:
            async with asyncio.timeout(3):
                while True:
                    response = await value.post(
                        "/internal/lib/status",
                        json={"schema_version": "lib.status.v1", "library_ids": []},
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
            json={"schema_version": "lib.status.v1", "library_ids": []},
            headers=headers,
        )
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
    entered = Event()
    lock = Lock()
    active = 0
    maximum = 0

    def blocking_work() -> None:
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(maximum, active)
            if active == 2:
                entered.set()
        release.wait(timeout=2)
        with lock:
            active -= 1

    tasks = [asyncio.create_task(runner.run_blocking(blocking_work)) for _ in range(4)]
    assert await asyncio.to_thread(entered.wait, 1)
    health = await client.get("/healthz")
    with lock:
        assert active == 2
    release.set()
    await asyncio.gather(*tasks)

    assert health.status_code == 200
    assert maximum == 2


async def test_runner_returns_blocking_result(client: httpx.AsyncClient) -> None:
    assert await app.state.runner.run_blocking(lambda left, right: left + right, 4, 5) == 9


def _passage(chunk_id: str, text: str, ordinal: int = 0) -> dict[str, object]:
    return {
        "chunk_id": chunk_id,
        "text": text,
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
