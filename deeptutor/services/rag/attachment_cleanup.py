"""Leader-owned periodic cleanup of inactive chat attachment parse products."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextvars import Context
import logging
import os

logger = logging.getLogger(__name__)

DEFAULT_INTERVAL_S = 24 * 60 * 60


def _interval_s() -> float:
    try:
        return max(
            30.0,
            float(
                os.environ.get(
                    "DEEPTUTOR_CHAT_ATTACHMENT_CLEANUP_INTERVAL_S",
                    str(DEFAULT_INTERVAL_S),
                )
            ),
        )
    except (TypeError, ValueError):
        return float(DEFAULT_INTERVAL_S)


async def _each_workspace(run: Callable[[str, str], Awaitable[None]]) -> None:
    """Await ``run(user_id, workspace_id)`` in the scope of every enabled account and workspace."""
    from deeptutor.access.account import account_context, registered_users
    from deeptutor.services.workspace import get_content_workspace_service
    from deeptutor.services.workspace.context import workspace_context

    for user in registered_users():
        try:
            with account_context(user.id):
                workspace_service = get_content_workspace_service()
                workspace_ids = [
                    "",
                    *(
                        row["workspace_id"]
                        for row in workspace_service.registered_workspace_rows()
                        if row.get("kind") == "workspace"
                    ),
                ]
        except Exception:
            logger.exception("Attachment cleanup skipped account %s", user.id)
            continue
        for workspace_id in dict.fromkeys(workspace_ids):
            try:
                with account_context(user.id), workspace_context(workspace_id):
                    await run(user.id, workspace_id)
            except Exception:
                logger.exception(
                    "Attachment cleanup skipped workspace %r of account %s", workspace_id, user.id
                )


async def cleanup_all_accounts() -> int:
    """Remove parse products and stored OCR tasks nobody needs, for every student."""
    from deeptutor.services.rag.attachment_retention import (
        remove_unneeded_ocr_tasks,
        take_finished_ocr_results,
    )
    from deeptutor.services.rag.attachments import cleanup_inactive_attachment_products

    cleaned = 0

    async def clean(user_id: str, _workspace_id: str) -> None:
        nonlocal cleaned
        await take_finished_ocr_results()
        cleaned += await cleanup_inactive_attachment_products()
        try:
            from deeptutor.services.rag.attachment_libraries import current_attachment_library_store

            await asyncio.to_thread(current_attachment_library_store().sweep_unsent)
        except Exception:
            logger.exception("Unsent attachment library of account %s was not swept", user_id)
        try:
            await asyncio.to_thread(remove_unneeded_ocr_tasks)
        except Exception:
            logger.exception("Stored OCR tasks of account %s were not cleaned", user_id)

    await _each_workspace(clean)
    return cleaned


class AttachmentCleanupService:
    """Periodic sweep attached to the existing leader-owned service lifecycle."""

    def __init__(self, *, runner=cleanup_all_accounts, interval_s: float | None = None):
        self.runner = runner
        self.interval_s = _interval_s() if interval_s is None else max(30.0, float(interval_s))
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(
                self._run(),
                name="chat-attachment-cleanup",
                context=Context(),
            )

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _run(self) -> None:
        while True:
            try:
                cleaned = await self.runner()
                if cleaned:
                    logger.info(
                        "Chat attachment cleanup removed products from %d attachment(s)",
                        cleaned,
                    )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Chat attachment cleanup sweep failed")
            await asyncio.sleep(self.interval_s)


_service: AttachmentCleanupService | None = None


def get_attachment_cleanup_service() -> AttachmentCleanupService:
    global _service
    if _service is None:
        _service = AttachmentCleanupService()
    return _service


async def start_attachment_cleanup(_application_container) -> None:
    await get_attachment_cleanup_service().start()


async def stop_attachment_cleanup(_application_container) -> None:
    await get_attachment_cleanup_service().stop()


__all__ = [
    "AttachmentCleanupService",
    "cleanup_all_accounts",
    "get_attachment_cleanup_service",
    "start_attachment_cleanup",
    "stop_attachment_cleanup",
]
