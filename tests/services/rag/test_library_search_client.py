"""The backend treats the library service as a strict HTTP boundary."""

import json
from pathlib import Path

import httpx
import pytest

from deeptutor.knowledge.document_registry import (
    document_registry,
    ensure_library_label,
    move_library_document,
    register_library_document,
)
from deeptutor.services.rag.library_search_client import (
    LibrarySearchClient,
    LibrarySearchContractMismatchError,
    LibrarySearchCursorError,
    LibrarySearchServiceError,
    from_env,
    project_passage,
)

ROOT = Path(__file__).parents[3]


def test_project_passage_preserves_visual_asset_ids() -> None:
    value = example("search", "response.ready")["results"][0]
    value["visual_asset_ids"] = ["asset-first", "asset-second"]
    row = project_passage(value, library_ref="shared-book")
    assert row["visual_asset_ids"] == ["asset-first", "asset-second"]


def test_registry_keeps_document_id_when_its_path_moves(tmp_path: Path) -> None:
    metadata = tmp_path / "metadata.json"
    metadata.write_text(json.dumps({"library_search_label": "registry-library"}), encoding="utf-8")
    label, document_id = register_library_document(metadata, "old.md")
    move_library_document(metadata, document_id, "nested/new.md")
    assert ensure_library_label(metadata) == label
    assert document_registry(metadata)[document_id]["path"] == "nested/new.md"


def test_searching_library_without_stored_label_fails_with_migration_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    metadata = tmp_path / "metadata.json"
    metadata.write_text("{}", encoding="utf-8")

    class Client:
        async def read(self, _payload: dict) -> dict:
            raise AssertionError("the label must be validated before a request is sent")

    monkeypatch.setattr("deeptutor.services.rag.library_search_readers.from_env", lambda: Client())
    from deeptutor.services.rag.library_search_readers import read_documents

    with pytest.raises(ValueError, match="run the library migration"):
        read_documents(tmp_path / "index.sqlite")


def test_same_display_name_libraries_get_independent_labels(tmp_path: Path) -> None:
    first, second = tmp_path / "first" / "metadata.json", tmp_path / "second" / "metadata.json"
    first.parent.mkdir()
    second.parent.mkdir()
    first.write_text(json.dumps({"library_search_label": "first-library"}), encoding="utf-8")
    second.write_text(json.dumps({"library_search_label": "second-library"}), encoding="utf-8")
    first_label, _ = register_library_document(first, "book.pdf")
    second_label, _ = register_library_document(second, "book.pdf")
    assert first_label != second_label


def test_same_filename_in_different_libraries_gets_distinct_document_ids(
    tmp_path: Path,
) -> None:
    first, second = tmp_path / "first" / "metadata.json", tmp_path / "second" / "metadata.json"
    first.parent.mkdir()
    second.parent.mkdir()
    first.write_text(json.dumps({"library_search_label": "first-library"}), encoding="utf-8")
    second.write_text(json.dumps({"library_search_label": "second-library"}), encoding="utf-8")
    _, first_id = register_library_document(first, "book.pdf")
    _, second_id = register_library_document(second, "book.pdf")
    assert first_id != second_id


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
    version = "v2" if name in {"search", "status"} else "v1"
    return json.loads(
        (ROOT / "contracts" / "examples" / f"lib.{name}.{version}" / f"{stem}.json").read_text()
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
        ("search", "request.basic", "response.ready"),
        ("rerank", "request.basic", "response.failed"),
        ("add_document", "request.basic", "response.queued"),
        ("remove_document", "request.library", "response.removed"),
        ("move_document", "request.basic", "response.moved"),
        ("delete_library", "request.library", "response.deleted"),
        ("read", "request.passages", "response.passages"),
        ("status", "request.all", "response.disabled"),
        ("rebuild", None, "response.queued"),
    ],
)
async def test_each_operation_rejects_a_service_response_with_an_old_contract_version(
    operation: str, request_name: str | None, response_name: str
) -> None:
    response = example(operation, response_name)
    response["schema_version"] = f"lib.{operation}.v0"

    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=response)

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(respond)
    )
    with pytest.raises(
        LibrarySearchContractMismatchError,
        match=rf"{operation} expected lib\.{operation}\.v[12]",
    ):
        if operation == "rebuild":
            await client.rebuild("synthetic-library")
        else:
            assert request_name is not None
            await getattr(client, operation)(example(operation, request_name))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("operation", "request_name", "response_name"),
    [
        ("add_document", "request.basic", "response.queued"),
        ("remove_document", "request.library", "response.removed"),
        ("delete_library", "request.library", "response.deleted"),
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
@pytest.mark.parametrize("response", [[], None])
@pytest.mark.parametrize(
    ("operation", "request_name"),
    [("search", "request.basic"), ("read", "request.passages")],
)
async def test_non_object_responses_keep_response_invalid_classification(
    operation: str, request_name: str, response: object
) -> None:
    def respond(_request: httpx.Request) -> httpx.Response:
        if response is None:
            return httpx.Response(
                200, content=b"null", headers={"Content-Type": "application/json"}
            )
        return httpx.Response(200, json=response)

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(respond)
    )
    with pytest.raises(LibrarySearchServiceError) as exc_info:
        await getattr(client, operation)(example(operation, request_name))
    assert type(exc_info.value) is LibrarySearchServiceError
    assert str(exc_info.value) == f"{operation}_response_invalid"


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
async def test_client_timeout_raises_timeout_error() -> None:
    from deeptutor.services.rag.library_search_client import LibrarySearchTimeoutError

    def respond(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(respond)
    )
    with pytest.raises(LibrarySearchTimeoutError, match="search_timeout"):
        await client.search(example("search", "request.basic"))


