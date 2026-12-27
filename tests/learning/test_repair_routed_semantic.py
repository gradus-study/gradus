"""Synthetic tests for repairing routed book-exercise grades.

Repairing a routed exercise must re-run that exercise's own grader. The
semantic judge stays on the non-routed path only, because a routed card's
authority is its stored key and scoring points.
"""

from __future__ import annotations

import json

import pytest

from deeptutor.learning import fill_blank_jev as jev
from deeptutor.learning.grader import Grader
from deeptutor.learning.models import ErrorRecord, InteractionStatus
from deeptutor.learning.review_strategy import scheduler_for_path
from deeptutor.learning.service import MasteryInteractionError
from tests.learning.grading_support import (
    ScriptedJev,
    add_pdf_material,
    essay_response,
    fill_blank_response,
    first_grade,
    learning_service,
    plain_question,
    question,
    theta,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("source_type", ["book_exercise", "textbook"])
@pytest.mark.parametrize(
    ("route", "expected", "answer", "question_type"),
    [
        ("numeric", "5 km", "5000 m", "short"),
        ("exact", "B", "B", "choice"),
    ],
)
async def test_routed_repair_recomputes_with_the_router_and_keeps_one_delta(
    judge, route, expected, answer, question_type, source_type
):
    service = learning_service()
    pending = question(
        route=route,
        expected=expected,
        qid=f"q-{route}",
        question_type=question_type,
        source_type=source_type,
    )
    graded = await first_grade(service, pending, answer)
    assert graded.status == InteractionStatus.GRADED
    original_delta = service.store.load("path").quiz_attempts[-1].elo_delta
    original_theta = theta(service)
    assert original_delta is not None and original_delta > 0
    # A routed exercise is graded by its own stored key; repair must not
    # demand the lesson packet the semantic path needs.
    add_pdf_material(service)

    progress, receipt = await service.repair_question_semantic(
        "path",
        pending.question_id,
        action="correct",
        expected_answer=expected,
        reason="The learner challenged the verdict.",
    )

    assert receipt["result"] == "correct"
    assert receipt["is_correct"] is True
    assert len(progress.quiz_attempts) == 1
    repaired = progress.quiz_attempts[0]
    assert repaired.result == "correct"
    assert repaired.elo_delta == pytest.approx(original_delta)
    assert progress.mastery_theta["kp1"] == pytest.approx(original_theta)
    stored = service.store.get_interaction("path", pending.question_id)
    assert stored is not None
    assert stored.result["counted"] is True
    assert stored.result["grade_result"] == "correct"
    assert judge.requests == []


@pytest.mark.asyncio
async def test_routed_repair_refreshes_delta_after_the_new_verdict(monkeypatch, judge):
    """The delta uses the repaired verdict's source and confidence.

    The first grade is a deterministic exact match; the corrected key sends
    the same answer through JEV. If the delta is refreshed before
    ``ai_graded``/``grade_confidence`` are updated, Elo computes it with the
    old deterministic source and misses the AI noise band.
    """
    service = learning_service()
    pending = question(route="numeric", expected="5", qid="q-source-flip")
    await first_grade(service, pending, "5")
    original = service.store.load("path").quiz_attempts[-1]
    assert original.ai_graded is False
    assert original.grade_confidence == pytest.approx(1.0)
    assert original.elo_delta is not None and original.elo_delta > 0

    client = ScriptedJev(fill_blank_response(0.5, 0.9))
    # JEV's client, the model that grades again.
    monkeypatch.setattr(jev, "default_client", lambda: client)

    progress, receipt = await service.repair_question_semantic(
        "path",
        pending.question_id,
        action="correct",
        expected_answer="x^2",
        reason="The corrected key is symbolic, so JEV decides the reply.",
    )

    assert receipt["result"] == "incorrect"
    assert "x^2" in client.calls[0]["state"]
    repaired = progress.quiz_attempts[0]
    assert repaired.ai_graded is True
    assert repaired.grade_confidence == pytest.approx(0.9)
    assert repaired.score_fraction == pytest.approx(0.25)
    # s=0.25 sits inside the AI noise band around p≈0.24 at θ_before=1000,
    # so a correctly refreshed verdict yields no delta.
    assert repaired.elo_delta == pytest.approx(0.0)
    assert judge.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "corrected_key", "expected_result", "expected_correct"),
    [("5000 m", "5 km", "correct", True), ("3 km", "5 km", "incorrect", False)],
)
async def test_routed_practice_only_repair_stays_uncounted(
    judge, answer, corrected_key, expected_result, expected_correct
):
    service = learning_service()
    pending = question(route="numeric", expected="5 km", qid="q-practice", practice_only=True)
    graded = await first_grade(service, pending, answer)
    assert graded.status == InteractionStatus.GRADED
    assert graded.result["is_correct"] is expected_correct
    baseline = service.store.load("path")
    assert baseline.quiz_attempts[-1].independent is False
    assert baseline.quiz_attempts[-1].elo_delta is None
    assert baseline.error_records == []
    original_theta = theta(service)

    progress, receipt = await service.repair_question_semantic(
        "path",
        pending.question_id,
        action="correct",
        expected_answer=corrected_key,
        reason="Practice cards can be challenged too.",
        scheduler=scheduler_for_path(service.store, "path"),
    )

    assert receipt["result"] == expected_result
    assert receipt["is_correct"] is expected_correct
    assert len(progress.quiz_attempts) == 1
    assert progress.quiz_attempts[0].independent is False
    assert progress.quiz_attempts[0].elo_delta is None
    assert service.counted_attempts(progress.quiz_attempts, "kp1") == []
    assert theta(service) == pytest.approx(original_theta)
    # An incorrect re-grade must not add a new error record.
    assert progress.error_records == []
    assert progress.repetition_states == {}
    assert progress.review_queue == []
    assert judge.requests == []


