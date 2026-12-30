"""Source mutations physically revoke stale records without erasing other sources."""

import sqlite3

import pytest

from deeptutor.learning.application import LearningApplication
from deeptutor.learning.condition_pair_repository import ConditionPairRepository
from deeptutor.learning.condition_store import ConditionRecordStore
from deeptutor.learning.models import LearningModule
from deeptutor.learning.objective_conditions import ObjectiveConditions
from deeptutor.learning.path_repository import PathRepository
from deeptutor.learning.record_cleanup import RecordCleanup
from deeptutor.learning.trait_store import TraitStore
from deeptutor.learning.turn_record_repository import TurnRecordRef, TurnRecordRepository
from deeptutor.services.session.deletion_outbox import deleted_event
from deeptutor.services.session.events import SessionScope, TurnVoided
from tests.learning.test_condition_pair_repository import (
    REFERENCE,
    TARGET,
    endpoint,
    related,
    save,
    seed_course,
    seed_evidence,
)
from tests.learning.test_condition_pair_repository import (
    database as database,
)
from tests.learning.test_trait_store import draft, observation

SCOPE = SessionScope("alice", "")


def mastery(ref, number="m1", *, single=False):
    return TurnRecordRef(
        ref=number,
        kind="mastery",
        path_id=ref.path_id,
        kp_id=ref.kp_id,
        conditions_version=ref.conditions_version,
        condition_id=ref.condition_id if single else None,
    )


def issue(database, entries, *, user="alice", session="issued", turn="issued-turn"):
    with database.transaction() as conn:
        TurnRecordRepository(conn).replace(
            user_id=user,
            session_id=session,
            turn_id=turn,
            entries=entries,
            now=1.0,
            expires_at=100.0,
        )


def lookup(database, ref="m1", *, user="alice", session="issued", turn="issued-turn"):
    with database.connect(read_only=True) as conn:
        return TurnRecordRepository(conn).lookup(
            user_id=user, session_id=session, turn_id=turn, ref=ref, now=2.0
        )


def pair_count(database, user="alice"):
    with database.connect(read_only=True) as conn:
        return conn.execute(
            "SELECT count(*) FROM condition_pairs WHERE user_id=?", (user,)
        ).fetchone()[0]


def remove_source(database, action, session, turn):
    app = LearningApplication(database, scope=SCOPE)
    if action == "turn":
        app.void_turn(
            TurnVoided(
                event_id=f"void-{session}-{turn}",
                user_id="alice",
                workspace_id="",
                session_id=session,
                occurred_at="2026-01-01T00:00:03Z",
                turn_ids=(turn,),
            )
        )
    elif action == "session":
        app.apply_session_deletion(deleted_event(SCOPE, session))
    else:
        records = ConditionRecordStore(database, scope=SCOPE)
        if action == "condition_turn":
            records.delete_turns(session, [turn])
        else:
            records.delete_session(session)


@pytest.mark.parametrize("side", [TARGET, REFERENCE])
@pytest.mark.parametrize("mutation", ["version", "point"])
@pytest.mark.parametrize("entry", ["save", "transaction"])
def test_outline_changes_physically_remove_both_directions_and_only_invalid_refs(
    database, monkeypatch, side, mutation, entry
):
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "false")
    seed_evidence(database, TARGET, turn="target-evidence")
    assert save(database)
    assert save(database, target=REFERENCE, reference=TARGET, similar=False)
    other = REFERENCE if side == TARGET else TARGET
    issue(database, [mastery(side), mastery(other, "m2")])
    issue(database, [mastery(side)], user="bob")
    app = LearningApplication(database, scope=SCOPE)

    def change(progress):
        if mutation == "version":
            progress.modules[0].knowledge_points[0].objective_conditions_version = "v2"
        else:
            progress.modules[0].knowledge_points.clear()

    if entry == "save":
        progress = app.load(side.path_id)
        change(progress)
        app.save(progress)
    else:
        with app.transaction(side.path_id) as tx:
            change(tx.progress)
            tx.touch()
    assert pair_count(database) == 0
    assert lookup(database) is None
    assert lookup(database, "m2") == mastery(other, "m2")
    assert lookup(database, user="bob") == mastery(side)


