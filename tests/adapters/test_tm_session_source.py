"""Session archive HTTP authorization, pagination and read-only regression tests."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.access.account import get_current_user
from deeptutor.adapters.tm_service import session_source as source_module
from deeptutor.adapters.tm_service.contracts import SESSION_SOURCE_SCHEMA_VERSION
from deeptutor.adapters.tm_service.retrieval_endpoint import TmRetrievalEndpoint, mount_tm_retrieval
from deeptutor.adapters.tm_service.retrieval_grant import (
    RetrievalGrantSigner,
    RetrievalGrantVerifier,
)
from deeptutor.adapters.tm_service.retrieval_scope import InternalUserScope
from deeptutor.adapters.tm_service.retrieval_service import TmRetrievalService
from deeptutor.adapters.tm_service.retrieval_settings import TmRetrievalSettings
from deeptutor.learning.explanation_memory import ExplanationArchive
from deeptutor.multi_user import identity, paths
from deeptutor.services.session import get_session_store
from deeptutor.services.session.model_history import history_groups
from deeptutor.services.workspace.context import current_workspace_id
from deeptutor.tools.builtin import ReadSourceTool
from tests.adapters.test_tm_retrieval_endpoint import StubSearcher
from tests.contracts.helpers import CONTRACTS, errors

SECRET = "synthetic-session-source-secret"
TOKEN = "synthetic-session-source-token"
NOW = 2_000_000_000
ROUTE = "/internal/tm/session/source"
HEADERS = {"Authorization": f"Bearer {TOKEN}"}


def ticket(user="student-a", turn="turn-a", workspace="", lifetime=300):
    return RetrievalGrantSigner(SECRET, clock=lambda: NOW).issue(
        user, workspace, [], turn, lifetime, session_id="s"
    )


def body(archive="hs-tutor-2", **overrides):
    return {
        "schema_version": SESSION_SOURCE_SCHEMA_VERSION,
        "grant": ticket(),
        "user_id": "student-a",
        "turn_id": "turn-a",
        "archive_id": archive,
        **overrides,
    }


def source_harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Real owner-scoped SQLite stores containing synthetic conversations only."""
    monkeypatch.setattr(paths, "ADMIN_WORKSPACE_ROOT", tmp_path / "admin")
    monkeypatch.setattr(paths, "USERS_ROOT", tmp_path / "users")
    monkeypatch.setattr(paths, "SYSTEM_ROOT", tmp_path / "system")
    monkeypatch.setattr(paths, "_path_services", {})
    monkeypatch.setattr(
        identity,
        "get_user_by_id",
        lambda uid: (
            (uid, {"role": "user"}) if uid in {"student-a", "student-b", "test-admin"} else None
        ),
    )

    async def seed(user, session, turn, answer):
        with InternalUserScope(user, ""):
            store = get_session_store()
            await store.create_session(session_id=session)
            await store.add_message(session, "user", "Synthetic question.")
            message_id = await store.add_message(
                session, "assistant", answer, capability="tm_mastery"
            )
            await store.update_summary(session, '{"synthetic":"summary"}', message_id)
            await store.begin_turn(session, "tm_mastery", turn_id=turn)
            rows = await store.get_messages_for_context(session)
            return (
                store,
                ExplanationArchive.archive_id(history_groups(rows)[0]),
                ExplanationArchive.archive_text(history_groups(rows)[0]),
            )

    store, archive, content = asyncio.run(
        seed("student-a", "session-a", "turn-a", "Synthetic reply.")
    )
    _, other_archive, _ = asyncio.run(
        seed("student-a", "session-other", "turn-other", "Other session.")
    )
    _, long_archive, long_content = asyncio.run(
        seed(
            "student-a",
            "session-long",
            "turn-long",
            "虚构练习对话。" * ReadSourceTool.HISTORY_PAGE_CHARS,
        )
    )
    foreign_store, foreign_collision_archive, _ = asyncio.run(
        seed("student-b", "session-b", "turn-b", "Another user's synthetic reply.")
    )
    _, foreign_archive, _ = asyncio.run(
        seed("student-b", "session-b-other", "turn-b-other", "Foreign session only.")
    )
    verifier = RetrievalGrantVerifier(SECRET, clock=lambda: NOW)
    app = FastAPI()
    app.include_router(
        TmRetrievalEndpoint(
            TmRetrievalSettings(secret=SECRET, token=TOKEN, configured=True),
            TmRetrievalService(verifier, StubSearcher(), clock=lambda: NOW),
            session_source_service=source_module.TmSessionSourceService(verifier),
        ).build_router()
    )
    return SimpleNamespace(
        client=TestClient(app),
        store=store,
        archive=archive,
        content=content,
        other_archive=other_archive,
        long_archive=long_archive,
        long_content=long_content,
        foreign_store=foreign_store,
        foreign_archive=foreign_archive,
        foreign_collision_archive=foreign_collision_archive,
    )


