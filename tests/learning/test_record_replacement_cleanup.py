"""Evidence replacement and abandoned drafts clean derived rows atomically."""

from contextlib import contextmanager
from dataclasses import replace
import sqlite3

import pytest

from deeptutor.learning.application import LearningApplication
from deeptutor.learning.condition_store import ConditionRecordStore
from deeptutor.learning.learning_data import LearningDataStore
from tests.learning.test_record_cleanup import (
    REFERENCE,
    SCOPE,
    TARGET,
    endpoint,
    issue,
    lookup,
    mastery,
    pair_count,
    related,
    save,
    seed_course,
    seed_evidence,
)
from tests.learning.test_record_cleanup import database as database


def replace_source(database, operation, *, turn="turn"):
    store = ConditionRecordStore(database, scope=SCOPE)
    identity = dict(
        knowledge_point_id=REFERENCE.kp_id,
        conditions_version=REFERENCE.conditions_version,
        session_id="chat",
        turn_id=turn,
        conditions=("1", "2"),
        now=3.0,
    )
    if operation == "condition":
        return store.replace_condition(None, condition_number="1", **identity)
    rows = []
    if operation == "partial-turn":
        original = store.records(REFERENCE.kp_id, REFERENCE.conditions_version)[0]
        rows = [replace(original, condition_number="2", turn_id=turn)]
    return store.replace_turn(rows, **identity)


@pytest.fixture
def traced_queries(database, monkeypatch):
    statements = []
    connect = database.connect

    @contextmanager
    def traced(*args, **kwargs):
        with connect(*args, **kwargs) as conn:
            conn.set_trace_callback(statements.append)
            yield conn

    monkeypatch.setattr(database, "connect", traced)
    return statements


@pytest.mark.parametrize("operation", ["empty-turn", "partial-turn"])
def test_turn_replacement_without_returning_reads_sources_under_write_lock(
    database, monkeypatch, operation
):
    assert save(database)
    pointer = mastery(REFERENCE, single=True)
    issue(database, [pointer])
    connect = database.connect
    source_reads = []

    class LegacyConnection:
        def __init__(self, connection):
            self.connection = connection

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def execute(self, sql, parameters=()):
            normalized = " ".join(sql.upper().split())
            if "RETURNING" in normalized:
                raise sqlite3.OperationalError('near "RETURNING": syntax error')
            if normalized.startswith("SELECT CONDITION_NUMBER FROM CONDITION_RECORDS"):
                assert self.connection.in_transaction
                with connect() as competitor:
                    competitor.execute("PRAGMA busy_timeout=0")
                    with pytest.raises(sqlite3.OperationalError, match="locked"):
                        competitor.execute("BEGIN IMMEDIATE")
                source_reads.append(parameters)
            return self.connection.execute(sql, parameters)

    @contextmanager
    def legacy_connect(*args, **kwargs):
        with connect(*args, **kwargs) as connection:
            yield LegacyConnection(connection)

    monkeypatch.setattr(database, "connect", legacy_connect)
    replace_source(database, operation)

    assert source_reads == [
        (
            SCOPE.user_id,
            SCOPE.workspace_id,
            REFERENCE.kp_id,
            REFERENCE.conditions_version,
            "chat",
            "turn",
        )
    ]
    assert pair_count(database) == 0
    assert lookup(database) is None
    remaining = ConditionRecordStore(database, scope=SCOPE).records(
        REFERENCE.kp_id, REFERENCE.conditions_version
    )
    assert [row.condition_number for row in remaining] == (
        ["2"] if operation == "partial-turn" else []
    )


@pytest.mark.parametrize("operation", ["condition", "empty-turn", "partial-turn"])
@pytest.mark.parametrize("similar", [True, False])
def test_replacement_keeps_other_source_then_removes_last_pairs_and_single_ref(
    database, monkeypatch, operation, similar
):
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "false")
    seed_evidence(database, turn="second", at=2.0)
    assert save(database, similar=similar)
    other = endpoint("other", point="other-point")
    seed_course(database, other)
    seed_evidence(database, other, turn="other-turn")
    assert save(database, reference=other)
    issue(
        database,
        [
            mastery(REFERENCE),
            mastery(REFERENCE, "m2", single=True),
            mastery(other, "m3", single=True),
        ],
    )
    issue(database, [mastery(REFERENCE, single=True)], user="bob")
    with database.transaction() as conn:
        conn.execute(
            """INSERT INTO condition_mastery_states
               (user_id,workspace_id,knowledge_point_id,conditions_version,
                mastery,synthesis_json,updated_at)
               VALUES ('alice','','point','v1','mastered','{}',1)"""
        )

    assert replace_source(database, operation).mastery == "mastered"
    assert pair_count(database) == 2
    assert lookup(database, "m2") == mastery(REFERENCE, "m2", single=True)
    assert replace_source(database, operation, turn="second").mastery == "mastered"
    assert pair_count(database) == 1
    assert lookup(database, "m2") is None
    assert lookup(database) == mastery(REFERENCE)
    assert lookup(database, "m3") == mastery(other, "m3", single=True)
    assert lookup(database, user="bob") == mastery(REFERENCE, single=True)
    assert [row.reference for row in related(database)] == [other]
    replace_source(database, operation, turn="second")
    assert pair_count(database) == 1


