"""Academic callers and HTTP share retrieval results and authorization failures."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.access.account import account_context
from deeptutor.adapters.tm_service import retrieval_endpoint
from deeptutor.adapters.tm_service.retrieval_endpoint import (
    RetrievalSearchError,
    mount_tm_retrieval,
    search_in_process,
)
from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantSigner
from deeptutor.adapters.tm_service.retrieval_search_v6_contract import RetrievalSearchV6Request
from deeptutor.learning.course_store import BindingDraft, CourseStore
from deeptutor.learning.storage import LearningStore
from deeptutor.services.session import get_session_store
from tests._support.library_seed import seed_library
from tests.adapters.test_tm_retrieval_endpoint import NOW, ROUTE, SECRET, TOKEN, _body, _headers


@pytest.fixture
def bridge(monkeypatch, libraries, library_search, make_user):
    monkeypatch.setenv("TM_RETRIEVAL_SECRET", SECRET)
    monkeypatch.setenv("TM_RETRIEVAL_TOKEN", TOKEN)
    clock = SimpleNamespace(now=NOW)
    monkeypatch.setattr(retrieval_endpoint, "time", SimpleNamespace(time=lambda: clock.now))
    student = make_user("retrieval-student")
    book = libraries.site("synthetic-calculus", purpose="textbook")
    seed_library(
        book.folder,
        library_search.fresh_label(),
        {"theorem.txt": [{"chunk_id": "synthetic-theorem", "text": "Mean value theorem."}]},
    )
    libraries.grant(student.id, book.ref)
    library_search.models.score = lambda _query, _text: 0.8
    with account_context(student.id):
        store = get_session_store()
        session = asyncio.run(store.create_session(title="Synthetic study"))
        turn = asyncio.run(store.create_turn(session["id"], capability="academic_affairs"))
        courses = CourseStore(LearningStore())
        course, _, _ = courses.create_course(canonical_name="Synthetic calculus", discipline="math")
        courses.commit_turn(
            session_id=session["id"],
            turn_id=turn["id"],
            mode="study",
            draft=BindingDraft(
                state="bound", source="user_pick", course_id=course.course_id, confirmed=True
            ),
            proposal=None,
            jev=None,
        )
    grant = RetrievalGrantSigner(SECRET, clock=lambda: NOW).issue(
        student.id, "", [book.ref], turn["id"], 300, session_id="s"
    )
    request = RetrievalSearchV6Request.model_validate(
        _body(
            grant,
            user_id=student.id,
            turn_id=turn["id"],
            kb_names=[book.ref],
            intent=None,
            query="mean value theorem",
            scope={},
        )
    )
    app = FastAPI()
    assert mount_tm_retrieval(app)
    with TestClient(app) as client:
        yield SimpleNamespace(
            request=request,
            client=client,
            clock=clock,
            student=student,
            book=book,
        )


def _http(bridge, request):
    return bridge.client.post(ROUTE, headers=_headers(), json=request.model_dump(mode="json"))


def _same_error(bridge, request, status, code, message):
    response = _http(bridge, request)
    assert response.status_code == status
    assert response.json() == {"error": {"code": code, "message": message}}
    with pytest.raises(RetrievalSearchError) as error:
        asyncio.run(search_in_process(request))
    assert (error.value.status, error.value.code, error.value.message) == (status, code, message)
    assert str(error.value) == message


@pytest.mark.parametrize(
    "score,outcome,reason",
    [(0.8, "results", "retrieved"), (0.2, "weak", "low_match")],
)
def test_same_request_has_the_same_materials_and_conclusion(
    bridge, library_search, score, outcome, reason
):
    library_search.models.score = lambda _query, _text: score
    response = _http(bridge, bridge.request)
    assert response.status_code == 200
    http = response.json()
    local = asyncio.run(search_in_process(bridge.request))
    assert (
        (local.outcome, local.reason_code)
        == (http["outcome"], http["reason_code"])
        == (
            outcome,
            reason,
        )
    )
    assert (
        [source.chunk_id for source in local.sources]
        == [source["chunk_id"] for source in http["sources"]]
        == ["synthetic-theorem"]
    )


def test_wrong_signature_is_rejected_by_both_entries(bridge):
    wrong = RetrievalGrantSigner("synthetic-wrong-secret", clock=lambda: NOW).issue(
        bridge.student.id, "", [bridge.book.ref], bridge.request.turn_id, 300, session_id="s"
    )
    request = bridge.request.model_copy(update={"grant": wrong})
    _same_error(bridge, request, 403, "grant_invalid", "retrieval grant is invalid")


@pytest.mark.parametrize("elapsed", [299, 300, 301])
def test_expiry_boundary_matches_http(bridge, elapsed):
    bridge.clock.now = NOW + elapsed
    if elapsed < 300:
        response = _http(bridge, bridge.request)
        assert response.status_code == 200
        assert response.json()["reason_code"] == "retrieved"
        assert asyncio.run(search_in_process(bridge.request)).reason_code == "retrieved"
    else:
        _same_error(bridge, bridge.request, 403, "grant_expired", "retrieval grant has expired")


def test_request_binding_is_checked_by_both_entries(bridge):
    request = bridge.request.model_copy(update={"turn_id": "another-synthetic-turn"})
    _same_error(
        bridge, request, 403, "grant_invalid", "retrieval grant does not match this request"
    )


def test_revoked_library_access_is_rejected_by_both_entries(bridge, libraries):
    libraries.revoke(bridge.student.id, bridge.book.ref)
    _same_error(bridge, bridge.request, 403, "kb_forbidden", "Knowledge base is not accessible")


@pytest.mark.parametrize(
    "credentials",
    [
        {},
        {"TM_RETRIEVAL_SECRET": SECRET},
        {"TM_RETRIEVAL_SECRET": "short", "TM_RETRIEVAL_TOKEN": TOKEN},
    ],
)
def test_unmounted_configuration_is_an_explicit_error(monkeypatch, credentials):
    monkeypatch.delenv("TM_RETRIEVAL_SECRET", raising=False)
    monkeypatch.delenv("TM_RETRIEVAL_TOKEN", raising=False)
    for key, value in credentials.items():
        monkeypatch.setenv(key, value)
    request = RetrievalSearchV6Request.model_validate(_body("synthetic-unused-grant"))
    app = FastAPI()
    assert mount_tm_retrieval(app) is False
    with TestClient(app) as client:
        assert client.post(ROUTE, headers=_headers(), json=request.model_dump()).status_code == 404
    with pytest.raises(RetrievalSearchError) as error:
        asyncio.run(search_in_process(request))
    assert (error.value.status, error.value.code, error.value.message) == (
        404,
        "retrieval_not_configured",
        "Retrieval is not configured",
    )


def test_unexpected_failure_matches_http_without_exposing_details(bridge):
    class BrokenClock:
        def __int__(self):
            raise RuntimeError("synthetic-private-detail")

    bridge.clock.now = BrokenClock()
    _same_error(bridge, bridge.request, 500, "retrieval_failed", "Retrieval failed")


def test_cancellation_is_not_wrapped_as_a_search_error(bridge):
    class CancelledClock:
        def __int__(self):
            raise asyncio.CancelledError

    bridge.clock.now = CancelledClock()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(search_in_process(bridge.request))
