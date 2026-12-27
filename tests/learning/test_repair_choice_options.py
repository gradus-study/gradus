# MIT-licensed project file (not derived from DeepTutor sources).
"""Repairing a multiple-choice exercise whose answer or key is an option's text."""

import pytest

from deeptutor.learning import fill_blank_jev as jev
from deeptutor.learning.models import InteractionStatus
from deeptutor.learning.pending import has_option_bodies
from deeptutor.learning.service import MasteryInteractionError
from tests.learning.grading_support import (
    CAPITAL_PROMPT,
    CITIES,
    first_grade,
    learning_service,
    posing_turn,
    question,
    theta,
)

#: What the legacy registration saved: the bare labels as the option texts.
LABELS_ONLY = {label: label for label in CITIES}


@pytest.mark.asyncio
async def test_routed_choice_repair_resolves_a_stored_option_body(judge):
    """A stored option body must be re-read as its label before the exact route."""
    service = learning_service()
    pending = question(
        route="exact",
        expected="B",
        qid="q-choice-body",
        question_type="choice",
        options={"A": "London", "B": "Paris"},
    )
    # The stored reply is the option body, the form a composer submission
    # leaves behind; the repair has to resolve it to the label again.
    graded = await first_grade(service, pending, "B", stored_answer="Paris")
    assert graded.result["grade_result"] == "correct"
    baseline = service.store.load("path")
    original = baseline.quiz_attempts[-1]
    assert original.user_answer == "Paris"
    assert original.elo_delta is not None and original.elo_delta > 0

    progress, receipt = await service.repair_question_semantic(
        "path",
        pending.question_id,
        action="correct",
        expected_answer="B",
        reason="The learner challenged a typed option body.",
    )

    assert receipt["result"] == "correct"
    assert receipt["is_correct"] is True
    assert len(progress.quiz_attempts) == 1
    assert progress.quiz_attempts[0].result == "correct"
    assert progress.quiz_attempts[0].elo_delta == pytest.approx(original.elo_delta)
    assert progress.mastery_theta["kp1"] == pytest.approx(baseline.mastery_theta["kp1"])
    stored = service.store.get_interaction("path", pending.question_id)
    assert stored.result["corrected"] is True
    assert stored.result["grade_result"] == "correct"
    assert judge.requests == []


@pytest.mark.asyncio
async def test_routed_choice_repair_recovers_legacy_label_only_options(judge):
    """A legacy card stored only A/B/C; the turn's ask_user card has the bodies.

    The card-answer adapter recovers those bodies before grading. Repair must
    reuse the same resolution, or a learner who typed "Paris" looks like they
    chose nothing and the challenge stays undecided.
    """
    service = learning_service()
    pending = question(
        route="exact",
        expected="B",
        qid="q-choice-legacy",
        question_type="choice",
        prompt=CAPITAL_PROMPT,
        options=LABELS_ONLY,
    )
    assert not has_option_bodies(pending.choice_map)
    turn_id = await posing_turn(CAPITAL_PROMPT, CITIES)
    # The stored reply is the option body, as a composer submission leaves it.
    graded = await first_grade(service, pending, "B", stored_answer="Paris", turn_id=turn_id)
    assert graded.result["grade_result"] == "correct"
    assert service.store.load("path").quiz_attempts[-1].user_answer == "Paris"

    progress, receipt = await service.repair_question_semantic(
        "path",
        pending.question_id,
        action="correct",
        expected_answer="B",
        reason="The learner challenged a typed option body on a legacy card.",
    )

    assert receipt["result"] == "correct"
    assert receipt["is_correct"] is True
    assert len(progress.quiz_attempts) == 1
    assert progress.quiz_attempts[0].result == "correct"
    assert judge.requests == []


