# Modified by the Gradus project, 2026.
"""Academic card execution and leases, using injected session/runtime ports."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import logging
from typing import TYPE_CHECKING, Any

from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.core.trace import build_trace_metadata

if TYPE_CHECKING:
    from deeptutor.learning.turn_hooks import CardTurnOutcome


logger = logging.getLogger(__name__)


async def _book_exercise_outcome(
    *,
    path_id: str,
    question_id: str,
    text: str,
    answers: dict[str, str] | None,
    turn_id: str = "",
    sessions=None,
) -> dict[str, Any] | None:
    """Route a book-exercise card through the book-exercise grader.

    A card for any other provenance keeps today's semantic path: returning
    ``None`` here is the switch that leaves it untouched. The JEV client is
    injected from this service layer, so ``deeptutor.learning.grader`` never
    opens a connection of its own.
    """
    if answers is not None:
        # Group cards stay on the existing group path: MasteryGradeTool
        # grades each leaf there. Returning ``None`` here is the explicit
        # fallback switch; the book-exercise grader owns single leaves only.
        return None
    from deeptutor.learning.service import LearningService

    service = LearningService()

    def _load():
        return service.store.get_interaction(path_id, question_id), service.store.load(path_id)

    try:
        interaction, progress = await asyncio.to_thread(_load)
    except Exception:
        logger.warning(
            "Failed to read book-exercise question %s on path %s",
            question_id,
            path_id,
            exc_info=True,
        )
        return None
    if interaction is None or progress is None or interaction.question.questions:
        return None
    from deeptutor.learning.models import InteractionStatus

    if interaction.status == InteractionStatus.GRADED:
        # A replay is the tool's job: the outcome is already stored and
        # re-asking JEV would be both wasteful and non-idempotent.
        return None
    question = interaction.question
    from deeptutor.learning.grader import Grader

    if not Grader.is_routed_book_exercise(question):
        return None
    from deeptutor.learning.semantic_assessment import assessment_objective_fingerprint, fingerprint

    # Sample the fence before any AI call. A repair arriving while JEV is
    # thinking must invalidate this verdict, and re-reading the state
    # after grading would only fingerprint the repaired contract.
    assessment_state = fingerprint(interaction.model_dump())
    try:
        objective_state = assessment_objective_fingerprint(progress, question.knowledge_point_id)
    except Exception:
        # The outline can be edited while a card is on screen. A missing
        # objective is not a reason to abort the turn; defer grading and
        # let the normal mastery tools report the stale card.
        logger.debug(
            "Book-exercise objective unavailable on path %s; deferring grading",
            path_id,
        )
        return None
    # Grade the answer the fence holds. A duplicate or stale card event
    # carries text that was never committed; grading it would let the
    # verdict disagree with the answer MasteryGradeTool replays.
    student_answer = service.select_answer_to_grade(interaction, text).strip()
    if question.question_type == "choice":
        # Typed option bodies reach the card as prose. Resolve them to the
        # stored label before the exact route compares anything. When the
        # stored map only has labels, reuse the mastery tool's turn-event
        # recovery rather than comparing a body with a letter.
        from deeptutor.learning.pending import (
            has_option_bodies,
            resolve_answer,
            resolve_choice_submission,
        )

        options = question.choice_map
        expected_answer = question.expected_answer
        if not has_option_bodies(options) and turn_id:
            from deeptutor.capabilities.mastery.choices import resolve_pending_choice

            options, expected_answer = await resolve_pending_choice(
                question, turn_id, sessions
            )
        elif options:
            # Legacy cards can store the option body as the expected
            # answer even when the options are structured. The exact
            # route compares labels, so normalise the key the same way
            # the mastery tool does or ``B`` is compared with "second
            # body" and a right answer is recorded wrong.
            expected_answer = resolve_answer(expected_answer, options) or expected_answer
        resolved = resolve_choice_submission(student_answer, options)
        if resolved:
            student_answer = resolved
        elif options:
            # The mastery_grade contract is that an answer which cannot
            # be mapped onto exactly one option is unreadable, never
            # wrong. Defer to that contract rather than recording a
            # counted incorrect against the learner's mastery. This also
            # covers label-only legacy cards: a body typed by the learner
            # cannot be compared with a label when the bodies were never
            # persisted.
            return None
        if expected_answer != question.expected_answer:
            question = question.model_copy(update={"expected_answer": expected_answer})
    try:
        from deeptutor.learning import fill_blank_jev as jev

        outcome = await Grader(jev_client=jev.default_client()).grade(question, student_answer)
    except Exception:
        logger.warning(
            "Failed to grade book-exercise question %s on path %s",
            question_id,
            path_id,
            exc_info=True,
        )
        return None
    result = outcome.to_dict()
    result["_assessment_state"] = assessment_state
    result["_assessment_objective"] = objective_state
    return result


class LearningTurnAdapter:
    def __init__(self, sessions=None, runtime=None, grade_tool=None, skip_tool=None):
        self.sessions = sessions
        self.runtime = runtime
        if grade_tool is None or skip_tool is None:
            from deeptutor.learning.service import card_execution_tools

            default_grade, default_skip = card_execution_tools()
            grade_tool = grade_tool or default_grade
            skip_tool = skip_tool or default_skip
        self.grade_tool = grade_tool
        self.skip_tool = skip_tool

    async def _book_exercise_outcome(self, **kwargs):
        return await _book_exercise_outcome(sessions=self.sessions, **kwargs)

    async def _grade_or_skip(
        self,
        execution: Any,
        *,
        path_id: str,
        answer: dict[str, Any],
        skip: dict[str, Any],
    ) -> CardTurnOutcome:
        """Keep structured seeds with their ordered trace."""
        from deeptutor.learning.turn_hooks import CardTurnOutcome

        events: list[StreamEvent] = []

        async def collect(_execution: Any, event: StreamEvent) -> None:
            events.append(event)

        grade = await self._grade_submitted_card_answer(
            execution,
            path_id=path_id,
            answer=answer,
            publish=collect,
        )
        skipped = await self._skip_card_question(
            execution,
            path_id=path_id,
            skip=skip,
            publish=collect,
        )
        return CardTurnOutcome(tuple(events), grade, skipped)

    async def grade_or_skip(
        self, *, path_id, session_id, turn_id, answer, skip, course_block,
        superseded_turn_id="", abandoned_refs=None,
    ):
        from dataclasses import asdict
        from types import SimpleNamespace

        outcome = await self._grade_or_skip(
            SimpleNamespace(session_id=session_id, turn_id=turn_id),
            path_id=path_id,
            answer=asdict(answer) if answer else {},
            skip=asdict(skip) if skip else {},
        )
        if course_block and (outcome.grade or outcome.skip):
            from deeptutor.learning.learning_data import DtLearningEvents

            events = DtLearningEvents(
                session_id=session_id, turn_id=turn_id, course_block=course_block,
                superseded_turn_id=superseded_turn_id,
                abandoned={
                    "turn_ids": list(abandoned_refs.turn_ids),
                    "message_ids": list(abandoned_refs.message_ids),
                } if abandoned_refs else None,
            )
            if outcome.grade:
                await events.attempt_graded(
                    path_id=path_id, grade=outcome.grade, interaction_id=answer.question_id
                )
            if outcome.skip:
                await events.card_skipped(question_id=outcome.skip.get("question_id") or "")
        return outcome

    async def record_answer(self, *, path_id, session_id, turn_id, answer):
        await self._commit_mastery_card_answer(
            path_id=path_id, session_id=session_id, turn_id=turn_id,
            question_id=answer.question_id, answer=answer.text, answers=answer.answers,
        )





    async def _commit_mastery_card_answer(
        self,
        *,
        path_id: str,
        session_id: str,
        turn_id: str,
        question_id: str,
        answer: str,
        answers: dict[str, str] | None = None,
    ) -> None:
        """Record an answer submitted from a card that outlived its turn.

        Posing a question ends the turn, so the answer comes back as the next
        turn's message rather than through a parked turn's reply queue.
        Committing it here — before the tutor's first token — is what lets
        ``mastery_status`` report the interaction as ``answered`` carrying the
        learner's own words, so the model grades what they actually picked
        instead of having to pair a bare "C" with a question from scrollback.

        Best-effort by design: the answer is also in the message the learner
        sent and the tutor can still grade it from there, so a stale card or a
        storage hiccup must not sink the turn.
        """
        from deeptutor.learning.service import LearningService

        def _commit() -> None:
            LearningService().record_question_answer(
                path_id,
                answer,
                interaction_id=question_id,
                session_id=session_id,
                turn_id=turn_id,
                **({"answers": answers} if answers is not None else {}),
            )

        try:
            await asyncio.to_thread(_commit)
        except Exception:
            logger.warning(
                "Failed to commit mastery card answer for path %s question %s",
                path_id,
                question_id,
                exc_info=True,
            )

    async def _grade_submitted_card_answer(
        self,
        execution: Any,
        *,
        path_id: str,
        answer: dict[str, Any],
        publish: Callable[[Any, StreamEvent], Awaitable[Any]],
    ) -> dict[str, Any] | None:
        """Rule on a card answer now, before the tutor writes a word.

        Everything the card needs to show a verdict is already server-side:
        the expected label and the explanation were registered when the
        question was posed. Waiting for the tutor to call ``mastery_grade``
        left the learner looking at their own pick for as long as a full LLM
        round took — half a minute, for a ruling that takes milliseconds and
        was never the model's to make.

        The verdict is published as the ``mastery_grade`` tool result the card
        already reads, so it renders with no client change and persists with
        the turn (a reload still shows it). The tutor's own grade call later in
        the turn replays the same committed attempt rather than scoring twice.

        Best-effort: an answer that cannot be graded — a stale card, an
        unreadable pick — leaves the interaction as it was for the tutor to
        sort out, and never sinks the turn.
        """
        question_id = str((answer or {}).get("question_id") or "").strip()
        text = str((answer or {}).get("text") or "")
        answers = (answer or {}).get("answers")
        if not path_id or not question_id or (not text and answers is None):
            return None
        grade_outcome = await self._book_exercise_outcome(
            path_id=path_id,
            question_id=question_id,
            text=text,
            answers=answers,
            turn_id=execution.turn_id,
        )
        # Grading is one deterministic engine operation and this tool is its
        # only entry point; calling it here keeps that logic in one place
        # rather than growing a second copy on the runtime side.
        try:
            result = await self.grade_tool(
                _mastery_path_id=path_id,
                _session_id=execution.session_id,
                _turn_id=execution.turn_id,
                question_id=question_id,
                **({"answers": answers} if answers is not None else {"answer": text}),
                **({"_grade_outcome": grade_outcome} if grade_outcome is not None else {}),
            )
        except Exception:
            logger.warning(
                "Failed to grade mastery card answer for path %s question %s",
                path_id,
                question_id,
                exc_info=True,
            )
            await self._publish_mastery_group_rejection(execution, question_id, publish=publish)
            return None
        payload = (result.metadata or {}).get("mastery_grade")
        if not result.success or not isinstance(payload, dict):
            await self._publish_mastery_group_rejection(execution, question_id, publish=publish)
            return None
        # One complete trace group, the same shape the dispatcher emits for a
        # tool the model called: a lone result with no terminal status renders
        # as a row that never stops running.
        call_id = f"mastery-grade-{execution.turn_id}-{question_id}"
        trace_meta = build_trace_metadata(
            call_id=call_id,
            phase="grading",
            label="Mastery Grade",
            call_kind="tool_call",
            trace_id=call_id,
            tool="mastery_grade",
        )
        await publish(
            execution,
            StreamEvent(
                type=StreamEventType.TOOL_RESULT,
                source="mastery",
                stage="grading",
                content=result.content,
                metadata={
                    **trace_meta,
                    "trace_kind": "tool_result",
                    "tool_metadata": {"mastery_grade": payload},
                },
            ),
        )
        await publish(
            execution,
            StreamEvent(
                type=StreamEventType.PROGRESS,
                source="mastery",
                stage="grading",
                content="",
                metadata={
                    **trace_meta,
                    "trace_kind": "call_status",
                    "call_state": "complete",
                },
            ),
        )
        return payload

    async def _publish_mastery_group_rejection(
        self,
        execution: Any,
        question_id: str,
        *,
        publish: Callable[[Any, StreamEvent], Awaitable[Any]],
    ) -> None:
        """Reopen an optimistically submitted card without fabricating a verdict."""
        call_id = f"mastery-grade-{execution.turn_id}-{question_id}"
        trace = build_trace_metadata(
            call_id=call_id,
            phase="grading",
            label="Mastery Grade",
            call_kind="tool_call",
            trace_id=call_id,
            tool="mastery_grade",
        )
        message = "These answers could not be submitted. Please review or retry."
        await publish(
            execution,
            StreamEvent(
                type=StreamEventType.TOOL_RESULT,
                source="mastery",
                stage="grading",
                content=message,
                metadata={
                    **trace,
                    "trace_kind": "tool_result",
                    "tool_metadata": {
                        "mastery_answer_rejected": {"question_id": question_id, "message": message}
                    },
                },
            ),
        )
        await publish(
            execution,
            StreamEvent(
                type=StreamEventType.PROGRESS,
                source="mastery",
                stage="grading",
                content="",
                metadata={**trace, "trace_kind": "call_status", "call_state": "error"},
            ),
        )

    async def _skip_card_question(
        self,
        execution: Any,
        *,
        path_id: str,
        skip: dict[str, Any],
        publish: Callable[[Any, StreamEvent], Awaitable[Any]],
    ) -> dict[str, Any] | None:
        """Drop the question the learner declined, before the tutor starts.

        A posed question ends its turn and stays open on the path, so a learner
        who does not want to answer it had no way past it: the engine holds one
        open question, and the tutor's next ``mastery_quiz`` simply re-presents
        the same card. Abandoning it here — the same place a card answer is
        graded — means the tutor's first ``mastery_status`` already sees a path
        with nothing pending, and can move on without being told to.

        Scoped to the question the card named: by the time this runs, an open
        question that is *not* the one on the learner's card is one they never
        declined.

        Best-effort, like grading: a stale card must not sink the turn.
        """
        question_id = str((skip or {}).get("question_id") or "").strip()
        if not path_id or not question_id:
            return None
        from deeptutor.learning.service import LearningService

        try:
            service = await asyncio.to_thread(LearningService)
            active = await asyncio.to_thread(service.store.get_active_interaction, path_id)
            if active is None or active.interaction_id != question_id:
                # Already answered, already skipped, or superseded. Nothing to
                # drop, and nothing the card can be told that it does not
                # already show.
                return None
            result = await self.skip_tool(
                _mastery_path_id=path_id,
                _session_id=execution.session_id,
                _turn_id=execution.turn_id,
            )
        except Exception:
            logger.warning(
                "Failed to skip mastery card question for path %s question %s",
                path_id,
                question_id,
                exc_info=True,
            )
            return None
        payload = (result.metadata or {}).get("mastery_skip_question")
        if not result.success or not isinstance(payload, dict):
            return None
        # The tool reports the interaction it dropped; the card matches on the
        # id it was posed with, which is the same value. Stated explicitly so
        # the card can find its own verdict without trusting that.
        payload = {**payload, "question_id": question_id}
        call_id = f"mastery-skip-{execution.turn_id}-{question_id}"
        trace_meta = build_trace_metadata(
            call_id=call_id,
            phase="grading",
            label="Mastery Skip",
            call_kind="tool_call",
            trace_id=call_id,
            tool="mastery_skip_question",
        )
        await publish(
            execution,
            StreamEvent(
                type=StreamEventType.TOOL_RESULT,
                source="mastery",
                stage="grading",
                content=result.content,
                metadata={
                    **trace_meta,
                    "trace_kind": "tool_result",
                    "tool_metadata": {"mastery_skip_question": payload},
                },
            ),
        )
        await publish(
            execution,
            StreamEvent(
                type=StreamEventType.PROGRESS,
                source="mastery",
                stage="grading",
                content="",
                metadata={
                    **trace_meta,
                    "trace_kind": "call_status",
                    "call_state": "complete",
                },
            ),
        )
        return payload

    @staticmethod
    async def _validate_mastery_session_topic(
        *,
        session_id: str,
        requested_path_id: str,
        remembered_path_id: str,
    ) -> None:
        """Reject a topic URL paired with a conversation held on another path.

        A conversation is on exactly one path, so this is a comparison against
        one value: the membership the store holds, or — for a conversation
        that predates memberships — the path remembered on the session. A
        conversation with neither is new and may start anywhere.

        An in-chat ``mastery_switch`` moves the membership itself, so a
        legitimate move is never seen here as a mismatch.
        """

        from deeptutor.learning.storage import LearningStore

        learning_store = LearningStore()
        current = await asyncio.to_thread(
            learning_store.path_id_for_session,
            session_id,
        )
        expected = current or str(remembered_path_id or "").strip()
        if expected and requested_path_id != expected:
            raise RuntimeError(
                "mastery_session_topic_mismatch: "
                f"session {session_id!r} is on path {expected!r}, not {requested_path_id!r}"
            )
