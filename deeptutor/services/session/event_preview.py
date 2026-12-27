# Modified by the Gradus project, 2026.
"""Bounded event previews used by session-detail responses.

``turn_events`` remains the authoritative full trace. Session lists only need
enough semantic state to render a completed message, resume pending input, and
offer the trace disclosure; the complete trace is fetched on demand.
"""

from __future__ import annotations

import copy
import json
from typing import Any

MAX_TRACE_PREVIEW_EVENTS = 200
MAX_TRACE_PREVIEW_BYTES = 128 * 1024
MAX_LEGACY_EVENT_PAYLOAD_CHARS = 16 * 1024
#: Citation rows have their own budget inside the preview. A turn may cite
#: hundreds of passages, and a full row carries the passage text too; the
#: resolver only ever reads the fields below.
MAX_TRACE_PREVIEW_SOURCE_ROWS = 200
MAX_TRACE_PREVIEW_SOURCE_BYTES = 64 * 1024
_TRUNCATION_NOTICE = "...[truncated]"
_TERMINAL_EVENT_TYPES = frozenset({"done", "error", "cancelled"})
_SEMANTIC_EVENT_TYPES = _TERMINAL_EVENT_TYPES | {
    "result",
    "tool_call",
    "tool_result",
    # Citation markers resolve from these rows. They are not working-out, but
    # a preview that drops them leaves a reopened answer on `#references`
    # anchors until the full trace is fetched.
    "sources",
}

#: A URL or document locator is never cut: half a URL is not a link and half a
#: document key names the wrong book. A row over this limit is dropped instead,
#: leaving its marker on the `#references` fallback.
_MAX_PREVIEW_SOURCE_LOCATOR_CHARS = 2048
#: A previewed row keeps only a short label; the full trace has the rest.
_MAX_PREVIEW_SOURCE_TITLE_CHARS = 120


