"""Summary batches from real learning intake, persistence and deletion entries."""

import asyncio
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from functools import partial
from itertools import count
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from uuid import UUID

import pytest

from deeptutor.learning.condition_jobs import ConditionJobs
from deeptutor.learning.course_store import BindingDraft, CourseStore
from deeptutor.learning.learning_ingest import IngestRequest
from deeptutor.learning.models import KnowledgePoint, LearningModule
from deeptutor.learning.session_cleanup import AcademicSessionCleanup
from deeptutor.learning.storage import LearningStore
from deeptutor.learning.trait_store import (
    CounterexampleInput,
    TraitInput,
    TraitPendingTurns,
    TraitStore,
    TraitSummaryBatch,
)
from deeptutor.learning.trait_summary import TraitSummarizer
from deeptutor.learning.trait_summary_jobs import TraitSummaryJobs
from deeptutor.learning.turn_operations import AcademicTurnService
from deeptutor.multi_user.paths import get_account_path_service
from deeptutor.services.model_selection.tasks import TaskKind
from deeptutor.services.session.events import SessionEvent
from deeptutor.services.session.ports import adapt_session_store
from deeptutor.services.session.sqlite_reader import SQLiteSessionReader
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_changes import (
    TranscriptMutation,
    TurnChangeLifecycle,
    voided_event,
)


@pytest.fixture
def summary_turns(explicit_account, tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "true")
    clock = SimpleNamespace(value=100.0)
    identifiers = count(1)
    for module in ("application", "path_repository"):
        monkeypatch.setattr(
            f"deeptutor.learning.{module}.time", SimpleNamespace(time=lambda: clock.value)
        )
        monkeypatch.setattr(
            f"deeptutor.learning.{module}.uuid",
            SimpleNamespace(uuid4=lambda: UUID(int=next(identifiers) << 64)),
        )
    store = LearningStore(tmp_path / "learning")
    monkeypatch.setattr(
        "deeptutor.services.session.sqlite_store.time", SimpleNamespace(time=lambda: clock.value)
    )
    for module in ("deletion_outbox", "turn_changes"):
        monkeypatch.setattr(
            f"deeptutor.services.session.{module}.datetime",
            SimpleNamespace(now=lambda _tz: datetime(2026, 1, 1, tzinfo=timezone.utc)),
        )
        monkeypatch.setattr(
            f"deeptutor.services.session.{module}.uuid",
            SimpleNamespace(uuid4=lambda: UUID(int=next(identifiers))),
        )
    sessions = SQLiteSessionStore(
        get_account_path_service().get_chat_history_db(), session_scope=store.scope
    )
    sessions.deletions._clock = lambda: clock.value
    sessions.turn_voids._clock = lambda: clock.value
    sessions.deletions.registry.subscribe(
        SessionEvent.deleted,
        AcademicSessionCleanup(store.scope, lambda: store),
        subscriber_id="academic",
    )
    sessions.deletions.set_consumer_enabled(subscriber_id="academic", enabled=True)
    hooks = AcademicTurnService(
        store.scope, sessions.deletions.registry, lambda: store._application
    )
    sessions.turn_change_lifecycle = TurnChangeLifecycle(sessions, lambda: hooks, store.scope)
    courses = CourseStore(store)
    course, _, _ = courses.create_course(
        canonical_name="编的集合计数", discipline="math", user_id=explicit_account.id
    )
    progress = store.load(course.path_id)
    progress.modules = [
        LearningModule(
            id="chapter",
            name="编的集合",
            order=0,
            knowledge_points=[
                KnowledgePoint(id="count", name="集合计数", type="concept", module_id="chapter"),
                KnowledgePoint(id="compare", name="比较集合", type="concept", module_id="chapter"),
            ],
        )
    ]
    store.save(progress)
    scheduled = []
    monkeypatch.setattr(
        ConditionJobs.shared(),
        "submit",
        lambda root, key, work, **kwargs: scheduled.append((root, key, work, kwargs)),
    )
    batches = []
    outcomes = []

    async def summarize(batch):
        batches.append(batch)
        outcome = outcomes.pop(0) if outcomes else True
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(
        "deeptutor.learning.trait_summary_jobs.TraitSummaryJobs",
        partial(TraitSummaryJobs, summarize=summarize),
    )
    requests = []
    messages = {}

    def send(session_id="session-a", *, off_course=False, occurred_at=None):
        number = len(requests) + 1
        clock.value = 100.0 + number
        turn_id = f"turn-{number}"
        if sessions._get_session_sync(session_id) is None:
            sessions._create_session_sync(session_id=session_id)
        sessions._begin_turn_sync(session_id, turn_id=turn_id)
        messages[turn_id] = sessions._add_message_sync(
            session_id, "user", "编的计数问题", metadata={"turn_id": turn_id}
        )
        sessions._add_message_sync(
            session_id, "assistant", "逐个比较编的集合", metadata={"turn_id": turn_id}
        )
        sessions._transition_turn_sync(turn_id, "completed")
        courses.commit_turn(
            session_id=session_id,
            turn_id=turn_id,
            mode="study",
            draft=BindingDraft(
                state="bound", source="user_pick", course_id=course.course_id, confirmed=True
            ),
            proposal=None,
            jev=None,
        )
        event = {
            "schema": "tm.learning_event.v6",
            "session_id": session_id,
            "turn_id": turn_id,
            "course_id": course.course_id,
            "seq": 0,
            "event_type": "turn_focus",
            "kp_id": None if off_course else "count",
            "payload": {
                "navigation": "none" if off_course else "continue",
                "points": []
                if off_course
                else [
                    {
                        "kp_id": kp_id,
                        "relation": "teach",
                        "coverage": "partial",
                        "learner_said": "编的计数问题",
                        "taught": "逐个比较编的集合",
                    }
                    for kp_id in ("count", "compare")
                ],
            },
        }
        request = IngestRequest(
            session_id=session_id,
            turn_id=turn_id,
            course_id=course.course_id,
            user_id=store.scope.user_id,
            workspace_id=store.scope.workspace_id,
            learner_message="编的计数问题",
            events=[event],
            occurred_at=clock.value if occurred_at is None else occurred_at,
            candidate_kp_ids=frozenset({"count", "compare"}),
        )
        requests.append(request)
        result = store._application._ingest_once(request)
        assert result.status == "ok", result
        courses.finish_turn(turn_id, message_id=messages[turn_id])
        return turn_id

    async def drain():
        while scheduled:
            _, key, work, kwargs = scheduled.pop(0)
            if key.startswith("trait:"):
                assert key == f"trait:{store.scope.user_id}"
                assert not kwargs.get("coalesce", False)
                await work()

    def rows():
        with store._database.connect() as conn:
            return [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM learning_trait_pending_turns ORDER BY turn_at,id"
                )
            ]

    return SimpleNamespace(
        store=store,
        send=send,
        drain=drain,
        rows=rows,
        batches=batches,
        outcomes=outcomes,
        scheduled=scheduled,
        requests=requests,
        sessions=sessions,
        messages=messages,
    )


