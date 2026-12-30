"""Opt-in per-turn retrieval score trace (synthetic fixtures only).

The trace is metadata-only: chunk ids, document keys, titles, types and scores.
Chunk/page text, captions and answer material never enter the record.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.adapters.tm_service import retrieval_service as retrieval_service_module
from deeptutor.adapters.tm_service.retrieval_grant import (
    RetrievalGrantSigner,
    RetrievalGrantVerifier,
)
from deeptutor.adapters.tm_service.retrieval_search_v6_contract import RetrievalSearchV6Request
from deeptutor.adapters.tm_service.retrieval_service import (
    KbSearchPort,
    TmRetrievalService,
)
from deeptutor.multi_user.models import KnowledgeResource
from deeptutor.services import path_service as path_service_module
from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.intent import RetrievalIntent
from deeptutor.services.rag.pipelines.library_search.web_fallback import (
    FallbackWebSearch,
    WebResult,
)

SECRET = "synthetic-score-trace-secret-0123456789"
NOW = 2_000_000_000
TRACE_ENV = "DEEPTUTOR_RETRIEVAL_SCORE_TRACE"
TRACE_PATH_ENV = "DEEPTUTOR_RETRIEVAL_SCORE_TRACE_PATH"
FORBIDDEN_TEXT = "SYNTHETIC_RAW_TEXT_MUST_NOT_APPEAR"


def test_trace_discipline_keeps_primary_with_additional_labels(tmp_path):
    kb = tmp_path / "books"
    kb.mkdir()
    (kb / "doc_meta.json").write_text(
        json.dumps(
            {
                "intro.pdf": {
                    "discipline": "signal",
                    "also_labels": [
                        {"main": "math", "fine": "概率论"},
                    ],
                },
            }
        ),
        encoding="utf-8",
    )
    service = object.__new__(TmRetrievalService)
    assert service._trace_doc_disciplines(
        "books", SimpleNamespace(base_dir=tmp_path, name="books")
    ) == {"intro.pdf": "signal"}


@pytest.fixture(autouse=True)
def synthetic_kb(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> KnowledgeResource:
    for key in (
        "EXA_API_KEY",
        "TAVILY_API_KEY",
        "DEEPTUTOR_JEV_URL",
        "DEEPTUTOR_JEV_API_KEY_ENV",
        "DEEPTUTOR_LIBRARY_SEARCH_QUERY_PROVIDER",
        "OPENROUTER_API_KEY",
        "DEEPSEEK_API_KEY",
        TRACE_ENV,
        TRACE_PATH_ENV,
    ):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / "kb_config.json").write_text(
        json.dumps(
            {"knowledge_bases": {"kb-a": {"purpose": "textbook", "rag_provider": "library_search"}}}
        ),
        encoding="utf-8",
    )
    (tmp_path / "kb-a").mkdir()
    (tmp_path / "kb-a" / "metadata.json").write_text(
        json.dumps(
            {
                "library_search_documents": {
                    "id-book-a": {"document_id": "id-book-a", "path": "book-a.pdf"},
                    "id-book-b": {"document_id": "id-book-b", "path": "book-b.pdf"},
                }
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "kb-a" / "doc_meta.json").write_text(
        json.dumps({"book-a.pdf": {"discipline": "math"}}),
        encoding="utf-8",
    )
    resource = KnowledgeResource(
        id="admin:kb:kb-a",
        name="kb-a",
        base_dir=tmp_path,
        source="admin",
    )
    monkeypatch.setattr(
        retrieval_service_module,
        "resolve_for_rag",
        lambda name: resource if name == "kb-a" else None,
    )
    return resource


class StubSearcher(KbSearchPort):
    def __init__(self, result: dict[str, Any] | None = None) -> None:
        self.result = result or _kb_passed_result()
        self.calls: list[dict[str, Any]] = []

    async def search(
        self,
        *,
        kb_name: str,
        query: str,
        top_k: int,
        intent: RetrievalIntent | None,
        **options: Any,
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "kb_name": kb_name,
                "query": query,
                "top_k": top_k,
                "intent": intent,
                "options": options,
            }
        )
        return self.result


def _kb_passed_result() -> dict[str, Any]:
    return {
        "provider": "library_search",
        "sources": [
            {
                "chunk_id": "chunk-a",
                "document_id": "id-book-a",
                "document_key": "book-a.pdf",
                "chunk_type": "定理陈述",
                "chunk_types": ["定理陈述"],
                "score": 0.8,
                "bm25_score": 1.0,
                "book_title": "Synthetic Book",
                "content": FORBIDDEN_TEXT,
                "text": FORBIDDEN_TEXT,
                "snippet": FORBIDDEN_TEXT,
                "caption": FORBIDDEN_TEXT,
                "page_context": FORBIDDEN_TEXT,
                "reference_text": FORBIDDEN_TEXT,
            }
        ],
        "retrieval": {
            "degraded": False,
            "warnings": [],
            "qgate": {
                "status": "passed",
                "threshold": 0.5,
                "required_types": ["定理陈述"],
                "max_score": 0.8,
                "qualified_max_score": 0.8,
                "type_qualified_max_score": 0.8,
            },
            "discipline_filter": {
                "status": "used",
                "disciplines": ["math"],
            },
        },
    }


def _kb_failed_result(score: float) -> dict[str, Any]:
    return {
        "provider": "library_search",
        "sources": [
            {
                "chunk_id": "chunk-low",
                "document_id": "id-book-a",
                "text": FORBIDDEN_TEXT,
                "document_key": "book-a.pdf",
                "chunk_type": "定理陈述",
                "chunk_types": ["定理陈述"],
                "score": score,
                "bm25_score": 1.0,
                "book_title": "Synthetic Book",
            }
        ],
        "retrieval": {
            "degraded": False,
            "warnings": ["low_quality_evidence"],
            "qgate": {
                "status": "failed",
                "threshold": 0.5,
                "required_types": ["定理陈述"],
                "max_score": score,
                "qualified_max_score": None,
                "type_qualified_max_score": score,
            },
            "discipline_filter": {
                "status": "used",
                "disciplines": ["math"],
            },
        },
    }


def _kb_only_backfill_result() -> dict[str, Any]:
    return {
        "provider": "library_search",
        "sources": [
            {
                "chunk_id": "chunk-out",
                "document_id": "id-book-b",
                "text": FORBIDDEN_TEXT,
                "document_key": "book-b.pdf",
                "chunk_type": "定理陈述",
                "chunk_types": ["定理陈述"],
                "score": 0.9,
                "bm25_score": 1.0,
                "book_title": "Synthetic Book",
                "backfill": True,
            }
        ],
        "retrieval": {
            "degraded": False,
            "warnings": ["low_quality_evidence"],
            "qgate": {
                "status": "failed",
                "threshold": 0.5,
                "required_types": ["定理陈述"],
                "max_score": 0.9,
                "qualified_max_score": None,
                "type_qualified_max_score": None,
            },
            "discipline_filter": {
                "status": "on",
                "disciplines": ["math"],
                "n_backfill": 1,
            },
            "discipline_rounds": [
                {
                    "round": 1,
                    "scope": {"main": ["math"], "fine": []},
                    "reason": {"en": "r"},
                    "queries_n": 2,
                    "jev_missing": "",
                    "sufficient": False,
                    "n_in_scope": 0,
                    "n_backfill": 1,
                    "usage": None,
                }
            ],
        },
    }


def _ticket(*, turn_id: str = "turn-1") -> str:
    return RetrievalGrantSigner(SECRET, clock=lambda: NOW).issue(
        "test-admin",
        "",
        ["kb-a"],
        turn_id,
        300,
        session_id="s",
    )


def _request(**overrides: Any) -> RetrievalSearchV6Request:
    body: dict[str, Any] = {
        "schema_version": "dt.retrieval_search.v6",
        "material_kind": "reference",
        "grant": _ticket(),
        "user_id": "test-admin",
        "workspace": "",
        "turn_id": "turn-1",
        "kb_names": ["kb-a"],
        "query": "synthetic mean value theorem",
        "intent": {
            "intent_id": "proof",
            "intent_text": "find the synthetic theorem",
            "required_types": ["定理陈述"],
        },
        "top_k": 5,
    }
    body.update(overrides)
    return RetrievalSearchV6Request(**body)


def _service(searcher: KbSearchPort) -> TmRetrievalService:
    return TmRetrievalService(
        RetrievalGrantVerifier(SECRET, clock=lambda: NOW),
        searcher,
        clock=lambda: NOW,
    )


def _records(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _reject_web(monkeypatch: pytest.MonkeyPatch) -> None:

    async def web_rejected(*args: Any, **kwargs: Any) -> WebResult:
        del args, kwargs
        return WebResult(status="rejected", reason="no_result")

    monkeypatch.setattr(FallbackWebSearch, "search", web_rejected)


def test_config_reads_score_trace_switch_and_path() -> None:
    config = LibrarySearchConfig.from_env(
        {
            TRACE_ENV: "1",
            TRACE_PATH_ENV: "/tmp/synthetic-retrieval-scores.jsonl",
        }
    )
    assert config.retrieval_score_trace is True
    assert config.retrieval_score_trace_path == "/tmp/synthetic-retrieval-scores.jsonl"
    assert LibrarySearchConfig.from_env({}).retrieval_score_trace is False


def test_switch_off_writes_no_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    path = tmp_path / "scores.jsonl"
    monkeypatch.setenv(TRACE_PATH_ENV, str(path))
    response = asyncio.run(_service(StubSearcher()).handle(_request())).model_dump(
        mode="json", exclude_unset=True
    )

    assert response["outcome"] == "results"
    assert not path.exists()


def test_default_path_is_the_data_logs_folder(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    logs_dir = tmp_path / "data" / "user" / "logs"
    monkeypatch.delenv(TRACE_PATH_ENV, raising=False)
    monkeypatch.setenv(TRACE_ENV, "1")
    monkeypatch.setattr(
        path_service_module,
        "get_path_service",
        lambda: SimpleNamespace(get_logs_dir=lambda: logs_dir),
    )

    asyncio.run(_service(StubSearcher()).handle(_request()))

    records = _records(logs_dir / "retrieval_scores.jsonl")
    assert len(records) == 1


def test_switch_on_writes_one_metadata_record_per_request(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    path = tmp_path / "scores.jsonl"
    monkeypatch.setenv(TRACE_ENV, "1")
    monkeypatch.setenv(TRACE_PATH_ENV, str(path))
    service = _service(StubSearcher())

    first = asyncio.run(service.handle(_request())).model_dump(mode="json", exclude_unset=True)
    second = asyncio.run(service.handle(_request())).model_dump(mode="json", exclude_unset=True)

    assert first["outcome"] == "results"
    assert second["outcome"] == "results"
    records = _records(path)
    assert len(records) == 2
    record = records[0]
    for key in (
        "timestamp",
        "request_id",
        "turn_id",
        "query",
        "requested_types",
        "intent",
        "discipline_route",
        "top_k",
        "candidates",
        "kb_top_rerank_score",
        "qgate_status",
        "degrade_decision",
        "web_attempted",
        "warnings",
        "level",
    ):
        assert key in record
    assert record["turn_id"] == "turn-1"
    assert record["query"] == "synthetic mean value theorem"
    assert record["requested_types"] == ["定理陈述"]
    assert record["discipline_route"] == "math"
    assert record["top_k"] == 5
    assert record["qgate_status"] == "passed"
    assert record["degrade_decision"] == "none"
    assert record["web_attempted"] is False
    assert record["level"] == "kb"
    assert record["kb_top_rerank_score"] == pytest.approx(0.8)
    candidate = record["candidates"][0]
    assert candidate["chunk_id"] == "chunk-a"
    assert candidate["document_key"] == "book-a.pdf"
    assert candidate["book_title"] == "Synthetic Book"
    assert candidate["doc_discipline_label"] == "math"
    assert candidate["chunk_type"] == "定理陈述"
    assert candidate["chunk_types"] == ["定理陈述"]
    assert candidate["score"] == pytest.approx(0.8)
    assert candidate["qgate_pass"] is True
    assert candidate["backfill"] is False


def test_record_contains_no_chunk_text_or_snippet_field(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    path = tmp_path / "scores.jsonl"
    monkeypatch.setenv(TRACE_ENV, "1")
    monkeypatch.setenv(TRACE_PATH_ENV, str(path))
    asyncio.run(_service(StubSearcher()).handle(_request()))

    line = path.read_text(encoding="utf-8")
    record = json.loads(line)
    forbidden_keys = {
        "content",
        "text",
        "snippet",
        "caption",
        "page_context",
        "reference_text",
    }
    assert forbidden_keys.isdisjoint(_all_keys(record))
    assert FORBIDDEN_TEXT not in line


def test_web_recall_and_kb_degrades_are_recorded(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    path = tmp_path / "scores.jsonl"
    monkeypatch.setenv(TRACE_ENV, "1")
    monkeypatch.setenv(TRACE_PATH_ENV, str(path))
    _reject_web(monkeypatch)

    asyncio.run(_service(StubSearcher(_kb_failed_result(0.8))).handle(_request()))
    asyncio.run(_service(StubSearcher(_kb_failed_result(0.2))).handle(_request()))

    records = _records(path)
    assert [record["degrade_decision"] for record in records] == ["none", "D150"]
    assert [record["level"] for record in records] == ["kb", "kb_degraded"]
    assert [record["web_attempted"] for record in records] == [False, True]
    assert [record["kb_top_rerank_score"] for record in records] == pytest.approx([0.8, 0.2])
    assert "low_quality_evidence" in records[1]["warnings"]


def test_backfill_match_scores_count_for_web_threshold(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    path = tmp_path / "scores.jsonl"
    monkeypatch.setenv(TRACE_ENV, "1")
    monkeypatch.setenv(TRACE_PATH_ENV, str(path))
    _reject_web(monkeypatch)

    response = asyncio.run(
        _service(StubSearcher(_kb_only_backfill_result())).handle(_request())
    ).model_dump(mode="json", exclude_unset=True)

    assert response["outcome"] == "results"
    record = _records(path)[0]
    assert record["kb_top_rerank_score"] == 0.9
    assert record["degrade_decision"] == "none"
    assert record["web_attempted"] is False
    # The per-round scope detail rides into the record (labels and counts only)
    assert record["discipline_rounds"][0]["scope"] == {"main": ["math"], "fine": []}
    assert record["discipline_rounds"][0]["sufficient"] is False


def test_write_error_never_breaks_retrieval_and_logs_once(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    bad_path = tmp_path / "scores-is-a-directory"
    bad_path.mkdir()
    monkeypatch.setenv(TRACE_ENV, "1")
    monkeypatch.setenv(TRACE_PATH_ENV, str(bad_path))
    caplog.set_level(
        logging.WARNING,
        logger="deeptutor.adapters.tm_service.retrieval_service",
    )
    service = _service(StubSearcher())

    first = asyncio.run(service.handle(_request())).model_dump(mode="json", exclude_unset=True)
    second = asyncio.run(service.handle(_request())).model_dump(mode="json", exclude_unset=True)

    assert first["outcome"] == "results"
    assert second["outcome"] == "results"
    warnings = [
        record for record in caplog.records if "retrieval score trace" in record.getMessage()
    ]
    assert len(warnings) == 1


def _all_keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        keys = set(value)
        for item in value.values():
            keys.update(_all_keys(item))
        return keys
    if isinstance(value, list):
        keys: set[str] = set()
        for item in value:
            keys.update(_all_keys(item))
        return keys
    return set()
