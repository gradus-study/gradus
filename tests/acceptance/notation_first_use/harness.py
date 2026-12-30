"""Shared offline harness for the frozen first-use gates (symbols and terms).

Section and rule numbers (section 1, L1) are those of README.md, which states the rules.
Everything here is offline and synchronous: a temporary ``LearningStore`` (``mastery.sqlite3``) and the
production seams, no HTTP, no model, no book text, no settings files. Synthetic short strings only.

Interfaces the gate relies on (G1-G10). A failing assertion names the one that broke.

  G1  ``norm_key``. ``deeptutor.learning.notation.notation_norm_key(*, kind: str, symbol: str = "",
      term_zh: str = "", term_en: str = "") -> str`` implements section 1 and returns ``""`` for an
      invalid item (unknown kind, or nothing left after normalisation). Braces are never removed (L1);
      the 200-code-point cap covers the whole key, including the ``sym:``/``term:`` prefix (L2).

  G2  Ingest entry. ``deeptutor.learning.learning_data.LearningDataStore().ingest(IngestRequest)`` stays
      the single write path of a turn batch (no new entry is needed); the notation side-write runs inside
      that call and its transaction.

  G3  Payload validation. A ``notation_introduced`` payload is accepted when it satisfies section 2:
      ``notation_kind`` is ``symbol``/``term``, the kind's required field is non-empty, ``symbol``,
      ``meaning``, ``term_zh`` and ``term_en`` are at most 200 code points each, and ``norm_key`` is at
      most 210. Values are stored verbatim (no trimming, no ``code`` pattern: ``term:特征值`` is legal).
      DT also recomputes ``norm_key`` from the fields
      with the same section 1 normaliser and treats the event as invalid (dropped + counted) when the
      wire value differs from the recomputed one (L9).

  G4  Drop counting and stripping. An event that fails G3 writes no live ``tm_notation`` row and is
      counted as dropped (``IngestResult.rejected_count`` and ``tm_turn_records.rejected_count``). On any
      other event type the notation fields are stripped from ``payload_json`` and no ``tm_notation`` row
      is written (L4). Whether the ``tm_events`` row survives a failed event follows the existing drop
      logic and is not asserted (L10).

  G5  First write. The row records ``course_id``, ``kind``, ``norm_key``, ``symbol``, ``meaning``,
      ``term_zh``, ``term_en``, ``source_book`` (empty when unknown), ``first_event_id`` (the event id or
      the ``tm_events.id`` of the first event; either is accepted), ``first_turn_id`` and ``last_used_at``.

  G6  Idempotency. Re-ingesting the identical event leaves the row identical (all columns but ``id``) and
      adds no row: section 4 calls the operation idempotent, so a replay does not move
      ``last_used_at``. A *different* event with the same key updates ``last_used_at`` only. Idempotency
      is keyed by event identity (L12).

  G7  Voiding. Regenerating a turn through ``void_turn`` voids the notation rows first introduced by that
      turn (section 4). Only the end state is asserted, not whether the match uses ``first_turn_id`` or
      ``first_event_id``.

  G8  Snapshot. ``MasterySnapshotBuilder(store).build_strict(path_id, *, course_id: str = "",
      session_id: str = "")`` accepts the two keywords and adds ``notation`` per section 3; without a
      ``course_id`` the field is absent or ``[]``. ``introduced_in_session`` compares the session of the
      row's ``first_turn_id`` (``tm_turn_records.session_id``) with ``session_id``. Ordering is
      ``last_used_at`` descending, then first introduction time descending, where "first introduction
      time" is ``tm_turn_records.created_at`` of the turn ``first_turn_id`` points to (L11); a null
      ``last_used_at`` sorts last (L11). The tie-break fixture deliberately makes ``tm_events.created_at``
      and insertion order disagree with the turn record time, so only the right source passes.

  G9  Contract. ``deeptutor.adapters.tm_service.learning_draft_contract.MasterySnapshotV4`` validates the snapshot and
      bounds ``notation`` at 60 items.

  G10 Capability wiring. ``TmMasteryCapability._gate_snapshot`` passes the bound course's ``course_id``
      and the turn's ``session_id`` to ``build_strict`` (section 3 scope).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from dataclasses import dataclass
import importlib
import inspect
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from typing import Any, Iterable, Mapping

import pytest

ENVELOPE_SCHEMA = "tm.learning_event.v6"
NOTATION_EVENT = "notation_introduced"
MAX_SYMBOL_CHARS = 200
MAX_MEANING_CHARS = 200
MAX_TERM_CHARS = 200
MAX_NORM_KEY_CHARS = 210
MAX_NORM_KEY_LENGTH = 200
MAX_SNAPSHOT_ITEMS = 60

#: Every key of a snapshot ``notation`` item (section 3), in that order.
NOTATION_ITEM_FIELDS = (
    "kind",
    "norm_key",
    "symbol",
    "meaning",
    "term_zh",
    "term_en",
    "introduced_in_session",
    "last_used_at",
)

#: The section 2 payload fields that belong only to ``notation_introduced`` (L4: stripped elsewhere).
NOTATION_PAYLOAD_FIELDS = (
    "notation_kind",
    "symbol",
    "meaning",
    "term_zh",
    "term_en",
    "norm_key",
)

USER_ID = "student-1"
WORKSPACE_ID = "ws-gr62"
LEARNER_MESSAGE = "这节课讲特征值和卷积"


def require(module: str, attr: str | None = None) -> Any:
    """Import a module (or one attribute). A missing piece fails the gate with what is missing."""
    try:
        found = importlib.import_module(module)
    except ModuleNotFoundError as exc:
        raise AssertionError(f"not implemented yet: module {module}: {exc}") from exc
    if attr is None:
        return found
    if not hasattr(found, attr):
        raise AssertionError(f"not implemented yet: {module}.{attr}")
    return getattr(found, attr)


def notation_norm_key(*, kind: str, symbol: str = "", term_zh: str = "", term_en: str = "") -> str:
    """The section 1 normaliser (G1)."""
    fn = require("deeptutor.learning.notation", "notation_norm_key")
    try:
        return fn(kind=kind, symbol=symbol, term_zh=term_zh, term_en=term_en)
    except TypeError as exc:
        raise AssertionError(
            "notation_norm_key must accept the keyword arguments kind=, symbol=, term_zh=, term_en="
            f" (G1): {exc}"
        ) from exc


# ---------------------------------------------------------------------------
# Offline world: temp LearningStore, course, bound conversation, turn records
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Conversation:
    """One conversation (session) bound to a course, with the course's default path."""

    session_id: str
    course_id: str
    path_id: str
    name: str


