"""Small synthetic-library builder for backend tests using the real search service."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from deeptutor.knowledge.document_registry import register_library_document
from deeptutor.services.rag.library_search_client import from_env


def seed_library(
    base: Path,
    label: str,
    documents: Mapping[str, str | Mapping[str, Any] | Sequence[Mapping[str, Any]]],
    *,
    vector_enabled: bool = False,
) -> dict[str, str]:
    """Write synthetic raw files, register ids, and add their passages to the real service.

    A string is indexed as one page-located passage. A document mapping may provide
    ``text`` and ``source_digest``; a sequence supplies explicit passage records.
    """
    root = Path(base)
    root.mkdir(parents=True, exist_ok=True)
    metadata = root / "metadata.json"
    metadata.write_text(json.dumps({"library_search_label": label}), encoding="utf-8")
    ids: dict[str, str] = {}
    payloads: list[dict[str, Any]] = []
    for file_name, value in documents.items():
        if isinstance(value, str):
            text = value
            records: Sequence[Mapping[str, Any]] = ()
            digest = hashlib.sha256(text.encode()).hexdigest()
        elif isinstance(value, Mapping):
            text = str(value.get("text") or "")
            records = value.get("passages") or ()
            digest = str(value.get("source_digest") or hashlib.sha256(text.encode()).hexdigest())
        else:
            records = value
            text = "\n".join(str(row.get("text") or "") for row in records)
            digest = hashlib.sha256(text.encode()).hexdigest()
        raw = root / "raw" / file_name
        raw.parent.mkdir(parents=True, exist_ok=True)
        raw.write_text(text, encoding="utf-8")
        _label, document_id = register_library_document(metadata, file_name)
        ids[file_name] = document_id
        passages = []
        if records:
            for ordinal, row in enumerate(records):
                passages.append(_passage(row, label, file_name, digest, ordinal))
        else:
            passages.append(_passage({"text": text}, label, file_name, digest, 0))
        payloads.append(
            {
                "schema_version": "lib.add_document.v1",
                "library_id": label,
                "document_key": document_id,
                "vector_enabled": vector_enabled,
                "figures": [],
                "passages": passages,
            }
        )

    async def add() -> None:
        client = from_env()
        for payload in payloads:
            await client.add_document(payload)

    asyncio.run(add())
    return ids


def _passage(
    row: Mapping[str, Any], label: str, file_name: str, digest: str, ordinal: int
) -> dict[str, Any]:
    return {
        "chunk_id": str(
            row.get("chunk_id")
            or hashlib.sha256(f"{label}:{file_name}:{ordinal}".encode()).hexdigest()
        ),
        "text": str(row.get("text") or ""),
        "search_view": (
            str(row["search_view"])
            if "search_view" in row and row["search_view"] is not None
            else " ".join(
                part for part in (str(row.get("text") or ""), str(row.get("section") or "")) if part
            )
        ),
        "page_index": (
            row["page_index"]
            if "page_index" in row and row["page_index"] is None
            else int(row.get("page_index", ordinal))
        ),
        "source_digest": str(row.get("source_digest") or digest),
        "file_name": file_name,
        "page": (
            row["page"] if "page" in row and row["page"] is None else int(row.get("page", ordinal + 1))
        ),
        "page_label": (
            None
            if "page_label" in row and row["page_label"] is None
            else str(row.get("page_label") or ordinal + 1)
        ),
        "locator_kind": str(
            row.get("locator_kind") or ("section" if row.get("section") else "page")
        ),
        "block_ids": list(row.get("block_ids") or []),
        "page_source": row.get("page_source") or "synthetic",
        "alignment_score": row.get("alignment_score"),
        "alignment_method": row.get("alignment_method"),
        "reference_text": str(row.get("reference_text") or ""),
        "section": row.get("section"),
        "ordinal": ordinal,
        "metadata": {},
    }