@pytest.fixture
def harness(tmp_path, monkeypatch):
    return source_harness(tmp_path, monkeypatch)


def test_reads_exact_archive_and_does_not_write_or_compress(harness, monkeypatch):
    before_session = asyncio.run(harness.store.get_session("session-a"))
    before_rows = asyncio.run(harness.store.get_messages_for_context("session-a"))
    before_bytes = harness.store.db_path.read_bytes()
    for method in ("add_message", "update_summary", "update_message", "begin_turn"):
        monkeypatch.setattr(
            harness.store,
            method,
            AsyncMock(side_effect=AssertionError("read must not write")),
            raising=False,
        )
    response = harness.client.post(ROUTE, headers=HEADERS, json=body(harness.archive))
    assert response.status_code == 200
    assert response.json() == {
        "schema_version": SESSION_SOURCE_SCHEMA_VERSION,
        "archive_id": harness.archive,
        "content": harness.content,
        "offset": 0,
        "next_offset": None,
        "total_chars": len(harness.content),
    }
    assert errors(CONTRACTS / "dt.session_source.v1.json", "response", response.json()) == []
    assert asyncio.run(harness.store.get_session("session-a")) == before_session
    assert asyncio.run(harness.store.get_messages_for_context("session-a")) == before_rows
    assert harness.store.db_path.read_bytes() == before_bytes


def test_pages_reassemble_exact_original(harness):
    offset = 0
    pages = []
    while True:
        response = harness.client.post(
            ROUTE,
            headers=HEADERS,
            json=body(
                harness.long_archive,
                grant=ticket(turn="turn-long"),
                turn_id="turn-long",
                offset=offset,
            ),
        )
        assert response.status_code == 200
        page = response.json()
        assert page["offset"] == offset
        assert page["total_chars"] == len(harness.long_content)
        assert len(page["content"]) <= ReadSourceTool.HISTORY_PAGE_CHARS
        pages.append(page["content"])
        if page["next_offset"] is None:
            break
        assert page["next_offset"] == offset + ReadSourceTool.HISTORY_PAGE_CHARS
        offset = page["next_offset"]
    assert len(pages) > 1
    assert "".join(pages) == harness.long_content


@pytest.mark.parametrize("target", ["other_archive", "foreign_archive", "missing"])
def test_missing_or_cross_session_archive_is_indistinguishable_404(harness, target):
    archive = getattr(harness, target, "hs-tutor-missing")
    response = harness.client.post(ROUTE, headers=HEADERS, json=body(archive))
    assert response.status_code == 404
    assert response.json() == {
        "error": {"code": "session_source_not_found", "message": "Session source not found"}
    }


def test_foreign_turn_cannot_select_its_session(harness):
    # A correctly signed request by A for B's real turn must still fail ownership.
    response = harness.client.post(
        ROUTE,
        headers=HEADERS,
        json=body(harness.foreign_archive, grant=ticket(turn="turn-b"), turn_id="turn-b"),
    )
    assert response.status_code == 404


def test_same_message_id_in_different_user_database_is_scoped(harness):
    # SQLite IDs collide across databases: the response must always come from the signed owner.
    assert harness.archive == harness.foreign_collision_archive
    response = harness.client.post(
        ROUTE,
        headers=HEADERS,
        json=body(
            harness.foreign_collision_archive,
            grant=ticket(user="student-b", turn="turn-b"),
            user_id="student-b",
            turn_id="turn-b",
        ),
    )
    assert response.status_code == 200
    assert "Another user's synthetic reply." in response.json()["content"]
    assert "Synthetic reply." not in response.json()["content"]


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"grant": "invalid"}, "grant_invalid"),
        ({"grant": ticket(lifetime=-1)}, "grant_expired"),
        ({"turn_id": "turn-other"}, "grant_invalid"),
        ({"user_id": "student-b"}, "grant_invalid"),
    ],
)
def test_grant_rejected_before_store_access(harness, monkeypatch, overrides, code):
    def forbidden_store():
        pytest.fail("invalid grant must not open a session store")

    monkeypatch.setattr(source_module, "session_reader", forbidden_store)
    response = harness.client.post(ROUTE, headers=HEADERS, json=body(harness.archive, **overrides))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == code
    assert errors(CONTRACTS / "dt.error.v1.json", "envelope", response.json()) == []