@pytest.mark.asyncio
async def test_tenth_teaching_turn_summarizes_all_ten_and_marks_done(summary_turns):
    world = summary_turns
    for _ in range(9):
        world.send()
        await world.drain()
    assert world.batches == []
    assert [(row["status"], row["failures"]) for row in world.rows()] == [("pending", 0)] * 9
    world.send()
    await world.drain()
    assert len(world.batches) == 1
    batch = world.batches[0]
    assert batch.session_id == "session-a"
    assert [row["turn_id"] for row in batch.turns] == [f"turn-{n}" for n in range(1, 11)]
    assert [row["turn_at"] for row in batch.turns] == list(range(101, 111))
    assert [(row["status"], row["failures"]) for row in world.rows()] == [("done", 0)] * 10
    world.send()
    await world.drain()
    assert len(world.batches) == 1
    assert world.rows()[-1]["status"] == "pending"


@pytest.mark.asyncio
async def test_new_conversation_flushes_three_old_turns_and_keeps_new_turn(summary_turns):
    world = summary_turns
    for _ in range(3):
        world.send()
        await world.drain()
    world.send("session-b")
    await world.drain()
    assert [(batch.session_id, [t["turn_id"] for t in batch.turns]) for batch in world.batches] == [
        ("session-a", ["turn-1", "turn-2", "turn-3"]),
    ]
    assert [row["status"] for row in world.rows()] == ["done", "done", "done", "pending"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [False, ValueError("synthetic summary rejection")])
async def test_failed_batch_stays_pending_and_retries_on_next_turn(summary_turns, failure):
    world = summary_turns
    world.outcomes.extend([failure, True])
    world.send()
    await world.drain()
    world.send("session-b")
    await world.drain()
    assert [(r["status"], r["failures"]) for r in world.rows()] == [
        ("pending", 1),
        ("pending", 0),
    ]
    assert [batch.session_id for batch in world.batches] == ["session-a"]
    world.send("session-b")
    await world.drain()
    assert [t["turn_id"] for t in world.batches[-1].turns] == ["turn-1"]
    assert [(r["status"], r["failures"]) for r in world.rows()] == [
        ("done", 1),
        ("pending", 0),
        ("pending", 0),
    ]


@pytest.mark.asyncio
async def test_disabled_switch_records_no_pending_and_schedules_nothing(summary_turns, monkeypatch):
    world = summary_turns
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "false")
    world.send()
    world.send(off_course=True)
    assert world.rows() == []
    assert world.scheduled == []
    await world.drain()
    assert world.batches == []


@pytest.mark.asyncio
async def test_replay_keeps_one_pending_row_and_does_not_reschedule_summary(summary_turns):
    world = summary_turns
    world.send()
    await world.drain()
    before = world.rows()
    assert len(before) == 1
    assert world.store._application._ingest_once(world.requests[0]).status == "ok"
    assert world.rows() == before
    assert all(not key.startswith("trait:") for _, key, _, _ in world.scheduled)


@pytest.mark.asyncio
async def test_off_course_turn_is_pending_at_intake_before_recognition(summary_turns):
    world = summary_turns
    world.send(off_course=True)
    assert [(r["turn_id"], r["status"]) for r in world.rows()] == [("turn-1", "pending")]
    with world.store._database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM point_learning_records").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM mastery_off_course_queue").fetchone()[0] == 1
    await world.drain()
    assert world.batches == []


@pytest.mark.asyncio
@pytest.mark.parametrize("whole_session", [True, False])
async def test_deletion_cleans_pending_even_when_switch_is_off(
    summary_turns, monkeypatch, whole_session
):
    world = summary_turns
    world.send()
    world.send()
    world.send("session-b")
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "false")
    if whole_session:
        await world.sessions.delete_session("session-a")
        assert world.sessions._get_session_sync("session-a") is None
        assert [row["turn_id"] for row in world.rows()] == ["turn-3"]
    else:
        await world.sessions.delete_turn_by_message("session-a", world.messages["turn-1"])
        assert world.sessions._get_turn_sync("turn-1") is None
        assert [row["turn_id"] for row in world.rows()] == ["turn-2", "turn-3"]
    await world.drain()
    assert world.batches == []


@pytest.mark.asyncio
async def test_batch_selection_flushes_each_other_session_before_current_threshold(
    summary_turns, monkeypatch
):
    world = summary_turns
    monkeypatch.setattr("deeptutor.learning.trait_summary_jobs.TRAIT_SUMMARY_TURNS", 2)
    world.send("session-a")
    world.send("session-b")
    world.send("session-c")
    world.send("session-c")
    await TraitSummaryJobs(world.store._database).drain("foreign-student", "session-c")
    assert [r["status"] for r in world.rows()] == ["pending"] * 4
    # Use the scheduled C entry directly so older tasks do not change the selected session.
    await world.scheduled[-1][2]()
    assert [b.session_id for b in world.batches] == ["session-a", "session-b"]
    assert [r["status"] for r in world.rows()] == ["done", "done", "pending", "pending"]
    await world.scheduled[-1][2]()
    assert world.batches[-1].session_id == "session-c"
    assert [r["status"] for r in world.rows()] == ["done"] * 4


def test_nonpositive_threshold_is_rejected(summary_turns):
    world = summary_turns
    with pytest.raises(ValueError, match="threshold must be positive"):
        TraitPendingTurns(world.store._database, user_id=world.store.scope.user_id).batches(
            "session-a", threshold=0
        )


@pytest.mark.asyncio
async def test_batch_uses_source_time_not_arrival_order(summary_turns, monkeypatch):
    world = summary_turns
    monkeypatch.setattr("deeptutor.learning.trait_summary_jobs.TRAIT_SUMMARY_TURNS", 3)
    world.send(occurred_at=300)
    world.send(occurred_at=100)
    world.send(occurred_at=200)
    await world.drain()
    assert [t["turn_id"] for t in world.batches[0].turns] == ["turn-2", "turn-3", "turn-1"]
    assert [r["status"] for r in world.rows()] == ["done"] * 3


@pytest.mark.asyncio
async def test_switch_disabled_before_drain_preserves_existing_pending(summary_turns, monkeypatch):
    world = summary_turns
    world.send()
    world.send("session-b")
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "false")
    await world.drain()
    assert world.batches == []
    assert [(r["status"], r["failures"]) for r in world.rows()] == [("pending", 0)] * 2


@pytest.mark.asyncio
async def test_switch_disabled_during_summary_does_not_mark_the_batch(summary_turns, monkeypatch):
    world = summary_turns
    world.send()
    world.send("session-b")

    async def disable(_batch):
        monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "false")
        return True

    await TraitSummaryJobs(world.store._database, summarize=disable).drain(
        world.store.scope.user_id, "session-c"
    )
    assert [(r["status"], r["failures"]) for r in world.rows()] == [("pending", 0)] * 2


def test_scheduler_failure_does_not_undo_pending_or_teaching(summary_turns, monkeypatch, caplog):
    world = summary_turns

    def unavailable(_root, _key, _work):
        raise RuntimeError("synthetic executor unavailable")

    monkeypatch.setattr(ConditionJobs.shared(), "submit", unavailable)
    world.send()
    assert [(r["status"], r["failures"]) for r in world.rows()] == [("pending", 0)]
    with world.store._database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM point_learning_records").fetchone()[0] == 2
    assert "Could not schedule learning trait summary" in caplog.text


