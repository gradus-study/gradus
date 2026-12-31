"""Synthetic tests for the v3 retrieval scope."""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.access import knowledge as knowledge_access
from deeptutor.adapters.tm_service.retrieval_endpoint import TmRetrievalEndpoint
from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantVerifier
from deeptutor.adapters.tm_service.retrieval_service import KbSearchPort, TmRetrievalService
from deeptutor.services.rag.pipelines.library_search.row_scope import PageBounds, RowScope
from deeptutor.services.rag.pipelines.library_search.web_fallback import FallbackWebSearch
from tests.adapters.test_tm_retrieval_endpoint import (
    NOW,
    SECRET,
    StubSearcher,
    _headers,
    _settings,
    _ticket,
    purpose_kb,  # noqa: F401 - shared autouse KB authorization fixture
)
from tests.contracts.helpers import CONTRACTS, errors

SEARCH = "/internal/tm/retrieval/search"
FIGURES = "/internal/tm/retrieval/figures"
SEARCH_SCHEMA = CONTRACTS / "dt.retrieval_search.v6.json"
BOOK = "doc-book"
OTHER = "doc-other"


def _row(
    chunk_id: str, document_key: str, page_index: int | None, text: str = "SYNTH passage"
) -> dict[str, Any]:
    return {
        "chunk_id": chunk_id,
        "text": text,
        "document_id": {
            "doc-book": "id-book",
            "doc-other": "id-other",
            "doc-outside": "id-outside",
        }.get(document_key, document_key),
        "document_key": document_key,
        "page_index": page_index,
        "page": None if page_index is None else page_index + 1,
        "score": 0.2,
        "material_role": "none",
    }


ROWS = [_row("c-body", BOOK, 10), _row("c-body-2", BOOK, 40)]
SCOPED_ROWS = [*ROWS, _row("c-other", OTHER, 7), _row("c-outside", "doc-outside", 3)]


class RecordingSearcher(KbSearchPort):
    def __init__(self, rows: list[dict[str, Any]] | None = None, *, honour: bool = False) -> None:
        self.rows = ROWS if rows is None else rows
        self.honour = honour
        self.calls: list[dict[str, Any]] = []

    async def search(
        self, *, kb_name: str, query: str, top_k: int, intent: Any, **options: Any
    ) -> dict[str, Any]:
        self.calls.append(options)
        rows = copy.deepcopy(self.rows)
        if self.honour:
            if options.get("document_keys"):
                rows = [row for row in rows if row["document_key"] in options["document_keys"]]
            if options.get("row_scope") is not None:
                rows = options["row_scope"].keep(rows)
        return {
            "provider": "library_search",
            "sources": rows,
            "figures": [],
            "retrieval": {"degraded": False, "warnings": [], "qgate": {"status": "passed"}},
        }


@pytest.fixture
def no_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("a scoped search must not fall back")

    monkeypatch.setattr(FallbackWebSearch, "search", fail)


