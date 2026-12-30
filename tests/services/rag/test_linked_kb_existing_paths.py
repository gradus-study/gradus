# Modified by the Gradus project, 2026.
from pathlib import Path

from deeptutor.services.rag.linked_kb import reaches_other_account


def test_existing_path_inside_another_account_is_rejected_through_symlink_alias(
    tmp_path: Path, monkeypatch
) -> None:
    from deeptutor.multi_user import paths

    users = tmp_path / "users"
    users.mkdir()
    owner = users / "owner"
    actual = tmp_path / "actual-owner"
    actual.mkdir()
    owner.symlink_to(actual, target_is_directory=True)
    alias = tmp_path / "workspace-alias"
    alias.symlink_to(actual, target_is_directory=True)
    monkeypatch.setattr(paths, "USERS_ROOT", users)
    monkeypatch.setattr(paths, "SYSTEM_ROOT", tmp_path / "system")
    monkeypatch.setattr(paths, "ADMIN_WORKSPACE_ROOT", tmp_path / "admin")
    monkeypatch.setattr(
        "deeptutor.access.account.get_current_user_or_none", lambda: None
    )

    assert reaches_other_account(alias / "new-file", users / "different-owner" / "knowledge_bases")


def test_path_outside_a_missing_protected_root_is_not_treated_as_protected(
    tmp_path: Path, monkeypatch
) -> None:
    from deeptutor.multi_user import paths

    users = tmp_path / "users"
    users.mkdir()
    monkeypatch.setattr(paths, "USERS_ROOT", users)
    monkeypatch.setattr(paths, "SYSTEM_ROOT", tmp_path / "not-created-system")
    monkeypatch.setattr(paths, "ADMIN_WORKSPACE_ROOT", tmp_path / "not-created-admin")
    monkeypatch.setattr(
        "deeptutor.access.account.get_current_user_or_none", lambda: None
    )

    assert not reaches_other_account(tmp_path / "ordinary" / "file", tmp_path / "library")
