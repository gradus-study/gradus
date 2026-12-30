"""About-me bridge: real account and turn stores, shared token/grant rules."""

from __future__ import annotations

import logging
from types import SimpleNamespace

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio

from deeptutor.adapters.tm_service.about_me import TmAboutMeService
from deeptutor.adapters.tm_service.retrieval_endpoint import TmRetrievalEndpoint, mount_tm_retrieval
from deeptutor.adapters.tm_service.retrieval_grant import (
    RetrievalGrantSigner,
    RetrievalGrantVerifier,
)
from deeptutor.adapters.tm_service.retrieval_scope import InternalUserScope
from deeptutor.adapters.tm_service.retrieval_service import TmRetrievalService
from deeptutor.adapters.tm_service.retrieval_settings import TmRetrievalSettings
from deeptutor.multi_user import identity, paths
from deeptutor.services.session import get_session_store
from tests.adapters.test_tm_retrieval_endpoint import StubSearcher
from tests.contracts.helpers import CONTRACTS, errors

SECRET = "synthetic-about-me-secret"
TOKEN = "synthetic-about-me-token"
NOW = 2_000_000_000
ROUTE = "/internal/tm/learning/about_me"
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
EMPTY = {"schema_version": "dt.about_me.v1", "address": "", "free_text": ""}
WRITTEN = {"address": "SYNTHETIC-PRIVATE-NAME", "free_text": "  SYNTHETIC-PRIVATE-TEXT\n  "}
NOT_FOUND = {"error": {"code": "session_source_not_found", "message": "Session source not found"}}


def ticket(user="student-a", turn="turn-a", workspace="", lifetime=300):
    return RetrievalGrantSigner(SECRET, clock=lambda: NOW).issue(
        user, workspace, [], turn, lifetime, session_id="s"
    )


def body(**overrides):
    return {"schema_version": "dt.about_me.v1", "grant": ticket(), **overrides}


@pytest_asyncio.fixture
async def harness(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ADMIN_WORKSPACE_ROOT", tmp_path / "admin")
    monkeypatch.setattr(paths, "USERS_ROOT", tmp_path / "users")
    monkeypatch.setattr(paths, "SYSTEM_ROOT", tmp_path / "system")
    monkeypatch.setattr(paths, "_path_services", {})
    monkeypatch.setattr(identity, "USERS_FILE", tmp_path / "system/auth/users.json")
    identity._write_users(
        {
            uid: {"id": uid, "hash": "unused", "role": "user", "disabled": uid == "disabled"}
            for uid in ("student-a", "student-b", "disabled")
        }
    )

    verifier = RetrievalGrantVerifier(SECRET, clock=lambda: NOW)
    app = FastAPI()
    app.include_router(
        TmRetrievalEndpoint(
            TmRetrievalSettings(secret=SECRET, token=TOKEN, configured=True),
            TmRetrievalService(verifier, StubSearcher(), clock=lambda: NOW),
            about_me_service=TmAboutMeService(verifier),
        ).build_router()
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield SimpleNamespace(client=client)


@pytest_asyncio.fixture
async def seeded_harness(harness):
    for user, session, turn in (
        ("student-a", "session-a", "turn-a"),
        ("student-b", "session-b", "turn-b"),
    ):
        with InternalUserScope(user, ""):
            store = get_session_store()
            await store.create_session(session_id=session)
            await store.begin_turn(session, "tm_mastery", turn_id=turn)
    return harness


@pytest.mark.asyncio
async def test_reads_empty_and_saved_values_for_grant_owner_only(seeded_harness):
    harness = seeded_harness
    before = identity.USERS_FILE.read_bytes()
    response = await harness.client.post(ROUTE, headers=HEADERS, json=body())
    assert response.status_code == 200 and response.json() == EMPTY
    assert identity.USERS_FILE.read_bytes() == before
    identity.set_about_me("student-a", WRITTEN)
    identity.set_about_me("student-b", {"address": "another account", "free_text": "secret"})
    before = identity.USERS_FILE.read_bytes()
    response = await harness.client.post(ROUTE, headers=HEADERS, json=body())
    assert response.status_code == 200
    assert response.json() == {**EMPTY, **WRITTEN}
    assert errors(CONTRACTS / "dt.about_me.v1.json", "response", response.json()) == []
    assert identity.USERS_FILE.read_bytes() == before


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}])
@pytest.mark.asyncio
async def test_requires_bearer(harness, headers):
    response = await harness.client.post(ROUTE, headers=headers, json=body())
    assert response.status_code == 401 and response.json()["error"]["code"] == "unauthorized"


