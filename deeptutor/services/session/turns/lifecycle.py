# Modified by the Gradus project, 2026.
"""Generated behavior slice of the unified turn runtime."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import contextlib
import hashlib
import inspect
import logging
import time
from typing import TYPE_CHECKING, Any

from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.runtime.coordination.heartbeat import LeaseHeartbeat
from deeptutor.services.session.protocol import SessionStoreProtocol
from deeptutor.services.session.scope import store_scope
from deeptutor.services.session.stored_failures import READER_TEXT
from deeptutor.services.session.turn_providers import TurnCompositionProviders

from .._turn_runtime_shared import _TurnExecution
from .inbox import TurnInbox

if TYPE_CHECKING:
    from deeptutor.runtime.coordination import RuntimeCoordinator

logger = logging.getLogger(__name__)


class TurnLifecycle:
    def __init__(
        self,
        store: SessionStoreProtocol | None = None,
        *,
        coordinator: RuntimeCoordinator | None = None,
        owner_id: str = "",
        turn_engine: Any | None = None,
        explanation_history_factory: Callable | None = None,
        composition_providers: TurnCompositionProviders | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        from deeptutor.services.session import get_session_store

        self.store = store or get_session_store()
        self.coordinator = coordinator
        self.owner_id = owner_id
        self._explanation_history_factory = explanation_history_factory
        self._clock = clock
        if turn_engine is None:
            from deeptutor.runtime.turn_engine import get_turn_engine

            turn_engine = get_turn_engine()
        self.turn_engine = turn_engine
        if composition_providers is None:
            composition_providers = getattr(turn_engine, "composition_providers", None)
        if composition_providers is None:
            from deeptutor.runtime.turn_engine import get_turn_engine

            composition_providers = get_turn_engine().composition_providers
        self._composition_providers = composition_providers
        scope_digest = hashlib.sha256(
            store_scope(self.store).cache_key.encode("utf-8")
        ).hexdigest()[:16]
        self._coordination_scope = scope_digest
        self._lock = asyncio.Lock()
        self._executions: dict[str, _TurnExecution] = {}
        # Per-turn reply queues used by tools that pause the agentic
        # loop (e.g. ``ask_user``). Queue is created in ``_run_turn``
        # before the orchestrator is invoked and cleaned up in the
        # ``finally`` block, so callers of ``submit_user_reply`` see
        # ``False`` for any turn that is no longer awaiting input.
        # Each entry is a dict of shape:
        #   {"text": str, "answers": list[{"questionId": str, "text": str}] | None}
        # ``text`` is always present (flat fallback for legacy callers);
        # ``answers`` carries the structured per-question replies when the
        # frontend sends the v2 ``ask_user`` shape.
        self._inboxes: dict[str, TurnInbox] = {}
        self._reply_queues: dict[str, asyncio.Queue[dict[str, Any] | None]] = {}
        self.store.turn_runtime_control = self
        turn_changes = getattr(self.store, "turn_change_lifecycle", None)
        refresh_runtime = getattr(turn_changes, "refresh_runtime", None)
        if callable(refresh_runtime):
            refresh_runtime()

    async def close(self, *, drain_timeout_seconds: float = 0.0) -> None:
        """Stop the running turns and deterministically release runtime resources."""
        async with self._lock:
            executions = list(self._executions.values())
            reply_queues = list(self._reply_queues.values())
            self._reply_queues.clear()
            self._inboxes.clear()

        tasks: list[asyncio.Task[Any]] = []
        for execution in executions:
            task = execution.task or execution.preparation_task
            if task is not None and not task.done():
                execution.shutdown_requested = True
                tasks.append(task)
        for queue in reply_queues:
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(None)
        if tasks:
            if drain_timeout_seconds > 0:
                _done, pending = await asyncio.wait(tasks, timeout=float(drain_timeout_seconds))
            else:
                pending = set(tasks)
            for task in pending:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        # A finished task may still have its completion callback queued.
        # Let it register cleanup before collecting those tasks.
        await asyncio.sleep(0)
        cleanup_tasks = [e.cleanup_task for e in executions if e.cleanup_task is not None]
        if cleanup_tasks:
            await asyncio.gather(*cleanup_tasks, return_exceptions=True)
        late_save_tasks = [e.late_save_task for e in executions if e.late_save_task is not None]
        if late_save_tasks:
            await asyncio.gather(*late_save_tasks, return_exceptions=True)
        async with self._lock:
            self._executions.clear()

        close_store = getattr(self.store, "close", None)
        if callable(close_store):
            result = close_store()
            if inspect.isawaitable(result):
                await result

    async def _open_turn_tail(self, execution: _TurnExecution) -> None:
        """Keep the shared event tail open after releasing the turn lease."""
        if self.coordinator is None or execution.lease is None or execution.tail_opened:
            return
        # Noted first: a cancellation in the middle can leave an open tail behind.
        execution.tail_opened = True
        try:
            await self.coordinator.open_tail(execution.turn_id)
        except Exception:
            # What the turn saved is safe: only what it still pushes depends on this.
            logger.warning(
                "Could not keep the tail of turn %s open", execution.turn_id, exc_info=True
            )

    async def _close_turn_tail(self, execution: _TurnExecution) -> None:
        """Close the shared event tail after the final event has been published."""
        if self.coordinator is not None and execution.tail_opened:
            await self.coordinator.close_tail(execution.turn_id)

    async def _release_turn_lease(self, execution: _TurnExecution) -> None:
        """Release admission once the terminal state is durable."""
        if execution.lease is None or self.coordinator is None or execution.lease_released:
            return

        if execution.lease_heartbeat is not None:
            await execution.lease_heartbeat.close()
            execution.lease_lost |= execution.lease_heartbeat.lost.is_set()
            execution.lease_heartbeat = None

        coordination_task = execution.coordination_task
        if (
            coordination_task is not None
            and coordination_task is not asyncio.current_task()
            and not coordination_task.done()
        ):
            coordination_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await coordination_task

        if (
            execution.turn_admitted
            and not execution.terminal_persisted
            and not execution.lease_lost
        ):
            execution.lease_lost = True
            logger.warning(
                "Turn %s terminal persistence was not confirmed; leaving lease for recovery",
                execution.turn_id,
            )
        if execution.lease_lost:
            # Redis recovery discovers abandoned rows through the expiry index.
            # Releasing an unproven lease would remove that candidate before
            # recovery can persist worker_lost. Let it expire instead.
            return

        try:
            await self.coordinator.release_turn(execution.lease)
        except Exception:
            # The finalizer retries this idempotently if release is transiently
            # unavailable. A lease TTL/recovery path remains the last resort.
            logger.warning(
                "Turn lease release failed before DONE for %s",
                execution.turn_id,
                exc_info=True,
            )
            return
        execution.lease_released = True

    def _start_turn_heartbeat(self, execution: _TurnExecution) -> None:
        if self.coordinator is None or execution.lease is None:
            return

        def lost() -> None:
            execution.lease_lost = True
            task = execution.task or execution.preparation_task
            if task is not None and not task.done():
                task.cancel()

        execution.lease_heartbeat = LeaseHeartbeat(
            self.coordinator,
            execution.lease,
            min(10.0, float(getattr(self.coordinator, "lease_ttl_seconds", 30.0)) / 3),
            lost,
        )
        execution.lease_heartbeat.start()

    @staticmethod
    def _check_turn_ownership(execution: _TurnExecution) -> None:
        if execution.lease_heartbeat is not None and execution.lease_heartbeat.lost.is_set():
            execution.lease_lost = True
        if execution.lease_lost:
            raise asyncio.CancelledError

    def _turn_task_done(self, execution: _TurnExecution, task: asyncio.Task[None]) -> None:
        if execution.lease is None or execution.lease_released:
            return
        if (
            self._executions.get(execution.turn_id) is execution
            and execution.late_save_task is None
        ):
            # Cancellation before the coroutine's first step skips its finally.
            # The owner marker distinguishes that case from a finalized runner;
            # a runner still waiting on a late answer save stays listed until
            # that save ends, but it has torn down everything else.
            if execution.lease_heartbeat is not None:
                execution.cleanup_task = asyncio.create_task(
                    self._cleanup_unstarted_turn(execution, task)
                )
            return
        # The runner has torn down and its workspace activity guard has exited
        # before done callbacks run, so a lease still held here covers the
        # whole teardown. This also retries a release that failed earlier.
        execution.cleanup_task = asyncio.create_task(self._release_turn_lease(execution))

    async def _cleanup_unstarted_turn(
        self, execution: _TurnExecution, task: asyncio.Task[None]
    ) -> None:
        status = "cancelled" if task.cancelled() else "failed"
        error = "Turn cancelled" if task.cancelled() else str(task.exception() or "")
        if execution.shutdown_requested:
            status, error = "failed", "Server shutdown interrupted this turn"
        try:
            if not execution.lease_lost:
                transitioned = await self._transition_execution(
                    execution,
                    status,
                    error,
                    failure_code="server_shutdown" if execution.shutdown_requested else "",
                    retryable=execution.shutdown_requested,
                )
                if not transitioned:
                    execution.lease_lost = True
                    return
                await self._release_turn_lease(execution)
                await self._publish_live_event(
                    execution,
                    StreamEvent(
                        type=StreamEventType.DONE,
                        source=execution.capability,
                        metadata={"status": status},
                    ),
                )
                await self._flush_buffered_events(execution)
        finally:
            if isinstance(execution.payload.get("_tm_course"), dict):
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await asyncio.shield(self._finish_course_turn(execution.turn_id, status=status))
            await self._release_turn_lease(execution)
            async with self._lock:
                self._executions.pop(execution.turn_id, None)

    async def _transition_execution(
        self,
        execution: _TurnExecution,
        status: str,
        error: str = "",
        *,
        failure_code: str = "",
        retryable: bool = False,
    ) -> bool:
        self._check_turn_ownership(execution)
        # A turn parked on ``ask_user`` sits at ``waiting_input``, and the
        # waiter's ``finally`` fires its restore to ``running`` through
        # ``asyncio.shield`` — fire-and-forget, so on a cancellation it races
        # this write and loses about as often as it wins. A terminal write
        # that accepts only ``running`` therefore no-ops on exactly the turns
        # a learner stopped mid-question: no terminal row, no ``done`` event,
        # and a durable ``waiting_input`` row that ``_begin_turn_sync`` counts
        # as active — every later message in that session is refused with
        # "Session already has an active turn" (#1297, #1359). Both are live
        # states owned by this execution, so both are valid predecessors of
        # its terminal state; the fencing token is what proves ownership, and
        # it is unchanged.
        fencing_token = execution.lease.fencing_token if execution.lease is not None else None
        for expected in ("running", "waiting_input"):
            if await self.store.transition_turn(
                execution.turn_id,
                status,
                expected_status=expected,
                fencing_token=fencing_token,
                error=error,
                failure_code=failure_code,
                retryable=retryable,
            ):
                execution.terminal_persisted = True
                return True
        logger.warning(
            "Turn %s terminal persistence was rejected",
            execution.turn_id,
        )
        return False

    async def _coordinate_execution(self, execution: _TurnExecution) -> None:
        """Consume commands; the admission heartbeat owns lease renewal."""
        if self.coordinator is None or execution.lease is None:
            return
        lease = execution.lease
        command_cursor = "0-0"
        try:
            while execution.task is None or not execution.task.done():
                commands = await self.coordinator.read_commands(
                    execution.turn_id, after_id=command_cursor
                )
                for command_cursor, command in commands:
                    if command.kind == "cancel":
                        task = execution.task or execution.preparation_task
                        if task is not None:
                            task.cancel()
                        return
                    if command.kind == "submit_user_reply":
                        delivered = await self.submit_user_reply(
                            execution.turn_id,
                            text=command.payload.get("text"),
                            answers=command.payload.get("answers"),
                        )
                        if not delivered:
                            turn = await self.store.get_turn(execution.turn_id)
                            persisted_status = str((turn or {}).get("status") or "")
                            logger.warning(
                                "submit_user_reply command %s for turn %s was "
                                "accepted (lease owner=%s) but not delivered: no "
                                "waiter is registered (persisted status=%s)",
                                command.command_id,
                                execution.turn_id,
                                lease.owner_id,
                                persisted_status or "unknown",
                            )
                            if persisted_status == "waiting_input":
                                # The owner lease is alive, but the execution
                                # that owned the ask_user waiter is not. A
                                # queued command can never reach a queue that
                                # no longer exists, so the false-positive ACK
                                # must be followed by a terminal stream; the
                                # cancellation path persists error+done and
                                # frees the session for the next turn.
                                if execution.task is not None and not execution.task.done():
                                    execution.task.cancel()
                                return
                    elif command.kind == "user_input":
                        self.deliver_user_input(
                            execution.turn_id,
                            command.command_id,
                            str(command.payload.get("content") or ""),
                            withdraw=str(command.payload.get("withdraw") or "") or None,
                        )
                await asyncio.sleep(0.1)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Continuing without a provable lease risks split-brain. Stop the
            # Python coroutine; the leader recovery service writes the durable
            # retryable failure after Redis becomes available again.
            execution.lease_lost = True
            task = execution.task or execution.preparation_task
            if task is not None:
                task.cancel()

    async def cancel_turn(self, turn_id: str) -> bool:
        async with self._lock:
            execution = self._executions.get(turn_id)
        task = (execution.task or execution.preparation_task) if execution is not None else None
        if task is None or task.done():
            if self.coordinator is not None:
                return False
            turn = await self.store.get_turn(turn_id)
            if turn is None or turn.get("status") != "running":
                return False
            await self.store.update_turn_status(turn_id, "cancelled", "Turn cancelled")
            return True
        task.cancel()
        # Wait for the task to finish so its finally block (including save)
        # completes before the caller proceeds.
        try:
            await task
        except asyncio.CancelledError:
            pass
        if execution.cleanup_task is not None:
            await execution.cleanup_task
        return True

    async def cancel_turn_and_wait(self, turn_id: str) -> bool:
        if self.coordinator is None:
            return await self.cancel_turn(turn_id)
        active = {"queued", "running", "waiting_input"}
        turn = await self.store.get_turn(turn_id)
        if str((turn or {}).get("status") or "") not in active:
            return await self.coordinator.get_lease(turn_id) is None
        if await self.coordinator.get_lease(turn_id) is None:
            return await self.store.transition_turn(
                turn_id,
                "cancelled",
                expected_status=turn["status"],
                fencing_token=turn.get("fencing_token"),
            )
        await self.coordinator.submit_command(turn_id, "cancel", {})
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            turn = await self.store.get_turn(turn_id)
            if str((turn or {}).get("status") or "") not in active:
                if await self.coordinator.get_lease(turn_id) is None:
                    return True
            await asyncio.sleep(0.05)
        return False

    def deliver_user_input(
        self,
        turn_id: str,
        command_id: str,
        content: str,
        *,
        withdraw: str | None = None,
    ) -> bool:
        """Put a message sent mid-turn in the turn's inbox, or take one back.

        ``False`` when the turn has no inbox (it already ended); the client
        still holds the message and sends it as the next turn.
        """
        inbox = self._inboxes.get(turn_id)
        if inbox is None:
            return False
        if withdraw:
            inbox.withdraw(withdraw)
        else:
            inbox.put(command_id, content)
        return True

    async def submit_user_reply(
        self,
        turn_id: str,
        text: str | None = None,
        *,
        answers: list[dict[str, Any]] | None = None,
    ) -> bool:
        """Deliver a user reply to a turn that's paused on ``ask_user``.

        Returns ``True`` if the turn was waiting and the reply was
        accepted; ``False`` if no waiter is registered (turn finished,
        was cancelled, or the model never asked).

        Accepts either ``text`` (single free-form reply, legacy single-
        question shape) or ``answers`` (list of ``{questionId, text}``
        pairs, v2 multi-question shape). Both may be passed; the
        consumer prefers structured ``answers`` when present and falls
        back to ``text`` for the legacy case. The payload is enqueued —
        the pipeline's ``await waiter()`` call unblocks on the next
        event-loop tick and substitutes the reply into the matching
        ``role=tool`` message.
        """
        queue = self._reply_queues.get(turn_id)
        if queue is None:
            return False
        payload: dict[str, Any] = {"text": text or "", "answers": answers}
        await queue.put(payload)
        return True

    async def _publish_mastery_path_change(
        self,
        execution: _TurnExecution,
        *,
        capability_name: str,
        started_on: str,
        ended_on: str,
        mastery_mode: bool = False,
    ) -> None:
        """Announce a path the turn moved onto, so the client stops lying."""
        if (
            not (capability_name == "mastery_path" or mastery_mode)
            or not ended_on
            or ended_on == started_on
        ):
            return
        await self._publish_live_event(
            execution,
            StreamEvent(
                type=StreamEventType.SESSION_META,
                source="turn_runtime",
                metadata={"mastery_path_id": ended_on},
            ),
        )

    async def _publish_course_opening(self, execution: _TurnExecution, context: Any) -> None:
        """Course proposal and ``SESSION_META {tm_course}`` before the first content."""
        from deeptutor.services.session.turn_change_lifecycle import compose_turn_changes

        for event in await compose_turn_changes(self.store).hooks.opening_events(context):
            await self._publish_live_event(execution, event)

    async def _publish_course_closing(self, execution: _TurnExecution) -> None:
        """After content and before done: a shift proposal or a late name suggestion."""
        from deeptutor.services.session.turn_change_lifecycle import compose_turn_changes

        try:
            events = await compose_turn_changes(self.store).hooks.closing_events(execution.turn_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning(
                "course closing events failed for turn %s", execution.turn_id, exc_info=True
            )
            return
        for event in events:
            await self._publish_live_event(execution, event)

    async def _finish_course_turn(
        self, turn_id: str, *, status: str = "", message_id: Any = None
    ) -> None:
        """Close the teaching turn's course record; the binding itself stays."""
        from deeptutor.services.session.turn_change_lifecycle import compose_turn_changes

        with contextlib.suppress(Exception):
            await compose_turn_changes(self.store).hooks.finish(
                turn_id, status=status, message_id=message_id
            )

    async def _publish_mastery_mode_change(
        self,
        execution: _TurnExecution,
        *,
        started_in: str,
        ended_in: str,
    ) -> None:
        """Announce a mode the tutor switched into, so the client stops lying.

        The three mode buttons above the transcript are the learner's only sign
        of which tools the tutor may reach for. A switch the tutor made itself
        already reached the conversation's stored preference, but an open
        client would keep the old one highlighted until a reload — so the tutor
        would say "I have switched to outline mode" over a header still reading
        "Study", which is the product contradicting itself out loud.
        """
        if not ended_in or ended_in == started_in:
            return
        await self._publish_live_event(
            execution,
            StreamEvent(
                type=StreamEventType.SESSION_META,
                source="turn_runtime",
                metadata={"mastery_session_mode": ended_in},
            ),
        )

    async def _publish_live_event(
        self,
        execution: _TurnExecution,
        event: StreamEvent,
    ) -> dict[str, Any]:
        self._check_turn_ownership(execution)
        if event.type == StreamEventType.DONE:
            from deeptutor.services.llm.metrics import current_usage

            collector = current_usage.get()
            if collector is not None and collector.turn_id == execution.turn_id:
                if summary := collector.summary():
                    event.metadata = {**event.metadata, "usage_summary": summary}
            if not event.metadata.get("status"):
                event.metadata = {**event.metadata, "status": "completed"}
        elif event.type in {StreamEventType.ERROR, StreamEventType.TOOL_RESULT} or (
            event.type == StreamEventType.PROGRESS and event.metadata.get("call_state") == "error"
        ):
            event.metadata = {**event.metadata, READER_TEXT: True}
        event.session_id = execution.session_id
        event.turn_id = execution.turn_id
        payload = event.to_dict()
        if self.coordinator is not None and execution.lease is not None:
            payload = await self.coordinator.publish_event(execution.turn_id, payload)
        async with self._lock:
            current = self._executions.get(execution.turn_id, execution)
            seq = int(payload.get("seq") or 0)
            if seq <= 0:
                seq = current.next_seq
                current.next_seq += 1
                if current is not execution:
                    execution.next_seq = max(execution.next_seq, current.next_seq)
            else:
                current.next_seq = max(current.next_seq, seq + 1)
                execution.next_seq = max(execution.next_seq, seq + 1)
            payload["seq"] = seq
            current.events.append(payload)
            if current is not execution:
                execution.events.append(payload)
        if event.type == StreamEventType.DONE or (
            len(execution.events) - len(execution.persisted_events) >= 25
        ):
            # Persist the complete event prefix before finishing the turn.
            await self._flush_buffered_events(execution)
        elif execution.flush_task is None or execution.flush_task.done():
            execution.flush_task = asyncio.create_task(self._flush_live_prefix(execution))
        return payload

    async def _flush_live_prefix(self, execution: _TurnExecution) -> None:
        """Bound the crash-loss window even when the next model/tool is quiet."""
        delay = 0.25
        while True:
            await asyncio.sleep(delay)
            if execution.lease_lost:
                return
            try:
                await self._flush_buffered_events(execution)
            except Exception:
                # Keep the pending prefix and retry transient storage errors.
                # Terminal flushes still propagate failure to the turn owner.
                logger.exception("Live event persistence failed for turn %s", execution.turn_id)
                delay = min(delay * 2, 5.0)
                continue
            if len(execution.persisted_events) == len(execution.events):
                return
            delay = 0.25

    async def _flush_buffered_events(self, execution: _TurnExecution) -> None:
        """Persist the pending prefix, serialized with periodic and terminal writes."""
        async with execution.flush_lock:
            await self._flush_buffered_events_once(execution)

    async def _flush_buffered_events_once(self, execution: _TurnExecution) -> None:
        """One serialized persistence attempt for :meth:`_flush_buffered_events`."""
        async with self._lock:
            events = list(execution.events)
        persisted_events = list(execution.persisted_events)
        pending = events[len(persisted_events) :]
        if not pending:
            execution.events_persisted = len(persisted_events) == len(events)
            execution.events_flushed = True
            return

        append_batch = getattr(self.store, "append_events", None)
        if callable(append_batch):
            try:
                persisted_batch = await append_batch(
                    execution.turn_id,
                    pending,
                    fencing_token=(
                        execution.lease.fencing_token if execution.lease is not None else None
                    ),
                )
            except ValueError as exc:
                # A turn can disappear when the session is deleted while the
                # turn task is draining post-stream persistence.
                if "Turn not found:" not in str(exc):
                    raise
                logger.warning(
                    "Skip persisting %d buffered event(s) for missing turn %s",
                    len(pending),
                    execution.turn_id,
                )
                execution.persisted_events = persisted_events
                execution.events_persisted = True
                execution.events_flushed = True
                return
            execution.persisted_events = persisted_events + list(persisted_batch)
            execution.events_persisted = len(execution.persisted_events) == len(events)
            execution.events_flushed = True
            return

        try:
            for index, payload in enumerate(pending):
                try:
                    persisted = await self.store.append_turn_event(execution.turn_id, payload)
                except ValueError as exc:
                    # A turn can disappear when the session is deleted while the turn
                    # task is draining post-stream persistence. Avoid cascading
                    # failures. The turn will not come back, so drop the whole
                    # remaining batch with one summary line instead of logging once
                    # per buffered event.
                    if "Turn not found:" not in str(exc):
                        raise
                    logger.warning(
                        "Skip persisting %d buffered event(s) for missing turn %s (first: %s)",
                        len(pending) - index,
                        execution.turn_id,
                        payload.get("type", ""),
                    )
                    break
                persisted_events.append(persisted)
        except Exception:
            # Cache a committed prefix so retries continue after it instead of
            # duplicating already persisted events on non-batching backends.
            execution.persisted_events = persisted_events
            raise
        execution.persisted_events = persisted_events
        execution.events_persisted = len(persisted_events) == len(events)
        execution.events_flushed = True