@dataclass
class NotationEnv:
    """A temporary learner store plus the course store that writes its turn records."""

    workspace: Path
    learning: Any
    courses: Any

    @property
    def db_path(self) -> Path:
        return Path(self.learning.db_path)


def build_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> NotationEnv:
    """Temp workspace, a ``LearningStore`` and a ``CourseStore``."""
    monkeypatch.setattr(
        "deeptutor.access.account.get_current_user",
        lambda: SimpleNamespace(id=USER_ID, is_admin=False, scope=SimpleNamespace(user_id=USER_ID)),
    )
    monkeypatch.setattr(
        "deeptutor.services.workspace.context.current_workspace_id", lambda: WORKSPACE_ID
    )
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(
        "deeptutor.learning.storage.get_path_service",
        lambda: SimpleNamespace(get_workspace_dir=lambda: workspace),
    )
    monkeypatch.setattr(
        "deeptutor.learning.migration.prepare_mastery_v2_root", lambda root: Path(root)
    )

    from deeptutor.learning.course_store import CourseStore
    from deeptutor.learning.storage import LearningStore

    learning = LearningStore()
    env = NotationEnv(workspace=workspace, learning=learning, courses=CourseStore())
    assert env.db_path.exists(), "the temporary mastery store was not initialized"
    return env


def new_conversation(env: NotationEnv, name: str, *, discipline: str = "math") -> Conversation:
    """Create a course with its default path and bind a fresh conversation to it."""
    session_id = f"s-{len(q(env, 'SELECT course_id FROM tm_courses')) + 1}-{name}"
    course, binding, _backfilled = env.courses.create_course(
        discipline=discipline, canonical_name=name, session_id=session_id
    )
    assert binding is not None and binding.state == "bound", (
        f"course {name} did not bind: {binding}"
    )
    return Conversation(
        session_id=session_id,
        course_id=course.course_id,
        path_id=course.path_id,
        name=name,
    )