class _PreviewSourceRows:
    """Keep the citation fields a previewed `sources` row needs, and no more.

    The resolver in ``web/lib/reader/citation-targets.ts`` reads the row
    number, the kind, a web address, a book's name and document key, its page,
    and a short label. Passage text and retrieval scores stay in the full
    trace. Rows are deduplicated by ``n`` and ordered by it, so the lowest
    citation numbers — the ones an answer cites first — are the ones a capped
    preview keeps.

    Rows without ``n`` are a legacy turn's markers: the answer numbered them
    over every unnumbered row the turn emitted, the KB seed first and each
    tool's or stage's rows after it. The preview keeps that concatenation in
    emission order and collapses a row a later event re-lists into its first
    position, so the markers keep the rows they were written against.
    """

    _FIELDS = frozenset(
        {
            "n",
            "type",
            "kind",
            "url",
            "kb_name",
            "document_key",
            "documentKey",
            "source",
            "source_path",
            "file_name",
            "page",
            "page_number",
            "page_index",
            "page_label",
            "title",
            # The file of this conversation the row names (``cited_attachments``).
            "attachment",
        }
    )
    _DOCUMENT_KEY_FIELDS = ("document_key", "documentKey", "source", "source_path")
    _TITLE_FIELDS = ("title",)
    #: Projected into a string when a row carries no chunk, page or URL to
    #: name it. Retrieval re-runs change score, rank and timestamps, so those
    #: fields stay out of the identity.
    _IDENTITY_FIELDS = (
        "type",
        "kind",
        "source_type",
        "kb_name",
        "document_key",
        "documentKey",
        "source",
        "source_path",
        "file_name",
        "title",
        "label",
        "name",
        "book",
        "book_name",
        "page",
        "page_number",
        "page_index",
        "page_label",
        "section",
        "locator_kind",
        "block_ids",
        "chunk_id",
        "chunkId",
        "source_digest",
        "asset_id",
        "visual_asset_id",
        "url",
        "href",
        "doi",
        "arxiv_id",
        "authors",
        "year",
        "published",
        "content",
        "text",
        "snippet",
        "query",
        "presentation",
    )

    def __init__(
        self,
        events_rows: list[list[Any]],
        *,
        max_rows: int = MAX_TRACE_PREVIEW_SOURCE_ROWS,
    ):
        # One list per `sources` event: a legacy turn's numbering depends on
        # which event a row came from.
        self._events_rows = events_rows
        self._max_rows = max_rows

    def bounded(self) -> tuple[list[Any], bool]:
        """Return rows in citation order, and whether any row was dropped."""
        seen: set[int] = set()
        numbered: list[tuple[int, Any]] = []
        unnumbered: list[Any] = []
        seen_unnumbered: set[str] = set()
        dropped = False
        for rows in self._events_rows:
            repeated: list[str] = []
            for row in rows:
                number = self._row_number(row) if isinstance(row, dict) else None
                if number is None:
                    identity = self._identity(row)
                    if identity is not None and identity in seen_unnumbered:
                        continue
                    unnumbered.append(row)
                    if identity is not None:
                        repeated.append(identity)
                    continue
                # A later event that aggregates earlier rows repeats their
                # numbers; the first kept copy is the one the backend
                # numbered. A copy its own event dropped keeps no claim: a
                # later valid copy of the same ``n`` still has to resolve.
                if number in seen:
                    continue
                bounded = self._bounded_row(row)
                if bounded is None:
                    dropped = True
                    continue
                seen.add(number)
                numbered.append((number, bounded))
            # Scope repeats to earlier events: two rows in one event are two
            # positions in that event's own list.
            seen_unnumbered.update(repeated)
        # A legacy marker names a position in the concatenated unnumbered
        # list, so dropping one row in the middle would slide every later
        # marker onto the wrong book page. The group is all-or-nothing: if a
        # row has to go, the whole list goes and the markers fall back to
        # `#references` instead.
        bounded_unnumbered: list[Any] = []
        for row in unnumbered:
            if not isinstance(row, dict):
                bounded_unnumbered.append(row)
                continue
            bounded = self._bounded_row(row)
            if bounded is None:
                dropped = True
                bounded_unnumbered = []
                break
            bounded_unnumbered.append(bounded)
        ordered = [row for _number, row in sorted(numbered, key=lambda item: item[0])]
        if len(ordered) + len(bounded_unnumbered) > self._max_rows:
            # A partial legacy list is worse than no list: its positions would
            # answer markers with the wrong rows. Keep the numbered rows,
            # drop the legacy group whole, and report the truncation.
            return ordered[: self._max_rows], True
        ordered.extend(bounded_unnumbered)
        return ordered, dropped

    @staticmethod
    def _identity(row: Any) -> str | None:
        """The identity a source row keeps across emissions.

        Neither emitter de-duplicates or renumbers rows. The seed event
        forwards ``result["sources"]`` from its ``rag`` call; the loop event
        forwards ``state.sources``, which each dispatch extends with its
        tools' rows. The seed's rows stay out of ``state.sources``, so a chunk
        can legitimately arrive in both events. ``_rag_sources`` forwards each
        passage with the ``chunk_id`` its retrieval pipeline stamped on it; a
        chunk read again keeps that id while its ``score`` and ``content``
        change, so neither field may take part in identity.

        ``fulltext_index`` drops the chunk id but emits one row per chunk, each
        carrying the page's ``block_ids``. Several chunks can share a page, so
        the page alone cannot name them; the sorted block ids distinguish
        them. Rows from pipelines without block ids fall back to the page plus
        the start of the passage, and web rows to their URL. Only a row with
        none of those uses a projection of its stable fields.
        """
        if not isinstance(row, dict):
            return None
        kb_name = _PreviewSourceRows._text(row.get("kb_name"))
        document_key = _PreviewSourceRows._document_key(row)
        scope = f"{kb_name}:{document_key}"
        chunk_id = _PreviewSourceRows._text(
            row.get("chunk_id")
        ) or _PreviewSourceRows._text(row.get("chunkId"))
        # A chunk id is unique within its document, so the document scopes it.
        if chunk_id:
            return f"chunk:{scope}:{chunk_id}"
        page = _PreviewSourceRows._page_number(row.get("page"))
        if page is None:
            page = _PreviewSourceRows._page_number(row.get("page_number"))
        if page is None:
            page = _PreviewSourceRows._index_page_number(row.get("page_index"))
        if kb_name and document_key and page is not None:
            raw_blocks = row.get("block_ids")
            block_ids = (
                sorted(
                    block
                    for block in (
                        _PreviewSourceRows._text(item) for item in raw_blocks
                    )
                    if block
                )
                if isinstance(raw_blocks, list)
                else []
            )
            if block_ids:
                return f"blocks:{scope}:{page}:{chr(0).join(block_ids)}"
            # ``fulltext_index`` rows carry ``snippet`` rather than ``content``;
            # either is the passage whose opening separates chunks that share
            # a page.
            passage = (
                _PreviewSourceRows._text(row.get("content"))
                or _PreviewSourceRows._text(row.get("text"))
                or _PreviewSourceRows._text(row.get("snippet"))
            )
            return f"page:{scope}:{page}:{passage[:80]}"
        url = _PreviewSourceRows._text(row.get("url"))
        if url:
            return f"url:{url}"
        try:
            # A row with no chunk, page or URL must still be stable: retrieval
            # re-runs change the score, rank, alignment and timestamps of the
            # same source, and including them would number it again. Project
            # only the fields that name the source, in a fixed order.
            stable_fields = _PreviewSourceRows._IDENTITY_FIELDS
            stable = {
                field: row[field]
                for field in sorted(stable_fields)
                if field in row
            }
            return "row:" + json.dumps(
                stable, sort_keys=True, ensure_ascii=False, default=str
            )
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _text(value: Any) -> str:
        return value.strip() if isinstance(value, str) else ""

    @staticmethod
    def _document_key(row: dict[str, Any]) -> str:
        return (
            _PreviewSourceRows._text(row.get("document_key"))
            or _PreviewSourceRows._text(row.get("documentKey"))
            or _PreviewSourceRows._text(row.get("source"))
            or _PreviewSourceRows._text(row.get("source_path"))
            # Visual-evidence rows name the same path as ``file_name``.
            or _PreviewSourceRows._text(row.get("file_name"))
        )

    @staticmethod
    def _page_number(value: Any) -> int | None:
        if isinstance(value, bool):
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return int(number) if number.is_integer() and number >= 1 else None

    @staticmethod
    def _index_page_number(value: Any) -> int | None:
        if isinstance(value, bool):
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return int(number) + 1 if number.is_integer() and number >= 0 else None

    @staticmethod
    def _row_number(row: dict[str, Any]) -> int | None:
        value = row.get("n")
        if value is None or value == "":
            return None
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value if value >= 1 else None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return int(number) if number.is_integer() and number >= 1 else None

    def _bounded_row(self, row: dict[str, Any]) -> dict[str, Any] | None:
        has_document_key = any(
            isinstance(row.get(field), str) and row.get(field).strip()
            for field in self._DOCUMENT_KEY_FIELDS
        )
        bounded: dict[str, Any] = {}
        for field in self._FIELDS:
            if field not in row:
                continue
            value = row[field]
            if field in self._TITLE_FIELDS or (field == "file_name" and has_document_key):
                if isinstance(value, str):
                    value = value[:_MAX_PREVIEW_SOURCE_TITLE_CHARS]
                bounded[field] = value
                continue
            if isinstance(value, str) and len(value) > _MAX_PREVIEW_SOURCE_LOCATOR_CHARS:
                return None
            bounded[field] = value
        return bounded or None