def test_project_passage_merges_metadata_without_source_document_key() -> None:
    value = example("search", "response.ready")["results"][0]
    value["passage"]["metadata"] = {
        "custom_flag": True,
        "source_document_key": "internal-ignored",
    }
    row = project_passage(value, library_ref="shared-book")
    assert row["custom_flag"] is True
    assert "source_document_key" not in row


@pytest.mark.asyncio
async def test_read_documents_passages_batch_empty_paginated_and_http_error(monkeypatch) -> None:
    from deeptutor.services.rag.library_search_client import read_documents_passages_batch

    assert await read_documents_passages_batch("lib", []) == []

    base_passage = example("read", "response.passages")["passages"][0]
    response_template = example("read", "response.passages")
    calls = 0

    def respond(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json={
                    **response_template,
                    "source_digest": "digest-1",
                    "passages": [base_passage],
                    "truncated": True,
                    "next_start_ordinal": 1,
                },
            )
        if calls == 2:
            return httpx.Response(
                200,
                json={
                    **response_template,
                    "source_digest": "digest-1",
                    "passages": [],
                    "truncated": False,
                    "next_start_ordinal": None,
                },
            )
        return httpx.Response(500)

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(respond)
    )
    monkeypatch.setattr(
        "deeptutor.services.rag.library_search_client.from_env", lambda **_kwargs: client
    )
    rows = await read_documents_passages_batch("lib", ["doc-1"])
    assert len(rows) == 1
    assert calls == 2

    with pytest.raises(LibrarySearchServiceError, match="read_http_500"):
        await read_documents_passages_batch("lib", ["doc-2"])


@pytest.mark.asyncio
async def test_read_documents_passages_batch_stops_when_a_truncated_page_has_no_cursor(
    monkeypatch,
) -> None:
    """A page that says more rows follow but gives no cursor fails instead of looping."""
    from deeptutor.services.rag.library_search_client import read_documents_passages_batch

    response_template = example("read", "response.passages")
    calls = 0

    def respond(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                **response_template,
                "source_digest": "digest-1",
                "passages": [response_template["passages"][0]],
                "truncated": True,
                "next_start_ordinal": None,
            },
        )

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(respond)
    )
    monkeypatch.setattr(
        "deeptutor.services.rag.library_search_client.from_env", lambda **_kwargs: client
    )

    with pytest.raises(LibrarySearchServiceError, match="read_cursor_missing"):
        await read_documents_passages_batch("lib", ["doc-1"])
    assert calls == 1


@pytest.mark.parametrize(
    ("previous", "next_cursor", "direction"),
    [(4, 4, "forward"), (4, 3, "forward"), (4, 4, "backward"), (4, 5, "backward")],
)
def test_advance_read_cursor_rejects_non_advancing_cursor(
    previous: int, next_cursor: int, direction: str
) -> None:
    from deeptutor.services.rag.library_search_client import advance_read_cursor

    with pytest.raises(LibrarySearchCursorError, match="read_cursor_not_advancing"):
        advance_read_cursor(previous, next_cursor, direction=direction)


