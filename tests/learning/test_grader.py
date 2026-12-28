"""Grading an exercise by its stored key, or by JEV when the key cannot decide."""

import json

import pytest

from deeptutor.learning import fill_blank
from deeptutor.learning.grader import GradeOutcome, Grader, GraderConfig
from deeptutor.learning.models import PendingQuestion
from deeptutor.learning.qbank.service import ItemView, to_pending_question
from deeptutor.learning.semantic_assessment import route_questions
from tests.learning.grading_support import (
    ScriptedJev,
    essay_response,
    fill_blank_response,
    question,
)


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
async def test_exact_deferred_numeric_match_is_never_fuzzy_matched():
    # The math check cannot decide between two decimals. A similarity ratio would accept 3.14
    # for 3.1, so without JEV the answer stays ungraded.
    outcome = await Grader().grade(
        question(route="exact", expected="3.1", prompt="x = ____"),
        "3.14",
    )
    assert outcome.result == "feedback_only"
    assert outcome.counted is False
    assert outcome.ai_graded is False


@pytest.mark.asyncio
async def test_exact_deferred_match_can_go_to_jev():
    client = ScriptedJev({"answers": {"fb1": {"score": 2, "confidence": 0.95}}})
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
    client = ScriptedJev({"answers": {"fb1": {"score": 2, "confidence": 0.95}}})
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
    # The math check is replaced because no real word answer was found that it calls
    # correct, and only such an answer shows which of the two comes first.

    monkeypatch.setattr(
        fill_blank,
        "decide",
        lambda *_args, **_kwargs: fill_blank.Decision("correct", None, ""),
    )
    client = ScriptedJev({"answers": {"fb1": {"score": 2, "confidence": 0.95}}})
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
    client = ScriptedJev({"answers": {"fb1": {"score": 2, "confidence": 0.95}}})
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
@pytest.mark.parametrize(
    ("prompt", "asks_jev"),
    [("Simplify: ____", True), ("The expression is ____.", False)],
)
async def test_exact_prompt_form_requirement_reaches_the_math_check(prompt, asks_jev):
    # The two expressions are equal. Only a prompt that asks for a form leaves that open,
    # exactly as ``semantic_assessment.exact_with_reason`` does.
    client = ScriptedJev({"answers": {"fb1": {"score": 0, "confidence": 0.95}}})
    outcome = await Grader(jev_client=client).grade(
        question(route="exact", expected="(x + 1)^2", prompt=prompt),
        "x^2 + 2x + 1",
    )
    assert outcome.ai_graded is asks_jev
    assert bool(client.calls) is asks_jev
    assert outcome.result == ("incorrect" if asks_jev else "correct")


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
    ("score", "expected"),
    [(1.5, "correct"), (1.0, "partial"), (0.5, "incorrect")],
)
async def test_jev_multi_answer_uses_the_three_way_thresholds(score, expected):
    # A multi-answer / classified solution keeps its 0.3/0.7 bands.
    client = ScriptedJev(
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
    client = ScriptedJev({"answers": {"fb1": {"score": 1.5, "confidence": 0.95}}})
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
    client = ScriptedJev({"answers": {"fb1": {"score": 1.5, "confidence": 0.95}}})
    outcome = await Grader(jev_client=client).grade(pending, "y + x")
    assert outcome.result == "correct"
    assert outcome.s == pytest.approx(0.75)
    assert "multi1" not in client.calls[0]["questions"]


@pytest.mark.asyncio
@pytest.mark.parametrize("score", [2.5, -0.5, 100])
async def test_a_jev_score_outside_its_scale_gives_no_grade(score):
    client = ScriptedJev(fill_blank_response(score))
    outcome = await Grader(jev_client=client).grade(
        question(route="numeric", expected="x + y"), "y + x"
    )
    assert outcome.result == "feedback_only"
    assert outcome.counted is False
    assert len(client.calls) == 1


@pytest.mark.asyncio
async def test_an_essay_with_a_scoring_point_left_out_gives_no_grade():
    client = ScriptedJev(essay_response(0.95, 0.9))
    outcome = await Grader(jev_client=client).grade(
        question(route="essay", expected="1. A。2. B。3. C。"), "A, B and C"
    )
    assert outcome.result == "feedback_only"
    assert outcome.counted is False
    assert len(client.calls) == 1


@pytest.mark.asyncio
async def test_essay_scores_fraction_of_reference_points():
    reference = "1. 方向相同。2. 速度大小不变。3. 位移随时间线性增加。"
    client = ScriptedJev(essay_response(0.95, 0.9, 0.1))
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
    client = ScriptedJev(essay_response(0.55, 0.45))
    outcome = await Grader(jev_client=client).grade(
        question(route="essay", expected="1. A。2. B。"), "A and maybe B"
    )
    assert outcome.result == "partial"
    assert outcome.confidence < GraderConfig.COUNTED_CONFIDENCE
    assert outcome.counted is False


@pytest.mark.asyncio
async def test_proof_pilot_on_scores_steps(monkeypatch):
    # The switch is a constant, so a test sets both positions.
    monkeypatch.setattr(GraderConfig, "PROOF_PILOT", True)
    client = ScriptedJev(essay_response(0.95, 0.9))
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
    # The switch is a constant, so a test sets both positions.
    monkeypatch.setattr(GraderConfig, "PROOF_PILOT", False)
    client = ScriptedJev()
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
    outcome = await Grader().grade(question(route="essay", expected="1. A。2. B。"), "A and B")
    assert outcome.result == "feedback_only"
    assert outcome.counted is False
    assert outcome.ai_graded is False


@pytest.mark.asyncio
async def test_scoring_points_keep_abbreviations_and_decimals_together():
    reference = "Use Fig. 3 at 9.8, e.g. the same value."
    client = ScriptedJev(essay_response(0.95))

    outcome = await Grader(jev_client=client).grade(
        question(route="essay", expected=reference), "the same value"
    )

    assert outcome.rationale == [{"step": 1, "ref_part": 0, "met": True}]
    assert list(client.calls[0]["questions"]) == ["point1"]
    assert reference in client.calls[0]["state"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reference",
    [
        "参考答案：1. Direction is the same. 2. Speed is unchanged.",
        "Reference answer: 1. Direction is the same. 2. Speed is unchanged.",
    ],
)
async def test_grading_omits_reference_label_from_scoring_points(reference):
    client = ScriptedJev(essay_response(0.95, 0.95))

    outcome = await Grader(jev_client=client).grade(
        question(route="essay", expected=reference), "direction and speed"
    )

    assert [entry["ref_part"] for entry in outcome.rationale] == [0, 1]
    assert list(client.calls[0]["questions"]) == ["point1", "point2"]
    assert "参考答案" not in client.calls[0]["state"]
    assert "Reference answer" not in client.calls[0]["state"]


@pytest.mark.asyncio
async def test_grading_keeps_inner_semicolon_in_numbered_scoring_point():
    client = ScriptedJev(essay_response(0.95, 0.95))

    outcome = await Grader(jev_client=client).grade(
        question(route="essay", expected="1. First；still first。2. Second"),
        "first and second",
    )

    assert [entry["ref_part"] for entry in outcome.rationale] == [0, 1]
    assert "First；still first" in client.calls[0]["state"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reference",
    ["a) Alpha. b) Beta.", "(a) Alpha. (b) Beta.", "① Alpha ② Beta"],
)
async def test_grading_recognises_alternative_scoring_markers(reference):
    client = ScriptedJev(essay_response(0.95, 0.95))

    outcome = await Grader(jev_client=client).grade(
        question(route="essay", expected=reference), "alpha and beta"
    )

    assert [entry["ref_part"] for entry in outcome.rationale] == [0, 1]
    assert list(client.calls[0]["questions"]) == ["point1", "point2"]


@pytest.mark.asyncio
async def test_too_many_scoring_points_is_feedback_only_without_truncation():
    reference = " ".join(f"{index}. Point {index}." for index in range(1, 14))
    client = ScriptedJev()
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
    client = ScriptedJev(essay_response(0.95))
    outcome = await Grader(jev_client=client).grade(
        question(route="essay", expected=reference), "the answer"
    )
    assert outcome.result == "correct"
    assert outcome.counted is False
    assert client.calls


@pytest.mark.asyncio
async def test_single_unmarked_short_reference_counts():
    client = ScriptedJev(essay_response(0.95))
    outcome = await Grader(jev_client=client).grade(
        question(route="essay", expected="A short single point."), "the answer"
    )
    assert outcome.result == "correct"
    assert outcome.counted is True


@pytest.mark.asyncio
async def test_student_answer_is_capped_before_being_embedded_in_the_prompt():
    marker = "SHOULD_NOT_BE_SENT"
    answer = "x" * GraderConfig.MAX_ANSWER_PROMPT_CHARS + marker
    client = ScriptedJev(essay_response(0.95, 0.95))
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
    client = ScriptedJev()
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
    client = ScriptedJev()
    outcome = await Grader(jev_client=client).grade(question(route=route, expected=""), "   ")
    assert outcome.result == "feedback_only"
    assert outcome.counted is False
    assert client.calls == []


@pytest.mark.asyncio
async def test_missing_jev_confidence_is_not_treated_as_perfect():
    client = ScriptedJev({"answers": {"fb1": {"score": 2}}})
    outcome = await Grader(jev_client=client).grade(
        question(route="numeric", expected="x + y"), "y + x"
    )
    assert outcome.confidence == 0.5
    assert outcome.counted is False


@pytest.mark.asyncio
async def test_unknown_route_is_feedback_only_not_exact():
    outcome = await Grader().grade(question(route="telepathy", expected="B"), "B")
    assert outcome.result == "feedback_only"
    assert outcome.counted is False
    assert outcome.confidence == 0.0


@pytest.mark.asyncio
async def test_jev_model_name_is_used_for_the_default_prompt_model(monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_JEV_MODEL", "provider/jev-test")
    client = ScriptedJev({"answers": {"fb1": {"score": 2, "confidence": 0.95}}})
    await Grader(jev_client=client).grade(question(route="numeric", expected="x + y"), "y + x")
    assert client.calls[0]["model"] == "provider/jev-test"


def test_question_bank_items_are_wired_to_a_grading_route():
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
def test_question_bank_prose_uses_the_worked_solution_as_its_reference(qtype, is_proof, route):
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
    client = ScriptedJev(essay_response(0.95, 0.05))
    outcome = await Grader(jev_client=client).grade(pending, "First point only")
    assert outcome.s == pytest.approx(0.5)
    assert outcome.result == "partial"
    assert outcome.counted is True
    assert [entry["ref_part"] for entry in outcome.rationale] == [0, 1]


@pytest.mark.asyncio
async def test_fill_blank_routing_preserves_the_grading_route(monkeypatch):
    # JEV's client: not configured, so routing gets no answer.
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
    # JEV's client: not configured, so routing gets no answer.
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
@pytest.mark.parametrize("reply", ["不对", "错的"])
async def test_true_false_chinese_negations_are_readable_false(reply):
    outcome = await Grader().grade(question(route="true_false", expected="false"), reply)
    assert outcome.result == "correct"
    assert outcome.counted is True
