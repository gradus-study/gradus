"""Real SQLite decisions, current outlines and surviving synthetic evidence."""

import json
import sqlite3

from pydantic import ValidationError
import pytest

from deeptutor.learning.condition_pair_repository import ConditionPairRepository, ConditionRef
from deeptutor.learning.db import LearningDatabase
from deeptutor.learning.models import KnowledgePoint, LearningModule, LearningProgress


def endpoint(course="target", *, point="point", condition="1", version="v1"):
    return ConditionRef(
        course_id=course,
        path_id=f"path-{course}",
        kp_id=point,
        conditions_version=version,
        condition_id=condition,
    )


TARGET = endpoint()
REFERENCE = endpoint("reference")


def seed_course(db, ref, *, user="alice"):
    progress = LearningProgress(
        book_id=ref.path_id,
        modules=[
            LearningModule(
                id="module",
                name="Synthetic module",
                order=0,
                knowledge_points=[
                    KnowledgePoint(
                        id=ref.kp_id,
                        module_id="module",
                        name=f"Synthetic {ref.course_id}",
                        type="concept",
                        objective_conditions=["Explain a synthetic rule", "Apply the rule"],
                        objective_conditions_status="ok",
                        objective_conditions_version=ref.conditions_version,
                    )
                ],
            )
        ],
    )
    with db.transaction() as conn:
        conn.execute(
            """INSERT INTO mastery_paths
               (path_id,state_json,revision,created_at,updated_at) VALUES (?,?,1,1,1)""",
            (ref.path_id, progress.model_dump_json()),
        )
        conn.execute(
            """INSERT INTO tm_courses
               (course_id,user_id,discipline,canonical_name,name_key,path_id,created_at,updated_at)
               VALUES (?,?,'synthetic',?,?,?,1,1)""",
            (ref.course_id, user, f"Course {ref.course_id}", ref.course_id, ref.path_id),
        )


def seed_evidence(
    db,
    ref=REFERENCE,
    *,
    user="alice",
    turn="turn",
    result="met",
    independent="independent",
    at=1.0,
    date="2026-01-01",
):
    with db.transaction() as conn:
        conn.execute(
            """INSERT INTO point_learning_records
               (entry_key,user_id,workspace_id,course_id,path_id,kp_id,entry_type,
                session_id,turn_id,source_ref,answer_ref,origin,occurred_at,created_at)
               VALUES (?,?,'',?,?,?,'answer','chat',?,?,'answer','grading',?,?)""",
            (
                f"{ref.course_id}-{turn}",
                user,
                ref.course_id,
                ref.path_id,
                ref.kp_id,
                turn,
                turn,
                at,
                at,
            ),
        )
        conn.execute(
            """INSERT INTO condition_records
               (user_id,workspace_id,knowledge_point_id,conditions_version,condition_number,
                condition_text,result,independent,learner_quote,evidence_description,
                session_id,turn_id,turn_date,turn_at,assessed_at,next_check)
               VALUES (?,'',?,?,?,'Explain a synthetic rule',?,?,'Synthetic quote',
                       'Synthetic evidence','chat',?,?,?,?, 'Try again')""",
            (
                user,
                ref.kp_id,
                ref.conditions_version,
                ref.condition_id,
                result,
                independent,
                turn,
                date,
                at,
                at,
            ),
        )


@pytest.fixture
def database(tmp_path):
    db = LearningDatabase(tmp_path / "academic")
    seed_course(db, TARGET)
    seed_course(db, REFERENCE)
    seed_evidence(db)
    return db


def save(db, *, user="alice", target=TARGET, reference=REFERENCE, similar=True, now=1.0):
    with db.transaction() as conn:
        return ConditionPairRepository(conn).save_decision(
            user_id=user, target=target, reference=reference, is_similar=similar, now=now
        )


def related(db, *, user="alice", target=TARGET):
    with db.connect(read_only=True) as conn:
        changes = conn.total_changes
        result = ConditionPairRepository(conn).list_related(
            user_id=user, course_id=target.course_id, path_id=target.path_id, kp_id=target.kp_id
        )
        assert conn.total_changes == changes
        return result


def change_point(db, ref=REFERENCE, **changes):
    with db.transaction() as conn:
        state = json.loads(
            conn.execute(
                "SELECT state_json FROM mastery_paths WHERE path_id=?", (ref.path_id,)
            ).fetchone()[0]
        )
        state["modules"][0]["knowledge_points"][0].update(changes)
        conn.execute(
            "UPDATE mastery_paths SET state_json=? WHERE path_id=?",
            (json.dumps(state), ref.path_id),
        )