class TracePreviewContract:
    """The preview limits and source-field whitelist shared with the web reducer.

    This module owns the values. The frontend reads the generated
    ``web/contracts/schema/trace-preview.json``, written by
    ``scripts/export_frontend_contracts.py`` and drift-checked in CI, so the row
    cap, byte budgets and projected fields cannot diverge.
    """

    @staticmethod
    def render() -> dict[str, Any]:
        return {
            "max_events": MAX_TRACE_PREVIEW_EVENTS,
            "max_bytes": MAX_TRACE_PREVIEW_BYTES,
            "max_legacy_payload_chars": MAX_LEGACY_EVENT_PAYLOAD_CHARS,
            "max_source_rows": MAX_TRACE_PREVIEW_SOURCE_ROWS,
            "max_source_bytes": MAX_TRACE_PREVIEW_SOURCE_BYTES,
            "max_source_locator_chars": _MAX_PREVIEW_SOURCE_LOCATOR_CHARS,
            "max_source_title_chars": _MAX_PREVIEW_SOURCE_TITLE_CHARS,
            "source_fields": sorted(_PreviewSourceRows._FIELDS),
            "source_document_key_fields": list(_PreviewSourceRows._DOCUMENT_KEY_FIELDS),
            "source_title_fields": list(_PreviewSourceRows._TITLE_FIELDS),
        }


def _metadata(event: dict[str, Any]) -> dict[str, Any]:
    metadata = event.get("metadata")
    return metadata if isinstance(metadata, dict) else {}