@pytest.mark.parametrize(
    "overrides",
    [
        {"archive_id": "wrong-1"},
        {"archive_id": "hs-tutor-"},
        {"archive_id": "hs-tutor-../session"},
        {"archive_id": "hs-tutor-a b"},
        {"offset": -1},
        {"offset": True},
        {"offset": 1.0},
        {"offset": "0"},
        {"offset": 10**9},
        {"session_id": "session-other"},
        {"workspace": ""},
        {"schema_version": "dt.session_source.v2"},
    ],
)
def test_bad_requests_use_error_envelope(harness, overrides):
    response = harness.client.post(ROUTE, headers=HEADERS, json=body(harness.archive, **overrides))
    assert response.status_code == 400
    assert errors(CONTRACTS / "dt.error.v1.json", "envelope", response.json()) == []


def test_end_offset_is_outside_archive(harness):
    response = harness.client.post(
        ROUTE, headers=HEADERS, json=body(harness.archive, offset=len(harness.content))
    )
    assert response.status_code == 400


@pytest.mark.parametrize("field", ["schema_version", "grant", "user_id", "turn_id", "archive_id"])
def test_required_request_fields(harness, field):
    request = body(harness.archive)
    del request[field]
    response = harness.client.post(ROUTE, headers=HEADERS, json=request)
    assert response.status_code == 400


def test_bearer_and_malformed_json(harness):
    assert harness.client.post(ROUTE, json=body(harness.archive)).status_code == 401
    assert (
        harness.client.post(
            ROUTE, headers={"Authorization": "Bearer wrong"}, json=body(harness.archive)
        ).status_code
        == 401
    )
    assert harness.client.post(ROUTE, headers=HEADERS, content="{").status_code == 400


def test_signed_workspace_used_and_scope_restored(harness, monkeypatch):
    seen = []
    original = source_module.session_reader

    def scoped_store():
        seen.append((get_current_user().id, current_workspace_id()))
        return original()

    monkeypatch.setattr(source_module, "session_reader", scoped_store)
    before_user, before_workspace = get_current_user(), current_workspace_id()
    response = harness.client.post(ROUTE, headers=HEADERS, json=body(harness.archive))
    assert response.status_code == 200
    assert seen == [("student-a", "")]
    assert get_current_user() == before_user
    assert current_workspace_id() == before_workspace


def test_mount_registers_source_with_same_configuration():
    app = FastAPI()
    assert mount_tm_retrieval(app, {"TM_RETRIEVAL_SECRET": SECRET, "TM_RETRIEVAL_TOKEN": TOKEN})
    response = TestClient(app).post(ROUTE, json=body())
    assert response.status_code == 401


def build_session_source_examples(tmp_path, monkeypatch):
    harness = source_harness(tmp_path, monkeypatch)
    request = body(harness.archive)
    basic = harness.client.post(ROUTE, headers=HEADERS, json=request)
    paged = harness.client.post(
        ROUTE,
        headers=HEADERS,
        json=body(harness.long_archive, grant=ticket(turn="turn-long"), turn_id="turn-long"),
    )
    assert basic.status_code == paged.status_code == 200
    return deepcopy(
        {
            "dt.session_source.v1/request.basic.json": request,
            "dt.session_source.v1/response.basic.json": basic.json(),
            "dt.session_source.v1/response.paged.json": paged.json(),
        }
    )


def test_regenerated_sibling_does_not_shift_the_archive(harness):
    """A regenerated reply is a sibling branch; its archive pairs it with its question, not the old reply."""

    async def branch():
        with InternalUserScope("student-a", ""):
            store = get_session_store()
            await store.create_session(session_id="session-branch")
            question = await store.add_message(
                "session-branch", "user", "Synthetic branch question."
            )
            await store.add_message(
                "session-branch", "assistant", "First synthetic reply.", capability="tm_mastery"
            )
            regenerated = await store.add_message(
                "session-branch",
                "assistant",
                "Regenerated synthetic reply.",
                capability="tm_mastery",
                parent_message_id=question,
            )
            await store.begin_turn("session-branch", "tm_mastery", turn_id="turn-branch")
            return f"hs-tutor-{regenerated}"

    archive = asyncio.run(branch())
    response = harness.client.post(
        ROUTE,
        headers=HEADERS,
        json=body(archive, grant=ticket(turn="turn-branch"), turn_id="turn-branch"),
    )
    assert response.status_code == 200, response.text
    content = response.json()["content"]
    assert "Synthetic branch question." in content
    assert "Regenerated synthetic reply." in content
    assert "First synthetic reply." not in content
