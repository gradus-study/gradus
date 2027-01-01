"""Bounded read operations over one service-owned library store."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from library_search_service.contracts import (
    DocumentPassagesRead,
    DocumentTextRead,
    PassagesRead,
    ReadPassage,
    ReadRequest,
    ReadResponse,
    ReadVisualBlock,
    VisualBlocksRead,
)
from library_search_service.storage.library import LibraryRegistry, LibraryStore


class ReadFailure(Exception):
    """A read failed with a stable contract error."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _passage(row: sqlite3.Row) -> ReadPassage:
    try:
        blocks = json.loads(row["block_ids"] or "[]")
    except (TypeError, ValueError):
        blocks = []
    if not isinstance(blocks, list):
        blocks = []
    return ReadPassage(
        document_key=str(row["document_key"]),
        row_id=int(row["row_id"]),
        passage={
            "chunk_id": str(row["chunk_id"]),
            "text": str(row["content"] or ""),
            "page_index": row["page_index"],
            "source_digest": str(row["source_digest"] or ""),
            "file_name": str(row["file_name"] or ""),
            "page": row["page"],
            "page_label": row["page_label"],
            "locator_kind": str(row["locator_kind"]),
            "block_ids": [str(value) for value in blocks],
            "page_source": row["page_source"],
            "alignment_score": row["alignment_score"],
            "alignment_method": row["alignment_method"],
            "reference_text": str(row["reference_text"] or ""),
            "section": row["section"],
            "ordinal": int(row["ordinal"]),
            "metadata": {},
        },
    )


def _passage_select(where: str, scoped: bool = False) -> str:
    scope = "WHERE p.document_key=? AND c.source_digest=?" if scoped else ""
    return f"""WITH ranked AS (
        SELECT p.chunk_id, p.document_key, p.row_id, c.source_digest,
        c.file_name, c.page_index, c.page, c.page_label, c.locator_kind,
        c.block_ids, c.page_source, c.alignment_score, c.alignment_method,
        c.reference_text, c.section, c.content,
        row_number() OVER (
            PARTITION BY p.document_key, c.source_digest ORDER BY c.id
        ) - 1 AS ordinal,
        count(*) OVER (
            PARTITION BY p.document_key, c.source_digest
        ) AS version_count,
        c.id AS internal_id
        FROM library_passages AS p JOIN chunks AS c ON c.id=p.internal_chunk_id
        {scope}
    )
    SELECT chunk_id, document_key, row_id, source_digest, file_name, page_index,
        page, page_label, locator_kind, block_ids, page_source, alignment_score,
        alignment_method, reference_text, section, content, ordinal, version_count,
        internal_id
        FROM ranked
        WHERE {where}"""


def _owned_store(
    registry: LibraryRegistry,
    label: str | None,
    document_key: str | None = None,
    chunk_ids: list[str] | None = None,
) -> LibraryStore | None:
    if label is not None:
        try:
            store = registry.open(label, create=False)
        except FileNotFoundError as exc:
            raise ReadFailure("library_not_found", "The requested library does not exist.") from exc
        if document_key is not None:
            found = store.connection.execute(
                "SELECT 1 FROM library_documents WHERE document_key=?", (document_key,)
            ).fetchone()
            if found is None:
                store.close()
                raise ReadFailure("document_not_found", "The requested document was not found.")
        if chunk_ids:
            marks = ",".join("?" for _ in chunk_ids)
            found = store.connection.execute(
                f"SELECT count(*) FROM library_passages WHERE chunk_id IN ({marks})", chunk_ids
            ).fetchone()[0]
            if found != len(set(chunk_ids)):
                for other_label in registry.labels():
                    if other_label == label:
                        continue
                    try:
                        other = registry.open(other_label, create=False, read_only=True)
                    except (sqlite3.Error, OSError):
                        continue
                    try:
                        foreign = other.connection.execute(
                            f"SELECT 1 FROM library_passages WHERE chunk_id IN ({marks}) LIMIT 1",
                            chunk_ids,
                        ).fetchone()
                    except sqlite3.Error:
                        continue
                    finally:
                        other.close()
                    if foreign:
                        store.close()
                        raise ReadFailure(
                            "document_not_found", "The requested passage was not found."
                        )
        return store
    if document_key is not None:
        for candidate in registry.labels():
            store = registry.open(candidate, create=False)
            if store.connection.execute(
                "SELECT 1 FROM library_documents WHERE document_key=?", (document_key,)
            ).fetchone():
                return store
            store.close()
        raise ReadFailure("document_not_found", "The requested document was not found.")
    return None


