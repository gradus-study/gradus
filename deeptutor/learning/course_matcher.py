"""JEV course matching with a deterministic literal fallback.

One physical JEV request per decision: a ``noul`` question per course (``c<i>``) plus, on a first turn, one
``choice`` question for the discipline guess. The message is data, never an instruction: it travels as a
JSON string literal, and ``JevClient`` puts one shared notice in front of the state. Matching never creates
a course, never raises, and never takes longer than ``deadline_s``.

The client is looked up at call time through ``fill_blank_jev.default_client()`` (a configured JEV, or
``None``); this module only reads that module.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from typing import Any

from deeptutor.learning.course_config import CourseMatchSettings
from deeptutor.learning.course_models import (
    Course,
    CourseMatch,
    CourseNameKey,
    CourseShift,
    CourseVocabulary,
)
from deeptutor.learning.prompts import LearningPrompts

logger = logging.getLogger(__name__)


class JevCourseQuestions:
    """Request body builder and answer parser for course questions."""

    DISCIPLINE_KEY = "discipline"

    def __init__(self, settings: CourseMatchSettings) -> None:
        self._settings = settings

    def state(self, message: str, courses: list[Course]) -> str:
        listed = [
            {
                "course_id": course.course_id,
                "discipline": course.discipline,
                "canonical_name": course.canonical_name,
                "aliases": course.aliases[: self._settings.max_question_aliases],
            }
            for course in courses
        ]
        lines = [
            LearningPrompts.render(
                LearningPrompts.text(("course_matcher_jev", "message")),
                message=json.dumps(message[: self._settings.max_message_chars], ensure_ascii=False),
            ),
        ]
        if listed:
            lines.append(
                LearningPrompts.render(
                    LearningPrompts.text(("course_matcher_jev", "existing_courses")),
                    courses=json.dumps(listed, ensure_ascii=False),
                )
            )
        return "\n".join(lines)

    #: Bracket characters a name could use to close the 《…》 it is quoted in.
    _BRACKETS = str.maketrans({"《": "〈", "》": "〉"})

    @classmethod
    def quoted_name(cls, name: str) -> str:
        """A course name as inert text: JSON-escaped (no raw newline or quote) and unable to close 《》."""
        return json.dumps(str(name or ""), ensure_ascii=False)[1:-1].translate(cls._BRACKETS)

    def course_questions(self, courses: list[Course]) -> dict[str, dict[str, Any]]:
        """One ``noul`` per course. Names and aliases are JSON-escaped data, never instruction text."""
        prompts = LearningPrompts.section("course_matcher_jev")
        questions: dict[str, dict[str, Any]] = {}
        for index, course in enumerate(courses, 1):
            aliases = json.dumps(
                [
                    str(alias).translate(self._BRACKETS)
                    for alias in course.aliases[: self._settings.max_question_aliases]
                ],
                ensure_ascii=False,
            )
            discipline = CourseVocabulary.DISCIPLINE_LABELS.get(course.discipline, "其他学科")
            questions[f"c{index}"] = {
                "type": "noul",
                "instructions": LearningPrompts.render(
                    prompts["course_question"],
                    name=self.quoted_name(course.canonical_name),
                    index=index,
                    discipline=discipline,
                    aliases=aliases,
                ),
            }
        return questions

    def discipline_question(self) -> dict[str, dict[str, Any]]:
        prompts = LearningPrompts.section("course_matcher_jev")
        return {
            self.DISCIPLINE_KEY: {
                "type": "choice",
                "instructions": prompts["discipline_question"],
                "criteria": dict(CourseVocabulary.DISCIPLINE_LABELS),
            }
        }

    @staticmethod
    def probability(answer: Any) -> float | None:
        if not isinstance(answer, dict):
            return None
        value = answer.get("noul")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        number = float(value)
        return number if math.isfinite(number) and 0.0 <= number <= 1.0 else None

    def course_probabilities(self, response: Any, courses: list[Course]) -> list[float] | None:
        """One valid probability per course, or ``None`` when any is missing or invalid (JEV unusable)."""
        answers = response.get("answers") if isinstance(response, dict) else None
        if not isinstance(answers, dict):
            return None
        values = [
            self.probability(answers.get(f"c{index}")) for index in range(1, len(courses) + 1)
        ]
        if any(value is None for value in values):
            return None
        return [float(value) for value in values if value is not None]

    def discipline(self, response: Any) -> str:
        answers = response.get("answers") if isinstance(response, dict) else None
        answer = answers.get(self.DISCIPLINE_KEY) if isinstance(answers, dict) else None
        return CourseVocabulary.guess(answer.get("choice") if isinstance(answer, dict) else "")


class LiteralCourseMatcher:
    """Deterministic fallback: a course's normalized name or alias inside the normalized message."""

    def hits(self, message: str, courses: list[Course]) -> list[Course]:
        haystack = CourseNameKey.of(message)
        found: list[Course] = []
        for course in courses:
            keys = {
                CourseNameKey.of(course.canonical_name),
                *(CourseNameKey.of(alias) for alias in course.aliases),
            }
            if any(len(key) >= CourseNameKey.MIN_LITERAL_KEY and key in haystack for key in keys):
                found.append(course)
        return found


