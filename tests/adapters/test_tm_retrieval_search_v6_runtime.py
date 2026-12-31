"""Execution-path outcomes and web fallback policy over synthetic provider dependencies."""

from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from deeptutor.adapters.tm_service import retrieval_search_v6_runtime as runtime
from deeptutor.adapters.tm_service import retrieval_service as service_module
from deeptutor.adapters.tm_service.contracts import RetrievalSourceItem
from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantVerifier
from deeptutor.adapters.tm_service.retrieval_search_v6_contract import (
    RetrievalSearchV6Request,
    RetrievalSearchV6Response,
)
from deeptutor.adapters.tm_service.retrieval_service import RetrievalHttpError, TmRetrievalService
from deeptutor.services.rag.pipelines.library_search.web_fallback import (
    FallbackWebSearch,
    WebResult,
)
from tests.adapters.test_tm_retrieval_endpoint import NOW, SECRET, _body, _ticket

SOURCE = {"chunk_id": "synthetic-c", "text": "Synthetic theorem.", "score": 0.8}
HEALTHY = {"sources": [SOURCE], "retrieval": {"qgate": {"status": "passed"}}}


@pytest.fixture
def harness(monkeypatch, tmp_path):
    async def inline(func, /, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", inline)
    config = tmp_path / "kb_config.json"
    config.write_text(
        json.dumps(
            {"knowledge_bases": {"kb-a": {"purpose": "textbook", "rag_provider": "library_search"}}}
        )
    )
    library = tmp_path / "kb-a"
    library.mkdir()
    (library / "metadata.json").write_text(
        json.dumps(
            {
                "library_search_documents": {
                    document_id: {"document_id": document_id, "path": path}
                    for document_id, path in {
                        "id-other": "other",
                        "id-keep": "keep",
                        "id-drop": "drop",
                        "id-book": "book",
                        "id-synthetic-book": "synthetic-book",
                    }.items()
                }
            }
        )
    )
    resource = SimpleNamespace(base_dir=tmp_path, name="kb-a")
    monkeypatch.setattr(service_module, "resolve_for_rag", lambda name: resource)
    search = AsyncMock(return_value=deepcopy(HEALTHY))
    service = TmRetrievalService(
        RetrievalGrantVerifier(SECRET, clock=lambda: NOW),
        SimpleNamespace(search=search),
        clock=lambda: NOW,
        course_books=SimpleNamespace(books_for_turn=lambda turn, session_id="": []),
    )
    web = AsyncMock(return_value=WebResult(status="error", reason="web_search_failed"))
    monkeypatch.setattr(FallbackWebSearch, "search", web)
    return SimpleNamespace(
        service=service,
        search=search,
        web=web,
        config=config,
        resource=resource,
        request=RetrievalSearchV6Request.model_validate(_body(_ticket(), intent=None)),
    )


FAILURES = [
    *((code, "index_unavailable") for code in sorted(runtime._INDEX_ERRORS)),
    *((code, "configuration_unavailable") for code in sorted(runtime._CONFIG_ERRORS)),
    *((code, "dependency_unavailable") for code in sorted(runtime._DEPENDENCY_ERRORS)),
    ("search_timeout", "search_timeout"),
    ("hybrid_deadline", "search_timeout"),
    ("fts_query_failed", "search_failed"),
    ("hybrid_failed", "search_failed"),
    ("unexpected_provider_error", "search_failed"),
    ("embedding_binding_unavailable", "search_failed"),
]


@pytest.mark.parametrize("code,reason", FAILURES)
def test_explicit_provider_failures_are_terminal(harness, code, reason):
    harness.search.return_value = {"error_type": code, "sources": [SOURCE]}
    response = asyncio.run(harness.service.handle(harness.request))
    assert (response.outcome, response.reason_code, response.sources) == ("unavailable", reason, [])
    assert response.notes
    harness.web.assert_not_awaited()


@pytest.mark.parametrize(
    "error,reason",
    [
        (TimeoutError("secret"), "search_timeout"),
        (ImportError("secret"), "dependency_unavailable"),
        (RuntimeError("secret"), "search_failed"),
    ],
)
def test_authorized_execution_exceptions(harness, error, reason):
    harness.search.side_effect = error
    response = asyncio.run(harness.service.handle(harness.request))
    assert (response.outcome, response.reason_code) == ("unavailable", reason)
    assert "secret" not in str(response.notes)
    harness.web.assert_not_awaited()


@pytest.mark.parametrize(
    "payload",
    [None, [], {}, {"sources": "bad"}, {"sources": [42]}, {"sources": [{"chunk_id": "c"}]}],
)
def test_malformed_provider_result(harness, payload):
    harness.search.return_value = payload
    response = asyncio.run(harness.service.handle(harness.request))
    assert (response.outcome, response.reason_code) == ("unavailable", "search_failed")
    harness.web.assert_not_awaited()


@pytest.mark.parametrize(
    "config",
    [None, "{bad", "[]", "{}", '{"knowledge_bases": []}', '{"knowledge_bases": {"kb-a": []}}'],
)
def test_required_configuration_failure(harness, config):
    if config is None:
        harness.config.unlink()
    else:
        harness.config.write_text(config)
    response = asyncio.run(harness.service.handle(harness.request))
    assert (response.outcome, response.reason_code) == ("unavailable", "configuration_unavailable")
    harness.search.assert_not_awaited()
    harness.web.assert_not_awaited()


@pytest.mark.parametrize("provider", [123, ["library_search"], {}, False, 0])
def test_asgi_non_string_provider_is_configuration_unavailable(harness, provider):
    from tests.contracts.helpers import CONTRACTS, errors

    harness.config.write_text(
        json.dumps({"knowledge_bases": {"kb-a": {"purpose": "textbook", "rag_provider": provider}}})
    )
    with pytest.raises(ValueError, match="invalid rag_provider"):
        runtime.resolve_search_provider(harness.resource.base_dir, "kb-a")
    response = asyncio.run(post_asgi(harness, harness.request.model_dump()))
    assert response.status_code == 200
    payload = response.json()
    assert (payload["outcome"], payload["reason_code"], payload["sources"]) == (
        "unavailable",
        "configuration_unavailable",
        [],
    )
    assert errors(CONTRACTS / "dt.retrieval_search.v6.json", "response", payload) == []
    harness.search.assert_not_awaited()
    harness.web.assert_not_awaited()


@pytest.mark.parametrize(
    "key", [TmRetrievalService._DEADLINE_ENV, TmRetrievalService._WEB_DEADLINE_ENV]
)
@pytest.mark.parametrize("value", ["bad", "0", "nan", "inf", "-1"])
def test_invalid_deadline_configuration(harness, monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    response = asyncio.run(harness.service.handle(harness.request))
    assert response.reason_code == "configuration_unavailable"
    harness.search.assert_not_awaited()
    harness.web.assert_not_awaited()


@pytest.mark.parametrize("purpose", [None, "", "unknown", 42, "manual"])
def test_readable_untagged_or_nontextbook_is_completed(harness, purpose):
    harness.config.write_text(json.dumps({"knowledge_bases": {"kb-a": {"purpose": purpose}}}))
    response = asyncio.run(harness.service.handle(harness.request))
    assert (response.outcome, response.reason_code) == ("weak", "no_sources")
    assert response.notes
    harness.search.assert_not_awaited()
    harness.web.assert_awaited_once()


def test_runtime_preserves_provider_material_role(harness):
    answer_page = {
        **SOURCE,
        "document_id": "id-book",
        "document_key": "book.pdf",
        "page_index": 3,
        "material_role": "answer",
    }
    harness.search.return_value = {
        "sources": [answer_page],
        "retrieval": {"qgate": {"status": "passed"}},
    }
    response = asyncio.run(harness.service.handle(harness.request))

    assert response.outcome == "results"
    assert response.sources[0].material_role == "answer"
    assert response.sources[0].source_identity == "public_reference"


def test_runtime_omits_a_path_without_registered_document_id(harness):
    harness.search.return_value = {
        "sources": [{**SOURCE, "document_key": "book.pdf"}],
        "retrieval": {"qgate": {"status": "passed"}},
    }

    response = asyncio.run(harness.service.handle(harness.request))

    assert (response.outcome, response.reason_code, response.sources) == ("weak", "no_sources", [])
    assert "without a registered document id" in str(response.notes)


def test_provider_supplied_identity_is_replaced_by_runtime_facts(harness):
    # Identity comes from what the material is to the student; the role is the provider's
    # page label, validated against the closed set and passed through.
    harness.search.return_value = {
        "sources": [{**SOURCE, "source_identity": "from_student", "material_role": "answer"}],
        "retrieval": {"qgate": {"status": "passed"}},
    }

    response = asyncio.run(harness.service.handle(harness.request))

    assert response.sources[0].source_identity == "public_reference"
    assert response.sources[0].material_role == "answer"


@pytest.mark.parametrize("failure,reason", [*FAILURES, (None, "no_sources")])
@pytest.mark.parametrize("candidates", [False, True])
def test_inner_hybrid_fallback_versus_failed_empty_search(harness, failure, reason, candidates):
    harness.search.return_value = {
        "sources": [{**SOURCE, "score": None}] if candidates else [],
        "retrieval": {
            "qgate": {"status": "failed"},
            **({"hybrid_failure": failure} if failure else {}),
        },
    }
    response = asyncio.run(harness.service.handle(harness.request))
    if candidates:
        assert (response.outcome, response.reason_code) == ("weak", "match_unmeasured")
        assert response.sources[0].score is None
        harness.web.assert_not_awaited()
    elif failure:
        assert (response.outcome, response.reason_code) == ("unavailable", reason)
        harness.web.assert_not_awaited()
    else:
        assert (response.outcome, response.reason_code) == ("weak", "no_sources")
        harness.web.assert_awaited_once()


@pytest.mark.parametrize(
    "gate,score,reason",
    [
        ("passed", 0.2, "low_match"),
        ("failed", 0.2, "low_match"),
        ("unavailable", 0.9, "match_unmeasured"),
        (None, 0.9, "match_unmeasured"),
        ("unknown", 0.9, "match_unmeasured"),
        ("passed", None, "match_unmeasured"),
        ("passed", True, "match_unmeasured"),
        ("passed", float("nan"), "match_unmeasured"),
        ("failed", 0.5, "retrieved"),
        ("passed", 0.8, "retrieved"),
    ],
)
def test_final_measured_threshold_and_gate(harness, gate, score, reason):
    harness.search.return_value = {
        "sources": [{**SOURCE, "score": score}],
        "retrieval": {"qgate": {"status": gate}},
    }
    response = asyncio.run(harness.service.handle(harness.request))
    assert response.reason_code == reason
    assert harness.web.await_count == (reason == "low_match")


@pytest.mark.parametrize(
    "outcome,reason,sources,note,scope,allowed",
    [
        ("weak", "low_match", [{"chunk_id": "c", "text": "t", "score": 0.2}], None, None, True),
        ("weak", "no_sources", [], None, None, True),
        ("weak", "no_more_sources", [], None, None, True),
        (
            "weak",
            "match_unmeasured",
            [{"chunk_id": "c", "text": "t", "score": None}],
            "Unmeasured.",
            None,
            False,
        ),
        (
            "results",
            "retrieved",
            [{"chunk_id": "c", "text": "t", "score": 0.8}],
            None,
            None,
            False,
        ),
        ("unavailable", "index_unavailable", [], "Unavailable.", None, False),
        ("weak", "low_match", [{"chunk_id": "c", "text": "t", "score": 0.2}], None, {}, False),
        ("weak", "no_sources", [], None, {}, False),
        ("weak", "no_more_sources", [], None, {}, False),
    ],
)
def test_web_supplement_allowed_policy(outcome, reason, sources, note, scope, allowed):
    kb = RetrievalSearchV6Response.model_validate(
        {
            "schema_version": "dt.retrieval_search.v6",
            "outcome": outcome,
            "reason_code": reason,
            "sources": [
                {
                    "chunk_id": row["chunk_id"],
                    "text": row["text"],
                    "score": row["score"],
                    "source_identity": "public_reference",
                    "material_role": "none",
                }
                for row in sources
            ],
            "notes": [note] if note else [],
        }
    )
    parsed_scope = (
        service_module.RetrievalScope.model_validate(scope) if scope is not None else None
    )
    assert runtime.web_supplement_allowed(kb_response=kb, scope=parsed_scope) is allowed


def test_web_supplement_disallows_unknown_weak_reason():
    kb = SimpleNamespace(outcome="weak", reason_code="judge_unavailable")
    assert runtime.web_supplement_allowed(kb_response=kb, scope=None) is False


@pytest.mark.parametrize("reason", ["low_match", "no_sources"])
@pytest.mark.parametrize(
    "failure",
    [
        "deadline",
        "web_unconfigured",
        "judge_unavailable",
        "web_search_failed",
        "no_results",
        "low_confidence",
    ],
)
def test_every_failed_supplement_retains_each_weak_reason(harness, reason, failure):
    source = {**SOURCE, "score": 0.2 if reason == "low_match" else None}
    harness.search.return_value = {
        "sources": [] if reason == "no_sources" else [source],
        "retrieval": {"qgate": {"status": "failed"}},
    }
    harness.web.return_value = WebResult(status="error", reason=failure, retry_failed=True)
    response = asyncio.run(harness.service.handle(harness.request))
    assert (response.outcome, response.reason_code) == ("weak", reason)
    assert len(response.sources) == (reason != "no_sources")
    assert (
        f"Web supplement failed: {failure}; KB outcome and candidates retained." in response.notes
    )
    assert "Web supplement retry failed; first-round result retained." in response.notes


@pytest.mark.parametrize(
    "rows,reason",
    [
        ([], "no_results"),
        ([{"url": "file:///private"}], "no_results"),
        ([{"url": "http://[bad"}], "no_results"),
        ([{"url": "https://example.edu", "relevance": None}], "match_unmeasured"),
        ([{"url": "https://example.edu", "relevance": True}], "match_unmeasured"),
        ([{"url": "https://example.edu", "relevance": 0.2}], "low_confidence"),
        ([{"url": "https://example.edu", "relevance": 0.5, "score": 0.01}], None),
    ],
)
def test_accepted_flag_requires_allowed_measured_web_material(harness, rows, reason):
    harness.search.return_value = {"sources": [], "figures": [{"figure_id": "f"}]}
    harness.web.return_value = WebResult(
        status="accepted", reason="qualified", sources=[{**SOURCE, **row} for row in rows]
    )
    response = asyncio.run(harness.service.handle(harness.request))
    assert response.figures == [
        {
            "figure_id": "f",
            "source_identity": "public_reference",
            "material_role": "none",
            "library_ref": "kb-a",
        }
    ]
    if reason:
        assert response.reason_code == "no_sources"
        assert any(f"failed: {reason};" in note for note in response.notes)
    else:
        assert response.outcome == "results"
        assert response.sources[0].score == 0.5


@pytest.mark.parametrize("phase", ["search", "web"])
def test_cancellation_propagates(harness, phase):
    if phase == "search":
        harness.search.side_effect = asyncio.CancelledError
    else:
        harness.search.return_value = {"sources": []}
        harness.web.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(harness.service.handle(harness.request))
    if phase == "search":
        harness.web.assert_not_awaited()


@pytest.mark.parametrize("scope", [{}, {"document_ids": ["id-other"]}])
def test_hard_scope_forbids_web_even_when_empty(harness, scope):
    request = RetrievalSearchV6Request.model_validate(
        {**harness.request.model_dump(), "scope": scope}
    )
    harness.search.return_value = {"sources": []}
    response = asyncio.run(harness.service.handle(request))
    assert response.reason_code == "no_sources"
    assert "Web supplement skipped: scope." in response.notes
    harness.web.assert_not_awaited()


def test_match_unmeasured_with_scope_does_not_report_scope_skip(harness):
    request = RetrievalSearchV6Request.model_validate({**harness.request.model_dump(), "scope": {}})
    harness.search.return_value = {
        "sources": [{**SOURCE, "score": None}],
        "retrieval": {"qgate": {"status": "unavailable"}},
    }
    response = asyncio.run(harness.service.handle(request))
    assert (response.outcome, response.reason_code) == ("weak", "match_unmeasured")
    assert "Web supplement skipped: scope." not in response.notes
    harness.web.assert_not_awaited()


@pytest.mark.parametrize("field", ["discipline_fallback", "discipline_match", "backfill"])
def test_eligible_max_uses_only_returned_fitting_sources(harness, field):
    high = {**SOURCE, field: False if field == "discipline_match" else True}
    harness.search.return_value = {
        "sources": [high, {**SOURCE, "chunk_id": "low", "score": 0.2}],
        "retrieval": {"qgate": {"status": "passed"}},
    }
    response = asyncio.run(harness.service.handle(harness.request))
    assert response.reason_code == ("retrieved" if field == "backfill" else "low_match")


def test_required_binding_and_optional_metadata(harness, monkeypatch):
    from deeptutor.services.rag.factory import DEFAULT_PROVIDER

    harness.config.write_text('{"knowledge_bases": {"kb-a": {}}}')
    assert runtime.resolve_search_provider(harness.resource.base_dir, "kb-a") == DEFAULT_PROVIDER
    harness.config.write_text("{bad")
    with pytest.raises(ValueError):
        runtime.resolve_search_provider(harness.resource.base_dir, "kb-a")


@pytest.mark.parametrize(
    "kind,status,code",
    [
        ("provider", 409, "kb_provider_unsupported"),
        ("ambiguity", 409, "kb_purpose_ambiguous"),
        ("access", 403, "kb_forbidden"),
        ("grant", 403, "grant_invalid"),
    ],
)
def test_http_failures_remain_errors(harness, kind, status, code, monkeypatch):
    if kind == "provider":
        harness.config.write_text(
            '{"knowledge_bases": {"kb-a": {"purpose": "textbook", "rag_provider": "unsupported_provider"}}}'
        )
    elif kind == "ambiguity":
        monkeypatch.setattr(
            harness.service, "_resolve_route", lambda *args: (SimpleNamespace(ambiguous=True), None)
        )
    elif kind == "access":
        monkeypatch.setattr(service_module, "resolve_for_rag", lambda name: None)
    else:
        harness.request = harness.request.model_copy(update={"grant": "invalid"})
    with pytest.raises(RetrievalHttpError) as exc:
        asyncio.run(harness.service.handle(harness.request))
    assert (exc.value.status, exc.value.code) == (status, code)
    harness.web.assert_not_awaited()


async def post_asgi(harness, body, *, authorized=True):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from deeptutor.adapters.tm_service.retrieval_endpoint import TmRetrievalEndpoint
    from tests.adapters.test_tm_retrieval_endpoint import ROUTE, _headers, _settings

    app = FastAPI()
    app.include_router(TmRetrievalEndpoint(_settings(), harness.service).build_router())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://synthetic") as client:
        return await client.post(ROUTE, headers=_headers() if authorized else {}, json=body)


@pytest.mark.parametrize("status", ["used", "fallback_split", "skipped", None])
def test_asgi_concept_diagnostics_stay_internal(harness, status):
    facts = harness.search.return_value["retrieval"]
    facts["concept_coverage"] = [{"concept": "synthetic", "qualified": 1, "returned": 1}]
    if status is not None:
        facts["concept_plan"] = {"status": status}
    response = asyncio.run(post_asgi(harness, harness.request.model_dump()))
    assert response.status_code == 200
    body = response.json()
    assert (body["outcome"], body["reason_code"]) == ("results", "retrieved")
    assert body["sources"][0]["chunk_id"] == SOURCE["chunk_id"]
    assert {"retrieval", "trace", "concept_coverage"}.isdisjoint(body)
    harness.web.assert_not_awaited()


@pytest.mark.parametrize("extra", [{}, {"intent_label": "ignored", "confidence": 0.9}])
def test_asgi_intent_reaches_provider_without_a_wire_trace(harness, extra):
    expected = {
        "intent_id": "proof",
        "intent_text": "find the theorem",
        "required_types": ["定理陈述"],
    }
    body = {**harness.request.model_dump(), "intent": {**expected, **extra}}
    response = asyncio.run(post_asgi(harness, body))
    assert response.status_code == 200
    assert harness.search.call_args.kwargs["intent"].to_public() == expected
    assert "trace" not in response.json()
    harness.web.assert_not_awaited()


@pytest.mark.parametrize("code,reason", FAILURES)
@pytest.mark.parametrize("with_sources", [False, True])
@pytest.mark.parametrize("error_field", ["error_type", "error_code"])
def test_asgi_endpoint_serializes_classified_failures(
    harness, code, reason, with_sources, error_field
):
    from tests.contracts.helpers import CONTRACTS, errors

    harness.search.return_value = {
        error_field: code,
        **({"sources": [SOURCE]} if with_sources else {}),
    }
    response = asyncio.run(post_asgi(harness, harness.request.model_dump()))
    assert response.status_code == 200
    payload = response.json()
    assert (payload["outcome"], payload["reason_code"]) == ("unavailable", reason)
    assert payload["sources"] == []
    assert code in " ".join(payload["notes"])
    assert errors(CONTRACTS / "dt.retrieval_search.v6.json", "response", payload) == []
    harness.web.assert_not_awaited()


@pytest.mark.parametrize(
    "diagnostic",
    [{}, {"error_type": "embedding_binding_unavailable"}, {"error_code": "unknown_error"}],
)
@pytest.mark.parametrize("with_sources", [False, True])
def test_asgi_reindex_precedes_sources_and_unknown_error(harness, diagnostic, with_sources):
    from tests.contracts.helpers import CONTRACTS, errors

    result = {
        "needs_reindex": True,
        **diagnostic,
        **({"sources": [SOURCE]} if with_sources else {}),
    }
    harness.search.return_value = result
    assert runtime.classify_kb_search(result=result, sources=[], threshold=0.5).reason_code == (
        "index_unavailable"
    )
    response = asyncio.run(post_asgi(harness, harness.request.model_dump()))
    assert response.status_code == 200
    payload = response.json()
    assert (payload["outcome"], payload["reason_code"], payload["sources"]) == (
        "unavailable",
        "index_unavailable",
        [],
    )
    assert errors(CONTRACTS / "dt.retrieval_search.v6.json", "response", payload) == []
    harness.web.assert_not_awaited()


@pytest.mark.parametrize("reason", ["low_match", "no_sources"])
@pytest.mark.parametrize("web_accepted", [False, True])
def test_asgi_weak_outcomes_and_web_upgrade_keep_kb_figures(harness, reason, web_accepted):
    from tests.contracts.helpers import CONTRACTS, errors

    figures = [
        {
            "asset_id": "kb-figure",
            "source_identity": "public_reference",
            "material_role": "none",
            "document_key": "synthetic-book",
            "page_index": 3,
            "book_title": "",
            "library_ref": "kb-a",
        }
    ]
    candidates = (
        []
        if reason == "no_sources"
        else [{**SOURCE, "score": 0.2 if reason == "low_match" else None}]
    )
    harness.search.return_value = {
        "sources": candidates,
        "figures": figures,
        "retrieval": {"qgate": {"status": "failed"}},
    }
    if web_accepted:
        harness.web.return_value = WebResult(
            status="accepted",
            reason="qualified",
            sources=[
                {
                    **SOURCE,
                    "chunk_id": "web-c",
                    "url": "https://example.edu/theorem",
                    "relevance": 0.8,
                }
            ],
        )
    response = asyncio.run(post_asgi(harness, harness.request.model_dump()))
    assert response.status_code == 200
    payload = response.json()
    assert (payload["outcome"], payload["reason_code"]) == (
        ("results", "retrieved") if web_accepted else ("weak", reason)
    )
    assert payload["figures"] == figures
    if web_accepted:
        # Web material goes before the weak candidates; it does not replace them.
        assert [row["chunk_id"] for row in payload["sources"]] == [
            "web-c",
            *(row["chunk_id"] for row in candidates),
        ]
        assert payload["sources"][0]["source_identity"] == "web"
        assert payload["returned_count"] == len(candidates) + 1
    else:
        assert [row["chunk_id"] for row in payload["sources"]] == [
            row["chunk_id"] for row in candidates
        ]
        assert any("Web supplement failed" in note for note in payload["notes"])
    assert errors(CONTRACTS / "dt.retrieval_search.v6.json", "response", payload) == []
    harness.web.assert_awaited_once()


@pytest.mark.parametrize(
    "version,code",
    [
        (None, "bad_request"),
        (42, "bad_request"),
        ({}, "bad_request"),
        ("dt.retrieval_search.v1", "unsupported_schema_version"),
        ("future", "unsupported_schema_version"),
    ],
)
def test_asgi_endpoint_version_precedes_body_shape(harness, version, code):
    body = {"malformed": True}
    if version is not None:
        body["schema_version"] = version
    response = asyncio.run(post_asgi(harness, body))
    assert response.status_code == 400
    assert response.json()["error"]["code"] == code
    harness.search.assert_not_awaited()
    harness.web.assert_not_awaited()


def test_asgi_bearer_and_unexpected_endpoint_defect(harness, monkeypatch):
    response = asyncio.run(post_asgi(harness, {}, authorized=False))
    assert response.status_code == 401
    harness.search.assert_not_awaited()
    monkeypatch.setattr(harness.service, "handle", AsyncMock(side_effect=RuntimeError("secret")))
    response = asyncio.run(post_asgi(harness, harness.request.model_dump()))
    assert response.status_code == 500
    assert response.json() == {"error": {"code": "retrieval_failed", "message": "Retrieval failed"}}


@pytest.mark.parametrize("phase", ["before_search", "after_weak_search"])
def test_total_budget_failure_has_phase_specific_outcome(harness, monkeypatch, phase):
    times = iter([0.0, 2.0] if phase == "before_search" else [0.0, 0.1, 2.0, 2.0])
    monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: next(times)))
    monkeypatch.setattr(harness.service, "_fallback_deadlines", lambda: (1.0, 0.5))
    harness.search.return_value = {"sources": []}
    response = asyncio.run(harness.service.handle(harness.request))
    if phase == "before_search":
        assert (response.outcome, response.reason_code) == ("unavailable", "search_timeout")
        harness.search.assert_not_awaited()
    else:
        assert (response.outcome, response.reason_code) == ("weak", "no_sources")
        assert any("failed: deadline;" in note for note in response.notes)
    harness.web.assert_not_awaited()


