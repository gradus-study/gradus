# Modified by the Gradus project, 2026.
"""Unified repository-backed session management."""

from .ports import conversation_last_active_at
from .protocol import SessionStoreProtocol
from .sqlite_store import (
    SQLiteSessionStore,
    get_sqlite_session_store,
    get_sqlite_session_store_for,
    make_imported_session_id,
)
from .turn_runtime import TurnRuntimeManager, get_turn_runtime_manager


def get_session_store() -> SessionStoreProtocol:
    """Return the local SQLite session store for the current account and workspace."""
    store = get_sqlite_session_store()
    from .deletion_lifecycle import compose_session_deletions

    compose_session_deletions(store)
    return store


__all__ = [
    "conversation_last_active_at",
    "SessionStoreProtocol",
    "SQLiteSessionStore",
    "TurnRuntimeManager",
    "get_session_store",
    "get_sqlite_session_store",
    "get_sqlite_session_store_for",
    "get_turn_runtime_manager",
    "make_imported_session_id",
]
