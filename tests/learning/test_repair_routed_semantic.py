"""Synthetic tests for repairing routed book-exercise grades.

Repairing a routed exercise must re-run that exercise's own grader. The
semantic judge stays on the non-routed path only, because a routed card's
authority is its stored key and scoring points.
"""

from __future__ import annotations

import pytest

from deeptutor.learning.grader import Grader
from deeptutor.learning.models import (
    ErrorRecord,
    InteractionStatus,
    KnowledgePoint,
    KnowledgeType,
    LearningModule,
    LearningProgress,
    MasteryInteraction,
    PendingOption,
    PendingQuestion,
)
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore


class _ScriptedJev:
    """A JEV client that answers from a script, or raises a scripted failure."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    async def __call__(self, body: dict) -> dict:
        self.calls.append(body)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class _TurnEventStore:
    """A session store whose turn history is fixed for legacy option recovery."""

    def __init__(self, events):
        self.events = events

    async def get_turn_events(self, turn_id, after_seq=0):
        return self.events


def _legacy_ask_user_event(prompt: str, bodies: dict[str, str]) -> dict:
    """The card a legacy mastery question left in the turn history."""
    return {
        "type": "tool_call",
        "metadata": {
            "tool_name": "ask_user",
            "args": {
                "questions": [
                    {
                        "prompt": prompt,
                        "options": [
                            {"label": label, "description": body}
                            for label, body in bodies.items()
                        ],
                    }
                ]
            },
        },
    }


def _essay_response(*probabilities: float) -> dict:
    return {
        "answers": {
            f"point{index}": {"noul": probability}
            for index, probability in enumerate(probabilities, 1)
        }
    }


def _service(tmp_path) -> LearningService:
    service = LearningService(LearningStore(tmp_path))
    service.store.save(
        LearningProgress(
            book_id="path",
            modules=[
                LearningModule(
                    id="m",
                    name="Module",
                    order=0,
                    knowledge_points=[
                        KnowledgePoint(
                            id="kp1",
                            name="Units",
                            type=KnowledgeType.CONCEPT,
                            module_id="m",
                        )
                    ],
                )
            ],
        )
    )
    return service


def _routed(
    *,
    route: str,
    expected: str,
    qid: str,
    question_type: str = "short",
    prompt: str = "Question",
    practice_only: bool = False,
    options: list[PendingOption] | None = None,
    source_type: str = "book_exercise",
) -> PendingQuestion:
    provenance = {"source_type": source_type, "exercise_id": f"ex-{qid}"}
    if practice_only:
        provenance["practice_only"] = True
    return PendingQuestion(
        question_id=qid,
        knowledge_point_id="kp1",
        module_id="m",
        prompt=prompt,
        question_type=question_type,
        expected_answer=expected,
        options=list(options or []),
        provenance=provenance,
        grading_profile={"version": 1, "route": route},
    )


async def _grade_routed(service: LearningService, question: PendingQuestion, answer: str):
    _, interaction, _ = service.register_question("path", question)
    outcome = await Grader().grade(question, answer)
    return service.grade_book_exercise_interaction(
        "path",
        question_id=interaction.interaction_id,
        answer=answer,
        outcome=outcome.to_dict(),
    )


def _forbid_semantic(monkeypatch):
    """Any semantic-judge or semantic-binding call fails the test."""
    from deeptutor.learning import semantic_assessment as semantic

    async def _never(*_args, **_kwargs):
        raise AssertionError("the semantic judge must not run for a routed repair")

    monkeypatch.setattr(semantic, "judge_answers", _never)
    monkeypatch.setattr(semantic, "bind_question", _never)
    monkeypatch.setattr(semantic, "exact_with_reason_async", _never)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "expected", "answer", "question_type"),
    [
        ("numeric", "5 km", "5000 m", "short"),
        ("exact", "B", "B", "choice"),
    ],
)
async def test_routed_repair_recomputes_with_the_router_and_keeps_one_delta(
    tmp_path, monkeypatch, route, expected, answer, question_type
):
    service = _service(tmp_path)
    question = _routed(
        route=route,
        expected=expected,
        qid=f"q-{route}",
        question_type=question_type,
    )
    _, graded, _ = await _grade_routed(service, question, answer)
    assert graded.status == InteractionStatus.GRADED

    baseline = service.store.load("path")
    attempt = baseline.quiz_attempts[-1]
    original_delta = attempt.elo_delta
    original_theta = baseline.mastery_theta["kp1"]
    assert original_delta is not None and original_delta > 0

    _forbid_semantic(monkeypatch)
    from deeptutor.learning import semantic_assessment as semantic
    from deeptutor.learning.lesson_evidence import LessonUnavailable

    def _no_lesson(*_args, **_kwargs):
        raise LessonUnavailable("No lesson evidence is required for a routed key")

    # A routed exercise is graded by its own stored key; repair must not
    # demand the lesson packet the semantic path needs.
    monkeypatch.setattr(semantic, "validate_question", _no_lesson)

    progress, receipt = await service.repair_question_semantic(
        "path",
        question.question_id,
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
    stored = service.store.get_interaction("path", question.question_id)
    assert stored is not None
    assert stored.result["counted"] is True
    assert stored.result["grade_result"] == "correct"


@pytest.mark.asyncio
async def test_routed_repair_refreshes_delta_after_the_new_verdict(
    tmp_path, monkeypatch
):
    """The delta uses the repaired verdict's source and confidence.

    The first grade is a deterministic exact match; the corrected key sends
    the same answer through JEV. If the delta is refreshed before
    ``ai_graded``/``grade_confidence`` are updated, Elo computes it with the
    old deterministic source and misses the AI noise band.
    """
    from deeptutor.learning import fill_blank_jev as jev

    service = _service(tmp_path)
    question = _routed(route="numeric", expected="5", qid="q-source-flip")
    _, interaction, _ = await _grade_routed(service, question, "5")
    baseline = service.store.load("path")
    original = baseline.quiz_attempts[-1]
    assert original.ai_graded is False
    assert original.grade_confidence == pytest.approx(1.0)
    assert original.elo_delta is not None and original.elo_delta > 0

    _forbid_semantic(monkeypatch)
    monkeypatch.setattr(
        jev,
        "default_client",
        lambda: _ScriptedJev(
            {"answers": {"fb1": {"score": 0.5, "confidence": 0.9}}}
        ),
    )

    progress, receipt = await service.repair_question_semantic(
        "path",
        question.question_id,
        action="correct",
        expected_answer="x^2",
        reason="The corrected key is symbolic, so JEV decides the reply.",
    )

    assert receipt["result"] == "incorrect"
    repaired = progress.quiz_attempts[0]
    assert repaired.ai_graded is True
    assert repaired.grade_confidence == pytest.approx(0.9)
    assert repaired.score_fraction == pytest.approx(0.25)
    # s=0.25 sits inside the AI noise band around p≈0.24 at θ_before=1000,
    # so a correctly refreshed verdict yields no delta.
    assert repaired.elo_delta == pytest.approx(0.0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "corrected_key", "expected_result", "expected_correct", "seed_record"),
    [
        # A correct re-grade must not graduate a record inherited from an
        # earlier counted attempt.
        ("5000 m", "5 km", "correct", True, True),
        # An incorrect re-grade must not add a new error record.
        ("3 km", "5 km", "incorrect", False, False),
    ],
)
async def test_routed_practice_only_repair_stays_uncounted(
    tmp_path,
    monkeypatch,
    answer,
    corrected_key,
    expected_result,
    expected_correct,
    seed_record,
):
    service = _service(tmp_path)

    def _set_type(tx):
        # A real path knows the objective type; without it the review scheduler
        # is skipped for the wrong reason.
        tx.progress.knowledge_types["kp1"] = KnowledgeType.CONCEPT
        tx.touch()

    service.store.mutate("path", _set_type)
    question = _routed(
        route="numeric",
        expected="5 km",
        qid="q-practice",
        practice_only=True,
    )
    _, graded, _ = await _grade_routed(service, question, answer)
    assert graded.status == InteractionStatus.GRADED
    assert graded.result["is_correct"] is expected_correct
    baseline = service.store.load("path")
    attempt = baseline.quiz_attempts[-1]
    assert attempt.independent is False
    assert attempt.elo_delta is None
    assert baseline.error_records == []
    original_theta = baseline.mastery_theta.get("kp1") or service._theta_for(baseline, "kp1")

    _forbid_semantic(monkeypatch)

    def _seed(tx):
        # A record inherited from an earlier, counted attempt must survive a
        # practice-only correction exactly as it was.
        tx.progress.error_records.append(
            ErrorRecord(
                id="existing",
                question_id=question.question_id,
                knowledge_point_id="kp1",
                module_id="m",
                error_type="application",
                status="active",
            )
        )
        tx.touch()

    if seed_record:
        service.store.mutate("path", _seed)

    from deeptutor.learning.review_strategy import scheduler_for_path

    progress, receipt = await service.repair_question_semantic(
        "path",
        question.question_id,
        action="correct",
        expected_answer=corrected_key,
        reason="Practice cards can be challenged too.",
        scheduler=scheduler_for_path(service.store, "path"),
    )

    assert receipt["result"] == expected_result
    assert receipt["is_correct"] is expected_correct
    assert len(progress.quiz_attempts) == 1
    repaired = progress.quiz_attempts[0]
    assert repaired.independent is False
    assert repaired.elo_delta is None
    assert service.counted_attempts(progress.quiz_attempts, "kp1") == []
    assert (
        progress.mastery_theta.get("kp1") or service._theta_for(progress, "kp1")
    ) == pytest.approx(original_theta)
    if seed_record:
        assert [record.status for record in progress.error_records] == ["active"]
    else:
        assert progress.error_records == []
    assert progress.repetition_states == {}
    assert progress.review_queue == []


@pytest.mark.asyncio
async def test_routed_void_rolls_back_counted_mastery_and_review_state(
    tmp_path, monkeypatch
):
    """Voiding a counted card must revoke its theta and review schedule.

    The void branch marks every attempt voided and drops its evidence, so the
    objective has to be recomputed. Skipping the recompute would leave the
    revoked grade's theta, repetition state and review task in place.
    """
    from deeptutor.learning.review_strategy import scheduler_for_path

    service = _service(tmp_path)

    def _set_type(tx):
        tx.progress.knowledge_types["kp1"] = KnowledgeType.CONCEPT
        tx.touch()

    service.store.mutate("path", _set_type)
    question = _routed(route="numeric", expected="5 km", qid="q-void")
    scheduler = scheduler_for_path(service.store, "path")
    before = service.store.load("path")
    original_theta = service._theta_for(before, "kp1")

    _, interaction, _ = service.register_question("path", question)
    outcome = await Grader().grade(question, "5000 m")
    service.grade_book_exercise_interaction(
        "path",
        question_id=interaction.interaction_id,
        answer="5000 m",
        outcome=outcome.to_dict(),
        scheduler=scheduler,
    )
    graded = service.store.load("path")
    attempt = graded.quiz_attempts[-1]
    assert attempt.is_correct is True
    assert attempt.elo_delta is not None and attempt.elo_delta > 0
    assert graded.mastery_theta["kp1"] > original_theta
    assert "kp1" in graded.repetition_states
    assert [task.knowledge_point_id for task in graded.review_queue] == ["kp1"]

    _forbid_semantic(monkeypatch)

    progress, receipt = await service.repair_question_semantic(
        "path",
        question.question_id,
        action="void",
        reason="The exercise was voided.",
        scheduler=scheduler_for_path(service.store, "path"),
    )

    assert receipt["action"] == "void"
    assert progress.quiz_attempts[0].voided is True
    assert progress.mastery_theta["kp1"] == pytest.approx(original_theta)
    assert progress.repetition_states == {}
    assert progress.review_queue == []


@pytest.mark.asyncio
async def test_routed_practice_only_incorrect_repair_writes_no_error_record(
    tmp_path, monkeypatch
):
    service = _service(tmp_path)
    question = _routed(
        route="numeric",
        expected="5 km",
        qid="q-practice-wrong",
        practice_only=True,
    )
    _, graded, _ = await _grade_routed(service, question, "3 km")
    assert graded.result["is_correct"] is False
    assert service.store.load("path").error_records == []

    _forbid_semantic(monkeypatch)

    progress, receipt = await service.repair_question_semantic(
        "path",
        question.question_id,
        action="correct",
        expected_answer="5 km",
        reason="Practice cards never enter the error log.",
    )

    assert receipt["result"] == "incorrect"
    assert progress.error_records == []
    assert progress.quiz_attempts[0].elo_delta is None
    assert service.counted_attempts(progress.quiz_attempts, "kp1") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("source_type", ["book_exercise", "textbook"])
async def test_routed_repair_with_a_new_key_keeps_the_route(
    tmp_path, monkeypatch, source_type
):
    service = _service(tmp_path)
    question = _routed(
        route="numeric",
        expected="5 km",
        qid=f"q-rekey-{source_type}",
        source_type=source_type,
    )
    _, graded, _ = await _grade_routed(service, question, "3 km")
    assert graded.result["result"] == "incorrect"
    assert service.store.load("path").quiz_attempts[0].is_correct is False

    _forbid_semantic(monkeypatch)

    progress, receipt = await service.repair_question_semantic(
        "path",
        question.question_id,
        action="correct",
        expected_answer="3 km",
        reason="The stored key was wrong.",
    )

    assert receipt["result"] == "correct"
    stored = service.store.get_interaction("path", question.question_id)
    assert stored is not None
    # A new key drops key-specific metadata but must not turn a routed card
    # back into an ordinary one.
    assert Grader.is_routed_book_exercise(stored.question)
    assert stored.question.provenance["source_type"] == source_type
    assert stored.question.grading_profile["route"] == "numeric"
    assert len(progress.quiz_attempts) == 1
    assert progress.quiz_attempts[0].result == "correct"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "expected"),
    [
        ("feedback_only", "5 km"),
        ("proof", "1. Given.\n2. Therefore."),
    ],
)
async def test_routed_ungraded_repair_never_counts_or_moves_theta(
    tmp_path, monkeypatch, route, expected
):
    service = _service(tmp_path)
    question = _routed(route=route, expected=expected, qid=f"q-{route}")
    _, graded, _ = await _grade_routed(service, question, "A learner reply")
    assert graded.result["is_correct"] is None
    baseline = service.store.load("path")
    assert baseline.quiz_attempts == []
    original_theta = baseline.mastery_theta.get("kp1") or service._theta_for(baseline, "kp1")

    _forbid_semantic(monkeypatch)

    progress, receipt = await service.repair_question_semantic(
        "path",
        question.question_id,
        action="correct",
        expected_answer=expected,
        reason="A challenge must not turn feedback into credit.",
    )

    assert receipt["result"] == "ungraded"
    assert receipt["is_correct"] is None
    assert progress.quiz_attempts == []
    assert (
        progress.mastery_theta.get("kp1") or service._theta_for(progress, "kp1")
    ) == pytest.approx(original_theta)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["missing_key", "jev_timeout"])
async def test_routed_never_graded_repair_cannot_mint_a_grade(
    tmp_path, monkeypatch, failure
):
    """A challenge is not the learner's first submission.

    When the first pass could not grade (a missing key or a JEV timeout) the
    card holds no ``QuizAttempt`` and no evidence. Re-grading it now would
    write ``result=correct`` while the card stays ``ANSWERED``, the objective
    earns no credit and θ does not move. The repair must save only the new
    key and leave the card pending for the learner's real first submission.
    """
    from deeptutor.learning import fill_blank_jev as jev

    service = _service(tmp_path)
    if failure == "missing_key":
        question = _routed(route="numeric", expected="", qid="q-never-graded")
        answer = "5000 m"
        corrected = "5 km"
        first_outcome = await Grader().grade(question, answer)
    else:
        reference = "1. Set up the equation\n2. Solve for x\n3. Verify the root"
        question = _routed(
            route="essay",
            expected=reference,
            qid="q-never-graded",
            prompt="Solve the equation step by step.",
        )
        answer = "I set it up, solved it, and checked the answer."
        corrected = reference
        first_outcome = await Grader(
            jev_client=_ScriptedJev(RuntimeError("JEV timeout"))
        ).grade(question, answer)
    assert first_outcome.result == "feedback_only"

    _, interaction, _ = service.register_question("path", question)
    service.grade_book_exercise_interaction(
        "path",
        question_id=interaction.interaction_id,
        answer=answer,
        outcome=first_outcome.to_dict(),
    )
    baseline = service.store.load("path")
    assert baseline.quiz_attempts == []
    original_theta = baseline.mastery_theta.get("kp1") or service._theta_for(baseline, "kp1")
    first_stored = service.store.get_interaction("path", question.question_id)
    assert first_stored is not None
    assert first_stored.status == InteractionStatus.ANSWERED
    assert first_stored.result["final"] is False
    assert baseline.pending_question is not None
    assert baseline.pending_question.question_id == question.question_id

    _forbid_semantic(monkeypatch)

    async def _no_grade(*_args, **_kwargs):
        raise AssertionError("a never-graded card must not be re-graded by repair")

    monkeypatch.setattr(Grader, "grade", _no_grade)
    monkeypatch.setattr(
        jev,
        "default_client",
        lambda: (_ for _ in ()).throw(
            AssertionError("a never-graded card must not build a JEV client")
        ),
    )

    _, receipt = await service.repair_question_semantic(
        "path",
        question.question_id,
        action="correct",
        expected_answer=corrected,
        reason="The first grading could not decide the answer.",
    )

    progress = service.store.load("path")
    assert progress.quiz_attempts == []
    assert (
        progress.mastery_theta.get("kp1") or service._theta_for(progress, "kp1")
    ) == pytest.approx(original_theta)
    assert progress.pending_question is not None
    assert progress.pending_question.question_id == question.question_id
    assert progress.pending_question.expected_answer == corrected
    assert receipt["is_correct"] is None
    assert receipt["result"] == "ungraded"
    assert receipt["expected_answer"] == corrected
    stored = service.store.get_interaction("path", question.question_id)
    assert stored is not None
    assert stored.status == InteractionStatus.ANSWERED
    assert stored.result["final"] is False
    assert stored.result.get("corrected") is not True
    assert stored.result["result"] == "ungraded"
    assert stored.question.expected_answer == corrected
    assert stored.question.grading_profile["route"] == question.grading_profile["route"]


@pytest.mark.asyncio
async def test_routed_repair_strips_the_answer_before_grading(tmp_path, monkeypatch):
    """Repair grades the same trimmed reply the first submission did."""
    service = _service(tmp_path)
    question = _routed(route="numeric", expected="5 km", qid="q-strip")
    _, interaction, _ = await _grade_routed(service, question, "5000 m")

    def _pad(tx):
        tx.progress.quiz_attempts[-1].user_answer = "  5000 m  "
        stored = tx.get_interaction(interaction.interaction_id)
        stored.user_answer = "  5000 m  "
        tx.put_interaction(stored)

    service.store.mutate("path", _pad)
    _forbid_semantic(monkeypatch)

    graded_answers: list[str] = []
    original_grade = Grader.grade

    async def _record(self, pending, answer):
        graded_answers.append(answer)
        return await original_grade(self, pending, answer)

    monkeypatch.setattr(Grader, "grade", _record)

    progress, receipt = await service.repair_question_semantic(
        "path",
        question.question_id,
        action="correct",
        expected_answer="5 km",
        reason="The learner challenged the verdict.",
    )

    assert graded_answers == ["5000 m"]
    assert receipt["result"] == "correct"
    assert len(progress.quiz_attempts) == 1


@pytest.mark.asyncio
async def test_routed_choice_repair_resolves_a_stored_option_body(
    tmp_path, monkeypatch
):
    """A stored option body must be re-read as its label before the exact route."""
    service = _service(tmp_path)
    question = _routed(
        route="exact",
        expected="B",
        qid="q-choice-body",
        question_type="choice",
        options=[
            PendingOption(label="A", body="London"),
            PendingOption(label="B", body="Paris"),
        ],
    )
    _, interaction, _ = service.register_question("path", question)
    first_outcome = await Grader().grade(question, "B")
    assert first_outcome.result == "correct"
    # The stored reply is the option body, the form a composer submission
    # leaves behind; the repair has to resolve it to the label again.
    service.grade_book_exercise_interaction(
        "path",
        question_id=interaction.interaction_id,
        answer="Paris",
        outcome=first_outcome.to_dict(),
    )
    baseline = service.store.load("path")
    original = baseline.quiz_attempts[-1]
    assert original.user_answer == "Paris"
    original_delta = original.elo_delta
    original_theta = baseline.mastery_theta["kp1"]
    assert original_delta is not None and original_delta > 0

    _forbid_semantic(monkeypatch)

    progress, receipt = await service.repair_question_semantic(
        "path",
        question.question_id,
        action="correct",
        expected_answer="B",
        reason="The learner challenged a typed option body.",
    )

    assert receipt["result"] == "correct"
    assert receipt["is_correct"] is True
    assert len(progress.quiz_attempts) == 1
    assert progress.quiz_attempts[0].result == "correct"
    assert progress.quiz_attempts[0].elo_delta == pytest.approx(original_delta)
    assert progress.mastery_theta["kp1"] == pytest.approx(original_theta)


@pytest.mark.asyncio
async def test_routed_choice_repair_recovers_legacy_label_only_options(
    tmp_path, monkeypatch
):
    """A legacy card stored only A/B/C; the turn's ask_user card has the bodies.

    The card-answer adapter recovers those bodies before grading. Repair must
    reuse the same resolution, or a learner who typed "Paris" looks like they
    chose nothing and the challenge stays undecided.
    """
    from deeptutor.learning.pending import has_option_bodies

    service = _service(tmp_path)
    prompt = "Which city is the capital of France?"
    bodies = {"A": "London", "B": "Paris", "C": "Rome"}
    question = _routed(
        route="exact",
        expected="B",
        qid="q-choice-legacy",
        question_type="choice",
        prompt=prompt,
        # The legacy registration persisted the bare labels as bodies.
        options=[PendingOption(label=label, body=label) for label in bodies],
    )
    assert not has_option_bodies(question.choice_map)
    monkeypatch.setattr(
        "deeptutor.capabilities.mastery.choices.session_reader",
        lambda: _TurnEventStore([_legacy_ask_user_event(prompt, bodies)]),
    )
    _, interaction, _ = service.register_question(
        "path", question, turn_id="turn-legacy"
    )
    first_outcome = await Grader().grade(question, "B")
    assert first_outcome.result == "correct"
    # The stored reply is the option body, as a composer submission leaves it.
    service.grade_book_exercise_interaction(
        "path",
        question_id=interaction.interaction_id,
        answer="Paris",
        outcome=first_outcome.to_dict(),
    )
    assert service.store.load("path").quiz_attempts[-1].user_answer == "Paris"

    _forbid_semantic(monkeypatch)

    progress, receipt = await service.repair_question_semantic(
        "path",
        question.question_id,
        action="correct",
        expected_answer="B",
        reason="The learner challenged a typed option body on a legacy card.",
    )

    assert receipt["result"] == "correct"
    assert receipt["is_correct"] is True
    assert len(progress.quiz_attempts) == 1
    assert progress.quiz_attempts[0].result == "correct"


@pytest.mark.asyncio
async def test_routed_choice_repair_accepts_legacy_body_key_after_recovery(
    tmp_path, monkeypatch
):
    """A legacy label-only card accepts the corrected key as the option body.

    The card stored only A/B/C, so "Paris" identifies no stored option until
    the posing turn's option bodies are recovered. Recovery must happen before
    the key check, or the challenge is rejected with "The corrected key must
    identify one stored option" and the card can never be repaired.
    """
    from deeptutor.learning.pending import has_option_bodies

    service = _service(tmp_path)
    prompt = "Which city is the capital of France?"
    bodies = {"A": "London", "B": "Paris", "C": "Rome"}
    question = _routed(
        route="exact",
        expected="A",
        qid="q-choice-legacy-body-key",
        question_type="choice",
        prompt=prompt,
        # The legacy registration persisted the bare labels as bodies.
        options=[PendingOption(label=label, body=label) for label in bodies],
    )
    assert not has_option_bodies(question.choice_map)
    monkeypatch.setattr(
        "deeptutor.capabilities.mastery.choices.session_reader",
        lambda: _TurnEventStore([_legacy_ask_user_event(prompt, bodies)]),
    )
    _, interaction, _ = service.register_question(
        "path", question, turn_id="turn-legacy-body-key"
    )
    first_outcome = await Grader().grade(question, "B")
    assert first_outcome.result == "incorrect"
    service.grade_book_exercise_interaction(
        "path",
        question_id=interaction.interaction_id,
        answer="Paris",
        outcome=first_outcome.to_dict(),
    )
    assert service.store.load("path").quiz_attempts[-1].user_answer == "Paris"

    _forbid_semantic(monkeypatch)

    progress, receipt = await service.repair_question_semantic(
        "path",
        question.question_id,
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
    stored = service.store.get_interaction("path", question.question_id)
    assert stored is not None
    assert stored.question.expected_answer == "B"


@pytest.mark.asyncio
async def test_routed_choice_repair_aborts_when_legacy_options_cannot_recover(
    tmp_path, monkeypatch
):
    """Failed option recovery is ungraded, never a guess or a silent rewrite.

    With the bodies gone, "Paris" cannot be mapped onto the label-only card.
    The repair must produce the feedback-only receipt and abort, leaving the
    stored grade exactly as it was.
    """
    from deeptutor.learning.service import MasteryInteractionError

    service = _service(tmp_path)
    prompt = "Which city is the capital of France?"
    question = _routed(
        route="exact",
        expected="B",
        qid="q-choice-legacy-unrecoverable",
        question_type="choice",
        prompt=prompt,
        # The legacy registration persisted the bare labels as bodies.
        options=[PendingOption(label=label, body=label) for label in "ABC"],
    )
    # Recovery finds no posing turn card, so the bodies stay unrecoverable.
    monkeypatch.setattr(
        "deeptutor.capabilities.mastery.choices.session_reader",
        lambda: _TurnEventStore([]),
    )
    _, interaction, _ = service.register_question(
        "path", question, turn_id="turn-legacy-unrecoverable"
    )
    first_outcome = await Grader().grade(question, "B")
    assert first_outcome.result == "correct"
    service.grade_book_exercise_interaction(
        "path",
        question_id=interaction.interaction_id,
        answer="Paris",
        outcome=first_outcome.to_dict(),
    )
    baseline = service.store.load("path")
    original_attempt = baseline.quiz_attempts[-1].model_copy(deep=True)
    original_theta = baseline.mastery_theta.get("kp1") or service._theta_for(baseline, "kp1")

    _forbid_semantic(monkeypatch)

    async def _no_regrade(*_args, **_kwargs):
        raise AssertionError("an unreadable legacy choice must not reach the grader")

    monkeypatch.setattr(Grader, "grade", _no_regrade)

    with pytest.raises(MasteryInteractionError, match="stored grade is unchanged"):
        await service.repair_question_semantic(
            "path",
            question.question_id,
            action="correct",
            expected_answer="B",
            reason="The learner challenged a typed option body on a legacy card.",
        )

    stored = service.store.load("path")
    assert stored.quiz_attempts[-1] == original_attempt
    assert (
        stored.mastery_theta.get("kp1") or service._theta_for(stored, "kp1")
    ) == pytest.approx(original_theta)
    stored_interaction = service.store.get_interaction("path", question.question_id)
    assert stored_interaction is not None
    assert stored_interaction.user_answer == "Paris"


@pytest.mark.asyncio
async def test_routed_choice_repair_with_unreadable_answer_stays_ungraded(
    tmp_path, monkeypatch
):
    """Prose that names no single option is ungraded, never a guess.

    A challenge to a card with no attempt only saves its key; the
    unreadable reply is left exactly as the learner submitted it.
    """
    from deeptutor.learning import fill_blank_jev as jev

    service = _service(tmp_path)
    question = _routed(
        route="exact",
        expected="B",
        qid="q-choice-unreadable",
        question_type="choice",
        options=[
            PendingOption(label="A", body="London"),
            PendingOption(label="B", body="Paris"),
        ],
    )
    _, interaction, _ = service.register_question("path", question)
    service.record_question_answer(
        "path",
        "I cannot decide which one.",
        interaction_id=interaction.interaction_id,
    )
    baseline = service.store.load("path")
    assert baseline.quiz_attempts == []
    original_theta = baseline.mastery_theta.get("kp1") or service._theta_for(baseline, "kp1")

    _forbid_semantic(monkeypatch)

    async def _no_grade(*_args, **_kwargs):
        raise AssertionError("a never-graded card must not be re-graded by repair")

    monkeypatch.setattr(Grader, "grade", _no_grade)
    monkeypatch.setattr(
        jev,
        "default_client",
        lambda: (_ for _ in ()).throw(
            AssertionError("a never-graded card must not build a JEV client")
        ),
    )

    progress, receipt = await service.repair_question_semantic(
        "path",
        question.question_id,
        action="correct",
        expected_answer="B",
        reason="The learner challenged an unreadable pick.",
    )

    assert receipt["result"] == ""
    assert receipt["is_correct"] is None
    assert progress.quiz_attempts == []
    assert (
        progress.mastery_theta.get("kp1") or service._theta_for(progress, "kp1")
    ) == pytest.approx(original_theta)
    stored = service.store.get_interaction("path", question.question_id)
    assert stored is not None
    assert stored.status == InteractionStatus.ANSWERED
    assert stored.user_answer == "I cannot decide which one."
    assert stored.result == {}
    assert stored.question.expected_answer == "B"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["timeout", "low_confidence"])
async def test_routed_counted_repair_that_becomes_ungraded_keeps_the_stored_grade(
    tmp_path, monkeypatch, failure
):
    """An indeterminate re-grade must not rewrite a counted attempt or its θ.

    A prose exercise can be counted on the first pass and then come back
    ``feedback_only`` on repair (JEV timeout or confidence below the counting
    threshold). Turning the existing attempt into ``ungraded`` would both
    invent a negative Elo delta and leave evidence update without a result.
    """
    from deeptutor.learning import fill_blank_jev as jev
    from deeptutor.learning.service import MasteryInteractionError

    service = _service(tmp_path)
    reference = "Photosynthesis stores energy in glucose."
    question = _routed(
        route="essay",
        expected=reference,
        qid="q-essay-ungraded",
        prompt="Explain photosynthesis.",
    )
    answer = "Light energy becomes chemical energy in glucose."
    _, interaction, _ = service.register_question("path", question)
    outcome = await Grader(jev_client=_ScriptedJev(_essay_response(1.0))).grade(
        question, answer
    )
    service.grade_book_exercise_interaction(
        "path",
        question_id=interaction.interaction_id,
        answer=answer,
        outcome=outcome.to_dict(),
    )
    baseline = service.store.load("path")
    attempt = baseline.quiz_attempts[-1]
    original_delta = attempt.elo_delta
    original_theta = baseline.mastery_theta["kp1"]
    assert attempt.result == "correct"
    assert original_delta is not None and original_delta > 0

    _forbid_semantic(monkeypatch)
    repair_client = (
        _ScriptedJev(RuntimeError("JEV timeout"))
        if failure == "timeout"
        else _ScriptedJev(_essay_response(0.51))
    )
    monkeypatch.setattr(
        jev,
        "default_client",
        lambda: repair_client,
    )

    with pytest.raises(MasteryInteractionError):
        await service.repair_question_semantic(
            "path",
            question.question_id,
            action="correct",
            expected_answer=reference,
            reason="The learner challenged the prose verdict.",
        )

    stored_progress = service.store.load("path")
    assert len(stored_progress.quiz_attempts) == 1
    repaired = stored_progress.quiz_attempts[0]
    assert repaired.result == "correct"
    assert repaired.is_correct is True
    assert repaired.elo_delta == pytest.approx(original_delta)
    assert stored_progress.mastery_theta["kp1"] == pytest.approx(original_theta)
    assert stored_progress.error_records == []
    evidence = next(
        event
        for event in stored_progress.learning_evidence
        if event.question_id == question.question_id
    )
    assert evidence.result == "correct"
    assert evidence.quality == pytest.approx(1.0)
    stored = service.store.get_interaction("path", question.question_id)
    assert stored is not None
    assert stored.result["result"] == "correct"
    assert stored.result["grade_result"] == "correct"
    assert stored.result.get("corrected") is not True


@pytest.mark.asyncio
async def test_routed_partial_repair_syncs_the_evidence_quality(tmp_path, monkeypatch):
    """A repaired partial attempt must carry its new fraction into evidence."""
    from deeptutor.learning import fill_blank_jev as jev

    service = _service(tmp_path)
    reference = "1. Set up the equation\n2. Solve for x\n3. Verify the root"
    question = _routed(
        route="essay",
        expected=reference,
        qid="q-partial",
        prompt="Solve the equation step by step.",
    )
    answer = "I set it up, solved it, and checked the answer."
    _, interaction, _ = service.register_question("path", question)
    outcome = await Grader(
        jev_client=_ScriptedJev(_essay_response(0.0, 0.0, 1.0))
    ).grade(question, answer)
    assert outcome.result == "partial" and outcome.counted is True
    service.grade_book_exercise_interaction(
        "path",
        question_id=interaction.interaction_id,
        answer=answer,
        outcome=outcome.to_dict(),
    )
    baseline = service.store.load("path")
    original_theta = baseline.mastery_theta["kp1"]
    assert baseline.quiz_attempts[-1].mastery_estimate == pytest.approx(1 / 3)

    _forbid_semantic(monkeypatch)
    monkeypatch.setattr(
        jev,
        "default_client",
        lambda: _ScriptedJev(_essay_response(1.0, 0.0, 1.0)),
    )

    progress, receipt = await service.repair_question_semantic(
        "path",
        question.question_id,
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
    assert progress.mastery_theta["kp1"] == pytest.approx(
        original_theta + repaired.elo_delta
    )
    evidence = next(
        event
        for event in progress.learning_evidence
        if event.question_id == question.question_id
    )
    assert evidence.result == "partial"
    assert evidence.quality == pytest.approx(2 / 3)
    stored = service.store.get_interaction("path", question.question_id)
    assert stored is not None
    assert stored.result["grade_result"] == "partial"
    assert stored.result["s"] == pytest.approx(2 / 3)


@pytest.mark.asyncio
async def test_routed_leaf_inside_a_group_repairs_with_its_router(tmp_path, monkeypatch):
    service = _service(tmp_path)
    leaf_question = _routed(route="numeric", expected="5 km", qid="q-leaf")
    sibling = PendingQuestion(
        question_id="q-sibling",
        knowledge_point_id="kp1",
        module_id="m",
        prompt="Sibling question",
        question_type="short",
        expected_answer="alpha",
    )
    parent = PendingQuestion(
        question_id="g",
        knowledge_point_id="kp1",
        module_id="m",
        prompt="Group card",
        question_type="group",
        questions=[leaf_question, sibling],
    )
    leaf = MasteryInteraction(
        interaction_id=leaf_question.question_id,
        path_id="path",
        question=leaf_question,
        status=InteractionStatus.ANSWERED,
        user_answer="5000 m",
    )
    parent_interaction = MasteryInteraction(
        interaction_id=parent.question_id,
        path_id="path",
        question=parent,
        status=InteractionStatus.GRADED,
    )

    def _insert(tx):
        tx.put_interaction(parent_interaction)
        tx.put_interaction(leaf)

    service.store.mutate("path", _insert)

    outcome = await Grader().grade(leaf_question, "5000 m")
    service.grade_book_exercise_interaction(
        "path",
        question_id=leaf_question.question_id,
        answer="5000 m",
        outcome=outcome.to_dict(),
    )

    def _link(tx):
        stored = tx.get_interaction(leaf_question.question_id)
        stored.result["group_question_id"] = parent.question_id
        tx.put_interaction(stored)

    service.store.mutate("path", _link)
    baseline = service.store.load("path")
    original_delta = baseline.quiz_attempts[-1].elo_delta
    assert original_delta is not None and original_delta > 0

    _forbid_semantic(monkeypatch)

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


@pytest.mark.asyncio
async def test_routed_ungraded_group_leaf_rekey_updates_its_parent(
    tmp_path, monkeypatch
):
    """A key-only repair must sync the parent's copy of the leaf question.

    ``_grade_group`` grades from ``parent.question.questions``. If the parent
    keeps the old key, the learner's next submission is graded against the
    wrong answer and overwrites the correction.
    """
    service = _service(tmp_path)
    leaf_question = _routed(route="numeric", expected="5 km", qid="q-leaf-rekey")
    sibling = PendingQuestion(
        question_id="q-sibling-rekey",
        knowledge_point_id="kp1",
        module_id="m",
        prompt="Sibling question",
        question_type="short",
        expected_answer="alpha",
    )
    parent = PendingQuestion(
        question_id="g-rekey",
        knowledge_point_id="kp1",
        module_id="m",
        prompt="Group card",
        question_type="group",
        questions=[leaf_question, sibling],
    )
    leaf = MasteryInteraction(
        interaction_id=leaf_question.question_id,
        path_id="path",
        question=leaf_question,
        # _grade_group commits even an undecided leaf as GRADED with
        # final=False; the parent stays the path's one active interaction.
        status=InteractionStatus.GRADED,
        user_answer="5000 m",
        result={
            "group_question_id": parent.question_id,
            "result": "ungraded",
            "final": False,
            "is_correct": None,
        },
    )
    parent_interaction = MasteryInteraction(
        interaction_id=parent.question_id,
        path_id="path",
        question=parent,
        status=InteractionStatus.ANSWERED,
    )

    def _insert(tx):
        tx.put_interaction(parent_interaction)
        tx.put_interaction(leaf)
        tx.progress.pending_question = parent
        tx.touch()

    service.store.mutate("path", _insert)
    _forbid_semantic(monkeypatch)

    async def _no_grade(*_args, **_kwargs):
        raise AssertionError("a never-graded leaf must not be re-graded by repair")

    monkeypatch.setattr(Grader, "grade", _no_grade)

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
    assert stored_leaf.question.expected_answer == "7 km"
    stored_parent = service.store.get_interaction("path", parent.question_id)
    assert stored_parent is not None
    assert stored_parent.question.questions[0].expected_answer == "7 km"
    assert progress.pending_question is not None
    assert progress.pending_question.questions[0].expected_answer == "7 km"


@pytest.mark.asyncio
async def test_non_routed_repair_still_uses_the_semantic_judge(tmp_path, monkeypatch):
    from deeptutor.learning import semantic_assessment as semantic

    service = _service(tmp_path)
    question = PendingQuestion(
        question_id="plain",
        knowledge_point_id="kp1",
        module_id="m",
        prompt="Name this.",
        question_type="short",
        expected_answer="alpha",
    )
    service.register_question("path", question)
    calls = []

    async def defer_exact(_question, _answer):
        # This venv's asyncio.to_thread never wakes (even for a bare lambda),
        # so keep the deterministic check on the loop; the judge still runs.
        return None, "not_fill_blank"

    monkeypatch.setattr(semantic, "exact_with_reason_async", defer_exact)

    async def first_judge(_config, items):
        calls.append(items)
        return {
            "plain": semantic.Verdict(result="correct", confidence=0.99, feedback="First.")
        }

    monkeypatch.setattr(semantic, "judge_answers", first_judge)
    await service.grade_interaction_semantic("path", answer="alpha", question_id="plain")

    async def repair_judge(_config, items):
        calls.append(items)
        return {
            "plain": semantic.Verdict(result="incorrect", confidence=0.99, feedback="New key.")
        }

    monkeypatch.setattr(semantic, "judge_answers", repair_judge)
    progress, receipt = await service.repair_question_semantic(
        "path",
        "plain",
        action="correct",
        expected_answer="beta",
        reason="The key was wrong.",
    )

    assert len(calls) == 2
    assert receipt["is_correct"] is False
    assert progress.quiz_attempts[0].result == "incorrect"