@pytest.mark.parametrize("optional", ["course", "bibliography", "trace"])
def test_optional_failure_retains_measured_text(harness, monkeypatch, optional):
    def fail(*args, **kwargs):
        raise RuntimeError("private path")

    if optional == "course":
        monkeypatch.setattr(harness.service._course_books, "books_for_turn", fail)
    elif optional == "bibliography":
        harness.search.return_value = {
            **deepcopy(HEALTHY),
            "sources": [{**SOURCE, "document_id": "id-book", "document_key": "book"}],
        }
        monkeypatch.setattr(harness.service, "_project", fail)
    else:
        monkeypatch.setattr(harness.service._score_trace, "record", fail)
    response = asyncio.run(harness.service.handle(harness.request))
    assert response.outcome == "results"
    assert any("Optional" in note for note in response.notes)
    assert "private path" not in str(response.notes)
    harness.web.assert_not_awaited()


@pytest.mark.parametrize("filter_kind", ["top_k", "exclude", "scope"])
def test_final_filters_precede_the_threshold(harness, filter_kind):
    low = {
        **SOURCE,
        "chunk_id": "low",
        "score": 0.2,
        "document_id": "id-keep",
        "document_key": "keep",
    }
    high = {**SOURCE, "chunk_id": "high", "document_id": "id-drop", "document_key": "drop"}
    harness.search.return_value = {
        "sources": [low, high],
        "retrieval": {"qgate": {"status": "passed"}},
    }
    extras = {
        "top_k": {"top_k": 1},
        "exclude": {"exclude_chunk_ids": ["high"]},
        "scope": {"scope": {"document_ids": ["id-keep"]}},
    }[filter_kind]
    request = RetrievalSearchV6Request.model_validate({**harness.request.model_dump(), **extras})
    response = asyncio.run(harness.service.handle(request))
    assert response.reason_code == "low_match"
    assert [source.chunk_id for source in response.sources] == ["low"]


