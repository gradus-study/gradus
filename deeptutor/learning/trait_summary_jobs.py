"""Drain per-student summary batches after learning records commit."""

from collections.abc import Awaitable, Callable
import logging
import os

from deeptutor.learning.db import LearningDatabase
from deeptutor.learning.objective_conditions import ObjectiveConditions
from deeptutor.learning.trait_store import TraitPendingTurns, TraitSummaryBatch

logger = logging.getLogger(__name__)

# Long-lived operational configuration for summary batch size.
TRAIT_SUMMARY_TURNS = int(os.environ.get("DEEPTUTOR_TRAIT_SUMMARY_TURNS", "10"))


class TraitSummaryJobs:
    """Serialize through ConditionJobs' student lock; inject the async summarizer."""

    def __init__(
        self,
        database: LearningDatabase,
        *,
        summarize: Callable[[TraitSummaryBatch], Awaitable[bool | None]] | None = None,
    ) -> None:
        self._database = database
        self._summarize = summarize if summarize is not None else self._deferred_summary

    async def _deferred_summary(self, batch: TraitSummaryBatch) -> None:
        """Leave work pending: 下一批接模型 (connect the model in the next batch)."""
        logger.info(
            "Trait summary model not connected; keeping session %s pending", batch.session_id
        )

    async def drain(self, user_id: str, session_id: str) -> None:
        """Try each selected batch once; failures remain pending for the next trigger."""
        if not ObjectiveConditions.enabled():
            return
        pending = TraitPendingTurns(self._database, user_id=user_id)
        for batch in pending.batches(session_id, threshold=TRAIT_SUMMARY_TURNS):
            if not ObjectiveConditions.enabled():
                return
            try:
                result = await self._summarize(batch)
            except Exception:
                # The collaborator must not fail the committed teaching turn or other batches.
                logger.warning("Could not summarize learning traits", exc_info=True)
                result = False
            if result is not None and ObjectiveConditions.enabled():
                pending.finish(batch, success=result)
