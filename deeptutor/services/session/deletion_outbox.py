"""Scoped SQLite deletion journal and independent consumer delivery.

The journal shares the owner's connection for deletion. Consumer commits and
acknowledgements follow that commit. Permanent ID reservations retain routing
after delivery rows expire, including purge-only consumers' reconciliation.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import sqlite3
import threading
import time
import uuid

from deeptutor.services.session.events import (
    DeletedSessionPage,
    DeletionCursor,
    SessionDeleted,
    SessionEvent,
    SessionEventHandler,
    SessionScope,
    TurnVoided,
)

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows development
    fcntl = None

logger = logging.getLogger(__name__)
ReferencePage = Callable[[str, int], tuple[str, ...]]


def _limit(value: int) -> int:
    if not 1 <= value <= 1000:
        raise ValueError("Batch size must be in 1..1000")
    return value


def deleted_event(scope: SessionScope, session_id: str) -> SessionDeleted:
    """Capture an immutable deletion identity before changing the transcript."""
    return SessionDeleted(
        uuid.uuid4().hex,
        scope.user_id,
        scope.workspace_id,
        session_id,
        datetime.now(timezone.utc).isoformat(),
    )


@dataclass(frozen=True)
class _Consumer:
    handler: SessionEventHandler
    references: ReferencePage | None = None
    operations: tuple[str, ...] = ()


class SessionDeletionRegistry:
    """Thread-safe registrations for one explicit account and workspace.

    Operations route purge-only task-board effects without changing the
    five-field event payload. Empty operations
    subscribes to every permanent deletion, including future entry points.
    """

    def __init__(self, scope: SessionScope) -> None:
        self.scope = scope
        self._consumers: dict[str, _Consumer] = {}
        self._disabled: set[str] = set()
        self._lock = threading.RLock()

    def subscribe(
        self,
        event: SessionEvent,
        handler: SessionEventHandler,
        *,
        subscriber_id: str,
        references: ReferencePage | None = None,
        operations: tuple[str, ...] = (),
    ) -> None:
        """Register a stable ID once; identical reuse is safe, conflicts raise."""
        if event != SessionEvent.deleted or not subscriber_id:
            raise ValueError("Invalid deletion subscription")
        consumer = _Consumer(handler, references, operations)
        with self._lock:
            previous = self._consumers.get(subscriber_id)
            if previous is not None and previous != consumer:
                raise ValueError("Conflicting subscriber ID")
            self._consumers[subscriber_id] = consumer

    def consumers(self) -> tuple[tuple[str, _Consumer], ...]:
        """Return a registration-ordered detached snapshot."""
        with self._lock:
            return tuple(self._consumers.items())

    def set_consumer_enabled(self, *, subscriber_id: str, enabled: bool) -> None:
        """Mirror owner delivery eligibility; reconciliation may invoke disabled handlers."""
        with self._lock:
            if subscriber_id not in self._consumers:
                raise KeyError(subscriber_id)
            if enabled:
                self._disabled.discard(subscriber_id)
            else:
                self._disabled.add(subscriber_id)

    def dispatch(self, event: SessionEvent, payload: SessionDeleted, *, subscriber_id: str) -> None:
        """Validate scope and deliver to one consumer without acknowledging it."""
        if event != SessionEvent.deleted or (payload.user_id, payload.workspace_id) != (
            self.scope.user_id,
            self.scope.workspace_id,
        ):
            raise ValueError("Foreign deletion scope")
        with self._lock:
            if subscriber_id in self._disabled:
                raise ValueError("Disabled deletion consumer")
            consumer = self._consumers[subscriber_id]
        consumer.handler(payload)


class SQLiteSessionDeletionOutbox:
    """Owner journal with bounded, persisted retries and consumer reconciliation.

    Args:
        connect: Owner connection factory with rollback and close semantics.
        scope: Authorized account/workspace, fixed for the journal's lifetime.
        db_path: Owner DB, also used for cross-process maintenance exclusion.
        registry: Scoped registrations composed before delivery starts.
        clock: Retry clock; UTC event timestamps are independent of it.
    """

    delivery_table = "session_deletion_delivery"

    def __init__(
        self,
        connect: Callable[[], AbstractContextManager[sqlite3.Connection]],
        scope: SessionScope,
        db_path: Path,
        registry: SessionDeletionRegistry | None = None,
        *,
        clock: Callable[[], float] = time.time,
        session_exclusion: Callable[[str], AbstractContextManager[None]] | None = None,
    ) -> None:
        self.scope = scope
        self.registry = registry or SessionDeletionRegistry(scope)
        if self.registry.scope != scope:
            raise ValueError("Foreign registry scope")
        self._owner_connection = connect
        self._clock = clock
        self._session_exclusion = session_exclusion
        self._lock_path = db_path.with_name(db_path.name + ".deletions.lock")
        self._lock = threading.RLock()
        self._local = threading.local()
        self.before_delivery: Callable[[], None] | None = None
        with self._owner_connection() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS session_deleted_ids (
                    user_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
                    session_id TEXT NOT NULL, event_id TEXT NOT NULL,
                    fingerprint TEXT NOT NULL, operation TEXT NOT NULL,
                    PRIMARY KEY(user_id, workspace_id, session_id),
                    UNIQUE(user_id, workspace_id, event_id)
                );
                CREATE TABLE IF NOT EXISTS session_deletion_outbox (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
                    event_id TEXT NOT NULL, session_id TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    UNIQUE(user_id, workspace_id, event_id)
                );
                CREATE TABLE IF NOT EXISTS session_deletion_consumers (
                    user_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
                    subscriber_id TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 0,
                    reconciled_at REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY(user_id, workspace_id, subscriber_id)
                );
                CREATE TABLE IF NOT EXISTS session_deletion_delivery (
                    user_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
                    event_id TEXT NOT NULL, subscriber_id TEXT NOT NULL,
                    acknowledged INTEGER NOT NULL DEFAULT 0,
                    attempts INTEGER NOT NULL DEFAULT 0, next_attempt REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY(user_id, workspace_id, event_id, subscriber_id)
                );
                CREATE TRIGGER IF NOT EXISTS session_deleted_id_reservation
                BEFORE INSERT ON sessions
                WHEN EXISTS (SELECT 1 FROM session_deleted_ids WHERE session_id=NEW.id)
                BEGIN
                    SELECT RAISE(ABORT,'A permanently deleted session ID cannot be reused');
                END;
            """)

    @property
    def _scope_args(self) -> tuple[str, str]:
        return self.scope.user_id, self.scope.workspace_id

    @contextmanager
    def maintenance(self) -> Iterator[None]:
        """Exclude deletes across processes through reconciliation and re-enable."""
        with self._lock:
            if getattr(self._local, "maintenance", False):
                yield
                return
            with self._lock_path.open("a+b") as lock_file:
                if fcntl is not None:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                self._local.maintenance = True
                try:
                    yield
                finally:
                    self._local.maintenance = False
                    if fcntl is not None:
                        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def record(
        self, conn: sqlite3.Connection, payload: SessionDeleted, *, operation: str = "delete"
    ) -> None:
        """Enqueue on the caller's deletion transaction; never commit or deliver here."""
        if (payload.user_id, payload.workspace_id) != self._scope_args:
            raise ValueError("Foreign deletion scope")
        fingerprint = hashlib.sha256(
            json.dumps(asdict(payload), sort_keys=True).encode()
        ).hexdigest()
        previous = conn.execute(
            "SELECT event_id, fingerprint, operation FROM session_deleted_ids "
            "WHERE user_id=? AND workspace_id=? AND session_id=?",
            (*self._scope_args, payload.session_id),
        ).fetchone()
        if previous is not None:
            if tuple(previous[:2]) != (payload.event_id, fingerprint):
                raise ValueError("Conflicting permanent deletion identity")
            return
        conn.execute(
            "INSERT INTO session_deleted_ids VALUES (?,?,?,?,?,?)",
            (*self._scope_args, payload.session_id, payload.event_id, fingerprint, operation),
        )
        conn.execute(
            "INSERT INTO session_deletion_outbox "
            "(user_id,workspace_id,event_id,session_id,occurred_at) VALUES (?,?,?,?,?)",
            (*self._scope_args, payload.event_id, payload.session_id, payload.occurred_at),
        )

    @contextmanager
    def deletion(self, payload: SessionDeleted) -> Iterator[None]:
        """Bind enqueue and owner mutation to one transaction; deliver after commit."""
        exclusion = (
            self._session_exclusion(payload.session_id)
            if self._session_exclusion is not None
            else nullcontext()
        )
        with exclusion, self.maintenance():
            with self._owner_connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                self._local.connection = conn
                self._local.payload = payload
                try:
                    self.record(conn, payload)
                    yield
                    if conn.execute(
                        "SELECT 1 FROM sessions WHERE id=?", (payload.session_id,)
                    ).fetchone():
                        raise ValueError("Deletion transaction did not remove the session")
                finally:
                    self._local.connection = None
                    self._local.payload = None
        self.after_commit()

    def delete_session(
        self, session_id: str, *, recycled_only: bool = False, operation: str = "delete"
    ) -> bool:
        """Delete and enqueue atomically; recycle guard failure emits nothing."""
        bound = getattr(self._local, "connection", None)
        if bound is not None:
            if session_id != self._local.payload.session_id:
                raise ValueError("Deletion transaction belongs to another session")
            guard = " AND deleted_at IS NOT NULL" if recycled_only else ""
            deleted = (
                bound.execute("DELETE FROM sessions WHERE id=?" + guard, (session_id,)).rowcount > 0
            )
            return deleted
        exclusion = (
            self._session_exclusion(session_id)
            if self._session_exclusion is not None
            else nullcontext()
        )
        with exclusion, self.maintenance():
            with self._owner_connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT deleted_at FROM sessions WHERE id=?", (session_id,)
                ).fetchone()
                if row is None or (recycled_only and row[0] is None):
                    return False
                self.record(
                    conn,
                    deleted_event(self.scope, session_id),
                    operation="purge" if recycled_only else operation,
                )
                conn.execute("DELETE FROM sessions WHERE id=?", (session_id,))
        self.after_commit()
        return True

    def after_commit(self) -> None:
        """Notify composed consumers; maintenance failure cannot undo a committed delete."""
        try:
            if self.before_delivery is not None:
                self.before_delivery()
            else:
                self.deliver_pending()
        except Exception:
            logger.exception("Deletion delivery deferred to recovery")

    def pending(self, *, subscriber_id: str, limit: int = 100) -> tuple[SessionDeleted, ...]:
        """Return due, unacknowledged rows for one enabled consumer, in sequence order."""
        _limit(limit)
        consumers = dict(self.registry.consumers())
        consumer = consumers.get(subscriber_id)
        if consumer is None:
            return ()
        with self._owner_connection() as conn:
            rows = conn.execute(
                "SELECT o.event_id,o.user_id,o.workspace_id,o.session_id,o.occurred_at "
                "FROM session_deletion_outbox o "
                "JOIN session_deletion_consumers c ON c.user_id=o.user_id "
                "AND c.workspace_id=o.workspace_id AND c.subscriber_id=? AND c.enabled=1 "
                "LEFT JOIN session_deletion_delivery d ON d.user_id=o.user_id "
                "AND d.workspace_id=o.workspace_id AND d.event_id=o.event_id "
                "AND d.subscriber_id=c.subscriber_id "
                "JOIN session_deleted_ids k ON k.user_id=o.user_id "
                "AND k.workspace_id=o.workspace_id AND k.event_id=o.event_id "
                "WHERE o.user_id=? AND o.workspace_id=? "
                "AND COALESCE(d.acknowledged,0)=0 AND COALESCE(d.next_attempt,0)<=? "
                + (
                    "AND k.operation IN (" + ",".join("?" for _ in consumer.operations) + ") "
                    if consumer.operations
                    else ""
                )
                + "ORDER BY o.sequence LIMIT ?",
                (subscriber_id, *self._scope_args, self._clock(), *consumer.operations, limit),
            ).fetchall()
        return tuple(SessionDeleted(*row) for row in rows)

    def acknowledge(self, *, event_id: str, subscriber_id: str) -> None:
        """Persist success after the consumer's own commit; repeat is a no-op."""
        with self._owner_connection() as conn:
            conn.execute(
                f"INSERT INTO {self.delivery_table} "
                "(user_id,workspace_id,event_id,subscriber_id,acknowledged) VALUES (?,?,?,?,1) "
                "ON CONFLICT DO UPDATE SET acknowledged=1",
                (*self._scope_args, event_id, subscriber_id),
            )

    def deliver_pending(self, *, limit: int = 100) -> int:
        """Try one bounded batch per consumer; failures retry with 1..300s backoff."""
        with self.maintenance():
            return self._deliver_pending(limit=limit)

    def _deliver_pending(self, *, limit: int) -> int:
        _limit(limit)
        delivered = 0
        for subscriber_id, _consumer in self.registry.consumers():
            for payload in self.pending(subscriber_id=subscriber_id, limit=limit):
                try:
                    self._deliver_payload(
                        payload, subscriber_id,
                        lambda event: self.registry.dispatch(
                            SessionEvent.deleted, event, subscriber_id=subscriber_id
                        ),
                    )
                    delivered += 1
                except Exception:
                    # Consumer isolation: one unavailable module must not stop the others.
                    logger.exception("Session deletion consumer failed: %s", subscriber_id)
        return delivered

    def _deliver_payload(self, payload, subscriber_id, handler) -> None:
        """Share post-commit acknowledgement and capped retries across both outboxes."""
        try:
            handler(payload)
            self.acknowledge(event_id=payload.event_id, subscriber_id=subscriber_id)
        except Exception:
            self._record_failure(payload, subscriber_id)
            raise

    def _record_failure(self, payload: SessionDeleted | TurnVoided, subscriber_id: str) -> None:
        with self._owner_connection() as conn:
            conn.execute(
                f"INSERT INTO {self.delivery_table} "
                "(user_id,workspace_id,event_id,subscriber_id,attempts,next_attempt) "
                "VALUES (?,?,?,?,1,?) ON CONFLICT DO UPDATE SET "
                "attempts=attempts+1, next_attempt=?+MIN(300,POWER(2,MIN(attempts,9)))",
                (
                    *self._scope_args,
                    payload.event_id,
                    subscriber_id,
                    self._clock() + 1,
                    self._clock(),
                ),
            )

    def set_consumer_enabled(
        self, *, subscriber_id: str, enabled: bool, reconcile: bool = True
    ) -> None:
        """Reconcile before re-enable; reconcile=False defers that transition to maintenance."""
        with self.maintenance():
            with self._owner_connection() as conn:
                previous = conn.execute(
                    "SELECT enabled FROM session_deletion_consumers "
                    "WHERE user_id=? AND workspace_id=? AND subscriber_id=?",
                    (*self._scope_args, subscriber_id),
                ).fetchone()
            if enabled and previous is not None and not previous[0]:
                self.registry.set_consumer_enabled(subscriber_id=subscriber_id, enabled=False)
                if not reconcile:
                    return
                self.reconcile(subscriber_id=subscriber_id)
            with self._owner_connection() as conn:
                conn.execute(
                    "INSERT INTO session_deletion_consumers "
                    "(user_id,workspace_id,subscriber_id,enabled) VALUES (?,?,?,?) "
                    "ON CONFLICT DO UPDATE SET enabled=excluded.enabled",
                    (*self._scope_args, subscriber_id, int(enabled)),
                )
            self.registry.set_consumer_enabled(subscriber_id=subscriber_id, enabled=enabled)

    def reconciled_at(self, *, subscriber_id: str) -> float | None:
        """Return the durable last successful reconciliation time for this scope."""
        with self._owner_connection() as conn:
            row = conn.execute(
                "SELECT reconciled_at FROM session_deletion_consumers "
                "WHERE user_id=? AND workspace_id=? AND subscriber_id=?",
                (*self._scope_args, subscriber_id),
            ).fetchone()
        return float(row[0]) if row is not None and row[0] else None

    def reconcile(self, *, subscriber_id: str, limit: int = 100) -> int:
        """Page consumer-owned references, including after delivery-row retention."""
        _limit(limit)
        consumer = dict(self.registry.consumers())[subscriber_id]
        cleaned = 0
        with self.maintenance():
            if consumer.references is not None:
                after = ""
                while ids := consumer.references(after, limit):
                    if len(ids) > limit or ids != tuple(sorted(set(ids))) or ids[0] <= after:
                        raise ValueError("Consumer references must be bounded keyset pages")
                    for session_id in self.missing_sessions(ids):
                        if consumer.operations and not self._matches_operation(
                            session_id, consumer.operations
                        ):
                            continue
                        # Reconciliation is also idempotent by session ID, even if a
                        # historical event's delivery row and receipt have expired.
                        with self._owner_connection() as conn:
                            retained = conn.execute(
                                "SELECT event_id,user_id,workspace_id,session_id,occurred_at "
                                "FROM session_deletion_outbox "
                                "WHERE user_id=? AND workspace_id=? AND session_id=?",
                                (*self._scope_args, session_id),
                            ).fetchone()
                        identity = json.dumps((*self._scope_args, session_id))
                        payload = (
                            SessionDeleted(*retained)
                            if retained
                            else SessionDeleted(
                                "reconcile_" + hashlib.sha256(identity.encode()).hexdigest(),
                                *self._scope_args,
                                session_id,
                                "1970-01-01T00:00:00+00:00",
                            )
                        )
                        with self._owner_connection() as conn:
                            delivery = conn.execute(
                                "SELECT acknowledged,next_attempt FROM session_deletion_delivery "
                                "WHERE user_id=? AND workspace_id=? AND event_id=? AND subscriber_id=?",
                                (*self._scope_args, payload.event_id, subscriber_id),
                            ).fetchone()
                        if delivery is not None:
                            if delivery[0]:
                                continue
                            if delivery[1] > self._clock():
                                raise RuntimeError("Deletion reconciliation retry is not due")
                        try:
                            consumer.handler(payload)
                        except Exception:
                            self._record_failure(payload, subscriber_id)
                            raise
                        if retained:
                            self.acknowledge(event_id=payload.event_id, subscriber_id=subscriber_id)
                        else:
                            with self._owner_connection() as conn:
                                conn.execute(
                                    "DELETE FROM session_deletion_delivery "
                                    "WHERE user_id=? AND workspace_id=? AND event_id=? AND subscriber_id=?",
                                    (*self._scope_args, payload.event_id, subscriber_id),
                                )
                        cleaned += 1
                    after = ids[-1]
            with self._owner_connection() as conn:
                conn.execute(
                    "UPDATE session_deletion_consumers SET reconciled_at=? "
                    "WHERE user_id=? AND workspace_id=? AND subscriber_id=?",
                    (self._clock(), *self._scope_args, subscriber_id),
                )
        return cleaned

    def _matches_operation(self, session_id: str, operations: tuple[str, ...]) -> bool:
        with self._owner_connection() as conn:
            row = conn.execute(
                "SELECT operation FROM session_deleted_ids "
                "WHERE user_id=? AND workspace_id=? AND session_id=?",
                (*self._scope_args, session_id),
            ).fetchone()
        return row is not None and row[0] in operations

    def missing_sessions(self, session_ids: Sequence[str]) -> tuple[str, ...]:
        """Return absent scoped IDs; recycled sessions remain present."""
        _limit(len(session_ids))
        ids = tuple(dict.fromkeys(session_ids))
        with self._owner_connection() as conn:
            present = {
                row[0]
                for row in conn.execute(
                    "SELECT id FROM sessions WHERE id IN (" + ",".join("?" for _ in ids) + ")",
                    ids,
                ).fetchall()
            }
        return tuple(sid for sid in ids if sid not in present)

    def deleted_sessions(
        self, *, cursor: DeletionCursor | None = None, limit: int = 100
    ) -> DeletedSessionPage:
        """Return detached retained identities with a monotonic exclusive cursor."""
        _limit(limit)
        with self._owner_connection() as conn:
            rows = conn.execute(
                "SELECT sequence,event_id,user_id,workspace_id,session_id,occurred_at "
                "FROM session_deletion_outbox WHERE user_id=? AND workspace_id=? "
                "AND sequence>? ORDER BY sequence LIMIT ?",
                (*self._scope_args, cursor.sequence if cursor else 0, limit + 1),
            ).fetchall()
        page = rows[:limit]
        return DeletedSessionPage(
            tuple(SessionDeleted(*row[1:]) for row in page),
            DeletionCursor(page[-1][0]) if len(rows) > limit else None,
        )

    def prune(self, *, before: str, limit: int = 100) -> int:
        """Prune old acknowledged rows; disabled consumers never block retention."""
        _limit(limit)
        removed = 0
        with self.maintenance(), self._owner_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            enabled = conn.execute(
                "SELECT subscriber_id FROM session_deletion_consumers "
                "WHERE user_id=? AND workspace_id=? AND enabled=1",
                self._scope_args,
            ).fetchall()
            consumers = dict(self.registry.consumers())
            after = 0
            while removed < limit:
                rows = conn.execute(
                    "SELECT o.sequence,o.event_id,k.operation FROM session_deletion_outbox o "
                    "JOIN session_deleted_ids k ON k.user_id=o.user_id "
                    "AND k.workspace_id=o.workspace_id AND k.event_id=o.event_id "
                    "WHERE o.user_id=? AND o.workspace_id=? AND o.occurred_at<? "
                    "AND o.sequence>? ORDER BY o.sequence LIMIT ?",
                    (*self._scope_args, before, after, limit),
                ).fetchall()
                if not rows:
                    break
                for sequence, event_id, operation in rows:
                    after = sequence
                    blocked = False
                    for (subscriber_id,) in enabled:
                        consumer = consumers.get(subscriber_id)
                        if (
                            consumer
                            and consumer.operations
                            and operation not in consumer.operations
                        ):
                            continue
                        ack = conn.execute(
                            "SELECT acknowledged FROM session_deletion_delivery "
                            "WHERE user_id=? AND workspace_id=? AND event_id=? AND subscriber_id=?",
                            (*self._scope_args, event_id, subscriber_id),
                        ).fetchone()
                        if ack is None or not ack[0]:
                            blocked = True
                            break
                    if not blocked:
                        for table in ("session_deletion_outbox", "session_deletion_delivery"):
                            conn.execute(
                                f"DELETE FROM {table} WHERE user_id=? AND workspace_id=? AND event_id=?",
                                (*self._scope_args, event_id),
                            )
                        removed += 1
                        if removed == limit:
                            break
        return removed