@pytest.mark.parametrize("off_course", [True, False])
def test_pending_insert_and_teaching_intake_roll_back_together(summary_turns, off_course):
    world = summary_turns
    with world.store._database.transaction() as conn:
        conn.execute(
            """CREATE TRIGGER reject_summary BEFORE INSERT ON learning_trait_pending_turns
               BEGIN SELECT RAISE(ABORT,'synthetic pending write failure'); END"""
        )
    with pytest.raises(sqlite3.IntegrityError, match="synthetic pending write failure"):
        world.send(off_course=off_course)
    assert world.rows() == []
    assert world.scheduled == []
    with world.store._database.connect() as conn:
        for table in (
            "point_learning_records",
            "mastery_judgement_queue",
            "mastery_off_course_queue",
            "tm_events",
        ):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    with world.store._database.transaction() as conn:
        conn.execute("DROP TRIGGER reject_summary")
    assert world.store._application._ingest_once(world.requests[0]).status == "ok"
    assert len(world.rows()) == 1


@pytest.fixture
def summary_model(summary_turns, monkeypatch):
    """Keep the real turn/summary pipeline and replace only the model boundary."""
    import deeptutor.learning.trait_summary as module

    world = summary_turns
    reader = adapt_session_store(world.sessions).reader
    monkeypatch.setattr("deeptutor.learning.earlier_turns.session_reader", lambda: reader)
    monkeypatch.setattr("deeptutor.learning.trait_summary_jobs.TraitSummaryJobs", TraitSummaryJobs)
    identifiers = count(1000)
    monkeypatch.setattr("deeptutor.learning.trait_store.uuid4", lambda: UUID(int=next(identifiers)))
    world.traits = TraitStore(world.store._database, scope=world.store.scope)
    world.script = []
    world.calls = []
    world.closed = []
    world.config = SimpleNamespace(
        model="synthetic-summary",
        binding="openai",
        reasoning_effort="low",
        temperature=0.1,
        max_tokens=1234,
    )

    @contextmanager
    def scope(kind):
        assert kind == TaskKind.LEARNING_TRAIT_SUMMARY
        yield world.config

    class Response:
        def __init__(self, value):
            self.value = value

        def __aiter__(self):
            async def chunks():
                if isinstance(self.value, Exception):
                    raise self.value
                tool_calls = None
                content = self.value
                if isinstance(self.value, list):
                    content = None
                    tool_calls = [
                        SimpleNamespace(
                            index=index,
                            id=f"call-{index}",
                            function=SimpleNamespace(
                                name="read_earlier_turn",
                                arguments=json.dumps({"session_id": sid, "turn_id": tid}),
                            ),
                        )
                        for index, (sid, tid) in enumerate(self.value)
                    ]
                yield SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            finish_reason="stop",
                            delta=SimpleNamespace(content=content, tool_calls=tool_calls),
                        )
                    ]
                )

            return chunks()

        async def close(self):
            world.closed.append(True)

    class Completions:
        async def create(self, **kwargs):
            world.calls.append(deepcopy(kwargs))
            assert world.script, "Unexpected model request"
            answer = world.script.pop(0)
            if callable(answer):
                answer = await answer()
            return Response(answer)

    monkeypatch.setattr(module, "task_llm_scope", scope)
    monkeypatch.setattr(
        module,
        "build_openai_client",
        lambda config: SimpleNamespace(chat=SimpleNamespace(completions=Completions())),
    )
    return world


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["new", "support", "counterexample"])
@pytest.mark.parametrize("deleted_source", ["first", "second", "session"])
async def test_paused_summary_cannot_restore_deleted_multi_turn_sources(
    summary_model, action, deleted_source
):
    world = summary_model
    await ten_turn_summary(
        world, summary_answer() if action == "new" else summary_answer(summary_trait())
    )
    before = stored_traits(world)
    for _ in range(2):
        world.send("session-b")
        await world.drain()
    evidence = [
        summary_evidence("session-b", "turn-11"),
        summary_evidence("session-b", "turn-11", turn_ids=["turn-11", "turn-12"]),
    ]
    if action == "new":
        answer = summary_answer(summary_trait(*evidence))
    else:
        item = dict(trait_id=before[0]["id"], evidence=evidence)
        answer = (
            summary_answer(supporting_evidence=[item])
            if action == "support"
            else summary_answer(counterexamples=[item])
        )
    entered, release = asyncio.Event(), asyncio.Event()

    async def paused():
        entered.set()
        await release.wait()
        return answer

    world.script.append(paused)
    world.send("session-c")
    draining = asyncio.create_task(world.drain())
    try:
        async with asyncio.timeout(10):
            await entered.wait()
        if deleted_source == "session":
            await world.sessions.delete_session("session-b")
            assert world.sessions._get_session_sync("session-b") is None
        else:
            turn_id = "turn-11" if deleted_source == "first" else "turn-12"
            result = await world.sessions.delete_turn_by_message(
                "session-b", world.messages[turn_id]
            )
            assert result["deleted"]
    finally:
        release.set()
        async with asyncio.timeout(10):
            await draining
    assert stored_traits(world) == before
    with world.store._database.connect() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM learning_trait_evidence WHERE session_id='session-b'"
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM learning_trait_evidence_turns "
                "WHERE turn_id IN ('turn-11','turn-12')"
            ).fetchone()[0]
            == 0
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["new", "support", "counterexample", "alternative"])
@pytest.mark.parametrize("deleted_source", ["batch_session", "batch_turn", "opened_turn"])
async def test_all_summary_actions_fence_the_batch_and_opened_sources(
    summary_model, action, deleted_source
):
    world = summary_model
    await ten_turn_summary(world, summary_answer(summary_trait()))
    before = stored_traits(world)
    trait_id = before[0]["id"]
    for _ in range(2):
        world.send("session-b")
        await world.drain()
    item = dict(trait_id=trait_id, evidence=[summary_evidence()])
    if action == "new":
        answer = summary_answer(summary_trait())
    elif action == "support":
        answer = summary_answer(supporting_evidence=[item])
    elif action == "counterexample":
        answer = summary_answer(counterexamples=[item])
    else:
        answer = summary_answer(
            confirmed_alternatives=[dict(trait_id=trait_id, alternative_index=0)]
        )
    entered, release = asyncio.Event(), asyncio.Event()

    async def paused():
        entered.set()
        await release.wait()
        return answer

    world.script.extend([[("session-a", "turn-1"), ("session-a", "turn-2")], paused])
    world.send("session-c")
    draining = asyncio.create_task(world.drain())
    try:
        async with asyncio.timeout(10):
            await entered.wait()
        replies = [row["content"] for row in world.calls[-1]["messages"] if row["role"] == "tool"]
        assert "<turn_id>turn-2</turn_id>" in replies[1]
        if deleted_source == "batch_session":
            await world.sessions.delete_session("session-b")
            assert world.sessions._get_session_sync("session-b") is None
        else:
            session_id, turn_id = (
                ("session-b", "turn-12")
                if deleted_source == "batch_turn"
                else ("session-a", "turn-2")
            )
            result = await world.sessions.delete_turn_by_message(
                session_id, world.messages[turn_id]
            )
            assert result["deleted"]
        assert stored_traits(world) == before
    finally:
        release.set()
        async with asyncio.timeout(10):
            await draining
    assert stored_traits(world) == before
    assert world.traits.summary_context(record_limit=80)["removals"] == []


def summary_answer(
    *traits, counterexamples=(), confirmed_alternatives=(), supporting_evidence=None
):
    return json.dumps(
        dict(
            new_traits=list(traits),
            counterexamples=list(counterexamples),
            confirmed_alternatives=list(confirmed_alternatives),
        )
        | ({} if supporting_evidence is None else {"supporting_evidence": supporting_evidence}),
        ensure_ascii=False,
    )


