# MIT-licensed project file (not derived from DeepTutor sources).
"""Grading what the student sent from a card or typed in the chat."""

import json

import pytest

from deeptutor.agents.chat.agentic_pipeline import AgenticChatPipeline
from deeptutor.capabilities.mastery.tools import MasteryGradeTool
from deeptutor.core.context import UnifiedContext
from deeptutor.learning.grader import Grader
from deeptutor.learning.models import InteractionStatus, PendingOption, PendingQuestion
from deeptutor.learning.semantic_assessment import fingerprint
from deeptutor.learning.service import MasteryInteractionError
from deeptutor.learning.turn_adapter import LearningTurnAdapter
from deeptutor.learning.turn_hooks import CardAnswer
from deeptutor.runtime.agentic.tool_dispatch import prepare_tool_args
from deeptutor.services.path_service import get_path_service
from tests.learning.grading_support import (
    essay_response,
    group_of,
    learning_service,
    plain_question,
    posing_turn,
    question,
)


@pytest.mark.asyncio
async def test_group_card_explicitly_falls_back_to_the_existing_path():
    outcome = await LearningTurnAdapter()._book_exercise_outcome(
        path_id="path",
        question_id="group",
        text="display",
        answers={"first": "A"},
    )
    assert outcome is None


@pytest.mark.asyncio
async def test_choice_body_is_resolved_before_the_exact_route():
    service = learning_service()
    pending = PendingQuestion(
        question_id="q-choice",
        knowledge_point_id="kp1",
        module_id="m",
        prompt="Which?",
        question_type="choice",
        options=[
            PendingOption(label="A", body="first body"),
            PendingOption(label="B", body="second body"),
        ],
        expected_answer="B",
        provenance={"source_type": "book_exercise", "exercise_id": "bx-synth"},
        grading_profile={"version": 1, "route": "exact"},
    )
    _, interaction, _ = service.register_question("path", pending)
    outcome = await LearningTurnAdapter()._book_exercise_outcome(
        path_id="path",
        question_id=interaction.interaction_id,
        text="second body",
        answers=None,
    )
    assert outcome is not None
    assert outcome["result"] == "correct"
    assert outcome["ai_graded"] is False


@pytest.mark.asyncio
async def test_unreadable_choice_submission_is_left_ungraded():
    service = learning_service()
    pending = PendingQuestion(
        question_id="q-choice-unreadable",
        knowledge_point_id="kp1",
        module_id="m",
        prompt="Which?",
        question_type="choice",
        options=[
            PendingOption(label="A", body="first body"),
            PendingOption(label="B", body="second body"),
        ],
        expected_answer="B",
        provenance={"source_type": "book_exercise", "exercise_id": "bx-synth"},
        grading_profile={"version": 1, "route": "exact"},
    )
    _, interaction, _ = service.register_question("path", pending)

    # "I am not sure" names no option, so the card is unreadable, not wrong.
    assert (await Grader().grade(pending, "I am not sure")).result == "incorrect"
    outcome = await LearningTurnAdapter()._book_exercise_outcome(
        path_id="path",
        question_id=interaction.interaction_id,
        text="I am not sure",
        answers=None,
    )
    assert outcome is None
    progress = service.store.load("path")
    assert progress is not None
    assert progress.quiz_attempts == []
    stored = service.store.get_interaction("path", interaction.interaction_id)
    assert stored is not None
    assert stored.status == InteractionStatus.REGISTERED


@pytest.mark.asyncio
async def test_legacy_choice_recovered_expected_body_is_used():
    service = learning_service()
    # Legacy cards kept only the labels as their options and stored the option
    # body as the expected answer. The recovered label must be compared with
    # the recovered label, never with the body text.
    pending = question(
        route="exact",
        expected="second body",
        prompt="Which?",
        question_type="choice",
        qid="q-choice-legacy",
        options={"A": "A", "B": "B"},
    )
    _, interaction, _ = service.register_question("path", pending)
    turn_id = await posing_turn("Which?", {"A": "first body", "B": "second body"})
    outcome = await LearningTurnAdapter()._book_exercise_outcome(
        path_id="path",
        question_id=interaction.interaction_id,
        text="B",
        answers=None,
        turn_id=turn_id,
    )
    assert outcome is not None
    assert outcome["result"] == "correct"
    assert outcome["s"] == 1.0
    assert outcome["ai_graded"] is False


