"""Student removals persist, fence only the named evidence and leave mastery intact."""

from dataclasses import replace
import sqlite3

import pytest

from deeptutor.learning.condition_store import ConditionRecordStore
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from deeptutor.learning.trait_store import TraitEvidenceInput, TraitStore
from deeptutor.learning.turn_record_repository import TurnRecordRef, TurnRecordRepository
from deeptutor.services.session.events import SessionScope
from tests.learning.test_condition_records import record
from tests.learning.test_mastery_judgement import (  # noqa: F401
    answer,
    criterion,
    judgement_world,
    turn_entry,
    use_answer,
)
from tests.learning.test_record_cleanup import (  # noqa: F401
    REFERENCE,
    database,
    issue,
    lookup,
    mastery,
    pair_count,
    save,
    seed_evidence,
)
from tests.learning.test_trait_store import counterexample, draft, observation


@pytest.fixture
def stores(tmp_path):
    store = LearningStore(tmp_path / "learning", scope=SessionScope("student-a", ""))
    return store, LearningService(store).condition_records, TraitStore(store._db, scope=store.scope)


def judged(conditions, session="s1", turn="t1", at=1):
    rows = [
        record(number, session=session, turn=turn, date="2026-12-01", assessed_at=at)
        for number in ("1", "2")
    ]
    conditions.replace_turn(rows, conditions=("1", "2"))
    return rows


@pytest.mark.parametrize("replacement", ["turn", "condition"])
def test_removed_condition_is_not_restored_by_rejudgement_but_other_evidence_survives(
    stores,
    replacement,
):
    learning, conditions, _ = stores
    rows = judged(conditions)
    judged(conditions, session="s2", turn="t2", at=2)
    state = conditions.read_mastery("kp-synthetic", "v1")
    assert state.mastery == "mastered"
    entry = conditions.student_evidence("kp-synthetic", "v1")[0]
    assert conditions.delete_evidence_by_student(entry["id"])
    assert conditions.read_mastery("kp-synthetic", "v1") == replace(
        state,
        condition_views=conditions.read_mastery("kp-synthetic", "v1").condition_views,
    )
    # Reopen the database: suppression is not a worker-local flag.
    reopened_store = LearningStore(
        learning._db.db_path.parent, scope=learning.scope, initialize=False
    )
    reopened = ConditionRecordStore(reopened_store._db, scope=learning.scope)
    if replacement == "turn":
        reopened.replace_turn(rows, conditions=("1", "2"))
    else:
        reopened.replace_condition(
            rows[0],
            knowledge_point_id="kp-synthetic",
            conditions_version="v1",
            condition_number="1",
            session_id="s1",
            turn_id="t1",
            conditions=("1", "2"),
            now=3,
        )
    saved = reopened.records("kp-synthetic", "v1")
    assert {(r.condition_number, r.session_id, r.turn_id) for r in saved} == {
        ("2", "s1", "t1"),
        ("1", "s2", "t2"),
        ("2", "s2", "t2"),
    }
    assert reopened.read_mastery("kp-synthetic", "v1").mastery == "mastered"
    assert not reopened.delete_evidence_by_student(entry["id"])


def test_same_condition_other_turn_and_new_answer_in_same_conversation_remain_usable(stores):
    _, conditions, _ = stores
    first = judged(conditions)
    other = judged(conditions, turn="t-other", at=2)
    entry = conditions.student_evidence("kp-synthetic", "v1")[0]
    assert conditions.delete_evidence_by_student(entry["id"])
    conditions.replace_turn(other, conditions=("1", "2"))
    judged(conditions, turn="t-new", at=3)
    conditions.replace_turn(first, conditions=("1", "2"))
    assert {(r.condition_number, r.turn_id) for r in conditions.records("kp-synthetic", "v1")} == {
        ("2", "t1"),
        ("1", "t-other"),
        ("2", "t-other"),
        ("1", "t-new"),
        ("2", "t-new"),
    }


