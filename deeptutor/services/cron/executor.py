# Modified by the Gradus project, 2026.
"""Run a due cron job for its owner (chat session)."""

from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any
import uuid

from deeptutor.services.cron.service import CronJob

logger = logging.getLogger(__name__)


async def execute_job(job: CronJob) -> tuple[str, str | None]:
    """Returns ``(status, error)`` — status is ok/error/skipped."""
    if job.owner.kind != "chat":
        return "skipped", "unsupported job owner"
    return await _execute_chat_job(job)


def _reminder_prompt(job: CronJob) -> str:
    return (
        "The scheduled time has arrived. Deliver this reminder to the user now, "
        "as a brief and natural message in their language. Speak directly to them; "
        "do not narrate scheduler status or mention internal job ids.\n\n"
        f"Reminder: {job.message}"
    )


def _notification_text(text: str, *, limit: int = 240) -> str:
    compact = " ".join(str(text or "").split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1].rstrip() + "…"


async def _maybe_send_desktop_notification(job: CronJob, text: str) -> None:
    """Best-effort local desktop notification for interactive reminders.

    DeepTutor still persists/delivers through its normal chat
    channel. This is only a convenience for local macOS runs; failures are
    deliberately non-fatal because launchd/headless servers often cannot
    show notifications.
    """
    if sys.platform != "darwin":
        return
    if not text.strip():
        return

    title = f"DeepTutor: {job.name or 'Reminder'}"
    body = _notification_text(text)
    try:
        proc = await asyncio.create_subprocess_exec(
            "osascript",
            "-e",
            "on run argv",
            "-e",
            "display notification (item 1 of argv) with title (item 2 of argv)",
            "-e",
            "end run",
            body,
            title,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=5)
        if proc.returncode:
            logger.debug("macOS notification failed: %s", stderr.decode(errors="ignore"))
    except Exception:
        logger.debug("macOS notification failed", exc_info=True)


async def _execute_chat_job(job: CronJob) -> tuple[str, str | None]:
    """Run one chat turn in the owner's scope and append the exchange to the
    originating session, so the result is waiting in their chat history."""
    from deeptutor.access.account import account_context
    from deeptutor.services.model_selection.granted import LLMNotGranted, granted_llm_scope
    from deeptutor.services.workspace.context import resolve_workspace_scope, workspace_context
    from deeptutor.services.workspace.models import WorkspaceError

    prompt = _reminder_prompt(job)
    with account_context(job.owner.user_id):
        # The session lives in the store of the workspace it was scheduled from.
        try:
            scope = resolve_workspace_scope(job.owner.workspace_id)
        except WorkspaceError:
            return "error", "workspace no longer exists"
        with workspace_context(scope):
            try:
                async with granted_llm_scope():
                    return await _run_chat_turn(job, prompt)
            except LLMNotGranted as exc:
                return "error", str(exc)


async def _run_chat_turn(job: CronJob, prompt: str) -> tuple[str, str | None]:
    from deeptutor.core.context import UnifiedContext
    from deeptutor.core.stream import StreamEventType
    from deeptutor.runtime.turn_engine import get_turn_engine
    from deeptutor.services.session import get_sqlite_session_store
    from deeptutor.services.settings.interface_settings import get_turn_response_language

    store = get_sqlite_session_store()
    session = await store.get_session(job.owner.session_id)
    if session is None:
        return "error", "session no longer exists"

    history = await store.get_messages_for_context(job.owner.session_id)
    context = UnifiedContext(
        session_id=job.owner.session_id,
        user_message=prompt,
        conversation_history=[
            {"role": m.get("role"), "content": m.get("content")}
            for m in history
            if m.get("role") in {"user", "assistant"} and m.get("content")
        ],
        active_capability="chat",
        language=get_turn_response_language(),
        metadata={
            "turn_id": f"cron-{job.id}-{uuid.uuid4().hex[:8]}",
            "source": "cron",
            "cron_job_id": job.id,
        },
    )

    final_text = ""
    errors: list[str] = []
    async for event in get_turn_engine().execute(context):
        meta: dict[str, Any] = event.metadata or {}
        if event.type == StreamEventType.RESULT and event.source == "chat":
            final_text = str(meta.get("response") or "")
        elif event.type == StreamEventType.ERROR and event.content:
            errors.append(event.content)

    if not final_text.strip():
        return "error", (errors[-1] if errors else "turn produced no answer")

    await store.add_message(
        session_id=job.owner.session_id,
        role="user",
        content=prompt,
        capability="chat",
        metadata={"cron_job_id": job.id},
    )
    await store.add_message(
        session_id=job.owner.session_id,
        role="assistant",
        content=final_text,
        capability="chat",
        metadata={"cron_job_id": job.id},
    )
    await _maybe_send_desktop_notification(job, final_text)
    return "ok", None


__all__ = ["execute_job"]