@pytest.mark.asyncio
async def test_routed_choice_repair_accepts_legacy_body_key_after_recovery(judge):
    """A legacy label-only card accepts the corrected key as the option body.

    The card stored only A/B/C, so "Paris" identifies no stored option until
    the posing turn's option bodies are recovered. Recovery must happen before
    the key check, or the challenge is rejected with "The corrected key must
    identify one stored option" and the card can never be repaired.
    """
    service = learning_service()
    pending = question(
        route="exact",
        expected="A",
        qid="q-choice-legacy-body-key",
        question_type="choice",
        prompt=CAPITAL_PROMPT,
        options=LABELS_ONLY,
    )
    assert not has_option_bodies(pending.choice_map)
    turn_id = await posing_turn(CAPITAL_PROMPT, CITIES)
    graded = await first_grade(service, pending, "B", stored_answer="Paris", turn_id=turn_id)
    assert graded.result["grade_result"] == "incorrect"
    assert service.store.load("path").quiz_attempts[-1].user_answer == "Paris"

    progress, receipt = await service.repair_question_semantic(
        "path",
        pending.question_id,
        action="correct",
        expected_answer="Paris",
        reason="The stored key pointed at the wrong option.",
    )

    assert receipt["expected_answer"] == "B"
    assert receipt["result"] == "correct"
    assert receipt["is_correct"] is True
    assert len(progress.quiz_attempts) == 1
    assert progress.quiz_attempts[0].result == "correct"
    assert progress.quiz_attempts[0].is_correct is True
    stored = service.store.get_interaction("path", pending.question_id)
    assert stored is not None
    assert stored.question.expected_answer == "B"
    assert judge.requests == []


@pytest.mark.asyncio
async def test_routed_choice_repair_aborts_when_legacy_options_cannot_recover(judge):
    """Failed option recovery is ungraded, never a guess or a silent rewrite.

    With the bodies gone, "Paris" cannot be mapped onto the label-only card.
    The repair must produce the feedback-only receipt and abort, leaving the
    stored grade exactly as it was.
    """
    service = learning_service()
    pending = question(
        route="exact",
        expected="B",
        qid="q-choice-legacy-unrecoverable",
        question_type="choice",
        prompt=CAPITAL_PROMPT,
        options=LABELS_ONLY,
    )
    # The posing turn is stored without its card, so the bodies stay unrecoverable.
    graded = await first_grade(
        service, pending, "B", stored_answer="Paris", turn_id=await posing_turn()
    )
    assert graded.result["grade_result"] == "correct"
    baseline = service.store.load("path")
    before = service.store.get_interaction("path", pending.question_id)
    original_theta = theta(service)

    with pytest.raises(MasteryInteractionError, match="stored grade is unchanged"):
        await service.repair_question_semantic(
            "path",
            pending.question_id,
            action="correct",
            expected_answer="B",
            reason="The learner challenged a typed option body on a legacy card.",
        )

    assert service.store.load("path").quiz_attempts == baseline.quiz_attempts
    assert [attempt.result for attempt in baseline.quiz_attempts] == ["correct"]
    assert theta(service) == pytest.approx(original_theta)
    stored = service.store.get_interaction("path", pending.question_id)
    assert stored == before
    assert stored.user_answer == "Paris"
    assert judge.requests == []


@pytest.mark.asyncio
async def test_routed_choice_repair_with_unreadable_answer_stays_ungraded(monkeypatch, judge):
    """Prose that names no single option is ungraded, never a guess.

    A challenge to a card with no attempt only saves its key; the
    unreadable reply is left exactly as the learner submitted it.
    """
    service = learning_service()
    pending = question(
        route="exact",
        expected="B",
        qid="q-choice-unreadable",
        question_type="choice",
        options={"A": "London", "B": "Paris"},
    )
    _, interaction, _ = service.register_question("path", pending)
    service.record_question_answer(
        "path",
        "I cannot decide which one.",
        interaction_id=interaction.interaction_id,
    )
    assert service.store.load("path").quiz_attempts == []
    original_theta = theta(service)
    # Grading again would first build JEV's client, whatever the route.
    monkeypatch.setattr(
        jev,
        "default_client",
        lambda: (_ for _ in ()).throw(
            AssertionError("a never-graded card must not build a JEV client")
        ),
    )

    progress, receipt = await service.repair_question_semantic(
        "path",
        pending.question_id,
        action="correct",
        expected_answer="B",
        reason="The learner challenged an unreadable pick.",
    )

    assert receipt["result"] == ""
    assert receipt["is_correct"] is None
    assert progress.quiz_attempts == []
    assert theta(service) == pytest.approx(original_theta)
    stored = service.store.get_interaction("path", pending.question_id)
    assert stored is not None
    assert stored.status == InteractionStatus.ANSWERED
    assert stored.user_answer == "I cannot decide which one."
    assert stored.result == {}
    assert stored.question.expected_answer == "B"
    assert judge.requests == []