class SQLiteTurnVoidOutbox(SQLiteSessionDeletionOutbox):
    """Sibling turn outbox sharing the deletion dispatcher's delivery and retry code.

    Only academic delivery participates. Turn voids have no session tombstone,
    operation routing or missing-session reconciliation.
    """

    delivery_table = "session_turn_void_delivery"

    def __init__(self, deletions: SQLiteSessionDeletionOutbox) -> None:
        self.scope = deletions.scope
        self._owner_connection = deletions._owner_connection
        self._clock = deletions._clock
        self._lock_path = deletions._lock_path
        self._lock = deletions._lock
        self._local = threading.local()
        with self._owner_connection() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS session_turn_void_outbox (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
                    event_id TEXT NOT NULL, session_id TEXT NOT NULL,
                    occurred_at TEXT NOT NULL, payload TEXT NOT NULL,
                    UNIQUE(user_id, workspace_id, event_id)
                );
                CREATE TABLE IF NOT EXISTS session_turn_void_delivery (
                    user_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
                    event_id TEXT NOT NULL, subscriber_id TEXT NOT NULL,
                    acknowledged INTEGER NOT NULL DEFAULT 0,
                    attempts INTEGER NOT NULL DEFAULT 0, next_attempt REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY(user_id, workspace_id, event_id, subscriber_id)
                );
                CREATE TABLE IF NOT EXISTS session_turn_void_consumers (
                    user_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY(user_id, workspace_id)
                );
            """)

    def validate(self, payload: TurnVoided) -> None:
        if (payload.user_id, payload.workspace_id) != self._scope_args:
            raise ValueError("Foreign turn scope")
        if not payload.event_id or not payload.session_id:
            raise ValueError("Invalid turn void")

    def record(self, conn: sqlite3.Connection, payload: TurnVoided) -> None:
        """Enqueue on the transcript owner's transaction; never commit here."""
        self.validate(payload)
        value = json.dumps(asdict(payload), sort_keys=True)
        previous = conn.execute(
            "SELECT payload FROM session_turn_void_outbox "
            "WHERE user_id=? AND workspace_id=? AND event_id=?",
            (*self._scope_args, payload.event_id),
        ).fetchone()
        if previous:
            if previous[0] != value:
                raise ValueError("Conflicting turn void identity")
            return
        conn.execute(
            "INSERT INTO session_turn_void_outbox "
            "(user_id,workspace_id,event_id,session_id,occurred_at,payload) VALUES (?,?,?,?,?,?)",
            (*self._scope_args, payload.event_id, payload.session_id, payload.occurred_at, value),
        )

    def set_enabled(self, enabled: bool) -> None:
        with self._owner_connection() as conn:
            conn.execute(
                "INSERT INTO session_turn_void_consumers VALUES (?,?,?) "
                "ON CONFLICT DO UPDATE SET enabled=excluded.enabled "
                "WHERE enabled!=excluded.enabled",
                (*self._scope_args, int(enabled)),
            )

    def pending(
        self, *, session_id: str | None = None, limit: int = 100, immediate: bool = False
    ) -> tuple[TurnVoided, ...]:
        _limit(limit)
        with self._owner_connection() as conn:
            rows = conn.execute(
                "SELECT o.payload FROM session_turn_void_outbox o "
                "LEFT JOIN session_turn_void_delivery d ON d.user_id=o.user_id "
                "AND d.workspace_id=o.workspace_id AND d.event_id=o.event_id "
                "AND d.subscriber_id='academic' "
                "WHERE o.user_id=? AND o.workspace_id=? AND COALESCE(d.acknowledged,0)=0 "
                "AND NOT EXISTS (SELECT 1 FROM session_turn_void_consumers c "
                "WHERE c.user_id=o.user_id AND c.workspace_id=o.workspace_id AND c.enabled=0) "
                + ("AND o.session_id=? " if session_id is not None else "")
                + ("" if immediate else "AND COALESCE(d.next_attempt,0)<=? ")
                + "ORDER BY o.sequence LIMIT ?",
                (
                    *self._scope_args,
                    *((session_id,) if session_id is not None else ()),
                    *(() if immediate else (self._clock(),)), limit,
                ),
            ).fetchall()
        events = []
        for row in rows:
            value = json.loads(row[0])
            value["turn_ids"] = tuple(value["turn_ids"])
            value["message_ids"] = tuple(value["message_ids"])
            events.append(TurnVoided(**value))
        return tuple(events)

    def has_pending(self, session_id: str | None = None) -> bool:
        return bool(self.pending(session_id=session_id, limit=1, immediate=True))

    def deliver(self, payload: TurnVoided, handler: Callable[[TurnVoided], None]) -> None:
        self.validate(payload)
        self._deliver_payload(payload, "academic", handler)

    def deliver_pending(
        self, handler: Callable[[TurnVoided], None], *,
        session_id: str | None = None, immediate: bool = False, limit: int = 100,
    ) -> int:
        """Deliver a bounded page; synchronous session delivery bypasses retry delay."""
        delivered = 0
        for payload in self.pending(session_id=session_id, immediate=immediate, limit=limit):
            try:
                self.deliver(payload, handler)
                delivered += 1
            except Exception:
                if session_id is not None:
                    raise
                logger.exception("Academic void delivery failed for %s", payload.event_id)
        return delivered

    def prune(self, *, before: str, limit: int = 100) -> int:
        _limit(limit)
        with self.maintenance(), self._owner_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT o.event_id FROM session_turn_void_outbox o "
                "LEFT JOIN session_turn_void_delivery d ON d.user_id=o.user_id "
                "AND d.workspace_id=o.workspace_id AND d.event_id=o.event_id "
                "AND d.subscriber_id='academic' "
                "WHERE o.user_id=? AND o.workspace_id=? AND o.occurred_at<? "
                "AND d.acknowledged=1 ORDER BY o.sequence LIMIT ?",
                (*self._scope_args, before, limit),
            ).fetchall()
            for (event_id,) in rows:
                for table in ("session_turn_void_outbox", self.delivery_table):
                    conn.execute(
                        f"DELETE FROM {table} WHERE user_id=? AND workspace_id=? AND event_id=?",
                        (*self._scope_args, event_id),
                    )
        return len(rows)