@pytest.mark.parametrize(
    "padding",
    [("\n", "\t"), ("\t", "\r\n\t"), ("\v", "\f")],
)
def test_removed_evidence_with_boundary_whitespace_stays_excluded_on_replay(stores, padding):
    _, conditions, _ = stores
    first_padding, second_padding = padding
    original = replace(
        judged(conditions)[0], learner_quote=f"{first_padding}Synthetic answer{first_padding}"
    )
    equivalent = replace(
        original, learner_quote=f"{second_padding}Synthetic answer{second_padding}"
    )
    conditions.replace_turn([original, equivalent], conditions=("1",))
    entry = conditions.student_evidence("kp-synthetic", "v1")[0]

    assert conditions.delete_evidence_by_student(entry["id"])
    assert conditions.records("kp-synthetic", "v1") == []
    conditions.replace_turn([equivalent], conditions=("1",))

    assert conditions.records("kp-synthetic", "v1") == []
    with conditions._database.connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM condition_evidence_exclusions"
        ).fetchone()[0] == 1


def test_condition_removal_does_not_block_another_account_or_point(stores):
    learning, conditions, _ = stores
    rows = judged(conditions)
    entry = conditions.student_evidence("kp-synthetic", "v1")[0]
    foreign = ConditionRecordStore(learning._db, scope=SessionScope("student-b", ""))
    assert not foreign.delete_evidence_by_student(entry["id"])
    assert conditions.delete_evidence_by_student(entry["id"])
    foreign.replace_turn(rows, conditions=("1", "2"))
    assert foreign.records("kp-synthetic", "v1") == rows
    other = replace(rows[0], knowledge_point_id="other-point")
    conditions.replace_turn([other], conditions=("1",))
    assert conditions.records("other-point", "v1") == [other]


def test_deleted_misconception_cannot_return_but_unrelated_one_survives(stores):
    _, conditions, _ = stores
    first, second = judged(conditions)
    conditions.replace_turn(
        [
            replace(first, result="not_met", independent=None, misconception="Wrong idea"),
            replace(second, result="not_met", independent=None, misconception="Unrelated idea"),
        ],
        conditions=("1", "2"),
    )
    entry = conditions.student_evidence("kp-synthetic", "v1")[0]
    assert conditions.delete_evidence_by_student(entry["id"])
    conditions.replace_turn(
        [replace(first, result="not_met", independent=None, misconception="Wrong idea")],
        conditions=("1", "2"),
    )
    assert [r["text"] for r in conditions.open_misconceptions("kp-synthetic", "v1")] == [
        "Unrelated idea",
    ]


def test_trait_removal_is_physical_scoped_replay_safe_and_prunes_issued_refs(stores):
    learning, _, traits = stores
    saved = traits.create(draft(observation()), now=1)
    foreign = TraitStore(learning._db, scope=SessionScope("student-b", ""))
    assert not foreign.delete_by_student(saved["id"], now=2)
    with learning._db.transaction() as conn:
        TurnRecordRepository(conn).replace(
            user_id="student-a",
            session_id="current",
            turn_id="now",
            entries=[TurnRecordRef(ref="t1", kind="trait", trait_id=saved["id"])],
            expires_at=100,
            now=1,
        )
    assert traits.delete_by_student(saved["id"], now=2)
    assert not traits.delete_by_student(saved["id"], now=3)
    assert traits.read(saved["id"]) is None
    assert traits.list_traits() == []
    assert traits.list_removals()[0]["reason"] == "student_deleted"
    with learning._db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM learning_trait_evidence").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM turn_record_refs").fetchone()[0] == 0
    with pytest.raises(ValueError, match="removed this evidence"):
        traits.create(draft(observation()), now=4)
    assert traits.create(draft(observation("new-session")), now=5)["confidence"] == "weak"


