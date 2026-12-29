# MIT-licensed project file (not derived from DeepTutor sources).
"""Decide which stored OCR tasks of chat attachments nobody needs any more.

OCR keeps the uploaded file, the recognized text and page pictures of every attempt. Evidence
copies what it needs into the attachment's own files, but only when somebody asks for the result.
A sweep therefore takes finished results first; after that the OCR task is not needed.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
import logging
import time
from typing import Literal

from deeptutor.services.path_service import PathService

from .attachments import (
    _retention_days,
    attachment_ocr_scopes,
    get_conversation_activity_lookup,
    refresh_attachment_parse,
)

logger = logging.getLogger(__name__)

Reason = Literal["expired", "without_owner", "inactive"]
#: An attempt has an owner before OCR gets it. The margin protects any later use of OCR that
#: records its owner afterwards.
UNOWNED_GRACE_S = 24 * 60 * 60


@dataclass(slots=True)
class OcrCleanup:
    """What one sweep of one student's workspace removes, or would remove."""

    #: Task keys with their reason.
    tasks: dict[str, Reason] = field(default_factory=dict)
    bytes_by_reason: Counter[str] = field(default_factory=Counter)
    kept: int = 0
    kept_bytes: int = 0

    def __str__(self) -> str:
        counts = Counter(self.tasks.values())
        parts = [
            f"{reason} {counts[reason]} ({self.bytes_by_reason[reason] / 1e6:.1f} MB)"
            for reason in ("expired", "without_owner", "inactive")
        ]
        return ", ".join([*parts, f"kept {self.kept} ({self.kept_bytes / 1e6:.1f} MB)"])


def find_unneeded_ocr_tasks(
    *,
    now: float | None = None,
    retention_days: float | None = None,
    activity_lookup: Callable[[str], float | None] | None = None,
    paths: PathService | None = None,
) -> OcrCleanup:
    """Tasks that are past their retention, without a conversation, or of an inactive one.

    Reads only; blocks on the disk. Covers ``paths``, or else the current account and workspace.
    """
    from deeptutor.services.ocr import list_ocr_tasks

    now = time.time() if now is None else now
    age_s = 86400 * (_retention_days() if retention_days is None else retention_days)
    lookup = activity_lookup or get_conversation_activity_lookup()
    # The tasks first: an attempt is recorded for its conversation before OCR stores it, so a task
    # listed here without an owner has lost it.
    tasks = list_ocr_tasks(paths=paths)
    owners = attachment_ocr_scopes(paths) if tasks else None
    if tasks and owners is None:
        logger.warning("No attachment records for %d stored OCR task(s)", len(tasks))
    active: dict[str, bool] = {}

    def is_active(session_id: str) -> bool:
        if lookup is None:
            return True
        if session_id not in active:
            last = lookup(session_id)
            active[session_id] = last is None or now - float(last) <= age_s
        return active[session_id]

    found = OcrCleanup()
    for task in tasks:
        age = float("inf") if task.created_at is None else now - task.created_at
        reason: Reason | None = None
        owner = owners.get(task.billing_context) if owners else None
        if owner and task.expires_at is not None and owner.unfinished == task.request_id:
            pass  # Recognized and paid for, but not taken yet.
        elif task.expires_at is not None and task.expires_at <= now:
            reason = "expired"
        elif owners is None:
            pass  # Without any records, a missing owner proves nothing.
        elif owner is None:
            if task.discarded or age > UNOWNED_GRACE_S:
                reason = "without_owner"
        # A file just sent in an old conversation is new, whatever the conversation says.
        elif age > age_s and not is_active(owner.session_id):
            reason = "inactive"
        if reason is None:
            found.kept += 1
            found.kept_bytes += task.size
        else:
            found.tasks[task.key] = reason
            found.bytes_by_reason[reason] += task.size
    return found


async def take_finished_ocr_results() -> int:
    """Store recognized attachments nobody asked for since; how many were waiting.

    Starts no recognition: an unfinished task is resumed only by its student.
    """
    from deeptutor.services.ocr import list_ocr_tasks

    def waiting() -> list[tuple[str, str]]:
        finished = {
            (task.billing_context, task.request_id)
            for task in list_ocr_tasks()
            if task.expires_at is not None
        }
        owners = (attachment_ocr_scopes() or {}) if finished else {}
        return [
            (owner.session_id, owner.attachment_id)
            for scope, owner in owners.items()
            if (scope, owner.unfinished) in finished
        ]

    attachments = await asyncio.to_thread(waiting)
    for session_id, attachment_id in attachments:
        try:
            await refresh_attachment_parse(session_id, attachment_id)
        except Exception:
            logger.exception("A recognized attachment could not be stored yet")
    return len(attachments)


def remove_unneeded_ocr_tasks(**options) -> int:
    """Apply :func:`find_unneeded_ocr_tasks` and give the space back. Blocks on the disk.

    Safe to repeat after an interruption. A task being converted right now is left alone.
    """
    from deeptutor.services.ocr import compact_ocr_storage, discard_ocr_tasks

    found = find_unneeded_ocr_tasks(**options)
    removed = discard_ocr_tasks(found.tasks)
    if removed:
        logger.info("Stored OCR tasks removed: %s", found)
    compact_ocr_storage()
    return removed
