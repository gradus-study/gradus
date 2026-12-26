"""Course binding of teaching conversations: turn-side resolution and the REST operations.

Turn side: :class:`CourseTurnCoordinator` decides, before a ``tm_mastery`` turn is created,
which course (if any) the turn runs under, writes the binding, the turn record and the proposal once the
turn id exists, hands the runtime the events to publish before content, runs the shift check
alongside the turn and closes the record when the turn ends.

REST side: :class:`CourseBindingService` creates courses and resolves, corrects,
switches and declines bindings, moving the conversation's path membership with the binding.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
import logging
import time
from typing import TYPE_CHECKING, Any, ClassVar

from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.learning.course_config import CourseMatchSettings
from deeptutor.learning.course_matcher import CourseMatcher
from deeptutor.learning.course_models import (
    Course,
    CourseBinding,
    CourseMatch,
    CourseNotFoundError,
    CourseProposal,
    CourseVocabulary,
    CourseWireBlock,
    InvalidCourseInputError,
    ModeNotApplicableError,
    PathNotFoundError,
    PreferenceClearError,
    ProposalNotFoundError,
    SessionNotFoundError,
    SuggestionUnavailableError,
    TurnRunningError,
)
from deeptutor.learning.course_store import (
    BindingChange,
    BindingDraft,
    BindingRemoval,
    CourseStore,
)
from deeptutor.learning.prompts import LearningPrompts, PromptValue

if TYPE_CHECKING:
    from deeptutor.learning.turn_hooks import CourseMatchRequest

logger = logging.getLogger(__name__)


class CourseNamePrompt:
    """The course-level naming prompt: name the course, not the lesson topic.

    The learner's words (or a legacy path's title and outline) travel as JSON-quoted data under a
    data-not-instructions note. Installed for one call through ``topic_naming.naming_prompt``.
    """

    #: Compatibility view of the unformatted template; the text is loaded
    #: from the module YAML pack on access, never while this module imports.
    SYSTEM = PromptValue(("course_binding", "system"))
    _WRAPPERS = "\"'「」『』“”‘’《》〈〉【】[]()（）"
    _TRAILING = "。．.!！?？:：;；,，、"

    def __init__(self, *, limit: int = 40, source: str = "message") -> None:
        self.limit = limit
        self.source = source

    def system_prompt(self) -> str:
        return LearningPrompts.render(self.SYSTEM, limit=self.limit)

    def render(self, goal: str, source_labels: list[str]) -> str:
        prompts = LearningPrompts.section("course_binding")
        if self.source == "outline":
            lines = [
                prompts["outline_intro"],
                LearningPrompts.render(
                    prompts["outline_goal"],
                    goal=json.dumps(str(goal), ensure_ascii=False),
                ),
            ]
            labels = [str(label) for label in source_labels if str(label or "").strip()]
            if labels:
                lines.append(
                    LearningPrompts.render(
                        prompts["outline_modules"],
                        labels=json.dumps(labels[:12], ensure_ascii=False),
                    )
                )
            return "\n".join(lines)
        return LearningPrompts.render(
            prompts["message_goal"],
            goal=json.dumps(str(goal), ensure_ascii=False),
        )

    def clean(self, raw: str) -> str:
        """One line, without wrapping quotes/brackets or trailing punctuation, at most ``limit``."""
        text = str(raw or "").strip()
        if not text or "\n" in text:
            return ""
        text = text.strip(self._WRAPPERS).strip().rstrip(self._TRAILING).strip()
        return " ".join(text.split())[: self.limit]


class CourseNameSuggester:
    """The task model suggests a canonical course name; the learner decides.

    Same task-model scope, timeout and failure behaviour (``""``) as ``topic_naming``, which it calls
    with :class:`CourseNamePrompt` installed; failures are logged at warning there.
    """

    def __init__(self, settings: CourseMatchSettings | None = None) -> None:
        self._settings = settings or CourseMatchSettings()

    async def suggest(
        self,
        goal: str,
        *,
        source_labels: list[str] | None = None,
        language: str = "",
        source: str = "message",
    ) -> str:
        """A course name of at most ``max_suggested_name_chars``, or ``""`` (empty name field).

        ``source`` is ``message`` (the learner's first message) or ``outline`` (a legacy path's title
        and outline, for upgrades).
        """
        if not str(goal or "").strip():
            return ""
        from deeptutor.learning import topic_naming

        prompt = CourseNamePrompt(limit=self._settings.max_suggested_name_chars, source=source)
        token = topic_naming.naming_prompt.set(prompt)
        try:
            raw = await topic_naming.suggest_topic_name(
                str(goal)[: self._settings.max_message_chars],
                source_labels=list(source_labels or []),
                language=language,
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a failed suggestion leaves the name field empty
            logger.warning("course name suggestion unavailable", exc_info=True)
            return ""
        finally:
            topic_naming.naming_prompt.reset(token)
        return prompt.clean(str(raw or ""))


@dataclass(slots=True)
class CourseTurnState:
    """What one ``tm_mastery`` turn runs under, from its course context to its end."""

    session_id: str
    message: str = ""
    language: str = ""
    status: str = "none"
    course: Course | None = None
    binding: CourseBinding | None = None
    draft: BindingDraft | None = None
    proposal: CourseProposal | None = None
    jev: dict[str, Any] = field(default_factory=dict)
    shift_eligible: bool = False
    name_goal: str = ""
    name_source: str = "message"
    name_labels: list[str] = field(default_factory=list)
    turn_id: str = ""
    started_at: float = field(default_factory=time.monotonic)
    shift_task: asyncio.Task | None = None
    name_task: asyncio.Task | None = None
    suggestion: dict[str, str] = field(default_factory=dict)
    tasks_started: bool = False

    @property
    def path_id(self) -> str:
        return self.course.path_id if self.status == "bound" and self.course is not None else ""

    def block(self) -> dict[str, Any]:
        return CourseWireBlock.build(self.status, binding=self.binding, course=self.course)


class CourseTurnCoordinator:
    """Turn-side course binding. Process-local plans are keyed by turn id."""

    _plans: ClassVar[dict[str, CourseTurnState]] = {}
    _background: ClassVar[set[asyncio.Task]] = set()

    PROPOSAL_SOURCE = "tm_course"
    PROPOSAL_STAGE = "course_binding"

    def __init__(self, settings: CourseMatchSettings | None = None) -> None:
        self._settings = settings or CourseMatchSettings()
        self._matcher = CourseMatcher(self._settings)
        self._namer = CourseNameSuggester(self._settings)

    async def _store(self) -> CourseStore:
        return await asyncio.to_thread(CourseStore, None, self._settings)

    # ---- course context and first-turn matching ------------------------------------------------

    async def read_context(self, session_id: str) -> CourseTurnState:
        """The session's open binding and course; reads only."""
        store = await self._store()
        plan = CourseTurnState(session_id=session_id)
        binding = await asyncio.to_thread(store.open_binding, session_id)
        if binding is not None:
            plan.binding = binding
            plan.status = (
                binding.state if binding.state in {"bound", "pending", "declined"} else "none"
            )
            if binding.state == "bound":
                plan.course = await asyncio.to_thread(store.get_course, binding.course_id)
                if plan.course is None:
                    plan.status = "pending"
        return plan

    async def confirm_for_study(self, plan: CourseTurnState, mode: str) -> None:
        """Confirm an outlined course when a non-outline mastery turn starts."""
        if (
            mode == "outline"
            or plan.course is None
            or plan.course.path_status not in {"draft", "designing"}
        ):
            return
        try:
            store = await self._store()
            progress = await asyncio.to_thread(store.learning_store.load, plan.course.path_id)
            if progress is None or not any(
                getattr(module, "knowledge_points", None) for module in progress.modules
            ):
                return
            plan.course = await asyncio.to_thread(store.confirm_path, plan.course.course_id)
        except Exception:  # noqa: BLE001 - confirmation must not fail the learning turn
            logger.warning(
                "course %s could not be confirmed when study started",
                plan.course.course_id,
                exc_info=True,
            )

    async def match_course(self, request: CourseMatchRequest) -> CourseTurnState:
        """First learning-mode turn: bind, or attach candidate cards to this turn.

        The binding, proposal and the turn's record commit together. A repeat for
        the same turn returns the stored result and an already bound (or declined)
        session is returned as it is; neither writes nor calls JEV. An empty
        ``content`` (a card answer or skip) matches nothing.
        """
        store = await self._store()
        existing = await asyncio.to_thread(
            store.existing_turn_commit, session_id=request.session_id, turn_id=request.turn_id
        )
        plan = await self.read_context(request.session_id)
        plan.turn_id = request.turn_id
        plan.message, plan.language = request.content, request.language
        if existing is not None:
            plan.proposal = existing.proposal
            return plan
        if plan.binding is not None:
            plan.shift_eligible = plan.status == "bound" and bool(plan.message.strip())
            return plan
        hint = str(request.path_hint or "").strip()
        if not (hint and await self._prepare_path_entry(store, plan, hint)):
            if plan.message.strip():
                courses = await asyncio.to_thread(store.active_courses)
                match = await self._matcher.match(plan.message, courses)
                self._apply_match(plan, match, courses)
        committed = await asyncio.to_thread(
            store.commit_turn,
            session_id=request.session_id,
            turn_id=request.turn_id,
            mode=request.requested_mode,
            draft=plan.draft,
            proposal=plan.proposal,
            jev=plan.jev,
        )
        # The committed binding is the truth (a REST resolve may have landed meanwhile).
        binding = committed.binding
        plan.binding = binding
        plan.proposal = committed.proposal
        plan.status = (
            binding.state
            if binding is not None and binding.state in {"bound", "pending", "declined"}
            else "none"
        )
        plan.course = (
            await asyncio.to_thread(store.get_course, binding.course_id)
            if binding is not None and binding.state == "bound" and binding.course_id
            else None
        )
        if plan.status == "bound" and plan.course is None:
            plan.status = "pending"
        return plan

    async def _prepare_path_entry(
        self, store: CourseStore, plan: CourseTurnState, path_id: str
    ) -> bool:
        course = await asyncio.to_thread(store.course_for_path, path_id)
        if course is not None and course.status == "active":
            plan.course = course
            plan.status = "bound"
            plan.draft = BindingDraft(
                state="bound", source="path_entry", course_id=course.course_id, confirmed=True
            )
            return True
        if not await asyncio.to_thread(store.is_legacy_plan_path, path_id):
            return False
        progress = await asyncio.to_thread(store.learning_store.load, path_id)
        name = str(getattr(progress, "name", "") or "").strip()[
            : self._settings.max_suggested_name_chars
        ]
        modules = [str(module.name) for module in getattr(progress, "modules", [])][:12]
        plan.status = "pending"
        plan.draft = BindingDraft(state="pending", source="path_entry")
        plan.proposal = self._proposal(plan, "upgrade", legacy_path_id=path_id, suggested_name=name)
        plan.jev = {"reason": "skipped", "legacy_path_id": path_id}
        # The course this legacy path represents is named from its title and outline.
        plan.name_goal = name or "（未命名的学习路径）"
        plan.name_labels = modules
        plan.name_source = "outline"
        return True

    def _apply_match(
        self, plan: CourseTurnState, match: CourseMatch, courses: list[Course]
    ) -> None:
        by_id = {course.course_id: course for course in courses}
        source = "literal" if match.reason == "literal" else "jev_auto"
        plan.jev = {
            **match.model_dump(),
            "input_excerpt": plan.message[: self._settings.max_message_chars],
        }
        if match.decision == "auto" and match.course_id in by_id:
            course = by_id[match.course_id]
            plan.course = course
            plan.status = "bound"
            plan.draft = BindingDraft(
                state="bound", source=source, course_id=course.course_id, confirmed=False
            )
            plan.proposal = self._proposal(
                plan, "attach_notice", current=CourseProposal.course_ref(course)
            )
            return
        plan.status = "pending"
        plan.draft = BindingDraft(state="pending", source=source)
        if match.decision == "candidates":
            candidates = [
                {**CourseProposal.course_ref(by_id[item["course_id"]]), "p": item.get("p")}
                for item in match.candidates
                if item.get("course_id") in by_id
            ]
            plan.proposal = self._proposal(
                plan, "candidates", candidates=candidates, fallback=match.fallback
            )
            return
        plan.proposal = self._proposal(
            plan, "create", suggested_discipline=CourseVocabulary.guess(match.discipline_guess)
        )
        plan.name_goal = plan.message

    @staticmethod
    def _proposal(plan: CourseTurnState, kind: str, **fields: Any) -> CourseProposal:
        return CourseProposal(
            proposal_id=CourseStore.new_id("prop"),
            session_id=plan.session_id,
            turn_id="",
            kind=kind,
            **fields,
        )

    def start_tasks(self, plan: CourseTurnState) -> None:
        """Start the name and shift model work once, on the caller's event loop."""
        if plan.tasks_started:
            return
        plan.tasks_started = True
        self._plans[plan.turn_id] = plan
        if plan.proposal is not None and plan.proposal.kind in {"create", "upgrade"}:
            plan.name_task = self._spawn(self._suggest(plan, plan.proposal))
        if plan.shift_eligible and plan.status == "bound" and plan.course is not None:
            plan.shift_task = self._spawn(self._shift(plan))

    def _spawn(self, coroutine: Any) -> asyncio.Task:
        task = asyncio.create_task(coroutine)
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        return task

    async def _suggest(self, plan: CourseTurnState, proposal: CourseProposal) -> dict[str, str]:
        name = proposal.suggested_name
        discipline = proposal.suggested_discipline
        try:
            if not name or proposal.kind == "upgrade":
                # An upgrade card shows the path title at once; the AI course name replaces it.
                suggested = await self._namer.suggest(
                    plan.name_goal,
                    source_labels=plan.name_labels,
                    language=plan.language,
                    source=plan.name_source,
                )
                name = suggested or name
            # An upgrade proposal makes no JEV call of any kind: its discipline guess
            # belongs to the dry run of scripts/course_upgrade.py only.
            if (name and name != proposal.suggested_name) or (
                discipline and discipline != proposal.suggested_discipline
            ):
                store = await self._store()
                await asyncio.to_thread(
                    store.set_proposal_suggestion,
                    proposal.proposal_id,
                    name=name,
                    discipline=discipline,
                )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the card stays usable with empty fields
            logger.warning("course suggestion could not be stored", exc_info=True)
            return {}
        plan.suggestion = {
            "proposal_id": proposal.proposal_id,
            "suggested_name": name,
            "suggested_discipline": discipline,
        }
        return plan.suggestion

    async def _shift(self, plan: CourseTurnState) -> Any:
        store = await self._store()
        courses = await asyncio.to_thread(store.active_courses)
        assert plan.course is not None
        return await self._matcher.check_shift(
            plan.message, courses, plan.course.course_id
        ), courses

    # ---- events -------------------------------------------------------------------------------

    @classmethod
    def proposal_event(cls, proposal: CourseProposal) -> StreamEvent:
        return StreamEvent(
            type=StreamEventType.PROGRESS,
            source=cls.PROPOSAL_SOURCE,
            stage=cls.PROPOSAL_STAGE,
            content="",
            metadata={"tm_course_proposal": proposal.wire()},
        )

    def opening_events(self, plan: CourseTurnState) -> list[StreamEvent]:
        """Proposal and course metadata, published before content."""
        events = []
        if plan.proposal is not None:
            events.append(self.proposal_event(plan.proposal))
        events.append(
            StreamEvent(
                type=StreamEventType.SESSION_META,
                source="turn_runtime",
                metadata={"tm_course": CourseWireBlock.session_meta(plan.block())},
            )
        )
        return events

    async def closing_events(self, turn_id: str) -> list[StreamEvent]:
        """After content, before done: a shift proposal and a late name suggestion."""
        plan = self._plans.get(turn_id)
        if plan is None:
            return []
        events: list[StreamEvent] = []
        if plan.shift_task is not None:
            remaining = self._settings.deadline_s - (time.monotonic() - plan.started_at)
            try:
                shift, courses = await asyncio.wait_for(
                    asyncio.shield(plan.shift_task), max(0.05, remaining)
                )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - timeout or failure: no shift this turn
                shift, courses = None, []
            if shift is not None and plan.course is not None and plan.binding is not None:
                target = next(
                    (course for course in courses if course.course_id == shift.course_id), None
                )
                store = await self._store()
                dismissed = target is not None and await asyncio.to_thread(
                    store.has_dismissed_shift, plan.binding.binding_id, target.course_id
                )
                if target is not None and not dismissed:
                    proposal = CourseProposal(
                        proposal_id=CourseStore.new_id("prop"),
                        session_id=plan.session_id,
                        turn_id=turn_id,
                        binding_id=plan.binding.binding_id,
                        kind="shift",
                        current=CourseProposal.course_ref(plan.course),
                        candidates=[{**CourseProposal.course_ref(target), "p": round(shift.p, 6)}],
                    )
                    await asyncio.to_thread(
                        store.record_shift,
                        proposal,
                        {"reason": "jev", **shift.model_dump()},
                    )
                    events.append(self.proposal_event(proposal))
        if (
            plan.name_task is not None
            and plan.name_task.done()
            and plan.suggestion.get("suggested_name")
        ):
            events.append(
                StreamEvent(
                    type=StreamEventType.SESSION_META,
                    source="turn_runtime",
                    metadata={"tm_course_proposal_update": dict(plan.suggestion)},
                )
            )
        return events

    async def finish(self, turn_id: str, *, status: str = "", message_id: Any = None) -> None:
        """Close the turn record (message id on done; failed/cancelled otherwise). The binding stays."""
        plan = self._plans.pop(turn_id, None)
        if plan is not None and plan.shift_task is not None and not plan.shift_task.done():
            plan.shift_task.cancel()
            await asyncio.gather(plan.shift_task, return_exceptions=True)
        try:
            store = await self._store()
            await asyncio.to_thread(
                store.finish_turn,
                turn_id,
                status=status,
                message_id="" if message_id is None else str(message_id),
            )
        except Exception:  # noqa: BLE001 - bookkeeping must never fail the turn
            logger.warning("course turn record for %s could not be closed", turn_id, exc_info=True)


