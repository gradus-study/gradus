"""Off-course intake and deletion through real turns and the learning database."""

from __future__ import annotations

import json

from fastapi import HTTPException
import pytest

from deeptutor.adapters.tm_service.client import TmServiceClient
from deeptutor.api.routers import mastery_path
from deeptutor.learning.condition_jobs import ConditionJobs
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
from tests.learning.test_objective_conditions import CONDITIONS, PASS
from tests.learning.test_objective_conditions import configured as configured


@pytest.fixture
def off_course_turn(learning_turn, monkeypatch):
    store, course, send, model = learning_turn
    CourseStore(store).confirm_path(course.course_id)
    envelopes = []
    scheduled = []
    jobs = ConditionJobs.shared()
    monkeypatch.setattr(
        jobs,
        "submit",
        lambda _root, _key, work: scheduled.append(work),
    )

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

    async def drain_scheduled_jobs():
        while scheduled:
            await scheduled.pop(0)()

    send.drain_scheduled_jobs = drain_scheduled_jobs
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
            "status": "pending",
            "kp_id": None,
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
async def test_recognition_creates_a_hidden_point_and_judges_its_source_turn(
    off_course_turn, configured, monkeypatch
):
    import json

    from deeptutor.learning import fill_blank_jev, off_course

    store, course, send, (_, judge_calls), _ = off_course_turn
    course_before = store.load(course.path_id).model_dump()
    from deeptutor.learning import judgement_jobs
    from tests.learning.test_judgement_turns import rows

    drained_paths = []
    original_drain = judgement_jobs.JudgementJobs.drain

    async def record_drain(jobs, path_id):
        drained_paths.append(path_id)
        await original_drain(jobs, path_id)

    monkeypatch.setattr(judgement_jobs.JudgementJobs, "drain", record_drain)

    extraction_calls = []

    async def extract(config, **kwargs):
        extraction_calls.append(kwargs)
        return json.dumps({"point_name": "矩阵行列式", "scope": "解释二阶行列式的意义"})

    monkeypatch.setattr(off_course, "complete_with_config", extract)
    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: object())
    monkeypatch.setattr(
        fill_blank_jev,
        "call",
        lambda client, body: _jev_none(),
    )
    conditions_script, condition_calls = configured
    conditions_script({"conditions": CONDITIONS}, PASS)

    turn = await send("二阶行列式有什么意义？")
    await send.drain_scheduled_jobs()

    queue = rows(store, "mastery_off_course_queue")
    assert [(row["status"], row["kp_id"]) for row in queue] == [("done", queue[0]["kp_id"])]
    hidden_id = queue[0]["path_id"]
    assert drained_paths and set(drained_paths) == {hidden_id}
    with store._database.connect() as conn:
        hidden = PathRepository(conn).load(hidden_id, project=False)
    point = next(p for m in hidden.modules for p in m.knowledge_points)
    assert point.name == "矩阵行列式"
    assert point.learning_objective == "解释二阶行列式的意义"
    record = rows(store, "point_learning_records")[0]
    assert (record["session_id"], record["turn_id"], record["kp_id"]) == (
        send.session["id"],
        turn["id"],
        point.id,
    )
    assert record["course_id"] == course.course_id
    assert record["path_id"] == hidden_id and record["relation"] == "qa"
    assert condition_calls, "temporary-point conditions were not requested"
    assert point.objective_conditions == CONDITIONS
    assert len(extraction_calls) == 1 and judge_calls
    assert rows(store, "mastery_judgement_queue")[0]["path_id"] == hidden_id
    assert store.load(course.path_id).model_dump() == course_before
    store._application.delete_turns(session_id=send.session["id"], turn_ids=[turn["id"]])
    with store._database.connect() as conn:
        after_delete = PathRepository(conn).load(hidden_id, project=False)
    assert all(not module.knowledge_points for module in after_delete.modules)
    assert rows(store, "mastery_off_course_queue") == []
    assert rows(store, "point_learning_records") == []


async def _jev_none():
    return {"answers": {"point": {"choice": "none"}}}


