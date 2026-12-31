"""Identity and workspace installation tests for internal retrieval calls."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import pytest

from deeptutor.access.account import (
    get_current_user_or_none,
    reset_current_user,
    set_current_user,
)
from deeptutor.adapters.tm_service import retrieval_scope as scope_module
from deeptutor.adapters.tm_service.retrieval_scope import InternalUserScope, ScopeError
from deeptutor.multi_user import identity, paths
from deeptutor.multi_user.models import CurrentUser, UserScope
from deeptutor.multi_user.paths import (
    WorkspaceScope,
    current_workspace_id,
    workspace_context,
)

pytestmark = pytest.mark.no_account


def _user(user_id: str, root: Path) -> CurrentUser:
    return CurrentUser(
        id=user_id,
        username=user_id,
        role="user",
        scope=UserScope(kind="user", user_id=user_id, root=root),
    )


def _install_fake_workspace(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    @contextmanager
    def fake_workspace(workspace: str) -> Iterator[WorkspaceScope]:
        with workspace_context(WorkspaceScope(workspace, tmp_path, tmp_path / "content")):
            yield

    monkeypatch.setattr(scope_module, "workspace_context", fake_workspace)


def _install_fake_dependencies(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    records: dict[str, dict[str, object]],
) -> None:
    monkeypatch.setattr(
        identity,
        "get_user_by_id",
        lambda user_id: (user_id, records[user_id]) if user_id in records else None,
    )
    monkeypatch.setattr(
        paths,
        "scope_for_user",
        lambda user_id, *, is_admin: UserScope(
            kind="admin" if is_admin else "user",
            user_id=user_id,
            root=tmp_path / user_id,
        ),
    )
    monkeypatch.setattr("deeptutor.multi_user.context.scope_for_user", paths.scope_for_user)
    _install_fake_workspace(monkeypatch, tmp_path)


@pytest.fixture
def env_admin_store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> str:
    """The real identity store under ``tmp_path`` with an auth.json bootstrap admin.

    Unlike :func:`_install_fake_dependencies`, this keeps
    ``identity.get_user_by_id`` real, so the test covers the resolution path
    that rejected the bootstrap admin's ``env-admin`` token.
    """
    from deeptutor.services import auth as auth_service

    admin_root = (tmp_path / "data").resolve()
    system_root = admin_root / "system"
    monkeypatch.setattr(paths, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(paths, "ADMIN_WORKSPACE_ROOT", admin_root)
    monkeypatch.setattr(paths, "USERS_ROOT", admin_root / "users")
    monkeypatch.setattr(paths, "SYSTEM_ROOT", system_root)
    monkeypatch.setattr(paths, "_path_services", {})

    monkeypatch.setattr(identity, "SYSTEM_ROOT", system_root)
    monkeypatch.setattr(identity, "AUTH_DIR", system_root / "auth")
    monkeypatch.setattr(identity, "USERS_FILE", system_root / "auth" / "users.json")
    monkeypatch.setattr(identity, "SECRET_FILE", system_root / "auth" / "auth_secret")
    identity._write_users(
        {
            "operator": {
                "id": "env-admin",
                "role": "admin",
                "hash": "synthetic",
                "disabled": False,
            }
        }
    )

    _install_fake_workspace(monkeypatch, tmp_path)
    return "operator"


@pytest.mark.parametrize(
    ("user_id", "record", "code"),
    [
        ("missing", None, "user_forbidden"),
        (
            "disabled",
            {"id": "disabled", "role": "student", "disabled": True},
            "user_forbidden",
        ),
    ],
)
def test_unknown_or_disabled_user_is_forbidden(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    user_id: str,
    record: dict[str, object] | None,
    code: str,
) -> None:
    records = {} if record is None else {user_id: record}
    _install_fake_dependencies(monkeypatch, tmp_path, records)
    with pytest.raises(ScopeError) as exc_info:
        with InternalUserScope(user_id, ""):
            pass
    assert exc_info.value.code == code


def test_scope_restores_user_and_workspace_after_an_exception(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _install_fake_dependencies(
        monkeypatch,
        tmp_path,
        {
            "u1": {"id": "u1", "role": "user", "disabled": False},
            "ambient": {"id": "ambient", "role": "user", "disabled": False},
        },
    )
    ambient_user = _user("ambient", tmp_path / "ambient")
    user_token = set_current_user(ambient_user)
    try:
        with workspace_context(WorkspaceScope("", tmp_path, tmp_path / "ambient-content")):
            with pytest.raises(RuntimeError, match="boom"):
                with InternalUserScope("u1", "") as installed:
                    assert installed.id == "u1"
                    assert get_current_user_or_none() == installed
                    assert current_workspace_id() == ""
                    raise RuntimeError("boom")

            assert get_current_user_or_none() == ambient_user
            assert current_workspace_id() == ""
    finally:
        reset_current_user(user_token)


def test_workspace_failure_restores_the_previous_user(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _install_fake_dependencies(
        monkeypatch,
        tmp_path,
        {"u1": {"id": "u1", "role": "student", "disabled": False}},
    )

    @contextmanager
    def failing_workspace(workspace: str) -> Iterator[None]:
        del workspace
        raise RuntimeError("workspace unavailable")
        yield

    monkeypatch.setattr(scope_module, "workspace_context", failing_workspace)
    with pytest.raises(ScopeError) as exc_info:
        with InternalUserScope("u1", "missing"):
            pass
    assert exc_info.value.code == "workspace_forbidden"
    assert get_current_user_or_none() is None


def test_scope_is_visible_inside_asyncio_to_thread(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _install_fake_dependencies(
        monkeypatch,
        tmp_path,
        {"u1": {"id": "u1", "role": "student", "disabled": False}},
    )

    async def run() -> tuple[str, str]:
        with InternalUserScope("u1", ""):
            installed = get_current_user_or_none()
            assert installed is not None
            return await asyncio.to_thread(lambda: (installed.id, current_workspace_id()))

    assert asyncio.run(run()) == ("u1", "")
    assert get_current_user_or_none() is None


def test_env_bootstrap_admin_retrieval_is_allowed(env_admin_store: str) -> None:
    """The login identity ``env-admin`` must resolve in the tm bridge."""
    with InternalUserScope("env-admin", "") as installed:
        assert installed.id == "env-admin"
        assert installed.username == env_admin_store
        assert installed.role == "admin"
        assert installed.scope.kind == "admin"
        assert get_current_user_or_none() == installed

    assert get_current_user_or_none() is None


def test_unknown_user_id_is_still_forbidden_with_an_env_admin(
    env_admin_store: str,
) -> None:
    del env_admin_store
    with pytest.raises(ScopeError) as exc_info:
        with InternalUserScope("u_unknown", ""):
            pass
    assert exc_info.value.code == "user_forbidden"


def test_ordinary_user_retrieval_is_unchanged(env_admin_store: str) -> None:
    del env_admin_store
    record = identity.save_user("student1", "$2b$12$fixturehash", role="user")
    user_id = record["id"]

    with InternalUserScope(user_id, "") as installed:
        assert installed.id == user_id
        assert installed.username == "student1"
        assert installed.role == "user"
        assert installed.scope.kind == "user"