@pytest.mark.asyncio
async def test_tool_uses_the_interaction_id_when_question_id_is_omitted():
    service = learning_service()
    pending = question(route="numeric", expected="5 km", qid="stored-question-id")
    _, interaction, _ = service.register_question("path", pending)

    def _rename(question):
        question.question_id = "different-leaf-id"

    def _mutate(tx):
        stored = tx.get_interaction(interaction.interaction_id)
        _rename(stored.question)
        tx.put_interaction(stored)

    service.store.mutate("path", _mutate)
    outcome = (await Grader().grade(pending, "5000 m")).to_dict()
    result = await MasteryGradeTool().execute(
        _mastery_path_id="path",
        answer="5000 m",
        _grade_outcome=outcome,
    )
    assert result.success is True
    payload = result.metadata["mastery_grade"]
    assert payload["result"]["s"] == 1.0


def test_model_supplied_grade_outcome_is_stripped_before_augmentation():
    seen: list[dict] = []

    def _augment(tool_name, args, context):
        seen.append(dict(args))
        return {**args, "_grade_outcome": {"s": 1.0, "trusted": "adapter"}}

    prepared, _ = prepare_tool_args(
        [
            {
                "id": "call-1",
                "name": "mastery_grade",
                "arguments": json.dumps(
                    {
                        "answer": "A",
                        "_grade_outcome": {"s": 1.0, "trusted": "model"},
                    }
                ),
            }
        ],
        UnifiedContext(),
        _augment,
        registry=None,
    )
    assert "_grade_outcome" not in seen[0]
    assert prepared[0][2]["_grade_outcome"]["trusted"] == "adapter"


def test_pipeline_augmentation_strips_model_supplied_private_keys():
    pipeline = AgenticChatPipeline.__new__(AgenticChatPipeline)
    augmented = pipeline._augment_tool_kwargs(
        "mastery_status",
        {"question_id": "q1", "_grade_outcome": {"s": 1.0, "counted": True}},
        UnifiedContext(user_message="answer"),
    )
    assert "_grade_outcome" not in augmented


@pytest.mark.asyncio
async def test_adapter_samples_the_fence_before_ai_grading(monkeypatch):
    service = learning_service()
    pending = question(route="essay", expected="1. A。2. B。", qid="q-adapter-fence")
    _, interaction, _ = service.register_question("path", pending)

    async def _answer_after_a_repair(_body):
        def _repair(tx):
            stored = tx.get_interaction(interaction.interaction_id)
            stored.question.expected_answer = "1. Changed。2. B。"
            tx.put_interaction(stored)

        service.store.mutate("path", _repair)
        return essay_response(1.0, 1.0)

    # JEV's client: the question is repaired while the model is thinking.
    monkeypatch.setattr(
        "deeptutor.learning.fill_blank_jev.default_client", lambda: _answer_after_a_repair
    )
    outcome = await LearningTurnAdapter()._book_exercise_outcome(
        path_id="path",
        question_id=interaction.interaction_id,
        text="A and B",
        answers=None,
    )
    current = service.store.get_interaction("path", interaction.interaction_id)
    assert outcome is not None
    assert outcome["result"] == "correct"
    assert outcome["_assessment_state"] == fingerprint(interaction.model_dump())
    assert outcome["_assessment_state"] != fingerprint(current.model_dump())
    with pytest.raises(MasteryInteractionError, match="changed during assessment"):
        service.grade_book_exercise_interaction(
            "path", question_id=interaction.interaction_id, answer="A and B", outcome=outcome
        )
    assert service.store.load("path").quiz_attempts == []


@pytest.mark.asyncio
async def test_adapter_routes_a_question_bank_card_without_the_legacy_source_name():
    service = learning_service()
    pending = PendingQuestion(
        question_id="qb-card",
        knowledge_point_id="kp1",
        module_id="m",
        prompt="Which?",
        question_type="choice",
        options=[
            PendingOption(label="A", body="first"),
            PendingOption(label="B", body="second"),
        ],
        expected_answer="B",
        provenance={"source_type": "textbook", "exercise_id": "ex-1"},
        grading_profile={"version": 1, "route": "exact"},
    )
    _, interaction, _ = service.register_question("path", pending)
    outcome = await LearningTurnAdapter()._book_exercise_outcome(
        path_id="path",
        question_id=interaction.interaction_id,
        text="B",
        answers=None,
    )
    assert outcome is not None
    assert outcome["result"] == "correct"
    assert outcome["ai_graded"] is False


