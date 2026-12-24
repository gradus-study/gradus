"""Synthetic tests for the book-exercise grader routes."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from deeptutor.learning.grader import GradeOutcome, Grader, GraderConfig
from deeptutor.learning.models import PendingQuestion


def question(
    *,
    route: str,
    expected: str = "",
    prompt: str = "Question",
    question_type: str = "short",
    qid: str = "q1",
) -> PendingQuestion:
    return PendingQuestion(
        question_id=qid,
        knowledge_point_id="kp1",
        module_id="m",
        prompt=prompt,
        question_type=question_type,
        expected_answer=expected,
        provenance={"source_type": "book_exercise", "exercise_id": "bx-synth"},
        grading_profile={"version": 1, "route": route},
    )


class FakeJev:
    """A scripted JEV client. Each call pops the next response."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    async def __call__(self, body: dict) -> dict:
        self.calls.append(body)
        if not self.responses:
            raise AssertionError("unexpected JEV call")
        return self.responses.pop(0)


def essay_response(*probabilities: float) -> dict:
    return {
        "answers": {
            f"point{index}": {"noul": probability}
            for index, probability in enumerate(probabilities, 1)
        }
    }


@pytest.mark.asyncio
async def test_exact_choice_uses_label_comparison_without_ai():
    outcome = await Grader().grade(
        question(route="exact", expected="B", question_type="choice"), " b "
    )
    assert isinstance(outcome, GradeOutcome)
    assert outcome.result == "correct"
    assert outcome.s == 1.0
    assert outcome.ai_graded is False
    assert outcome.counted is True


@pytest.mark.asyncio
async def test_exact_fill_blank_reuses_deterministic_math_check():
    outcome = await Grader().grade(
        question(route="exact", expected="1/2", prompt="x = ____"),
        "0.5",
    )
    assert outcome.result == "correct"
    assert outcome.ai_graded is False
    assert outcome.counted is True


@pytest.mark.asyncio
@pytest.mark.parametrize("question_type", ["short", "choice"])
async def test_exact_without_an_answer_key_is_feedback_only(question_type):
    outcome = await Grader().grade(
        question(
            route="exact",
            expected="",
            question_type=question_type,
            prompt="Choose one:",
        ),
        "A",
    )
    assert outcome.result == "feedback_only"
    assert outcome.confidence == 0.0
    assert outcome.counted is False


@pytest.mark.asyncio
async def test_exact_deferred_numeric_match_is_never_fuzzy_matched(monkeypatch):
    from deeptutor.learning import fill_blank

    # ``fill_blank`` defers decimal comparisons as ``numeric_only``. The old
    # short-answer similarity fallback then accepted 3.14 for 3.1 at 0.85.
    monkeypatch.setattr(
        fill_blank,
        "decide",
        lambda *_args, **_kwargs: fill_blank.Decision(None, "numeric_only", ""),
    )
    outcome = await Grader().grade(
        question(route="exact", expected="3.1", prompt="x = ____"),
        "3.14",
    )
    assert outcome.result == "feedback_only"
    assert outcome.counted is False
    assert outcome.ai_graded is False


@pytest.mark.asyncio
async def test_exact_deferred_match_can_go_to_jev(monkeypatch):
    from deeptutor.learning import fill_blank

    monkeypatch.setattr(
        fill_blank,
        "decide",
        lambda *_args, **_kwargs: fill_blank.Decision(None, "numeric_only", ""),
    )
    client = FakeJev({"answers": {"fb1": {"score": 2, "confidence": 0.95}}})
    outcome = await Grader(jev_client=client).grade(
        question(route="exact", expected="3.1", prompt="x = ____"),
        "3.14",
    )
    assert outcome.result == "correct"
    assert outcome.ai_graded is True
    assert outcome.counted is True
    assert client.calls


@pytest.mark.asyncio
async def test_exact_short_answer_without_a_blank_defers_to_the_judge():
    # A short answer is only deterministic when it is a fill-in-the-blank
    # leaf. A qbank ``short`` card whose prompt has no slot must go to JEV.
    client = FakeJev({"answers": {"fb1": {"score": 2, "confidence": 0.95}}})
    outcome = await Grader(jev_client=client).grade(
        question(
            route="exact",
            expected="x + 1",
            prompt="Write the simplified expression.",
        ),
        "x+1",
    )
    assert outcome.result == "correct"
    assert outcome.ai_graded is True
    assert client.calls


@pytest.mark.asyncio
async def test_exact_textual_standard_defers_before_the_math_check(monkeypatch):
    # ``looks_textual`` is the existing semantic contract: word answers are
    # judged semantically even when the stored key would parse as a literal.
    from deeptutor.learning import fill_blank

    monkeypatch.setattr(
        fill_blank,
        "decide",
        lambda *_args, **_kwargs: fill_blank.Decision("correct", None, ""),
    )
    client = FakeJev({"answers": {"fb1": {"score": 2, "confidence": 0.95}}})
    outcome = await Grader(jev_client=client).grade(
        question(
            route="exact",
            expected="carbon dioxide",
            prompt="The gas is ____.",
        ),
        "carbon dioxide",
    )
    assert outcome.result == "correct"
    assert outcome.ai_graded is True
    assert client.calls


@pytest.mark.asyncio
async def test_exact_vetoed_profile_defers_to_the_judge():
    # JEV may veto the deterministic path, never grant it.
    client = FakeJev({"answers": {"fb1": {"score": 2, "confidence": 0.95}}})
    pending = question(route="exact", expected="1/2", prompt="x = ____")
    pending = pending.model_copy(
        update={
            "grading_profile": {
                "version": 1,
                "route": "exact",
                "status": "ok",
                "deterministic": "vetoed",
            }
        }
    )
    outcome = await Grader(jev_client=client).grade(pending, "0.5")
    assert outcome.result == "correct"
    assert outcome.ai_graded is True
    assert client.calls


@pytest.mark.asyncio
async def test_exact_prompt_form_requirement_reaches_the_math_check(monkeypatch):
    # A prompt asking to simplify/factor/expand must require the same form,
    # exactly as ``semantic_assessment.exact_with_reason`` does.
    from deeptutor.learning import fill_blank

    seen: dict[str, bool] = {}

    def _decide(_standards, _answer, *, require_form=False):
        seen["require_form"] = require_form
        return fill_blank.Decision(None, "form_required", "")

    monkeypatch.setattr(fill_blank, "decide", _decide)
    client = FakeJev({"answers": {"fb1": {"score": 2, "confidence": 0.95}}})
    outcome = await Grader(jev_client=client).grade(
        question(route="exact", expected="(x + 1)^2", prompt="Simplify: ____"),
        "x^2 + 2x + 1",
    )
    assert seen["require_form"] is True
    assert outcome.ai_graded is True
    assert client.calls


@pytest.mark.asyncio
@pytest.mark.parametrize(("reference", "answer"), [("True", "对"), ("错误", "F")])
async def test_true_false_spellings_are_exact(reference, answer):
    outcome = await Grader().grade(
        question(route="true_false", expected=reference, question_type="true_false"),
        answer,
    )
    assert outcome.result == "correct"
    assert outcome.ai_graded is False


