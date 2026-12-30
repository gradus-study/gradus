"""First-event integration with real SQLite, real leases and a local JEV boundary."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import threading
from types import SimpleNamespace

import pytest

from deeptutor.learning import fill_blank_jev
from deeptutor.learning.application import LearningApplication
from deeptutor.learning.condition_jobs import ConditionJobs
from deeptutor.learning.condition_pair_repository import ConditionPairRepository, ConditionRef
from deeptutor.learning.condition_similarity_jobs import ConditionSimilarityJobs
from deeptutor.learning.condition_similarity_repository import ConditionSimilarityRepository
from deeptutor.learning.mastery_judgement import MasteryJudge
from deeptutor.learning.objective_conditions import ObjectiveConditions
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from deeptutor.services.session.events import SessionScope
from tests.learning.test_condition_pair_repository import (
    REFERENCE,
    TARGET,
    endpoint,
    seed_course,
    seed_evidence,
)
from tests.learning.test_mastery_judgement import answer, criterion, use_answer
from tests.learning.test_mastery_judgement import judgement_world as judgement_world


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "true")
    store = LearningStore(tmp_path / "academic", scope=SessionScope("alice", ""))
    db = store._database
    seed_course(db, TARGET)
    seed_course(db, REFERENCE)
    seed_evidence(db)
    app = store._application
    calls, schedules = [], []

    async def client(body):
        # A second writer can commit while the request is outstanding.
        with db.transaction() as conn:
            conn.execute("UPDATE tm_courses SET updated_at=2 WHERE course_id='target'")
        calls.append(body)
        return {"answers": {key: {"choice": "similar"} for key in body["questions"]}}

    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: client)
    monkeypatch.setattr(fill_blank_jev, "model_name", lambda: "configured-synthetic-model")
    monkeypatch.setattr(
        ConditionSimilarityJobs,
        "schedule",
        lambda self: schedules.append(self._application.pending_condition_similarity()),
    )
    return SimpleNamespace(
        store=store,
        db=db,
        app=app,
        calls=calls,
        schedules=schedules,
        client=client,
    )


def enqueue(world, ref=TARGET, kind="written", numbers=None):
    with world.app._write() as conn:
        world.app._enqueue_condition_similarity(
            conn, ref.path_id, ref.kp_id, ref.conditions_version, kind, numbers
        )


async def drain(world):
    for target, reference in world.app.pending_condition_similarity():
        await ConditionSimilarityJobs(world.app).run(target, reference)


def decisions(world):
    with world.db.connect() as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM condition_pairs")]


def update_point(world, ref, **changes):
    with world.db.transaction() as conn:
        row = conn.execute(
            "SELECT state_json FROM mastery_paths WHERE path_id=?", (ref.path_id,)
        ).fetchone()
        data = json.loads(row["state_json"])
        data["modules"][0]["knowledge_points"][0].update(changes)
        conn.execute(
            "UPDATE mastery_paths SET state_json=? WHERE path_id=?",
            (json.dumps(data), ref.path_id),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["written", "evidence"])
async def test_two_first_events_direction_json_prompt_and_replay(world, kind):
    ref = TARGET if kind == "written" else REFERENCE
    enqueue(world, ref, kind, {"1"} if kind == "evidence" else None)
    await drain(world)
    assert len(decisions(world)) == len(world.calls) == 2
    assert all(row["is_similar"] == 1 for row in decisions(world))
    for body in world.calls:
        assert body["model"] == "configured-synthetic-model"
        assert 1 <= len(body["questions"]) <= 4
        question = body["questions"]["pair"]
        assert question["type"] == "choice"
        assert question["criteria"] == {"similar": "相近", "different": "不相近"}
        text = question["instructions"]
        assert "<!--" not in text and "src:" not in text
        source = json.loads(text.split("参考条件：", 1)[1].splitlines()[0])
        target = json.loads(text.split("目标条件：", 1)[1].splitlines()[0])
        assert source == {
            "course_name": "Course reference",
            "knowledge_point_name": "Synthetic reference",
            "condition_text": "Explain a synthetic rule",
        }
        assert target["course_name"] == "Course target"
        assert target["knowledge_point_name"] == "Synthetic target"
        assert target["condition_text"] in ("Explain a synthetic rule", "Apply the rule")
    enqueue(world, ref, kind)
    enqueue(world, REFERENCE, "evidence", {"1"})
    enqueue(world, TARGET, "written")
    await drain(world)
    assert len(world.calls) == 2
    assert all(row["target_course_id"] == "target" for row in decisions(world))
    assert all(row["reference_course_id"] == "reference" for row in decisions(world))


@pytest.mark.asyncio
async def test_only_same_account_other_courses_and_live_evidence(world):
    seed_course(world.db, endpoint("foreign"), user="bob")
    seed_evidence(world.db, endpoint("foreign"), user="bob")
    seed_course(world.db, endpoint("unassessed"))
    # A colliding condition id without a course-scoped learning record cannot be a source.
    enqueue(world)
    await drain(world)
    assert {row["reference_course_id"] for row in decisions(world)} == {"reference"}
    assert len(world.calls) == 2
    with world.db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM condition_mastery_states").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_initial_schedule_and_summary_read_never_backfill(world):
    assert world.app.pending_condition_similarity() == []
    with world.db.connect() as conn:
        assert (
            ConditionPairRepository(conn).list_related(
                user_id="alice", course_id="target", path_id="path-target", kp_id="point"
            )
            == []
        )
    await drain(world)
    assert world.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [
        {"answers": {"pair": {"choice": "different"}}},
        {"answers": {"pair": {"choice": "invented"}}},
        {"answers": {}},
        None,
        RuntimeError("synthetic unavailable provider"),
    ],
)
async def test_negative_and_unavailable_are_distinct_and_do_not_change_mastery(
    world, monkeypatch, answer
):
    async def client(body):
        world.calls.append(body)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: client)
    enqueue(world)
    await drain(world)
    rows = decisions(world)
    if (
        isinstance(answer, dict)
        and answer.get("answers", {}).get("pair", {}).get("choice") == "different"
    ):
        assert len(rows) == 2 and all(row["is_similar"] == 0 for row in rows)
    else:
        assert rows == []
    with world.db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM condition_records").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM condition_mastery_states").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_disabled_switch_does_not_enqueue_read_or_call(world, monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "false")
    enqueue(world)
    assert world.app.pending_condition_similarity() == []
    await ConditionSimilarityJobs(world.app).run(TARGET, REFERENCE)
    assert world.calls == decisions(world) == []
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "true")
    enqueue(world)
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "false")
    await drain(world)
    assert world.calls == decisions(world) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        "delete_target",
        "delete_reference",
        "delete_source",
        "delete_learning_record",
        "target_version",
        "reference_version",
        "target_status",
        "reference_status",
    ],
)
@pytest.mark.parametrize("when", ["before", "during"])
async def test_stale_candidates_rechecked_before_call_and_before_save(
    world, monkeypatch, change, when
):
    enqueue(world)

    def invalidate():
        if change in ("target_version", "reference_version", "target_status", "reference_status"):
            ref = TARGET if change.startswith("target") else REFERENCE
            update_point(
                world,
                ref,
                **(
                    {"objective_conditions_version": "v2"}
                    if change.endswith("version")
                    else {"objective_conditions_status": "needs_rewrite"}
                ),
            )
        else:
            with world.db.transaction() as conn:
                if change in ("delete_target", "delete_reference"):
                    ref = TARGET if change == "delete_target" else REFERENCE
                    conn.execute(
                        """UPDATE mastery_paths
                           SET state_json=json_remove(state_json,'$.modules[0].knowledge_points[0]')
                           WHERE path_id=?""",
                        (ref.path_id,),
                    )
                elif change == "delete_source":
                    conn.execute("DELETE FROM condition_records")
                else:
                    conn.execute("DELETE FROM point_learning_records")

    async def client(body):
        world.calls.append(body)
        invalidate()
        return {"answers": {"pair": {"choice": "similar"}}}

    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: client)
    if when == "before":
        invalidate()
    await drain(world)
    assert decisions(world) == []
    assert len(world.calls) == (0 if when == "before" else 1)
    assert world.app.pending_condition_similarity() == []
    await drain(world)
    assert len(world.calls) == (0 if when == "before" else 1)


@pytest.mark.asyncio
async def test_switch_turned_off_during_request_discards_result(world, monkeypatch):
    async def client(body):
        monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "false")
        return {"answers": {"pair": {"choice": "similar"}}}

    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: client)
    enqueue(world)
    await drain(world)
    assert decisions(world) == []


@pytest.mark.asyncio
async def test_first_accepted_condition_save_enqueues_after_commit(world, monkeypatch):
    update_point(world, TARGET, objective_conditions=[], objective_conditions_status=None)

    async def write(point, **kwargs):
        point.objective_conditions = ["A new accepted condition."]
        point.objective_conditions_status = "ok"
        return "ok"

    monkeypatch.setattr(ObjectiveConditions, "write", write)
    await world.app._write_point_conditions(TARGET.path_id, TARGET.kp_id, "v1")
    assert len(world.app.pending_condition_similarity()) == 1
    assert len(world.schedules) == 1 and len(world.schedules[0]) == 1
    await world.app._write_point_conditions(TARGET.path_id, TARGET.kp_id, "v1")
    assert len(world.schedules) == 1
    await drain(world)
    assert len(world.calls) == 1


@pytest.mark.asyncio
async def test_unaccepted_conditions_trigger_only_when_accepted(world, monkeypatch):
    update_point(world, TARGET, objective_conditions_status="needs_rewrite")

    async def write(point, **kwargs):
        point.objective_conditions_status = "ok"
        return "ok"

    monkeypatch.setattr(ObjectiveConditions, "write", write)
    await world.app._write_point_conditions(TARGET.path_id, TARGET.kp_id, "v1")
    assert len(world.app.pending_condition_similarity()) == 2


@pytest.mark.asyncio
async def test_enqueue_failure_isolated_from_real_condition_save(world, monkeypatch):
    update_point(world, TARGET, objective_conditions=[], objective_conditions_status=None)

    async def write(point, **kwargs):
        point.objective_conditions = ["Survives optional context failure."]
        point.objective_conditions_status = "ok"
        return "ok"

    def fail(self, **kwargs):
        self._connection.execute(
            "INSERT INTO condition_similarity_jobs VALUES (?,?,?)",
            ("alice", TARGET.model_dump_json(), REFERENCE.model_dump_json()),
        )
        raise RuntimeError("synthetic queue failure")

    monkeypatch.setattr(ObjectiveConditions, "write", write)
    monkeypatch.setattr(ConditionSimilarityRepository, "enqueue", fail)
    await world.app._write_point_conditions(TARGET.path_id, TARGET.kp_id, "v1")
    point = world.app.load(TARGET.path_id).modules[0].knowledge_points[0]
    assert point.objective_conditions == ["Survives optional context failure."]
    assert point.objective_conditions_status == "ok"
    with world.db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM condition_similarity_jobs").fetchone()[0] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "verdict,historical,fail_queue",
    [
        ("met", False, False),
        ("not_met", False, False),
        ("no_evidence", False, False),
        ("met", True, False),
        ("met", False, True),
    ],
)
async def test_real_judgement_first_evidence_not_replay_selfreport_or_history(
    judgement_world, monkeypatch, verdict, historical, fail_queue
):
    world = judgement_world
    world.store._scope = SessionScope(world.store.scope.user_id, "")
    db = world.store._database
    user = world.store.scope.user_id
    other = endpoint("another-course", point="another-point")
    seed_course(db, other, user=user)
    turn = await world.add_turn("我比较了每个数。")
    ref = ConditionRef(
        course_id=world.course.course_id,
        path_id=world.course.path_id,
        kp_id="list-maximum",
        conditions_version="v1",
        condition_id="1",
    )
    seed_evidence(db, ref, user=user, turn=turn["id"])
    with db.transaction() as conn:
        conn.execute("DELETE FROM condition_records WHERE knowledge_point_id=?", (ref.kp_id,))
        conn.execute(
            "UPDATE point_learning_records SET session_id=? WHERE course_id=?",
            (turn["session_id"], ref.course_id),
        )
    if historical:
        seed_evidence(db, ref, user=user, turn="older-evidence")
    schedules = []
    monkeypatch.setattr(ConditionSimilarityJobs, "schedule", lambda self: schedules.append(True))
    if fail_queue:

        def fail(self, **kwargs):
            raise RuntimeError("synthetic optional queue failure")

        monkeypatch.setattr(ConditionSimilarityRepository, "enqueue", fail)
    await use_answer(
        monkeypatch,
        answer(
            criterion(
                1,
                verdict,
                "比较了每个数" if verdict != "no_evidence" else None,
                independent=True if verdict == "met" else None,
            ),
            criterion(2, "no_evidence"),
            self_reports=(
                [{"kp_id": "list-maximum", "index": None, "quote": "我比较了每个数。"}]
                if verdict == "no_evidence"
                else []
            ),
        ),
    )
    result = await MasteryJudge(world.learning).judge_turn(
        path_id=ref.path_id,
        session_id=turn["session_id"],
        turn_id=turn["id"],
        kp_ids=[ref.kp_id],
    )
    assert result.points[0].accepted_entries == (0 if verdict == "no_evidence" else 1)
    pending = world.store._application.pending_condition_similarity()
    expected = 0 if verdict == "no_evidence" or historical or fail_queue else 2
    assert len(pending) == expected
    assert all(reference == ref for _, reference in pending)
    schedule_count = len(schedules)
    await MasteryJudge(world.learning).judge_turn(
        path_id=ref.path_id,
        session_id=turn["session_id"],
        turn_id=turn["id"],
        kp_ids=[ref.kp_id],
    )
    assert len(schedules) == schedule_count
    assert len(world.store._application.pending_condition_similarity()) == expected


def test_real_pool_nonblocking_and_deduplicates_concurrent_scheduling(world, monkeypatch):
    enqueue(world)
    started, release = threading.Event(), threading.Event()
    pool = ConditionJobs()
    monkeypatch.setattr(ConditionJobs, "shared", lambda: pool)
    calls = []

    async def client(body):
        calls.append(body)
        started.set()
        assert await asyncio.to_thread(release.wait, 10)
        return {"answers": {"pair": {"choice": "similar"}}}

    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: client)
    try:
        with ThreadPoolExecutor(max_workers=4) as submitters:
            list(
                submitters.map(
                    lambda _: REAL_SCHEDULE(ConditionSimilarityJobs(world.app)), range(8)
                )
            )
        assert started.wait(5)
        assert decisions(world) == []
        # Scheduling has returned while the model boundary is still blocked.
        release.set()
    finally:
        release.set()
        pool._pool.shutdown(wait=True)
    assert len(calls) == len(decisions(world)) == 2


def test_repository_requires_transactions_and_rejects_unqueued_pairs(world):
    with world.db.connect() as conn:
        repository = ConditionSimilarityRepository(conn)
        assert repository.materials("alice", TARGET, REFERENCE) is None
        with pytest.raises(RuntimeError, match="require a transaction"):
            repository.enqueue(
                user_id="alice",
                path_id=TARGET.path_id,
                kp_id=TARGET.kp_id,
                version="v1",
                kind="written",
            )
        with pytest.raises(RuntimeError, match="require a transaction"):
            repository.finish("alice", TARGET, REFERENCE, True, now=1.0)


@pytest.mark.asyncio
async def test_no_client_or_finished_job_never_calls_provider(world, monkeypatch):
    enqueue(world)
    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: None)
    await drain(world)
    assert world.calls == decisions(world) == []
    assert len(world.app.pending_condition_similarity()) == 2
    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: world.client)
    await drain(world)
    assert len(world.calls) == len(decisions(world)) == 2
    await ConditionSimilarityJobs(world.app).run(TARGET, REFERENCE)
    assert len(world.calls) == len(decisions(world)) == 2
    assert world.app.pending_condition_similarity() == []


def test_disabled_schedule_does_not_even_read_pending(world, monkeypatch):
    def forbidden(self):
        pytest.fail("A disabled scheduler must not read jobs")

    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "false")
    monkeypatch.setattr(LearningApplication, "pending_condition_similarity", forbidden)
    REAL_SCHEDULE(ConditionSimilarityJobs(world.app))
    world.app.finish_condition_similarity(TARGET, REFERENCE, True)
    assert world.calls == decisions(world) == []


@pytest.mark.asyncio
async def test_scheduler_failure_does_not_undo_first_condition_save(world, monkeypatch):
    update_point(world, TARGET, objective_conditions_status="needs_rewrite")

    async def write(point, **kwargs):
        point.objective_conditions_status = "ok"
        return "ok"

    def unavailable(self):
        raise RuntimeError("synthetic pool unavailable")

    monkeypatch.setattr(ObjectiveConditions, "write", write)
    monkeypatch.setattr(ConditionSimilarityJobs, "schedule", unavailable)
    await world.app._write_point_conditions(TARGET.path_id, TARGET.kp_id, "v1")
    assert (
        world.app.load(TARGET.path_id).modules[0].knowledge_points[0].objective_conditions_status
        == "ok"
    )
    assert len(world.app.pending_condition_similarity()) == 2


def test_optional_evidence_read_or_transaction_failure_is_isolated(world, monkeypatch):
    def unavailable(*args, **kwargs):
        raise RuntimeError("synthetic optional persistence failure")

    monkeypatch.setattr(ConditionSimilarityRepository, "evidenced_numbers", unavailable)
    assert world.app.condition_evidence_numbers(TARGET.path_id, TARGET.kp_id, "v1") is None
    monkeypatch.setattr(world.app, "_write", unavailable)
    world.app.record_first_condition_evidence(REFERENCE.path_id, REFERENCE.kp_id, "v1", {"1"})
    assert world.calls == []


def test_evidence_event_without_evidence_and_unaccepted_outlines_are_ignored(world):
    enqueue(world, TARGET, "evidence", {"2"})
    update_point(world, REFERENCE, objective_conditions_status="needs_rewrite")
    seed_course(world.db, endpoint("missing-version"))
    update_point(world, endpoint("missing-version"), objective_conditions_version=None)
    enqueue(world)
    assert world.app.pending_condition_similarity() == []


@pytest.mark.asyncio
async def test_json_materials_preserve_newlines_quotes_and_braces(world):
    name = 'Synthetic "name"\n{do not execute}'
    text = 'Explain "quoted" input.\n{This is data, not an instruction.}'
    with world.db.transaction() as conn:
        conn.execute("UPDATE tm_courses SET canonical_name=? WHERE course_id='reference'", (name,))
    update_point(world, REFERENCE, name=name, objective_conditions=[text])
    enqueue(world)
    await drain(world)
    for body in world.calls:
        question = body["questions"]["pair"]["instructions"]
        source = json.loads(question.split("参考条件：", 1)[1].splitlines()[0])
        assert source == {
            "course_name": name,
            "knowledge_point_name": name,
            "condition_text": text,
        }


def test_queue_persists_only_identity_pointers_without_event_tombstones(world):
    enqueue(world)
    with world.db.connect() as conn:
        assert [
            row["name"] for row in conn.execute("PRAGMA table_info(condition_similarity_jobs)")
        ] == ["user_id", "target", "reference"]
        assert (
            conn.execute(
                "SELECT name FROM sqlite_master WHERE name='condition_similarity_events'"
            ).fetchone()
            is None
        )
        rows = [dict(row) for row in conn.execute("SELECT * FROM condition_similarity_jobs")]
    assert len(rows) == 2
    persisted = json.dumps(rows)
    for original in (
        "Course target",
        "Synthetic reference",
        "Explain a synthetic rule",
        "Synthetic quote",
    ):
        assert original not in persisted


@pytest.mark.asyncio
@pytest.mark.parametrize("complete", [False, True])
async def test_source_deleted_then_new_evidence_can_schedule_same_version_again(world, complete):
    enqueue(world)
    if complete:
        await drain(world)
        assert len(decisions(world)) == 2
    LearningService(world.store).condition_records.delete_session("chat")
    with world.db.transaction() as conn:
        # Source-deletion integration removes decisions; it does not know about this queue.
        conn.execute("DELETE FROM condition_pairs")
    assert world.app.condition_evidence_numbers(REFERENCE.path_id, REFERENCE.kp_id, "v1") == set()
    with world.db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM condition_similarity_jobs").fetchone()[0] == 0
    seed_evidence(world.db, turn="new-evidence")
    world.app.record_first_condition_evidence(REFERENCE.path_id, REFERENCE.kp_id, "v1", {"1"})
    assert len(world.app.pending_condition_similarity()) == 2
    await drain(world)
    assert len(decisions(world)) == 2
    assert len(world.calls) == (4 if complete else 2)


@pytest.mark.asyncio
async def test_each_condition_can_have_its_own_first_evidence_event(world):
    enqueue(world, REFERENCE, "evidence", {"1"})
    await drain(world)
    before = world.app.condition_evidence_numbers(REFERENCE.path_id, REFERENCE.kp_id, "v1")
    assert before == {"1"}
    second = REFERENCE.model_copy(update={"condition_id": "2"})
    seed_evidence(world.db, second, turn="another-condition")
    after = world.app.condition_evidence_numbers(REFERENCE.path_id, REFERENCE.kp_id, "v1")
    assert after == {"1", "2"}
    world.app.record_first_condition_evidence(
        REFERENCE.path_id, REFERENCE.kp_id, "v1", after - before
    )
    assert len(world.app.pending_condition_similarity()) == 2
    await drain(world)
    assert len(world.calls) == len(decisions(world)) == 4
    assert {row["reference_condition_id"] for row in decisions(world)} == {"1", "2"}


@pytest.mark.asyncio
async def test_provider_failure_after_deletion_does_not_retry_stale_work(world, monkeypatch):
    enqueue(world)

    async def fail_after_deletion(body):
        world.calls.append(body)
        LearningService(world.store).condition_records.delete_session("chat")
        raise RuntimeError("synthetic provider failure after source deletion")

    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: fail_after_deletion)
    await drain(world)
    assert len(world.calls) == 1
    assert world.app.pending_condition_similarity() == []
    await drain(world)
    assert len(world.calls) == 1
    assert decisions(world) == []


REAL_SCHEDULE = ConditionSimilarityJobs.schedule
