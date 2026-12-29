"""Route-level property tests for library search, fusion, scope, grouping, and backfill."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import re

import httpx
import numpy as np
import pytest
import pytest_asyncio

from library_search_service.app import app
from library_search_service.contracts import (
    DisciplineBackfill,
    ExcludedPageRange,
    KeywordQuery,
    SearchPlan,
    SearchRequest,
    SearchResponse,
)
from library_search_service.model_client import ModelClient, ModelSettings, ModelUnavailable
from library_search_service.storage.library import LibraryStore, content_fingerprint
from library_search_service.storage.tokenizer import tokenize
from library_search_service.storage.vectors import store_vector_parameters

TOKEN = "synthetic-service-token"
WORD = re.compile(r"[a-z]+|[\u4e00-\u9fff]", re.I)
VECTOR_DIM = 1024


def _tokens(text: str) -> set[str]:
    return set(WORD.findall(text.casefold()))


def _vector(text: str) -> list[float]:
    raw = hashlib.shake_256(text.encode("utf-8")).digest(VECTOR_DIM)
    vec = np.asarray([(value - 127.5) / 128.0 for value in raw], dtype=np.float32)
    norm = float(np.linalg.norm(vec)) or 1.0
    return (vec / norm).tolist()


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


def _passage(
    internal_id: int,
    chunk_id: str,
    document_key: str,
    page_index: int,
    content: str,
    section: str = "s1",
) -> dict[str, object]:
    return {
        "id": internal_id,
        "public_chunk_id": chunk_id,
        "document_key": document_key,
        "source_digest": f"digest-{document_key}",
        "file_name": document_key,
        "page_index": page_index,
        "page": page_index + 1,
        "page_label": str(page_index + 1),
        "section": section,
        "locator_kind": "page",
        "content": content,
        "search_view": content,
        "block_ids": "[]",
        "page_source": "pdf",
        "alignment_score": 1.0,
        "alignment_method": "exact",
        "reference_text": content,
    }


def _corpus() -> dict[str, dict[str, object]]:
    shared_chunks = [
        _passage(1, "s-a0", "doc_a.pdf", 0, "梯度下降 用于 优化 线性回归 损失函数", "sec-1"),
        _passage(2, "s-a1", "doc_a.pdf", 1, "梯度下降 学习率 决定 步长 收敛 速度", "sec-1"),
        _passage(
            3, "s-a2", "doc_a.pdf", 2, "gradient descent updates model weights iteratively", "sec-2"
        ),
        _passage(4, "s-a3", "doc_a.pdf", 3, "Figure 1 shows the loss curve flattening", "fig-1"),
        _passage(5, "s-b0", "doc_b.pdf", 0, "梯度下降 梯度下降 动量 加速 收敛 过程", "sec-b"),
        _passage(6, "s-b1", "doc_b.pdf", 1, "梯度下降 随机 批次 更新 参数", "sec-b"),
        _passage(
            7, "s-b2", "doc_b.pdf", 2, "gradient descent with momentum reduces oscillation", "sec-b"
        ),
        _passage(8, "s-c0", "doc_c.pdf", 0, "梯度下降 归一化 特征 提升 稳定", "sec-c"),
        _passage(9, "s-c1", "doc_c.pdf", 1, "梯度下降 正则化 防止 过拟合", "sec-c"),
        _passage(10, "s-c2", "doc_c.pdf", 2, "梯度下降 二阶 牛顿法 对比 分析", "sec-c"),
        _passage(11, "s-d0", "doc_d.pdf", 0, "无关 主题 植物 光合作用 叶绿体", "other"),
    ]
    keyword_chunks = [
        _passage(1, "k-0", "kw_doc.pdf", 0, "梯度下降 基础 定义 与 推导"),
        _passage(2, "k-1", "kw_doc.pdf", 1, "梯度下降 收敛 条件 分析"),
    ]
    own_chunks = [
        _passage(1, "o-copy-0", "copy.pdf", 0, "梯度下降 核心 笔记 摘要"),
        _passage(2, "o-notes-0", "notes.pdf", 0, "梯度下降 核心 笔记 摘要"),
        _passage(3, "o-notes-1", "notes.pdf", 1, "学习率 衰减 策略 总结"),
        _passage(4, "o-en-0", "notes.pdf", 2, "additional English reference note"),
    ]
    return {
        "shared": {"chunks": shared_chunks, "vectors": True},
        "keywords": {"chunks": keyword_chunks, "vectors": False},
        "own": {"chunks": own_chunks, "vectors": False},
    }


def _seed(root: Path) -> None:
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
    for label, library in _corpus().items():
        chunks = library["chunks"]
        store = LibraryStore.open(root, label)
        try:
            connection = store.connection
            with store.transaction():
                for row in chunks:
                    document = str(row["document_key"])
                    connection.execute(
                        "INSERT OR IGNORE INTO library_documents(document_key, vector_enabled) VALUES (?, 1)",
                        (document,),
                    )
                    connection.execute(
                        f"INSERT INTO chunks ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
                        [row[name] for name in columns],
                    )
                    content = str(row["content"])
                    connection.execute(
                        """INSERT INTO library_passages(
                               chunk_id, internal_chunk_id, document_key, row_id,
                               content_fingerprint, vector_pending
                           ) VALUES (?, ?, ?, ?, ?, 0)""",
                        (
                            row["public_chunk_id"],
                            row["id"],
                            document,
                            row["id"],
                            content_fingerprint(content),
                        ),
                    )
                    search_text = " ".join(tokenize(content))
                    connection.execute(
                        "INSERT INTO chunks_fts(rowid, search_text, document_key) VALUES (?, ?, ?)",
                        (row["id"], search_text, document),
                    )
                if library["vectors"]:
                    embeddings = np.asarray(
                        [_vector(str(row["content"])) for row in chunks], dtype=np.float32
                    )
                    centroid = np.zeros(VECTOR_DIM, dtype=np.float32)
                    minima = embeddings.min(axis=0).astype(np.float32)
                    ranges = (embeddings.max(axis=0) - minima).astype(np.float32)
                    ranges[ranges == 0] = 1.0
                    store_vector_parameters(
                        connection,
                        VECTOR_DIM,
                        "synthetic",
                        centroid,
                        np.vstack((minima, ranges)),
                    )
                    codes = np.clip(
                        np.rint((embeddings - centroid - minima) / ranges * 255), 0, 255
                    ).astype(np.uint8)
                    for position, (row, code) in enumerate(zip(chunks, codes, strict=True)):
                        content = str(row["content"])
                        connection.execute(
                            "INSERT INTO library_vectors(row_id, chunk_id, content_fingerprint, code) VALUES (?, ?, ?, ?)",
                            (
                                int(row["id"]),
                                row["public_chunk_id"],
                                content_fingerprint(content),
                                code.tobytes(),
                            ),
                        )
                        connection.execute(
                            "INSERT INTO library_vector_order(row_id, position) VALUES (?, ?)",
                            (int(row["id"]), position),
                        )
        finally:
            store.close()


def _search_request(
    library_id: str = "shared",
    question: str = "梯度下降",
    queries: list[KeywordQuery] | None = None,
    **kwargs,
) -> SearchRequest:
    plan_kwargs = {}
    request_kwargs = {}
    plan_fields = set(SearchPlan.model_fields)
    for key, value in kwargs.items():
        if key in plan_fields:
            plan_kwargs[key] = value
        else:
            request_kwargs[key] = value
    plan = SearchPlan(
        question=question,
        keyword_queries=queries or [KeywordQuery(query=question, lane="backend", recall_count=20)],
        **plan_kwargs,
    )
    return SearchRequest(
        schema_version="lib.search.v1",
        library_ids=[library_id],
        plan=plan,
        **request_kwargs,
    )


async def _post_search(client: httpx.AsyncClient, payload: SearchRequest) -> SearchResponse:
    response = await client.post(
        "/internal/lib/search",
        json=payload.model_dump(mode="json"),
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 200, response.text
    return SearchResponse.model_validate(response.json())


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
        await app.state.preload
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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "question",
    ["梯度下降", "gradient descent"],
)
async def test_hybrid_zh_and_en_recall_and_fusion(question: str, search_client) -> None:
    client, models = search_client
    payload = _search_request(question=question, limit=10)
    result = await _post_search(client, payload)
    assert result.results
    assert not result.degradations
    assert "embeddings" in models.requests
    assert models.requests.count("rerank") == 1
    assert any(row.keyword_rank is not None for row in result.results)
    assert any(row.vector_rank is not None for row in result.results)
    assert all(row.match_score is not None for row in result.results)


@pytest.mark.asyncio
async def test_document_scope_excludes_out_of_scope_documents(search_client) -> None:
    client, _models = search_client
    payload = _search_request(
        question="梯度下降",
        document_keys=["doc_a.pdf"],
        limit=20,
    )
    result = await _post_search(client, payload)
    assert result.results
    assert {row.document_key for row in result.results} == {"doc_a.pdf"}


@pytest.mark.asyncio
async def test_page_scope_excludes_out_of_scope_pages(search_client) -> None:
    client, _models = search_client
    payload = _search_request(
        question="梯度下降",
        page_document_key="doc_a.pdf",
        page_index_start=1,
        page_index_end=1,
        limit=20,
    )
    result = await _post_search(client, payload)
    assert result.results
    assert all(
        row.document_key == "doc_a.pdf" and row.passage.page_index == 1 for row in result.results
    )


@pytest.mark.asyncio
async def test_exclusions_remove_chunk_document_and_page_hits(search_client) -> None:
    client, _models = search_client
    payload = _search_request(
        question="梯度下降",
        exclude_chunk_ids=["s-a0"],
        exclude_document_keys=["doc_b.pdf"],
        exclude_pages={"doc_c.pdf": [ExcludedPageRange(page_index_start=0, page_index_end=1)]},
        limit=30,
    )
    result = await _post_search(client, payload)
    assert result.results
    chunk_ids = {row.passage.chunk_id for row in result.results}
    doc_keys = {row.document_key for row in result.results}
    assert "s-a0" not in chunk_ids
    assert "doc_b.pdf" not in doc_keys
    assert "s-c0" not in chunk_ids
    assert "s-c1" not in chunk_ids


@pytest.mark.asyncio
async def test_locator_reservation_survives_keyword_candidate_cap(search_client) -> None:
    client, _models = search_client
    payload = _search_request(
        question="梯度下降",
        vector_mode="disabled",
        keyword_candidate_cap=2,
        reserved_chunk_ids=["s-a3"],
        limit=10,
    )
    result = await _post_search(client, payload)
    assert "s-a3" in {row.passage.chunk_id for row in result.results}


@pytest.mark.asyncio
async def test_own_library_keyword_groups_deduplicates_and_scores(search_client) -> None:
    client, models = search_client
    payload = _search_request(
        library_id="own",
        question="梯度下降",
        document_keys=["copy.pdf", "notes.pdf"],
        vector_mode="disabled",
        merge_mode="keyword_groups",
        keyword_group_cap=20,
        additional_chunk_ids=["o-en-0"],
        limit=20,
    )
    result = await _post_search(client, payload)
    assert result.results
    assert "embeddings" not in models.requests
    assert all(row.match_score is not None for row in result.results)
    chunk_ids = {row.passage.chunk_id for row in result.results}
    assert "o-copy-0" in chunk_ids
    assert "o-notes-0" in chunk_ids
    assert "o-en-0" in chunk_ids


@pytest.mark.asyncio
async def test_backfill_excludes_filtered_rows_before_cutting(search_client) -> None:
    client, _models = search_client
    # In-scope doc_a.pdf has only 2 keyword matches for "梯度下降", so minimum_candidates=5
    # leaves a deficit of 3 out-of-scope passages. With recall_count=2 on the backfill query,
    # both the 2 in-scope matches (s-a0, s-a1) and the 3 excluded out-of-scope matches
    # (s-b0, s-b1, and doc_c.pdf page 0) must be filtered before cutting so the remaining 2
    # unexcluded out-of-scope passages (s-c1, s-c2) still fill the backfill slots.
    payload = _search_request(
        question="梯度下降",
        vector_mode="disabled",
        queries=[
            KeywordQuery(
                query="梯度下降",
                lane="backend",
                recall_count=20,
                document_keys=["doc_a.pdf"],
            )
        ],
        in_scope_document_keys=["doc_a.pdf"],
        backfill=DisciplineBackfill(
            minimum_candidates=5,
            queries=[
                KeywordQuery(
                    query="梯度下降",
                    lane="backend",
                    recall_count=2,
                    document_weights={"doc_a.pdf": 10.0},
                )
            ],
        ),
        exclude_chunk_ids=["s-b0", "s-b1"],
        exclude_pages={"doc_c.pdf": [ExcludedPageRange(page_index_start=0, page_index_end=0)]},
        limit=10,
    )
    result = await _post_search(client, payload)
    chunk_ids = [row.passage.chunk_id for row in result.results]
    assert "s-b0" not in chunk_ids
    assert "s-b1" not in chunk_ids
    assert "s-c0" not in chunk_ids
    assert {"s-a0", "s-a1"} <= set(chunk_ids)
    assert {"s-c1", "s-c2"} <= set(chunk_ids)
    # In-scope hits must remain ranked ahead of out-of-scope backfill hits.
    in_scope_positions = [
        i for i, row in enumerate(result.results) if row.document_key == "doc_a.pdf"
    ]
    backfill_positions = [
        i for i, row in enumerate(result.results) if row.document_key != "doc_a.pdf"
    ]
    assert max(in_scope_positions) < min(backfill_positions)


@pytest.mark.asyncio
async def test_keyword_only_plan_still_uses_one_rerank(search_client) -> None:
    client, models = search_client
    payload = _search_request(question="梯度下降", vector_mode="disabled", limit=10)
    result = await _post_search(client, payload)
    assert result.results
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
        payload = _search_request(library_id="keywords", question="梯度下降", limit=10)
        expected_code = "vector_index_missing"
        expected_library = "keywords"
    else:
        payload = _search_request(library_id="shared", question="梯度下降", limit=10)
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
        result = await _post_search(client, payload)
    finally:
        executor.client.config = current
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
    payload = _search_request(question="梯度下降", vector_mode="disabled", limit=10)
    models.failure = "rerank"
    result = await _post_search(client, payload)
    assert [(item.stage, item.reason_code) for item in result.degradations] == [
        ("rerank", "rerank_service_unavailable")
    ]
    assert result.results
    assert all(row.match_score is None for row in result.results)


@pytest.mark.asyncio
async def test_vector_and_rerank_failure_reports_both_degradations(search_client) -> None:
    client, models = search_client
    payload = _search_request(question="梯度下降", limit=10)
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
        result = await _post_search(client, payload)
    finally:
        executor.client.config = current
    assert [(item.stage, item.reason_code) for item in result.degradations] == [
        ("vector", "vector_model_mismatch"),
        ("rerank", "rerank_service_unavailable"),
    ]
    assert result.results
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
    payload = _search_request(question="梯度下降", limit=10)
    monkeypatch.setattr(
        "library_search_service.search.recall.vector_metadata",
        lambda *_args: (False, None),
    )
    result = await _post_search(client, payload)
    assert result.results and all(row.match_score is not None for row in result.results)
    assert "embeddings" not in models.requests


@pytest.mark.asyncio
async def test_own_group_rerank_failure_keeps_keyword_matched_groups(search_client) -> None:
    client, models = search_client
    payload = _search_request(
        library_id="own",
        question="梯度下降",
        document_keys=["copy.pdf", "notes.pdf"],
        vector_mode="disabled",
        merge_mode="keyword_groups",
        keyword_group_cap=20,
        additional_chunk_ids=["o-en-0"],
        limit=20,
    )
    models.failure = "rerank"
    result = await _post_search(client, payload)
    assert result.degradations[0].reason_code == "rerank_service_unavailable"
    assert result.results
    assert all(row.match_score is None for row in result.results)