def test_schema_does_not_backfill_and_reads_do_not_create_decisions(database):
    assert related(database) == []
    with database.connect(read_only=True) as conn:
        assert conn.execute("SELECT count(*) FROM condition_pairs").fetchone()[0] == 0
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(condition_pairs)")}
        assert "workspace_id" not in columns
        assert "condition_text" not in columns


def test_reopen_returns_reference_only_without_changing_target_mastery(database):
    with database.connect() as conn:
        before = list(conn.iterdump())
    assert save(database)
    reopened = LearningDatabase(database.db_path.parent)
    items = related(reopened)
    assert len(items) == 1
    item = items[0]
    assert item.target == TARGET
    assert item.reference == REFERENCE
    assert item.is_reference_only is True
    assert item.course_name == "Course reference"
    assert item.knowledge_point_name == "Synthetic reference"
    assert item.condition_text == "Explain a synthetic rule"
    assert (item.attainment, item.evidence_count, item.last_date) == (
        "met_independently",
        1,
        "2026-01-01",
    )
    with database.connect() as conn:
        after = list(conn.iterdump())
    # Only the newly recorded decision may differ, not mastery, evidence or outlines.
    assert [line for line in before if not line.startswith('INSERT INTO "condition_pairs"')] == [
        line for line in after if not line.startswith('INSERT INTO "condition_pairs"')
    ]


@pytest.mark.parametrize("similar", [True, False])
def test_both_first_events_share_persistent_dedup_including_negative_decisions(database, similar):
    assert save(database, similar=similar)
    reopened = LearningDatabase(database.db_path.parent)
    with reopened.connect(read_only=True) as conn:
        repo = ConditionPairRepository(conn)
        assert repo.has_decision(user_id="alice", target=TARGET, reference=REFERENCE)
        assert not repo.has_decision(user_id="alice", target=REFERENCE, reference=TARGET)
        assert not repo.has_decision(user_id="bob", target=TARGET, reference=REFERENCE)
    assert not save(reopened, similar=not similar, now=2.0)
    assert len(related(reopened)) == int(similar)
    with reopened.connect() as conn:
        assert conn.execute("SELECT count(*) FROM condition_pairs").fetchone()[0] == 1


def test_reverse_pair_is_separate_and_needs_its_own_reference_evidence(database):
    assert save(database)
    # The existing reference -> target direction must not be inferred.
    assert related(database, target=REFERENCE) == []
    assert not save(database, target=REFERENCE, reference=TARGET)
    seed_evidence(database, TARGET, turn="target-turn")
    assert save(database, target=REFERENCE, reference=TARGET)
    assert related(database, target=REFERENCE)[0].reference == TARGET


def test_actual_other_student_cannot_read_or_pair_either_endpoint(database):
    foreign = endpoint("bob-course")
    seed_course(database, foreign, user="bob")
    seed_evidence(database, foreign, user="bob", turn="bob-turn")
    assert save(database)
    assert related(database, user="bob") == []
    assert not save(database, user="bob")
    assert not save(database, reference=foreign)
    assert not save(database, target=foreign)
    assert not save(database, user="bob", target=foreign, reference=REFERENCE)
    own_reference = endpoint("bob-reference")
    seed_course(database, own_reference, user="bob")
    seed_evidence(database, own_reference, user="bob", turn="bob-reference-turn")
    assert save(database, user="bob", target=foreign, reference=own_reference)
    assert len(related(database, user="bob", target=foreign)) == 1
    assert related(database, target=foreign) == []


@pytest.mark.parametrize("side", [TARGET, REFERENCE])
def test_read_rechecks_both_course_owners_after_decision(database, side):
    assert save(database)
    with database.transaction() as conn:
        conn.execute("UPDATE tm_courses SET user_id='bob' WHERE course_id=?", (side.course_id,))
    assert related(database) == []


def test_same_course_is_rejected_even_for_distinct_conditions(database):
    seed_evidence(database, TARGET, turn="target-turn")
    assert not save(database, reference=TARGET)
    second = TARGET.model_copy(update={"condition_id": "2"})
    seed_evidence(database, second, turn="second")
    assert not save(database, reference=second)
    assert related(database) == []


