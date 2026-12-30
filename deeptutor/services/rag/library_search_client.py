"""HTTP boundary for the independent library search service."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import json
from pathlib import Path
from typing import Any

import httpx
from jsonschema import Draft202012Validator


class LibrarySearchServiceError(RuntimeError):
    """The library search service could not return a valid contract response."""

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


class LibrarySearchContractMismatchError(LibrarySearchServiceError):
    """The library search service reported incompatible or invalid contract metadata."""


class LibrarySearchTimeoutError(LibrarySearchServiceError, TimeoutError):
    """The library search service did not answer before the caller's deadline."""


_ROOT = Path(__file__).resolve().parents[3]
_SCHEMA_VERSIONS = {
    "search": "v2",
    "status": "v2",
}
_SCHEMAS = {
    name: json.loads(
        (_ROOT / "contracts" / f"lib.{name}.{_SCHEMA_VERSIONS.get(name, 'v1')}.json").read_text(
            encoding="utf-8"
        )
    )
    for name in (
        "search",
        "rerank",
        "add_document",
        "remove_document",
        "move_document",
        "delete_library",
        "read",
        "status",
        "rebuild",
        "error",
    )
}


def _validate(name: str, role: str, value: Any) -> dict[str, Any]:
    schema = _SCHEMAS[name]
    target = {
        "$defs": schema["$defs"],
        "$ref": f"#/$defs/{schema['x-roles'][role]}",
    }
    errors = sorted(Draft202012Validator(target).iter_errors(value), key=lambda error: error.path)
    if errors:
        raise LibrarySearchServiceError(f"{name}_{role}_invalid")
    return value


def verify_contract_versions(status_payload: Mapping[str, Any]) -> None:
    """Verify the service reports every contract version expected by this client."""
    reported = status_payload.get("contract_versions")
    if not isinstance(reported, Mapping):
        raise LibrarySearchContractMismatchError(
            "contract_version_mismatch: contract_versions missing"
        )
    mismatches: list[str] = []
    for name in _SCHEMAS:
        expected = f"lib.{name}.{_SCHEMA_VERSIONS.get(name, 'v1')}"
        actual = reported.get(name)
        if actual != expected:
            mismatches.append(f"{name} expected {expected} got {actual}")
    if mismatches:
        raise LibrarySearchContractMismatchError(
            f"contract_version_mismatch: {', '.join(mismatches)}"
        )


