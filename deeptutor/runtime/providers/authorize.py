# Modified by the Gradus project, 2026.
"""Authorisation for MCP provider tools by ownership and explicit tool grants."""

from __future__ import annotations

from collections.abc import Iterable

from deeptutor.runtime.providers.allowlist import Allowlist
from deeptutor.runtime.providers.scope import ToolScope


def authorize_mcp_tools(
    *,
    scope: ToolScope,
    user_grant: Allowlist,
    owned_names: Iterable[str] = (),
) -> Allowlist:
    """Which MCP tool names *scope* may see and call.

    ``user_grant`` is the caller's ``grant.mcp_tools`` as an
    :class:`Allowlist` (unrestricted for administrators, and — by design —
    *empty* for a non-admin whose grant omits the field, so deployment
    servers fail closed).

    ``owned_names`` are tools from servers the caller configured themselves.
    They are authorised by ownership: the admin grant governs the deployment's
    shared servers, and applying it to a user's own server would make
    self-service configuration silently useless.
    """
    if scope.exclusive_capability:
        return Allowlist.of([])

    caller = Allowlist.of(scope.caller_whitelist)
    shared_gate = caller.narrow(user_grant)
    if shared_gate.is_unrestricted:
        return Allowlist.unrestricted()

    return shared_gate.widen(owned_names)


__all__ = ["authorize_mcp_tools"]
