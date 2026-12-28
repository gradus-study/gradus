"""The backend treats the library service as a strict HTTP boundary."""

import json
from pathlib import Path
from uuid import UUID

import httpx
import pytest

from deeptutor.services.rag.library_search_client import (
    LibrarySearchClient,
    LibrarySearchServiceError,
    project_passage,
    rerank_rows,
    service_chunk_id,
    service_document_key,
    service_library_id,
)

ROOT = Path(__file__).parents[3]


def test_project_passage_preserves_visual_asset_ids() -> None:
    value = example("search", "response.ready")["results"][0]
    value["visual_asset_ids"] = ["asset-first", "asset-second"]
    row = project_passage(value, library_ref="shared-book")
    assert row["visual_asset_ids"] == ["asset-first", "asset-second"]


def test_service_ids_are_stable_uuids_for_backend_document_keys() -> None:
    label = service_library_id("资料库 one")
    document = service_document_key(label, "folder/notes.md")
    chunk = service_chunk_id(document, "synthetic-digest", 2)
    assert label.startswith("kb-")
    assert UUID(document)
    assert UUID(chunk)
    assert service_document_key(label, "folder/notes.md") == document
    assert service_chunk_id(document, "synthetic-digest", 2) == chunk


def test_library_search_source_uses_first_visual_in_layout_order() -> None:
    from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline

    pipeline = object.__new__(LibrarySearchPipeline)
    source = pipeline._source(
        {
            "content": "Synthetic passage.",
            "chunk_id": "synthetic-passage",
            "file_name": "synthetic-book.pdf",
            "document_key": "synthetic-book.pdf",
            "block_ids": ["block-a"],
            "visual_asset_ids": ["asset-first", "asset-second"],
        }
    )
    assert source["visual_asset_id"] == "asset-first"


def example(name: str, stem: str) -> dict:
    return json.loads(
        (ROOT / "contracts" / "examples" / f"lib.{name}.v1" / f"{stem}.json").read_text()
    )


@pytest.mark.asyncio
async def test_search_rejects_service_503() -> None:
    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            503, json={"error": {"code": "storage_unavailable", "message": "write failed"}}
        )

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(respond)
    )
    with pytest.raises(LibrarySearchServiceError, match="search_http_503_storage_unavailable"):
        await client.search(example("search", "request.basic"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("operation", "request_name", "response_name"),
    [
        ("add_document", "request.basic", "response.queued"),
        ("remove_document", "request.library", "response.removed"),
    ],
)
async def test_document_writes_validate_requests_and_responses(
    operation: str, request_name: str, response_name: str
) -> None:
    expected = example(operation, response_name)

    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=expected)

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(respond)
    )
    result = await getattr(client, operation)(example(operation, request_name))
    assert result == expected


@pytest.mark.asyncio
async def test_add_document_503_is_a_write_failure() -> None:
    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            503, json={"error": {"code": "storage_unavailable", "message": "write failed"}}
        )

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(respond)
    )
    with pytest.raises(
        LibrarySearchServiceError, match="add_document_http_503_storage_unavailable"
    ):
        await client.add_document(example("add_document", "request.basic"))


@pytest.mark.asyncio
async def test_search_rejects_missing_match_score() -> None:
    response = example("search", "response.ready")
    del response["results"][0]["match_score"]

    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=response)

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(respond)
    )
    with pytest.raises(LibrarySearchServiceError, match="search_response_invalid"):
        await client.search(example("search", "request.basic"))


@pytest.mark.asyncio
async def test_attachment_rerank_uses_service_match_score(monkeypatch) -> None:
    request = example("rerank", "request.basic")
    result = dict(request["passages"][0], match_score=0.82)
    response = {"schema_version": "lib.rerank.v1", "results": [result], "degradation": None}

    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=response)

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(respond)
    )
    monkeypatch.setattr(
        "deeptutor.services.rag.library_search_client.from_env", lambda **_kwargs: client
    )
    row = {
        **result["passage"],
        "document_key": result["document_key"],
        "content": result["passage"]["text"],
        "text": result["passage"]["text"],
        "library_ref": result["library_id"],
    }
    ranked, failures = await rerank_rows([row], request["query"], timeout=1)
    assert failures == []
    assert ranked[0]["score"] == 0.82