@pytest.fixture(autouse=True)
def inline_to_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    async def inline(func: Any, /, *args: Any, **kwargs: Any) -> Any:
        return func(*args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", inline)


def _client(searcher: KbSearchPort) -> TestClient:
    service = TmRetrievalService(
        RetrievalGrantVerifier(SECRET, clock=lambda: NOW), searcher, clock=lambda: NOW
    )
    app = FastAPI()
    app.include_router(TmRetrievalEndpoint(_settings(), service).build_router())
    return TestClient(app)


@pytest.fixture(autouse=True)
def document_registry(tmp_path: Path) -> None:
    library = tmp_path / "kb-a"
    library.mkdir(exist_ok=True)
    (library / "metadata.json").write_text(
        json.dumps(
            {
                "library_search_documents": {
                    "doc-book": {"document_id": "id-book", "path": BOOK},
                    "doc-other": {"document_id": "id-other", "path": OTHER},
                    "doc-outside": {"document_id": "id-outside", "path": "doc-outside"},
                    "doc-x": {"document_id": "id-x", "path": "doc-x"},
                }
            }
        ),
        encoding="utf-8",
    )


def _search(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "schema_version": "dt.retrieval_search.v6",
        "material_kind": "reference",
        "grant": _ticket(),
        "user_id": "test-admin",
        "workspace": "",
        "turn_id": "turn-1",
        "kb_names": ["kb-a"],
        "query": "SYNTH exercise 3.2",
    }
    body.update(overrides)
    return body


def _ids(payload: dict[str, Any]) -> list[str]:
    return [source["chunk_id"] for source in payload["sources"]]


def test_scope_page_window_is_a_hard_filter(no_fallbacks: None) -> None:
    searcher = RecordingSearcher(honour=True)
    response = _client(searcher).post(
        SEARCH,
        headers=_headers(),
        json=_search(
            scope={"document_ids": ["id-book"], "page_index_start": 5, "page_index_end": 20}
        ),
    )
    payload = response.json()
    assert response.status_code == 200, response.text
    assert _ids(payload) == ["c-body"]
    assert payload["scope_applied"] is True
    assert searcher.calls[0]["document_keys"] == [BOOK]
    assert searcher.calls[0]["row_scope"].page_bounds == PageBounds(BOOK, 5, 20)
    assert errors(SEARCH_SCHEMA, "response", payload) == []


def test_scope_with_no_match_is_empty_without_fallback(no_fallbacks: None) -> None:
    searcher = RecordingSearcher(honour=True)
    payload = (
        _client(searcher)
        .post(
            SEARCH,
            headers=_headers(),
            json=_search(
                scope={"document_ids": ["id-book"], "page_index_start": 500, "page_index_end": 510}
            ),
        )
        .json()
    )
    assert payload["sources"] == []
    assert payload["reason_code"] == "no_sources"
    assert "Web supplement skipped: scope." in payload["notes"]
    assert len(searcher.calls) == 1


def test_scope_exclude_document_ids(no_fallbacks: None) -> None:
    payload = (
        _client(RecordingSearcher())
        .post(SEARCH, headers=_headers(), json=_search(scope={"exclude_document_ids": ["id-book"]}))
        .json()
    )
    assert payload["sources"] == []
    assert payload["scope_applied"] is True


def test_empty_scope_still_disables_fallbacks(no_fallbacks: None) -> None:
    payload = (
        _client(RecordingSearcher(rows=[]))
        .post(SEARCH, headers=_headers(), json=_search(scope={}))
        .json()
    )
    assert payload["reason_code"] == "no_sources"


@pytest.mark.parametrize(
    "scope",
    [
        {"page_index_start": 1, "page_index_end": 2},
        {"document_ids": ["id-book", "id-other"], "page_index_start": 1},
        {"document_ids": ["id-book"], "page_index_start": 5, "page_index_end": 4},
        {"document_ids": ["id-book"], "page_index_start": -1},
        {"document_ids": ["id-book"], "page_index_end": "3"},
        {"document_ids": ["d"] * 51},
        {"exclude_document_ids": ["d"] * 51},
        {"document_ids": [""]},
        {"documents": [BOOK]},
        "doc-book",
    ],
)
def test_invalid_scope_is_400(scope: Any) -> None:
    searcher = RecordingSearcher()
    response = _client(searcher).post(SEARCH, headers=_headers(), json=_search(scope=scope))
    assert response.status_code == 400
    assert response.json() == {"error": {"code": "bad_request", "message": "Invalid request"}}
    assert searcher.calls == []


def test_scope_with_prefer_orders_inside_the_scope(no_fallbacks: None) -> None:
    searcher = RecordingSearcher(SCOPED_ROWS, honour=True)
    body = _search(
        scope={"document_ids": ["id-book", "id-other"]}, prefer_document_ids=["id-other"]
    )
    payload = _client(searcher).post(SEARCH, headers=_headers(), json=body).json()
    assert payload["scope_applied"] is True
    assert searcher.calls[0]["document_keys"] == [OTHER]
    assert _ids(payload) == ["c-other"]


def test_prefer_outside_the_scope_is_ignored(no_fallbacks: None) -> None:
    searcher = RecordingSearcher(SCOPED_ROWS, honour=True)
    body = _search(
        scope={"document_ids": ["id-book"]}, prefer_document_ids=["id-outside", "id-other"]
    )
    payload = _client(searcher).post(SEARCH, headers=_headers(), json=body).json()
    assert payload["scope_applied"] is True
    assert searcher.calls[0]["document_keys"] == [BOOK]
    assert _ids(payload) == ["c-body", "c-body-2"]


def test_empty_preference_retries_inside_the_scope_only(no_fallbacks: None) -> None:
    class EmptyPreferred(RecordingSearcher):
        async def search(self, **kwargs: Any) -> dict[str, Any]:
            result = await super().search(**kwargs)
            if kwargs.get("document_keys") == [OTHER]:
                result["sources"] = []
            return result

    searcher = EmptyPreferred(SCOPED_ROWS, honour=True)
    body = _search(
        scope={"document_ids": ["id-book", "id-other"]}, prefer_document_ids=["id-other"]
    )
    payload = _client(searcher).post(SEARCH, headers=_headers(), json=body).json()
    assert [call["document_keys"] for call in searcher.calls] == [[OTHER], [BOOK, OTHER]]
    assert _ids(payload) == ["c-body", "c-body-2", "c-other"]


def test_prefer_with_an_open_scope_keeps_the_exclusions(no_fallbacks: None) -> None:
    searcher = RecordingSearcher(SCOPED_ROWS, honour=True)
    body = _search(
        scope={"exclude_document_ids": ["id-other"]}, prefer_document_ids=["id-other", "id-outside"]
    )
    payload = _client(searcher).post(SEARCH, headers=_headers(), json=body).json()
    assert searcher.calls[0]["document_keys"] == ["doc-outside"]
    assert _ids(payload) == ["c-outside"]


def test_learner_hint_reaches_the_searcher_and_an_old_request_has_none(no_fallbacks: None) -> None:
    searcher = RecordingSearcher()
    response = _client(searcher).post(
        SEARCH,
        headers=_headers(),
        json=_search(
            learner_hint={"course_discipline": "math", "learned_disciplines": ["math", "physics"]}
        ),
    )
    assert response.status_code == 200, response.text
    assert searcher.calls[0]["learner_hint"] == {"learned_disciplines": ["math", "physics"]}
    old = RecordingSearcher()
    assert _client(old).post(SEARCH, headers=_headers(), json=_search()).status_code == 200
    assert "learner_hint" not in old.calls[0]


def test_learner_hint_is_validated_and_never_emits_discipline_match(no_fallbacks: None) -> None:
    searcher = RecordingSearcher()
    response = _client(searcher).post(
        SEARCH, headers=_headers(), json=_search(learner_hint={"learned_disciplines": ["x" * 65]})
    )
    assert response.status_code == 400
    ok = _client(searcher).post(
        SEARCH, headers=_headers(), json=_search(learner_hint={"learned_disciplines": []})
    )
    assert ok.status_code == 200
    assert all("discipline_match" not in source for source in ok.json()["sources"])


def test_one_sided_page_bound_is_allowed(no_fallbacks: None) -> None:
    payload = (
        _client(RecordingSearcher())
        .post(
            SEARCH,
            headers=_headers(),
            json=_search(scope={"document_ids": ["id-book"], "page_index_start": 30}),
        )
        .json()
    )
    assert _ids(payload) == ["c-body-2"]


def test_old_request_without_registered_material_is_unchanged() -> None:
    response = _client(StubSearcher()).post(SEARCH, headers=_headers(), json=_search())
    assert response.status_code == 200, response.text
    payload = response.json()
    assert [source["chunk_id"] for source in payload["sources"]] == ["c1"]
    assert payload["scope_applied"] is False
    assert payload["outcome"] == "results"


def test_prefer_document_ids_keeps_its_unscoped_retry() -> None:
    class Preferring(RecordingSearcher):
        async def search(self, **kwargs: Any) -> dict[str, Any]:
            result = await super().search(**kwargs)
            if kwargs.get("document_keys"):
                result["sources"] = []
            return result

    searcher = Preferring()
    payload = (
        _client(searcher)
        .post(SEARCH, headers=_headers(), json=_search(prefer_document_ids=["id-x"]))
        .json()
    )
    assert len(searcher.calls) == 2
    assert _ids(payload) == ["c-body", "c-body-2"]


def test_row_scope_rules() -> None:
    scope = RowScope(documents=frozenset({BOOK}), page_bounds=PageBounds(BOOK, 10, 20))
    assert not scope.blocks(_row("a", BOOK, 10)) and not scope.blocks(_row("b", BOOK, 20))
    assert scope.blocks(_row("c", BOOK, 21)) and scope.blocks(_row("d", BOOK, None))
    assert scope.blocks(_row("e", OTHER, 12))
    assert RowScope().is_empty


def test_degraded_window_source_respects_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class MultiPageSearcher(RecordingSearcher):
        async def search(self, **kwargs: Any) -> dict[str, Any]:
            result = await super().search(**kwargs)
            result["sources"] = [
                _row("c-body", BOOK, 10),
                {
                    **_row("w-leak", BOOK, 299, "SYNTH window"),
                    "chunk_id": None,
                    "window_of": ["x", "y"],
                    "pages": [300, 301],
                    "score": 0.9,
                },
            ]
            result["retrieval"]["qgate"] = {"status": "failed"}
            return result

    payload = (
        _client(MultiPageSearcher())
        .post(
            SEARCH,
            headers=_headers(),
            json=_search(
                scope={"document_ids": ["id-book"], "page_index_start": 0, "page_index_end": 100}
            ),
        )
        .json()
    )
    assert _ids(payload) == ["c-body"]