@pytest.mark.parametrize("side", [TARGET, REFERENCE])
@pytest.mark.parametrize(
    "changes",
    [
        {"objective_conditions_version": "v2"},
        {"objective_conditions": []},
        {"objective_conditions_status": "needs_rewrite"},
        {"id": "replaced-point"},
    ],
)
def test_changed_version_missing_condition_or_removed_point_invalidates_both_sides(
    database, side, changes
):
    assert save(database)
    change_point(database, side, **changes)
    assert related(database) == []
    assert not save(database)


@pytest.mark.parametrize("side", [TARGET, REFERENCE])
def test_removed_course_invalidates_either_endpoint(database, side):
    assert save(database)
    with database.transaction() as conn:
        conn.execute("DELETE FROM tm_courses WHERE course_id=?", (side.course_id,))
    assert related(database) == []
    assert not save(database)


@pytest.mark.parametrize(
    "field", ["course_id", "path_id", "kp_id", "conditions_version", "condition_id"]
)
@pytest.mark.parametrize("side", ["target", "reference"])
def test_invented_or_stale_identity_cannot_be_saved(database, side, field):
    ref = TARGET if side == "target" else REFERENCE
    assert not save(database, **{side: ref.model_copy(update={field: "missing"})})


@pytest.mark.parametrize("source", ["condition_records", "point_learning_records"])
def test_last_live_evidence_removed_hides_pair_but_does_not_rejudge(database, source):
    assert save(database)
    with database.transaction() as conn:
        conn.execute(f"DELETE FROM {source}")
    assert related(database) == []
    assert not save(database)
    with database.connect(read_only=True) as conn:
        assert ConditionPairRepository(conn).has_decision(
            user_id="alice", target=TARGET, reference=REFERENCE
        )


@pytest.mark.parametrize(
    "table,assignment",
    [
        ("condition_records", "user_id='bob'"),
        ("condition_records", "conditions_version='old'"),
        ("condition_records", "condition_number='2'"),
        ("point_learning_records", "user_id='bob'"),
        ("point_learning_records", "course_id='target'"),
        ("point_learning_records", "path_id='path-target'"),
        ("point_learning_records", "turn_id='different'"),
    ],
)
def test_unrelated_evidence_never_supports_a_pair(database, table, assignment):
    with database.transaction() as conn:
        conn.execute(f"UPDATE {table} SET {assignment}")
    assert not save(database)
    assert related(database) == []


def test_kept_mastery_and_self_report_without_evidence_are_not_references(database):
    with database.transaction() as conn:
        conn.execute("DELETE FROM condition_records")
        conn.execute(
            """INSERT INTO condition_mastery_states
               (user_id,workspace_id,knowledge_point_id,conditions_version,
                mastery,synthesis_json,updated_at)
               VALUES ('alice','','point','v1','mastered','{}',1)"""
        )
        conn.execute(
            """INSERT INTO student_condition_self_reports
               (user_id,workspace_id,knowledge_point_id,condition_number,learner_quote,
                session_id,turn_id,reported_at)
               VALUES ('alice','','point','1','I can do this','chat','turn',1)"""
        )
    assert not save(database)
    assert related(database) == []


def test_counts_dates_and_attainment_follow_surviving_evidence(database):
    assert save(database)
    seed_evidence(
        database, turn="later", result="not_met", independent=None, at=2.0, date="2026-01-02"
    )
    item = related(database)[0]
    assert (item.attainment, item.evidence_count, item.last_date) == ("not_met", 2, "2026-01-02")
    with database.transaction() as conn:
        conn.execute("DELETE FROM condition_records WHERE turn_id='later'")
    item = related(database)[0]
    assert (item.attainment, item.evidence_count, item.last_date) == (
        "met_independently",
        1,
        "2026-01-01",
    )


def test_prompted_met_is_reference_not_independent_mastery(database):
    with database.transaction() as conn:
        conn.execute("UPDATE condition_records SET independent='prompted'")
    assert save(database)
    assert related(database)[0].attainment == "met_with_help"


def test_limit_is_three_total_and_invalid_recent_pairs_do_not_starve_results(database):
    refs = []
    for index in range(6):
        ref = endpoint(f"reference-{index}")
        seed_course(database, ref)
        seed_evidence(database, ref, turn=f"turn-{index}")
        target = TARGET.model_copy(update={"condition_id": str(1 + index % 2)})
        assert save(database, target=target, reference=ref, now=float(index))
        refs.append(ref)
    change_point(database, refs[5], objective_conditions_version="v2")
    with database.transaction() as conn:
        conn.execute("DELETE FROM point_learning_records WHERE course_id='reference-4'")
    assert [item.reference for item in related(database)] == refs[1:4][::-1]


