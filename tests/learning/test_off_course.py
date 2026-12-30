"""Off-course intake and deletion through real turns and the learning database."""

from __future__ import annotations

from fastapi import HTTPException
import pytest

from deeptutor.adapters.tm_service.client import TmServiceClient
from deeptutor.api.routers import mastery_path
from deeptutor.learning.condition_store import ConditionRecord, ConditionRecordStore, SelfReport
from deeptutor.learning.course_models import PathNotFoundError
from deeptutor.learning.course_store import CourseStore
from deeptutor.learning.course_topic import CourseTopicLink
from deeptutor.learning.learning_ingest import IngestRequest
from deeptutor.learning.models import KnowledgePoint, LearningModule
from deeptutor.learning.path_repository import PathRepository
from deeptutor.learning.service import LearningService
from deeptutor.learning.teaching_repository import TeachingRepository
from deeptutor.services.config.runtime_settings import get_runtime_settings_service
from deeptutor.services.session.deletion_outbox import deleted_event
from tests.learning.test_condition_turns import learning_turn as learning_turn
from tests.learning.test_judgement_turns import rows
from tests.learning.test_objective_conditions import configured as configured


@pytest.fixture
def off_course_turn(learning_turn, monkeypatch):
    store, course, send, model = learning_turn
    CourseStore(store).confirm_path(course.course_id)
    envelopes = []

    async def tutor(_self, payload):
        event = {
            "schema": "tm.learning_event.v4",
            "session_id": payload["session_id"],
            "turn_id": payload["turn_id"],
            "course_id": course.course_id,
            "seq": 0,
            "event_type": "turn_focus",
            "kp_id": None,
            "payload": {"navigation": "none", "points": []},
        }
        envelopes.append(event)
        yield {"type": "content", "data": {"content": "这里逐个比较两种课外的计数方法。"}}
        yield {"type": "learning_event", "data": event}
        yield {
            "type": "done",
            "data": {"session_id": payload["session_id"], "turn_id": payload["turn_id"]},
        }

    monkeypatch.setattr(TmServiceClient, "stream", tutor)
    return store, course, send, model, envelopes


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_empty_focus_only_enqueues_when_enabled_without_changing_course(
    off_course_turn, enabled
):
    store, course, send, (_, calls), envelopes = off_course_turn
    get_runtime_settings_service().save_system({"student_model_enabled": enabled})
    before = store.load(course.path_id).model_dump()
    courses = CourseStore(store).list_courses()
    paths = store.list_all()
    await send("换个问题，课外的计数方法是什么？")
    assert store.load(course.path_id).model_dump() == before
    assert CourseStore(store).list_courses() == courses
    assert store.list_all() == paths
    assert rows(store, "point_learning_records") == []
    assert rows(store, "point_learning_navigation_facts") == []
    assert rows(store, "mastery_judgement_queue") == []
    assert calls == []
    queue = rows(store, "mastery_off_course_queue")
    registry = rows(store, "mastery_off_course_paths")
    assert len(queue) == len(registry) == int(enabled)
    if enabled:
        assert queue[0] == {
            "user_id": store.scope.user_id,
            "workspace_id": store.scope.workspace_id,
            "session_id": send.session["id"],
            "turn_id": envelopes[0]["turn_id"],
            "course_id": course.course_id,
            "source_path_id": course.path_id,
            "path_id": registry[0]["path_id"],
            "created_at": queue[0]["created_at"],
        }
        with store._database.connect() as conn:
            hidden = PathRepository(conn).load(registry[0]["path_id"], project=False)
        assert hidden.off_course is True
        assert hidden.book_id.startswith("offcourse-")
        assert hidden.modules == []
    else:
        assert len(rows(store, "mastery_paths")) == 1


@pytest.mark.asyncio
async def test_replay_does_not_duplicate_work_and_later_turn_reuses_hidden_path(off_course_turn):
    store, course, send, _, envelopes = off_course_turn
    first = await send()
    request = IngestRequest(
        session_id=send.session["id"],
        turn_id=first["id"],
        course_id=course.course_id,
        learner_message="编的课外提问",
        user_id=store.scope.user_id,
        workspace_id=store.scope.workspace_id,
        events=[envelopes[0]],
    )
    result = store._application.ingest(request)
    assert result.status == "ok"
    assert len(rows(store, "mastery_off_course_queue")) == 1
    await send()
    assert len(rows(store, "mastery_off_course_queue")) == 2
    assert len(rows(store, "mastery_off_course_paths")) == 1
    assert len({r["path_id"] for r in rows(store, "mastery_off_course_queue")}) == 1


@pytest.mark.asyncio
async def test_hidden_path_cannot_be_opened_projected_or_adopted(off_course_turn):
    store, _, send, _, _ = off_course_turn
    await send()
    hidden_id = rows(store, "mastery_off_course_paths")[0]["path_id"]
    assert store.load(hidden_id) is None
    assert store.exists(hidden_id) is False
    assert store.load_with_learning_evidence(hidden_id, "temporary-count") == (None, [], 0)
    assert hidden_id not in store.list_all()
    assert hidden_id not in [p.book_id for p, *_ in store.list_topic_snapshots()]
    with pytest.raises(KeyError, match=hidden_id):
        with store.transaction(hidden_id):
            pytest.fail("A hidden path must not enter a course transaction")
    with pytest.raises(PathNotFoundError, match="no course"):
        CourseTopicLink(CourseStore(store)).attach(
            hidden_id, discipline="engineering", canonical_name="编的收编课程"
        )
    assert len(CourseStore(store).list_courses()) == 1
    for endpoint in (
        mastery_path.get_progress,
        mastery_path.get_progress_map,
        mastery_path.get_progress_board,
        mastery_path.get_progress_events,
        mastery_path.get_progress_sessions,
        mastery_path.get_topic,
    ):
        with pytest.raises(HTTPException) as error:
            await endpoint(hidden_id)
        assert error.value.status_code == 404, endpoint.__name__
    assert rows(store, "mastery_off_course_paths")[0]["path_id"] == hidden_id


