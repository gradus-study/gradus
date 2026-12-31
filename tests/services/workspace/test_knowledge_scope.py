"""Knowledge catalog behavior after explicit content scopes were retired."""

from types import SimpleNamespace

import pytest


def test_knowledge_metadata_candidates_rejects_a_catalog_outside_the_account(tmp_path):
    from deeptutor.services.session.workspace_runtime import knowledge

    account = SimpleNamespace(
        workspace_root=tmp_path / "account",
        get_knowledge_bases_root=lambda: tmp_path / "outside",
    )
    with pytest.raises(ValueError, match="escapes its account"):
        knowledge.knowledge_metadata_candidates(account, "student")


def test_knowledge_catalog_names_returns_no_names_when_the_default_catalog_is_unreadable(
    monkeypatch,
):
    from deeptutor.access import knowledge as access_knowledge
    from deeptutor.services.session.workspace_runtime import knowledge

    monkeypatch.setattr(
        access_knowledge,
        "list_knowledge_bases_in_scope",
        lambda: (_ for _ in ()).throw(OSError("unreadable")),
    )
    assert knowledge.knowledge_catalog_names() == []