#: Tool-metadata keys an interactive card travels under: the generic
#: ``ask_user`` one and the mastery course's own question card. A card is the
#: one trace row a settled message cannot be rendered without, so both have to
#: be named here — a preview that drops one leaves the learner looking at a
#: question they can no longer answer.
#: The course binding card is persisted the same way.
_CARD_METADATA_KEYS = ("ask_user", "mastery_question", "tm_course_proposal", "tm_course")


def _carries_card(event: dict[str, Any]) -> bool:
    metadata = _metadata(event)
    if metadata.get("ask_user_resolved"):
        return True
    tool_metadata = metadata.get("tool_metadata")
    return any(
        metadata.get(key)
        or (isinstance(tool_metadata, dict) and isinstance(tool_metadata.get(key), dict))
        for key in _CARD_METADATA_KEYS
    )


def _carries_learner_words(event: dict[str, Any]) -> bool:
    """A message the learner sent mid-turn, which the turn then read.

    It is part of the conversation, not of the working-out: dropping it leaves
    a reloaded answer responding to something nobody can see was said.
    """
    return _metadata(event).get("trace_kind") == "user_input"


def _is_semantic(event: dict[str, Any]) -> bool:
    event_type = str(event.get("type") or "")
    if event_type in _SEMANTIC_EVENT_TYPES:
        return True
    return _carries_card(event) or _carries_learner_words(event)


def _is_critical(event: dict[str, Any]) -> bool:
    if str(event.get("type") or "") in _TERMINAL_EVENT_TYPES | {"result"}:
        return True
    return _carries_card(event) or _carries_learner_words(event)


def _truncate_legacy_payloads(event: dict[str, Any]) -> dict[str, Any]:
    """Bound old embedded payloads without mutating the source event."""
    truncated = False
    bounded = copy.deepcopy(event)

    def cap(container: dict[str, Any], field: str) -> None:
        nonlocal truncated
        value = container.get(field)
        if isinstance(value, str) and len(value) > MAX_LEGACY_EVENT_PAYLOAD_CHARS:
            container[field] = value[:MAX_LEGACY_EVENT_PAYLOAD_CHARS] + _TRUNCATION_NOTICE
            truncated = True

    cap(bounded, "content")
    metadata = bounded.get("metadata")
    if isinstance(metadata, dict):
        tool_metadata = metadata.get("tool_metadata")
        if isinstance(tool_metadata, dict):
            cap(tool_metadata, "content")
            cap(tool_metadata, "answer")
    return bounded if truncated else event