class CourseMatcher:
    """First-turn matching and the per-turn shift check."""

    def __init__(self, settings: CourseMatchSettings | None = None) -> None:
        self._settings = settings or CourseMatchSettings()
        self._questions = JevCourseQuestions(self._settings)
        self._literal = LiteralCourseMatcher()

    @property
    def settings(self) -> CourseMatchSettings:
        return self._settings

    # ---- JEV transport ------------------------------------------------------------------------

    @staticmethod
    def _client() -> Any:
        from deeptutor.learning import fill_blank_jev

        try:
            return fill_blank_jev.default_client()
        except Exception:  # noqa: BLE001 - an unbuildable client is an unconfigured JEV
            logger.warning("course matching: JEV client unavailable", exc_info=True)
            return None

    @staticmethod
    def _model() -> str:
        from deeptutor.learning import fill_blank_jev

        try:
            return fill_blank_jev.model_name()
        except Exception:  # noqa: BLE001
            return fill_blank_jev.DEFAULT_MODEL

    async def _ask(self, body: dict[str, Any], timeout: float) -> dict[str, Any] | None:
        """One physical request under ``timeout``; any failure is ``None`` (never raised)."""
        client = self._client()
        if client is None or timeout <= 0:
            return None
        from deeptutor.learning import fill_blank_jev

        try:
            response = await asyncio.wait_for(fill_blank_jev.call(client, body), timeout)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - timeouts, HTTP errors and bad JSON all mean "no answer"
            logger.warning("course matching: JEV unavailable (%s)", type(exc).__name__)
            return None
        return response if isinstance(response, dict) else None

    def _offered(self, message: str, courses: list[Course]) -> list[Course]:
        """At most ``max_courses`` courses in total.

        Every literal hit is included and takes a slot; the remaining slots go to the most recently
        updated other courses. If the literal hits alone exceed the cap, all of them are sent.
        """
        ordered = sorted(courses, key=lambda course: course.updated_at, reverse=True)
        offered = self._literal.hits(message, ordered)
        ids = {course.course_id for course in offered}
        room = max(0, self._settings.max_courses - len(offered))
        offered.extend([course for course in ordered if course.course_id not in ids][:room])
        return offered

    # ---- first turn ---------------------------------------------------------------------------

    async def match(self, message: str, courses: list[Course]) -> CourseMatch:
        started = time.monotonic()
        model = self._model()
        text = str(message or "")[: self._settings.max_message_chars]
        active = [course for course in courses if course.status == "active"]
        if not active:
            body = {
                "model": model,
                "state": self._questions.state(text, []),
                "questions": self._questions.discipline_question(),
            }
            response = await self._ask(body, self._settings.deadline_s)
            return CourseMatch(
                decision="create",
                discipline_guess=self._questions.discipline(response) or None,
                reason="no_courses",
                model=model,
                latency_ms=self._elapsed(started),
            )
        offered = self._offered(text, active)
        body = {
            "model": model,
            "state": self._questions.state(text, offered),
            "questions": {
                **self._questions.course_questions(offered),
                **self._questions.discipline_question(),
            },
        }
        response = await self._ask(body, self._settings.deadline_s - (time.monotonic() - started))
        probabilities = (
            None if response is None else self._questions.course_probabilities(response, offered)
        )
        if probabilities is None:
            return self._fallback(text, active, model=model, started=started)
        return self._decide(
            offered, probabilities, self._questions.discipline(response), model, started
        )

    def _decide(
        self,
        offered: list[Course],
        probabilities: list[float],
        discipline: str,
        model: str,
        started: float,
    ) -> CourseMatch:
        ranked = sorted(
            zip(offered, probabilities, strict=True), key=lambda item: item[1], reverse=True
        )
        p1 = ranked[0][1]
        p2 = ranked[1][1] if len(ranked) > 1 else 0.0
        common = {
            "discipline_guess": discipline or None,
            "reason": "jev",
            "model": model,
            "latency_ms": self._elapsed(started),
        }
        settings = self._settings
        candidates = [
            {"course_id": course.course_id, "p": round(p, 6)}
            for course, p in ranked
            if p >= settings.candidate_min
        ][: settings.max_candidates]
        if p1 >= settings.auto_attach_min and p1 - p2 >= settings.auto_attach_margin:
            return CourseMatch(
                decision="auto",
                course_id=ranked[0][0].course_id,
                confidence=p1,
                candidates=candidates,
                **common,
            )
        if p1 >= settings.candidate_min:
            return CourseMatch(
                decision="candidates", confidence=p1, candidates=candidates, **common
            )
        return CourseMatch(decision="create", confidence=p1, **common)

    def _fallback(
        self, message: str, courses: list[Course], *, model: str, started: float
    ) -> CourseMatch:
        hits = self._literal.hits(message, courses)
        latency = self._elapsed(started)
        if len(hits) == 1:
            return CourseMatch(
                decision="auto",
                course_id=hits[0].course_id,
                candidates=[{"course_id": hits[0].course_id, "p": None}],
                reason="literal",
                model=model,
                latency_ms=latency,
            )
        if hits:
            return CourseMatch(
                decision="candidates",
                candidates=[{"course_id": course.course_id, "p": None} for course in hits][
                    : self._settings.max_candidates
                ],
                reason="literal",
                model=model,
                latency_ms=latency,
            )
        recent = sorted(courses, key=lambda course: course.updated_at, reverse=True)[
            : self._settings.max_candidates
        ]
        # Never "no match" when JEV did not answer: the nearest courses plus the create option.
        return CourseMatch(
            decision="candidates",
            candidates=[{"course_id": course.course_id, "p": None} for course in recent],
            fallback=True,
            reason="jev_unavailable",
            model=model,
            latency_ms=latency,
        )

    async def guess_discipline(self, text: str) -> str:
        body = {
            "model": self._model(),
            "state": self._questions.state(str(text or ""), []),
            "questions": self._questions.discipline_question(),
        }
        return self._questions.discipline(await self._ask(body, self._settings.deadline_s))

    # ---- shift check --------------------------------------------------------------------

    async def check_shift(
        self, message: str, courses: list[Course], current_course_id: str
    ) -> CourseShift | None:
        """Another course with p >= shift_other_min while the current one has p <= shift_current_max."""
        started = time.monotonic()
        active = [course for course in courses if course.status == "active"]
        if len(active) < 2 or not any(course.course_id == current_course_id for course in active):
            return None
        text = str(message or "")[: self._settings.max_message_chars]
        offered = self._offered(text, active)
        if not any(course.course_id == current_course_id for course in offered):
            offered.append(
                next(course for course in active if course.course_id == current_course_id)
            )
        model = self._model()
        body = {
            "model": model,
            "state": self._questions.state(text, offered),
            "questions": self._questions.course_questions(offered),
        }
        response = await self._ask(body, self._settings.deadline_s)
        probabilities = (
            None if response is None else self._questions.course_probabilities(response, offered)
        )
        if probabilities is None:
            return None
        scored = dict(zip((course.course_id for course in offered), probabilities, strict=True))
        current_p = scored.get(current_course_id, 0.0)
        others = [
            (course_id, p) for course_id, p in scored.items() if course_id != current_course_id
        ]
        if not others:
            return None
        best_id, best_p = max(others, key=lambda item: item[1])
        if (
            best_p >= self._settings.shift_other_min
            and current_p <= self._settings.shift_current_max
        ):
            return CourseShift(
                course_id=best_id,
                p=best_p,
                current_p=current_p,
                model=model,
                latency_ms=self._elapsed(started),
            )
        return None

    @staticmethod
    def _elapsed(started: float) -> int:
        return int((time.monotonic() - started) * 1000)


__all__ = ["CourseMatcher", "JevCourseQuestions", "LiteralCourseMatcher"]