def test_runtime_projects_bibliography_for_sources_and_figures(harness):
    from deeptutor.services.rag.book_meta_index import BookMetaIndex

    directory = harness.resource.base_dir / "kb-a"
    directory.mkdir(exist_ok=True)
    (directory / "doc_meta.json").write_text(
        json.dumps(
            {"book": {"bib": {"display_label": "Synthetic Book", "title": "Synthetic Book"}}}
        )
    )
    harness.service._bib_index = BookMetaIndex(harness.resource.base_dir)
    harness.search.return_value = {
        **deepcopy(HEALTHY),
        "sources": [{**SOURCE, "document_id": "id-book", "document_key": "book"}],
        "figures": [{"asset_id": "figure", "document_key": "book"}],
    }
    response = asyncio.run(harness.service.handle(harness.request))
    assert response.outcome == "results"
    assert response.sources[0].book_title == "Synthetic Book"
    assert response.figures[0]["book_title"] == "Synthetic Book"


def test_document_id_scope_and_source_survive_a_registered_move(harness):
    from deeptutor.knowledge.document_registry import move_library_document

    metadata = harness.resource.base_dir / "kb-a" / "metadata.json"
    payload = json.loads(metadata.read_text())
    payload["library_search_documents"] = {
        "old/path/book.pdf": {"document_id": "stable-document-id", "path": "old/path/book.pdf"}
    }
    metadata.write_text(json.dumps(payload))
    move_library_document(metadata, "stable-document-id", "renamed/moved-book.pdf")
    harness.search.return_value = {
        "sources": [
            {
                **SOURCE,
                "document_id": "stable-document-id",
                "document_key": "renamed/moved-book.pdf",
                "title": "Moved book",
            }
        ],
        "retrieval": {"qgate": {"status": "passed"}},
    }
    scoped_request = RetrievalSearchV6Request.model_validate(
        {**harness.request.model_dump(), "scope": {"document_ids": ["stable-document-id"]}}
    )
    response = asyncio.run(harness.service.handle(scoped_request))

    assert response.outcome == "results"
    assert response.sources[0].document_id == "stable-document-id"
    assert response.sources[0].title == "Moved book"
    assert harness.search.await_args.kwargs["row_scope"].documents == frozenset(
        {"renamed/moved-book.pdf"}
    )

    path_as_id = RetrievalSearchV6Request.model_validate(
        {**harness.request.model_dump(), "scope": {"document_ids": ["renamed/moved-book.pdf"]}}
    )
    harness.search.reset_mock()
    response = asyncio.run(harness.service.handle(path_as_id))
    assert response.reason_code == "no_sources"
    assert response.sources == []
