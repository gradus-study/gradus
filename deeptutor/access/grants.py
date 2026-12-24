"""Read-only grant queries and validation."""

from __future__ import annotations

from typing import Any

from ._delegation import _delegate


def has_individual_grant(user_id: str) -> bool:
    """Check for an individual grant without exposing its storage path."""
    from .entry import Forbidden

    try:
        from .casdoor_grants import has_individual_grant as read_individual

        return read_individual(user_id)
    except Exception as exc:
        raise Forbidden("Grant configuration unavailable") from exc


@_delegate("deeptutor.multi_user.grants")
def load_grant(user_id: str) -> dict[str, Any]:
    """Load an account grant, retaining default inheritance and malformed-file fallbacks."""


@_delegate("deeptutor.multi_user.grants")
def normalize_grant(user_id: str, payload: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize a grant without writing it or changing existing validation semantics."""


@_delegate("deeptutor.multi_user.grants")
def validate_grant(grant: dict[str, Any]) -> None:
    """Validate a grant without writing it, retaining existing ValueError messages."""
