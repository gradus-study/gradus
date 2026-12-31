"""HTTP, authorization, and result-mapping tests for the retrieval bridge."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.adapters.tm_service import retrieval_scope as retrieval_scope_module
from deeptutor.adapters.tm_service import retrieval_service as retrieval_service_module
from deeptutor.adapters.tm_service.retrieval_endpoint import (
    TmRetrievalEndpoint,
    mount_tm_retrieval,
)
from deeptutor.adapters.tm_service.retrieval_grant import (
    RetrievalGrantSigner,
    RetrievalGrantVerifier,
)
from deeptutor.adapters.tm_service.retrieval_search_v5_contract import RetrievalSearchV5Request
from deeptutor.adapters.tm_service.retrieval_service import (
    KbProviderUnsupported,
    KbSearchPort,
    LibrarySearchKbSearcher,
    TmRetrievalService,
)
from deeptutor.adapters.tm_service.retrieval_settings import TmRetrievalSettings
from deeptutor.multi_user.models import KnowledgeResource
from deeptutor.services.rag.pipelines.library_search.intent import RetrievalIntent
from deeptutor.services.rag.pipelines.library_search.web_fallback import (
    FallbackWebSearch,
    WebResult,
)
from tests._support.library_seed import seed_library

SECRET = "synthetic-endpoint-secret-0123456789"
TOKEN = "synthetic-endpoint-token-0123456789"
WRONG_TOKEN = "synthetic-wrong-token-0123456789"
NOW = 2_000_000_000
ROUTE = "/internal/tm/retrieval/search"


@pytest.fixture(autouse=True)
def purpose_kb(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    for key in (
        "EXA_API_KEY",
        "TAVILY_API_KEY",
        "DEEPTUTOR_JEV_URL",
        "DEEPTUTOR_JEV_API_KEY_ENV",
        "DEEPTUTOR_LIBRARY_SEARCH_QUERY_PROVIDER",
        "OPENROUTER_API_KEY",
        "DEEPSEEK_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    config = {
        "knowledge_bases": {
            name: {"purpose": "textbook", "rag_provider": "library_search"}
            for name in ("kb-a", "kb-b", "calculus")
        }
    }
    (tmp_path / "kb_config.json").write_text(
        json.dumps(config),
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


class StubSearcher(KbSearchPort):
    def __init__(self, result: dict[str, Any] | None = None) -> None:
        self.result = result or {
            "provider": "library_search",
            "sources": [{"chunk_id": "c1", "text": "Synthetic evidence.", "score": 0.8}],
            "retrieval": {
                "degraded": False,
                "warnings": [],
                "qgate": {"status": "passed"},
            },
        }
        self.calls: list[dict[str, Any]] = []

    async def search(
        self,
        *,
        kb_name: str,
        query: str,
        top_k: int,
        intent: RetrievalIntent | None,
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "kb_name": kb_name,
                "query": query,
                "top_k": top_k,
                "intent": intent,
            }
        )
        return self.result


def _settings() -> TmRetrievalSettings:
    return TmRetrievalSettings(secret=SECRET, token=TOKEN, configured=True)


def _signer() -> RetrievalGrantSigner:
    return RetrievalGrantSigner(SECRET, clock=lambda: NOW)


def _ticket(
    *,
    user_id: str = "test-admin",
    workspace: str = "",
    kb_names: list[str] | None = None,
    turn_id: str = "turn-1",
    lifetime: int = 300,
    session_id: str = "s",
) -> str:
    return _signer().issue(
        user_id,
        workspace,
        kb_names if kb_names is not None else ["kb-a"],
        turn_id,
        lifetime,
        session_id=session_id,
    )


def _body(grant: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "schema_version": "dt.retrieval_search.v5",
        "material_kind": "reference",
        "grant": grant,
        "user_id": "test-admin",
        "workspace": "",
        "turn_id": "turn-1",
        "kb_names": ["kb-a"],
        "query": "mean value theorem",
        "intent": {
            "intent_id": "proof",
            "intent_text": "find the theorem",
            "required_types": ["定理陈述"],
        },
        "top_k": None,
    }
    body.update(overrides)
    return body


def _client(searcher: KbSearchPort) -> TestClient:
    app = FastAPI()
    service = TmRetrievalService(
        RetrievalGrantVerifier(SECRET, clock=lambda: NOW),
        searcher,
        clock=lambda: NOW,
    )
    app.include_router(TmRetrievalEndpoint(_settings(), service).build_router())
    return TestClient(app)


def _headers(token: str = TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _signed(payload: dict[str, object], secret: str) -> str:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    segment = base64.urlsafe_b64encode(raw.encode()).rstrip(b"=").decode()
    signature = hmac.new(secret.encode(), segment.encode(), hashlib.sha256).digest()
    encoded = base64.urlsafe_b64encode(signature).rstrip(b"=").decode()
    return f"{segment}.{encoded}"


def test_learning_record_path_is_no_longer_registered() -> None:
    response = _client(StubSearcher()).post(
        "/internal/tm/learning/record",
        headers=_headers(),
        json={},
    )

    assert response.status_code == 404


def test_held_passage_hashes_are_isolated_by_authorized_scope() -> None:
    service = TmRetrievalService(
        RetrievalGrantVerifier(SECRET, clock=lambda: NOW),
        StubSearcher(),
        clock=lambda: NOW,
    )
    with service._held_passages_lock:
        service._held_passages[("alice", "workspace-a", "session-a", "same-chunk")] = "hash-a"
        service._held_passages[("bob", "workspace-a", "session-a", "same-chunk")] = "hash-b"
        service._held_passages[("alice", "workspace-b", "session-a", "same-chunk")] = "hash-c"
        service._held_passages[("alice", "workspace-a", "session-b", "same-chunk")] = "hash-d"

    assert service.held_passage_hashes("alice", "workspace-a", "session-a", ["same-chunk"]) == {
        "hash-a"
    }
    assert service.held_passage_hashes("bob", "workspace-a", "session-a", ["same-chunk"]) == {
        "hash-b"
    }
    assert service.held_passage_hashes("alice", "workspace-b", "session-a", ["same-chunk"]) == {
        "hash-c"
    }
    assert service.held_passage_hashes("alice", "workspace-a", "session-b", ["same-chunk"]) == {
        "hash-d"
    }


def test_valid_request_defaults_top_k_and_returns_closed_outcome() -> None:
    searcher = StubSearcher()
    response = _client(searcher).post(
        ROUTE,
        headers=_headers(),
        json=_body(_ticket()),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["requested_top_k"] == 10
    assert payload["returned_count"] == 1
    assert payload["sources"] == [
        {
            "chunk_id": "c1",
            "text": "Synthetic evidence.",
            "score": 0.8,
            "source_identity": "public_reference",
            "material_role": "none",
            "library_ref": "kb-a",
            "page_count": None,
            "is_short": None,
        }
    ]
    assert payload["notes"] == []
    assert payload["outcome"] == "results"
    assert "trace" not in payload and "retrieval" not in payload
    assert searcher.calls[0]["intent"].required_types == ("定理陈述",)


def test_null_intent_reaches_searcher_as_none() -> None:
    searcher = StubSearcher()
    response = _client(searcher).post(
        ROUTE,
        headers=_headers(),
        json=_body(_ticket(), intent=None),
    )

    assert response.status_code == 200
    assert searcher.calls[0]["intent"] is None
    assert "trace" not in response.json()


@pytest.mark.parametrize(("sent", "expected"), [(50, 20), (0, 1)])
def test_top_k_is_clamped(sent: int, expected: int) -> None:
    searcher = StubSearcher()
    response = _client(searcher).post(
        ROUTE,
        headers=_headers(),
        json=_body(_ticket(), top_k=sent),
    )
    assert response.status_code == 200
    assert response.json()["requested_top_k"] == expected
    assert searcher.calls[0]["top_k"] == expected


@pytest.mark.parametrize("sent", [True, False])
def test_boolean_top_k_is_rejected(sent: bool) -> None:
    searcher = StubSearcher()
    response = _client(searcher).post(
        ROUTE,
        headers=_headers(),
        json=_body(_ticket(), top_k=sent),
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "bad_request"
    assert searcher.calls == []


@pytest.mark.parametrize("authorization", [None, f"Bearer {WRONG_TOKEN}"])
def test_bad_bearer_wins_before_invalid_json(authorization: str | None) -> None:
    headers = {} if authorization is None else {"Authorization": authorization}
    response = _client(StubSearcher()).post(
        ROUTE,
        headers=headers,
        content="{not-json",
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


@pytest.mark.parametrize(
    ("variant", "expected_code"),
    [
        ("payload", "grant_invalid"),
        ("signature", "grant_invalid"),
        ("wrong_secret", "grant_invalid"),
        ("segments", "grant_invalid"),
        ("version", "grant_invalid"),
        ("expired", "grant_expired"),
    ],
)
def test_invalid_ticket_is_forbidden(variant: str, expected_code: str) -> None:
    valid = _ticket()
    payload = {
        "v": 2,
        "session_id": "s",
        "user_id": "test-admin",
        "workspace": "",
        "kb_names": ["kb-a"],
        "turn_id": "turn-1",
        "exp": NOW + 300,
    }
    if variant == "payload":
        segment, signature = valid.split(".")
        replacement = "A" if segment[0] != "A" else "B"
        grant = f"{replacement}{segment[1:]}.{signature}"
    elif variant == "signature":
        segment, signature = valid.split(".")
        replacement = "A" if signature[0] != "A" else "B"
        grant = f"{segment}.{replacement}{signature[1:]}"
    elif variant == "wrong_secret":
        grant = _signed(payload, "different-synthetic-secret-0123456789")
    elif variant == "segments":
        grant = valid.split(".", 1)[0]
    elif variant == "version":
        grant = _signed({**payload, "v": 1}, SECRET)
    else:
        grant = _signed({**payload, "exp": NOW}, SECRET)

    response = _client(StubSearcher()).post(
        ROUTE,
        headers=_headers(),
        json=_body(grant),
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == expected_code


@pytest.mark.parametrize(
    ("overrides", "expected_code"),
    [
        ({"user_id": "u_other"}, "grant_invalid"),
        ({"workspace": "ws_other"}, "grant_invalid"),
        ({"turn_id": "turn-other"}, "grant_invalid"),
        ({"kb_names": ["kb-other"]}, "kb_forbidden"),
    ],
)
def test_ticket_cannot_be_replayed_outside_its_binding(
    overrides: dict[str, Any],
    expected_code: str,
) -> None:
    response = _client(StubSearcher()).post(
        ROUTE,
        headers=_headers(),
        json=_body(_ticket(), **overrides),
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == expected_code


def test_empty_selection_routes_textbook_and_multiple_explicit_is_rejected() -> None:
    searcher = StubSearcher()
    client = _client(searcher)
    empty = client.post(
        ROUTE,
        headers=_headers(),
        json=_body(_ticket(), kb_names=[]),
    )
    assert empty.status_code == 200
    assert {row["library_ref"] for row in empty.json()["sources"]} == {"kb-a"}
    assert empty.json()["outcome"] == "results"
    assert [call["kb_name"] for call in searcher.calls] == ["kb-a"]

    multiple = client.post(
        ROUTE,
        headers=_headers(),
        json=_body(_ticket(kb_names=["kb-a", "kb-b"]), kb_names=["kb-a", "kb-b"]),
    )
    assert multiple.status_code == 400
    assert multiple.json()["error"]["code"] == "multi_kb_unsupported"


@pytest.mark.parametrize(
    "resolved",
    [
        None,
        ("disabled-user", {"disabled": True}),
    ],
)
def test_missing_or_disabled_user_maps_to_forbidden(
    resolved: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    searcher = StubSearcher()
    monkeypatch.setattr(
        __import__("deeptutor.multi_user.identity", fromlist=["get_user_by_id"]),
        "get_user_by_id",
        lambda _user_id: resolved,
    )
    response = _client(searcher).post(
        ROUTE,
        headers=_headers(),
        json=_body(
            _ticket(user_id="target-user"),
            user_id="target-user",
        ),
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "user_forbidden"
    assert searcher.calls == []


@pytest.mark.parametrize(
    ("overrides", "expected_code"),
    [
        (
            {
                "intent": {
                    "intent_id": "bad",
                    "intent_text": "",
                    "required_types": ["非法类型"],
                }
            },
            "bad_intent",
        ),
        ({"query": "   "}, "bad_request"),
    ],
)
def test_invalid_intent_and_empty_query_are_400(
    overrides: dict[str, Any],
    expected_code: str,
) -> None:
    response = _client(StubSearcher()).post(
        ROUTE,
        headers=_headers(),
        json=_body(_ticket(), **overrides),
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == expected_code


@pytest.mark.parametrize(
    ("result", "code"),
    [
        ({"error_type": "judge_not_configured"}, "dependency_unavailable"),
        ({"error_type": "unexpected_failure"}, "search_failed"),
        ({"error_type": "reasoning_as_retrieval_required"}, "search_failed"),
    ],
)
def test_explicit_search_errors_are_mapped(
    result: dict[str, Any],
    code: str,
) -> None:
    response = _client(StubSearcher({**result, "sources": [], "retrieval": {}})).post(
        ROUTE,
        headers=_headers(),
        json=_body(_ticket()),
    )
    assert response.status_code == 200
    assert response.json()["outcome"] == "unavailable"
    assert response.json()["reason_code"] == code


@pytest.mark.parametrize(
    ("result", "reason"),
    [
        ({"error_type": "search_timeout"}, "search_timeout"),
        ({"error_type": "fts_query_failed"}, "search_failed"),
        (
            {"error_type": "fts_schema_mismatch", "needs_reindex": True},
            "index_unavailable",
        ),
    ],
)
def test_index_errors_never_call_web(
    monkeypatch: pytest.MonkeyPatch,
    result: dict[str, Any],
    reason: str,
) -> None:
    async def web_failed(*args, **kwargs):
        del args, kwargs
        pytest.fail("unavailable cannot invoke web")

    monkeypatch.setattr(FallbackWebSearch, "search", web_failed)
    response = _client(StubSearcher({**result, "sources": [], "retrieval": {}})).post(
        ROUTE,
        headers=_headers(),
        json=_body(_ticket()),
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["outcome"] == "unavailable"
    assert payload["reason_code"] == reason
    assert payload["sources"] == []


def test_empty_success_and_degraded_warnings_are_preserved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    retrieval = {
        "degraded": True,
        "warnings": ["judge_unavailable", "low_quality_evidence"],
        "qgate": {"status": "degraded"},
    }
    searcher = StubSearcher({"provider": "library_search", "sources": [], "retrieval": retrieval})

    async def web_failed(*args, **kwargs):
        del args, kwargs
        return WebResult(
            status="error",
            reason="web_search_failed",
            search_calls=1,
        )

    monkeypatch.setattr(FallbackWebSearch, "search", web_failed)
    response = _client(searcher).post(
        ROUTE,
        headers=_headers(),
        json=_body(_ticket()),
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["sources"] == []
    assert payload["returned_count"] == 0
    assert (payload["outcome"], payload["reason_code"]) == ("weak", "no_sources")
    assert (
        "Web supplement failed: web_search_failed; KB outcome and candidates retained."
        in payload["notes"]
    )
    assert "retrieval" not in payload


def test_response_and_logs_never_echo_bearer_secret_or_grant(caplog) -> None:
    caplog.set_level(logging.DEBUG)
    grant = _ticket()
    client = _client(StubSearcher())
    response = client.post(
        ROUTE,
        headers=_headers(WRONG_TOKEN),
        content=json.dumps(_body(grant)),
    )
    rendered = response.text + caplog.text
    assert response.status_code == 401
    assert TOKEN not in rendered
    assert WRONG_TOKEN not in rendered
    assert SECRET not in rendered
    assert grant not in rendered


def test_mount_is_disabled_without_configuration() -> None:
    app = FastAPI()
    assert mount_tm_retrieval(app, {}) is False
    assert all(route.path != ROUTE for route in app.routes)


def test_partial_configuration_is_not_mounted_or_logged_with_values(caplog) -> None:
    caplog.set_level(logging.WARNING)
    app = FastAPI()
    assert mount_tm_retrieval(app, {"TM_RETRIEVAL_SECRET": SECRET}) is False
    assert all(route.path != ROUTE for route in app.routes)
    assert SECRET not in caplog.text


def test_complete_configuration_registers_the_route_once() -> None:
    app = FastAPI()
    environ = {
        "TM_RETRIEVAL_SECRET": SECRET,
        "TM_RETRIEVAL_TOKEN": TOKEN,
    }
    assert mount_tm_retrieval(app, environ) is True
    assert mount_tm_retrieval(app, environ) is True
    routes = [
        nested
        for route in app.routes
        for nested in getattr(
            getattr(route, "original_router", None),
            "routes",
            (),
        )
    ]
    assert sum(getattr(route, "path", None) == ROUTE for route in routes) == 1


def test_retrieval_request_accepts_missing_intent() -> None:
    request = RetrievalSearchV5Request.model_validate(_body(_ticket(), intent=None))
    assert request.intent is None


@pytest.mark.asyncio
async def test_production_searcher_passes_intent_to_library_search(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    resource = KnowledgeResource(
        id="admin:kb:calculus",
        name="calculus",
        base_dir=tmp_path,
        source="admin",
    )
    calls: list[dict[str, Any]] = []

    class FakeRagService:
        def __init__(self, *, kb_base_dir: str) -> None:
            self.kb_base_dir = kb_base_dir

        def _resolve_provider(self, kb_name: str) -> str:
            assert kb_name == "calculus"
            return "library_search"

        async def search(self, query: str, kb_name: str, **kwargs: Any) -> dict[str, Any]:
            calls.append({"query": query, "kb_name": kb_name, **kwargs})
            return {"sources": [], "retrieval": {}}

    monkeypatch.setattr(retrieval_service_module, "resolve_for_rag", lambda name: resource)
    monkeypatch.setattr(retrieval_service_module, "RAGService", FakeRagService)
    intent = RetrievalIntent(intent_id="proof", required_types=("证明",))

    await LibrarySearchKbSearcher().search(
        kb_name="calculus",
        query="show the proof",
        top_k=8,
        intent=intent,
    )

    assert calls == [
        {
            "query": "show the proof",
            "kb_name": "calculus",
            "top_k": 8,
            "intent": intent,
            # The adapter opts in to the trace only when the flag is "1".
            "keep_retrieval_trace": False,
        }
    ]


@pytest.mark.asyncio
async def test_production_searcher_rejects_non_library_search_provider(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    resource = KnowledgeResource(
        id="admin:kb:calculus",
        name="calculus",
        base_dir=tmp_path,
        source="admin",
    )

    class FakeRagService:
        def __init__(self, *, kb_base_dir: str) -> None:
            del kb_base_dir

        def _resolve_provider(self, kb_name: str) -> str:
            del kb_name
            return "unsupported_provider"

    monkeypatch.setattr(retrieval_service_module, "resolve_for_rag", lambda name: resource)
    monkeypatch.setattr(retrieval_service_module, "RAGService", FakeRagService)
    with pytest.raises(KbProviderUnsupported):
        await LibrarySearchKbSearcher().search(
            kb_name="calculus",
            query="question",
            top_k=10,
            intent=RetrievalIntent(intent_id="none"),
        )


def test_endpoint_maps_non_library_search_provider_to_conflict(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    resource = KnowledgeResource(
        id="admin:kb:calculus",
        name="calculus",
        base_dir=tmp_path,
        source="admin",
    )

    class FakeRagService:
        def __init__(self, *, kb_base_dir: str) -> None:
            del kb_base_dir

        def _resolve_provider(self, kb_name: str) -> str:
            del kb_name
            return "unsupported_provider"

    monkeypatch.setattr(retrieval_service_module, "resolve_for_rag", lambda name: resource)
    monkeypatch.setattr(retrieval_service_module, "RAGService", FakeRagService)

    response = _client(LibrarySearchKbSearcher()).post(
        ROUTE,
        headers=_headers(),
        json=_body(_ticket()),
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "kb_provider_unsupported"


# ---- Trace never crosses the HTTP boundary; a degraded reply keeps its figures


def _failed_kb_result(trace: dict[str, Any] | None = None) -> dict[str, Any]:
    retrieval: dict[str, Any] = {
        "degraded": True,
        "warnings": [],
        "qgate": {"status": "failed"},
        "jev_usage": {"input_tokens": 5, "cost": 0.001},
    }
    if trace is not None:
        retrieval["trace"] = trace
    return {
        "provider": "library_search",
        "sources": [
            {"chunk_id": "low", "text": "Synthetic evidence.", "score": 0.1, "bm25_score": 9.0},
            {"chunk_id": "high", "text": "Synthetic evidence.", "score": 0.3, "bm25_score": 1.0},
        ],
        "figures": [{"figure_id": "f1"}],
        "figure_candidates_count": 1,
        "retrieval": retrieval,
    }


def _reject_web(monkeypatch: pytest.MonkeyPatch) -> None:

    async def web_rejected(*args: Any, **kwargs: Any) -> WebResult:
        del args, kwargs
        return WebResult(status="rejected", reason="no_result")

    monkeypatch.setattr(FallbackWebSearch, "search", web_rejected)


def test_endpoint_strips_retrieval_trace_even_when_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEEPTUTOR_LIBRARY_SEARCH_TRACE", "1")
    result = {
        "provider": "library_search",
        "sources": [{"chunk_id": "c1", "text": "Synthetic evidence.", "score": 0.8}],
        "retrieval": {
            "degraded": False,
            "warnings": [],
            "qgate": {"status": "passed"},
            "trace": {"fts_candidates": [{"chunk_id": "c1"}]},
        },
    }
    response = _client(StubSearcher(result)).post(ROUTE, headers=_headers(), json=_body(_ticket()))
    assert response.status_code == 200
    payload = response.json()
    assert "trace" not in payload and "retrieval" not in payload


def test_service_trace_carries_degraded_level(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    monkeypatch.setenv("DEEPTUTOR_LIBRARY_SEARCH_TRACE", "1")
    _reject_web(monkeypatch)
    service = TmRetrievalService(
        RetrievalGrantVerifier(SECRET, clock=lambda: NOW),
        StubSearcher(_failed_kb_result(trace={"lanes": []})),
        clock=lambda: NOW,
    )
    response = asyncio.run(service.handle(RetrievalSearchV5Request(**_body(_ticket())))).model_dump(
        mode="json", exclude_unset=True
    )
    assert response["reason_code"] == "low_match"
    assert {item["chunk_id"] for item in response["sources"]} == {"high", "low"}
    assert response["figures"] == [
        {
            "figure_id": "f1",
            "source_identity": "public_reference",
            "material_role": "none",
            "library_ref": "kb-a",
        }
    ]
    assert response["figure_candidates_count"] == 1
    assert "retrieval" not in response


def test_degraded_payload_over_http_has_no_trace(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEPTUTOR_LIBRARY_SEARCH_TRACE", "1")
    _reject_web(monkeypatch)
    response = _client(StubSearcher(_failed_kb_result(trace={"lanes": []}))).post(
        ROUTE, headers=_headers(), json=_body(_ticket())
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["outcome"] == "weak"
    assert payload["reason_code"] == "low_match"
    assert "trace" not in payload and "retrieval" not in payload


def test_web_judge_unavailable_still_degrades_to_kb(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    async def web_judge_down(*args: Any, **kwargs: Any) -> WebResult:
        del args, kwargs
        return WebResult(status="error", reason="judge_unavailable", search_calls=1)

    monkeypatch.setattr(FallbackWebSearch, "search", web_judge_down)
    service = TmRetrievalService(
        RetrievalGrantVerifier(SECRET, clock=lambda: NOW),
        StubSearcher(_failed_kb_result()),
        clock=lambda: NOW,
    )
    response = asyncio.run(service.handle(RetrievalSearchV5Request(**_body(_ticket())))).model_dump(
        mode="json", exclude_unset=True
    )
    assert response["outcome"] == "weak"
    assert any("judge_unavailable" in note for note in response["notes"])


@pytest.mark.parametrize(("flag", "expected"), [("1", True), ("0", False), (None, False)])
def test_library_search_searcher_opts_in_to_trace_only_with_flag(
    monkeypatch: pytest.MonkeyPatch,
    flag: str | None,
    expected: bool,
) -> None:
    import asyncio

    from deeptutor.services.rag import service as rag_service_module

    if flag is None:
        monkeypatch.delenv("DEEPTUTOR_LIBRARY_SEARCH_TRACE", raising=False)
    else:
        monkeypatch.setenv("DEEPTUTOR_LIBRARY_SEARCH_TRACE", flag)
    seen: dict[str, Any] = {}

    async def fake_search(self: Any, query: str, kb_name: str, **kwargs: Any) -> dict[str, Any]:
        del self, query, kb_name
        seen.update(kwargs)
        return {"sources": [], "retrieval": {}}

    monkeypatch.setattr(rag_service_module.RAGService, "search", fake_search)
    monkeypatch.setattr(
        rag_service_module.RAGService, "_resolve_provider", lambda self, _name: "library_search"
    )
    asyncio.run(LibrarySearchKbSearcher().search(kb_name="kb-a", query="q", top_k=3, intent=None))
    assert seen["keep_retrieval_trace"] is expected


# ---- The final JEV floor never feeds an empty list to the web fallback ----


def test_floor_on_all_below_floor_still_gives_kb_degraded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    result = {
        "provider": "library_search",
        "sources": [
            {"chunk_id": "c1", "text": "Synthetic theorem.", "score": 0.4},
        ],
        "retrieval": {"qgate": {"status": "passed"}, "degraded": True},
    }
    _reject_web(monkeypatch)
    service = TmRetrievalService(
        RetrievalGrantVerifier(SECRET, clock=lambda: NOW), StubSearcher(result), clock=lambda: NOW
    )
    response = asyncio.run(service.handle(RetrievalSearchV5Request(**_body(_ticket())))).model_dump(
        mode="json", exclude_unset=True
    )
    assert response["outcome"] == "weak"
    assert response["sources"]


def test_high_rerank_score_skips_web(
    monkeypatch: pytest.MonkeyPatch,
    library_search,
    tmp_path: Path,
) -> None:
    seed_library(
        tmp_path / "kb-a",
        library_search.fresh_label(),
        {"theorem.txt": "The mean value theorem connects endpoint change and derivative."},
    )
    library_search.models.score = lambda _query, _text: 0.8

    async def web_must_not_run(*args: Any, **kwargs: Any) -> WebResult:
        raise AssertionError("web is skipped when the KB evidence is close enough")

    monkeypatch.setattr(FallbackWebSearch, "search", web_must_not_run)
    response = _client(LibrarySearchKbSearcher()).post(
        ROUTE,
        headers=_headers(),
        json=_body(_ticket(), intent=None, query="mean value theorem"),
    )
    assert response.status_code == 200
    assert response.json()["outcome"] == "results", (
        response.json(),
        library_search.models.requests,
    )
    assert "mean value theorem" in response.json()["sources"][0]["text"].lower()


SEMANTIC_NOTE = (
    "Semantic recall unavailable (vector_index_missing); keyword candidates were still reranked."
)


def _search_real_library(
    monkeypatch: pytest.MonkeyPatch,
    library_search,
    tmp_path: Path,
    *,
    score: float,
    vector_enabled: bool,
    failure: str = "",
) -> tuple[dict[str, Any], list[str]]:
    """Ask the bridge about a real service library while one model operation fails."""
    library_search.models.failure = failure
    seed_library(
        tmp_path / "kb-a",
        library_search.fresh_label(),
        {"theorem.txt": "The mean value theorem connects endpoint change and derivative."},
        vector_enabled=vector_enabled,
    )
    library_search.models.score = lambda _query, _text: score
    web_queries: list[str] = []

    async def web_rejected(_self: Any, query: str, *args: Any, **kwargs: Any) -> WebResult:
        del args, kwargs
        web_queries.append(query)
        return WebResult(status="rejected", reason="no_result")

    monkeypatch.setattr(FallbackWebSearch, "search", web_rejected)
    response = _client(LibrarySearchKbSearcher()).post(
        ROUTE,
        headers=_headers(),
        json=_body(_ticket(), intent=None, query="mean value theorem"),
    )
    assert response.status_code == 200, response.text
    return response.json(), web_queries


@pytest.mark.parametrize(
    "score,outcome,reason,web_called",
    [(0.8, "results", "retrieved", False), (0.2, "weak", "low_match", True)],
)
def test_lost_vector_recall_with_reranking_still_measures_the_match(
    monkeypatch: pytest.MonkeyPatch,
    library_search,
    tmp_path: Path,
    score: float,
    outcome: str,
    reason: str,
    web_called: bool,
) -> None:
    """A library whose vectors could not be computed is still reranked and judged by score."""
    body, web_queries = _search_real_library(
        monkeypatch,
        library_search,
        tmp_path,
        score=score,
        vector_enabled=True,
        failure="embeddings",
    )
    assert (body["outcome"], body["reason_code"]) == (outcome, reason), body
    assert body["sources"][0]["score"] == score
    assert SEMANTIC_NOTE in body["notes"]
    assert web_queries == (["mean value theorem"] if web_called else [])
    assert any(row["kind"] == "rerank" for row in library_search.models.requests)


def test_failed_reranking_is_unmeasured_and_skips_web(
    monkeypatch: pytest.MonkeyPatch,
    library_search,
    tmp_path: Path,
) -> None:
    body, web_queries = _search_real_library(
        monkeypatch,
        library_search,
        tmp_path,
        score=0.2,
        vector_enabled=False,
        failure="rerank",
    )
    assert (body["outcome"], body["reason_code"]) == ("weak", "match_unmeasured"), body
    assert [source["score"] for source in body["sources"]] == [None]
    assert "Search diagnostic: dependency_unavailable." in body["notes"]
    assert SEMANTIC_NOTE not in body["notes"]
    assert web_queries == []


def test_lost_vector_recall_and_failed_reranking_is_unmeasured_without_a_rerank_note(
    monkeypatch: pytest.MonkeyPatch,
    library_search,
    tmp_path: Path,
) -> None:
    body, web_queries = _search_real_library(
        monkeypatch,
        library_search,
        tmp_path,
        score=0.8,
        vector_enabled=True,
        failure="embeddings,rerank",
    )
    assert (body["outcome"], body["reason_code"]) == ("weak", "match_unmeasured"), body
    assert [source["score"] for source in body["sources"]] == [None]
    assert "Search diagnostic: dependency_unavailable." in body["notes"]
    assert not any("still reranked" in note for note in body["notes"]), body["notes"]
    assert web_queries == []


def test_an_undegraded_low_match_still_goes_to_web(
    monkeypatch: pytest.MonkeyPatch,
    library_search,
    tmp_path: Path,
) -> None:
    body, web_queries = _search_real_library(
        monkeypatch, library_search, tmp_path, score=0.2, vector_enabled=False
    )
    assert (body["outcome"], body["reason_code"]) == ("weak", "low_match"), body
    assert body["sources"][0]["score"] == 0.2
    assert not any("unavailable" in note for note in body["notes"]), body["notes"]
    assert web_queries == ["mean value theorem"]


def test_an_all_fallback_pool_with_unmeasured_match_skips_web(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    result = {
        "provider": "library_search",
        "sources": [
            {
                "chunk_id": "fb",
                "text": "Synthetic evidence.",
                "score": 0.9,
                "bm25_score": 3.0,
                "discipline_fallback": True,
            }
        ],
        "retrieval": {
            "degraded": True,
            "warnings": [],
            "qgate": {"status": "failed"},
        },
    }
    web_calls: list[int] = []

    async def web_rejected(*args: Any, **kwargs: Any) -> WebResult:
        del args, kwargs
        web_calls.append(1)
        return WebResult(status="rejected", reason="no_result")

    monkeypatch.setattr(FallbackWebSearch, "search", web_rejected)
    service = TmRetrievalService(
        RetrievalGrantVerifier(SECRET, clock=lambda: NOW), StubSearcher(result), clock=lambda: NOW
    )
    response = asyncio.run(
        service.handle(RetrievalSearchV5Request(**_body(_ticket(), intent=None)))
    ).model_dump(mode="json", exclude_unset=True)
    assert web_calls == [], "match_unmeasured must not fall back to web"
    assert response["outcome"] == "weak"
    assert response["reason_code"] == "match_unmeasured"
    assert [source["chunk_id"] for source in response["sources"]] == [
        "fb"
    ]  # still returned and marked
    assert response["sources"][0]["discipline_fallback"] is True


def test_a_fitting_row_still_skips_web_recall(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    result = {
        "provider": "library_search",
        "sources": [
            {"chunk_id": "in", "text": "Synthetic evidence.", "score": 0.8, "bm25_score": 1.0}
        ],
        "retrieval": {"degraded": False, "warnings": [], "qgate": {"status": "passed"}},
    }

    async def web_must_not_run(*args: Any, **kwargs: Any) -> WebResult:
        del args, kwargs
        raise AssertionError("a fitting row above the threshold still skips web")

    monkeypatch.setattr(FallbackWebSearch, "search", web_must_not_run)
    service = TmRetrievalService(
        RetrievalGrantVerifier(SECRET, clock=lambda: NOW), StubSearcher(result), clock=lambda: NOW
    )
    response = asyncio.run(
        service.handle(RetrievalSearchV5Request(**_body(_ticket(), intent=None)))
    ).model_dump(mode="json", exclude_unset=True)
    assert response["outcome"] == "results"
    assert [source["chunk_id"] for source in response["sources"]] == ["in"]


def test_a_mixed_pool_counts_only_the_non_fallback_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    result = {
        "provider": "library_search",
        "sources": [
            {
                "chunk_id": "fb",
                "text": "Synthetic evidence.",
                "score": 0.9,
                "bm25_score": 3.0,
                "discipline_fallback": True,
            },
            {"chunk_id": "in", "text": "Synthetic evidence.", "score": 0.2, "bm25_score": 1.0},
        ],
        "retrieval": {"degraded": True, "warnings": [], "qgate": {"status": "failed"}},
    }
    web_calls: list[int] = []

    async def web_rejected(*args: Any, **kwargs: Any) -> WebResult:
        del args, kwargs
        web_calls.append(1)
        return WebResult(status="rejected", reason="no_result")

    monkeypatch.setattr(FallbackWebSearch, "search", web_rejected)
    service = TmRetrievalService(
        RetrievalGrantVerifier(SECRET, clock=lambda: NOW), StubSearcher(result), clock=lambda: NOW
    )
    response = asyncio.run(
        service.handle(RetrievalSearchV5Request(**_body(_ticket(), intent=None)))
    ).model_dump(mode="json", exclude_unset=True)
    assert web_calls == [1], "the fallback row's 0.9 must not be what skips web"
    assert response["outcome"] == "weak"
    assert response["reason_code"] == "low_match"
    assert {source["chunk_id"] for source in response["sources"]} == {"fb", "in"}
    assert {
        source["chunk_id"]: source.get("discipline_fallback") for source in response["sources"]
    } == {
        "fb": True,
        "in": None,
    }


@pytest.mark.parametrize("status", ["passed", "unavailable"])
@pytest.mark.parametrize("score", [None, 0.2])
def test_qgate_does_not_bypass_web_with_low_or_missing_score(monkeypatch, status, score) -> None:
    import asyncio

    calls = []

    async def rejected(*args, **kwargs):
        calls.append(1)
        return WebResult(status="rejected", reason="no_results")

    monkeypatch.setattr(FallbackWebSearch, "search", rejected)
    result = {
        "provider": "library_search",
        "sources": [{"chunk_id": "c1", "text": "Synthetic evidence.", "score": score}],
        "retrieval": {"qgate": {"status": status}},
    }
    service = TmRetrievalService(
        RetrievalGrantVerifier(SECRET, clock=lambda: NOW), StubSearcher(result), clock=lambda: NOW
    )
    response = asyncio.run(
        service.handle(RetrievalSearchV5Request(**_body(_ticket(), intent=None)))
    ).model_dump(mode="json", exclude_unset=True)
    expected_reason = (
        "low_match" if status == "passed" and score is not None else "match_unmeasured"
    )
    assert calls == ([1] if expected_reason == "low_match" else [])
    assert response["outcome"] == "weak"
    assert response["reason_code"] == expected_reason


def test_wire_model_rejects_internal_figure_diagnostics() -> None:
    from pydantic import ValidationError

    from deeptutor.adapters.tm_service.retrieval_search_v5_contract import RetrievalSearchV5Response

    with pytest.raises(ValidationError):
        RetrievalSearchV5Response.model_validate(
            {
                "schema_version": "dt.retrieval_search.v5",
                "material_kind": "reference",
                "outcome": "weak",
                "reason_code": "no_sources",
                "sources": [],
                "notes": [],
                "retrieval": {"figure_selection": {"candidate_scores": []}},
            }
        )
