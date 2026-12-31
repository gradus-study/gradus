"""Catalog inventory adaptation preserves exact KB identity and the prompt budget."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from deeptutor.evidence import catalog
from deeptutor.learning import topic_generation


@pytest.mark.asyncio
async def test_inventory_uses_catalog_keys_and_counts_omitted_books(monkeypatch):
    monkeypatch.setattr(
        "deeptutor.access.knowledge.resolve_kb",
        lambda _kb: SimpleNamespace(id="user:kb:notes"),
    )
    books = [
        catalog.BookEntry("user:kb:notes", f"nested/{i}.pdf", f"Title {i}", document_id=f"doc-{i}")
        for i in range(63)
    ]
    books.append(catalog.BookEntry("admin:kb:notes", "foreign.pdf", "Same library name"))
    monkeypatch.setattr(catalog, "list_books", lambda: books)
    # Exercise the projection independently of executor scheduling and filesystem I/O.
    monkeypatch.setattr(
        topic_generation.asyncio,
        "to_thread",
        AsyncMock(side_effect=lambda function, *args: function(*args)),
    )

    documents, omitted = await topic_generation._knowledge_base_inventory("notes")

    assert documents == [f"doc-{i}" for i in range(60)]
    assert omitted == 3


@pytest.mark.asyncio
async def test_kb_grounding_uses_catalog_retrieval(monkeypatch):
    from deeptutor.learning.models import TopicSource

    monkeypatch.setattr(
        topic_generation, "_knowledge_base_inventory", AsyncMock(return_value=([], 0))
    )
    search = AsyncMock(return_value={"provider": "synthetic", "content": "Catalog retrieval"})
    monkeypatch.setattr(catalog, "rag_search", search)
    source = TopicSource(
        id="kb-source", kind="knowledge_base", source_id="user:kb:notes", label="Notes"
    )

    grounded = await topic_generation._ground_knowledge_base_source(source, query="Goal")

    search.assert_awaited_once_with("Goal", "user:kb:notes", top_k=4)
    assert grounded.available
    assert grounded.excerpt == "Catalog retrieval"
