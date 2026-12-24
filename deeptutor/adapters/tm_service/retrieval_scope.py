"""Install a verified internal request identity for one retrieval call."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from contextvars import Token
from types import TracebackType

from deeptutor.access.account import (
    Unauthenticated,
    reset_current_user,
    resolve_user,
    set_current_user,
)
from deeptutor.multi_user.models import CurrentUser
from deeptutor.services.workspace.context import workspace_context


class ScopeError(Exception):
    """The verified identity cannot be installed as a request scope."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class InternalUserScope:
    """Synchronously install and restore a verified user/workspace scope."""

    def __init__(self, user_id: str, workspace: str) -> None:
        self._user_id = user_id
        self._workspace = workspace
        self._user_token: Token[CurrentUser | None] | None = None
        self._workspace_manager = None

    def __enter__(self) -> CurrentUser:
        user = self._resolve_user()
        self._user_token = set_current_user(user)
        try:
            self._workspace_manager = workspace_context(self._workspace)
            self._workspace_manager.__enter__()
        except Exception:
            reset_current_user(self._user_token)
            self._user_token = None
            raise ScopeError("workspace_forbidden") from None
        return user

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        try:
            if self._workspace_manager is not None:
                self._workspace_manager.__exit__(exc_type, exc_value, traceback)
        finally:
            if self._user_token is not None:
                reset_current_user(self._user_token)
            self._workspace_manager = None
            self._user_token = None

    def _resolve_user(self) -> CurrentUser:
        try:
            return resolve_user(self._user_id)
        except Unauthenticated:
            raise ScopeError("user_forbidden") from None


__all__ = ["InternalUserScope", "ScopeError"]
