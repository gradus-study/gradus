from __future__ import annotations

import json
from uuid import uuid4

import pytest

from deeptutor.knowledge.document_registry import (
    document_registry,
    move_library_document,
    register_library_document,
    remove_library_document,
)
from deeptutor.services.rag.library_search_client import LibrarySearchClient


@pytest.mark.asyncio
async def test_registered_document_id_is_used_by_real_service_across_path_move(
    library_search_service, tmp_path
) -> None:
    metadata = tmp_path / "metadata.json"
    metadata.write_text(json.dumps({"library_search_label": str(uuid4())}), encoding="utf-8")
    label, document_id = register_library_document(metadata, "old.md")
    client = LibrarySearchClient(library_search_service.url, library_search_service.token)
    await client.add_document(
        {
            "schema_version": "lib.add_document.v1",
            "library_id": label,
            "document_key": document_id,
            "vector_enabled": False,
            "figures": [],
            "passages": [
                {
                    "chunk_id": "00000000-0000-4000-8000-000000000007",
                    "text": "A synthetic passage about registry behavior.",
                    "page_index": 0,
                    "source_digest": "synthetic-digest",
                    "file_name": "old.md",
                    "page": 1,
                    "page_label": "1",
                    "locator_kind": "page",
                    "block_ids": [],
                    "page_source": "parsed",
                    "alignment_score": None,
                    "alignment_method": None,
                    "reference_text": "",
                    "section": None,
                    "ordinal": 0,
                    "metadata": {},
                }
            ],
        }
    )
    move_library_document(metadata, document_id, "nested/new.md")
    response = await client.search(
        {
            "schema_version": "lib.search.v1",
            "library_ids": [label],
            "plan": {
                "question": "registry behavior",
                "keyword_queries": [
                    {
                        "query": "registry behavior",
                        "lane": "test",
                        "recall_count": 5,
                        "document_keys": [document_id],
                        "document_weights": {},
                    }
                ],
                "vector_mode": "disabled",
                "candidate_cap": 5,
            },
            "document_keys": [document_id],
            "exclude_chunk_ids": [],
            "exclude_document_keys": [],
            "exclude_content_hashes": [],
            "exclude_pages": {},
            "limit": 5,
        }
    )
    hit = next(row for row in response["results"] if row["document_key"] == document_id)
    assert document_registry(metadata)[hit["document_key"]]["path"] == "nested/new.md"
    await client.remove_document(
        {
            "schema_version": "lib.remove_document.v1",
            "library_id": label,
            "document_key": document_id,
        }
    )
    remove_library_document(metadata, document_id)
    assert document_id not in document_registry(metadata)
