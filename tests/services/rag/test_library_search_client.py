"""The backend treats the library service as a strict HTTP boundary."""

import json
from pathlib import Path

import httpx
import pytest

from deeptutor.services.rag.library_search_client import (
    LibrarySearchClient,
    LibrarySearchServiceError,
    project_passage,
    rerank_rows,
)

ROOT = Path(__file__).parents[3]


def test_project_passage_preserves_visual_asset_ids() -> None:
    value = example("search", "response.ready")["results"][0]
    value["visual_asset_ids"] = ["asset-first", "asset-second"]
    row = project_passage(value, library_ref="shared-book")
    assert row["visual_asset_ids"] == ["asset-first", "asset-second"]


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
        return httpx.Response(503, json={"schema_version": "lib.error.v1"})

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(respond)
    )
    with pytest.raises(LibrarySearchServiceError, match="search_http_503"):
        await client.search(example("search", "request.basic"))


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
async def test_read_validates_both_contract_sides_and_surfaces_service_error() -> None:
    request = example("read", "request.passages")
    response = example("read", "response.passages")

    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=response)

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(respond)
    )
    assert (await client.read(request))["passages"][0]["passage"]["reference_text"]

    malformed = dict(response)
    malformed["passages"] = [{**response["passages"][0], "row_id": None}]

    def malformed_response(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=malformed)

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(malformed_response)
    )
    with pytest.raises(LibrarySearchServiceError, match="read_response_invalid"):
        await client.read(request)

    def service_error(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404,
            json={
                "error": {
                    "code": "document_not_found",
                    "message": "The synthetic document is absent.",
                }
            },
        )

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(service_error)
    )
    with pytest.raises(
        LibrarySearchServiceError,
        match="read_http_404_document_not_found: The synthetic document is absent.",
    ):
        await client.read(request)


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