@pytest.mark.asyncio
async def test_same_point_in_another_conversation_reuses_the_candidate(
    off_course_turn, configured, monkeypatch
):
    import json

    from deeptutor.learning import fill_blank_jev, off_course
    from tests.learning.test_judgement_turns import rows

    store, _, send, _, _ = off_course_turn
    script, _ = configured
    script({"conditions": CONDITIONS}, PASS)

    async def extract(config, **kwargs):
        return json.dumps({"point_name": "矩阵行列式", "scope": "解释二阶行列式的意义"})

    async def choose(_client, body):
        criteria = body["questions"]["point"]["criteria"]
        return {"answers": {"point": {"choice": "p1" if "p1" in criteria else "none"}}}

    monkeypatch.setattr(off_course, "complete_with_config", extract)
    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: object())
    monkeypatch.setattr(fill_blank_jev, "call", choose)
    first = await send("二阶行列式有什么意义？")
    await send.drain_scheduled_jobs()
    first_point = rows(store, "mastery_off_course_queue")[0]["kp_id"]
    other = await send.chat.create_session(title="另一段编的课外对话")
    second = await send("二阶行列式有什么意义？", session_id=other["id"])
    await send.drain_scheduled_jobs()

    queue = rows(store, "mastery_off_course_queue")
    records = rows(store, "point_learning_records")
    assert [row["status"] for row in queue] == ["done", "done"]
    assert [row["kp_id"] for row in queue] == [first_point, first_point]
    assert {row["turn_id"] for row in records} == {first["id"], second["id"]}
    assert len(records) == 2


@pytest.mark.asyncio
async def test_empty_extraction_completes_without_creating_a_point(
    off_course_turn, monkeypatch
):
    import json

    from deeptutor.learning import off_course
    from tests.learning.test_judgement_turns import rows

    store, _, send, (_, model_calls), _ = off_course_turn

    async def extract(config, **kwargs):
        return json.dumps({"point_name": " ", "scope": ""})

    monkeypatch.setattr(off_course, "complete_with_config", extract)
    turn = await send("你好")
    await send.drain_scheduled_jobs()

    queue = rows(store, "mastery_off_course_queue")
    assert queue[0]["status"] == "skipped" and queue[0]["kp_id"] is None
    assert rows(store, "point_learning_records") == []
    assert rows(store, "mastery_judgement_queue") == []
    assert model_calls == []
    assert turn["id"] == queue[0]["turn_id"]


@pytest.mark.asyncio
async def test_extraction_failure_stays_pending_and_is_retried_before_new_work(
    off_course_turn, configured, monkeypatch
):
    import json

    from deeptutor.learning import fill_blank_jev, off_course
    from tests.learning.test_judgement_turns import rows

    store, _, send, _, _ = off_course_turn
    script, _ = configured
    script({"conditions": CONDITIONS}, PASS, {"conditions": CONDITIONS}, PASS)
    attempts = []

    async def extract(config, **kwargs):
        attempts.append(kwargs["prompt"])
        if len(attempts) == 1:
            raise TimeoutError("synthetic extraction deadline")
        return json.dumps(
            {"point_name": "矩阵行列式", "scope": f"解释二阶行列式的意义 {len(attempts)}"}
        )

    async def no_match(_client, body):
        return {"answers": {"point": {"choice": "none"}}}

    monkeypatch.setattr(off_course, "complete_with_config", extract)
    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: object())
    monkeypatch.setattr(fill_blank_jev, "call", no_match)
    first = await send("第一轮课外问题")
    await send.drain_scheduled_jobs()
    assert rows(store, "mastery_off_course_queue")[0]["status"] == "pending"

    second = await send("第二轮课外问题")
    await send.drain_scheduled_jobs()
    queue = rows(store, "mastery_off_course_queue")
    assert [row["status"] for row in queue] == ["done", "done"]
    assert [row["turn_id"] for row in queue] == [first["id"], second["id"]]
    assert len(rows(store, "point_learning_records")) == 2
    assert len(attempts) == 3


