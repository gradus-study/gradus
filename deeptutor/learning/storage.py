# Modified by the Gradus project, 2026.
"""Transactional persistence for Mastery Path learning records.

The original implementation rewrote one JSON file per path.  A process-local
lock made each individual replace atomic, but two sessions could still load
the same revision and silently overwrite one another.  This module keeps the
public ``LearningStore`` API while moving the source of truth to a small,
workspace-scoped SQLite database with real compare-and-swap semantics.

Legacy ``<path-id>.json`` files are imported lazily and archived under
``.legacy/``.  ``LearningProgress.pending_question`` remains synchronized for
compatibility while the durable ``mastery_interactions`` table owns the
question lifecycle and idempotency record.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
import json
import logging
from pathlib import Path
import sqlite3
import time
from typing import TYPE_CHECKING, Any, TypeVar

from deeptutor.learning.db import (
    LearningDatabase,
)
from deeptutor.learning.db import (
    _initialized_db_paths as _initialized_db_paths,
)
from deeptutor.learning.db import (
    _schema_lock as _schema_lock,
)
from deeptutor.learning.models import (
    InteractionStatus,
    LearningEvidence,
    LearningProgress,
    MasteryEvent,
    MasteryInteraction,
    MasteryTopic,
    ReviewStrategyTemplate,
    TopicMetadata,
    TopicSource,
)
from deeptutor.learning.path_repository import (
    _ACTIVE_INTERACTION_STATES,
    LearningConflictError,
    LearningStoreError,
    PathRepository,
)
from deeptutor.services.file_io import atomic_write_text as _atomic_write_text
from deeptutor.services.path_service import get_path_service as get_path_service
from deeptutor.services.session.events import SessionDeleted, SessionScope

if TYPE_CHECKING:
    from deeptutor.learning.application import LearningApplication

logger = logging.getLogger(__name__)


_T = TypeVar("_T")


class LearningTransaction:
    """Unit-of-work over one locked ``LearningProgress`` aggregate.

    Domain services mutate :attr:`progress`, call :meth:`touch`, update any
    interaction rows, and enqueue public events.  The store commits all of it
    with one revision bump or rolls everything back.
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        progress: LearningProgress,
        *,
        created: bool,
        scope: SessionScope,
    ) -> None:
        self._conn = conn
        self.scope = scope
        self.progress = progress
        self.base_revision = int(progress.version)
        self.changed = created
        self._events: list[tuple[str, dict[str, Any], str, str]] = []
        if created:
            self.emit("path.created", {})

    def touch(self) -> None:
        self.changed = True

    def emit(
        self,
        event_type: str,
        payload: dict[str, Any] | None = None,
        *,
        session_id: str = "",
        turn_id: str = "",
    ) -> None:
        event_name = str(event_type or "").strip()
        if not event_name:
            raise ValueError("event_type must not be empty")
        self.changed = True
        self._events.append(
            (event_name, dict(payload or {}), str(session_id or ""), str(turn_id or ""))
        )

    @property
    def events(self) -> list[tuple[str, dict[str, Any], str, str]]:
        return list(self._events)

    def record_module_preview(self, payload: dict[str, Any], *, session_id: str) -> int:
        """Persist a draft without modifying progress or publishing a new revision."""
        cursor = PathRepository(self._conn).path_record_module_preview_insert_events(
            (
                self.progress.book_id,
                self.base_revision,
                json.dumps(payload, ensure_ascii=False, allow_nan=False),
                session_id,
                time.time(),
            )
        )
        return int(cursor.lastrowid)

    def module_preview(self, preview_id: int, *, session_id: str) -> dict[str, Any]:
        if type(preview_id) is not int or preview_id < 1:
            raise ValueError("Use the integer preview_id returned by a successful preview.")
        row = (
            PathRepository(self._conn)
            .path_module_preview_select_events((preview_id, self.progress.book_id, session_id))
            .fetchone()
        )
        if row is None:
            raise ValueError("Preview is unavailable in this path/session. Create a fresh preview.")
        applied = (
            PathRepository(self._conn)
            .path_module_preview_select_events_2((self.progress.book_id, preview_id))
            .fetchone()
        )
        if applied is None and time.time() - float(row["created_at"]) > 3600:
            raise ValueError(
                "Preview expired. Create and review a fresh preview before committing."
            )
        return {
            **json.loads(row["payload_json"]),
            "committed_revision": int(applied["revision"]) if applied else None,
        }

    @staticmethod
    def _interaction_from_row(row: sqlite3.Row | None) -> MasteryInteraction | None:
        if row is None:
            return None
        question = json.loads(row["question_json"])
        grouped = question.get("question_type") == "group"
        return MasteryInteraction(
            interaction_id=row["interaction_id"],
            path_id=row["path_id"],
            question=question,
            status=InteractionStatus(row["status"]),
            session_id=row["session_id"] or "",
            turn_id=row["turn_id"] or "",
            user_answer="" if grouped else row["user_answer"] or "",
            answers=json.loads(row["user_answer"] or "{}") if grouped else {},
            result=json.loads(row["result_json"] or "{}"),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
        )

    def get_interaction(self, interaction_id: str) -> MasteryInteraction | None:
        row = (
            PathRepository(self._conn)
            .path_get_interaction_select_interactions((str(interaction_id), self.progress.book_id))
            .fetchone()
        )
        return self._interaction_from_row(row)

    def active_interaction(self) -> MasteryInteraction | None:
        placeholders = ",".join("?" for _ in _ACTIVE_INTERACTION_STATES)
        row = (
            PathRepository(self._conn)
            .path_active_interaction_select_interactions(
                placeholders, (self.progress.book_id, *_ACTIVE_INTERACTION_STATES)
            )
            .fetchone()
        )
        return self._interaction_from_row(row)

    def put_interaction(self, interaction: MasteryInteraction) -> None:
        if interaction.path_id != self.progress.book_id:
            raise ValueError("interaction path_id does not match transaction path")
        PathRepository(self._conn).put_interaction(interaction)
        from deeptutor.learning.teaching_repository import TeachingRepository

        TeachingRepository(self._conn).append_point_answer(
            interaction, user_id=self.scope.user_id, workspace_id=self.scope.workspace_id
        )
        self.touch()

    def abandon_active_interactions(self) -> int:
        placeholders = ",".join("?" for _ in _ACTIVE_INTERACTION_STATES)
        cursor = PathRepository(self._conn).path_abandon_active_interactions_update_interactions(
            placeholders,
            (
                InteractionStatus.ABANDONED.value,
                time.time(),
                self.progress.book_id,
                *_ACTIVE_INTERACTION_STATES,
            ),
        )
        if cursor.rowcount:
            self.touch()
        return int(cursor.rowcount)

    @staticmethod
    def posing_turn_id(interaction: MasteryInteraction) -> str:
        """The turn that posed the card. ``turn_id`` moves to the answering turn, so it is only a fallback."""
        question = interaction.question
        for candidate in (question, *(question.questions or [])):
            posed = str((candidate.assistance_context or {}).get("turn_id") or "")
            if posed:
                return posed
        return str(interaction.turn_id or "")

    def abandon_session_interactions(
        self,
        session_id: str,
        turn_ids: Iterable[str] | None = None,
        *,
        include_unowned: bool = False,
    ) -> list[str]:
        """Abandon this chat's interactions that are not final, never scoring them.

        Covers registered, awaiting and answered-but-not-final cards (pending, low confidence, under
        review). Graded interactions stay. ``turn_ids`` narrows it to the cards those turns POSED (never
        the answering turn). ``include_unowned`` also takes legacy cards with no session. A pending
        question that is one of the abandoned cards is cleared. Returns their ids.
        """
        session_id = str(session_id or "").strip()
        if not session_id:
            return []
        wanted = None if turn_ids is None else {str(t) for t in turn_ids if str(t)}
        if wanted is not None and not wanted:
            return []
        placeholders = ",".join("?" for _ in _ACTIVE_INTERACTION_STATES)
        rows = (
            PathRepository(self._conn)
            .path_abandon_session_interactions_select_interactions(
                include_unowned,
                placeholders,
                (self.progress.book_id, *_ACTIVE_INTERACTION_STATES, session_id),
            )
            .fetchall()
        )
        reason = "conversation_removed" if wanted is None else "turn_removed"
        ids: list[str] = []
        for row in rows:
            interaction = self._interaction_from_row(row)
            posed = self.posing_turn_id(interaction)
            if wanted is not None and posed not in wanted:
                continue
            PathRepository(self._conn).path_abandon_session_interactions_update_interactions(
                (InteractionStatus.ABANDONED.value, time.time(), interaction.interaction_id)
            )
            ids.append(interaction.interaction_id)
            pending = self.progress.pending_question
            if pending is not None and pending.question_id == interaction.interaction_id:
                self.progress.pending_question = None
            self.emit(
                "interaction.abandoned",
                {"interaction_id": interaction.interaction_id, "reason": reason, "turn_id": posed},
                session_id=session_id,
            )
        if ids:
            self.touch()
        return ids

    def clear_orphan_pending_question(self) -> bool:
        """A pending question with no interaction row behind it (legacy data) is dropped."""
        pending = self.progress.pending_question
        if pending is None or self.get_interaction(pending.question_id) is not None:
            return False
        self.progress.pending_question = None
        self.touch()
        return True

    def put_topic(self, metadata: TopicMetadata, sources: list[TopicSource]) -> None:
        if metadata.path_id != self.progress.book_id:
            raise ValueError("topic metadata path_id does not match transaction path")
        PathRepository(self._conn).put_topic(metadata, sources)
        self.touch()
        self.emit("topic.updated", {"source_count": len(sources), "status": metadata.status})

    def topic_sources(self) -> list[TopicSource]:
        """Read this path's source set on the transaction connection."""

        rows = (
            PathRepository(self._conn)
            .path_topic_sources_select_topic_sources((self.progress.book_id,))
            .fetchall()
        )
        return [
            TopicSource(
                id=row["source_id"],
                kind=row["kind"],
                source_id=row["external_id"] or "",
                label=row["label"],
                excerpt=row["excerpt"] or "",
                position=int(row["position"]),
                available=bool(row["available"]),
                metadata=json.loads(row["metadata_json"] or "{}"),
                created_at=float(row["created_at"]),
            )
            for row in rows
        ]


