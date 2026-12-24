# Modified by the Gradus project, 2026.
"""Request-local current user context."""

from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Any

from .models import CurrentUser, normalize_role
from .paths import scope_for_user

_current_user: ContextVar[CurrentUser | None] = ContextVar("deeptutor_current_user", default=None)


def set_current_user(user: CurrentUser) -> Token[CurrentUser | None]:
    return _current_user.set(user)


def reset_current_user(token: Token[CurrentUser | None]) -> None:
    _current_user.reset(token)


def get_current_user() -> CurrentUser:
    from deeptutor.access.account import Unauthenticated

    user = _current_user.get()
    if user is None:
        raise Unauthenticated("An explicit account context is required.")
    return user_by_id(user.id)


def get_current_user_or_none() -> CurrentUser | None:
    from deeptutor.access.account import Unauthenticated

    user = _current_user.get()
    if user is None:
        return None
    try:
        return user_by_id(user.id)
    except Unauthenticated:
        return None


def user_from_token_payload(payload: Any | None) -> CurrentUser:
    from deeptutor.access.account import Unauthenticated

    if payload is None:
        raise Unauthenticated("Not authenticated.")
    user_id = str(getattr(payload, "user_id", "") or "")
    return user_by_id(user_id)


def user_by_id(user_id: str) -> CurrentUser:
    from deeptutor.access.account import Unauthenticated

    stored, _ = account_state_by_id(user_id)
    if stored is None:
        raise Unauthenticated("Unknown or disabled account.")
    username, record = stored
    role = normalize_role(str(record.get("role") or "user"))
    return CurrentUser(
        id=user_id,
        username=username,
        role=role,  # type: ignore[arg-type]
        scope=scope_for_user(user_id, is_admin=role == "admin"),
    )


def account_state_by_id(
    user_id: str,
) -> tuple[tuple[str, dict[str, Any]] | None, str | None]:
    """Return the enabled stored account and a safe denial code when unavailable."""
    from .identity import get_user_by_id

    stored = get_user_by_id(user_id) if user_id else None
    if stored is None:
        return None, "account_unknown"
    if stored[1].get("disabled", False):
        return None, "account_disabled"
    return stored, None
