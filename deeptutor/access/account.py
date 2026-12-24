"""Account identity and lifecycle events exposed to application callers."""

from __future__ import annotations

from collections import defaultdict
from contextlib import AbstractContextManager, contextmanager
from contextvars import Token
from dataclasses import dataclass
from enum import Enum
import logging
import threading
from typing import TYPE_CHECKING, Callable, Iterator

from ._delegation import _delegate

if TYPE_CHECKING:
    from deeptutor.multi_user.models import CurrentUser
    from deeptutor.services.auth import TokenPayload

logger = logging.getLogger(__name__)


class Unauthenticated(Exception):
    """Raised when a request has no authenticated principal."""


@dataclass(frozen=True, slots=True)
class Principal:
    """An account identity for authorization; roles are deliberately excluded."""

    user_id: str
    display_name: str


class AccountEvent(str, Enum):
    """A lifecycle change emitted after its account write succeeds.

    ``renamed`` is reserved until identity has a username-rename write path.
    """

    created = "created"
    disabled = "disabled"
    deleted = "deleted"
    renamed = "renamed"
    about_me_changed = "about_me_changed"


AccountEventHandler = Callable[[str, str], None]
"""A synchronous handler receiving ``(user_id, occurred_at_utc_iso8601)``."""

_handlers: dict[AccountEvent, list[AccountEventHandler]] = defaultdict(list)
_handlers_lock = threading.RLock()


def current_principal() -> Principal:
    """Return the stored principal, raising Unauthenticated when identity is absent."""
    from deeptutor.multi_user.context import get_current_user

    user = get_current_user()
    stored = principal_by_id(user.id)
    if stored is None:
        raise Unauthenticated("Unknown account.")
    return stored


def capture_user_context() -> Callable[[], AbstractContextManager[None]]:
    """Capture only the current user for later scoped background work."""
    from deeptutor.multi_user.context import get_current_user

    user = get_current_user()
    return lambda: account_context(user.id)


def resolve_user(user_id: str) -> CurrentUser:
    """Resolve account scope from the stored record; token roles are not consulted."""
    from deeptutor.multi_user.context import user_by_id

    return user_by_id(user_id)


@contextmanager
def account_context(user_id: str) -> Iterator[None]:
    """Bind an explicit account, revalidating it before each execution."""
    from deeptutor.multi_user.paths import user_context

    with user_context(resolve_user(user_id)):
        yield


def registered_users() -> list[CurrentUser]:
    """Enumerate enabled stored accounts for deployment-owned startup jobs."""
    from deeptutor.multi_user.identity import list_user_info

    return [resolve_user(record["id"]) for record in list_user_info() if not record["disabled"]]


def principal_by_id(user_id: str) -> Principal | None:
    """Resolve a stored account by id, using its valid display name or username."""
    from deeptutor.multi_user.display_name import DisplayNameField
    from deeptutor.multi_user.identity import get_user_by_id

    stored = get_user_by_id(user_id)
    if stored is None or stored[1].get("disabled", False):
        return None
    username, record = stored
    return Principal(
        user_id=user_id,
        display_name=DisplayNameField.read(record) or username,
    )


@_delegate("deeptutor.multi_user.context")
def get_current_user() -> CurrentUser:
    """Return the explicit stored account and scope, or raise Unauthenticated."""


@_delegate("deeptutor.multi_user.context")
def get_current_user_or_none() -> CurrentUser | None:
    """Return the explicit request identity, without the local-admin fallback."""


@_delegate("deeptutor.multi_user.context")
def set_current_user(user: CurrentUser) -> Token[CurrentUser | None]:
    """Bind an already captured identity; account reads retain stored validation."""


@_delegate("deeptutor.multi_user.context")
def reset_current_user(token: Token[CurrentUser | None]) -> None:
    """Restore the context in which the matching binding token was created."""


@_delegate("deeptutor.multi_user.context")
def user_from_token_payload(payload: TokenPayload | None) -> CurrentUser:
    """Resolve a decoded token's account id to its stored identity and scope.

    Args:
        payload: Decoded token with user_id, username and role attributes, or None.

    Returns:
        The same scoped identity used by request authentication.
    """


def subscribe(event: AccountEvent, handler: AccountEventHandler) -> None:
    """Subscribe a synchronous handler to future in-process account events.

    Events carry the changed account id and an ISO-8601 UTC occurrence time.
    A handler failure is logged and does not fail the account write.
    """
    with _handlers_lock:
        _handlers[event].append(handler)


def emit_account_event(event: AccountEvent, user_id: str, occurred_at: str) -> None:
    """Notify a stable snapshot of listeners without affecting the write path."""
    with _handlers_lock:
        handlers = tuple(_handlers.get(event, ()))
    for handler in handlers:
        try:
            handler(user_id, occurred_at)
        except Exception:
            logger.exception("Account event handler failed for %s", event.value)


def _emit(event: AccountEvent, user_id: str, occurred_at: str) -> None:
    """Compatibility entry point for existing account lifecycle publishers."""
    emit_account_event(event, user_id, occurred_at)


__all__ = [
    "AccountEvent",
    "AccountEventHandler",
    "Principal",
    "Unauthenticated",
    "current_principal",
    "capture_user_context",
    "account_context",
    "resolve_user",
    "registered_users",
    "get_current_user",
    "get_current_user_or_none",
    "set_current_user",
    "reset_current_user",
    "principal_by_id",
    "subscribe",
    "emit_account_event",
    "user_from_token_payload",
]
