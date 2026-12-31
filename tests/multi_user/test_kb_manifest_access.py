# Modified by the Gradus project, 2026.
"""``resolve_kb_manifest`` is the one seam that reads a KB's document list.

Both consumers (the chat system-prompt inventory and the ``kb_files`` tool) go
through it, so per-user visibility has to hold here: a user's own KBs resolve,
a shared (admin) book library resolves for every regular account, partner
identities and agent connectors keep the explicit-grant rule, and anything else
yields ``None`` rather than a listing.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from deeptutor.core.errors import AccessError
from deeptutor.knowledge.manager import KnowledgeBaseManager
from deeptutor.multi_user.knowledge_access import (
    current_kb_manager,
    resolve_for_rag,
    resolve_kb_manifest,
    resolve_kb_metadata,
)
from tests._support.libraries import create_library


def _make_kb(manager: KnowledgeBaseManager, name: str, *files: str) -> None:
    """Register a KB and stage documents into it, as an upload would."""
    create_library(manager, name)
    raw = Path(manager.base_dir) / name / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    for filename in files:
        (raw / filename).write_bytes(b"x" * 512)
    manager.config["knowledge_bases"][name]["visible_to_students"] = True
    manager._save_config()


def test_user_sees_their_own_kb(mu_isolated_root, as_user) -> None:
    from deeptutor.multi_user.knowledge_access import current_kb_manager

    with as_user("u_alice", role="user"):
        _make_kb(current_kb_manager(), "alice-kb", "a.pdf", "b.pdf")

        manifest = resolve_kb_manifest("alice-kb")

        assert manifest is not None
        assert manifest.total == 2
        assert [document.name for document in manifest.documents] == ["a.pdf", "b.pdf"]


def test_pattern_and_limit_reach_the_filesystem(mu_isolated_root, as_user) -> None:
    from deeptutor.multi_user.knowledge_access import current_kb_manager

    with as_user("u_alice", role="user"):
        _make_kb(current_kb_manager(), "alice-kb", "a.pdf", "b.pdf", "notes.md")

        manifest = resolve_kb_manifest("alice-kb", pattern="*.pdf", limit=1)

        assert manifest is not None
        assert (manifest.total, manifest.matched, manifest.omitted) == (3, 2, 1)


def test_unknown_kb_yields_no_manifest(mu_isolated_root, as_user) -> None:
    with as_user("u_alice", role="user"):
        assert resolve_kb_manifest("does-not-exist") is None


def test_shared_admin_kb_resolves_for_a_regular_account(mu_isolated_root, as_user) -> None:
    """A shared library is readable without a grant, like the KB list says."""
    from deeptutor.multi_user.knowledge_access import admin_kb_manager

    with as_user("u_admin", role="admin"):
        _make_kb(admin_kb_manager(), "admin-kb", "shared.pdf")

    with as_user("u_alice", role="user"):
        manifest = resolve_kb_manifest("admin:kb:admin-kb")

        assert manifest is not None
        assert [document.name for document in manifest.documents] == ["shared.pdf"]


def test_empty_reference_yields_no_manifest(mu_isolated_root, as_user) -> None:
    with as_user("u_alice", role="user"):
        assert resolve_kb_manifest("") is None
        assert resolve_kb_manifest(None) is None


def test_connected_libraries_keep_the_explicit_rule(mu_isolated_root, as_user) -> None:
    """The shared-by-default rule covers book libraries of regular accounts only."""
    from deeptutor.multi_user.knowledge_access import admin_kb_manager

    with as_user("u_admin", role="admin"):
        _make_kb(admin_kb_manager(), "admin-kb", "secret.pdf")
        admin_kb_manager().register_linked_kb(
            "vault-x", str(admin_kb_manager().base_dir), "library_search"
        )

    with as_user("u_alice", role="user"):
        assert resolve_kb_manifest("admin:kb:vault-x") is None


def test_rag_rejects_retired_record_and_redacts_pointer_metadata(mu_isolated_root, as_user) -> None:
    with as_user("u_alice", role="user"):
        manager = current_kb_manager()
        manager.config["knowledge_bases"]["retired"] = {
            "type": "retired",
            "external_path": "/synthetic/secret",
            "db_path": "/synthetic/db",
            "server_url": "https://synthetic.invalid",
            "description": "Synthetic pointer",
        }
        manager._save_config()

        with pytest.raises(AccessError, match="Knowledge base 'retired' is unavailable"):
            resolve_for_rag("retired")

        metadata = resolve_kb_metadata("retired")
        assert metadata is not None
        assert metadata["type"] == "retired"
        assert metadata["description"] == "Synthetic pointer"
        assert metadata["name"] == "retired"
        assert metadata["rag_provider"] == "library_search"
        assert metadata["needs_reindex"] is False
        assert all(
            key not in metadata for key in ("external_path", "db_path", "server_url")
        )
