"""First-event integration with real SQLite, real leases and a local JEV boundary."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import multiprocessing
import os
import sqlite3
import threading
from types import SimpleNamespace

import pytest

from deeptutor.learning import fill_blank_jev
from deeptutor.learning.application import LearningApplication
from deeptutor.learning.condition_jobs import ConditionJobs
from deeptutor.learning.condition_pair_repository import ConditionPairRepository, ConditionRef
from deeptutor.learning.condition_similarity_jobs import ConditionSimilarityJobs
from deeptutor.learning.condition_similarity_repository import ConditionSimilarityRepository
from deeptutor.learning.condition_store import ConditionRecordStore
from deeptutor.learning.earlier_turns import EarlierTurnReader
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
from tests.learning.test_mastery_judgement import answer, criterion, turn_entry, use_answer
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
@pytest.mark.parametrize("status", [None, "needs_rewrite"])
async def test_student_rewrite_first_acceptance_enqueues(world, monkeypatch, status):
    update_point(world, TARGET, objective_conditions_status=status)

    async def write(point, **kwargs):
        point.objective_conditions = ["Student requested condition."]
        point.objective_conditions_status = "ok"
        point.objective_conditions_version = "v2"
        return "ok"

    monkeypatch.setattr(ObjectiveConditions, "write", write)
    progress = world.app.load(TARGET.path_id)
    result = await LearningService(world.store).rewrite_point_conditions(
        TARGET.course_id, TARGET.kp_id, "Make this concrete.", expected_revision=progress.version
    )
    assert result["status"] == "ok"
    pending = world.app.pending_condition_similarity()
    assert len(pending) == 1
    assert pending[0][0].conditions_version == "v2"
    assert len(world.schedules) == 1 and len(world.schedules[0]) == 1


@pytest.mark.asyncio
async def test_student_rewrite_already_accepted_is_not_first(world, monkeypatch):
    async def write(point, **kwargs):
        point.objective_conditions = ["Rephrased accepted condition."]
        point.objective_conditions_status = "ok"
        point.objective_conditions_version = "v2"
        return "ok"

    monkeypatch.setattr(ObjectiveConditions, "write", write)
    progress = world.app.load(TARGET.path_id)
    result = await LearningService(world.store).rewrite_point_conditions(
        TARGET.course_id, TARGET.kp_id, "Rephrase.", expected_revision=progress.version
    )
    assert result["status"] == "ok"
    assert world.app.pending_condition_similarity() == []
    assert world.schedules == []


@pytest.mark.asyncio
async def test_student_failed_rewrite_does_not_consume_first_acceptance(world, monkeypatch):
    update_point(world, TARGET, objective_conditions_status="needs_rewrite")
    outcome = "needs_rewrite"

    async def write(point, **kwargs):
        point.objective_conditions = ["Only persist after acceptance."]
        point.objective_conditions_status = outcome
        return outcome

    monkeypatch.setattr(ObjectiveConditions, "write", write)
    progress = world.app.load(TARGET.path_id)
    service = LearningService(world.store)
    result = await service.rewrite_point_conditions(
        TARGET.course_id, TARGET.kp_id, "Rewrite.", expected_revision=progress.version
    )
    assert result["status"] == "needs_rewrite"
    assert world.app.load(TARGET.path_id).version == progress.version
    assert world.app.pending_condition_similarity() == [] and world.schedules == []
    outcome = "ok"
    result = await service.rewrite_point_conditions(
        TARGET.course_id, TARGET.kp_id, "Rewrite.", expected_revision=progress.version
    )
    assert result["status"] == "ok"
    assert len(world.app.pending_condition_similarity()) == 1
    assert len(world.schedules) == 1


@pytest.mark.asyncio
async def test_enqueue_failure_isolated_from_real_condition_save(world, monkeypatch):
    update_point(world, TARGET, objective_conditions=[], objective_conditions_status=None)

    async def write(point, **kwargs):
        point.objective_conditions = ["Survives optional context failure."]
        point.objective_conditions_status = "ok"
        return "ok"

    def fail(self, **kwargs):
        self._connection.execute(
            "INSERT INTO condition_similarity_jobs (user_id,target,reference) VALUES (?,?,?)",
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


@pytest.mark.asyncio
@pytest.mark.parametrize("historical", [False, True])
async def test_last_evidence_deleted_before_judgement_write_enqueues_in_transaction(
    judgement_world, monkeypatch, historical
):
    world = judgement_world
    world.store._scope = SessionScope(world.store.scope.user_id, "")
    db, app = world.store._database, world.store._application
    user = world.store.scope.user_id
    seed_course(db, endpoint("another-course", point="another-point"), user=user)
    source = await world.add_turn("我比较了每个数。")
    if historical:
        await world.chat.update_turn_status(source["id"], "completed")
    current = await world.add_turn("请重新检查。") if historical else source
    ref = ConditionRef(
        course_id=world.course.course_id,
        path_id=world.course.path_id,
        kp_id="list-maximum",
        conditions_version="v1",
        condition_id="1",
    )
    seed_evidence(db, ref, user=user, turn=source["id"])
    with db.transaction() as conn:
        conn.execute("DELETE FROM condition_records")
        conn.execute(
            "UPDATE point_learning_records SET session_id=? WHERE turn_id=?",
            (source["session_id"], source["id"]),
        )
    seed_evidence(db, ref, user=user, turn="old-last-evidence")
    assert {
        row.condition_number for row in world.learning.condition_records.records(ref.kp_id, "v1")
    } == {"1"}
    transactions = []
    read_numbers = ConditionSimilarityRepository.evidenced_numbers
    synthesize = ConditionRecordStore._synthesize

    def read_in_transaction(self, *args):
        transactions.append(("read", self._connection))
        assert self._connection.in_transaction
        return read_numbers(self, *args)

    def synthesize_in_transaction(self, conn, *args):
        transactions.append(("write", conn))
        assert conn.in_transaction
        return synthesize(self, conn, *args)

    monkeypatch.setattr(ConditionSimilarityRepository, "evidenced_numbers", read_in_transaction)
    monkeypatch.setattr(ConditionRecordStore, "_synthesize", synthesize_in_transaction)
    ready, deleted = threading.Event(), threading.Event()
    method = "replace_condition" if historical else "replace_turn"
    original = getattr(ConditionRecordStore, method)

    def write_after_delete(self, *args, **kwargs):
        ready.set()
        assert deleted.wait(5)
        return original(self, *args, **kwargs)

    def delete_old_source():
        assert ready.wait(5)
        world.learning.condition_records.delete_session("chat")
        deleted.set()

    monkeypatch.setattr(ConditionRecordStore, method, write_after_delete)
    schedules = []
    monkeypatch.setattr(ConditionSimilarityJobs, "schedule", lambda self: schedules.append(True))
    entry = (
        turn_entry(source, 1, "met", "比较了每个数", independent=True)
        if historical
        else criterion(1, "met", "比较了每个数", independent=True)
    )
    read_turns = {}
    if historical:
        read_turns[
            (source["session_id"], source["id"])
        ] = await EarlierTurnReader.read_for_judgement(source["session_id"], source["id"])
    await use_answer(monkeypatch, answer(entry, criterion(2, "no_evidence")), read_turns=read_turns)
    with ThreadPoolExecutor(max_workers=1) as writers:
        deletion = writers.submit(delete_old_source)
        result = await MasteryJudge(world.learning).judge_turn(
            path_id=ref.path_id,
            session_id=current["session_id"],
            turn_id=current["id"],
            kp_ids=[ref.kp_id],
        )
        deletion.result(timeout=5)
    assert result.points[0].accepted_entries == 1
    records = world.learning.condition_records.records(ref.kp_id, "v1")
    assert [row.turn_id for row in records] == [source["id"]]
    assert len(app.pending_condition_similarity()) == 2
    assert len(transactions) == (6 if historical else 3)
    for offset in range(0, len(transactions), 3):
        before, write, after = transactions[offset : offset + 3]
        assert [before[0], write[0], after[0]] == ["read", "write", "read"]
        assert before[1] is write[1] is after[1]
    assert schedules == [True]


@pytest.mark.parametrize("failure_read", [1, 2])
def test_optional_evidence_transaction_read_failure_preserves_mastery(
    world, monkeypatch, failure_read
):
    store = LearningService(world.store).condition_records
    record = store.records(REFERENCE.kp_id, REFERENCE.conditions_version)[0]
    store.delete_session(record.session_id)
    original = ConditionSimilarityRepository.evidenced_numbers
    reads = 0

    def read(self, *args):
        nonlocal reads
        reads += 1
        assert self._connection.in_transaction
        if reads == failure_read:
            raise RuntimeError("Synthetic evidence read failure")
        return original(self, *args)

    monkeypatch.setattr(ConditionSimilarityRepository, "evidenced_numbers", read)
    state = store.replace_turn(
        [record],
        conditions=["1", "2"],
        evidence_transaction=lambda: world.app.condition_evidence_transaction(
            REFERENCE.path_id, REFERENCE.kp_id, REFERENCE.conditions_version
        ),
    )
    assert state.mastery == "partially_mastered"
    assert store.records(REFERENCE.kp_id, REFERENCE.conditions_version) == [record]
    assert world.app.pending_condition_similarity() == []


@pytest.mark.parametrize("coalesce", [False, True])
@pytest.mark.parametrize("first_fails", [False, True])
def test_busy_pool_distinct_closures_only_merge_when_opted_in(tmp_path, coalesce, first_fails):
    pool = ConditionJobs()
    started, release = threading.Event(), threading.Event()
    calls = []

    async def first():
        calls.append("first")
        started.set()
        assert await asyncio.to_thread(release.wait, 10)
        if first_fails:
            raise RuntimeError("Synthetic background failure")

    async def second():
        calls.append("second")

    try:
        options = {"coalesce": True} if coalesce else {}
        pool.submit(tmp_path, "same-key", first, **options)
        assert started.wait(5)
        pool.submit(tmp_path, "same-key", second, **options)
    finally:
        release.set()
        pool._pool.shutdown(wait=True)
    assert calls == (["first", "second"] if coalesce else ["first"])


def test_closed_pool_submission_releases_pair_lease_for_retry(tmp_path):
    pool = ConditionJobs()
    pool._pool.shutdown(wait=True)
    calls = []

    async def work():
        calls.append("retried")

    with pytest.raises(RuntimeError, match="cannot schedule new futures after shutdown"):
        pool.submit(tmp_path, "pair", work, coalesce=True)
    retry = ConditionJobs()
    try:
        retry.submit(tmp_path, "pair", work, coalesce=True)
    finally:
        retry._pool.shutdown(wait=True)
    assert calls == ["retried"]


def test_cancelled_worker_releases_pair_lease_for_retry(tmp_path):
    pool = ConditionJobs()
    started, release = threading.Event(), threading.Event()
    calls = []

    async def cancelled():
        started.set()
        assert await asyncio.to_thread(release.wait, 10)
        raise asyncio.CancelledError

    async def retry_work():
        calls.append("retried")

    try:
        pool.submit(tmp_path, "pair", cancelled, coalesce=True)
        assert started.wait(5)
        with pool._lock:
            future = next(iter(pool._pending))
        release.set()
        with pytest.raises(asyncio.CancelledError):
            future.result(timeout=5)
        pool.submit(tmp_path, "pair", retry_work, coalesce=True)
    finally:
        release.set()
        pool._pool.shutdown(wait=True)
    assert calls == ["retried"]


@pytest.mark.parametrize("cross_pool", [False, True])
@pytest.mark.parametrize("source_change", ["unchanged", "additional_evidence", "recreated"])
def test_failed_comparison_ignores_duplicate_wakes_but_runs_recreated_candidate(
    world, monkeypatch, cross_pool, source_change
):
    update_point(world, TARGET, objective_conditions=["One target condition."])
    enqueue(world)
    started, release = threading.Event(), threading.Event()
    pools = [ConditionJobs(), ConditionJobs()] if cross_pool else [ConditionJobs()]
    active = [pools[0]]
    monkeypatch.setattr(ConditionJobs, "shared", lambda: active[0])
    calls = []

    async def client(body):
        calls.append(body)
        if len(calls) == 1:
            started.set()
            assert await asyncio.to_thread(release.wait, 10)
            raise RuntimeError("Synthetic first comparison failure")
        return {"answers": {"pair": {"choice": "similar"}}}

    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: client)
    try:
        REAL_SCHEDULE(ConditionSimilarityJobs(world.app))
        assert started.wait(5)
        if source_change == "recreated":
            LearningService(world.store).condition_records.delete_session("chat")
            assert world.app.pending_condition_similarity() == []
        if source_change != "unchanged":
            seed_evidence(world.db, REFERENCE, turn="new-source")
            enqueue(world, REFERENCE, "evidence", {"1"})
        active[0] = pools[-1]
        for _ in range(3):
            REAL_SCHEDULE(ConditionSimilarityJobs(world.app))
    finally:
        release.set()
        for pool in pools:
            pool._pool.shutdown(wait=True)
    if source_change == "recreated":
        assert len(calls) == 2
        assert len(decisions(world)) == 1
        assert world.app.pending_condition_similarity() == []
    else:
        assert len(calls) == 1
        assert decisions(world) == []
        assert len(world.app.pending_condition_similarity()) == 1
        retry = ConditionJobs()
        active[0] = retry
        try:
            REAL_SCHEDULE(ConditionSimilarityJobs(world.app))
        finally:
            retry._pool.shutdown(wait=True)
        assert len(calls) == 2
        assert len(decisions(world)) == 1
        assert world.app.pending_condition_similarity() == []


@pytest.mark.parametrize("cross_pool", [False, True])
def test_stale_worker_preserves_recreated_key_and_drains_busy_wakeup(
    world, monkeypatch, cross_pool
):
    update_point(world, TARGET, objective_conditions=["One target condition."])
    enqueue(world)
    stale_read, release = threading.Event(), threading.Event()
    pools = [ConditionJobs(), ConditionJobs()] if cross_pool else [ConditionJobs()]
    active = [pools[0]]
    monkeypatch.setattr(ConditionJobs, "shared", lambda: active[0])
    original = LearningApplication.condition_similarity_materials
    first = True

    def materials(self, target, reference):
        nonlocal first
        if first:
            first = False
            LearningService(world.store).condition_records.delete_session("chat")
            result = original(self, target, reference)
            assert result[1] is None
            stale_read.set()
            assert release.wait(10)
            return result
        return original(self, target, reference)

    monkeypatch.setattr(LearningApplication, "condition_similarity_materials", materials)
    try:
        REAL_SCHEDULE(ConditionSimilarityJobs(world.app))
        assert stale_read.wait(5)
        seed_evidence(world.db, REFERENCE, turn="regenerated-source")
        enqueue(world, REFERENCE, "evidence", {"1"})
        assert len(world.app.pending_condition_similarity()) == 1
        active[0] = pools[-1]
        REAL_SCHEDULE(ConditionSimilarityJobs(world.app))
    finally:
        release.set()
        for pool in pools:
            pool._pool.shutdown(wait=True)
    assert len(world.calls) == 1
    assert len(decisions(world)) == 1
    assert world.app.pending_condition_similarity() == []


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
            repository.finish("alice", TARGET, REFERENCE, True, generation=None, now=1.0)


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
    world.app.finish_condition_similarity(TARGET, REFERENCE, True, generation=None)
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
        ] == ["user_id", "target", "reference", "finished_at_ns"]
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
    store = LearningService(world.store).condition_records
    enqueue(world)
    if complete:
        await drain(world)
        assert len(decisions(world)) == 2
    store.delete_session("chat")
    with world.db.transaction() as conn:
        # Source-deletion integration removes decisions; it does not know about this queue.
        conn.execute("DELETE FROM condition_pairs")
    assert store.records(REFERENCE.kp_id, "v1") == []
    assert world.app.pending_condition_similarity() == []
    with world.db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM condition_similarity_jobs").fetchone()[0] == 0
    seed_evidence(world.db, turn="new-evidence")
    record = store.records(REFERENCE.kp_id, "v1")[0]
    with world.db.transaction() as conn:
        # Keep the learning source; the real judgement write must create its first evidence.
        conn.execute("DELETE FROM condition_records")
    store.replace_turn(
        [record],
        conditions=["1", "2"],
        evidence_transaction=lambda: world.app.condition_evidence_transaction(
            REFERENCE.path_id, REFERENCE.kp_id, "v1"
        ),
    )
    assert store.records(REFERENCE.kp_id, "v1") == [record]
    assert len(world.app.pending_condition_similarity()) == 2
    await drain(world)
    assert len(decisions(world)) == 2
    assert len(world.calls) == (4 if complete else 2)


@pytest.mark.asyncio
async def test_each_condition_can_have_its_own_first_evidence_event(world):
    store = LearningService(world.store).condition_records
    enqueue(world, REFERENCE, "evidence", {"1"})
    await drain(world)
    assert {row.condition_number for row in store.records(REFERENCE.kp_id, "v1")} == {"1"}
    second = REFERENCE.model_copy(update={"condition_id": "2"})
    seed_evidence(world.db, second, turn="another-condition")
    record = next(
        row for row in store.records(REFERENCE.kp_id, "v1") if row.condition_number == "2"
    )
    with world.db.transaction() as conn:
        # The other condition stays evidenced while this one awaits its first judgement.
        conn.execute("DELETE FROM condition_records WHERE condition_number='2'")
    store.replace_turn(
        [record],
        conditions=["1", "2"],
        evidence_transaction=lambda: world.app.condition_evidence_transaction(
            REFERENCE.path_id, REFERENCE.kp_id, "v1"
        ),
    )
    assert {row.condition_number for row in store.records(REFERENCE.kp_id, "v1")} == {"1", "2"}
    pending = world.app.pending_condition_similarity()
    assert len(pending) == 2
    assert {reference.condition_id for _, reference in pending} == {"2"}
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


@pytest.mark.parametrize("cross_pool", [False, True])
def test_late_submission_after_failed_worker_exits_is_not_a_retry(world, monkeypatch, cross_pool):
    update_point(world, TARGET, objective_conditions=["One target condition."])
    enqueue(world)
    started, release = threading.Event(), threading.Event()
    querying, resume = threading.Event(), threading.Event()
    pools = [ConditionJobs(), ConditionJobs()] if cross_pool else [ConditionJobs()]
    calls = []

    async def client(body):
        calls.append(body)
        started.set()
        assert await asyncio.to_thread(release.wait, 10)
        raise RuntimeError("Synthetic comparison failure")

    original = LearningApplication.pending_condition_similarity

    def pending(self):
        if threading.current_thread().name.startswith("late-scheduler"):
            querying.set()
            assert resume.wait(10)
        return original(self)

    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: client)
    monkeypatch.setattr(LearningApplication, "pending_condition_similarity", pending)
    monkeypatch.setattr(ConditionJobs, "shared", lambda: pools[0])
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="late-scheduler") as submitters:
        try:
            REAL_SCHEDULE(ConditionSimilarityJobs(world.app))
            assert started.wait(5)
            late = submitters.submit(REAL_SCHEDULE, ConditionSimilarityJobs(world.app))
            assert querying.wait(5)
            with pools[0]._lock:
                first = next(iter(pools[0]._pending))
            release.set()
            first.result(timeout=5)
            monkeypatch.setattr(ConditionJobs, "shared", lambda: pools[-1])
            resume.set()
            late.result(timeout=5)
        finally:
            release.set()
            resume.set()
            for pool in pools:
                pool._pool.shutdown(wait=True)
    assert len(calls) == 1
    assert decisions(world) == []
    assert len(world.app.pending_condition_similarity()) == 1
    retry = ConditionJobs()
    monkeypatch.setattr(ConditionJobs, "shared", lambda: retry)
    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: world.client)
    try:
        REAL_SCHEDULE(ConditionSimilarityJobs(world.app))
    finally:
        retry._pool.shutdown(wait=True)
    assert len(world.calls) == len(decisions(world)) == 1


def _process_schedule(root, mode, entered, release, calls):
    """Fresh interpreter with a fake model; neither pools nor attempt memory are inherited."""
    os.environ["DEEPTUTOR_STUDENT_MODEL_ENABLED"] = "true"
    app = LearningStore(root, scope=SessionScope("alice", ""))._application
    if mode == "reopen":
        calls.put(("reopened", os.getpid(), app.condition_similarity_materials(TARGET, REFERENCE)))
    pool = ConditionJobs()
    ConditionJobs.shared = classmethod(lambda cls: pool)
    original = app.pending_condition_similarity
    if mode == "late":
        def pending():
            entered.set()
            assert release.wait(20)
            return original()
        app.pending_condition_similarity = pending

    async def client(body):
        calls.put(mode)
        if mode == "first":
            entered.set()
            assert await asyncio.to_thread(release.wait, 20)
            raise RuntimeError("Synthetic process failure")
        return {"answers": {"pair": {"choice": "similar"}}}

    fill_blank_jev.default_client = lambda: client
    fill_blank_jev.model_name = lambda: "synthetic-model"
    try:
        ConditionSimilarityJobs(app).schedule()
    finally:
        pool._pool.shutdown(wait=True)


def test_independent_process_late_wake_skips_failure_but_later_schedule_retries(world):
    update_point(world, TARGET, objective_conditions=["One target condition."])
    enqueue(world)
    context = multiprocessing.get_context("spawn")
    started, finish = context.Event(), context.Event()
    querying, resume = context.Event(), context.Event()
    calls = context.Queue()
    first = context.Process(
        target=_process_schedule, args=(world.app._root, "first", started, finish, calls)
    )
    late = context.Process(
        target=_process_schedule, args=(world.app._root, "late", querying, resume, calls)
    )
    retry = context.Process(
        target=_process_schedule, args=(world.app._root, "retry", querying, resume, calls)
    )
    processes = []
    try:
        first.start()
        processes.append(first)
        assert started.wait(20)
        late.start()
        processes.append(late)
        assert querying.wait(20)
        finish.set()
        first.join(20)
        assert first.exitcode == 0
        resume.set()
        late.join(20)
        assert late.exitcode == 0
        assert decisions(world) == []
        assert len(world.app.pending_condition_similarity()) == 1
        retry.start()
        processes.append(retry)
        retry.join(20)
        assert retry.exitcode == 0
        assert [calls.get(timeout=5), calls.get(timeout=5)] == ["first", "retry"]
        assert len(decisions(world)) == 1
        assert world.app.pending_condition_similarity() == []
    finally:
        finish.set()
        resume.set()
        for process in processes:
            if process.is_alive():
                process.terminate()
            process.join(5)
        calls.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["materials", "success", "failure"])
async def test_recreated_generation_does_not_inherit_old_materials_result_or_failure(
    world, monkeypatch, when
):
    update_point(world, TARGET, objective_conditions=["One target condition."])
    enqueue(world)
    old_generation, _, _ = world.app.condition_similarity_materials(TARGET, REFERENCE)

    def recreate():
        LearningService(world.store).condition_records.delete_session("chat")
        assert world.app.pending_condition_similarity() == []
        seed_evidence(world.db, REFERENCE, turn="new-generation")
        with world.db.transaction() as conn:
            conn.execute(
                "UPDATE tm_courses SET canonical_name=? WHERE course_id=?",
                ("Rebuilt reference course", REFERENCE.course_id),
            )
        enqueue(world, REFERENCE, "evidence", {"1"})

    materials = ConditionSimilarityRepository.materials
    rebuilt = False

    def rebuild_during_materials(self, user, target, reference):
        nonlocal rebuilt
        if when == "materials" and not rebuilt:
            rebuilt = True
            # generation has been read, but the remaining material reads must see
            # that same SQLite snapshot even while another connection commits.
            recreate()
        return materials(self, user, target, reference)

    async def client(body):
        world.calls.append(body)
        if when != "materials":
            recreate()
        if when == "failure":
            raise RuntimeError("Synthetic old-generation failure")
        return {"answers": {"pair": {"choice": "similar"}}}

    monkeypatch.setattr(ConditionSimilarityRepository, "materials", rebuild_during_materials)
    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: client)
    await ConditionSimilarityJobs(world.app).run(TARGET, REFERENCE)
    new_generation, _, finished_at = world.app.condition_similarity_materials(TARGET, REFERENCE)
    assert new_generation is not None and new_generation != old_generation
    assert finished_at == 0
    assert decisions(world) == []
    assert len(world.calls) == 1
    assert '"course_name": "Course reference"' in (
        world.calls[0]["questions"]["pair"]["instructions"]
    )
    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: world.client)
    # A wake captured before the old attempt finished must still run the new generation.
    await ConditionSimilarityJobs(world.app).run(TARGET, REFERENCE, scheduled_at=1)
    assert len(world.calls) == 2
    assert '"course_name": "Rebuilt reference course"' in (
        world.calls[1]["questions"]["pair"]["instructions"]
    )
    assert len(decisions(world)) == 1
    assert world.app.pending_condition_similarity() == []


@pytest.mark.asyncio
async def test_old_success_cannot_remove_candidate_rebuilt_by_real_first_evidence_transaction(
    world, monkeypatch
):
    update_point(world, TARGET, objective_conditions=["One target condition."])
    enqueue(world)
    store = LearningService(world.store).condition_records
    record = store.records(REFERENCE.kp_id, "v1")[0]
    old_generation, _, _ = world.app.condition_similarity_materials(TARGET, REFERENCE)

    async def client(body):
        world.calls.append(body)
        # Simulate owner deletion committed before the new judgement transaction;
        # leave stale queue cleanup to the real first-evidence entry point.
        with world.db.transaction() as conn:
            conn.execute("DELETE FROM condition_records")
        store.replace_turn(
            [record], conditions=["1", "2"],
            evidence_transaction=lambda: world.app.condition_evidence_transaction(
                REFERENCE.path_id, REFERENCE.kp_id, "v1"
            ),
        )
        return {"answers": {"pair": {"choice": "similar"}}}

    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: client)
    await ConditionSimilarityJobs(world.app).run(TARGET, REFERENCE)
    generation, _, finished_at = world.app.condition_similarity_materials(TARGET, REFERENCE)
    assert generation is not None and generation != old_generation
    assert finished_at == 0
    assert decisions(world) == []
    assert len(world.schedules) == 1
    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: world.client)
    await drain(world)
    assert len(world.calls) == 2
    assert len(decisions(world)) == 1


def test_reopening_queue_preserves_generation_and_completion_watermark(world):
    enqueue(world)
    generation, _, _ = world.app.condition_similarity_materials(TARGET, REFERENCE)
    world.app.finish_condition_similarity(
        TARGET, REFERENCE, None, generation=generation, finished_at_ns=123
    )
    context = multiprocessing.get_context("spawn")
    calls = context.Queue()
    process = context.Process(
        target=_process_schedule,
        args=(world.app._root, "reopen", None, None, calls),
    )
    try:
        process.start()
        process.join(20)
        assert process.exitcode == 0
        label, pid, (restored, materials, finished_at) = calls.get(timeout=5)
        assert label == "reopened" and pid != os.getpid()
        assert restored == generation
        assert materials is not None and finished_at == 123
        assert [calls.get(timeout=5), calls.get(timeout=5)] == ["reopen", "reopen"]
    finally:
        if process.is_alive():
            process.terminate()
        process.join(5)
        calls.close()
    assert world.calls == []
    assert len(decisions(world)) == 2
    assert world.app.pending_condition_similarity() == []
    assert not list(world.app._root.rglob("*.attempt"))


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["failure", "success"])
async def test_completion_write_failure_rolls_back_and_later_schedule_recovers(
    world, monkeypatch, outcome
):
    update_point(world, TARGET, objective_conditions=["One target condition."])
    enqueue(world)
    generation, _, _ = world.app.condition_similarity_materials(TARGET, REFERENCE)
    finish = ConditionSimilarityRepository.finish

    def broken_finish(self, *args, **kwargs):
        finish(self, *args, **kwargs)
        raise sqlite3.OperationalError("Synthetic commit failure")

    async def client(body):
        world.calls.append(body)
        if outcome == "failure":
            raise RuntimeError("Synthetic model failure")
        return {"answers": {"pair": {"choice": "similar"}}}

    monkeypatch.setattr(ConditionSimilarityRepository, "finish", broken_finish)
    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: client)
    await drain(world)
    after, materials, finished_at = world.app.condition_similarity_materials(TARGET, REFERENCE)
    assert after == generation and materials is not None and finished_at == 0
    assert decisions(world) == []
    assert len(world.calls) == 1
    monkeypatch.setattr(ConditionSimilarityRepository, "finish", finish)
    monkeypatch.setattr(fill_blank_jev, "default_client", lambda: world.client)
    pool = ConditionJobs()
    monkeypatch.setattr(ConditionJobs, "shared", lambda: pool)
    try:
        REAL_SCHEDULE(ConditionSimilarityJobs(world.app))
    finally:
        pool._pool.shutdown(wait=True)
    assert len(world.calls) == 2
    assert len(decisions(world)) == 1
    assert world.app.pending_condition_similarity() == []
    assert not list(world.app._root.rglob("*.attempt"))


@pytest.mark.asyncio
async def test_material_read_failure_leaves_candidate_retryable_without_calling_model(
    world, monkeypatch
):
    enqueue(world)
    read = ConditionSimilarityRepository.materials

    def unavailable(self, *args):
        raise sqlite3.OperationalError("Synthetic read failure")

    monkeypatch.setattr(ConditionSimilarityRepository, "materials", unavailable)
    await ConditionSimilarityJobs(world.app).run(TARGET, REFERENCE)
    assert world.calls == decisions(world) == []
    monkeypatch.setattr(ConditionSimilarityRepository, "materials", read)
    _, materials, finished_at = world.app.condition_similarity_materials(TARGET, REFERENCE)
    assert materials is not None and finished_at == 0
    await drain(world)
    assert len(world.calls) == len(decisions(world)) == 2