class LibrarySearchClient:
    """Call the service and validate both sides of its versioned boundary."""

    def __init__(
        self,
        url: str,
        token: str,
        *,
        timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self.transport = transport

    async def _post(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        _validate(operation, "request", payload)
        try:
            async with httpx.AsyncClient(
                transport=self.transport,
                timeout=self.timeout,
                trust_env=False,
            ) as client:
                response = await client.post(
                    f"{self.url}/internal/lib/{operation}",
                    json=payload,
                    headers={"Authorization": f"Bearer {self.token}"},
                )
            if response.is_error:
                try:
                    body = _validate("error", "envelope", response.json())
                    error = body["error"]
                    detail = error.get("code")
                    message = error.get("message")
                except (AttributeError, ValueError, LibrarySearchServiceError):
                    detail = None
                    message = None
                suffix = f"_{detail}" if isinstance(detail, str) and detail else ""
                if isinstance(message, str) and message:
                    suffix += f": {message}"
                raise LibrarySearchServiceError(
                    f"{operation}_http_{response.status_code}{suffix}", code=detail
                )
            body = response.json()
        except LibrarySearchServiceError:
            raise
        except httpx.TimeoutException:
            raise LibrarySearchTimeoutError(f"{operation}_timeout") from None
        except (httpx.HTTPError, ValueError, TypeError, json.JSONDecodeError):
            raise LibrarySearchServiceError(f"{operation}_unavailable") from None
        return _validate(operation, "response", body)

    async def search(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._post("search", payload)

    async def rerank(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._post("rerank", payload)

    async def add_document(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._post("add_document", payload)

    async def remove_document(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._post("remove_document", payload)

    async def move_document(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._post("move_document", payload)

    async def delete_library(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._post("delete_library", payload)

    async def read(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._post("read", payload)

    async def contains_document(self, library_id: str, document_id: str) -> bool:
        """Check the service inventory, including labels that have never had passages."""
        cursor = None
        while True:
            try:
                page = await self.read(
                    {
                        "schema_version": "lib.read.v1",
                        "kind": "documents",
                        "library_id": library_id,
                        "limit": 500,
                        "after_document_key": cursor,
                    }
                )
            except LibrarySearchServiceError as exc:
                if str(exc).startswith("read_http_404_library_not_found"):
                    return False
                raise
            if any(item["document_key"] == document_id for item in page["documents"]):
                return True
            if not page["truncated"]:
                return False
            cursor = page["next_document_key"]

    async def status(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._post("status", payload)

    async def verify_service_compatibility(self) -> dict[str, Any]:
        """Fetch service status and fail when any expected contract version differs."""
        try:
            payload = await self.status({"schema_version": "lib.status.v2", "library_ids": []})
        except LibrarySearchServiceError as exc:
            detail = str(exc)
            if (
                detail == "status_response_invalid"
                or "unsupported_schema_version" in detail
                or detail.startswith("status_http_400")
            ):
                raise LibrarySearchContractMismatchError(
                    f"contract_version_mismatch: {detail}"
                ) from exc
            raise
        verify_contract_versions(payload)
        return payload

    async def rebuild(self, library_id: str) -> dict[str, Any]:
        return await self._post(
            "rebuild",
            {"schema_version": "lib.rebuild.v1", "library_id": library_id},
        )


def from_env(*, timeout: float = 10.0) -> LibrarySearchClient:
    import os

    url = os.environ.get("LIBRARY_SEARCH_SERVICE_URL", "").strip()
    token = os.environ.get("LIBRARY_SEARCH_TOKEN", "").strip()
    if not url or not token:
        raise LibrarySearchServiceError("service_configuration_missing")
    return LibrarySearchClient(url, token, timeout=timeout)


def passage_payload(row: dict[str, Any], *, library_id: str) -> dict[str, Any]:
    """Project a backend candidate into the passage contract."""
    return {
        "library_id": str(row.get("library_id") or library_id),
        "document_key": str(row.get("document_key") or ""),
        "visual_asset_ids": [str(value) for value in row.get("visual_asset_ids") or []],
        "passage": {
            "chunk_id": str(row.get("chunk_id") or ""),
            "text": str(row.get("text") or row.get("content") or ""),
            "page_index": row.get("page_index"),
            "source_digest": str(row.get("source_digest") or "unknown"),
            "file_name": str(row.get("file_name") or row.get("document_key") or ""),
            "page": row.get("page"),
            "page_label": row.get("page_label"),
            "locator_kind": row.get("locator_kind") or "page",
            "block_ids": [str(value) for value in row.get("block_ids") or []],
            "page_source": row.get("page_source"),
            "alignment_score": row.get("alignment_score"),
            "alignment_method": row.get("alignment_method"),
            "reference_text": str(row.get("reference_text") or ""),
            "section": row.get("section"),
            "ordinal": int(row.get("ordinal") or 0),
            "metadata": {
                key: value
                for key, value in (row.get("metadata") or {}).items()
                if key != "source_document_key"
            },
        },
        "keyword_rank": row.get("keyword_rank"),
        "vector_rank": row.get("vector_rank"),
        "match_score": row.get("score"),
    }


def project_passage(value: dict[str, Any], *, library_ref: str | None = None) -> dict[str, Any]:
    """Turn a validated service passage back into the backend candidate shape."""
    passage = value["passage"]
    row = {
        **passage,
        "content": passage["text"],
        "text": passage["text"],
        "chunk_id": passage["chunk_id"],
        "document_key": value["document_key"],
        "library_id": value["library_id"],
        "score": value["match_score"],
        "keyword_rank": value["keyword_rank"],
        "vector_rank": value["vector_rank"],
        "visual_asset_ids": list(value.get("visual_asset_ids") or []),
        "library_ref": (
            library_ref
            if library_ref is not None
            else None
            if value["library_id"] == "attachment"
            else value["library_id"]
        ),
        "bm25_score": 0.0,
    }
    if passage.get("metadata"):
        row.update(
            {
                key: value
                for key, value in passage["metadata"].items()
                if key != "source_document_key"
            }
        )
    return row


async def rerank_rows(
    rows: list[dict[str, Any]], query: str, *, timeout: float, batch_size: int = 50
) -> tuple[list[dict[str, Any]], list[Exception]]:
    """Rerank bounded batches while preserving input order when a batch fails."""
    if not rows:
        return [], []
    deadline = asyncio.get_running_loop().time() + timeout
    ranked: list[dict[str, Any]] = []
    failures: list[Exception] = []
    try:
        client = from_env(timeout=max(timeout, 0.01))
    except LibrarySearchServiceError as exc:
        return [dict(row, score=None) for row in rows], [exc]
    for start in range(0, len(rows), batch_size):
        batch = rows[start : start + batch_size]
        left = deadline - asyncio.get_running_loop().time()
        if left <= 0:
            failures.append(TimeoutError())
            ranked.extend(dict(row, score=None) for row in batch)
            continue
        passages = [
            passage_payload(row, library_id=str(row.get("library_ref") or "attachment"))
            for row in batch
        ]
        try:
            async with asyncio.timeout(left):
                response = await client.rerank(
                    {"schema_version": "lib.rerank.v1", "query": query, "passages": passages}
                )
        except (LibrarySearchServiceError, TimeoutError) as exc:
            failures.append(exc)
            ranked.extend(dict(row, score=None) for row in batch)
        else:
            degradations = response.get("degradations") or []
            if degradations or any(row.get("match_score") is None for row in response["results"]):
                reasons = (
                    ",".join(
                        str(item.get("reason_code") or "rerank_degraded") for item in degradations
                    )
                    or "rerank_failed"
                )
                failures.append(LibrarySearchServiceError(reasons))
            ranked.extend(
                project_passage(row, library_ref=source.get("library_ref"))
                for row, source in zip(response["results"], batch, strict=True)
            )
    ranked.sort(key=lambda row: (row.get("score") is None, -(row.get("score") or 0.0)))
    return ranked, failures


async def read_documents_passages_batch(
    library_id: str,
    document_keys: list[str],
    *,
    predicate: Any | None = None,
    concurrency: int = 8,
    timeout: float = 10.0,
) -> list[dict[str, Any]]:
    """Read passages for multiple documents reusing one HTTP client and bounded concurrency."""
    if not document_keys:
        return []
    client = from_env(timeout=timeout)
    semaphore = asyncio.Semaphore(concurrency)
    headers = {"Authorization": f"Bearer {client.token}"}
    url = f"{client.url}/internal/lib/read"
    found_rows: list[dict[str, Any]] = []
    async with httpx.AsyncClient(
        transport=client.transport,
        timeout=client.timeout,
        trust_env=False,
    ) as http:

        async def fetch_one(document_key: str) -> list[dict[str, Any]]:
            doc_rows: list[dict[str, Any]] = []
            cursor: int | None = None
            digest: str | None = None
            async with semaphore:
                while True:
                    response = await http.post(
                        url,
                        json={
                            "schema_version": "lib.read.v1",
                            "kind": "document_passages",
                            "library_id": library_id,
                            "document_key": str(document_key),
                            "source_digest": digest,
                            "start_ordinal": cursor,
                            "direction": "forward",
                            "section_contains": [],
                            "text_prefix_contains": [],
                            "limit": 500,
                        },
                        headers=headers,
                    )
                    if response.is_error:
                        raise LibrarySearchServiceError(f"read_http_{response.status_code}")
                    body = response.json()
                    digest = body["source_digest"]
                    for item in body["passages"]:
                        passage = item["passage"]
                        row = {
                            "chunk_id": passage["chunk_id"],
                            "row_id": item["row_id"],
                            "document_key": item["document_key"],
                            "file_name": passage["file_name"],
                            "source_digest": passage["source_digest"],
                            "page": passage["page"],
                            "page_label": passage["page_label"],
                            "page_index": passage["page_index"],
                            "section": passage["section"],
                            "locator_kind": passage["locator_kind"],
                            "content": passage["text"],
                            "block_ids": passage["block_ids"],
                            "page_source": passage["page_source"],
                            "alignment_score": passage["alignment_score"],
                            "alignment_method": passage["alignment_method"],
                            "reference_text": passage["reference_text"],
                            "score": 0.0,
                            "snippet": "",
                            "ordinal": int(passage["ordinal"]),
                        }
                        if predicate is None or predicate(row):
                            doc_rows.append(row)
                    if not body["truncated"]:
                        return doc_rows
                    cursor = int(body["next_start_ordinal"]) + 1

        for doc_rows in await asyncio.gather(*(fetch_one(key) for key in document_keys)):
            found_rows.extend(doc_rows)
    return found_rows