@pytest.mark.asyncio
async def test_correct_practice_repair_leaves_an_older_error_record_active(judge):
    service = learning_service()
    pending = question(route="numeric", expected="5 km", qid="q-practice", practice_only=True)
    await first_grade(service, pending, "5000 m")
    # A record inherited from an earlier, counted attempt must survive a
    # practice-only correction exactly as it was.
    inherited = ErrorRecord(
        id="existing",
        question_id=pending.question_id,
        knowledge_point_id="kp1",
        module_id="m",
        error_type="application",
        status="active",
    )

    def _seed(tx):
        tx.progress.error_records.append(inherited)
        tx.touch()

    service.store.mutate("path", _seed)

    progress, receipt = await service.repair_question_semantic(
        "path",
        pending.question_id,
        action="correct",
        expected_answer="5 km",
        reason="Practice cards can be challenged too.",
        scheduler=scheduler_for_path(service.store, "path"),
    )

    assert receipt["result"] == "correct"
    assert progress.error_records == [inherited]
    assert [record.status for record in progress.error_records] == ["active"]
    assert progress.repetition_states == {}
    assert progress.review_queue == []
    assert judge.requests == []


@pytest.mark.asyncio
async def test_routed_void_rolls_back_counted_mastery_and_review_state(judge):
    """Voiding a counted card must revoke its theta and review schedule.

    The void branch marks every attempt voided and drops its evidence, so the
    objective has to be recomputed. Skipping the recompute would leave the
    revoked grade's theta, repetition state and review task in place.
    """
    service = learning_service()
    pending = question(route="numeric", expected="5 km", qid="q-void")
    original_theta = theta(service)

    _, interaction, _ = service.register_question("path", pending)
    outcome = await Grader().grade(pending, "5000 m")
    service.grade_book_exercise_interaction(
        "path",
        question_id=interaction.interaction_id,
        answer="5000 m",
        outcome=outcome.to_dict(),
        scheduler=scheduler_for_path(service.store, "path"),
    )
    graded = service.store.load("path")
    attempt = graded.quiz_attempts[-1]
    assert attempt.is_correct is True
    assert attempt.elo_delta is not None and attempt.elo_delta > 0
    assert graded.mastery_theta["kp1"] > original_theta
    assert "kp1" in graded.repetition_states
    assert [task.knowledge_point_id for task in graded.review_queue] == ["kp1"]

    progress, receipt = await service.repair_question_semantic(
        "path",
        pending.question_id,
        action="void",
        reason="The exercise was voided.",
        scheduler=scheduler_for_path(service.store, "path"),
    )

    assert receipt["action"] == "void"
    assert progress.quiz_attempts[0].voided is True
    assert progress.mastery_theta["kp1"] == pytest.approx(original_theta)
    assert progress.repetition_states == {}
    assert progress.review_queue == []
    assert judge.requests == []


