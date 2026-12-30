"""Issued learner references round-trip during a real, persisted teaching turn."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
import json
import threading
from types import SimpleNamespace

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio

from deeptutor.adapters.tm_service.capability import TmMasteryCapability
from deeptutor.adapters.tm_service.learner_record_detail import TmLearnerRecordDetailService
from deeptutor.adapters.tm_service.retrieval_endpoint import mount_tm_retrieval
from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantVerifier
from deeptutor.core.stream import StreamEventType
from deeptutor.learning.condition_pair_repository import ConditionPairRepository, ConditionRef
from deeptutor.learning.course_models import CourseWireBlock
from deeptutor.learning.course_store import CourseStore
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from deeptutor.learning.trait_store import TraitStore
from deeptutor.multi_user.paths import user_context
from deeptutor.services.session import get_session_store
from deeptutor.services.workspace.context import workspace_context
from tests._support.timing import HANG_GUARD_S
from tests.adapters.test_tm_mastery_adapter import RecordingStream, _configure_env, _context
from tests.adapters.test_tm_outline_snapshot import _kp, _progress
from tests.adapters.tm_service_stub import TmServiceStub
from tests.contracts.helpers import CONTRACTS, errors
from tests.learning.test_condition_records import record
from tests.learning.test_trait_store import draft, observation

SECRET = "synthetic-roundtrip-signing-secret"
BEARER = "synthetic-roundtrip-reverse-bearer"
ROUTE = "/internal/tm/learning/record"
VERSION = "dt.learner_record_detail.v1"
NOT_FOUND = {"schema_version": VERSION, "outcome": "not_found"}
QUOTE = "Synthetic quote 1"
ANSWER = "Synthetic assistant answer: compare the two collections."
COURSE = "Synthetic counting course"
RELATED_COURSE = "Synthetic reference course"
RELATED_QUOTE = "Synthetic quote 2"


class PausedTutor(TmServiceStub):
    """Hold only the external tutor boundary until detail requests have finished."""

    def __init__(self):
        self.received = asyncio.Event()
        self.release = threading.Event()
        self.loop = asyncio.get_running_loop()
        super().__init__()

    def _dispatch(self, handler, request, params):
        self.loop.call_soon_threadsafe(self.received.set)
        if not self.release.wait(HANG_GUARD_S):
            return
        super()._dispatch(handler, request, params)


async def read_ref(harness, ref):
    response = await harness.client.post(
        ROUTE,
        headers={"Authorization": f"Bearer {BEARER}"},
        json={"schema_version": VERSION, "grant": harness.payload["retrieval_grant"], "ref": ref},
    )
    assert response.status_code == 200, response.text
    value = response.json()
    assert errors(CONTRACTS / f"{VERSION}.json", "response", value) == []
    return value


async def seed_related_source(store, sessions, courses, target_course, *, date, now):
    point = _kp("kp-reference", name="Synthetic reference point")
    point.objective_conditions = ["Reference condition 1", "Reference condition 2"]
    point.objective_conditions_status = "ok"
    point.objective_conditions_version = "reference-v1"
    store.save(_progress(point, path_id="reference-path"))
    await sessions.create_session(session_id="related-source", title="Synthetic related source")
    course, _, _ = courses.create_course(
        canonical_name=RELATED_COURSE,
        discipline="math",
        adopt_path_id="reference-path",
        session_id="related-source",
        user_id=store.scope.user_id,
    )
    await sessions.begin_turn("related-source", "tm_mastery", turn_id="related-turn")
    await sessions.add_message(
        "related-source", "user", RELATED_QUOTE, metadata={"turn_id": "related-turn"}
    )
    answer = await sessions.add_message(
        "related-source",
        "assistant",
        "Synthetic reference reply.",
        metadata={"turn_id": "related-turn"},
    )
    await sessions.link_turn_message("related-turn", answer)
    assert await sessions.transition_turn("related-turn", "completed")
    LearningService(store).condition_records.replace_turn(
        [
            replace(
                record(
                    "2",
                    session="related-source",
                    turn="related-turn",
                    date=date,
                    assessed_at=now,
                    version="reference-v1",
                ),
                knowledge_point_id=point.id,
                condition_text=point.objective_conditions[1],
            )
        ],
        conditions=("1", "2"),
    )
    with store._db.transaction() as conn:
        conn.execute(
            """INSERT INTO point_learning_records
               (entry_key,user_id,workspace_id,course_id,path_id,kp_id,entry_type,
                session_id,turn_id,source_ref,answer_ref,origin,occurred_at,created_at)
               VALUES ('related-source',?,'',?,'reference-path',?,'answer',
                       'related-source','related-turn','related-turn','answer','grading',?,?)""",
            (store.scope.user_id, course.course_id, point.id, now, now),
        )
        assert ConditionPairRepository(conn).save_decision(
            user_id=store.scope.user_id,
            target=ConditionRef(
                course_id=target_course.course_id,
                path_id="p1",
                kp_id="kp-synthetic",
                conditions_version="v1",
                condition_id="2",
            ),
            reference=ConditionRef(
                course_id=course.course_id,
                path_id="reference-path",
                kp_id=point.id,
                conditions_version="reference-v1",
                condition_id="2",
            ),
            is_similar=True,
            now=now,
        )
    return course


@pytest_asyncio.fixture
async def roundtrip(make_user, monkeypatch, request):
    variant = getattr(request, "param", False)
    bulky = variant is True
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "true")
    with user_context(make_user("roundtrip-student")), workspace_context():
        sessions = get_session_store()
        await sessions.create_session(session_id="current")
        await sessions.create_session(session_id="source", title="Synthetic source conversation")
        store = LearningStore()
        prerequisites = [
            _kp(f"pre-{index}", name="前" * 100 if bulky else f"Prerequisite {index}")
            for index in range(8 if bulky else 1)
        ]
        current = _kp("kp-synthetic", *(point.id for point in prerequisites))
        for point in [current, *prerequisites]:
            point.objective_conditions = ["Synthetic condition 1", "Synthetic condition 2"]
            point.objective_conditions_status = "ok"
            point.objective_conditions_version = "v1"
        store.save(_progress(current, *prerequisites))
        courses = CourseStore(store)
        course, _, _ = courses.create_course(
            canonical_name=COURSE,
            discipline="math",
            adopt_path_id="p1",
            session_id="source",
            user_id=store.scope.user_id,
        )
        courses.resolve("current", course.course_id)
        await sessions.begin_turn("source", "tm_mastery", turn_id="source-turn")
        await sessions.add_message("source", "user", QUOTE, metadata={"turn_id": "source-turn"})
        answer = await sessions.add_message(
            "source", "assistant", ANSWER, metadata={"turn_id": "source-turn"}
        )
        await sessions.link_turn_message("source-turn", answer)
        assert await sessions.transition_turn("source-turn", "completed")
        now = float((await sessions.get_messages("source"))[-1]["created_at"])
        date = datetime.fromtimestamp(now, UTC).date().isoformat()
        LearningService(store).condition_records.replace_turn(
            [record("1", session="source", turn="source-turn", date=date, assessed_at=now)],
            conditions=("1", "2"),
        )
        traits = TraitStore(store._db, scope=store.scope)
        for index in range(4 if bulky else 1):
            traits.create(
                draft(
                    observation(
                        "source",
                        turn_ids=["source-turn"],
                        quote_turn_id="source-turn",
                        learner_quote=QUOTE,
                        occurred_at=now,
                    ),
                    situation="情" * 200 if bulky else "Comparing two small collections.",
                    tutor_use="用" * 200 if bulky else "Start with a small counting case.",
                ),
                now=now + index,
            )
        current_mastery = LearningService(store).condition_records.read_mastery(
            "kp-synthetic", "v1"
        )
        related_course = None
        if variant == "related":
            related_course = await seed_related_source(
                store, sessions, courses, course, date=date, now=now
            )
        await sessions.begin_turn("current", "tm_mastery", turn_id="current-turn")
        await sessions.add_message(
            "current", "user", "Continue counting.", metadata={"turn_id": "current-turn"}
        )
        context = _context(
            session_id="current",
            turn_id="current-turn",
            user_message="Continue counting.",
            history=[],
            knowledge_bases=[],
        )
        context.metadata["course"] = CourseWireBlock.build(
            "bound", binding=courses.open_binding("current"), course=course
        )
        app = FastAPI()
        assert mount_tm_retrieval(
            app,
            {"TM_RETRIEVAL_SECRET": SECRET, "TM_RETRIEVAL_TOKEN": BEARER},
            learner_record_detail_reader=TmLearnerRecordDetailService().handle,
        )
        with PausedTutor() as tutor:
            _configure_env(
                monkeypatch,
                tutor,
                TM_RETRIEVAL_SECRET=SECRET,
                TM_RETRIEVAL_TOKEN=BEARER,
                TM_SERVICE_READ_TIMEOUT_SECONDS="120",
                TM_SERVICE_TURN_TIMEOUT_SECONDS="240",
            )
            stream = RecordingStream()
            task = asyncio.create_task(TmMasteryCapability().run(context, stream))
            received = asyncio.create_task(tutor.received.wait())
            try:
                done, _ = await asyncio.wait(
                    {task, received}, timeout=HANG_GUARD_S, return_when=asyncio.FIRST_COMPLETED
                )
                if task in done:
                    await task
                assert received in done, "The capability did not send its teaching request"
                assert not task.done(), "Details must be read while teaching is still running"
                payload = tutor.snapshot()[0].body
                grant = RetrievalGrantVerifier(SECRET).verify(payload["retrieval_grant"])
                assert (grant.user_id, grant.session_id, grant.turn_id, grant.workspace) == (
                    store.scope.user_id,
                    "current",
                    "current-turn",
                    "",
                )
                assert (await sessions.get_active_turn("current"))["id"] == "current-turn"
                assert payload["metadata"]["deeptutor"]["course"]["canonical_name"] == COURSE
                async with AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://synthetic"
                ) as client:
                    yield SimpleNamespace(
                        client=client,
                        payload=payload,
                        sessions=sessions,
                        store=store,
                        task=task,
                        tutor=tutor,
                        stream=stream,
                        date=date,
                        course=course,
                        related_course=related_course,
                        current_mastery=current_mastery,
                    )
            finally:
                tutor.release.set()
                received.cancel()
                await asyncio.gather(received, return_exceptions=True)
                try:
                    await asyncio.wait_for(task, HANG_GUARD_S)
                finally:
                    active = await sessions.get_active_turn("current")
                    if active is not None:
                        await sessions.transition_turn("current-turn", "completed")


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["completed", "failed", "cancelled"])
async def test_issued_summary_refs_open_during_teaching_but_not_after_turn_end(roundtrip, terminal):
    summary = roundtrip.payload["metadata"]["deeptutor"]["learner_record"]
    assert summary["truncated"] is False
    assert summary["conversations"] == [
        {
            "ref": "c1",
            "date": roundtrip.date,
            "course_name": COURSE,
            "title": "Synthetic source conversation",
            "turn_count": 1,
        }
    ]
    assert [row["ref"] for row in summary["mastery"]] == ["m1", "m2"]
    assert [row["ref"] for row in summary["traits"]] == ["t1"]
    assert summary["mastery"][0]["course_name"] == COURSE
    assert summary["mastery"][0]["status"] == "partial"
    mastery = await read_ref(roundtrip, "m1")
    assert mastery["outcome"] == "ok"
    assert mastery["detail"]["conditions"][0]["evidence"][0]["learner_quote"] == QUOTE
    assert mastery["detail"]["conditions"][0]["evidence"][0]["conversation_ref"] == "c1"
    assert mastery["detail"]["conditions"][1]["attainment"] == "no_evidence"
    assert (await read_ref(roundtrip, "m2"))["detail"]["conditions"][0]["evidence"] == []
    trait = await read_ref(roundtrip, summary["traits"][0]["ref"])
    assert trait["outcome"] == "ok"
    assert trait["detail"]["evidence"][0]["conversation_ref"] == "c1"
    assert trait["detail"]["evidence"][0]["learner_quote"] == QUOTE
    conversation = await read_ref(roundtrip, "c1")
    assert conversation["detail"]["turns"] == [
        {
            "turn": 1,
            "date": roundtrip.date,
            "learner_quote": QUOTE,
            "tutor_reply_summary": "（未记录讲解摘要）",
        }
    ]
    assert ANSWER not in str(conversation)
    messages = await roundtrip.sessions.get_messages("source")
    assert [(row["role"], row["content"]) for row in messages] == [
        ("user", QUOTE),
        ("assistant", ANSWER),
    ]
    assert not roundtrip.task.done()
    roundtrip.tutor.release.set()
    await asyncio.wait_for(roundtrip.task, HANG_GUARD_S)
    assert any(event.type == StreamEventType.CONTENT for event in roundtrip.stream.events)
    assert await roundtrip.sessions.transition_turn("current-turn", terminal)
    # The same still-unexpired signed grant must not bypass the active-turn check.
    RetrievalGrantVerifier(SECRET).verify(roundtrip.payload["retrieval_grant"])
    for ref in ("m1", "m2", "t1", "c1"):
        assert await read_ref(roundtrip, ref) == NOT_FOUND


@pytest.mark.asyncio
@pytest.mark.parametrize("roundtrip", [True], indirect=True)
async def test_budget_trimmed_live_sources_never_receive_readable_refs(roundtrip):
    summary = roundtrip.payload["metadata"]["deeptutor"]["learner_record"]
    assert summary["truncated"] is True
    assert len(json.dumps(summary, ensure_ascii=False).encode("utf-8")) <= 6 * 1024
    assert summary["conversations"] == []
    assert [row["ref"] for row in summary["mastery"]] == ["m1"]
    assert len(summary["traits"]) == 4
    assert (await read_ref(roundtrip, "m1"))["outcome"] == "ok"
    for trait in summary["traits"]:
        assert (await read_ref(roundtrip, trait["ref"]))["outcome"] == "ok"
    # Both sources exist: these are budget exclusions, not missing-source rejections.
    assert (await roundtrip.sessions.get_session("source"))["id"] == "source"
    assert roundtrip.store.load("p1").modules[0].knowledge_points[1].id == "pre-0"
    for ref in ("c1", *(f"m{index}" for index in range(2, 10))):
        assert await read_ref(roundtrip, ref) == NOT_FOUND
    assert not roundtrip.task.done()


@pytest.mark.asyncio
async def test_deleting_sources_revokes_old_issued_refs_before_teaching_finishes(roundtrip):
    for ref in ("m1", "t1", "c1"):
        assert (await read_ref(roundtrip, ref))["outcome"] == "ok"
    assert await roundtrip.sessions.delete_session("source")
    assert await read_ref(roundtrip, "c1") == NOT_FOUND
    assert await read_ref(roundtrip, "t1") == NOT_FOUND
    mastery = await read_ref(roundtrip, "m1")
    assert mastery["outcome"] == "ok"
    assert all(
        row["attainment"] == "no_evidence" and row["evidence"] == []
        for row in mastery["detail"]["conditions"]
    )
    progress = roundtrip.store.load("p1")
    progress.modules[0].knowledge_points = [
        point for point in progress.modules[0].knowledge_points if point.id != "kp-synthetic"
    ]
    roundtrip.store.save(progress)
    assert await read_ref(roundtrip, "m1") == NOT_FOUND
    assert not roundtrip.task.done()


@pytest.mark.asyncio
@pytest.mark.parametrize("roundtrip", ["related"], indirect=True)
async def test_related_single_condition_ref_opens_then_last_source_loss_revokes_it(roundtrip):
    summary = roundtrip.payload["metadata"]["deeptutor"]["learner_record"]
    assert errors(CONTRACTS / "deeptutor.learner_record.v1.json", "record", summary) == []
    current = next(row for row in summary["mastery"] if row["scope"] == "current")
    (related,) = [row for row in summary["mastery"] if row["scope"] == "related"]
    assert roundtrip.related_course.course_id != roundtrip.course.course_id
    assert related == {
        "ref": related["ref"],
        "scope": "related",
        "course_name": RELATED_COURSE,
        "knowledge_point_name": "Synthetic reference point",
        "status": "partial",
        "conditions": [
            {
                "condition_id": "2",
                "text": "Reference condition 2",
                "attainment": "met_independently",
                "evidence_count": 1,
                "last_date": roundtrip.date,
            }
        ],
        "unresolved_misconceptions": [],
        "is_reference_only": True,
    }
    assert current["status"] == "partial"
    assert current["conditions"][1]["attainment"] == "no_evidence"
    records = LearningService(roundtrip.store).condition_records
    reference_mastery = records.read_mastery("kp-reference", "reference-v1").mastery
    assert reference_mastery == "partially_mastered"
    assert records.read_mastery("kp-synthetic", "v1") == roundtrip.current_mastery
    current_detail = await read_ref(roundtrip, current["ref"])
    assert current_detail["outcome"] == "ok"
    detail = await read_ref(roundtrip, related["ref"])
    assert detail["outcome"] == "ok"
    conversation_ref = next(
        row["ref"] for row in summary["conversations"] if row["title"] == "Synthetic related source"
    )
    assert detail["detail"] == {
        "kind": "mastery",
        "ref": related["ref"],
        "conditions": [
            {
                "condition_id": "2",
                "text": "Reference condition 2",
                "attainment": "met_independently",
                "evidence": [
                    {
                        "conversation_ref": conversation_ref,
                        "conversation_title": "Synthetic related source",
                        "turn": 1,
                        "learner_quote": RELATED_QUOTE,
                        "judged_at": roundtrip.date,
                    }
                ],
            }
        ],
    }
    assert records.read_mastery("kp-synthetic", "v1") == roundtrip.current_mastery
    assert await roundtrip.sessions.delete_session("related-source")
    RetrievalGrantVerifier(SECRET).verify(roundtrip.payload["retrieval_grant"])
    assert not roundtrip.task.done()
    assert (await roundtrip.sessions.get_active_turn("current"))["id"] == "current-turn"
    assert await read_ref(roundtrip, related["ref"]) == NOT_FOUND
    assert await read_ref(roundtrip, conversation_ref) == NOT_FOUND
    assert await read_ref(roundtrip, current["ref"]) == current_detail
    assert records.read_mastery("kp-synthetic", "v1") == roundtrip.current_mastery
    assert records.read_mastery("kp-reference", "reference-v1").mastery == reference_mastery