class CourseBindingService:
    """REST operations on courses and bindings."""

    MODES = ("resolve", "correct", "switch")
    #: Session store override (tests, embedders); default ``get_session_store`` at call time.
    session_store_provider: ClassVar[Any] = None

    def __init__(self, settings: CourseMatchSettings | None = None) -> None:
        self._settings = settings or CourseMatchSettings()

    @classmethod
    def _sessions(cls) -> Any:
        provider = cls.session_store_provider
        if provider is None:
            from deeptutor.services.session.ports import session_reader

            return session_reader()
        from deeptutor.services.session.ports import adapt_session_store

        return adapt_session_store(provider()).reader

    @classmethod
    def _commands(cls):
        from deeptutor.services.session.ports import adapt_session_store, session_commands

        return (
            adapt_session_store(cls.session_store_provider()).commands
            if cls.session_store_provider
            else session_commands()
        )

    async def _remember_path(self, session_id: str, path_id: str) -> None:
        """The course path becomes the conversation's ``mastery_path_id`` preference (best-effort)."""
        if not session_id or not path_id:
            return
        try:
            sessions = self._sessions()
            if await sessions.get_session(session_id) is None:
                return
            from deeptutor.services.session.ports import SessionPreferences

            await self._commands().update_preferences(
                session_id, SessionPreferences({"mastery_path_id": path_id}), touch=False
            )
        except Exception:  # noqa: BLE001 - the binding is authoritative for teaching turns
            logger.warning(
                "mastery_path_id preference of %s not updated", session_id, exc_info=True
            )

    async def _require_idle(self, session_id: str) -> None:
        """Refuse a binding change while the session runs a turn of this conversation (409)."""
        turns = await self._sessions().list_active_turns(session_id)
        if turns:
            raise TurnRunningError(
                "a turn of this conversation is running", turn_id=str(turns[0]["id"])
            )

    async def _after_change(self, store: CourseStore, session_id: str, path_id: str) -> None:
        await self._follow_membership(store, session_id, path_id)
        await self._remember_path(session_id, path_id)

    async def store(self) -> CourseStore:
        return await asyncio.to_thread(CourseStore, None, self._settings)

    @staticmethod
    def _user_id() -> str:
        try:
            from deeptutor.access.account import get_current_user

            return str(get_current_user().id or "")
        except Exception:  # noqa: BLE001
            return ""

    async def _follow_membership(self, store: CourseStore, session_id: str, path_id: str) -> None:
        """Move the conversation's path membership with its binding (the one-path-per-chat guard)."""
        if not session_id or not path_id:
            return
        try:
            await asyncio.to_thread(
                store.learning_store.bind_session, path_id, session_id, owns_path=False
            )
        except Exception:  # noqa: BLE001 - the binding is the source of truth; the next turn re-binds
            logger.warning(
                "membership of %s could not follow its course path", session_id, exc_info=True
            )

    async def create(self, body: dict[str, Any]) -> tuple[Course, CourseBinding | None]:
        store = await self.store()
        session_id = str(body.get("session_id") or "").strip()
        if session_id:
            await self._require_idle(session_id)
        course, binding, _backfilled = await asyncio.to_thread(
            lambda: store.create_course(
                discipline=body.get("discipline", ""),
                discipline_sub=body.get("discipline_sub") or "",
                canonical_name=body.get("canonical_name", ""),
                aliases=body.get("aliases") or [],
                books=body.get("books") or [],
                kind=body.get("kind") or "multi_book",
                adopt_path_id=str(body.get("adopt_path_id") or ""),
                user_id=self._user_id(),
                session_id=session_id,
                proposal_id=str(body.get("proposal_id") or ""),
            )
        )
        if binding is not None:
            await self._after_change(store, session_id, course.path_id)
        return course, binding

    async def create_in_turn(
        self, *, session_id: str, name: str, discipline: str, discipline_sub: str = ""
    ) -> tuple[Course, CourseBinding | None]:
        """Create a course from a running turn of ``session_id``, which the student confirmed.

        The conversation joins the course, with ``None`` returned instead of its binding when it
        belongs to another one: only the student moves a conversation between courses.
        """
        store = await self.store()
        user_id = self._user_id()

        def create() -> tuple[Course, CourseBinding | None, int]:
            binding = store.open_binding(session_id)
            joins = binding is None or binding.state != "bound"
            return store.create_course(
                discipline=discipline,
                discipline_sub=discipline_sub,
                canonical_name=name,
                user_id=user_id,
                session_id=session_id if joins else "",
            )

        course, binding, _backfilled = await asyncio.to_thread(create)
        if binding is not None:
            await self._after_change(store, session_id, course.path_id)
        return course, binding

    async def create_learning_session(
        self, course_id: str, *, mode: str = "study"
    ) -> tuple[dict[str, Any], CourseBinding]:
        """Open a fresh learning conversation already filed under one course.

        "Continue learning" needs a real conversation the chat page can load, not another planning
        draft: the course's outline conversation must stay where it is. This uses the same two
        primitives as every other entry point — the session store creates the row, and
        :meth:`change_binding` (mode ``resolve``, exactly the sidebar's manual filing) writes the
        binding and moves path membership. The session preference makes the new row open in study
        mode, so the chat page restores it as a learning conversation rather than an ordinary one.
        """
        from deeptutor.capabilities.mastery.mode import REVIEW, STUDY

        requested = str(mode or STUDY).strip().lower()
        if requested not in (STUDY, REVIEW):
            raise InvalidCourseInputError("mode must be study or review")

        store = await self.store()
        course = await asyncio.to_thread(store.get_course, course_id)
        if course is None or course.status != "active":
            raise CourseNotFoundError(f"no active course {course_id!r}")
        if course.path_status != "final":
            raise ModeNotApplicableError(
                "confirm the course outline before opening a learning conversation"
            )

        sessions = self._sessions()
        commands = self._commands()
        from deeptutor.services.session.ports import SessionPreferences

        session = await commands.create_session()
        session_id = str(session.get("session_id") or session.get("id") or "")
        prepared = await commands.update_preferences(
            session_id,
            SessionPreferences(
                {
                    "workspace_mode": "mastery_path",
                    "capability": "tm_mastery",
                    "mastery_path_id": course.path_id,
                    "mastery_session_mode": requested,
                }
            ),
            touch=False,
        )
        if not prepared:
            await commands.delete_session(session_id)
            raise RuntimeError("the new learning conversation could not be prepared")
        try:
            change = await self.change_binding(
                session_id,
                course_id=course.course_id,
                mode="resolve",
            )
        except Exception:
            await commands.delete_session(session_id)
            raise
        fresh = await sessions.get_session(session_id) or session
        return {**fresh, "preferences": dict(fresh["preferences"].values)}, change.binding

    async def change_binding(
        self, session_id: str, *, course_id: str, mode: str, proposal_id: str = ""
    ) -> BindingChange:
        if mode not in self.MODES:
            raise InvalidCourseInputError("mode must be resolve, correct or switch")
        store = await self.store()
        operation = {"resolve": store.resolve, "correct": store.correct, "switch": store.switch}[
            mode
        ]
        await self._require_idle(session_id)
        change = await asyncio.to_thread(operation, session_id, course_id, proposal_id=proposal_id)
        await self._after_change(store, session_id, change.path_id)
        return change

    async def decline(self, session_id: str, *, proposal_id: str = "") -> CourseBinding:
        store = await self.store()
        await self._require_idle(session_id)
        return await asyncio.to_thread(lambda: store.decline(session_id, proposal_id=proposal_id))

    async def unbind(self, session_id: str) -> BindingRemoval:
        """Remove the conversation's course binding; owner-only and idempotent.

        A pending conversation is a no-op. A running turn of the conversation answers 409.
        """
        sessions = self._sessions()
        # The session store is the caller's own, so another user's conversation is unknown here.
        session = await sessions.get_session(session_id)
        if session is None:
            raise SessionNotFoundError("unknown conversation")
        store = await self.store()
        await self._require_idle(session_id)
        current = await asyncio.to_thread(store.open_binding, session_id)
        if current is not None and current.state == "bound":
            for turn in await sessions.list_active_turns(session_id):
                if str(turn.get("status") or "") in {"queued", "running"}:
                    raise TurnRunningError(
                        "a turn of this conversation is running",
                        turn_id=str(turn.get("id") or turn.get("turn_id") or ""),
                    )
        removal = await asyncio.to_thread(store.unbind, session_id)
        if removal.binding is not None and removal.binding.state == "declined":
            # The remembered course path must not pull the next turn back to the course. A failure is an
            # error (not swallowed); the unbind is idempotent, so a retry clears it.
            fresh = await sessions.get_session(session_id) or session
            remembered = str(fresh["preferences"].values.get("mastery_path_id") or "")
            if remembered:
                try:
                    from deeptutor.services.session.ports import SessionPreferences

                    await self._commands().update_preferences(
                        session_id, SessionPreferences({"mastery_path_id": ""}), touch=False
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "mastery_path_id preference of %s not cleared", session_id, exc_info=True
                    )
                    raise PreferenceClearError(
                        "the conversation was unbound but its remembered course path could not be "
                        "cleared; retry"
                    ) from exc
        return removal

    async def suggest_name(
        self, *, session_id: str = "", proposal_id: str = "", legacy_path_id: str = ""
    ) -> dict[str, str]:
        store = await self.store()
        goal = ""
        labels: list[str] = []
        discipline = ""
        source = "message"
        if legacy_path_id:
            progress = await asyncio.to_thread(store.learning_store.load, legacy_path_id)
            if progress is None:
                raise PathNotFoundError(f"no course {legacy_path_id!r}")
            labels = [str(module.name) for module in progress.modules][:12]
            goal = str(progress.name or "") or "（未命名的学习路径）"
            source = "outline"
        else:
            if not proposal_id and session_id:
                view = await asyncio.to_thread(store.session_view, session_id)
                candidates = [
                    item
                    for item in view["proposals"]
                    if item.kind in {"create", "upgrade", "candidates"}
                ]
                proposal_id = candidates[-1].proposal_id if candidates else ""
            found = (
                await asyncio.to_thread(store.get_proposal, proposal_id) if proposal_id else None
            )
            if found is None:
                raise ProposalNotFoundError(
                    "nothing to name: give a proposal, a conversation or a legacy path"
                )
            proposal, jev = found
            goal = str(jev.get("input_excerpt") or "")
            discipline = proposal.suggested_discipline
            if proposal.kind == "upgrade" and proposal.legacy_path_id:
                return await self.suggest_name(legacy_path_id=proposal.legacy_path_id)
        name = await CourseNameSuggester(self._settings).suggest(
            goal, source_labels=labels, source=source
        )
        if not name:
            raise SuggestionUnavailableError("no name could be suggested; the card stays usable")
        # No new JEV call: a create card keeps the discipline guessed at matching time, and an upgrade
        # leaves it to the learner (its JEV guess belongs to the dry-run script).
        return {"suggested_name": name, "suggested_discipline": discipline}


__all__ = [
    "CourseBindingService",
    "CourseNameSuggester",
    "CourseTurnCoordinator",
    "CourseTurnState",
]
