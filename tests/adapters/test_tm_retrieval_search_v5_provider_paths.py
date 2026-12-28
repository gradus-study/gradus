"""Failure facts from actual provider catches reach the v2 service classifier."""

import asyncio
from dataclasses import replace
from pathlib import Path
import sqlite3
from unittest.mock import AsyncMock

import httpx
import pytest

from deeptutor.services.rag.hybrid import index, search
from deeptutor.services.rag.hybrid.client import HybridUnavailable
from deeptutor.services.rag.library_search_client import LibrarySearchClient
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
from deeptutor.services.rag.pipelines.library_search.lanes import SourceLaneQueryWriter
from tests.adapters.test_tm_retrieval_search_v5_runtime import harness as harness
from tests.adapters.test_tm_retrieval_search_v5_runtime import post_asgi
from tests.contracts.helpers import CONTRACTS, errors
from tests.services.rag.test_library_search_pipeline import _build


@pytest.mark.parametrize(
    "error,code,reason",
    [
        (sqlite3.OperationalError("bad SQL"), "fts_query_failed", "search_failed"),
        (storage.FtsStorageError("missing"), "fts_index_missing", "index_unavailable"),
        (storage.FtsSchemaMismatch("schema"), "fts_schema_mismatch", "index_unavailable"),
        (TimeoutError(), "search_timeout", "search_timeout"),
    ],
)
def test_pipeline_catches_keep_phase_and_cause(harness, tmp_path, monkeypatch, error, code, reason):
    pipeline, _, _ = _build(tmp_path, ["complex.pdf"], kb_name="kb-a")
    monkeypatch.setattr(pipeline, "_search_inner", AsyncMock(side_effect=error))
    harness.service._searcher = pipeline
    response = asyncio.run(post_asgi(harness, harness.request.model_dump()))
    assert response.status_code == 200
    payload = response.json()
    assert (payload["outcome"], payload["reason_code"], payload["sources"]) == (
        "unavailable",
        reason,
        [],
    )
    assert code in " ".join(payload["notes"])
    assert errors(CONTRACTS / "dt.retrieval_search.v5.json", "response", payload) == []
    harness.web.assert_not_awaited()


def test_pipeline_configuration_is_not_misnamed_as_judge_failure(harness, tmp_path, monkeypatch):
    pipeline, _, _ = _build(tmp_path, ["complex.pdf"], kb_name="kb-a")

    def fail():
        raise ValueError("private config")

    monkeypatch.setattr(pipeline, "_configure", fail)
    harness.service._searcher = pipeline
    response = asyncio.run(post_asgi(harness, harness.request.model_dump()))
    assert response.status_code == 200
    payload = response.json()
    assert (payload["outcome"], payload["reason_code"], payload["sources"]) == (
        "unavailable",
        "configuration_unavailable",
        [],
    )
    assert errors(CONTRACTS / "dt.retrieval_search.v5.json", "response", payload) == []
    harness.web.assert_not_awaited()


def test_library_service_503_is_unavailable_without_web_fallback(harness, tmp_path, monkeypatch):
    pipeline, _, _ = _build(tmp_path, ["complex.pdf"], kb_name="kb-a")

    def unavailable(_request):
        return httpx.Response(503, json={"schema_version": "lib.error.v1"})

    client = LibrarySearchClient(
        "http://library-search.test",
        "synthetic-token",
        transport=httpx.MockTransport(unavailable),
    )
    monkeypatch.setattr(search, "library_search_client", lambda: client)
    harness.service._searcher = pipeline
    response = asyncio.run(post_asgi(harness, harness.request.model_dump()))
    assert response.status_code == 200
    payload = response.json()
    assert (payload["outcome"], payload["reason_code"], payload["sources"]) == (
        "unavailable",
        "search_failed",
        [],
    )
    assert errors(CONTRACTS / "dt.retrieval_search.v5.json", "response", payload) == []
    harness.web.assert_not_awaited()