@pytest.mark.asyncio
async def test_routed_practice_only_incorrect_repair_writes_no_error_record(judge):
    service = learning_service()
    pending = question(route="numeric", expected="5 km", qid="q-practice-wrong", practice_only=True)
    graded = await first_grade(service, pending, "3 km")
    assert graded.result["is_correct"] is False
    assert service.store.load("path").error_records == []

    progress, receipt = await service.repair_question_semantic(
        "path",
        pending.question_id,
        action="correct",
        expected_answer="5 km",
        reason="Practice cards never enter the error log.",
    )

    assert receipt["result"] == "incorrect"
    assert progress.error_records == []
    assert progress.quiz_attempts[0].elo_delta is None
    assert service.counted_attempts(progress.quiz_attempts, "kp1") == []
    assert judge.requests == []


@pytest.mark.asyncio
async def test_a_reversed_grade_opens_and_closes_the_error_record(judge):
    service = learning_service()
    pending = question(route="numeric", expected="5 km", qid="q-errors")
    await first_grade(service, pending, "5 km")
    assert service.store.load("path").error_records == []

    progress, receipt = await service.repair_question_semantic(
        "path", "q-errors", action="correct", expected_answer="7 km", reason="Wrong key."
    )

    assert receipt["result"] == "incorrect"
    (record,) = progress.error_records
    assert (record.question_id, record.knowledge_point_id) == ("q-errors", "kp1")
    assert record.status == "active"

    progress, receipt = await service.repair_question_semantic(
        "path", "q-errors", action="correct", expected_answer="5 km", reason="It was right."
    )

    assert receipt["result"] == "correct"
    assert [(r.id, r.status) for r in progress.error_records] == [(record.id, "graduated")]
    assert service.store.load("path").error_records == progress.error_records
    assert judge.requests == []


@pytest.mark.asyncio
async def test_repair_refuses_a_question_with_several_different_answers(judge):
    service = learning_service()
    pending = question(route="numeric", expected="5 km", qid="q-several")
    await first_grade(service, pending, "5 km")

    def _add_older_attempt(tx):
        # Older versions kept one attempt for every answer to the same question.
        first = tx.progress.quiz_attempts[0]
        older = first.model_copy(update={"user_answer": "3 km", "is_correct": False})
        tx.progress.quiz_attempts.insert(0, older)
        tx.touch()

    service.store.mutate("path", _add_older_attempt)
    before = service.store.load("path")

    with pytest.raises(MasteryInteractionError, match="multiple distinct attempts"):
        await service.repair_question_semantic(
            "path", "q-several", action="correct", expected_answer="3 km", reason="Wrong key."
        )

    assert service.store.load("path") == before
    stored = service.store.get_interaction("path", "q-several")
    assert stored.question.expected_answer == "5 km"