def summary_evidence(session="session-a", turn="turn-1", role="support_stuck", **changes):
    return (
        dict(
            role=role,
            session_id=session,
            turn_ids=[turn],
            hint_level="none",
            paths_offered=0,
            same_problem=False,
            learner_quote="编的计数问题",
            quote_turn_id=turn,
            note="学生在集合计数时卡住，换成逐个比较后自行列出了元素。",
        )
        | changes
    )


def summary_trait(*evidence, **changes):
    return (
        dict(
            kind="worked_cases",
            statement="在集合计数无从入手时先列一个小集合。",
            situation="学生说不知道怎样开始计算集合大小。",
            failure_boundary="只在元素很少的集合见过。",
            approach="并列给出列小集合和直接用公式两条路。",
            tutor_use="提供列小集合作为入口，不强求。",
            alternatives=["可能是暂时不熟悉计数公式。", "可能只需要停下来核对。"],
            next_check="换一种集合，看能否从小集合自行推到一般式。",
            counterexample_searched=True,
            evidence=list(evidence or [summary_evidence()]),
        )
        | changes
    )


def stored_traits(world):
    return world.traits.summary_context(record_limit=80)["traits"]


async def ten_turn_summary(world, answer):
    world.script.append(answer)
    for _ in range(10):
        world.send()
        await world.drain()


@pytest.mark.asyncio
async def test_real_tenth_turn_saves_weak_trait_with_verified_source_and_clean_prompt(
    summary_model,
):
    world = summary_model
    world.sessions._create_session_sync(session_id="session-a")
    assert await world.sessions.update_summary("session-a", "先核对 <小集合>。", 0)
    await ten_turn_summary(world, summary_answer(summary_trait()))
    traits = stored_traits(world)
    assert len(traits) == 1
    assert traits[0]["confidence"] == "weak"
    evidence = traits[0]["evidence"][0]
    assert (evidence["source"], evidence["occurred_at"]) == ("conversation", 101)
    assert evidence["learner_quote"] == "编的计数问题"
    assert [row["status"] for row in world.rows()] == ["done"] * 10
    request = world.calls[0]
    assert request["model"] == "synthetic-summary"
    assert request["max_tokens"] == 1234
    system = request["messages"][0]["content"]
    assert "<!--" not in system
    assert "src:" not in system
    assert '"new_traits": [' in system
    user = request["messages"][1]["content"]
    assert "<knowledge_point>集合计数; 比较集合</knowledge_point>" in user
    assert user.count("<entry>") == 10
    assert "<tutor>逐个比较编的集合</tutor>" in user
    assert "先核对 &lt;小集合&gt;。" in user
    assert len(world.calls) == len(world.closed) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["recycle", "rewrite", "revoke"])
async def test_source_changed_during_model_response_cannot_support_trait(summary_model, change):
    world = summary_model

    async def respond():
        if change == "recycle":
            with world.sessions._connect() as conn:
                conn.execute("UPDATE sessions SET deleted_at=999 WHERE id='session-a'")
        elif change == "rewrite":
            with world.sessions._connect() as conn:
                conn.execute(
                    "UPDATE messages SET content='Changed synthetic question' WHERE id=?",
                    (world.messages["turn-1"],),
                )
        else:
            from deeptutor.learning.teaching_repository import TeachingRepository

            with world.store._db.transaction() as conn:
                TeachingRepository(conn).revoke_points(
                    user_id=world.store.scope.user_id,
                    workspace_id=world.store.scope.workspace_id,
                    session_id="session-a",
                    turn_ids=["turn-1"],
                    now=999,
                )
        return summary_answer(summary_trait())

    await ten_turn_summary(world, respond)
    assert "<student>编的计数问题</student>" in world.calls[0]["messages"][1]["content"]
    assert stored_traits(world) == []
    assert [row["status"] for row in world.rows()] == ["done"] * 10


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["batch", "opened"])
@pytest.mark.parametrize("change", ["recycle", "rewrite"])
async def test_invalid_source_discards_all_actions_including_alternative(
    summary_model, source, change
):
    world = summary_model
    await ten_turn_summary(world, summary_answer(summary_trait()))
    before = stored_traits(world)
    world.send("session-b")
    await world.drain()

    async def respond():
        session, turn = ("session-b", "turn-11") if source == "batch" else ("session-a", "turn-1")
        with world.sessions._connect() as conn:
            if change == "recycle":
                conn.execute("UPDATE sessions SET deleted_at=999 WHERE id=?", (session,))
            else:
                conn.execute(
                    "UPDATE messages SET content='Changed synthetic source' WHERE id=?",
                    (world.messages[turn],),
                )
        return summary_answer(
            summary_trait(summary_evidence("session-b", "turn-11"), statement="A new proposal"),
            confirmed_alternatives=[dict(trait_id=before[0]["id"], alternative_index=0)],
        )

    if source == "opened":
        world.script.append([("session-a", "turn-1")])
    world.script.append(respond)
    world.send("session-c")
    await world.drain()
    assert stored_traits(world) == before
    assert world.traits.summary_context(record_limit=80)["removals"] == []
    assert world.rows()[10]["status"] == "done"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["recycle", "replace_answer", "edited_quote"])
async def test_initial_prompt_omits_stale_trait_quote_and_learner_said_index(summary_model, change):
    world = summary_model
    private = "SYNTHETIC-STALE-SOURCE-QUOTE"
    world.script.append(
        summary_answer(summary_trait(summary_evidence(turn="turn-10", learner_quote=private)))
    )
    for index in range(10):
        world.send()
        if index == 9:
            with world.sessions._connect() as conn:
                conn.execute(
                    "UPDATE messages SET content=? WHERE id=?",
                    (private, world.messages["turn-10"]),
                )
            with world.store._db.transaction() as conn:
                conn.execute(
                    "UPDATE point_learning_records SET taught=?,learner_said=? "
                    "WHERE session_id='session-a' AND turn_id='turn-10'",
                    ("逐个比较编的集合" if change == "edited_quote" else private, private),
                )
        await world.drain()
    assert private in world.calls[0]["messages"][1]["content"]
    assert stored_traits(world)[0]["evidence"][0]["learner_quote"] == private
    if change == "recycle":
        with world.sessions._connect() as conn:
            conn.execute("UPDATE sessions SET deleted_at=999 WHERE id='session-a'")
    elif change == "edited_quote":
        with world.sessions._connect() as conn:
            conn.execute(
                "UPDATE messages SET content='Changed synthetic source' WHERE id=?",
                (world.messages["turn-10"],),
            )
    else:
        answer = (await world.sessions.get_messages("session-a"))[-1]
        await world.sessions.begin_turn("session-a", "tm_mastery", turn_id="replacement")
        event = voided_event(
            world.store.scope,
            "session-a",
            turn_ids=("turn-10",),
            message_ids=(str(answer["id"]),),
            replacement_turn_id="replacement",
        )
        world.sessions.apply_turn_void(
            event,
            TranscriptMutation(
                "replace_answer",
                str(answer["id"]),
                (str(answer["id"]),),
                str(world.messages["turn-10"]),
            ),
        )
        assert world.sessions._get_turn_sync("turn-10")["status"] == "completed"
    world.script.append(summary_answer())
    for _ in range(10):
        world.send("session-b")
        await world.drain()
    prompt = world.calls[-1]["messages"][1]["content"]
    assert private not in prompt
    if change == "edited_quote":
        assert "<turn_id>turn-10</turn_id>" in prompt
    else:
        assert "<turn_id>turn-10</turn_id>" not in prompt
    assert prompt.split("<existing_traits>", 1)[1].split("</existing_traits>", 1)[0].strip() == ""
    # No academic cleanup has run: filtering must happen at the read boundary.
    assert stored_traits(world)[0]["evidence"][0]["learner_quote"] == private


