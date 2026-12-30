# Modified by the Gradus project, 2026.
"""Academic use cases and their original transaction composition."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import json
import logging
from pathlib import Path
import sqlite3
import threading
import time
from typing import TYPE_CHECKING, Any, Literal, TypeVar
import uuid

from pydantic import ValidationError

from deeptutor.learning.condition_pair_repository import ConditionPairRepository, RelatedCondition
from deeptutor.learning.course_config import CourseMatchSettings
from deeptutor.learning.course_draft import (
    METADATA_KEYS,
    PENDING_ATTACH,
    PREVIEW_TTL_S,
    SOURCES_COMMIT_EVENT,
    SOURCES_PREVIEW_EVENT,
    CourseDraft,
    DraftError,
    SourceRules,
)
from deeptutor.learning.course_models import (
    Course,
    CourseBinding,
    CourseExistsError,
    CourseNameKey,
    CourseNotFoundError,
    CourseProposal,
    CourseVocabulary,
    InvalidCourseInputError,
    ModeNotApplicableError,
    PathAlreadyLinkedError,
    PathNotFoundError,
    RevisionConflictError,
)
from deeptutor.learning.course_repository import CourseRepository
from deeptutor.learning.course_store import BindingChange, BindingDraft, BindingRemoval, TurnCommit
from deeptutor.learning.db import LearningDatabase
from deeptutor.learning.learning_data import (
    AttemptRecord,
    DtEvent,
    IngestResult,
    TurnKeys,
)
from deeptutor.learning.learning_data_vocabulary import LearningDataVocabulary
from deeptutor.learning.learning_ingest import (
    IngestRequest,
    LearningEventValidator,
    NotationWrite,
)
from deeptutor.learning.models import (
    LearningEvidence,
    LearningProgress,
    MasteryEvent,
    MasteryInteraction,
    MasteryTopic,
    ReviewStrategyTemplate,
    TopicMetadata,
    TopicSource,
)
from deeptutor.learning.notation import NotationDefinition
from deeptutor.learning.path_repository import (
    LearningConflictError,
    LearningStoreError,
    PathRepository,
)
from deeptutor.learning.record_cleanup import RecordCleanup
from deeptutor.learning.storage import LearningTransaction
from deeptutor.learning.teaching_repository import TeachingRepository
from deeptutor.learning.turn_focus import revoke_turn_focus
from deeptutor.learning.turn_operations import TurnOperations
from deeptutor.learning.turn_record_repository import TurnRecordRef
from deeptutor.services.session.events import SessionDeleted, SessionScope
from deeptutor.services.session.ports import is_reserved_session_id

if TYPE_CHECKING:
    from deeptutor.learning.condition_pair_repository import ConditionRef

logger = logging.getLogger(__name__)
_T = TypeVar("_T")


class _CourseOperations:
    MAX_ALIASES = 32

    MAX_NAME_CHARS = 80

    MAX_BOOKS = 64

    @staticmethod
    def new_id(prefix: str) -> str:
        return f"{prefix}_{uuid.uuid4().hex[:16]}"

    @staticmethod
    def _aliases(conn: sqlite3.Connection, course_id: str) -> list[str]:
        return CourseRepository(conn)._aliases(course_id)

    def _course(self, conn: sqlite3.Connection, row: sqlite3.Row | None) -> Course | None:
        return CourseRepository(conn)._course(row)

    @staticmethod
    def _binding(row: sqlite3.Row | None) -> CourseBinding | None:
        return CourseRepository._binding(row)

    @staticmethod
    def _proposal(row: sqlite3.Row | None) -> CourseProposal | None:
        return CourseRepository._proposal(row)

    @staticmethod
    def _payload_json(proposal: CourseProposal) -> str:
        return CourseRepository._payload_json(proposal)

    def get_course(self, course_id: str) -> Course | None:
        with self._read() as conn:
            return CourseRepository(conn).get_course(course_id)

    def course_for_path(self, path_id: str) -> Course | None:
        with self._read() as conn:
            return CourseRepository(conn).course_for_path(path_id)

    def read_related_conditions(
        self, path_id: str, kp_id: str
    ) -> list[tuple[RelatedCondition, list[dict[str, Any]]]]:
        """Read saved references for the scoped student's actual course, never match on read."""
        if self.scope.workspace_id:
            return []
        with self._read() as conn:
            course = CourseRepository(conn).course_for_path(path_id)
            if course is None:
                return []
            repository = ConditionPairRepository(conn)
            related = repository.list_related(
                user_id=self.scope.user_id, course_id=course.course_id,
                path_id=path_id, kp_id=kp_id, limit=None,
            )
            return [
                (row, [dict(evidence) for evidence in repository._evidence(
                    self.scope.user_id, row.reference
                )])
                for row in related
            ]

    def list_courses(
        self, *, q: str = "", discipline: str = "", status: str = "active"
    ) -> list[Course]:
        with self._read() as conn:
            return CourseRepository(conn).list_courses(q=q, discipline=discipline, status=status)

    def active_courses(self) -> list[Course]:
        return self.list_courses(status="active")

    def lookup(self, name: str, discipline: str) -> dict[str, Any]:
        with self._read() as conn:
            return CourseRepository(conn).lookup(name, discipline)

    def _collision(
        self,
        conn: sqlite3.Connection,
        discipline: str,
        keys: Iterable[str],
        *,
        exclude_course_id: str = "",
    ) -> Course | None:
        return CourseRepository(conn)._collision(
            discipline, keys, exclude_course_id=exclude_course_id
        )

    def _alias_entries(self, aliases: Iterable[Any], *, exclude: set[str]) -> list[tuple[str, str]]:
        return CourseRepository._alias_entries(
            aliases,
            exclude=exclude,
            max_name_chars=self.MAX_NAME_CHARS,
            max_aliases=self.MAX_ALIASES,
        )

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
        discipline = CourseVocabulary.require_discipline(discipline)
        discipline_sub = CourseVocabulary.require_subtype(discipline, discipline_sub)
        name = str(canonical_name or "").strip()
        if len(name) > self.MAX_NAME_CHARS:
            raise InvalidCourseInputError(
                f"canonical_name is longer than {self.MAX_NAME_CHARS} characters"
            )
        name_key = CourseNameKey.require(name, field="canonical_name")
        alias_entries = self._alias_entries(aliases, exclude={name_key})
        if kind not in CourseVocabulary.KINDS:
            raise InvalidCourseInputError("kind must be multi_book or single_book")
        from deeptutor.learning.course_books import CourseBooks

        book_ids = CourseBooks.entries(books, limit=self.MAX_BOOKS)
        course_id = self.new_id("crs")
        adopt = str(adopt_path_id or "").strip()
        path_id = adopt or f"crspath_{course_id.split('_', 1)[1]}"
        now = time.time()
        keys = [name_key, *(key for _alias, key in alias_entries)]
        try:
            with self._write() as conn:
                existing = self._collision(conn, discipline, keys)
                if existing is not None:
                    raise CourseExistsError(
                        "a course with this name already exists", existing=existing.model_dump()
                    )
                if adopt:
                    path_status = self._adopt_path(conn, adopt)
                    if origin == "user_create" and not keep_origin:
                        origin = "legacy_upgrade"
                else:
                    path_status = "draft"
                    self._insert_default_path(conn, path_id, name, now)
                CourseRepository(conn).course_create_course_insert_courses(
                    (
                        course_id,
                        user_id,
                        discipline,
                        discipline_sub,
                        name,
                        name_key,
                        path_id,
                        path_status,
                        kind,
                        json.dumps(book_ids, ensure_ascii=False),
                        origin,
                        now,
                        now,
                    )
                )
                self._insert_alias(
                    conn, course_id, user_id, discipline, name, name_key, "canonical", now
                )
                for alias, key in alias_entries:
                    self._insert_alias(
                        conn, course_id, user_id, discipline, alias, key, alias_source, now
                    )
                binding: CourseBinding | None = None
                backfilled = 0
                if adopt:
                    self._bind_path_members(conn, course_id, path_id, adopt, now)
                member_binding = self._open_binding(conn, session_id) if session_id else None
                if (
                    adopt
                    and member_binding is not None
                    and member_binding.state == "bound"
                    and member_binding.course_id == course_id
                ):
                    # The requesting conversation is a member of the adopted path and was bound
                    # above; accepting its upgrade card only settles the card.
                    self._settle_proposals(
                        conn,
                        member_binding.binding_id,
                        proposal_id,
                        status="accepted",
                        kinds=("candidates", "create", "upgrade", "attach_notice"),
                        now=now,
                    )
                    binding = member_binding
                elif session_id:
                    change = self._resolve_in(
                        conn,
                        session_id,
                        course_id,
                        path_id,
                        source="user_create",
                        proposal_id=proposal_id,
                        now=now,
                    )
                    binding, backfilled = change.binding, change.backfilled_rows
                course = self._course(
                    conn,
                    CourseRepository(conn)
                    .course_create_course_select_courses((course_id,))
                    .fetchone(),
                )
        except sqlite3.IntegrityError:
            # Two writers raced past the collision check (or an id collided): report what is there now.
            with self._read() as conn:
                existing = self._collision(conn, discipline, keys)
                if existing is not None:
                    raise CourseExistsError(
                        "a course with this name already exists", existing=existing.model_dump()
                    ) from None
                if (
                    adopt
                    and CourseRepository(conn)
                    .course_create_course_select_courses_2((adopt,))
                    .fetchone()
                ):
                    raise PathAlreadyLinkedError("this path already belongs to a course") from None
            raise
        assert course is not None
        return course, binding, backfilled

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
        return CourseRepository(conn)._insert_alias(
            course_id, user_id, discipline, alias, key, source, now
        )

    def _insert_default_path(
        self, conn: sqlite3.Connection, path_id: str, name: str, now: float
    ) -> None:
        """The course's draft default path: never owned by a conversation (owner_session_id '')."""
        progress = LearningProgress(book_id=path_id, name=name)
        progress.version = 1
        progress.updated_at = now
        PathRepository(conn).course_insert_default_path_insert_paths(
            (
                path_id,
                PathRepository._progress_payload(progress, 1, progress.updated_at),
                progress.created_at,
                now,
            )
        )
        PathRepository(conn).course_insert_default_path_insert_events((path_id, now))
        seed = int.from_bytes(hashlib.sha256(path_id.encode("utf-8")).digest()[:4], "big")
        PathRepository(conn).course_insert_default_path_insert_topic_meta((path_id, seed, now, now))

    def _adopt_path(self, conn: sqlite3.Connection, path_id: str) -> str:
        """Validate a path for adoption and return its derived ``path_status``."""
        row = PathRepository(conn).course_adopt_path_select_paths((path_id,)).fetchone()
        if row is None:
            raise PathNotFoundError(f"no course {path_id!r}")
        if json.loads(row["state_json"]).get("off_course", False):
            raise PathNotFoundError(f"no course {path_id!r}")
        if CourseRepository(conn).course_adopt_path_select_courses((path_id,)).fetchone():
            raise PathAlreadyLinkedError("this path already belongs to a course")
        if row["owner_session_id"]:
            # A course path outlives every conversation, so conversation deletion must never take it.
            PathRepository(conn).course_adopt_path_update_paths((path_id,))
        return "draft" if self._is_scratch(row["state_json"]) else "final"

    @staticmethod
    def _is_scratch(state_json: Any) -> bool:
        from deeptutor.learning.storage import LearningStore

        return LearningStore._is_scratch_state(state_json)

    def _bind_path_members(
        self,
        conn: sqlite3.Connection,
        course_id: str,
        path_id: str,
        legacy_path_id: str,
        now: float,
    ) -> None:
        """Bind every conversation on the adopted path (source legacy_upgrade, confirmed)."""
        members = (
            PathRepository(conn)
            .course_bind_path_members_select_path_sessions((legacy_path_id,))
            .fetchall()
        )
        for member in members:
            session_id = str(member["session_id"])
            binding = self._open_binding(conn, session_id)
            if binding is not None and binding.state == "bound":
                continue  # already bound to some course: an adoption never steals a conversation
            if binding is None:
                CourseRepository(conn).course_bind_path_members_insert_session_courses(
                    (self.new_id("bind"), session_id, course_id, now, now)
                )
            else:
                self._bind_existing(
                    conn, binding, course_id, path_id, source="legacy_upgrade", now=now
                )
        CourseRepository(conn).course_bind_path_members_update_course_proposals(
            (now, legacy_path_id)
        )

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
        now = time.time()
        with self._write() as conn:
            row = (
                CourseRepository(conn).course_update_course_select_courses((course_id,)).fetchone()
            )
            if row is None:
                raise CourseNotFoundError(f"no course {course_id!r}")
            if int(row["revision"]) != int(revision):
                raise RevisionConflictError(
                    "the course changed; reload it", revision=int(row["revision"])
                )
            discipline = str(row["discipline"])
            user_id = str(row["user_id"])
            name = str(row["canonical_name"])
            name_key = str(row["name_key"])
            if canonical_name is not None and str(canonical_name).strip() != name:
                new_name = str(canonical_name).strip()[: self.MAX_NAME_CHARS]
                new_key = CourseNameKey.require(new_name, field="canonical_name")
                existing = self._collision(conn, discipline, [new_key], exclude_course_id=course_id)
                if existing is not None:
                    raise CourseExistsError(
                        "a course with this name already exists", existing=existing.model_dump()
                    )
                # The old canonical name stays findable as a user alias.
                CourseRepository(conn).course_update_course_update_course_aliases((course_id,))
                CourseRepository(conn).course_update_course_delete_course_aliases(
                    (course_id, new_key)
                )
                self._insert_alias(
                    conn, course_id, user_id, discipline, new_name, new_key, "canonical", now
                )
                CourseRepository(conn).course_update_course_update_courses_2(
                    (new_name, new_key, course_id)
                )
                name_key = new_key
            own_keys = {
                str(item["alias_key"])
                for item in CourseRepository(conn)
                .course_update_course_select_course_aliases((course_id,))
                .fetchall()
            }
            entries = self._alias_entries(add_aliases, exclude=own_keys)
            existing = self._collision(
                conn, discipline, [key for _alias, key in entries], exclude_course_id=course_id
            )
            if existing is not None:
                raise CourseExistsError(
                    "an alias collides with another course", existing=existing.model_dump()
                )
            for alias, key in entries:
                self._insert_alias(conn, course_id, user_id, discipline, alias, key, "user", now)
            for raw in remove_aliases:
                key = CourseNameKey.of(raw)
                if key and key != name_key:
                    CourseRepository(conn).course_update_course_delete_course_aliases_2(
                        (course_id, key)
                    )
            if status is not None:
                if status not in CourseVocabulary.COURSE_STATUSES:
                    raise InvalidCourseInputError("status must be active or archived")
                self._apply_status(conn, course_id, str(row["path_id"]), status)
            CourseRepository(conn).course_update_course_update_courses((now, course_id))
            course = self._course(
                conn,
                CourseRepository(conn)
                .course_update_course_select_courses_2((course_id,))
                .fetchone(),
            )
        assert course is not None
        return course

    @staticmethod
    def _apply_status(conn: sqlite3.Connection, course_id: str, path_id: str, status: str) -> None:
        """Set the course status and mirror it on the default path's topic row.

        The path lists (``/topics``, the sidebar index, navigation, the calendar) read the topic
        status, so an archived course's path drops out of them with the course. Nothing is deleted.
        """
        CourseRepository(conn).course_apply_status_update_courses((status, course_id))
        PathRepository(conn).course_apply_status_update_topic_meta((status, time.time(), path_id))

    def set_status(self, course_id: str, status: str) -> Course:
        """Archive or restore a course; idempotent (no revision bump when it already has ``status``)."""
        if status not in CourseVocabulary.COURSE_STATUSES:
            raise InvalidCourseInputError("status must be active or archived")
        now = time.time()
        with self._write() as conn:
            row = (
                CourseRepository(conn)
                .course_set_status_select_courses((str(course_id),))
                .fetchone()
            )
            if row is None:
                raise CourseNotFoundError(f"no course {course_id!r}")
            if str(row["status"]) != status:
                self._apply_status(conn, str(row["course_id"]), str(row["path_id"]), status)
                CourseRepository(conn).course_set_status_update_courses(
                    (now, str(row["course_id"]))
                )
            course = self._course(
                conn,
                CourseRepository(conn)
                .course_set_status_select_courses_2((str(row["course_id"]),))
                .fetchone(),
            )
        assert course is not None
        return course

    def archived_path_ids(self) -> set[str]:
        with self._read() as conn:
            return CourseRepository(conn).archived_path_ids()

    def mark_outline_prompted(self, course_id: str) -> Course:
        with self._write() as conn:
            return CourseRepository(conn).mark_outline_prompted(course_id)

    def sync_books(self, path_id: str, books: Iterable[Any]) -> list[dict[str, Any]] | None:
        with self._write() as conn:
            return CourseRepository(conn).sync_books(path_id, books)

    def advance_on_build(self, path_id: str) -> Course | None:
        with self._write() as conn:
            return CourseRepository(conn).advance_on_build(path_id)

    @staticmethod
    def _has_outline(conn: sqlite3.Connection, path_id: str) -> bool:
        row = PathRepository(conn).course_has_outline_select_paths((path_id,)).fetchone()
        if row is None:
            return False
        try:
            state = json.loads(row["state_json"] or "{}")
        except (TypeError, ValueError):
            return False
        modules = state.get("modules") if isinstance(state, dict) else None
        return any(
            isinstance(module, dict) and module.get("knowledge_points") for module in modules or []
        )

    def confirm_path(self, course_id: str) -> Course:
        """The learner confirms the draft: designing -> final. Final stays final (idempotent);
        a draft course with no outline is refused (422 ``mode_not_applicable``), while a legacy draft
        that already has an outline is confirmed too."""
        with self._write() as conn:
            row = (
                CourseRepository(conn)
                .course_confirm_path_select_courses((str(course_id),))
                .fetchone()
            )
            if row is None:
                raise CourseNotFoundError(f"no course {course_id!r}")
            if row["path_status"] == "draft" and not self._has_outline(conn, str(row["path_id"])):
                raise ModeNotApplicableError(
                    "this course has no outline yet; design one with the tutor before confirming",
                    path_status="draft",
                )
            if row["path_status"] in ("draft", "designing"):
                CourseRepository(conn).course_confirm_path_update_courses(
                    (time.time(), str(course_id))
                )
                row = (
                    CourseRepository(conn)
                    .course_confirm_path_select_courses_2((str(course_id),))
                    .fetchone()
                )
            course = self._course(conn, row)
        assert course is not None
        return course

    def discard_draft_course(self, course_id: str) -> str:
        """Delete a course that is still being planned, and return the path it owned.

        Abandoning planning removes the planning artefact, not a course the learner
        has: a confirmed course is refused. The conversations that planned it stay — their bindings
        end here. The course row and the path row are deleted in this one transaction (the course
        row is what protects a course path), so a failure can never leave an orphan path;
        the caller only clears the path's legacy files afterwards.
        """
        now = time.time()
        with self._write() as conn:
            row = (
                CourseRepository(conn)
                .course_discard_draft_course_select_courses((str(course_id),))
                .fetchone()
            )
            if row is None:
                raise CourseNotFoundError(f"no course {course_id!r}")
            if str(row["path_status"]) == "final":
                raise InvalidCourseInputError("a confirmed course cannot be discarded")
            path_id = str(row["path_id"])
            CourseRepository(conn).course_discard_draft_course_update_session_courses(
                (now, str(course_id))
            )
            CourseRepository(conn).course_discard_draft_course_update_course_proposals(
                (now, str(course_id))
            )
            CourseRepository(conn).course_discard_draft_course_delete_courses((str(course_id),))
            # The path goes with the course, atomically. Draft versions / choices / JEV rows
            # cascade from mastery_paths; the caller's store.delete then only touches files.
            PathRepository(conn).course_discard_draft_course_delete_paths((path_id,))
            RecordCleanup(conn).prune_sources(user_id=self.scope.user_id, path_id=path_id)
        return path_id

    def is_legacy_plan_path(self, path_id: str) -> bool:
        with self._read() as conn:
            return CourseRepository(conn).is_legacy_plan_path(path_id)

    def _is_legacy_plan(self, conn: sqlite3.Connection, path_id: str) -> bool:
        return CourseRepository(conn)._is_legacy_plan(path_id)

    def _open_binding(self, conn: sqlite3.Connection, session_id: str) -> CourseBinding | None:
        return CourseRepository(conn)._open_binding(session_id)

    def open_binding(self, session_id: str) -> CourseBinding | None:
        with self._read() as conn:
            return CourseRepository(conn).open_binding(session_id)

    def session_view(self, session_id: str) -> dict[str, Any]:
        with self._read() as conn:
            binding = self._open_binding(conn, session_id)
            course = None
            if binding is not None and binding.course_id:
                course = self._course(
                    conn,
                    CourseRepository(conn)
                    .course_session_view_select_courses((binding.course_id,))
                    .fetchone(),
                )
            rows = (
                CourseRepository(conn)
                .course_session_view_select_course_proposals((session_id,))
                .fetchall()
            )
            proposals = [item for item in (self._proposal(row) for row in rows) if item is not None]
        return {"binding": binding, "course": course, "proposals": proposals}

    def get_proposal(self, proposal_id: str) -> tuple[CourseProposal, dict[str, Any]] | None:
        with self._read() as conn:
            return CourseRepository(conn).get_proposal(proposal_id)

    def _course_path(self, conn: sqlite3.Connection, course_id: str) -> str:
        return CourseRepository(conn)._course_path(course_id)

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
        """Persist first-turn matching, without migrating any previous turn."""
        now = time.time()
        with self._write() as conn:
            binding = self._open_binding(conn, session_id)
            existing = self._turn_commit(conn, session_id, turn_id, binding)
            if existing is not None:
                return existing
            raced = False
            if draft is not None:
                if binding is None:
                    binding_id = self.new_id("bind")
                    CourseRepository(conn).course_commit_turn_insert_session_courses(
                        (
                            binding_id,
                            session_id,
                            draft.course_id,
                            draft.state,
                            draft.source,
                            1 if draft.confirmed else 0,
                            turn_id,
                            now,
                            now if draft.state == "bound" else None,
                        )
                    )
                    binding = self._open_binding(conn, session_id)
                else:
                    raced = True
                    logger.info(
                        "course binding for session %s was opened concurrently; keeping it",
                        session_id,
                    )
            course_id = (
                binding.course_id if binding is not None and binding.state == "bound" else ""
            )
            path_id = self._course_path(conn, course_id) if course_id else ""
            if binding is not None and binding.state == "declined":
                # Backstop: a turn admitted just before an unbind must not keep the old path's membership
                # or lease; a declined conversation is on no path.
                PathRepository(conn).course_commit_turn_delete_path_sessions((session_id,))
            TeachingRepository(conn).course_commit_turn_insert_turn_records(
                (
                    session_id,
                    turn_id,
                    binding.binding_id if binding is not None else "",
                    course_id,
                    path_id,
                    str(mode or ""),
                    now,
                )
            )
            stored: CourseProposal | None = None
            if proposal is not None and not raced and binding is not None:
                stored = proposal.model_copy(
                    update={"binding_id": binding.binding_id, "turn_id": turn_id}
                )
                self._insert_proposal(conn, stored, jev or {}, now)
            if path_id and self.path_id_for_session(session_id) != path_id:
                self.bind_session(path_id, session_id)
        return TurnCommit(
            binding=binding,
            course_id=course_id,
            path_id=path_id,
            proposal=stored,
            raced=raced,
        )

    def existing_turn_commit(self, *, session_id: str, turn_id: str) -> TurnCommit | None:
        """The first-turn result already committed for ``turn_id``, or None."""
        with self._read() as conn:
            return self._turn_commit(
                conn, session_id, turn_id, self._open_binding(conn, session_id)
            )

    def _turn_commit(
        self,
        conn: sqlite3.Connection,
        session_id: str,
        turn_id: str,
        binding: CourseBinding | None,
    ) -> TurnCommit | None:
        record = (
            TeachingRepository(conn)
            .course_commit_turn_select_turn_records((turn_id, session_id))
            .fetchone()
        )
        if record is None:
            return None
        row = (
            CourseRepository(conn)
            .course_commit_turn_select_turn_proposal((turn_id, session_id))
            .fetchone()
        )
        return TurnCommit(
            binding=binding,
            course_id=str(record["course_id"] or ""),
            path_id=str(record["path_id"] or ""),
            proposal=self._proposal(row) if row is not None else None,
        )

    def _insert_proposal(
        self, conn: sqlite3.Connection, proposal: CourseProposal, jev: dict[str, Any], now: float
    ) -> None:
        return CourseRepository(conn)._insert_proposal(proposal, jev, now)

    def record_shift(self, proposal: CourseProposal, jev: dict[str, Any]) -> CourseProposal:
        with self._write() as conn:
            return CourseRepository(conn).record_shift(proposal, jev)

    def set_proposal_suggestion(
        self, proposal_id: str, *, name: str = "", discipline: str = ""
    ) -> None:
        with self._write() as conn:
            return CourseRepository(conn).set_proposal_suggestion(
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
        with self._read(busy_timeout_ms=busy_timeout_ms) as conn:
            row = (
                TeachingRepository(conn)
                .course_books_for_turn_select_turn_records((str(turn_id),))
                .fetchone()
            )
            if row is not None:
                course_id = str(row["course_id"] or "")
            elif session_id:
                binding = self._open_binding(conn, session_id)
                course_id = (
                    binding.course_id if binding is not None and binding.state == "bound" else ""
                )
            else:
                course_id = ""
            if not course_id:
                return []
            course = self._course(
                conn,
                CourseRepository(conn)
                .course_books_for_turn_select_courses((course_id,))
                .fetchone(),
            )
        return list(course.books) if course is not None else []

    def turn_for_message(self, session_id: str, message_id: Any) -> str:
        """The teaching turn that produced an assistant message (set on done), or ``""``."""
        with self._read() as conn:
            row = (
                TeachingRepository(conn)
                .course_turn_for_message_select_turn_records((str(session_id), str(message_id)))
                .fetchone()
            )
        return str(row["turn_id"]) if row is not None else ""

    def has_dismissed_shift(self, binding_id: str, course_id: str) -> bool:
        with self._read() as conn:
            return CourseRepository(conn).has_dismissed_shift(binding_id, course_id)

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
        message_ids = [str(value) for value in message_ids if str(value)]
        turn_ids = [str(value) for value in turn_ids if str(value)]
        if not message_ids and not turn_ids:
            return []
        with self._write() as conn:
            return LearningApplication.apply_supersession(
                conn,
                user_id=self.scope.user_id,
                workspace_id=self.scope.workspace_id,
                session_id=session_id,
                turn_id=by_turn_id,
                abandoned_message_ids=message_ids,
                abandoned_turn_ids=turn_ids,
            )

    def finish_turn(self, turn_id: str, *, status: str = "", message_id: str = "") -> None:
        """Close a turn record: message id on done, failed/cancelled status, and ``finished_at``.

        A turn that ends failed or cancelled while still active voids its AI-derived
        events in the same transaction.
        """
        terminal = status if status in {"failed", "cancelled"} else ""
        with self._write() as conn:
            if terminal:
                row = (
                    TeachingRepository(conn)
                    .course_finish_turn_select_turn_records((turn_id,))
                    .fetchone()
                )
                if row is not None and row["status"] == "active":
                    LearningApplication.void_failed_turn(
                        conn,
                        turn_id=turn_id,
                        status=terminal,
                        user_id=self.scope.user_id,
                        workspace_id=self.scope.workspace_id,
                    )
            TeachingRepository(conn).course_finish_turn_update_turn_records(
                (time.time(), message_id, message_id, terminal, terminal, turn_id)
            )
        if message_id and not terminal:
            self.schedule_turn_learning_jobs(turn_id, schedule_traits=True)

    def _active_course(self, conn: sqlite3.Connection, course_id: str) -> Course:
        course = self._course(
            conn,
            CourseRepository(conn)
            .course_active_course_select_courses((str(course_id or ""),))
            .fetchone(),
        )
        if course is None or course.status != "active":
            raise CourseNotFoundError(f"no active course {course_id!r}")
        return course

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
        return CourseRepository(conn)._settle_proposals(
            binding_id, proposal_id, status=status, kinds=kinds, now=now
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
        CourseRepository(conn).course_bind_existing_update_session_courses(
            (course_id, source, now, binding.binding_id)
        )
        cursor = TeachingRepository(conn).course_bind_existing_update_turn_records(
            (course_id, path_id, binding.binding_id)
        )
        LearningApplication.backfill_binding(
            conn, binding_id=binding.binding_id, course_id=course_id, path_id=path_id
        )
        return int(cursor.rowcount or 0)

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
        binding = self._open_binding(conn, session_id)
        if binding is not None and binding.state == "bound":
            raise ModeNotApplicableError(
                "the conversation is already bound; use mode correct or switch"
            )
        if binding is None:
            binding_id = self.new_id("bind")
            CourseRepository(conn).course_resolve_in_insert_session_courses(
                (binding_id, session_id, course_id, source, now, now)
            )
            cursor = TeachingRepository(conn).course_resolve_in_update_turn_records(
                (binding_id, course_id, path_id, session_id)
            )
            backfilled = int(cursor.rowcount or 0)
            LearningApplication.adopt_unbound(
                conn,
                session_id=session_id,
                binding_id=binding_id,
                course_id=course_id,
                path_id=path_id,
            )
        else:
            backfilled = self._bind_existing(
                conn, binding, course_id, path_id, source=source, now=now
            )
        bound = self._open_binding(conn, session_id)
        assert bound is not None
        self._settle_proposals(
            conn,
            bound.binding_id,
            proposal_id,
            status="accepted",
            kinds=("candidates", "create", "upgrade", "attach_notice"),
            now=now,
        )
        return BindingChange(binding=bound, backfilled_rows=backfilled, path_id=path_id)

    def resolve(
        self, session_id: str, course_id: str, *, source: str = "user_pick", proposal_id: str = ""
    ) -> BindingChange:
        now = time.time()
        with self._write() as conn:
            course = self._active_course(conn, course_id)
            return self._resolve_in(
                conn,
                session_id,
                course.course_id,
                course.path_id,
                source=source,
                proposal_id=proposal_id,
                now=now,
            )

    def correct(self, session_id: str, course_id: str, *, proposal_id: str = "") -> BindingChange:
        """Re-key the current bound binding and all its turn records; evidence stays."""
        now = time.time()
        with self._write() as conn:
            course = self._active_course(conn, course_id)
            binding = self._open_binding(conn, session_id)
            if binding is None or binding.state != "bound":
                raise ModeNotApplicableError(
                    "only a bound conversation can be corrected; use mode resolve"
                )
            old_path = self._course_path(conn, binding.course_id)
            CourseRepository(conn).course_correct_update_session_courses(
                (course.course_id, now, binding.binding_id)
            )
            cursor = TeachingRepository(conn).course_correct_update_turn_records(
                (course.course_id, course.path_id, binding.binding_id)
            )
            # Teaching rows follow the binding; mastery evidence does not move.
            LearningApplication.rekey_binding(
                conn, binding_id=binding.binding_id, course_id=course.course_id
            )
            left = 0
            if old_path and old_path != course.path_id:
                left = int(
                    PathRepository(conn)
                    .course_correct_select_learning_evidence((old_path, session_id))
                    .fetchone()["n"]
                )
            self._settle_proposals(
                conn, binding.binding_id, proposal_id, status="accepted", kinds=("shift",), now=now
            )
            # Cards that still name the previous course must not come back on reload.
            CourseRepository(conn).course_correct_update_course_proposals((now, binding.binding_id))
            updated = self._open_binding(conn, session_id)
            assert updated is not None
            return BindingChange(
                binding=updated,
                backfilled_rows=int(cursor.rowcount or 0),
                mastery_rows_left_on_previous_path=left,
                path_id=course.path_id,
            )

    def switch(self, session_id: str, course_id: str, *, proposal_id: str = "") -> BindingChange:
        """End the current binding and open a new one from the next turn; history keeps the old course."""
        now = time.time()
        with self._write() as conn:
            course = self._active_course(conn, course_id)
            binding = self._open_binding(conn, session_id)
            if binding is None or binding.state != "bound":
                raise ModeNotApplicableError(
                    "only a bound conversation can switch; use mode resolve"
                )
            if binding.course_id == course.course_id:
                raise ModeNotApplicableError("the conversation is already on this course")
            CourseRepository(conn).course_switch_update_session_courses((now, binding.binding_id))
            if proposal_id:
                CourseRepository(conn).course_switch_update_course_proposals_2((now, proposal_id))
            CourseRepository(conn).course_switch_update_course_proposals((now, session_id))
            new_id = self.new_id("bind")
            CourseRepository(conn).course_switch_insert_session_courses(
                (new_id, session_id, course.course_id, now, now)
            )
            updated = self._open_binding(conn, session_id)
            assert updated is not None
            return BindingChange(binding=updated, path_id=course.path_id)

    def decline(self, session_id: str, *, proposal_id: str = "") -> CourseBinding:
        """'不归入课程': the binding becomes declined and is not prompted again in this chat."""
        now = time.time()
        with self._write() as conn:
            binding = self._open_binding(conn, session_id)
            if binding is not None and binding.state == "bound":
                raise ModeNotApplicableError(
                    "a bound conversation cannot decline; switch or correct it"
                )
            if binding is None:
                CourseRepository(conn).course_decline_insert_session_courses(
                    (self.new_id("bind"), session_id, now)
                )
            else:
                CourseRepository(conn).course_decline_update_session_courses(
                    (now, binding.binding_id)
                )
            declined = self._open_binding(conn, session_id)
            assert declined is not None
            if proposal_id:
                CourseRepository(conn).course_decline_update_course_proposals_2((now, proposal_id))
            CourseRepository(conn).course_decline_update_course_proposals(
                (now, declined.binding_id)
            )
            return declined

    def unbind(self, session_id: str) -> BindingRemoval:
        """ "移出课程": take a bound conversation out of its course; idempotent.

        The bound binding ends (history keeps the course) and a declined one takes its place, so the
        next turn runs unbound without re-matching. The conversation also leaves its course
        path's membership and holds no lease. Turn records, teaching events, attempts and mastery
        evidence stay where they were recorded. A conversation that is not bound (no binding, pending
        or declined) is left as it is: for a pending one this is a deliberate no-op.
        """
        now = time.time()
        with self._write() as conn:
            binding = self._open_binding(conn, session_id)
            if binding is None or binding.state != "bound":
                return BindingRemoval(binding=binding)
            CourseRepository(conn).course_unbind_update_session_courses((now, binding.binding_id))
            CourseRepository(conn).course_unbind_insert_session_courses(
                (self.new_id("bind"), session_id, now, now)
            )
            # Cards about the old course must not come back on reload.
            CourseRepository(conn).course_unbind_update_course_proposals((now, session_id))
            PathRepository(conn).course_unbind_delete_path_sessions((session_id,))
            current = self._open_binding(conn, session_id)
        return BindingRemoval(binding=current, changed=True, previous_course_id=binding.course_id)

    def dismiss(self, session_id: str, proposal_id: str) -> CourseProposal:
        with self._write() as conn:
            return CourseRepository(conn).dismiss(session_id, proposal_id)


class _TeachingOperations:
    def register_turn_record_refs(
        self, *, user_id: str, session_id: str, turn_id: str, entries: Iterable[TurnRecordRef],
        expires_at: float, now: float,
    ) -> None:
        """Replace the issued whitelist and purge expired pointers atomically."""
        from deeptutor.learning.turn_record_repository import TurnRecordRepository

        self._db.ensure_initialized()
        with self._db.transaction() as conn:
            repository = TurnRecordRepository(conn)
            repository.purge_expired(now=now)
            repository.replace(
                user_id=user_id, session_id=session_id, turn_id=turn_id,
                entries=entries, expires_at=expires_at, now=now,
            )

    DT_SCHEMA = LearningDataVocabulary.ENVELOPE_SCHEMA

    DELETED_BY = "deleted"

    EXPOSURE_KINDS = LearningDataVocabulary.EXPOSURE_KINDS

    def learning_job_progress(self, path_id: str) -> LearningProgress | None:
        """Read a course or this student's hidden path for internal learning jobs."""
        progress = self.load(path_id)
        if progress is not None:
            return progress
        with self._read() as conn:
            owned = conn.execute(
                "SELECT 1 FROM mastery_off_course_paths "
                "WHERE user_id=? AND workspace_id=? AND path_id=?",
                (self.scope.user_id, self.scope.workspace_id, path_id),
            ).fetchone()
            return PathRepository(conn).load(path_id, project=False) if owned else None

    def pending_off_course(self, path_id: str) -> list[dict[str, Any]]:
        with self._read() as conn:
            return TeachingRepository(conn).pending_off_course(
                path_id, user_id=self.scope.user_id, workspace_id=self.scope.workspace_id
            )

    def skip_off_course(self, item: dict[str, Any]) -> None:
        from deeptutor.learning.objective_conditions import ObjectiveConditions

        if not ObjectiveConditions.enabled():
            return
        with self._write() as conn:
            TeachingRepository(conn).skip_off_course(
                user_id=self.scope.user_id,
                workspace_id=self.scope.workspace_id,
                session_id=item["session_id"],
                turn_id=item["turn_id"],
                no_course=item["course_id"] is None,
            )

    def off_course_candidates(self, path_id: str) -> list[dict[str, str]]:
        from deeptutor.learning.objective_conditions import ObjectiveConditions

        if not ObjectiveConditions.enabled():
            return []
        with self._read() as conn:
            progress = PathRepository(conn).load(path_id, project=False)
            if progress is None or not progress.off_course:
                return []
            recent = TeachingRepository(conn).off_course_candidates(
                user_id=self.scope.user_id, workspace_id=self.scope.workspace_id, path_id=path_id
            )
            updated = {row["kp_id"]: row["updated_at"] for row in recent}
            result = []
            for module in progress.modules:
                for point in module.knowledge_points:
                    result.append(
                        {
                            "id": point.id,
                            "name": point.name,
                            "scope": point.learning_objective or "",
                            "updated_at": str(updated.get(point.id, 0)),
                        }
                    )
            return sorted(result, key=lambda item: float(item["updated_at"]), reverse=True)

    def finish_off_course(
        self, item: dict[str, Any], *, point_name: str, point_scope: str
    ) -> tuple[str, str, str | None] | None:
        """Append the temporary-point record and finish its source task atomically."""
        from uuid import uuid4

        from deeptutor.learning.condition_store import ConditionRecordStore
        from deeptutor.learning.models import KnowledgePoint, LearningModule
        from deeptutor.learning.objective_conditions import ObjectiveConditions

        if not ObjectiveConditions.enabled():
            return None
        now = time.time()
        with self._write() as conn:
            repository = TeachingRepository(conn)
            queue = repository.off_course_task(
                user_id=self.scope.user_id,
                workspace_id=self.scope.workspace_id,
                session_id=item["session_id"],
                turn_id=item["turn_id"],
                no_course=item["course_id"] is None,
            )
            if queue is None:
                return None
            turn = TeachingRepository(conn).point_turn_context(item["session_id"], item["turn_id"])
            if (
                turn is None
                or turn["status"] != "active"
                # Course resolution can backfill the turn after an unbound task was queued.
                # The queue, not the mutable turn projection, owns its original identity.
                or (queue["course_id"] is not None and turn["course_id"] != queue["course_id"])
                or repository.point_revoked(
                    self.scope.user_id,
                    self.scope.workspace_id,
                    item["session_id"],
                    item["turn_id"],
                    str(turn["message_id"] or ""),
                )
            ):
                return None
            progress = PathRepository(conn).load(queue["path_id"], project=False)
            if progress is None or not progress.off_course:
                return None
            point = next(
                (
                    point
                    for module in progress.modules
                    for point in module.knowledge_points
                    if point.id == item.get("kp_id")
                ),
                None,
            )
            if point is None:
                point = KnowledgePoint(
                    id=f"off-course-{uuid4().hex}",
                    name=point_name,
                    type="concept",
                    module_id="off-course-records",
                    learning_objective=point_scope,
                )
                module = next(
                    (module for module in progress.modules if module.id == point.module_id),
                    None,
                )
                if module is None:
                    module = LearningModule(
                        id=point.module_id, name="课外记录", order=len(progress.modules)
                    )
                    progress.modules.append(module)
                module.knowledge_points.append(point)
            point_id = point.id
            progress.current_module_id = ""
            progress.current_kp_index = 0
            PathRepository(conn).save(progress, expected_revision=progress.version, now=now)
            message_row = TeachingRepository(conn).point_turn_context(
                item["session_id"], item["turn_id"]
            )
            repository.append_point(
                entry_key=f"off-course:{item['session_id']}:{item['turn_id']}",
                user_id=self.scope.user_id,
                workspace_id=self.scope.workspace_id,
                course_id=queue["course_id"],
                path_id=queue["path_id"],
                kp_id=point_id,
                entry_type="teaching_turn",
                session_id=item["session_id"],
                turn_id=item["turn_id"],
                message_id=message_row["message_id"],
                source_event_id=None,
                source_ref=str(queue["turn_id"]),
                relation="qa",
                coverage="partial",
                learner_said=item["student_message"],
                taught=item["tutor_reply"],
                origin="native",
                occurred_at=float(message_row["created_at"]),
                created_at=now,
            )
            version_row = next(
                point
                for module in progress.modules
                for point in module.knowledge_points
                if point.id == point_id
            )
            repository.finish_off_course(
                user_id=self.scope.user_id,
                workspace_id=self.scope.workspace_id,
                session_id=item["session_id"],
                turn_id=item["turn_id"],
                kp_id=point_id,
                no_course=item["course_id"] is None,
            )
            if ObjectiveConditions.enabled():
                ConditionRecordStore(self._database, scope=self.scope).enqueue_in(
                    conn,
                    path_id=queue["path_id"],
                    session_id=item["session_id"],
                    turn_id=item["turn_id"],
                    turn_at=float(message_row["created_at"]),
                    points={point_id: version_row.objective_conditions_version},
                )
            return queue["path_id"], point_id, version_row.objective_conditions_version

    @staticmethod
    def turn_keys(
        conn: sqlite3.Connection,
        session_id: str,
        turn_id: str,
        *,
        fallback_binding_id: str = "",
        fallback_path_id: str = "",
        fallback_course_id: str = "",
    ) -> TurnKeys:
        return TeachingRepository(conn).turn_keys(
            session_id,
            turn_id,
            fallback_binding_id=fallback_binding_id,
            fallback_path_id=fallback_path_id,
            fallback_course_id=fallback_course_id,
        )

    @staticmethod
    def outline_kp_ids(conn: sqlite3.Connection, path_id: str) -> frozenset[str] | None:
        return TeachingRepository(conn).outline_kp_ids(path_id)

    def ingest(self, request: IngestRequest) -> IngestResult:
        """Write one turn's batch: retried once, then recorded as ``failed`` (never raises on write errors)."""
        last: BaseException | None = None
        for _attempt in range(2):
            try:
                return self._ingest_attempt(request)
            except Exception as exc:  # noqa: BLE001 - any failure (sqlite, overflow, recursion) is recorded
                last = exc
        error = f"write_failed:{type(last).__name__}" if last is not None else "write_failed"
        logger.warning(
            "learning ingest for turn %s failed after a retry: %s", request.turn_id, last
        )
        rejected = len(request.events) + request.overflow + request.late
        try:
            with self._write() as conn:
                self._mark_turn(
                    conn, request.turn_id, status="failed", error=error, rejected=rejected
                )
        except Exception:  # noqa: BLE001 - e.g. a read-only database: only the log is left
            logger.warning(
                "ingest status for turn %s could not be recorded", request.turn_id, exc_info=True
            )
        return IngestResult(status="failed", rejected_count=rejected, error=error)

    def _ingest_once(self, request: IngestRequest) -> IngestResult:
        from deeptutor.learning.condition_store import ConditionRecordStore
        from deeptutor.learning.learning_data import apply_turn_focus
        from deeptutor.learning.objective_conditions import ObjectiveConditions
        from deeptutor.learning.trait_store import TraitPendingTurns

        taught_points: dict[str, str | None] = {}
        trait_pending = False
        with self._write() as conn:
            if (request.user_id, request.workspace_id) != (
                self.scope.user_id,
                self.scope.workspace_id,
            ):
                return IngestResult(
                    status="failed", rejected_count=len(request.events), error="scope_mismatch"
                )
            if request.events and not TeachingRepository(conn).point_revoked(
                request.user_id,
                request.workspace_id,
                request.session_id,
                request.turn_id,
                request.message_id,
            ):
                self._project_turn_record(
                    conn,
                    request.session_id,
                    request.turn_id,
                    {
                        "binding_id": request.fallback_binding_id,
                        "course_id": request.course_id,
                        "path_id": request.fallback_path_id,
                    },
                )
            keys = self.turn_keys(
                conn,
                request.session_id,
                request.turn_id,
                fallback_binding_id=request.fallback_binding_id,
                fallback_path_id=request.fallback_path_id,
                fallback_course_id=request.course_id,
            )
            # Re-apply the turn-start supersession (idempotent) in case its transaction was lost.
            self.apply_supersession(
                conn,
                user_id=request.user_id,
                workspace_id=request.workspace_id,
                session_id=keys.session_id,
                turn_id=request.turn_id,
                superseded_turn_id=request.superseded_turn_id,
                abandoned_message_ids=request.abandoned_message_ids,
                abandoned_turn_ids=request.abandoned_turn_ids,
            )
            everything = len(request.events) + request.overflow + request.late
            batch = LearningEventValidator(
                request, self.outline_kp_ids(conn, keys.path_id)
            ).validate()
            # An answer the learner saw stays seen, whatever happens to the turn afterwards.
            if not batch.error:
                self.record_answer_exposures(conn, request, keys, batch.rows)
            if request.outcome != "done":
                # A failed or cancelled turn commits no AI-derived event.
                error = "turn_cancelled" if request.outcome == "cancelled" else "turn_failed"
                self._mark_turn(
                    conn, request.turn_id, status="none", error=error, rejected=everything
                )
                return IngestResult(status="none", rejected_count=everything, error=error)
            if keys.recorded and keys.status != "active":
                # A superseded, failed or cancelled turn takes no new live rows.
                if not everything:
                    return IngestResult(status="none")
                self._mark_turn(
                    conn,
                    request.turn_id,
                    status="failed",
                    error="turn_not_active",
                    rejected=everything,
                )
                return IngestResult(
                    status="failed", rejected_count=everything, error="turn_not_active"
                )
            if batch.error:
                self._mark_turn(
                    conn,
                    request.turn_id,
                    status="failed",
                    error=batch.error,
                    rejected=batch.rejected,
                )
                logger.warning(
                    "learning_event batch of turn %s rejected: %s", request.turn_id, batch.error
                )
                return IngestResult(
                    status="failed", rejected_count=batch.rejected, error=batch.error
                )
            now = time.time()
            fresh: set[int] = set()
            point_repo = TeachingRepository(conn)
            focus_acceptance: dict[int, str] = {}
            message_row = point_repo.point_turn_context(request.session_id, request.turn_id)
            message = request.message_id or (
                str(message_row["message_id"] or "") if message_row else ""
            )
            if point_repo.point_revoked(
                request.user_id, request.workspace_id, request.session_id, request.turn_id, message
            ):
                return IngestResult(
                    status="failed", rejected_count=everything, error="turn_revoked"
                )
            retained = []
            for row in batch.rows:
                if row["event_type"] == "turn_focus":
                    no_course_focus = (
                        not request.course_id and not keys.course_id and not keys.path_id
                    )
                    if (
                        not keys.recorded
                        or message_row is None
                        or (not no_course_focus and (not keys.course_id or not keys.path_id))
                        or keys.course_id != request.course_id
                        or (
                            not no_course_focus
                            and message_row["course_user_id"] not in ("", request.user_id)
                        )
                    ):
                        batch.rejected += 1
                        continue
                    acceptance = point_repo.accept_point_focus(request, row, now, message)
                    focus_acceptance[row["seq"]] = acceptance
                    if acceptance in ("conflict", "revoked"):
                        batch.rejected += 1
                        continue
                retained.append(row)
            batch.rows = retained
            for row in batch.rows:
                cursor = TeachingRepository(conn).teaching_ingest_once_insert_events(
                    (
                        f"tm:{request.turn_id}:{row['seq']}",
                        row["schema"],
                        request.user_id,
                        request.workspace_id,
                        keys.course_id,
                        keys.path_id,
                        keys.binding_id,
                        keys.session_id,
                        request.turn_id,
                        row["seq"],
                        row["kp_id"],
                        row["phase"],
                        row["move"],
                        row["move_subtype"],
                        row["move_vocab_version"],
                        row["event_type"],
                        row["payload_json"],
                        row["validator_failures_json"],
                        row["template_fallback"],
                        row["created_at"] if row["created_at"] is not None else now,
                        now,
                    )
                )
                if cursor.rowcount:
                    fresh.add(row["seq"])
            # Notation lives inside the same transaction as the event that introduced it.
            # A replayed event (its ``tm_events`` row already existed) changes nothing.
            drops = self._write_notation(
                conn,
                keys,
                [write for write in batch.notation if write.seq in fresh],
                now=now,
            )
            # The turn's focus advances the cursor and the taught marks in this same transaction.
            # Only freshly inserted rows project: a replayed event (same turn id and seq) changes nothing.
            for row in batch.rows:
                if (
                    row["event_type"] == "turn_focus"
                    and focus_acceptance.get(row["seq"]) == "accepted"
                ):
                    payload = json.loads(row["payload_json"] or "{}")
                    if (
                        ObjectiveConditions.enabled()
                        and row["schema"] == "tm.learning_event.v5"
                        and row["kp_id"] is None
                        and payload["points"] == []
                        and payload["navigation"] == "none"
                    ):
                        hidden_path = PathRepository(conn).ensure_off_course(
                            user_id=request.user_id,
                            workspace_id=request.workspace_id,
                            now=now,
                        )
                        point_repo.enqueue_off_course(
                            user_id=request.user_id,
                            workspace_id=request.workspace_id,
                            session_id=keys.session_id,
                            turn_id=request.turn_id,
                            course_id=keys.course_id,
                            source_path_id=keys.path_id,
                            path_id=hidden_path,
                            now=now,
                        )
                        trait_pending |= TraitPendingTurns(
                            self._database, user_id=request.user_id
                        ).enqueue_in(
                            conn,
                            session_id=keys.session_id,
                            turn_id=request.turn_id,
                            turn_at=request.occurred_at
                            if request.occurred_at is not None
                            else float(message_row["created_at"]),
                        )
                    if not keys.course_id:
                        # A hidden record never supplies a course cursor or navigation fact.
                        continue
                    outline = self.outline_kp_ids(conn, keys.path_id) or frozenset()
                    changed = False
                    occurred = (
                        request.occurred_at
                        if request.occurred_at is not None
                        else float(message_row["created_at"])
                    )
                    for point in payload["points"]:
                        if point["kp_id"] not in outline:
                            continue
                        taught_points[point["kp_id"]] = None
                        changed |= point_repo.append_point(
                            entry_key=f"tm:{request.turn_id}:{point['kp_id']}",
                            user_id=request.user_id,
                            workspace_id=request.workspace_id,
                            course_id=keys.course_id,
                            path_id=keys.path_id,
                            kp_id=point["kp_id"],
                            entry_type="teaching_turn",
                            session_id=keys.session_id,
                            turn_id=request.turn_id,
                            message_id=message or None,
                            source_event_id=f"tm:{request.turn_id}:{row['seq']}",
                            source_ref=request.turn_id,
                            relation=point["relation"],
                            coverage=point["coverage"],
                            learner_said=point["learner_said"],
                            taught=point["taught"],
                            origin="tm_v3",
                            occurred_at=occurred,
                            delivered_at=request.delivered_at,
                            delivery_ref_json=json.dumps(request.delivery_ref)
                            if request.delivery_ref
                            else None,
                            created_at=now,
                            reported_at=row["created_at"],
                        )
                    apply_turn_focus(
                        conn,
                        user_id=request.user_id,
                        workspace_id=request.workspace_id,
                        path_id=keys.path_id,
                        session_id=keys.session_id,
                        turn_id=request.turn_id,
                        points=payload["points"],
                        navigation=payload["navigation"],
                        changed=changed,
                        now=now,
                    )
            rejected = batch.rejected + drops
            written = self._tm_rows(conn, request.turn_id)
            error = ""
            if not batch.rows and rejected:
                status, error = "failed", "all_rejected"
            elif rejected:
                status = "partial"
            elif batch.rows:
                status = "ok"
            else:
                status = "none"
            self._mark_turn(
                conn, request.turn_id, status=status, error=error, rejected=rejected, events=written
            )
            if taught_points and ObjectiveConditions.enabled():
                outline = PathRepository(conn).load(keys.path_id, project=False)
                taught_points = {
                    point.id: point.objective_conditions_version
                    for module in outline.modules
                    for point in module.knowledge_points
                    if point.id in taught_points
                }
                ConditionRecordStore(self._database, scope=self.scope).enqueue_in(
                    conn,
                    path_id=keys.path_id,
                    session_id=keys.session_id,
                    turn_id=request.turn_id,
                    turn_at=occurred,
                    points=taught_points,
                )
                trait_pending |= TraitPendingTurns(
                    self._database, user_id=request.user_id
                ).enqueue_in(
                    conn,
                    session_id=keys.session_id,
                    turn_id=request.turn_id,
                    turn_at=occurred,
                )
            result = IngestResult(
                status=status, events_count=written, rejected_count=rejected, error=error
            )
        # Streaming ingest precedes answer persistence. The turn owner's finish hook
        # schedules new work; a later ingest replay can wake already persisted turns.
        if message_row is not None and message_row["finished_at"]:
            self.schedule_turn_learning_jobs(request.turn_id, schedule_traits=trait_pending)
        return result

    def schedule_turn_learning_jobs(self, turn_id: str, *, schedule_traits: bool = False) -> None:
        """Wake durable work only after the session owner has saved the answer."""
        from deeptutor.learning.objective_conditions import ObjectiveConditions

        if not ObjectiveConditions.enabled():
            return
        try:
            with self._read() as conn:
                repository = TeachingRepository(conn)
                session_id = repository.point_turn_session(turn_id)
                if session_id is None:
                    return
                paths = repository.pending_learning_paths(
                    turn_id, user_id=self.scope.user_id, workspace_id=self.scope.workspace_id
                )
        except Exception:
            logger.warning("Could not read pending learning jobs", exc_info=True)
            return
        try:
            from deeptutor.learning.condition_jobs import ConditionJobs

            for path_id, off_course_path in paths:
                ConditionJobs.shared().submit(
                    self._root,
                    f"{self.scope.user_id}:{self.scope.workspace_id}:{path_id}",
                    lambda path_id=path_id, off_course_path=off_course_path: (
                        self._drain_learning_jobs(path_id, off_course_path)
                    ),
                    coalesce=True,
                )
        except Exception:
            logger.warning("Could not schedule learning objective conditions", exc_info=True)
        try:
            from deeptutor.learning.trait_summary_jobs import TraitSummaryJobs

            if schedule_traits and ObjectiveConditions.enabled():
                ConditionJobs.shared().submit(
                    self._root,
                    f"trait:{self.scope.user_id}",
                    lambda: TraitSummaryJobs(self._database).drain(self.scope.user_id, session_id),
                )
        except Exception:
            logger.warning("Could not schedule learning trait summary", exc_info=True)

    async def _drain_learning_jobs(self, path_id: str, off_course_path: str) -> None:
        from deeptutor.learning.judgement_jobs import JudgementJobs
        from deeptutor.learning.objective_conditions import ObjectiveConditions
        from deeptutor.learning.off_course import OffCourseRecognition

        if off_course_path and ObjectiveConditions.enabled():
            await OffCourseRecognition(self).drain(off_course_path)
        if path_id and ObjectiveConditions.enabled():
            await JudgementJobs(self).drain(path_id)

    async def _write_point_conditions(
        self,
        path_id: str,
        kp_id: str,
        expected_version: str | None,
        *,
        course_name: str | None = None,
        chapter: str | None = None,
        prerequisites: Iterable[str] | None = None,
        course_goal: str | None = None,
    ) -> None:
        from deeptutor.learning.objective_conditions import ObjectiveConditions

        if not ObjectiveConditions.enabled():
            return
        progress = self.learning_job_progress(path_id)
        if progress is None:
            return
        location = next(
            (
                (module, point)
                for module in progress.modules
                for point in module.knowledge_points
                if point.id == kp_id
            ),
            None,
        )
        if location is None:
            return
        module, point = location
        if point.objective_conditions_version != expected_version:
            return
        if point.objective_conditions and point.objective_conditions_status != "needs_rewrite":
            return
        version = point.objective_conditions_version
        course = self.course_for_path(path_id)
        topic = self.get_topic(path_id, progress=progress)
        names = {p.id: p.name for m in progress.modules for p in m.knowledge_points}
        outcome = await ObjectiveConditions.write(
            point,
            course_name=(
                course_name
                if course_name is not None
                else course.canonical_name
                if course
                else progress.name
            ),
            chapter=chapter if chapter is not None else module.name,
            prerequisites=(
                list(prerequisites)
                if prerequisites is not None
                else [names[p] for p in point.prerequisite_ids if p in names]
            ),
            course_goal=(
                course_goal if course_goal is not None else topic.metadata.goal if topic else ""
            ),
        )
        if outcome not in ("ok", "needs_rewrite") or not ObjectiveConditions.enabled():
            return
        # Re-read inside the write transaction: a rewrite or deletion invalidates the result.
        with self._write() as conn:
            current = PathRepository(conn).load(
                path_id,
                project=False,
                user_id=self._point_owner_id(conn, path_id=path_id),
                workspace_id=self.scope.workspace_id,
            )
            if current is None:
                return
            target = next(
                (p for m in current.modules for p in m.knowledge_points if p.id == kp_id), None
            )
            if target is None or target.objective_conditions_version != version:
                return
            first_conditions = target.objective_conditions_status != "ok"
            target.objective_conditions = point.objective_conditions
            target.objective_conditions_status = point.objective_conditions_status
            target.objective_conditions_version = point.objective_conditions_version
            revision, reason = PathRepository(conn).save_with_event(
                current, expected_revision=current.version, now=time.time()
            )
            RecordCleanup(conn).prune_sources(user_id=self.scope.user_id, path_id=path_id)
            self._write_local.signals.append((path_id, revision, reason))
            if first_conditions and outcome == "ok":
                self._enqueue_condition_similarity(
                    conn, path_id, kp_id, point.objective_conditions_version or "", "written"
                )
        self._schedule_condition_similarity()

    def _enqueue_condition_similarity(
        self,
        conn: sqlite3.Connection,
        path_id: str,
        kp_id: str,
        version: str,
        kind: Literal["written", "evidence"],
        numbers: set[str] | None = None,
    ) -> None:
        from deeptutor.learning.condition_similarity_repository import ConditionSimilarityRepository
        from deeptutor.learning.objective_conditions import ObjectiveConditions

        if not ObjectiveConditions.enabled() or self.scope.workspace_id:
            return
        # Optional context must not roll back committed learning or condition definitions.
        conn.execute("SAVEPOINT condition_similarity")
        try:
            ConditionSimilarityRepository(conn).enqueue(
                user_id=self.scope.user_id,
                path_id=path_id,
                kp_id=kp_id,
                version=version,
                kind=kind,
                numbers=numbers,
            )
        except Exception:
            conn.execute("ROLLBACK TO condition_similarity")
            logger.warning("Could not enqueue condition similarity", exc_info=True)
        finally:
            conn.execute("RELEASE condition_similarity")

    @contextmanager
    def condition_evidence_transaction(
        self, path_id: str, kp_id: str, version: str
    ) -> Iterator[sqlite3.Connection]:
        """Detect first evidence and register pairs in the evidence write transaction."""
        from deeptutor.learning.condition_similarity_repository import ConditionSimilarityRepository
        from deeptutor.learning.objective_conditions import ObjectiveConditions

        numbers: set[str] = set()
        with self._write() as conn:
            before = None
            repository = ConditionSimilarityRepository(conn)
            if ObjectiveConditions.enabled() and not self.scope.workspace_id:
                try:
                    repository.discard_stale(self.scope.user_id)
                    before = repository.evidenced_numbers(
                        self.scope.user_id, path_id, kp_id, version
                    )
                except Exception:
                    logger.warning("Could not read first condition evidence", exc_info=True)
            yield conn
            if before is not None:
                try:
                    numbers = (
                        repository.evidenced_numbers(self.scope.user_id, path_id, kp_id, version)
                        - before
                    )
                    if numbers:
                        self._enqueue_condition_similarity(
                            conn, path_id, kp_id, version, "evidence", numbers
                        )
                except Exception:
                    logger.warning("Could not register first condition evidence", exc_info=True)
        if numbers:
            self._schedule_condition_similarity()

    def record_first_condition_evidence(
        self,
        path_id: str,
        kp_id: str,
        version: str,
        numbers: set[str],
    ) -> None:
        """Register only newly evidenced conditions, after their judgement commits."""
        from deeptutor.learning.objective_conditions import ObjectiveConditions

        if not numbers or not ObjectiveConditions.enabled() or self.scope.workspace_id:
            return
        try:
            with self._write() as conn:
                self._enqueue_condition_similarity(
                    conn, path_id, kp_id, version, "evidence", numbers
                )
            self._schedule_condition_similarity()
        except Exception:
            logger.warning("Could not schedule first condition evidence", exc_info=True)

    def condition_evidence_numbers(
        self,
        path_id: str,
        kp_id: str,
        version: str,
    ) -> set[str] | None:
        from deeptutor.learning.condition_similarity_repository import ConditionSimilarityRepository
        from deeptutor.learning.objective_conditions import ObjectiveConditions

        if not ObjectiveConditions.enabled() or self.scope.workspace_id:
            return None
        try:
            with self._write() as conn:
                repository = ConditionSimilarityRepository(conn)
                repository.discard_stale(self.scope.user_id)
                return repository.evidenced_numbers(self.scope.user_id, path_id, kp_id, version)
        except Exception:
            logger.warning("Could not read first condition evidence", exc_info=True)
            return None

    def _schedule_condition_similarity(self) -> None:
        from deeptutor.learning.condition_similarity_jobs import ConditionSimilarityJobs

        try:
            ConditionSimilarityJobs(self).schedule()
        except Exception:
            logger.warning("Could not schedule condition similarity", exc_info=True)

    def pending_condition_similarity(self) -> list[tuple[ConditionRef, ConditionRef]]:
        from deeptutor.learning.condition_similarity_repository import ConditionSimilarityRepository

        with self._write() as conn:
            repository = ConditionSimilarityRepository(conn)
            repository.discard_stale(self.scope.user_id)
            return repository.pending(self.scope.user_id)

    def condition_similarity_materials(
        self,
        target: ConditionRef,
        reference: ConditionRef,
    ) -> tuple[int | None, tuple[tuple[str, str, str], tuple[str, str, str]] | None, int]:
        """Capture the queue incarnation and all model inputs from one read snapshot."""
        from deeptutor.learning.condition_similarity_repository import ConditionSimilarityRepository

        with self._read() as conn:
            with self._database.transaction(
                connection=conn, mode=None if conn.in_transaction else "DEFERRED"
            ):
                repository = ConditionSimilarityRepository(conn)
                state = repository.attempt_state(self.scope.user_id, target, reference)
                return (
                    state[0] if state else None,
                    repository.materials(self.scope.user_id, target, reference),
                    state[1] if state else 0,
                )

    def finish_condition_similarity(
        self,
        target: ConditionRef,
        reference: ConditionRef,
        decision: bool | None,
        *,
        generation: int | None,
        finished_at_ns: int | None = None,
    ) -> None:
        from deeptutor.learning.condition_similarity_repository import ConditionSimilarityRepository
        from deeptutor.learning.objective_conditions import ObjectiveConditions

        if not ObjectiveConditions.enabled():
            return
        with self._write() as conn:
            ConditionSimilarityRepository(conn).finish(
                self.scope.user_id, target, reference, decision,
                generation=generation, now=time.time(), finished_at_ns=finished_at_ns
            )

    async def rewrite_point_conditions(
        self, path_id: str, kp_id: str, request: str, *, expected_revision: int
    ) -> dict[str, Any]:
        """Rewrite outside the transaction and commit only an accepted, still-current result."""
        from deeptutor.learning.objective_conditions import ObjectiveConditions
        from deeptutor.learning.policy import find_knowledge_point, is_mastered

        if not ObjectiveConditions.enabled():
            return {"status": "disabled", "reason": "Learning objective editing is not open yet."}
        progress = self.load(path_id)
        if progress is None or progress.version != expected_revision:
            raise LearningConflictError(
                path_id, expected_revision, progress.version if progress else -1
            )
        point, _, chapter = find_knowledge_point(progress, kp_id)
        if point is None:
            raise ValueError(f"No knowledge point has id {kp_id!r}.")
        if is_mastered(progress, point):
            return {
                "status": "mastered",
                "reason": f"{point.name!r} is already mastered, so its objective cannot be changed.",
            }
        if not request.strip():
            raise ValueError("A student request is required.")
        version = point.objective_conditions_version
        course = self.course_for_path(path_id)
        topic = self.get_topic(path_id, progress=progress)
        names = {p.id: p.name for m in progress.modules for p in m.knowledge_points}
        outcome = await ObjectiveConditions.write(
            point,
            course_name=course.canonical_name if course else progress.name,
            chapter=chapter,
            prerequisites=[names[p] for p in point.prerequisite_ids if p in names],
            course_goal=topic.metadata.goal if topic else "",
            student_request=request,
        )
        if outcome != "ok":
            return {
                "status": outcome,
                "reason": "The objective could not be rewritten and checked; nothing was changed.",
            }
        if not ObjectiveConditions.enabled():
            return {"status": "disabled", "reason": "Learning objective editing is not open yet."}
        with self._write() as conn:
            current = PathRepository(conn).load(
                path_id,
                user_id=self._point_owner_id(conn, path_id=path_id),
                workspace_id=self.scope.workspace_id,
            )
            # The model calls take a while and background judgement may save meanwhile; only a
            # change to this point (removed, rewritten, or now mastered) invalidates the result.
            target, _, _ = (
                find_knowledge_point(current, kp_id) if current is not None else (None, None, None)
            )
            if (
                current is None
                or target is None
                or target.objective_conditions_version != version
                or is_mastered(current, target)
            ):
                raise LearningConflictError(
                    path_id, expected_revision, current.version if current else -1
                )
            first_conditions = target.objective_conditions_status != "ok"
            target.objective_conditions = point.objective_conditions
            target.objective_conditions_status = point.objective_conditions_status
            target.objective_conditions_version = point.objective_conditions_version
            revision, reason = PathRepository(conn).save_with_event(
                current, expected_revision=current.version, now=time.time()
            )
            RecordCleanup(conn).prune_sources(user_id=self.scope.user_id, path_id=path_id)
            self._write_local.signals.append((path_id, revision, reason))
            if first_conditions:
                self._enqueue_condition_similarity(
                    conn, path_id, kp_id, point.objective_conditions_version or "", "written"
                )
        if first_conditions:
            self._schedule_condition_similarity()
        return {
            "status": "ok",
            "knowledge_point": point.name,
            "objective_conditions": point.objective_conditions,
            "objective_conditions_version": point.objective_conditions_version,
        }

    @staticmethod
    def _tm_rows(conn: sqlite3.Connection, turn_id: str) -> int:
        return TeachingRepository(conn)._tm_rows(turn_id)

    def _write_notation(
        self, conn: sqlite3.Connection, keys: TurnKeys, writes: list[NotationWrite], *, now: float
    ) -> int:
        return TeachingRepository(conn)._write_notation(keys, writes, now=now)

    @staticmethod
    def _upsert_notation(
        conn: sqlite3.Connection,
        keys: TurnKeys,
        definition: NotationDefinition,
        *,
        seq: int,
        now: float,
    ) -> None:
        return TeachingRepository(conn)._upsert_notation(keys, definition, seq=seq, now=now)

    @classmethod
    def void_notation_of_turns(
        cls, conn: sqlite3.Connection, turn_ids: Iterable[str], *, reason: str = "superseded"
    ) -> int:
        return TeachingRepository(conn).void_notation_of_turns(turn_ids, reason=reason)

    @classmethod
    def _mark_turn(
        cls,
        conn: sqlite3.Connection,
        turn_id: str,
        *,
        status: str,
        error: str,
        rejected: int,
        events: int | None = None,
    ) -> None:
        return TeachingRepository(conn)._mark_turn(
            turn_id, status=status, error=error, rejected=rejected, events=events
        )

    def record_dt_events(
        self,
        *,
        session_id: str,
        turn_id: str,
        events: list[DtEvent],
        user_id: str,
        workspace_id: str,
        fallback: Mapping[str, Any] | None = None,
        supersession: Mapping[str, Any] | None = None,
    ) -> int:
        """Insert DT-produced events of one turn in one transaction. Returns the number of new rows."""
        if not events:
            return 0
        with self._write() as conn:
            keys = self._keys_with_fallback(conn, session_id, turn_id, fallback)
            self._apply_supersession_refs(conn, keys, supersession)
            return sum(
                self._insert_dt_event(conn, keys, event, user_id=user_id, workspace_id=workspace_id)
                for event in events
            )

    def record_attempts(
        self,
        *,
        session_id: str,
        turn_id: str,
        path_id: str,
        attempts: list[AttemptRecord],
        user_id: str,
        workspace_id: str,
        fallback: Mapping[str, Any] | None = None,
        supersession: Mapping[str, Any] | None = None,
    ) -> int:
        """``tm_attempt_meta`` rows and ``attempt_graded`` events for graded card answers (best-effort caller).

        ``attempts`` are the graded leaves of one interaction. ``attempt_index`` counts the attempts on the
        same path and knowledge point *before* this interaction (the grade already appended this
        interaction's own attempts to ``quiz_attempts``) plus the leaf's ordinal among this interaction's leaves
        on that knowledge point.
        """
        if not attempts:
            return 0
        with self._write() as conn:
            keys = self._keys_with_fallback(conn, session_id, turn_id, fallback)
            self._apply_supersession_refs(conn, keys, supersession)
            attempt_counts = self._attempt_counts(conn, path_id)
            answer_shown = self.answer_shown_exercise_ids(conn, user_id=user_id)
            in_interaction: dict[str, int] = {}
            for attempt in attempts:
                in_interaction[attempt.kp_id] = in_interaction.get(attempt.kp_id, 0) + 1
            ordinals: dict[str, int] = {}
            written = 0
            for attempt in attempts:
                attempt_ref = f"{path_id}:{attempt.interaction_id}:{attempt.question_id}:{turn_id}"
                ordinals[attempt.kp_id] = ordinals.get(attempt.kp_id, 0) + 1
                prior = max(0, attempt_counts.get(attempt.kp_id, 0) - in_interaction[attempt.kp_id])
                attempt_index = prior + ordinals[attempt.kp_id]
                hinted = self._hinted(conn, keys.session_id, attempt.kp_id)
                independent = (
                    attempt_index == 1
                    and not hinted
                    and attempt.independent_hint is not False
                    and not (attempt.exercise_id and attempt.exercise_id in answer_shown)
                )
                cursor = TeachingRepository(conn).teaching_record_attempts_insert_attempt_meta(
                    (
                        attempt_ref,
                        path_id,
                        attempt.kp_id,
                        keys.session_id,
                        turn_id,
                        keys.binding_id,
                        keys.course_id,
                        attempt.question_id,
                        attempt.interaction_id,
                        1 if independent else 0,
                        attempt_index,
                        json.dumps(attempt.question_snapshot, ensure_ascii=False)
                        if attempt.question_snapshot
                        else None,
                        attempt.exercise_id or None,
                        time.time(),
                    )
                )
                written += int(cursor.rowcount or 0)
                self._insert_dt_event(
                    conn,
                    keys,
                    DtEvent(
                        event_type="attempt_graded",
                        key=attempt_ref,
                        kp_id=attempt.kp_id,
                        payload={
                            "question_id": attempt.question_id,
                            "interaction_id": attempt.interaction_id,
                            "attempt_ref": attempt_ref,
                            "result": attempt.result,
                        },
                        supersede_keep=True,
                    ),
                    user_id=user_id,
                    workspace_id=workspace_id,
                )
                # The card's request is answered now, so it counts on regeneration too.
                # Only the latest live matching request is kept.
                ids = [value for value in (attempt.question_id, attempt.interaction_id) if value]
                placeholders = ", ".join("?" for _ in ids)
                TeachingRepository(conn).teaching_record_attempts_update_events(
                    placeholders, (keys.session_id, *ids, *ids)
                )
            return written

    def record_exercise_skips(
        self,
        *,
        path_id: str,
        session_id: str,
        turn_id: str,
        skipped: list[AttemptRecord],
    ) -> int:
        """``tm_attempt_meta`` rows for bank cards the learner skipped (best-effort caller).

        A skipped card counts as seen: ``seen_exercise_ids`` reads these rows, so the item is not served again as
        a new card. The row carries ``exercise_id`` but no grade, independence or attempt index, and no
        ``attempt_graded`` event is written (a skip is not an attempt). It needs no course record, so a native
        mastery session is covered as well. Consumers counting attempts in ``tm_attempt_meta`` must filter
        ``attempt_index IS NOT NULL``: skip rows are not attempts. ``skipped`` entries without an ``exercise_id`` are ignored.
        """
        rows = [record for record in skipped if record.exercise_id]
        if not rows:
            return 0
        with self._write() as conn:
            keys = self.turn_keys(conn, session_id, turn_id)
            written = 0
            for record in rows:
                attempt_ref = f"{path_id}:{record.interaction_id}:{record.question_id}:skipped"
                cursor = TeachingRepository(
                    conn
                ).teaching_record_exercise_skips_insert_attempt_meta(
                    (
                        attempt_ref,
                        path_id,
                        record.kp_id,
                        keys.session_id,
                        turn_id,
                        keys.binding_id,
                        keys.course_id,
                        record.question_id,
                        record.interaction_id,
                        record.exercise_id,
                        time.time(),
                    )
                )
                written += int(cursor.rowcount or 0)
        return written

    def _apply_supersession_refs(
        self, conn: sqlite3.Connection, keys: TurnKeys, supersession: Mapping[str, Any] | None
    ) -> None:
        refs = supersession or {}
        self.apply_supersession(
            conn,
            user_id=self.scope.user_id,
            workspace_id=self.scope.workspace_id,
            session_id=keys.session_id,
            turn_id=keys.turn_id,
            superseded_turn_id=str(refs.get("superseded_turn_id") or ""),
            abandoned_message_ids=[str(v) for v in refs.get("message_ids") or []],
            abandoned_turn_ids=[str(v) for v in refs.get("turn_ids") or []],
        )

    @classmethod
    def apply_supersession(
        cls,
        conn: sqlite3.Connection,
        *,
        session_id: str,
        turn_id: str,
        user_id: str,
        workspace_id: str,
        message_ids: Iterable[str] = (),
        change_event_id: str = "",
        superseded_turn_id: str = "",
        abandoned_message_ids: Iterable[str] = (),
        abandoned_turn_ids: Iterable[str] = (),
    ) -> list[str]:
        """(re)apply a turn's supersession in the current transaction; idempotent.

        The regenerated turn and the turns of an abandoned edit branch become ``superseded`` by ``turn_id`` if
        their record is still ``active``, and their AI-derived events are voided. Returns the affected turns.
        """
        targets: list[str] = []
        if superseded_turn_id and superseded_turn_id != turn_id:
            targets.append(superseded_turn_id)
        message_ids = {str(v) for v in (*abandoned_message_ids, *message_ids) if str(v)}
        turn_ids = {str(v) for v in abandoned_turn_ids if str(v)}
        if message_ids or turn_ids:
            for row in TeachingRepository(conn).point_session_refs(
                user_id, workspace_id, session_id
            ):
                if str(row["turn_id"]) == turn_id:
                    continue
                if str(row["turn_id"]) in turn_ids or (
                    row["message_id"] and str(row["message_id"]) in message_ids
                ):
                    if str(row["turn_id"]) not in targets:
                        targets.append(str(row["turn_id"]))
        targets = sorted(set(targets) | (turn_ids - {turn_id}))
        for target in targets:
            TeachingRepository(conn).teaching_apply_supersession_update_turn_records(
                (turn_id, target, session_id)
            )
        cls.supersede_turns(conn, session_id=session_id, turn_ids=targets, by_turn_id=turn_id)
        from deeptutor.learning.condition_store import ConditionRecordStore
        from deeptutor.learning.trait_store import TraitStore

        ConditionRecordStore.delete_turns_in(
            conn,
            user_id=user_id,
            workspace_id=workspace_id,
            session_id=session_id,
            turn_ids=targets,
        )
        TraitStore.delete_turns_in(conn, user_id=user_id, session_id=session_id, turn_ids=targets)
        # What a voided turn_focus left on the course (taught marks, cursor) is rebuilt from the rest.
        revoke_turn_focus(
            conn,
            turn_ids=targets,
            message_ids=message_ids,
            user_id=user_id,
            workspace_id=workspace_id,
            change_event_id=change_event_id,
            session_id=session_id,
            now=time.time(),
        )
        return targets

    @classmethod
    def void_deleted_turns(
        cls,
        conn: sqlite3.Connection,
        *,
        session_id: str,
        turn_ids: Iterable[str],
        user_id: str,
        workspace_id: str,
        message_ids: Iterable[str] = (),
        change_event_id: str = "",
    ) -> list[str]:
        """The student deleted these turns: their AI-derived events are voided and the course is rebuilt.

        Reuses the supersession cascade (records ``superseded``, events voided, dependents flagged), then
        re-derives the taught marks and cursor from the turns that remain valid. Idempotent.
        """
        targets = [str(turn_id) for turn_id in turn_ids if str(turn_id)]
        messages = set(message_ids)
        for row in TeachingRepository(conn).point_session_refs(user_id, workspace_id, session_id):
            if row["message_id"] in messages and row["turn_id"] not in targets:
                targets.append(row["turn_id"])
        for target in targets:
            TeachingRepository(conn).teaching_void_deleted_turns_update_turn_records(
                (cls.DELETED_BY, target, session_id)
            )
        from deeptutor.learning.condition_store import ConditionRecordStore
        from deeptutor.learning.trait_store import TraitStore

        ConditionRecordStore.delete_turns_in(
            conn,
            user_id=user_id,
            workspace_id=workspace_id,
            session_id=session_id,
            turn_ids=targets,
        )
        TraitStore.delete_turns_in(conn, user_id=user_id, session_id=session_id, turn_ids=targets)
        cls.supersede_turns(
            conn, session_id=session_id, turn_ids=targets, by_turn_id=cls.DELETED_BY
        )
        revoke_turn_focus(
            conn,
            turn_ids=targets,
            session_id=session_id,
            now=time.time(),
            user_id=user_id,
            workspace_id=workspace_id,
            message_ids=messages,
            change_event_id=change_event_id,
        )
        return targets

    def delete_turns(self, *, session_id: str, turn_ids: Iterable[str]) -> list[str]:
        """:meth:`void_deleted_turns` in its own transaction (the delete route's entry)."""
        with self._write() as conn:
            return self.void_deleted_turns(
                conn,
                session_id=session_id,
                turn_ids=turn_ids,
                user_id=self.scope.user_id,
                workspace_id=self.scope.workspace_id,
            )

    @classmethod
    def void_failed_turn(
        cls, conn: sqlite3.Connection, *, turn_id: str, status: str, user_id: str, workspace_id: str
    ) -> int:
        """Join an existing transaction, or own one for legacy autocommit callers."""
        arguments = dict(turn_id=turn_id, status=status, user_id=user_id, workspace_id=workspace_id)
        if conn.in_transaction:
            return cls._void_failed_turn_in(conn, **arguments)
        conn.execute("BEGIN IMMEDIATE")
        with conn:
            return cls._void_failed_turn_in(conn, **arguments)

    @classmethod
    def _void_failed_turn_in(
        cls, conn: sqlite3.Connection, *, turn_id: str, status: str, user_id: str, workspace_id: str
    ) -> int:
        session = TeachingRepository(conn).point_turn_session(turn_id)
        if session is not None:
            revoke_turn_focus(
                conn,
                session_id=session,
                turn_ids=[turn_id],
                user_id=user_id,
                workspace_id=workspace_id,
                now=time.time(),
            )
        return TeachingRepository(conn).void_failed_turn(turn_id=turn_id, status=status)

    @classmethod
    def materialize_session_voids(cls, conn: sqlite3.Connection, session_id: str) -> int:
        return TeachingRepository(conn).materialize_session_voids(session_id)

    def _keys_with_fallback(
        self,
        conn: sqlite3.Connection,
        session_id: str,
        turn_id: str,
        fallback: Mapping[str, Any] | None,
    ) -> TurnKeys:
        if not TeachingRepository(conn).point_revoked(
            self.scope.user_id, self.scope.workspace_id, session_id, turn_id, ""
        ):
            self._project_turn_record(conn, session_id, turn_id, fallback or {})
        return TeachingRepository(conn)._keys_with_fallback(session_id, turn_id, fallback)

    def _project_turn_record(
        self,
        conn: sqlite3.Connection,
        session_id: str,
        turn_id: str,
        course_block: Mapping[str, Any],
    ) -> None:
        """Write the turn's academic record on its first learning event.

        Idempotent by ``turn_id``; filled from the course block the session forwarded
        for this turn, the path taken from its course. An unknown course records nothing;
        a course of another account, or one whose path disagrees with the block, raises.
        """
        teaching = TeachingRepository(conn)
        if teaching.point_turn_session(turn_id) is not None:
            return
        course_id = str(course_block.get("course_id") or "")
        path_id = str(course_block.get("path_id") or "")
        if course_id:
            row = (
                CourseRepository(conn).course_books_for_turn_select_courses((course_id,)).fetchone()
            )
            if row is None:
                # An unknown course cannot name the turn's course; keys fall back as before.
                return
            course_path = str(row["path_id"] or "")
            if str(row["user_id"] or "") not in {"", self.scope.user_id} or (
                path_id and path_id != course_path
            ):
                raise ValueError("Foreign or inconsistent turn course")
            path_id = course_path
        teaching.course_commit_turn_insert_turn_records(
            (
                session_id,
                turn_id,
                str(course_block.get("binding_id") or ""),
                course_id,
                path_id,
                str(course_block.get("mode") or ""),
                time.time(),
            )
        )

    def _insert_dt_event(
        self,
        conn: sqlite3.Connection,
        keys: TurnKeys,
        event: DtEvent,
        *,
        user_id: str,
        workspace_id: str,
    ) -> int:
        return TeachingRepository(conn)._insert_dt_event(
            keys, event, user_id=user_id, workspace_id=workspace_id
        )

    @staticmethod
    def _attempt_counts(conn: sqlite3.Connection, path_id: str) -> dict[str, int]:
        return TeachingRepository(conn)._attempt_counts(path_id)

    @classmethod
    def exposures_of(cls, row: Mapping[str, Any]) -> list[tuple[str, str, str, str]]:
        return TeachingRepository.exposures_of(row)

    @classmethod
    def record_answer_exposures(
        cls,
        conn: sqlite3.Connection,
        request: IngestRequest,
        keys: TurnKeys,
        rows: Iterable[Mapping[str, Any]],
    ) -> int:
        return TeachingRepository(conn).record_answer_exposures(request, keys, rows)

    @staticmethod
    def _exposure_rows(conn: sqlite3.Connection, kind: str, user_id: str) -> list[sqlite3.Row]:
        return TeachingRepository(conn)._exposure_rows(kind, user_id)

    @classmethod
    def answer_shown_exercise_ids(cls, conn: sqlite3.Connection, *, user_id: str = "") -> set[str]:
        return TeachingRepository(conn).answer_shown_exercise_ids(user_id=user_id)

    @classmethod
    def answers_seen_chapters(
        cls, conn: sqlite3.Connection, *, user_id: str = ""
    ) -> set[tuple[str, str]]:
        return TeachingRepository(conn).answers_seen_chapters(user_id=user_id)

    @staticmethod
    def _hinted(conn: sqlite3.Connection, session_id: str, kp_id: str) -> bool:
        return TeachingRepository(conn)._hinted(session_id, kp_id)

    @classmethod
    def supersede_turns(
        cls, conn: sqlite3.Connection, *, session_id: str, turn_ids: Iterable[str], by_turn_id: str
    ) -> int:
        return TeachingRepository(conn).supersede_turns(
            session_id=session_id, turn_ids=turn_ids, by_turn_id=by_turn_id
        )

    @staticmethod
    def flag_dependents(conn: sqlite3.Connection, refs: list[str]) -> None:
        return TeachingRepository(conn).flag_dependents(refs)

    @staticmethod
    def backfill_binding(
        conn: sqlite3.Connection, *, binding_id: str, course_id: str, path_id: str
    ) -> None:
        return TeachingRepository(conn).backfill_binding(
            binding_id=binding_id, course_id=course_id, path_id=path_id
        )

    @staticmethod
    def adopt_unbound(
        conn: sqlite3.Connection, *, session_id: str, binding_id: str, course_id: str, path_id: str
    ) -> None:
        return TeachingRepository(conn).adopt_unbound(
            session_id=session_id, binding_id=binding_id, course_id=course_id, path_id=path_id
        )

    @classmethod
    def rekey_binding(cls, conn: sqlite3.Connection, *, binding_id: str, course_id: str) -> None:
        """Correct: the binding's rows move to the new course; ``path_id`` and mastery evidence stay.

        Misconceptions follow their evidence: a row whose evidence cites this binding's events moves, without recompute
        of status or counts, and is flagged ``needs_recompute``; a row the new course already has for the same
        ``(kp_id, error_code)`` absorbs the evidence instead of a new row being created.
        """
        TeachingRepository(conn).teaching_rekey_binding_update_events((course_id, binding_id))
        TeachingRepository(conn).teaching_rekey_binding_update_attempt_meta((course_id, binding_id))
        # A live notation the new course already has keeps its row (partial unique index).
        TeachingRepository(conn).teaching_rekey_binding_update_notation((course_id, binding_id))
        refs: list[str] = []
        for row in (
            TeachingRepository(conn).teaching_rekey_binding_select_events((binding_id,)).fetchall()
        ):
            refs.extend((str(row["id"]), str(row["event_id"])))
        if not refs:
            return
        LearningDatabase.ensure_rekey_refs(conn)
        TeachingRepository(conn).teaching_rekey_binding_delete__tm_rekey_refs()
        TeachingRepository(conn).teaching_rekey_binding_insert__tm_rekey_refs(
            [(ref,) for ref in refs]
        )
        try:
            cls._rekey_misconceptions(conn, course_id)
        finally:
            TeachingRepository(conn).teaching_rekey_binding_delete__tm_rekey_refs_2()

    @staticmethod
    def _rekey_misconceptions(conn: sqlite3.Connection, course_id: str) -> None:
        return TeachingRepository(conn)._rekey_misconceptions(course_id)


class _PathOperations:
    _DB_FILENAME = "mastery.sqlite3"

    DEFAULT_BUSY_TIMEOUT_MS = 30000

    _validate_id = staticmethod(PathRepository._validate_id)

    _converge_single_membership = staticmethod(LearningDatabase._converge_single_membership)

    _progress_from_row = staticmethod(PathRepository._progress_from_row)

    _mark_replan = staticmethod(PathRepository._mark_replan)

    _progress_payload = staticmethod(PathRepository._progress_payload)

    _strategy_from_row = staticmethod(PathRepository._strategy_from_row)

    _default_map_seed = staticmethod(PathRepository._default_map_seed)

    _is_scratch_state = staticmethod(PathRepository._is_scratch_state)

    def _path(self, book_id: str) -> Path:
        """Return the legacy JSON location after validating the public id."""
        self._validate_id(book_id)
        return Path(self._root) / f"{book_id}.json"

    @staticmethod
    def _sync_evidence_projection(conn, path_id, progress, *, previous_evidence=None):
        PathRepository(conn).sync_evidence_projection(
            path_id, progress, previous_evidence=previous_evidence
        )

    def rebuild_learning_evidence_projection(self, book_id: str) -> None:
        """Explicitly reconcile a path's query index from its durable aggregate."""
        path_id = self._validate_id(book_id)
        self._import_legacy_if_needed(path_id)
        with self._read() as conn:
            with self._db.transaction(connection=conn):
                row = (
                    PathRepository(conn)
                    .path_rebuild_learning_evidence_projection_select_paths((path_id,))
                    .fetchone()
                )
                if row is None:
                    raise KeyError(path_id)
                self._sync_evidence_projection(conn, path_id, self._progress_from_row(row))

    def _archive_legacy(self, path: Path) -> None:
        if not path.exists():
            return
        archive_dir = Path(self._root) / ".legacy"
        archive_dir.mkdir(parents=True, exist_ok=True)
        target = archive_dir / path.name
        if target.exists():
            target = archive_dir / f"{path.stem}.{int(time.time() * 1000)}{path.suffix}"
        try:
            path.replace(target)
        except OSError:
            # The committed SQLite row remains authoritative.  A later delete
            # removes any unarchived copy so it cannot resurrect the path.
            pass

    @staticmethod
    def _quarantine_failed_legacy(path: Path) -> Path | None:
        failed_dir = path.parent / "archive" / "failed"
        failed_dir.mkdir(parents=True, exist_ok=True)
        target = failed_dir / path.name
        if target.exists():
            target = failed_dir / f"{path.stem}.{int(time.time() * 1000)}{path.suffix}"
        try:
            path.replace(target)
        except OSError:
            logger.exception("Could not quarantine corrupt legacy mastery file %s", path)
            return None
        return target

    def import_legacy_json(self, legacy_path: Path, *, archive: bool = True) -> bool:
        """Import one V1 JSON aggregate into this store exactly once.

        ``legacy_path`` may live outside the store root.  That small public
        boundary lets the workspace migration merge still-live V1 JSON files
        into an already-created V2 database without teaching the migration
        module about the SQLite schema.  The committed row always wins over a
        duplicate JSON file.  ``archive=False`` is reserved for callers that
        have already made their own durable archive copy.

        Returns ``True`` when this call inserted a new aggregate.
        """
        legacy_path = Path(legacy_path)
        if legacy_path.suffix != ".json":
            raise ValueError(f"Legacy course data must be a JSON file: {legacy_path}")
        try:
            path_id = self._validate_id(legacy_path.stem)
        except ValueError:
            quarantined = self._quarantine_failed_legacy(legacy_path)
            logger.exception(
                "Rejected legacy mastery file with invalid id path=%s quarantine=%s",
                legacy_path,
                quarantined,
            )
            return False
        if not legacy_path.exists():
            return False
        with self._read() as conn:
            if PathRepository(conn).path_import_legacy_json_select_paths((path_id,)).fetchone():
                if archive:
                    self._archive_legacy(legacy_path)
                return False
        try:
            legacy_text = legacy_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            with self._read() as conn:
                imported = (
                    PathRepository(conn)
                    .path_import_legacy_json_select_paths_2((path_id,))
                    .fetchone()
                )
            if imported is not None:
                return False
            raise
        except (OSError, UnicodeError):
            quarantined = self._quarantine_failed_legacy(legacy_path)
            logger.exception(
                "Could not read legacy mastery file path=%s quarantine=%s", legacy_path, quarantined
            )
            return False
        try:
            data = json.loads(legacy_text)
            progress = LearningProgress.model_validate(data)
            progress._legacy_cursor_state = {
                key: data[key] for key in ("current_module_id", "current_kp_index") if key in data
            }
            if progress.book_id != path_id:
                raise ValueError(
                    f"Legacy course id mismatch: expected {path_id!r}, got {progress.book_id!r}"
                )
        except (json.JSONDecodeError, ValidationError, TypeError, ValueError):
            quarantined = self._quarantine_failed_legacy(legacy_path)
            logger.exception(
                "Quarantined corrupt legacy mastery file path=%s quarantine=%s",
                legacy_path,
                quarantined,
            )
            return False
        now = time.time()
        revision = max(1, int(progress.version or 0))
        payload = self._progress_payload(progress, revision, now)
        inserted = False
        with self._read() as conn:
            with self._db.transaction(connection=conn):
                PathRepository(conn).path_import_legacy_json_insert_paths(
                    (path_id, payload, revision, progress.created_at, now)
                )
                if PathRepository(conn).legacy_import_inserted():
                    inserted = True
                    self._sync_evidence_projection(conn, path_id, progress)
                    PathRepository(conn).path_import_legacy_json_insert_events(
                        (path_id, revision, now)
                    )
        if archive:
            self._archive_legacy(legacy_path)
        return inserted

    def _import_legacy_if_needed(self, book_id: str) -> None:
        path_id = self._validate_id(book_id)
        self.import_legacy_json(self._path(path_id))

    def load(self, book_id: str) -> LearningProgress | None:
        path_id = self._validate_id(book_id)
        self._import_legacy_if_needed(path_id)
        with self._point_read() as conn:
            return PathRepository(conn).load(
                path_id,
                user_id=self._point_owner_id(conn, path_id=path_id),
                workspace_id=self.scope.workspace_id,
            )

    def list_learning_evidence(
        self, book_id: str, knowledge_point_id: str | None = None, *, limit: int | None = None
    ) -> list[LearningEvidence]:
        path_id = self._validate_id(book_id)
        self._import_legacy_if_needed(path_id)
        with self._read() as conn:
            return PathRepository(conn).list_learning_evidence(
                path_id, knowledge_point_id, limit=limit
            )

    def load_with_learning_evidence(
        self, book_id: str, knowledge_point_id: str, *, limit: int = 20
    ) -> tuple[LearningProgress | None, list[LearningEvidence], int]:
        path_id = self._validate_id(book_id)
        self._import_legacy_if_needed(path_id)
        with self._point_read() as conn:
            return PathRepository(conn).load_with_learning_evidence(
                path_id,
                knowledge_point_id,
                limit=limit,
                user_id=self._point_owner_id(conn, path_id=path_id),
                workspace_id=self.scope.workspace_id,
            )

    def count_learning_evidence(self, book_id: str, knowledge_point_id: str | None = None) -> int:
        path_id = self._validate_id(book_id)
        self._import_legacy_if_needed(path_id)
        with self._read() as conn:
            return PathRepository(conn).count_learning_evidence(path_id, knowledge_point_id)

    def save(self, progress: LearningProgress) -> None:
        path_id = self._validate_id(progress.book_id)
        self._import_legacy_if_needed(path_id)
        now = time.time()
        with self._read() as conn:
            with self._db.transaction(connection=conn):
                revision, event_type = PathRepository(conn).save_with_event(
                    progress, expected_revision=int(progress.version), now=now
                )
                PathRepository(conn).project_progress(
                    progress, user_id=self.scope.user_id, workspace_id=self.scope.workspace_id
                )
                RecordCleanup(conn).prune_sources(user_id=self.scope.user_id, path_id=path_id)
        progress.version = revision
        progress.updated_at = now
        from deeptutor.learning.event_hub import publish_topic_signal

        publish_topic_signal(path_id, revision, event_type, scope=self.event_scope)

    @contextmanager
    def transaction(self, book_id: str, *, create: bool = False) -> Iterator[LearningTransaction]:
        """Lock one path, run a unit of work, and commit one revision.

        ``BEGIN IMMEDIATE`` serializes writers before state is read.  The final
        update still carries a revision predicate so CAS remains an explicit,
        testable invariant rather than an incidental property of SQLite.
        """
        path_id = self._validate_id(book_id)
        in_write = getattr(self._write_local, "connection", None) is not None
        scope = self.scope
        if not in_write:
            self._import_legacy_if_needed(path_id)
        committed_revision: int | None = None
        committed_reason = "topic.changed"
        with self._read() as conn:
            with self._db.transaction(connection=conn, mode=None if in_write else "IMMEDIATE"):
                tx: LearningTransaction | None = None
                row = PathRepository(conn).path_transaction_select_paths((path_id,)).fetchone()
                created = row is None
                if created:
                    if not create:
                        raise KeyError(path_id)
                    progress = LearningProgress(book_id=path_id)
                    PathRepository(conn).path_transaction_insert_paths(
                        (
                            path_id,
                            self._progress_payload(progress, 0, progress.updated_at),
                            progress.created_at,
                            progress.updated_at,
                        )
                    )
                else:
                    progress = PathRepository(conn).project_progress(
                        self._progress_from_row(row),
                        user_id=scope.user_id,
                        workspace_id=scope.workspace_id,
                    )
                tx = LearningTransaction(conn, progress, created=created, scope=scope)
                from deeptutor.learning.turn_focus import TurnFocusProjection

                yield tx
                if tx.changed:
                    TurnFocusProjection.project_cursor(tx.progress)
                    now = time.time()
                    revision = tx.base_revision + 1
                    cursor = PathRepository(conn).path_transaction_update_paths(
                        (
                            self._progress_payload(tx.progress, revision, now),
                            revision,
                            now,
                            path_id,
                            tx.base_revision,
                        )
                    )
                    if cursor.rowcount != 1:
                        current = (
                            PathRepository(conn)
                            .path_transaction_select_paths_2((path_id,))
                            .fetchone()
                        )
                        raise LearningConflictError(
                            path_id, tx.base_revision, int(current["revision"]) if current else 0
                        )
                    previous_evidence = (
                        json.loads(row["state_json"]).get("learning_evidence", [])
                        if row is not None
                        else []
                    )
                    self._sync_evidence_projection(
                        conn, path_id, tx.progress, previous_evidence=previous_evidence
                    )
                    for event_type, payload, session_id, turn_id in tx.events:
                        PathRepository(conn).path_transaction_insert_events(
                            (
                                path_id,
                                revision,
                                event_type,
                                json.dumps(payload, ensure_ascii=False),
                                session_id,
                                turn_id,
                                now,
                            )
                        )
                    committed_revision = revision
                    if tx.events:
                        committed_reason = tx.events[-1][0]
                    tx.progress.version = revision
                    tx.progress.updated_at = now
                    PathRepository(conn).project_progress(
                        tx.progress,
                        user_id=scope.user_id,
                        workspace_id=scope.workspace_id,
                    )
                    RecordCleanup(conn).prune_sources(user_id=scope.user_id, path_id=path_id)
        if committed_revision is not None and in_write:
            self._write_local.signals.append((path_id, committed_revision, committed_reason))
        elif committed_revision is not None:
            from deeptutor.learning.event_hub import publish_topic_signal

            publish_topic_signal(
                path_id, committed_revision, committed_reason, scope=self.event_scope
            )

    def mutate(
        self,
        book_id: str,
        mutation: Callable[[LearningTransaction], _T],
        *,
        create: bool = False,
    ) -> tuple[LearningProgress, _T]:
        with self.transaction(book_id, create=create) as tx:
            result = mutation(tx)
        return tx.progress, result

    def delete(self, book_id: str) -> None:
        path_id = self._validate_id(book_id)
        with self._read() as conn:
            with self._db.transaction(connection=conn):
                removed = PathRepository(conn).path_delete_delete_paths((path_id,)).rowcount
                if removed:
                    RecordCleanup(conn).prune_sources(user_id=self.scope.user_id, path_id=path_id)
        legacy = self._path(path_id)
        if legacy.exists():
            legacy.unlink()
        archive_dir = Path(self._root) / ".legacy"
        if archive_dir.exists():
            for archived in archive_dir.glob("*.json"):
                if archived.stem == path_id or archived.stem.startswith(f"{path_id}."):
                    archived.unlink(missing_ok=True)
        from deeptutor.learning.event_hub import publish_topic_signal

        publish_topic_signal(path_id, 0, "topic.deleted", scope=self.event_scope)

    def exists(self, book_id: str) -> bool:
        path_id = self._validate_id(book_id)
        with self._read() as conn:
            if PathRepository(conn).path_exists_select_paths((path_id,)).fetchone():
                return True
        return self._path(path_id).exists()

    def list_all(self) -> list[str]:
        with self._read() as conn:
            stored = {
                str(row["path_id"])
                for row in PathRepository(conn).path_list_all_select_paths().fetchall()
            }
        legacy = {
            path.stem for path in Path(self._root).glob("*.json") if not path.name.startswith(".")
        }
        return sorted(stored | legacy)

    def list_review_strategies(self) -> list[ReviewStrategyTemplate]:
        with self._read() as conn:
            return PathRepository(conn).list_review_strategies()

    def get_review_strategy(self, template_id: str) -> ReviewStrategyTemplate | None:
        with self._read() as conn:
            return PathRepository(conn).get_review_strategy(template_id)

    def save_review_strategy(self, template: ReviewStrategyTemplate) -> ReviewStrategyTemplate:
        with self._read() as conn:
            with self._db.transaction(connection=conn, mode="IMMEDIATE"):
                return PathRepository(conn).save_review_strategy(template)

    def delete_review_strategy(self, template_id: str) -> bool:
        with self._read() as conn:
            with self._db.transaction(connection=conn, mode="IMMEDIATE"):
                return PathRepository(conn).delete_review_strategy(template_id)

    def put_topic(self, metadata: TopicMetadata, sources: list[TopicSource]) -> MasteryTopic:
        path_id = self._validate_id(metadata.path_id)
        normalized = metadata.model_copy(deep=True)
        normalized.path_id = path_id
        if normalized.map_seed == 0:
            normalized.map_seed = self._default_map_seed(path_id)
        ordered = [source.model_copy(deep=True) for source in sources]
        for index, source in enumerate(ordered):
            source.position = index

        def apply(tx: LearningTransaction) -> None:
            tx.put_topic(normalized, ordered)

        self.mutate(path_id, apply)
        topic = self.get_topic(path_id)
        if topic is None:  # pragma: no cover - transaction guarantees the row
            raise LearningStoreError(f"Failed to persist topic {path_id!r}")
        return topic

    def get_topic(
        self, path_id: str, *, progress: LearningProgress | None = None
    ) -> MasteryTopic | None:
        path_id = self._validate_id(path_id)
        if progress is None:
            progress = self.load(path_id)
        elif progress.book_id != path_id:
            raise ValueError("progress does not belong to the requested topic")
        if progress is None:
            return None
        with self._read() as conn:
            return PathRepository(conn).get_topic(path_id, progress=progress)

    def _topic_from_rows(self, path_id, progress, meta_row, source_rows):
        return PathRepository(None)._topic_from_rows(path_id, progress, meta_row, source_rows)

    def list_topic_snapshots(
        self, *, status: str = "active"
    ) -> list[tuple[LearningProgress, MasteryTopic, int, MasteryInteraction | None]]:
        with self._read() as conn:
            with self._db.transaction(connection=conn, mode="DEFERRED"):
                return PathRepository(conn).list_topic_snapshots(
                    status=status, user_id=self.scope.user_id, workspace_id=self.scope.workspace_id
                )

    @classmethod
    def default_db_path(cls) -> Path:
        return LearningDatabase.default_db_path()

    def has_active_topics(self) -> bool:
        with self._read() as conn:
            return PathRepository(conn).has_active_topics()

    def bind_session(self, path_id: str, session_id: str, *, owns_path: bool = False) -> None:
        """Make ``path_id`` the one path this conversation is on.

        Membership is exclusive and always current: a conversation that moves
        to another path stops being listed under the one it left, so two
        topics can never both claim it. ``owns_path`` is the separate,
        permanent fact that this conversation *created* the path — recorded on
        the path itself, so deleting the conversation still takes its scratch
        path with it after the conversation has moved on.
        """
        path_id = self._validate_id(path_id)
        self._import_legacy_if_needed(path_id)
        session_id = str(session_id or "").strip()
        if not session_id:
            raise ValueError("session_id must not be empty")
        now = time.time()
        current_revision = 0
        released_path_id = ""
        with self._write() as conn:
            previous = (
                PathRepository(conn)
                .path_bind_session_select_path_sessions((session_id,))
                .fetchone()
            )
            if previous is not None and str(previous["path_id"]) != path_id:
                released_path_id = str(previous["path_id"])
                PathRepository(conn).path_bind_session_delete_path_sessions((session_id,))
                released_row = (
                    PathRepository(conn)
                    .path_bind_session_select_paths_2((released_path_id,))
                    .fetchone()
                )
                released_revision = int(released_row["revision"]) if released_row else 0
            row = PathRepository(conn).path_bind_session_select_paths((path_id,)).fetchone()
            if row is None:
                progress = LearningProgress(book_id=path_id)
                progress.version = 1
                progress.updated_at = now
                PathRepository(conn).path_bind_session_insert_paths(
                    (
                        path_id,
                        PathRepository._progress_payload(progress, 1, progress.updated_at),
                        progress.created_at,
                        now,
                    )
                )
                PathRepository(conn).path_bind_session_insert_events((path_id, now))
            PathRepository(conn).path_bind_session_insert_path_sessions(
                (path_id, session_id, now, now)
            )
            if owns_path:
                PathRepository(conn).path_bind_session_update_paths((session_id, path_id))
            current_revision = int(
                PathRepository(conn)
                .path_bind_session_select_paths_3((path_id,))
                .fetchone()["revision"]
            )
        from deeptutor.learning.event_hub import publish_topic_signal

        signals = [(path_id, current_revision, "session.bound")]
        if released_path_id:
            signals.append((released_path_id, released_revision, "session.released"))
        if getattr(self._write_local, "connection", None) is not None:
            self._write_local.signals.extend(signals)
        else:
            for changed_path, revision, reason in signals:
                publish_topic_signal(changed_path, revision, reason, scope=self.event_scope)

    def list_session_ids(self, path_id: str) -> list[str]:
        path_id = self._validate_id(path_id)
        self._import_legacy_if_needed(path_id)
        with self._read() as conn:
            return PathRepository(conn).list_session_ids(path_id)

    def path_id_for_session(self, session_id: str) -> str:
        with self._read() as conn:
            return PathRepository(conn).path_id_for_session(session_id)

    def abandon_session_interactions(
        self, session_id: str, turn_ids: Iterable[str] | None = None
    ) -> list[str]:
        """Abandon the not-final cards the given turns posed in a conversation, on every path."""
        return self._abandon(session_id, turn_ids, deleting=False)

    def abandon_for_deleted_session(self, session_id: str) -> list[str]:
        """A deleted conversation's not-final cards go, and so do legacy unowned cards and
        orphan pending questions on paths only this conversation was bound to."""
        return self._abandon(session_id, None, deleting=True)

    def _abandon(
        self, session_id: str, turn_ids: Iterable[str] | None, *, deleting: bool
    ) -> list[str]:
        session_id = str(session_id or "").strip()
        if not session_id:
            return []
        sole: set[str] = set()
        with self._read() as conn:
            path_ids = {
                str(row["path_id"])
                for row in PathRepository(conn)
                .path_abandon_select_interactions((session_id,))
                .fetchall()
            }
            if deleting:
                for row in (
                    PathRepository(conn)
                    .path_abandon_select_path_sessions((session_id, session_id))
                    .fetchall()
                ):
                    sole.add(str(row["path_id"]))
                path_ids |= sole
        abandoned: list[str] = []
        for path_id in sorted(path_ids):
            owned = path_id in sole

            def mutation(tx: LearningTransaction, owned: bool = owned) -> list[str]:
                ids = tx.abandon_session_interactions(session_id, turn_ids, include_unowned=owned)
                if owned:
                    tx.clear_orphan_pending_question()
                return ids

            _progress, ids = self.mutate(path_id, mutation)
            abandoned.extend(ids)
        return abandoned

    def detach_session(
        self,
        session_id: str,
        *,
        delete_owned_orphans: bool = True,
        strict: bool = False,
        user_id: str,
        workspace_id: str,
        message_ids: Iterable[str] = (),
        change_event_id: str = "",
    ) -> list[str]:
        """Forget this conversation, and delete the scratch path it created.

        Deleting a conversation deletes what only it could see. Its membership
        goes unconditionally; the path goes with it only when this conversation
        created it, nothing was ever built there, and no other conversation has
        since moved onto it.
        """
        session_id = str(session_id or "").strip()
        if not session_id or is_reserved_session_id(session_id):
            return []
        try:
            self.abandon_for_deleted_session(session_id)
        except Exception:
            if strict:
                raise
            logger.exception("failed to abandon the cards of deleted session %s", session_id)
        try:
            self._import_legacy_if_needed(session_id)
        except ValueError:
            pass
        deleted_paths: list[str] = []
        with self._read() as conn:
            with self._db.transaction(connection=conn):
                owned = (
                    PathRepository(conn)
                    .path_detach_session_select_paths((session_id, session_id))
                    .fetchall()
                )
                PathRepository(conn).path_detach_session_delete_path_sessions((session_id,))
                TeachingRepository(conn).materialize_session_voids(session_id)
                records = TeachingRepository(conn).point_session_refs(
                    user_id, workspace_id, session_id
                )
                from deeptutor.learning.condition_store import ConditionRecordStore
                from deeptutor.learning.trait_store import TraitStore

                ConditionRecordStore.delete_session_in(
                    conn,
                    user_id=user_id,
                    workspace_id=workspace_id,
                    session_id=session_id,
                )
                TraitStore.delete_session_in(conn, user_id=user_id, session_id=session_id)
                revoke_turn_focus(
                    conn,
                    session_id=session_id,
                    user_id=user_id,
                    workspace_id=workspace_id,
                    change_event_id=change_event_id,
                    turn_ids=[r["turn_id"] for r in records],
                    message_ids=[
                        *message_ids,
                        *[r["message_id"] for r in records if r["message_id"]],
                    ],
                    now=time.time(),
                )
                CourseRepository(conn).delete_session_bindings(session_id)
                TeachingRepository(conn).purge_session(session_id)
                CourseRepository(conn).delete_session_proposals(session_id)
                CourseRepository(conn).mark_session_deleted(session_id)
                if delete_owned_orphans:
                    for row in owned:
                        path_id = str(row["path_id"])
                        if not self._is_scratch_state(row["state_json"]):
                            continue
                        remaining = (
                            PathRepository(conn)
                            .path_detach_session_select_path_sessions((path_id,))
                            .fetchone()
                        )
                        if remaining is None:
                            PathRepository(conn).path_detach_session_delete_paths((path_id,))
                            deleted_paths.append(path_id)
                RecordCleanup(conn).prune_sources(user_id=user_id)
        for path_id in deleted_paths:
            legacy = self._path(path_id)
            if legacy.exists():
                legacy.unlink()
        return deleted_paths

    def get_interaction(self, path_id: str, interaction_id: str) -> MasteryInteraction | None:
        path_id = self._validate_id(path_id)
        self._import_legacy_if_needed(path_id)
        with self._read() as conn:
            return PathRepository(conn).get_interaction(path_id, interaction_id)

    def get_active_interaction(self, path_id: str) -> MasteryInteraction | None:
        path_id = self._validate_id(path_id)
        self._import_legacy_if_needed(path_id)
        with self._read() as conn:
            return PathRepository(conn).get_active_interaction(path_id)

    def list_interactions(self, path_id: str, *, limit: int = 200) -> list[MasteryInteraction]:
        path_id = self._validate_id(path_id)
        self._import_legacy_if_needed(path_id)
        with self._read() as conn:
            return PathRepository(conn).list_interactions(path_id, limit=limit)

    def list_events(self, path_id: str, *, after_revision: int = 0) -> list[MasteryEvent]:
        path_id = self._validate_id(path_id)
        self._import_legacy_if_needed(path_id)
        with self._read() as conn:
            return PathRepository(conn).list_events(path_id, after_revision=after_revision)


class _DraftOperations:
    def draft_load_choice_rows(self, path_id: str) -> dict[str, tuple[bool, float]]:
        """All rows of ``tm_course_draft_choices`` for the path, marker rows included."""
        with self._read() as conn:
            rows = CourseRepository(conn).select_choice_rows((path_id,)).fetchall()
        return {
            str(row["candidate_id"]): (bool(row["checked"]), float(row["updated_at"]))
            for row in rows
        }

    def record_choices(self, path_id: str, choices: dict[str, bool]) -> None:
        if not choices:
            return
        now = time.time()
        with self._read() as conn:
            CourseRepository(conn).upsert_choices(
                [(path_id, cid, int(bool(value)), now) for cid, value in sorted(choices.items())]
            )

    def draft_load_jev(self, path_id: str) -> dict[str, float]:
        """The cached JEV answers of this topic, by question key (``tm_course_draft_jev``)."""
        with self._read() as conn:
            rows = CourseRepository(conn).select_jev((path_id,)).fetchall()
        return {str(row["question_key"]): float(row["p"]) for row in rows}

    def save_jev(self, path_id: str, answers: dict[str, float]) -> None:
        if not answers:
            return
        now = time.time()
        with self._read() as conn:
            CourseRepository(conn).upsert_jev(
                [(path_id, key, float(p), now) for key, p in sorted(answers.items())]
            )

    def draft_clear_choice(self, path_id: str, candidate_id: str) -> None:
        with self._read() as conn:
            CourseRepository(conn).clear_choice((path_id, candidate_id))

    def apply_source_changes(
        self,
        path_id: str,
        *,
        add: list[Any] = (),  # type: ignore[assignment]
        remove: list[str] = (),  # type: ignore[assignment]
        session_id: str = "",
        turn_id: str = "",
        candidates: list[dict[str, Any]] | None = None,
        preview_id: int | None = None,
        choices: dict[str, bool] | None = None,
    ) -> dict[str, Any]:
        """Add and remove topic sources in one transaction, then re-sync ``course.books``.

        Removing a source also drops it from every knowledge point's ``topic_source_ids``, so
        the outline never points at a material the topic no longer has. Unknown removal ids are refused.
        The learner choice rows (derived ones and explicit ``choices``) and, with a ``preview_id``, the
        commit event are written in the same transaction: all or nothing.
        """
        store = self._learning
        from deeptutor.learning.models import TopicMetadata, TopicSource

        additions = [SourceRules.normalize_add(raw) for raw in add or []]
        removal = list(dict.fromkeys(str(item) for item in remove or [] if str(item or "").strip()))
        if candidates is None:
            try:
                _p, _t, _c, candidates = CourseDraft.draft_candidates(store, path_id)
            except DraftError:
                raise
            except Exception:  # noqa: BLE001 - adding a material must not depend on the matcher
                candidates = []
        additions_meta = [SourceRules.with_candidate(item, candidates) for item in additions]
        result: dict[str, Any] = {"added": [], "removed": [], "unchanged": []}
        removed_sources: list[Any] = []

        def apply(tx: Any) -> None:
            # The topic metadata is read inside the same transaction that writes it.
            row = PathRepository(tx._conn).select_source_edit_metadata((path_id,)).fetchone()
            if row is None:
                raise DraftError("Mastery topic not found", status_code=404)
            metadata = TopicMetadata(
                path_id=path_id,
                goal=row["goal"] or "",
                description=row["description"] or "",
                emoji=row["emoji"] or "🧭",
                map_seed=int(row["map_seed"] or 0),
                status=row["status"] or "active",
                created_at=float(row["created_at"]),
                updated_at=time.time(),
            )
            sources = tx.topic_sources()
            by_id = {source.id: source for source in sources}
            missing = [sid for sid in removal if sid not in by_id]
            if missing:
                raise DraftError(f"unknown topic source ids: {missing}", status_code=404)
            if any(by_id[sid].kind.value == "goal" for sid in removal):
                raise DraftError("the learning goal cannot be removed")
            dropped = set(removal)
            kept = [source for source in sources if source.id not in dropped]
            removed_sources.extend(by_id[sid] for sid in removal)
            result["removed"] = [
                {"id": s.id, "kind": s.kind.value, "source_id": s.source_id}
                for s in removed_sources
            ]
            present = {SourceRules.identity(*SourceRules.source_parts(s)) for s in kept}
            for item, _candidate in additions_meta:
                key = SourceRules.identity(
                    item["kind"].value, item["source_id"], item["metadata"].get("kb_name", "")
                )
                if key in present:
                    result["unchanged"].append(item["source_id"])
                    continue
                source = TopicSource(
                    id=f"source_{uuid.uuid4().hex}",
                    kind=item["kind"],
                    source_id=item["source_id"],
                    label=item["label"],
                    position=len(kept),
                    available=True,
                    metadata=item["metadata"],
                )
                kept.append(source)
                present.add(key)
                result["added"].append(
                    {"id": source.id, "kind": source.kind.value, "source_id": source.source_id}
                )
            changed = bool(result["added"] or result["removed"])
            # Keep the learner's draft choices in step with what the topic now holds (by
            # library), plus the explicit ones, in this transaction.
            rows: dict[str, bool] = {}
            for candidate in candidates:
                if any(SourceRules.matches(candidate, source) for source in removed_sources):
                    rows[candidate["id"]] = False
            for item, candidate in additions_meta:
                if candidate is not None and item["source_id"] not in result["unchanged"]:
                    rows[candidate["id"]] = True
            rows.update(choices or {})
            if not changed and not rows and preview_id is None:
                return
            if changed:
                if dropped:
                    for module in tx.progress.modules:
                        for point in module.knowledge_points:
                            if dropped & set(point.topic_source_ids):
                                point.topic_source_ids = [
                                    sid for sid in point.topic_source_ids if sid not in dropped
                                ]
                tx.put_topic(metadata, kept)
            if rows:
                now = time.time()
                CourseRepository(tx._conn).upsert_source_choices(
                    [(path_id, cid, int(bool(value)), now) for cid, value in sorted(rows.items())]
                )
            if changed or preview_id is not None:
                payload: dict[str, Any] = {"added": result["added"], "removed": result["removed"]}
                if preview_id is not None:
                    payload["preview_id"] = preview_id
                tx.emit(SOURCES_COMMIT_EVENT, payload, session_id=session_id, turn_id=turn_id)

        store.mutate(path_id, apply)
        if result["added"] or result["removed"]:
            CourseDraft.sync_course_books(store, path_id)
        return result

    def draft_preview_source_changes(
        self, path_id: str, *, add: list[Any], remove: list[str], session_id: str
    ) -> dict[str, Any]:
        """The ``mastery_sources`` preview: validate, record the plan, change nothing.

        Additions must be readable by the learner: a matched candidate, or
        any registered library, library document or book they can access; removals must be current
        topic source ids. The plan is stored like a ``mastery_revise`` preview (an event row that
        advances no revision) and only :meth:`commit_source_changes` applies it.
        """
        store = self._learning
        progress, topic, _course, candidates = CourseDraft.draft_candidates(store, path_id)
        by_candidate = {c["id"]: c for c in candidates}
        sources = {source.id: source for source in getattr(topic, "sources", []) or []}
        # A material candidate id (from mastery_status material_candidates) is
        # accepted too, so a recommendation can be unticked or ticked before anything is attached.
        candidate_changes: list[dict[str, Any]] = []
        raw_additions = []
        for raw in add or []:
            cid = str(raw.get("candidate_id") or "") if isinstance(raw, dict) else ""
            if cid and cid in by_candidate:
                candidate_changes.append(
                    {"candidate_id": cid, "checked": True, "title": by_candidate[cid]["title"]}
                )
            elif cid:
                raise DraftError(
                    f"Unknown material candidate id (read it from mastery_status): {cid}"
                )
            else:
                raw_additions.append(raw)
        additions = [SourceRules.normalize_add(raw) for raw in raw_additions]
        removal = []
        for item in dict.fromkeys(str(item) for item in remove or [] if str(item or "").strip()):
            if item in sources:
                removal.append(item)
            elif item in by_candidate:
                candidate_changes.append(
                    {"candidate_id": item, "checked": False, "title": by_candidate[item]["title"]}
                )
            else:
                raise DraftError(
                    "Unknown topic source or material candidate ids (read them from "
                    f"mastery_status): {[item]}"
                )
        if not additions and not removal and not candidate_changes:
            raise DraftError("Nothing to change: pass add and/or remove.")
        both = sorted(
            {c["candidate_id"] for c in candidate_changes if c["checked"]}
            & {c["candidate_id"] for c in candidate_changes if not c["checked"]}
        )
        if both:
            # One change per material.
            raise DraftError(f"The same material is both added and removed: {both}")
        if any(sources[sid].kind.value == "goal" for sid in removal):
            raise DraftError("The learning goal is not a material and cannot be removed.")
        planned_add, outside = CourseDraft._resolve_additions(additions, candidates)
        if outside:
            raise DraftError(
                "Only materials the learner can access can be added: a registered library, one of "
                f"its documents, or one of their books: {outside}"
            )
        planned_remove = [
            {
                "id": sid,
                "kind": sources[sid].kind.value,
                "source_id": sources[sid].source_id,
                "label": sources[sid].label,
            }
            for sid in removal
        ]
        affected = sorted(
            {item["candidate_id"] for item in planned_add if item["candidate_id"]}
            | {item["candidate_id"] for item in candidate_changes}
            | {
                c["id"]
                for c in candidates
                if any(SourceRules.matches(c, sources[sid]) for sid in removal)
            }
        )
        payload = {
            "add": planned_add,
            "remove": planned_remove,
            "candidates": candidate_changes,
            "base_revision": progress.version,
            "affected_candidates": affected,
        }
        with self._read() as conn:
            cursor = PathRepository(conn).insert_source_preview(
                (
                    path_id,
                    progress.version,
                    SOURCES_PREVIEW_EVENT,
                    json.dumps(payload, ensure_ascii=False),
                    session_id,
                    time.time(),
                )
            )
            preview_id = int(cursor.lastrowid)
        return {
            "preview_id": preview_id,
            "add": planned_add,
            "remove": planned_remove,
            # Ticked (true) or unticked (false) recommendations, applied like the card's checkbox.
            "candidates": candidate_changes,
        }

    def draft_pending_preview(self, path_id: str, session_id: str) -> dict[str, Any] | None:
        """This conversation's latest ``mastery_sources`` preview that was never
        committed and can still be committed (not expired, the path has not moved since), or None.
        Deterministic: it reads the preview and commit events, not the conversation."""
        store = self._learning
        if not session_id:
            return None
        progress = store.load(path_id)
        if progress is None:
            return None
        with self._read() as conn:
            row = (
                PathRepository(conn)
                .select_pending_source_preview((path_id, session_id, SOURCES_PREVIEW_EVENT))
                .fetchone()
            )
            if row is None:
                return None
            committed = (
                PathRepository(conn)
                .select_source_preview_commit((path_id, SOURCES_COMMIT_EVENT, int(row["id"])))
                .fetchone()
            )
        if committed is not None or time.time() - float(row["created_at"]) > PREVIEW_TTL_S:
            return None
        plan = json.loads(row["payload_json"])
        if int(plan.get("base_revision", -1)) != progress.version:
            return None
        # The same staleness rule as commit — a learner choice on an affected
        # candidate made after the preview means it can no longer be committed.
        rows = CourseDraft.load_choice_rows(store, path_id)
        created_at = float(row["created_at"])
        if any(
            cid in rows and rows[cid][1] > created_at for cid in plan.get("affected_candidates", [])
        ):
            return None
        return {
            "preview_id": int(row["id"]),
            "add": [
                {"kind": item["kind"], "source_id": item["source_id"], "label": item["label"]}
                for item in plan.get("add", [])
            ],
            "remove": [
                {"id": item["id"], "label": item.get("label", "")}
                for item in plan.get("remove", [])
            ],
            "candidates": [
                {
                    "candidate_id": c["candidate_id"],
                    "checked": c["checked"],
                    "title": c.get("title", ""),
                }
                for c in plan.get("candidates", [])
            ],
            "next_step": (
                "This materials change was previewed but NOT applied. If the learner agreed to it "
                "(including choosing an option that says so), call mastery_sources with "
                "action='commit' and this preview_id now. If they declined, ignore it and do not "
                "mention it again; say it was not applied at most once."
            ),
        }

    def draft_stale_preview_after_build(
        self, path_id: str, session_id: str, before_version: int
    ) -> dict[str, Any] | None:
        """This conversation's uncommitted preview that was made against the
        revision just before a build, and so can no longer be committed. None when there is none."""
        if not session_id:
            return None
        with self._read() as conn:
            row = (
                PathRepository(conn)
                .select_stale_source_preview((path_id, session_id, SOURCES_PREVIEW_EVENT))
                .fetchone()
            )
            if row is None:
                return None
            committed = (
                PathRepository(conn)
                .select_stale_preview_commit((path_id, SOURCES_COMMIT_EVENT, int(row["id"])))
                .fetchone()
            )
        plan = json.loads(row["payload_json"])
        if (
            committed is not None
            or time.time() - float(row["created_at"]) > PREVIEW_TTL_S
            or int(plan.get("base_revision", -1)) != int(before_version)
        ):
            return None
        return {
            "preview_id": int(row["id"]),
            "note": (
                "This mastery_sources preview was made before this build and can no longer be "
                "committed. If the learner agreed to it, preview the same change again and commit "
                "the new preview_id."
            ),
        }

    def draft_commit_source_changes(
        self, path_id: str, preview_id: Any, *, session_id: str, turn_id: str = ""
    ) -> dict[str, Any]:
        """Apply exactly the reviewed preview. An unknown, foreign, expired or stale preview —
        the path moved, or the learner changed an affected candidate since — changes nothing, and
        access is checked again."""
        store = self._learning
        if type(preview_id) is not int or preview_id < 1:
            raise DraftError("Use the integer preview_id returned by a successful preview.")
        with self._read() as conn:
            row = (
                PathRepository(conn)
                .select_source_preview((preview_id, path_id, session_id, SOURCES_PREVIEW_EVENT))
                .fetchone()
            )
            if row is None:
                raise DraftError(
                    "Preview is unavailable in this path/session. Create a fresh preview."
                )
            applied = (
                PathRepository(conn)
                .select_applied_source_preview((path_id, SOURCES_COMMIT_EVENT, preview_id))
                .fetchone()
            )
        plan = json.loads(row["payload_json"])
        created_at = float(row["created_at"])
        if applied is not None:
            return {"preview_id": preview_id, "replayed": True, "added": [], "removed": []}
        if time.time() - created_at > PREVIEW_TTL_S:
            raise DraftError(
                "Preview expired. Create and review a fresh preview before committing."
            )
        progress, _topic, _course, candidates = CourseDraft.draft_candidates(store, path_id)
        if progress.version != int(plan.get("base_revision", -1)):
            raise DraftError(
                "The course changed since this preview. Create and review a fresh preview."
            )
        rows = CourseDraft.load_choice_rows(store, path_id)
        touched = [
            cid
            for cid in plan.get("affected_candidates", [])
            if cid in rows and rows[cid][1] > created_at
        ]
        if touched:
            raise DraftError(
                "The learner changed these materials on the draft card after the preview. "
                "Create and review a fresh preview."
            )
        additions = [SourceRules.normalize_add(item) for item in plan.get("add", [])]
        planned_add, outside = CourseDraft._resolve_additions(additions, candidates)
        if outside:
            raise DraftError(f"These materials are no longer accessible: {outside}")
        by_candidate = {c["id"]: c for c in candidates}
        changes = list(plan.get("candidates", []))
        gone = [
            change["candidate_id"]
            for change in changes
            if change["candidate_id"] not in by_candidate
        ]
        if gone:
            raise DraftError(f"These materials are no longer accessible: {gone}")
        # Ticked and unticked recommendations behave like the card's checkbox, and the
        # whole preview — sources, choice rows and the commit event — lands in one transaction.
        add_items = [
            {k: item[k] for k in ("kind", "source_id", "label", "metadata")} for item in planned_add
        ]
        remove_ids = [item["id"] for item in plan.get("remove", [])]
        sources = list(getattr(_topic, "sources", []) or [])
        for change in changes:
            candidate = by_candidate[change["candidate_id"]]
            matching = [s.id for s in sources if SourceRules.matches(candidate, s)]
            if change["checked"] and not matching:
                add_items.append(CourseDraft.candidate_topic_source(candidate))
            elif not change["checked"]:
                remove_ids.extend(matching)
        result = CourseDraft.apply_source_changes(
            store,
            path_id,
            add=add_items,
            remove=remove_ids,
            session_id=session_id,
            turn_id=turn_id,
            candidates=candidates,
            preview_id=preview_id,
            choices={change["candidate_id"]: bool(change["checked"]) for change in changes},
        )
        return {"preview_id": preview_id, "replayed": False, **result, "candidates": changes}

    @staticmethod
    def draft__versions_rows(conn: Any, path_id: str) -> list[Any]:
        return CourseRepository(conn).select_versions((path_id,)).fetchall()

    @staticmethod
    def draft__snapshot_tx(tx: Any) -> dict[str, Any]:
        """A version snapshot read on the transaction's own connection, so it captures the outline
        and materials exactly as this transaction leaves them."""
        conn = tx._conn
        path_id = tx.progress.book_id
        row = CourseRepository(conn).select_path_course_name((path_id,)).fetchone()
        name = str(row["canonical_name"]) if row is not None else tx.progress.name
        sources = []
        for source in tx.topic_sources():
            if source.kind.value == "goal":
                continue
            sources.append(
                {
                    "id": source.id,
                    "kind": source.kind.value,
                    "source_id": source.source_id,
                    "label": source.label,
                    "available": bool(source.available),
                    "metadata": {
                        key: value
                        for key, value in dict(source.metadata or {}).items()
                        if key in METADATA_KEYS
                    },
                }
            )
        return {
            "name": name,
            "outline": CourseDraft.outline_snapshot(tx.progress),
            "sources": sources,
        }

    @staticmethod
    def draft_record_version_in_tx(
        tx: Any,
        author: str,
        summary: str = "",
        *,
        skip_unchanged: bool = False,
        change_kind: str | None = None,
    ) -> int:
        """Append a version on an open transaction, so it commits (or rolls back) with the map and
        materials it describes. Returns the new version number, or 0 when ``skip_unchanged`` finds
        the draft identical to the latest version."""
        if author not in ("ai", "user"):
            raise DraftError("author must be 'ai' or 'user'")
        conn = tx._conn
        path_id = tx.progress.book_id
        snapshot = CourseDraft._snapshot_tx(tx)
        row = CourseRepository(conn).select_latest_version_snapshot((path_id,)).fetchone()
        if skip_unchanged and row is not None:
            try:
                previous = json.loads(row["snapshot_json"])
            except (TypeError, ValueError):
                previous = None
            if previous == snapshot:
                return 0
        version = int(row["version"]) + 1 if row is not None else 1
        CourseRepository(conn).insert_version(
            (
                path_id,
                version,
                author,
                CourseDraft.clean_summary(summary),
                json.dumps(snapshot, ensure_ascii=False),
                time.time(),
                change_kind,
            )
        )
        return version

    def record_version(
        self,
        path_id: str,
        author: str,
        summary: str = "",
        *,
        snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Append one version of the current draft. Append-only: no version is rewritten."""
        store = self._learning
        if author not in ("ai", "user"):
            raise DraftError("author must be 'ai' or 'user'")
        payload = snapshot if snapshot is not None else CourseDraft.draft_snapshot(store, path_id)
        now = time.time()
        with self._read() as conn:
            with self._db.transaction(connection=conn):
                row = CourseRepository(conn).select_latest_version_number((path_id,)).fetchone()
                version = int(row["latest"] or 0) + 1
                CourseRepository(conn).insert_standalone_version(
                    (
                        path_id,
                        version,
                        author,
                        CourseDraft.clean_summary(summary),
                        json.dumps(payload, ensure_ascii=False),
                        now,
                        None,
                    )
                )
        return {
            "version": version,
            "author": author,
            "summary": str(summary or ""),
            "created_at": now,
            "current": True,
            "snapshot": payload,
        }

    def draft_list_versions(self, path_id: str) -> list[dict[str, Any]]:
        """Every version, oldest first, without snapshot bodies (the list only needs the line per
        version; a snapshot is fetched per version when the learner opens one). v1 is seeded by the
        first build, never by this read."""
        with self._read() as conn:
            rows = CourseDraft._versions_rows(conn, path_id)
        versions = [CourseDraft._public_version(row, include_snapshot=False) for row in rows]
        if versions:
            versions[-1]["current"] = True
        return versions

    def draft_latest_version(self, path_id: str) -> dict[str, Any] | None:
        """The newest version with its snapshot, reading only the max row (this runs on every
        ``mastery_status`` call, so it must not parse the whole history)."""
        with self._read() as conn:
            row = CourseRepository(conn).select_latest_version((path_id,)).fetchone()
        if row is None:
            return None
        return CourseDraft._public_version(row, current=True, include_change_kind=True)

    def draft_get_version(self, path_id: str, version: Any) -> dict[str, Any]:
        """One version with its snapshot, for the read-only view and for restore."""
        if type(version) is not int or version < 1:
            raise DraftError("version must be a positive integer")
        with self._read() as conn:
            row = CourseRepository(conn).select_version((path_id, version)).fetchone()
            latest = CourseRepository(conn).select_current_version_number((path_id,)).fetchone()
        if row is None:
            raise DraftError("That version does not exist", status_code=404)
        return CourseDraft._public_version(
            row, current=int(row["version"]) == int(latest["latest"])
        )

    def write_first_outline(
        self,
        course_id: str,
        install: Callable[[LearningTransaction], Any],
        *,
        read_version: int,
        check_only: bool,
    ) -> None:
        """Run ``install`` on a course without an outline, then record and confirm the result."""
        with self._write():
            course = self.get_course(course_id)
            if course is None or course.status != "active":
                raise CourseNotFoundError(f"no active course {course_id!r}")
            with self.transaction(course.path_id) as tx:
                if tx.base_revision != read_version:
                    raise LearningConflictError(course.path_id, read_version, tx.base_revision)
                if any(module.knowledge_points for module in tx.progress.modules):
                    raise ModeNotApplicableError("The course already has an outline.")
                install(tx)
                if not check_only:
                    self.draft_record_version_in_tx(tx, "ai")
            if not check_only:
                self.confirm_path(course_id)

    def restore_version(self, path_id: str, version: Any) -> dict[str, Any]:
        return self._restore_version(path_id, version, identity_mode="learner")

    def restore_latest_agent_revision(
        self, path_id: str, *, expected_revision: int | None = None
    ) -> dict[str, Any]:
        """Undo only the latest agent outline edit and append the restored state."""
        latest = self.draft_latest_version(path_id)
        if (
            latest is None
            or latest.get("change_kind") != "agent_minor"
            or int(latest["version"]) < 2
        ):
            raise DraftError("There is no latest agent outline edit to undo", status_code=409)
        return self._restore_version(
            path_id,
            int(latest["version"]) - 1,
            allow_confirmed=True,
            latest_agent_version=int(latest["version"]),
            expected_revision=expected_revision,
            identity_mode="explicit",
        )

    def _restore_version(
        self,
        path_id: str,
        version: Any,
        *,
        allow_confirmed: bool = False,
        latest_agent_version: int | None = None,
        expected_revision: int | None = None,
        identity_mode: str = "learner",
    ) -> dict[str, Any]:
        """Restore an old outline, its materials and its name, and append the restore as a new
        version — all in one transaction, so a failure never leaves the outline moved without its
        materials or its history row. A confirmed course is refused."""
        store = self._learning
        from deeptutor.learning.course_store import CourseStore
        from deeptutor.learning.topic_generation import (
            MAX_MODULE_LIMIT,
            TopicGenerationError,
            materialize_modules,
        )

        if type(version) is not int or version < 1:
            raise DraftError("version must be a positive integer")
        course = CourseStore(store).course_for_path(path_id)
        if course is not None and course.path_status == "final" and not allow_confirmed:
            raise DraftError("A confirmed course cannot be restored", status_code=409)
        with self._read() as conn:
            row = CourseRepository(conn).select_restore_version((path_id, version)).fetchone()
        if row is None:
            raise DraftError("That version does not exist", status_code=404)
        saved = json.loads(row["snapshot_json"] or "{}")
        progress = store.load(path_id)
        if progress is None:
            raise DraftError("Mastery topic not found", status_code=404)
        if expected_revision is None:
            expected_revision = progress.version
        inputs = [
            {
                "id": str(module.get("id") or ""),
                "name": str(module.get("name") or ""),
                "objective": str(module.get("objective") or ""),
                "order": index,
                "knowledge_points": [
                    {
                        "id": str(point.get("id") or ""),
                        "name": str(point.get("name") or ""),
                        "type": str(point.get("type") or "concept"),
                        "kind": str(point.get("kind") or ""),
                        "weight": str(point.get("weight") or ""),
                        "learning_objective": point.get("learning_objective"),
                        "prerequisite_ids": list(point.get("prerequisite_ids") or []),
                        "topic_source_ids": list(point.get("topic_source_ids") or []),
                    }
                    for point in module.get("knowledge_points") or []
                ],
            }
            for index, module in enumerate(saved.get("outline") or [])
        ]
        try:
            saved_module_ids = set()
            saved_point_ids = set()
            if identity_mode == "explicit":
                saved_module_ids = {
                    str(module.get("id") or "")
                    for module in saved.get("outline") or []
                    if str(module.get("id") or "")
                }
                saved_point_ids = {
                    str(point.get("id") or "")
                    for module in saved.get("outline") or []
                    for point in module.get("knowledge_points") or []
                    if str(point.get("id") or "")
                }
            modules = materialize_modules(
                path_id,
                inputs,
                strict=True,
                existing_module_ids={module.id for module in progress.modules} | saved_module_ids,
                existing_objective_ids={
                    point.id for module in progress.modules for point in module.knowledge_points
                }
                | saved_point_ids,
                existing_objective_counts={
                    module.id: len(module.knowledge_points) for module in progress.modules
                },
                # The same cap PUT /map uses: a draft the learner could save must be restorable.
                module_limit=MAX_MODULE_LIMIT,
            )
        except TopicGenerationError as exc:
            raise DraftError(str(exc)) from exc
        if identity_mode == "explicit":
            for module, saved_module in zip(modules, saved.get("outline") or []):
                module.order = int(saved_module.get("order", module.order))
        from deeptutor.learning.service import LearningService

        service = LearningService(store)

        def _apply(tx: Any) -> int:
            if tx.base_revision != expected_revision:
                from deeptutor.learning.storage import LearningConflictError

                raise LearningConflictError(path_id, expected_revision, tx.base_revision)
            if latest_agent_version is not None:
                latest_row = CourseRepository(tx._conn).select_latest_version((path_id,)).fetchone()
                if (
                    latest_row is None
                    or int(latest_row["version"]) != latest_agent_version
                    or latest_row["change_kind"] != "agent_minor"
                    or CourseDraft._snapshot_tx(tx)
                    != json.loads(latest_row["snapshot_json"] or "{}")
                ):
                    raise DraftError(
                        "The outline changed after the agent edit; nothing was undone.",
                        status_code=409,
                    )
            # The snapshot carries the ids it had; keep them.
            service._replace_module_set(
                tx, modules, event_type="topic.map_edited", identity_mode=identity_mode
            )
            CourseDraft._restore_sources_tx(tx, path_id, saved.get("sources") or [])
            CourseDraft._restore_name_tx(tx, store, path_id, str(saved.get("name") or ""))
            return CourseDraft.record_version_in_tx(tx, "user", f"Restored from v{version}")

        _progress, new_version = store.mutate(path_id, _apply)
        # course.books is a derived projection; refresh it after the atomic restore commits.
        CourseDraft.sync_course_books(store, path_id)
        return {"restored_from": version, "version": new_version}

    @staticmethod
    def draft__restore_sources_tx(tx: Any, path_id: str, wanted: list[dict[str, Any]]) -> None:
        """Make the attached materials match a snapshot on the open transaction: keep the goal and
        any source the snapshot still names (preserving its id), add the rest, drop the others."""
        from deeptutor.learning.models import TopicMetadata, TopicSource, TopicSourceKind

        conn = tx._conn
        row = PathRepository(conn).select_restore_metadata((path_id,)).fetchone()
        if row is None:
            raise DraftError("Mastery topic not found", status_code=404)
        metadata = TopicMetadata(
            path_id=path_id,
            goal=row["goal"] or "",
            description=row["description"] or "",
            emoji=row["emoji"] or "🧭",
            map_seed=int(row["map_seed"] or 0),
            status=row["status"] or "active",
            created_at=float(row["created_at"]),
            updated_at=time.time(),
        )
        wanted_keys = {
            SourceRules.identity(
                str(item.get("kind") or ""),
                str(item.get("source_id") or ""),
                str((item.get("metadata") or {}).get("kb_name") or ""),
            ): item
            for item in wanted
            if str(item.get("kind") or "") and str(item.get("source_id") or "")
        }
        kept: list[Any] = []
        present: set[Any] = set()
        removed_ids: set[str] = set()
        for source in tx.topic_sources():
            if source.kind.value == "goal":
                kept.append(source)
                continue
            key = SourceRules.identity(*SourceRules.source_parts(source))
            if key in wanted_keys:
                kept.append(source)
                present.add(key)
            else:
                removed_ids.add(source.id)
        for key, item in wanted_keys.items():
            if key in present:
                continue
            kept.append(
                TopicSource(
                    id=f"source_{uuid.uuid4().hex}",
                    kind=TopicSourceKind(str(item["kind"])),
                    source_id=str(item["source_id"]),
                    label=str(item.get("label") or item["source_id"]),
                    position=len(kept),
                    available=bool(item.get("available", True)),
                    metadata={
                        k: v
                        for k, v in dict(item.get("metadata") or {}).items()
                        if k in METADATA_KEYS
                    },
                )
            )
        if removed_ids:
            for module in tx.progress.modules:
                for point in module.knowledge_points:
                    if removed_ids & set(point.topic_source_ids):
                        point.topic_source_ids = [
                            sid for sid in point.topic_source_ids if sid not in removed_ids
                        ]
        tx.put_topic(metadata, kept)

    @staticmethod
    def draft__restore_name_tx(tx: Any, store: Any, path_id: str, name: str) -> None:
        """Restore the course's canonical name (and the path's display name) on the open
        transaction. A name that now collides with another course is left as it is."""
        from deeptutor.learning.course_models import CourseNameKey
        from deeptutor.learning.course_store import CourseStore

        name = str(name or "").strip()[: CourseStore.MAX_NAME_CHARS]
        if not name:
            return
        conn = tx._conn
        row = CourseRepository(conn).select_restore_course((path_id,)).fetchone()
        if row is None:
            tx.progress.name = name
            tx.touch()
            return
        if name == str(row["canonical_name"]):
            tx.progress.name = name
            tx.touch()
            return
        try:
            new_key = CourseNameKey.require(name, field="canonical_name")
        except Exception:  # noqa: BLE001 - an unusable name keeps the current one
            return
        courses = CourseStore(store)
        course_id = str(row["course_id"])
        discipline = str(row["discipline"])
        if courses._collision(conn, discipline, [new_key], exclude_course_id=course_id) is not None:
            return
        now = time.time()
        CourseRepository(conn).demote_canonical_alias((course_id,))
        CourseRepository(conn).delete_restore_alias((course_id, new_key))
        courses._insert_alias(
            conn, course_id, str(row["user_id"]), discipline, name, new_key, "canonical", now
        )
        CourseRepository(conn).restore_name((name, new_key, course_id))
        tx.progress.name = name
        tx.touch()

    def draft__attempts(self, path_id: str) -> int | None:
        """Attempts made so far for the pending first-build attachment, or None (no marker).
        The marker row's ``checked`` column holds the count."""
        with self._read() as conn:
            row = (
                CourseRepository(conn)
                .select_attachment_attempts((path_id, PENDING_ATTACH))
                .fetchone()
            )
        return None if row is None else int(row["checked"])

    def draft__set_attempts(self, path_id: str, attempts: int) -> None:
        with self._read() as conn:
            CourseRepository(conn).set_attachment_attempts(
                (path_id, PENDING_ATTACH, int(attempts), time.time())
            )


class _ImportReadProbe:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def alias_matches(self, key: str) -> list[dict[str, Any]]:
        return CourseRepository(self._connection).alias_matches(key)

    def active_courses_with_aliases(self) -> list[dict[str, Any]]:
        return CourseRepository(self._connection).active_courses_with_aliases()

    def imported_path_state(
        self, path_id: str, event_type: str
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        return PathRepository(self._connection).imported_path_state(path_id, event_type)


class LearningApplication(
    TurnOperations, _CourseOperations, _TeachingOperations, _PathOperations, _DraftOperations
):
    """Compose repository operations on a workspace database."""

    def __init__(
        self,
        database: LearningDatabase,
        *,
        scope: SessionScope | None,
        learning_store: Any = None,
        settings: CourseMatchSettings | None = None,
    ) -> None:
        self._scope = scope
        self._database = database
        self._write_local = threading.local()
        if learning_store is None:
            from deeptutor.learning.storage import LearningStore

            learning_store = LearningStore.__new__(LearningStore)
            learning_store._database = database
            learning_store._scope = scope
        self._learning = learning_store
        self._settings = settings or CourseMatchSettings()
        self._ingest_attempt = self._ingest_once

    @property
    def scope(self) -> SessionScope:
        return self._scope if self._scope is not None else self._learning.scope

    def _point_owner_id(
        self, conn: sqlite3.Connection, *, course_id: str = "", path_id: str = ""
    ) -> str:
        user_id = self.scope.user_id
        owner_id = getattr(self._learning, "_storage_owner_id", None)
        if owner_id is None and user_id != "local-admin":
            from deeptutor.access.account import get_current_user_or_none

            user = get_current_user_or_none()
            if user is not None and user.id == user_id:
                owner_id = user.scope.user_id
                self._learning._storage_owner_id = owner_id
        if (owner_id or user_id) == "local-admin":
            row = conn.execute(
                "SELECT user_id FROM tm_courses WHERE course_id=? OR path_id=?",
                (course_id, path_id),
            ).fetchone()
            if row is not None and row["user_id"] == "local-admin":
                return "local-admin"
        return user_id

    @contextmanager
    def _point_read(self) -> Iterator[sqlite3.Connection]:
        with self._read() as conn:
            nested = conn.in_transaction
            with self._database.transaction(connection=conn, mode=None if nested else "DEFERRED"):
                yield conn

    @contextmanager
    def import_probe(self) -> Iterator[_ImportReadProbe]:
        with self._read() as conn:
            yield _ImportReadProbe(conn)

    @staticmethod
    def reset_point_records(tx: LearningTransaction) -> None:
        TeachingRepository(tx._conn).reset_points(
            tx.progress.book_id, tx.scope.user_id, tx.scope.workspace_id
        )
        tx.progress._point_records = []
        tx.progress._navigation_deferred_before = {}

    @staticmethod
    def record_point_navigation(
        tx: LearningTransaction,
        *,
        kp_id: str,
        navigation: str,
        session_id: str,
        turn_id: str,
        note: str = "",
    ) -> None:
        """Attach student navigation to its admitted turn in the current transaction."""
        repo = TeachingRepository(tx._conn)
        turn = repo.point_turn_context(session_id, turn_id)
        if turn is None:
            raise ValueError("Navigation requires an active course turn")
        if kp_id not in {kp.id for m in tx.progress.modules for kp in m.knowledge_points}:
            raise ValueError("Unknown navigation point")
        changed = repo.append_navigation(
            user_id=tx.scope.user_id,
            workspace_id=tx.scope.workspace_id,
            course_id=turn["course_id"],
            path_id=tx.progress.book_id,
            kp_id=kp_id,
            session_id=session_id,
            turn_id=turn_id,
            navigation=navigation,
            occurred_at=turn["created_at"],
            created_at=time.time(),
            note=note,
        )
        repo.project_points(
            tx.progress, user_id=tx.scope.user_id, workspace_id=tx.scope.workspace_id
        )
        if changed:
            tx.touch()
            tx.emit(
                "point.navigation",
                {"kp_id": kp_id, "navigation": navigation},
                session_id=session_id,
                turn_id=turn_id,
            )

    def turn_course_id(self, session_id: str, turn_id: str) -> str:
        """The course a recorded turn ran in, or ``""`` when the turn has none or is unknown."""
        from deeptutor.learning.point_learning import PointLearningUnavailable

        try:
            with self._read() as conn:
                row = TeachingRepository(conn).point_turn_context(session_id, turn_id)
        except (sqlite3.OperationalError, FileNotFoundError) as exc:
            raise PointLearningUnavailable("Point learning library unavailable") from exc
        return str(row["course_id"] or "") if row is not None else ""

    def read_point_records(
        self, course_id: str, kp_ids: list[str], *, user_id: str, workspace_id: str
    ) -> tuple[Any, list[dict[str, Any]]]:
        from deeptutor.learning.point_learning import PointLearningUnavailable

        if not user_id or (user_id, workspace_id) != (self.scope.user_id, self.scope.workspace_id):
            raise PointLearningUnavailable("Point learning scope unavailable")
        try:
            with self._point_read() as conn:
                if (
                    conn.execute(
                        "SELECT 1 FROM mastery_schema_migrations WHERE name=?",
                        ("point_learning_records_v1",),
                    ).fetchone()
                    is None
                ):
                    raise PointLearningUnavailable("Point learning migration is unavailable")
                course = (
                    CourseRepository(conn)
                    .course_set_status_select_courses_2((course_id,))
                    .fetchone()
                )
                owner_id = self._point_owner_id(conn, course_id=course_id)
                if course is None or course["user_id"] not in ("", owner_id):
                    raise PointLearningUnavailable("Course unavailable")
                path_id = str(course["path_id"])
                progress = PathRepository(conn).load(path_id, project=False)
                if progress is None or progress.off_course:
                    raise PointLearningUnavailable("Course outline unavailable")
                ids = {kp.id for m in progress.modules for kp in m.knowledge_points}
                if not set(kp_ids) <= ids:
                    raise PointLearningUnavailable("Knowledge point unavailable")
                TeachingRepository(conn).project_points(
                    progress, user_id=owner_id, workspace_id=workspace_id
                )
                return progress, [
                    {k: v for k, v in r.items() if k not in ("turn_created_at", "turn_order")}
                    for r in progress._point_records
                    if r["entry_type"] != "navigation"
                ]
        except (sqlite3.OperationalError, FileNotFoundError) as exc:
            raise PointLearningUnavailable("Point learning library unavailable") from exc

    def read_off_course_point_records(self, path_id: str, kp_id: str) -> list[dict[str, Any]]:
        with self._point_read() as conn:
            progress = PathRepository(conn).load(path_id, project=False)
            if progress is None or not progress.off_course:
                return []
            point_ids = {
                point.id for module in progress.modules for point in module.knowledge_points
            }
            if kp_id not in point_ids:
                return []
            return [
                row
                for row in TeachingRepository(conn).point_records(
                    path_id, self.scope.user_id, self.scope.workspace_id
                )
                if row["kp_id"] == kp_id and row["entry_type"] != "navigation"
            ]

    @contextmanager
    def point_record_pages(
        self,
        course_id: str,
        kp_id: str,
        *,
        user_id: str,
        workspace_id: str,
    ) -> Iterator[tuple[Any, Callable[[tuple[float, int] | None, int], list[dict[str, Any]]]]]:
        """Keep bounded point-record pages on one connection and one deferred read snapshot."""
        from deeptutor.learning.point_learning import PointLearningUnavailable

        if not user_id or (user_id, workspace_id) != (self.scope.user_id, self.scope.workspace_id):
            raise PointLearningUnavailable("Point learning scope unavailable")
        try:
            with self._point_read() as conn:
                if (
                    conn.execute(
                        "SELECT 1 FROM mastery_schema_migrations WHERE name=?",
                        ("point_learning_records_v1",),
                    ).fetchone()
                    is None
                ):
                    raise PointLearningUnavailable("Point learning migration is unavailable")
                course = (
                    CourseRepository(conn)
                    .course_set_status_select_courses_2((course_id,))
                    .fetchone()
                )
                owner_id = self._point_owner_id(conn, course_id=course_id)
                if course is None or course["user_id"] not in ("", owner_id):
                    raise PointLearningUnavailable("Course unavailable")
                path_id = str(course["path_id"])
                progress = PathRepository(conn).load(path_id, project=False)
                if progress is None or progress.off_course:
                    raise PointLearningUnavailable("Course outline unavailable")
                ids = {kp.id for module in progress.modules for kp in module.knowledge_points}
                if kp_id not in ids:
                    raise PointLearningUnavailable("Knowledge point unavailable")
                repository = TeachingRepository(conn)

                def read_page(before: tuple[float, int] | None, limit: int) -> list[dict[str, Any]]:
                    return repository.point_record_page(
                        path_id,
                        kp_id,
                        user_id=owner_id,
                        workspace_id=workspace_id,
                        before=before,
                        limit=limit,
                    )

                yield progress, read_page
        except (sqlite3.OperationalError, FileNotFoundError) as exc:
            raise PointLearningUnavailable("Point learning library unavailable") from exc

    @property
    def _db(self):
        return self._database

    @property
    def _root(self):
        return self._database._root

    @property
    def event_scope(self):
        return self._database.event_scope

    @contextmanager
    def _read(self, *, busy_timeout_ms: int | None = None) -> Iterator[sqlite3.Connection]:
        existing = getattr(self._write_local, "connection", None)
        if existing is not None:
            yield existing
            return
        with self._database.store_connection(
            self._learning, busy_timeout_ms=busy_timeout_ms
        ) as conn:
            yield conn

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        existing = getattr(self._write_local, "connection", None)
        if existing is not None:
            yield existing
            return
        signals = []
        with self._read() as conn:
            with self._database.transaction(connection=conn):
                self._write_local.connection = conn
                self._write_local.signals = signals
                try:
                    yield conn
                finally:
                    self._write_local.connection = None
                    self._write_local.signals = None
        from deeptutor.learning.event_hub import publish_topic_signal

        for path_id, revision, reason in signals:
            try:
                publish_topic_signal(path_id, revision, reason, scope=self.event_scope)
            except Exception:
                logger.exception("Post-commit topic notification failed for %s", path_id)

    def abandon_session_interactions(
        self, session_id: str, turn_ids: Iterable[str] | None = None, *, deleting: bool = False
    ) -> list[str]:
        return self._abandon(session_id, turn_ids, deleting=deleting)

    def resolve_record_detail_ref(self, session_id: str, turn_id: str, ref: str, *, now: float):
        """Authorize the requested ref first, then read already-issued evidence links."""
        from deeptutor.learning.turn_record_repository import TurnRecordRepository

        with self._point_read() as conn:
            if TeachingRepository(conn).point_revoked(
                self.scope.user_id, self.scope.workspace_id, session_id, turn_id
            ):
                return None, []
            repository = TurnRecordRepository(conn)
            pointer = repository.lookup(
                user_id=self.scope.user_id,
                session_id=session_id,
                turn_id=turn_id,
                ref=ref,
                now=now,
            )
            if pointer is None:
                return None, []
            return pointer, repository.issued(
                user_id=self.scope.user_id, session_id=session_id, turn_id=turn_id, now=now
            )

    def record_detail_live_turns(
        self, session_id: str, messages_by_turn: dict[str, list[str]]
    ) -> set[str]:
        """Exclude revoked turns/messages even while source cleanup is pending.

        An empty turn ID identifies legacy groups: each message receipt still applies.
        """
        with self._point_read() as conn:
            repository = TeachingRepository(conn)
            return {
                turn_id
                for turn_id, message_ids in messages_by_turn.items()
                if not any(
                    repository.point_revoked(
                        self.scope.user_id, self.scope.workspace_id, session_id, turn_id, message_id
                    )
                    for message_id in message_ids
                )
            }

    def record_detail_point(self, path_id: str, kp_id: str):
        """Recheck path ownership and return the current condition definition, if live."""
        with self._read() as conn:
            progress = PathRepository(conn).owned_record_path(
                path_id, user_id=self.scope.user_id, workspace_id=self.scope.workspace_id
            )
            if progress is None:
                return None
            return next(
                (
                    point
                    for module in progress.modules
                    for point in module.knowledge_points
                    if point.id == kp_id
                ),
                None,
            )

    def conversation_record_summaries(self, session_id: str) -> dict[str, str]:
        with self._read() as conn:
            return TeachingRepository(conn).conversation_summaries(
                session_id, user_id=self.scope.user_id, workspace_id=self.scope.workspace_id
            )

    def session_map(self) -> tuple[list[dict[str, Any]], dict[str, str]]:
        with self._read() as conn:
            return CourseRepository(conn).session_map()

    def apply_session_deletion(self, event: SessionDeleted) -> None:
        """Apply existing detach semantics, then durably record successful cleanup.

        The scoped session dispatcher serializes delivery and reconciliation.
        Failure before the receipt leaves idempotent detach work retryable.
        """
        fingerprint = json.dumps(asdict(event), sort_keys=True)
        with self._read() as conn:
            repository = CourseRepository(conn)
            previous = repository.deletion_receipt(
                event.user_id, event.workspace_id, event.event_id
            )
            if previous is not None:
                if previous != fingerprint:
                    raise ValueError("Conflicting academic deletion identity")
                return
            if repository.session_cleanup_completed(
                event.user_id, event.workspace_id, event.session_id
            ):
                return
        self._learning.detach_session(
            event.session_id,
            strict=True,
            user_id=event.user_id,
            workspace_id=event.workspace_id,
            change_event_id=event.event_id,
        )
        with self._write() as conn:
            CourseRepository(conn).record_session_cleanup(
                event.user_id, event.workspace_id, event.event_id, event.session_id, fingerprint
            )

    def session_cleanup_references(self, *, after: str, limit: int) -> tuple[str, ...]:
        """Return a bounded detached page for session deletion reconciliation."""
        if not 1 <= limit <= 1000:
            raise ValueError("Batch size must be in 1..1000")
        with self._read() as conn:
            return CourseRepository(conn).session_cleanup_references(after, limit)

    def evidence_timestamps(self, start: float, end: float) -> list[float]:
        with self._read() as conn:
            return PathRepository(conn).evidence_timestamps(start, end)

    def notation_items(self, course_id: str, limit: int) -> list[dict[str, Any]]:
        with self._read() as conn:
            return TeachingRepository(conn).notation_items(course_id, limit)

    def seen_exercises(
        self, *, path_id: str = "", user_id: str = ""
    ) -> tuple[set[str], set[tuple[str, str]]]:
        with self._read() as conn:
            teaching = TeachingRepository(conn)
            return (
                teaching.seen_exercise_ids(path_id=path_id)
                | teaching.answer_shown_exercise_ids(user_id=user_id),
                teaching.answers_seen_chapters(user_id=user_id),
            )

    def dependency_references(self) -> tuple[set[str], list[tuple[str, str]]]:
        with self._database.connect(initialize=False) as conn:
            sessions, sources = PathRepository(conn).dependency_references()
            sessions |= CourseRepository(conn).dependency_session_ids()
            return sessions, sources

    def alias_matches(
        self, key: str, *, discipline: str | None = None, read_only: bool = False
    ) -> list[dict[str, Any]]:
        with self._database.connect(initialize=False, read_only=read_only) as conn:
            return CourseRepository(conn).alias_matches(key, discipline=discipline)

    def has_alias(self, key: str, *, discipline: str, read_only: bool = False) -> bool:
        with self._database.connect(initialize=False, read_only=read_only) as conn:
            return CourseRepository(conn).has_alias(key, discipline=discipline)

    def teaching_events_with_deleted_sessions(
        self, source: str, where: str, params: tuple[Any, ...]
    ) -> list[dict[str, Any]]:
        with self._read() as conn:
            return [
                dict(row)
                for row in CourseRepository(conn)
                .teaching_events_select_deleted_sessions(source, where, params)
                .fetchall()
            ]

    def active_courses_with_aliases(self) -> list[dict[str, Any]]:
        with self._read() as conn:
            return CourseRepository(conn).active_courses_with_aliases()

    def imported_path_state(
        self, path_id: str, event_type: str
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        with self._read() as conn:
            return PathRepository(conn).imported_path_state(path_id, event_type)

    def rebind_workspace_urls(self, target_id: str) -> None:
        with self._database.maintenance_transaction() as conn:
            owners = (
                PathRepository(conn),
                CourseRepository(conn),
                TeachingRepository(conn),
            )
            for table, column in self._database.text_columns(conn):
                for repository in owners:
                    if table in repository.URL_TABLES:
                        repository.rebind_workspace_urls(table, column, target_id)
                        break
                else:
                    self._database.rebind_auxiliary_urls(conn, table, column, target_id)
