"""Independent observations survive removal and stale summary actions cannot commit."""

from dataclasses import replace

import pytest

from deeptutor.learning.mastery_judgement import JudgementFormatError, MasteryJudge
from deeptutor.learning.trait_store import TraitEvidenceInput
from tests.learning.test_condition_records import record
from tests.learning.test_mastery_judgement import (  # noqa: F401
    answer,
    criterion,
    judgement_world,
    turn_entry,
    use_answer,
)
from tests.learning.test_student_record_removals import judged
from tests.learning.test_student_record_removals import stores as stores
from tests.learning.test_trait_store import counterexample, draft, observation


@pytest.mark.parametrize("method", ["turn", "condition"])
def test_same_turn_same_condition_independent_observation_survives_replay(stores, method):
    _, conditions, _ = stores
    first = judged(conditions)[0]
    second = replace(first, learner_quote="Another independent answer", evidence_description="B")
    conditions.replace_turn([first, second], conditions=("1",))
    deleted = conditions.student_evidence("kp-synthetic", "v1")[0]
    assert conditions.delete_evidence_by_student(deleted["id"])
    rechecked = replace(second, evidence_description="B rechecked", assessed_at=4)
    if method == "turn":
        conditions.replace_turn([first, rechecked], conditions=("1",))
        # A rejected partial replay must not erase B even when B is omitted.
        conditions.replace_turn([first], conditions=("1",))
    else:
        for item in (rechecked, first):
            conditions.replace_condition(
                item,
                knowledge_point_id="kp-synthetic",
                conditions_version="v1",
                condition_number="1",
                session_id="s1",
                turn_id="t1",
                conditions=("1",),
                now=3,
            )
    assert conditions.records("kp-synthetic", "v1") == [rechecked]


def test_partial_replay_cannot_erase_another_condition_using_the_same_quote(stores):
    _, conditions, _ = stores
    first = judged(conditions)[0]
    second = replace(first, learner_quote="Another answer", evidence_description="B")
    unrelated = replace(second, condition_number="2", condition_text="Another condition")
    conditions.replace_turn([first, second, unrelated], conditions=("1", "2"))
    assert conditions.delete_evidence_by_student(
        conditions.student_evidence("kp-synthetic", "v1")[0]["id"]
    )
    rechecked = replace(second, assessed_at=4, evidence_description="B rechecked")
    conditions.replace_turn([first, rechecked], conditions=("1", "2"))
    assert conditions.records("kp-synthetic", "v1") == [unrelated, rechecked]


def test_legacy_duplicate_evidence_is_removed_before_rejudgement(stores):
    learning, conditions, _ = stores
    first = record(
        "1", session="s1", turn="t1", date="2026-12-01", assessed_at=1
    )
    # Reproduce a legacy database containing duplicate rows with the same evidence identity.
    conditions.replace_turn([first], conditions=("1",))
    with learning._db.transaction() as conn:
        conn.execute(
            """INSERT INTO condition_records
               (user_id,workspace_id,knowledge_point_id,conditions_version,condition_number,
                condition_text,result,independent,learner_quote,evidence_description,session_id,
                turn_id,turn_date,turn_at,assessed_at,next_check,misconception)
               SELECT user_id,workspace_id,knowledge_point_id,conditions_version,condition_number,
                      condition_text,result,independent,?, ?,session_id,turn_id,
                      turn_date,turn_at,assessed_at,next_check,misconception
               FROM condition_records WHERE id=?""",
            (
                f"  {first.learner_quote}  ",
                "Legacy duplicate",
                conditions.student_evidence("kp-synthetic", "v1")[0]["id"],
            ),
        )
    duplicates = conditions.student_evidence("kp-synthetic", "v1")
    assert len(duplicates) == 2
    assert conditions.delete_evidence_by_student(duplicates[0]["id"])
    conditions.replace_turn([first], conditions=("1",))
    assert conditions.records("kp-synthetic", "v1") == []


def test_judgement_parser_rejects_duplicate_condition_indices(judgement_world):
    judge = MasteryJudge(judgement_world.learning)
    duplicate = criterion(1, "met", "Synthetic answer.", independent=True)
    with pytest.raises(JudgementFormatError, match="duplicate index"):
        judge._parse_output(
            answer(duplicate, duplicate, criterion(2, "no_evidence")),
            {"list-maximum": 2},
        )