def test_trait_evidence_removal_blocks_only_its_source_turn_and_not_unrelated_records(stores):
    learning, _, traits = stores
    saved = traits.create(draft(observation(), observation("s2", "support_worked")), now=1)
    unrelated = traits.create(
        draft(observation(), statement="A different observation about another task."), now=1
    )
    entry = saved["evidence"][0]
    foreign = TraitStore(learning._db, scope=SessionScope("student-b", ""))
    assert not foreign.delete_evidence_by_student(entry["id"], now=2)
    assert traits.delete_evidence_by_student(entry["id"], now=2)
    assert traits.read(saved["id"])["confidence"] == "weak"
    assert traits.read(unrelated["id"]) == unrelated
    reopened = TraitStore(learning._db, scope=learning.scope)
    with pytest.raises(ValueError, match="removed this evidence"):
        reopened.add_support(saved["id"], [TraitEvidenceInput.model_validate(observation())], now=3)
    cross_role = reopened.add_support(
        saved["id"],
        [TraitEvidenceInput.model_validate(observation(role="support_worked"))],
        now=3,
    )
    assert any(
        item["role"] == "support_worked" and item["session_id"] == "session-a"
        for item in cross_role["evidence"]
    )
    new = observation(turn_ids=["new-turn"], quote_turn_id="new-turn")
    updated = reopened.add_support(saved["id"], [TraitEvidenceInput.model_validate(new)], now=4)
    assert updated["confidence"] == "confirmed"
    # Even a new trait id cannot recover the deleted source of this same observation.
    with pytest.raises(ValueError, match="removed this evidence"):
        reopened.create(draft(observation()), now=5)
    assert reopened.create(draft(observation("new-session")), now=6)


def test_deleted_counterexample_cannot_be_reintroduced(stores):
    _, _, traits = stores
    saved = traits.create(draft(observation()), now=1)
    traits.submit_counterexample(saved["id"], [counterexample()], now=2)
    entry = next(e for e in traits.read(saved["id"])["evidence"] if e["role"] == "counterexample")
    assert traits.delete_evidence_by_student(entry["id"], now=3)
    with pytest.raises(ValueError, match="removed this evidence"):
        traits.submit_counterexample(saved["id"], [counterexample()], now=4)
    assert traits.read(saved["id"]) is not None


def test_mixed_trait_sources_keep_new_observation_and_another_account(stores):
    learning, _, traits = stores
    saved = traits.create(draft(observation(), observation("s2", "support_worked")), now=1)
    assert traits.delete_evidence_by_student(saved["evidence"][0]["id"], now=2)
    fresh = observation(turn_ids=["fresh-turn"], quote_turn_id="fresh-turn")
    updated = traits.add_support(
        saved["id"],
        [TraitEvidenceInput.model_validate(item) for item in (observation(), fresh)],
        now=3,
    )
    assert {(item["session_id"], tuple(item["turn_ids"])) for item in updated["evidence"]} == {
        ("s2", ("turn-a", "turn-b")),
        ("session-a", ("fresh-turn",)),
    }
    foreign = TraitStore(learning._db, scope=SessionScope("student-b", ""))
    assert foreign.create(draft(observation()), now=4)["evidence"][0]["turn_ids"] == [
        "turn-a",
        "turn-b",
    ]


def test_shared_misconception_of_another_condition_is_not_removed(stores):
    _, conditions, _ = stores
    rows = [
        replace(
            row,
            result="not_met",
            independent=None,
            misconception="Shared wrong idea",
        )
        for row in judged(conditions)
    ]
    conditions.replace_turn(rows, conditions=("1", "2"))
    entry = conditions.student_evidence("kp-synthetic", "v1")[0]
    assert conditions.delete_evidence_by_student(entry["id"])
    assert [item["text"] for item in conditions.open_misconceptions("kp-synthetic", "v1")] == [
        "Shared wrong idea"
    ]


@pytest.mark.parametrize("similar", [True, False])
def test_student_removal_prunes_pairs_and_single_refs_only_after_last_source(
    database,
    monkeypatch,
    similar,  # noqa: F811
):
    monkeypatch.setenv("DEEPTUTOR_STUDENT_MODEL_ENABLED", "false")
    seed_evidence(database, turn="another-turn", at=2)
    assert save(database, similar=similar)
    issue(database, [mastery(REFERENCE), mastery(REFERENCE, "m2", single=True)])
    conditions = ConditionRecordStore(database, scope=SessionScope("alice", ""))
    entries = conditions.student_evidence(REFERENCE.kp_id, REFERENCE.conditions_version)
    assert conditions.delete_evidence_by_student(entries[0]["id"])
    assert pair_count(database) == 1
    assert lookup(database, "m2") is not None
    assert conditions.delete_evidence_by_student(entries[1]["id"])
    assert pair_count(database) == 0
    assert lookup(database, "m2") is None
    assert lookup(database) == mastery(REFERENCE)


