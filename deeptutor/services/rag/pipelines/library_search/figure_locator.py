"""Figure-number locator backed by indexed visual blocks and passage reads."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from deeptutor.services.rag.library_search_client import from_env, service_migration_id
from deeptutor.services.rag.source_visuals import FigureLabelParser


def figure_locator_labels(question: str) -> tuple[str, ...]:
    """Figure labels named in ``question`` (tables excluded), in order, deduplicated."""
    labels: list[str] = []
    for reference in FigureLabelParser.references(question):
        if reference.kind == "figure" and reference.label and reference.label not in labels:
            labels.append(reference.label)
    return tuple(labels)


async def _read_rows(
    directory: Path,
    labels: Sequence[str],
    *,
    limit_per_page: int,
    document_keys: Sequence[str] | None,
) -> list[dict[str, Any]]:
    client = from_env()
    from deeptutor.services.rag.hybrid.search import _service_library_id

    library_id = _service_library_id(Path(directory).parent.name)
    library_ref = Path(directory).parent.name
    service_document_keys = [
        service_migration_id(library_ref, "document", str(value))
        for value in document_keys or ()
    ]
    visuals: list[dict[str, Any]] = []
    offset = 0
    while True:
        response = await client.read(
            {
                "schema_version": "lib.read.v1",
                "kind": "visual_blocks",
                "library_id": library_id,
                "document_keys": service_document_keys,
                "labels": [{"kind": "figure", "label_key": str(label)} for label in labels],
                "exclude_front_matter": True,
                "offset": offset,
                "limit": 500,
            }
        )
        visuals.extend(response["visual_blocks"])
        if response["next_offset"] is None:
            break
        offset = response["next_offset"]
    label_order = {str(label): index for index, label in enumerate(labels)}
    visuals.sort(
        key=lambda item: (
            min(
                (
                    label_order.get(value["label_key"], len(label_order))
                    for value in item["visual"]["labels"]
                    if value["kind"] == "figure"
                ),
                default=len(label_order),
            ),
            item["document_key"],
            item["visual"]["page_index"] if item["visual"]["page_index"] is not None else -1,
            item["visual"]["block_order"],
            item["visual"]["asset_id"],
        )
    )
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    per_page: dict[tuple[str, str, str, int], int] = {}
    for item in visuals:
        document_key = item["document_key"]
        visual = item["visual"]
        label = next(
            (
                entry["label_key"]
                for entry in visual["labels"]
                if entry["kind"] == "figure" and entry["label_key"] in labels
            ),
            None,
        )
        page_index = visual["page_index"]
        if label is None or page_index is None:
            continue
        page_key = (label, document_key, visual["source_digest"], int(page_index))
        if per_page.get(page_key, 0) >= max(0, int(limit_per_page)):
            continue
        result = await client.read(
            {
                "schema_version": "lib.read.v1",
                "kind": "document_passages",
                "library_id": library_id,
                "document_key": document_key,
                "source_digest": visual["source_digest"],
                "page_index_start": int(page_index),
                "page_index_end": int(page_index),
                "limit": 500,
            }
        )
        for entry in result["passages"]:
            passage = entry["passage"]
            key = (document_key, int(entry["row_id"]))
            if passage["locator_kind"] != "page" or key in seen:
                continue
            seen.add(key)
            per_page[page_key] = per_page.get(page_key, 0) + 1
            rows.append(
                {
                    "chunk_id": passage["chunk_id"],
                    "row_id": entry["row_id"],
                    "file_name": passage["file_name"],
                    "document_key": document_key,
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
                    "snippet": "",
                    "score": 0.0,
                    "figure_label": label,
                }
            )
            if per_page[page_key] >= max(0, int(limit_per_page)):
                break
    return rows


def figure_locator_rows(
    db_path: Path,
    labels: Sequence[str],
    *,
    limit_per_page: int = 8,
    document_keys: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """Read page passages associated with each matching stored figure."""
    wanted = [str(label) for label in labels if str(label)]
    if not wanted or (document_keys is not None and not document_keys):
        return []
    return asyncio.run(
        _read_rows(
            Path(db_path),
            wanted,
            limit_per_page=limit_per_page,
            document_keys=document_keys,
        )
    )


def merge_reserved(
    position_rows: Sequence[dict[str, Any]],
    figure_rows: Sequence[dict[str, Any]],
    *,
    limit: int,
    preferred_documents: Sequence[str] | None = None,
    per_page: int = 2,
) -> list[dict[str, Any]]:
    """Position rows, then figure rows, deduplicated and capped."""
    cap = max(0, int(limit))
    merged: list[dict[str, Any]] = []
    seen: set[tuple[str, Any]] = set()
    for row in position_rows:
        key = (str(row.get("document_key") or ""), row.get("chunk_id"))
        if key not in seen and len(merged) < cap:
            seen.add(key)
            merged.append(row)
    by_book: dict[str, list[dict[str, Any]]] = {}
    page_counts: dict[tuple[str, Any], int] = {}
    best_rank: dict[str, float] = {}
    for row in figure_rows:
        document = str(row.get("document_key") or "")
        key = (document, row.get("chunk_id"))
        if key in seen:
            continue
        seen.add(key)
        page_key = (document, row.get("page_index"))
        if page_counts.get(page_key, 0) >= max(1, int(per_page)):
            continue
        page_counts[page_key] = page_counts.get(page_key, 0) + 1
        by_book.setdefault(document, []).append(row)
        rank = row.get("_book_rank")
        if isinstance(rank, (int, float)) and not isinstance(rank, bool):
            best_rank[document] = min(best_rank.get(document, float("inf")), float(rank))
    scoped = [str(value) for value in (preferred_documents or ()) if str(value) in by_book]
    order = scoped or sorted(by_book, key=lambda value: (best_rank.get(value, float("inf")), value))
    queues = {key: list(by_book[key]) for key in order}
    while len(merged) < cap and any(queues.values()):
        for key in order:
            if queues[key] and len(merged) < cap:
                merged.append(queues[key].pop(0))
    return merged


__all__ = ["figure_locator_labels", "figure_locator_rows", "merge_reserved"]
