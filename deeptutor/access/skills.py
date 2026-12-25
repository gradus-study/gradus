"""Assigned-skill projections alongside account-owned skill services."""

from __future__ import annotations

from typing import Any

from ._delegation import _awaitable, _delegate


@_delegate("deeptutor.multi_user.skill_access")
def assigned_skill_ids(user_id: str | None = None) -> set[str]:
    """Return assigned admin skill ids for the supplied or current account.

    Raises:
        Busy: nothing was decided. A turn goes on without the skills.
    """


@_delegate("deeptutor.multi_user.skill_access")
def assigned_skill_infos(user_id: str | None = None) -> list[dict[str, Any]]:
    """Return assigned skill rows with their existing source and read-only flags."""


@_delegate("deeptutor.multi_user.skill_access")
def assert_skill_allowed(name: str) -> None:
    """Keep the assigned-skill denial's original PermissionError message."""


@_awaitable(assigned_skill_ids)
async def aassigned_skill_ids(user_id: str | None = None) -> set[str]:
    """Await :func:`assigned_skill_ids` without a synchronous check on the event loop."""


@_awaitable(assigned_skill_infos)
async def aassigned_skill_infos(user_id: str | None = None) -> list[dict[str, Any]]:
    """Await :func:`assigned_skill_infos` without a synchronous check on the event loop."""
