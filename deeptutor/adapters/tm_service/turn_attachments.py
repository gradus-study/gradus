"""The chat files a teaching turn tells the tutor about, by reference."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Sequence
import logging
from typing import Any

from deeptutor.services.session.attachments import (
    attachment_is_image,
    resolve_attachment_original,
)
from deeptutor.services.session.cited_attachments import (
    cited_attachment_id,
    cites_attachment,
    without_library,
)
from deeptutor.services.session.ports import ListedTurnAttachment, session_reader

from .contracts import MAX_TURN_ATTACHMENTS, TmChatAttachment
from .errors import TmServiceError

logger = logging.getLogger(__name__)


async def collect_turn_attachments(turn_id: str) -> list[TmChatAttachment]:
    """This turn's files and earlier ones on its branch, newest first.

    A failed lookup raises: an empty list would tell the tutor that nothing was sent.
    """
    try:
        listed = await session_reader().list_turn_attachments(turn_id)
        if listed is None:
            raise LookupError("The turn has no saved student message")
        return await asyncio.to_thread(_references, listed)
    except Exception as exc:
        logger.warning("Attachments of this turn could not be listed", exc_info=True)
        raise TmServiceError(
            "tm_turn_attachments_unavailable",
            type(exc).__name__,
            retryable=True,
            # Shows the learner the general failure sentence, not this detail.
            foreign_detail=True,
        ) from exc


def _references(listed: Sequence[ListedTurnAttachment]) -> list[TmChatAttachment]:
    references: list[TmChatAttachment] = []
    missing = 0
    for item in listed:
        if len(references) == MAX_TURN_ATTACHMENTS:
            break
        filename, mime_type = item["filename"], item["mime_type"]
        if resolve_attachment_original(item["session_id"], item["attachment_id"], filename) is None:
            missing += 1
            # A file sent just now still goes out: the tutor then says it could not be read.
            if item["turns_ago"] > 0:
                continue
        # An SVG is drawing code, which the picture channel cannot open.
        svg = mime_type.startswith("image/svg") or filename.casefold().endswith(".svg")
        picture = attachment_is_image(filename, mime_type) and not svg
        references.append(
            TmChatAttachment(
                attachment_id=item["attachment_id"],
                kind="image" if picture else "file",
                filename=filename,
                mime_type=mime_type,
                turns_ago=item["turns_ago"],
            )
        )
    if missing:
        logger.warning("%d attachment original(s) of this turn are missing", missing)
    return references


async def name_cited_attachments(turn_id: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The answer's citation rows, those of the student's files marked as such.

    The answer is already out, so a failed lookup only leaves these rows without a link; the
    next read of the conversation marks them.
    """
    if not cites_attachment(rows):
        return rows
    try:
        return await session_reader().name_cited_attachments(turn_id, rows)
    except Exception:
        logger.warning("Cited attachments of this turn could not be looked up", exc_info=True)
        return [without_library(row) if cited_attachment_id(row) else row for row in rows]


__all__ = ["collect_turn_attachments", "name_cited_attachments"]
