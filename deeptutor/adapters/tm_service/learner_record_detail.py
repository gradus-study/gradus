"""Academic learner-record reader invoked inside the verified HTTP request scope."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import time

from deeptutor.learning.service import LearningService

from .learner_record_detail_contract import (
    LEARNER_RECORD_DETAIL_V1,
    LearnerRecordDetailRequest,
    LearnerRecordDetailResponse,
)


class TmLearnerRecordDetailService:
    """Read issued pointers for the session/turn verified by the HTTP boundary."""

    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time.time

    async def handle(
        self, request: LearnerRecordDetailRequest, session_id: str, turn_id: str
    ) -> dict:
        """Read details in the caller's verified account/workspace scope.

        The HTTP boundary verifies the grant and supplies its session/turn.
        Those identifiers must come from the grant, not the request body.
        """
        detail = None
        if LearningService.learner_record_enabled():
            learning = await asyncio.to_thread(LearningService.for_point_learning_reads)
            detail = await learning.read_learner_record_detail(
                session_id=session_id,
                turn_id=turn_id,
                ref=request.ref,
                page=request.page or 1,
                now=self._clock(),
            )
        return LearnerRecordDetailResponse(
            schema_version=LEARNER_RECORD_DETAIL_V1,
            outcome="ok" if detail is not None else "not_found",
            detail=detail,
        ).model_dump(mode="json", exclude_none=True)
