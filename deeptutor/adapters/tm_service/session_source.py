"""Authorized, read-only recall of one archive in the requesting turn's session."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from typing import Any

from deeptutor.learning.explanation_memory import ExplanationArchive
from deeptutor.services.session.ports import session_history, session_reader
from deeptutor.tools.builtin import ReadSourceTool

from .contracts import SESSION_SOURCE_SCHEMA_VERSION, SessionSourceRequest, SessionSourceResponse
from .retrieval_grant import GrantError, RetrievalGrantVerifier
from .retrieval_scope import InternalUserScope, ScopeError
from .retrieval_service import RetrievalHttpError


class TmSessionSourceService:
    """Resolve turn ownership before looking for archives; never build or compress context."""

    def __init__(self, verifier: RetrievalGrantVerifier) -> None:
        self._verifier = verifier

    async def handle(self, request: SessionSourceRequest) -> dict[str, Any]:
        try:
            grant = self._verifier.verify(request.grant)
            self._verifier.authorize(
                grant,
                user_id=request.user_id,
                turn_id=request.turn_id,
                workspace=grant.workspace,
                kb_names=(),
            )
        except GrantError as exc:
            raise RetrievalHttpError(403, exc.code, exc.message) from None

        try:
            # Store selection must happen inside the signed user/workspace scope.
            # SQLite isolates owners by database.
            with InternalUserScope(grant.user_id, grant.workspace):
                store = session_reader()
                turn = await store.get_turn(grant.turn_id)
                session_id = (turn or {}).get("session_id")
                if not session_id or await store.get_session(session_id) is None:
                    raise self._not_found()
                # The archive's own message is the leaf: its ancestor chain is the branch the
                # summary was built on, so regenerated or edited siblings never shift the grouping.
                rows = await store.get_messages_for_context(
                    session_id, leaf_message_id=self._leaf_id(request.archive_id)
                )
                for group in session_history().groups(rows):
                    if (
                        group
                        and "id" in group[-1]
                        and ExplanationArchive.archive_id(group) == request.archive_id
                    ):
                        content = ExplanationArchive.archive_text(group)
                        if request.offset >= len(content):
                            raise RetrievalHttpError(
                                400, "bad_request", "Offset is outside the archive"
                            )
                        end = min(request.offset + ReadSourceTool.HISTORY_PAGE_CHARS, len(content))
                        return SessionSourceResponse(
                            schema_version=SESSION_SOURCE_SCHEMA_VERSION,
                            archive_id=request.archive_id,
                            content=content[request.offset : end],
                            offset=request.offset,
                            next_offset=end if end < len(content) else None,
                            total_chars=len(content),
                        ).model_dump()
                raise self._not_found()
        except ScopeError as exc:
            raise RetrievalHttpError(403, exc.code, "Session scope is forbidden") from None

    @staticmethod
    def _leaf_id(archive: str) -> int | None:
        """Numeric message ids (SQLite) walk one branch; other stores keep their linear view."""
        suffix = archive.removeprefix("hs-tutor-")
        return int(suffix) if suffix.isdigit() else None

    @staticmethod
    def _not_found() -> RetrievalHttpError:
        # Missing turns, foreign sessions and missing archives have the same public answer.
        return RetrievalHttpError(404, "session_source_not_found", "Session source not found")