@pytest.mark.asyncio
async def test_repair_gives_way_to_another_correction_made_while_jev_was_grading(
    monkeypatch, judge
):
    service = learning_service()
    pending = question(route="essay", expected="1. A。2. B。", qid="q-race")
    await first_grade(service, pending, "A, B", jev=ScriptedJev(essay_response(1.0, 1.0)))
    calls: list[dict] = []

    async def client(body: dict) -> dict:
        calls.append(body)
        if len(calls) > 1:
            return essay_response(1.0, 0.0)
        # Another page corrects the same question before this call returns.
        await service.repair_question_semantic(
            "path", "q-race", action="correct", expected_answer="1. A。2. C。", reason="Second."
        )
        return essay_response(0.0, 0.0)

    # JEV's client, the model that grades again.
    monkeypatch.setattr(jev, "default_client", lambda: client)

    with pytest.raises(MasteryInteractionError, match="changed during correction"):
        await service.repair_question_semantic(
            "path", "q-race", action="correct", expected_answer="1. D。2. E。", reason="First."
        )

    assert len(calls) == 2
    (attempt,) = service.store.load("path").quiz_attempts
    assert (attempt.result, attempt.score_fraction) == ("partial", 0.5)
    stored = service.store.get_interaction("path", "q-race")
    assert stored.question.expected_answer == "1. A。2. C。"
    assert stored.result["result"] == "partial"
    assert judge.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("source_type", ["book_exercise", "textbook"])
async def test_routed_repair_with_a_new_key_keeps_the_route(judge, source_type):
    service = learning_service()
    pending = question(
        route="numeric",
        expected="5 km",
        qid=f"q-rekey-{source_type}",
        source_type=source_type,
    )
    pending.accepted_answers = ["4 km"]
    graded = await first_grade(service, pending, "3 km")
    assert graded.result["result"] == "incorrect"
    assert service.store.load("path").quiz_attempts[0].is_correct is False

    progress, receipt = await service.repair_question_semantic(
        "path",
        pending.question_id,
        action="correct",
        expected_answer="3 km",
        reason="The stored key was wrong.",
    )

    assert receipt["result"] == "correct"
    stored = service.store.get_interaction("path", pending.question_id)
    assert stored is not None
    # A new key drops key-specific metadata but must not turn a routed card
    # back into an ordinary one.
    assert Grader.is_routed_book_exercise(stored.question)
    assert stored.question.provenance["source_type"] == source_type
    assert stored.question.grading_profile["route"] == "numeric"
    assert stored.question.accepted_answers == []
    assert len(progress.quiz_attempts) == 1
    assert progress.quiz_attempts[0].result == "correct"
    assert judge.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["5000 m", "y + x"])
async def test_routed_repair_strips_the_answer_before_grading(monkeypatch, judge, answer):
    """Repair grades the same trimmed reply the first submission did."""
    expected = "5 km" if answer == "5000 m" else "x + y"
    client = ScriptedJev(fill_blank_response(2), fill_blank_response(2))
    service = learning_service()
    pending = question(route="numeric", expected=expected, qid="q-strip")
    interaction = await first_grade(service, pending, answer, jev=client)

    def _pad(tx):
        tx.progress.quiz_attempts[-1].user_answer = f"  {answer}  "
        stored = tx.get_interaction(interaction.interaction_id)
        stored.user_answer = f"  {answer}  "
        tx.put_interaction(stored)

    service.store.mutate("path", _pad)
    # JEV's client: only the symbolic answer needs it.
    monkeypatch.setattr(jev, "default_client", lambda: client)

    progress, receipt = await service.repair_question_semantic(
        "path",
        pending.question_id,
        action="correct",
        expected_answer=expected,
        reason="The learner challenged the verdict.",
    )

    assert receipt["result"] == "correct"
    assert len(progress.quiz_attempts) == 1
    if answer == "5000 m":
        assert client.calls == []
    else:
        first, second = client.calls
        assert '"y + x"' in first["state"]
        assert second["state"] == first["state"]
    assert judge.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["timeout", "low_confidence"])