@pytest.mark.parametrize("remaining_contradiction", [False, True])
def test_removed_counterevidence_is_not_counted_in_later_downgrade(stores, remaining_contradiction):
    _, conditions, _ = stores
    judged(conditions)
    judged(conditions, session="s2", turn="t2", at=2)
    assert conditions.read_mastery("kp-synthetic", "v1").mastery == "mastered"
    failure = replace(
        judged(conditions, session="counter-a", turn="a", at=3)[0],
        result="not_met",
        independent=None,
    )
    failures = [failure]
    if remaining_contradiction:
        failures.append(replace(failure, learner_quote="Another failure"))
    conditions.replace_turn(failures, conditions=("1", "2"))
    deleted = next(
        row
        for row in conditions.student_evidence("kp-synthetic", "v1")
        if row["session_id"] == "counter-a"
    )
    assert conditions.delete_evidence_by_student(deleted["id"])
    assert conditions.read_mastery("kp-synthetic", "v1").mastery == "mastered"
    conditions.replace_turn(
        [replace(failure, session_id="counter-b", turn_id="b", turn_at=4, assessed_at=4)],
        conditions=("1", "2"),
    )
    assert conditions.read_mastery("kp-synthetic", "v1").mastery == (
        "partially_mastered" if remaining_contradiction else "mastered"
    )


def test_trait_removal_exclusion_is_role_specific(stores):
    _, _, traits = stores
    saved = traits.create(
        draft(observation(role="support_stuck"), observation(role="support_worked")), now=1
    )
    stuck = next(item for item in saved["evidence"] if item["role"] == "support_stuck")
    assert traits.delete_evidence_by_student(stuck["id"], now=2)
    remaining = traits.read(saved["id"])["evidence"]
    assert [(item["role"], item["learner_quote"]) for item in remaining] == [
        ("support_worked", "I compared the two token collections.")
    ]
    restored = traits.create(draft(observation(role="support_worked")), now=3)
    assert restored["evidence"][0]["role"] == "support_worked"


@pytest.mark.parametrize("remove_whole", [False, True])
def test_removed_trait_source_cannot_return_under_rewording_or_mixed_sources(stores, remove_whole):
    _, _, traits = stores
    saved = traits.create(draft(observation()), now=1)
    if remove_whole:
        assert traits.delete_by_student(saved["id"], now=2)
    else:
        assert traits.delete_evidence_by_student(saved["evidence"][0]["id"], now=2)
    with pytest.raises(ValueError, match="removed this evidence"):
        traits.create(draft(observation(), statement="Reworded hypothesis"), now=3)
    mixed = traits.create(
        draft(
            observation(),
            observation("new-session", "support_worked"),
            statement="Another phrasing",
        ),
        now=4,
    )
    assert [e["session_id"] for e in mixed["evidence"]] == ["new-session"]
    assert mixed["confidence"] == "weak"
    new_turn = observation(turn_ids=["later"], quote_turn_id="later")
    assert traits.create(draft(new_turn), now=5)["evidence"][0]["turn_ids"] == ["later"]
    unrelated = observation(learner_quote="A different observation from the same answer")
    assert traits.create(draft(unrelated), now=6)["evidence"][0]["learner_quote"] == (
        "A different observation from the same answer"
    )


def test_misconceptions_are_normalized_and_follow_accepted_evidence(stores):
    _, conditions, _ = stores
    first = replace(
        judged(conditions)[0],
        result="not_met",
        independent=None,
        misconception="  A synthetic wrong idea  ",
    )
    conditions.replace_turn([first], conditions=("1",))
    assert conditions.records("kp-synthetic", "v1")[0].misconception == "A synthetic wrong idea"
    assert [r["text"] for r in conditions.open_misconceptions("kp-synthetic", "v1")] == [
        "A synthetic wrong idea"
    ]
    assert conditions.delete_evidence_by_student(
        conditions.student_evidence("kp-synthetic", "v1")[0]["id"]
    )
    conditions.replace_turn([first], conditions=("1",))
    assert conditions.open_misconceptions("kp-synthetic", "v1") == []
    conditions.replace_turn(
        [replace(first, session_id="new-source", turn_id="new-turn")], conditions=("1",)
    )
    assert [
        (r["text"], r["session_id"], r["turn_id"])
        for r in conditions.open_misconceptions("kp-synthetic", "v1")
    ] == [("A synthetic wrong idea", "new-source", "new-turn")]


