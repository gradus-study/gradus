# MIT-licensed project file (not derived from DeepTutor sources).
"""Repairing exercises that were never graded, and exercises inside a group card."""

import pytest

from deeptutor.learning import fill_blank_jev as jev
from deeptutor.learning.models import InteractionStatus, MasteryInteraction
from tests.learning.grading_support import (
    ScriptedJev,
    first_grade,
    group_of,
    learning_service,
    plain_question,
    question,
    theta,
)

STEPS = "1. Set up the equation\n2. Solve for x\n3. Verify the root"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "expected"),
    [
        ("feedback_only", "5 km"),
        ("proof", "1. Given.\n2. Therefore."),
    ],
)
async def test_routed_ungraded_repair_never_counts_or_moves_theta(judge, route, expected):
    service = learning_service()
    pending = question(route=route, expected=expected, qid=f"q-{route}")
    graded = await first_grade(service, pending, "A learner reply")
    assert graded.result["is_correct"] is None
    assert service.store.load("path").quiz_attempts == []
    original_theta = theta(service)

    progress, receipt = await service.repair_question_semantic(
        "path",
        pending.question_id,
        action="correct",
        expected_answer=expected,
        reason="A challenge must not turn feedback into credit.",
    )

    assert receipt["result"] == "ungraded"
    assert receipt["is_correct"] is None
    assert progress.quiz_attempts == []
    assert theta(service) == pytest.approx(original_theta)
    assert judge.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "first_key", "answer", "corrected"),
    [
        pytest.param("numeric", "", "5000 m", "5 km", id="missing_key"),
        pytest.param(
            "essay",
            STEPS,
            "I set it up, solved it, and checked the answer.",
            STEPS,
            id="jev_timeout",
        ),
    ],
)
async def test_routed_never_graded_repair_cannot_mint_a_grade(
    monkeypatch, judge, route, first_key, answer, corrected
):
    """A challenge is not the learner's first submission.

    When the first pass could not grade (a missing key or a JEV timeout) the
    card holds no ``QuizAttempt`` and no evidence. Re-grading it now would
    write ``result=correct`` while the card stays ``ANSWERED``, the objective
    earns no credit and θ does not move. The repair must save only the new
    key and leave the card pending for the learner's real first submission.
    """
    service = learning_service()
    prompt = "Solve the equation step by step."
    pending = question(route=route, expected=first_key, qid="q-never-graded", prompt=prompt)
    timeout = ScriptedJev(RuntimeError("JEV timeout"))
    before = await first_grade(service, pending, answer, jev=timeout)
    assert before.result["grade_result"] == "feedback_only"
    assert before.status == InteractionStatus.ANSWERED
    assert before.result["final"] is False
    baseline = service.store.load("path")
    assert baseline.quiz_attempts == []
    assert baseline.pending_question.question_id == pending.question_id
    original_theta = theta(service)
    # Grading again would first build JEV's client, whatever the route.
    monkeypatch.setattr(
        jev,
        "default_client",
        lambda: (_ for _ in ()).throw(
            AssertionError("a never-graded card must not build a JEV client")
        ),
    )

    _, receipt = await service.repair_question_semantic(
        "path",
        pending.question_id,
        action="correct",
        expected_answer=corrected,
        reason="The first grading could not decide the answer.",
    )

    progress = service.store.load("path")
    assert progress.quiz_attempts == []
    assert theta(service) == pytest.approx(original_theta)
    assert progress.pending_question.question_id == pending.question_id
    assert progress.pending_question.expected_answer == corrected
    assert progress.pending_question.grading_profile["route"] == route
    assert (receipt["is_correct"], receipt["result"]) == (None, "ungraded")
    assert receipt["expected_answer"] == corrected
    stored = service.store.get_interaction("path", pending.question_id)
    assert stored.status == InteractionStatus.ANSWERED
    assert stored.result == before.result
    assert stored.result.get("corrected") is not True
    assert stored.result["result"] == "ungraded"
    assert stored.question.expected_answer == corrected
    assert stored.question.grading_profile["route"] == route
    assert judge.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("answered", [False, True], ids=["open", "answered"])
