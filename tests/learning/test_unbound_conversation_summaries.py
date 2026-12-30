"""Unbound teaching summaries through real persistence and the detail endpoint."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest

from deeptutor.adapters.tm_service.learner_record_detail import TmLearnerRecordDetailService
from deeptutor.adapters.tm_service.retrieval_endpoint import mount_tm_retrieval
from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantSigner
from deeptutor.learning.condition_similarity_repository import ConditionSimilarityRepository
from deeptutor.learning.path_repository import PathRepository
from deeptutor.learning.service import LearningService
from deeptutor.learning.teaching_repository import TeachingRepository
from deeptutor.learning.turn_record_repository import TurnRecordRef
from deeptutor.services.session.deletion_outbox import deleted_event
from deeptutor.services.session.ports import adapt_session_store
from tests.learning.test_condition_pair_repository import (
    REFERENCE,
    TARGET,
    seed_course,
    seed_evidence,
)
from tests.learning.test_condition_records import record
from tests.learning.test_judgement_turns import rows
from tests.learning.test_no_course import unbound as unbound
from tests.learning.test_objective_conditions import configured as configured


@pytest.mark.asyncio
@pytest.mark.parametrize("revoke", ["turn", "session"])
async def test_unbound_taught_is_readable_and_revocation_removes_it(unbound, monkeypatch, revoke):
    env = unbound
    first = await env.send()
    second = await env.send()
    await env.drain()
    assert rows(env.store, "tm_courses") == []
    assert rows(env.store, "point_learning_records") == []
    records = rows(env.store, "off_course_learning_records")
    assert {row["turn_id"] for row in records} == {first["id"], second["id"]}
    assert {row["taught"] for row in records} == {"从首项开始，逐个比较。"}
    reader = adapt_session_store(env.chat).reader
    monkeypatch.setattr(
        "deeptutor.learning.learner_record_detail.session_source_reader", lambda: reader
    )
    current = await env.chat.create_session(title="编的详情读取对话")
    active = await env.chat.begin_turn(current["id"], "tm_mastery")
    now = 2_000_000_000
    monkeypatch.setattr(
        "deeptutor.adapters.tm_service.retrieval_endpoint.time",
        SimpleNamespace(time=lambda: now),
    )
    learning = LearningService(env.store)
    assert learning.register_turn_record_refs(
        user_id=env.store.scope.user_id,
        session_id=current["id"],
        turn_id=active["id"],
        entries=[TurnRecordRef(ref="c1", kind="conversation", source_session_id=env.session["id"])],
        expires_at=now + 300,
        now=now,
    )
    secret, token = "synthetic-unbound-secret", "synthetic-unbound-bearer"
    grant = RetrievalGrantSigner(secret, clock=lambda: now).issue(
        env.store.scope.user_id, "", [], active["id"], 300, session_id=current["id"]
    )
    app = FastAPI()
    assert mount_tm_retrieval(
        app,
        {"TM_RETRIEVAL_SECRET": secret, "TM_RETRIEVAL_TOKEN": token},
        learner_record_detail_reader=TmLearnerRecordDetailService(clock=lambda: now).handle,
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:

        async def read():
            response = await client.post(
                "/internal/tm/learning/record",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "schema_version": "dt.learner_record_detail.v1",
                    "grant": grant,
                    "ref": "c1",
                },
            )
            assert response.status_code == 200, response.text
            return response.json()

        detail = (await read())["detail"]
        assert [row["turn"] for row in detail["turns"]] == [1, 2]
        assert [row["tutor_reply_summary"] for row in detail["turns"]] == [
            "从首项开始，逐个比较。",
            "从首项开始，逐个比较。",
        ]
        assert learning.conversation_record_summaries(env.session["id"]) == {
            first["id"]: "从首项开始，逐个比较。",
            second["id"]: "从首项开始，逐个比较。",
        }
        if revoke == "session":
            env.store.apply_session_deletion(deleted_event(env.store.scope, env.session["id"]))
            assert learning.conversation_record_summaries(env.session["id"]) == {}
            assert await read() == {
                "schema_version": "dt.learner_record_detail.v1",
                "outcome": "not_found",
            }
        else:
            env.store._application.delete_turns(
                session_id=env.session["id"], turn_ids=[first["id"]]
            )
            assert learning.conversation_record_summaries(env.session["id"]) == {
                second["id"]: "从首项开始，逐个比较。"
            }
            remaining = (await read())["detail"]["turns"]
            assert [(row["turn"], row["tutor_reply_summary"]) for row in remaining] == [
                (2, "从首项开始，逐个比较。")
            ]


@pytest.mark.asyncio
async def test_unbound_summaries_keep_account_workspace_and_session_isolation(unbound):
    env = unbound
    turn = await env.send()
    await env.drain()
    with env.store._database.connect() as conn:
        repository = TeachingRepository(conn)
        assert repository.conversation_summaries(
            env.session["id"], user_id=env.store.scope.user_id, workspace_id=""
        ) == {turn["id"]: "从首项开始，逐个比较。"}
        assert (
            repository.conversation_summaries(
                env.session["id"], user_id="synthetic-foreign-account", workspace_id=""
            )
            == {}
        )
        assert (
            repository.conversation_summaries(
                env.session["id"], user_id=env.store.scope.user_id, workspace_id="foreign-workspace"
            )
            == {}
        )
        assert (
            repository.conversation_summaries(
                "synthetic-foreign-session", user_id=env.store.scope.user_id, workspace_id=""
            )
            == {}
        )


@pytest.mark.asyncio
async def test_unbound_evidence_does_not_join_real_course_similarity_candidates(unbound):
    env = unbound
    turn = await env.send()
    await env.drain()
    source = rows(env.store, "off_course_learning_records")[0]
    with env.store._database.connect() as conn:
        progress = PathRepository(conn).load(source["path_id"], project=False)
    point = progress.modules[0].knowledge_points[0]
    learning = LearningService(env.store)
    learning.condition_records.replace_turn(
        [
            replace(
                record(
                    "1",
                    session=env.session["id"],
                    turn=turn["id"],
                    date="2026-01-01",
                    assessed_at=source["occurred_at"],
                ),
                knowledge_point_id=point.id,
                conditions_version=point.objective_conditions_version,
                condition_text=point.objective_conditions[0],
                learner_quote="请讲遍历列表求最大值。",
            )
        ],
        conditions=("1", "2"),
    )
    assert learning.condition_records.records(point.id, point.objective_conditions_version)
    user = env.store.scope.user_id
    for ref in (TARGET, REFERENCE):
        seed_course(env.store._database, ref, user=user)
    seed_evidence(env.store._database, user=user)
    with env.store._database.transaction() as conn:
        repository = ConditionSimilarityRepository(conn)
        repository.enqueue(
            user_id=user,
            path_id=TARGET.path_id,
            kp_id=TARGET.kp_id,
            version=TARGET.conditions_version,
            kind="written",
            numbers={"1"},
        )
        assert repository.pending(user) == [(TARGET, REFERENCE)]
        assert (
            repository.evidenced_numbers(
                user, source["path_id"], point.id, point.objective_conditions_version
            )
            == set()
        )
