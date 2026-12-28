# Modified by the Gradus project, 2026.
"""HTTP boundary for the independent library search service."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
from typing import Any
from uuid import NAMESPACE_URL, uuid5

import httpx
from jsonschema import Draft202012Validator


class LibrarySearchServiceError(RuntimeError):
    """The library search service could not return a valid contract response."""


_ROOT = Path(__file__).resolve().parents[3]
_SCHEMAS = {
    name: json.loads((_ROOT / "contracts" / f"lib.{name}.v1.json").read_text(encoding="utf-8"))
    for name in ("search", "rerank", "add_document", "remove_document")
}
_ERROR_SCHEMA = json.loads(
    (_ROOT / "contracts" / "lib.error.v1.json").read_text(encoding="utf-8")
)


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
                    error_body = response.json()
                except (ValueError, TypeError):
                    raise LibrarySearchServiceError(
                        f"{operation}_http_{response.status_code}_invalid_error"
                    ) from None
                errors = list(
                    Draft202012Validator(
                        {
                            "$defs": _ERROR_SCHEMA["$defs"],
                            "$ref": f"#/$defs/{_ERROR_SCHEMA['x-roles']['envelope']}",
                        }
                    ).iter_errors(error_body)
                )
                if errors:
                    raise LibrarySearchServiceError(
                        f"{operation}_http_{response.status_code}_invalid_error"
                    )
                error = error_body["error"]
                raise LibrarySearchServiceError(
                    f"{operation}_http_{response.status_code}_{error['code']}: "
                    f"{error['message']}"
                )
            body = response.json()
        except LibrarySearchServiceError:
            raise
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

def from_env(*, timeout: float = 10.0) -> LibrarySearchClient:
    import os

    url = os.environ.get("LIBRARY_SEARCH_SERVICE_URL", "").strip()
    token = os.environ.get("LIBRARY_SEARCH_TOKEN", "").strip()
    if not url or not token:
        raise LibrarySearchServiceError("service_configuration_missing")
    return LibrarySearchClient(url, token, timeout=timeout)


def service_library_id(value: str) -> str:
    """Map a display name to the stable opaque label accepted by the service."""
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", value):
        return value
    import hashlib

    return "kb-" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:32]


def service_document_key(library_id: str, document_key: str) -> str:
    """Give a backend-local document key a stable service-wide UUID."""
    return str(uuid5(NAMESPACE_URL, f"gradus:library:{library_id}\0{document_key}"))


def service_chunk_id(document_key: str, source_digest: str, ordinal: int) -> str:
    """Give a parsed passage a stable UUID within its document version."""
    return str(uuid5(NAMESPACE_URL, f"gradus:passage:{document_key}\0{source_digest}\0{ordinal}"))


def passage_payload(row: dict[str, Any], *, library_id: str) -> dict[str, Any]:
    """Project a backend candidate into the passage contract."""
    return {
        "library_id": library_id,
        "document_key": str(row.get("service_document_key") or row.get("document_key") or ""),
        "visual_asset_ids": [str(value) for value in row.get("visual_asset_ids") or []],
        "passage": {
            "chunk_id": str(row.get("service_chunk_id") or row.get("chunk_id") or ""),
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
            "metadata": row.get("metadata") or {},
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
        "document_key": passage.get("source_document_key", value["document_key"]),
        "service_document_key": value["document_key"],
        "service_chunk_id": passage["chunk_id"],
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
        row.update(passage["metadata"])
    if passage.get("metadata", {}).get("source_document_key"):
        row["document_key"] = passage["metadata"]["source_document_key"]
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
            ranked.extend(
                project_passage(row, library_ref=source.get("library_ref"))
                for row, source in zip(response["results"], batch, strict=True)
            )
    return ranked, failures
