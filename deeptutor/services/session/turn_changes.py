"""Session turn exclusion and post-commit academic void delivery."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import logging
from pathlib import Path
from typing import Any
import uuid

from deeptutor.services.session.events import AbandonedTurnRefs, SessionScope, TurnVoided
from deeptutor.services.session.protocol import ConversationChanged

logger = logging.getLogger(__name__)

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows development
    fcntl = None
    import msvcrt


@dataclass(frozen=True)
class TranscriptMutation:
    """Owner-only captured operation; physical removals never include surviving descendants."""

    kind: str
    target_message_id: str | None
    removed_message_ids: tuple[str, ...]
    parent_message_id: str | None
    branch_content: str | None = None
    branch_capability: str = ""
    branch_turn_id: str = ""
    branch_submission_id: str = ""
    branch_attachments: tuple[dict[str, Any], ...] = ()


def voided_event(
    scope: SessionScope, session_id: str, *,
    turn_ids: tuple[str, ...], message_ids: tuple[str, ...],
    replacement_turn_id: str | None = None,
) -> TurnVoided:
    return TurnVoided(
        uuid.uuid4().hex, scope.user_id, scope.workspace_id, session_id,
        datetime.now(timezone.utc).isoformat(), turn_ids, message_ids, replacement_turn_id,
    )


@contextmanager
def session_exclusion(owner: Any, session_id: str) -> Iterator[None]:
    """Share the cross-process session fence with permanent deletion."""
    digest = hashlib.sha256(session_id.encode()).hexdigest()
    path = Path(owner.db_path).with_name(Path(owner.db_path).name + f".turn-{digest}.lock")
    with path.open("a+b") as handle:
        if fcntl is None:  # pragma: no cover
            if handle.seek(0, 2) == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield


@asynccontextmanager
async def _async_file_exclusion(owner: Any, session_id: str) -> AsyncIterator[None]:
    digest = hashlib.sha256(session_id.encode()).hexdigest()
    path = Path(owner.db_path).with_name(Path(owner.db_path).name + f".turn-{digest}.lock")
    with path.open("a+b") as handle:
        while True:
            try:
                if fcntl is None:  # pragma: no cover
                    if handle.seek(0, 2) == 0:
                        handle.write(b"\0")
                        handle.flush()
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                import errno

                if exc.errno not in {errno.EACCES, errno.EAGAIN}:
                    raise
                await asyncio.sleep(0.01)
        yield


class TurnChangeLifecycle:
    """Per-session exclusion with durable, at-least-once void delivery."""

    def __init__(self, owner: Any, hooks: Callable[[], Any], scope: SessionScope) -> None:
        self.owner = owner
        self.scope = scope
        self.outbox = owner.turn_voids
        self._hooks = hooks
        self._locks: dict[str, asyncio.Lock] = {}

    @property
    def hooks(self) -> Any:
        return self._hooks()

    async def worker(self, operation: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Keep exclusion until a cancelled caller's DB worker has stopped."""
        task = asyncio.create_task(asyncio.to_thread(operation, *args, **kwargs))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not task.cancelled():
                task.exception()
            raise

    @asynccontextmanager
    async def exclusion(self, session_id: str) -> AsyncIterator[None]:
        async with self._locks.setdefault(session_id, asyncio.Lock()):
            async with _async_file_exclusion(self.owner, session_id):
                yield

    def deliver(self, session_id: str | None = None, *, immediate: bool = False) -> bool:
        """Return False if enabled academic delivery remains pending."""
        from deeptutor.modules.catalog import module_enabled

        enabled = module_enabled("mastery")
        self.outbox.set_enabled(enabled)
        if not enabled:
            return True
        try:
            while True:
                delivered = self.outbox.deliver_pending(
                    lambda event: self.hooks.void_turn(event),
                    session_id=session_id, immediate=immediate,
                )
                if session_id is None or delivered < 100:
                    break
            return not self.outbox.has_pending(session_id)
        except Exception:
            logger.exception("Academic void delivery failed for session %s", session_id)
            return False

    def void(self, event: TurnVoided) -> None:
        """Deliver one committed change synchronously, retaining failure for retry."""
        from deeptutor.modules.catalog import module_enabled

        enabled = module_enabled("mastery")
        self.outbox.set_enabled(enabled)
        if enabled:
            self.outbox.deliver(event, lambda value: self.hooks.void_turn(value))

    def maintain(self) -> None:
        """Startup and leader retry tick; turn voids need no reference reconciliation."""
        self.deliver()
        cutoff = datetime.now(timezone.utc) - timedelta(days=30)
        self.outbox.prune(before=cutoff.isoformat())