@pytest.mark.asyncio
async def test_adapter_grades_the_same_answer_as_the_leaf_grader():
    """A stored follow-up that only mentions a letter must not be graded as that choice."""

    service = learning_service()
    pending = PendingQuestion(
        question_id="qb-follow",
        knowledge_point_id="kp1",
        module_id="m",
        prompt="Which?",
        question_type="choice",
        options=[
            PendingOption(label="A", body="first"),
            PendingOption(label="B", body="second"),
        ],
        expected_answer="B",
        provenance={"source_type": "textbook", "exercise_id": "ex-1"},
        grading_profile={"version": 1, "route": "exact"},
    )
    _, interaction, _ = service.register_question("path", pending)
    stored = service.store.get_interaction("path", interaction.interaction_id)
    stored.status = InteractionStatus.ANSWERED
    stored.user_answer = "why is B wrong?"
    assert service.select_answer_to_grade(stored, "A") == "A"
    assert service.select_answer_to_grade(stored, "still unsure") == "why is B wrong?"
    stored.user_answer = "A"
    assert service.select_answer_to_grade(stored, "B") == "A"
    non_choice = stored.model_copy(deep=True)
    non_choice.question.question_type = "short"
    non_choice.user_answer = "stored"
    assert service.select_answer_to_grade(non_choice, "fresh") == "stored"
    graded = stored.model_copy(update={"status": InteractionStatus.REGISTERED})
    assert service.select_answer_to_grade(graded, "fresh") == "fresh"

    # End to end: the follow-up is stored, a real answer arrives later.
    stored.user_answer = "why is B wrong?"
    service.store.mutate("path", lambda tx: tx.put_interaction(stored))
    outcome = await LearningTurnAdapter()._book_exercise_outcome(
        path_id="path",
        question_id=interaction.interaction_id,
        text="A",
        answers=None,
    )
    assert outcome is not None
    assert outcome["result"] == "incorrect"
    assert outcome["counted"] is True


@pytest.mark.asyncio
async def test_adapter_to_tool_to_service_commits_the_mastery_fraction():
    service = learning_service()
    pending = question(route="numeric", expected="5 km", qid="q-e2e")
    _, interaction, _ = service.register_question("path", pending)

    turn = await LearningTurnAdapter().grade_or_skip(
        path_id="path",
        session_id="session-1",
        turn_id="turn-1",
        answer=CardAnswer(interaction.interaction_id, "5000 m"),
        skip=None,
        course_block=None,
    )

    assert turn.grade is not None
    assert turn.grade["result"]["s"] == 1.0
    assert turn.grade["result"]["is_correct"] is True
    assert turn.events[0].metadata["tool_metadata"]["mastery_grade"] == turn.grade
    progress = service.store.load("path")
    attempt = progress.quiz_attempts[-1]
    assert attempt.result == "correct"
    assert attempt.mastery_estimate == 1.0
    assert attempt.elo_delta is not None and attempt.elo_delta > 0
    assert progress.mastery_levels["kp1"] == pytest.approx(
        service._elo.theta_to_level01(progress.mastery_theta["kp1"])
    )


@pytest.mark.asyncio
async def test_stale_second_card_submission_grades_the_stored_answer():
    service = learning_service()
    pending = question(route="numeric", expected="5 km", qid="q-stale")
    _, interaction, _ = service.register_question("path", pending)
    stored = service.record_question_answer(
        "path", "5000 m", interaction_id=interaction.interaction_id
    )
    assert stored is not None
    assert stored.status == InteractionStatus.ANSWERED
    # The stale text alone would lose the question, so it must not decide
    # the verdict once the fenced interaction already holds an answer.
    assert (await Grader().grade(pending, "1 m")).result == "incorrect"

    outcome = await LearningTurnAdapter()._book_exercise_outcome(
        path_id="path",
        question_id=interaction.interaction_id,
        text="1 m",
        answers=None,
    )
    assert outcome is not None
    assert outcome["result"] == "correct"
    assert outcome["s"] == 1.0
    unchanged = service.store.get_interaction("path", interaction.interaction_id)
    assert unchanged is not None
    assert unchanged.user_answer == "5000 m"


@pytest.mark.asyncio
async def test_stale_card_submission_commits_the_stored_answer_verdict():
    service = learning_service()
    pending = question(route="numeric", expected="5 km", qid="q-stale-e2e")
    _, interaction, _ = service.register_question("path", pending)
    service.record_question_answer("path", "5000 m", interaction_id=interaction.interaction_id)

    turn = await LearningTurnAdapter().grade_or_skip(
        path_id="path",
        session_id="session-stale",
        turn_id="turn-stale",
        answer=CardAnswer(interaction.interaction_id, "1 m"),
        skip=None,
        course_block=None,
    )

    assert turn.grade is not None
    assert turn.grade["result"]["s"] == 1.0
    assert turn.grade["result"]["is_correct"] is True
    progress = service.store.load("path")
    assert progress is not None
    assert len(progress.quiz_attempts) == 1
    assert progress.quiz_attempts[-1].result == "correct"
    assert progress.quiz_attempts[-1].user_answer == "5000 m"
    stored = service.store.get_interaction("path", interaction.interaction_id)
    assert stored is not None
    assert stored.user_answer == "5000 m"