@pytest.mark.asyncio
async def test_real_judge_cannot_recover_deleted_source_but_can_judge_another_turn(
    judgement_world,
    monkeypatch,  # noqa: F811
):
    from deeptutor.learning.earlier_turns import EarlierTurnReader
    from deeptutor.learning.mastery_judgement import MasteryJudge

    world = judgement_world
    first = await world.add_turn("Synthetic independent answer.")
    text = answer(
        *[
            criterion(index, "met", "Synthetic independent answer.", independent=True)
            for index in (1, 2)
        ]
    )
    await use_answer(monkeypatch, text)
    judge = MasteryJudge(world.learning)

    async def judge_turn(turn):
        return await judge.judge_turn(
            path_id=world.course.path_id,
            session_id=turn["session_id"],
            turn_id=turn["id"],
            kp_ids=["list-maximum"],
        )

    await judge_turn(first)
    conditions = world.learning.condition_records
    entry = conditions.student_evidence("list-maximum", "v1")[0]
    assert conditions.delete_evidence_by_student(entry["id"])
    await judge_turn(first)
    assert [
        (row.condition_number, row.turn_id) for row in conditions.records("list-maximum", "v1")
    ] == [("2", first["id"])]
    await world.chat.update_turn_status(first["id"], "completed")
    later = await world.add_turn("Synthetic new independent answer.")
    old = await EarlierTurnReader.read_for_judgement(first["session_id"], first["id"])
    await use_answer(
        monkeypatch,
        answer(
            turn_entry(first, 1, "met", "Synthetic independent answer.", independent=True),
            criterion(2, "met", "Synthetic new independent answer.", independent=True),
        ),
        read_turns={(first["session_id"], first["id"]): old},
    )
    await judge_turn(later)
    assert {
        (row.condition_number, row.turn_id) for row in conditions.records("list-maximum", "v1")
    } == {("2", first["id"]), ("2", later["id"])}
    await use_answer(
        monkeypatch,
        answer(
            criterion(1, "met", "Synthetic new independent answer.", independent=True),
            criterion(2, "met", "Synthetic new independent answer.", independent=True),
        ),
    )
    await judge_turn(later)
    assert {
        (row.condition_number, row.turn_id) for row in conditions.records("list-maximum", "v1")
    } == {("2", first["id"]), ("1", later["id"]), ("2", later["id"])}


def test_removal_failure_rolls_back_evidence_and_suppression(stores, monkeypatch):
    learning, conditions, traits = stores
    rows = judged(conditions)
    entry = conditions.student_evidence("kp-synthetic", "v1")[0]

    def fail(*_args, **_kwargs):
        raise sqlite3.OperationalError("synthetic cleanup failure")

    with monkeypatch.context() as patch:
        patch.setattr(ConditionRecordStore, "_prune_replaced_sources", fail)
        with pytest.raises(sqlite3.OperationalError, match="synthetic cleanup"):
            conditions.delete_evidence_by_student(entry["id"])
    assert conditions.records("kp-synthetic", "v1") == rows
    with learning._db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM condition_evidence_exclusions").fetchone()[0] == 0
    saved = traits.create(draft(observation()), now=1)
    with monkeypatch.context() as patch:
        patch.setattr(TurnRecordRepository, "prune_traits", fail)
        with pytest.raises(sqlite3.OperationalError, match="synthetic cleanup"):
            traits.delete_by_student(saved["id"], now=2)
    assert traits.read(saved["id"]) == saved
    assert traits.list_removals() == []
    with monkeypatch.context() as patch:
        patch.setattr(TraitStore, "_refresh_after_deletion_in", fail)
        with pytest.raises(sqlite3.OperationalError, match="synthetic cleanup"):
            traits.delete_evidence_by_student(saved["evidence"][0]["id"], now=2)
    assert traits.read(saved["id"]) == saved
    with learning._db.connect() as conn:
        assert (
            conn.execute("SELECT COUNT(*) FROM learning_trait_evidence_exclusions").fetchone()[0]
            == 0
        )
