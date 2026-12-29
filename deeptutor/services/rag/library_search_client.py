# Modified by the Gradus project, 2026.
"""HTTP boundary for the independent library search service."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
from jsonschema import Draft202012Validator


class LibrarySearchServiceError(RuntimeError):
    """The library search service could not return a valid contract response."""


class LibrarySearchTimeoutError(LibrarySearchServiceError, TimeoutError):
    """The library search service did not answer before the caller's deadline."""


_ROOT = Path(__file__).resolve().parents[3]
_SCHEMA_VERSIONS = {
    "search": "v2",
}
_SCHEMAS = {
    name: json.loads(
        (_ROOT / "contracts" / f"lib.{name}.{_SCHEMA_VERSIONS.get(name, 'v1')}.json").read_text(
            encoding="utf-8"
        )
    )
    for name in ("search", "rerank", "add_document", "remove_document", "read", "status", "error")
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
                raise LibrarySearchServiceError(f"{operation}_http_{response.status_code}{suffix}")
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

    async def read(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._post("read", payload)

    async def status(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._post("status", payload)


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