@pytest.mark.asyncio
async def test_true_false_with_an_unparseable_key_is_not_graded_wrong():
    # An answer key that is not a boolean is a broken key, not evidence that
    # the learner was wrong. Counting it would write a false incorrect.
    outcome = await Grader().grade(
        question(route="true_false", expected="maybe", question_type="true_false"),
        "true",
    )
    assert outcome.result == "feedback_only"
    assert outcome.counted is False
    assert outcome.confidence == 0.0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reference", "answer"),
    [
        ("5 km", "5000 m"),
        ("5km", "5000m"),
        ("1.5 m", "150 cm"),
        ("1,200 m", "1.2 km"),
        ("3.0e8", "3×10^8"),
        ("3.0e8", "3 x 10^8"),
        ("1.250 g", "1250 mg"),
        ("７２ km/h", "20 m/s"),
        ("１２３４ m", "1,234 m"),
        ("1 L", "1000 cm3"),
    ],
)
async def test_numeric_units_prefixes_and_scientific_notation(reference, answer):
    outcome = await Grader().grade(question(route="numeric", expected=reference), answer)
    assert outcome.result == "correct", (reference, answer, outcome)
    assert outcome.ai_graded is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reference", "answer"),
    [
        ("1 Pa", "1 N/m2"),
        ("1 W", "1 J/s"),
        ("1 kg/m3", "1 g/L"),
        ("1000 kg/m3", "1 g/mL"),
    ],
)
async def test_derived_units_are_compared_in_base_dimensions(reference, answer):
    outcome = await Grader().grade(question(route="numeric", expected=reference), answer)
    assert outcome.result == "correct", (reference, answer, outcome)
    assert outcome.ai_graded is False


@pytest.mark.asyncio
async def test_derived_unit_conversion_detects_a_real_value_mismatch():
    outcome = await Grader().grade(
        question(route="numeric", expected="1 kg/m3"), "1 g/mL"
    )
    assert outcome.result == "incorrect"
    assert outcome.ai_graded is False


@pytest.mark.asyncio
async def test_numeric_respects_reference_significant_figures():
    loose = await Grader().grade(question(route="numeric", expected="3.1"), "3.14")
    strict = await Grader().grade(question(route="numeric", expected="3.14"), "3.2")
    assert loose.result == "correct"
    assert strict.result == "incorrect"


@pytest.mark.asyncio
async def test_numeric_unparseable_falls_back_to_jev():
    client = FakeJev({"answers": {"fb1": {"score": 2}}})
    outcome = await Grader(jev_client=client).grade(
        question(route="numeric", expected="x + y"), "y + x"
    )
    assert outcome.result == "correct"
    assert outcome.ai_graded is True
    # JEV did not report a confidence, so the default 0.5 keeps the verdict
    # out of mastery rather than pretending an unstated confidence is perfect.
    assert outcome.confidence == 0.5
    assert outcome.counted is False
    assert client.calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("score", "expected"),
    [(1.5, "correct"), (1.0, "partial"), (0.5, "incorrect")],
)
async def test_jev_multi_answer_uses_the_three_way_thresholds(score, expected):
    # A multi-answer / classified solution keeps its 0.3/0.7 bands.
    client = FakeJev(
        {
            "answers": {
                "fb1": {"score": score, "confidence": 0.95},
                "multi1": {"noul": 0.9},
            }
        }
    )
    outcome = await Grader(jev_client=client).grade(
        question(route="numeric", expected="x + y"), "y + x"
    )
    assert outcome.result == expected
    assert outcome.s == pytest.approx(score / 2)
    assert outcome.ai_graded is True


@pytest.mark.asyncio
async def test_jev_single_answer_uses_the_single_threshold():
    pending = question(route="numeric", expected="x + y")
    pending = pending.model_copy(
        update={
            "grading_profile": {
                "version": 1,
                "route": "numeric",
                "status": "ok",
            }
        }
    )
    client = FakeJev(
        {"answers": {"fb1": {"score": 1.5, "confidence": 0.95}}}
    )
    outcome = await Grader(jev_client=client).grade(pending, "y + x")
    assert outcome.result == "correct"
    assert outcome.s == pytest.approx(0.75)
    assert "multi1" not in client.calls[0]["questions"]


@pytest.mark.asyncio
async def test_jev_uses_the_profiled_multiplicity_when_multi_is_not_asked():
    pending = question(route="numeric", expected="x + y")
    pending = pending.model_copy(
        update={
            "grading_profile": {
                "version": 1,
                "route": "numeric",
                "status": "ok",
                "multiplicity": "multi",
            }
        }
    )
    client = FakeJev(
        {"answers": {"fb1": {"score": 1.5, "confidence": 0.95}}}
    )
    outcome = await Grader(jev_client=client).grade(pending, "y + x")
    assert outcome.result == "correct"
    assert outcome.s == pytest.approx(0.75)
    assert "multi1" not in client.calls[0]["questions"]


@pytest.mark.asyncio
async def test_essay_scores_fraction_of_reference_points():
    reference = "1. 方向相同。2. 速度大小不变。3. 位移随时间线性增加。"
    client = FakeJev(essay_response(0.95, 0.9, 0.1))
    outcome = await Grader(jev_client=client).grade(
        question(route="essay", expected=reference, question_type="open"),
        "方向相同，速度大小不变，位移不是线性的。",
    )
    assert outcome.s == pytest.approx(2 / 3)
    assert outcome.result == "partial"
    assert outcome.ai_graded is True
    assert outcome.counted is True
    assert [entry["ref_part"] for entry in outcome.rationale] == [0, 1, 2]
    assert [entry["met"] for entry in outcome.rationale] == [True, True, False]
    assert all("方向相同" not in json.dumps(entry) for entry in outcome.rationale)


@pytest.mark.asyncio
async def test_essay_low_confidence_is_not_counted():
    client = FakeJev(essay_response(0.55, 0.45))
    outcome = await Grader(jev_client=client).grade(
        question(route="essay", expected="1. A。2. B。"), "A and maybe B"
    )
    assert outcome.result == "partial"
    assert outcome.confidence < GraderConfig.COUNTED_CONFIDENCE
    assert outcome.counted is False


@pytest.mark.asyncio
async def test_proof_pilot_on_scores_steps(monkeypatch):
    monkeypatch.setattr(GraderConfig, "PROOF_PILOT", True)
    client = FakeJev(essay_response(0.95, 0.9))
    outcome = await Grader(jev_client=client).grade(
        question(route="proof", expected="1. Given. 2. Therefore."), "Given; therefore."
    )
    assert outcome.s == 1.0
    assert outcome.result == "correct"
    # A proof keeps its feedback but is never mastery evidence (ARCHITECTURE #6).
    assert outcome.counted is False
    assert outcome.ai_graded is True


@pytest.mark.asyncio
async def test_proof_pilot_off_returns_feedback_only_without_jev(monkeypatch):
    monkeypatch.setattr(GraderConfig, "PROOF_PILOT", False)
    client = FakeJev()
    outcome = await Grader(jev_client=client).grade(
        question(route="proof", expected="1. Given. 2. Therefore."), "proof"
    )
    assert outcome.result == "feedback_only"
    assert outcome.counted is False
    assert client.calls == []


@pytest.mark.asyncio
async def test_proof_without_reference_is_feedback_only():
    outcome = await Grader().grade(question(route="proof", expected=""), "some proof")
    assert outcome.result == "feedback_only"
    assert outcome.counted is False


@pytest.mark.asyncio
async def test_missing_jev_client_makes_ai_route_feedback_only():
    outcome = await Grader().grade(
        question(route="essay", expected="1. A。2. B。"), "A and B"
    )
    assert outcome.result == "feedback_only"
    assert outcome.counted is False
    assert outcome.ai_graded is False