async def test_routed_counted_repair_that_becomes_ungraded_keeps_the_stored_grade(
    monkeypatch, judge, failure
):
    """An indeterminate re-grade must not rewrite a counted attempt or its θ.

    A prose exercise can be counted on the first pass and then come back
    ``feedback_only`` on repair (JEV timeout or confidence below the counting
    threshold). Turning the existing attempt into ``ungraded`` would both
    invent a negative Elo delta and leave evidence update without a result.
    """
    service = learning_service()
    reference = "Photosynthesis stores energy in glucose."
    pending = question(
        route="essay", expected=reference, qid="q-essay-ungraded", prompt="Explain photosynthesis."
    )
    answer = "Light energy becomes chemical energy in glucose."
    await first_grade(service, pending, answer, jev=ScriptedJev(essay_response(1.0)))
    baseline = service.store.load("path")
    original_delta = baseline.quiz_attempts[-1].elo_delta
    assert baseline.quiz_attempts[-1].result == "correct"
    assert original_delta is not None and original_delta > 0

    undecided = RuntimeError("JEV timeout") if failure == "timeout" else essay_response(0.51)
    client = ScriptedJev(undecided)
    # JEV's client, the model that grades again.
    monkeypatch.setattr(jev, "default_client", lambda: client)
    with pytest.raises(MasteryInteractionError, match="stored grade is unchanged"):
        await service.repair_question_semantic(
            "path",
            pending.question_id,
            action="correct",
            expected_answer=reference,
            reason="The learner challenged the prose verdict.",
        )

    assert len(client.calls) == 1
    progress = service.store.load("path")
    assert progress.quiz_attempts == baseline.quiz_attempts
    assert [(a.result, a.is_correct) for a in progress.quiz_attempts] == [("correct", True)]
    assert progress.quiz_attempts[0].elo_delta == pytest.approx(original_delta)
    assert progress.mastery_theta["kp1"] == pytest.approx(baseline.mastery_theta["kp1"])
    assert progress.error_records == []
    (evidence,) = progress.learning_evidence
    assert (evidence.question_id, evidence.result) == (pending.question_id, "correct")
    assert evidence.quality == pytest.approx(1.0)
    stored = service.store.get_interaction("path", pending.question_id)
    assert stored is not None
    assert stored.result["result"] == "correct"
    assert stored.result["grade_result"] == "correct"
    assert stored.result.get("corrected") is not True
    assert judge.requests == []


@pytest.mark.asyncio
async def test_routed_partial_repair_syncs_the_evidence_quality(monkeypatch, judge):
    """A repaired partial attempt must carry its new fraction into evidence."""
    service = learning_service()
    reference = "1. Set up the equation\n2. Solve for x\n3. Verify the root"
    pending = question(
        route="essay",
        expected=reference,
        qid="q-partial",
        prompt="Solve the equation step by step.",
    )
    answer = "I set it up, solved it, and checked the answer."
    client = ScriptedJev(essay_response(0.0, 0.0, 1.0), essay_response(1.0, 0.0, 1.0))
    graded = await first_grade(service, pending, answer, jev=client)
    assert graded.result["result"] == "partial" and graded.result["counted"] is True
    baseline = service.store.load("path")
    original_theta = baseline.mastery_theta["kp1"]
    assert baseline.quiz_attempts[-1].mastery_estimate == pytest.approx(1 / 3)

    # JEV's client, the model that grades again.
    monkeypatch.setattr(jev, "default_client", lambda: client)
    progress, receipt = await service.repair_question_semantic(
        "path",
        pending.question_id,
        action="correct",
        expected_answer=reference,
        reason="Only the first scoring point is actually met.",
    )

    assert receipt["result"] == "partial"
    assert len(progress.quiz_attempts) == 1
    repaired = progress.quiz_attempts[0]
    assert repaired.result == "partial"
    assert repaired.score_fraction == pytest.approx(2 / 3)
    assert repaired.mastery_estimate == pytest.approx(2 / 3)
    assert repaired.elo_delta is not None and repaired.elo_delta > 0
    assert progress.mastery_theta["kp1"] == pytest.approx(original_theta + repaired.elo_delta)
    (evidence,) = progress.learning_evidence
    assert (evidence.question_id, evidence.result) == (pending.question_id, "partial")
    assert evidence.quality == pytest.approx(2 / 3)
    stored = service.store.get_interaction("path", pending.question_id)
    assert stored is not None
    assert stored.result["grade_result"] == "partial"
    assert stored.result["s"] == pytest.approx(2 / 3)
    assert judge.requests == []


