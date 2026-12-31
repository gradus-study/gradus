"""Academic catalog reads accept the reference shapes the Casdoor facade resolves."""
# MIT-licensed project file (not derived from DeepTutor sources).

import asyncio

import pytest

from deeptutor.access import entry
from deeptutor.access.account import Principal
from tests.access.test_casdoor import client as client
from tests.access.test_casdoor import server as server
from tests.access.test_casdoor_owners import native_backend
from tests.access.test_casdoor_owners import owner_files as owner_files


@pytest.fixture
def casdoor_account(owner_files, client, monkeypatch):
    """Route the access facade through the offline Casdoor backend as account ``d``."""
    from deeptutor.access import account, casdoor_adapters

    principal = Principal("d", "")
    monkeypatch.setattr(entry, "_CASDOOR_BACKEND", native_backend(client))
    monkeypatch.setattr(casdoor_adapters, "current_principal", lambda: principal)
    monkeypatch.setattr(casdoor_adapters, "principal_by_id", lambda _: principal)
    lesson = owner_files / "users" / "d" / "knowledge_bases" / "own" / "raw" / "lesson.md"
    lesson.parent.mkdir(parents=True)
    lesson.write_text("# Hypothesis testing\nType I and Type II error.", encoding="utf-8")
    from tests._support.document_registry import register_documents

    document_id = register_documents(lesson.parents[1] / "metadata.json", ["lesson.md"])[
        "lesson.md"
    ]
    with account.account_context("d"):
        yield document_id


def test_own_file_grounds_although_its_resolved_id_is_account_qualified(casdoor_account):
    from deeptutor.access import knowledge
    from deeptutor.learning.models import TopicSource, TopicSourceKind
    from deeptutor.learning.topic_generation import _ground_file_source

    # The visible list and the resolved resource name the same library differently.
    assert "user:kb:own" in {row["id"] for row in knowledge.list_visible_knowledge_bases()}
    assert knowledge.resolve_kb("user:kb:own").id == "account:d:kb:own"

    grounded = asyncio.run(
        _ground_file_source(
            TopicSource(
                id="file-source",
                kind=TopicSourceKind.FILE,
                source_id=casdoor_account,
                label="lesson.md",
                metadata={"kb_name": "user:kb:own", "path": "lesson.md"},
            )
        )
    )

    assert grounded.available
    assert grounded.source_id == casdoor_account
    assert grounded.metadata["documents"] == [casdoor_account]
    assert "Type I and Type II error" in grounded.excerpt
