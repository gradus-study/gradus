# Modified by the Gradus project, 2026.
"""Dashboard API — what the home screen shows before a conversation starts.

Recent activity comes from the unified SQLite session store.

Route order matters here: ``/{entry_id}`` at the bottom of this module matches
any single segment, so every literal path must be declared above it or it will
never be reached.
"""

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from deeptutor.services.session.ports import session_reader, session_snapshots

logger = logging.getLogger(__name__)
router = APIRouter()


async def _workspace_rows(reader) -> list[dict[str, Any]]:
    """Read one index in the request's workspace, naming it on every row.

    Switching workspace is switching stores: these indexes never merge another
    workspace's content. The name stays on the row so follow-up requests and
    links remain pinned to the store the row came from.
    """
    from deeptutor.services.workspace import get_content_workspace_service
    from deeptutor.services.workspace.context import current_workspace_id

    workspace_id = current_workspace_id()
    names = {
        row["workspace_id"]: row["display_name"]
        for row in get_content_workspace_service().list_workspaces()
    }
    return [
        {
            **row,
            **({"preferences": dict(row["preferences"].values)}
               if hasattr(row.get("preferences"), "values")
               and not isinstance(row["preferences"], dict) else {}),
            "content_workspace_id": workspace_id,
            "content_workspace_name": names.get(workspace_id, ""),
        }
        for row in await reader()
    ]


@router.get("/recent")
async def get_recent_activities(limit: int = Query(50, ge=1, le=1000), type: str | None = None):
    store = session_reader()
    sessions = await store.list_sessions(limit=limit, offset=0)
    activities: list[dict[str, Any]] = []

    for session in sessions:
        capability = str(session.get("capability") or "chat")
        activity_type = capability.replace("deep_", "")
        if type is not None and activity_type != type:
            continue
        activities.append(
            {
                "id": session.get("session_id"),
                "type": activity_type,
                "capability": capability,
                "title": session.get("title", "Untitled"),
                "timestamp": session.get("updated_at", session.get("created_at", 0)),
                "summary": (session.get("last_message") or "")[:160],
                "session_ref": f"sessions/{session.get('session_id')}",
                "message_count": session.get("message_count", 0),
                "status": session.get("status", "idle"),
                "active_turn_id": session.get("active_turn_id"),
            }
        )

    return activities[:limit]


@router.get("/learning-index")
async def get_learning_index():
    """Read-only entry points into the request's workspace."""
    from deeptutor.modules.catalog import module_enabled

    async def mastery():
        from deeptutor.api.routers.mastery_path import list_topics

        return (await list_topics())["topics"]

    async def practice():
        from deeptutor.learning.notebook_library import NotebookLibrary

        return await NotebookLibrary().notebook_navigation()

    result = {}
    failed = []
    for kind, reader in (("mastery", mastery), ("practice", practice)):
        # Calling a route function directly bypasses its HTTP dependencies.
        result[kind] = []
        owner = {"practice": "questions"}.get(kind, kind)
        if not module_enabled(owner):
            continue
        try:
            result[kind] = await _workspace_rows(reader)
        except Exception:
            logger.warning("Workspace learning index unavailable: %s", kind, exc_info=True)
            failed.append(kind)
    return {"sources": result, "failed": failed}


@router.get("/source-library/{kind}")
async def get_source_library(kind: str):
    """Source indexes of the request's workspace, for the topic pickers."""

    async def read():
        if kind == "chats":
            return await session_snapshots()
        raise HTTPException(404, "Unknown source library")

    if kind == "knowledge":
        # The workspace's own knowledge bases plus the ones assigned to it.
        from deeptutor.access.knowledge import alist_visible_knowledge_bases
        from deeptutor.services.workspace.context import current_workspace_id
        from deeptutor.services.workspace.knowledge import parse_kb_id

        items = []
        for row in await alist_visible_knowledge_bases():
            # Own bases carry a local id; assigned ones name their home store.
            parsed = parse_kb_id(str(row.get("id") or ""))
            origin = parsed[0] if parsed is not None else current_workspace_id()
            items.append(
                {
                    **row,
                    "content_workspace_id": origin,
                    "content_workspace_name": row.get("provenance_label", ""),
                }
            )
        return {"items": items, "unavailable_workspaces": []}
    if kind == "practice":
        return await get_learning_library(kind)
    if kind != "chats":
        raise HTTPException(404, "Unknown source library")
    return {"items": await _workspace_rows(read), "unavailable_workspaces": []}


@router.get("/learning-library/{kind}")
async def get_learning_library(kind: str):
    """The request's workspace library of one kind."""
    can_create = True

    async def read():
        nonlocal can_create
        if kind == "mastery":
            from deeptutor.api.routers.mastery_path import list_topics

            return (await list_topics())["topics"]
        if kind == "practice":
            from deeptutor.learning.notebook_library import NotebookLibrary

            return await NotebookLibrary().notebook_entries()

    if kind not in {"mastery", "practice"}:
        raise HTTPException(status_code=404, detail="Unknown learning library")
    rows = await _workspace_rows(read)
    return {"items": rows, "unavailable_workspaces": [], "can_create": can_create}


@router.get("/{entry_id}")
async def get_activity_entry(entry_id: str):
    store = session_reader()
    session = await store.get_session(entry_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Entry not found")

    capability = str(session.get("capability") or "chat")
    return {
        "id": session.get("session_id"),
        "type": capability.replace("deep_", ""),
        "capability": capability,
        "title": session.get("title"),
        "timestamp": session.get("updated_at", session.get("created_at")),
        "content": {
            "messages": await store.get_messages(entry_id),
            "active_turns": await store.list_active_turns(entry_id),
            "status": session.get("status", "idle"),
            "summary": session.get("compressed_summary", ""),
        },
    }
