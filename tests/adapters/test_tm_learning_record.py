"""``POST /internal/tm/learning/record`` (dt.learning_record.v1): token, per-turn grant and 404s.

The session store is real (owner-scoped SQLite with synthetic conversations); the academic read is
replaced by a recorder, which ``tests/learning/test_turn_point_learning_record.py`` covers on its own.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.adapters.tm_service import learning_record as record_module
from deeptutor.adapters.tm_service.retrieval_endpoint import TmRetrievalEndpoint
from deeptutor.adapters.tm_service.retrieval_grant import (
    RetrievalGrantSigner,
    RetrievalGrantVerifier,
)
from deeptutor.adapters.tm_service.retrieval_scope import InternalUserScope
from deeptutor.adapters.tm_service.retrieval_service import TmRetrievalService
from deeptutor.adapters.tm_service.retrieval_settings import TmRetrievalSettings
from deeptutor.learning.point_learning import PointLearningUnavailable
from deeptutor.multi_user import identity, paths
from deeptutor.services.session import get_session_store
from tests.adapters.test_tm_retrieval_endpoint import StubSearcher
from tests.contracts.helpers import CONTRACTS, errors

SECRET = "synthetic-learning-record-secret"
TOKEN = "synthetic-learning-record-token"
NOW = 2_000_000_000
ROUTE = "/internal/tm/learning/record"
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
NOT_FOUND = {"error": {"code": "session_source_not_found", "message": "Session source not found"}}
ENTRIES = [
    {
        "kind": "attempt",
        "turn_id": "turn-2",
        "session_id": "session-a",
        "at": 2_000_000_300.0,
        "question_id": "q-1",
        "result": "partial",
        "scored": True,
    },
    {
        "kind": "explanation_turn",
        "turn_id": "turn-1",
        "session_id": "session-a",
        "at": 2_000_000_000.0,
        "relation": "teach",
        "coverage": "partial",
        "learner_said": "The learner asked a synthetic question.",
        "taught": "A synthetic fact was explained.",
    },
]


def ticket(user="student-a", turn="turn-a", lifetime=300):
    return RetrievalGrantSigner(SECRET, clock=lambda: NOW).issue(user, "", [], turn, lifetime)


def body(**overrides):
    return {
        "schema_version": "dt.learning_record.v1",
        "grant": ticket(),
        "kp_id": "kp-1",
        "limit": 20,
        **overrides,
    }


@pytest.fixture
def harness(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ADMIN_WORKSPACE_ROOT", tmp_path / "admin")
    monkeypatch.setattr(paths, "USERS_ROOT", tmp_path / "users")
    monkeypatch.setattr(paths, "SYSTEM_ROOT", tmp_path / "system")
    monkeypatch.setattr(paths, "_path_services", {})
    monkeypatch.setattr(
        identity,
        "get_user_by_id",
        lambda uid: (uid, {"role": "user"}) if uid in {"student-a", "student-b"} else None,
    )

    async def seed(user, session, turn):
        with InternalUserScope(user, ""):
            store = get_session_store()
            await store.create_session(session_id=session)
            await store.add_message(session, "user", "Synthetic question.")
            await store.begin_turn(session, "tm_mastery", turn_id=turn)

    asyncio.run(seed("student-a", "session-a", "turn-a"))
    asyncio.run(seed("student-b", "session-b", "turn-b"))
    calls: list[tuple] = []

    def read(cls, session_id, turn_id, kp_id, limit):
        calls.append((session_id, turn_id, kp_id, limit))
        if kp_id != "kp-1":
            raise cls.not_found()
        return ENTRIES[:limit]

    monkeypatch.setattr(record_module.TmLearningRecordService, "_read", classmethod(read))
    verifier = RetrievalGrantVerifier(SECRET, clock=lambda: NOW)
    app = FastAPI()
    app.include_router(
        TmRetrievalEndpoint(
            TmRetrievalSettings(secret=SECRET, token=TOKEN, configured=True),
            TmRetrievalService(verifier, StubSearcher(), clock=lambda: NOW),
            learning_record_service=record_module.TmLearningRecordService(verifier),
        ).build_router()
    )
    return SimpleNamespace(client=TestClient(app), calls=calls)


def test_reads_the_grant_turns_record_newest_first(harness):
    response = harness.client.post(ROUTE, headers=HEADERS, json=body())
    assert response.status_code == 200
    payload = response.json()
    assert errors(CONTRACTS / "dt.learning_record.v1.json", "response", payload) == []
    assert payload == {
        "schema_version": "dt.learning_record.v1",
        "kp_id": "kp-1",
        "entries": ENTRIES,
    }
    # The turn named by the grant resolves the session; the caller chooses neither.
    assert harness.calls == [("session-a", "turn-a", "kp-1", 20)]


def test_the_contract_example_request_shape_is_accepted(harness):
    response = harness.client.post(ROUTE, headers=HEADERS, json=body(limit=1))
    assert response.status_code == 200 and len(response.json()["entries"]) == 1


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}])
def test_bearer_token_is_required(harness, headers):
    response = harness.client.post(ROUTE, headers=headers, json=body())
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert harness.calls == []


@pytest.mark.parametrize(
    "grant,code",
    [("not-a-grant", "grant_invalid"), (ticket(lifetime=-10), "grant_expired")],
)
def test_bad_grants_are_forbidden(harness, grant, code):
    response = harness.client.post(ROUTE, headers=HEADERS, json=body(grant=grant))
    assert response.status_code == 403 and response.json()["error"]["code"] == code
    assert errors(CONTRACTS / "dt.error.v1.json", "envelope", response.json()) == []


def test_unknown_point_and_no_access_share_one_404(harness):
    unknown = harness.client.post(ROUTE, headers=HEADERS, json=body(kp_id="kp-ghost"))
    # student-a's grant naming student-b's turn: the turn is not found in student-a's scope.
    foreign = harness.client.post(ROUTE, headers=HEADERS, json=body(grant=ticket(turn="turn-b")))
    # A grant for a user that does not exist cannot install a scope.
    nobody = harness.client.post(
        ROUTE, headers=HEADERS, json=body(grant=ticket(user="ghost", turn="turn-a"))
    )
    for response in (unknown, foreign, nobody):
        assert response.status_code == 404 and response.json() == NOT_FOUND
    assert [call[2] for call in harness.calls] == ["kp-ghost"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"limit": 51},
        {"limit": 0},
        {"schema_version": "dt.learning_record.v2"},
        {"user_id": "student-b"},
    ],
)
def test_invalid_requests_are_rejected(harness, overrides):
    response = harness.client.post(ROUTE, headers=HEADERS, json=body(**overrides))
    assert response.status_code == 400 and harness.calls == []


def test_an_academic_unavailability_is_a_404(monkeypatch):
    """No course on the turn, a point outside the outline, or an unreadable library: the same 404."""

    class Unavailable:
        def turn_point_learning_record(self, *_args, **_kwargs):
            raise PointLearningUnavailable("Turn has no course")

    monkeypatch.setattr(
        "deeptutor.learning.service.LearningService.for_point_learning_reads",
        classmethod(lambda cls: Unavailable()),
    )
    with pytest.raises(record_module.RetrievalHttpError) as raised:
        record_module.TmLearningRecordService._read("session-a", "turn-a", "kp-1", 20)
    assert (raised.value.status, raised.value.code) == (404, "session_source_not_found")