def commit_turn(
    env: NotationEnv,
    conversation: Conversation,
    turn_id: str,
    *,
    superseded_turn_id: str = "",
) -> dict[str, Any]:
    """Insert one active turn record of a bound conversation through ``commit_turn``.

    A regeneration voids the replaced turn through ``void_turn`` with the new turn as its
    replacement; ``commit_turn`` itself replaces nothing.
    """
    if superseded_turn_id:
        from deeptutor.services.session.events import TurnVoided

        application = env.courses._application
        application.void_turn(
            TurnVoided(
                event_id=f"regenerate-{superseded_turn_id}",
                user_id=application.scope.user_id,
                workspace_id=application.scope.workspace_id,
                session_id=conversation.session_id,
                occurred_at=0.0,
                turn_ids=(superseded_turn_id,),
                message_ids=(),
                replacement_turn_id=turn_id,
            )
        )
    commit = env.courses.commit_turn(
        session_id=conversation.session_id,
        turn_id=turn_id,
        mode="study",
        draft=None,
        proposal=None,
        jev=None,
    )
    assert commit.course_id == conversation.course_id, (
        f"turn {turn_id} was not recorded against {conversation.course_id}: {commit}"
    )
    return turn_record(env, turn_id)


def commit_unbound_turn(env: NotationEnv, session_id: str, turn_id: str) -> dict[str, Any]:
    """Insert a turn record of a conversation with no open binding: ``course_id`` stays empty."""
    commit = env.courses.commit_turn(
        session_id=session_id, turn_id=turn_id, mode="study", draft=None, proposal=None, jev=None
    )
    assert commit.course_id == "", f"an unbound conversation must record no course: {commit}"
    return turn_record(env, turn_id)


def bind_existing(env: NotationEnv, session_id: str, conversation: Conversation) -> Conversation:
    """Bind one more conversation of the same course (two sessions of one course)."""
    change = env.courses.resolve(session_id, conversation.course_id)
    assert change.binding.state == "bound", f"session {session_id} did not bind: {change.binding}"
    return Conversation(
        session_id=session_id,
        course_id=conversation.course_id,
        path_id=change.path_id or conversation.path_id,
        name=conversation.name,
    )


# ---------------------------------------------------------------------------
# Raw SQL on the temporary store
# ---------------------------------------------------------------------------


def q(env: NotationEnv, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
    conn = sqlite3.connect(env.db_path)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute(sql, tuple(params)).fetchall()]
    finally:
        conn.close()


