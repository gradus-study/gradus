"""Shared admin libraries: readable by regular accounts, writable by nobody else."""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("explicit_admin")

from deeptutor.core.errors import AccessError
from deeptutor.multi_user.knowledge_access import (
    admin_kb_base_dir,
    assert_writable,
    current_kb_base_dir,
    list_visible_knowledge_bases,
    resolve_kb,
)
from tests._support.library_seed import seed_library
from tests.casdoor_fake import save_grant


def make_kb(root: Path, name: str, service) -> Path:
    from deeptutor.knowledge import KnowledgeBaseManager
    from tests._support.libraries import create_library

    kb = root / name
    manager = KnowledgeBaseManager(base_dir=root)
    create_library(manager, name)
    (kb / "raw").mkdir(parents=True, exist_ok=True)
    seed_library(kb, service.fresh_label(), {"book.pdf": "Synthetic shared-library text."})
    manager.config["knowledge_bases"][name]["visible_to_students"] = True
    manager._save_config()
    return kb


def add_admin_libraries(service, *names: str) -> None:
    for name in names:
        make_kb(admin_kb_base_dir(), name, service)


def visible_ids() -> set[str]:
    return {str(row["id"]) for row in list_visible_knowledge_bases()}


def seed_accounts(seed_user) -> dict[str, dict]:
    """An admin first (the first account is promoted) and then ordinary accounts."""
    accounts = {"admin": seed_user("admin", role="admin")}
    for username in ("alice", "bob"):
        accounts[username] = seed_user(username)
    return accounts


def test_regular_account_reads_every_shared_library_without_a_grant(
    as_user, seed_user, library_search
) -> None:
    accounts = seed_accounts(seed_user)
    add_admin_libraries(library_search, "shared-a", "shared-b")
    with as_user(accounts["alice"]["id"], username="alice"):
        rows = {row["id"]: row for row in list_visible_knowledge_bases()}
        assert {"admin:kb:shared-a", "admin:kb:shared-b"} <= set(rows)
        for kb_id in ("admin:kb:shared-a", "admin:kb:shared-b"):
            assert rows[kb_id]["source"] == "admin"
            assert rows[kb_id]["read_only"] is True
            assert rows[kb_id]["available"] is True
            assert resolve_kb(kb_id).read_only is True
        # The bare-name fallback resolves into the shared library as well.
        assert resolve_kb("shared-b").id == "admin:kb:shared-b"
        # …and writing stays admin-only.
        with pytest.raises(AccessError):
            assert_writable("admin:kb:shared-a")
        with pytest.raises(AccessError):
            assert_writable("shared-b")


def test_grants_stay_additive_and_still_cover_internal_libraries(
    as_user, seed_user, library_search
) -> None:
    accounts = seed_accounts(seed_user)
    add_admin_libraries(library_search, "shared-a")
    from deeptutor.multi_user.knowledge_access import admin_kb_manager

    admin_kb_manager().register_subagent_connection("agent-x", "codex")
    make_kb(admin_kb_base_dir(), "shared-granted", library_search)
    alice = accounts["alice"]["id"]
    save_grant(
        alice,
        {
            "knowledge_bases": [
                {"resource_id": "admin:kb:shared-granted"},
                {"resource_id": "admin:kb:agent-x"},
            ]
        },
    )
    with as_user(alice, username="alice"):
        ids = visible_ids()
        # The granted (even missing) library and the internal one keep showing…
        assert {"admin:kb:shared-granted", "admin:kb:agent-x"} <= ids
        # …next to the shared-by-default library.
        assert "admin:kb:shared-a" in ids
        # Removing the explicit assignment must hide the internal connection.
        save_grant(alice, {"knowledge_bases": [{"resource_id": "admin:kb:shared-granted"}]})
        assert "admin:kb:agent-x" not in visible_ids()


def test_subagent_and_connected_admin_libraries_are_not_shared(
    as_user, seed_user, tmp_path
) -> None:
    accounts = seed_accounts(seed_user)
    from deeptutor.multi_user.knowledge_access import admin_kb_manager

    manager = admin_kb_manager()
    manager.register_subagent_connection("agent-private", "codex")
    manager.register_obsidian_vault("vault", str(tmp_path))
    manager.register_lightrag_server_kb("remote", "http://127.0.0.1:9")
    with as_user(accounts["alice"]["id"], username="alice"):
        ids = visible_ids()
        for name in ("admin:kb:agent-private", "admin:kb:vault", "admin:kb:remote"):
            assert name not in ids
        with pytest.raises(AccessError):
            resolve_kb("admin:kb:agent-private")
        with pytest.raises(AccessError):
            resolve_kb("admin:kb:vault")


def test_ordinary_account_sees_shared_libraries_without_an_explicit_grant(
    as_user, seed_user, library_search
) -> None:
    from deeptutor.multi_user.identity import save_user
    from deeptutor.services.auth import hash_password

    seed_accounts(seed_user)
    add_admin_libraries(library_search, "shared-a")
    user = save_user("member", hash_password("password1234"))
    with as_user(user["id"], username="member"):
        assert "admin:kb:shared-a" in visible_ids()


def test_private_libraries_of_other_accounts_stay_private(
    as_user, seed_user, library_search
) -> None:
    accounts = seed_accounts(seed_user)
    with as_user(accounts["bob"]["id"], username="bob"):
        make_kb(current_kb_base_dir(), "bob-private", library_search)
        assert "user:kb:bob-private" in visible_ids()
        bob_root = current_kb_base_dir()
    with as_user(accounts["alice"]["id"], username="alice"):
        assert "user:kb:bob-private" not in visible_ids()
        assert "admin:kb:bob-private" not in visible_ids()
        with pytest.raises(AccessError):
            resolve_kb("user:kb:bob-private")
    with as_user(accounts["admin"]["id"], username="admin", role="admin"):
        assert "user:kb:bob-private" not in visible_ids()
        assert bob_root.exists()


def test_newly_created_shared_library_is_visible_on_the_next_request(
    as_user, seed_user, library_search
) -> None:
    """The memoised shared set must invalidate when the admin catalog changes."""

    accounts = seed_accounts(seed_user)
    add_admin_libraries(library_search, "shared-first")
    with as_user(accounts["alice"]["id"], username="alice"):
        assert "admin:kb:shared-first" in visible_ids()
        assert resolve_kb("admin:kb:shared-first").read_only is True
        # Warm the memo, then create another library as the admin would.
        add_admin_libraries(library_search, "shared-second")
        assert "admin:kb:shared-second" in visible_ids()
        assert resolve_kb("shared-second").id == "admin:kb:shared-second"
