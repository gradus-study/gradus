"""Route a book-exercise answer to the cheapest grader that can decide it.

A pending question carries a server-side ``grading_profile.route``. ``exact``
answers are settled by the deterministic matchers already used by the
mastery path, ``numeric`` answers are normalised and compared with a
tolerance derived from the reference, and the prose routes (``essay`` and
``proof``) ask an injected JEV client one yes/no question per scoring point.

The grader deliberately owns no HTTP client. The caller injects the JEV
callable (``deeptutor.services.session`` does this for card answers), so this
module stays offline and every AI decision is observable in a synthetic test.

The rationale never carries reference text. It is a list of
``{"step", "ref_part", "met"}`` records where ``ref_part`` is a zero-based
offset into the reference's scoring points.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import re
from typing import Any, ClassVar, Literal
import unicodedata

from deeptutor.learning import fill_blank_jev as jev
from deeptutor.learning.grading import grade_answer
from deeptutor.learning.prompts import LearningPrompts
from deeptutor.services.jev_thresholds import JevThresholds

GradeResult = Literal["correct", "partial", "incorrect", "feedback_only"]


@dataclass(frozen=True)
class GradeOutcome:
    """One grader decision and the evidence that produced it."""

    s: float
    result: GradeResult
    confidence: float
    ai_graded: bool
    rationale: list[dict[str, Any]] = field(default_factory=list)
    counted: bool = False

    def to_dict(self) -> dict[str, Any]:
        """A JSON-safe shape for the attempt/result dictionary."""
        return {
            "s": self.s,
            "result": self.result,
            "confidence": self.confidence,
            "ai_graded": self.ai_graded,
            "rationale": [dict(entry) for entry in self.rationale],
            "counted": self.counted,
        }


class GraderConfig:
    """Every threshold the grader uses. Class constants so one place changes all routes."""

    PROOF_PILOT: bool = True
    COUNTED_CONFIDENCE: float = JevThresholds.COUNTED_CONFIDENCE
    RELATIVE_TOLERANCE: float = 1e-3
    ABSOLUTE_TOLERANCE: float = 1e-9
    POINT_THRESHOLD: float = JevThresholds.POINT_PROBABILITY
    JEV_SINGLE_CORRECT: float = JevThresholds.FILL_BLANK_SINGLE_CORRECT
    JEV_MULTI_CORRECT: float = JevThresholds.FILL_BLANK_MULTI_CORRECT
    JEV_MULTI_INCORRECT: float = JevThresholds.FILL_BLANK_MULTI_INCORRECT
    MAX_SCORING_POINTS: int = 12
    MAX_PROMPT_CHARS: int = 2000
    MAX_ANSWER_PROMPT_CHARS: int = 4000
    SINGLE_POINT_COUNTED_MAX_CHARS: int = 300


@dataclass(frozen=True)
class _Quantity:
    raw: float
    base: float
    dimension: tuple[tuple[str, int], ...]
    literal: str
    has_unit: bool


class Grader:
    """Deterministic-first, AI-second grading for book-exercise questions."""

    _SUPERSCRIPT_DIGITS: ClassVar[dict[str, str]] = {
        "⁰": "0",
        "¹": "1",
        "²": "2",
        "³": "3",
        "⁴": "4",
        "⁵": "5",
        "⁶": "6",
        "⁷": "7",
        "⁸": "8",
        "⁹": "9",
    }
    _SUPERSCRIPT_RUN = re.compile("[" + "".join(_SUPERSCRIPT_DIGITS) + "⁻]+")
    _OPERATOR_TRANSLATION = str.maketrans(
        {
            "−": "-",
            "–": "-",
            "—": "-",
            "﹣": "-",
            "×": "*",
            "·": "*",
            "⋅": "*",
            "∙": "*",
            "÷": "/",
            "⁄": "/",
            "∕": "/",
            "，": ",",
            "％": "%",
        }
    )
    # Base-unit factors and SI base dimensions. Comparing the expanded
    # dimension tuple lets derived spellings meet: ``Pa`` is ``N/m2``, ``W`` is
    # ``J/s``, and a litre is a cubic decimetre. ``5 s`` still cannot
    # masquerade as a length.
    _UNITS: ClassVar[dict[str, tuple[dict[str, int], float]]] = {
        "m": ({"length": 1}, 1.0),
        "meter": ({"length": 1}, 1.0),
        "meters": ({"length": 1}, 1.0),
        "metre": ({"length": 1}, 1.0),
        "metres": ({"length": 1}, 1.0),
        "km": ({"length": 1}, 1000.0),
        "kilometer": ({"length": 1}, 1000.0),
        "kilometers": ({"length": 1}, 1000.0),
        "kilometre": ({"length": 1}, 1000.0),
        "kilometres": ({"length": 1}, 1000.0),
        "dm": ({"length": 1}, 0.1),
        "cm": ({"length": 1}, 0.01),
        "mm": ({"length": 1}, 0.001),
        "um": ({"length": 1}, 1e-6),
        "μm": ({"length": 1}, 1e-6),
        "µm": ({"length": 1}, 1e-6),
        "nm": ({"length": 1}, 1e-9),
        "kg": ({"mass": 1}, 1.0),
        "g": ({"mass": 1}, 0.001),
        "mg": ({"mass": 1}, 1e-6),
        "ug": ({"mass": 1}, 1e-9),
        "μg": ({"mass": 1}, 1e-9),
        "t": ({"mass": 1}, 1000.0),
        "s": ({"time": 1}, 1.0),
        "sec": ({"time": 1}, 1.0),
        "secs": ({"time": 1}, 1.0),
        "second": ({"time": 1}, 1.0),
        "seconds": ({"time": 1}, 1.0),
        "ms": ({"time": 1}, 1e-3),
        "us": ({"time": 1}, 1e-6),
        "μs": ({"time": 1}, 1e-6),
        "min": ({"time": 1}, 60.0),
        "mins": ({"time": 1}, 60.0),
        "minute": ({"time": 1}, 60.0),
        "minutes": ({"time": 1}, 60.0),
        "h": ({"time": 1}, 3600.0),
        "hr": ({"time": 1}, 3600.0),
        "hrs": ({"time": 1}, 3600.0),
        "hour": ({"time": 1}, 3600.0),
        "hours": ({"time": 1}, 3600.0),
        "N": ({"mass": 1, "length": 1, "time": -2}, 1.0),
        "kN": ({"mass": 1, "length": 1, "time": -2}, 1000.0),
        "MN": ({"mass": 1, "length": 1, "time": -2}, 1e6),
        "J": ({"mass": 1, "length": 2, "time": -2}, 1.0),
        "kJ": ({"mass": 1, "length": 2, "time": -2}, 1000.0),
        "MJ": ({"mass": 1, "length": 2, "time": -2}, 1e6),
        "W": ({"mass": 1, "length": 2, "time": -3}, 1.0),
        "kW": ({"mass": 1, "length": 2, "time": -3}, 1000.0),
        "MW": ({"mass": 1, "length": 2, "time": -3}, 1e6),
        "Hz": ({"time": -1}, 1.0),
        "kHz": ({"time": -1}, 1000.0),
        "MHz": ({"time": -1}, 1e6),
        "GHz": ({"time": -1}, 1e9),
        "V": ({"mass": 1, "length": 2, "time": -3, "current": -1}, 1.0),
        "mV": ({"mass": 1, "length": 2, "time": -3, "current": -1}, 1e-3),
        "kV": ({"mass": 1, "length": 2, "time": -3, "current": -1}, 1000.0),
        "A": ({"current": 1}, 1.0),
        "mA": ({"current": 1}, 1e-3),
        "uA": ({"current": 1}, 1e-6),
        "μA": ({"current": 1}, 1e-6),
        "Pa": ({"mass": 1, "length": -1, "time": -2}, 1.0),
        "hPa": ({"mass": 1, "length": -1, "time": -2}, 100.0),
        "kPa": ({"mass": 1, "length": -1, "time": -2}, 1000.0),
        "MPa": ({"mass": 1, "length": -1, "time": -2}, 1e6),
        # Volume is stored in cubic metres so litre spellings and ``cm³``
        # convert to the same base.
        "L": ({"length": 3}, 1e-3),
        "l": ({"length": 3}, 1e-3),
        "liter": ({"length": 3}, 1e-3),
        "liters": ({"length": 3}, 1e-3),
        "litre": ({"length": 3}, 1e-3),
        "litres": ({"length": 3}, 1e-3),
        "dL": ({"length": 3}, 1e-4),
        "cL": ({"length": 3}, 1e-5),
        "mL": ({"length": 3}, 1e-6),
        "ml": ({"length": 3}, 1e-6),
        "mol": ({"amount": 1}, 1.0),
        "mmol": ({"amount": 1}, 1e-3),
        "%": ({"ratio": 1}, 0.01),
    }
    _NUMBER = re.compile(
        r"(?P<literal>[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)(?P<unit>.*)"
    )
    _FRACTION = re.compile(r"[+-]?\d+\s*/\s*\d+")
    _SIMPLE_UNIT = re.compile(r"(?P<unit>[A-Za-zµμ%]+)(?P<power>[+-]?\d+)?")
    _NUMBERED_MARKER = re.compile(
        r"(?:(?<=^)|(?<=[\n。；;！？!?])|(?<=\s))"
        r"(?:\d{1,2}[.、)）]|[（(]\d{1,2}[)）]|[A-Za-z][)）]|[（(][A-Za-z][)）]|[①-⑳])"
        r"(?!\d)\s*",
        re.MULTILINE,
    )
    _REFERENCE_PREFIX = re.compile(
        r"^(?:参考答案|参考解答|参考解析|标准答案|答案|解析|评分点|评分标准|"
        r"reference\s+answer|answer|solution|marking\s+scheme)\s*[:：]\s*",
        re.IGNORECASE,
    )
    _ABBREVIATIONS: ClassVar[frozenset[str]] = frozenset(
        {
            "al",
            "approx",
            "cf",
            "dr",
            "e.g",
            "eq",
            "etc",
            "fig",
            "i.e",
            "mr",
            "mrs",
            "ms",
            "no",
            "prof",
            "ref",
            "vs",
        }
    )

    def __init__(self, jev_client: Any = None, config: Any = None):
        # ``jev_client`` may be caller-supplied; ``jev.call`` applies the shared
        # data notice before invoking any client, so it cannot bypass it.
        self._client = jev_client
        self._config = config if config is not None else GraderConfig

    def _setting(self, name: str) -> Any:
        return getattr(self._config, name)

    async def grade(self, question: Any, answer: str) -> GradeOutcome:
        """Grade ``answer`` against ``question`` using its ``grading_profile.route``."""
        route = self._route(question)
        if route == "exact":
            return await self._grade_exact(question, str(answer or ""))
        if route == "numeric":
            return await self._grade_numeric(question, str(answer or ""))
        if route == "essay":
            return await self._grade_prose(question, str(answer or ""), proof=False)
        if route == "proof":
            return await self._grade_prose(question, str(answer or ""), proof=True)
        if route == "feedback_only":
            return self._feedback_only()
        # An explicit but unrecognised route is not a licence to fall through
        # to a confident exact match.
        return self._feedback_only()

    # ``grade_question`` is the spelling a caller reaches for first; keep both.
    grade_question = grade

    @classmethod
    def _route(cls, question: Any) -> str:
        profile = getattr(question, "grading_profile", None) or {}
        route = str(profile.get("route") or "").strip().lower()
        aliases = {
            "choice": "exact",
            "true_false": "exact",
            "truefalse": "exact",
            "true-false": "exact",
            "true/false": "exact",
            "tf": "exact",
            "fill": "exact",
            "fill_blank": "exact",
            "fill-in-the-blank": "exact",
            "number": "numeric",
            "numeric_answer": "numeric",
            "numeric_value": "numeric",
            "short_answer": "essay",
            "long_answer": "essay",
            "free_text": "essay",
            "解答题": "essay",
            "论述题": "essay",
            "证明题": "proof",
            "证明": "proof",
            "feedback": "feedback_only",
        }
        if route:
            return aliases.get(route, route)
        question_type = str(getattr(question, "question_type", "") or "").lower()
        if question_type == "choice":
            return "exact"
        if question_type in {"proof", "证明题"}:
            return "proof"
        if question_type in {"open", "essay", "解答题", "论述题"}:
            return "essay"
        return "exact"

    @staticmethod
    def is_routed_book_exercise(question: Any) -> bool:
        """Whether a card belongs to the book-exercise grader's contract.

        New producers write ``source_type="book_exercise"``. Question-bank
        cards predate that name: they carry their bank ``source_type`` for the
        learner-facing source badge and identify the exercise with
        ``exercise_id``. A grading route is what distinguishes the wired bank
        items from ordinary cards, so the two forms meet here.
        """
        provenance = getattr(question, "provenance", None) or {}
        if str(provenance.get("source_type") or "") == "book_exercise":
            return True
        profile = getattr(question, "grading_profile", None) or {}
        return bool(provenance.get("exercise_id")) and bool(
            str(profile.get("route") or "").strip()
        )

    async def _grade_exact(self, question: Any, answer: str) -> GradeOutcome:
        expected = str(getattr(question, "expected_answer", "") or "")
        question_type = str(getattr(question, "question_type", "") or "short")
        profile = getattr(question, "grading_profile", None) or {}
        accepted = [
            str(item)
            for item in (getattr(question, "accepted_answers", None) or [])
            if str(item).strip()
        ]
        standards = [expected, *accepted]
        if not any(standard.strip() for standard in standards):
            # A missing key is not a wrong answer. Returning an incorrect
            # verdict here would make an absent answer key look like learner
            # evidence and would let the receipt skip the lesson check.
            return self._feedback_only()
        if not str(answer or "").strip():
            # A blank reply is ungraded, matching the semantic path. It is not
            # evidence that the learner got the objective wrong.
            return self._feedback_only()
        raw_route = str(profile.get("route") or "").strip().lower()
        true_false = raw_route in {
            "true_false",
            "truefalse",
            "true-false",
            "true/false",
            "tf",
        } or question_type.lower() in {
            "true_false",
            "truefalse",
            "boolean",
            "bool",
            "判断题",
        }
        if true_false:
            if not any(self._true_false(standard) is not None for standard in standards):
                # A key that is not a boolean is broken, not wrong. Counting
                # it would turn an unusable answer key into learner evidence.
                return self._feedback_only()
            answer_value = self._true_false(answer)
            if answer_value is None:
                # An unparseable reply ("not sure") is unreadable, not wrong.
                return self._feedback_only()
            correct = any(
                self._true_false(standard) == answer_value for standard in standards
            )
        elif question_type == "choice":
            from deeptutor.learning.pending import resolve_answer

            choice_map = getattr(question, "choice_map", None) or {}
            resolved_standards = [
                label
                for label in (
                    resolve_answer(standard, choice_map) for standard in standards
                )
                if label
            ]
            if choice_map and not resolved_standards:
                # The key names an option body this legacy card never stored.
                # Comparing the learner's label with that body can only be a
                # guess, so leave the card ungraded rather than wrong.
                return self._feedback_only()
            correct = any(
                bool(standard.strip())
                and grade_answer(answer, standard, "choice")
                for standard in (resolved_standards or standards)
            )
        else:
            # Keep one deterministic contract with the semantic path: only a
            # fill-in-the-blank leaf is settled here, word answers go to the
            # judge, a JEV veto is honoured, and a prompt asking for a form is
            # passed through to the math check.
            from deeptutor.learning import semantic_assessment

            verdict, reason = semantic_assessment.exact_with_reason(question, answer)
            if verdict is not None:
                if verdict.result == "correct":
                    return self._deterministic(True)
                if verdict.result == "incorrect":
                    return self._deterministic(False)
                return self._feedback_only()
            if reason == "sympy_unavailable":
                # The fill-blank engine cannot run at all without sympy. For
                # literals and unit quantities the numeric route already owns
                # the precision policy, so reuse it instead of a similarity
                # ratio. Symbolic answers fall through to JEV there.
                return await self._grade_numeric(question, answer)
            # Any other defer (``numeric_only``, ``form_required``, ...) is not
            # exact. A short-answer similarity ratio would accept 3.14 for 3.1,
            # conflicting with the numeric route's precision policy. Let JEV
            # decide, or remain ungraded when unavailable.
            return await self._jev_fill_blank(question, answer)
        return self._deterministic(correct)

    @classmethod
    def _true_false(cls, text: str) -> bool | None:
        token = str(text or "").strip().lower().rstrip("。.!！")
        if token in {"true", "t", "yes", "y", "1", "对", "正确", "√", "是", "对的", "是的"}:
            return True
        if token in {
            "false", "f", "no", "n", "0", "错", "错误", "×", "否",
            "不对", "错的", "不正确", "不是", "不对的",
        }:
            return False
        return None

    def _deterministic(self, correct: bool, *, note: str = "") -> GradeOutcome:
        rationale = [{"step": 1, "ref_part": 0, "met": bool(correct)}]
        if note:
            rationale[0]["note"] = note
        return GradeOutcome(
            s=1.0 if correct else 0.0,
            result="correct" if correct else "incorrect",
            confidence=1.0,
            ai_graded=False,
            rationale=rationale,
            counted=True,
        )

    async def _grade_numeric(self, question: Any, answer: str) -> GradeOutcome:
        expected = str(getattr(question, "expected_answer", "") or "")
        accepted = [
            str(item)
            for item in (getattr(question, "accepted_answers", None) or [])
            if str(item).strip()
        ]
        references = [expected, *accepted]
        if not any(reference.strip() for reference in references):
            # A missing key is ungraded, whether or not the learner typed
            # something. Only the exact route used to make that distinction.
            return self._feedback_only()
        if not str(answer or "").strip():
            return self._feedback_only()
        answer_quantity = self._parse_quantity(answer)
        if answer_quantity is None:
            return await self._jev_fill_blank(question, answer)
        parsed = [self._parse_quantity(item) for item in references]
        usable = [item for item in parsed if item is not None]
        if not usable:
            return await self._jev_fill_blank(question, answer)
        correct = False
        note = ""
        any_reference_unit = any(reference.has_unit for reference in usable)
        for reference in usable:
            if answer_quantity.has_unit and not reference.has_unit:
                if any_reference_unit:
                    # A unitless alternative cannot settle a unit-bearing
                    # answer; the unit-bearing references can.
                    continue
                if answer_quantity.dimension != (("ratio", 1),):
                    # The student supplied a unit the reference never gave.
                    # That is not decidable from the literal alone.
                    return await self._jev_fill_blank(question, answer)
            decision = self._compare_quantity(reference, answer_quantity)
            if decision is None:
                return await self._jev_fill_blank(question, answer)
            matched, reference_note = decision
            if matched:
                correct = True
                note = reference_note
                break
            note = note or reference_note
        return self._deterministic(correct, note=note)

    async def _jev_fill_blank(self, question: Any, answer: str) -> GradeOutcome:
        if self._client is None:
            return self._feedback_only()
        profile = getattr(question, "grading_profile", None) or {}
        ask_multi = profile.get("status") != "ok"
        body = jev.grade_body(
            question,
            answer,
            ask_multi=ask_multi,
            model=jev.model_name(),
        )
        if body is None:
            return self._feedback_only()
        try:
            response = await jev.call(self._client, body)
        except Exception:
            return self._feedback_only()
        parsed = jev.parse_grade(response, ask_multi=ask_multi)
        if parsed is None:
            return self._feedback_only()
        score, jev_confidence, multi_probability = parsed
        # An unstated confidence is not a perfect one. 0.5 deliberately sits
        # below COUNTED_CONFIDENCE so the verdict stays out of mastery.
        confidence = 0.5 if jev_confidence is None else float(jev_confidence)
        if ask_multi:
            multiplicity = (
                "multi"
                if multi_probability is not None
                and multi_probability >= JevThresholds.ROUTE_MULTI_PROBABILITY
                else "single"
            )
        else:
            multiplicity = "multi" if profile.get("multiplicity") == "multi" else "single"
        return self._ai_outcome(
            s=score,
            confidence=confidence,
            result=self._jev_result(score, multiplicity),
            rationale=[
                {
                    "step": 1,
                    "ref_part": 0,
                    "met": score >= float(self._setting("POINT_THRESHOLD")),
                }
            ],
        )

    async def _grade_prose(self, question: Any, answer: str, *, proof: bool) -> GradeOutcome:
        reference = str(getattr(question, "expected_answer", "") or "").strip()
        if not reference:
            # No reference means no scoring points, so a blank answer here is
            # ungraded rather than a counted miss.
            return self._feedback_only()
        if proof and not bool(self._setting("PROOF_PILOT")):
            return self._feedback_only()
        answer_text = str(answer or "").strip()
        if not answer_text:
            return self._feedback_only()
        points, has_markers = self._split_scoring_points(reference)
        if not points or self._client is None:
            return self._feedback_only()
        if len(points) > int(self._setting("MAX_SCORING_POINTS")):
            # Truncating would silently grade an arbitrary prefix, so an
            # over-fragmented reference gets feedback only.
            return self._feedback_only()
        single_unmarked = not has_markers and len(points) == 1
        counted_override: bool | None = None
        if single_unmarked and len(reference) > int(
            self._setting("SINGLE_POINT_COUNTED_MAX_CHARS")
        ):
            # All-or-nothing on a long answer is too coarse to move mastery.
            counted_override = False
        cap = int(self._setting("MAX_ANSWER_PROMPT_CHARS"))
        if len(answer_text) > cap:
            answer_text = answer_text[:cap]
            counted_override = False
        try:
            response = await jev.call(
                self._client,
                self._prose_body(question, answer_text, points, proof=proof),
            )
        except Exception:
            return self._feedback_only()
        probabilities = self._point_probabilities(response, len(points))
        if probabilities is None:
            return self._feedback_only()
        threshold = float(self._setting("POINT_THRESHOLD"))
        met = [probability >= threshold for probability in probabilities]
        s = sum(1 for value in met if value) / len(met)
        confidence = min(abs(probability - 0.5) * 2 for probability in probabilities)
        return self._ai_outcome(
            s=s,
            confidence=confidence,
            rationale=[
                {
                    "step": index + 1,
                    "ref_part": index,
                    "met": bool(value),
                }
                for index, value in enumerate(met)
            ],
            # A proof is never mastery evidence (ARCHITECTURE #6): keep the
            # feedback, drop the count.
            counted=False if proof else counted_override,
        )

    def _prose_body(
        self, question: Any, answer: str, points: list[str], *, proof: bool
    ) -> dict[str, Any]:
        prompts = LearningPrompts.section("grader_prose")
        state_lines = [
            LearningPrompts.render(
                prompts["question"],
                prompt=str(getattr(question, "prompt", "") or "")[
                    : int(self._setting("MAX_PROMPT_CHARS"))
                ],
            ),
            LearningPrompts.render(
                prompts["answer"],
                answer=json.dumps(answer, ensure_ascii=False),
            ),
            prompts["points_header"],
        ]
        state_lines.extend(
            LearningPrompts.render(prompts["point"], index=index, point=point)
            for index, point in enumerate(points, 1)
        )
        questions: dict[str, dict[str, str]] = {}
        for index in range(1, len(points) + 1):
            questions[f"point{index}"] = {
                "type": "noul",
                "instructions": LearningPrompts.render(
                    prompts["proof_question" if proof else "essay_question"],
                    index=index,
                ),
            }
        return {
            "model": jev.model_name(),
            "state": "\n".join(state_lines),
            "questions": questions,
        }

    def _ai_outcome(
        self,
        *,
        s: float,
        confidence: float,
        rationale: list[dict[str, Any]],
        result: GradeResult | None = None,
        counted: bool | None = None,
    ) -> GradeOutcome:
        if result is None:
            if s >= 1.0:
                result = "correct"
            elif s <= 0.0:
                result = "incorrect"
            else:
                result = "partial"
        if counted is None:
            counted = confidence >= float(self._setting("COUNTED_CONFIDENCE"))
        return GradeOutcome(
            s=float(s),
            result=result,
            confidence=float(confidence),
            ai_graded=True,
            rationale=rationale,
            counted=counted,
        )

    def _jev_result(self, s: float, multiplicity: str) -> GradeResult:
        """Single answers split at ``JevThresholds.FILL_BLANK_SINGLE_CORRECT``; multi answers
        keep ``FILL_BLANK_MULTI_INCORRECT`` / ``FILL_BLANK_MULTI_CORRECT``."""
        if multiplicity == "multi":
            if s >= float(self._setting("JEV_MULTI_CORRECT")):
                return "correct"
            if s <= float(self._setting("JEV_MULTI_INCORRECT")):
                return "incorrect"
            return "partial"
        return (
            "correct"
            if s >= float(self._setting("JEV_SINGLE_CORRECT"))
            else "incorrect"
        )

    def _feedback_only(self) -> GradeOutcome:
        return GradeOutcome(
            s=0.0,
            result="feedback_only",
            confidence=0.0,
            ai_graded=False,
            rationale=[],
            counted=False,
        )

    def _scoring_points(self, reference: str) -> list[str]:
        """Split a reference into deterministic scoring points.

        Numbered items win when present; otherwise sentences and lines are
        used. A marker followed by a digit is not a marker, so ``3.14`` stays
        inside its sentence.
        """
        points, _has_markers = self._split_scoring_points(reference)
        return points

    def _split_scoring_points(self, reference: str) -> tuple[list[str], bool]:
        """The points and whether an explicit marker produced them."""
        text = self._REFERENCE_PREFIX.sub("", str(reference or "").strip()).strip()
        if not text:
            return [], False
        markers = [
            marker
            for marker in self._NUMBERED_MARKER.finditer(text)
            if self._marker_is_real(text, marker)
        ]
        points: list[str] = []
        has_markers = bool(markers)
        if markers:
            prefix = text[: markers[0].start()].strip()
            if prefix:
                points.append(prefix)
            for index, marker in enumerate(markers):
                end = markers[index + 1].start() if index + 1 < len(markers) else len(text)
                segment = text[marker.end() : end].strip()
                if segment:
                    points.append(segment)
        else:
            points = self._sentence_points(text)
        if not points:
            points = [text]
        return points, has_markers

    @classmethod
    def _marker_is_real(cls, text: str, marker: re.Match[str]) -> bool:
        """Reject a numeric marker that is really an abbreviation's number.

        ``Fig. 3`` and ``No. 4`` look like list markers to the regex. The
        preceding word tells them apart from ``1.`` after a sentence boundary.
        """
        raw = marker.group(0).lstrip()
        if not re.match(r"[（(]?\d", raw):
            return True
        prefix = text[: marker.start()].rstrip()
        token_match = re.search(r"([A-Za-z][A-Za-z.]*?)\.?$", prefix)
        if token_match is None:
            return True
        token = token_match.group(1).lower().rstrip(".")
        return token not in cls._ABBREVIATIONS

    def _sentence_points(self, text: str) -> list[str]:
        """Sentence fallback that leaves abbreviations and decimals alone."""
        points: list[str] = []
        start = 0
        index = 0
        length = len(text)
        while index < length:
            char = text[index]
            boundary = False
            end = index + 1
            next_index = index + 1
            if char in "。！？!?":
                boundary = True
            elif char == "\n":
                boundary = True
                end = index
            elif char == ".":
                previous = text[index - 1] if index else ""
                following = text[index + 1] if index + 1 < length else ""
                if not (previous.isdigit() and following.isdigit()):
                    token_match = re.search(r"([A-Za-z][A-Za-z.]*)$", text[start:index])
                    token = token_match.group(1).lower() if token_match else ""
                    abbreviation = token in self._ABBREVIATIONS or (
                        len(token) == 1 and token.isalpha()
                    )
                    boundary = (
                        not abbreviation
                        and not previous.isdigit()
                        and (not following or following.isspace())
                    )
            if boundary:
                segment = text[start:end].strip()
                if segment:
                    points.append(segment)
                start = end
            index = next_index
        tail = text[start:].strip()
        if tail:
            points.append(tail)
        return points

    def _point_probabilities(self, response: Any, count: int) -> list[float] | None:
        if not isinstance(response, dict):
            return None
        answers = response.get("answers")
        source = answers if isinstance(answers, dict) else response
        probabilities: list[float] = []
        for index in range(1, count + 1):
            entry = None
            for key in (f"point{index}", f"p{index}", f"q{index}", f"step{index}", str(index)):
                if key in source:
                    entry = source[key]
                    break
            probability = self._probability(entry)
            if probability is None:
                return None
            probabilities.append(probability)
        return probabilities

    @staticmethod
    def _probability(entry: Any) -> float | None:
        if isinstance(entry, bool):
            return None
        if isinstance(entry, (int, float)):
            value = float(entry)
        elif isinstance(entry, dict):
            raw = entry.get("noul")
            if raw is None:
                raw = entry.get("probability")
            if raw is None:
                raw = entry.get("p")
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                return None
            value = float(raw)
        else:
            return None
        return value if math.isfinite(value) and 0.0 <= value <= 1.0 else None

    def _parse_quantity(self, raw: str) -> _Quantity | None:
        text = self._normalize_numeric(raw)
        if not text:
            return None
        if self._FRACTION.fullmatch(text):
            numerator, denominator = text.split("/", 1)
            try:
                value = float(numerator) / float(denominator)
            except (ValueError, ZeroDivisionError):
                return None
            return _Quantity(value, value, (), text, False)
        match = self._NUMBER.fullmatch(text)
        if match is None:
            return None
        try:
            value = float(match.group("literal"))
        except ValueError:
            return None
        unit_text = match.group("unit").strip()
        if not unit_text:
            return _Quantity(value, value, (), match.group("literal"), False)
        unit = self._unit(unit_text)
        if unit is None:
            return None
        factor, dimension = unit
        return _Quantity(value, value * factor, dimension, match.group("literal"), True)

    def _normalize_numeric(self, raw: str) -> str:
        text = str(raw or "").strip()
        text = self._SUPERSCRIPT_RUN.sub(
            lambda match: "^"
            + "".join(self._SUPERSCRIPT_DIGITS.get(char, "-") for char in match.group(0)),
            text,
        )
        text = unicodedata.normalize("NFKC", text).translate(self._OPERATOR_TRANSLATION)
        # Spaces inside scientific notation are part of the operator, not a
        # digit boundary, so collapse them before the general whitespace rule.
        text = re.sub(
            r"\s*(?:\*|[xX])\s*10\s*\^?\s*\{?\s*([+-]?\d+)\s*\}?",
            r"e\1",
            text,
        )
        previous = None
        while previous != text:
            previous = text
            text = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", text)
        # A space-separated thousands group is a number; any other run of
        # whitespace stays put so ``"1 2"`` is never read as ``12``.
        previous = None
        while previous != text:
            previous = text
            text = re.sub(r"(?<=\d)\s(?=\d{3}(?:\D|$))", "", text)
        # Strip only the number/unit boundary. A space between two digits is
        # left alone (and therefore makes the literal unparseable).
        text = re.sub(r"(?<=[\d.])\s+(?=[A-Za-zµμ%]+)", "", text)
        return text

    @classmethod
    def _unit(cls, text: str) -> tuple[float, tuple[tuple[str, int], ...]] | None:
        token = text.strip().rstrip(".")
        if not token:
            return None
        if "/" in token:
            parts = token.split("/")
            if len(parts) != 2:
                return None
            numerator = cls._simple_unit(parts[0])
            denominator = cls._simple_unit(parts[1])
            if numerator is None or denominator is None:
                return None
            factor = numerator[0] / denominator[0]
            dimensions = dict(numerator[1])
            for dimension, power in denominator[1].items():
                dimensions[dimension] = dimensions.get(dimension, 0) - power
        elif "*" in token:
            factor = 1.0
            dimensions: dict[str, int] = {}
            for part in token.split("*"):
                simple = cls._simple_unit(part)
                if simple is None:
                    return None
                factor *= simple[0]
                for dimension, power in simple[1].items():
                    dimensions[dimension] = dimensions.get(dimension, 0) + power
        else:
            simple = cls._simple_unit(token)
            if simple is None:
                return None
            factor, dimensions = simple
        cleaned = tuple(sorted((key, power) for key, power in dimensions.items() if power))
        return factor, cleaned

    @classmethod
    def _simple_unit(cls, text: str) -> tuple[float, dict[str, int]] | None:
        match = cls._SIMPLE_UNIT.fullmatch(text.strip().replace("^", ""))
        if match is None:
            return None
        unit = cls._UNITS.get(match.group("unit"))
        if unit is None:
            return None
        dimension, factor = unit
        power = int(match.group("power") or 1)
        return factor**power, {
            base: base_power * power for base, base_power in dimension.items()
        }

    def _compare_quantity(
        self, reference: _Quantity, answer: _Quantity
    ) -> tuple[bool, str] | None:
        """Compare one reference with the answer, or defer when indeterminate."""
        if reference.has_unit and answer.has_unit:
            if reference.dimension != answer.dimension:
                return False, ""
            return (
                self._within_tolerance(answer.base, reference.base, reference.literal),
                "",
            )
        if reference.has_unit and not answer.has_unit:
            # Lenient: a student who leaves the unit off is read in the
            # reference's unit and the omission is recorded. Only a raw-value
            # match is deterministic; a match that exists only after scaling
            # to base units (``5000`` for ``5 km``) is a scale guess, so it
            # defers instead of counting either way.
            if self._within_tolerance(answer.raw, reference.raw, reference.literal):
                return True, "unit_missing"
            if self._within_tolerance(answer.base, reference.base, reference.literal):
                if reference.dimension == (("ratio", 1),):
                    # ``0.5`` for ``50%`` is the same dimensionless quantity,
                    # not a scale guess between length-like units.
                    return True, "unit_missing"
                return None
            return False, "unit_missing"
        if not reference.has_unit and answer.has_unit:
            # A unit the reference never gave cannot be checked
            # deterministically, except for a true ratio: ``50%`` and ``0.5``
            # name the same dimensionless quantity.
            if answer.dimension != (("ratio", 1),):
                return None
            if self._within_tolerance(answer.base, reference.base, reference.literal):
                return True, ""
            if self._within_tolerance(answer.raw, reference.raw, reference.literal):
                # ``50%`` against a bare ``50``: the same digits but not the
                # same quantity, so neither correct nor wrong.
                return None
            return False, ""
        return (
            self._within_tolerance(answer.raw, reference.raw, reference.literal),
            "",
        )

    def _within_tolerance(self, left: float, right: float, literal: str) -> bool:
        """Compare two numbers with a relative floor plus a near-zero absolute one."""
        relative = float(self._setting("RELATIVE_TOLERANCE")) * abs(right)
        precision = self._precision_tolerance(literal, right)
        absolute = float(self._setting("ABSOLUTE_TOLERANCE"))
        return abs(left - right) <= max(relative, precision, absolute)

    @staticmethod
    def _precision_tolerance(literal: str, value: float) -> float:
        """Half a unit in the last significant place the reference actually wrote.

        Only decimal references loosen the tolerance. An integer reference
        keeps the relative tolerance, so ``5`` does not silently accept ``5.4``.
        """
        text = literal.lstrip("+-")
        mantissa = re.split(r"[eE]", text, maxsplit=1)[0]
        if "." not in mantissa:
            return 0.0
        digits = mantissa.replace(".", "").lstrip("0")
        if not digits:
            return 0.0
        if value == 0:
            decimals = len(mantissa.split(".", 1)[1])
            return 0.5 * 10 ** (-decimals)
        exponent = math.floor(math.log10(abs(value))) - (len(digits) - 1)
        return 0.5 * 10**exponent


__all__ = ["GradeOutcome", "Grader", "GraderConfig"]