@contextmanager
def unavailable_session_database(sessions, *, missing_file=False):
    """Produce a real, immediate owner I/O failure without replacing its reader."""
    path = Path(sessions.db_path)
    saved = path.with_suffix(".temporarily-offline")
    path.rename(saved)
    if not missing_file:
        path.mkdir()
    try:
        assert path.exists() is not missing_file
        yield
        assert path.exists() is not missing_file
    finally:
        if not missing_file:
            path.rmdir()
        saved.rename(path)


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["initial", "after_model"])
@pytest.mark.parametrize("missing_file", [False, True], ids=["io_error", "missing_file"])
async def test_temporary_batch_source_failure_stays_pending_and_retries(
    summary_model, phase, missing_file
):
    world = summary_model
    for _ in range(9):
        world.send()
        await world.drain()
    world.send()
    outage = unavailable_session_database(world.sessions, missing_file=missing_file)

    async def respond():
        outage.__enter__()
        return summary_answer(summary_trait())

    if phase == "after_model":
        world.script.append(respond)
    else:
        outage.__enter__()
    try:
        await world.drain()
    finally:
        outage.__exit__(None, None, None)
    assert [(row["status"], row["failures"]) for row in world.rows()] == [("pending", 1)] * 10
    assert stored_traits(world) == []
    assert len(world.calls) == (0 if phase == "initial" else 1)
    world.script.append(summary_answer(summary_trait()))
    await TraitSummaryJobs(world.store._db).drain(world.store.scope.user_id, "session-a")
    assert [(row["status"], row["failures"]) for row in world.rows()] == [("done", 1)] * 10
    assert stored_traits(world)[0]["evidence"][0]["turn_ids"] == ["turn-1"]


