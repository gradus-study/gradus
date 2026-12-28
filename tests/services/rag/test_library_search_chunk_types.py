"""Stable chunk identity behavior."""

import hashlib

from deeptutor.services.rag.pipelines.library_search.chunk_types import ChunkIdentity


def test_chunk_identity_matches_source_digest_algorithm() -> None:
    candidate = {
        "document_key": "book.md",
        "locator_kind": "section",
        "page_index": None,
        "section": "Theorem",
        "source_digest": "a" * 64,
        "content": "A theorem statement.",
    }
    expected = hashlib.sha256(
        "book.md|section|None|Theorem|A theorem statement.".encode("utf-8", "replace")
    ).hexdigest()[:32]
    assert ChunkIdentity.of(candidate) == (expected, "a" * 64)