@pytest.fixture(params=["no turn", "unknown turn", "turn without the card", "unreadable database"])
def turn_without_bodies(request):
    """How the option texts of a legacy card can be lost."""

    async def make() -> str:
        if request.param == "turn without the card":
            return await posing_turn()
        if request.param == "unreadable database":
            path = get_path_service().get_chat_history_db()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"not a database " * 100)
        return "" if request.param == "no turn" else "turn-recovery-fails"

    return make


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("expected_key", "learner_answer"),
    [("second body", "B"), ("B", "second body")],
)
async def test_legacy_choice_without_recoverable_bodies_is_not_graded_wrong(
    turn_without_bodies, expected_key, learner_answer
):
    service = learning_service()
    # A legacy card may store either the body or the label without persisting the bodies. Either
    # side can then be a label and the other a body, which is never a safe comparison.
    pending = question(
        route="exact",
        expected=expected_key,
        prompt="Which?",
        question_type="choice",
        qid="q-choice-unrecoverable",
        options={"A": "A", "B": "B"},
    )
    _, interaction, _ = service.register_question("path", pending)
    turn = await LearningTurnAdapter().grade_or_skip(
        path_id="path",
        session_id="session-legacy",
        turn_id=await turn_without_bodies(),
        answer=CardAnswer(interaction.interaction_id, learner_answer),
        skip=None,
        course_block=None,
    )

    stored = service.store.get_interaction("path", interaction.interaction_id)
    assert stored is not None
    shown = turn.events[0].metadata["tool_metadata"]
    if learner_answer == "B":
        # The answer is readable but the key is not: an ungraded verdict.
        assert turn.grade["result"]["is_correct"] is None
        assert turn.grade["result"]["final"] is False
        assert stored.status == InteractionStatus.ANSWERED
        assert shown["mastery_grade"]["result"]["result"] == "ungraded"
    else:
        # The answer names no option: the card opens again.
        assert turn.grade is None
        assert stored.status == InteractionStatus.REGISTERED
        assert shown["mastery_answer_rejected"]["question_id"] == interaction.interaction_id
    progress = service.store.load("path")
    assert progress is not None
    assert progress.quiz_attempts == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("expected_key", "learner_answer"),
    [("second body", "B"), ("B", "second body")],
)
async def test_tool_refuses_an_unrecoverable_legacy_choice_key(
    turn_without_bodies, expected_key, learner_answer
):
    service = learning_service()
    pending = question(
        route="exact",
        expected=expected_key,
        prompt="Which?",
        question_type="choice",
        qid="q-choice-tool-legacy",
        options={"A": "A", "B": "B"},
    )
    service.register_question("path", pending)
    result = await MasteryGradeTool().execute(
        _mastery_path_id="path",
        _turn_id=await turn_without_bodies(),
        answer=learner_answer,
    )
    assert result.success is False
    assert "NOT graded" in result.content
    progress = service.store.load("path")
    assert progress is not None
    assert progress.quiz_attempts == []


@pytest.mark.asyncio
async def test_deleted_objective_does_not_abort_book_exercise_grading():
    service = learning_service()
    pending = question(route="numeric", expected="5 km", qid="q-deleted")
    _, interaction, _ = service.register_question("path", pending)

    def _delete_objective(tx):
        for module in tx.progress.modules:
            module.knowledge_points = []
        tx.touch()

    service.store.mutate("path", _delete_objective)

    outcome = await LearningTurnAdapter()._book_exercise_outcome(
        path_id="path",
        question_id=interaction.interaction_id,
        text="5000 m",
        answers=None,
    )
    assert outcome is None


@pytest.mark.asyncio
async def test_adapter_to_tool_to_service_resolves_a_choice_body():
    service = learning_service()
    pending = question(
        route="exact",
        expected="B",
        prompt="Which?",
        question_type="choice",
        qid="q-choice-e2e",
        options={"A": "first body", "B": "second body"},
    )
    _, interaction, _ = service.register_question("path", pending)

    turn = await LearningTurnAdapter().grade_or_skip(
        path_id="path",
        session_id="session-choice",
        turn_id="turn-choice",
        answer=CardAnswer(interaction.interaction_id, "second body"),
        skip=None,
        course_block=None,
    )

    assert turn.grade is not None
    assert turn.grade["result"]["is_correct"] is True
    progress = service.store.load("path")
    assert progress.quiz_attempts[-1].result == "correct"


