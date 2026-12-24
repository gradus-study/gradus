"""Authorized, read-only saved 关于我 for the tutor."""

from __future__ import annotations

import asyncio
import logging

from deeptutor.services.auth import get_about_me
from deeptutor.services.session.ports import session_reader

from .about_me_v1_contract import ABOUT_ME_V1, AboutMeRequest, AboutMeResponse
from .retrieval_grant import GrantError, RetrievalGrantVerifier
from .retrieval_scope import InternalUserScope, ScopeError
from .retrieval_service import RetrievalHttpError

logger = logging.getLogger(__name__)


class TmAboutMeService:
    """Read the grant owner's saved text, never drafts or candidate preferences."""

    def __init__(self, verifier: RetrievalGrantVerifier) -> None:
        self._verifier = verifier

    async def handle(self, request: AboutMeRequest) -> dict[str, str]:
        try:
            grant = self._verifier.verify(request.grant)
        except GrantError as exc:
            raise RetrievalHttpError(403, exc.code, exc.message) from None
        try:
            with InternalUserScope(grant.user_id, grant.workspace) as user:
                turn = await session_reader().get_turn(grant.turn_id)
                if not (turn or {}).get("session_id"):
                    raise self.not_found()
                value = await asyncio.to_thread(get_about_me, user.username)
                if value is None:
                    raise self.not_found()
        except ScopeError:
            raise self.not_found() from None
        response = AboutMeResponse(schema_version=ABOUT_ME_V1, **value)
        logger.info(
            "about_me read address_length=%d free_text_length=%d",
            len(response.address),
            len(response.free_text),
        )
        return response.model_dump(mode="json")

    @staticmethod
    def not_found() -> RetrievalHttpError:
        return RetrievalHttpError(404, "session_source_not_found", "Session source not found")
