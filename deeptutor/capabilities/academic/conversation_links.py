"""Conversation routes checked in the student's authorized session scope."""

from __future__ import annotations

from urllib.parse import quote

from deeptutor.services.session.ports import session_reader


class ConversationLinks:
    """Cache live conversation routes for one academic tool request."""

    def __init__(self) -> None:
        self._urls: dict[str, str | None] = {}

    async def url(self, session_id: str) -> str | None:
        """Return a conversation route, or None for absent, foreign or recycled sessions."""
        if session_id not in self._urls:
            session = await session_reader().get_session(session_id)
            self._urls[session_id] = (
                f"/chat/{quote(session_id, safe='')}"
                if session is not None and session.get("deleted_at") is None
                else None
            )
        return self._urls[session_id]