@pytest.mark.parametrize("action", ["turn", "session", "condition_turn", "condition_session"])
@pytest.mark.parametrize("similar", [True, False])
def test_delete_one_source_preserves_pair_last_source_removes_it_and_keeps_mastery(
    database, monkeypatch, action, similar
):
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "false")
    seed_evidence(database, turn="second", at=2.0)
    with database.transaction() as conn:
        for table in ("condition_records", "point_learning_records"):
            conn.execute(f"UPDATE {table} SET session_id='other-chat' WHERE turn_id='second'")
        conn.execute(
            """INSERT INTO condition_mastery_states
               (user_id,workspace_id,knowledge_point_id,conditions_version,
                mastery,synthesis_json,updated_at)
               VALUES ('alice','','point','v1','mastered','{}',1)"""
        )
    assert save(database, similar=similar)
    entries = [
        mastery(REFERENCE),
        mastery(REFERENCE, "m2", single=True),
        TurnRecordRef(ref="c1", kind="conversation", source_session_id="chat"),
        TurnRecordRef(ref="c2", kind="conversation", source_session_id="other-chat"),
    ]
    issue(database, entries)
    issue(database, [mastery(REFERENCE)], session="chat", turn="turn")
    issue(database, [mastery(REFERENCE)], session="chat", turn="kept")
    issue(database, [mastery(REFERENCE)], user="bob", session="chat", turn="turn")
    remove_source(database, action, "chat", "turn")
    assert pair_count(database) == 1
    assert len(related(database)) == int(similar)
    assert lookup(database, "m2") == entries[1]
    assert lookup(database, "c2") == entries[3]
    assert lookup(database, session="chat", turn="turn") is None
    if action.endswith("session"):
        assert lookup(database, "c1") is None
        assert lookup(database, session="chat", turn="kept") is None
    else:
        assert lookup(database, "c1") == entries[2]
        assert lookup(database, session="chat", turn="kept") == mastery(REFERENCE)
    assert lookup(database, user="bob", session="chat", turn="turn") == mastery(REFERENCE)
    remove_source(database, action, "other-chat", "second")
    assert pair_count(database) == 0
    assert lookup(database, "m2") is None
    assert lookup(database) == entries[0]
    assert (
        ConditionRecordStore(database, scope=SCOPE).read_mastery("point", "v1").mastery
        == "mastered"
    )
    remove_source(database, action, "other-chat", "second")
    assert pair_count(database) == 0


def test_deleting_target_evidence_does_not_delete_a_supported_reference_pair(database):
    seed_evidence(database, TARGET, turn="target-turn")
    assert save(database)
    remove_source(database, "turn", "chat", "target-turn")
    assert pair_count(database) == 1
    assert related(database)[0].reference == REFERENCE


@pytest.mark.parametrize("entry", ["first_write", "rewrite"])
@pytest.mark.asyncio
async def test_actual_condition_commit_cleans_old_version_without_deleting_old_evidence(
    database, monkeypatch, entry
):
    assert save(database)
    issue(database, [mastery(REFERENCE), mastery(TARGET, "m2")])
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "true")
    app = LearningApplication(database, scope=SCOPE)
    if entry == "first_write":
        # A persisted earlier decision must not survive a later successful condition write.
        with database.transaction() as conn:
            conn.execute(
                """UPDATE mastery_paths SET state_json=json_set(
                   state_json,'$.modules[0].knowledge_points[0].objective_conditions',json('[]'))
                   WHERE path_id=?""",
                (REFERENCE.path_id,),
            )

    async def write(point, **kwargs):
        point.objective_conditions = ["A new synthetic condition"]
        point.objective_conditions_version = "v2"
        point.objective_conditions_status = "ok"
        return "ok"

    monkeypatch.setattr(ObjectiveConditions, "write", write)
    if entry == "first_write":
        await app._write_point_conditions(REFERENCE.path_id, REFERENCE.kp_id, "v1")
    else:
        result = await app.rewrite_point_conditions(
            REFERENCE.path_id,
            REFERENCE.kp_id,
            "Use the new synthetic objective",
            expected_revision=1,
        )
        assert result["status"] == "ok"
    assert pair_count(database) == 0
    assert lookup(database) is None
    assert lookup(database, "m2") == mastery(TARGET, "m2")
    with database.connect(read_only=True) as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM condition_records WHERE conditions_version='v1'"
            ).fetchone()[0]
            == 1
        )


def test_last_temporary_point_source_removes_point_and_its_issued_number(database, monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "false")
    app = LearningApplication(database, scope=SCOPE)
    point = (
        app.load(TARGET.path_id)
        .modules[0]
        .knowledge_points[0]
        .model_copy(update={"id": "temporary"})
    )
    with database.transaction() as conn:
        paths = PathRepository(conn)
        hidden_path = paths.ensure_off_course(user_id="alice", workspace_id="", now=1.0)
        progress = paths.load(hidden_path, project=False)
        progress.modules = [
            LearningModule(id="module", name="Hidden", order=0, knowledge_points=[point])
        ]
        paths.save(progress, expected_revision=progress.version, now=2.0)
        conn.execute(
            """INSERT INTO point_learning_records
               (entry_key,user_id,workspace_id,course_id,path_id,kp_id,entry_type,
                session_id,turn_id,source_ref,answer_ref,origin,occurred_at,created_at)
               VALUES ('hidden','alice','','target',?,'temporary','answer',
                       'hidden-chat','hidden-turn','hidden','answer','grading',1,1)""",
            (hidden_path,),
        )
    hidden = endpoint().model_copy(update={"path_id": hidden_path, "kp_id": "temporary"})
    issue(database, [mastery(hidden), mastery(TARGET, "m2")])
    remove_source(database, "turn", "hidden-chat", "hidden-turn")
    assert lookup(database) is None
    assert lookup(database, "m2") == mastery(TARGET, "m2")
    with database.connect(read_only=True) as conn:
        progress = PathRepository(conn).load(hidden_path, project=False)
        assert all(not module.knowledge_points for module in progress.modules)