@pytest.mark.asyncio
async def test_jev_failure_creates_a_separate_temporary_point(
    off_course_turn, configured, monkeypatch
):
    import json

    from deeptutor.learning import fill_blank_jev, off_course
    from tests.learning.test_judgement_turns import rows

    store, _, send, _, _ = off_course_turn
    script, _ = configured
    script({"conditions": CONDITIONS}, PASS, {"conditions": CONDITIONS}, PASS)

    async def extract(config, **kwargs):
        return json.dumps({"point_name": "矩阵行列式", "scope": "二阶行列式的意义"})

    async def unavailable(_client, _body):
        raise TimeoutError("synthetic JEV deadline")

    monkeypatch.setattr(off_course, "complete_with_config", extract)
    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: object())
    monkeypatch.setattr(fill_blank_jev, "call", unavailable)
    await send("第一轮课外问题")
    await send.drain_scheduled_jobs()
    await send("另一轮相似课外问题")
    await send.drain_scheduled_jobs()

    queue = rows(store, "mastery_off_course_queue")
    records = rows(store, "point_learning_records")
    assert [row["status"] for row in queue] == ["done", "done"]
    assert len(records) == 2
    assert records[0]["kp_id"] != records[1]["kp_id"]


@pytest.mark.asyncio
async def test_different_matches_in_two_candidate_batches_create_a_new_point(
    off_course_turn, configured, monkeypatch
):
    from deeptutor.learning import fill_blank_jev, off_course

    store, _, send, _, _ = off_course_turn
    script, _ = configured
    script({"conditions": CONDITIONS}, PASS)
    await send("先准备一轮课外提问")
    hidden_id = rows(store, "mastery_off_course_paths")[0]["path_id"]
    with store._database.transaction() as conn:
        repository = PathRepository(conn)
        hidden = repository.load(hidden_id, project=False)
        hidden.modules = [
            LearningModule(
                id="candidates",
                name="编的课外候选",
                order=0,
                knowledge_points=[
                    KnowledgePoint(
                        id=f"batch-candidate-{index}",
                        name=f"知识点{index}",
                        type="concept",
                        module_id="candidates",
                        learning_objective="范围",
                    )
                    for index in range(25)
                ],
            )
        ]
        repository.save(hidden, expected_revision=hidden.version, now=10)
    jev_bodies = []

    async def extract(config, **kwargs):
        return json.dumps({"point_name": "矩阵行列式", "scope": "二阶行列式的意义"})

    async def choose(_client, body):
        jev_bodies.append(body)
        return {"answers": {"point": {"choice": "p1"}}}

    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: object())
    monkeypatch.setattr(fill_blank_jev, "call", choose)
    monkeypatch.setattr(off_course, "complete_with_config", extract)
    await send.drain_scheduled_jobs()
    queue = rows(store, "mastery_off_course_queue")
    assert queue[0]["status"] == "done"
    assert queue[0]["kp_id"] not in {f"batch-candidate-{index}" for index in range(25)}
    with store._database.connect() as conn:
        hidden = PathRepository(conn).load(hidden_id, project=False)
    points = [point for module in hidden.modules for point in module.knowledge_points]
    assert len(points) == 26
    assert points[-1].id == queue[0]["kp_id"]
    assert points[-1].name == "矩阵行列式"
    records = rows(store, "point_learning_records")
    assert [(row["kp_id"], row["path_id"]) for row in records] == [
        (queue[0]["kp_id"], hidden_id)
    ]
    assert len(jev_bodies) == 2
    assert len(jev_bodies[0]["questions"]["point"]["criteria"]) == 25
    assert len(jev_bodies[1]["questions"]["point"]["criteria"]) == 2


def assert_pending_without_evidence(store):
    queue = rows(store, "mastery_off_course_queue")
    assert [(item["status"], item["kp_id"]) for item in queue] == [("pending", None)]
    assert rows(store, "point_learning_records") == []
    assert rows(store, "mastery_judgement_queue") == []
    with store._database.connect() as conn:
        hidden = PathRepository(conn).load(queue[0]["path_id"], project=False)
    assert hidden.modules == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        pytest.param("not json", id="unparseable"),
        pytest.param([], id="not-an-object"),
        pytest.param({"point_name": "计数"}, id="missing-scope"),
        pytest.param({"point_name": "计数", "scope": 3}, id="non-text-scope"),
        pytest.param({"point_name": "计数", "scope": "", "extra": ""}, id="extra-field"),
        pytest.param({"point_name": "计数", "scope": ""}, id="name-only"),
        pytest.param({"point_name": "", "scope": "逐项计数"}, id="scope-only"),
    ],
)
async def test_invalid_or_partial_extraction_keeps_work_without_creating_a_point(
    off_course_turn, monkeypatch, response
):
    from deeptutor.learning import off_course

    store, _, send, _, _ = off_course_turn

    async def extract(config, **kwargs):
        return response if isinstance(response, str) else json.dumps(response)

    monkeypatch.setattr(off_course, "complete_with_config", extract)
    await send()
    await send.drain_scheduled_jobs()
    assert_pending_without_evidence(store)