@pytest.mark.parametrize("error", [TimeoutError(), RuntimeError("private"), ImportError("judge")])
def test_optional_figure_failure_preserves_completed_text(harness, tmp_path, monkeypatch, error):
    pipeline, _, _ = _build(tmp_path, ["complex.pdf", "linear.pdf"], kb_name="kb-a")

    async def measured(query, directory, fts, keep, **kwargs):
        return [dict(row, score=0.8) for row in fts], None

    monkeypatch.setattr(search, "rank_candidates", measured)
    monkeypatch.setattr(pipeline, "_retrieve_figures", AsyncMock(side_effect=error))
    harness.service._searcher = pipeline
    response = asyncio.run(
        post_asgi(harness, {**harness.request.model_dump(), "query": "conformal eigenvalue"})
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["sources"]
    assert (payload["outcome"], payload["reason_code"]) == ("results", "retrieved")
    assert "Optional figure selection unavailable; text result retained." in payload["notes"]
    assert errors(CONTRACTS / "dt.retrieval_search.v5.json", "response", payload) == []
    harness.web.assert_not_awaited()


def test_slow_optional_figures_are_cancelled_before_text_deadline(harness, tmp_path, monkeypatch):
    pipeline, _, _ = _build(tmp_path, ["complex.pdf", "linear.pdf"], kb_name="kb-a")
    pipeline._config = replace(pipeline._config, search_timeout_seconds=1.0)
    cancelled = []
    never = asyncio.Event()

    async def measured(query, directory, fts, keep, **kwargs):
        return [dict(row, score=0.8) for row in fts], None

    async def slow_figures(**kwargs):
        try:
            await never.wait()
        finally:
            cancelled.append(True)

    monkeypatch.setattr(search, "rank_candidates", measured)
    monkeypatch.setattr(pipeline, "_retrieve_figures", slow_figures)
    harness.service._searcher = pipeline
    response = asyncio.run(
        post_asgi(harness, {**harness.request.model_dump(), "query": "conformal eigenvalue"})
    )
    assert response.status_code == 200
    payload = response.json()
    assert cancelled == [True]
    assert payload["sources"]
    assert (payload["outcome"], payload["reason_code"]) == ("results", "retrieved")
    assert "Optional figure selection unavailable; text result retained." in payload["notes"]
    assert errors(CONTRACTS / "dt.retrieval_search.v5.json", "response", payload) == []
    harness.web.assert_not_awaited()


def test_legacy_faiss_backend_uses_numpy(tmp_path, monkeypatch):
    monkeypatch.setenv("HYBRID_DENSE_BACKEND", "faiss")
    (tmp_path / index.NUMPY_MANIFEST).write_text('{"source": "native"}')
    loaded = object()
    monkeypatch.setattr(index, "_load_numpy", lambda *args: loaded)
    monkeypatch.setattr(index, "database_stamp", lambda *args: ())
    assert index.load_index(Path(tmp_path)) is loaded


@pytest.mark.parametrize("candidates", [False, True])
def test_asgi_format1_only_directory_preserves_fts_facts(
    harness, tmp_path, monkeypatch, candidates
):
    monkeypatch.setenv("HYBRID_DENSE_BACKEND", "faiss")
    pipeline, directory, _ = _build(tmp_path, ["complex.pdf"], kb_name="kb-a")
    version = search.latest_ready_provider_version(directory, "library_search")
    (Path(version["storage_path"]) / "bge_m3.manifest.json").write_text("{}")
    pipeline._expander = None
    pipeline._lane_writers = {lang: SourceLaneQueryWriter(lang) for lang in ("en", "zh")}
    monkeypatch.setattr(
        pipeline,
        "_retrieve_figures",
        AsyncMock(return_value=pipeline._skipped_figures_result(reason="synthetic")),
    )
    harness.service._searcher = pipeline
    body = {
        **harness.request.model_dump(),
        "query": "conformal eigenvalue" if candidates else "nonexistentphrase",
    }
    response = asyncio.run(post_asgi(harness, body))
    assert response.status_code == 200
    payload = response.json()
    assert (payload["outcome"], payload["reason_code"]) == (
        ("weak", "match_unmeasured") if candidates else ("unavailable", "index_unavailable")
    )
    assert bool(payload["sources"]) == candidates
    assert all(row["score"] is None for row in payload["sources"])
    assert "dense_index_missing" in " ".join(payload["notes"])
    assert errors(CONTRACTS / "dt.retrieval_search.v5.json", "response", payload) == []
    assert harness.web.await_count == int(candidates)