@pytest.mark.asyncio
@pytest.mark.parametrize("schema_version", ["lib.read.v0", None])
async def test_read_documents_passages_batch_rejects_mismatched_response_version(
    monkeypatch: pytest.MonkeyPatch, schema_version: str | None
) -> None:
    from deeptutor.services.rag.library_search_client import (
        LibrarySearchContractMismatchError,
        read_documents_passages_batch,
    )

    response = example("read", "response.passages")
    if schema_version is None:
        response.pop("schema_version")
    else:
        response["schema_version"] = schema_version

    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=response)

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(respond)
    )
    monkeypatch.setattr(
        "deeptutor.services.rag.library_search_client.from_env", lambda **_kwargs: client
    )

    with pytest.raises(
        LibrarySearchContractMismatchError,
        match=r"contract_version_mismatch: read expected lib\.read\.v1",
    ):
        await read_documents_passages_batch("lib", ["doc-1"])


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [[], None])
async def test_read_documents_passages_batch_non_object_response_is_invalid(
    monkeypatch: pytest.MonkeyPatch, response: object
) -> None:
    from deeptutor.services.rag.library_search_client import read_documents_passages_batch

    def respond(_request: httpx.Request) -> httpx.Response:
        if response is None:
            return httpx.Response(
                200, content=b"null", headers={"Content-Type": "application/json"}
            )
        return httpx.Response(200, json=response)

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(respond)
    )
    monkeypatch.setattr(
        "deeptutor.services.rag.library_search_client.from_env", lambda **_kwargs: client
    )

    with pytest.raises(LibrarySearchServiceError) as exc_info:
        await read_documents_passages_batch("lib", ["doc-1"])
    assert type(exc_info.value) is LibrarySearchServiceError
    assert str(exc_info.value) == "read_response_invalid"


@pytest.mark.asyncio
async def test_contains_document_follows_service_pages_until_the_document_is_found() -> None:
    template = example("read", "response.documents")
    pages = iter(
        [
            {
                "documents": [
                    {
                        "document_key": f"doc-{index}",
                        "versions": [{"source_digest": "synthetic", "passage_count": 1}],
                    }
                    for index in range(500)
                ],
                "truncated": True,
                "next_document_key": "doc-499",
            },
            {
                "documents": [
                    {
                        "document_key": "wanted-document",
                        "versions": [{"source_digest": "synthetic", "passage_count": 1}],
                    }
                ],
                "truncated": False,
                "next_document_key": None,
            },
        ]
    )
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        page = next(pages)
        return httpx.Response(
            200,
            json={
                **template,
                **page,
            },
        )

    client = LibrarySearchClient(
        "http://library-search.test",
        "token",
        transport=httpx.MockTransport(respond),
    )

    assert await client.contains_document("library", "wanted-document")
    assert [request["after_document_key"] for request in requests] == [None, "doc-499"]


@pytest.mark.asyncio
async def test_contains_document_returns_false_at_end_and_propagates_other_read_errors() -> None:
    response = example("read", "response.documents")
    response["documents"] = []

    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=response)

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(respond)
    )
    assert await client.contains_document("library", "missing-document") is False

    def fail(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            503, json={"error": {"code": "storage_unavailable", "message": "synthetic outage"}}
        )

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(fail)
    )
    with pytest.raises(LibrarySearchServiceError, match="read_http_503_storage_unavailable"):
        await client.contains_document("library", "missing-document")


@pytest.mark.asyncio
async def test_verify_contract_versions_accepts_matching_status() -> None:
    from deeptutor.services.rag.library_search_client import verify_contract_versions

    status_response = example("status", "response.disabled")
    verify_contract_versions(status_response)

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/internal/lib/status"
        return httpx.Response(200, json=status_response)

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(respond)
    )
    assert await client.verify_service_compatibility() == status_response


