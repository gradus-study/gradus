"""Real bearer/grant, account/session ports and SQLite learner-record detail reads."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio

from deeptutor.adapters.tm_service.learner_record_detail import TmLearnerRecordDetailService
from deeptutor.adapters.tm_service.retrieval_endpoint import TmRetrievalEndpoint, mount_tm_retrieval
from deeptutor.adapters.tm_service.retrieval_grant import (
    RetrievalGrantSigner,
    RetrievalGrantVerifier,
)
from deeptutor.adapters.tm_service.retrieval_scope import InternalUserScope
from deeptutor.adapters.tm_service.retrieval_service import TmRetrievalService
from deeptutor.adapters.tm_service.retrieval_settings import TmRetrievalSettings
from deeptutor.learning.models import KnowledgePoint, LearningModule
from deeptutor.learning.path_repository import PathRepository
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from deeptutor.learning.teaching_repository import TeachingRepository
from deeptutor.learning.trait_store import TraitStore
from deeptutor.learning.turn_record_repository import TurnRecordRef, TurnRecordRepository
from deeptutor.multi_user import identity, paths
from deeptutor.services.session import get_session_store
from deeptutor.services.session.events import SessionScope
from deeptutor.services.session.sqlite_reader import SQLiteSessionReader
from tests.adapters.test_tm_retrieval_endpoint import StubSearcher
from tests.contracts.helpers import CONTRACTS, errors
from tests.learning.test_condition_records import record
from tests.learning.test_trait_store import draft, observation

NOW = 2_000_000_000
SECRET = "synthetic-record-secret"
TOKEN = "synthetic-record-token"
ROUTE = "/internal/tm/learning/record"
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
VERSION = "dt.learner_record_detail.v1"
NOT_FOUND = {"schema_version": VERSION, "outcome": "not_found"}
QUOTE = "Synthetic quote 1"


def ticket(user="student-a", session="current", turn="current-turn", lifetime=300, workspace=""):
    return RetrievalGrantSigner(SECRET, clock=lambda: NOW).issue(
        user, workspace, [], turn, lifetime, session_id=session
    )


def body(ref="m1", **changes):
    return {"schema_version": VERSION, "grant": ticket(), "ref": ref, **changes}


def register(store, entries, *, user="student-a", expiry=NOW + 60, turn="current-turn"):
    with store._db.transaction() as conn:
        TurnRecordRepository(conn).replace(
            user_id=user,
            session_id="current",
            turn_id=turn,
            entries=entries,
            expires_at=expiry,
            now=NOW - 1,
        )


async def seed_sessions(user, *, count=21):
    with InternalUserScope(user, ""):
        sessions = get_session_store()
        await sessions.create_session(session_id="current")
        await sessions.begin_turn("current", "tm_mastery", turn_id="current-turn")
        await sessions.create_session(session_id="old", title="Synthetic conversation")
        for index in range(1, count + 1):
            turn_id = f"old-{index}"
            await sessions.begin_turn("old", "tm_mastery", turn_id=turn_id)
            await sessions.add_message(
                "old",
                "user",
                QUOTE if index == 1 else f"Synthetic question {index}",
                metadata={"turn_id": turn_id},
            )
            await sessions.add_message(
                "old",
                "assistant",
                f"Private tutor answer {index}",
                metadata={"turn_id": turn_id},
            )
            await sessions.transition_turn(turn_id, "completed")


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
    monkeypatch.setattr(
        "deeptutor.learning.objective_conditions.ObjectiveConditions.enabled", lambda: True
    )
    await seed_sessions("student-a")
    await seed_sessions("student-b", count=1)
    with InternalUserScope("student-a", ""):
        store = LearningStore()
        with store._db.transaction() as conn:
            repository = PathRepository(conn)
            path_id = repository.ensure_off_course(user_id="student-a", workspace_id="", now=NOW)
            progress = repository.load(path_id, project=False)
            progress.modules = [
                LearningModule(
                    id="module",
                    name="Synthetic module",
                    order=0,
                    knowledge_points=[
                        KnowledgePoint(
                            id="kp-synthetic",
                            name="Synthetic point",
                            type="concept",
                            module_id="module",
                            objective_conditions=["Synthetic condition 1", "Synthetic condition 2"],
                            objective_conditions_status="ok",
                            objective_conditions_version="v1",
                        )
                    ],
                )
            ]
            repository.save(progress, expected_revision=progress.version, now=NOW)
        conditions = LearningService(store).condition_records
        conditions.replace_turn(
            [
                replace(
                    record("1", session="old", turn="old-1", date="2026-01-01", assessed_at=NOW),
                    learner_quote=QUOTE,
                )
            ],
            conditions=("1", "2"),
        )
        traits = TraitStore(store._db, scope=store.scope)
        trait = traits.create(
            draft(
                observation(
                    "old",
                    turn_ids=["old-1"],
                    quote_turn_id="old-1",
                    learner_quote=QUOTE,
                )
            ),
            now=NOW,
        )
        entries = [
            TurnRecordRef(
                ref="m1",
                kind="mastery",
                path_id=path_id,
                kp_id="kp-synthetic",
                conditions_version="v1",
            ),
            TurnRecordRef(ref="t1", kind="trait", trait_id=trait["id"]),
            TurnRecordRef(ref="c1", kind="conversation", source_session_id="old"),
        ]
        register(store, entries)
    verifier = RetrievalGrantVerifier(SECRET, clock=lambda: NOW)
    app = FastAPI()
    app.include_router(
        TmRetrievalEndpoint(
            TmRetrievalSettings(secret=SECRET, token=TOKEN, configured=True),
            TmRetrievalService(verifier, StubSearcher(), clock=lambda: NOW),
            learner_record_detail_reader=TmLearnerRecordDetailService(clock=lambda: NOW).handle,
            grant_verifier=verifier,
        ).build_router()
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield SimpleNamespace(
            client=client,
            store=store,
            entries=entries,
            traits=traits,
            path_id=path_id,
        )


async def request(harness, ref="m1", **changes):
    response = await harness.client.post(ROUTE, headers=HEADERS, json=body(ref, **changes))
    assert response.status_code == 200, response.text
    assert errors(CONTRACTS / f"{VERSION}.json", "response", response.json()) == []
    return response.json()


def test_detail_callback_cannot_be_installed_without_grant_verification():
    settings = TmRetrievalSettings(secret=SECRET, token=TOKEN, configured=True)
    verifier = RetrievalGrantVerifier(SECRET, clock=lambda: NOW)
    with pytest.raises(ValueError, match="require a grant verifier"):
        TmRetrievalEndpoint(
            settings,
            TmRetrievalService(verifier, StubSearcher(), clock=lambda: NOW),
            learner_record_detail_reader=TmLearnerRecordDetailService().handle,
        )


@pytest.mark.asyncio
async def test_real_reads_all_three_kinds_and_conversation_pagination(harness):
    mastery = (await request(harness))["detail"]
    first, second = mastery["conditions"]
    assert first["attainment"] == "met_independently"
    assert first["evidence"][0]["learner_quote"] == QUOTE
    assert first["evidence"][0]["conversation_ref"] == "c1"
    assert first["evidence"][0]["turn"] == 1
    assert second["attainment"] == "no_evidence" and second["evidence"] == []
    trait = (await request(harness, "t1"))["detail"]
    assert trait["kind"] == "trait" and trait["evidence"][0]["learner_quote"] == QUOTE
    page = (await request(harness, "c1"))["detail"]
    assert len(page["turns"]) == 20 and page["has_more"]
    assert page["turns"][0]["learner_quote"] == QUOTE
    assert page["turns"][0]["tutor_reply_summary"] == "（未记录讲解摘要）"
    assert "Private tutor answer" not in str(page)
    page = (await request(harness, "c1", page=2))["detail"]
    assert len(page["turns"]) == 1 and not page["has_more"]
    assert page["turns"][0]["turn"] == 21
    assert (await request(harness, "c1", page=3))["detail"]["turns"] == []


@pytest.mark.parametrize("status", ["completed", "failed", "cancelled"])
@pytest.mark.asyncio
async def test_terminal_turn_refuses_unexpired_grant(harness, status):
    assert (await request(harness, "t1"))["outcome"] == "ok"
    with InternalUserScope("student-a", ""):
        assert await get_session_store().transition_turn("current-turn", status)
    for ref in ("m1", "t1", "c1"):
        assert await request(harness, ref) == NOT_FOUND


@pytest.mark.parametrize("status", ["queued", "running", "waiting_input"])
@pytest.mark.asyncio
async def test_active_turn_can_read_issued_refs(harness, status):
    with InternalUserScope("student-a", ""):
        sessions = get_session_store()
        if status != "queued":
            assert await sessions.transition_turn("current-turn", "running")
        if status == "waiting_input":
            assert await sessions.transition_turn("current-turn", status)
    assert (await request(harness, "t1"))["outcome"] == "ok"


@pytest.mark.asyncio
async def test_conversation_date_comes_from_owner_message_timestamp(harness):
    with InternalUserScope("student-a", ""):
        sessions = get_session_store()
        with sessions._connect() as conn:
            conn.execute(
                "UPDATE messages SET created_at=1767355199 WHERE session_id='old' AND role='user'"
            )
    rows = (await request(harness, "c1"))["detail"]["turns"]
    assert {row["date"] for row in rows} == {"2026-01-02"}


@pytest.mark.parametrize("missing", ["message", "timestamp"])
@pytest.mark.asyncio
async def test_missing_owner_timestamp_refuses_detail_instead_of_inventing_date(
    harness, monkeypatch, missing
):
    original = SQLiteSessionReader.get_messages

    def messages(reader, session_id):
        rows = original(reader, session_id)
        if missing == "message":
            return tuple(row for row in rows if row["role"] != "user")
        return tuple(
            {key: value for key, value in row.items() if key != "created_at"} for row in rows
        )

    monkeypatch.setattr(SQLiteSessionReader, "get_messages", messages)
    for ref in ("m1", "t1", "c1"):
        assert await request(harness, ref) == NOT_FOUND


@pytest.mark.parametrize("quote_fields", [{}, {"quote_turn_id": "old-1"}])
@pytest.mark.asyncio
async def test_unquoted_trait_checks_support_without_requiring_citation(harness, quote_fields):
    trait = harness.traits.create(
        draft(
            observation(
                "old",
                turn_ids=["old-1"],
                learner_quote=None,
                quote_turn_id=None,
            )
            | quote_fields
        ),
        now=NOW,
    )
    register(
        harness.store,
        [
            harness.entries[1].model_copy(update={"trait_id": trait["id"]}),
            harness.entries[2],
        ],
    )
    detail = (await request(harness, "t1"))["detail"]
    assert detail["situation"] == trait["situation"] and detail["evidence"] == []
    with harness.store._db.transaction() as conn:
        TeachingRepository(conn).revoke_points(
            user_id="student-a",
            workspace_id="",
            session_id="old",
            turn_ids=["old-1"],
            now=NOW,
        )
    assert await request(harness, "t1") == NOT_FOUND


@pytest.mark.parametrize("revoked_kind", ["turn", "message", "off_branch"])
@pytest.mark.asyncio
async def test_regenerated_answer_keeps_new_turn_not_reused_user_turn(harness, revoked_kind):
    with InternalUserScope("student-a", ""):
        sessions = get_session_store()
        messages = await sessions.get_messages("old")
        original_user = messages[0]["id"]
        await sessions.begin_turn("old", "tm_mastery", turn_id="replacement-b")
        await sessions.add_message(
            "old",
            "assistant",
            "New synthetic reply",
            metadata={"turn_id": "replacement-b"},
            parent_message_id=original_user,
        )
        await sessions.transition_turn("replacement-b", "completed")
    if revoked_kind != "off_branch":
        with harness.store._db.transaction() as conn:
            TeachingRepository(conn).revoke_points(
                user_id="student-a",
                workspace_id="",
                session_id="old",
                turn_ids=["old-1"] if revoked_kind == "turn" else [],
                message_ids=[str(messages[1]["id"])] if revoked_kind == "message" else [],
                now=NOW,
            )
    # Leave stale condition/trait evidence deliberately, as when cleanup is pending.
    LearningService(harness.store).condition_records.replace_turn(
        [
            replace(
                record(
                    "2", session="old", turn="replacement-b", date="2026-01-01", assessed_at=NOW
                ),
                learner_quote=QUOTE,
            ),
        ],
        conditions=("1", "2"),
    )
    conditions = (await request(harness))["detail"]["conditions"]
    assert conditions[0]["attainment"] == "no_evidence" and conditions[0]["evidence"] == []
    assert conditions[1]["attainment"] == "met_independently"
    assert conditions[1]["evidence"][0]["learner_quote"] == QUOTE
    assert await request(harness, "t1") == NOT_FOUND
    rows = (await request(harness, "c1"))["detail"]["turns"]
    assert len(rows) == 1 and rows[0]["learner_quote"] == QUOTE
    replacement_trait = harness.traits.create(
        draft(
            observation(
                "old",
                turn_ids=["replacement-b"],
                quote_turn_id="replacement-b",
                learner_quote=QUOTE,
            )
        ),
        now=NOW,
    )
    register(
        harness.store,
        [
            harness.entries[1].model_copy(update={"trait_id": replacement_trait["id"]}),
            harness.entries[2],
        ],
    )
    evidence = (await request(harness, "t1"))["detail"]["evidence"]
    assert len(evidence) == 1 and evidence[0]["learner_quote"] == QUOTE


@pytest.mark.asyncio
async def test_revoked_requesting_turn_cannot_use_unexpired_refs(harness):
    with harness.store._db.transaction() as conn:
        TeachingRepository(conn).revoke_points(
            user_id="student-a",
            workspace_id="",
            session_id="current",
            turn_ids=["current-turn"],
            now=NOW,
        )
    for ref in ("m1", "t1", "c1"):
        assert await request(harness, ref) == NOT_FOUND


@pytest.mark.parametrize("revoked_kind", ["turn", "message"])
@pytest.mark.asyncio
async def test_revoked_source_on_selected_branch_is_not_evidence(harness, revoked_kind):
    with InternalUserScope("student-a", ""):
        messages = await get_session_store().get_messages("old")
    with harness.store._db.transaction() as conn:
        TeachingRepository(conn).revoke_points(
            user_id="student-a",
            workspace_id="",
            session_id="old",
            turn_ids=["old-1"] if revoked_kind == "turn" else [],
            message_ids=[str(messages[0]["id"])] if revoked_kind == "message" else [],
            now=NOW,
        )
    condition = (await request(harness))["detail"]["conditions"][0]
    assert condition["attainment"] == "no_evidence" and condition["evidence"] == []
    assert await request(harness, "t1") == NOT_FOUND


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}])
@pytest.mark.asyncio
async def test_real_bearer_required(harness, headers):
    response = await harness.client.post(ROUTE, headers=headers, json=body())
    assert response.status_code == 401


@pytest.mark.parametrize(
    "grant,code",
    [
        ("invalid", "grant_invalid"),
        (ticket(lifetime=-1), "grant_expired"),
    ],
)
@pytest.mark.asyncio
async def test_real_grant_verification(harness, grant, code):
    response = await harness.client.post(ROUTE, headers=HEADERS, json=body(grant=grant))
    assert response.status_code == 403 and response.json()["error"]["code"] == code


@pytest.mark.parametrize(
    "grant",
    [
        ticket(user="student-b"),
        ticket(user="missing"),
        ticket(user="disabled"),
        ticket(session="old"),
        ticket(turn="old-1"),
        ticket(session="missing"),
        ticket(turn="missing"),
        ticket(workspace="missing"),
    ],
)
@pytest.mark.asyncio
async def test_foreign_missing_and_mismatched_identity_are_indistinguishable(harness, grant):
    assert await request(harness, grant=grant) == NOT_FOUND


@pytest.mark.parametrize("ref", ["m2", "t2", "c2", "s1"])
@pytest.mark.asyncio
async def test_unissued_and_self_reports_have_no_details(harness, ref):
    assert await request(harness, ref) == NOT_FOUND


@pytest.mark.parametrize(
    "changes",
    [
        {"ref": "m1", "page": 1},
        {"ref": "t1", "page": 2},
        {"ref": "s1", "page": 1},
        {"ref": "c1", "page": 0},
        {"ref": "c1", "page": True},
        {"schema_version": "dt.learner_record_detail.v0"},
        {"user_id": "student-b"},
        {"workspace": ""},
        {"ref": "x1"},
    ],
)
@pytest.mark.asyncio
async def test_closed_contract_rejects_invalid_requests(harness, changes):
    response = await harness.client.post(ROUTE, headers=HEADERS, json=body(**changes))
    assert response.status_code == 400


@pytest.mark.asyncio
async def test_expired_and_other_turn_whitelists_are_not_readable(harness):
    register(harness.store, harness.entries, expiry=NOW)
    assert await request(harness) == NOT_FOUND
    register(harness.store, [])
    register(harness.store, harness.entries, turn="other-turn")
    assert await request(harness) == NOT_FOUND


@pytest.mark.asyncio
async def test_source_session_recycled(harness):
    with InternalUserScope("student-a", ""):
        await get_session_store().delete_session("old")
    assert await request(harness, "c1") == NOT_FOUND
    assert await request(harness, "t1") == NOT_FOUND
    assert await request(harness) == NOT_FOUND


@pytest.mark.asyncio
async def test_condition_version_point_and_trait_rechecked(harness):
    with harness.store._db.transaction() as conn:
        repository = PathRepository(conn)
        progress = repository.load(harness.path_id, project=False)
        progress.modules[0].knowledge_points[0].objective_conditions_version = "v2"
        repository.save(progress, expected_revision=progress.version, now=NOW + 1)
    assert await request(harness) == NOT_FOUND
    # Simulate a source deletion arriving before the turn-ref deletion hook.
    with harness.store._db.transaction() as conn:
        conn.execute("DELETE FROM learning_traits WHERE id=?", (harness.entries[1].trait_id,))
    assert await request(harness, "t1") == NOT_FOUND


@pytest.mark.asyncio
async def test_pointer_cannot_authorize_foreign_trait_or_path(harness):
    with InternalUserScope("student-b", ""):
        other = LearningStore()
        foreign = TraitStore(other._db, scope=other.scope).create(
            draft(
                observation(
                    "old",
                    turn_ids=["old-1"],
                    quote_turn_id="old-1",
                    learner_quote=QUOTE,
                )
            ),
            now=NOW,
        )
    register(
        harness.store,
        [
            harness.entries[0].model_copy(update={"path_id": "foreign"}),
            harness.entries[1].model_copy(update={"trait_id": foreign["id"]}),
        ],
    )
    assert await request(harness) == NOT_FOUND
    assert await request(harness, "t1") == NOT_FOUND


@pytest.mark.asyncio
async def test_disabled_does_not_construct_readers_or_learning_store(harness, monkeypatch):
    monkeypatch.setattr(
        "deeptutor.learning.objective_conditions.ObjectiveConditions.enabled", lambda: False
    )

    def fail(*args, **kwargs):
        pytest.fail("disabled detail must not read")

    monkeypatch.setattr(LearningService, "for_point_learning_reads", fail)
    monkeypatch.setattr("deeptutor.learning.learner_record_detail.session_source_reader", fail)
    assert await request(harness) == NOT_FOUND
    with InternalUserScope("student-a", ""):
        assert (
            await LearningService(harness.store).read_learner_record_detail(
                session_id="current",
                turn_id="current-turn",
                ref="m1",
                now=NOW,
            )
            is None
        )


@pytest.mark.asyncio
async def test_real_shared_database_still_filters_current_student(harness):
    # Same real session/turn IDs exist in both accounts; use the same academic DB
    # deliberately so physical per-account paths cannot mask a missing SQL guard.
    with InternalUserScope("student-b", ""):
        foreign_view = LearningStore(
            harness.store._root, initialize=False, scope=SessionScope("student-b", "")
        )
        value = await LearningService(foreign_view).read_learner_record_detail(
            session_id="current",
            turn_id="current-turn",
            ref="c1",
            now=NOW,
        )
        assert value is None


@pytest.mark.asyncio
async def test_missing_nested_conversation_ref_does_not_expand_authorization(harness):
    register(harness.store, harness.entries[:2])
    detail = (await request(harness))["detail"]["conditions"][0]
    assert detail["attainment"] == "met_independently" and detail["evidence"] == []
    assert (await request(harness, "t1"))["detail"]["evidence"] == []
    assert await request(harness, "c1") == NOT_FOUND


@pytest.mark.parametrize("session_id", ["current", "old"])
@pytest.mark.parametrize("failure", ["exception", "missing_deletion_state"])
@pytest.mark.asyncio
async def test_batch_summary_failure_refuses_all_details(harness, monkeypatch, session_id, failure):
    original = SQLiteSessionReader.get_session_summaries

    def summaries(reader, ids):
        rows = original(reader, ids)
        if session_id not in ids:
            return rows
        if failure == "exception":
            raise sqlite3.OperationalError("SYNTHETIC-PRIVATE-DATABASE-ERROR")
        return tuple(
            {key: value for key, value in row.items() if key != "deleted_at"} for row in rows
        )

    def unsafe_single(*args):
        pytest.fail("must not use silently degrading get_session")

    monkeypatch.setattr(SQLiteSessionReader, "get_session_summaries", summaries)
    monkeypatch.setattr(SQLiteSessionReader, "get_session", unsafe_single)
    for ref in ("m1", "t1", "c1"):
        assert await request(harness, ref) == NOT_FOUND


@pytest.mark.asyncio
async def test_missing_session_file_refuses_details_without_recreating_database(harness):
    with InternalUserScope("student-a", ""):
        path = Path(get_session_store().db_path)
    saved = path.with_suffix(".temporarily-offline")
    path.rename(saved)
    try:
        for ref in ("m1", "t1", "c1"):
            assert await request(harness, ref) == NOT_FOUND
        assert not path.exists()
    finally:
        saved.rename(path)
    for ref in ("m1", "t1", "c1"):
        assert (await request(harness, ref))["outcome"] == "ok"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "source_id"),
    [
        ("get_messages_for_context", "old"),
        ("get_messages", "old"),
        ("get_turn", "old-1"),
        ("get_turn", "current-turn"),
    ],
)
@pytest.mark.parametrize("ref", ["m1", "t1", "c1"])
async def test_session_file_disappears_after_summary_refuses_detail(
    harness, monkeypatch, method, source_id, ref
):
    with InternalUserScope("student-a", ""):
        path = Path(get_session_store().db_path)
    saved = path.with_suffix(".temporarily-offline")
    original = getattr(SQLiteSessionReader, method)
    state = {"moved": False}

    def read(reader, identity, **kwargs):
        if identity == source_id and not state["moved"]:
            path.rename(saved)
            state["moved"] = True
        return original(reader, identity, **kwargs)

    monkeypatch.setattr(SQLiteSessionReader, method, read)
    try:
        assert await request(harness, ref) == NOT_FOUND
        assert state["moved"] and not path.exists()
    finally:
        if state["moved"]:
            saved.rename(path)
    assert (await request(harness, ref))["outcome"] == "ok"


@pytest.mark.asyncio
async def test_recycled_source_with_stale_academic_rows_never_uses_fallback(harness, monkeypatch):
    with InternalUserScope("student-a", ""):
        with get_session_store()._connect() as conn:
            conn.execute("UPDATE sessions SET deleted_at=? WHERE id='old'", (NOW,))
    monkeypatch.setattr(
        SQLiteSessionReader,
        "get_session",
        lambda *args: {
            "id": "old",
            "title": "unsafe fallback without deleted_at",
        },
    )
    condition = (await request(harness))["detail"]["conditions"][0]
    assert condition["attainment"] == "no_evidence" and condition["evidence"] == []
    assert await request(harness, "t1") == NOT_FOUND
    assert await request(harness, "c1") == NOT_FOUND


@pytest.mark.parametrize(
    "result,independent,expected",
    [
        ("met", "independent", "met_independently"),
        ("met", "prompted", "met_with_help"),
        ("not_met", None, "not_met"),
    ],
)
@pytest.mark.asyncio
async def test_detail_reuses_condition_attainment_projection(
    harness, result, independent, expected
):
    LearningService(harness.store).condition_records.replace_turn(
        [
            replace(
                record("1", session="old", turn="old-1", date="2026-01-01", assessed_at=NOW),
                result=result,
                independent=independent,
            )
        ],
        conditions=("1", "2"),
    )
    assert (await request(harness))["detail"]["conditions"][0]["attainment"] == expected


@pytest.mark.asyncio
async def test_excluded_trait_evidence_never_returns_cached_text(harness):
    with harness.store._db.transaction() as conn:
        conn.execute("UPDATE learning_trait_evidence SET excluded=1")
    assert await request(harness, "t1") == NOT_FOUND


@pytest.mark.parametrize("ref,page", [("m1", 2), ("t1", 2), ("c1", 0)])
@pytest.mark.asyncio
async def test_domain_rejects_invalid_pages_without_reading(harness, monkeypatch, ref, page):
    def fail():
        pytest.fail("invalid page must not read")

    monkeypatch.setattr("deeptutor.learning.learner_record_detail.session_source_reader", fail)
    assert (
        await LearningService(harness.store).read_learner_record_detail(
            session_id="current",
            turn_id="current-turn",
            ref=ref,
            page=page,
            now=NOW,
        )
        is None
    )


@pytest.mark.asyncio
async def test_deleted_turn_rechecked_with_stale_academic_evidence(harness):
    with InternalUserScope("student-a", ""):
        # Deliberately bypass academic hooks to model a pending cleanup delivery.
        sessions = get_session_store()
        with sessions._connect() as conn:
            conn.execute("DELETE FROM turns WHERE id='old-1'")
    mastery = (await request(harness))["detail"]["conditions"][0]
    assert mastery["evidence"] == [] and mastery["attainment"] == "no_evidence"
    assert await request(harness, "t1") == NOT_FOUND
    assert QUOTE not in str(await request(harness, "c1"))


@pytest.mark.asyncio
async def test_edited_quote_is_not_served_from_saved_evidence(harness):
    with InternalUserScope("student-a", ""):
        with get_session_store()._connect() as conn:
            conn.execute(
                "UPDATE messages SET content='Edited synthetic question' WHERE content=?", (QUOTE,)
            )
    mastery = (await request(harness))["detail"]["conditions"][0]
    assert mastery["evidence"] == [] and mastery["attainment"] == "no_evidence"
    assert await request(harness, "t1") == NOT_FOUND


@pytest.mark.asyncio
async def test_condition_pointer_selects_only_one_condition(harness):
    register(
        harness.store,
        [
            harness.entries[0].model_copy(update={"condition_id": "1"}),
            harness.entries[2],
        ],
    )
    conditions = (await request(harness))["detail"]["conditions"]
    assert [row["condition_id"] for row in conditions] == ["1"]
    register(harness.store, [harness.entries[0].model_copy(update={"condition_id": "99"})])
    assert await request(harness) == NOT_FOUND


@pytest.mark.parametrize("change", ["recycle", "edited_quote", "revoked", "never_had_evidence"])
@pytest.mark.asyncio
async def test_related_condition_without_live_evidence_is_not_found_but_mastery_survives(
    harness, change
):
    related = harness.entries[0].model_copy(update={"condition_id": "1", "ref": "m2"})
    register(harness.store, [*harness.entries, related])
    assert (await request(harness, "m2"))["detail"]["conditions"][0][
        "attainment"
    ] == "met_independently"
    if change == "never_had_evidence":
        related = related.model_copy(update={"condition_id": "2"})
        register(harness.store, [*harness.entries, related])
    elif change == "revoked":
        with harness.store._db.transaction() as conn:
            TeachingRepository(conn).revoke_points(
                user_id="student-a",
                workspace_id="",
                session_id="old",
                turn_ids=["old-1"],
                now=NOW,
            )
    else:
        with InternalUserScope("student-a", ""):
            with get_session_store()._connect() as conn:
                if change == "recycle":
                    conn.execute("UPDATE sessions SET deleted_at=? WHERE id='old'", (NOW,))
                else:
                    conn.execute(
                        "UPDATE messages SET content='Changed synthetic quote' WHERE content=?",
                        (QUOTE,),
                    )
    assert await request(harness, "m2") == NOT_FOUND
    detail = (await request(harness, "m1"))["detail"]
    assert [row["condition_id"] for row in detail["conditions"]] == ["1", "2"]
    target = detail["conditions"][1 if change == "never_had_evidence" else 0]
    assert target["attainment"] == "no_evidence" and target["evidence"] == []


@pytest.mark.asyncio
async def test_related_condition_survives_until_last_source_without_a_conversation_ref(harness):
    related = harness.entries[0].model_copy(update={"condition_id": "1", "ref": "m2"})
    register(harness.store, [harness.entries[0], related])
    LearningService(harness.store).condition_records.replace_turn(
        [
            replace(
                record("1", session="old", turn="old-2", date="2026-01-02", assessed_at=NOW),
                learner_quote="Synthetic question 2",
            )
        ],
        conditions=("1", "2"),
    )
    for turn, expected in (("old-1", "met_independently"), ("old-2", "no_evidence")):
        with harness.store._db.transaction() as conn:
            TeachingRepository(conn).revoke_points(
                user_id="student-a",
                workspace_id="",
                session_id="old",
                turn_ids=[turn],
                now=NOW,
            )
        ordinary = (await request(harness, "m1"))["detail"]["conditions"][0]
        assert ordinary["attainment"] == expected and ordinary["evidence"] == []
        if turn == "old-1":
            condition = (await request(harness, "m2"))["detail"]["conditions"][0]
            assert condition["attainment"] == "met_independently" and condition["evidence"] == []
        else:
            assert await request(harness, "m2") == NOT_FOUND


@pytest.mark.asyncio
async def test_missing_academic_library_returns_not_found_without_creating_it(harness):
    with InternalUserScope("student-b", ""):
        from deeptutor.services.path_service import get_path_service

        root = get_path_service().get_workspace_dir() / "learning" / "mastery"
        assert not root.exists()
    assert await request(harness, "c1", grant=ticket(user="student-b")) == NOT_FOUND
    assert not root.exists()


@pytest.mark.asyncio
async def test_current_recycled_session_cannot_open_old_refs(harness):
    with InternalUserScope("student-a", ""):
        await get_session_store().delete_session("current")
    for ref in ("m1", "t1", "c1"):
        assert await request(harness, ref) == NOT_FOUND


@pytest.mark.asyncio
async def test_conversation_uses_saved_summary_and_hides_foreign_summary(harness):
    with harness.store._db.transaction() as conn:
        for user, summary in (
            ("student-a", "Stored synthetic teaching summary"),
            ("student-b", "Foreign synthetic summary"),
        ):
            conn.execute(
                """INSERT INTO point_learning_records
                   (entry_key,user_id,workspace_id,course_id,path_id,kp_id,entry_type,
                    session_id,turn_id,source_ref,relation,coverage,learner_said,taught,
                    origin,occurred_at,created_at)
                   VALUES (?,?,?,'synthetic-course',?,'kp-synthetic','teaching_turn',
                           'old','old-1','synthetic-source','teach','partial',?,
                           ?,'native',?,?)""",
                (user, user, "", harness.path_id, QUOTE, summary, NOW, NOW),
            )
    rows = (await request(harness, "c1"))["detail"]["turns"]
    assert rows[0]["tutor_reply_summary"] == "Stored synthetic teaching summary"
    assert "Foreign synthetic summary" not in str(rows)


@pytest.mark.asyncio
async def test_legacy_conversation_without_turn_metadata_can_be_read(harness):
    with InternalUserScope("student-a", ""):
        sessions = get_session_store()
        await sessions.create_session(session_id="legacy")
        await sessions.add_message("legacy", "user", "Legacy synthetic question")
        await sessions.add_message("legacy", "assistant", "Legacy synthetic answer")
    register(
        harness.store,
        [
            TurnRecordRef(ref="c1", kind="conversation", source_session_id="legacy"),
        ],
    )
    rows = (await request(harness, "c1"))["detail"]["turns"]
    assert len(rows) == 1 and rows[0]["learner_quote"] == "Legacy synthetic question"


@pytest.mark.asyncio
async def test_production_mount_reads_real_authorized_record(harness, monkeypatch):
    clock = SimpleNamespace(time=lambda: NOW)
    monkeypatch.setattr("deeptutor.adapters.tm_service.retrieval_endpoint.time", clock)
    monkeypatch.setattr("deeptutor.adapters.tm_service.learner_record_detail.time", clock)
    app = FastAPI()
    assert mount_tm_retrieval(
        app,
        {
            "TM_RETRIEVAL_SECRET": SECRET,
            "TM_RETRIEVAL_TOKEN": TOKEN,
        },
        learner_record_detail_reader=TmLearnerRecordDetailService().handle,
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(ROUTE, headers=HEADERS, json=body("c1"))
    assert response.status_code == 200 and response.json()["outcome"] == "ok"


@pytest.mark.asyncio
async def test_errors_are_sanitized(harness, monkeypatch, caplog):
    def fail(*args):
        raise ValueError("SYNTHETIC-PRIVATE-TEXT")

    monkeypatch.setattr(LearningService, "record_detail_point", fail)
    response = await harness.client.post(ROUTE, headers=HEADERS, json=body())
    assert response.status_code == 500
    assert "SYNTHETIC-PRIVATE-TEXT" not in response.text + caplog.text


@pytest.mark.asyncio
async def test_production_mount_unconfigured_and_single_registration():
    app = FastAPI()
    reader = TmLearnerRecordDetailService().handle
    assert mount_tm_retrieval(app, {}, learner_record_detail_reader=reader) is False
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post(ROUTE, json=body())).status_code == 404
    for _ in range(2):
        assert mount_tm_retrieval(
            app,
            {
                "TM_RETRIEVAL_SECRET": SECRET,
                "TM_RETRIEVAL_TOKEN": TOKEN,
            },
            learner_record_detail_reader=reader,
        )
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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "first_has_reader", [False, True], ids=["without-then-with", "with-then-without"]
)
async def test_first_successful_mount_fixes_optional_detail_route(
    harness, monkeypatch, first_has_reader
):
    clock = SimpleNamespace(time=lambda: NOW)
    monkeypatch.setattr("deeptutor.adapters.tm_service.retrieval_endpoint.time", clock)
    monkeypatch.setattr("deeptutor.adapters.tm_service.learner_record_detail.time", clock)
    app = FastAPI()
    settings = {"TM_RETRIEVAL_SECRET": SECRET, "TM_RETRIEVAL_TOKEN": TOKEN}
    reader = TmLearnerRecordDetailService().handle
    assert mount_tm_retrieval(
        app, settings, learner_record_detail_reader=reader if first_has_reader else None
    )
    initial_routes = tuple(app.routes)
    assert mount_tm_retrieval(
        app, settings, learner_record_detail_reader=None if first_has_reader else reader
    )
    assert tuple(app.routes) == initial_routes
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(ROUTE, headers=HEADERS, json=body("c1"))
    if first_has_reader:
        assert response.status_code == 200
        assert response.json()["outcome"] == "ok"
        assert response.json()["detail"]["turns"][0]["learner_quote"] == QUOTE
    else:
        assert response.status_code == 404