@pytest.mark.asyncio
async def test_cold_cache_missing_session_file_keeps_batch_pending_without_creating_file(
    summary_model, monkeypatch
):
    from deeptutor.services.session.sqlite_store import _instances

    world = summary_model
    for _ in range(9):
        world.send()
        await world.drain()
    world.send()
    path = Path(world.sessions.db_path)
    for key, store in list(_instances.items()):
        if Path(store.db_path) == path:
            monkeypatch.delitem(_instances, key)
    cached = set(_instances)
    with unavailable_session_database(world.sessions, missing_file=True):
        await world.drain()
        assert not path.exists()
        assert set(_instances) == cached
    assert [(row["status"], row["failures"]) for row in world.rows()] == [("pending", 1)] * 10
    assert stored_traits(world) == []
    assert world.calls == []
    world.script.append(summary_answer(summary_trait()))
    await TraitSummaryJobs(world.store._db).drain(world.store.scope.user_id, "session-a")
    assert [(row["status"], row["failures"]) for row in world.rows()] == [("done", 1)] * 10
    assert stored_traits(world)[0]["evidence"][0]["turn_ids"] == ["turn-1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["initial", "after_model"])
@pytest.mark.parametrize("method", ["get_messages_for_context", "get_messages", "get_turn"])
async def test_session_file_disappears_during_source_read_remains_retryable(
    summary_model, monkeypatch, phase, method
):
    world = summary_model
    for _ in range(9):
        world.send()
        await world.drain()
    world.send()
    original = getattr(SQLiteSessionReader, method)
    outage = unavailable_session_database(world.sessions, missing_file=True)
    state = {"armed": phase == "initial", "entered": False}

    def read(reader, *args, **kwargs):
        if state["armed"] and not state["entered"]:
            state["entered"] = True
            outage.__enter__()
        return original(reader, *args, **kwargs)

    monkeypatch.setattr(SQLiteSessionReader, method, read)

    async def respond():
        state["armed"] = True
        return summary_answer(summary_trait())

    if phase == "after_model":
        world.script.append(respond)
    try:
        await world.drain()
        assert state["entered"]
        assert [(row["status"], row["failures"]) for row in world.rows()] == [("pending", 1)] * 10
        assert stored_traits(world) == []
        assert len(world.calls) == (0 if phase == "initial" else 1)
    finally:
        if state["entered"]:
            outage.__exit__(None, None, None)
    world.script.append(summary_answer(summary_trait()))
    await TraitSummaryJobs(world.store._db).drain(world.store.scope.user_id, "session-a")
    assert [(row["status"], row["failures"]) for row in world.rows()] == [("done", 1)] * 10
    assert stored_traits(world)[0]["evidence"][0]["turn_ids"] == ["turn-1"]


@pytest.mark.asyncio
async def test_two_conversations_support_confirmed_trait_only_after_index_turn_is_opened(
    summary_model,
):
    world = summary_model
    world.send()
    await world.drain()
    world.send("session-b")
    world.script.append(summary_answer())
    await world.drain()
    world.send("session-b")
    await world.drain()
    world.script.extend(
        [
            [("session-a", "turn-1"), ("session-b", "turn-2"), ("not-allowed", "turn-secret")],
            summary_answer(
                summary_trait(
                    summary_evidence(),
                    summary_evidence("session-b", "turn-2", "support_worked"),
                    summary_evidence("not-allowed", "turn-secret"),
                )
            ),
        ]
    )
    world.send("session-c")
    await world.drain()
    trait = stored_traits(world)[0]
    assert trait["confidence"] == "confirmed"
    assert [(row["session_id"], row["turn_ids"]) for row in trait["evidence"]] == [
        ("session-a", ["turn-1"]),
        ("session-b", ["turn-2"]),
    ]
    messages = world.calls[-1]["messages"]
    replies = [row["content"] for row in messages if row["role"] == "tool"]
    assert "<student>编的计数问题</student>" in replies[0]
    assert "<tutor>逐个比较编的集合</tutor>" in replies[0]
    assert "<turn_id>turn-1</turn_id>" in replies[0]
    assert replies[2] == "unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize("quote", ["凭空的原话", "x" * 201, "编的\n计数问题", None])
async def test_bad_quote_is_cleared_without_discarding_seen_evidence(summary_model, quote):
    world = summary_model
    await ten_turn_summary(
        world,
        summary_answer(summary_trait(summary_evidence(learner_quote=quote))),
    )
    evidence = stored_traits(world)[0]["evidence"]
    assert len(evidence) == 1
    assert evidence[0]["learner_quote"] is evidence[0]["quote_turn_id"] is None


@pytest.mark.asyncio
async def test_unseen_evidence_and_unusable_traits_do_not_hide_a_valid_action(summary_model):
    world = summary_model
    await ten_turn_summary(
        world,
        summary_answer(
            None,
            summary_trait(evidence=None),
            summary_trait(evidence=[None]),
            summary_trait(summary_evidence(turn_ids=[])),
            summary_trait(summary_evidence(turn="unseen")),
            summary_trait(tutor_use=" "),
            summary_trait(kind="visual_learner"),
            summary_trait(summary_evidence(quote_turn_id="unseen")),
        ),
    )
    traits = stored_traits(world)
    assert len(traits) == 1
    assert traits[0]["evidence"][0]["quote_turn_id"] is None
    assert [r["status"] for r in world.rows()] == ["done"] * 10


@pytest.mark.asyncio
async def test_indexed_but_unopened_turn_cannot_support_a_trait(summary_model):
    world = summary_model
    world.send()
    await world.drain()
    world.send("session-b")
    world.script.append(summary_answer())
    await world.drain()
    world.script.append(summary_answer(summary_trait()))
    world.send("session-c")
    await world.drain()
    assert stored_traits(world) == []


@pytest.mark.asyncio
async def test_counterexamples_require_two_independent_conversations(summary_model):
    world = summary_model
    await ten_turn_summary(world, summary_answer(summary_trait()))
    trait_id = stored_traits(world)[0]["id"]
    world.send("session-b")
    await world.drain()
    world.script.append(
        summary_answer(
            counterexamples=[
                dict(
                    trait_id=trait_id,
                    evidence=[
                        summary_evidence("session-b", "turn-11"),
                        summary_evidence("session-b", "turn-11"),
                    ],
                ),
            ]
        )
    )
    world.send("session-c")
    await world.drain()
    trait = world.traits.read(trait_id)
    assert trait is not None
    assert trait["confidence"] == "weak"
    assert [row["role"] for row in trait["evidence"]] == [
        "support_stuck",
        "counterexample",
        "counterexample",
    ]
    world.script.append(
        summary_answer(
            counterexamples=[
                dict(trait_id=trait_id, evidence=[summary_evidence("session-c", "turn-12")]),
            ]
        )
    )
    world.send("session-d")
    await world.drain()
    assert world.traits.read(trait_id) is None
    assert world.traits.summary_context(record_limit=80)["removals"] == [
        dict(
            kind="worked_cases",
            statement="在集合计数无从入手时先列一个小集合。",
            situation="学生说不知道怎样开始计算集合大小。",
            reason="counterexamples",
        ),
    ]
    assert "[0] 可能是暂时不熟悉计数公式。" in world.calls[1]["messages"][1]["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize("regenerated", [False, True])
async def test_counterexample_write_counts_only_verified_old_sources(summary_model, regenerated):
    world = summary_model
    await ten_turn_summary(world, summary_answer(summary_trait()))
    trait_id = stored_traits(world)[0]["id"]
    world.send("session-b")
    await world.drain()
    world.script.append(
        summary_answer(
            counterexamples=[
                dict(trait_id=trait_id, evidence=[summary_evidence("session-b", "turn-11")])
            ]
        )
    )
    world.send("session-c")
    await world.drain()
    if regenerated:
        answer = (await world.sessions.get_messages("session-b"))[-1]
        await world.sessions.begin_turn("session-b", "tm_mastery", turn_id="replacement")
        world.sessions.apply_turn_void(
            voided_event(
                world.store.scope,
                "session-b",
                turn_ids=("turn-11",),
                message_ids=(str(answer["id"]),),
                replacement_turn_id="replacement",
            ),
            TranscriptMutation(
                "replace_answer",
                str(answer["id"]),
                (str(answer["id"]),),
                str(world.messages["turn-11"]),
            ),
        )
        assert world.sessions._get_turn_sync("turn-11")["status"] == "completed"
        # The owner mutation has not delivered academic cleanup.
        assert len(world.traits.read(trait_id)["evidence"]) == 2
    world.script.append(
        summary_answer(
            counterexamples=[
                dict(trait_id=trait_id, evidence=[summary_evidence("session-c", "turn-12")])
            ]
        )
    )
    world.send("session-d")
    await world.drain()
    trait = world.traits.read(trait_id)
    removals = world.traits.summary_context(record_limit=80)["removals"]
    if regenerated:
        assert trait is not None
        assert trait["confidence"] == "weak"
        assert len(trait["evidence"]) == 3
        assert removals == []
        prompt = world.calls[-1]["messages"][1]["content"]
        assert "turn-11" not in prompt
    else:
        assert trait is None
        assert [row["reason"] for row in removals] == ["counterexamples"]


@pytest.mark.asyncio
async def test_alternative_removal_does_not_blacklist_regenerated_support(summary_model):
    world = summary_model
    await ten_turn_summary(world, summary_answer(summary_trait()))
    trait_id = stored_traits(world)[0]["id"]
    world.send("session-b")
    await world.drain()
    world.script.append(
        summary_answer(
            supporting_evidence=[
                dict(
                    trait_id=trait_id,
                    evidence=[summary_evidence("session-b", "turn-11", role="support_worked")],
                )
            ]
        )
    )
    world.send("session-c")
    await world.drain()
    assert world.traits.read(trait_id)["confidence"] == "confirmed"
    answer = (await world.sessions.get_messages("session-b"))[-1]
    await world.sessions.begin_turn("session-b", "tm_mastery", turn_id="replacement")
    world.sessions.apply_turn_void(
        voided_event(
            world.store.scope,
            "session-b",
            turn_ids=("turn-11",),
            message_ids=(str(answer["id"]),),
            replacement_turn_id="replacement",
        ),
        TranscriptMutation(
            "replace_answer",
            str(answer["id"]),
            (str(answer["id"]),),
            str(world.messages["turn-11"]),
        ),
    )
    assert world.sessions._get_turn_sync("turn-11")["status"] == "completed"
    assert len(world.traits.read(trait_id)["evidence"]) == 2
    world.script.append(
        summary_answer(confirmed_alternatives=[dict(trait_id=trait_id, alternative_index=0)])
    )
    world.send("session-d")
    await world.drain()
    assert world.traits.read(trait_id) is None
    with world.store._database.connect() as conn:
        assert [
            tuple(row)
            for row in conn.execute(
                "SELECT session_id,role FROM learning_trait_removal_sessions ORDER BY session_id"
            )
        ] == [("session-a", "support")]
    # A new, live source in B is new support, not part of the removed trait's blacklist.
    world.sessions._transition_turn_sync("replacement", "failed")
    world.script.append(summary_answer())
    world.send("session-b")
    await world.drain()
    world.script.append(summary_answer(summary_trait(summary_evidence("session-b", "turn-14"))))
    world.send("session-e")
    await world.drain()
    assert len(stored_traits(world)) == 1
    assert stored_traits(world)[0]["evidence"][0]["turn_ids"] == ["turn-14"]


@pytest.mark.asyncio
async def test_same_summary_narrowing_then_overturn_records_only_unexcluded_counterexamples(
    summary_model,
):
    world = summary_model
    await ten_turn_summary(world, summary_answer(summary_trait()))
    trait_id = stored_traits(world)[0]["id"]
    for session in ("narrowed-a", "counter-b", "counter-c", "session-d"):
        world.send(session)
    world.script.extend(
        [
            [("narrowed-a", "turn-11"), ("counter-b", "turn-12"), ("counter-c", "turn-13")],
            summary_answer(
                counterexamples=[
                    dict(
                        trait_id=trait_id,
                        evidence=[summary_evidence("narrowed-a", "turn-11")],
                        clue="Only large synthetic collections",
                        narrowed_situation="Only small synthetic collections",
                    ),
                    dict(trait_id=trait_id, evidence=[summary_evidence("counter-b", "turn-12")]),
                    dict(trait_id=trait_id, evidence=[summary_evidence("counter-c", "turn-13")]),
                ]
            ),
        ]
    )
    summarizer = TraitSummarizer(world.store._database, user_id=world.store.scope.user_id)
    assert await summarizer.summarize(
        TraitSummaryBatch(
            "session-d",
            ({"turn_id": "turn-14", "turn_at": 114},),
        )
    )
    assert world.traits.read(trait_id) is None
    assert (
        world.traits.summary_context(record_limit=80)["removals"][0]["reason"] == "counterexamples"
    )
    with world.store._database.connect() as conn:
        assert [
            tuple(row)
            for row in conn.execute(
                "SELECT session_id,role FROM learning_trait_removal_sessions ORDER BY session_id"
            )
        ] == [
            ("counter-b", "counterexample"),
            ("counter-c", "counterexample"),
            ("session-a", "support"),
        ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stale", "expected"), [("support", "weak"), ("counterexample", "confirmed")]
)
async def test_prompt_confidence_uses_only_live_evidence(summary_model, stale, expected):
    world = summary_model
    for session in ("session-a", "session-b", "session-c", "session-d"):
        world.send(session)
    support = [
        summary_evidence("session-a", "turn-1"),
        summary_evidence("session-b", "turn-2", role="support_worked"),
    ]
    trait = world.traits.create(
        TraitInput.model_validate(
            summary_trait(
                *[{**row, "source": "conversation", "occurred_at": 100} for row in support]
            )
        ),
        now=100,
    )
    if stale == "counterexample":
        world.traits.submit_counterexample(
            trait["id"],
            [
                CounterexampleInput.model_validate(
                    {
                        **summary_evidence("session-c", "turn-3", role="counterexample"),
                        "source": "conversation",
                        "occurred_at": 101,
                    }
                )
            ],
            now=101,
        )
    before = world.traits.read(trait["id"])["confidence"]
    assert before == ("confirmed" if stale == "support" else "weak")
    with world.sessions._connect() as conn:
        conn.execute(
            "UPDATE sessions SET deleted_at=999 WHERE id=?",
            ("session-b" if stale == "support" else "session-c",),
        )
    world.script.append(summary_answer())
    summarizer = TraitSummarizer(world.store._database, user_id=world.store.scope.user_id)
    assert await summarizer.summarize(
        TraitSummaryBatch(
            "session-d",
            ({"turn_id": "turn-4", "turn_at": 104},),
        )
    )
    prompt = world.calls[-1]["messages"][1]["content"]
    assert f"<confidence>{expected}</confidence>" in prompt
    assert world.traits.read(trait["id"])["confidence"] == before


@pytest.mark.asyncio
async def test_post_model_verification_reads_each_session_once_and_is_fresh(
    summary_model, monkeypatch
):
    world = summary_model
    reads = []
    original = SQLiteSessionReader.get_messages_for_context

    def counted(reader, session_id, **kwargs):
        reads.append(session_id)
        return original(reader, session_id, **kwargs)

    monkeypatch.setattr(SQLiteSessionReader, "get_messages_for_context", counted)

    async def first_answer():
        assert reads == ["session-a"]
        reads.clear()
        world.script.append(after_tools)
        return [("session-a", "turn-1"), ("session-a", "turn-2")]

    async def after_tools():
        assert reads == ["session-a", "session-a"]
        reads.clear()
        return summary_answer(summary_trait())

    await ten_turn_summary(world, first_answer)
    assert reads == ["session-a"]
    assert len(stored_traits(world)) == 1

    async def second_answer():
        reads.clear()
        # This batch source was already read before the model call.
        with world.sessions._connect() as conn:
            conn.execute(
                "UPDATE messages SET content='Changed synthetic source' WHERE id=?",
                (world.messages["turn-20"],),
            )
        return summary_answer(
            confirmed_alternatives=[
                dict(trait_id=stored_traits(world)[0]["id"], alternative_index=0)
            ]
        )

    world.script.append(second_answer)
    for _ in range(10):
        world.send("session-b")
        await world.drain()
    assert reads.count("session-b") == 1
    assert reads.count("session-a") == 1
    assert len(stored_traits(world)) == 1
    assert world.traits.summary_context(record_limit=80)["removals"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "output", ["not JSON", "[]", '{"new_traits": []}', RuntimeError("offline")]
)
async def test_failed_output_keeps_batch_pending_and_counts_failure(summary_model, output):
    world = summary_model
    await ten_turn_summary(world, output)
    assert [(r["status"], r["failures"]) for r in world.rows()] == [("pending", 1)] * 10
    assert stored_traits(world) == []
    world.script.append(summary_answer())
    world.send()
    await world.drain()
    assert [(r["status"], r["failures"]) for r in world.rows()] == [("done", 1)] * 10 + [
        ("done", 0),
    ]


@pytest.mark.asyncio
async def test_alternative_zero_is_accepted_and_failed_action_does_not_stop_later_one(
    summary_model,
):
    world = summary_model
    await ten_turn_summary(world, summary_answer(summary_trait()))
    trait_id = stored_traits(world)[0]["id"]
    world.send("session-b")
    await world.drain()
    world.script.append(
        summary_answer(
            confirmed_alternatives=[
                dict(trait_id=trait_id, alternative_index=100),
                dict(trait_id="foreign-trait", alternative_index=0),
                dict(trait_id=trait_id, alternative_index=0),
            ]
        )
    )
    world.send("session-c")
    await world.drain()
    assert world.traits.read(trait_id) is None
    assert (
        world.traits.summary_context(record_limit=80)["removals"][0]["reason"]
        == "alternative_confirmed"
    )


@pytest.mark.asyncio
async def test_four_tool_rounds_are_allowed_but_fifth_keeps_batch_pending(summary_model):
    world = summary_model
    world.script.extend([[("session-a", "turn-1")]] * 5)
    for _ in range(10):
        world.send()
        await world.drain()
    assert len(world.calls) == len(world.closed) == 5
    assert [(r["status"], r["failures"]) for r in world.rows()] == [("pending", 1)] * 10
    world.script.extend([[("session-a", "turn-1")]] * 4 + [summary_answer()])
    world.send()
    await world.drain()
    assert [r["status"] for r in world.rows()] == ["done"] * 11


@pytest.mark.asyncio
async def test_index_is_bounded_by_turns_and_sorted_oldest_first(summary_model, monkeypatch):
    world = summary_model
    monkeypatch.setattr("deeptutor.learning.trait_summary.TRAIT_SUMMARY_RECORD_LIMIT", 3)
    await ten_turn_summary(world, summary_answer())
    user = world.calls[0]["messages"][1]["content"]
    index = user.split("<record_index>", 1)[1].split("</record_index>", 1)[0]
    assert index.count("<entry>") == 3
    assert "<turn_id>turn-7</turn_id>" not in index
    assert index.index("turn-8") < index.index("turn-9") < index.index("turn-10")
    assert index.count("<knowledge_point>集合计数; 比较集合</knowledge_point>") == 3


@pytest.mark.asyncio
async def test_missing_batch_source_discards_batch_without_a_model_call(summary_model):
    world = summary_model
    world.send()
    await world.drain()
    with world.sessions._connect() as conn:
        conn.execute(
            """DELETE FROM messages WHERE session_id='session-a' AND role='assistant'
               AND json_extract(metadata_json,'$.turn_id')='turn-1'"""
        )
    world.script.append(
        summary_answer(summary_trait(summary_evidence(), summary_evidence(turn="turn-2")))
    )
    for _ in range(9):
        world.send()
        await world.drain()
    assert [r["status"] for r in world.rows()] == ["done"] * 10
    assert stored_traits(world) == []
    assert world.calls == []


@pytest.mark.asyncio
async def test_summary_can_narrow_a_trait_and_next_prompt_contains_removal(summary_model):
    world = summary_model
    await ten_turn_summary(world, summary_answer(summary_trait()))
    trait_id = stored_traits(world)[0]["id"]
    world.send("session-b")
    await world.drain()
    world.script.append(
        summary_answer(
            counterexamples=[
                dict(
                    trait_id=trait_id,
                    evidence=[summary_evidence("session-b", "turn-11")],
                    clue="集合元素的表示很长。",
                    narrowed_situation="学生说无从下手，而且元素的表示很短。",
                ),
            ]
        )
    )
    world.send("session-c")
    await world.drain()
    assert world.traits.read(trait_id)["situation"] == "学生说无从下手，而且元素的表示很短。"
    assert world.traits.read(trait_id)["evidence"][-1]["excluded"] is True
    world.script.append(
        summary_answer(
            confirmed_alternatives=[
                dict(trait_id=trait_id, alternative_index=False),
                dict(trait_id=trait_id, alternative_index=0),
            ]
        )
    )
    world.send("session-d")
    await world.drain()
    world.script.append(summary_answer())
    world.send("session-e")
    await world.drain()
    user = world.calls[-1]["messages"][1]["content"]
    removed = user.split("<removed_traits>", 1)[1].split("</removed_traits>", 1)[0]
    assert "<reason>alternative_confirmed</reason>" in removed
    assert "<kind>worked_cases</kind>" in removed


@pytest.mark.asyncio
async def test_missing_model_configuration_keeps_work_pending_without_a_provider_call(
    summary_model,
):
    world = summary_model
    world.config.model = ""
    for _ in range(10):
        world.send()
        await world.drain()
    assert world.calls == []
    assert [(r["status"], r["failures"]) for r in world.rows()] == [("pending", 1)] * 10
    world.config.model = "synthetic-summary"
    world.script.append(summary_answer())
    world.send()
    await world.drain()
    assert [r["status"] for r in world.rows()] == ["done"] * 11


@pytest.mark.asyncio
@pytest.mark.parametrize("fence", ["```json", "```"])
async def test_fenced_json_saves_actions_and_completes_batch(summary_model, fence):
    world = summary_model
    await ten_turn_summary(world, f" \n{fence}\n{summary_answer(summary_trait())}\n```\n ")
    assert len(stored_traits(world)) == 1
    assert stored_traits(world)[0]["confidence"] == "weak"
    assert [row["status"] for row in world.rows()] == ["done"] * 10


@pytest.mark.asyncio
async def test_three_failures_stop_retrying_capped_rows_in_current_and_new_conversation(
    summary_turns,
):
    world = summary_turns
    world.outcomes.extend([False] * 3)
    for _ in range(12):
        world.send()
        await world.drain()
    assert len(world.batches) == 3
    assert [(row["status"], row["failures"]) for row in world.rows()[:10]] == [("pending", 3)] * 10
    world.send()
    await world.drain()
    assert len(world.batches) == 3
    world.send("session-b")
    await world.drain()
    assert len(world.batches) == 4
    assert [row["turn_id"] for row in world.batches[-1].turns] == ["turn-11", "turn-12", "turn-13"]
    assert [(row["status"], row["failures"]) for row in world.rows()[:10]] == [("pending", 3)] * 10
    assert [row["status"] for row in world.rows()[10:13]] == ["done"] * 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("session", "confidence"), [("session-b", "confirmed"), ("session-a", "weak")]
)
async def test_support_updates_confidence_only_across_independent_conversations(
    summary_model, session, confidence
):
    world = summary_model
    await ten_turn_summary(
        world, summary_answer(summary_trait(summary_evidence(role="support_worked")))
    )
    trait_id = stored_traits(world)[0]["id"]
    assert world.traits.read(trait_id)["confidence"] == "weak"
    world.script.append(
        summary_answer(
            supporting_evidence=[
                dict(trait_id=trait_id, evidence=[summary_evidence(session, "turn-11")])
            ]
        )
    )
    for _ in range(10):
        world.send(session)
        await world.drain()
    trait = world.traits.read(trait_id)
    assert trait["confidence"] == confidence
    assert [(e["session_id"], e["turn_ids"], e["role"]) for e in trait["evidence"]] == [
        ("session-a", ["turn-1"], "support_worked"),
        (session, ["turn-11"], "support_stuck"),
    ]
    assert trait["updated_at"] == 120
    assert [row["status"] for row in world.rows()] == ["done"] * 20


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"turn": "unseen"},
        {"role": "support_worked", "paths_offered": 1, "hint_level": "route_given"},
        {"role": "support_worked", "paths_offered": 1, "hint_level": "full_derivation"},
        {"role": "counterexample"},
    ],
)
async def test_unusable_support_is_not_stored_and_other_actions_continue(summary_model, changes):
    world = summary_model
    await ten_turn_summary(
        world, summary_answer(summary_trait(summary_evidence(role="support_worked")))
    )
    trait_id = stored_traits(world)[0]["id"]
    world.script.append(
        summary_answer(
            summary_trait(summary_evidence("session-b", "turn-11")),
            supporting_evidence=[
                dict(
                    trait_id=trait_id,
                    evidence=[
                        summary_evidence(**({"session": "session-b", "turn": "turn-11"} | changes))
                    ],
                )
            ],
        )
    )
    for _ in range(10):
        world.send("session-b")
        await world.drain()
    trait = world.traits.read(trait_id)
    assert trait["confidence"] == "weak"
    assert len(trait["evidence"]) == 1
    assert len(stored_traits(world)) == 2
    assert [row["status"] for row in world.rows()] == ["done"] * 20


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "quote", ["凭空的原话", "x" * 201, "编的\n计数问题", "编的\r计数问题", None, "编的计数问题"]
)
async def test_support_quotes_are_verified_like_new_trait_quotes(summary_model, quote):
    world = summary_model
    await ten_turn_summary(
        world, summary_answer(summary_trait(summary_evidence(role="support_worked")))
    )
    trait_id = stored_traits(world)[0]["id"]
    world.script.append(
        summary_answer(
            supporting_evidence=[
                dict(
                    trait_id=trait_id,
                    evidence=[summary_evidence("session-b", "turn-11", learner_quote=quote)],
                )
            ]
        )
    )
    for _ in range(10):
        world.send("session-b")
        await world.drain()
    trait = world.traits.read(trait_id)
    assert trait["confidence"] == "confirmed"
    assert len(trait["evidence"]) == 2
    evidence = trait["evidence"][-1]
    assert (evidence["learner_quote"], evidence["quote_turn_id"]) == (
        ("编的计数问题", "turn-11") if quote == "编的计数问题" else (None, None)
    )


@pytest.mark.asyncio
async def test_support_id_must_be_in_context_and_other_actions_still_apply(summary_model):
    world = summary_model
    await ten_turn_summary(world, summary_answer(summary_trait()))
    trait_id = stored_traits(world)[0]["id"]
    world.script.append(
        summary_answer(
            supporting_evidence=[
                dict(
                    trait_id="not-in-context",
                    evidence=[summary_evidence("session-b", "turn-11", "support_worked")],
                )
            ],
            confirmed_alternatives=[dict(trait_id=trait_id, alternative_index=0)],
        )
    )
    for _ in range(10):
        world.send("session-b")
        await world.drain()
    assert world.traits.read(trait_id) is None
    assert world.traits.summary_context(record_limit=80)["removals"][0]["reason"] == (
        "alternative_confirmed"
    )
    assert [row["status"] for row in world.rows()] == ["done"] * 20