@pytest.mark.parametrize(
    "grant,code",
    [("invalid", "grant_invalid"), (ticket(lifetime=-10), "grant_expired")],
)
@pytest.mark.asyncio
async def test_rejects_bad_grants(harness, grant, code):
    response = await harness.client.post(ROUTE, headers=HEADERS, json=body(grant=grant))
    assert response.status_code == 403 and response.json()["error"]["code"] == code
    assert errors(CONTRACTS / "dt.error.v1.json", "envelope", response.json()) == []


@pytest.mark.parametrize(
    "grant",
    [
        ticket(user="missing"),
        ticket(user="disabled"),
        ticket(turn="missing"),
        ticket(turn="turn-b"),
        ticket(workspace="missing"),
    ],
)
@pytest.mark.asyncio
async def test_unknown_or_inaccessible_scope_shares_one_404(seeded_harness, grant):
    harness = seeded_harness
    response = await harness.client.post(ROUTE, headers=HEADERS, json=body(grant=grant))
    assert response.status_code == 404 and response.json() == NOT_FOUND


@pytest.mark.asyncio
async def test_resolvable_scope_without_stored_account_returns_404(seeded_harness, monkeypatch):
    from deeptutor.access.account import resolve_user

    # Model a resolvable bootstrap identity that has never been stored in users.json.
    user = resolve_user("student-a")
    users = identity.load_users()
    users.pop("student-a")
    identity._write_users(users)
    monkeypatch.setattr(
        "deeptutor.adapters.tm_service.retrieval_scope.resolve_user", lambda _: user
    )
    assert identity.get_about_me(user.username) is None

    response = await seeded_harness.client.post(ROUTE, headers=HEADERS, json=body())
    assert response.status_code == 404 and response.json() == NOT_FOUND


@pytest.mark.parametrize(
    "overrides",
    [
        {"schema_version": "dt.about_me.v2"},
        {"grant": ""},
        {"user_id": "student-b"},
        {"address": "caller-selected text"},
        {"draft": "unconfirmed"},
        {"preferences": ["candidate"]},
    ],
)
@pytest.mark.asyncio
async def test_invalid_request_is_a_400(harness, overrides):
    response = await harness.client.post(ROUTE, headers=HEADERS, json=body(**overrides))
    assert response.status_code == 400 and response.json()["error"]["code"] == "bad_request"


@pytest.mark.asyncio
async def test_logs_lengths_and_sanitizes_failures(seeded_harness, monkeypatch, caplog):
    harness = seeded_harness
    identity.set_about_me("student-a", WRITTEN)
    with caplog.at_level(logging.INFO):
        response = await harness.client.post(ROUTE, headers=HEADERS, json=body())
        assert response.status_code == 200
    assert "address_length=" in caplog.text and "free_text_length=" in caplog.text
    assert WRITTEN["address"] not in caplog.text and WRITTEN["free_text"].strip() not in caplog.text
    caplog.clear()

    def fail(_username):
        raise ValueError(WRITTEN["free_text"])

    monkeypatch.setattr("deeptutor.adapters.tm_service.about_me.get_about_me", fail)
    response = await harness.client.post(ROUTE, headers=HEADERS, json=body())
    assert response.status_code == 500
    assert WRITTEN["free_text"].strip() not in caplog.text
    assert WRITTEN["free_text"].strip() not in response.text


@pytest.mark.asyncio
async def test_mount_registers_about_me_once_and_requires_configuration():
    app = FastAPI()
    assert mount_tm_retrieval(app, {}) is False
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post(ROUTE, json=body())).status_code == 404
    environ = {"TM_RETRIEVAL_SECRET": SECRET, "TM_RETRIEVAL_TOKEN": TOKEN}
    assert mount_tm_retrieval(app, environ) is True
    assert mount_tm_retrieval(app, environ) is True
    # An unauthenticated request reaches the mounted handler.
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post(ROUTE, json=body())).status_code == 401
    assert (
        sum(
            getattr(nested, "path", None) == ROUTE
            for route in app.routes
            for nested in getattr(getattr(route, "original_router", None), "routes", (route,))
        )
        == 1
    )
