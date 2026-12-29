"""Behavioral tests for the 7 degradation scenarios and per-library logging."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
import pytest_asyncio

from library_search_service.app import app
from library_search_service.contracts import (
    PassageInput,
    RankedPassage,
    RerankRequest,
    RerankResponse,
    SearchRequest,
    SearchResponse,
)
from library_search_service.model_client import ModelClient, ModelSettings
from library_search_service.storage.library import (
    LibraryRegistry,
    LibraryStore,
    content_fingerprint,
)
from library_search_service.storage.tokenizer import tokenize
from library_search_service.storage.vectors import persist_backfill

TOKEN = "synthetic-service-token"
VECTOR_DIM = 1024
EMBED_MODEL = "synthetic-embed-model"
RERANK_MODEL = "synthetic-rerank-model"
DISTINCTIVE_QUESTION = "UNIQUEQUESTIONTOKEN99"
DISTINCTIVE_KEYWORD = "UNIQUEKEYWORDTOKEN88"


def _vector(text: str) -> list[float]:
    raw = hashlib.shake_256(text.encode("utf-8")).digest(VECTOR_DIM)
    vec = np.asarray([(value - 127.5) / 128.0 for value in raw], dtype=np.float32)
    norm = float(np.linalg.norm(vec)) or 1.0
    return (vec / norm).tolist()


async def _instant_sleep(_seconds: float) -> None:
    return None


class FakeModels:
    """Deterministic fake embed and rerank HTTP backend."""

    def __init__(self) -> None:
        self.failure = ""
        self.requests: list[str] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        kind = request.url.path.rsplit("/", 1)[-1]
        self.requests.append(kind)
        if kind in self.failure.split(","):
            return httpx.Response(503, json={"error": "synthetic failure"})
        body = json.loads(request.content)
        if kind == "embeddings":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"index": index, "embedding": _vector(text)}
                        for index, text in enumerate(body["input"])
                    ]
                },
            )
        docs = body["documents"]
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "index": index,
                        "relevance_score": round(max(0.1, 0.9 - index * 0.1), 6),
                    }
                    for index in range(len(docs))
                ]
            },
        )


def _insert_doc(
    store: LibraryStore,
    doc_key: str,
    rows: list[tuple[int, str, str, int]],
    *,
    vector_enabled: bool,
) -> None:
    with store.transaction() as connection:
        connection.execute(
            "INSERT INTO library_documents(document_key, vector_enabled) VALUES (?, ?)",
            (doc_key, int(vector_enabled)),
        )
        for internal_id, chunk_id, text, pending in rows:
            connection.execute(
                """INSERT INTO chunks(
                       id, document_key, source_digest, file_name, page_index, page,
                       page_label, section, locator_kind, content, search_view, block_ids,
                       page_source, alignment_score, alignment_method, reference_text
                   ) VALUES (?, ?, 'digest-v1', ?, ?, ?, '1', 'sec-1',
                             'page', ?, ?, '[]', 'pdf', 1.0, 'exact', ?)""",
                (
                    internal_id,
                    doc_key,
                    doc_key,
                    internal_id - 1,
                    internal_id,
                    text,
                    text,
                    text,
                ),
            )
            connection.execute(
                """INSERT INTO library_passages(
                       chunk_id, internal_chunk_id, document_key, row_id,
                       content_fingerprint, vector_pending
                   ) VALUES (?, ?, ?, ?, ?, ?)""",
                (chunk_id, internal_id, doc_key, internal_id, content_fingerprint(text), pending),
            )
            connection.execute(
                "INSERT INTO chunks_fts(rowid, search_text, document_key) VALUES (?, ?, ?)",
                (internal_id, " ".join(tokenize(text)), doc_key),
            )


def _seed_libraries(data_dir: Path) -> None:
    registry = LibraryRegistry(data_dir)

    unbuilt = registry.open("lib-unbuilt")
    _insert_doc(
        unbuilt,
        "doc-unbuilt.pdf",
        [(1, "u-1", f"{DISTINCTIVE_KEYWORD} synthetic alpha passage", 0)],
        vector_enabled=True,
    )
    unbuilt.close()

    backfilling = registry.open("lib-backfilling")
    _insert_doc(
        backfilling,
        "doc-ready.pdf",
        [(1, "b-ready", f"{DISTINCTIVE_KEYWORD} ready vector passage", 1)],
        vector_enabled=True,
    )
    pending_ready = backfilling.list_pending_passages()
    backfilling.close()
    persist_backfill(
        registry,
        "lib-backfilling",
        pending_ready,
        np.asarray([_vector(DISTINCTIVE_QUESTION)], dtype=np.float32),
        EMBED_MODEL,
    )
    backfilling = registry.open("lib-backfilling")
    _insert_doc(
        backfilling,
        "doc-pending.pdf",
        [(2, "b-pending", f"{DISTINCTIVE_KEYWORD} still pending passage", 1)],
        vector_enabled=True,
    )
    backfilling.close()

    corrupt = registry.open("lib-corrupt")
    _insert_doc(
        corrupt,
        "doc-corrupt.pdf",
        [(1, "c-1", f"{DISTINCTIVE_KEYWORD} corrupt index passage", 1)],
        vector_enabled=True,
    )
    pending_corrupt = corrupt.list_pending_passages()
    corrupt.close()
    persist_backfill(
        registry,
        "lib-corrupt",
        pending_corrupt,
        np.asarray([_vector("corrupt index passage")], dtype=np.float32),
        EMBED_MODEL,
    )
    corrupt = registry.open("lib-corrupt")
    with corrupt.transaction() as connection:
        connection.execute(
            "UPDATE library_vector_parameters SET centroid=? WHERE singleton=1", (b"bad",)
        )
    corrupt.close()

    unrelated = registry.open("lib-unrelated")
    _insert_doc(
        unrelated,
        "doc-unrelated.pdf",
        [(1, "o-1", "completely unrelated textbook chapter", 0)],
        vector_enabled=False,
    )
    unrelated.close()

    ready = registry.open("lib-ready")
    _insert_doc(
        ready,
        "doc-ready-only.pdf",
        [
            (1, "r-1", f"{DISTINCTIVE_KEYWORD} first ready passage", 1),
            (2, "r-2", f"{DISTINCTIVE_KEYWORD} second ready passage", 1),
        ],
        vector_enabled=True,
    )
    pending = ready.list_pending_passages()
    ready.close()
    persist_backfill(
        registry,
        "lib-ready",
        pending,
        np.asarray(
            [_vector(DISTINCTIVE_QUESTION), _vector("second ready passage")],
            dtype=np.float32,
        ),
        EMBED_MODEL,
    )


@pytest_asyncio.fixture
async def degradation_client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    _seed_libraries(tmp_path)
    monkeypatch.setenv("LIBRARY_SEARCH_TOKEN", TOKEN)
    monkeypatch.setenv("LIBRARY_SEARCH_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LIBRARY_SEARCH_WORKER_THREADS", "2")
    monkeypatch.setenv("LIBRARY_SEARCH_OMP_THREADS", "1")
    models = FakeModels()
    async with app.router.lifespan_context(app):
        await app.state.preload
        old_client = app.state.search_executor.client
        await old_client.aclose()
        app.state.search_executor.client = ModelClient(
            ModelSettings(
                embed_url="http://model.test/v1/embeddings",
                rerank_url="http://model.test/v1/rerank",
                embed_model=EMBED_MODEL,
                rerank_model=RERANK_MODEL,
                key_env="",
                attempts=1,
            ),
            transport=httpx.MockTransport(models.handle),
            sleep=_instant_sleep,
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://service.test") as client:
            yield client, models


def _search_payload(
    library_id: str,
    *,
    vector_mode: str = "eligible_documents",
    merge_mode: str = "hybrid",
) -> dict[str, Any]:
    return SearchRequest.model_validate(
        {
            "schema_version": "lib.search.v2",
            "library_ids": [library_id],
            "plan": {
                "question": DISTINCTIVE_QUESTION,
                "keyword_queries": [{"query": DISTINCTIVE_KEYWORD, "lane": "synthetic"}],
                "vector_mode": vector_mode,
                "merge_mode": merge_mode,
            },
            "limit": 10,
        }
    ).model_dump()


async def _post_search(client: httpx.AsyncClient, payload: dict[str, Any]) -> SearchResponse:
    response = await client.post(
        "/internal/lib/search",
        headers={"Authorization": f"Bearer {TOKEN}"},
        json=payload,
    )
    assert response.status_code == 200, response.text
    return SearchResponse.model_validate(response.json())


def _assert_no_query_leaked(caplog: pytest.LogCaptureFixture) -> None:
    assert DISTINCTIVE_QUESTION not in caplog.text
    assert DISTINCTIVE_KEYWORD not in caplog.text
    for record in caplog.records:
        rendered = record.getMessage()
        assert DISTINCTIVE_QUESTION not in rendered
        assert DISTINCTIVE_KEYWORD not in rendered
        assert all(DISTINCTIVE_QUESTION not in str(arg) for arg in (record.args or ()))
        assert all(DISTINCTIVE_KEYWORD not in str(arg) for arg in (record.args or ()))


@pytest.mark.no_account
@pytest.mark.asyncio
async def test_unbuilt_vector_index_degrades_with_log(
    degradation_client, caplog: pytest.LogCaptureFixture
) -> None:
    client, _models = degradation_client
    caplog.set_level(logging.WARNING, logger="library_search_service.search")
    result = await _post_search(client, _search_payload("lib-unbuilt"))
    assert result.results
    assert all(row.match_score is not None for row in result.results)
    assert all(row.vector_rank is None for row in result.results)
    assert [(d.stage, d.reason_code, d.library_id, d.behavior) for d in result.degradations] == [
        ("vector", "vector_index_missing", "lib-unbuilt", "keyword_and_rerank")
    ]
    assert "lib-unbuilt" in caplog.text
    assert "vector_index_missing" in caplog.text
    _assert_no_query_leaked(caplog)


@pytest.mark.no_account
@pytest.mark.asyncio
async def test_backfilling_keeps_vector_recall_without_whole_library_degradation(
    degradation_client, caplog: pytest.LogCaptureFixture
) -> None:
    client, _models = degradation_client
    caplog.set_level(logging.WARNING, logger="library_search_service.search")
    result = await _post_search(client, _search_payload("lib-backfilling"))
    by_id = {row.passage.chunk_id: row for row in result.results}
    assert set(by_id) == {"b-ready", "b-pending"}
    assert by_id["b-ready"].vector_rank is not None
    assert by_id["b-pending"].keyword_rank is not None
    assert by_id["b-pending"].vector_rank is None
    assert all(row.match_score is not None for row in result.results)
    assert result.degradations == []
    assert [r for r in caplog.records if r.name == "library_search_service.search"] == []


@pytest.mark.no_account
@pytest.mark.asyncio
async def test_corrupt_vector_index_degrades_with_log(
    degradation_client, caplog: pytest.LogCaptureFixture
) -> None:
    client, _models = degradation_client
    caplog.set_level(logging.WARNING, logger="library_search_service.search")
    result = await _post_search(client, _search_payload("lib-corrupt"))
    assert result.results
    assert all(row.match_score is not None for row in result.results)
    assert all(row.vector_rank is None for row in result.results)
    assert [(d.stage, d.reason_code, d.library_id, d.behavior) for d in result.degradations] == [
        ("vector", "vector_index_corrupt", "lib-corrupt", "keyword_and_rerank")
    ]
    assert "lib-corrupt" in caplog.text
    assert "vector_index_corrupt" in caplog.text
    _assert_no_query_leaked(caplog)


@pytest.mark.no_account
@pytest.mark.asyncio
async def test_model_mismatch_degrades_with_log(
    degradation_client, caplog: pytest.LogCaptureFixture
) -> None:
    client, _models = degradation_client
    executor = app.state.search_executor
    current = executor.client.config
    executor.client.config = ModelSettings(
        embed_url=current.embed_url,
        rerank_url=current.rerank_url,
        embed_model="other-embed-model",
        rerank_model=current.rerank_model,
        key_env="",
        attempts=1,
    )
    caplog.set_level(logging.WARNING, logger="library_search_service.search")
    try:
        result = await _post_search(client, _search_payload("lib-ready"))
    finally:
        executor.client.config = current
    assert result.results
    assert all(row.match_score is not None for row in result.results)
    assert all(row.vector_rank is None for row in result.results)
    assert [(d.stage, d.reason_code, d.library_id, d.behavior) for d in result.degradations] == [
        ("vector", "vector_model_mismatch", "lib-ready", "keyword_and_rerank")
    ]
    assert "lib-ready" in caplog.text
    assert "vector_model_mismatch" in caplog.text
    _assert_no_query_leaked(caplog)


@pytest.mark.no_account
@pytest.mark.asyncio
async def test_embed_service_unavailable_degrades_with_log(
    degradation_client, caplog: pytest.LogCaptureFixture
) -> None:
    client, models = degradation_client
    models.failure = "embeddings"
    caplog.set_level(logging.WARNING, logger="library_search_service.search")
    result = await _post_search(client, _search_payload("lib-ready"))
    assert result.results
    assert all(row.match_score is not None for row in result.results)
    assert all(row.vector_rank is None for row in result.results)
    assert [(d.stage, d.reason_code, d.library_id, d.behavior) for d in result.degradations] == [
        ("vector", "vector_service_unavailable", "lib-ready", "keyword_and_rerank")
    ]
    assert "lib-ready" in caplog.text
    assert "vector_service_unavailable" in caplog.text
    _assert_no_query_leaked(caplog)


@pytest.mark.no_account
@pytest.mark.asyncio
async def test_vector_and_rerank_unavailable_reports_keyword_only_for_both(
    degradation_client,
) -> None:
    client, models = degradation_client
    models.failure = "embeddings,rerank"
    result = await _post_search(client, _search_payload("lib-ready"))
    assert result.results
    assert all(row.match_score is None for row in result.results)
    assert [(d.stage, d.reason_code, d.library_id, d.behavior) for d in result.degradations] == [
        ("vector", "vector_service_unavailable", "lib-ready", "keyword_only"),
        ("rerank", "rerank_service_unavailable", None, "keyword_only"),
    ]


@pytest.mark.no_account
@pytest.mark.asyncio
async def test_loading_state_degrades_with_log(
    degradation_client, caplog: pytest.LogCaptureFixture
) -> None:
    client, _models = degradation_client
    manager = app.state.search_executor.manager
    caplog.set_level(logging.WARNING, logger="library_search_service.search")
    manager._loading = True
    try:
        result = await _post_search(client, _search_payload("lib-ready"))
    finally:
        manager._loading = False
    assert result.results
    assert all(row.match_score is not None for row in result.results)
    assert all(row.vector_rank is None for row in result.results)
    assert [(d.stage, d.reason_code, d.library_id, d.behavior) for d in result.degradations] == [
        ("vector", "service_loading", "lib-ready", "keyword_and_rerank")
    ]
    assert "lib-ready" in caplog.text
    assert "service_loading" in caplog.text
    _assert_no_query_leaked(caplog)


@pytest.mark.no_account
@pytest.mark.asyncio
async def test_rerank_unavailable_falls_back_to_keyword_order_and_logs(
    degradation_client, caplog: pytest.LogCaptureFixture
) -> None:
    client, models = degradation_client
    models.failure = "rerank"
    caplog.set_level(logging.WARNING, logger="library_search_service.search")
    result = await _post_search(client, _search_payload("lib-ready"))
    assert result.results
    assert all(row.match_score is None for row in result.results)
    assert [(d.stage, d.reason_code, d.library_id, d.behavior) for d in result.degradations] == [
        ("rerank", "rerank_service_unavailable", None, "keyword_only")
    ]
    assert "lib-ready" in caplog.text
    assert "rerank_service_unavailable" in caplog.text
    _assert_no_query_leaked(caplog)


@pytest.mark.no_account
@pytest.mark.asyncio
async def test_groups_rerank_unavailable_logs_library_id_without_query(
    degradation_client, caplog: pytest.LogCaptureFixture
) -> None:
    client, models = degradation_client
    models.failure = "rerank"
    caplog.set_level(logging.WARNING, logger="library_search_service.search")
    result = await _post_search(
        client, _search_payload("lib-ready", vector_mode="disabled", merge_mode="keyword_groups")
    )
    assert result.results
    assert all(row.match_score is None for row in result.results)
    assert [(d.stage, d.reason_code, d.library_id) for d in result.degradations] == [
        ("rerank", "rerank_service_unavailable", None)
    ]
    assert "lib-ready" in caplog.text
    assert "rerank_service_unavailable" in caplog.text
    _assert_no_query_leaked(caplog)


@pytest.mark.no_account
@pytest.mark.asyncio
async def test_rerank_endpoint_failure_logs_none_without_query(
    degradation_client, caplog: pytest.LogCaptureFixture
) -> None:
    client, models = degradation_client
    models.failure = "rerank"
    payload = RerankRequest(
        schema_version="lib.rerank.v1",
        query=DISTINCTIVE_QUESTION,
        passages=[
            RankedPassage(
                library_id="lib-ready",
                document_key="doc-ready-only.pdf",
                passage=PassageInput(
                    chunk_id="r-1",
                    text=f"{DISTINCTIVE_KEYWORD} text",
                    page_index=0,
                    source_digest="digest-v1",
                    file_name="doc-ready-only.pdf",
                    page=1,
                    page_label="1",
                    locator_kind="page",
                    block_ids=[],
                    page_source="pdf",
                    alignment_score=1.0,
                    alignment_method="exact",
                    reference_text="",
                    section="sec-1",
                    ordinal=0,
                    metadata={},
                ),
                visual_asset_ids=[],
                keyword_rank=1,
                vector_rank=None,
                match_score=None,
            )
        ],
    ).model_dump()
    caplog.set_level(logging.WARNING, logger="library_search_service.search")
    response = await client.post(
        "/internal/lib/rerank",
        headers={"Authorization": f"Bearer {TOKEN}"},
        json=payload,
    )
    assert response.status_code == 200, response.text
    parsed = RerankResponse.model_validate(response.json())
    assert parsed.degradation is not None
    assert parsed.degradation.reason_code == "rerank_service_unavailable"
    assert "<none>" in caplog.text
    assert "rerank_service_unavailable" in caplog.text
    _assert_no_query_leaked(caplog)


@pytest.mark.no_account
@pytest.mark.asyncio
async def test_multi_library_rerank_failure_logs_only_contributing_library(
    degradation_client, caplog: pytest.LogCaptureFixture
) -> None:
    client, models = degradation_client
    models.failure = "rerank"
    payload = SearchRequest.model_validate(
        {
            "schema_version": "lib.search.v2",
            "library_ids": ["lib-ready", "lib-unrelated"],
            "plan": {
                "question": DISTINCTIVE_QUESTION,
                "keyword_queries": [{"query": DISTINCTIVE_KEYWORD, "lane": "synthetic"}],
                "vector_mode": "disabled",
            },
            "limit": 10,
        }
    ).model_dump()
    caplog.set_level(logging.WARNING, logger="library_search_service.search")
    result = await _post_search(client, payload)
    assert result.results
    assert all(row.match_score is None for row in result.results)
    assert [(d.stage, d.reason_code, d.library_id) for d in result.degradations] == [
        ("rerank", "rerank_service_unavailable", None)
    ]
    search_logs = [
        record.getMessage()
        for record in caplog.records
        if record.name == "library_search_service.search"
    ]
    assert len(search_logs) == 1
    assert "lib-ready" in search_logs[0]
    assert "lib-unrelated" not in search_logs[0]
    assert "rerank_service_unavailable" in search_logs[0]
    _assert_no_query_leaked(caplog)
