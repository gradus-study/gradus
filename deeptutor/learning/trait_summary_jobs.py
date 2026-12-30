"""Drain per-student summary batches after learning records commit."""

from collections.abc import Awaitable, Callable
import logging

from deeptutor.learning.db import LearningDatabase
from deeptutor.learning.objective_conditions import ObjectiveConditions
from deeptutor.learning.trait_store import TRAIT_SUMMARY_TURNS as TRAIT_SUMMARY_TURNS
from deeptutor.learning.trait_store import TraitPendingTurns, TraitSummaryBatch
from deeptutor.learning.trait_summary import TraitSummarizer

logger = logging.getLogger(__name__)


class TraitSummaryJobs:
    """Serialize through ConditionJobs' student lock; inject the async summarizer."""

    def __init__(
        self,
        database: LearningDatabase,
        *,
        summarize: Callable[[TraitSummaryBatch], Awaitable[bool | None]] | None = None,
    ) -> None:
        self._database = database
        self._summarize = summarize

    async def drain(self, user_id: str, session_id: str) -> None:
        """Try each selected batch once; failures remain pending for the next trigger."""
        if not ObjectiveConditions.enabled():
            return
        pending = TraitPendingTurns(self._database, user_id=user_id)
        summarize = self._summarize or TraitSummarizer(self._database, user_id=user_id).summarize
        for batch in pending.batches(session_id, threshold=TRAIT_SUMMARY_TURNS):
            if not ObjectiveConditions.enabled():
                return
            try:
                result = await summarize(batch)
            except Exception:
                # The collaborator must not fail the committed teaching turn or other batches.
                logger.warning("Could not summarize learning traits", exc_info=True)
                result = False
            if result is not None and ObjectiveConditions.enabled():
                pending.finish(batch, success=result)