async def test_voiding_an_ungraded_exercise_stops_waiting_for_the_learner(judge, answered):
    service = learning_service()
    pending = question(route="numeric", expected="5 km", qid="q-open")
    service.register_question("path", pending)
    if answered:
        service.record_question_answer("path", "5000 m", interaction_id="q-open")
    assert service.store.load("path").pending_question.question_id == "q-open"
    assert service.store.get_active_interaction("path").interaction_id == "q-open"

    progress, receipt = await service.repair_question_semantic(
        "path", "q-open", action="void", reason="The exercise is broken."
    )

    assert (receipt["action"], receipt["is_correct"]) == ("void", None)
    assert progress.pending_question is None
    assert service.store.load("path").pending_question is None
    assert service.store.get_active_interaction("path") is None
    stored = service.store.get_interaction("path", "q-open")
    assert stored.status == InteractionStatus.ABANDONED
    assert progress.quiz_attempts == []
    assert judge.requests == []


@pytest.mark.asyncio
async def test_routed_leaf_inside_a_group_repairs_with_its_router(judge):
    service = learning_service()
    leaf_question = question(route="numeric", expected="5 km", qid="q-leaf")
    parent = group_of("g", leaf_question, plain_question("q-sibling", "Sibling question", "alpha"))
    parent_interaction = MasteryInteraction(
        interaction_id=parent.question_id,
        path_id="path",
        question=parent,
        status=InteractionStatus.GRADED,
    )
    service.store.mutate("path", lambda tx: tx.put_interaction(parent_interaction))
    await first_grade(service, leaf_question, "5000 m")

    def _link(tx):
        stored = tx.get_interaction(leaf_question.question_id)
        stored.result["group_question_id"] = parent.question_id
        tx.put_interaction(stored)

    service.store.mutate("path", _link)
    original_delta = service.store.load("path").quiz_attempts[-1].elo_delta
    assert original_delta is not None and original_delta > 0

    progress, receipt = await service.repair_question_semantic(
        "path",
        leaf_question.question_id,
        action="correct",
        expected_answer="5 km",
        reason="The learner challenged the leaf.",
    )

    assert receipt["result"] == "correct"
    assert len(progress.quiz_attempts) == 1
    assert progress.quiz_attempts[0].elo_delta == pytest.approx(original_delta)
    stored_parent = service.store.get_interaction("path", parent.question_id)
    assert stored_parent is not None
    assert stored_parent.result["results"][0]["question_id"] == leaf_question.question_id
    assert stored_parent.result["results"][0]["is_correct"] is True
    assert judge.requests == []


@pytest.mark.asyncio
async def test_routed_ungraded_group_leaf_rekey_updates_its_parent(judge):
    """A key-only repair must sync the parent's copy of the leaf question.

    ``_grade_group`` grades from ``parent.question.questions``. If the parent
    keeps the old key, the learner's next submission is graded against the
    wrong answer and overwrites the correction.
    """
    service = learning_service()
    leaf_question = question(route="numeric", expected="5 km", qid="q-leaf-rekey")
    sibling = plain_question("q-sibling-rekey", "Sibling question", "alpha")
    parent = group_of("g-rekey", leaf_question, sibling)
    service.register_question("path", parent)
    replies = {"q-leaf-rekey": "5000 m", "q-sibling-rekey": "alpha"}
    service.record_question_answer("path", "", interaction_id="g-rekey", answers=replies)
    undecided = {"result": "ungraded", "final": False, "is_correct": None}
    leaf = MasteryInteraction(
        interaction_id=leaf_question.question_id,
        path_id="path",
        question=leaf_question,
        # _grade_group commits even an undecided leaf as GRADED with
        # final=False; the parent stays the path's one active interaction.
        status=InteractionStatus.GRADED,
        user_answer="5000 m",
        result={"group_question_id": parent.question_id, **undecided},
    )
    service.store.mutate("path", lambda tx: tx.put_interaction(leaf))
    assert service.store.get_interaction("path", "g-rekey").status == InteractionStatus.ANSWERED

    progress, receipt = await service.repair_question_semantic(
        "path",
        leaf_question.question_id,
        action="correct",
        expected_answer="7 km",
        reason="The ungraded leaf's key was wrong.",
    )

    assert receipt["expected_answer"] == "7 km"
    assert progress.quiz_attempts == []
    stored_leaf = service.store.get_interaction("path", leaf_question.question_id)
    assert stored_leaf is not None
    assert stored_leaf.status == InteractionStatus.GRADED
    assert stored_leaf.result["final"] is False
    assert stored_leaf.result["result"] == "ungraded"
    assert stored_leaf.question.expected_answer == "7 km"
    stored_parent = service.store.get_interaction("path", parent.question_id)
    assert stored_parent is not None
    assert stored_parent.question.questions[0].expected_answer == "7 km"
    assert progress.pending_question is not None
    assert progress.pending_question.questions[0].expected_answer == "7 km"
    assert judge.requests == []