@pytest.mark.asyncio
@pytest.mark.parametrize("empty_extraction", [False, True])
async def test_switch_disabled_during_extraction_keeps_work_without_writing(
    off_course_turn, monkeypatch, empty_extraction
):
    from deeptutor.learning import off_course

    store, _, send, _, _ = off_course_turn

    async def extract(config, **kwargs):
        get_runtime_settings_service().save_system({"student_model_enabled": False})
        return json.dumps(
            {"point_name": "", "scope": ""}
            if empty_extraction
            else {"point_name": "计数", "scope": "逐项计数"}
        )

    monkeypatch.setattr(off_course, "complete_with_config", extract)
    await send()
    await send.drain_scheduled_jobs()
    assert_pending_without_evidence(store)
    assert store._application.off_course_candidates(
        rows(store, "mastery_off_course_paths")[0]["path_id"]
    ) == []


@pytest.mark.asyncio
async def test_recognition_disabled_before_drain_preserves_pending_work(off_course_turn):
    from deeptutor.learning.off_course import OffCourseRecognition

    store, _, send, _, _ = off_course_turn
    await send()
    hidden_id = rows(store, "mastery_off_course_paths")[0]["path_id"]
    get_runtime_settings_service().save_system({"student_model_enabled": False})
    await OffCourseRecognition(store._application).drain(hidden_id)
    assert_pending_without_evidence(store)


@pytest.mark.asyncio
async def test_missing_original_conversation_keeps_recognition_pending(off_course_turn):
    store, _, send, _, _ = off_course_turn
    await send()
    assert await send.chat.delete_session(send.session["id"])
    await send.drain_scheduled_jobs()
    assert_pending_without_evidence(store)


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["user", "assistant"])
async def test_empty_original_message_keeps_work_without_creating_a_point(
    off_course_turn, role
):
    store, _, send, _, _ = off_course_turn
    await send()
    with send.chat._connect() as conn:
        conn.execute(
            "UPDATE messages SET content='' WHERE session_id=? AND role=?",
            (send.session["id"], role),
        )
        conn.commit()
    await send.drain_scheduled_jobs()
    assert_pending_without_evidence(store)


@pytest.mark.asyncio
async def test_missing_source_course_keeps_recognition_pending(off_course_turn):
    store, course, send, _, _ = off_course_turn
    await send()
    with store._database.transaction() as conn:
        conn.execute("DELETE FROM tm_courses WHERE course_id=?", (course.course_id,))
    await send.drain_scheduled_jobs()
    assert_pending_without_evidence(store)


@pytest.mark.asyncio
async def test_switch_disabled_on_first_item_preserves_the_rest_of_the_queue(
    off_course_turn, monkeypatch
):
    from deeptutor.learning import off_course

    store, _, send, _, _ = off_course_turn
    await send("第一条课外提问")
    await send("第二条课外提问")

    async def extract(config, **kwargs):
        get_runtime_settings_service().save_system({"student_model_enabled": False})
        return json.dumps({"point_name": "计数", "scope": "逐项计数"})

    monkeypatch.setattr(off_course, "complete_with_config", extract)
    await send.drain_scheduled_jobs()
    queue = rows(store, "mastery_off_course_queue")
    assert [(item["status"], item["kp_id"]) for item in queue] == [
        ("pending", None), ("pending", None)
    ]
    assert rows(store, "point_learning_records") == []
    assert rows(store, "mastery_judgement_queue") == []


