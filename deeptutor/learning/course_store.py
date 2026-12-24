"""Course registry, conversation bindings, per-turn records and proposals.

All writes take ``BEGIN IMMEDIATE`` on the learner's ``mastery.sqlite3``, so a course and its default path,
or a binding change and its back-fill, commit together. The methods are synchronous; async callers run
them with ``asyncio.to_thread``.

Course identity is ``(discipline, name_key)``: the canonical name is stored as an alias row of source
``canonical``, so the one unique index forbids name/name, name/alias and alias/alias collisions within a
discipline. Matching never creates a course; only :meth:`CourseStore.create_course` does.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import logging
import sqlite3
from typing import TYPE_CHECKING, Any

from deeptutor.learning.course_config import CourseMatchSettings
from deeptutor.learning.course_models import (
    Course,
    CourseBinding,
    CourseProposal,
)

if TYPE_CHECKING:
    from deeptutor.learning.application import LearningApplication

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class BindingDraft:
    """A binding a turn wants to open (state, source, course) before its id exists."""

    state: str
    source: str
    course_id: str = ""
    confirmed: bool = False


@dataclass(slots=True)
class TurnCommit:
    """Result of an idempotent first-turn binding or candidate-card write."""

    binding: CourseBinding | None
    course_id: str = ""
    path_id: str = ""
    proposal: CourseProposal | None = None
    raced: bool = False


@dataclass(slots=True)
class BindingChange:
    """The result of a REST binding mutation (``PUT /sessions/{sid}``)."""

    binding: CourseBinding
    backfilled_rows: int = 0
    mastery_rows_left_on_previous_path: int = 0
    path_id: str = ""


@dataclass(slots=True)
class BindingRemoval:
    """The result of ``unbind``: the binding now in force (``None`` when there never was one)."""

    binding: CourseBinding | None
    changed: bool = False
    previous_course_id: str = ""


class CourseStore:
    """Persistence for the course tables on top of one :class:`LearningStore`."""

    MAX_ALIASES = 32
    MAX_NAME_CHARS = 80
    MAX_BOOKS = 64

    @property
    def _application(self) -> LearningApplication:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication(
            self._learning._db, learning_store=self._learning, settings=self._settings,
            scope=getattr(self._learning, "_scope", None),
        )

    def __init__(
        self, learning_store: Any = None, settings: CourseMatchSettings | None = None
    ) -> None:
        if learning_store is None:
            from deeptutor.learning.storage import LearningStore

            learning_store = LearningStore()
        self._learning = learning_store
        self._settings = settings or CourseMatchSettings()

    @property
    def learning_store(self) -> Any:
        return self._learning

    # ---- connections ------------------------------------------------------------------------------

    @contextmanager
    def _read(self, *, busy_timeout_ms: int | None = None) -> Iterator[sqlite3.Connection]:
        with self._application._read(busy_timeout_ms=busy_timeout_ms) as value:
            yield value

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with self._application._write() as value:
            yield value

    @staticmethod
    def new_id(prefix: str) -> str:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication.new_id(prefix)

    # ---- row mapping ------------------------------------------------------------------------------

    @staticmethod
    def _aliases(conn: sqlite3.Connection, course_id: str) -> list[str]:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication._aliases(conn, course_id)

    def _course(self, conn: sqlite3.Connection, row: sqlite3.Row | None) -> Course | None:
        return self._application._course(conn, row)

    @staticmethod
    def _binding(row: sqlite3.Row | None) -> CourseBinding | None:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication._binding(row)

    @staticmethod
    def _proposal(row: sqlite3.Row | None) -> CourseProposal | None:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication._proposal(row)

    @staticmethod
    def _payload_json(proposal: CourseProposal) -> str:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication._payload_json(proposal)

    # ---- courses ----------------------------------------------------------------------------------

    def get_course(self, course_id: str) -> Course | None:
        return self._application.get_course(course_id)

    def course_for_path(self, path_id: str) -> Course | None:
        return self._application.course_for_path(path_id)

    def list_courses(
        self, *, q: str = "", discipline: str = "", status: str = "active"
    ) -> list[Course]:
        return self._application.list_courses(q=q, discipline=discipline, status=status)

    def active_courses(self) -> list[Course]:
        return self._application.active_courses()

    def lookup(self, name: str, discipline: str) -> dict[str, Any]:
        return self._application.lookup(name, discipline)

    def _collision(
        self,
        conn: sqlite3.Connection,
        discipline: str,
        keys: Iterable[str],
        *,
        exclude_course_id: str = "",
    ) -> Course | None:
        return self._application._collision(
            conn, discipline, keys, exclude_course_id=exclude_course_id
        )

    def _alias_entries(self, aliases: Iterable[Any], *, exclude: set[str]) -> list[tuple[str, str]]:
        return self._application._alias_entries(aliases, exclude=exclude)

    def create_course(
        self,
        *,
        discipline: str,
        canonical_name: str,
        discipline_sub: str = "",
        aliases: Iterable[Any] = (),
        books: Iterable[Any] = (),
        kind: str = "multi_book",
        origin: str = "user_create",
        adopt_path_id: str = "",
        user_id: str = "",
        session_id: str = "",
        proposal_id: str = "",
        alias_source: str = "user",
        keep_origin: bool = False,
    ) -> tuple[Course, CourseBinding | None, int]:
        """Create a course with its default path in one transaction (or adopt a legacy path).

        With ``session_id`` the conversation is bound (mode resolve, source ``user_create``) and back-filled.
        Adopting a path records origin ``legacy_upgrade`` unless ``keep_origin`` (a topic created
        for this course in the same request is the course's own new path, not a legacy one).
        Returns ``(course, binding_or_None, backfilled_rows)``.
        """
        return self._application.create_course(
            discipline=discipline,
            canonical_name=canonical_name,
            discipline_sub=discipline_sub,
            aliases=aliases,
            books=books,
            kind=kind,
            origin=origin,
            adopt_path_id=adopt_path_id,
            user_id=user_id,
            session_id=session_id,
            proposal_id=proposal_id,
            alias_source=alias_source,
            keep_origin=keep_origin,
        )

    @staticmethod
    def _insert_alias(
        conn: sqlite3.Connection,
        course_id: str,
        user_id: str,
        discipline: str,
        alias: str,
        key: str,
        source: str,
        now: float,
    ) -> None:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication._insert_alias(
            conn, course_id, user_id, discipline, alias, key, source, now
        )

    def _insert_default_path(
        self, conn: sqlite3.Connection, path_id: str, name: str, now: float
    ) -> None:
        """The course's draft default path: never owned by a conversation (owner_session_id '')."""
        return self._application._insert_default_path(conn, path_id, name, now)

    def _adopt_path(self, conn: sqlite3.Connection, path_id: str) -> str:
        """Validate a path for adoption and return its derived ``path_status``."""
        return self._application._adopt_path(conn, path_id)

    @staticmethod
    def _is_scratch(state_json: Any) -> bool:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication._is_scratch(state_json)

    def _bind_path_members(
        self,
        conn: sqlite3.Connection,
        course_id: str,
        path_id: str,
        legacy_path_id: str,
        now: float,
    ) -> None:
        """Bind every conversation on the adopted path (source legacy_upgrade, confirmed)."""
        return self._application._bind_path_members(conn, course_id, path_id, legacy_path_id, now)

    def update_course(
        self,
        course_id: str,
        *,
        revision: int,
        canonical_name: str | None = None,
        add_aliases: Iterable[Any] = (),
        remove_aliases: Iterable[Any] = (),
        status: str | None = None,
    ) -> Course:
        return self._application.update_course(
            course_id,
            revision=revision,
            canonical_name=canonical_name,
            add_aliases=add_aliases,
            remove_aliases=remove_aliases,
            status=status,
        )

    @staticmethod
    def _apply_status(conn: sqlite3.Connection, course_id: str, path_id: str, status: str) -> None:
        """Set the course status and mirror it on the default path's topic row.

        The path lists (``/topics``, the sidebar index, navigation, the calendar) read the topic
        status, so an archived course's path drops out of them with the course. Nothing is deleted.
        """
        from deeptutor.learning.application import LearningApplication

        return LearningApplication._apply_status(conn, course_id, path_id, status)

    def set_status(self, course_id: str, status: str) -> Course:
        """Archive or restore a course; idempotent (no revision bump when it already has ``status``)."""
        return self._application.set_status(course_id, status)

    def archived_path_ids(self) -> set[str]:
        return self._application.archived_path_ids()

    def mark_outline_prompted(self, course_id: str) -> Course:
        return self._application.mark_outline_prompted(course_id)

    # ---- Books and the path lifecycle -----------------------------

    def sync_books(self, path_id: str, books: Iterable[Any]) -> list[dict[str, Any]] | None:
        return self._application.sync_books(path_id, books)

    def advance_on_build(self, path_id: str) -> Course | None:
        return self._application.advance_on_build(path_id)

    @staticmethod
    def _has_outline(conn: sqlite3.Connection, path_id: str) -> bool:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication._has_outline(conn, path_id)

    def confirm_path(self, course_id: str) -> Course:
        """The learner confirms the draft: designing -> final. Final stays final (idempotent);
        a draft course with no outline is refused (422 ``mode_not_applicable``), while a legacy draft
        that already has an outline is confirmed too."""
        return self._application.confirm_path(course_id)

    def discard_draft_course(self, course_id: str) -> str:
        """Delete a course that is still being planned, and return the path it owned.

        Abandoning planning removes the planning artefact, not a course the learner
        has: a confirmed course is refused. The conversations that planned it stay — their bindings
        end here. The course row and the path row are deleted in this one transaction (the course
        row is what protects a course path), so a failure can never leave an orphan path;
        the caller only clears the path's legacy files afterwards.
        """
        return self._application.discard_draft_course(course_id)

    # ---- legacy plan paths ------------------------------------------------------------------

    def is_legacy_plan_path(self, path_id: str) -> bool:
        return self._application.is_legacy_plan_path(path_id)

    def _is_legacy_plan(self, conn: sqlite3.Connection, path_id: str) -> bool:
        return self._application._is_legacy_plan(conn, path_id)

    def legacy_plan_paths(self) -> list[dict[str, Any]]:
        return self._application.legacy_plan_paths()

    # ---- bindings and turns -----------------------------------------------------------------------

    def _open_binding(self, conn: sqlite3.Connection, session_id: str) -> CourseBinding | None:
        return self._application._open_binding(conn, session_id)

    def open_binding(self, session_id: str) -> CourseBinding | None:
        return self._application.open_binding(session_id)

    def session_view(self, session_id: str) -> dict[str, Any]:
        return self._application.session_view(session_id)

    def get_proposal(self, proposal_id: str) -> tuple[CourseProposal, dict[str, Any]] | None:
        return self._application.get_proposal(proposal_id)

    def _course_path(self, conn: sqlite3.Connection, course_id: str) -> str:
        return self._application._course_path(conn, course_id)

    def commit_turn(
        self,
        *,
        session_id: str,
        turn_id: str,
        mode: str,
        draft: BindingDraft | None,
        proposal: CourseProposal | None,
        jev: dict[str, Any] | None,
    ) -> TurnCommit:
        """First-turn matching: open the drafted binding and insert this turn's record."""
        return self._application.commit_turn(
            session_id=session_id,
            turn_id=turn_id,
            mode=mode,
            draft=draft,
            proposal=proposal,
            jev=jev,
        )

    def existing_turn_commit(self, *, session_id: str, turn_id: str) -> TurnCommit | None:
        """Return an already projected first-turn result without opening a write."""
        return self._application.existing_turn_commit(session_id=session_id, turn_id=turn_id)

    def _insert_proposal(
        self, conn: sqlite3.Connection, proposal: CourseProposal, jev: dict[str, Any], now: float
    ) -> None:
        return self._application._insert_proposal(conn, proposal, jev, now)

    def record_shift(self, proposal: CourseProposal, jev: dict[str, Any]) -> CourseProposal:
        return self._application.record_shift(proposal, jev)

    def set_proposal_suggestion(
        self, proposal_id: str, *, name: str = "", discipline: str = ""
    ) -> None:
        return self._application.set_proposal_suggestion(
            proposal_id, name=name, discipline=discipline
        )

    def books_for_turn(
        self, turn_id: str, *, busy_timeout_ms: int | None = None, session_id: str = ""
    ) -> list[dict[str, Any]]:
        """The mounted books (``course.books``) of the course this teaching turn runs under.

        The turn's academic record names the course once a learning event projected it;
        before that, the bound course of ``session_id`` does.
        Empty when the turn is unknown, unbound, or the course no longer exists. Each
        entry retains its KB and raw-relative document key; unresolved legacy entries
        stay flagged.

        ``busy_timeout_ms`` shortens the lock wait for a read on a retrieval budget; the
        default keeps the store's usual 30 s.
        """
        return self._application.books_for_turn(
            turn_id, busy_timeout_ms=busy_timeout_ms, session_id=session_id
        )

    def turn_for_message(self, session_id: str, message_id: Any) -> str:
        """The teaching turn that produced an assistant message (set on done), or ``""``."""
        return self._application.turn_for_message(session_id, message_id)

    def has_dismissed_shift(self, binding_id: str, course_id: str) -> bool:
        return self._application.has_dismissed_shift(binding_id, course_id)

    def supersede_branch(
        self,
        session_id: str,
        *,
        message_ids: list[str],
        turn_ids: list[str],
        by_turn_id: str,
    ) -> list[str]:
        """The turns of an abandoned edit branch are superseded by ``by_turn_id``.

        A turn belongs to the branch when its assistant message (``message_id``) or its user message
        (``turn_id`` metadata) lies below the edited message. Their records become ``superseded`` (failed or
        cancelled ones keep that status) and their events follow the regeneration rules.
        """
        return self._application.supersede_branch(
            session_id, message_ids=message_ids, turn_ids=turn_ids, by_turn_id=by_turn_id
        )

    def finish_turn(self, turn_id: str, *, status: str = "", message_id: str = "") -> None:
        """Close a turn record: message id on done, failed/cancelled status, and ``finished_at``.

        A turn that ends failed or cancelled while still active voids its AI-derived
        events in the same transaction.
        """
        return self._application.finish_turn(turn_id, status=status, message_id=message_id)

    # ---- REST binding mutations -------------------------------------------------------

    def _active_course(self, conn: sqlite3.Connection, course_id: str) -> Course:
        return self._application._active_course(conn, course_id)

    def _settle_proposals(
        self,
        conn: sqlite3.Connection,
        binding_id: str,
        proposal_id: str,
        *,
        status: str,
        kinds: tuple[str, ...],
        now: float,
    ) -> None:
        return self._application._settle_proposals(
            conn, binding_id, proposal_id, status=status, kinds=kinds, now=now
        )

    def _bind_existing(
        self,
        conn: sqlite3.Connection,
        binding: CourseBinding,
        course_id: str,
        path_id: str,
        *,
        source: str,
        now: float,
    ) -> int:
        return self._application._bind_existing(
            conn, binding, course_id, path_id, source=source, now=now
        )

    def _resolve_in(
        self,
        conn: sqlite3.Connection,
        session_id: str,
        course_id: str,
        path_id: str,
        *,
        source: str,
        proposal_id: str,
        now: float,
    ) -> BindingChange:
        return self._application._resolve_in(
            conn, session_id, course_id, path_id, source=source, proposal_id=proposal_id, now=now
        )

    def resolve(
        self, session_id: str, course_id: str, *, source: str = "user_pick", proposal_id: str = ""
    ) -> BindingChange:
        return self._application.resolve(
            session_id, course_id, source=source, proposal_id=proposal_id
        )

    def correct(self, session_id: str, course_id: str, *, proposal_id: str = "") -> BindingChange:
        """Re-key the current bound binding and all its turn records; evidence stays."""
        return self._application.correct(session_id, course_id, proposal_id=proposal_id)

    def switch(self, session_id: str, course_id: str, *, proposal_id: str = "") -> BindingChange:
        """End the current binding and open a new one from the next turn; history keeps the old course."""
        return self._application.switch(session_id, course_id, proposal_id=proposal_id)

    def decline(self, session_id: str, *, proposal_id: str = "") -> CourseBinding:
        """'不归入课程': the binding becomes declined and is not prompted again in this chat."""
        return self._application.decline(session_id, proposal_id=proposal_id)

    def unbind(self, session_id: str) -> BindingRemoval:
        """ "移出课程": take a bound conversation out of its course; idempotent.

        The bound binding ends (history keeps the course) and a declined one takes its place, so the
        next turn runs unbound without re-matching. The conversation also leaves its course
        path's membership and holds no lease. Turn records, teaching events, attempts and mastery
        evidence stay where they were recorded. A conversation that is not bound (no binding, pending
        or declined) is left as it is: for a pending one this is a deliberate no-op.
        """
        return self._application.unbind(session_id)

    def dismiss(self, session_id: str, proposal_id: str) -> CourseProposal:
        return self._application.dismiss(session_id, proposal_id)


__all__ = ["BindingChange", "BindingDraft", "CourseStore", "TurnCommit"]