@pytest.mark.asyncio
async def test_rejected_old_judgement_cannot_relabel_misconception_as_current_turn(
    judgement_world, monkeypatch
):
    from deeptutor.learning.earlier_turns import EarlierTurnReader
    from deeptutor.learning.mastery_judgement import MasteryJudge

    world = judgement_world
    old = await world.add_turn("A repeated synthetic short answer.")
    judge = MasteryJudge(world.learning)

    async def run(turn):
        return await judge.judge_turn(
            path_id=world.course.path_id,
            session_id=turn["session_id"],
            turn_id=turn["id"],
            kp_ids=["list-maximum"],
        )

    await use_answer(
        monkeypatch,
        answer(
            criterion(
                1, "not_met", "A repeated synthetic short answer.", misconception="  Wrong idea  "
            ),
            criterion(2, "no_evidence"),
        ),
    )
    await run(old)
    conditions = world.learning.condition_records
    saved = conditions.student_evidence("list-maximum", "v1")
    assert saved[0]["misconception"] == "Wrong idea"
    assert conditions.delete_evidence_by_student(saved[0]["id"])
    await world.chat.update_turn_status(old["id"], "completed")
    current = await world.add_turn("A repeated synthetic short answer.")
    source = await EarlierTurnReader.read_for_judgement(old["session_id"], old["id"])
    await use_answer(
        monkeypatch,
        answer(
            turn_entry(
                old,
                1,
                "not_met",
                "A repeated synthetic short answer.",
                misconception="  Wrong idea  ",
            ),
            criterion(2, "no_evidence"),
        ),
        read_turns={(old["session_id"], old["id"]): source},
    )
    await run(current)
    assert conditions.records("list-maximum", "v1") == []
    assert conditions.open_misconceptions("list-maximum", "v1") == []
    await use_answer(
        monkeypatch,
        answer(
            criterion(
                1, "not_met", "A repeated synthetic short answer.", misconception=" Wrong idea "
            ),
            criterion(2, "no_evidence"),
        ),
    )
    await run(current)
    assert [
        (r["text"], r["session_id"], r["turn_id"])
        for r in conditions.open_misconceptions("list-maximum", "v1")
    ] == [("Wrong idea", current["session_id"], current["id"])]


@pytest.mark.parametrize("action", ["create", "support", "counterexample", "alternative"])
def test_student_deletion_fences_actual_consumed_evidence_inside_every_action(stores, action):
    _, _, traits = stores
    saved = traits.create(draft(observation(), observation("s2", "support_worked")), now=1)
    consumed = {e["id"] for e in saved["evidence"]}
    assert traits.delete_evidence_by_student(saved["evidence"][0]["id"], now=2)
    before = traits.list_traits()
    with pytest.raises(ValueError, match="dependency was removed"):
        if action == "create":
            traits.create(draft(observation("new")), now=3, verified_evidence_ids=consumed)
        elif action == "support":
            traits.add_support(
                saved["id"],
                [TraitEvidenceInput.model_validate(observation("new"))],
                now=3,
                verified_evidence_ids=consumed,
            )
        elif action == "counterexample":
            traits.submit_counterexample(
                saved["id"],
                [counterexample()],
                now=3,
                verified_evidence_ids=consumed,
            )
        else:
            traits.confirm_alternative(
                saved["id"],
                0,
                now=3,
                verified_evidence_ids=consumed,
            )
    assert traits.list_traits() == before


def test_same_batch_actions_do_not_invalidate_each_other_or_unrelated_student_deletion(stores):
    _, _, traits = stores
    first = traits.create(draft(observation()), now=1)
    second = traits.create(draft(observation("s2")), now=1)
    unrelated = traits.create(draft(observation("unrelated")), now=1)
    consumed = {first["evidence"][0]["id"], second["evidence"][0]["id"]}
    assert traits.delete_by_student(unrelated["id"], now=2)
    traits.add_support(
        first["id"],
        [TraitEvidenceInput.model_validate(observation("s3", "support_worked"))],
        now=3,
        verified_evidence_ids=consumed,
    )
    traits.confirm_alternative(first["id"], 0, now=4, verified_evidence_ids=consumed)
    traits.add_support(
        second["id"],
        [TraitEvidenceInput.model_validate(observation("s4", "support_worked"))],
        now=5,
        verified_evidence_ids=consumed,
    )
    assert traits.read(first["id"]) is None
    assert traits.read(second["id"])["confidence"] == "confirmed"


def test_duplicate_observations_each_leave_their_own_deletion_receipt(stores):
    _, _, traits = stores
    saved = traits.create(draft(observation(), observation(), observation("s2")), now=1)
    first, second, _ = saved["evidence"]
    consumed = {second["id"]}
    assert traits.delete_evidence_by_student(first["id"], now=2)
    assert traits.delete_evidence_by_student(second["id"], now=3)
    with pytest.raises(ValueError, match="dependency was removed"):
        traits.confirm_alternative(saved["id"], 0, now=4, verified_evidence_ids=consumed)
    assert [e["session_id"] for e in traits.read(saved["id"])["evidence"]] == ["s2"]