@pytest.mark.parametrize("operation", ["condition", "empty-turn", "partial-turn"])
@pytest.mark.parametrize("table", ["condition_pairs", "turn_record_refs"])
def test_replacement_cleanup_failure_rolls_back_evidence_and_mastery(database, operation, table):
    assert save(database, similar=False)
    pointer = mastery(REFERENCE, single=True)
    issue(database, [pointer])
    records = ConditionRecordStore(database, scope=SCOPE)
    before = records.records(REFERENCE.kp_id, REFERENCE.conditions_version)
    before_state = records.read_mastery(REFERENCE.kp_id, REFERENCE.conditions_version)
    with database.connect() as conn:
        conn.execute(
            f"""CREATE TRIGGER reject_replacement_cleanup BEFORE DELETE ON {table}
                BEGIN SELECT RAISE(ABORT,'synthetic replacement cleanup failure'); END"""
        )
    with pytest.raises(sqlite3.IntegrityError, match="synthetic replacement cleanup failure"):
        replace_source(database, operation)
    assert records.records(REFERENCE.kp_id, REFERENCE.conditions_version) == before
    assert records.read_mastery(REFERENCE.kp_id, REFERENCE.conditions_version) == before_state
    assert pair_count(database) == 1
    assert lookup(database) == pointer


def test_partial_turn_keeps_reinserted_condition_and_other_students_pairs(database):
    store = ConditionRecordStore(database, scope=SCOPE)
    original = store.records(REFERENCE.kp_id, REFERENCE.conditions_version)[0]
    second = replace(original, condition_number="2")
    store.replace_turn([original, second], conditions=("1", "2"))
    second_ref = REFERENCE.model_copy(update={"condition_id": "2"})
    assert save(database, similar=False)
    assert save(database, reference=second_ref)
    issue(
        database,
        [mastery(REFERENCE, single=True), mastery(second_ref, "m2", single=True)],
    )
    bob_target = endpoint("bob-target")
    bob_reference = endpoint("bob-reference")
    seed_course(database, bob_target, user="bob")
    seed_course(database, bob_reference, user="bob")
    seed_evidence(database, bob_reference, user="bob")
    assert save(database, user="bob", target=bob_target, reference=bob_reference)

    replace_source(database, "partial-turn")

    assert pair_count(database) == 1
    assert related(database)[0].reference == second_ref
    assert lookup(database) is None
    assert lookup(database, "m2") == mastery(second_ref, "m2", single=True)
    assert pair_count(database, user="bob") == 1
    assert related(database, user="bob", target=bob_target)[0].reference == bob_reference


@pytest.mark.parametrize("operation", ["condition", "empty-turn", "partial-turn"])
def test_replacement_prunes_only_affected_paths_once(database, operation, traced_queries):
    assert save(database)
    issue(database, [mastery(REFERENCE, single=True)])
    replace_source(database, operation)
    assert pair_count(database) == 0
    assert lookup(database) is None
    scans = [
        " ".join(sql.split())
        for sql in traced_queries
        if "SELECT * FROM condition_pairs WHERE" in sql
    ]
    assert len(scans) == 1
    assert "'path-reference' IS NULL" in scans[0]


@pytest.mark.parametrize("operation", ["condition", "empty-turn", "partial-turn", "rewrite"])
def test_no_evidence_removed_does_not_scan_derived_tables(database, operation, traced_queries):
    assert save(database)
    pointer = mastery(REFERENCE, single=True)
    issue(database, [pointer])
    traced_queries.clear()
    if operation == "rewrite":
        store = ConditionRecordStore(database, scope=SCOPE)
        row = store.records(REFERENCE.kp_id, REFERENCE.conditions_version)[0]
        store.replace_turn([replace(row, assessed_at=3.0)], conditions=("1", "2"))
        store.replace_condition(
            row,
            knowledge_point_id=row.knowledge_point_id,
            conditions_version=row.conditions_version,
            condition_number=row.condition_number,
            session_id=row.session_id,
            turn_id=row.turn_id,
            conditions=("1", "2"),
            now=4.0,
        )
    else:
        replace_source(database, operation, turn="missing")
    assert not any("FROM condition_pairs" in sql for sql in traced_queries)
    assert not any("DELETE FROM turn_record_refs" in sql for sql in traced_queries)
    assert pair_count(database) == 1
    assert lookup(database) == pointer