def seed_temporary_point(store, course, sources):
    hidden_id = rows(store, "mastery_off_course_paths")[0]["path_id"]
    with store._database.transaction() as conn:
        repo = PathRepository(conn)
        progress = repo.load(hidden_id, project=False)
        progress.modules = [
            LearningModule(
                id="temporary",
                name="编的课外内容",
                order=0,
                knowledge_points=[
                    KnowledgePoint(
                        id="temporary-count",
                        name="计数方法",
                        type="concept",
                        module_id="temporary",
                        objective_conditions=["能逐个计数"],
                        objective_conditions_version="count-version",
                        objective_conditions_status="ok",
                    )
                ],
            )
        ]
        repo.save(progress, expected_revision=progress.version, now=10)
        for session_id, turn_id in sources:
            TeachingRepository(conn).append_point(
                entry_key=f"temporary:{turn_id}",
                user_id=store.scope.user_id,
                workspace_id=store.scope.workspace_id,
                course_id=course.course_id,
                path_id=hidden_id,
                kp_id="temporary-count",
                entry_type="teaching_turn",
                session_id=session_id,
                turn_id=turn_id,
                source_ref=turn_id,
                relation="teach",
                coverage="partial",
                learner_said="想知道怎样计数",
                taught="逐个计数",
                origin="native",
                occurred_at=10,
                created_at=10,
            )
            ConditionRecordStore(store._database, scope=store.scope).enqueue_in(
                conn,
                path_id=hidden_id,
                session_id=session_id,
                turn_id=turn_id,
                turn_at=10,
                points={"temporary-count": "count-version"},
            )
    conditions = ConditionRecordStore(store._database, scope=store.scope)
    for session_id, turn_id in sources:
        conditions.replace_turn(
            [
                ConditionRecord(
                    knowledge_point_id="temporary-count",
                    conditions_version="count-version",
                    condition_number="1",
                    condition_text="能逐个计数",
                    result="met",
                    independent="independent",
                    learner_quote="一个接一个",
                    evidence_description="编的计数表现",
                    session_id=session_id,
                    turn_id=turn_id,
                    turn_date="2026-12-29",
                    turn_at=10,
                    assessed_at=11,
                    next_check="换一组",
                )
            ],
            conditions=["能逐个计数"],
            now=11,
        )
        conditions.add_self_report(
            SelfReport(
                "temporary-count",
                "1",
                "我会计数",
                session_id,
                turn_id,
                10,
            )
        )
        conditions.record_misconception(
            knowledge_point_id="temporary-count",
            conditions_version="count-version",
            text="重复计算首项",
            session_id=session_id,
            turn_id=turn_id,
        )
    for item in conditions.pending_judgements(hidden_id):
        conditions.finish_judgement(item, error="编的失败", measurements={"elapsed_seconds": 0})
    return hidden_id


@pytest.mark.asyncio
@pytest.mark.parametrize("whole_session", [True, False])
@pytest.mark.parametrize("source_count", [1, 2])
@pytest.mark.parametrize("enabled_at_deletion", [True, False])
async def test_deletion_clears_sources_and_only_removes_points_without_other_sources(
    off_course_turn, whole_session, source_count, enabled_at_deletion
):
    store, course, send, _, _ = off_course_turn
    first = await send()
    sources = [(send.session["id"], first["id"])]
    if source_count == 2:
        session = await send.chat.create_session(title="另一段编的课外对话")
        second = await send(session_id=session["id"])
        sources.append((session["id"], second["id"]))
    hidden_id = seed_temporary_point(store, course, sources)
    assert len(rows(store, "condition_mastery_states")) == 1
    before = store.load(course.path_id).model_dump()
    get_runtime_settings_service().save_system({"student_model_enabled": enabled_at_deletion})
    if whole_session:
        store.apply_session_deletion(deleted_event(store.scope, send.session["id"]))
    else:
        store._application.delete_turns(session_id=send.session["id"], turn_ids=[first["id"]])
    for table in (
        "point_learning_records",
        "mastery_off_course_queue",
        "mastery_judgement_queue",
        "mastery_judgement_runs",
        "condition_records",
        "student_condition_self_reports",
        "condition_misconceptions",
    ):
        remaining = rows(store, table)
        assert len(remaining) == source_count - 1, table
        assert all(r["turn_id"] != first["id"] for r in remaining), table
    with store._database.connect() as conn:
        hidden = PathRepository(conn).load(hidden_id, project=False)
        TeachingRepository(conn).project_points(
            hidden, user_id=store.scope.user_id, workspace_id=store.scope.workspace_id
        )
    assert hidden.current_module_id == ""
    assert hidden.current_kp_index == 0
    assert [p.id for m in hidden.modules for p in m.knowledge_points] == (
        ["temporary-count"] if source_count == 2 else []
    )
    assert len(rows(store, "condition_mastery_states")) == source_count - 1
    assert store.load(course.path_id).modules == [
        LearningModule.model_validate(m) for m in before["modules"]
    ]
    assert not any(
        r["path_id"] == hidden_id and r["event_type"].startswith("progress.")
        for r in rows(store, "mastery_events")
    )
    assert (
        LearningService(store).read_point_learning_record(course.course_id, "loops").entries == ()
    )
    assert all(r["path_id"] == hidden_id for r in rows(store, "point_learning_records"))