def test_deleting_an_unowned_path_physically_revokes_its_point_number(database):
    app = LearningApplication(database, scope=SCOPE)
    with app.transaction("scratch", create=True) as tx:
        point = app.load(TARGET.path_id).modules[0].knowledge_points[0]
        tx.progress.modules = [
            LearningModule(id="module", name="Scratch", order=0, knowledge_points=[point])
        ]
        tx.touch()
    ref = TARGET.model_copy(update={"path_id": "scratch"})
    issue(database, [mastery(ref), mastery(TARGET, "m2")])
    app.delete("scratch")
    assert lookup(database) is None
    assert lookup(database, "m2") == mastery(TARGET, "m2")


def test_deleting_one_condition_does_not_revoke_other_condition_or_other_student(database):
    second = REFERENCE.model_copy(update={"condition_id": "2"})
    seed_evidence(database, second, turn="second")
    assert save(database)
    assert save(database, reference=second)
    own = endpoint("bob-target")
    reference = endpoint("bob-reference")
    seed_course(database, own, user="bob")
    seed_course(database, reference, user="bob")
    seed_evidence(database, reference, user="bob", turn="turn")
    assert save(database, user="bob", target=own, reference=reference)
    issue(database, [mastery(REFERENCE, single=True), mastery(second, "m2", single=True)])
    remove_source(database, "turn", "chat", "turn")
    assert pair_count(database) == 1
    assert related(database)[0].reference == second
    assert lookup(database) is None
    assert lookup(database, "m2") == mastery(second, "m2", single=True)
    assert pair_count(database, "bob") == 1


@pytest.mark.parametrize("action", ["turn", "session", "alternative"])
def test_actual_trait_deletion_revokes_old_number_but_surviving_trait_is_readable(
    database, monkeypatch, action
):
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "false")
    traits = TraitStore(database, scope=SCOPE)
    original = traits.create(
        draft(
            observation("chat", turn_ids=["turn"], quote_turn_id="turn"),
            observation(
                "other-chat", "support_worked", turn_ids=["second"], quote_turn_id="second"
            ),
        ),
        now=1.0,
    )
    other = traits.create(draft(observation("unrelated")), now=1.0)
    pointer = TurnRecordRef(ref="t1", kind="trait", trait_id=original["id"])
    safe = TurnRecordRef(ref="t2", kind="trait", trait_id=other["id"])
    issue(database, [pointer, safe])
    issue(database, [pointer], user="bob")
    if action == "alternative":
        traits.confirm_alternative(original["id"], 0, now=2.0)
    else:
        remove_source(database, action, "chat", "turn")
        assert traits.read(original["id"])["confidence"] == "weak"
        assert lookup(database, "t1") == pointer
        remove_source(database, action, "other-chat", "second")
    assert traits.read(original["id"]) is None
    assert lookup(database, "t1") is None
    assert lookup(database, "t2") == safe
    assert traits.read(other["id"]) == other
    assert lookup(database, "t1", user="bob") == pointer


@pytest.mark.parametrize("table", ["condition_pairs", "turn_record_refs"])
def test_cleanup_failure_rolls_back_source_deletion_and_revocation(database, table):
    assert save(database)
    pointer = mastery(REFERENCE, single=True)
    issue(database, [pointer])
    with database.connect() as conn:
        conn.execute(
            f"""CREATE TRIGGER reject_cleanup BEFORE DELETE ON {table}
                BEGIN SELECT RAISE(ABORT,'synthetic cleanup failure'); END"""
        )
    with pytest.raises(sqlite3.IntegrityError, match="synthetic cleanup failure"):
        remove_source(database, "turn", "chat", "turn")
    assert pair_count(database) == 1
    assert lookup(database) == pointer
    assert related(database)[0].evidence_count == 1
    with database.connect(read_only=True) as conn:
        assert conn.execute("SELECT count(*) FROM point_learning_records").fetchone()[0] == 1


def test_cleanup_repositories_require_a_transaction_and_noop_repeatedly(database):
    with database.connect() as conn:
        operations = [
            lambda: RecordCleanup(conn).prune_sources(user_id="alice"),
            lambda: ConditionPairRepository(conn).prune_invalid(user_id="alice"),
            lambda: TurnRecordRepository(conn).prune_mastery(user_id="alice"),
            lambda: TurnRecordRepository(conn).prune_traits(user_id="alice"),
            lambda: TurnRecordRepository(conn).revoke_turns(
                user_id="alice", session_id="missing", turn_ids=[]
            ),
            lambda: TurnRecordRepository(conn).revoke_session(
                user_id="alice", session_id="missing"
            ),
        ]
        for operation in operations:
            with pytest.raises(RuntimeError, match="caller-owned transaction"):
                operation()
    with database.transaction() as conn:
        for _ in range(2):
            RecordCleanup(conn).prune_sources(user_id="alice")
            assert ConditionPairRepository(conn).prune_invalid(user_id="alice") == 0
            assert TurnRecordRepository(conn).prune_mastery(user_id="alice") == 0
            assert TurnRecordRepository(conn).prune_traits(user_id="alice") == 0