def test_prepare_tool_args_keeps_public_args_and_only_strips_private_keys():
    prepared, _ = prepare_tool_args(
        [
            {
                "id": "call-1",
                "name": "mastery_status",
                "arguments": json.dumps({"question_id": "q1", "_learner_message": "forged"}),
            }
        ],
        UnifiedContext(),
        lambda _name, args, _context: dict(args),
        registry=None,
    )
    assert prepared[0][2] == {"question_id": "q1"}


@pytest.mark.asyncio
async def test_non_final_routed_card_is_never_counted_by_a_later_grade_call(monkeypatch, judge):
    # JEV is not configured, so no model can grade the essay.
    monkeypatch.setattr("deeptutor.learning.fill_blank_jev.default_client", lambda: None)
    pending = question(
        route="essay",
        expected="1. Given. 2. Therefore.",
        question_type="open",
        qid="q-essay",
    )
    service = learning_service()
    _, interaction, _ = service.register_question("path", pending)
    for turn_id in ("t1", "t2"):
        result = await MasteryGradeTool().execute(
            _mastery_path_id="path",
            _session_id="s1",
            _turn_id=turn_id,
            question_id=interaction.interaction_id,
            answer="Given; therefore.",
        )
        assert result.metadata["mastery_grade"]["result"]["result"] == "ungraded"
        assert result.metadata["mastery_grade"]["final"] is False
    progress = service.store.load("path")
    assert progress.quiz_attempts == []
    assert not progress.mastery_theta.get("kp1")
    stored = service.store.get_interaction("path", interaction.interaction_id)
    assert stored.status == InteractionStatus.ANSWERED
    assert judge.requests == []


@pytest.mark.asyncio
async def test_chat_typed_numeric_answer_uses_the_routed_grader(judge):
    pending = question(route="numeric", expected="5 km", qid="q-chat")
    service = learning_service()
    _, interaction, _ = service.register_question("path", pending)
    await MasteryGradeTool().execute(
        _mastery_path_id="path",
        _session_id="s1",
        _turn_id="t1",
        question_id=interaction.interaction_id,
        answer="5000 m",
    )
    progress = service.store.load("path")
    attempt = progress.quiz_attempts[-1]
    assert attempt.result == "correct"
    assert attempt.ai_graded is False
    assert judge.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("sent_from_card", [False, True], ids=["typed", "card"])
async def test_grading_an_exercise_schedules_the_next_review(judge, sent_from_card):
    pending = question(route="numeric", expected="5 km", qid="q-review")
    service = learning_service()
    service.register_question("path", pending)
    # An answer sent from a card is graded before the tool is called.
    graded = {"_grade_outcome": (await Grader().grade(pending, "5000 m")).to_dict()}

    await MasteryGradeTool().execute(
        _mastery_path_id="path",
        _session_id="s1",
        _turn_id="t1",
        question_id="q-review",
        answer="5000 m",
        **(graded if sent_from_card else {}),
    )

    progress = service.store.load("path")
    assert [attempt.result for attempt in progress.quiz_attempts] == ["correct"]
    assert list(progress.repetition_states) == ["kp1"]
    assert [task.knowledge_point_id for task in progress.review_queue] == ["kp1"]
    assert judge.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("grouped", [False, True], ids=["single", "group"])
async def test_a_judged_answer_schedules_the_next_review(judge, grouped):
    first = plain_question("q1", "Name this.", "alpha")
    second = plain_question("q2", "Name that.", "beta")
    service = learning_service()
    service.register_question("path", group_of("g", first, second) if grouped else first)
    answers = {"q1": "alpha", "q2": "beta"} if grouped else {"q1": "alpha"}
    right = {"result": "correct", "confidence": 0.99, "feedback": "Right."}
    judge.answers.append(json.dumps({"verdicts": [{"question_id": q, **right} for q in answers]}))

    await MasteryGradeTool().execute(
        _mastery_path_id="path",
        _session_id="s1",
        _turn_id="t1",
        question_id="g" if grouped else "q1",
        **({"answers": answers} if grouped else {"answer": "alpha"}),
    )

    progress = service.store.load("path")
    assert [attempt.result for attempt in progress.quiz_attempts] == ["correct"] * len(answers)
    assert list(progress.repetition_states) == ["kp1"]
    assert [task.knowledge_point_id for task in progress.review_queue] == ["kp1"]
    assert len(judge.requests) == 1