def _is_displayed(message: dict[str, Any]) -> bool:
    """Whether the transcript shows this row, by the rule the chat page hydrates with."""
    if message.get("role") == "system":
        return bool((message.get("metadata") or {}).get("notice"))
    return bool(
        str(message.get("content") or "").strip()
        or message.get("attachments")
        or message.get("events")
    )


def _by_id(messages: list[dict[str, Any]]) -> dict[Any, dict[str, Any]]:
    """Every message by id, oldest first, so a parent comes before its children."""
    return {row["id"]: row for row in sorted(messages, key=lambda row: int(row["id"]))}


def _displayed_below(rows: dict[Any, dict[str, Any]], start: Any) -> list[Any]:
    """Ids the page can show below ``start``; nothing under a hidden row is shown."""
    below = {start}
    found = []
    for mid, row in rows.items():
        if row.get("parent_message_id") in below and _is_displayed(row):
            below.add(mid)
            found.append(mid)
    return found


def _transcript_start(rows: dict[Any, dict[str, Any]]) -> Any:
    """The parent the page starts walking from: ``None``, or the oldest one it does not know.

    The page holds no hidden rows, so a question below a hidden first row dangles for it as well.
    """
    dangling = None
    for row in rows.values():
        parent = row.get("parent_message_id")
        if not _is_displayed(row):
            continue
        if parent is None:
            return None
        if dangling is None and (parent not in rows or not _is_displayed(rows[parent])):
            dangling = parent
    return dangling


def _unseen_below(
    rows: dict[Any, dict[str, Any]], start: Any, newest_seen: int
) -> list[dict[str, Any]]:
    """Questions and answers below ``start`` saved after the newest one the page holds.

    Ids only grow, so this is what an edit or a regenerate would discard
    without the learner ever having seen it.
    """
    return [
        rows[mid]
        for mid in _displayed_below(rows, start)
        if int(mid) > int(newest_seen) and rows[mid]["role"] != "system"
    ]


async def edited_message_parent(
    owner: Any,
    session_id: str,
    message_id: int,
    newest_seen: int | None,
    submission_id: str | None = None,
) -> int | None:
    """Return the parent of the question an edit replaces.

    Raises :class:`ConversationChanged` when the question is gone, or when the
    edit would discard a turn the page has not seen. An edit discards every
    version under that parent, so all of them count. ``newest_seen`` is
    ``None`` only for callers without a page.

    An edit that failed after its own question was saved is resent under the
    same ``submission_id``. It runs that question again and leaves the other
    versions alone, so the page's own rows must not refuse it; a question asked
    below them on another page still does.
    """
    rows = _by_id(await owner.get_messages(session_id))
    for row in rows.values():
        saved_as = (row.get("metadata") or {}).get("client_submission_id")
        if submission_id and row["role"] == "user" and saved_as == submission_id:
            below = _unseen_below(rows, row["id"], newest_seen) if newest_seen is not None else []
            if any(later["role"] == "user" for later in below):
                raise ConversationChanged("The conversation went on below the edited message.")
            return row.get("parent_message_id")
    question = rows.get(message_id)
    if question is None or question["role"] != "user":
        raise ConversationChanged("The message being edited is no longer in this conversation.")
    parent = question.get("parent_message_id")
    if newest_seen is not None and _unseen_below(rows, parent, newest_seen):
        raise ConversationChanged("The edit would discard turns this page has not seen.")
    return parent


