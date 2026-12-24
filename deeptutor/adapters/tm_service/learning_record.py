"""Authorized, read-only 知识点学习记录 for the tutor (``dt.learning_record.v1``).

The tutor asks for one knowledge point's learning record while it answers a turn. Authorization is the
same as ``dt.session_source.v1``: the retrieval Bearer token on the route, plus the opaque per-turn grant
that names the user, workspace and turn. The point is read in the course of that turn; the request carries
no caller-selected owner, session or workspace. A turn without a course, a point outside the course's
outline and a foreign scope all give the same 404, so the answer never reveals what exists.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from typing import Any

from deeptutor.services.session.ports import session_reader

from .learning_draft_contract import (
    LEARNING_RECORD_V1,
    LearningRecordRequest,
    LearningRecordResponse,
)
from .retrieval_grant import GrantError, RetrievalGrantVerifier
from .retrieval_scope import InternalUserScope, ScopeError
from .retrieval_service import RetrievalHttpError


class TmLearningRecordService:
    """Resolve the grant's turn to its course, then read one point's record; never writes."""

    def __init__(self, verifier: RetrievalGrantVerifier) -> None:
        self._verifier = verifier

    async def handle(self, request: LearningRecordRequest) -> dict[str, Any]:
        try:
            grant = self._verifier.verify(request.grant)
        except GrantError as exc:
            raise RetrievalHttpError(403, exc.code, exc.message) from None
        try:
            with InternalUserScope(grant.user_id, grant.workspace):
                turn = await session_reader().get_turn(grant.turn_id)
                session_id = str((turn or {}).get("session_id") or "")
                if not session_id:
                    raise self.not_found()
                entries = await asyncio.to_thread(
                    self._read, session_id, grant.turn_id, request.kp_id, request.limit
                )
        except ScopeError:
            # A grant whose user or workspace cannot be installed is indistinguishable from no access.
            raise self.not_found() from None
        return LearningRecordResponse.model_validate(
            {"schema_version": LEARNING_RECORD_V1, "kp_id": request.kp_id, "entries": entries}
        ).model_dump(mode="json")

    @classmethod
    def _read(cls, session_id: str, turn_id: str, kp_id: str, limit: int) -> list[dict[str, Any]]:
        from deeptutor.learning.point_learning import PointLearningUnavailable
        from deeptutor.learning.service import LearningService

        try:
            return LearningService.for_point_learning_reads().turn_point_learning_record(
                session_id, turn_id, kp_id, limit=limit
            )
        except PointLearningUnavailable:
            raise cls.not_found() from None

    @staticmethod
    def not_found() -> RetrievalHttpError:
        # The approved contract shares session source's public answer for "unknown" and "no access".
        return RetrievalHttpError(404, "session_source_not_found", "Session source not found")


__all__ = ["TmLearningRecordService"]
