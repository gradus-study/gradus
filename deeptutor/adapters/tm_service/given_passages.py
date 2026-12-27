# MIT-licensed project file (not derived from DeepTutor sources).
"""The texts of the passages a request already has, so that no copy of them comes back.

The request names them by id. The same text can lie in a sent file, in an own library and in the
textbook, under another id in each, so all three places are read.
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection
from dataclasses import dataclass
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

UNREAD_NOTE = (
    "Given passages could not be compared by text; the same text may come back under another id."
)


@dataclass(frozen=True, slots=True)
class GivenTexts:
    """``hashes`` of the texts; ``unread`` if one of the places could not be read."""

    hashes: frozenset[str] = frozenset()
    unread: bool = False


async def read_given_texts(
    turn_id: str, chunk_ids: Collection[str], folders: Collection[Path] = ()
) -> GivenTexts:
    """Look the passages up in the files of the conversation and in the libraries at ``folders``."""
    from deeptutor.services.rag.hybrid.search import library_passage_hashes

    if not chunk_ids:
        return GivenTexts()
    hashes: frozenset[str] = frozenset()
    unread = False
    for found in await asyncio.gather(
        _sent_passage_hashes(turn_id, chunk_ids),
        library_passage_hashes(folders, chunk_ids),
        return_exceptions=True,
    ):
        if isinstance(found, Exception):
            # A repeated passage does less harm than a missing one.
            logger.warning("given_passages_unread type=%s", type(found).__name__)
            unread = True
        elif isinstance(found, BaseException):
            raise found
        else:
            hashes |= found[0]
            unread = unread or found[1]
    return GivenTexts(hashes, unread)


async def _sent_passage_hashes(
    turn_id: str, chunk_ids: Collection[str]
) -> tuple[frozenset[str], bool]:
    from deeptutor.services.rag import attachment_passage_texts, is_attachment_passage
    from deeptutor.services.rag.hybrid.search import HELD_TEXT_SECONDS
    from deeptutor.services.rag.pipelines.library_search.final_sources import content_hash
    from deeptutor.services.session.ports import session_reader

    wanted = [value for value in chunk_ids if is_attachment_passage(value)]
    if not wanted:
        return frozenset(), False
    async with asyncio.timeout(HELD_TEXT_SECONDS):
        turn = await session_reader().get_turn(turn_id)
        session_id = str((turn or {}).get("session_id") or "")
        texts = await asyncio.to_thread(attachment_passage_texts, session_id, wanted)
    return frozenset(map(content_hash, texts)), False