def went_on_elsewhere(
    messages: list[dict[str, Any]], question_id: int, newest_seen: int | None
) -> bool:
    """Whether replacing this question would discard more than its own answer.

    The page sent the question but took it for lost, so its own answer is no
    news. A later question below it is, and so is another version of it that
    the page has not seen.
    """
    rows = _by_id(messages)
    own = {question_id, *_displayed_below(rows, question_id)}
    if any(rows[mid]["role"] == "user" for mid in own - {question_id}):
        return True
    if newest_seen is None:
        return False
    parent = rows[question_id].get("parent_message_id")
    return any(row["id"] not in own for row in _unseen_below(rows, parent, newest_seen))


async def newest_descendant(owner: Any, session_id: str, parent: int | None) -> int | None:
    """Return the newest displayed message below ``parent``, or ``parent`` itself.

    A page that has not been refreshed names the last message it knows as the
    parent. Only that message's descendants count, so a send from the tip of an
    older version stays in that version.

    The named message may be gone, because its turn was deleted or regenerated
    from another page. The send then joins the newest message of the
    conversation. An id from another conversation gets the same answer, so a
    caller cannot tell the two apart.
    """
    rows = _by_id(await owner.get_messages(session_id))
    shown = _displayed_below(rows, _transcript_start(rows))
    known = set(shown)
    while parent in rows and parent not in known:
        parent = rows[parent].get("parent_message_id")
    if parent not in known:
        return shown[-1] if shown else None
    below = _displayed_below(rows, parent)
    return below[-1] if below else parent


async def regeneration_target(
    owner: Any, session_id: str, message_id: int, newest_seen: int | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return the question to run again and the last message of its turn.

    ``message_id`` is the answer the page shows, or the question when no answer
    was saved. ``newest_seen`` is the newest message of that turn the page
    knows of, which can be an answer it stopped and never showed; without it,
    the named one. Raises :class:`ConversationChanged` when the turn holds or
    leads to anything newer: regenerating would discard it unseen.
    """
    rows = _by_id(await owner.get_messages(session_id))
    named = rows.get(message_id)
    question = named
    while question is not None and question["role"] != "user":
        question = rows.get(question.get("parent_message_id"))
    if named is None or question is None:
        raise ConversationChanged("The message to regenerate is no longer in this conversation.")
    turn = [rows[mid] for mid in _displayed_below(rows, question["id"])]
    seen = message_id if newest_seen is None else newest_seen
    if any(row["role"] == "user" for row in turn) or _unseen_below(rows, question["id"], seen):
        raise ConversationChanged("The message to regenerate is no longer the newest turn.")
    # A turn stopped before its first word leaves an answer that is never shown.
    empty = [row for row in rows.values() if row.get("parent_message_id") == question["id"]]
    return question, max([question, *turn, *empty], key=lambda row: int(row["id"]))


async def abandoned_refs(owner: Any, session_id: str, parent: Any) -> AbandonedTurnRefs:
    messages = await owner.get_messages(session_id)
    children: dict[str, list[Any]] = {}
    for message in messages:
        children.setdefault(str(message.get("parent_message_id") or ""), []).append(message)
    stack = list(children.get(str(parent or ""), []))
    mids: set[str] = set()
    tids: set[str] = set()
    while stack:
        message = stack.pop()
        mid = str(message["id"])
        if mid in mids:
            continue
        mids.add(mid)
        tid = (message.get("metadata") or {}).get("turn_id")
        if tid:
            tids.add(str(tid))
        stack.extend(children.get(mid, []))
    return AbandonedTurnRefs(tuple(sorted(tids)), tuple(sorted(mids)))
