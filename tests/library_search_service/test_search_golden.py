"""Route-level parity against frozen synthetic retrieval requests."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from pathlib import Path
import re

import faiss
import httpx
import numpy as np
import pytest
import pytest_asyncio

from library_search_service.app import app
from library_search_service.contracts import (
    ExcludedPageRange,
    KeywordQuery,
    PassageInput,
    RankedPassage,
    RerankRequest,
    SearchPlan,
    SearchRequest,
    SearchResponse,
)
from library_search_service.model_client import ModelClient, ModelSettings, ModelUnavailable
from library_search_service.storage.library import LibraryStore, content_fingerprint
from library_search_service.storage.vectors import store_vector_parameters

HERE = Path(__file__).parents[1] / "fixtures" / "library_search_golden"
TOKEN = "synthetic-service-token"
WORD = re.compile(r"[a-z]+|[\u4e00-\u9fff]", re.I)


def _tokens(text: str) -> set[str]:
    return set(WORD.findall(text.casefold()))


def _vector(text: str) -> list[float]:
    raw = hashlib.shake_256(text.encode()).digest(1024)
    return [(value - 127.5) / 128 for value in raw]


class FakeModels:
    """Return deterministic model outputs and optionally fail one HTTP boundary."""

    def __init__(self) -> None:
        self.failure = ""
        self.requests: list[str] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        kind = request.url.path.rsplit("/", 1)[-1]
        self.requests.append(kind)
        if kind == self.failure:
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
        query = _tokens(body["query"])
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "index": index,
                        "relevance_score": round(
                            len(query & _tokens(text)) / max(1, len(query)), 6
                        ),
                    }
                    for index, text in enumerate(body["documents"])
                ]
            },
        )


def _array(value: dict) -> np.ndarray:
    return np.frombuffer(base64.b64decode(value["bytes"]), dtype=value["dtype"]).reshape(
        value["shape"]
    )


def _seed(root: Path) -> None:
    corpus = json.loads((HERE / "corpus.json").read_text(encoding="utf-8"))
    for label, library in corpus.items():
        store = LibraryStore.open(root, label)
        try:
            connection = store.connection
            with store.transaction():
                for row in library["chunks"]:
                    document = str(row["document_key"])
                    connection.execute(
                        "INSERT OR IGNORE INTO library_documents(document_key, vector_enabled) VALUES (?, 1)",
                        (document,),
                    )
                    columns = [
                        "id",
                        "document_key",
                        "source_digest",
                        "file_name",
                        "page_index",
                        "page",
                        "page_label",
                        "section",
                        "locator_kind",
                        "content",
                        "search_view",
                        "block_ids",
                        "page_source",
                        "alignment_score",
                        "alignment_method",
                        "reference_text",
                    ]
                    connection.execute(
                        f"INSERT INTO chunks ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
                        [row[name] for name in columns],
                    )
                    passage_id = row["public_chunk_id"]
                    connection.execute(
                        """INSERT INTO library_passages(
                               chunk_id, internal_chunk_id, document_key, row_id,
                               content_fingerprint, vector_pending
                           ) VALUES (?, ?, ?, ?, ?, 0)""",
                        (
                            passage_id,
                            row["id"],
                            document,
                            row["id"],
                            content_fingerprint(row["content"]),
                        ),
                    )
                for row_id, search_text, document_key in library["fts"]:
                    connection.execute(
                        "INSERT INTO chunks_fts(rowid, search_text, document_key) VALUES (?, ?, ?)",
                        (row_id, search_text, document_key),
                    )
                if "vectors" in library:
                    arrays = {name: _array(value) for name, value in library["vectors"].items()}
                    store_vector_parameters(
                        connection,
                        arrays["parameters"].shape[1],
                        "synthetic",
                        arrays["centroid"],
                        arrays["parameters"],
                    )
                    codes = arrays["codes"]
                    for position, (row_id, code) in enumerate(
                        zip(arrays["ids"], codes, strict=True)
                    ):
                        passage = connection.execute(
                            "SELECT chunk_id, content_fingerprint FROM library_passages WHERE internal_chunk_id=?",
                            (int(row_id),),
                        ).fetchone()
                        connection.execute(
                            "INSERT INTO library_vectors(row_id, chunk_id, content_fingerprint, code) VALUES (?, ?, ?, ?)",
                            (int(row_id), passage[0], passage[1], code.tobytes()),
                        )
                        connection.execute(
                            "INSERT INTO library_vector_order(row_id, position) VALUES (?, ?)",
                            (int(row_id), int(arrays["list_order"][position])),
                        )
        finally:
            store.close()


@pytest_asyncio.fixture
async def search_client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    _seed(tmp_path)
    monkeypatch.setenv("LIBRARY_SEARCH_TOKEN", TOKEN)
    monkeypatch.setenv("LIBRARY_SEARCH_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LIBRARY_SEARCH_EMBED_URL", "https://synthetic.invalid/embeddings")
    monkeypatch.setenv("LIBRARY_SEARCH_RERANK_URL", "https://synthetic.invalid/rerank")
    monkeypatch.setenv("LIBRARY_SEARCH_EMBED_MODEL", "synthetic")
    monkeypatch.setenv("LIBRARY_SEARCH_RERANK_MODEL", "synthetic")
    monkeypatch.setenv("LIBRARY_SEARCH_KEY_ENV", "")
    async with app.router.lifespan_context(app):
        models = FakeModels()
        app.state.search_executor.client = ModelClient(
            ModelSettings(
                embed_url="https://synthetic.invalid/embeddings",
                rerank_url="https://synthetic.invalid/rerank",
                embed_model="synthetic",
                rerank_model="synthetic",
                key_env="",
                attempts=1,
            ),
            transport=httpx.MockTransport(models.handle),
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://service.test") as client:
            yield client, models


def _request(stem: str) -> tuple[dict, SearchRequest]:
    golden = json.loads((HERE / f"{stem}.json").read_text(encoding="utf-8"))
    corpus = json.loads((HERE / "corpus.json").read_text(encoding="utf-8"))
    request, trace = golden["request"], golden["plan"]
    label, question = request["library"], request["question"]
    library = corpus["own" if label == "own" else label]
    by_internal = {row["id"]: row["public_chunk_id"] for row in library["chunks"]}
    by_query: dict[tuple[str, str | None], list[dict]] = {}
    for call in trace["keyword_calls"]:
        keys = json.dumps(call["document_keys"], sort_keys=True)
        by_query.setdefault((call["queries"][0], keys), []).append(call)

    row_scope = request.get("row_scope") or {}
    scoped = row_scope.get("documents")
    is_discipline = bool(request.get("discipline"))
    calls = trace["keyword_calls"]

    def keyword(query: str, keys: list[str] | None) -> KeywordQuery:
        call = by_query[(query, json.dumps(keys, sort_keys=True))].pop(0)
        return KeywordQuery(
            query=query,
            lane="backend",
            recall_count=100,
            document_keys=call["document_keys"],
            document_weights=call["doc_weights"],
        )

    primary_calls = [
        call for call in calls if not is_discipline or call["document_keys"] is not None
    ]
    query_order = trace.get("query_order") or [call["queries"][0] for call in primary_calls]
    primary_keys = (
        scoped or next(call["document_keys"] for call in primary_calls)
        if is_discipline
        else request.get("document_keys")
    )
    planned = [
        keyword(
            query,
            primary_keys
            if is_discipline
            else (
                request.get("document_keys")
                if request.get("document_keys")
                else (["copy.pdf", "notes.pdf"] if label == "own" else None)
            ),
        )
        for query in query_order
    ]
    backfill = None
    in_scope = None
    if is_discipline:
        in_scope = primary_keys
        backfill = {
            "minimum_candidates": 60,
            "queries": [keyword(query, None) for query in query_order],
        }
    reserved = [
        by_internal[identity]
        for identity in (trace.get("locator", {}).get("figure_locator", {}).get("chunk_ids") or [])
        if identity in by_internal
    ]
    exclude_pages = {
        key: [ExcludedPageRange(page_index_start=low, page_index_end=high) for low, high in ranges]
        for key, ranges in row_scope.get("exclude_pages", {}).items()
    }
    start = end = page_document = None
    if row_scope.get("page_bounds"):
        bounds = row_scope["page_bounds"]
        start, end, page_document = bounds["start"], bounds["end"], bounds["document_key"]
    additional = []
    if label == "own":
        for row in library["chunks"]:
            text = row["content"]
            if not any("\u4e00" <= character <= "\u9fff" for character in text):
                additional.append(row["public_chunk_id"])
    plan = SearchPlan(
        question=question,
        keyword_queries=planned,
        vector_mode="disabled" if label == "own" else "eligible_documents",
        reserved_chunk_ids=reserved,
        in_scope_document_keys=in_scope,
        backfill=backfill,
        candidate_cap=300 if label == "own" else 50,
        merge_mode="keyword_groups" if label == "own" else "hybrid",
        keyword_group_cap=20,
        additional_chunk_ids=additional,
    )
    payload = SearchRequest(
        schema_version="lib.search.v1",
        library_ids=[label],
        plan=plan,
        document_keys=request.get("document_keys")
        or (["copy.pdf", "notes.pdf"] if label == "own" else []),
        exclude_chunk_ids=request.get("exclude_chunk_ids", []),
        exclude_document_keys=row_scope.get("exclude_documents", []),
        required_document_keys=scoped,
        page_document_key=page_document,
        page_index_start=start,
        page_index_end=end,
        exclude_pages=exclude_pages,
        limit=request.get("top_k") or 100,
    )
    return golden, payload


@pytest.mark.parametrize(
    "stem",
    [
        "hybrid_zh",
        "hybrid_en",
        "document_scope",
        "page_scope",
        "exclusions",
        "discipline_backfill",
        "figure_locator",
        "or_fallback",
        "rerank_failure",
        "own_grouping",
    ],
)
@pytest.mark.asyncio
async def test_search_route_matches_golden_scenario(stem: str, search_client) -> None:
    client, models = search_client
    golden, payload = _request(stem)
    if golden["request"]["failure"] == "embeddings":
        models.failure = "embeddings"
    elif golden["request"]["failure"] == "rerank":
        models.failure = "rerank"
    response = await client.post(
        "/internal/lib/search",
        json=payload.model_dump(mode="json"),
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 200, response.text
    actual = SearchResponse.model_validate(response.json())
    assert [row.passage.chunk_id for row in actual.results] == [
        row["chunk_id"] for row in golden["sources"]
    ]
    assert (
        [row.match_score for row in actual.results]
        == pytest.approx([row["score"] for row in golden["sources"]], abs=1e-6, rel=0)
        if golden["sources"][0]["score"] is not None
        else all(row.match_score is None for row in actual.results)
    )


@pytest.mark.asyncio
async def test_attachment_rerank_route_matches_recorded_candidates(search_client) -> None:
    client, _models = search_client
    golden = json.loads((HERE / "attachment_candidates.json").read_text(encoding="utf-8"))
    corpus = json.loads((HERE / "corpus.json").read_text(encoding="utf-8"))["own"]["chunks"]
    by_text = {row["content"]: row for row in corpus}
    candidates = []
    for index, text in enumerate(golden["plan"]["rerank_calls"][0]["documents"]):
        row = by_text[text]
        chunk_id = f"attachment:a1:{row['page_index']}:0"
        candidates.append(
            RankedPassage(
                library_id="own",
                document_key="attachment:a1",
                passage=PassageInput(
                    chunk_id=chunk_id,
                    text=text,
                    page_index=row["page_index"],
                    source_digest=row["source_digest"],
                    file_name=row["file_name"],
                    page=row["page"],
                    page_label=row["page_label"],
                    locator_kind="page",
                    block_ids=[],
                    page_source=row["page_source"],
                    alignment_score=row["alignment_score"],
                    alignment_method=row["alignment_method"],
                    reference_text=row["reference_text"],
                    section=row["section"],
                    ordinal=index,
                    metadata={},
                ),
                visual_asset_ids=[],
                keyword_rank=None,
                vector_rank=None,
                match_score=None,
            )
        )
    request = RerankRequest(
        schema_version="lib.rerank.v1",
        query=golden["request"]["question"],
        passages=candidates,
    )
    response = await client.post(
        "/internal/lib/rerank",
        json=request.model_dump(mode="json"),
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 200, response.text
    results = response.json()["results"][: len(golden["sources"])]
    assert [row["passage"]["chunk_id"] for row in results] == [
        row["chunk_id"] for row in golden["sources"]
    ]
    assert [row["match_score"] for row in results] == pytest.approx(
        [row["score"] for row in golden["sources"]], abs=1e-6, rel=0
    )


@pytest.mark.asyncio
async def test_keyword_only_plan_still_uses_one_rerank(search_client) -> None:
    client, models = search_client
    _, payload = _request("hybrid_zh")
    payload.plan.vector_mode = "disabled"
    response = await client.post(
        "/internal/lib/search",
        json=payload.model_dump(mode="json"),
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 200
    result = SearchResponse.model_validate(response.json())
    assert all(row.match_score is not None for row in result.results)
    assert "embeddings" not in models.requests
    assert models.requests.count("rerank") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["embed_unavailable", "model_mismatch", "index_missing"])
async def test_vector_unavailable_still_reranks_keyword_results(reason: str, search_client) -> None:
    client, models = search_client
    executor = app.state.search_executor
    current = executor.client.config
    if reason == "index_missing":
        _, payload = _request("keyword_library")
        expected_code = "vector_index_missing"
        expected_library = "keywords"
    else:
        _, payload = _request("hybrid_zh")
        expected_library = "shared"
        if reason == "embed_unavailable":
            models.failure = "embeddings"
            expected_code = "vector_service_unavailable"
        else:
            expected_code = "vector_model_mismatch"
            executor.client.config = ModelSettings(
                embed_url=current.embed_url,
                rerank_url=current.rerank_url,
                embed_model="different-synthetic-model",
                rerank_model=current.rerank_model,
                key_env="",
                attempts=1,
            )
    try:
        response = await client.post(
            "/internal/lib/search",
            json=payload.model_dump(mode="json"),
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
    finally:
        executor.client.config = current
    assert response.status_code == 200, response.text
    result = SearchResponse.model_validate(response.json())
    assert [(item.stage, item.reason_code, item.library_id) for item in result.degradations] == [
        ("vector", expected_code, expected_library)
    ]
    assert result.results
    assert all(row.match_score is not None for row in result.results)
    scores = [row.match_score for row in result.results]
    assert scores == sorted(scores, reverse=True)
    assert models.requests.count("rerank") == 1


@pytest.mark.asyncio
async def test_rerank_failure_falls_back_to_keyword_order(search_client) -> None:
    client, models = search_client
    golden, payload = _request("vector_failure")
    models.failure = "rerank"
    response = await client.post(
        "/internal/lib/search",
        json=payload.model_dump(mode="json"),
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 200, response.text
    result = SearchResponse.model_validate(response.json())
    assert [(item.stage, item.reason_code) for item in result.degradations] == [
        ("rerank", "rerank_service_unavailable")
    ]
    assert [row.passage.chunk_id for row in result.results] == [
        row["chunk_id"] for row in golden["sources"]
    ]
    assert all(row.match_score is None for row in result.results)


@pytest.mark.asyncio
async def test_vector_and_rerank_failure_reports_both_degradations(search_client) -> None:
    client, models = search_client
    golden, payload = _request("vector_failure")
    executor = app.state.search_executor
    current = executor.client.config
    models.failure = "rerank"
    executor.client.config = ModelSettings(
        embed_url=current.embed_url,
        rerank_url=current.rerank_url,
        embed_model="different-synthetic-model",
        rerank_model=current.rerank_model,
        key_env="",
        attempts=1,
    )
    try:
        response = await client.post(
            "/internal/lib/search",
            json=payload.model_dump(mode="json"),
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
    finally:
        executor.client.config = current
    assert response.status_code == 200, response.text
    result = SearchResponse.model_validate(response.json())
    assert [(item.stage, item.reason_code) for item in result.degradations] == [
        ("vector", "vector_model_mismatch"),
        ("rerank", "rerank_service_unavailable"),
    ]
    assert [row.passage.chunk_id for row in result.results] == [
        row["chunk_id"] for row in golden["sources"]
    ]
    assert all(row.match_score is None for row in result.results)


@pytest.mark.asyncio
async def test_score_batches_run_concurrently(search_client) -> None:
    _client, _models = search_client
    executor = app.state.search_executor
    current_client = executor.client
    started = [asyncio.Event(), asyncio.Event()]

    async def rerank(_query: str, batch: list[dict]) -> list[dict]:
        tag = batch[0]["batch_id"]
        started[tag].set()
        await started[1 - tag].wait()
        return [dict(row, score=0.9 - tag * 0.1) for row in batch]

    class BarrierClient:
        config = ModelSettings(
            embed_url=current_client.config.embed_url,
            rerank_url=current_client.config.rerank_url,
            embed_model="synthetic",
            rerank_model="synthetic",
            key_env="",
            attempts=1,
            timeout=5.0,
        )

        def check_available(self, _kind: str | None = None) -> None:
            return None

        async def rerank(self, query: str, rows: list[dict]) -> list[dict]:
            return await rerank(query, rows)

    rows = [{"content": f"doc-{i}", "batch_id": 0 if i < 50 else 1} for i in range(60)]
    executor.client = BarrierClient()
    try:
        ranked, failed = await asyncio.wait_for(
            executor._score_batches("question", rows), timeout=5
        )
    finally:
        executor.client = current_client
    assert not failed
    assert len(ranked) == 60
    assert all(row["score"] is not None for row in ranked)


@pytest.mark.asyncio
async def test_score_batches_share_total_deadline(search_client) -> None:
    _client, _models = search_client
    executor = app.state.search_executor
    current_client = executor.client
    hung = asyncio.Event()

    class HangingBatchClient:
        config = ModelSettings(
            embed_url=current_client.config.embed_url,
            rerank_url=current_client.config.rerank_url,
            embed_model="synthetic",
            rerank_model="synthetic",
            key_env="",
            attempts=1,
            timeout=0.05,
        )

        def check_available(self, _kind: str | None = None) -> None:
            return None

        async def rerank(self, _query: str, batch: list[dict]) -> list[dict]:
            if batch[0]["batch_id"] == 1:
                await hung.wait()
            return [dict(row, score=0.8) for row in batch]

    rows = [{"content": f"doc-{i}", "batch_id": 0 if i < 50 else 1} for i in range(60)]
    executor.client = HangingBatchClient()
    try:
        ranked, failed = await asyncio.wait_for(
            executor._score_batches("question", rows), timeout=5
        )
    finally:
        executor.client = current_client
    assert failed
    scored = [row for row in ranked if row["batch_id"] == 0]
    unscored = [row for row in ranked if row["batch_id"] == 1]
    assert len(scored) == 50 and all(row["score"] == 0.8 for row in scored)
    assert len(unscored) == 10 and all(row["score"] is None for row in unscored)


@pytest.mark.asyncio
async def test_score_batches_empty_and_unavailable_rerank(search_client) -> None:
    _client, _models = search_client
    executor = app.state.search_executor
    current_client = executor.client

    class UnavailableClient:
        config = current_client.config

        def check_available(self, _kind: str | None = None) -> None:
            raise ModelUnavailable("rerank_url_invalid")

    assert await executor._score_batches("question", []) == ([], False)
    executor.client = UnavailableClient()
    try:
        ranked, failed = await executor._score_batches(
            "question", [{"content": "a"}, {"content": "b"}]
        )
    finally:
        executor.client = current_client
    assert failed
    assert [row["score"] for row in ranked] == [None, None]
    assert [row["content"] for row in ranked] == ["a", "b"]


@pytest.mark.asyncio
async def test_no_vector_enabled_documents_runs_keyword_then_rerank(
    search_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, models = search_client
    _, payload = _request("hybrid_zh")
    monkeypatch.setattr(
        "library_search_service.search.recall.vector_metadata",
        lambda *_args: (False, None),
    )
    response = await client.post(
        "/internal/lib/search",
        json=payload.model_dump(mode="json"),
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 200
    result = SearchResponse.model_validate(response.json())
    assert result.results and all(row.match_score is not None for row in result.results)
    assert "embeddings" not in models.requests


@pytest.mark.asyncio
async def test_own_group_rerank_failure_keeps_keyword_matched_groups(search_client) -> None:
    client, models = search_client
    _, payload = _request("own_grouping")
    models.failure = "rerank"
    response = await client.post(
        "/internal/lib/search",
        json=payload.model_dump(mode="json"),
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 200
    result = SearchResponse.model_validate(response.json())
    assert result.degradations[0].reason_code == "rerank_service_unavailable"
    assert result.results
    assert all(row.match_score is None for row in result.results)