@pytest.mark.asyncio
async def test_book_exercise_outcome_is_committed_to_the_interaction_result(tmp_path):
    from deeptutor.learning.models import (
        KnowledgePoint,
        KnowledgeType,
        LearningModule,
        LearningProgress,
    )
    from deeptutor.learning.service import LearningService
    from deeptutor.learning.storage import LearningStore

    service = LearningService(LearningStore(tmp_path))
    service.store.save(
        LearningProgress(
            book_id="path",
            modules=[
                LearningModule(
                    id="m",
                    name="M",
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
    pending = question(route="numeric", expected="5 km", prompt="Distance?")
    _, interaction, _ = service.register_question("path", pending)
    service.record_question_answer(
        "path", "5000 m", interaction_id=interaction.interaction_id
    )
    outcome = await Grader().grade(pending, "5000 m")

    progress, graded, replayed = service.grade_book_exercise_interaction(
        "path",
        question_id=interaction.interaction_id,
        answer="5000 m",
        outcome=outcome.to_dict(),
    )

    assert replayed is False
    assert graded.result["result"] == "correct"
    assert graded.result["s"] == 1.0
    assert graded.result["ai_graded"] is False
    assert graded.result["confidence"] == 1.0
    assert graded.result["counted"] is True
    assert graded.result["rationale"] == [{"step": 1, "ref_part": 0, "met": True}]
    attempt = progress.quiz_attempts[-1]
    assert attempt.result == "correct"
    assert attempt.mastery_estimate == 1.0
    assert not hasattr(attempt, "s")


@pytest.mark.asyncio
async def test_blank_book_exercise_answer_is_ungraded_without_an_attempt(tmp_path):
    from deeptutor.learning.models import (
        KnowledgePoint,
        KnowledgeType,
        LearningModule,
        LearningProgress,
    )
    from deeptutor.learning.service import LearningService
    from deeptutor.learning.storage import LearningStore

    service = LearningService(LearningStore(tmp_path))
    service.store.save(
        LearningProgress(
            book_id="path",
            modules=[
                LearningModule(
                    id="m",
                    name="M",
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
    pending = question(route="numeric", expected="5 km", qid="q-blank")
    _, interaction, _ = service.register_question("path", pending)
    outcome = await Grader().grade(pending, "   ")

    progress, graded, _ = service.grade_book_exercise_interaction(
        "path",
        question_id=interaction.interaction_id,
        answer="   ",
        outcome=outcome.to_dict(),
    )
    assert graded.result["result"] == "ungraded"
    assert graded.result["is_correct"] is None
    assert graded.result["counted"] is False
    assert progress.quiz_attempts == []


# --- units, percentages and digit grouping -------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reference", "answer", "expected"),
    [
        ("1 L", "1000 mL", "correct"),
        ("1 L", "1 mL", "incorrect"),
        ("1 mL", "1 cm3", "correct"),
    ],
)
async def test_volume_units_use_cubic_metres(reference, answer, expected):
    outcome = await Grader().grade(question(route="numeric", expected=reference), answer)
    assert outcome.result == expected
    assert outcome.ai_graded is False


@pytest.mark.asyncio
async def test_reference_unit_without_student_unit_is_lenient_but_noted():
    outcome = await Grader().grade(question(route="numeric", expected="5 km"), "5")
    assert outcome.result == "correct"
    assert outcome.ai_graded is False
    assert outcome.rationale[0]["note"] == "unit_missing"


@pytest.mark.asyncio
async def test_percent_reference_matches_the_unitless_ratio():
    outcome = await Grader().grade(question(route="numeric", expected="50%"), "0.5")
    assert outcome.result == "correct"
    assert outcome.counted is True
    raw = await Grader().grade(question(route="numeric", expected="50%"), "50")
    assert raw.result == "correct"
    assert raw.rationale[0]["note"] == "unit_missing"


@pytest.mark.asyncio
async def test_unitless_reference_matches_the_percent_ratio():
    outcome = await Grader().grade(question(route="numeric", expected="0.5"), "50%")
    assert outcome.result == "correct"
    assert outcome.ai_graded is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reference", "answer", "expected"),
    [
        ("50%", "50%", "correct"),
        ("50%", "5%", "incorrect"),
        ("0.5%", "0.5", "correct"),
        ("0.5%", "0.5 %", "correct"),
    ],
)
async def test_percent_units_are_compared_as_ratios(reference, answer, expected):
    outcome = await Grader().grade(question(route="numeric", expected=reference), answer)
    assert outcome.result == expected
    assert outcome.ai_graded is False


@pytest.mark.asyncio
async def test_zero_reference_uses_an_absolute_tolerance():
    near_zero = await Grader().grade(question(route="numeric", expected="0 m"), "1e-12")
    assert near_zero.result == "correct"
    assert near_zero.ai_graded is False

    not_zero = await Grader().grade(question(route="numeric", expected="0 m"), "1e-6")
    assert not_zero.result == "incorrect"
    assert not_zero.ai_graded is False


@pytest.mark.asyncio
async def test_student_adds_unit_when_reference_has_none_falls_back_to_jev():
    client = FakeJev({"answers": {"fb1": {"score": 2, "confidence": 0.95}}})
    outcome = await Grader(jev_client=client).grade(
        question(route="numeric", expected="5"), "5 km"
    )
    assert outcome.ai_graded is True
    assert outcome.result == "correct"
    assert client.calls


@pytest.mark.asyncio
@pytest.mark.parametrize(("reference", "answer"), [("12", "1 2"), ("1 2", "12")])
async def test_normalize_numeric_does_not_merge_digits_across_whitespace(
    reference, answer
):
    client = FakeJev({"answers": {"fb1": {"score": 1, "confidence": 0.95}}})
    outcome = await Grader(jev_client=client).grade(
        question(route="numeric", expected=reference), answer
    )
    assert outcome.ai_graded is True
    assert client.calls


def test_normalize_numeric_only_removes_boundary_and_thousands_spaces():
    grader = Grader()
    assert grader._normalize_numeric("1 2") == "1 2"
    assert grader._normalize_numeric("1 000 m") == "1000m"
    assert grader._normalize_numeric("1,234 m") == "1234m"


def test_scoring_points_ignore_abbreviations_and_decimals():
    points = Grader()._scoring_points(
        "Use Fig. 3 at 9.8, e.g. the same value."
    )
    assert len(points) == 1


@pytest.mark.parametrize(
    "reference",
    [
        "参考答案：1. 方向相同。2. 速度不变。",
        "Reference answer: 1. Direction is the same. 2. Speed is unchanged.",
    ],
)
def test_reference_label_prefix_is_not_a_scoring_point(reference):
    points = Grader()._scoring_points(reference)
    assert len(points) == 2
    assert all("参考" not in point for point in points)
    assert all("Reference answer" not in point for point in points)


def test_numbered_scoring_point_keeps_inner_semicolon():
    points = Grader()._scoring_points("1. First；still first。2. Second")
    assert len(points) == 2
    assert "；" in points[0]


@pytest.mark.parametrize(
    "reference",
    ["a) Alpha. b) Beta.", "(a) Alpha. (b) Beta.", "① Alpha ② Beta"],
)
def test_alternative_scoring_markers_are_recognised(reference):
    assert len(Grader()._scoring_points(reference)) == 2


@pytest.mark.asyncio
async def test_too_many_scoring_points_is_feedback_only_without_truncation():
    reference = " ".join(f"{index}. Point {index}." for index in range(1, 14))
    client = FakeJev()
    outcome = await Grader(jev_client=client).grade(
        question(route="essay", expected=reference), "all points"
    )
    assert outcome.result == "feedback_only"
    assert outcome.counted is False
    assert outcome.rationale == []
    assert client.calls == []


@pytest.mark.asyncio
async def test_single_unmarked_long_reference_grades_but_does_not_count():
    reference = "A single long reference with no sentence boundary " * 8
    assert len(reference) > 300
    client = FakeJev(essay_response(0.95))
    outcome = await Grader(jev_client=client).grade(
        question(route="essay", expected=reference), "the answer"
    )
    assert outcome.result == "correct"
    assert outcome.counted is False
    assert client.calls


@pytest.mark.asyncio
async def test_single_unmarked_short_reference_counts():
    client = FakeJev(essay_response(0.95))
    outcome = await Grader(jev_client=client).grade(
        question(route="essay", expected="A short single point."), "the answer"
    )
    assert outcome.result == "correct"
    assert outcome.counted is True


@pytest.mark.asyncio
async def test_student_answer_is_capped_before_being_embedded_in_the_prompt():
    marker = "SHOULD_NOT_BE_SENT"
    answer = "x" * GraderConfig.MAX_ANSWER_PROMPT_CHARS + marker
    client = FakeJev(essay_response(0.95, 0.95))
    outcome = await Grader(jev_client=client).grade(
        question(route="essay", expected="1. A。2. B。"), answer
    )
    assert client.calls
    assert marker not in client.calls[0]["state"]
    assert outcome.counted is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "expected", "prompt"),
    [
        ("exact", "1/2", "x = ____"),
        ("numeric", "5 km", "Distance?"),
        ("essay", "1. A。2. B。", "Question"),
        ("proof", "1. Given. 2. Therefore.", "Question"),
    ],
)
async def test_blank_answer_is_ungraded_without_calling_jev(route, expected, prompt):
    # The existing semantic path returns ``ungraded`` for a blank reply. A
    # blank answer must not be booked as a counted incorrect on the book route.
    client = FakeJev()
    outcome = await Grader(jev_client=client).grade(
        question(route=route, expected=expected, prompt=prompt), "   "
    )
    assert outcome.s == 0.0
    assert outcome.result == "feedback_only"
    assert outcome.counted is False
    assert client.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["numeric", "essay"])
async def test_blank_answer_without_a_key_is_ungraded(route):
    client = FakeJev()
    outcome = await Grader(jev_client=client).grade(
        question(route=route, expected=""), "   "
    )
    assert outcome.result == "feedback_only"
    assert outcome.counted is False
    assert client.calls == []


@pytest.mark.asyncio
async def test_missing_jev_confidence_is_not_treated_as_perfect():
    client = FakeJev({"answers": {"fb1": {"score": 2}}})
    outcome = await Grader(jev_client=client).grade(
        question(route="numeric", expected="x + y"), "y + x"
    )
    assert outcome.confidence == 0.5
    assert outcome.counted is False


def test_apply_grade_uses_the_routed_partial_score_fraction(tmp_path):
    from deeptutor.learning.models import LearningProgress
    from deeptutor.learning.service import LearningService
    from deeptutor.learning.storage import LearningStore

    service = LearningService(LearningStore(tmp_path))
    progress = LearningProgress(book_id="path")
    service._apply_grade(
        progress,
        question_id="q",
        knowledge_point_id="kp1",
        module_id="m",
        user_answer="a",
        expected_answer="",
        question_type="open",
        verdict={"result": "partial", "s": 0.25, "confidence": 0.9, "feedback": ""},
    )
    attempt = progress.quiz_attempts[-1]
    assert attempt.score_fraction == pytest.approx(0.25)
    assert attempt.mastery_estimate == pytest.approx(0.25)


def test_quiz_evidence_repair_keeps_the_partial_score_fraction():
    from deeptutor.learning.models import LearningEvidence, LearningProgress, QuizAttempt
    from deeptutor.learning.service import _update_quiz_evidence_for_attempts

    progress = LearningProgress(book_id="path")
    progress.learning_evidence.append(
        LearningEvidence(
            question_id="q",
            knowledge_point_id="kp1",
            assessment_type="quiz",
            result="partial",
            quality=0.5,
        )
    )
    _update_quiz_evidence_for_attempts(
        progress,
        [
            QuizAttempt(
                question_id="q",
                knowledge_point_id="kp1",
                is_correct=False,
                result="partial",
                mastery_estimate=0.25,
            )
        ],
    )
    assert progress.learning_evidence[0].quality == pytest.approx(0.25)


@pytest.mark.asyncio
async def test_unknown_route_is_feedback_only_not_exact():
    outcome = await Grader().grade(question(route="telepathy", expected="B"), "B")
    assert outcome.result == "feedback_only"
    assert outcome.counted is False
    assert outcome.confidence == 0.0


@pytest.mark.asyncio
async def test_jev_model_name_is_used_for_the_default_prompt_model(monkeypatch):
    monkeypatch.setattr(
        "deeptutor.learning.fill_blank_jev.model_name", lambda: "provider/jev-test"
    )
    client = FakeJev({"answers": {"fb1": {"score": 2, "confidence": 0.95}}})
    await Grader(jev_client=client).grade(
        question(route="numeric", expected="x + y"), "y + x"
    )
    assert client.calls[0]["model"] == "provider/jev-test"


def _isolate_learning_store(monkeypatch, tmp_path):
    from deeptutor.learning.storage import LearningStore

    def _init(self, root=None):
        from tests.account_fixtures import current_learning_scope

        self._scope = current_learning_scope()
        self._root = tmp_path / "learning"
        self._root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(LearningStore, "__init__", _init)


def _seed_path(service, path_id: str = "path", kp_id: str = "kp1"):
    from deeptutor.learning.models import (
        KnowledgePoint,
        KnowledgeType,
        LearningModule,
        LearningProgress,
    )

    service.store.save(
        LearningProgress(
            book_id=path_id,
            modules=[
                LearningModule(
                    id="m",
                    name="M",
                    order=0,
                    knowledge_points=[
                        KnowledgePoint(
                            id=kp_id,
                            name="Units",
                            type=KnowledgeType.CONCEPT,
                            module_id="m",
                        )
                    ],
                )
            ],
        )
    )


@pytest.mark.asyncio
async def test_group_card_explicitly_falls_back_to_the_existing_path():
    from deeptutor.learning.turn_adapter import LearningTurnAdapter

    outcome = await LearningTurnAdapter()._book_exercise_outcome(
        path_id="path",
        question_id="group",
        text="display",
        answers={"first": "A"},
    )
    assert outcome is None


@pytest.mark.asyncio
async def test_choice_body_is_resolved_before_the_exact_route(monkeypatch, tmp_path):
    from deeptutor.learning.models import PendingOption
    from deeptutor.learning.service import LearningService
    from deeptutor.learning.turn_adapter import LearningTurnAdapter

    _isolate_learning_store(monkeypatch, tmp_path)
    service = LearningService()
    _seed_path(service)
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
async def test_unreadable_choice_submission_is_left_ungraded(monkeypatch, tmp_path):
    from deeptutor.learning.models import InteractionStatus, PendingOption
    from deeptutor.learning.service import LearningService
    from deeptutor.learning.turn_adapter import LearningTurnAdapter

    _isolate_learning_store(monkeypatch, tmp_path)
    service = LearningService()
    _seed_path(service)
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
async def test_legacy_choice_recovered_expected_body_is_used(monkeypatch, tmp_path):
    from deeptutor.learning.models import PendingOption
    from deeptutor.learning.service import LearningService
    from deeptutor.learning.turn_adapter import LearningTurnAdapter

    _isolate_learning_store(monkeypatch, tmp_path)
    service = LearningService()
    _seed_path(service)
    # Legacy cards kept only the labels as their options and stored the option
    # body as the expected answer. The recovered label must be compared with
    # the recovered label, never with the body text.
    pending = PendingQuestion(
        question_id="q-choice-legacy",
        knowledge_point_id="kp1",
        module_id="m",
        prompt="Which?",
        question_type="choice",
        options=[
            PendingOption(label="A", body="A"),
            PendingOption(label="B", body="B"),
        ],
        expected_answer="second body",
        provenance={"source_type": "book_exercise", "exercise_id": "bx-synth"},
        grading_profile={"version": 1, "route": "exact"},
    )
    _, interaction, _ = service.register_question("path", pending)

    class _EventStore:
        async def get_turn_events(self, _turn_id):
            return [
                {
                    "type": "tool_call",
                    "metadata": {
                        "tool_name": "ask_user",
                        "args": {
                            "questions": [
                                {
                                    "prompt": "Which?",
                                    "options": [
                                        {"label": "A", "description": "first body"},
                                        {"label": "B", "description": "second body"},
                                    ],
                                }
                            ]
                        },
                    },
                }
            ]

    monkeypatch.setattr(
        "deeptutor.capabilities.mastery.choices.session_reader",
        lambda: _EventStore(),
    )
    outcome = await LearningTurnAdapter()._book_exercise_outcome(
        path_id="path",
        question_id=interaction.interaction_id,
        text="B",
        answers=None,
        turn_id="turn-legacy",
    )
    assert outcome is not None
    assert outcome["result"] == "correct"
    assert outcome["s"] == 1.0
    assert outcome["ai_graded"] is False


@pytest.mark.asyncio
async def test_grader_receipt_skips_lesson_validation(monkeypatch, tmp_path):
    from deeptutor.learning.lesson_evidence import LessonUnavailable
    from deeptutor.learning.service import LearningService

    _isolate_learning_store(monkeypatch, tmp_path)
    service = LearningService()
    _seed_path(service)
    pending = question(route="numeric", expected="5 km", qid="q-num")
    service.register_question("path", pending)
    outcome = await Grader().grade(pending, "5000 m")

    def _reject(*_args, **_kwargs):
        raise LessonUnavailable("no verified lesson")

    monkeypatch.setattr(
        "deeptutor.learning.semantic_assessment.validate_question", _reject
    )

    _, graded, _ = service.grade_book_exercise_interaction(
        "path",
        question_id=pending.question_id,
        answer="5000 m",
        outcome=outcome.to_dict(),
    )
    assert graded.result["result"] == "correct"
    assert graded.result["s"] == 1.0


@pytest.mark.asyncio
async def test_partial_ai_outcome_stores_s_and_keeps_is_correct(tmp_path):
    from deeptutor.learning.service import LearningService
    from deeptutor.learning.storage import LearningStore

    service = LearningService(LearningStore(tmp_path))
    _seed_path(service)
    pending = question(route="essay", expected="1. A。2. B。", qid="q-partial")
    service.register_question("path", pending)
    outcome = GradeOutcome(
        s=0.5,
        result="partial",
        confidence=0.9,
        ai_graded=True,
        rationale=[
            {"step": 1, "ref_part": 0, "met": True},
            {"step": 2, "ref_part": 1, "met": False},
        ],
        counted=True,
    )
    _, graded, _ = service.grade_book_exercise_interaction(
        "path",
        question_id=pending.question_id,
        answer="A only",
        outcome=outcome.to_dict(),
    )
    assert graded.result["s"] == 0.5
    assert graded.result["is_correct"] is False
    assert graded.result["ai_graded"] is True
    assert graded.result["rationale"] == outcome.rationale
    progress = service.store.load("path")
    assert progress.quiz_attempts[-1].mastery_estimate == 0.5


@pytest.mark.asyncio
async def test_book_exercise_without_a_grader_receipt_still_validates(
    monkeypatch, tmp_path
):
    from deeptutor.learning.lesson_evidence import LessonUnavailable
    from deeptutor.learning.service import LearningService, MasteryInteractionError

    _isolate_learning_store(monkeypatch, tmp_path)
    service = LearningService()
    _seed_path(service)
    pending = question(route="numeric", expected="5 km", qid="q-num-2")
    service.register_question("path", pending)

    def _reject(*_args, **_kwargs):
        raise LessonUnavailable("no verified lesson")

    monkeypatch.setattr(
        "deeptutor.learning.semantic_assessment.validate_question", _reject
    )
    with pytest.raises(MasteryInteractionError):
        service.grade_interaction(
            "path",
            answer="5000 m",
            question_id=pending.question_id,
        )


def test_book_exercise_interaction_passes_the_scheduler(monkeypatch, tmp_path):
    from deeptutor.learning.service import LearningService

    _isolate_learning_store(monkeypatch, tmp_path)
    service = LearningService()
    _seed_path(service)
    pending = question(route="numeric", expected="5 km", qid="q-sched")
    service.register_question("path", pending)
    captured = {}

    def _capture(*args, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(), SimpleNamespace(), False

    monkeypatch.setattr(service, "grade_interaction", _capture)
    sentinel = object()
    service.grade_book_exercise_interaction(
        "path",
        question_id=pending.question_id,
        answer="5000 m",
        outcome={"result": "correct", "s": 1.0, "counted": True, "confidence": 1.0},
        scheduler=sentinel,
    )
    assert captured["scheduler"] is sentinel


@pytest.mark.asyncio
async def test_tool_uses_the_interaction_id_when_question_id_is_omitted(
    monkeypatch, tmp_path
):
    from deeptutor.capabilities.mastery.tools import MasteryGradeTool
    from deeptutor.learning.service import LearningService

    _isolate_learning_store(monkeypatch, tmp_path)
    service = LearningService()
    _seed_path(service)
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
    from deeptutor.core.context import UnifiedContext
    from deeptutor.runtime.agentic.tool_dispatch import _prepare_tool_args

    seen: list[dict] = []

    def _augment(tool_name, args, context):
        seen.append(dict(args))
        return {**args, "_grade_outcome": {"s": 1.0, "trusted": "adapter"}}

    prepared, _ = _prepare_tool_args(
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
    from deeptutor.agents.chat.agentic_pipeline import AgenticChatPipeline
    from deeptutor.core.context import UnifiedContext

    pipeline = AgenticChatPipeline.__new__(AgenticChatPipeline)
    augmented = pipeline._augment_tool_kwargs(
        "mastery_status",
        {"question_id": "q1", "_grade_outcome": {"s": 1.0, "counted": True}},
        UnifiedContext(user_message="answer"),
    )
    assert "_grade_outcome" not in augmented


@pytest.mark.asyncio
async def test_book_exercise_fence_rejects_a_repair_after_grading_started(tmp_path):
    from deeptutor.learning.lesson_evidence import objective_fingerprint
    from deeptutor.learning.semantic_assessment import fingerprint
    from deeptutor.learning.service import LearningService, MasteryInteractionError
    from deeptutor.learning.storage import LearningStore

    service = LearningService(LearningStore(tmp_path))
    _seed_path(service)
    pending = question(route="essay", expected="1. A。2. B。", qid="q-fence")
    _, interaction, _ = service.register_question("path", pending)
    progress = service.store.load("path")
    sampled_state = fingerprint(interaction.model_dump())
    sampled_objective = objective_fingerprint(progress, "kp1")

    def _repair(tx):
        stored = tx.get_interaction(interaction.interaction_id)
        stored.question.expected_answer = "1. Changed。2. B。"
        tx.put_interaction(stored)

    service.store.mutate("path", _repair)

    with pytest.raises(MasteryInteractionError, match="changed during assessment"):
        service.grade_book_exercise_interaction(
            "path",
            question_id=interaction.interaction_id,
            answer="A and B",
            outcome={
                "result": "correct",
                "s": 1.0,
                "confidence": 0.95,
                "counted": True,
                "ai_graded": True,
                "rationale": [],
                "_assessment_state": sampled_state,
                "_assessment_objective": sampled_objective,
            },
        )


@pytest.mark.asyncio
async def test_adapter_samples_the_fence_before_ai_grading(monkeypatch, tmp_path):
    from deeptutor.learning.semantic_assessment import fingerprint
    from deeptutor.learning.service import LearningService
    from deeptutor.learning.turn_adapter import LearningTurnAdapter

    _isolate_learning_store(monkeypatch, tmp_path)
    service = LearningService()
    _seed_path(service)
    pending = question(route="essay", expected="1. A。2. B。", qid="q-adapter-fence")
    _, interaction, _ = service.register_question("path", pending)

    async def _grade_and_repair(self, question, answer):
        def _repair(tx):
            stored = tx.get_interaction(interaction.interaction_id)
            stored.question.expected_answer = "1. Changed。2. B。"
            tx.put_interaction(stored)

        service.store.mutate("path", _repair)
        return GradeOutcome(
            s=1.0,
            result="correct",
            confidence=0.95,
            ai_graded=True,
            rationale=[],
            counted=True,
        )

    monkeypatch.setattr(Grader, "grade", _grade_and_repair)
    outcome = await LearningTurnAdapter()._book_exercise_outcome(
        path_id="path",
        question_id=interaction.interaction_id,
        text="A and B",
        answers=None,
    )
    current = service.store.get_interaction("path", interaction.interaction_id)
    assert outcome is not None
    assert outcome["_assessment_state"] == fingerprint(interaction.model_dump())
    assert outcome["_assessment_state"] != fingerprint(current.model_dump())


def test_question_bank_items_are_wired_to_a_grading_route():
    from deeptutor.learning.qbank.service import ItemView, to_pending_question

    item = ItemView(
        item_id="ex-1",
        source_id="src-1",
        source_kind="textbook",
        source_name="Synthetic book",
        kb_name=None,
        document_key="doc-1",
        chapter_key="ch-1",
        chapter_label="Chapter 1",
        number_label="1.1",
        ordinal=1,
        stem="How far?",
        options=[],
        qtype="calculation",
        is_proof=False,
        verifiability="V1",
        difficulty="easy",
        answer_status="official",
        gradable=True,
    )
    pending = to_pending_question(item, {"final_answer": "5 km"})
    assert pending.provenance["source_type"] == "textbook"
    assert pending.grading_profile["route"] == "numeric"
    assert Grader.is_routed_book_exercise(pending) is True


@pytest.mark.parametrize(
    ("qtype", "is_proof", "route"),
    [("essay", False, "essay"), ("proof", True, "proof")],
)
def test_question_bank_prose_uses_the_worked_solution_as_its_reference(
    qtype, is_proof, route
):
    from deeptutor.learning.qbank.service import ItemView, to_pending_question

    item = ItemView(
        item_id=f"ex-{qtype}",
        source_id="src-1",
        source_kind="textbook",
        source_name="Synthetic book",
        kb_name=None,
        document_key="doc-1",
        chapter_key="ch-1",
        chapter_label="Chapter 1",
        number_label="1.2",
        ordinal=2,
        stem="Explain.",
        options=[],
        qtype=qtype,
        is_proof=is_proof,
        verifiability="V1",
        difficulty="easy",
        answer_status="official",
        gradable=True,
    )
    solution = {
        "final_answer": "42",
        "text": "1. First step of the worked solution。2. Second step of the worked solution。",
    }
    pending = to_pending_question(item, solution)
    assert pending.expected_answer == solution["text"]
    assert pending.grading_profile["route"] == route
    assert "practice_only" not in pending.provenance


@pytest.mark.asyncio
async def test_question_bank_essay_is_graded_from_the_worked_solution_points():
    from deeptutor.learning.qbank.service import ItemView, to_pending_question

    item = ItemView(
        item_id="ex-essay-grade",
        source_id="src-1",
        source_kind="textbook",
        source_name="Synthetic book",
        kb_name=None,
        document_key="doc-1",
        chapter_key="ch-1",
        chapter_label="Chapter 1",
        number_label="1.3",
        ordinal=3,
        stem="Explain.",
        options=[],
        qtype="essay",
        is_proof=False,
        verifiability="V1",
        difficulty="easy",
        answer_status="official",
        gradable=True,
    )
    pending = to_pending_question(
        item, {"final_answer": "42", "text": "1. First point。2. Second point。"}
    )
    client = FakeJev(essay_response(0.95, 0.05))
    outcome = await Grader(jev_client=client).grade(pending, "First point only")
    assert outcome.s == pytest.approx(0.5)
    assert outcome.result == "partial"
    assert outcome.counted is True
    assert [entry["ref_part"] for entry in outcome.rationale] == [0, 1]


@pytest.mark.asyncio
async def test_adapter_routes_a_question_bank_card_without_the_legacy_source_name(
    monkeypatch, tmp_path
):
    from deeptutor.learning.models import PendingOption
    from deeptutor.learning.service import LearningService
    from deeptutor.learning.turn_adapter import LearningTurnAdapter

    _isolate_learning_store(monkeypatch, tmp_path)
    service = LearningService()
    _seed_path(service)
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
async def test_fill_blank_routing_preserves_the_grading_route(monkeypatch):
    from deeptutor.learning.semantic_assessment import route_questions

    monkeypatch.setattr("deeptutor.learning.fill_blank_jev.default_client", lambda: None)
    pending = PendingQuestion(
        question_id="q-route",
        knowledge_point_id="kp1",
        module_id="m",
        prompt="x = ____",
        question_type="short",
        expected_answer="1",
        provenance={"source_type": "textbook", "exercise_id": "ex-1"},
        grading_profile={"version": 1, "route": "exact"},
    )
    await route_questions([pending])
    assert pending.grading_profile["route"] == "exact"
    assert pending.grading_profile["status"] == "unavailable"


@pytest.mark.asyncio
async def test_fill_blank_routing_keeps_an_ok_route_untouched(monkeypatch):
    from deeptutor.learning.semantic_assessment import route_questions

    monkeypatch.setattr("deeptutor.learning.fill_blank_jev.default_client", lambda: None)
    profile = {"version": 1, "route": "numeric", "status": "ok", "deterministic": "allowed"}
    pending = PendingQuestion(
        question_id="q-ok",
        knowledge_point_id="kp1",
        module_id="m",
        prompt="x = ____",
        question_type="short",
        expected_answer="1",
        provenance={"source_type": "textbook", "exercise_id": "ex-1"},
        grading_profile=dict(profile),
    )
    await route_questions([pending])
    assert pending.grading_profile == profile


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["不确定", "maybe", "对也不对"])
async def test_true_false_unparseable_answer_is_feedback_only(reply):
    outcome = await Grader().grade(question(route="true_false", expected="true"), reply)
    assert outcome.result == "feedback_only"
    assert outcome.counted is False


@pytest.mark.asyncio
async def test_true_false_parseable_wrong_answer_still_counts():
    outcome = await Grader().grade(question(route="true_false", expected="true"), "错")
    assert outcome.result == "incorrect"
    assert outcome.counted is True


@pytest.mark.asyncio
async def test_adapter_grades_the_same_answer_as_the_leaf_grader(monkeypatch, tmp_path):
    """A stored follow-up that only mentions a letter must not be graded as that choice."""
    from deeptutor.learning.models import InteractionStatus, PendingOption
    from deeptutor.learning.service import LearningService
    from deeptutor.learning.turn_adapter import LearningTurnAdapter

    _isolate_learning_store(monkeypatch, tmp_path)
    service = LearningService()
    _seed_path(service)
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
async def test_adapter_to_tool_to_service_commits_the_mastery_fraction(
    monkeypatch, tmp_path
):
    from deeptutor.learning.service import LearningService
    from deeptutor.learning.turn_adapter import LearningTurnAdapter

    _isolate_learning_store(monkeypatch, tmp_path)
    service = LearningService()
    _seed_path(service)
    pending = question(route="numeric", expected="5 km", qid="q-e2e")
    _, interaction, _ = service.register_question("path", pending)

    adapter = LearningTurnAdapter()

    async def _noop(*_args, **_kwargs):
        return {}

    monkeypatch.setattr(
        LearningTurnAdapter, "_publish_mastery_group_rejection", _noop, raising=False
    )
    execution = SimpleNamespace(turn_id="turn-1", session_id="session-1")
    payload = await adapter._grade_submitted_card_answer(
        execution,
        path_id="path",
        answer={"question_id": interaction.interaction_id, "text": "5000 m"},
        publish=_noop,
    )

    assert payload is not None
    assert payload["result"]["s"] == 1.0
    assert payload["result"]["is_correct"] is True
    progress = service.store.load("path")
    attempt = progress.quiz_attempts[-1]
    assert attempt.result == "correct"
    assert attempt.mastery_estimate == 1.0
    assert attempt.elo_delta is not None and attempt.elo_delta > 0
    assert progress.mastery_levels["kp1"] == pytest.approx(
        service._elo.theta_to_level01(progress.mastery_theta["kp1"])
    )


@pytest.mark.asyncio
async def test_stale_second_card_submission_grades_the_stored_answer(monkeypatch, tmp_path):
    from deeptutor.learning.models import InteractionStatus
    from deeptutor.learning.service import LearningService
    from deeptutor.learning.turn_adapter import LearningTurnAdapter

    _isolate_learning_store(monkeypatch, tmp_path)
    service = LearningService()
    _seed_path(service)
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
async def test_stale_card_submission_commits_the_stored_answer_verdict(
    monkeypatch, tmp_path
):
    from deeptutor.learning.service import LearningService
    from deeptutor.learning.turn_adapter import LearningTurnAdapter

    _isolate_learning_store(monkeypatch, tmp_path)
    service = LearningService()
    _seed_path(service)
    pending = question(route="numeric", expected="5 km", qid="q-stale-e2e")
    _, interaction, _ = service.register_question("path", pending)
    service.record_question_answer(
        "path", "5000 m", interaction_id=interaction.interaction_id
    )

    adapter = LearningTurnAdapter()

    async def _noop(*_args, **_kwargs):
        return {}

    monkeypatch.setattr(
        LearningTurnAdapter, "_publish_mastery_group_rejection", _noop, raising=False
    )
    execution = SimpleNamespace(turn_id="turn-stale", session_id="session-stale")
    payload = await adapter._grade_submitted_card_answer(
        execution,
        path_id="path",
        answer={"question_id": interaction.interaction_id, "text": "1 m"},
        publish=_noop,
    )

    assert payload is not None
    assert payload["result"]["s"] == 1.0
    assert payload["result"]["is_correct"] is True
    progress = service.store.load("path")
    assert progress is not None
    assert len(progress.quiz_attempts) == 1
    assert progress.quiz_attempts[-1].result == "correct"
    assert progress.quiz_attempts[-1].user_answer == "5000 m"
    stored = service.store.get_interaction("path", interaction.interaction_id)
    assert stored is not None
    assert stored.user_answer == "5000 m"


@pytest.mark.asyncio
@pytest.mark.parametrize("turn_id", ["", "turn-recovery-fails"])
@pytest.mark.parametrize(
    ("expected_key", "learner_answer"),
    [("second body", "B"), ("B", "second body")],
)
async def test_legacy_choice_without_recoverable_bodies_is_not_graded_wrong(
    monkeypatch, tmp_path, turn_id, expected_key, learner_answer
):
    from deeptutor.learning.models import InteractionStatus, PendingOption
    from deeptutor.learning.service import LearningService
    from deeptutor.learning.turn_adapter import LearningTurnAdapter

    _isolate_learning_store(monkeypatch, tmp_path)
    service = LearningService()
    _seed_path(service)
    pending = PendingQuestion(
        question_id="q-choice-unrecoverable",
        knowledge_point_id="kp1",
        module_id="m",
        prompt="Which?",
        question_type="choice",
        options=[
            PendingOption(label="A", body="A"),
            PendingOption(label="B", body="B"),
        ],
        # A legacy card may store either the body or the label without
        # persisting the bodies. Either side can then be a label and the other
        # a body, which is never a safe comparison.
        expected_answer=expected_key,
        provenance={"source_type": "book_exercise", "exercise_id": "bx-synth"},
        grading_profile={"version": 1, "route": "exact"},
    )
    _, interaction, _ = service.register_question("path", pending)

    async def _fail_recovery(*_args, **_kwargs):
        raise RuntimeError("synthetic recovery failure")

    monkeypatch.setattr(
        "deeptutor.capabilities.mastery.choices.recover_options_from_turn",
        _fail_recovery,
    )
    adapter = LearningTurnAdapter()

    async def _noop(*_args, **_kwargs):
        return {}

    monkeypatch.setattr(
        LearningTurnAdapter, "_publish_mastery_group_rejection", _noop, raising=False
    )
    execution = SimpleNamespace(turn_id=turn_id, session_id="session-legacy")
    payload = await adapter._grade_submitted_card_answer(
        execution,
        path_id="path",
        answer={"question_id": interaction.interaction_id, "text": learner_answer},
        publish=_noop,
    )

    # Depending on which side carries the unrecoverable body, the adapter
    # either commits an ungraded verdict or hands the card to the tool, which
    # rejects it as unreadable. Either way it must not create a wrong attempt.
    if payload is not None:
        assert payload["result"]["is_correct"] is None
        assert payload["result"]["final"] is False
    progress = service.store.load("path")
    assert progress is not None
    assert progress.quiz_attempts == []
    stored = service.store.get_interaction("path", interaction.interaction_id)
    assert stored is not None
    assert stored.status != InteractionStatus.GRADED


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("expected_key", "learner_answer"),
    [("second body", "B"), ("B", "second body")],
)
async def test_tool_refuses_an_unrecoverable_legacy_choice_key(
    monkeypatch, tmp_path, expected_key, learner_answer
):
    from deeptutor.capabilities.mastery.tools import MasteryGradeTool
    from deeptutor.learning.models import PendingOption
    from deeptutor.learning.service import LearningService

    _isolate_learning_store(monkeypatch, tmp_path)
    service = LearningService()
    _seed_path(service)
    pending = PendingQuestion(
        question_id="q-choice-tool-legacy",
        knowledge_point_id="kp1",
        module_id="m",
        prompt="Which?",
        question_type="choice",
        options=[
            PendingOption(label="A", body="A"),
            PendingOption(label="B", body="B"),
        ],
        expected_answer=expected_key,
        provenance={"source_type": "book_exercise", "exercise_id": "bx-synth"},
        grading_profile={"version": 1, "route": "exact"},
    )
    service.register_question("path", pending)

    async def _fail_recovery(*_args, **_kwargs):
        raise RuntimeError("synthetic recovery failure")

    monkeypatch.setattr(
        "deeptutor.capabilities.mastery.choices.recover_options_from_turn",
        _fail_recovery,
    )
    result = await MasteryGradeTool().execute(
        _mastery_path_id="path",
        _turn_id="turn-tool-legacy",
        answer=learner_answer,
    )
    assert result.success is False
    assert "NOT graded" in result.content
    progress = service.store.load("path")
    assert progress is not None
    assert progress.quiz_attempts == []


@pytest.mark.asyncio
async def test_deleted_objective_does_not_abort_book_exercise_grading(monkeypatch, tmp_path):
    from deeptutor.learning.service import LearningService
    from deeptutor.learning.turn_adapter import LearningTurnAdapter

    _isolate_learning_store(monkeypatch, tmp_path)
    service = LearningService()
    _seed_path(service)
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
async def test_adapter_to_tool_to_service_resolves_a_choice_body(monkeypatch, tmp_path):
    from deeptutor.learning.models import PendingOption
    from deeptutor.learning.service import LearningService
    from deeptutor.learning.turn_adapter import LearningTurnAdapter

    _isolate_learning_store(monkeypatch, tmp_path)
    service = LearningService()
    _seed_path(service)
    pending = PendingQuestion(
        question_id="q-choice-e2e",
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

    adapter = LearningTurnAdapter()

    async def _noop(*_args, **_kwargs):
        return {}

    monkeypatch.setattr(
        LearningTurnAdapter, "_publish_mastery_group_rejection", _noop, raising=False
    )
    execution = SimpleNamespace(turn_id="turn-choice", session_id="session-choice")
    payload = await adapter._grade_submitted_card_answer(
        execution,
        path_id="path",
        answer={"question_id": interaction.interaction_id, "text": "second body"},
        publish=_noop,
    )

    assert payload is not None
    assert payload["result"]["is_correct"] is True
    progress = service.store.load("path")
    assert progress.quiz_attempts[-1].result == "correct"


def test_prepare_tool_args_keeps_public_args_and_only_strips_private_keys():
    from deeptutor.core.context import UnifiedContext
    from deeptutor.runtime.agentic.tool_dispatch import _prepare_tool_args

    prepared, _ = _prepare_tool_args(
        [
            {
                "id": "call-1",
                "name": "mastery_status",
                "arguments": json.dumps(
                    {"question_id": "q1", "_learner_message": "forged"}
                ),
            }
        ],
        UnifiedContext(),
        lambda _name, args, _context: dict(args),
        registry=None,
    )
    assert prepared[0][2] == {"question_id": "q1"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("expected", "reply", "decided"),
    [
        ("50", "50%", False),
        ("12", "12 %", False),
        ("0.5", "50%", True),
        ("50%", "0.5", True),
        ("50%", "50", True),
    ],
)
async def test_percent_answer_against_a_unitless_reference(expected, reply, decided):
    outcome = await Grader().grade(question(route="numeric", expected=expected), reply)
    assert outcome.counted is decided


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("expected", "reply", "result"),
    [
        ("100 cm", "1", None),
        ("5 km", "5000", None),
        ("5 km", "5", "correct"),
        ("20 mL", "0.02", "incorrect"),
        ("5 km", "7", "incorrect"),
    ],
)
async def test_missing_unit_counts_only_a_raw_match(expected, reply, result):
    outcome = await Grader().grade(question(route="numeric", expected=expected), reply)
    if result is None:
        assert outcome.counted is False
    else:
        assert outcome.counted is True
        assert outcome.result == result


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["不对", "错的"])
async def test_true_false_chinese_negations_are_readable_false(reply):
    outcome = await Grader().grade(question(route="true_false", expected="false"), reply)
    assert outcome.result == "correct"
    assert outcome.counted is True


def test_receipt_ai_graded_flag_wins_over_the_question_type():
    from deeptutor.learning.service import LearningService

    pending = question(route="numeric", expected="5", qid="q-ai")
    receipt = {"result": "correct", "final": True, "confidence": 1.0, "ai_graded": False}
    assert LearningService._is_ai_graded(pending, receipt) is False
    assert LearningService._is_ai_graded(pending, {**receipt, "ai_graded": True}) is True


def test_routed_partial_fraction_moves_theta_above_the_protection_level(tmp_path):
    from deeptutor.learning.models import LearningProgress
    from deeptutor.learning.service import LearningService
    from deeptutor.learning.storage import LearningStore

    service = LearningService(LearningStore(tmp_path))
    progress = LearningProgress(book_id="path")
    progress.theta_seed["kp1"] = 1500.0
    service._apply_grade(
        progress,
        question_id="q",
        knowledge_point_id="kp1",
        module_id="m",
        user_answer="a",
        expected_answer="",
        question_type="short",
        difficulty_level=3,
        verdict={
            "result": "partial",
            "s": 0.25,
            "confidence": 0.9,
            "feedback": "",
            "ai_graded": False,
        },
    )
    attempt = progress.quiz_attempts[-1]
    level = service._elo.difficulty_level(3)
    expected_p = service._elo.expected(1500.0, level)
    assert attempt.elo_k is not None
    assert attempt.elo_delta == pytest.approx(attempt.elo_k * (0.25 - expected_p))
    assert attempt.elo_delta < 0


async def _routed_card(monkeypatch, tmp_path, pending):
    from deeptutor.learning.service import LearningService

    _isolate_learning_store(monkeypatch, tmp_path)
    service = LearningService()
    _seed_path(service)
    _, interaction, _ = service.register_question("path", pending)
    return service, interaction


@pytest.mark.asyncio
async def test_non_final_routed_card_is_never_counted_by_a_later_grade_call(
    monkeypatch, tmp_path
):
    from deeptutor.capabilities.mastery.tools import MasteryGradeTool
    from deeptutor.learning.service import LearningService

    monkeypatch.setattr("deeptutor.learning.fill_blank_jev.default_client", lambda: None)

    async def _boom(*_a, **_k):
        raise AssertionError("semantic judge must not grade a routed book exercise")

    monkeypatch.setattr(LearningService, "grade_interaction_semantic", _boom)
    pending = question(
        route="essay",
        expected="1. Given. 2. Therefore.",
        question_type="open",
        qid="q-essay",
    )
    service, interaction = await _routed_card(monkeypatch, tmp_path, pending)
    result = await MasteryGradeTool().execute(
        _mastery_path_id="path",
        _session_id="s1",
        _turn_id="t1",
        question_id=interaction.interaction_id,
        answer="Given; therefore.",
    )
    progress = service.store.load("path")
    assert not any(a.independent and a.elo_delta for a in progress.quiz_attempts)
    assert not progress.mastery_theta.get("kp1")
    assert result is not None


@pytest.mark.asyncio
async def test_semantic_entry_refuses_a_routed_book_exercise(monkeypatch, tmp_path):
    from deeptutor.learning.service import MasteryInteractionError

    pending = question(route="numeric", expected="5 km", qid="q-guard")
    service, interaction = await _routed_card(monkeypatch, tmp_path, pending)
    with pytest.raises(MasteryInteractionError, match="graded by its own route"):
        await service.grade_interaction_semantic(
            "path", answer="5 km", question_id=interaction.interaction_id
        )


@pytest.mark.asyncio
async def test_semantic_entry_refuses_a_group_holding_a_routed_leaf(monkeypatch, tmp_path):
    from deeptutor.learning.service import MasteryInteractionError

    routed = question(route="numeric", expected="5 km", qid="leaf-routed")
    plain = PendingQuestion(
        question_id="leaf-plain",
        knowledge_point_id="kp1",
        module_id="m",
        prompt="Plain",
        question_type="short",
        expected_answer="x",
    )
    group = PendingQuestion(
        question_id="group-1",
        knowledge_point_id="kp1",
        module_id="m",
        prompt="Group",
        question_type="group",
        questions=[plain, routed],
    )
    service, interaction = await _routed_card(monkeypatch, tmp_path, group)
    with pytest.raises(MasteryInteractionError, match="graded by its own route"):
        await service.grade_interaction_semantic(
            "path",
            answers={"leaf-routed": "5 km"},
            question_id=interaction.interaction_id,
        )


@pytest.mark.asyncio
async def test_chat_typed_numeric_answer_uses_the_routed_grader(monkeypatch, tmp_path):
    from deeptutor.capabilities.mastery.tools import MasteryGradeTool
    from deeptutor.learning.service import LearningService

    async def _boom(*_a, **_k):
        raise AssertionError("semantic judge must not grade a routed book exercise")

    monkeypatch.setattr(LearningService, "grade_interaction_semantic", _boom)
    pending = question(route="numeric", expected="5 km", qid="q-chat")
    service, interaction = await _routed_card(monkeypatch, tmp_path, pending)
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