def q1(env: NotationEnv, sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
    found = q(env, sql, params)
    return found[0] if found else None


def turn_record(env: NotationEnv, turn_id: str) -> dict[str, Any]:
    row = q1(env, "SELECT * FROM tm_turn_records WHERE turn_id = ?", (turn_id,))
    assert row is not None, f"turn record {turn_id} missing"
    return row


def notation_rows(env: NotationEnv, course_id: str) -> list[dict[str, Any]]:
    """All ``tm_notation`` rows of a course, live or voided, oldest first."""
    return q(env, "SELECT * FROM tm_notation WHERE course_id = ? ORDER BY id", (course_id,))


def live_notation_rows(env: NotationEnv, course_id: str) -> list[dict[str, Any]]:
    return q(
        env,
        "SELECT * FROM tm_notation WHERE course_id = ? AND voided = 0 ORDER BY id",
        (course_id,),
    )


def set_turn_created_at(env: NotationEnv, turn_id: str, created_at: float) -> None:
    """Fixture: pin a turn record's creation time so ordering fixtures are deterministic."""
    conn = sqlite3.connect(env.db_path)
    try:
        conn.execute(
            "UPDATE tm_turn_records SET created_at = ? WHERE turn_id = ?", (created_at, turn_id)
        )
        conn.commit()
    finally:
        conn.close()


def insert_event_row(
    env: NotationEnv,
    *,
    event_id: str,
    session_id: str,
    turn_id: str,
    course_id: str,
    seq: int,
    event_type: str = NOTATION_EVENT,
    created_at: float = 1.0,
    event_row_id: int | None = None,
) -> int:
    """Fixture row in ``tm_events`` (producer ``tm``, never voided); returns the row id.

    ``event_row_id`` may pin the ``id`` and the ``event_id`` text may name that same number, so a
    ``first_event_id`` written in either convention resolves to this row.
    """
    conn = sqlite3.connect(env.db_path)
    try:
        cursor = conn.execute(
            """
            INSERT INTO tm_events (
                id, event_id, schema, producer, user_id, workspace_id, course_id, path_id, binding_id,
                session_id, turn_id, seq, event_type, payload_json, voided, supersede_keep,
                created_at, ingested_at
            ) VALUES (?, ?, ?, 'tm', ?, '', ?, '', '', ?, ?, ?, ?, '{}', 0, 0, ?, ?)
            """,
            (
                event_row_id,
                event_id,
                ENVELOPE_SCHEMA,
                USER_ID,
                course_id,
                session_id,
                turn_id,
                seq,
                event_type,
                created_at,
                created_at,
            ),
        )
        conn.commit()
        return int(cursor.lastrowid or 0)
    finally:
        conn.close()


def insert_notation_row(
    env: NotationEnv,
    *,
    course_id: str,
    norm_key: str,
    kind: str = "term",
    symbol: str = "",
    meaning: str = "",
    term_zh: str = "",
    term_en: str = "",
    source_book: str = "",
    first_event_id: str = "",
    first_turn_id: str = "",
    last_used_at: float | None = None,
    voided: int = 0,
    void_reason: str | None = None,
) -> int:
    """Fixture row in ``tm_notation``; returns its id (section 3 input state, not an ingest probe)."""
    conn = sqlite3.connect(env.db_path)
    try:
        cursor = conn.execute(
            """
            INSERT INTO tm_notation (
                course_id, binding_id, topic, kind, symbol, meaning, term_zh, term_en, norm_key,
                source_book, first_event_id, first_turn_id, last_used_at, voided, void_reason
            ) VALUES (?, '', '', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                course_id,
                kind,
                symbol,
                meaning,
                term_zh,
                term_en,
                norm_key,
                source_book,
                first_event_id,
                first_turn_id,
                last_used_at,
                voided,
                void_reason,
            ),
        )
        conn.commit()
        return int(cursor.lastrowid or 0)
    finally:
        conn.close()


def seed_path(env: NotationEnv, path_id: str, point_ids: Iterable[str] = ("kp-a", "kp-b")) -> None:
    """Give a course path an outline, so the v3 snapshot is ``ready`` (a path without nodes is not)."""
    from deeptutor.learning.models import (
        KnowledgeKind,
        KnowledgePoint,
        KnowledgeType,
        KnowledgeWeight,
        LearningModule,
    )

    progress = env.learning.load(path_id)
    assert progress is not None, f"path {path_id} is missing from the learning store"
    progress.modules = [
        LearningModule(
            id="m1",
            name="合成模块",
            order=0,
            knowledge_points=[
                KnowledgePoint(
                    id=point_id,
                    name=f"合成知识点 {point_id}",
                    type=KnowledgeType.CONCEPT,
                    module_id="m1",
                    kind=KnowledgeKind.CONCEPT,
                    weight=KnowledgeWeight.NORMAL,
                )
                for point_id in point_ids
            ],
        )
    ]
    env.learning.save(progress)


# ---------------------------------------------------------------------------
# Ingest of a synthetic turn batch (G2)
# ---------------------------------------------------------------------------


def notation_event(
    *,
    session_id: str,
    turn_id: str,
    course_id: str,
    seq: int = 0,
    payload: Mapping[str, Any] | None = None,
    event_type: str = NOTATION_EVENT,
    **payload_extra: Any,
) -> dict[str, Any]:
    """A ``tm.learning_event.v6`` envelope carrying a notation payload (section 2)."""
    body: dict[str, Any] = dict(payload or {})
    body.update(payload_extra)
    return {
        "schema": ENVELOPE_SCHEMA,
        "session_id": session_id,
        "turn_id": turn_id,
        "course_id": course_id,
        "seq": seq,
        "event_type": event_type,
        "phase": "performance",
        "move": "",
        "move_subtype": "",
        "move_vocab_version": "",
        "kp_id": "",
        "payload": body,
        "created_at": 1.0,
    }


def ingest(
    env: NotationEnv,
    *,
    session_id: str,
    turn_id: str,
    course_id: str,
    events: list[dict[str, Any]],
    outcome: str = "done",
) -> Any:
    """Write one turn batch through the production ingest entry (G2)."""
    from deeptutor.learning.learning_data import LearningDataStore
    from deeptutor.learning.learning_ingest import IngestRequest

    request = IngestRequest(
        session_id=session_id,
        turn_id=turn_id,
        course_id=course_id,
        learner_message=LEARNER_MESSAGE,
        user_id=USER_ID,
        workspace_id=WORKSPACE_ID,
        events=list(events),
        outcome=outcome,
    )
    return LearningDataStore(env.learning).ingest(request)


def ingest_notation(
    env: NotationEnv,
    conversation: Conversation,
    turn_id: str,
    *,
    seq: int = 0,
    event_type: str = NOTATION_EVENT,
    **payload: Any,
) -> Any:
    """One ``notation_introduced`` event of a bound turn, ingested on its own."""
    return ingest(
        env,
        session_id=conversation.session_id,
        turn_id=turn_id,
        course_id=conversation.course_id,
        events=[
            notation_event(
                session_id=conversation.session_id,
                turn_id=turn_id,
                course_id=conversation.course_id,
                seq=seq,
                event_type=event_type,
                **payload,
            )
        ],
    )


# ---------------------------------------------------------------------------
# Snapshot (G8) and the capability seam (G10)
# ---------------------------------------------------------------------------


def snapshot_builder(env: NotationEnv) -> Any:
    builder_cls = require("deeptutor.adapters.tm_service.snapshot", "MasterySnapshotBuilder")
    return builder_cls(env.learning)


def _require_keywords(func: Any, names: tuple[str, ...], where: str) -> None:
    params = inspect.signature(func).parameters
    missing = [name for name in names if name not in params]
    if missing:
        raise AssertionError(
            f"not implemented yet: {where} must accept the keyword(s) {', '.join(missing)} "
            "(section 3: the snapshot is scoped by course and by session)"
        )


def build_snapshot(
    env: NotationEnv,
    path_id: str,
    *,
    course_id: str = "",
    session_id: str = "",
) -> dict[str, Any]:
    """``MasterySnapshotBuilder.build_strict`` with the course/session scope (G8)."""
    builder = snapshot_builder(env)
    _require_keywords(
        type(builder).build_strict,
        ("path_id", "course_id", "session_id"),
        "MasterySnapshotBuilder.build_strict",
    )
    return builder.build_strict(path_id, course_id=course_id, session_id=session_id)


def snapshot_notation(snapshot: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The ``notation`` array of a snapshot; a missing field reads as ``[]`` (section 3)."""
    items = snapshot.get("notation")
    if items is None:
        return []
    assert isinstance(items, list), (
        f"snapshot.notation must be an array, got {type(items).__name__}"
    )
    return list(items)


def ready_snapshot_from_progress(env: NotationEnv, path_id: str) -> dict[str, Any]:
    """A ``ready`` snapshot body through the existing producer seam, without the section 3 scope.

    Used by the wire-contract case, which must stay independent of the builder's scope keywords.
    """
    builder = snapshot_builder(env)
    progress = env.learning.load(path_id)
    assert progress is not None, f"path {path_id} is missing from the learning store"
    return builder.from_progress(progress)


class _RecordingStream:
    def __init__(self) -> None:
        self.events: list[Any] = []

    async def emit(self, event: Any) -> None:
        self.events.append(event)


def gate_snapshot(
    monkeypatch: pytest.MonkeyPatch,
    *,
    session_id: str,
    course_id: str,
    path_id: str,
    status: str = "bound",
) -> tuple[bool, dict[str, Any], list[dict[str, Any]]]:
    """Run ``TmMasteryCapability._gate_snapshot``; return (handled, payload, recorded build kwargs).

    The builder is replaced by a recorder: this gate freezes *what the capability passes down* (G10),
    not the snapshot body (that is G8). ``asyncio.to_thread`` is replaced by a direct awaitable because
    this offline gate must not depend on a worker thread.
    """
    import asyncio

    capability = require("deeptutor.adapters.tm_service.capability", "TmMasteryCapability")
    builder_cls = require("deeptutor.adapters.tm_service.snapshot", "MasterySnapshotBuilder")

    recorded: list[dict[str, Any]] = []

    def fake_build_for_turn(self: Any, path: str, **kwargs: Any) -> tuple[bool, dict[str, Any]]:
        recorded.append({"path_id": path, **kwargs})
        return False, {
            "schema": builder_cls.SCHEMA,
            "status": "ready",
            "path_id": path,
            "knowledge_points": [{"id": "kp-a"}],
        }

    async def inline_to_thread(func: Any, *args: Any, **kwargs: Any) -> Any:
        return func(*args, **kwargs)

    monkeypatch.setattr(builder_cls, "build_for_turn", fake_build_for_turn)
    monkeypatch.setattr(asyncio, "to_thread", inline_to_thread)

    context = SimpleNamespace(
        session_id=session_id, language="zh", runtime=SimpleNamespace(turn_id="")
    )
    payload: dict[str, Any] = {"metadata": {"deeptutor": {}}}
    metadata = {
        "mastery_mode": True,
        "course": {"status": status, "course_id": course_id, "path_id": path_id},
    }
    stream = _RecordingStream()
    handled = asyncio.run(capability._gate_snapshot(stream, context, payload, metadata))
    return bool(handled), payload, recorded
