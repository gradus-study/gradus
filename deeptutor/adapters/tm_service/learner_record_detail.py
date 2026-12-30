"""Grant-authorized adapter for the academic learner-record reader."""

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
from .retrieval_grant import GrantError, RetrievalGrantVerifier
from .retrieval_scope import InternalUserScope, ScopeError
from .retrieval_service import RetrievalHttpError


class TmLearnerRecordDetailService:
    """Verify the signed student/session/turn before reading any issued pointer."""

    def __init__(
        self, verifier: RetrievalGrantVerifier, *, clock: Callable[[], float] | None = None
    ) -> None:
        self._verifier = verifier
        self._clock = clock or time.time

    async def handle(self, request: LearnerRecordDetailRequest) -> dict:
        try:
            grant = self._verifier.verify(request.grant)
        except GrantError as exc:
            raise RetrievalHttpError(403, exc.code, exc.message) from None
        detail = None
        if LearningService.learner_record_enabled():
            try:
                with InternalUserScope(grant.user_id, grant.workspace):
                    learning = await asyncio.to_thread(LearningService.for_point_learning_reads)
                    detail = await learning.read_learner_record_detail(
                        session_id=grant.session_id,
                        turn_id=grant.turn_id,
                        ref=request.ref,
                        page=request.page or 1,
                        now=self._clock(),
                    )
            except ScopeError:
                pass
        return LearnerRecordDetailResponse(
            schema_version=LEARNER_RECORD_DETAIL_V1,
            outcome="ok" if detail is not None else "not_found",
            detail=detail,
        ).model_dump(mode="json", exclude_none=True)