def compact_trace_preview(
    events: list[dict[str, Any]],
    *,
    max_events: int = MAX_TRACE_PREVIEW_EVENTS,
    max_bytes: int = MAX_TRACE_PREVIEW_BYTES,
) -> tuple[list[dict[str, Any]], bool]:
    """Return a bounded semantic preview and whether any event was omitted."""
    semantic = [
        (index, event)
        for index, event in enumerate(events)
        if isinstance(event, dict) and _is_semantic(event)
    ]
    # A turn's citation markers resolve from the rows on its `sources`
    # events. Merge the rows into one preview event: separate entries could
    # lose one to the event or byte budget, silently renumbering the rest,
    # while one entry keeps them together. That entry is an ordinary event
    # and spends one of `max_events`; reserve its slot before selecting the
    # rest, or the preview ends up one event over budget. The rows are kept
    # per event so a legacy turn keeps its emission order.
    citation_event: dict[str, Any] | None = None
    citation_events_rows: list[list[Any]] = []
    ordinary: list[tuple[int, dict[str, Any]]] = []
    for index, event in semantic:
        if str(event.get("type") or "") != "sources":
            ordinary.append((index, event))
            continue
        if citation_event is None:
            citation_event = event
        rows = _metadata(event).get("sources")
        if isinstance(rows, list):
            citation_events_rows.append(rows)
    source_rows, rows_dropped = _PreviewSourceRows(citation_events_rows).bounded()

    def select_ordinary(
        reserve_source_slot: bool,
    ) -> tuple[list[tuple[int, dict[str, Any]]], dict[int, dict[str, Any]], int]:
        """Choose ordinary rows and spend the byte budget in rank order."""
        ordinary_budget = max(0, max_events - (1 if reserve_source_slot else 0))
        # Cards, results, errors, and terminal state outrank ordinary trace
        # rows. Keep the most recent critical rows, then fill toward the
        # turn's tail.
        critical = {index for index, event in ordinary if _is_critical(event)}
        if len(critical) > ordinary_budget:
            ordered_critical = sorted(critical)
            critical = set(ordered_critical[-ordinary_budget:])
        selected_indices = set(critical)
        for index, _event in reversed(ordinary):
            if len(selected_indices) >= ordinary_budget:
                break
            selected_indices.add(index)
        chosen = [(index, event) for index, event in ordinary if index in selected_indices]
        # The byte budget is spent in rank order, not in time order: the rows a
        # settled message cannot render without first, then the others from the
        # tail back. Spending it in time order let a turn's early tool results —
        # a quiz that fetched two web pages — use it all up, and the result that
        # carries the quiz itself was the row left out.
        ranked = sorted(
            chosen,
            key=lambda row: (row[0] not in critical, -row[0]),
        )
        kept: dict[int, dict[str, Any]] = {}
        used_bytes = 0
        for index, event in ranked:
            bounded = _truncate_legacy_payloads(event)
            size = len(
                json.dumps(
                    bounded,
                    ensure_ascii=False,
                    default=str,
                    separators=(",", ":"),
                ).encode("utf-8")
            )
            if kept and used_bytes + size > max_bytes:
                continue
            if not kept and size > max_bytes:
                bounded = {
                    "type": bounded.get("type", ""),
                    "turn_id": bounded.get("turn_id"),
                    "session_id": bounded.get("session_id"),
                    "seq": bounded.get("seq"),
                    "content": _TRUNCATION_NOTICE,
                    "_truncated": True,
                }
                size = len(
                    json.dumps(
                        bounded,
                        ensure_ascii=False,
                        default=str,
                        separators=(",", ":"),
                    ).encode("utf-8")
                )
            kept[index] = bounded
            used_bytes += size
        return chosen, kept, used_bytes

    reserve_source_slot = bool(citation_event is not None and source_rows and max_events > 0)
    while True:
        selected, kept, used_bytes = select_ordinary(reserve_source_slot)
        result = [kept[index] for index in sorted(kept)]
        sources_truncated = rows_dropped
        source_appended = False
        if citation_event is not None and source_rows and max_events > 0:
            # Sources spend the same turn budget as every other preview row.
            # They have their own ceiling too, so one turn cannot push the
            # preview far past its byte budget through citation rows alone.
            source_budget = min(
                MAX_TRACE_PREVIEW_SOURCE_BYTES,
                max(0, max_bytes - used_bytes),
            )
            source_metadata = {**_metadata(citation_event), "sources": []}
            source_event: dict[str, Any] = {
                **citation_event,
                "metadata": source_metadata,
            }
            fitted_rows: list[Any] = []
            source_size = 0
            for row in source_rows:
                candidate = {
                    **citation_event,
                    "metadata": {**source_metadata, "sources": [*fitted_rows, row]},
                }
                size = len(
                    json.dumps(
                        candidate,
                        ensure_ascii=False,
                        default=str,
                        separators=(",", ":"),
                    ).encode("utf-8")
                )
                if size > source_budget:
                    sources_truncated = True
                    break
                fitted_rows.append(row)
                source_event = candidate
                source_size = size
            if fitted_rows:
                result.append(source_event)
                used_bytes += source_size
                source_appended = True
        if source_appended or not reserve_source_slot:
            break
        # No source row fit the bytes the ordinary rows left. The reserved
        # slot would stay empty, so hand it back to an ordinary row.
        reserve_source_slot = False

    # The merged sources event stands for every `sources` event it replaced,
    # so it must not count as an omission on its own.
    source_events = len(semantic) - len(ordinary)
    omitted = (
        len(events) != len(semantic)
        or len(selected) != len(ordinary)
        or len(result) - (1 if source_appended else 0) != len(selected)
        or (source_events > 0 and not source_appended)
        or sources_truncated
    )
    terminal = next(
        (
            event
            for event in reversed(result)
            if str(event.get("type") or "") in _TERMINAL_EVENT_TYPES
        ),
        None,
    )
    if terminal is None:
        for event in reversed(events):
            if isinstance(event, dict) and str(event.get("type") or "") in _TERMINAL_EVENT_TYPES:
                # The terminal state is worth a slot, but the preview still
                # never exceeds its event budget.
                if len(result) >= max_events:
                    break
                result.append(copy.deepcopy(event))
                break
    return result, omitted
