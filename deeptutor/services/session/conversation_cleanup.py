"""Legacy best-effort turn-card cleanup; whole-session cleanup is event-driven."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
import logging
from typing import Any

logger = logging.getLogger(__name__)


class ConversationCleanup:
    """What a deleted turn takes with it on the learning side.

    Deleting a turn abandons the card that turn posed. Finalised graded attempts
    and evidence stay. Every step is best effort and logged, so one failure never
    keeps the others from running or the deletion from completing.
    """

    @staticmethod
    def _enabled(name: str, enabled: Callable[[str], bool] | None) -> bool:
        if enabled is None:
            from deeptutor.modules.catalog import module_enabled as enabled
        return bool(enabled(name))

    @classmethod
    async def abandon_turn_cards(
        cls,
        session_id: str,
        turn_ids: Iterable[Any],
        *,
        enabled: Callable[[str], bool] | None = None,
    ) -> list[str]:
        """Abandon the not-final cards the given (deleted, replaced or branched-off) turns posed."""
        wanted = [str(turn_id) for turn_id in turn_ids if str(turn_id or "")]
        if not wanted:
            return []
        try:
            if not cls._enabled("mastery", enabled):
                return []
            from deeptutor.learning.service import abandon_turn_cards

            return await asyncio.to_thread(
                abandon_turn_cards, session_id, wanted
            )
        except Exception:
            logger.exception(
                "failed to abandon cards of turns %s in session %s", wanted, session_id
            )
            return []