@pytest.mark.asyncio
async def test_ordinary_or_unknown_paths_do_not_expose_off_course_candidates_or_records(
    off_course_turn,
):
    store, course, send, _, _ = off_course_turn
    await send()
    hidden_id = rows(store, "mastery_off_course_paths")[0]["path_id"]
    for path_id in (course.path_id, "unknown-path", hidden_id):
        assert store._application.off_course_candidates(path_id) == []
        assert store._application.read_off_course_point_records(path_id, "unknown-point") == []
    assert_pending_without_evidence(store)


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", ["p999", None])
async def test_invalid_match_or_unavailable_jev_creates_a_separate_point(
    off_course_turn, configured, monkeypatch, choice
):
    from deeptutor.learning import fill_blank_jev, off_course

    store, _, send, _, _ = off_course_turn
    script, _ = configured
    script({"conditions": CONDITIONS}, PASS, {"conditions": CONDITIONS}, PASS)

    async def extract(config, **kwargs):
        return json.dumps({"point_name": "矩阵行列式", "scope": "二阶行列式的意义"})

    async def choose(_client, _body):
        return {"answers": {"point": {"choice": choice}}}

    monkeypatch.setattr(off_course, "complete_with_config", extract)
    monkeypatch.setattr(
        fill_blank_jev, "default_client", lambda: None if choice is None else object()
    )
    monkeypatch.setattr(fill_blank_jev, "call", choose)
    first = await send("第一轮课外问题")
    await send.drain_scheduled_jobs()
    second = await send("另一轮课外问题")
    await send.drain_scheduled_jobs()
    queue = rows(store, "mastery_off_course_queue")
    assert [item["status"] for item in queue] == ["done", "done"]
    assert queue[0]["kp_id"] != queue[1]["kp_id"]
    records = rows(store, "point_learning_records")
    assert {(row["turn_id"], row["kp_id"]) for row in records} == {
        (first["id"], queue[0]["kp_id"]),
        (second["id"], queue[1]["kp_id"]),
    }


@pytest.mark.asyncio
async def test_hidden_learning_history_only_returns_the_requested_points_sources(
    off_course_turn, configured, monkeypatch
):
    from deeptutor.learning import fill_blank_jev, off_course
    from deeptutor.learning.mastery_judgement import MasteryJudge

    store, course, send, _, _ = off_course_turn
    script, _ = configured
    script({"conditions": CONDITIONS}, PASS, {"conditions": CONDITIONS}, PASS)

    async def extract(config, **kwargs):
        return json.dumps({"point_name": "计数", "scope": "逐项计数"})

    async def choose(_client, _body):
        return {"answers": {"point": {"choice": "none"}}}

    monkeypatch.setattr(off_course, "complete_with_config", extract)
    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: object())
    monkeypatch.setattr(fill_blank_jev, "call", choose)
    first = await send("第一组编的计数问题")
    await send.drain_scheduled_jobs()
    second = await send("另一组编的计数问题")
    await send.drain_scheduled_jobs()
    queue = rows(store, "mastery_off_course_queue")
    assert queue[0]["kp_id"] != queue[1]["kp_id"]
    history = MasteryJudge(LearningService(store))._learning_records(
        queue[0]["path_id"], queue[0]["kp_id"]
    )
    assert len(history) == 1
    assert history[0]["turn_id"] == first["id"]
    assert history[0]["turn_id"] != second["id"]
    assert history[0]["course_id"] == course.course_id
    assert history[0]["path_id"] == queue[0]["path_id"]
    assert history[0]["kp_id"] == queue[0]["kp_id"]
    assert history[0]["learner_said"] == "第一组编的计数问题"
    assert history[0]["taught"] == "这里逐个比较两种课外的计数方法。"


@pytest.mark.asyncio
async def test_source_deleted_during_extraction_does_not_recreate_its_evidence(
    off_course_turn, monkeypatch
):
    from deeptutor.learning import off_course

    store, _, send, _, _ = off_course_turn
    turn = await send()

    async def extract(config, **kwargs):
        store._application.delete_turns(
            session_id=send.session["id"], turn_ids=[turn["id"]]
        )
        return json.dumps({"point_name": "计数", "scope": "逐项计数"})

    monkeypatch.setattr(off_course, "complete_with_config", extract)
    await send.drain_scheduled_jobs()
    assert rows(store, "mastery_off_course_queue") == []
    assert rows(store, "point_learning_records") == []
    assert rows(store, "mastery_judgement_queue") == []
    hidden_id = rows(store, "mastery_off_course_paths")[0]["path_id"]
    with store._database.connect() as conn:
        hidden = PathRepository(conn).load(hidden_id, project=False)
    assert hidden.modules == []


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