@pytest.mark.asyncio
async def test_non_routed_repair_still_uses_the_semantic_judge(judge):
    service = learning_service()
    service.register_question("path", plain_question("plain", "Name this.", "alpha"))
    judge.will_say("plain", "correct", "First.")
    judge.will_say("plain", "incorrect", "New key.")
    _, graded, _ = await service.grade_interaction_semantic(
        "path", answer="alpha", question_id="plain"
    )
    assert graded.result["result"] == "correct"
    assert graded.result["feedback"] == "First."

    progress, receipt = await service.repair_question_semantic(
        "path",
        "plain",
        action="correct",
        expected_answer="beta",
        reason="The key was wrong.",
    )

    asked = [(item["expected_answer"], item["answer"]) for [item] in judge.asked()]
    assert asked == [("alpha", "alpha"), ("beta", "alpha")]
    assert receipt["is_correct"] is False
    assert receipt["feedback"] == "New key."
    assert len(progress.quiz_attempts) == 1
    assert progress.quiz_attempts[0].result == "incorrect"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        "The answer is wrong.",
        '{"verdicts": []}',
        '{"verdicts": [{"question_id": "other", "result": "incorrect", "confidence": 1, "feedback": "x"}]}',
        '{"verdicts": [{"question_id": "plain", "result": "wrong", "confidence": 1, "feedback": "x"}]}',
    ],
)
async def test_unusable_judge_reply_keeps_the_stored_grade(judge, reply):
    service = learning_service()
    service.register_question("path", plain_question("plain", "Name this.", "alpha"))
    judge.will_say("plain", "correct", "First.")
    await service.grade_interaction_semantic("path", answer="alpha", question_id="plain")
    before = service.store.load("path")
    judge.answers.append(reply)

    with pytest.raises(MasteryInteractionError, match="No grade was saved"):
        await service.repair_question_semantic(
            "path", "plain", action="correct", expected_answer="beta", reason="Wrong key."
        )

    assert len(judge.requests) == 2
    assert service.store.load("path") == before
    stored = service.store.get_interaction("path", "plain")
    assert stored.question.expected_answer == "alpha"
    assert stored.result["result"] == "correct"


@pytest.mark.asyncio
async def test_an_unsure_judge_does_not_change_the_stored_grade(judge):
    service = learning_service()
    service.register_question("path", plain_question("plain", "Name this.", "alpha"))
    judge.will_say("plain", "correct", "First.")
    await service.grade_interaction_semantic("path", answer="alpha", question_id="plain")
    before = service.store.load("path")
    verdict = {"question_id": "plain", "result": "incorrect", "confidence": 0.2, "feedback": "?"}
    judge.answers.append(json.dumps({"verdicts": [verdict]}))

    with pytest.raises(MasteryInteractionError, match="remains uncertain"):
        await service.repair_question_semantic(
            "path", "plain", action="correct", expected_answer="beta", reason="Wrong key."
        )

    assert len(judge.requests) == 2
    assert service.store.load("path") == before
    stored = service.store.get_interaction("path", "plain")
    assert stored.question.expected_answer == "alpha"
    assert stored.result["result"] == "correct"
