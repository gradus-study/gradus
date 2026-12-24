# Modified by the Gradus project, 2026.
"""What a turn needs to know to decide which provider tools it may use.

Policy decisions live in :mod:`deeptutor.runtime.providers.authorize`;
this record carries only their per-turn inputs.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ToolScope:
    """Identity + per-turn policy inputs for external-provider tools."""

    #: Id of the owning account, as resolved by current_owner_id.
    owner_id: str = ""
    # None inherits the account surface; empty explicitly disables MCP.
    workspace_mcp: frozenset[str] | None = None
    session_id: str = ""
    #: The caller's configured whitelist.
    #: ``None`` = the caller imposes no restriction.
    caller_whitelist: frozenset[str] | None = None
    #: An exclusive knowledge capability owns the turn and replaces the tool
    #: surface, so provider tools must not be advertised (see ``authorize``).
    exclusive_capability: bool = False


__all__ = ["ToolScope"]