@pytest.mark.parametrize("side", [TARGET, REFERENCE])
@pytest.mark.parametrize("similar", [True, False])
def test_discard_cleans_before_return_and_second_delete_does_not_rescan(
    database, monkeypatch, side, similar, traced_queries
):
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "false")
    assert save(database, similar=similar)
    other = REFERENCE if side == TARGET else TARGET
    issue(database, [mastery(side), mastery(other, "m2")])
    issue(database, [mastery(side)], user="bob")
    app = LearningApplication(database, scope=SCOPE)
    assert app.discard_draft_course(side.course_id) == side.path_id
    assert app.get_course(side.course_id) is None
    assert app.load(side.path_id) is None
    assert pair_count(database) == 0
    assert lookup(database) is None
    assert lookup(database, "m2") == mastery(other, "m2")
    assert lookup(database, user="bob") == mastery(side)
    traced_queries.clear()
    app.delete(side.path_id)
    assert not any("FROM condition_pairs" in sql for sql in traced_queries)
    assert not any("DELETE FROM turn_record_refs" in sql for sql in traced_queries)


@pytest.mark.parametrize("table", ["condition_pairs", "turn_record_refs"])
def test_discard_cleanup_failure_rolls_back_course_and_path(database, table):
    assert save(database, similar=False)
    pointer = mastery(REFERENCE, single=True)
    issue(database, [pointer])
    app = LearningApplication(database, scope=SCOPE)
    course = app.get_course(REFERENCE.course_id)
    progress = app.load(REFERENCE.path_id)
    with database.connect() as conn:
        conn.execute(
            f"""CREATE TRIGGER reject_discard_cleanup BEFORE DELETE ON {table}
                BEGIN SELECT RAISE(ABORT,'synthetic discard cleanup failure'); END"""
        )
    with pytest.raises(sqlite3.IntegrityError, match="synthetic discard cleanup failure"):
        app.discard_draft_course(REFERENCE.course_id)
    assert app.get_course(REFERENCE.course_id) == course
    assert app.load(REFERENCE.path_id) == progress
    assert pair_count(database) == 1
    assert lookup(database) == pointer


@pytest.mark.parametrize("caller_transaction", [True, False])
@pytest.mark.parametrize("fail_cleanup", [True, False])
def test_failed_turn_joins_or_owns_atomic_transaction(database, caller_transaction, fail_cleanup):
    assert save(database)
    pointer = mastery(REFERENCE, single=True)
    issue(database, [pointer])
    with database.connect() as conn:
        conn.execute(
            """INSERT INTO tm_turn_records
               (session_id,turn_id,path_id,created_at) VALUES ('chat','turn',?,1)""",
            (REFERENCE.path_id,),
        )
        if fail_cleanup:
            conn.execute(
                """CREATE TRIGGER reject_failed_turn_cleanup BEFORE DELETE ON turn_record_refs
                   BEGIN SELECT RAISE(ABORT,'synthetic failed turn cleanup failure'); END"""
            )
        if caller_transaction:
            conn.execute("BEGIN IMMEDIATE")
        if fail_cleanup:
            with pytest.raises(sqlite3.IntegrityError, match="synthetic failed turn cleanup"):
                LearningDataStore.void_failed_turn(
                    conn, turn_id="turn", status="failed", user_id="alice", workspace_id=""
                )
        else:
            LearningDataStore.void_failed_turn(
                conn, turn_id="turn", status="cancelled", user_id="alice", workspace_id=""
            )
            assert conn.execute("SELECT count(*) FROM condition_pairs").fetchone()[0] == 0
            assert conn.execute("SELECT count(*) FROM turn_record_refs").fetchone()[0] == 0
        # Borrowed transactions stay open: only their owner decides commit/rollback.
        assert conn.in_transaction is caller_transaction
        if caller_transaction:
            conn.rollback()

    retained = caller_transaction or fail_cleanup
    assert pair_count(database) == int(retained)
    assert lookup(database) == (pointer if retained else None)
    with database.connect(read_only=True) as conn:
        assert conn.execute("SELECT count(*) FROM point_learning_records").fetchone()[0] == int(
            retained
        )
        assert conn.execute(
            "SELECT ingest_error FROM tm_turn_records WHERE turn_id='turn'"
        ).fetchone()[0] == ("" if retained else "turn_cancelled")
