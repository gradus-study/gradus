"""Summary batches from real learning intake, persistence and deletion entries."""

from datetime import datetime, timezone
from functools import partial
from itertools import count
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
from deeptutor.learning.trait_store import TraitPendingTurns
from deeptutor.learning.trait_summary_jobs import TraitSummaryJobs
from deeptutor.learning.turn_operations import AcademicTurnService
from deeptutor.services.session.events import SessionEvent
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.session.turn_changes import TurnChangeLifecycle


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
    sessions = SQLiteSessionStore(tmp_path / "sessions.sqlite3", session_scope=store.scope)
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
        lambda root, key, work: scheduled.append((root, key, work)),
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
            "schema": "tm.learning_event.v4",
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
            _, key, work = scheduled.pop(0)
            if key.startswith("trait:"):
                assert key == f"trait:{store.scope.user_id}"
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
    assert all(not key.startswith("trait:") for _, key, _ in world.scheduled)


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
async def test_default_summarizer_leaves_pending_without_counting_failures(summary_turns, caplog):
    world = summary_turns
    world.send()
    world.send("session-b")
    with caplog.at_level("INFO"):
        await TraitSummaryJobs(world.store._database).drain(world.store.scope.user_id, "session-b")
    assert "model not connected" in caplog.text
    assert [(r["status"], r["failures"]) for r in world.rows()] == [("pending", 0)] * 2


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