def _document_inventory(store: LibraryStore) -> list[dict[str, Any]]:
    rows = store.connection.execute(
        """SELECT p.document_key, c.source_digest, count(*) AS passage_count
           FROM library_passages AS p
           JOIN chunks AS c ON c.id=p.internal_chunk_id
           GROUP BY p.document_key, c.source_digest
           ORDER BY p.document_key, c.source_digest"""
    ).fetchall()
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(str(row["document_key"]), []).append(
            {
                "source_digest": str(row["source_digest"]),
                "passage_count": int(row["passage_count"]),
            }
        )
    return [
        {"document_key": document_key, "versions": versions}
        for document_key, versions in grouped.items()
    ]


def _public_document_key(
    connection: sqlite3.Connection, legacy_key: str, source_digest: str
) -> str:
    row = connection.execute(
        """SELECT p.document_key
           FROM library_passages AS p
           JOIN chunks AS c ON c.id=p.internal_chunk_id
           WHERE c.document_key=? AND c.source_digest=?
           ORDER BY c.id LIMIT 1""",
        (legacy_key, source_digest),
    ).fetchone()
    return str(row[0]) if row is not None else legacy_key


def read(registry: LibraryRegistry, request: ReadRequest) -> ReadResponse:
    """Execute one validated read request, enforcing label ownership."""
    item = request.root
    if item.kind == "documents":
        labels = [item.library_id] if item.library_id is not None else registry.labels()
        inventories: list[dict[str, Any]] = []
        for label in labels:
            try:
                store = registry.open(label, create=False, read_only=True)
            except FileNotFoundError as exc:
                raise ReadFailure(
                    "library_not_found", "The requested library does not exist."
                ) from exc
            try:
                inventories.extend(_document_inventory(store))
            finally:
                store.close()
        inventories.sort(key=lambda value: str(value["document_key"]))
        if item.after_document_key is not None:
            inventories = [
                value
                for value in inventories
                if str(value["document_key"]) > item.after_document_key
            ]
        page = inventories[: item.limit]
        truncated = len(inventories) > item.limit
        next_document_key = str(page[-1]["document_key"]) if truncated and page else None
        return ReadResponse(
            passages=[],
            visual_blocks=[],
            document_keys=[str(value["document_key"]) for value in page],
            documents=page,
            full_text=None,
            source_digest=None,
            missing_chunk_ids=[],
            next_start_ordinal=None,
            next_document_key=next_document_key,
            next_offset=None,
            truncated=truncated,
        )
    if isinstance(item, PassagesRead) and item.library_id is None:
        found: dict[str, ReadPassage] = {}
        missing: list[str] = []
        for chunk_id in item.chunk_ids:
            owner = None
            for label in registry.labels():
                candidate = registry.open(label, create=False, read_only=True)
                try:
                    if candidate.connection.execute(
                        "SELECT 1 FROM library_passages WHERE chunk_id=?", (chunk_id,)
                    ).fetchone():
                        owner = label
                        break
                finally:
                    candidate.close()
            if owner is None:
                missing.append(chunk_id)
                continue
            single = item.model_copy(update={"library_id": owner, "chunk_ids": [chunk_id]})
            result = read(registry, ReadRequest(root=single))
            for passage in result.passages:
                found.setdefault(passage.passage.chunk_id, passage)
        ordered = list(found.values())[: item.limit]
        return ReadResponse(
            passages=ordered,
            visual_blocks=[],
            document_keys=[],
            documents=[],
            full_text=None,
            source_digest=None,
            missing_chunk_ids=missing,
            next_start_ordinal=None,
            next_document_key=None,
            next_offset=None,
            truncated=len(found) > item.limit,
        )
    if isinstance(item, VisualBlocksRead) and item.library_id is None:
        gathered: list[ReadVisualBlock] = []
        for label in registry.labels():
            scoped = item.model_copy(update={"library_id": label, "offset": 0})
            result = read(registry, ReadRequest(root=scoped))
            gathered.extend(result.visual_blocks)
        gathered.sort(
            key=lambda value: (
                value.document_key,
                value.visual.source_digest,
                value.visual.page_index if value.visual.page_index is not None else -1,
                value.visual.block_order,
                value.visual.asset_id,
            )
        )
        selected = gathered[item.offset : item.offset + item.limit]
        more = len(gathered) > item.offset + item.limit
        return ReadResponse(
            passages=[],
            visual_blocks=selected,
            document_keys=[],
            documents=[],
            full_text=None,
            source_digest=None,
            missing_chunk_ids=[],
            next_start_ordinal=None,
            next_document_key=None,
            next_offset=item.offset + item.limit if more else None,
            truncated=more,
        )
    store = _owned_store(
        registry,
        item.library_id,
        getattr(item, "document_key", None),
        getattr(item, "chunk_ids", None),
    )
    if store is None:
        missing = item.chunk_ids if isinstance(item, PassagesRead) else []
        return ReadResponse(
            passages=[],
            visual_blocks=[],
            document_keys=[],
            documents=[],
            full_text=None,
            source_digest=None,
            missing_chunk_ids=missing,
            next_start_ordinal=None,
            next_document_key=None,
            next_offset=None,
            truncated=False,
        )
    try:
        connection = store.connection
        if isinstance(item, PassagesRead):
            results: list[sqlite3.Row] = []
            missing: list[str] = []
            for chunk_id in item.chunk_ids:
                identity = connection.execute(
                    """SELECT p.document_key, c.source_digest
                       FROM library_passages AS p
                       JOIN chunks AS c ON c.id=p.internal_chunk_id
                       WHERE p.chunk_id=?""",
                    (chunk_id,),
                ).fetchone()
                if identity is None:
                    missing.append(chunk_id)
                    continue
                scope_params = (identity["document_key"], identity["source_digest"])
                row = connection.execute(
                    _passage_select("chunk_id=?", scoped=True),
                    (*scope_params, chunk_id),
                ).fetchone()
                if row is None:
                    missing.append(chunk_id)
                    continue
                results.append(row)
                if item.include_adjacent:
                    for direction in ("<", ">"):
                        adjacent = connection.execute(
                            _passage_select(
                                f"document_key=? AND source_digest=? AND internal_id {direction} "
                                "(SELECT internal_chunk_id FROM library_passages WHERE chunk_id=?)",
                                scoped=True,
                            )
                            + (
                                " ORDER BY internal_id DESC LIMIT 1"
                                if direction == "<"
                                else " ORDER BY internal_id ASC LIMIT 1"
                            ),
                            (*scope_params, row["document_key"], row["source_digest"], chunk_id),
                        ).fetchone()
                        if adjacent is not None:
                            results.append(adjacent)
            unique = {row["chunk_id"]: row for row in results}
            ordered = list(unique.values())[: item.limit]
            return ReadResponse(
                passages=[_passage(row) for row in ordered],
                visual_blocks=[],
                document_keys=[],
                documents=[],
                full_text=None,
                source_digest=None,
                missing_chunk_ids=missing,
                next_start_ordinal=None,
                next_document_key=None,
                next_offset=None,
                truncated=len(unique) > item.limit,
            )
        if isinstance(item, DocumentPassagesRead):
            clauses = ["document_key=?"]
            params: list[Any] = [item.document_key]
            digest = item.source_digest
            if digest is None:
                current = connection.execute(
                    """SELECT c.source_digest FROM library_passages AS p
                       JOIN chunks AS c ON c.id=p.internal_chunk_id
                       WHERE p.document_key=? ORDER BY c.id DESC LIMIT 1""",
                    (item.document_key,),
                ).fetchone()
                if current is None:
                    raise ReadFailure("document_not_found", "The requested document was not found.")
                digest = str(current[0])
            elif not connection.execute(
                """SELECT 1 FROM library_passages AS p
                   JOIN chunks AS c ON c.id=p.internal_chunk_id
                   WHERE p.document_key=? AND c.source_digest=? LIMIT 1""",
                (item.document_key, digest),
            ).fetchone():
                raise ReadFailure(
                    "document_not_found", "The requested document version was not found."
                )
            clauses.append("source_digest=?")
            params.append(digest)
            if item.page_index_start is not None:
                clauses.append("page_index>=?")
                params.append(item.page_index_start)
            if item.page_index_end is not None:
                clauses.append("page_index<=?")
                params.append(item.page_index_end)
            if item.start_ordinal is not None:
                clauses.append(
                    "(ordinal <= ?)" if item.direction == "backward" else "(ordinal >= ?)"
                )
                params.append(item.start_ordinal)
            if item.section_contains:
                clauses.append(
                    "("
                    + " OR ".join(
                        "instr(coalesce(section, ''), ?) > 0" for _ in item.section_contains
                    )
                    + ")"
                )
                params.extend(item.section_contains)
            if item.text_prefix_contains:
                clauses.append(
                    "("
                    + " OR ".join(
                        "instr(substr(content, 1, 160), ?) > 0" for _ in item.text_prefix_contains
                    )
                    + ")"
                )
                params.extend(item.text_prefix_contains)
            order = "DESC" if item.direction == "backward" else "ASC"
            rows = connection.execute(
                _passage_select(" AND ".join(clauses), scoped=True)
                + f" ORDER BY internal_id {order} LIMIT ?",
                [item.document_key, digest, *params, item.limit + 1],
            ).fetchall()
            truncated = len(rows) > item.limit
            rows = rows[: item.limit]
            if truncated and rows:
                last_ordinal = int(rows[-1]["ordinal"])
                next_ordinal = last_ordinal + 1 if item.direction == "forward" else last_ordinal - 1
            else:
                next_ordinal = None
            return ReadResponse(
                passages=[_passage(row) for row in rows],
                visual_blocks=[],
                document_keys=[],
                documents=[],
                full_text=None,
                source_digest=digest,
                missing_chunk_ids=[],
                next_start_ordinal=next_ordinal,
                next_document_key=None,
                next_offset=None,
                truncated=truncated,
            )
        if isinstance(item, DocumentTextRead):
            selected = connection.execute(
                "SELECT source_digest FROM chunks WHERE document_key=? ORDER BY id DESC LIMIT 1",
                (item.document_key,),
            ).fetchone()
            if selected is None:
                raise ReadFailure("document_not_found", "The requested document was not found.")
            digest = str(selected[0])
            clauses = ["document_key=?", "source_digest=?"]
            params = [item.document_key, digest]
            if item.page_index_start is not None:
                clauses.append("page_index>=?")
                params.append(item.page_index_start)
            if item.page_index_end is not None:
                clauses.append("page_index<=?")
                params.append(item.page_index_end)
            rows = connection.execute(
                "SELECT content, source_digest FROM chunks WHERE "
                + " AND ".join(clauses)
                + " ORDER BY id",
                params,
            ).fetchall()
            if not rows:
                raise ReadFailure("document_not_found", "The requested document was not found.")
            text = "\n".join(str(row["content"] or "") for row in rows)
            return ReadResponse(
                passages=[],
                visual_blocks=[],
                document_keys=[],
                documents=[],
                full_text=text[: item.max_chars],
                source_digest=digest,
                missing_chunk_ids=[],
                next_start_ordinal=None,
                next_document_key=None,
                next_offset=None,
                truncated=len(text) > item.max_chars,
            )
        if isinstance(item, VisualBlocksRead):
            clauses: list[str] = []
            params = []
            if item.document_keys:
                clauses.append(
                    """EXISTS (
                       SELECT 1 FROM library_passages AS p
                       JOIN chunks AS c ON c.id=p.internal_chunk_id
                       WHERE c.document_key=b.document_key
                         AND c.source_digest=b.source_digest
                         AND p.document_key IN ("""
                    + ",".join("?" for _ in item.document_keys)
                    + "))"
                )
                params.extend(item.document_keys)
            if item.page_index_start is not None:
                clauses.append("b.page_index>=?")
                params.append(item.page_index_start)
            if item.page_index_end is not None:
                clauses.append("b.page_index<=?")
                params.append(item.page_index_end)
            if item.exclude_front_matter:
                clauses.append("coalesce(x.front_matter, 0)=0")
            if item.labels:
                clauses.append(
                    "EXISTS (SELECT 1 FROM visual_labels l WHERE l.asset_id=b.asset_id AND ("
                    + " OR ".join("(l.kind=? AND l.label_key=?)" for _ in item.labels)
                    + "))"
                )
                for label in item.labels:
                    params.extend((label.kind, label.label_key))
            where = " WHERE " + " AND ".join(clauses) if clauses else ""
            rows = connection.execute(
                "SELECT b.*, x.bound_caption, x.caption_source, x.bind_side, x.bind_gap, "
                "x.bind_panel, x.bind_caption_block_id, x.front_matter, x.weak_candidate "
                "FROM visual_blocks b LEFT JOIN visual_extras x ON x.asset_id=b.asset_id"
                + where
                + " ORDER BY b.document_key, b.source_digest, b.page_index, "
                "b.block_order, b.asset_id LIMIT ? OFFSET ?",
                [*params, item.limit + 1, item.offset],
            ).fetchall()
            truncated = len(rows) > item.limit
            rows = rows[: item.limit]
            visuals = []
            for row in rows:
                labels = connection.execute(
                    "SELECT kind, label_key, label_display, occurrence FROM visual_labels "
                    "WHERE asset_id=? ORDER BY kind, label_key",
                    (row["asset_id"],),
                ).fetchall()
                try:
                    bbox = json.loads(row["bbox_json"]) if row["bbox_json"] else None
                except (TypeError, ValueError):
                    bbox = None
                visual = {
                    "asset_id": row["asset_id"],
                    "caption": row["caption"],
                    "page_index": row["page_index"],
                    "page": row["page"],
                    "block_id": row["block_id"],
                    "source_digest": row["source_digest"],
                    "file_name": row["file_name"],
                    "parser_signature": row["parser_signature"],
                    "block_order": row["block_order"],
                    "kind": row["kind"],
                    "page_context": row["page_context"],
                    "bbox": bbox,
                    "image_sha256": row["image_sha256"],
                    "mime_type": row["mime_type"],
                    "size": row["size"],
                    "figure_label_display": row["figure_label_display"],
                    "labels": [dict(value) for value in labels],
                    "extras": {
                        "bound_caption": row["bound_caption"] or "",
                        "caption_source": row["caption_source"] or "",
                        "bind_side": row["bind_side"] or "",
                        "bind_gap": row["bind_gap"],
                        "bind_panel": bool(row["bind_panel"]),
                        "bind_caption_block_id": row["bind_caption_block_id"] or "",
                        "front_matter": bool(row["front_matter"]),
                        "weak_candidate": bool(row["weak_candidate"]),
                    },
                }
                visuals.append(
                    ReadVisualBlock(
                        document_key=_public_document_key(
                            connection, str(row["document_key"]), str(row["source_digest"])
                        ),
                        visual=visual,
                    )
                )
            return ReadResponse(
                passages=[],
                visual_blocks=visuals,
                document_keys=[],
                documents=[],
                full_text=None,
                source_digest=None,
                missing_chunk_ids=[],
                next_start_ordinal=None,
                next_document_key=None,
                next_offset=item.offset + item.limit if truncated else None,
                truncated=truncated,
            )
    finally:
        store.close()
    raise AssertionError("unreachable read kind")