def test_repeated_reference_cannot_crowd_out_other_reference_conditions(database):
    change_point(database, TARGET, objective_conditions=["First", "Second", "Third"])
    other = endpoint("other")
    seed_course(database, other)
    seed_evidence(database, other, turn="other")
    second_condition = REFERENCE.model_copy(update={"condition_id": "2"})
    seed_evidence(database, second_condition, turn="second-condition")
    assert save(database, reference=other, now=0.0)
    assert save(database, reference=second_condition, now=0.5)
    for number in range(1, 4):
        assert save(
            database,
            target=endpoint(condition=str(number)),
            reference=REFERENCE,
            now=float(number),
        )
    items = related(database)
    assert [item.reference for item in items] == [REFERENCE, second_condition, other]
    assert items[0].target.condition_id == "3"


def test_new_versions_have_new_keys_and_only_current_version_returns(database):
    assert save(database)
    for ref in (TARGET, REFERENCE):
        change_point(database, ref, objective_conditions_version="v2")
    new_target = TARGET.model_copy(update={"conditions_version": "v2"})
    new_reference = REFERENCE.model_copy(update={"conditions_version": "v2"})
    assert related(database) == []
    seed_evidence(database, new_reference, turn="v2")
    with database.connect(read_only=True) as conn:
        assert not ConditionPairRepository(conn).has_decision(
            user_id="alice", target=new_target, reference=new_reference
        )
    assert save(database, target=new_target, reference=new_reference)
    assert related(database)[0].reference == new_reference


def test_write_requires_transaction_and_caller_rollback_is_atomic(database):
    with database.connect() as conn:
        with pytest.raises(RuntimeError, match="caller-owned transaction"):
            ConditionPairRepository(conn).save_decision(
                user_id="alice", target=TARGET, reference=REFERENCE, is_similar=True, now=1.0
            )
    with pytest.raises(ValueError, match="abort"):
        with database.transaction() as conn:
            assert ConditionPairRepository(conn).save_decision(
                user_id="alice", target=TARGET, reference=REFERENCE, is_similar=True, now=1.0
            )
            raise ValueError("abort")
    assert related(database) == []
    assert save(database)
    with database.connect(read_only=True) as conn:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM condition_pairs")


@pytest.mark.parametrize("now", [float("nan"), float("inf"), -float("inf")])
def test_nonfinite_decision_time_rejected(database, now):
    with pytest.raises(ValueError, match="finite"):
        save(database, now=now)


def test_condition_identity_is_strict_and_cannot_add_unversioned_fields():
    with pytest.raises(ValidationError):
        ConditionRef(**{**TARGET.model_dump(), "condition_id": 1})
    with pytest.raises(ValidationError):
        ConditionRef(**{**TARGET.model_dump(), "conditions_version": ""})
    with pytest.raises(ValidationError):
        ConditionRef(**TARGET.model_dump(), workspace_id="legacy")


def test_existing_database_gains_empty_table_idempotently_without_backfill(database):
    with database.transaction() as conn:
        conn.execute("DROP TABLE condition_pairs")
    database._initialized = False
    reopened = LearningDatabase(database.db_path.parent)
    assert related(reopened) == []
    assert save(reopened)
    reopened._initialized = False
    again = LearningDatabase(database.db_path.parent)
    assert related(again)[0].reference == REFERENCE


def test_database_failure_propagates_and_rolls_back_prior_decision(database):
    with database.connect() as conn:
        conn.execute(
            """CREATE TRIGGER reject_second BEFORE INSERT ON condition_pairs
               WHEN NEW.target_condition_id='2'
               BEGIN SELECT RAISE(ABORT, 'synthetic write failure'); END"""
        )
    with pytest.raises(sqlite3.IntegrityError, match="synthetic write failure"):
        with database.transaction() as conn:
            repo = ConditionPairRepository(conn)
            assert repo.save_decision(
                user_id="alice", target=TARGET, reference=REFERENCE, is_similar=True, now=1.0
            )
            repo.save_decision(
                user_id="alice",
                target=endpoint(condition="2"),
                reference=REFERENCE,
                is_similar=True,
                now=1.0,
            )
    assert related(database) == []
