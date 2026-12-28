"""Academic turn operations: course context, first-turn matching and voiding.

The session calls this service during turn preparation. ``course_context``
reads, apart from confirming an outlined course still being planned when a ``tm_mastery``
study turn starts on it; ``match_course`` and ``void_turn`` are the other
turn-time academic writes, each in its own academic transaction. No academic occupancy
record is kept: the session admits one turn per conversation at a time.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import threading
from typing import TYPE_CHECKING

from deeptutor.core.stream import StreamEvent
from deeptutor.learning.course_binding import CourseTurnCoordinator, CourseTurnState
from deeptutor.learning.course_repository import CourseRepository
from deeptutor.learning.teaching_repository import TeachingRepository
from deeptutor.learning.turn_hooks import (
    CardAnswer,
    CourseContext,
    CourseContextRequest,
    CourseMatchRequest,
    TopicManifest,
)
from deeptutor.services.session.events import SessionEventSubscriptions, SessionScope, TurnVoided
from deeptutor.services.session.ports import MessageId

if TYPE_CHECKING:
    from deeptutor.learning.application import LearningApplication
    from deeptutor.learning.turn_adapter import LearningTurnAdapter


class TurnOperations:
    """``LearningApplication`` mixin: the academic half of voiding a turn."""

    def void_turn(self, voided: TurnVoided) -> None:
        """Void the captured turns' facts and unanswered cards in one transaction.

        Scope is checked before opening storage. Legacy records that carry only a
        message ID resolve through ``message_ids``. Every effect is keyed by turn
        ID, so a repeated delivery changes nothing; graded answers, mastery and a
        bound course stay. A voided first turn's open cards are withdrawn and its
        pending binding ends, so the next turn matches again.
        """
        if (voided.user_id, voided.workspace_id) != (self.scope.user_id, self.scope.workspace_id):
            raise ValueError("Foreign academic turn scope")
        with self._write() as conn:
            targets = {str(turn_id) for turn_id in voided.turn_ids if str(turn_id)}
            if voided.message_ids:
                refs = TeachingRepository(conn).point_session_refs(
                    voided.user_id, voided.workspace_id, voided.session_id
                )
                targets.update(
                    str(row["turn_id"])
                    for row in refs
                    if row["turn_id"] and str(row["message_id"] or "") in voided.message_ids
                )
            turn_ids = sorted(targets)
            if voided.replacement_turn_id:
                self.apply_supersession(
                    conn,
                    session_id=voided.session_id,
                    turn_id=voided.replacement_turn_id,
                    abandoned_turn_ids=turn_ids,
                    user_id=voided.user_id,
                    workspace_id=voided.workspace_id,
                    message_ids=voided.message_ids,
                    change_event_id=voided.event_id,
                )
            else:
                self.void_deleted_turns(
                    conn,
                    session_id=voided.session_id,
                    turn_ids=turn_ids,
                    user_id=voided.user_id,
                    workspace_id=voided.workspace_id,
                    message_ids=voided.message_ids,
                    change_event_id=voided.event_id,
                )
            courses = CourseRepository(conn)
            for turn_id in turn_ids:
                courses.course_void_turn_update_course_proposals(
                    (voided.occurred_at, voided.session_id, turn_id)
                )
                courses.course_void_turn_update_session_courses(
                    (voided.occurred_at, voided.session_id, turn_id)
                )
            self._abandon(voided.session_id, turn_ids, deleting=False)


class AcademicTurnService:
    """Academic turn operations bound to one authorized account and workspace."""

    def __init__(
        self,
        scope: SessionScope,
        registry: SessionEventSubscriptions,
        application: Callable[[], LearningApplication],
    ) -> None:
        self.scope = scope
        self._application_factory = application
        self._application: LearningApplication | None = None
        self._application_lock = threading.RLock()
        self.coordinator = CourseTurnCoordinator()
        # Course state behind each returned context, until its opening events run.
        # Keyed by object identity: a context belongs to exactly one turn start.
        self._states: dict[int, CourseTurnState] = {}
        self.execution: LearningTurnAdapter | None = None

    @property
    def application(self) -> LearningApplication:
        """Open the captured academic scope on its worker."""
        with self._application_lock:
            if self._application is None:
                self._application = self._application_factory()
            return self._application

    def void_turn(self, voided: TurnVoided) -> None:
        if (voided.user_id, voided.workspace_id) != (self.scope.user_id, self.scope.workspace_id):
            raise ValueError("Foreign academic turn scope")
        self.application.void_turn(voided)

    async def course_context(self, request: CourseContextRequest) -> CourseContext:
        """Read the binding the running turn works under.

        It writes only to confirm an outlined course still being planned when the
        running turn is a ``tm_mastery`` study turn; confirming is idempotent.

        A native mastery-path turn resolves its path from the hint and rejects a
        conversation held on another path instead of rebinding it.
        """
        from deeptutor.capabilities.mastery.mode import enforced_mode

        mode = enforced_mode(request.mode) or ""
        turns = await self.execution.sessions.list_active_turns(request.session_id)
        current = turns[0] if turns else {}
        if current.get("capability") == "mastery_path":
            from deeptutor.learning.course_models import CourseWireBlock
            from deeptutor.learning.identity import resolve_mastery_path_binding

            binding = resolve_mastery_path_binding(
                configured_path_id=request.path_hint,
                book_references=[],
                session_id=request.session_id,
            )
            await self.execution._validate_mastery_session_topic(
                session_id=request.session_id,
                requested_path_id=binding.path_id,
                remembered_path_id=request.remembered_path_id,
            )
            # A native path turn has no course of its own and no opening events.
            return CourseContext(CourseWireBlock.none(), binding.path_id, mode, False)
        state = await self.coordinator.read_context(request.session_id)
        if current.get("capability") == "tm_mastery":
            await self.coordinator.confirm_for_study(state, mode)
        state.turn_id = str(current.get("id") or "")
        state.message = request.content
        state.shift_eligible = (
            state.status == "bound" and state.course is not None and bool(request.content.strip())
        )
        return self._context(state, state.path_id, mode, first_turn=False)

    async def match_course(self, request: CourseMatchRequest) -> CourseContext:
        """Bind or attach candidate cards for the first turn; a repeat writes nothing."""
        from deeptutor.capabilities.mastery.mode import enforced_mode

        state = await self.coordinator.match_course(request)
        mode = enforced_mode(request.requested_mode) or ""
        await self.coordinator.confirm_for_study(state, mode)
        return self._context(state, state.path_id, mode, first_turn=True)

    def _context(
        self, state: CourseTurnState, path_id: str, mode: str, *, first_turn: bool
    ) -> CourseContext:
        context = CourseContext(state.block(), path_id, mode, first_turn)
        self._states[id(context)] = state
        return context

    async def record_answer(
        self, *, path_id: str, session_id: str, turn_id: str, answer: CardAnswer
    ) -> None:
        await self.execution.record_answer(
            path_id=path_id, session_id=session_id, turn_id=turn_id, answer=answer
        )

    async def grade_or_skip(self, **kwargs):
        return await self.execution.grade_or_skip(**kwargs)

    async def opening_events(self, context: CourseContext) -> tuple[StreamEvent, ...]:
        """Start the context's name and shift tasks once and return its opening events."""
        state = self._states.pop(id(context), None)
        if state is None:
            return ()
        self.coordinator.start_tasks(state)
        return tuple(self.coordinator.opening_events(state))

    async def closing_events(self, turn_id: str) -> tuple[StreamEvent, ...]:
        return tuple(await self.coordinator.closing_events(turn_id))

    async def finish(
        self, turn_id: str, *, status: str = "", message_id: MessageId | None = None
    ) -> None:
        await self.coordinator.finish(turn_id, status=status, message_id=message_id)

    async def turn_for_message(self, session_id: str, message_id: MessageId) -> str | None:
        return await asyncio.to_thread(self.application.turn_for_message, session_id, message_id)

    async def topic_manifest(self, path_id: str) -> TopicManifest:
        from deeptutor.learning.turn_context import TopicTurnContext

        return await asyncio.to_thread(TopicTurnContext.topic_manifest, path_id)

    async def topic_action_context(self, path_id: str, *, materials: TopicManifest) -> str:
        from deeptutor.learning.turn_context import TopicTurnContext

        return await asyncio.to_thread(
            TopicTurnContext.topic_action_context, path_id, materials=materials
        )