class LearningStore:
    """Workspace-scoped transactional store for Mastery Path state."""

    _DB_FILENAME = "mastery.sqlite3"
    #: Default SQLite lock wait. Read-only probes may ask ``_connect`` for a shorter one.
    DEFAULT_BUSY_TIMEOUT_MS = 30000

    @property
    def _application(self) -> LearningApplication:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication(self._db, learning_store=self, scope=getattr(self, "_scope", None))

    def __init__(self, root: Path | None = None, *, initialize: bool = True,
                 scope: SessionScope | None = None) -> None:
        self._scope = scope
        self._database = LearningDatabase(root, initialize=initialize)

    @property
    def scope(self) -> SessionScope:
        scope = getattr(self, "_scope", None)
        if scope is None:
            from deeptutor.access.account import get_current_user
            from deeptutor.services.workspace.context import current_workspace_id

            user = get_current_user()
            scope = SessionScope(user.id, current_workspace_id())
            self._storage_owner_id = user.scope.user_id
            self._scope = scope
        return scope

    @property
    def db_path(self) -> Path:
        return self._db.db_path

    @property
    def event_scope(self) -> str:
        """Stable workspace identity used by the process-local wake-up hub."""

        return self._db.event_scope

    @property
    def _db(self) -> LearningDatabase:
        # SDK subclasses sometimes bypass __init__; preserve their lazy connection behavior.
        if not hasattr(self, "_database"):
            self._database = LearningDatabase(initialize=False)
            self._database._initialize_on_connect = True
        return self._database

    @property
    def _root(self) -> Path:
        return self._db._root

    @_root.setter
    def _root(self, value: Path) -> None:
        if not hasattr(self, "_database"):
            self._database = LearningDatabase(value, initialize=False)
            self._database._initialize_on_connect = True
        else:
            self._database._root = Path(value)

    @property
    def _initialized(self) -> bool:
        return self._db._initialized

    @_initialized.setter
    def _initialized(self, value: bool) -> None:
        self._db._initialized = value

    @property
    def _initialize_on_connect(self) -> bool:
        return self._db._initialize_on_connect

    @_initialize_on_connect.setter
    def _initialize_on_connect(self, value: bool) -> None:
        self._db._initialize_on_connect = value

    def _path(self, book_id: str) -> Path:
        """Return the legacy JSON location after validating the public id."""
        return self._application._path(book_id)

    _validate_id = staticmethod(PathRepository._validate_id)

    def _ensure_initialized(self) -> None:
        self._db.ensure_initialized()

    _converge_single_membership = staticmethod(LearningDatabase._converge_single_membership)

    @contextmanager
    def _connect(
        self, *, initialize: bool = True, busy_timeout_ms: int | None = None
    ) -> Iterator[sqlite3.Connection]:
        with self._db.connect(initialize=initialize, busy_timeout_ms=busy_timeout_ms) as conn:
            yield conn

    _progress_from_row = staticmethod(PathRepository._progress_from_row)

    _mark_replan = staticmethod(PathRepository._mark_replan)

    _progress_payload = staticmethod(PathRepository._progress_payload)

    @staticmethod
    def _sync_evidence_projection(conn, path_id, progress, *, previous_evidence=None):
        from deeptutor.learning.application import LearningApplication

        return LearningApplication._sync_evidence_projection(
            conn, path_id, progress, previous_evidence=previous_evidence
        )

    def rebuild_learning_evidence_projection(self, book_id: str) -> None:
        """Explicitly reconcile a path's query index from its durable aggregate."""
        return self._application.rebuild_learning_evidence_projection(book_id)

    def _archive_legacy(self, path: Path) -> None:
        return self._application._archive_legacy(path)

    @staticmethod
    def _quarantine_failed_legacy(path: Path) -> Path | None:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication._quarantine_failed_legacy(path)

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
        return self._application.import_legacy_json(legacy_path, archive=archive)

    def _import_legacy_if_needed(self, book_id: str) -> None:
        return self._application._import_legacy_if_needed(book_id)

    def load(self, book_id: str) -> LearningProgress | None:
        return self._application.load(book_id)

    def path_requires_replan(self, book_id: str) -> bool:
        return self._application.path_requires_replan(book_id)

    def list_learning_evidence(
        self, book_id: str, knowledge_point_id: str | None = None, *, limit: int | None = None
    ) -> list[LearningEvidence]:
        return self._application.list_learning_evidence(book_id, knowledge_point_id, limit=limit)

    def load_with_learning_evidence(
        self, book_id: str, knowledge_point_id: str, *, limit: int = 20
    ) -> tuple[LearningProgress | None, list[LearningEvidence], int]:
        return self._application.load_with_learning_evidence(
            book_id, knowledge_point_id, limit=limit
        )

    def count_learning_evidence(self, book_id: str, knowledge_point_id: str | None = None) -> int:
        return self._application.count_learning_evidence(book_id, knowledge_point_id)

    def save(self, progress: LearningProgress) -> None:
        return self._application.save(progress)

    @contextmanager
    def transaction(self, book_id: str, *, create: bool = False) -> Iterator[LearningTransaction]:
        """Lock one path, run a unit of work, and commit one revision.

        ``BEGIN IMMEDIATE`` serializes writers before state is read.  The final
        update still carries a revision predicate so CAS remains an explicit,
        testable invariant rather than an incidental property of SQLite.
        """
        with self._application.transaction(book_id, create=create) as value:
            yield value

    def mutate(
        self,
        book_id: str,
        mutation: Callable[[LearningTransaction], _T],
        *,
        create: bool = False,
    ) -> tuple[LearningProgress, _T]:
        return self._application.mutate(book_id, mutation, create=create)

    def delete(self, book_id: str) -> None:
        return self._application.delete(book_id)

    def exists(self, book_id: str) -> bool:
        return self._application.exists(book_id)

    def list_all(self) -> list[str]:
        return self._application.list_all()

    # ---- account review interval strategies -------------------------------

    _strategy_from_row = staticmethod(PathRepository._strategy_from_row)

    def list_review_strategies(self) -> list[ReviewStrategyTemplate]:
        return self._application.list_review_strategies()

    def get_review_strategy(self, template_id: str) -> ReviewStrategyTemplate | None:
        return self._application.get_review_strategy(template_id)

    def save_review_strategy(self, template: ReviewStrategyTemplate) -> ReviewStrategyTemplate:
        return self._application.save_review_strategy(template)

    def delete_review_strategy(self, template_id: str) -> bool:
        return self._application.delete_review_strategy(template_id)

    # ---- product topic metadata -----------------------------------------






    _default_map_seed = staticmethod(PathRepository._default_map_seed)

    def put_topic(self, metadata: TopicMetadata, sources: list[TopicSource]) -> MasteryTopic:
        return self._application.put_topic(metadata, sources)

    def get_topic(
        self, path_id: str, *, progress: LearningProgress | None = None
    ) -> MasteryTopic | None:
        return self._application.get_topic(path_id, progress=progress)

    def _topic_from_rows(self, path_id, progress, meta_row, source_rows):
        return self._application._topic_from_rows(path_id, progress, meta_row, source_rows)

    def list_topic_snapshots(
        self, *, status: str = "active"
    ) -> list[tuple[LearningProgress, MasteryTopic, int, MasteryInteraction | None]]:
        return self._application.list_topic_snapshots(status=status)

    @classmethod
    def default_db_path(cls) -> Path:
        from deeptutor.learning.application import LearningApplication

        return LearningApplication.default_db_path()

    def has_active_topics(self) -> bool:
        return self._application.has_active_topics()

    # ---- explicit path/session ownership ---------------------------------

    def bind_session(self, path_id: str, session_id: str, *, owns_path: bool = False) -> None:
        """Make ``path_id`` the one path this conversation is on.

        Membership is exclusive and always current: a conversation that moves
        to another path stops being listed under the one it left, so two
        topics can never both claim it. ``owns_path`` is the separate,
        permanent fact that this conversation *created* the path — recorded on
        the path itself, so deleting the conversation still takes its scratch
        path with it after the conversation has moved on.
        """
        return self._application.bind_session(path_id, session_id, owns_path=owns_path)

    def list_session_ids(self, path_id: str) -> list[str]:
        return self._application.list_session_ids(path_id)

    def path_id_for_session(self, session_id: str) -> str:
        return self._application.path_id_for_session(session_id)

    _is_scratch_state = staticmethod(PathRepository._is_scratch_state)

    def abandon_session_interactions(
        self, session_id: str, turn_ids: Iterable[str] | None = None
    ) -> list[str]:
        """Abandon the not-final cards the given turns posed in a conversation, on every path."""
        return self._application.abandon_session_interactions(session_id, turn_ids)

    def abandon_for_deleted_session(self, session_id: str) -> list[str]:
        """A deleted conversation's not-final cards go, and so do legacy unowned cards and
        orphan pending questions on paths only this conversation was bound to."""
        return self._application.abandon_for_deleted_session(session_id)

    def _abandon(
        self, session_id: str, turn_ids: Iterable[str] | None, *, deleting: bool
    ) -> list[str]:
        return self._application._abandon(session_id, turn_ids, deleting=deleting)

    def detach_session(
        self, session_id: str, *, delete_owned_orphans: bool = True, strict: bool = False,
        user_id: str, workspace_id: str,
        message_ids: Iterable[str] = (), change_event_id: str = "",
    ) -> list[str]:
        """Forget this conversation, and delete the scratch path it created.

        Deleting a conversation deletes what only it could see. Its membership
        goes unconditionally; the path goes with it only when this conversation
        created it, nothing was ever built there, and no other conversation has
        since moved onto it.
        """
        from deeptutor.learning.application import LearningApplication
        from deeptutor.services.session.events import SessionScope

        app = LearningApplication(
            self._db, learning_store=self, scope=SessionScope(user_id, workspace_id)
        )
        return app.detach_session(
            session_id, delete_owned_orphans=delete_owned_orphans, strict=strict,
            user_id=user_id, workspace_id=workspace_id,
            message_ids=message_ids, change_event_id=change_event_id,
        )

    def apply_session_deletion(self, event: SessionDeleted) -> None:
        """Apply idempotent academic cleanup and record its durable receipt."""
        from deeptutor.learning.application import LearningApplication
        from deeptutor.services.session.events import SessionScope

        LearningApplication(
            self._db, learning_store=self, scope=SessionScope(event.user_id, event.workspace_id)
        ).apply_session_deletion(event)

    def session_cleanup_references(self, *, after: str, limit: int) -> tuple[str, ...]:
        """Page removable references for scoped deletion reconciliation."""
        return self._application.session_cleanup_references(after=after, limit=limit)

    # ---- one active mutating turn per path -------------------------------

    # ---- durable interaction/event reads --------------------------------

    def get_interaction(self, path_id: str, interaction_id: str) -> MasteryInteraction | None:
        return self._application.get_interaction(path_id, interaction_id)

    def get_active_interaction(self, path_id: str) -> MasteryInteraction | None:
        return self._application.get_active_interaction(path_id)

    def list_interactions(self, path_id: str, *, limit: int = 200) -> list[MasteryInteraction]:
        return self._application.list_interactions(path_id, limit=limit)

    def list_events(self, path_id: str, *, after_revision: int = 0) -> list[MasteryEvent]:
        return self._application.list_events(path_id, after_revision=after_revision)


__all__ = [
    "LearningConflictError",
    "LearningStore",
    "LearningStoreError",
    "LearningTransaction",
    "_atomic_write_text",
]
