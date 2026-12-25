"""Request tool allowlists and the deployment exec-policy override."""

from __future__ import annotations

from ._delegation import _awaitable, _delegate


@_delegate("deeptutor.multi_user.tool_access")
def allowed_optional_tools() -> set[str] | None:
    """Return optional tools; None follows defaults and an empty set denies all.

    Raises:
        Busy: nothing was decided. A turn goes on without the tools.
    """


@_delegate("deeptutor.multi_user.tool_access")
def allowed_mcp_tools() -> set[str] | None:
    """Return MCP tools; missing user grants deny all, while admins return None.

    Raises:
        Busy: nothing was decided. A turn goes on without the tools.
    """


@_awaitable(allowed_optional_tools)
async def aallowed_optional_tools() -> set[str] | None:
    """Await :func:`allowed_optional_tools` without a synchronous check on the event loop."""


@_awaitable(allowed_mcp_tools)
async def aallowed_mcp_tools() -> set[str] | None:
    """Await :func:`allowed_mcp_tools` without a synchronous check on the event loop."""


def mcp_server_metadata(owner_id: str) -> list[dict]:
    """Return server configuration metadata under the selected backend."""
    from deeptutor.services.workspace.resources import mcp_metadata_candidates

    return mcp_metadata_candidates(owner_id, tolerate_deployment_failure=True)


@_delegate("deeptutor.multi_user.tool_access")
def exec_override() -> bool | None:
    """Return the explicit account exec override, or None to follow deployment policy."""


@_awaitable(exec_override)
async def aexec_override() -> bool | None:
    """Await :func:`exec_override` without a synchronous check on the event loop."""


@_delegate("deeptutor.multi_user.tool_access")
def combine_whitelists(caller: set[str] | None, user: set[str] | None) -> set[str] | None:
    """Intersect optional allowlists, preserving None as unrestricted."""
