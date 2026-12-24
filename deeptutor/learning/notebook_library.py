"""Academic projections for the learner's session-owned practice notebook."""

from __future__ import annotations

from typing import Any

# The session-owned notebook_entries table is exempt from the session boundary.


class NotebookLibrary:
    """Read the session-owned practice notebook for the current workspace."""

    async def notebook_navigation(self) -> list[dict[str, Any]]:
        """Return notebook navigation rows for the current authorized workspace."""
        from deeptutor.services.session import get_sqlite_session_store

        return await get_sqlite_session_store().list_notebook_navigation()

    async def notebook_entries(self, *, page_size: int = 200) -> list[dict[str, Any]]:
        """Return all notebook entries using the session owner's paged query."""
        from deeptutor.services.session import get_sqlite_session_store

        store = get_sqlite_session_store()
        items: list[dict[str, Any]] = []
        offset = 0
        while True:
            result = await store.list_notebook_entries(limit=page_size, offset=offset)
            items.extend(result["items"])
            offset += len(result["items"])
            if not result["items"] or offset >= result["total"]:
                return items
