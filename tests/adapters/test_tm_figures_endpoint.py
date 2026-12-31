"""/internal/tm/retrieval/figures uses the search endpoint's auth and errors."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.adapters.tm_service import retrieval_service as retrieval_service_module
from deeptutor.adapters.tm_service.retrieval_endpoint import (
    TmRetrievalEndpoint,
    mount_tm_retrieval,
)
from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantVerifier
from deeptutor.adapters.tm_service.retrieval_service import (
    FigureSearchPort,
    KbProviderUnsupported,
    LibrarySearchFigureSearcher,
    TmRetrievalService,
)
from deeptutor.services.rag.pipelines.library_search.figures import (
    FigureCandidate,
    FigureChoice,
)
from tests.adapters.test_tm_retrieval_endpoint import (  # noqa: F401 - autouse fixture
    NOW,
    SECRET,
    TOKEN,
    StubSearcher,
    _headers,
    _settings,
    _ticket,
    purpose_kb,
)

ROUTE = "/internal/tm/retrieval/figures"


def _candidate(asset_id: str, *, doc: str = "doc-a", label: str = "图 3-1") -> FigureCandidate:
    return FigureCandidate(
        asset_id=asset_id,
        document_key=doc,
        source_hash="h",
        file_name=f"{doc}.pdf",
        visual_kind="image",
        figure_label=label,
        caption="OCR caption",
        page_context="",
        page=4,
        page_index=3,
        block_id="b",
        block_order=1,
        origins={"explicit_label"},
        bound_caption="Bound caption",
    )


class StubFigureSearcher(FigureSearchPort):
    def __init__(
        self, result: dict[str, Any] | None = None, error: Exception | None = None
    ) -> None:
        cited = _candidate("a1")
        borrowed = _candidate("b1", doc="doc-b", label="图 2-1")
        self.result = result or {
            "choice": FigureChoice(
                chosen=(cited, borrowed),
                probabilities=(0.81234, 0.7),
                forced_asset_ids=frozenset({"a1"}),
                borrowed_asset_ids=frozenset({"b1"}),
            ),
            "labels": ["medicine"],
            "route": "medicine",
        }
        self.error = error
        self.explicit = result is not None
        self.calls: list[dict[str, Any]] = []

    async def select(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        if kwargs.get("mode") == "candidates" and not self.explicit:
            # Candidates are unscored and never borrowed.
            chosen = (_candidate("a1"), _candidate("a2", label="图 3-2"))
            return {
                "choice": FigureChoice(
                    chosen=chosen,
                    probabilities=(None, None),
                    forced_asset_ids=frozenset({"a1"}),
                ),
                "labels": [],
                "route": "unclassified",
            }
        return self.result


def _client(figure_searcher: FigureSearchPort) -> TestClient:
    app = FastAPI()
    service = TmRetrievalService(
        RetrievalGrantVerifier(SECRET, clock=lambda: NOW),
        StubSearcher(),
        clock=lambda: NOW,
        figure_searcher=figure_searcher,
    )
    app.include_router(TmRetrievalEndpoint(_settings(), service).build_router())
    return TestClient(app)


def _body(grant: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "grant": grant,
        "user_id": "test-admin",
        "workspace": "",
        "turn_id": "turn-1",
        "kb_names": ["kb-a"],
        "query": "what does the brachial plexus supply",
        "step_text": "show the plexus",
        "ref_chunk_ids": ["c-anchor", "c-other"],
        "mode": "select",
    }
    body.update(overrides)
    return body


def test_success_projects_choice_and_passes_refs_in_order() -> None:
    searcher = StubFigureSearcher()
    response = _client(searcher).post(ROUTE, headers=_headers(), json=_body(_ticket()))
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["discipline"] == {"labels": ["medicine"], "route": "medicine"}
    assert payload["viz_suggested"] is False
    assert payload["unresolved_refs"] == []
    first, second = payload["figures"]
    assert first == {
        "asset_id": "a1",
        "document_key": "doc-a",
        "library_ref": "kb-a",
        "source_identity": "public_library",
        "material_role": "none",
        "page": 4,
        "label": "图 3-1",
        "caption": "Bound caption",
        "probability": 0.8123,
        "origin": "explicit_label",
        "forced": True,
        "borrowed": False,
        "cite_label": True,
        "book_title": "",
        "image_sha256": "",
        # The four per-figure keys every response now carries.
        "for_chunk_ids": [],
        "page_context": "",
        "visual_kind": "image",
        "explicit_occurrence": False,
    }
    assert second["borrowed"] is True and second["cite_label"] is False
    assert searcher.calls == [
        {
            "kb_name": "kb-a",
            "query": "what does the brachial plexus supply",
            "step_text": "show the plexus",
            "ref_chunk_ids": ["c-anchor", "c-other"],
            "discipline_route": None,
            "mode": "select",
        }
    ]


@pytest.mark.parametrize("authorization", [None, "Bearer wrong-token", "Basic x"])
def test_bad_bearer_is_401_like_search(authorization: str | None) -> None:
    headers = {"Authorization": authorization} if authorization else {}
    response = _client(StubFigureSearcher()).post(ROUTE, headers=headers, json=_body(_ticket()))
    assert response.status_code == 401
    assert response.json() == {"error": {"code": "unauthorized", "message": "Unauthorized"}}


@pytest.mark.parametrize(
    ("overrides", "expected_code"),
    [
        ({"user_id": "u_other"}, "grant_invalid"),
        ({"turn_id": "turn-other"}, "grant_invalid"),
        ({"kb_names": ["kb-other"]}, "kb_forbidden"),
        ({"grant": "not-a-grant"}, "grant_invalid"),
    ],
)
def test_unauthorised_grant_uses_search_codes(
    overrides: dict[str, Any], expected_code: str
) -> None:
    searcher = StubFigureSearcher()
    body = {**_body(_ticket()), **overrides}
    response = _client(searcher).post(ROUTE, headers=_headers(), json=body)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == expected_code
    assert searcher.calls == []


def test_forbidden_kb_is_403_kb_forbidden() -> None:
    searcher = StubFigureSearcher()
    response = _client(searcher).post(
        ROUTE,
        headers=_headers(),
        json=_body(_ticket(kb_names=["kb-b"]), kb_names=["kb-b"]),
    )
    assert response.status_code == 403
    assert response.json()["error"] == {
        "code": "kb_forbidden",
        "message": "Knowledge base is not accessible",
    }
    assert searcher.calls == []


def test_unknown_chunk_id_is_400() -> None:
    searcher = StubFigureSearcher(
        result={"error_type": "unknown_chunk_id", "unknown_chunk_ids": ["c-other"]}
    )
    response = _client(searcher).post(ROUTE, headers=_headers(), json=_body(_ticket()))
    assert response.status_code == 400
    assert response.json() == {"error": {"code": "unknown_chunk_id", "message": "Unknown chunk id"}}


@pytest.mark.parametrize(
    ("result", "status", "code"),
    [
        ({"error_type": "fts_index_missing", "needs_reindex": True}, 409, "fts_index_missing"),
        ({"error_type": "judge_not_configured"}, 503, "judge_not_configured"),
        ({"error_type": "fts_query_failed"}, 500, "fts_query_failed"),
    ],
)
def test_pipeline_errors_use_the_search_mapper(
    result: dict[str, Any], status: int, code: str
) -> None:
    response = _client(StubFigureSearcher(result=result)).post(
        ROUTE, headers=_headers(), json=_body(_ticket())
    )
    assert response.status_code == status
    assert response.json()["error"]["code"] == code


def test_provider_unsupported_and_multi_kb_match_search() -> None:
    response = _client(StubFigureSearcher(error=KbProviderUnsupported())).post(
        ROUTE, headers=_headers(), json=_body(_ticket())
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "kb_provider_unsupported"
    multiple = _client(StubFigureSearcher()).post(
        ROUTE,
        headers=_headers(),
        json=_body(_ticket(kb_names=["kb-a", "kb-b"]), kb_names=["kb-a", "kb-b"]),
    )
    assert multiple.status_code == 400
    assert multiple.json()["error"]["code"] == "multi_kb_unsupported"


@pytest.mark.parametrize(
    "overrides",
    [
        {"discipline_route": "chemistry"},
        {"ref_chunk_ids": ["c1", " "]},
        {"query": "   "},
        {"intent": None},
    ],
)
def test_invalid_bodies_are_400_without_calling_the_searcher(overrides: dict[str, Any]) -> None:
    searcher = StubFigureSearcher()
    response = _client(searcher).post(ROUTE, headers=_headers(), json=_body(_ticket(), **overrides))
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "bad_request"
    assert searcher.calls == []


def test_legacy_discipline_route_is_rejected_with_400() -> None:
    searcher = StubFigureSearcher()
    response = _client(searcher).post(
        ROUTE, headers=_headers(), json=_body(_ticket(), discipline_route="Physics")
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "bad_request"
    assert searcher.calls == []


def test_explicit_discipline_is_mapped_and_forwarded() -> None:
    searcher = StubFigureSearcher()
    response = _client(searcher).post(
        ROUTE,
        headers=_headers(),
        json=_body(_ticket(), discipline={"main": "physics", "source": "jev"}),
    )
    assert response.status_code == 200
    assert searcher.calls[0]["discipline_route"] == "physics"


def test_mount_registers_figures_route_once() -> None:
    app = FastAPI()
    environ = {"TM_RETRIEVAL_SECRET": SECRET, "TM_RETRIEVAL_TOKEN": TOKEN}
    assert mount_tm_retrieval(app, environ) is True
    assert mount_tm_retrieval(app, environ) is True
    paths = [
        getattr(nested, "path", None)
        for route in app.routes
        for nested in getattr(getattr(route, "original_router", None), "routes", ())
    ]
    assert paths.count(ROUTE) == 1


@pytest.mark.asyncio
async def test_production_figure_searcher_rejects_non_library_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        retrieval_service_module.RAGService,
        "_resolve_provider",
        lambda self, _name: "unsupported_provider",
    )
    with pytest.raises(KbProviderUnsupported):
        await LibrarySearchFigureSearcher().select(
            kb_name="kb-a",
            query="q",
            step_text="s",
            ref_chunk_ids=["c1"],
            discipline_route=None,
        )


def test_unresolved_non_anchor_refs_are_reported() -> None:
    """Dropped non-anchor refs (e.g. window ids) are listed, the request succeeds."""
    searcher = StubFigureSearcher()
    searcher.result = {**searcher.result, "unresolved_refs": ["c-other"]}
    response = _client(searcher).post(ROUTE, headers=_headers(), json=_body(_ticket()))
    assert response.status_code == 200
    assert response.json()["unresolved_refs"] == ["c-other"]


def test_candidates_mode_is_forwarded_and_returns_unscored_figures() -> None:
    """``mode=candidates`` reaches the searcher; the figures carry no probability."""
    searcher = StubFigureSearcher()
    response = _client(searcher).post(
        ROUTE, headers=_headers(), json=_body(_ticket(), mode="candidates")
    )
    assert response.status_code == 200
    payload = response.json()
    assert [f["asset_id"] for f in payload["figures"]] == ["a1", "a2"]
    assert all(f["probability"] is None for f in payload["figures"])
    assert searcher.calls[0]["mode"] == "candidates"


def test_select_mode_is_passed_to_the_searcher() -> None:
    searcher = StubFigureSearcher()
    response = _client(searcher).post(
        ROUTE, headers=_headers(), json=_body(_ticket(), mode="select")
    )
    assert response.status_code == 200
    assert searcher.calls[0]["mode"] == "select"


def test_missing_mode_is_400_without_calling_the_searcher() -> None:
    searcher = StubFigureSearcher()
    body = _body(_ticket())
    del body["mode"]
    response = _client(searcher).post(ROUTE, headers=_headers(), json=body)
    assert response.status_code == 400
    assert searcher.calls == []


def test_unknown_mode_is_400_without_calling_the_searcher() -> None:
    searcher = StubFigureSearcher()
    response = _client(searcher).post(
        ROUTE, headers=_headers(), json=_body(_ticket(), mode="judge")
    )
    assert response.status_code == 400
    assert searcher.calls == []
