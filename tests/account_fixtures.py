"""Stored synthetic accounts shared by tests that construct explicit contexts."""

from deeptutor.multi_user import identity
from deeptutor.multi_user.models import CurrentUser
from deeptutor.services.session.events import SessionScope


def set_scoped_user(user):
    from deeptutor.access.account import set_current_user
    from deeptutor.services.workspace.context import WorkspaceScope, _scope

    return (
        set_current_user(user),
        _scope.set(WorkspaceScope("", user.scope.root, user.scope.root / "user" / "workspace")),
    )


def reset_scoped_user(tokens):
    from deeptutor.access.account import reset_current_user
    from deeptutor.services.workspace.context import _scope

    user_token, workspace_token = tokens
    _scope.reset(workspace_token)
    reset_current_user(user_token)


def current_learning_scope() -> SessionScope:
    from deeptutor.access.account import get_current_user
    from deeptutor.services.workspace.context import current_workspace_id

    return SessionScope(get_current_user().id, current_workspace_id())


def stored_user(*args, **kwargs) -> CurrentUser:
    return persist_account(CurrentUser(*args, **kwargs))


def persist_account(user: CurrentUser) -> CurrentUser:
    users = identity.load_users()
    if identity.get_user_by_id(user.id) is None:
        users[user.username] = {
            "id": user.id,
            "hash": "unused-fixture-hash",
            "role": user.role,
            "created_at": identity.utc_now(),
            "disabled": False,
            "avatar": "",
        }
        identity._write_users(users)
    from deeptutor.access.account import resolve_user

    return resolve_user(user.id)


def auth_headers() -> dict[str, str]:
    """Sign an application token for the test's explicitly stored account."""
    from deeptutor.access.account import get_current_user
    from deeptutor.services.auth import create_token

    user = get_current_user()
    return {"Authorization": f"Bearer {create_token(user.username, user.role, user.id)}"}