def test_verify_contract_versions_rejects_mismatch_and_missing() -> None:
    from deeptutor.services.rag.library_search_client import (
        LibrarySearchContractMismatchError,
        verify_contract_versions,
    )

    status_response = example("status", "response.disabled")
    mismatched = {
        **status_response,
        "contract_versions": {**status_response["contract_versions"], "search": "lib.search.v1"},
    }
    with pytest.raises(LibrarySearchContractMismatchError, match="contract_version_mismatch"):
        verify_contract_versions(mismatched)

    missing_entry = {
        **status_response,
        "contract_versions": {
            k: v for k, v in status_response["contract_versions"].items() if k != "read"
        },
    }
    with pytest.raises(LibrarySearchContractMismatchError, match="contract_version_mismatch"):
        verify_contract_versions(missing_entry)

    with pytest.raises(LibrarySearchContractMismatchError, match="contract_version_mismatch"):
        verify_contract_versions({})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_code", "body"),
    [
        (200, {"unexpected": True}),
        (
            400,
            {
                "error": {
                    "code": "unsupported_schema_version",
                    "message": "Unsupported version.",
                }
            },
        ),
        (400, {"error": {"code": "bad_request", "message": "Invalid status request."}}),
    ],
)
async def test_verify_service_compatibility_raises_mismatch_on_invalid_or_400_status(
    status_code: int, body: dict
) -> None:
    from deeptutor.services.rag.library_search_client import LibrarySearchContractMismatchError

    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json=body)

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(respond)
    )
    with pytest.raises(LibrarySearchContractMismatchError, match="contract_version_mismatch"):
        await client.verify_service_compatibility()


@pytest.mark.asyncio
async def test_verify_service_compatibility_propagates_service_unavailable() -> None:
    from deeptutor.services.rag.library_search_client import LibrarySearchContractMismatchError

    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            503, json={"error": {"code": "storage_unavailable", "message": "down"}}
        )

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(respond)
    )
    with pytest.raises(LibrarySearchServiceError, match="status_http_503") as exc_info:
        await client.verify_service_compatibility()
    assert not isinstance(exc_info.value, LibrarySearchContractMismatchError)


@pytest.mark.asyncio
async def test_rebuild_validates_request_and_response() -> None:
    expected = example("rebuild", "response.queued")
    seen: list[tuple[str, dict]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, json.loads(request.content)))
        return httpx.Response(202, json=expected)

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(respond)
    )
    result = await client.rebuild("library-synthetic")
    assert result == expected
    assert seen == [
        (
            "/internal/lib/rebuild",
            {"schema_version": "lib.rebuild.v1", "library_id": "library-synthetic"},
        )
    ]

    with pytest.raises(LibrarySearchServiceError, match="rebuild_request_invalid"):
        await client.rebuild("../invalid")


@pytest.mark.asyncio
async def test_rebuild_rejects_invalid_response_and_http_errors() -> None:
    malformed = dict(example("rebuild", "response.queued"))
    malformed["state"] = "done"

    def bad_response(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(202, json=malformed)

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(bad_response)
    )
    with pytest.raises(LibrarySearchServiceError, match="rebuild_response_invalid"):
        await client.rebuild("library-synthetic")

    def conflict(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            409,
            json={
                "error": {
                    "code": "operation_conflict",
                    "message": "A rebuild is already running.",
                }
            },
        )

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(conflict)
    )
    with pytest.raises(
        LibrarySearchServiceError,
        match="rebuild_http_409_operation_conflict: A rebuild is already running.",
    ):
        await client.rebuild("library-synthetic")


@pytest.mark.asyncio
async def test_status_returns_full_per_library_vector_fields() -> None:
    expected = example("status", "response.disabled")

    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=expected)

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(respond)
    )
    result = await client.status(example("status", "request.all"))
    lib = result["libraries"][0]
    for field in (
        "vector_state",
        "reason_code",
        "last_updated_at",
        "clipped_ratio",
        "operation_id",
        "document_count",
        "vector_documents_disabled",
        "vector_documents_complete",
        "vector_documents_backfilling",
    ):
        assert field in lib

    damaged = json.loads(json.dumps(expected))
    del damaged["libraries"][0]["vector_documents_backfilling"]

    def damaged_response(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=damaged)

    client = LibrarySearchClient(
        "http://library-search.test", "token", transport=httpx.MockTransport(damaged_response)
    )
    with pytest.raises(LibrarySearchServiceError, match="status_response_invalid"):
        await client.status(example("status", "request.all"))
